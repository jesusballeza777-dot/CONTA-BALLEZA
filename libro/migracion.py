"""F12.1 · Migración desde CONTPAQi: balanza y partidas abiertas por UUID, con acta de apertura (biblia §17.2 · M17 · A52 · V-40).

Lo que el despacho exporta de CONTPAQi —la balanza a la fecha de corte y las partidas abiertas de clientes y proveedores,
una por CFDI— se conserva como original y se concilia al centavo: Σ partidas = saldo de la cuenta de control, Σ IVA
pendiente = su cuenta, y la balanza cuadra. Si algo no coincide el resultado es un acta de diferencias que no se puede
firmar: se corrige en CONTPAQi y se carga de nuevo (A52). Si coincide, el contador firma el acta y en la misma
transacción `contabilizar()` publica la póliza de apertura con un documento de cartera por partida, cada uno con su UUID
(V-40: la migración no pierde el UUID). Las partidas sin UUID se identifican por folio y tercero y exigen una nota.

Cuando el CFDI de una partida migrada vuelve a entrar no se provisiona otra vez: el documento ya existe
(`partida_de_apertura`, que consulta `preparacion`). Su cobro sigue el camino de cualquier cobro: reduce el saldo y no
crea venta.
"""
import calendar
import hashlib
import json
import re
import uuid as uuid_
from datetime import date, timedelta
from decimal import Decimal

from django.db.models import Q
from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.esquemas import RFC_RE
from despacho.permisos import puede

from . import catalogo, consultas, terceros
from .contabilidad import (CERO, Rechazo, _decimal_estricto, clave_idempotente, contabilizar, fm, huella_propuesta, linea, nombre_periodo,
                           propuesta)
from .models import ActaApertura, ControlTercero, Cuenta, CuentaFuncion, DocumentoCartera, EquivalenciaExterna, Poliza, Tercero, TerceroRol
from .originales import guardar_original

SISTEMA = "CONTPAQi"
CENT = Decimal("0.01")
TIPOS = {"cxc": "CXC", "cliente": "CXC", "clientes": "CXC", "cobrar": "CXC", "cxp": "CXP", "proveedor": "CXP", "proveedores": "CXP", "pagar": "CXP"}
ROL = {"CXC": "cliente", "CXP": "proveedor"}
NOMBRE_TIPO = {"CXC": "clientes", "CXP": "proveedores"}
SIGNO = {"CXC": 1, "CXP": -1}                              # saldo deudor (+) o acreedor (−) de la cuenta de control
IVA_PENDIENTE = {"CXC": "iva.trasladado.no_cobrado", "CXP": "iva.acreditable.pendiente"}
EN_CURSO = ("borrador", "con_diferencias")
MAX_PARTIDAS = 5000
ENCABEZADOS = {"cuenta": "codigo", "codigo": "codigo", "no. cuenta": "codigo", "numero de cuenta": "codigo", "nombre": "nombre",
               "descripcion": "nombre", "razon social": "nombre", "saldo": "saldo", "saldo final": "saldo", "deudor": "deudor",
               "saldo deudor": "deudor", "saldo final deudor": "deudor", "acreedor": "acreedor", "saldo acreedor": "acreedor",
               "saldo final acreedor": "acreedor", "tipo": "tipo", "rfc": "rfc", "folio": "folio", "serie y folio": "folio", "uuid": "uuid",
               "folio fiscal": "uuid", "fecha": "fecha", "vence": "vence", "vencimiento": "vence", "total": "total", "importe": "total",
               "iva": "iva", "iva pendiente": "iva_pendiente", "iva_pendiente": "iva_pendiente", "metodo": "metodo", "metodo de pago": "metodo",
               "moneda": "moneda"}


class ErrorMigracion(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _texto(v, n=300):
    return " ".join(str(v or "").split())[:n]


def _s(x):
    return f"{Decimal(x):.2f}"


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf8")).hexdigest()


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorMigracion("MIG-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


# ══════════════════════════════════════════════════════════════════════════════ Lectura de lo exportado
def tabla(nombre, contenido):
    """Filas del CSV o Excel exportado, con encabezados reconocidos. Cada fila trae su número (`_fila`)."""
    try:
        filas = catalogo._leer_tabla(nombre, contenido)
    except Exception as e:
        raise ErrorMigracion("MIG-FORMATO", f"«{_texto(nombre, 80)}» no se pudo leer como CSV ni como Excel ({type(e).__name__}).")
    return [{ENCABEZADOS.get(k, k): v for k, v in f.items()} for f in filas]


def _importe(v, donde, vacio=None):
    if v in (None, ""):
        if vacio is None:
            raise ErrorMigracion("MIG-IMPORTE", f"Falta {donde}.")
        return vacio
    d = _decimal_estricto(str(v).replace("$", "").strip())
    if d is None or d != d.quantize(CENT) or abs(d) >= Decimal("100000000000000"):
        raise ErrorMigracion("MIG-IMPORTE", f"Importe inválido en {donde}: «{_texto(v, 40)}». Se escribe con punto decimal y dos decimales.")
    return d.quantize(CENT)


def _fecha(v, donde, obligatoria=True):
    v = str(v or "").strip()[:10]
    if not v:
        if obligatoria:
            raise ErrorMigracion("MIG-FECHA", f"Falta {donde}.")
        return None
    for patron in (r"(?P<a>\d{4})-(?P<m>\d{2})-(?P<d>\d{2})", r"(?P<d>\d{2})/(?P<m>\d{2})/(?P<a>\d{4})"):
        m = re.fullmatch(patron, v)
        if m:
            try:
                return date(int(m["a"]), int(m["m"]), int(m["d"]))
            except ValueError:
                break
    raise ErrorMigracion("MIG-FECHA", f"Fecha inválida en {donde}: «{v}» (AAAA-MM-DD o DD/MM/AAAA).")


def leer_balanza(nombre, contenido):
    """Balanza exportada: cuenta, nombre y saldo final (una columna con signo, o deudor y acreedor). Saldo deudor positivo."""
    filas = tabla(nombre, contenido)
    if not filas:
        raise ErrorMigracion("MIG-FORMATO", "La balanza está vacía.")
    columnas = set(filas[0])
    if "codigo" not in columnas or not ({"saldo"} <= columnas or {"deudor", "acreedor"} <= columnas):
        raise ErrorMigracion("MIG-FORMATO", "La balanza trae las columnas cuenta, nombre y saldo final (o saldo deudor y saldo acreedor).")
    out, vistos = [], set()
    for f in filas:
        externo = _texto(f.get("codigo"), 40)
        if not externo:
            continue
        donde = f"la fila {f['_fila']} de la balanza ({externo})"
        if "saldo" in columnas:
            saldo = _importe(f.get("saldo"), donde, CERO)
        else:
            d, a = _importe(f.get("deudor"), donde, CERO), _importe(f.get("acreedor"), donde, CERO)
            if d < 0 or a < 0 or (d and a):
                raise ErrorMigracion("MIG-IMPORTE", f"En {donde} el saldo va en una sola columna, deudor o acreedor, sin signo.")
            saldo = d - a
        if externo in vistos:
            raise ErrorMigracion("MIG-FORMATO", f"La cuenta {externo} viene repetida en la balanza (fila {f['_fila']}).")
        vistos.add(externo)
        out.append(dict(fila=f["_fila"], externo=externo, nombre=_texto(f.get("nombre"), 120), saldo=saldo))
    return out


def leer_partidas(nombre, contenido, corte=None, con_importes=True):
    """Partidas abiertas por CFDI: tipo, RFC, nombre, folio, UUID, fecha, total, saldo e IVA. Devuelve (partidas, rechazos).

    Una fila mal formada no entra y se explica; el resto sigue. `con_importes=False` lee la relación mensual del paralelo,
    que sólo necesita tipo, RFC, folio, UUID y saldo.
    """
    filas = tabla(nombre, contenido)
    necesarias = {"tipo", "rfc", "folio", "saldo"} | ({"total", "fecha"} if con_importes else set())
    if filas and not necesarias <= set(filas[0]):
        raise ErrorMigracion("MIG-FORMATO", "La relación de partidas trae las columnas tipo, RFC, nombre, folio, UUID, fecha, total, saldo, "
                                            "IVA e IVA pendiente." if con_importes else
                             "La relación de documentos trae las columnas tipo, RFC, folio, UUID y saldo.")
    if len(filas) > MAX_PARTIDAS:
        raise ErrorMigracion("MIG-FORMATO", f"La relación trae {len(filas)} partidas: se cargan hasta {MAX_PARTIDAS} por archivo.")
    out, rechazos = [], []
    for f in filas:
        donde = f"la fila {f['_fila']}"
        try:
            tipo = TIPOS.get(catalogo._sin_acentos(f.get("tipo")))
            if tipo is None:
                raise ErrorMigracion("MIG-TIPO", f"En {donde} el tipo es cliente (CXC) o proveedor (CXP), no «{_texto(f.get('tipo'), 30)}».")
            rfc = re.sub(r"[\s\-]", "", str(f.get("rfc") or "")).upper()
            if not RFC_RE.match(rfc):
                raise ErrorMigracion("MIG-RFC", f"En {donde} el RFC «{rfc}» no tiene formato válido.")
            folio = _texto(f.get("folio"), 60)
            if not folio:
                raise ErrorMigracion("MIG-FOLIO", f"En {donde} falta el folio del documento.")
            crudo = str(f.get("uuid") or "").strip()
            try:
                uuid = str(uuid_.UUID(crudo)) if crudo else None
            except ValueError:
                raise ErrorMigracion("MIG-UUID", f"En {donde} el UUID «{_texto(crudo, 40)}» no es un folio fiscal válido.")
            moneda = str(f.get("moneda") or "MXN").strip().upper() or "MXN"
            if moneda != "MXN" and con_importes:
                raise ErrorMigracion("MIG-MONEDA", f"En {donde} la partida {folio} está en {_texto(f.get('moneda'), 5)}: la apertura migra "
                                                   "partidas en pesos; las de moneda extranjera las captura el contador aparte.")
            if not re.fullmatch(r"[A-Z]{3}", moneda):
                raise ErrorMigracion("MIG-MONEDA", f"En {donde} la moneda de {folio} es una clave de tres letras (MXN, USD…), no "
                                                   f"«{_texto(f.get('moneda'), 5)}».")
            saldo = _importe(f.get("saldo"), f"el saldo de {folio} ({donde})")
            p = dict(fila=f["_fila"], tipo=tipo, rfc=rfc, nombre=_texto(f.get("nombre"), 160), folio=folio, uuid=uuid, saldo=_s(saldo))
            if not con_importes:
                p["moneda"] = moneda                    # el paralelo compara las partidas en moneda extranjera en sus unidades
            if con_importes:
                total = _importe(f.get("total"), f"el total de {folio} ({donde})")
                iva = _importe(f.get("iva"), f"el IVA de {folio}", CERO)
                if total <= 0 or saldo <= 0 or saldo > total:
                    raise ErrorMigracion("MIG-SALDO", f"En {donde} el saldo de {folio} ({fm(saldo)}) debe ser mayor que cero y no exceder su "
                                                      f"total ({fm(total)}): una partida abierta tiene saldo.")
                if f.get("iva_pendiente") in (None, ""):
                    if saldo != total and iva:
                        raise ErrorMigracion("MIG-IVA", f"En {donde} falta el IVA pendiente de {folio}: con cobros parciales no se supone.")
                    iva_pendiente = iva
                else:
                    iva_pendiente = _importe(f.get("iva_pendiente"), f"el IVA pendiente de {folio}")
                if iva < 0 or iva > total or iva_pendiente < 0 or iva_pendiente > iva or iva_pendiente > saldo:
                    raise ErrorMigracion("MIG-IVA", f"En {donde} el IVA de {folio} no es válido: va de cero a su total y el pendiente no "
                                                    "excede al IVA ni al saldo.")
                fecha = _fecha(f.get("fecha"), f"la fecha de {folio} ({donde})")
                vence = _fecha(f.get("vence"), f"el vencimiento de {folio}", obligatoria=False)
                if vence is not None and vence < fecha:
                    raise ErrorMigracion("MIG-FECHA", f"En {donde} {folio} vence el {vence:%d/%m/%Y}, antes de su fecha ({fecha:%d/%m/%Y}).")
                if corte is not None and fecha > corte:
                    raise ErrorMigracion("MIG-FECHA", f"En {donde} {folio} es del {fecha:%d/%m/%Y}, posterior al corte ({corte:%d/%m/%Y}).")
                metodo = str(f.get("metodo") or "").strip().upper() or None
                if metodo not in (None, "PUE", "PPD"):
                    raise ErrorMigracion("MIG-METODO", f"En {donde} el método de pago de {folio} es PUE o PPD.")
                if not p["nombre"]:
                    raise ErrorMigracion("MIG-NOMBRE", f"En {donde} falta el nombre o razón social de {rfc}.")
                p.update(total=_s(total), iva=_s(iva), iva_pendiente=_s(iva_pendiente), fecha=fecha.isoformat(),
                         vence=vence.isoformat() if vence else None, metodo=metodo)
            out.append(p)
        except ErrorMigracion as e:
            rechazos.append(dict(clase="partida", fila=f["_fila"], codigo=e.codigo, texto=e.mensaje))
    return out, rechazos


# ══════════════════════════════════════════════════════════════════════════════ Equivalencia de cuentas
def controles():
    """Cuentas de control de cartera en pesos: {código: tipo de documento}."""
    por_rol = {v: k for k, v in ROL.items()}
    return {c.cuenta_padre_id: por_rol[c.rol] for c in ControlTercero.objects.filter(rol__in=list(por_rol), moneda="MXN")}


def cuenta_de(externo, equivalencias=None):
    """La cuenta del catálogo que corresponde a un código de CONTPAQi: por equivalencia registrada o por la misma máscara."""
    if equivalencias is None:
        equivalencias = dict(EquivalenciaExterna.objects.filter(sistema=SISTEMA).values_list("codigo_externo", "cuenta_id"))
    if externo in equivalencias:
        return equivalencias[externo]
    try:
        return catalogo.normalizar_codigo(externo)
    except catalogo.ErrorCatalogo:
        return None


def controles_todos():
    """Todas las cuentas de control de terceros (cualquier rol y moneda): el nivel al que se compara una balanza ajena."""
    return {c.cuenta_padre_id: c.rol for c in ControlTercero.objects.all()}


def mapear(filas, comparar=False):
    """Lleva la balanza de CONTPAQi al catálogo de la empresa.

    Devuelve (saldos por cuenta afectable, saldo por cuenta de control, problemas, ignoradas). Lo que cuelga de una cuenta
    de control de terceros se acumula en ella: allá las subcuentas por cliente no son las de aquí; la partida es el detalle.

    `comparar=True` es el paralelo mensual: no abre nada, sólo compara saldos en pesos. Ahí toda cuenta de control (clientes,
    proveedores, anticipos, moneda extranjera) se acumula en su cuenta padre y las cuentas en otra moneda o inactivas entran
    a la comparación con su saldo, en vez de explicarse con las reglas de la apertura.
    """
    equivalencias = dict(EquivalenciaExterna.objects.filter(sistema=SISTEMA).values_list("codigo_externo", "cuenta_id"))
    ctl = controles_todos() if comparar else controles()
    prefijos = {consultas.prefijo(c): c for c in ctl}
    otros_controles = {} if comparar else {consultas.prefijo(c.cuenta_padre_id): c.rol
                                           for c in ControlTercero.objects.exclude(cuenta_padre_id__in=list(ctl))}
    cuentas = {c.codigo: c for c in Cuenta.objects.all()}
    moneda = actual().empresa.moneda_registro
    saldos, hijos, propio, problemas, ignoradas = {}, {}, {}, [], 0
    for f in filas:
        codigo = cuenta_de(f["externo"], equivalencias)
        control = next((c for p, c in prefijos.items() if codigo and codigo.startswith(p)), None)
        if control is not None:
            if codigo == control:
                propio[control] = f["saldo"]
            else:
                hijos[control] = hijos.get(control, CERO) + f["saldo"]
            continue
        cta = cuentas.get(codigo)
        if cta is None:
            if f["saldo"]:
                problemas.append(dict(clase="cuenta", fila=f["fila"], codigo="MIG-CUENTA",
                                      texto=f"La cuenta {f['externo']} «{f['nombre']}» de CONTPAQi (saldo {fm(f['saldo'])}) no tiene "
                                            "equivalencia en el catálogo: " + ("regístrala para poder compararla." if comparar else
                                                                               "impórtala o créala antes de la apertura.")))
            continue
        if not cta.afectable:
            ignoradas += 1                              # acumulativa: su saldo es la suma de sus subcuentas, que vienen aparte
            continue
        if not f["saldo"]:
            continue
        rol_ajeno = next((r for p, r in otros_controles.items() if codigo.startswith(p)), None)
        if comparar:
            saldos[codigo] = saldos.get(codigo, CERO) + f["saldo"]
        elif cta.moneda != moneda:
            problemas.append(dict(clase="cuenta", fila=f["fila"], codigo="MIG-MONEDA",
                                  texto=f"La cuenta {codigo} se lleva en {cta.moneda}: su saldo inicial ({fm(f['saldo'])} en pesos) necesita "
                                        "unidades y tipo de cambio; lo captura el contador aparte."))
        elif cta.estado != "activa":
            problemas.append(dict(clase="cuenta", fila=f["fila"], codigo="MIG-CUENTA", texto=f"La cuenta {codigo} está inactiva en el catálogo."))
        elif rol_ajeno == "anticipo_cliente":
            problemas.append(dict(clase="cuenta", fila=f["fila"], codigo="MIG-ANTICIPO",
                                  texto=f"La cuenta {codigo} trae anticipos de clientes abiertos ({fm(f['saldo'])}): cada anticipo es un "
                                        "documento con saldo; se migran aparte."))
        else:
            saldos[codigo] = saldos.get(codigo, CERO) + f["saldo"]
    control_saldos = {}
    for c in ctl:
        if c in propio and c in hijos and propio[c] != hijos[c]:
            problemas.append(dict(clase="control", codigo="MIG-SUMA",
                                  texto=f"En la balanza, {c} trae {fm(propio[c])} y sus subcuentas suman {fm(hijos[c])}."))
        control_saldos[c] = propio.get(c, hijos.get(c, CERO))
    return saldos, control_saldos, problemas, ignoradas


# ══════════════════════════════════════════════════════════════════════════════ Conciliación (A52)
def conciliar(balanza, partidas, rechazos):
    """Σ partidas = saldo de control, al centavo. Devuelve (renglones de conciliación, diferencias, resumen, saldos)."""
    saldos, control_saldos, problemas, ignoradas = mapear(balanza)
    diferencias = list(rechazos) + problemas
    ctl = controles()
    funciones = dict(CuentaFuncion.objects.filter(funcion__in=list(IVA_PENDIENTE.values())).values_list("funcion", "cuenta_id"))
    # Partidas repetidas o que ya están en la cartera
    por_uuid, por_folio = {}, {}
    for p in partidas:
        if p["uuid"]:
            por_uuid.setdefault(p["uuid"], []).append(p)
        por_folio.setdefault((p["tipo"], p["rfc"], p["folio"]), []).append(p)
    for u, ps in por_uuid.items():
        if len(ps) > 1:
            diferencias.append(dict(clase="partida", codigo="MIG-REPETIDA", fila=ps[1]["fila"],
                                    texto=f"El UUID {u} viene {len(ps)} veces (filas {', '.join(str(x['fila']) for x in ps)})."))
    for (tipo, rfc, folio), ps in por_folio.items():
        if len(ps) > 1:
            diferencias.append(dict(clase="partida", codigo="MIG-REPETIDA", fila=ps[1]["fila"],
                                    texto=f"El folio {folio} de {rfc} viene {len(ps)} veces en {NOMBRE_TIPO[tipo]}."))
    if por_uuid:
        for d in DocumentoCartera.objects.filter(uuid_cfdi__in=list(por_uuid)).select_related("poliza"):
            diferencias.append(dict(clase="partida", codigo="MIG-EXISTE", fila=por_uuid[str(d.uuid_cfdi)][0]["fila"],
                                    texto=f"{d.folio} ({d.uuid_cfdi}) ya está en la cartera con la póliza {d.poliza.folio}: no se migra dos veces."))
    renglones = []
    for cuenta, tipo in sorted(ctl.items()):
        suyas = [p for p in partidas if p["tipo"] == tipo]
        suma = sum((Decimal(p["saldo"]) for p in suyas), CERO)
        en_balanza = control_saldos.get(cuenta, CERO) * SIGNO[tipo]
        renglones.append(dict(control=f"Cartera de {NOMBRE_TIPO[tipo]}", tipo=tipo, cuenta=cuenta, balanza=_s(en_balanza), partidas=_s(suma),
                              n=len(suyas), diferencia=_s(en_balanza - suma), cuadra=en_balanza == suma))
        iva = sum((Decimal(p["iva_pendiente"]) for p in suyas), CERO)
        cta_iva = funciones.get(IVA_PENDIENTE[tipo])
        if cta_iva is None:
            if iva:
                diferencias.append(dict(clase="control", codigo="MIG-FUNCION",
                                        texto=f"Falta la cuenta de función «{IVA_PENDIENTE[tipo]}»: la define el contador."))
            continue
        en_iva = saldos.get(cta_iva, CERO) * -SIGNO[tipo]            # IVA trasladado no cobrado es acreedor; el pendiente de pago, deudor
        renglones.append(dict(control=f"IVA pendiente de {NOMBRE_TIPO[tipo]}", tipo=tipo, cuenta=cta_iva, balanza=_s(en_iva), partidas=_s(iva),
                              n=sum(1 for p in suyas if Decimal(p["iva_pendiente"])), diferencia=_s(en_iva - iva), cuadra=en_iva == iva))
    for r in renglones:
        if not r["cuadra"]:
            diferencias.append(dict(clase="control", codigo="MIG-CONTROL",
                                    texto=f"{r['control']} ({r['cuenta']}): la balanza trae {fm(r['balanza'])} y las partidas suman "
                                          f"{fm(r['partidas'])} (diferencia {fm(r['diferencia'])})."))
    deudor = sum((s for s in saldos.values() if s > 0), CERO) + sum((max(s, CERO) for s in control_saldos.values()), CERO)
    acreedor = -sum((s for s in saldos.values() if s < 0), CERO) - sum((min(s, CERO) for s in control_saldos.values()), CERO)
    if deudor != acreedor:
        diferencias.append(dict(clase="balanza", codigo="MIG-CUADRE",
                                texto=f"La balanza cargada no cuadra: saldos deudores {fm(deudor)}, acreedores {fm(acreedor)} "
                                      f"(diferencia {fm(deudor - acreedor)})."))
    if not saldos and not partidas:
        diferencias.append(dict(clase="balanza", codigo="MIG-VACIA", texto="La balanza no trae ningún saldo que cargar."))
    resumen = dict(cuentas=len(saldos), acumulativas=ignoradas, partidas=len(partidas), deudor=_s(deudor), acreedor=_s(acreedor),
                   sin_uuid=sum(1 for p in partidas if not p["uuid"]),
                   por_tipo={t: dict(n=sum(1 for p in partidas if p["tipo"] == t),
                                     saldo=_s(sum((Decimal(p["saldo"]) for p in partidas if p["tipo"] == t), CERO))) for t in ROL})
    return renglones, diferencias, resumen, saldos


# ══════════════════════════════════════════════════════════════════════════════ Consulta
def acta_firmada():
    return ActaApertura.objects.filter(estado="firmada").select_related("poliza").first()


def acta_en_curso():
    return ActaApertura.objects.filter(estado__in=EN_CURSO).first()


def actas():
    return list(ActaApertura.objects.select_related("poliza", "fuente_balanza", "fuente_partidas").defer("balanza", "partidas"))


def apertura_en_libros():
    """La póliza de apertura vigente de la empresa (sin contrapartida), venga de un acta o de la captura del contador."""
    return Poliza.objects.filter(tipo="apertura", contrapartida__isnull=True, revierte_a__isnull=True).first()


def integra(acta):
    """El acta guardada sigue siendo la que se cargó."""
    return _huella(acta.fecha_corte, acta.periodo_inicio, acta.balanza, acta.partidas, acta.conciliacion, acta.diferencias) == acta.hash


def _huella(corte, inicio, balanza, partidas, conciliacion, diferencias):
    return _h(dict(fecha_corte=str(corte), periodo_inicio=inicio, balanza=balanza, partidas=partidas, conciliacion=conciliacion,
                   diferencias=diferencias))


def partida_de_apertura(doc):
    """M17 · «CFDI de una partida de apertura vuelve a entrar → no se provisiona de nuevo: ya existe el documento».

    Devuelve el documento de cartera que la apertura ya trajo para este comprobante: por UUID; si la partida se migró sin
    UUID, por folio, tercero y total (así consta en el acta). None si el comprobante no es una partida migrada.
    """
    if doc.tipo != "I" or doc.rol not in ("emitido", "recibido"):
        return None
    q = DocumentoCartera.objects.filter(tipo="CXC" if doc.rol == "emitido" else "CXP", poliza__tipo="apertura",
                                        poliza__contrapartida__isnull=True)
    filtro = Q(uuid_cfdi=doc.uuid)
    if doc.tercero_id:
        filtro |= Q(uuid_cfdi__isnull=True, tercero_id=doc.tercero_id, folio=doc.referencia, total=doc.total)
    return q.filter(filtro).select_related("poliza").order_by("uuid_cfdi").first()


# ══════════════════════════════════════════════════════════════════════════════ Cargar (prepara; no mueve saldos)
@transaccion_empresa
def cargar(nombre_balanza, contenido_balanza, nombre_partidas, contenido_partidas, fecha_corte):
    """Carga la balanza y las partidas abiertas exportadas de CONTPAQi y deja el acta de apertura (o el acta de diferencias).

    No mueve ningún saldo: prepara lo que el contador firma. Cargar de nuevo sustituye el acta en curso.
    """
    ctx = actual()
    _exigir("cargar_migracion", "Tu función consulta: lo exportado de CONTPAQi lo carga el auxiliar o el contador.")
    if not isinstance(fecha_corte, date) or fecha_corte.day != calendar.monthrange(fecha_corte.year, fecha_corte.month)[1]:
        raise ErrorMigracion("MIG-CORTE", "La fecha de corte es el último día del mes anterior al inicio en el sistema (por ejemplo 30/11/2026).")
    inicio = (fecha_corte + timedelta(days=1)).strftime("%Y-%m")
    en_libros = apertura_en_libros()
    if en_libros is not None:
        raise ErrorMigracion("MIG-APERTURA", f"La empresa ya tiene apertura ({en_libros.folio}): los ajustes a saldos iniciales los hace el "
                                             "contador con una póliza; no se carga otra apertura.")
    if not contenido_balanza or not contenido_partidas:
        raise ErrorMigracion("MIG-FORMATO", "La apertura necesita los dos archivos: la balanza y la relación de partidas abiertas.")
    balanza = leer_balanza(nombre_balanza, contenido_balanza)
    partidas, rechazos = leer_partidas(nombre_partidas, contenido_partidas, corte=fecha_corte)
    f_balanza, _ = guardar_original(nombre_balanza, contenido_balanza, origen="contpaqi_balanza")
    f_partidas, _ = guardar_original(nombre_partidas, contenido_partidas, origen="contpaqi_partidas")
    renglones, diferencias, resumen, saldos = conciliar(balanza, partidas, rechazos)
    filas_balanza = [dict(externo=f["externo"], nombre=f["nombre"], saldo=_s(f["saldo"])) for f in balanza]
    resumen["lineas"] = {c: _s(s) for c, s in sorted(saldos.items())}
    ActaApertura.objects.filter(estado__in=EN_CURSO).update(estado="sustituida")
    ActaApertura.objects.filter(estado="firmada").update(estado="sustituida")          # su póliza ya se revirtió (ver arriba)
    version = (ActaApertura.objects.order_by("-version").values_list("version", flat=True).first() or 0) + 1
    acta = ActaApertura.objects.create(
        version=version, estado="con_diferencias" if diferencias else "borrador", fecha_corte=fecha_corte, periodo_inicio=inicio,
        balanza=filas_balanza, partidas=partidas, conciliacion=renglones, diferencias=diferencias, resumen=resumen,
        sin_uuid=resumen["sin_uuid"], fuente_balanza=f_balanza, fuente_partidas=f_partidas,
        hash=_huella(fecha_corte, inicio, filas_balanza, partidas, renglones, diferencias), cargada_por=ctx.nombre_usuario,
        cargada_en=timezone.now())
    registrar("APERTURA_CARGADA", {"acta": acta.version, "estado": acta.estado, "corte": str(fecha_corte), "inicio": inicio,
                                   "balanza": f_balanza.huella, "partidas": f_partidas.huella, "n_partidas": len(partidas),
                                   "sin_uuid": acta.sin_uuid, "diferencias": len(diferencias), "huella": acta.hash,
                                   "conciliacion": [[r["cuenta"], r["balanza"], r["partidas"], r["cuadra"]] for r in renglones]})
    return acta


# ══════════════════════════════════════════════════════════════════════════════ Firmar (una decisión del contador)
def _tercero_de(p):
    """El expediente del tercero de la partida, con su rol y su subcuenta. Si no existe, se da de alta con los datos de CONTPAQi."""
    rol = ROL[p["tipo"]]
    if terceros.es_generico(p["rfc"]):
        t = Tercero.objects.filter(rfc=p["rfc"], nombre__iexact=p["nombre"]).first()
    else:
        t = Tercero.objects.filter(rfc=p["rfc"]).first()
    if t is None:
        t = terceros.alta_tercero(rfc=p["rfc"], nombre=p["nombre"], roles=(rol,))
    tr = TerceroRol.objects.filter(tercero=t, rol=rol, moneda="MXN").first() or terceros.confirmar_tercero(t, rol)
    if t.estado == "propuesto":
        terceros.cambiar_estado_tercero(t, "activo")
    return t, tr.subcuenta_id


def lineas_de(acta):
    """Saldos por cuenta afectable que la balanza del acta da con el catálogo y las equivalencias de hoy (sólo lee)."""
    filas = [dict(fila=i, externo=f["externo"], nombre=f["nombre"], saldo=Decimal(f["saldo"])) for i, f in enumerate(acta.balanza, 1)]
    saldos = mapear(filas)[0]
    return {c: _s(s) for c, s in sorted(saldos.items())}


def propuesta_de(acta):
    """La póliza de apertura que dice el acta: un renglón por cuenta con saldo y uno por partida, con su documento de cartera.
    Da de alta los terceros que falten (por eso sólo se llama al firmar)."""
    lineas, altas, cache = [], [], {}
    for cuenta, saldo in acta.resumen["lineas"].items():
        s = Decimal(saldo)
        lineas.append(linea(cuenta, debe=_s(s)) if s > 0 else linea(cuenta, haber=_s(-s)))
    for p in acta.partidas:
        llave = (p["tipo"], p["rfc"], p["nombre"].lower() if terceros.es_generico(p["rfc"]) else "")
        if llave not in cache:
            cache[llave] = _tercero_de(p)
        t, subcuenta = cache[llave]
        lado = "debe" if p["tipo"] == "CXC" else "haber"
        lineas.append(linea(subcuenta, documento=p["folio"], **{lado: p["saldo"]}))
        altas.append(dict(tipo=p["tipo"], folio=p["folio"], tercero_id=t.id, cuenta=subcuenta, total=p["total"], insoluto=p["saldo"],
                          iva=p["iva"], iva_pendiente=p["iva_pendiente"], fecha=p["fecha"], vence=p["vence"], metodo=p["metodo"],
                          uuid_cfdi=p["uuid"]))
    lineas.sort(key=lambda l: (0 if Decimal(str(l.get("debe") or 0)) > 0 else 1, l["cuenta"], l.get("documento") or ""))
    return propuesta("apertura", acta.fecha_corte.isoformat(),
                     f"Saldos iniciales al {acta.fecha_corte:%d/%m/%Y} migrados de CONTPAQi (acta de apertura v{acta.version})",
                     ("APERTURA", acta.periodo_inicio, 1, f"Apertura {nombre_periodo(acta.periodo_inicio)}"), lineas,
                     evidencia=f"Acta de apertura v{acta.version} · balanza {acta.fuente_balanza.huella[:12]}… · partidas "
                               f"{acta.fuente_partidas.huella[:12]}… · huella {acta.hash[:12]}…",
                     altas=altas, fuente_id=acta.fuente_balanza_id)


@transaccion_empresa
def firmar(acta_id, huella_vista, nota_sin_uuid=""):
    """El contador firma el acta: `contabilizar()` publica la apertura y cada partida nace como documento con su UUID.

    Todo o nada: si la póliza se rechaza, o si después de publicarla no están las partidas completas con su UUID (V-40),
    no queda ni la póliza ni la firma.
    """
    ctx = actual()
    _exigir("firmar_apertura", "El acta de apertura la firma el contador.")
    acta = ActaApertura.objects.select_for_update(of=("self",)).select_related("fuente_balanza", "fuente_partidas").filter(pk=acta_id).first()
    if acta is None:
        raise ErrorMigracion("MIG-ACTA", "El acta no existe en esta empresa.")
    if acta.estado == "con_diferencias":
        raise ErrorMigracion("MIG-DIFERENCIAS", f"El acta v{acta.version} es un acta de diferencias ({len(acta.diferencias)}): no se firma. "
                                                "Se corrige en CONTPAQi o en el catálogo y se carga de nuevo (A52).")
    if acta.estado != "borrador":
        raise ErrorMigracion("MIG-ACTA", f"El acta v{acta.version} está «{acta.estado}»: ya no se firma.")
    if not integra(acta) or str(huella_vista or "") != acta.hash:
        raise ErrorMigracion("MIG-HUELLA", "El acta cambió desde que la abriste: recarga la pantalla y revisa lo que firmas.")
    # M2 · las líneas de la póliza salen del catálogo y de las equivalencias de HOY: si cambiaron desde la carga, lo que el
    # contador vio en pantalla ya no es lo que se publicaría.
    if lineas_de(acta) != acta.resumen.get("lineas"):
        raise ErrorMigracion("MIG-HUELLA", "El catálogo o las equivalencias cambiaron desde que se cargó el acta: las líneas de la apertura "
                                           "ya no son las que se muestran. Carga de nuevo los archivos y revisa lo que firmas.")
    if ctx.periodo != acta.periodo_inicio:
        raise ErrorMigracion("MIG-PERIODO", f"La apertura al {acta.fecha_corte:%d/%m/%Y} se firma trabajando en {nombre_periodo(acta.periodo_inicio)}, "
                                            "el primer periodo en el sistema.")
    nota = _texto(nota_sin_uuid, 500)
    if acta.sin_uuid and len(nota) < 10:
        raise ErrorMigracion("MIG-SIN-UUID", f"El acta trae {acta.sin_uuid} partida(s) sin UUID: se identifican por folio y tercero y el contador "
                                             "deja constancia de por qué no lo tienen (M17).")
    try:
        p = propuesta_de(acta)
    except terceros.ErrorTercero as e:
        raise ErrorMigracion("MIG-TERCERO", f"Un tercero de las partidas no se pudo dar de alta o confirmar: {e.codigo} · {e.mensaje} "
                                            "Corrígelo en «Terceros» y firma de nuevo.")
    try:
        r = contabilizar(p, clave_idem=clave_idempotente(ctx.rfc, "APERTURA", acta.periodo_inicio, f"acta{acta.version}"),
                         huella_vista=huella_propuesta(p), rfc_ruta=ctx.rfc, periodo=acta.periodo_inicio)
    except Rechazo as e:
        raise ErrorMigracion("MIG-POLIZA", f"La póliza de apertura no pasó: {e.codigo} · {e.mensaje} {e.accion}".strip())
    # V-40 · «Apertura por UUID = balanza de CONTPAQi»: se comprueba sobre lo que quedó escrito, no sobre lo que se envió.
    nacidos = list(DocumentoCartera.objects.filter(poliza_id=r.poliza_id))
    esperados = sorted((p_["tipo"], p_["folio"], p_["uuid"] or "", p_["saldo"]) for p_ in acta.partidas)
    escritos = sorted((d.tipo, d.folio, str(d.uuid_cfdi or ""), _s(d.insoluto)) for d in nacidos)
    if esperados != escritos:
        raise ErrorMigracion("MIG-V40", f"La apertura dejó {len(nacidos)} documentos y el acta trae {len(acta.partidas)} partidas, o alguno "
                                        "perdió su UUID o su saldo: no se firma.")
    for c in acta.conciliacion:
        if c["control"].startswith("Cartera"):
            mayor = consultas.saldo(c["cuenta"], hasta=acta.fecha_corte) * SIGNO[c["tipo"]]
            if _s(mayor) != c["balanza"]:
                raise ErrorMigracion("MIG-V40", f"{c['cuenta']} quedó en {fm(mayor)} y la balanza de CONTPAQi trae {fm(c['balanza'])}: no se firma.")
    ActaApertura.objects.filter(pk=acta.pk).update(estado="firmada", firmada_por=ctx.nombre_usuario, firmada_en=timezone.now(),
                                                   nota_sin_uuid=nota, poliza_id=r.poliza_id)
    # Un CFDI de estas partidas que ya hubiera entrado no se provisiona: su propuesta viva se detiene (M17).
    from . import preparacion
    from .models import Propuesta
    uuids = [p_["uuid"] for p_ in acta.partidas if p_["uuid"]]
    detenidas = 0
    for v in Propuesta.objects.filter(evento_tipo="PROVISION", evento_origen__in=uuids, estado__in=preparacion.VIVAS):
        detenidas += bool(preparacion.detener(v, f"Partida de apertura: {v.referencia} ya existe en la cartera con la póliza {r.folio} (M17)."))
    registrar("APERTURA_FIRMADA", {"acta": acta.version, "poliza": r.folio, "partidas": len(nacidos), "con_uuid": len(uuids),
                                   "sin_uuid": acta.sin_uuid, "nota_sin_uuid": nota, "huella": acta.hash, "propuestas_detenidas": detenidas})
    acta.refresh_from_db()
    return acta


def csv_ejemplo(clase):
    """Encabezados que se esperan de cada archivo (se muestran en pantalla y se descargan como plantilla)."""
    if clase == "balanza":
        return "cuenta,nombre,saldo deudor,saldo acreedor\r\n"
    if clase == "documentos":
        return "tipo,rfc,nombre,folio,uuid,saldo\r\n"
    return "tipo,rfc,nombre,folio,uuid,fecha,vence,total,saldo,iva,iva pendiente,metodo\r\n"
