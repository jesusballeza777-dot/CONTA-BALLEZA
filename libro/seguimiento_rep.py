"""F14.5 · MA-20 · Seguimiento de REP pendientes por tercero (biblia M21 «PPD sin REP» · A10 · DEC-11).

    actualizar(periodo)        → lee el papel de IVA (no lo cambia ni lo congela) y deja un seguimiento por tercero y tipo con
                                 sus documentos, el IVA detenido y el estado: `abierto`, `solicitado` (una persona envió el
                                 recordatorio), `en_disputa` (el REP no coincide con lo aplicado, A10), `recibido` (ya no hay
                                 nada pendiente: llegó el REP) o `cerrado` (decisión del fiscalista, con motivo).
    preparar_recordatorios(…)  → un borrador `rep_pendiente` por seguimiento vivo; lo revisa y lo envía una persona.
    cerrar(…)                  → sólo el fiscalista. Ninguna tarea cierra un seguimiento.

IVA detenido: el IVA pagado a plazo cuyo REP no llega (no se acredita, DEC-11) y el IVA en disputa. El de un cobro a plazo sin
REP ya se causó (art. 1-B LIVA): se sigue para que el cliente emita su REP, pero no está detenido.
"""
from collections import defaultdict
from decimal import Decimal

from django.utils import timezone

from despacho.bitacora import registrar, transaccion_empresa, negacion
from despacho.contexto import actual, candado
from despacho.permisos import puede

from . import borradores, fiscal
from .contabilidad import fm
from .models import BorradorMensaje, SeguimientoRep, Tercero

CERO = Decimal("0.00")
VIVOS = ("abierto", "solicitado", "en_disputa")
ESTADOS = {"abierto": "Abierto", "solicitado": "Solicitado", "recibido": "REP recibido", "en_disputa": "En disputa (A10)",
           "cerrado": "Cerrado por el fiscalista"}


class ErrorSeguimiento(ValueError):
    def __init__(self, codigo, mensaje):
        super().__init__(f"{codigo} · {mensaje}")
        self.codigo, self.mensaje = codigo, mensaje


def _exigir(permiso, mensaje):
    ctx = actual()
    if not puede(ctx.rol, permiso):
        raise negacion(ErrorSeguimiento("SEG-PERMISO", mensaje), {"permiso": permiso})


def _leer(periodo):
    """(grupos, con_datos): los pendientes y si el papel pudo leer el IVA por flujo. Sin las cuentas de IVA del catálogo el
    papel no trae documentos: eso es «sin datos», no «llegó el REP» (auditoría F13–F16)."""
    lista = []
    papel = fiscal.papel_iva(periodo, rep=lista)
    grupos = defaultdict(list)
    for d in lista:
        detenido = d["clase"] == "conflicto" or d["tipo"] == "CXP"
        grupos[(d["tercero_id"], d["tipo"])].append(dict(d, iva_detenido=d["iva"] if detenido else "0.00"))
    con_datos = not any(f["clave"].startswith("funcion|") for f in papel.get("faltantes", []))
    return grupos, con_datos


def pendientes(periodo):
    """{(tercero_id, tipo): [documentos]} tal como los ve el papel de IVA del periodo. No escribe."""
    return _leer(periodo)[0]


@transaccion_empresa
def actualizar(periodo):
    """Abre o refresca un seguimiento por tercero y tipo. Lo que ya no está pendiente queda `recibido`; lo cerrado no cambia."""
    _exigir("seguir_rep", "Tu función consulta: el seguimiento de REP lo llevan el auxiliar o el contador.")
    candado(f"seguimiento_rep|{periodo}")
    ahora = timezone.now()
    grupos, con_datos = _leer(periodo)
    vistos, salida = set(), []
    for (tercero_id, tipo), docs in sorted(grupos.items(), key=lambda kv: (kv[0][1], kv[0][0])):
        iva = sum((Decimal(d["iva_detenido"]) for d in docs), CERO)
        s = SeguimientoRep.objects.select_for_update().filter(tercero_id=tercero_id, tipo=tipo, periodo=periodo).first()
        disputa = any(d["clase"] == "conflicto" for d in docs)
        if s is None:
            s = SeguimientoRep.objects.create(tercero_id=tercero_id, tipo=tipo, periodo=periodo, documentos=docs, iva_detenido=iva,
                                              estado="en_disputa" if disputa else "abierto", abierto_en=ahora, actualizado_en=ahora)
            registrar("SEGUIMIENTO_REP_ABIERTO", {"seguimiento": s.id, "tercero": tercero_id, "tipo": tipo, "periodo": periodo,
                                                  "iva_detenido": str(iva), "documentos": [d["folio"] for d in docs]})
        elif s.estado != "cerrado":
            enviado = s.borrador_id and BorradorMensaje.objects.filter(pk=s.borrador_id, estado="enviado").exists()
            estado = "en_disputa" if disputa else ("solicitado" if enviado or s.estado == "solicitado" else "abierto")
            if (s.documentos, s.iva_detenido, s.estado) != (docs, iva, estado):
                SeguimientoRep.objects.filter(pk=s.pk).update(documentos=docs, iva_detenido=iva, estado=estado, actualizado_en=ahora)
                registrar("SEGUIMIENTO_REP_ACTUALIZADO", {"seguimiento": s.id, "de": s.estado, "a": estado, "iva_detenido": str(iva)})
                s.refresh_from_db()
        vistos.add(s.id)
        salida.append(s)
    # Lo que el papel ya no trae: llegó el REP (o dejó de estar en el flujo del periodo). Es un hecho, no una decisión.
    # Si el papel no pudo leer el IVA por flujo (sin datos), nada pasa a «recibido»: lo que falta se ve.
    if not con_datos:
        return salida
    for s in SeguimientoRep.objects.select_for_update().filter(periodo=periodo, estado__in=VIVOS).exclude(pk__in=vistos):
        SeguimientoRep.objects.filter(pk=s.pk).update(estado="recibido", iva_detenido=CERO, actualizado_en=ahora)
        registrar("SEGUIMIENTO_REP_RECIBIDO", {"seguimiento": s.id, "tercero": s.tercero_id, "periodo": periodo})
        salida.append(SeguimientoRep.objects.get(pk=s.pk))
    return salida


def _texto(s, tercero):
    docs = s.documentos
    cifras, lineas = [], []
    for d in docs:
        aplicado, en_rep = Decimal(d["aplicado"]), Decimal(d["en_rep"])
        if d["clase"] == "conflicto":
            dif = abs(aplicado - en_rep)
            lineas.append(f"- {d['folio']}: aplicado {fm(aplicado)}; el CFDI de pagos ampara {fm(en_rep)} (diferencia {fm(dif)}).")
            cifras += [dict(nombre="aplicado", valor=str(aplicado)), dict(nombre="en_rep", valor=str(en_rep)), dict(nombre="diferencia", valor=str(dif))]
        else:
            lineas.append(f"- {d['folio']}: {'pago' if s.tipo == 'CXP' else 'cobro'} de {fm(aplicado - en_rep)} sin CFDI de pagos.")
            cifras.append(dict(nombre="sin_rep", valor=str(aplicado - en_rep)))
    if s.tipo == "CXP":
        cuerpo = (f"Buen día.\n\nTenemos registrados estos pagos a {tercero.nombre} y no hemos recibido el CFDI de pagos (REP) que los ampara:\n\n"
                  + "\n".join(lineas) + "\n\n¿Nos lo pueden enviar? Sin él, el IVA de esos pagos no se puede acreditar.\n\nGracias.")
    else:
        cuerpo = (f"Buen día.\n\nEstos cobros a {tercero.nombre} no tienen todavía su CFDI de pagos (REP) emitido o no coincide con lo cobrado:\n\n"
                  + "\n".join(lineas) + "\n\n¿Pueden emitirlo o revisarlo con el área que factura?\n\nGracias.")
    return cuerpo, cifras


def preparar_recordatorios(periodo, mes):
    """Un borrador `rep_pendiente` por seguimiento vivo (clave del mes en curso: repetirlo el mismo mes no duplica)."""
    _exigir("seguir_rep", "Tu función consulta: los recordatorios de REP los preparan el auxiliar o el contador.")
    nuevos = []
    for s in SeguimientoRep.objects.filter(periodo=periodo, estado__in=VIVOS).order_by("tipo", "tercero_id"):
        tercero = Tercero.objects.get(pk=s.tercero_id)
        cuerpo, cifras = _texto(s, tercero)
        datos = dict(clave=f"rep_seguimiento|{s.id}|{mes}", asunto=f"CFDI de pagos pendiente · {tercero.nombre} · {periodo}", cuerpo=cuerpo,
                     cifras=cifras, citas=[dict(tipo="seguimiento_rep", id=str(s.id))], periodo=periodo, destinatario="")
        b, nuevo = borradores._guardar(datos, "rep_pendiente")
        if s.borrador_id != b.id:
            _ligar(s.id, b.id)
        if nuevo:
            nuevos.append(b)
    return nuevos


@transaccion_empresa
def _ligar(seguimiento_id, borrador_id):
    SeguimientoRep.objects.filter(pk=seguimiento_id).exclude(estado="cerrado").update(borrador_id=borrador_id, actualizado_en=timezone.now())


@transaccion_empresa
def cerrar(seguimiento_id, motivo):
    """La decisión del fiscalista (por ejemplo, el tercero no emitirá el REP y el IVA se trata como lo firmó). Con motivo."""
    _exigir("cerrar_seguimiento_rep", "El seguimiento de REP lo cierra el fiscalista (o el REP recibido).")
    ctx = actual()
    motivo = " ".join(str(motivo or "").split())[:500]
    if len(motivo) < 10:
        raise ErrorSeguimiento("SEG-MOTIVO", "Escribe el motivo del cierre (qué se decidió y con qué soporte).")
    s = SeguimientoRep.objects.select_for_update().get(pk=seguimiento_id)
    if s.estado in ("cerrado", "recibido"):
        raise ErrorSeguimiento("SEG-ESTADO", f"El seguimiento ya está {ESTADOS[s.estado].lower()}.")
    SeguimientoRep.objects.filter(pk=s.pk).update(estado="cerrado", cerrado_por=ctx.nombre_usuario, cerrado_en=timezone.now(),
                                                  motivo_cierre=motivo, actualizado_en=timezone.now())
    registrar("SEGUIMIENTO_REP_CERRADO", {"seguimiento": s.id, "motivo": motivo, "iva_detenido": str(s.iva_detenido)})
    return SeguimientoRep.objects.get(pk=s.pk)


def lista(periodo=None):
    q = SeguimientoRep.objects.select_related("tercero", "borrador")
    if periodo:
        q = q.filter(periodo=periodo)
    return list(q.order_by("-periodo", "tipo", "tercero__nombre"))
