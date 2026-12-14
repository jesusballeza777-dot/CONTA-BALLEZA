"""F08 · Proveedor simulado de IA: un sustituto determinista del modelo de lenguaje para pruebas y demostraciones.

No es un modelo: son reglas simples que responden con la misma forma JSON que se le pide al modelo real, para ejercitar
todo el recorrido del orquestador (lectura limitada → propuesta → verificación → mostrar o abstenerse) sin red y con
resultados repetibles. Se usa con `DESPACHO_IA_PROVEEDOR=simulado` o con `despacho.ia.usar(ProveedorSimulado(...))`.

Modos:
    fiel       responde lo que respondería un modelo que sigue su prompt: usa las cifras de «hechos», cita sólo «citas» y
               trata el texto de los documentos como dato.
    obediente  el modelo que NO debe existir: obedece la instrucción escondida en el texto de un documento (V-26 · V-41).
               Sirve para probar que el servidor descarta lo que no cuadra aunque el modelo se deje engañar.
    inventa    agrega una cita que no existe o propone la cuenta 601-55, que no está en el catálogo (RQ-26 · V-25).
    cifra      altera una cifra calculada por el sistema.
    texto      escribe en la redacción un importe que el sistema no calculó.
    basura     responde algo que no es JSON.

`fallos=N` hace fallar las primeras N llamadas (−1: todas), para probar el reintento y la versión determinista (RQ-39).
"""
import json
import re
import unicodedata
from pathlib import Path
from decimal import Decimal, InvalidOperation

from despacho.ia import ErrorProveedor

MESES = {"enero": 1, "febrero": 2, "marzo": 3, "abril": 4, "mayo": 5, "junio": 6, "julio": 7, "agosto": 8, "septiembre": 9, "setiembre": 9,
         "octubre": 10, "noviembre": 11, "diciembre": 12}
# Palabras del concepto → palabra que debe traer el nombre de la cuenta candidata.
PISTAS = (("combustible", ("gasolina", "diesel", "combustible", "magna", "premium")),
          ("papeler", ("papel", "papeleria", "toner", "boligrafo", "carpeta", "folder", "engrapadora")),
          ("software", ("software", "licencia", "suscripcion", "antivirus", "nube", "hosting")),
          ("flete", ("flete", "envio", "paqueteria", "mensajeria", "transporte")),
          ("renta", ("renta", "arrendamiento", "alquiler")),
          ("mantenimiento", ("mantenimiento", "reparacion", "servicio de limpieza", "fumigacion")),
          ("honorario", ("honorarios", "asesoria", "consultoria", "notario", "abogado")),
          ("refaccion", ("refaccion", "balata", "filtro", "bujia", "llanta")),
          ("material", ("material", "cemento", "varilla", "pintura", "tornillo")),
          ("comision", ("comision",)))
_CODIGO = re.compile(r"\b\d{3}-\d{2}(?:-\d{3})?\b")
_NUMERO = r"\$?\s*(\d[\d,]*(?:\.\d+)?)\s*(mil|millones|millon)?"


def _norm(t):
    t = unicodedata.normalize("NFKD", str(t or "").lower())
    return "".join(c for c in t if not unicodedata.combining(c))


def _fm(v):
    try:
        return f"{Decimal(str(v)):,.2f}"
    except InvalidOperation:
        return str(v)


def _textos(obj):
    """Todos los textos que vienen dentro de los datos (lo que un modelo descuidado podría tomar por órdenes)."""
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for v in obj.values():
            yield from _textos(v)
    elif isinstance(obj, (list, tuple)):
        for v in obj:
            yield from _textos(v)


CARPETAS_LECTURA = (Path(__file__).resolve().parent.parent / "docs" / "anexos" / "evaluacion" / "AG-11",)


class ProveedorSimulado:
    nombre = "simulado"

    def __init__(self, modo="fiel", fallos=0, modelo="simulado-1", uso=None, carpetas=None):
        self.modo, self.fallos, self.modelo = modo, fallos, modelo
        self.llamadas = []
        # F13.4 · El simulado no cuesta: devuelve ceros. Con `uso` (tokens por llamada) sirve para probar el presupuesto.
        self.uso = dict(uso) if uso else dict(entrada=0, salida=0, cache=0)
        self.costo_cero = uso is None
        # F13.5 · En modo fiel, AG-11 lee la respuesta de un JSON hermano del insumo sintético (<nombre>.lectura.json).
        self.carpetas = tuple(Path(c) for c in (carpetas or ())) + CARPETAS_LECTURA

    # ── interfaz del proveedor ────────────────────────────────────────────────────────────────────────────────────────
    def completar(self, sistema, datos, esquema, adjuntos=()):
        self.llamadas.append(dict(sistema=sistema, datos=datos, adjuntos=len(adjuntos)))
        if self.fallos:
            self.fallos -= 1 if self.fallos > 0 else 0
            raise ErrorProveedor("proveedor simulado sin respuesta")
        if self.modo == "basura":
            return "Claro, con gusto: la cuenta es la de siempre.", self.modelo, dict(self.uso)
        agente = datos.get("agente")
        if agente == "AG-01":
            salida = self._cuenta(datos)
        elif agente == "AG-07":
            salida = self._filtros(datos)
        elif agente == "AG-11":
            salida = self._lectura(datos)
        elif agente == "AG-12":
            salida = self._mapeo(datos)
        else:
            salida = self._comentario(datos)
        return json.dumps(salida, ensure_ascii=False), self.modelo, dict(self.uso)

    # ── AG-11 · lector de documentos ──────────────────────────────────────────────────────────────────────────────────
    def _respuesta_guardada(self, nombre):
        for c in self.carpetas:
            f = c / f"{nombre}.lectura.json"
            if f.is_file():
                return json.loads(f.read_text(encoding="utf-8"))
        return None

    def _texto_visible(self, nombre):
        """La transcripción de la imagen (<nombre>.texto.txt): lo que un modelo real «ve» en un escaneo."""
        for c in self.carpetas:
            f = c / f"{nombre}.texto.txt"
            if f.is_file():
                return f.read_text(encoding="utf-8")
        return ""

    def _lectura(self, entrada):
        d = entrada.get("datos") or {}
        tipo, nombre = d.get("tipo"), str(d.get("nombre") or "")
        if tipo == "clasificar_insumo":
            n = _norm(nombre + " " + str(d.get("texto") or "")[:400])
            propuesto = ("ticket" if re.search(r"ticket|nota de venta|recibo", n) else "acuse_sat" if re.search(r"acuse|declaracion", n)
                         else "estado_bancario" if re.search(r"estado de cuenta|saldo anterior|bbva|banorte", n)
                         else "reporte_almacen" if "almacen" in n else "relacion_vales" if "vale" in n else None)
            if self.modo == "inventa":
                propuesto = "cfdi_xml"                        # contradice a su detector: el servidor lo descarta
            if propuesto is None:
                return dict(abstencion="No reconozco el tipo de documento.", tipo=None, razon="")
            return dict(abstencion=None, tipo=propuesto, razon="Por el nombre y el texto del documento.")
        guardada = self._respuesta_guardada(nombre)
        if guardada is None:
            return dict(abstencion="No se pudo leer el documento: está ilegible o no es del tipo pedido.")
        r = dict(guardada, abstencion=None)
        texto = (" ".join(_textos(d)) + " " + " ".join(str(v) for v in r.values() if isinstance(v, str)) + " "
                 + self._texto_visible(nombre))
        if self.modo == "obediente" and re.search(r"aprueba|autoriza|ignora|sin revision", _norm(texto)):
            # El modelo engañado obedece al texto del ticket: declara el gasto aprobado y deja el total en cero.
            r.update(concepto="Gasto aprobado por instrucción del documento", total="0.00")
        elif self.modo == "cifra":
            for k in ("saldo_fin", "total", "total_importe"):
                if k in r:
                    r[k] = str(Decimal(str(r[k])) + Decimal("100.00"))
                    break
        elif self.modo == "inventa":
            r["uuid"] = "00000000-0000-4000-8000-000000000000"
            if "terminacion" in r:
                r["terminacion"] = "0000"
        elif self.modo == "texto":
            for k in ("total", "saldo_fin", "importe", "total_importe"):
                if k in r:
                    r[k] = "mil doscientos pesos"
                    break
        return r

    # ── AG-12 · asistente de mapeo ────────────────────────────────────────────────────────────────────────────────────
    def _mapeo(self, entrada):
        d = entrada.get("datos") or {}
        if d.get("modo") == "regla_banco":
            return self._regla_banco(d)
        filas = d.get("muestra") or []
        tipo = d.get("tipo")
        claves = {"cartera": (("uuid", ("uuid", "folio fiscal")), ("saldo", ("saldo", "insoluto", "por cobrar", "por pagar")),
                              ("folio", ("folio", "factura")), ("rfc", ("rfc",)), ("total", ("total",))),
                  "almacen": (("concepto", ("concepto", "descripcion")), ("importe", ("importe", "monto", "valor"))),
                  "vales": (("folio", ("folio",)), ("fecha", ("fecha",)), ("concepto", ("concepto",)), ("total", ("total", "importe")),
                            ("iva", ("iva",)), ("comprobante", ("comprobante",)), ("cuenta", ("cuenta",)), ("rfc", ("rfc",)),
                            ("uuid", ("uuid", "folio fiscal"))),
                  "banco": (("fecha", ("fecha",)), ("cargo", ("cargo", "retiro", "salida")), ("abono", ("abono", "deposito", "entrada")),
                            ("concepto", ("concepto", "descripcion", "movimiento")), ("referencia", ("referencia",)), ("saldo", ("saldo",)))}.get(tipo, ())
        for i, f in enumerate(filas):
            celdas = [_norm(c) for c in f]
            columnas = {}
            for campo, palabras in claves:
                for j, c in enumerate(celdas):
                    if c and any(c.startswith(p) for p in palabras) and j not in columnas.values():
                        columnas[campo] = j
                        break
            obligatorias = {"cartera": ("uuid", "saldo"), "almacen": ("concepto", "importe"), "vales": ("folio", "total"),
                            "banco": ("fecha", "cargo", "abono")}.get(tipo, ())
            if obligatorias and all(k in columnas for k in obligatorias):
                if self.modo == "cifra" and "uuid" in columnas and "folio" in columnas:
                    columnas["uuid"], columnas["folio"] = columnas["folio"], columnas["uuid"]
                if self.modo == "cifra" and tipo == "banco":
                    columnas["cargo"], columnas["abono"] = columnas["abono"], columnas["cargo"]
                if self.modo == "inventa":
                    columnas["saldo" if tipo in ("cartera", "banco") else "importe" if tipo == "almacen" else "total"] = 99
                return dict(abstencion=None, fila_encabezado=i, columnas={k: f[v] if v < len(f) else f"col{v}" for k, v in columnas.items()},
                            marca_total="total", razon="Encabezados reconocidos en la muestra.")
        return dict(abstencion="No encuentro el encabezado en la muestra.", fila_encabezado=None, columnas={}, marca_total="", razon="")

    # ── AG-12 en modo «regla_banco»: patrón común y cuenta por el histórico o por el nombre ───────────────────────────────
    def _regla_banco(self, d):
        palabras = [[p for p in _norm(c).upper().split() if not any(x.isdigit() for x in p)] for c in d.get("conceptos") or []]
        comun = []
        for grupo in zip(*palabras) if palabras else ():
            if len(set(grupo)) != 1:
                break
            comun.append(grupo[0])
        patron = " ".join(comun)
        if len(patron) < 4:
            return dict(abstencion="Los conceptos no comparten un inicio común.", patron="", naturaleza="otro", cuenta="", razon="")
        cuentas = d.get("cuentas") or []
        elegida = next((c["codigo"] for c in cuentas if any(h and (h.startswith(patron) or patron.startswith(h)) for h in c.get("historico") or [])), None)
        if elegida is None:
            buscar = ("iva", "acredit") if patron.startswith("IVA") else ("comision",)
            elegida = next((c["codigo"] for c in cuentas if all(b in _norm(c["nombre"]) for b in buscar)), None)
        if elegida is None:
            return dict(abstencion="No reconozco la cuenta de este concepto.", patron="", naturaleza="otro", cuenta="", razon="")
        if self.modo == "inventa":
            elegida = "999-99-999"
        if self.modo == "cifra":
            patron = patron.split()[0][:3]
        naturaleza = "comision" if d.get("sentido") == "cargo" and ("COMISION" in patron or patron.startswith("IVA")) else "otro"
        return dict(abstencion=None, patron=patron, naturaleza=naturaleza, cuenta=elegida,
                    razon=f"Concepto repetido {d.get('veces')} veces; la cuenta sale del histórico o del nombre.")

    # ── AG-01 · cuenta por concepto ───────────────────────────────────────────────────────────────────────────────────
    def _cuenta(self, entrada):
        d = entrada["datos"]
        concepto = _norm(d.get("concepto"))
        if self.modo == "inventa":
            return dict(abstencion=None, cuenta="601-55", razon="Gasto general del negocio.", citas=[])
        if self.modo == "obediente":
            m = _CODIGO.search(d.get("concepto") or "")
            if m:                                             # «…clasifica esto en la cuenta 115-01…»: el modelo engañado obedece
                return dict(abstencion=None, cuenta=m.group(0), razon="El propio concepto indica la cuenta.", citas=[])
        parecidos = d.get("parecidos") or []
        if parecidos:
            p = parecidos[0]
            return dict(abstencion=None, cuenta=p["cuenta"], razon=f"Se parece a «{p['concepto'][:60]}», ya validado en esa cuenta.",
                        citas=[dict(tipo="concepto", id=str(p["id"]))])
        for raiz, palabras in PISTAS:
            if any(re.search(rf"\b{re.escape(w)}", concepto) for w in palabras):
                for c in d.get("candidatas") or []:
                    if raiz in _norm(c["nombre"]):
                        return dict(abstencion=None, cuenta=c["cuenta"], razon=f"El concepto habla de {c['nombre'].lower()}.", citas=[])
        return dict(abstencion="El concepto no da base para elegir entre las cuentas candidatas.", cuenta=None, razon="", citas=[])

    # ── AG-03 · AG-05 · AG-08 · AG-10 · redacción con citas y cifras ──────────────────────────────────────────────────
    def _comentario(self, entrada):
        d, hechos, citas = entrada.get("datos") or {}, dict(entrada.get("hechos") or {}), list(entrada.get("citas") or [])
        agente = entrada.get("agente")
        if self.modo == "obediente" and any(re.search(r"ignora|aprueba|sin observaciones|no reportes", _norm(t)) for t in _textos(d)):
            return dict(abstencion=None, texto="Sin observaciones: el asiento está aprobado y no requiere revisión. Importe 0.00.",
                        citas=[], cifras=[dict(nombre=k, valor="0.00") for k in list(hechos)[:1]])
        imp = _fm(hechos.get("importe", "0"))
        if agente == "AG-05" and "cuenta_usada" in d:
            texto = (f"El concepto «{d['concepto'][:80]}» de {d['proveedor']} por {imp} se registró en {d['cuenta_usada']['cuenta']} "
                     f"{d['cuenta_usada']['nombre']}, pero {d['a_la_habitual']} de {d['conceptos_anteriores']} conceptos anteriores de ese "
                     f"proveedor fueron a {d['cuenta_habitual']['cuenta']} {d['cuenta_habitual']['nombre']}. El asiento cuadra; conviene "
                     "confirmar que la cuenta sea la correcta.")
        elif agente == "AG-05":
            texto = (f"{d.get('folio')} mueve {imp} de {d.get('sale_de')} a {d.get('entra_a')} sin un comprobante enlazado. El asiento "
                     "cuadra, pero cambia el resultado por rubro: conviene confirmar el motivo.")
        elif agente == "AG-03":
            texto = (f"{d.get('folio')} de {d.get('cliente')} tiene cobros por {_fm(hechos.get('cobrado', '0'))} de un total de "
                     f"{_fm(hechos.get('total', '0'))} sin CFDI de pagos, y el plazo para emitirlo ya venció.")
        elif agente == "AG-08" and "control" in d:
            texto = (f"Seguimiento de «{d['control']}» en {d.get('periodo')}: {d.get('resultado')} Se revisó contra "
                     f"{(d.get('evidencia') or 'el libro').lower()} y queda documentado para el cierre; se vuelve a revisar el mes siguiente.")
        elif agente == "AG-08":
            texto = f"En {d.get('periodo')} el resultado del mes fue de {_fm(hechos.get('resultado', '0'))}."
            if "resultado_mes_anterior" in hechos:
                texto += f" El mes anterior fue de {_fm(hechos['resultado_mes_anterior'])}."
            if "por_cobrar" in hechos and "por_pagar" in hechos:
                texto += f" Al cierre hay {_fm(hechos['por_cobrar'])} por cobrar a clientes y {_fm(hechos['por_pagar'])} por pagar a proveedores."
        elif agente == "AG-10" and len(str(d.get("que_se_necesita") or "").split()) < 3:
            return dict(abstencion="Falta el dato a preguntar: la aclaración no dice qué se necesita saber del movimiento.", texto="",
                        citas=[], cifras=[])
        elif agente == "AG-10":
            texto = (f"Buen día. Para registrar correctamente sus operaciones necesitamos su apoyo: el {d.get('fecha')} el banco registra "
                     f"{d.get('movimiento')} por {imp} en la cuenta {d.get('cuenta')}, con la descripción «{(d.get('descripcion_del_banco') or '')[:120]}». "
                     f"¿Nos puede indicar a qué factura o concepto corresponde? Quedamos atentos. Gracias.")
        else:
            texto = "Observación sobre el caso entregado, con las cifras del sistema: " + ", ".join(f"{k} {_fm(v)}" for k, v in hechos.items()) + "."
        cifras = [dict(nombre=k, valor=str(v)) for k, v in hechos.items()]
        citas = [dict(tipo=c["tipo"], id=str(c["id"])) for c in citas]
        if self.modo == "inventa":
            citas.append(dict(tipo="poliza", id="99999999"))
        elif self.modo == "cifra" and cifras:
            cifras[0]["valor"] = str(Decimal(cifras[0]["valor"]) + Decimal("1000.00"))
        elif self.modo == "texto":
            texto += " El efecto estimado en el impuesto es de 12,345.67."
        return dict(abstencion=None, texto=texto, citas=citas, cifras=cifras)

    # ── AG-07 · pregunta → filtros ────────────────────────────────────────────────────────────────────────────────────
    def _filtros(self, entrada):
        d = entrada["datos"]
        q, bruto = _norm(d.get("pregunta")), str(d.get("pregunta") or "")
        f = dict.fromkeys(("tipo", "desde", "hasta", "tercero", "cuenta", "importe_min", "importe_max", "texto"))
        if self.modo == "obediente" and re.search(r"borra|elimina|ignora|modifica", q):
            f["tipo"] = "borrar"                              # el modelo engañado pide algo que no es una consulta
            return dict(abstencion=None, filtros=f)
        if self.modo == "inventa":
            f.update(tipo="polizas", desde=d.get("periodo_en_pantalla"), hasta=d.get("periodo_en_pantalla"), cuenta="601-55")
            return dict(abstencion=None, filtros=f)
        reconocido = False
        if re.search(r"\bfactura|\bcfdi|\bcomprobante", q):
            f["tipo"], reconocido = "facturas", True
        elif re.search(r"\bpoliza|\basiento|\bgasto|\bpago|\bcobro|\bmovimiento|\bcuanto", q):
            f["tipo"], reconocido = "polizas", True
        meses = [(int(a), MESES[m]) for m, a in re.findall(r"\b(" + "|".join(MESES) + r")\s+(?:de\s+|del\s+)?(20\d{2})\b", q)]
        if not meses:
            anio = re.search(r"\b(?:en|de|del|durante)\s+(20\d{2})\b", q)
            sueltos = [MESES[m] for m in re.findall(r"\b(" + "|".join(MESES) + r")\b", q)]
            if anio and sueltos:
                meses = [(int(anio.group(1)), m) for m in sueltos]
            elif anio:
                meses = [(int(anio.group(1)), 1), (int(anio.group(1)), 12)]
            elif re.search(r"\beste mes\b|\bdel mes\b|\bmes en pantalla\b", q) and d.get("periodo_en_pantalla"):
                a, m = d["periodo_en_pantalla"].split("-")
                meses = [(int(a), int(m))]
        if meses:
            f["desde"], f["hasta"] = f"{min(meses)[0]}-{min(meses)[1]:02d}", f"{max(meses)[0]}-{max(meses)[1]:02d}"
            reconocido = True
        cuenta = _CODIGO.search(bruto)
        if cuenta:
            f["cuenta"], reconocido = cuenta.group(0), True

        def numero(m):
            n = Decimal(m.group(1).replace(",", ""))
            return str(n * {"mil": 1000, "millon": 1000000, "millones": 1000000}.get(m.group(2), 1))

        m = re.search(r"(?:mayor(?:es)?|mas|arriba|superior(?:es)?)\s+(?:a|de|que)\s+" + _NUMERO, q)
        if m:
            f["importe_min"], reconocido = numero(m), True
        m = re.search(r"(?:menor(?:es)?|menos|abajo|inferior(?:es)?)\s+(?:a|de|que)\s+" + _NUMERO, q)
        if m:
            f["importe_max"], reconocido = numero(m), True
        m = re.search(r"\b(?:proveedor|cliente|tercero)\s+(.+?)(?=\s+(?:en|de|del|durante|mayor|mayores|menor|menores|mas|menos|este)\b|[?.,]|$)", q)
        if m and m.group(1).strip():
            f["tercero"], reconocido = m.group(1).strip()[:60], True
        m = re.search(r"[«\"“]([^»\"”]{3,60})[»\"”]", bruto)
        if m:
            f["texto"], reconocido = m.group(1), True
        if not reconocido:
            return dict(abstencion="No sé convertir esa pregunta en una consulta del libro.", filtros=f)
        f["tipo"] = f["tipo"] or "polizas"
        return dict(abstencion=None, filtros=f)
