"""make demo-f10 · DIOT y contabilidad electrónica (§3.1 N-09, N-10 · A25 · M14 · V-08 · V-09 · DEC-03 · DEC-40), con datos sintéticos.
El fiscalista coteja contra la versión oficial. Nada se presenta desde la aplicación.

  1 Diciembre V4 con sus parámetros firmados y el papel de IVA revisado (1,591.45 de IVA pagado). Aún sin cierre.
  2 Cotejo: los esquemas guardados del Anexo 24 (v1.3) con su huella y la dirección oficial para compararlos.
  3 Catálogo de cuentas XML: XSD en verde. Balanza: sin cierre liberado no se genera.
  4 V-08 · Con el cierre liberado, el XML de la balanza dice lo que la balanza congelada; uno alterado no se genera.
  5 V-09 · DIOT de 54 campos = papel de IVA: tipo de tercero capturado una vez, decisión del fiscalista, 1,591.45 al centavo.
  6 DIOT ≠ papel de IVA → no se genera.
  7 Pólizas y auxiliares a requerimiento, con su número de orden.
  8 Presentación humana: el contador registra los acuses. «Generado» no es «presentado».
  9 Balanza reabierta → complementaria con fecha de modificación; la presentada se conserva con su acuse.
 10 Barreras de la base, aislamiento por empresa y bitácoras.
"""
import hashlib
import logging
from datetime import date
from decimal import Decimal
from unittest import mock

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import override_settings
from lxml import etree

from despacho import bitacora as bit
from despacho.servicios import asignar
from libro import cartera, cierre, diot, electronica, envios, fiscal
from libro.contabilidad import fm
from libro.escenario_v4 import diciembre_v4
from libro.models import AcuseEnvio, Bitacora, Cuenta, EnvioSat, Reapertura, Tercero

from .demo_f02 import CLAVE
from .demo_f03a import plano
from .demo_f06 import DIC, MIC, SNO
from .demo_f07 import HOY, STM
from .demo_f09 import Command as F09

M, S = f"/e/{MIC}/{DIC}", f"/e/{SNO}/{DIC}"
ORDEN = dict(tipo="AF", numero="ABC1234567/26")


class Command(F09):
    help = "Demostración de F10: DIOT y contabilidad electrónica; el fiscalista coteja contra la versión oficial."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        w = self.stdout.write
        w("\n" + "─" * 72)
        w((self.style.SUCCESS if total == buenos else self.style.ERROR)(f"F10 · {buenos} de {total} comprobaciones correctas"))
        w("\nNada se presenta desde la aplicación: el sistema genera el archivo sin sello, una persona lo firma y lo presenta en el portal con su "
          "propia e.firma y después se registra su acuse. No se guardan e.firma ni contraseñas del SAT (DEC-03).")
        w("Los esquemas del Anexo 24 son copias guardadas con su huella: el portal del SAT no es alcanzable desde aquí. El fiscalista las coteja "
          "contra la versión oficial, igual que el formato de 54 campos de la DIOT, y otra vez al publicarse la RMF 2027.")
        w("\nPara verlo en el navegador (la demostración ocurre el 15/01/2027, por eso se fija la fecha operativa):")
        w(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{M}/envios/   (contraseña de todos: {CLAVE})")
        w("  1 fiscal · Cumbres, diciembre: la balanza complementaria v2 está «Generado», sin acuse; abajo, la v1 «sustituido» con su acuse.")
        w("    Descárgala, compara su huella y registra su acuse. Al pie, la tabla de esquemas para cotejar contra la versión oficial.")
        w(f"  2 fiscal · http://127.0.0.1:8000{M}/envios/diot/ : la DIOT presentada, sus 3 renglones, el cuadre con el papel y los 54 campos.")
        w(f"  3 contador · http://127.0.0.1:8000{M}/envios/ : pide pólizas o auxiliares con un número de orden (tres letras, siete dígitos, «/26»).")
        w(f"  4 contador · http://127.0.0.1:8000{S}/envios/ : Servicios Norte no tiene cierre liberado: la balanza no se genera y dice por qué.")
        w(f"  5 aux_cumbres · http://127.0.0.1:8000{M}/envios/ : ve el estado de cada archivo; no genera, no descarga y no registra acuses.")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def niega_envio(self, fn, *a, **k):
        try:
            fn(*a, **k)
        except (envios.ErrorEnvio, diot.ErrorDiot) as e:
            return f"{e.codigo} · {e.mensaje}"
        return None

    def hoy(self, clase, solicitud=None, rol="fiscalista"):
        with self.con(self.mic, DIC, rol, "fiscal" if rol == "fiscalista" else "contador"):
            return envios.preparar(clase, DIC, solicitud)

    def envio(self, clase, variante=""):
        with self.con(self.mic, DIC):
            e = envios.vigente(clase, DIC, variante)
            return e, (envios.integro(e) if e else None)

    def cerrar(self, c):
        self.documentar_todo(c)
        L = self.lista()
        r = c.post(f"{M}/cierre/accion/", dict(accion="liberar", confirmacion=DIC, huella_vista=L.huella), follow=True)
        with self.con(self.mic, DIC):
            return cierre.vigente(DIC), r

    # ════════════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        w = self.stdout.write
        con, fis, aux, fran = (self.cliente(u[x]) for x in ("contador", "fiscal", "aux_cumbres", "francisco"))

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]
            assert not malas, malas

        # ───────────────────────────────────────────────────────────── 1 · Punto de partida
        self.titulo("1 · Diciembre V4 (Mantenimiento Industrial Cumbres): parámetros firmados y papel de IVA revisado")
        diciembre_v4(self.mic, u["contador"], u["aux_cumbres"], tras_validar=rq19)
        asignar(u["fiscal"], self.mic, "fiscalista", u["francisco"], desde=date(2025, 1, 1))
        self.firmar_por_servicio(self.mic)
        p = self.papel(self.mic)
        fis.post(f"{M}/fiscal/accion/", dict(accion="revisar", clase="iva", huella_vista=p["hash"], nota="Cotejado contra auxiliares de 208 y 118"))
        with self.fis(self.mic):
            e = fiscal.estado("iva", DIC)
        self.ok((e["marca"], p["cifras"]["pagado"], p["cifras"]["acreditable"], p["cifras"]["diferido"]) == ("Revisado", "1591.45", "488.00", "1103.45"),
                "Papel de IVA revisado por el fiscalista: 1,591.45 pagados; 488.00 acreditables y 1,103.45 diferidos (pagados a plazo sin REP, DEC-11)")
        antes = self.foto(self.mic)
        r = fis.get(f"{M}/envios/")
        self.ok(r.status_code == 200 and "Nada se presenta desde la aplicación" in plano(r) and r.content.decode().count(">Sin generar<") == 3,
                "Pantalla «SAT»: catálogo, balanza y DIOT «Sin generar», con el aviso «Nada se presenta desde la aplicación»")

        # ───────────────────────────────────────────────────────────── 2 · Cotejo
        self.titulo("2 · Cotejo contra la versión oficial: esquemas del Anexo 24 (v1.3) guardados con su huella")
        man, esq = electronica.manifiesto(), electronica.esquemas()
        for x in esq:
            w(f"      {'✓' if x['integro'] else '✗'} {x['sha256'][:16]}…  {x['archivo']}")
        self.ok(len(esq) == 6 and all(x["integro"] for x in esq),
                "Seis XSD (catálogo, balanza, pólizas, dos auxiliares y sus catálogos): la huella de cada uno es la del manifiesto")
        self.ok("coteja" in man["advertencia"] and all(x["url_oficial"].startswith("http://www.sat.gob.mx/esquemas/ContabilidadE/1_3/") for x in esq)
                and 'id="t_esquemas"' in r.content.decode() and "por cotejar" in plano(r),
                "La pantalla dice de dónde salió cada copia y la dirección oficial: el cotejo es del fiscalista, y se repite con la RMF 2027",
                man["origen"][:110])
        self.ok(len(diot.CAMPOS) == 54 and len(diot.HUELLA_LAYOUT) == 64, "DIOT: formato de 54 campos separados por «|», con su huella; queda «por cotejar» contra el instructivo",
                diot.LAYOUT)

        # ───────────────────────────────────────────────────────────── 3 · Catálogo y balanza sin cierre
        self.titulo("3 · Catálogo de cuentas XML · la balanza espera al cierre")
        cat = self.hoy("catalogo")
        raiz = etree.fromstring(cat["contenido"])
        with self.con(self.mic, DIC):
            cuentas = Cuenta.objects.count()
        self.ok(cat["lista"] and cat["errores"] == [] and (cat["nombre_archivo"], len(raiz), raiz.get("Version"), raiz.get("RFC"), raiz.get("Mes"), raiz.get("Anio"))
                == (f"{MIC}202612CT.xml", cuentas, "1.3", MIC, "12", "2026"),
                f"Catálogo «{MIC}202612CT.xml»: XSD en verde, {cuentas} cuentas con su código agrupador, nivel y naturaleza")
        self.ok(raiz.get("Sello") is None and raiz.get("Certificado") is None,
                "DEC-03 · El archivo sale sin sello ni certificado: la e.firma no se custodia; firma quien presenta, en el portal")
        malo = electronica.validar("catalogo", cat["contenido"].replace(b'CodAgrup="102.01"', b'CodAgrup="999.99"'))
        self.ok(bool(malo), "Un agrupador que no está en el catálogo del SAT no pasa el esquema", malo[0][:110] if malo else "")
        r = aux.post(f"{M}/envios/accion/", dict(accion="generar", clase="catalogo"), follow=True)
        self.ok("ENV-PERMISO ·" in plano(r), "El auxiliar no genera archivos para el SAT")
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="catalogo"), follow=True)
        fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="catalogo"))
        ecat, integro = self.envio("catalogo")
        with self.con(self.mic, DIC):
            uno = EnvioSat.objects.count()
        self.ok("La aplicación no lo envía" in plano(r) and (ecat.version, ecat.estado, ecat.generado_por, uno, integro) == (1, "generado", "fiscal", 1, True)
                and ecat.hash == hashlib.sha256(bytes(ecat.contenido)).hexdigest(),
                "«Generar»: el archivo queda congelado con su huella; repetir el clic no crea otra versión", f"huella {ecat.hash[:16]}…")
        bal = self.hoy("balanza")
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="balanza"), follow=True)
        self.ok(not bal["lista"] and bal["contenido"] is None and "ENV-DETENIDO ·" in plano(r) and "no tiene un cierre liberado" in plano(r),
                "Sin cierre liberado la balanza no se genera: la contabilidad electrónica sale del libro cerrado", bal["detienen"][0][:110])

        # ───────────────────────────────────────────────────────────── 4 · V-08
        self.titulo("4 · V-08 · El contador libera diciembre: XML = balanza del cierre")
        con.post(f"{M}/activos/accion/", dict(accion="declarar", clase="sin_activos"))
        k, _ = self.cerrar(con)
        bal = self.hoy("balanza")
        for x in bal["cuadre"]:
            w(f"      {'✓' if x['cuadra'] else '✗'} {x['texto']}: XML {x['xml']} · balanza {x['libro']}")
        self.ok(k is not None and k.version == 1 and bal["lista"] and bal["errores"] == [] and [x["cuadra"] for x in bal["cuadre"]] == [True] * 7
                and (bal["cuadre"][0]["xml"], bal["cuadre"][1]["xml"], bal["cuadre"][3]["xml"]) == ("179077.04", "179077.04", "134180.00"),
                "XSD en verde y siete cuadres contra la balanza congelada: cargos 179,077.04 = abonos 179,077.04; saldos finales 134,180.00")
        en_xml = {x.get("NumCta"): x for x in etree.fromstring(bal["contenido"])}
        with self.con(self.mic, DIC):
            nat = dict(Cuenta.objects.values_list("codigo", "naturaleza"))
        iguales = all((Decimal(en_xml[c].get("SaldoIni")), Decimal(en_xml[c].get("Debe")), Decimal(en_xml[c].get("Haber")), Decimal(en_xml[c].get("SaldoFin")))
                      == ((1 if nat[c] == "deudora" else -1) * Decimal(i), Decimal(d), Decimal(h), (1 if nat[c] == "deudora" else -1) * Decimal(f))
                      for c, i, d, h, f in k.balanza["renglones"])
        self.ok(iguales and len(k.balanza["renglones"]) == 31 and (bal["tipo_envio"], bal["nombre_archivo"]) == ("N", f"{MIC}202612BN.xml"),
                "Comprobación aparte, cuenta por cuenta: las 31 cuentas con movimiento traen en el XML su saldo inicial, cargos, abonos y saldo final",
                f"«{bal['nombre_archivo']}» · envío normal")
        real = electronica.xml_balanza

        def alterado(*a, **kw):
            xml, resumen = real(*a, **kw)
            return xml.replace(b'Debe="85120.00"', b'Debe="85120.01"'), resumen

        with mock.patch.object(electronica, "xml_balanza", alterado), self.fis(self.mic):
            malo = envios.preparar("balanza", DIC)
            msg = self.niega_envio(envios.generar, "balanza", DIC)
        with self.con(self.mic, DIC):
            detenidos = Bitacora.objects.filter(evento="ENVIO_DETENIDO").count()
        self.ok(malo["errores"] == [] and not malo["cuadra"] and msg and msg.startswith("ENV-CUADRE ·") and self.envio("balanza")[0] is None and detenidos == 2,
                "Defecto simulado (un centavo de más al escribir): pasa el XSD pero no cuadra con la balanza → no se genera, y queda en la bitácora",
                (msg or "")[:130])
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="balanza"), follow=True)
        eb, integro = self.envio("balanza")
        self.ok('id="estado_balanza">Generado v1' in r.content.decode() and (eb.tipo_envio, eb.origen, integro)
                == ("N", dict(cierre_version=1, hash_balanza=k.hash_balanza), True),
                "Balanza v1 generada: lleva la versión del cierre y la huella de la balanza de la que salió", f"huella {eb.hash[:16]}…")

        # ───────────────────────────────────────────────────────────── 5 · V-09
        self.titulo("5 · V-09 · DIOT de 54 campos = papel de IVA")
        d = self.hoy("diot")["diot"]
        for f in d["detienen"]:
            w(f"      [DETIENE] {f['texto'][:150]}")
        self.ok(not d["lista"] and d["cuadra"] and len(d["detienen"]) == 3,
                "La DIOT ya cuadra con el papel, pero no sale: dos proveedores sin tipo de tercero y cuatro renglones sin tercero identificado")
        r = fis.get(f"{M}/envios/diot/")
        self.ok('id="no_generable"' in r.content.decode() and 'id="generar_diot"' not in r.content.decode(), "La hoja no ofrece «Generar» mientras algo la detenga")
        with self.con(self.mic, DIC):
            ids = {t.rfc: t.id for t in Tercero.objects.filter(rfc__in=("FLI140505EE5", "RIG130404DD4"))}
        n = 0
        for tid in ids.values():
            r = con.post(f"{M}/envios/accion/", dict(accion="clasificar", destino="diot", tercero=tid, tipo_tercero="04", tipo_operacion="02"), follow=True)
            n += "Se reutiliza en las DIOT siguientes" in plano(r)
        r = con.post(f"{M}/envios/accion/", dict(accion="clasificar", destino="diot", tercero=ids["FLI140505EE5"], tipo_tercero="04", tipo_operacion="07"),
                     follow=True)
        self.ok(n == 2 and "DIOT-TERCERO ·" in plano(r),
                "M03 · El contador captura una vez el tipo de tercero y de operación en el proveedor; una combinación incoherente se rechaza")
        r = con.post(f"{M}/envios/accion/", dict(accion="resolver", destino="diot", clave="sin_tercero", decision="global", motivo="Gastos menores"), follow=True)
        self.ok("DIOT-PERMISO ·" in plano(r), "El contador no decide los renglones sin tercero: la decisión es del fiscalista")
        r = fis.post(f"{M}/envios/accion/", dict(accion="resolver", destino="diot", clave="sin_tercero", decision="global",
                                                 motivo="Tarjeta, caja chica y comisión bancaria: gastos menores sin CFDI de tercero"), follow=True)
        p = self.hoy("diot")
        d = p["diot"]
        for g in d["renglones"]:
            w(f"      {g['nombre'][:30]:<32}{g['rfc'] or '—':<14}{g['tipo_tercero']}·{g['tipo_operacion']}  valor {fm(g['valor']):>10}  IVA {fm(g['iva']):>9}"
              f"  acreditable {fm(g['iva_acreditable']):>8}  diferido {fm(g['iva_diferido']):>9}")
        self.ok("Faltante de la DIOT resuelto por fiscal" in plano(r) and d["lista"] and [(x["xml"], x["libro"], x["cuadra"]) for x in d["cuadre"]]
                == [("1591.45", "1591.45", True), ("488.00", "488.00", True), ("7", "7", True)],
                "Universo idéntico al papel: IVA de la DIOT 1,591.45 = IVA pagado del papel; acreditable 488.00 = 488.00; 7 renglones del papel = 7")
        self.ok([(g["rfc"], str(g["iva"])) for g in d["renglones"]] == [("FLI140505EE5", "160.00"), ("", "328.00"), ("RIG130404DD4", "1103.45")],
                "Por tercero: Ferretería Lincoln 160.00 · proveedor global 328.00 (por decisión del fiscalista) · Refacciones Ind. Guadalupe 1,103.45")
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="diot", destino="diot"), follow=True)
        ed, integro = self.envio("diot")
        lineas = diot.leer(bytes(ed.contenido))
        for x in lineas:
            w("      " + "|".join(x))
        llenos = [{i + 1: v for i, v in enumerate(x) if v} for x in lineas]
        self.ok('id="estado_diot">Generado v1' in r.content.decode() and integro and ed.nombre_archivo == f"DIOT_{MIC}_202612.txt"
                and [len(x) for x in lineas] == [54, 54, 54],
                f"«{ed.nombre_archivo}»: tres renglones de 54 campos; el archivo lleva la versión y la huella del papel revisado", f"huella {ed.hash[:16]}…")
        self.ok(llenos == [{1: "04", 2: "02", 3: "FLI140505EE5", 12: "1000", 22: "160", 54: "01"}, {1: "15", 2: "87", 12: "2050", 22: "328", 54: "01"},
                           {1: "04", 2: "02", 3: "RIG130404DD4", 12: "6897", 37: "1103", 54: "01"}],
                "Campos llenos: valor de los actos (12), IVA acreditable (22) y, para lo diferido, «no acreditable por no cumplir requisitos» (37)")
        self.ok((ed.resumen["iva"], ed.resumen["en_pesos"], ed.resumen["redondeo"]) == ("1591.45", 1591, "-0.45"),
                "El archivo va en pesos sin centavos (1,591); el cuadre se hace al centavo (1,591.45) y la diferencia por redondeo se muestra: −0.45")

        # ───────────────────────────────────────────────────────────── 6 · DIOT ≠ papel
        self.titulo("6 · DIOT ≠ papel de IVA → no se genera")
        real_partidas = diot._partidas
        def incompleta(*a, **kw):                    # se queda fuera un renglón con tercero (la decisión sobre los «sin tercero» sigue amparando lo mismo)
            todas = real_partidas(*a, **kw)
            fuera = next(p for p in todas if p["tercero"] is not None)
            return [p for p in todas if p is not fuera]
        with mock.patch.object(diot, "_partidas", incompleta), self.fis(self.mic):
            malo = diot.preparar(DIC)
            msg = self.niega_envio(envios.generar, "diot", DIC, motivo="Otra versión")
        for x in malo["cuadre"]:
            w(f"      {'✓' if x['cuadra'] else '✗'} {x['texto']}: DIOT {x['xml']} · papel {x['libro']}")
        with self.con(self.mic, DIC):
            una = EnvioSat.objects.filter(clase="diot").count()
        self.ok(not malo["cuadra"] and msg and msg.startswith("ENV-CUADRE ·") and una == 1,
                "Defecto simulado (un renglón del papel se queda fuera): la DIOT ya no es el papel → no se genera (M14)", (msg or "")[:130])
        self.ok(self.foto(self.mic)[0] == antes[0] and self.foto(self.mic)[1] == antes[1],
                "Generar, clasificar y resolver no crearon ni una póliza ni movieron un saldo", f"{antes[0]} pólizas · movimientos {fm(antes[1])}")

        # ───────────────────────────────────────────────────────────── 7 · A requerimiento
        self.titulo("7 · Pólizas y auxiliares a requerimiento de la autoridad")
        r = con.post(f"{M}/envios/accion/", dict(accion="generar", clase="polizas", tipo="AF", numero="1234"), follow=True)
        self.ok("ENV-DETENIDO ·" in plano(r), "Sin un número de orden con su forma (tres letras, siete dígitos, «/26») no se genera")
        resumenes = {}
        for clase in ("polizas", "auxiliar_cuentas", "auxiliar_folios"):
            r = con.post(f"{M}/envios/accion/", dict(accion="generar", clase=clase, **ORDEN), follow=True)
            e, integro = self.envio(clase, ORDEN["numero"])
            resumenes[clase] = (e.resumen, e.nombre_archivo, integro, electronica.validar(clase, bytes(e.contenido)) == [], all(x["cuadra"] for x in e.cuadre))
            w(f"      {e.nombre_archivo}  {e.bytes:>7} bytes  huella {e.hash[:16]}…")
        pl, ac, af = (resumenes[c] for c in ("polizas", "auxiliar_cuentas", "auxiliar_folios"))
        self.ok(all(x[2] and x[3] and x[4] for x in resumenes.values()) and [x[1] for x in (pl, ac, af)]
                == [f"{MIC}202612PL.xml", f"{MIC}202612XC.xml", f"{MIC}202612XF.xml"],
                "Los tres archivos de la orden ABC1234567/26 validan contra su XSD y cuadran con el libro")
        self.ok((pl[0]["polizas"], pl[0]["debe"], pl[0]["haber"]) == (30, "179077.04", "179077.04") and af[0]["comprobantes"] == pl[0]["comprobantes"],
                "Pólizas del periodo: 30 pólizas, cargos 179,077.04 = abonos 179,077.04 = movimientos de la balanza; cada una con sus UUID",
                f"{pl[0]['comprobantes']} comprobantes")

        # ───────────────────────────────────────────────────────────── 8 · Acuses
        self.titulo("8 · Presentación humana: el contador registra los acuses")
        acuse = dict(accion="acuse", envio=eb.id, folio="BAL-2701-0045", fecha="2027-01-20", presento="Lic. Robles")
        r = aux.post(f"{M}/envios/accion/", acuse, follow=True)
        self.ok("ENV-PERMISO ·" in plano(r), "El auxiliar no registra acuses")
        r = con.post(f"{M}/envios/accion/", dict(acuse, folio=""), follow=True)
        self.ok("ENV-ACUSE ·" in plano(r), "Un acuse sin folio no se registra")
        pdf = SimpleUploadedFile("acuse_balanza_2026-12.pdf", b"%PDF-1.4\n% Acuse sintetico de demostracion: folio BAL-2701-0045\n", content_type="application/pdf")
        r = con.post(f"{M}/envios/accion/", dict(acuse, archivo=pdf), follow=True)
        con.post(f"{M}/envios/accion/", acuse)
        con.post(f"{M}/envios/accion/", dict(accion="acuse", envio=ecat.id, folio="CAT-2701-0044", fecha="2027-01-20", presento="Lic. Robles"))
        con.post(f"{M}/envios/accion/", dict(accion="acuse", envio=ed.id, folio="DIOT-2701-0099", fecha="2027-01-17", presento="Lic. Robles"))
        with self.con(self.mic, DIC):
            a = AcuseEnvio.objects.select_related("envio", "fuente").get(envio_id=eb.id)
            cuantos = AcuseEnvio.objects.count()
            efectos = cierre.efectos_externos(DIC)
            marcas = {x["clase"]: x["marca"] for x in envios.resumen(DIC)}
            sin_acuse = envios.vigente("polizas", DIC, ORDEN["numero"]).estado
        self.ok("La aplicación no presentó nada" in plano(r) and (a.folio, a.presento, a.registrado_por, a.envio.estado, cuantos, a.fuente is not None)
                == ("BAL-2701-0045", "Lic. Robles", "contador", "presentado", 3, True),
                "Acuse BAL-2701-0045 que presentó Lic. Robles: la balanza pasa a «Presentado» y el PDF queda como original con su huella",
                f"huella del acuse {a.fuente.huella[:16]}…")
        self.ok(marcas == {"catalogo": "Presentado v1", "balanza": "Presentado v1", "diot": "Presentado v1"} and sin_acuse == "generado",
                "«Generado» no es «presentado»: catálogo, balanza y DIOT con acuse; las pólizas de la orden siguen «Generado», sin acuse")
        clases = sorted(x["clase"] for x in efectos)
        self.ok(clases == ["balanza_enviada", "declaracion_presentada"],
                "DEC-40 · Quedan dos efectos externos: balanza enviada y declaración presentada (DIOT). El catálogo no lleva cifras del periodo")
        r = con.get(f"{M}/envios/{eb.id}/descargar/")
        self.ok(r.status_code == 200 and r["X-Huella"] == eb.hash and hashlib.sha256(r.content).hexdigest() == eb.hash
                and aux.get(f"{M}/envios/{eb.id}/descargar/").status_code == 403,
                "Descarga: el archivo es byte por byte el que se generó (misma huella); el auxiliar no descarga")
        r = fis.post(f"{M}/envios/accion/", dict(accion="enviar", clase="balanza"), follow=True)
        self.ok("Acción desconocida" in plano(r), "No existe «enviar» ni «presentar»: la aplicación sólo genera, guarda y deja constancia")

        # ───────────────────────────────────────────────────────────── 9 · Complementaria
        self.titulo("9 · Balanza reabierta → complementaria con fecha de modificación")
        prop = self.entra("F-9001.xml", self.cfdi(STM, "F", "9001", "2026-12-28T10:00:00", "2000.00", "Refacciones para prensa"))
        r = aux.post(f"{M}/cierre/accion/", dict(accion="solicitar", motivo="Llegó F-9001 de STM fechada el 28/12", evidencia="CFDI F-9001 por 2,320.00",
                                                 diferencia_esperada="Resultado −2,000.00; por pagar +2,320.00"), follow=True)
        with self.con(self.mic, DIC):
            sol = Reapertura.objects.get()
        self.ok(sol.requiere_socio and {x["clase"] for x in sol.efectos} == {"balanza_enviada", "declaracion_presentada"},
                "Llega F-9001 (28/12): la reapertura encuentra la balanza enviada y la DIOT presentada → lleva la firma del contador y la del socio")
        con.post(f"{M}/cierre/accion/", dict(accion="autorizar", reapertura=sol.id))
        r = fran.post(f"{M}/cierre/accion/", dict(accion="cofirmar", reapertura=sol.id), follow=True)
        bal = self.hoy("balanza")
        with self.con(self.mic, DIC):
            marca = envios.estado("balanza", DIC)["marca"]
        self.ok("queda reabierto" in plano(r) and not bal["lista"] and marca == "Presentado v1 · el libro cambió",
                "Con diciembre reabierto no sale ninguna balanza; la presentada se marca «el libro cambió»")
        self.valida(prop, DIC)
        k2, _ = self.cerrar(con)
        bal = self.hoy("balanza")
        hoy = date.fromisoformat(HOY)
        self.ok(k2.version == 2 and bal["lista"] and (bal["tipo_envio"], bal["fecha_modificacion"], bal["nombre_archivo"]) == ("C", hoy, f"{MIC}202612BC.xml"),
                f"Cierre v2 liberado: la balanza de hoy sale complementaria («{MIC}202612BC.xml») con fecha de modificación {hoy:%d/%m/%Y}")
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="balanza"), follow=True)
        self.ok("ENV-MOTIVO ·" in plano(r), "Una versión nueva pide su motivo")
        r = fis.post(f"{M}/envios/accion/", dict(accion="generar", clase="balanza", motivo="Reapertura por F-9001 de STM: cierre v2"), follow=True)
        e2, integro2 = self.envio("balanza")
        raiz = etree.fromstring(bytes(e2.contenido))
        with self.con(self.mic, DIC):
            vs = [(x.version, x.estado, x.tipo_envio, envios.integro(x)) for x in envios.versiones(DIC, "balanza")]
            v1 = EnvioSat.objects.select_related("acuse").get(pk=eb.pk)
        self.ok((e2.version, raiz.get("TipoEnvio"), raiz.get("FechaModBal"), integro2) == (2, "C", hoy.isoformat(), True)
                and electronica.validar("balanza", bytes(e2.contenido)) == [] and all(x["cuadra"] for x in e2.cuadre),
                "Balanza v2: TipoEnvio «C» y FechaModBal en el XML, XSD en verde y cuadre contra la balanza del cierre v2", f"huella {e2.hash[:16]}…")
        antes_xml = {x.get("NumCta"): x.get("SaldoFin") for x in etree.fromstring(bytes(v1.contenido))}
        cambiadas = sorted(x.get("NumCta") for x in raiz if antes_xml.get(x.get("NumCta")) != x.get("SaldoFin"))
        self.ok(vs == [(2, "generado", "C", True), (1, "sustituido", "N", True)] and v1.acuse.folio == "BAL-2701-0045",
                "La balanza presentada no se toca: v1 queda «sustituido», íntegra y con su acuse BAL-2701-0045",
                f"cuentas cuyo saldo cambió: {', '.join(cambiadas)}")
        with self.fis(self.mic):
            marca = envios.estado("diot", DIC)["marca"]
            msg = self.niega_envio(envios.generar, "diot", DIC, motivo="El libro cambió")
            v2 = fiscal.revisar("iva", DIC, fiscal.papel("iva", DIC)["hash"], motivo="Llegó F-9001 de STM, a plazo y sin pagar")
            despues = envios.estado("diot", DIC)
        self.ok(marca == "Presentado v1 · el libro cambió" and msg and msg.startswith("ENV-DETENIDO ·") and "ya no es el que revisó" in msg,
                "DIOT: el papel de IVA de hoy ya no es el revisado → no se genera otra hasta que el fiscalista lo revise", (msg or "")[:120])
        self.ok(v2.version == 2 and despues["marca"] == "Presentado v1" and despues["al_dia"],
                "El fiscalista revisa el papel v2: F-9001 no se ha pagado, así que la DIOT de hoy es la misma que se presentó (misma huella)")

        # ───────────────────────────────────────────────────────────── 10 · Barreras
        self.titulo("10 · Barreras de la base, aislamiento por empresa y bitácoras")
        errores = [self.sql_dueno(self.mic, sql) for sql in (
            "UPDATE @.envio_sat SET contenido = 'x'::bytea, bytes = 1", "UPDATE @.envio_sat SET cuadre = '[]'::jsonb", "DELETE FROM @.envio_sat",
            "UPDATE @.envio_sat SET estado = 'presentado' WHERE clase = 'balanza' AND version = 2", "UPDATE @.envio_sat SET estado = 'generado'",
            "UPDATE @.acuse_envio SET folio = 'OTRO'", "DELETE FROM @.acuse_envio")]
        self.ok(all(errores), "La base rechaza editar o borrar un archivo generado, marcar «presentado» sin acuse y tocar los acuses", (errores[3] or "")[:90])
        with self.con(self.sno, DIC):
            ajenos = EnvioSat.objects.count()
            sn = envios.preparar("balanza", DIC)
        r = con.get(f"{S}/envios/{eb.id}/descargar/")
        self.ok(ajenos == 0 and r.status_code == 404 and aux.get(f"{S}/envios/").status_code == 404,
                "DEC-19: los archivos de Cumbres no existen en Servicios Norte y quien no tiene la empresa no entra")
        self.ok(not sn["lista"] and con.get(f"{S}/envios/").status_code == 200,
                "Servicios Norte no tiene cierre: su balanza no se genera y la pantalla dice por qué («lo que falta se ve»)", sn["detienen"][0][:100])
        with self.con(self.mic, DIC):
            cadena = bit.verificar()["ok"]
            eventos = set(Bitacora.objects.filter(evento__regex="^(ENVIO_|ACUSE_ENVIO|TERCERO_DIOT|FALTANTE_DIOT)").values_list("evento", flat=True))
        self.ok(cadena and bit.verificar(bit.TABLA_DESPACHO)["ok"] and eventos == {"ENVIO_GENERADO", "ENVIO_DETENIDO", "ENVIO_DESCARGADO", "ACUSE_ENVIO",
                                                                                 "TERCERO_DIOT", "FALTANTE_DIOT_RESUELTO"},
                "Bitácoras íntegras; cada paso quedó en la de la empresa: generado, detenido, descargado, acuse, tipo de tercero y decisión")
