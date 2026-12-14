"""make demo-f14 · Las siete P1 (F14 · MA-01, MA-02, MA-04, MA-05, MA-08, MA-09, MA-20), con datos sintéticos.

Refacciones del Centro Norte, enero de 2027, revisado el 05/02/2027, con la IA encendida en observación y el proveedor simulado.

  1 Decisiones: el contador decide en «Parámetros» la ficha ágil y el muestreo (supuestos de la demostración, con fuente y
    vigencia); la evidencia de la confirmación del cliente (pregunta 9) y la tolerancia de redondeo (decisión 10) siguen
    «pendiente» y se ve.
  2 Por validar: los CFDI de enero entran por el buzón y aux_centro los valida ficha por ficha; las fichas iguales a la última
    validada se pliegan. Una compra atípica de un proveedor con historial queda marcada por AG-05 antes de validar: el contador
    ve la marca; el auxiliar no (observación), pero su ficha no se pliega.
  3 Bancos: los estados BBVA tal como salen del banco (BBVA_4471_2201-3101.xlsx incluido) se importan por el buzón; la
    plantilla del layout sale en Excel con candidatos, marca y «confirma» vacía; devuelta con «sí» no aplica nada mientras la
    pregunta 9 esté pendiente (LAY-EVIDENCIA).
  4 Cartera: la relación del cliente en Excel se compara por UUID y deja el borrador del correo de diferencias.
  5 Contador: la pantalla de mapeos, la muestra de la semana (revisión póliza por póliza) y la cédula de BBVA en PDF.
  6 Barreras: una póliza por decisión; sólo dos rutas validan y ninguna recibe una lista.
"""
import io
import logging
import re
from collections import Counter
from datetime import date
from decimal import Decimal

import openpyxl
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from django.urls import get_resolver

from despacho import ia
from libro import buzon, parametros, sintetico
from libro.models import (Aplicacion, BorradorMensaje, ClasificacionLinea, ComparacionExterna, CuentaBancaria, DocumentoCartera,
                          MovimientoBancario, MuestraPoliza, Poliza, Propuesta, SenalPropuesta)

from .demo_f02 import CLAVE
from .demo_f13 import BBVA, HOY, R, RCN, SEMANAS, SIM
from .demo_f13 import Command as DemoF13

VIVAS = ("preparada", "en_revision", "devuelta")
FUENTE = "Decisión de demostración · dato sintético"
DECIDIDAS = (("ficha.agil", "plegada"), ("muestreo.porcentaje", "5"), ("muestreo.criterio", "ponderado"))


class Command(DemoF13):
    help = "Demostración de F14: bancos sin limpieza, plantilla con candidatos, ficha ágil con señales, muestra, cartera desde Excel."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY, DESPACHO_COLA="inmediata", IA_PROVEEDOR="simulado"):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F14 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nNinguna tarea, agente ni plantilla validó, aplicó ni envió nada: cada póliza salió de una decisión individual.")
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027 y deja la IA encendida con el proveedor simulado):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} DESPACHO_IA_PROVEEDOR=simulado make run   (contraseña de todos: {CLAVE})")
        self.stdout.write(f"  1 aux_centro · http://127.0.0.1:8000{R}/bandeja/ : la compra atípica, sin plegar; «Desplegar todo» en las demás.")
        self.stdout.write(f"  2 contador · http://127.0.0.1:8000{R}/bandeja/ : la misma ficha con «⚑ AG-05» y su explicación verificada.")
        self.stdout.write(f"  3 contador · http://127.0.0.1:8000{R}/parametros/ : lo decidido con fuente y vigencia; lo pendiente, a la vista.")
        self.stdout.write(f"  4 contador · http://127.0.0.1:8000{R}/muestreo/ : la muestra de la semana, póliza por póliza.")
        self.stdout.write(f"  5 aux_centro · http://127.0.0.1:8000{R}/bancos/ : «Plantilla en Excel» con candidatos; {R}/borradores/ : el correo.")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── ayudantes
    def validar_vivas(self, c):
        """La persona recorre «Por validar»: abre cada ficha y la valida, una por una. Devuelve (validadas, plegadas, vistas)."""
        hechas, plegadas, vistas, intentadas = 0, 0, {}, set()
        while True:
            with self.en():
                prop = (Propuesta.objects.filter(estado__in=VIVAS, documento__isnull=False).exclude(id__in=intentadas)
                        .order_by("fecha", "id").first())
            if prop is None:
                return hechas, plegadas, vistas
            pid = prop.id
            intentadas.add(pid)
            ficha = c.get(f"{R}/bandeja/", {"p": pid})
            pagina = ficha.content.decode()
            if "bandeja/confirmar-tercero/" in pagina:
                # Tercero nuevo: un clic para confirmarlo con su rol y subcuenta (M03); su propuesta se prepara de nuevo y vuelve a la fila.
                c.post(f"{R}/bandeja/confirmar-tercero/", {"propuesta_id": pid}, follow=True)
                continue
            if 'name="huella_vista"' not in pagina or re.search(r'id="btn_validar"[^>]*disabled', pagina) or prop.pendiente:
                continue                                     # sin clasificar, con faltante o en aclaración: espera a la persona
            plegada = 'class="pliegue"' in pagina
            antes = self.polizas()
            c.post(f"{R}/bandeja/validar/", {"propuesta_id": self.oculto(ficha, "propuesta_id"), "huella_vista": self.oculto(ficha, "huella_vista"),
                                             "abierta": self.oculto(ficha, "abierta")}, follow=True)
            if self.polizas() == antes + 1:
                hechas += 1
                plegadas += plegada
                vistas[pid] = plegada

    @staticmethod
    def plantilla(contenido):
        wb = openpyxl.load_workbook(io.BytesIO(contenido))
        hoja = wb["Aplicaciones"]
        enc = [c.value for c in hoja[2]]
        filas = [dict(zip(enc, (c.value for c in r))) for r in hoja.iter_rows(min_row=3)]
        return wb, enc, filas

    # ───────────────────────────────────────────────────────────────── recorrido
    def recorrido(self):
        self.titulo("0 · Escenario: Refacciones del Centro Norte (RCN), enero de 2027, con la cuenta BBVA ···4471")
        u = self.escenario()
        aux, con, soc = (self.cliente(u[n]) for n in ("aux_centro", "contador", "francisco"))
        with self.en("contador", "contador"):
            cb = CuentaBancaria.objects.get(cuenta_id=BBVA)

        # 1 · Decisiones ─────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("1 · Parámetros: lo que el contador decide y lo que sigue pendiente")
        for clave, valor in DECIDIDAS:
            con.post(f"{R}/parametros/definir/", {"parametro": clave, "valor": valor, "desde": "2027-01-01", "fuente": FUENTE}, follow=True)
        with self.en("contador", "contador"):
            dec = {c: parametros.decision(c, date(2027, 1, 15)) for c, _ in parametros.DECISIONES}
        self.ok(all(dec[c] == v for c, v in DECIDIDAS), "El contador decide en pantalla la ficha ágil y el muestreo, con fuente y vigencia",
                ", ".join(f"{c}={dec[c]}" for c, _ in DECIDIDAS))
        pagina = con.get(f"{R}/parametros/").content.decode()
        pend = [c for c in ("layout.evidencia_confirmacion", "redondeo.tolerancia") if dec[c] == parametros.PENDIENTE
                and re.search(rf'id="decision_{re.escape(c.replace(".", ""))}".*?pendiente', pagina, re.S)]
        self.ok(len(pend) == 2, "Pregunta 9 y decisión 10 siguen «pendiente» y la pantalla lo dice (no se inventan)", ", ".join(pend))
        self.ok(aux.post(f"{R}/parametros/definir/", {"parametro": "ficha.agil", "valor": "completa", "desde": "2027-01-01",
                                                       "fuente": FUENTE}).status_code == 403, "El auxiliar no cambia una decisión del contador")
        ia.encender(u["francisco"], "Piloto F14: señales antes de validar, en observación")
        self.ok(ia.encendida(), "El socio enciende la IA (dos llaves); los agentes nacen en observación")

        # 2 · Por validar ────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("2 · Por validar: ficha ágil y señales antes de validar")
        validadas = plegadas = 0
        vistas = {}
        for a, b, _, _ in SEMANAS:
            for sentido in ("emitido", "recibido"):
                n = f"CFDI_{sentido}s_{a}-{b}.zip"
                self.subir(aux, n, (SIM / "cfdi" / n).read_bytes())
            h, p, v = self.validar_vivas(aux)
            validadas, plegadas = validadas + h, plegadas + p
            vistas.update(v)
        with self.en("contador", "contador"):
            marcadas = set(SenalPropuesta.objects.filter(agente="AG-05", propuesta_id__in=list(vistas)).values_list("propuesta_id", flat=True))
        self.ok(validadas > 0 and plegadas >= 5, "aux_centro valida los CFDI de enero ficha por ficha; las iguales a la última validada se pliegan",
                f"{validadas} validadas · {plegadas} plegadas")
        self.ok(all(not vistas[p] for p in marcadas), "Ninguna ficha con marca de AG-05 se plegó al validarla",
                f"{len(marcadas)} marcada(s) antes de validar en el mes")

        # Un proveedor con historial claro: al menos 5 conceptos validados, 80 % o más a una sola cuenta y nunca a 601-03-000.
        with self.en("contador", "contador"):
            hist = {}
            for rfc, nombre, cuenta in (ClasificacionLinea.objects.filter(propuesta__estado="validada", propuesta__documento__rol="recibido",
                                                                           cuenta__isnull=False)
                                        .values_list("propuesta__documento__emisor_rfc", "propuesta__documento__emisor_nombre", "cuenta_id")):
                hist.setdefault((rfc, nombre), Counter())[cuenta] += 1
        claros = sorted(((sum(c.values()), rfc, nombre) for (rfc, nombre), c in hist.items()
                         if sum(c.values()) >= 5 and max(c.values()) * 5 >= sum(c.values()) * 4 and "601-03-000" not in c), reverse=True)
        n_prov, rfc_prov, nombre_prov = claros[0] if claros else (0, "", "")
        prov = {"documento__emisor_rfc": rfc_prov, "documento__emisor_nombre": nombre_prov, "n": n_prov}
        xml = sintetico.xml_cfdi(uuid=sintetico.uuid_sintetico("demo-f14-compra-atipica"),
                                 emisor=(prov["documento__emisor_rfc"], prov["documento__emisor_nombre"]),
                                 receptor=(RCN, "REFACCIONES DEL CENTRO NORTE"), fecha="2027-01-29T11:00:00", serie="MT", folio="901",
                                 conceptos=[sintetico.concepto("Mantenimiento de instalaciones eléctricas", "3500.00", clave="72102900")])
        self.subir(aux, "MT-901.xml", xml)
        with self.en("contador", "contador"):
            atipica = Propuesta.objects.filter(estado__in=VIVAS, documento__folio="901", documento__serie="MT").first()
            marca = atipica is not None and SenalPropuesta.objects.filter(propuesta=atipica, agente="AG-05").exists()
        self.ok(marca, f"Una compra de {prov['documento__emisor_nombre']} ({prov['n']} conceptos validados) a una cuenta que nunca usó: "
                       "AG-05 la marca antes de validar", atipica.referencia if atipica else "sin propuesta")
        if atipica is not None:
            vc = con.get(f"{R}/bandeja/", {"p": atipica.id}).content.decode()
            va = aux.get(f"{R}/bandeja/", {"p": atipica.id}).content.decode()
            self.ok("⚑ AG-05" in vc and "verificada en el servidor" in vc, "El contador ve la marca con su explicación verificada (RQ-26)")
            self.ok("⚑ AG-05" not in va and 'class="pliegue"' not in va and "Validar esta póliza" in va,
                    "El auxiliar no ve la marca (observación, F08), pero esa ficha no se pliega; el botón dice «Validar esta póliza»")

        # 3 · Bancos ─────────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("3 · Bancos: el estado tal como sale del banco y la plantilla con candidatos")
        procesados, intactos = 0, 0
        for a, b, _, _ in SEMANAS:
            n = f"BBVA_4471_{a}-{b}.xlsx"
            crudo = (SIM / "bancos" / n).read_bytes()
            self.subir(aux, n, crudo)
            i = self.insumo(n)
            if i and i.estado == "en_espera" and i.codigo == "BUZ-CUENTA":
                _, i = self.completar(aux, n, cuenta=BBVA)
            procesados += bool(i and i.estado == "procesado")
            with self.en("contador", "contador"):
                intactos += bool(i and buzon.contenido_de(i) == crudo)
        with self.en("contador", "contador"):
            movs = MovimientoBancario.objects.filter(cuenta_bancaria=cb).count()
        self.ok(procesados == 4, "Los cuatro estados BBVA tal como salen del banco (2201-3101 incluido) se importan por el buzón (MA-01)",
                f"{procesados} de 4 · {movs} movimientos")
        self.ok(intactos == 4, "Cada original queda guardado tal cual, con la huella del archivo crudo")

        r = aux.get(f"{R}/bancos/{cb.id}/plantilla.xlsx")
        wb, enc, filas = self.plantilla(r.content) if r.status_code == 200 else (None, [], [])
        marcas = {}
        for f in filas:
            marcas.setdefault(f["mov_id"], f["marca"])
        conteo = {m: sum(1 for x in marcas.values() if x == m) for m in ("unico", "empate", "sin_candidato")}
        orden = [f["marca"] for f in filas]
        self.ok(wb is not None and wb.sheetnames == ["Aplicaciones", "Instrucciones"] and "confirma" in enc
                and all(not f["confirma"] for f in filas) and orden == sorted(orden, key=("empate", "sin_candidato", "unico").index),
                "La plantilla del layout en Excel: candidato, marca, puntaje y motivo; «confirma» vacía; empates y sin candidato primero",
                ", ".join(f"{k} {v}" for k, v in conteo.items()))
        unico = next((f for f in filas if f["marca"] == "unico"), None)
        self.ok(unico is not None and unico["candidato_folio"] and unico["motivo"], "Cada único dice por qué en palabras",
                f"{unico['mov_id']} → {unico['candidato_folio']}: {str(unico['motivo'])[:70]}" if unico else "")
        if unico is not None:
            hoja = wb["Aplicaciones"]
            col_c, col_a = enc.index("confirma") + 1, enc.index("autor") + 1
            for fila in hoja.iter_rows(min_row=3):
                if fila[0].value == unico["mov_id"]:
                    fila[col_c - 1].value, fila[col_a - 1].value = "sí", "Tesorería del cliente"
                    break
            devuelto = io.BytesIO()
            wb.save(devuelto)
            with self.en("contador", "contador"):
                antes = Aplicacion.objects.count()
            self.subir(aux, "Layout_devuelto_BBVA.xlsx", devuelto.getvalue())
            lay = self.insumo("Layout_devuelto_BBVA.xlsx")
            with self.en("contador", "contador"):
                despues = Aplicacion.objects.count()
            mensaje = " ".join(str(d.get("mensaje", "")) for d in ((lay.resultado or {}).get("detalle", []) if lay else []))
            self.ok(lay is not None and "LAY-EVIDENCIA" in (mensaje + (lay.motivo or "")) and despues == antes,
                    "La plantilla devuelta con «sí»: nada se aplica mientras la pregunta 9 esté pendiente (LAY-EVIDENCIA)",
                    (lay.estado if lay else "") + " · 0 aplicaciones nuevas")

        # 4 · Cartera ────────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("4 · Cartera: la relación del cliente desde su Excel y el borrador del correo")
        with self.en("contador", "contador"):
            abiertos = list(DocumentoCartera.objects.filter(tipo="CXC", insoluto__gt=0, uuid_cfdi__isnull=False).select_related("tercero")
                            .order_by("fecha", "folio"))
        cobrado, ausente = abiertos[0], abiertos[1]
        wbc = openpyxl.Workbook()
        hoja = wbc.active
        hoja.append(["Refacciones del Centro Norte · Cuentas por cobrar al 31/01/2027"])
        hoja.append(["Reporte del sistema administrativo del cliente"])
        hoja.append([])
        hoja.append(["Folio", "Fecha", "RFC", "Nombre", "UUID", "Total", "Saldo al 31/01/2027"])
        total = Decimal("0.00")
        for d in abiertos:
            if d is ausente:
                continue                                     # el cliente aún no la captura
            saldo = Decimal("0.00") if d is cobrado else d.insoluto
            total += saldo
            hoja.append([d.folio, d.fecha, d.tercero.rfc, d.tercero.nombre, str(d.uuid_cfdi), float(d.total), float(saldo)])
        hoja.append(["V-901", date(2027, 1, 31), "XAXX010101000", "CLIENTE DE MOSTRADOR", "", 4640.00, 4640.00])   # sin CFDI todavía
        total += Decimal("4640.00")
        hoja.append(["Total", None, "", "", "", None, float(total)])
        archivo = io.BytesIO()
        wbc.save(archivo)
        aux.post(f"{R}/cartera/clientes/comparar/", {"corte": "2027-01-31",
                                                     "archivo": SimpleUploadedFile("Cuentas_por_cobrar_cliente.xlsx", archivo.getvalue())}, follow=True)
        with self.en("contador", "contador"):
            comp = ComparacionExterna.objects.filter(tipo="CXC").order_by("-id").first()
            difs = {(x.get("folio") or x.get("folio_externo"), x["clase"]) for x in (comp.detalle if comp else []) if x["clase"] != "coincide"}
            bor = BorradorMensaje.objects.filter(tipo="diferencias_cartera").order_by("-id").first()
        esperado = {(cobrado.folio, "importe_distinto"), (ausente.folio, "no_registrada_por_ellos"), ("V-901", "no_registrada_por_nosotros")}
        self.ok(difs == esperado, "La comparación por UUID desde el Excel: cada diferencia con su clase de la biblia (§8.6)",
                "; ".join(f"{f} {c}" for f, c in sorted(difs)))
        self.ok(comp is not None and any("tolerancia pendiente" in str(x.get("rotulo", "")) for x in comp.detalle),
                "El importe distinto se rotula «tolerancia pendiente: decisión 10»: se ve, no se absorbe")
        self.ok(bor is not None and all(f in bor.cuerpo for f, _ in esperado) and bor.estado == "borrador",
                "Queda el borrador del correo de diferencias, por UUID; lo revisa y lo envía una persona", bor.asunto[:80] if bor else "")
        pagina = aux.get(f"{R}/borradores/").content.decode()
        self.ok(bor is not None and f'name="borrador" value="{bor.id}"' in pagina, "El auxiliar lo ve en «Borradores», listo para copiarlo",
                "no sale solo: la capacidad de correo saliente está apagada")

        # 5 · Contador ───────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("5 · Contador: mapeos, muestra de la semana y cédula de BBVA")
        r = con.get(f"{R}/bancos/mapeos/")
        self.ok(r.status_code == 200 and cb.mapeo_clave in r.content.decode(), "La pantalla de mapeos: versiones por clave con su fuente",
                cb.mapeo_clave)
        from libro.tareas_cola import programar_muestreo
        programar_muestreo(date(2027, 2, 1))                 # lunes 07:00: la muestra de la semana anterior
        with self.en("contador", "contador"):
            mps = list(MuestraPoliza.objects.filter(resultado__isnull=True).select_related("muestra", "poliza").order_by("id"))
        self.ok(bool(mps), "La tarea del lunes elige la muestra de la semana (5 % ponderado: terceros nuevos, marcas de AG-05, Wilson bajo)",
                f"{len(mps)} póliza(s) · semana {mps[0].muestra.semana}" if mps else "")
        if mps:
            self.ok(aux.post(f"{R}/muestreo/accion/", {"accion": "revisar", "muestra_poliza": mps[0].id, "resultado": "sin_observacion"})
                    .status_code == 403, "Sólo el contador revisa la muestra")
            for mp in mps:
                con.post(f"{R}/muestreo/accion/", {"accion": "revisar", "muestra_poliza": mp.id, "resultado": "sin_observacion", "nota": ""},
                         follow=True)
            with self.en("contador", "contador"):
                revisadas = MuestraPoliza.objects.filter(resultado="sin_observacion").count()
            self.ok(revisadas == len(mps), "El contador revisa la muestra póliza por póliza («sin observación» o «ajuste»)", f"{revisadas} revisadas")
            programar_muestreo(date(2027, 2, 1))
            with self.en("contador", "contador"):
                self.ok(MuestraPoliza.objects.count() == len(mps), "Repetir la tarea de la semana no cambia la muestra (semilla de la semana y el RFC)")
        r = con.get(f"{R}/reportes/conciliacion/", {"cuenta": cb.id, "formato": "pdf"})
        self.ok(r.status_code == 200 and r.content[:4] == b"%PDF", "La cédula de conciliación de BBVA en PDF, con su huella (MA-08)",
                f"{len(r.content):,} bytes")

        # 6 · Barreras ───────────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("6 · Barreras")
        with self.en("contador", "contador"):
            pol = Poliza.objects.count()
            val = Propuesta.objects.filter(estado="validada").count()
        self.ok(pol == val + 1, "Cada póliza salió de una decisión individual: pólizas = propuestas validadas + la apertura", f"{pol} = {val} + 1")
        raiz = get_resolver()
        nombres = sorted({n for res in [raiz] + [r for _, r in raiz.namespace_dict.values()] for n in res.reverse_dict.keys()
                          if isinstance(n, str) and "validar" in n})
        self.ok(nombres == ["bandeja_validar", "poliza_validar"], "Sólo dos rutas validan y cada una recibe una póliza, nunca una lista",
                ", ".join(nombres))
        r = aux.post(f"{R}/bandeja/validar/", {"propuesta_id": ["1", "2"], "huella_vista": "x"})
        self.ok(r.status_code == 400, "Mandar dos propuestas a la vez se rechaza («Se valida una póliza a la vez»)")
