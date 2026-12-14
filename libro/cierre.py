"""F07.1 y F07.4 · Cierre mensual (M13 · B-27 · RQ-40 · V-37) y reapertura (M31 · DEC-40 · A57 · biblia §10.6 y §10.7).

La lista de cierre se calcula del libro cada vez; no se guarda hasta que el contador libera. Cada control cae en una de
cuatro categorías (§10.6):

    integridad   póliza descuadrada, cartera ≠ mayor, aplicación ≠ layout, fuente esencial ausente sin sustento,
                 cuenta relevante sin rubro, activos sin ficha ni declaración → NO se cierra
    fiscal       REP faltante, perfil preliminar → se cierra lo contable; lo fiscal queda «preliminar»
    seguimiento  factura vencida reconocida, cheque en tránsito, aclaración abierta → se cierra y el contador documenta
    aviso        concentración, variación atípica → informativo

«Liberar» congela la balanza con su huella (cierre vN), la lista como estaba y las cifras clave, y cierra el periodo en
la misma transacción. Toda escritura de la empresa toma primero el candado de la bitácora, así que la liberación y una
validación que compite se atienden una tras otra: la que llega después ve el periodo ya cerrado (C03) o la póliza ya
publicada (la huella de la lista cambia y la liberación se detiene).

Lo cerrado no se edita: se reabre con solicitud (evidencia, diferencia esperada, efectos). Una firma si nada salió del
despacho; dos (contador y socio) con declaración presentada, balanza enviada o paquete publicado. El cierre v1 se
conserva; al volver a liberar nace v2 con su tabla de diferencias. La alternativa (§10.7 opción B) es registrar el
documento en el periodo abierto con la póliza rotulada «afectó periodo anterior»: la decisión queda con su motivo.
"""
import hashlib
import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from django.db import connection
from django.utils import timezone

from despacho import reloj
from despacho.bitacora import registrar, transaccion_empresa
from despacho.contexto import actual
from despacho.permisos import puede
from despacho.servicios import perfil_en

from . import activos, bancos, cartera, cobertura, consultas, dolares, estados, parametros, periodos
from .contabilidad import PROPUESTAS_VIVAS, fm, nombre_periodo
from .models import (Aclaracion, Cierre, CuentaBancaria, CuentaFuncion, DocumentoFiscal, DocumentoTardio, EfectoExterno,
                     Entrega, Hallazgo, Paquete, PendienteCierre, Periodo, Poliza, PolizaLinea, PolizaPeriodoAnterior, Propuesta,
                     Reapertura, Rectificacion)

CERO = Decimal("0.00")
CATEGORIAS = {"ok": "Correcto", "integridad": "Bloqueo de integridad", "fiscal": "Pendiente fiscal", "seguimiento": "Seguimiento",
              "aviso": "Aviso"}
ORDEN = {"integridad": 0, "seguimiento": 1, "fiscal": 2, "aviso": 3, "ok": 4}
CLASES_EFECTO = {"declaracion_presentada": "Declaración presentada", "balanza_enviada": "Balanza enviada",
                 "paquete_publicado": "Paquete del dueño publicado"}
CIFRAS = (("resultado", "Resultado del mes"), ("resultado_acumulado", "Resultado acumulado"), ("activo", "Activo"), ("pasivo", "Pasivo"),
          ("capital", "Capital"), ("por_cobrar", "Cuentas por cobrar"), ("por_pagar", "Cuentas por pagar"), ("movimientos", "Movimientos del mes"))
ESTADOS_REAPERTURA = {"solicitada": "Reapertura solicitada", "por_cofirmar": "Autorizada · falta la firma del socio", "reabierta": "Reabierta",
                      "rechazada": "Rechazada", "en_periodo_actual": "Resuelta en el periodo abierto", "cerrada": "Cerrada de nuevo"}


class ErrorCierre(ValueError):
    def __init__(self, codigo, mensaje):
        self.codigo, self.mensaje = codigo, mensaje
        super().__init__(f"{codigo} · {mensaje}")


def _s(x):
    return f"{Decimal(x).quantize(CERO):.2f}"


def _h(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()).hexdigest()


def _texto(v):
    return " ".join(str(v or "").split())


def _lista(nombres, n=4):
    nombres = list(nombres)
    return ", ".join(nombres[:n]) + (f" y {len(nombres) - n} más" if len(nombres) > n else "")


def _exigir(permiso, mensaje):
    if not puede(actual().rol, permiso):
        e = ErrorCierre("CIE-PERMISO", mensaje)
        e.permiso_denegado = {"permiso": permiso}
        raise e


# ══════════════════════════════════════════════════════════════════════════════ Lista de cierre (B-27)
@dataclass
class Control:
    clave: str                              # estable: con ella se documenta
    control: str
    resultado: str
    categoria: str                          # ok | integridad | fiscal | seguimiento | aviso
    evidencia: str = ""                     # de dónde sale la cifra
    liga: str = ""                          # nombre de la ruta donde se atiende
    sustentable: bool = False               # fuente ausente: con sustento documentado deja de bloquear (§10.6)
    documentacion: PendienteCierre | None = None

    @property
    def huella(self):
        return _h([self.clave, self.categoria, self.resultado])

    @property
    def documentado(self):
        return self.documentacion is not None

    @property
    def efectiva(self):
        """La categoría con que cuenta al liberar: una fuente ausente con sustento del contador pasa a seguimiento."""
        if self.categoria == "integridad" and self.sustentable and self.documentado and self.documentacion.evidencia:
            return "seguimiento"
        return self.categoria

    @property
    def bloquea(self):
        return self.efectiva == "integridad"

    @property
    def por_documentar(self):
        return self.efectiva == "seguimiento" and not self.documentado

    @property
    def nombre_categoria(self):
        return CATEGORIAS[self.efectiva]

    def plano(self):
        d = self.documentacion
        return dict(clave=self.clave, control=self.control, resultado=self.resultado, categoria=self.categoria, efectiva=self.efectiva,
                    evidencia=self.evidencia, nota=d.nota if d else "", sustento=d.evidencia if d else "",
                    documentado_por=d.documentado_por if d else "")


@dataclass
class Lista:
    periodo: str
    controles: list
    balanza: dict                           # la balanza como se congelaría
    hash_balanza: str
    cifras: dict
    periodo_estado: str
    cierre: Cierre | None = None            # el cierre vigente, si el periodo está cerrado con liberación
    anterior: Cierre | None = None          # el cierre reabierto que el siguiente sustituirá
    reapertura: Reapertura | None = None    # la solicitud viva
    integro: bool = True                    # cerrado: la balanza congelada sigue siendo la del libro
    avisos: list = field(default_factory=list)

    @property
    def bloqueos(self):
        return [c for c in self.controles if c.bloquea]

    @property
    def por_documentar(self):
        return [c for c in self.controles if c.por_documentar]

    @property
    def fiscales(self):
        return [c for c in self.controles if c.efectiva == "fiscal"]

    @property
    def fiscal(self):
        return "preliminar" if self.fiscales else "sin_pendientes"

    @property
    def liberable(self):
        return self.periodo_estado == "abierto" and not self.bloqueos and not self.por_documentar

    @property
    def estado(self):
        """En preparación → Conciliada → Cerrada (§10.6); con la reapertura: Reapertura solicitada → Reabierta → Cerrada v2."""
        if self.cierre is not None:
            if self.reapertura is not None:
                return ESTADOS_REAPERTURA[self.reapertura.estado]
            return f"Cerrada v{self.cierre.version}"
        if self.periodo_estado != "abierto":
            return "Cerrada sin liberación"
        previo = "Reabierta · " if self.anterior is not None else ""
        return previo + ("Conciliada" if self.liberable else "En preparación")

    @property
    def huella(self):
        """Lo que el contador vio al liberar: cada control con su categoría efectiva, su resultado y la nota con la que se
        documentó (si otra persona la cambia entre que la vio y firma, la huella ya no es la misma), y la balanza."""
        return _h([[c.clave, c.efectiva, c.resultado, c.documentado]
                   + ([c.documentacion.nota, c.documentacion.evidencia] if c.documentacion is not None else [])
                   for c in self.controles] + [self.hash_balanza])

    @property
    def conteo(self):
        out = {k: 0 for k in CATEGORIAS}
        for c in self.controles:
            out[c.efectiva] += 1
        return out


def congelar_balanza(periodo):
    """La balanza del periodo como se congela al liberar: (documento, huella, Balanza). Los nombres no entran a la huella:
    renombrar una cuenta no cambia una cifra."""
    b = consultas.balanza(periodo, 3)
    cuerpo = dict(periodo=periodo, renglones=[[r.codigo, _s(r.inicial), _s(r.debe), _s(r.haber), _s(r.final)] for r in b.renglones],
                  debe=_s(b.debe), haber=_s(b.haber), final_d=_s(b.final_d), final_a=_s(b.final_a))
    return dict(cuerpo, nombres={r.codigo: r.nombre for r in b.renglones}), _h(cuerpo), b


def integro(c):
    """El cierre congelado sigue siendo el libro: recalculada hoy, la balanza del periodo da la misma huella."""
    return congelar_balanza(c.periodo)[1] == c.hash_balanza


def vigente(periodo):
    return Cierre.objects.filter(periodo=periodo, estado="cerrado").first()


def historial(periodo):
    return list(Cierre.objects.filter(periodo=periodo).order_by("version"))


def _presentacion(periodo):
    v = estados.vigente(periodo)
    return v.presentacion if v is not None else estados.presentaciones_permitidas(periodo)[0]


def lista(periodo):
    """La lista de cierre del periodo, calculada del libro en este momento. No escribe."""
    per = Periodo.objects.filter(anio_mes=periodo).first()
    if per is None:
        raise ErrorCierre("CIE-PERIODO", f"El periodo {periodo} no existe en esta empresa.")
    ini, fin = consultas.limites(periodo)
    hoy = reloj.hoy()
    nombre = nombre_periodo(periodo)
    cs = []

    def pon(clave, control, resultado, categoria="ok", **kw):
        cs.append(Control(clave=clave, control=control, resultado=resultado, categoria=categoria, **kw))

    # ── 1 · Balanza: Σ debe = Σ haber, ninguna póliza descuadrada y la caché de saldos fiel a las líneas
    balanza, hash_balanza, b = congelar_balanza(periodo)
    with connection.cursor() as c:
        c.execute("SELECT count(*) FROM poliza WHERE periodo = %s", [periodo])
        n_polizas = c.fetchone()[0]
        c.execute("SELECT p.folio FROM poliza p JOIN poliza_linea l ON l.poliza_id = p.id WHERE p.periodo = %s "
                  "GROUP BY p.id, p.folio HAVING sum(l.debe) <> sum(l.haber) ORDER BY p.folio", [periodo])
        descuadradas = [f[0] for f in c.fetchall()]
    desfasados = [d for d in consultas.verificar_saldos() if d["periodo"] <= periodo]
    if descuadradas or not b.cuadra or desfasados:
        partes = ([f"póliza(s) descuadrada(s): {_lista(descuadradas)}"] if descuadradas else []) + \
                 ([f"cargos {fm(b.debe)} ≠ abonos {fm(b.haber)}"] if not b.cuadra else []) + \
                 ([f"{len(desfasados)} saldo(s) guardado(s) que no coinciden con las líneas"] if desfasados else [])
        pon("balanza", "Balanza", "; ".join(partes).capitalize() + ".", "integridad", evidencia="Balanza de comprobación", liga="balanza")
    elif n_polizas == 0:
        pon("balanza", "Balanza", f"{nombre.capitalize()} no tiene ninguna póliza: «sin movimientos» lo confirma el contador, no el sistema.",
            "seguimiento", evidencia="Diario del periodo", liga="polizas")
    else:
        pon("balanza", "Balanza", f"Cuadra: cargos = abonos = {fm(b.debe)} en {n_polizas} póliza(s); saldos finales {fm(b.final_d)}.",
            evidencia="Balanza de comprobación", liga="balanza")

    # ── 2 · Meses anteriores: los arrastres salen de periodos ya cerrados
    abiertos = [p.anio_mes for p in Periodo.objects.filter(anio_mes__lt=periodo, estado="abierto", solo_apertura=False).order_by("anio_mes")
                if Poliza.objects.filter(periodo=p.anio_mes).exclude(tipo="apertura").exists()]     # el mes de la apertura no se cierra
    if abiertos:
        pon("anteriores", "Meses anteriores", f"{_lista(nombre_periodo(x) for x in abiertos).capitalize()} sigue(n) abierto(s) con pólizas: "
            "los meses se cierran en orden, porque sus saldos son la apertura de éste.", "integridad", liga="cierre")

    # ── 3 · Cartera = mayor (RQ-19)
    control = cartera.verificar_control(fin)
    malos = [x for x in control if not x["coincide"]]
    por_cobrar = sum((x["documentos"] for x in control if x["tipo"] == "CXC"), CERO)
    por_pagar = sum((x["documentos"] for x in control if x["tipo"] == "CXP"), CERO)
    if malos:
        pon("cartera", "Cartera = mayor", "; ".join(f"{x['cuenta']} {x['tercero'].nombre}: mayor {fm(x['mayor'])} ≠ documentos {fm(x['documentos'])} "
                                                     f"(diferencia {fm(x['diferencia'])})" for x in malos[:4]) + ".",
            "integridad", evidencia="Σ saldos por documento contra la subcuenta de control", liga="cartera")
    else:
        pon("cartera", "Cartera = mayor", f"Coincide en {len(control)} subcuenta(s): por cobrar {fm(por_cobrar)}, por pagar {fm(por_pagar)}.",
            evidencia="Σ saldos por documento contra la subcuenta de control", liga="cartera")

    # ── 4 · Aplicación = layout (RQ-29) y rectificaciones sin resolver
    difs = bancos.verificar_layout(periodo)
    rects = list(Rectificacion.objects.filter(estado="pendiente", poliza__periodo=periodo).values_list("mov_id", flat=True))
    if difs or rects:
        partes = difs[:3] + ([f"rectificación pendiente de {_lista(rects)}"] if rects else [])
        pon("layout", "Aplicación = layout", "; ".join(partes) + ".", "integridad", evidencia="Layout confirmado vigente (RQ-29)", liga="bancos")
    else:
        pon("layout", "Aplicación = layout", "Toda aplicación publicada coincide con su renglón del layout vigente.",
            evidencia="Layout confirmado vigente (RQ-29)", liga="bancos")

    # ── 5 · Bancos: fuente, conciliación, tránsito y revisión del contador
    for cb in CuentaBancaria.objects.filter(estado="activa").order_by("cuenta_id"):
        k, etq = f"banco|{cb.cuenta_id}", f"Banco · {cb.alias}"
        co = bancos.conciliar(cb, periodo)
        en_libros = co["libros"] != 0 or PolizaLinea.objects.filter(cuenta_id=cb.cuenta_id, poliza__periodo=periodo).exists()
        if co["saldo_banco"] is None or not co["completo"]:
            if not en_libros and co["saldo_banco"] is None:
                pon(k, etq, "Sin saldo ni movimientos en libros y sin estado del banco.")
                continue
            hasta = f"llega al {co['fecha_banco']:%d/%m/%Y}" if co["fecha_banco"] else "no se ha cargado"
            pon(f"{k}|fuente", etq, f"Falta el estado del banco al {fin:%d/%m/%Y}: {hasta}. Fuente esencial ausente: no se cierra sin "
                "sustento.", "integridad", evidencia="Estados bancarios cargados", liga="bancos", sustentable=True)
            continue
        if co["huecos"]:
            x = co["huecos"][0]
            pon(f"{k}|hueco", etq, f"Falta estado entre el {x['desde']:%d/%m/%Y} y el {x['hasta']:%d/%m/%Y}: diferencia "
                f"{fm(abs(x['diferencia']))} sin renglones que la expliquen.", "integridad", evidencia="Cadena de cortes", liga="bancos",
                sustentable=True)
        sin_aclarar = [x for x in co["sin_poliza"] if x["aclaracion"] is None]
        aclarados = [x for x in co["sin_poliza"] if x["aclaracion"] is not None]
        if sin_aclarar:
            pon(f"{k}|sin_poliza", etq, f"{len(sin_aclarar)} renglón(es) del banco sin póliza ni aclaración por "
                f"{fm(sum((abs(x['falta']) for x in sin_aclarar), CERO))}: {_lista(x['mov'].mov_id for x in sin_aclarar)}.",
                "integridad", evidencia="Renglones del estado sin póliza", liga="bancos")
        if aclarados:
            pon(f"{k}|aclaracion", etq, f"{len(aclarados)} renglón(es) del banco en aclaración por "
                f"{fm(sum((abs(x['falta']) for x in aclarados), CERO))}: {_lista(x['mov'].mov_id for x in aclarados)}.",
                "seguimiento", evidencia="Aclaraciones bancarias abiertas", liga="bancos")
        if co["diferencia"] and not co["sin_poliza"] and not co["huecos"]:
            pon(f"{k}|diferencia", etq, f"La conciliación no cuadra: banco {fm(co['saldo_banco'])} − tránsito ≠ libros {fm(co['libros'])} "
                f"(diferencia {fm(co['diferencia'])}).", "integridad", evidencia="Conciliación bancaria", liga="bancos")
        if co["transito"]:
            pon(f"{k}|transito", etq, f"{len(co['transito'])} partida(s) en tránsito por {fm(sum((x['importe'] for x in co['transito']), CERO))}: "
                + _lista(f"{x['ref']} {fm(x['importe'])} ({x['dias']} día(s))" for x in co["transito"]) + ".",
                "seguimiento", evidencia="Conciliación bancaria", liga="bancos")
        if co["corte"] is not None and co["corte"].clase != "definitivo":
            pon(f"{k}|provisional", etq, f"Sin estado mensual definitivo: conciliada con cortes hasta el {co['fecha_banco']:%d/%m/%Y}.",
                "seguimiento", evidencia="Clase del último corte", liga="bancos")
        if co["cuadra"]:
            if co["revisada"] is not None and co["vigente"]:
                pon(k, etq, f"Conciliada y revisada por {co['revisada'].revisada_por}: banco {fm(co['saldo_banco'])} − cheques "
                    f"{fm(co['cheques'])} + depósitos {fm(co['depositos'])} = libros {fm(co['libros'])}.", evidencia="Conciliación revisada",
                    liga="bancos")
            else:
                pon(f"{k}|revision", etq, f"La conciliación cuadra (libros {fm(co['libros'])}) y el contador no la ha marcado revisada"
                    + (" con estas cifras." if co["revisada"] is not None else "."), "seguimiento", evidencia="Conciliación bancaria", liga="bancos")

    # ── 6 · Cobertura de CFDI por sentido: lo que el SAT reporta y no está, y los días sin metadatos («Sin datos» ≠ cero)
    dias = cobertura.mes(periodo, hoy)
    for sentido, etq in (("emitido", "CFDI emitidos"), ("recibido", "CFDI recibidos")):
        celdas = [getattr(d, sentido) for d in dias]
        faltan = [x for x in celdas if x.faltantes]
        # Día sin metadatos: no llegó nada, o hay XML y no hay con qué probar que estén todos. Que llegue un XML no lo cubre.
        sin_datos = [x for x in celdas if not x.con_metadatos and x.estado in ("sin_datos", "parcial")]
        sobran = [x for x in celdas if x.con_metadatos and x.sobran]
        if faltan:
            pon(f"cobertura|{sentido}|faltantes", etq, f"{sum(x.faltantes for x in faltan)} comprobante(s) que el SAT reporta y no están "
                f"registrados ({_lista(f'{x.fecha:%d/%m}' for x in faltan)}). Fuente esencial ausente: no se cierra sin sustento.",
                "integridad", evidencia="Metadatos del SAT contra XML registrados", liga="cobertura", sustentable=True)
        if sin_datos:
            pon(f"cobertura|{sentido}|sin_datos", etq, f"Sin metadatos del SAT en {len(sin_datos)} día(s) hábil(es) "
                f"({_lista(f'{x.fecha:%d/%m}' for x in sin_datos)}): no se puede afirmar que no falte ningún comprobante.",
                "seguimiento", evidencia="Cobertura por día", liga="cobertura")
        if sobran:
            pon(f"cobertura|{sentido}|sin_metadato", etq, f"{sum(x.sin_metadato for x in sobran)} XML registrado(s) que los metadatos del SAT de su día "
                f"no traen ({_lista(f'{x.fecha:%d/%m}' for x in sobran)}): confirmar su vigencia.",
                "seguimiento", evidencia="Metadatos del SAT contra XML registrados", liga="cobertura")
        if not faltan and not sin_datos and not sobran:
            pon(f"cobertura|{sentido}", etq, "Cobertura completa: los metadatos del SAT cubren el mes y todo lo vigente está registrado.",
                evidencia="Cobertura por día", liga="cobertura")

    # ── 7 · Propuestas del periodo que nadie ha decidido
    vivas = list(Propuesta.objects.filter(estado__in=PROPUESTAS_VIVAS, fecha__range=(ini, fin)).order_by("fecha", "id"))
    if vivas:
        pon("por_validar", "Por validar", f"{len(vivas)} propuesta(s) del periodo sin validar por {fm(sum((p.total for p in vivas), CERO))}: "
            f"{_lista(p.referencia for p in vivas)}. Cerrado el mes, sólo entran con reapertura o en el periodo abierto.",
            "seguimiento", evidencia="Bandeja «Por validar»", liga="bandeja")

    # ── 8 · Estados financieros: rubros, cuadres y emisión
    e = estados.calcular(periodo, _presentacion(periodo))
    for codigo, mensaje in e.bloqueos:
        if codigo == "EST-VACIO":
            continue                                        # ya lo dijo la balanza
        pon(f"estados|{codigo}", "Estados financieros", mensaje, "seguimiento" if codigo == "EST-COSTO" else "integridad",
            evidencia="Mapa de rubros y cuadres de los estados", liga="estados")
    emision = estados.vigente(periodo)
    if e.emisible:
        if emision is None:
            pon("estados|emision", "Estados financieros", "Cuadran y aún no se emiten: el paquete del dueño necesita la emisión del contador.",
                "aviso", evidencia="Visor de estados", liga="estados")
        elif estados.marca(e)["difiere"]:
            pon("estados|emision", "Estados financieros", f"La emisión v{emision.version} ya no coincide con el libro: se sustituye con motivo "
                "antes de entregar el paquete.", "seguimiento", evidencia="Emisión congelada contra el libro", liga="estados")
        else:
            pon("estados|emision", "Estados financieros", f"Emitidos v{emision.version} por {emision.aprobado_por}; coinciden con el libro.",
                evidencia="Emisión congelada", liga="estados")

    # ── 9 · Activos fijos: al corriente o declarados (HZ-19)
    af = activos.estado_para_cierre(periodo)
    pon("activos", "Activos fijos", af["mensaje"], "integridad" if af["estado"] in ("pendiente", "sin_declarar") else "ok",
        evidencia="Fichas, cuotas y declaración del contador", liga="activos")

    # ── 10 · Moneda extranjera: partidas sin valuar al cierre (DEC-37)
    if dolares.moneda_habilitada():
        sin_valuar = [p for p in dolares.partidas(periodo) if p.estado in ("por_validar", "sin_tipo")]
        if sin_valuar:
            pon("valuacion", "Valuación cambiaria", f"{len(sin_valuar)} partida(s) en moneda extranjera sin valuar al {fin:%d/%m/%Y}.",
                "seguimiento", evidencia="Dólares · Valuación", liga="dolares")
        else:
            pon("valuacion", "Valuación cambiaria", "Las partidas en moneda extranjera están valuadas al cierre o no tienen diferencia.",
                evidencia="Dólares · Valuación", liga="dolares")

    # ── 11 · Pendientes fiscales: REP y perfil
    fs_c, fs_p = cartera.filas("CXC", fin), cartera.filas("CXP", fin)
    sin_rep = [f for f in fs_c if f.rep.get("falta")]
    if sin_rep:
        vencidos = [f for f in sin_rep if f.rep.get("vencido")]
        pon("rep", "REP de cobros a plazo", f"{len(sin_rep)} cobro(s) a plazo sin su REP ({len(vencidos)} con el plazo vencido): "
            f"{_lista(f.doc.folio for f in sin_rep)}.", "fiscal", evidencia="Eje fiscal de la cartera", liga="cartera")
    perfil = perfil_en(fin)
    from . import fiscal                                       # F09 · el régimen del ejercicio lo firma el fiscalista (RQ-36)
    if perfil is None or perfil.confirmado_por is None or fiscal.perfil_preliminar(fin):
        que = "no existe" if perfil is None else ("está sin confirmar por el contador" if perfil.confirmado_por is None else "es preliminar")
        pon("perfil", "Perfil fiscal", f"El perfil fiscal vigente al {fin:%d/%m/%Y} {que}: lo fiscal del periodo queda «preliminar» "
            "hasta que se confirme.", "fiscal", evidencia="Perfil de la empresa", liga="inicio")
    # F09 · §10.6: REP discrepante, retención sin constancia y aviso del umbral son pendientes fiscales; no detienen el cierre contable.
    for x in fiscal.pendientes_de_cierre(periodo):
        pon(x["clave"], x["control"], x["resultado"], x["categoria"], evidencia=x["evidencia"], liga=x["liga"])

    # ── 12 · Seguimientos: vencidas, aclaraciones, por identificar, hallazgos, cierre anual
    for tipo, etq, fs in (("CXC", "Facturas por cobrar vencidas", fs_c), ("CXP", "Facturas por pagar vencidas", fs_p)):
        vencidas = [f for f in fs if f.abierto and f.dias_vencido > 0]
        if vencidas:
            pon(f"vencidas|{tipo}", etq, f"{len(vencidas)} documento(s) vencido(s) por {fm(sum((f.saldo for f in vencidas), CERO))}: "
                + _lista(f"{f.doc.folio} {fm(f.saldo)} ({f.dias_vencido} día(s))" for f in vencidas) + ".",
                "seguimiento", evidencia="Antigüedad de saldos", liga="cartera")
    acl = Aclaracion.objects.filter(respuesta__isnull=True).count()
    if acl:
        pon("aclaraciones", "Aclaraciones", f"{acl} aclaración(es) de clasificación sin respuesta.", "seguimiento", evidencia="Bandeja", liga="bandeja")
    f_pi = CuentaFuncion.objects.filter(funcion="deposito.por_identificar").first()
    if f_pi is not None:
        saldo_pi = -consultas.saldo(f_pi.cuenta_id, hasta=fin)
        if saldo_pi:
            pon("por_identificar", "Depósitos por identificar", f"Saldo de {fm(saldo_pi)} en {f_pi.cuenta_id}: depósitos que el cliente aún "
                "no identifica.", "seguimiento", evidencia="Auxiliar de la cuenta", liga="mayor")
    hs = list(Hallazgo.objects.filter(estado__in=("abierto", "confirmado", "resuelto")))
    if hs:
        altos = sum(1 for h in hs if h.severidad == "alta")
        pon("hallazgos", "Hallazgos", f"{len(hs)} hallazgo(s) sin cerrar ({altos} de severidad alta).", "seguimiento",
            evidencia="Informe de inconsistencias", liga="hallazgos")
    if periodo.endswith("-12"):
        traspaso = Poliza.objects.filter(periodo=periodo, tipo="cierre", revierte_a__isnull=True, contrapartida__isnull=True).first()
        if traspaso is None:
            pon("cierre_anual", "Cierre anual", f"Sin póliza de cierre del ejercicio {periodo[:4]} (traspaso del resultado a resultados de "
                "ejercicios anteriores): se hará con reapertura cuando el ejercicio quede definitivo.", "seguimiento",
                evidencia="Pólizas de cierre del ejercicio", liga="polizas")
        else:
            pon("cierre_anual", "Cierre anual", f"Póliza de cierre del ejercicio {traspaso.folio} publicada.", evidencia="Pólizas de cierre",
                liga="polizas")

    # ── 13 · Avisos: concentración, variación atípica y documentos entre periodos
    tope = parametros.entero("cierre.concentracion_aviso", fin)
    total_c = sum((f.saldo for f in fs_c if f.abierto), CERO)
    if tope is not None and total_c:
        por_tercero = {}
        for f in fs_c:
            if f.abierto:
                por_tercero[f.doc.tercero.nombre] = por_tercero.get(f.doc.tercero.nombre, CERO) + f.saldo
        for nombre_t, saldo_t in sorted(por_tercero.items(), key=lambda kv: (-kv[1], kv[0])):
            parte = (saldo_t * 100 / total_c).quantize(Decimal("0.1"))
            if parte > tope:
                pon(f"concentracion|{nombre_t}", "Concentración de cartera", f"{nombre_t} concentra {parte} % de lo por cobrar "
                    f"({fm(saldo_t)} de {fm(total_c)}); el aviso es desde {tope} %.", "aviso", evidencia="Antigüedad de saldos", liga="cartera")
    resultado = Decimal(e.contenido["resultados"]["mes"])
    previo = vigente(consultas.periodo_anterior(periodo))
    variacion = parametros.entero("cierre.variacion_aviso", fin)
    if previo is not None and variacion is not None:
        antes = Decimal(previo.cifras["resultado"])
        if antes and abs((resultado - antes) * 100 / abs(antes)) > variacion:
            pon("variacion", "Variación del resultado", f"El resultado pasó de {fm(antes)} a {fm(resultado)} "
                f"({((resultado - antes) * 100 / abs(antes)).quantize(Decimal('0.1'))} %): variación atípica; el contador la explica.",
                "aviso", evidencia="Cierre del mes anterior", liga="estados")
    for x in PolizaPeriodoAnterior.objects.filter(periodo=periodo).select_related("poliza"):
        pon(f"posterior|{x.poliza.folio}|{x.poliza.ejercicio}", "Registrado en un periodo posterior",
            f"{x.poliza.folio} del {x.poliza.fecha_economica:%d/%m/%Y} afectó a {nombre}: {x.motivo}. Este periodo queda intacto.",
            "aviso", evidencia="Póliza rotulada «afectó periodo anterior»", liga="polizas")
    for x in PolizaPeriodoAnterior.objects.filter(poliza__periodo=periodo).select_related("poliza"):
        pon(f"anterior|{x.poliza.folio}|{x.poliza.ejercicio}", "Afectó periodo anterior",
            f"{x.poliza.folio} corresponde a {nombre_periodo(x.periodo)} (cerrado): {x.motivo}.", "aviso",
            evidencia="Póliza rotulada «afectó periodo anterior»", liga="polizas")

    # ── Documentación vigente: la última de cada control, si su resultado sigue siendo el que el contador documentó
    notas = {}
    for d in PendienteCierre.objects.filter(periodo=periodo).order_by("id"):
        notas[d.clave] = d
    for c in cs:
        d = notas.get(c.clave)
        if d is not None and d.huella == c.huella:
            c.documentacion = d
    cs.sort(key=lambda c: ORDEN[c.efectiva])
    cifras = dict(resultado=e.contenido["resultados"]["mes"], resultado_acumulado=e.contenido["resultados"]["acumulado"],
                  activo=e.contenido["situacion"]["activo"], pasivo=e.contenido["situacion"]["pasivo"], capital=e.contenido["situacion"]["capital"],
                  por_cobrar=_s(por_cobrar), por_pagar=_s(por_pagar), movimientos=_s(b.debe), polizas=n_polizas)
    cierre = vigente(periodo)
    anterior = Cierre.objects.filter(periodo=periodo, estado="reabierto").first()
    viva = Reapertura.objects.filter(periodo=periodo, estado__in=("solicitada", "por_cofirmar", "reabierta")).first()
    return Lista(periodo=periodo, controles=cs, balanza=balanza, hash_balanza=hash_balanza, cifras=cifras, periodo_estado=per.estado,
                 cierre=cierre, anterior=anterior, reapertura=viva, integro=cierre is None or cierre.hash_balanza == hash_balanza)


# ══════════════════════════════════════════════════════════════════════════════ Documentar un seguimiento
@transaccion_empresa
def documentar(periodo, clave, nota, evidencia="", borrador=None):
    """El contador documenta un seguimiento, o da el sustento de una fuente ausente. Queda quién, cuándo y sobre qué resultado.
    F15.11 · `borrador`: el borrador «seguimiento» del que partió la nota; queda aprobado con el texto final en la misma
    transacción (si su verificador de cifras lo rechaza, no se documenta nada)."""
    _exigir("documentar_cierre", "Los seguimientos del cierre los documenta el contador.")
    nota, evidencia = _texto(nota), _texto(evidencia)
    L = lista(periodo)
    if L.periodo_estado != "abierto":
        raise ErrorCierre("CIE-ESTADO", f"{nombre_periodo(periodo).capitalize()} ya no está abierto: lo documentado al cerrar quedó en su cierre.")
    c = next((x for x in L.controles if x.clave == clave), None)
    if c is None or c.categoria == "ok":
        raise ErrorCierre("CIE-DOC", "Ese control no tiene nada que documentar en este momento: recarga la lista.")
    if c.categoria == "integridad" and not c.sustentable:
        raise ErrorCierre("CIE-DOC", f"«{c.control}» es un bloqueo de integridad: no se documenta, se corrige.")
    if not nota:
        raise ErrorCierre("CIE-DOC", "Escribe qué se revisó y por qué se cierra así: la nota queda en el cierre.")
    if c.categoria == "integridad" and not evidencia:
        raise ErrorCierre("CIE-DOC", "Una fuente ausente sólo deja de bloquear con sustento: indica la evidencia (oficio, correo del cliente, acuse).")
    if c.documentacion is not None and (c.documentacion.nota, c.documentacion.evidencia) == (nota, evidencia):
        return c.documentacion                              # misma nota sobre el mismo resultado: 0 efectos
    if borrador:
        from . import borradores
        try:
            borradores.aprobar_seguimiento(borrador, periodo, c, nota)
        except borradores.ErrorBorrador as e:
            raise ErrorCierre(e.codigo, e.mensaje)
    d = PendienteCierre.objects.create(periodo=periodo, clave=clave, categoria=c.categoria, control=c.control, resultado=c.resultado,
                                       huella=c.huella, nota=nota, evidencia=evidencia, documentado_por=actual().nombre_usuario,
                                       documentado_en=timezone.now())
    registrar("CIERRE_DOCUMENTADO", {"periodo": periodo, "clave": clave, "categoria": c.categoria, "resultado": c.resultado, "nota": nota,
                                     "evidencia": evidencia})
    return d


# ══════════════════════════════════════════════════════════════════════════════ Liberar (RQ-40 · V-37)
def _diferencias(antes, ahora):
    """Tabla de diferencias entre dos cierres: cifras clave y cuentas cuyo saldo final cambió."""
    filas = []
    for clave, etiqueta in CIFRAS:
        x, y = Decimal(antes.cifras.get(clave, "0.00")), Decimal(ahora["cifras"].get(clave, "0.00"))
        if x != y:
            filas.append(dict(clase="cifra", concepto=etiqueta, antes=_s(x), ahora=_s(y), diferencia=_s(y - x)))
    a = {r[0]: Decimal(r[4]) for r in antes.balanza["renglones"]}
    n = {r[0]: Decimal(r[4]) for r in ahora["balanza"]["renglones"]}
    nombres = {**antes.balanza.get("nombres", {}), **ahora["balanza"].get("nombres", {})}
    for k in sorted(set(a) | set(n)):
        x, y = a.get(k, CERO), n.get(k, CERO)
        if x != y:
            filas.append(dict(clase="cuenta", concepto=f"{k} {nombres.get(k, '')}".strip(), antes=_s(x), ahora=_s(y), diferencia=_s(y - x)))
    return filas


def liberar(periodo, confirmacion, huella_vista):
    """El contador libera el cierre: congela la balanza con su huella y cierra el periodo. Devuelve el `Cierre`.

    Pide escribir el periodo (B-27) y la huella de la lista que vio. El rechazo queda en la bitácora.
    """
    if not puede(actual().rol, "controlar_periodo"):
        registrar("PERMISO_DENEGADO", {"permiso": "controlar_periodo", "periodo": periodo})
        raise ErrorCierre("CIE-PERMISO", "El cierre lo libera el contador.")
    r = _liberar(periodo, _texto(confirmacion), str(huella_vista or ""))
    if isinstance(r, ErrorCierre):
        registrar("CIERRE_DETENIDO", {"periodo": periodo, "codigo": r.codigo, "mensaje": r.mensaje[:400]})
        raise r
    return r


@transaccion_empresa
def _liberar(periodo, confirmacion, huella_vista):
    ctx = actual()
    # Desde aquí la empresa está reservada: ninguna póliza se publica mientras se calcula la lista y se congela la balanza.
    L = lista(periodo)
    nombre = nombre_periodo(periodo)
    if L.periodo_estado != "abierto":
        return ErrorCierre("CIE-ESTADO", f"{nombre.capitalize()} no está abierto: está {L.periodo_estado}.")
    if confirmacion != periodo:
        return ErrorCierre("CIE-CONFIRMA", f"Para liberar escribe el periodo tal cual: {periodo}.")
    if L.bloqueos:
        return ErrorCierre("CIE-1", f"{nombre.capitalize()} no se libera: {len(L.bloqueos)} bloqueo(s) de integridad. "
                                    + " · ".join(f"{c.control}: {c.resultado}" for c in L.bloqueos[:3]))
    if L.por_documentar:
        return ErrorCierre("CIE-2", f"{nombre.capitalize()} no se libera: falta documentar {len(L.por_documentar)} seguimiento(s) "
                                    f"({_lista(c.control for c in L.por_documentar)}).")
    if huella_vista != L.huella:
        return ErrorCierre("CIE-HUELLA", "La lista de cierre cambió desde que la viste: revísala de nuevo antes de liberar.")
    previa = L.anterior
    reap = Reapertura.objects.select_for_update().filter(periodo=periodo, estado="reabierta").first()
    if previa is not None and reap is None:
        return ErrorCierre("CIE-ESTADO", f"{nombre.capitalize()} se reabrió sin solicitud registrada: no se puede sustituir su cierre.")
    nuevo = dict(cifras=L.cifras, balanza=L.balanza)
    c = Cierre.objects.create(
        periodo=periodo, version=(previa.version + 1) if previa else 1, hash_balanza=L.hash_balanza, balanza=L.balanza,
        lista=[x.plano() for x in L.controles], cifras=L.cifras, fiscal=L.fiscal, diferencias=_diferencias(previa, nuevo) if previa else [],
        motivo=reap.motivo if reap else "", sustituye=previa, cerrado_por=ctx.nombre_usuario, cerrado_en=timezone.now())
    if previa is not None:
        Cierre.objects.filter(pk=previa.pk).update(estado="sustituido")
        Reapertura.objects.filter(pk=reap.pk).update(estado="cerrada", cierre_nuevo=c)
    periodos.cerrar_periodo(periodo, f"Cierre v{c.version} liberado con la balanza {L.hash_balanza[:12]}"
                            + (f" (sustituye a v{previa.version}: {reap.motivo})" if previa else ""))
    registrar("CIERRE_LIBERADO", {"periodo": periodo, "version": c.version, "hash_balanza": L.hash_balanza, "fiscal": L.fiscal,
                                  "cifras": L.cifras, "seguimientos": sum(1 for x in L.controles if x.efectiva == "seguimiento"),
                                  "pendientes_fiscales": len(L.fiscales), "sustituye": previa.version if previa else None,
                                  "diferencias": len(c.diferencias)})
    return c


# ══════════════════════════════════════════════════════════════════════════════ Efectos externos (M31)
def efectos_externos(periodo):
    """Lo que ya salió del despacho con las cifras del periodo: con cualquiera, reabrir pide la firma del socio (DEC-40)."""
    out = [dict(clase=e.clase, nombre=CLASES_EFECTO[e.clase], referencia=e.referencia, fecha=e.fecha.isoformat(), por=e.registrado_por)
           for e in EfectoExterno.objects.filter(periodo=periodo)]
    for en in Entrega.objects.filter(paquete__periodo=periodo).select_related("paquete").order_by("id"):
        out.append(dict(clase="paquete_publicado", nombre=CLASES_EFECTO["paquete_publicado"],
                        referencia=f"Paquete v{en.paquete.version} a {en.destinatario} ({en.medio})",
                        fecha=timezone.localtime(en.publicada_en).date().isoformat(), por=en.publicada_por))
    return out


def efectos_para_reabrir(periodo):
    """DEC-40 · Lo que ya salió con las cifras del periodo **o con las de un mes posterior cerrado**: reabrir cambia los saldos
    con los que ese mes abrió, así que su declaración, su balanza enviada o su paquete publicado también piden al socio."""
    out = efectos_externos(periodo)
    for x in salidas_posteriores(periodo):
        for e in efectos_externos(x["periodo"]):
            out.append(dict(e, referencia=f"{e['referencia']} · {nombre_periodo(x['periodo'])}", periodo=x["periodo"]))
    return out


def salidas_posteriores(periodo):
    """Cierres vigentes de meses posteriores: su saldo de apertura cambia si este periodo se reabre; su salida se retiene."""
    return [dict(periodo=c.periodo, version=c.version, publicado=Paquete.objects.filter(periodo=c.periodo, estado="publicado").exists())
            for c in Cierre.objects.filter(periodo__gt=periodo, estado="cerrado").order_by("periodo")]


def retenida(periodo):
    """M31 · La salida de un periodo cerrado se retiene mientras un mes anterior esté reabierto o su balanza congelada ya
    no sea la del libro. Devuelve el motivo, o ''."""
    c = vigente(periodo)
    if c is None:
        return f"{nombre_periodo(periodo).capitalize()} no tiene un cierre liberado vigente."
    previo = Reapertura.objects.filter(periodo__lt=periodo, estado="reabierta").order_by("periodo").first()
    if previo is not None:
        return (f"{nombre_periodo(previo.periodo).capitalize()} está reabierto: el saldo de apertura de {nombre_periodo(periodo)} puede "
                "cambiar; su salida se retiene hasta que se vuelva a cerrar.")
    if not integro(c):
        return (f"La balanza de {nombre_periodo(periodo)} ya no es la que se congeló en el cierre v{c.version} (cambió un mes anterior): "
                "su salida se retiene hasta reabrir y volver a liberar.")
    return ""


@transaccion_empresa
def registrar_efecto(periodo, clase, referencia, fecha):
    """Anota que una declaración se presentó o una balanza se envió con las cifras del periodo cerrado."""
    _exigir("registrar_efecto_externo", "La declaración presentada o la balanza enviada las anota el contador o el fiscalista.")
    referencia = _texto(referencia)
    if clase not in ("declaracion_presentada", "balanza_enviada"):
        raise ErrorCierre("CIE-EFE", "Indica si es una declaración presentada o una balanza enviada.")
    if not referencia or not isinstance(fecha, date):
        raise ErrorCierre("CIE-EFE", "Indica la referencia (folio del acuse) y la fecha.")
    if vigente(periodo) is None:
        raise ErrorCierre("CIE-EFE", f"{nombre_periodo(periodo).capitalize()} no tiene un cierre liberado: lo que sale del despacho sale de un "
                                     "periodo cerrado.")
    e, nuevo = EfectoExterno.objects.get_or_create(periodo=periodo, clase=clase, referencia=referencia,
                                                   defaults=dict(fecha=fecha, registrado_por=actual().nombre_usuario, registrado_en=timezone.now()))
    if nuevo:
        registrar("EFECTO_EXTERNO", {"periodo": periodo, "clase": clase, "referencia": referencia, "fecha": fecha.isoformat()})
    return e


# ══════════════════════════════════════════════════════════════════════════════ Reapertura (M31 · DEC-40 · A57)
def reaperturas(periodo=None):
    qs = Reapertura.objects.select_related("cierre", "cierre_nuevo")
    return list(qs.filter(periodo=periodo) if periodo else qs)


def _requiere_socio(efectos):
    return any(e["clase"] in CLASES_EFECTO for e in efectos)


@transaccion_empresa
def solicitar_reapertura(periodo, motivo, evidencia, diferencia_esperada):
    """Quien trabaja el periodo pide reabrirlo: evidencia, diferencia esperada y los efectos que el sistema encuentra."""
    _exigir("solicitar_reapertura", "La reapertura la solicita el auxiliar o el contador de la empresa.")
    motivo, evidencia, diferencia_esperada = _texto(motivo), _texto(evidencia), _texto(diferencia_esperada)
    c = vigente(periodo)
    if c is None:
        raise ErrorCierre("REA-1", f"{nombre_periodo(periodo).capitalize()} no tiene un cierre liberado vigente: no hay qué reabrir.")
    if not motivo or not evidencia or not diferencia_esperada:
        raise ErrorCierre("REA-2", "La solicitud lleva motivo, evidencia (el documento que llegó) y la diferencia esperada en las cifras.")
    if Reapertura.objects.filter(periodo=periodo, estado__in=("solicitada", "por_cofirmar", "reabierta")).exists():
        raise ErrorCierre("REA-3", f"{nombre_periodo(periodo).capitalize()} ya tiene una solicitud de reapertura en curso.")
    efectos = efectos_para_reabrir(periodo)
    ctx = actual()
    r = Reapertura.objects.create(periodo=periodo, cierre=c, motivo=motivo, evidencia=evidencia, diferencia_esperada=diferencia_esperada,
                                  efectos=efectos + [dict(clase="cierre_posterior", nombre="Cierre posterior con saldo de apertura afectado",
                                                          referencia=f"{nombre_periodo(x['periodo'])} v{x['version']}", fecha="", por="")
                                                     for x in salidas_posteriores(periodo)],
                                  requiere_socio=_requiere_socio(efectos), solicitada_por=ctx.nombre_usuario, solicitada_rol=ctx.rol,
                                  solicitada_en=timezone.now())
    registrar("REAPERTURA_SOLICITADA", {"periodo": periodo, "reapertura": r.id, "cierre": c.version, "motivo": motivo, "evidencia": evidencia,
                                        "diferencia_esperada": diferencia_esperada, "efectos": [e["clase"] for e in efectos],
                                        "firmas": 2 if r.requiere_socio else 1})
    return r


def _viva(reapertura_id, estados_):
    r = Reapertura.objects.select_for_update().filter(pk=reapertura_id).first()
    if r is None:
        raise ErrorCierre("REA-4", "Esa solicitud de reapertura no existe en esta empresa.")
    if r.estado not in estados_:
        raise ErrorCierre("REA-4", f"La solicitud de {nombre_periodo(r.periodo)} está «{ESTADOS_REAPERTURA[r.estado].lower()}»: ya no admite ese paso.")
    return r


def _reabrir(r, **firma):
    """Ejecuta la reapertura ya firmada: el cierre anterior queda «reabierto» (se conserva) y el periodo vuelve a abrirse.
    La última firma y el cambio de estado se escriben juntos: la base no acepta «reabierta» sin las firmas que tocan."""
    ahora = timezone.now()
    Reapertura.objects.filter(pk=r.pk).update(estado="reabierta", **firma)
    r.refresh_from_db()
    Cierre.objects.filter(pk=r.cierre_id).update(estado="reabierto", reabierto_en=ahora)
    # Un paquete que no llegó a entregarse deja de estar en curso; el publicado sigue en manos de quien lo recibió
    # hasta que el paquete del cierre nuevo lo sustituya, con aviso.
    Paquete.objects.filter(periodo=r.periodo, estado__in=("borrador", "aprobado")).update(estado="sustituido", sustituido_en=ahora)
    periodos.reabrir_periodo(r.periodo, f"Reapertura {r.id}: {r.motivo}", reapertura=r.id)
    posteriores = salidas_posteriores(r.periodo)
    registrar("REAPERTURA_EJECUTADA", {"periodo": r.periodo, "reapertura": r.id, "cierre_conservado": r.cierre.version,
                                       "firmas": [x for x in (r.autorizada_por, r.cofirmada_por) if x],
                                       "salidas_retenidas": [x["periodo"] for x in posteriores]})
    return r


@transaccion_empresa
def autorizar_reapertura(reapertura_id):
    """El contador autoriza. Sin efecto externo, con su firma basta y el periodo se reabre; con él, queda en espera del socio."""
    _exigir("autorizar_reapertura", "La reapertura la autoriza el contador.")
    r = _viva(reapertura_id, ("solicitada",))
    efectos = efectos_para_reabrir(r.periodo)
    dos = r.requiere_socio or _requiere_socio(efectos)
    firma = dict(autorizada_por=actual().nombre_usuario, autorizada_en=timezone.now(), requiere_socio=dos,
                 efectos=efectos + [e for e in r.efectos if e["clase"] == "cierre_posterior"])
    registrar("REAPERTURA_AUTORIZADA", {"periodo": r.periodo, "reapertura": r.id, "efectos": [e["clase"] for e in efectos],
                                        "espera": "socio" if dos else None})
    if not dos:
        return _reabrir(r, **firma)
    Reapertura.objects.filter(pk=r.pk).update(estado="por_cofirmar", **firma)
    r.refresh_from_db()
    return r


@transaccion_empresa
def cofirmar_reapertura(reapertura_id):
    """DEC-40 · La segunda firma es del socio y de otra persona: con ella el periodo se reabre."""
    _exigir("cofirmar_reapertura", "La segunda firma de una reapertura con efecto externo es del socio.")
    r = _viva(reapertura_id, ("por_cofirmar",))
    ctx = actual()
    if r.autorizada_por == ctx.nombre_usuario:
        raise ErrorCierre("REA-5", "Las dos firmas son de dos personas: quien autorizó no cofirma.")
    registrar("REAPERTURA_COFIRMADA", {"periodo": r.periodo, "reapertura": r.id, "autorizo": r.autorizada_por})
    return _reabrir(r, cofirmada_por=ctx.nombre_usuario, cofirmada_en=timezone.now())


@transaccion_empresa
def rechazar_reapertura(reapertura_id, motivo):
    """El contador (o el socio, si era su firma la que faltaba) rechaza la solicitud con motivo. El periodo sigue cerrado."""
    r = _viva(reapertura_id, ("solicitada", "por_cofirmar"))
    _exigir("cofirmar_reapertura" if r.estado == "por_cofirmar" and not puede(actual().rol, "autorizar_reapertura") else "autorizar_reapertura",
            "La reapertura la rechaza el contador o, si falta su firma, el socio.")
    motivo = _texto(motivo)
    if not motivo:
        raise ErrorCierre("REA-2", "Indica por qué se rechaza: queda en la solicitud.")
    Reapertura.objects.filter(pk=r.pk).update(estado="rechazada", resuelta_por=actual().nombre_usuario, resuelta_en=timezone.now(),
                                              motivo_resolucion=motivo)
    registrar("REAPERTURA_RECHAZADA", {"periodo": r.periodo, "reapertura": r.id, "motivo": motivo})
    r.refresh_from_db()
    return r


# ══════════════════════════════════════════════════════════════════════════════ §10.7 opción B · registrar en el periodo abierto
def _tardio_vencido(t):
    """La fecha decidida cae en un periodo que ya no está abierto: la póliza recibiría C03 y la decisión no serviría."""
    return not Periodo.objects.filter(anio_mes=f"{t.fecha:%Y-%m}", estado="abierto").exists()


def tardios(periodo):
    """Comprobantes con fecha en el periodo (cerrado) que no tienen póliza: llegaron tarde. Cada uno con su propuesta viva."""
    ini, fin = consultas.limites(periodo)
    out = []
    for p in (Propuesta.objects.filter(estado__in=PROPUESTAS_VIVAS, documento__isnull=False, documento__fecha_economica__range=(ini, fin))
              .select_related("documento").order_by("documento__fecha_economica", "id")):
        p.tardio = DocumentoTardio.objects.filter(documento=p.documento).first()
        p.tardio_vencido = p.tardio is not None and _tardio_vencido(p.tardio)
        out.append(p)
    return out


@transaccion_empresa
def registrar_en_periodo_actual(documento_id, fecha, motivo, reapertura_id=None):
    """El contador decide que un comprobante de un periodo cerrado se registre en el periodo abierto (§10.7 opción B).

    El comprobante no cambia; su propuesta se prepara de nuevo con la fecha decidida y el rótulo «afectó periodo anterior»,
    y la valida el contador. El periodo cerrado queda intacto. Si había una solicitud de reapertura, queda resuelta así.
    """
    from . import preparacion
    _exigir("autorizar_reapertura", "Registrar en el periodo abierto un documento de un periodo cerrado lo decide el contador.")
    motivo = _texto(motivo)
    doc = DocumentoFiscal.objects.filter(pk=documento_id).first()
    if doc is None:
        raise ErrorCierre("TAR-1", "Ese comprobante no existe en esta empresa.")
    origen = f"{doc.fecha_economica:%Y-%m}"
    per = Periodo.objects.filter(anio_mes=origen).first()
    if per is None or per.estado != "cerrado":
        raise ErrorCierre("TAR-2", f"{doc.referencia} es de {nombre_periodo(origen)}, que no está cerrado: se valida en su periodo.")
    if not isinstance(fecha, date) or f"{fecha:%Y-%m}" <= origen:
        raise ErrorCierre("TAR-3", f"Indica la fecha de registro, en un periodo posterior a {nombre_periodo(origen)}.")
    destino = Periodo.objects.filter(anio_mes=f"{fecha:%Y-%m}").first()
    if destino is None or destino.estado != "abierto":
        raise ErrorCierre("TAR-3", f"{nombre_periodo(f'{fecha:%Y-%m}').capitalize()} no está abierto: elige una fecha del periodo abierto.")
    if not motivo:
        raise ErrorCierre("TAR-4", "Indica por qué se registra en el periodo abierto y no se reabre: la decisión queda con su motivo.")
    if Propuesta.objects.filter(documento=doc, estado="validada").exists():
        raise ErrorCierre("TAR-5", f"{doc.referencia} ya tiene póliza.")
    previa = DocumentoTardio.objects.select_for_update().filter(documento=doc).first()
    if previa is not None:
        if not _tardio_vencido(previa):
            raise ErrorCierre("TAR-5", f"{doc.referencia} ya tiene la decisión de registrarse en un periodo posterior.")
        # El periodo decidido se cerró antes de validar la póliza: la decisión se mueve al periodo abierto, con su rastro.
        ctx = actual()
        DocumentoTardio.objects.filter(pk=previa.pk).update(fecha=fecha, motivo=motivo, decidido_por=ctx.nombre_usuario,
                                                            decidido_en=timezone.now())
        registrar("DOCUMENTO_TARDIO_MOVIDO", {"documento": doc.referencia, "uuid": str(doc.uuid), "periodo_origen": origen,
                                              "fecha_anterior": previa.fecha.isoformat(), "fecha": fecha.isoformat(), "motivo": motivo,
                                              "decidio_antes": previa.decidido_por})
        t = DocumentoTardio.objects.get(pk=previa.pk)
        t.propuesta = preparacion.preparar(doc)
        return t
    reap = None
    if reapertura_id is not None:
        reap = _viva(reapertura_id, ("solicitada", "por_cofirmar"))
        if reap.periodo != origen:
            raise ErrorCierre("TAR-2", "La solicitud de reapertura es de otro periodo.")
    ctx = actual()
    t = DocumentoTardio.objects.create(documento=doc, periodo=origen, fecha=fecha, motivo=motivo, reapertura=reap,
                                       decidido_por=ctx.nombre_usuario, decidido_en=timezone.now())
    if reap is not None:
        Reapertura.objects.filter(pk=reap.pk).update(estado="en_periodo_actual", resuelta_por=ctx.nombre_usuario, resuelta_en=timezone.now(),
                                                     motivo_resolucion=motivo)
    registrar("DOCUMENTO_TARDIO", {"documento": doc.referencia, "uuid": str(doc.uuid), "periodo_origen": origen, "fecha": fecha.isoformat(),
                                   "motivo": motivo, "reapertura": reap.id if reap else None})
    t.propuesta = preparacion.preparar(doc)
    return t


@transaccion_empresa
def resolver_en_periodo_actual(reapertura_id, motivo):
    """La solicitud se resuelve sin reabrir: el documento se registrará en el periodo abierto (captura directa del contador
    con el rótulo). La decisión queda con su motivo."""
    _exigir("autorizar_reapertura", "Resolver una solicitud en el periodo abierto lo decide el contador.")
    r = _viva(reapertura_id, ("solicitada", "por_cofirmar"))
    motivo = _texto(motivo)
    if not motivo:
        raise ErrorCierre("TAR-4", "Indica por qué se registra en el periodo abierto y no se reabre: la decisión queda con su motivo.")
    Reapertura.objects.filter(pk=r.pk).update(estado="en_periodo_actual", resuelta_por=actual().nombre_usuario, resuelta_en=timezone.now(),
                                              motivo_resolucion=motivo)
    registrar("REAPERTURA_EN_PERIODO_ACTUAL", {"periodo": r.periodo, "reapertura": r.id, "motivo": motivo})
    r.refresh_from_db()
    return r


# ══════════════════════════════════════════════════════════════════════════════ Cierre anual (M13)
def proponer_cierre_anual(ejercicio):
    """Propuesta de la póliza de cierre del ejercicio: cada cuenta de resultados queda en cero contra resultados de
    ejercicios anteriores (304). La valida el contador con `contabilizar()`, fechada el 31 de diciembre. No escribe."""
    from .contabilidad import linea, propuesta
    from .models import Cuenta
    ini, fin = date(ejercicio, 1, 1), date(ejercicio, 12, 31)
    destino = Cuenta.objects.filter(codigo__startswith="304", afectable=True, estado="activa").order_by("codigo").first()
    if destino is None:
        raise ErrorCierre("CIE-ANUAL", "No hay una cuenta afectable de resultados de ejercicios anteriores (304) en el catálogo.")
    with connection.cursor() as c:
        c.execute("SELECT l.cuenta, sum(l.debe - l.haber)::numeric(18,2) FROM poliza_linea l JOIN poliza p ON p.id = l.poliza_id "
                  "JOIN cuenta k ON k.codigo = l.cuenta WHERE k.tipo = 'resultados' AND p.fecha_economica BETWEEN %s AND %s "
                  "GROUP BY l.cuenta HAVING sum(l.debe - l.haber) <> 0 ORDER BY l.cuenta", [ini, fin])
        saldos = c.fetchall()
    if not saldos:
        raise ErrorCierre("CIE-ANUAL", f"Las cuentas de resultados de {ejercicio} ya están en cero: no hay qué traspasar.")
    lineas, neto = [], CERO
    for cuenta, saldo in saldos:
        lineas.append(linea(cuenta, haber=_s(saldo)) if saldo > 0 else linea(cuenta, debe=_s(-saldo)))
        neto += saldo
    if neto:
        lineas.append(linea(destino.codigo, debe=_s(neto)) if neto > 0 else linea(destino.codigo, haber=_s(-neto)))
    return propuesta("cierre", fin.isoformat(), f"Cierre del ejercicio {ejercicio}: traspaso del resultado a {destino.nombre.lower()}",
                     ("CIERRE_ANUAL", str(ejercicio), 1, f"Cierre {ejercicio}"), lineas,
                     evidencia=f"Balanza al 31/12/{ejercicio} y lista de cierre de diciembre")
