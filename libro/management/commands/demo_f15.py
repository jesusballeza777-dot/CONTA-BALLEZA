"""make demo-f15 · La ola 2 (F15 · MA-03, MA-07, MA-13, MA-15, MA-21, MA-22, MA-23), con datos sintéticos.

Fecha operativa 05/02/2027, IA encendida en observación con el proveedor simulado (sólo AG-11 lee la foto del ticket).

  1 Escenario: Servicios Norte (MX-01, diciembre), Mantenimiento Industrial Cumbres (Diciembre V4) y Refacciones del Centro
    Norte (enero). aux_centro trabaja en dos empresas: Refacciones del Centro Norte y Servicios Norte.
  2 aux_centro · PUE combinada (DEC-38): el CFDI PUE y su renglón del layout del mismo día dan UNA propuesta; la valida el contador.
  3 aux_centro · la comisión del banco se liga a su CFDI: no se provisiona otra vez y el papel de IVA la reconoce.
  4 aux_centro · caja chica: la relación de vales en Excel por el buzón (un vale por renglón, DEC-34 intacto) y un vale desde la
    foto del ticket que una persona confirma.
  5 aux_centro · «Mi día»: lo pendiente de sus dos empresas, cada una calculada en su esquema.
  6 contador · los seguimientos del cierre con su texto propuesto; los aprueba al documentar.
  7 fiscal · hoja de captura del IVA revisado; un acuse que coincide se registra y otro que no sólo avisa.
  8 contador · el costo de ventas propuesto desde el reporte de almacén y el expediente de papeles en ZIP.
  9 fiscal · el tipo de operación DIOT sugerido para un proveedor, guardado con un clic; sin compras registradas no se sugiere.
"""
import hashlib
import html
import io
import json
import logging
import re
import zipfile
from datetime import date
from decimal import Decimal
from pathlib import Path

import openpyxl
from django.conf import settings
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings

from despacho import ia
from despacho.servicios import asignar
from libro import bancos, borradores, buzon, caja, cierre, costo, declaracion, diot, fiscal, lector, ligas_cfdi, papeles, preparacion
from libro.escenario_mx01 import mx01
from libro.escenario_v4 import diciembre_v4
from libro.ingesta import registrar_cfdi
from libro.models import (AcuseFiscal, Aplicacion, BorradorMensaje, ComprobanteLigado, CuentaBancaria, DocumentoCartera, ExpedientePapeles,
                          FondoCaja, LecturaDocumento, Poliza, Propuesta, Tercero, ValeCaja)
from libro.sintetico import NOMBRES, OPERADORA_SASB, SERVICIOS_REGIO, concepto, estado_csv, uuid_sintetico, xml_cfdi

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, ENE, MIC, RCN, SNO
from .demo_f09 import Command as F09

HOY = "2027-02-05"
M, S, R = f"/e/{MIC}/{DIC}", f"/e/{SNO}/{DIC}", f"/e/{RCN}/{ENE}"
BASE = Path(settings.BASE_DIR)
BANCO_RFC = ("BSN921001AB4", "BANCO SINTETICO DEL NORTE")
DIA = "2026-12-08"
VALES = [("V-01", "2027-01-05", "Papelería para mostrador", "601-07-000", "580.00", "80.00", "CFDI PAP-1201"),
         ("V-02", "2027-01-08", "Gasolina camioneta de reparto", "601-06-000", "928.00", "128.00", "CFDI GAS-88123"),
         ("V-03", "2027-01-12", "Comida con cliente", "601-99-000", "650.00", "0", "SIN COMPROBANTE"),
         ("V-04", "2027-01-15", "Mensajería a cliente", "601-11-000", "348.00", "48.00", "CFDI MSJ-4410"),
         ("V-05", "2027-01-19", "Artículos de limpieza", "601-07-000", "232.00", "32.00", "CFDI LIM-3001"),
         ("V-06", "2027-01-22", "Estacionamiento", "601-99-000", "120.00", "0", "SIN COMPROBANTE"),
         ("V-07", "2027-01-26", "Taxis del personal", "601-99-000", "280.00", "0", "SIN COMPROBANTE"),
         ("V-08", "2027-01-28", "Refacción menor para montacargas", "601-04-000", "406.00", "56.00", "CFDI REF-7781")]


def relacion_vales():
    """La relación como la manda el custodio: título, encabezado, un vale por renglón y el total con su valor."""
    wb = openpyxl.Workbook()
    ws = wb.active
    ws.append(["Relación de vales de caja chica · enero 2027"])
    ws.append(["Custodio: Mostrador · Fondo fijo 5,000.00"])
    ws.append([])
    ws.append(["Folio", "Fecha", "Concepto", "Cuenta sugerida", "Total", "IVA", "Comprobante"])
    for v in VALES:
        ws.append([v[0], v[1], v[2], v[3], Decimal(v[4]), Decimal(v[5]), v[6]])
    ws.append(["Total", None, f"{len(VALES)} vales", None, sum(Decimal(v[4]) for v in VALES), None, None])
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()


def plano_html(t):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", t))).strip()


def acuse_pdf(folio, fecha, importe, rfc):
    """Un acuse sintético con capa de texto (como los de docs/anexos/evaluacion/AG-11)."""
    from reportlab.pdfgen import canvas
    b = io.BytesIO()
    c = canvas.Canvas(b)
    for i, t in enumerate(("SERVICIO DE ADMINISTRACION TRIBUTARIA (documento sintetico)", "Acuse de recibo de la declaracion",
                           f"RFC {rfc}", f"Numero de operacion {folio}", f"Fecha de presentacion {fecha}", "Ejercicio 2026 Periodo Diciembre",
                           "Concepto IVA mensual · Tipo Normal", f"Importe a cargo {importe}")):
        c.drawString(72, 760 - 18 * i, t)
    c.save()
    return b.getvalue()


class Command(F09):
    help = "Demostración de F15: PUE combinada, comisión con su CFDI, vales desde Excel y foto, Mi día, hoja y acuse, costo y expediente."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY, DESPACHO_COLA="inmediata", IA_PROVEEDOR="simulado"):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F15 · {buenos} de {total} comprobaciones correctas"))
        w("\nCada póliza salió de una decisión individual; ninguna regla, lectura ni agente validó, firmó, presentó ni envió nada.")
        w("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027 y deja la IA encendida con el proveedor simulado):")
        w(f"  DESPACHO_HOY={HOY} DESPACHO_IA_PROVEEDOR=simulado make run   (contraseña de todos: {CLAVE})")
        w("  1 aux_centro · http://127.0.0.1:8000/despacho/mi-dia/ : sus dos empresas, lo pendiente y lo vencido, cada tarea en su ruta.")
        w(f"  2 aux_centro · http://127.0.0.1:8000{R}/bancos/caja/ : los ocho vales de la relación y el del ticket (confirmado por una persona).")
        w(f"  3 contador · http://127.0.0.1:8000{R}/costo/ : el costo de ventas propuesto con su cotejo contra el libro.")
        w(f"  4 fiscal · http://127.0.0.1:8000{M}/fiscal/iva/ : la hoja de captura (Excel y PDF) y, en {M}/fiscal/, los acuses leídos.")
        w(f"  5 contador · http://127.0.0.1:8000{M}/cierre/papeles/ : el expediente de papeles en ZIP con su manifiesto.")
        w(f"  6 fiscal · http://127.0.0.1:8000{S}/terceros/?rol=proveedor : la sugerencia DIOT de cada proveedor y «Guardar».")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    @staticmethod
    def oculto(r, nombre):
        return html.unescape(re.search(rf'name="{nombre}" value="([^"]*)"', r.content.decode()).group(1))

    def valida_en_bandeja(self, c, base, pid):
        """La persona abre la ficha y la valida (una decisión). Devuelve la respuesta."""
        ficha = c.get(f"{base}/bandeja/", {"p": pid})
        return c.post(f"{base}/bandeja/validar/", {"propuesta_id": self.oculto(ficha, "propuesta_id"),
                                                   "huella_vista": self.oculto(ficha, "huella_vista"), "abierta": self.oculto(ficha, "abierta")},
                      follow=True)

    def niega(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except Exception as e:                                   # noqa: BLE001 — se muestra el código del rechazo
            return getattr(e, "codigo", type(e).__name__)
        return None

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        con, fis, aux, fran = (self.cliente(u[x]) for x in ("contador", "fiscal", "aux_centro", "francisco"))

        def rq19():
            from libro import cartera
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · Escenario
        self.titulo("1 · Escenario: MX-01 (Servicios Norte), Diciembre V4 (Cumbres) y enero de Refacciones del Centro Norte")
        mx01(self.sno, u["contador"], u["aux_norte"], tras_validar=rq19)
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        asignar(u["fiscal"], self.mic, "fiscalista", u["francisco"], desde=date(2025, 1, 1))
        asignar(u["aux_centro"], self.sno, "auxiliar", u["francisco"], desde=date(2026, 1, 1))
        self.firmar_por_servicio(self.mic)
        ia.encender(u["francisco"], "Demostración F15: agentes en observación")
        with self.con(self.sno, DIC):
            ligas_cfdi.definir_rfc_banco(CuentaBancaria.objects.get(cuenta_id="102-01-001"), BANCO_RFC[0])
        with self.con(self.rcn, ENE):
            caja.abrir_fondo("CAJA-MOST", "101-01-000", "Mostrador", "5000.00")
        self.ok(True, "aux_centro: auxiliar de Refacciones del Centro Norte y de Servicios Norte; el contador anota el RFC del banco de Servicios Norte")

        # ───────────────────────────────────────────────────────────── 2 · PUE combinada
        self.titulo("2 · aux_centro · PUE combinada (DEC-38): CFDI PUE + renglón del layout del mismo día → una propuesta")
        yo = (SNO, NOMBRES[SNO])
        with self.en("aux_centro", "auxiliar", DIC, self.sno):
            for clave, emisor, receptor, importe, sat, desc in (
                    ("V-101", yo, OPERADORA_SASB, "10000.00", "80101500", "Servicio de mantenimiento"),
                    ("G-101", SERVICIOS_REGIO, yo, "5000.00", "72102900", "Servicio de mantenimiento a instalaciones")):
                serie, folio = clave.split("-")
                registrar_cfdi(f"{clave}.xml", xml_cfdi(uuid=uuid_sintetico(f"f15/{clave}"), emisor=emisor, receptor=receptor,
                                                        fecha=f"{DIA}T10:00:00", serie=serie, folio=folio, metodo="PUE", forma="03",
                                                        conceptos=[concepto(desc, importe, clave=sat)]))
            cb = CuentaBancaria.objects.get(cuenta_id="102-01-001")
            ini = cb.cortes.order_by("-fecha_fin", "-id").first().saldo_fin           # el corte sigue al anterior (saldo continuo)
            bancos.importar_corte(cb, "bbva_2026-12-08.csv", estado_csv([("MB-31", DIA, "SPEI RECIBIDO OPERADORA SASB", "0", "11600.00"),
                                                                          ("MB-32", DIA, "SPEI ENVIADO SERVICIOS REGIO", "5800.00", "0")],
                                                                         ini, fecha_ini=DIA, fecha_fin=DIA))
            filas = ["mov_id,linea,uuid,importe_aplicado,evidencia"] + [
                f"{m},1,{uuid_sintetico(f'f15/{k}')},{i},Correo de tesorería del 08/12" for m, k, i in (("MB-31", "V-101", "11600.00"),
                                                                                                        ("MB-32", "G-101", "5800.00"))]
            r = {x["mov_id"]: x for x in bancos.importar_archivo_layout("layout_0812.csv", ("\r\n".join(filas) + "\r\n").encode())}
            vivas = {m: Propuesta.objects.exclude(estado="obsoleta").get(evento_origen=m, evento_tipo__in=("COBRO", "PAGO")) for m in r}
            provisiones = list(Propuesta.objects.filter(evento_tipo="PROVISION", referencia__in=("V-101", "G-101")).values_list("estado", flat=True))
        self.ok(all(x["estado"] == "confirmado" and "propuesta combinada" in x["mensaje"] for x in r.values()) and set(provisiones) == {"obsoleta"},
                "El layout del 08/12 confirma MB-31 y MB-32 con su CFDI PUE del mismo día: una propuesta combinada por documento",
                "las provisiones V-101 y G-101 quedan obsoletas (no hay 209/119 de por medio)")
        ficha = aux.get(f"{S}/bandeja/", {"p": vivas["MB-31"].id})
        self.ok("Propuesta combinada PUE (DEC-38)" in plano(ficha) and "queda en la bandeja del contador" in plano(ficha),
                "aux_centro ve la ficha combinada y que la valida el contador")
        antes = self.polizas_de(self.sno)
        for m in ("MB-31", "MB-32"):
            self.valida_en_bandeja(con, S, vivas[m].id)
        with self.con(self.sno, DIC):
            v101 = DocumentoCartera.objects.get(folio="V-101")
            apl = Aplicacion.objects.filter(documento=v101).count()
        self.ok(self.polizas_de(self.sno) == antes + 2 and (v101.insoluto, v101.iva_pendiente, apl) == (Decimal("0.00"), Decimal("0.00"), 1),
                "El contador valida cada combinada: 2 pólizas, una decisión por documento; V-101 liquidada con su IVA ya cobrado",
                f"insoluto {v101.insoluto}, IVA pendiente {v101.iva_pendiente}")

        # ───────────────────────────────────────────────────────────── 3 · Comisión con su CFDI
        self.titulo("3 · aux_centro · la comisión del banco (E-02) se liga a su CFDI")
        with self.en("aux_centro", "auxiliar", DIC, self.sno):
            registrar_cfdi("BC-1201.xml", xml_cfdi(uuid=uuid_sintetico("f15/BC-1201"), emisor=BANCO_RFC, receptor=yo, fecha="2026-12-07T23:00:00",
                                                   serie="BC", folio="1201", metodo="PUE", forma="03", uso="G03",
                                                   conceptos=[concepto("Comisión por manejo de cuenta", "100.00", clave="84121500")]))
        r = aux.post(f"{S}/bancos/ligas/", dict(accion="ligar"), follow=True)
        with self.con(self.sno, DIC):
            ligados = ComprobanteLigado.objects.filter(estado="vigente").count()
            vivas_bc = Propuesta.objects.filter(documento__uuid=uuid_sintetico("f15/BC-1201")).exclude(estado__in=("obsoleta", "detenida")).count()
        with self.fis(self.sno):
            papel = fiscal.papel_iva(DIC)
        com = [f for f in papel["filas"] if f["evento"] == "COMISION"]
        self.ok(ligados == 1 and vivas_bc == 0, "El CFDI del banco cuadra con la comisión publicada: queda ligado y no se provisiona otra vez",
                f"ligas vigentes {ligados}")
        sin = [f["clave"] for f in papel["faltantes"]]
        self.ok(len(com) == 1 and com[0]["uuid"] == str(uuid_sintetico("f15/BC-1201")) and "sin_comprobante" not in sin,
                "El papel de IVA reconoce el CFDI de la comisión: sus 16.00 de IVA ya no van «sin comprobante»",
                f"{com[0]['folio']} → {com[0]['uuid'][:8]}…" if com else "")

        # ───────────────────────────────────────────────────────────── 4 · Caja chica
        self.titulo("4 · aux_centro · caja chica: relación de vales en Excel y un vale desde la foto del ticket")
        r = aux.post(f"{R}/buzon/subir/", {"archivos": [SimpleUploadedFile("Vales_caja_chica_enero_2027.xlsx", relacion_vales())]}, follow=True)
        with self.en("aux_centro", "auxiliar", ENE, self.rcn):
            vales = {v.folio: v for v in ValeCaja.objects.all()}
        no_ded = {f for f, v in vales.items() if v.motivo}
        self.ok(len(vales) == 8 and no_ded == {"V-02", "V-03", "V-06", "V-07"} and sum(v.iva for v in vales.values()) == Decimal("216.00"),
                "La relación entra por el buzón: 8 vales, uno por renglón; sin CFDI o combustible en efectivo no es deducible (DEC-34)",
                "IVA de caja chica 216.00")
        png = (BASE / "docs" / "anexos" / "evaluacion" / "AG-11" / "ticket_01_papeleria.png").read_bytes()
        with self.en("aux_centro", "auxiliar", ENE, self.rcn):
            i = buzon.recibir("ticket_01_papeleria.png", png, canal="carga", periodo=ENE)
        with self.en("aux_centro", "auxiliar", ENE, self.rcn):
            buzon.completar(i.id, "ticket")
        with self.en("aux_centro", "auxiliar", ENE, self.rcn):
            lec = LecturaDocumento.objects.filter(insumo_id=i.id).order_by("-id").first()
            fondo = FondoCaja.objects.get(clave="CAJA-MOST")
            sin_decision = self.niega(caja.vale_de_lectura, lec.id, fondo, "VT-01", "601-07-000") if lec else "sin lectura"
            if lec:
                lector.decidir(lec.id, "aceptar", lector.huella_de(lec))
                vt = caja.vale_de_lectura(lec.id, fondo, "VT-01", "601-07-000")
        self.ok(lec is not None and sin_decision == "CAJ-LECTURA" and vt.lectura_id == lec.id and vt.motivo == "sin comprobante fiscal",
                "AG-11 lee el ticket; sin la decisión de la persona no hay vale; confirmado, el vale sale de lo leído (un ticket no es CFDI)",
                f"{vt.fecha:%d/%m/%Y} · {vt.total:,.2f}" if lec else "")

        # ───────────────────────────────────────────────────────────── 5 · Mi día
        self.titulo("5 · aux_centro · «Mi día»: sus dos empresas, cada una en su esquema")
        with self.en("aux_centro", "auxiliar", ENE, self.rcn):
            registrar_cfdi("G-201.xml", xml_cfdi(uuid=uuid_sintetico("f15/G-201"), emisor=SERVICIOS_REGIO, receptor=(RCN, NOMBRES[RCN]),
                                                 fecha="2027-01-29T10:00:00", serie="G", folio="201", metodo="PPD", forma="99",
                                                 conceptos=[concepto("Mantenimiento de montacargas", "3000.00", clave="72102900")]))
        pagina = aux.get("/despacho/mi-dia/").content.decode()
        rfcs = re.findall(r'id="empresa_([A-Z0-9&Ñ]+)"', pagina)
        totales = {x: plano_html(re.search(rf'id="total_{x}">(.*?)</p>', pagina, re.S).group(1)) for x in rfcs}
        self.ok(sorted(rfcs) == sorted([RCN, SNO]) and MIC not in pagina and "Cumbres" not in pagina and f'href="{R}/bandeja/"' in pagina,
                "«Mi día» suma por RFC lo pendiente y lo vencido de aux_centro; nada de Cumbres, donde no está asignado",
                "; ".join(f"{x}: {v}" for x, v in totales.items()))

        # ───────────────────────────────────────────────────────────── 6 · Seguimientos del cierre
        self.titulo("6 · contador · seguimientos del cierre de Cumbres con su texto propuesto")
        fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=self.papel(self.mic)["hash"],
                                             nota="Cotejado contra auxiliares de 208 y 118"))
        con.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"))          # HZ-19, como en F07
        con.post(f"{M}/cierre/accion/", dict(accion="borradores_seguimiento"), follow=True)
        with self.con(self.mic, DIC):
            L = cierre.lista(DIC)
            vivos = borradores.seguimientos(DIC)
            propuestos = {c.clave: vivos.get(borradores.clave_seguimiento(DIC, c)) for c in L.por_documentar}
        self.ok(propuestos and all(propuestos.values()), "Cada seguimiento sin documentar trae su texto con sus cifras (borrador «seguimiento»)",
                f"{len(propuestos)} seguimiento(s)")
        for clave, b in propuestos.items():
            con.post(f"{M}/cierre/accion/", dict(accion="documentar", clave=clave, nota=b.cuerpo, borrador=b.id), follow=True)
        with self.con(self.mic, DIC):
            aprobados = BorradorMensaje.objects.filter(tipo="seguimiento", estado="aprobado").count()
            L = cierre.lista(DIC)
        self.ok(aprobados == len(propuestos) and not L.por_documentar, "El contador los aprueba al documentar: quién, cuándo y la huella del texto final")
        r = con.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            c = cierre.vigente(DIC)
        self.ok(c is not None, "Diciembre de Cumbres liberado (balanza congelada)", f"cierre v{c.version}" if c else plano(r)[:120])

        # ───────────────────────────────────────────────────────────── 7 · Hoja de captura y acuse
        self.titulo("7 · fiscal · hoja de captura del IVA revisado y acuses leídos por reglas")
        with self.fis(self.mic):
            h = declaracion.hoja("iva", DIC)
        pagar = {x["concepto"]: x["importe"] for x in h["renglones"]}["Cantidad a pagar"]
        x = fis.get(f"{M}/fiscal/iva/hoja/?formato=xlsx")
        self.ok(h["cuadra"] and fis.get(f"{M}/fiscal/iva/").content.decode().count('id="t_hoja"') == 1 and x.content[:2] == b"PK",
                "La hoja sale del papel revisado, en el orden del formulario, en pantalla, Excel y PDF", f"cantidad a pagar {pagar:,.2f}")
        for nombre, contenido in (("acuse_iva_dic_mal.pdf", acuse_pdf("2701AB12CD34", "2027-01-07", f"{pagar + Decimal('1000.00'):.2f}", MIC)),
                                  ("acuse_iva_dic.pdf", acuse_pdf("2701EF56GH78", "2027-01-07", f"{pagar:.2f}", MIC))):
            con.post(f"{M}/buzon/subir/", {"archivos": [SimpleUploadedFile(nombre, contenido)]}, follow=True)
        with self.con(self.mic, DIC):
            leidos = {x["insumo"].fuente.nombre: x for x in declaracion.acuses_leidos(DIC)}
        malo, bueno = leidos["acuse_iva_dic_mal.pdf"], leidos["acuse_iva_dic.pdf"]
        self.ok(not malo["cotejo"]["coincide"] and bueno["cotejo"]["coincide"],
                "Las reglas leen los dos acuses sin IA: uno coincide con la hoja y el otro no", malo["cotejo"]["diferencias"][0][:90])
        fis.post(f"{M}/fiscal/accion/", dict(accion="acuse_leido", insumo=malo["insumo"].id, presento="Lic. Robles"), follow=True)
        with self.con(self.mic, DIC):
            sin_registro = AcuseFiscal.objects.count() == 0
        fis.post(f"{M}/fiscal/accion/", dict(accion="acuse_leido", insumo=bueno["insumo"].id, presento="Lic. Robles"), follow=True)
        with self.con(self.mic, DIC):
            a = AcuseFiscal.objects.first()
        self.ok(sin_registro and a is not None and a.numero_operacion == "2701EF56GH78" and a.importe == pagar,
                "El que no coincide sólo avisa (ningún registro); el que coincide lo registra el fiscalista con su original",
                f"acuse {a.numero_operacion if a else '—'} por {a.importe:,.2f}" if a else "")

        # ───────────────────────────────────────────────────────────── 8 · Costo de ventas y expediente ZIP
        self.titulo("8 · contador · costo de ventas desde el reporte de almacén y el expediente de papeles en ZIP")
        with self.con(self.rcn, ENE):
            preparacion.definir_funcion("costo.ventas", "501-01-000", "Criterio del contador (demostración)")
            preparacion.definir_funcion("inventario.mercancia", "115-01-000", "Criterio del contador (demostración)")
        reporte = (BASE / "docs" / "anexos" / "evaluacion" / "AG-12" / "Reporte_almacen_enero_2027.xlsx").read_bytes()
        aux.post(f"{R}/costo/reporte/", {"archivo": SimpleUploadedFile("Reporte_almacen_enero_2027.xlsx", reporte)}, follow=True)
        with self.con(self.rcn, ENE):
            res = costo.resumen(ENE)
        viva = res.get("viva")
        self.ok(viva is not None and not viva.pendiente and viva.total == Decimal("2176000.00"),
                "El reporte entra por el buzón: costo 2,176,000.00 propuesto con su cotejo contra el libro (las diferencias se ven, no bloquean)",
                "cuadra" if (res.get("cotejo") or {}).get("ok") else "con diferencias: lo decide el contador")
        if viva is not None:
            antes = self.polizas_de(self.rcn, ENE)
            r = self.valida_en_bandeja(aux, R, viva.id)
            sin_aux = self.polizas_de(self.rcn, ENE) == antes
            self.valida_en_bandeja(con, R, viva.id)
            self.ok(sin_aux and "C12" in plano(r) and self.polizas_de(self.rcn, ENE) == antes + 1,
                    "La póliza de costo de ventas la valida el contador; el auxiliar recibe C12")
        con.post(f"{M}/cierre/papeles/", follow=True)
        with self.con(self.mic, DIC):
            e = ExpedientePapeles.objects.order_by("-id").first()
        d = con.get(f"{M}/cierre/papeles/{e.id}/") if e else None
        ok_zip, nombres = False, []
        if d is not None and d.status_code == 200:
            datos = b"".join(d.streaming_content) if d.streaming else d.content
            with zipfile.ZipFile(io.BytesIO(datos)) as z:
                raiz = z.namelist()[0].split("/")[0]
                man = json.loads(z.read(f"{raiz}/manifiesto.json"))
                ok_zip = all(hashlib.sha256(z.read(f"{raiz}/{f['archivo']}")).hexdigest() == f["sha256"] for f in man["archivos"])
                nombres = [n[len(raiz) + 1:] for n in z.namelist()]
        self.ok(e is not None and e.estado == "listo" and ok_zip and any(n.startswith("originales/") for n in nombres),
                "El expediente de papeles de diciembre sale en ZIP con su manifiesto (sha256 de cada archivo) y los originales",
                f"v{e.version} · {e.tamano:,} bytes" if e and e.tamano else "")

        # ───────────────────────────────────────────────────────────── 9 · Sugerencia DIOT
        self.titulo("9 · fiscal · tipo de operación DIOT sugerido y guardado con un clic")
        with self.fis(self.mic):
            sin_cfdi = {t.rfc: diot.sugerencia(t) for t in Tercero.objects.filter(roles__rol="proveedor").distinct()}
        self.ok(sin_cfdi and all(x["tipo_operacion"] is None for x in sin_cfdi.values()),
                "Cumbres: proveedores sin CFDI de compra registrado → no se inventa la operación; la elige una persona",
                f"{len(sin_cfdi)} proveedor(es) · «{next(iter(sin_cfdi.values()))['razones'][-1][:70]}»" if sin_cfdi else "")
        with self.fis(self.sno):
            t = Tercero.objects.get(rfc=SERVICIOS_REGIO[0])
            s = diot.sugerencia(t)
        pagina = fis.get(f"{S}/terceros/?rol=proveedor").content.decode()
        fis.post(f"{S}/envios/accion/", dict(accion="clasificar", destino="terceros", tercero=t.id, tipo_tercero=s["tipo_tercero"],
                                             tipo_operacion=s["tipo_operacion"] or ""), follow=True)
        with self.fis(self.sno):
            t2 = Tercero.objects.get(pk=t.id)
        self.ok(s["tipo_operacion"] and f'id="guardar_diot_{t.id}"' in pagina and (t2.diot_tipo_tercero, t2.diot_tipo_operacion) == (s["tipo_tercero"],
                s["tipo_operacion"]), "Servicios Norte: la sugerencia (RFC, cuenta dominante, clave y uso) se ve con su porqué; la guarda el fiscalista "
                "con un clic", f"{t.nombre}: {s['tipo_tercero']} · {s['tipo_operacion']} — {s['razones'][-1][:90]}")

    def polizas_de(self, empresa, periodo=DIC):
        with self.con(empresa, periodo):
            return Poliza.objects.count()
