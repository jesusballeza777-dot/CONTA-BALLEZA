"""make demo-f03 · Propuestas y clasificación (M06, M20, A43, prototipo B-16, DEC-33, DEC-14) con datos sintéticos.

Parte A · Servicios Norte con los comprobantes del 07 al 09 de diciembre de 2026 (los del prototipo B-20):
la tabla 4.3 al centavo; las 32 compras nacen «por clasificar»; el contador carga los criterios del despacho;
la cola se ordena por exposición; el auxiliar corrige con «siempre este RFC» y el contador aprueba la regla;
el auxiliar valida diez pólizas seguidas con «Validar esta póliza y abrir la siguiente» y se mide el tiempo por
ficha; el historial sube a N2; un concepto distinto del proveedor habitual baja a N3 «variante»; tres correcciones
seguidas suspenden una regla (V-24); DEC-14; aclaración; y ningún atajo publica más de una póliza.

Parte B · Refacciones del Centro Norte con el mes a volumen (GEN-VOL): 250 borradores no mueven un solo saldo y
validar tres produce exactamente tres pólizas (M06).

Quien valida en la demostración es aux_norte (auxiliar): Francisco es socio y, por sus permisos, sólo consulta.
Reinicia los datos de demostración.
"""
import logging
import re
from datetime import date, timedelta
from decimal import Decimal as D

from django.core import signing
from django.db.models import Count, Sum
from django.test import override_settings
from django.urls import get_resolver
from django.utils import timezone

from despacho import bitacora as bit
from libro import clasificacion, confianza, consultas, lotes, preparacion, terceros
from libro.models import (Aclaracion, Bitacora, ClasificacionLinea, DocumentoCartera, Poliza,
                          PolizaLinea, PoliticaAgrupacion, Propuesta, ReglaClasificacion, RevisionTiempo)
from libro.sintetico import ENERGIA_DEL_NORESTE, NOMBRES, PAPELERIA_MITRAS, RCN, SERVICIOS_REGIO, b20, concepto, gen_vol, uuid_sintetico, xml_cfdi, zip_de

from .demo_f02 import BASE, CLAVE, HOY, PER, PER_VOL, SNO, Command as F02, texto

TECNOLOGIA = ("TEC2103087Q2", "TECNOLOGIA REGIA")
MANT, MATERIAL, PAPEL, SOFT, SERV = "601-03-000", "601-05-000", "601-07-000", "601-08-000", "601-09-000"
TABLA_4_3 = [(3, 3, "0.8000", "0.4385", "28075.30"), (5, 5, "0.8571", "0.5655", "21724.57"), (14, 15, "0.8824", "0.7018", "14908.54"),
             (29, 30, "0.9375", "0.8333", "8335.38"), (59, 60, "0.9677", "0.9114", "4427.67"), (119, 120, "0.9836", "0.9543", "2284.87"),
             (300, 300, "0.9967", "0.9874", "632.17")]


def dinero(x):
    return f"{x:,.2f}"


def renglones(pagina):
    """La cola como la ve la persona: (referencia, total, nivel, exposición, estado) por renglón de la tabla."""
    tabla = re.search(r'<table id="bandeja">.*?</table>', pagina, re.S).group(0)
    filas = []
    for tr in re.findall(r"<tr[^>]*>(.*?)</tr>", tabla, re.S)[1:]:
        c = [texto(td) for td in re.findall(r"<td.*?</td>", tr, re.S)]
        if len(c) == 6 and c[2] != "—":
            filas.append((c[0], D(c[2].replace(",", "")), c[3], D(c[4].replace(",", "")), c[5]))
    return filas


class Command(F02):
    help = "Demostración de F03: clasificador N1–N4 y N6, cola por exposición, bandeja con Alt+V/E/A, reglas que aprueba el contador."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 400/403/422 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.parte_a()
            self.parte_b()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F03 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 10/12/2026, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{BASE}/bandeja/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 aux_norte · «Por validar»: la cola viene ordenada por exposición. Alt+V valida ésta y abre la siguiente")
        self.stdout.write("  2 Alt+E en una compra: cambia la cuenta y elige «sólo esta factura», «siempre este RFC» o «este RFC + ClaveProdServ»")
        self.stdout.write("  3 Alt+A: deja una aclaración; la propuesta queda «en revisión» hasta que el contador responda")
        self.stdout.write("  4 contador · «Reglas»: aprueba o descarta borradores, reactiva suspendidas, política DEC-14 y tabla 4.3")
        self.stdout.write("  5 francisco (socio) consulta la bandeja y las reglas; no valida ni aprueba")
        self.stdout.write(f"  GEN-VOL: DESPACHO_HOY=2027-02-02 make run → http://127.0.0.1:8000/e/{RCN}/{PER_VOL}/bandeja/  (247 borradores)")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def compra(self, folio, proveedor, conceptos, dia=9):
        nombre = f"G-{folio}.xml"
        return nombre, xml_cfdi(uuid=uuid_sintetico(f"demo-f03/G-{folio}"), emisor=proveedor, receptor=(SNO, NOMBRES[SNO]),
                                fecha=f"2026-12-{dia:02d}T16:00:00", serie="G", folio=str(folio), conceptos=conceptos)

    def viva(self, referencia):
        return Propuesta.objects.select_related("documento", "documento__tercero").exclude(estado="obsoleta").get(referencia=referencia)

    def polizas(self):
        with self.como():
            return Poliza.objects.filter(tipo="diario").count()

    def diario(self):
        with self.como():
            return list(PolizaLinea.objects.order_by("poliza_id", "renglon").values_list("poliza__folio", "cuenta_id", "debe", "haber"))

    def niveles(self, **filtro):
        with self.como():
            q = Propuesta.objects.exclude(estado__in=("obsoleta", "validada")).filter(**filtro)
            return dict(q.values_list("nivel").annotate(n=Count("id")).order_by("nivel"))

    def ficha(self, c, prop_id=None, **filtro):
        params = dict(filtro, **({"p": prop_id} if prop_id else {}))
        return c.get(f"{BASE}/bandeja/", params)

    def validar(self, c, ficha, hace=0, **extra):
        """Alt+V: se envía lo que la ficha trae oculto. «hace» simula los segundos que la persona tuvo la ficha abierta."""
        pid = self.oculto(ficha, "propuesta_id")
        abierta = self.oculto(ficha, "abierta")
        if hace:
            abierta = signing.dumps({"p": int(pid), "t": (timezone.now() - timedelta(seconds=hace)).isoformat()}, salt="ficha")
        qs = ficha.request.get("QUERY_STRING", "")
        return c.post(f"{BASE}/bandeja/validar/" + (f"?{qs}" if qs else ""),
                      dict({"propuesta_id": pid, "huella_vista": self.oculto(ficha, "huella_vista"), "abierta": abierta}, **extra))

    # ══════════════════════════════════════════════════════════════════════ Parte A
    def parte_a(self):
        u = self.escenario()
        p = b20()
        aux, con, soc = self.cliente(u["aux_norte"]), self.cliente(u["contador"]), self.cliente(u["francisco"])

        self.titulo("1 · Tabla 4.3: la confianza ordena, no autoriza (DEC-33)")
        t = confianza.tabla()
        obtenida = [(f["k"], f["n"], str(f["laplace"]), str(f["wilson"]), str(f["exposicion"])) for f in t]
        self.stdout.write("     k/n       (k+1)/(n+2)   límite inferior 95 %   exposición en 50,000.00   lectura")
        for f in t:
            self.stdout.write(f"     {f['k']:>3}/{f['n']:<3}      {f['laplace']}          {f['wilson']}              {dinero(f['exposicion']):>10}           {f['lectura']}")
        self.ok(obtenida == TABLA_4_3, "Las siete filas de la tabla 4.3 coinciden al centavo", "todo en Decimal; z = 1.96")
        f15 = t[2]
        self.ok((str(f15["laplace"]), str(f15["wilson"]), f15["exposicion_laplace"], f15["exposicion"]) == ("0.8824", "0.7018", D("5882.35"), D("14908.54")),
                "14 de 15 → (k+1)/(n+2) = 0.8824 y límite inferior 0.70 (0.7018)",
                "exposición en 50,000.00: 5,882.35 con la estimación · 14,908.54 con el límite inferior, que es el que ordena la cola")

        self.titulo("2 · Llegan los CFDI del 07 al 09/12: cada factura nace con su borrador; sin regla, la compra queda «por clasificar»")
        self.subir(aux, [p["zips"][7], p["zips"][8]])
        self.subir(aux, [p["zips"][9], p["v001"]])
        n = self.niveles()
        with self.como():
            compras = Propuesta.objects.filter(documento__rol="recibido", estado="preparada")
            una = compras.order_by("-exposicion", "id").first()
            sin_cuenta = ClasificacionLinea.objects.filter(propuesta__in=compras, cuenta__isnull=True).count()
            expo_total = all(x.exposicion == x.total for x in compras)
            razon = ClasificacionLinea.objects.filter(propuesta=una).first().razon
        self.ok(compras.count() == 32 and sin_cuenta == 32 and n.get("N6") == 32 and expo_total,
                "32 compras registradas: 32 borradores N6 «por clasificar», con exposición igual a su total", razon)
        ficha = self.ficha(aux, una.id)
        r = self.validar(aux, ficha)
        self.ok(re.search(r'id="btn_validar"\s*disabled', ficha.content.decode()) and r.status_code == 422
                and f"C12 · A la propuesta de {una.referencia} le falta:" in texto(r.content.decode()) and self.polizas() == 0,
                f"{una.referencia} no se puede validar sin cuenta: el botón está apagado y, si se fuerza, el servicio rechaza",
                "C12 · 0 pólizas")

        self.titulo("3 · El contador carga los criterios del despacho (N3 por ClaveProdServ, N4 por familia o uso)")
        r = aux.post(f"{BASE}/reglas/criterios/")
        self.ok(r.status_code == 403, "El auxiliar no puede cargar ni aprobar criterios", "403")
        r = con.post(f"{BASE}/reglas/criterios/", follow=True)
        with self.como():
            reglas = dict(ReglaClasificacion.objects.filter(estado="aprobada").values_list("nivel").annotate(n=Count("id")))
            por_cuenta = dict(ClasificacionLinea.objects.filter(propuesta__estado="preparada", propuesta__documento__rol="recibido")
                              .values_list("cuenta_id").annotate(n=Count("id")))
            versiones = dict(Propuesta.objects.filter(documento__rol="recibido").values_list("estado").annotate(n=Count("id")))
        n = self.niveles(documento__rol="recibido")
        self.ok("Criterios del despacho: 17 reglas nuevas." in texto(r.content.decode()) and reglas == {"N3": 11, "N4": 6},
                "17 criterios aprobados por el contador para esta empresa", "11 por clave exacta (N3) · 6 por familia o uso (N4)")
        self.ok(n == {"N3": 21, "N6": 11} and por_cuenta == {MANT: 10, PAPEL: 11, None: 11} and versiones == {"obsoleta": 21, "preparada": 32},
                "Los borradores vivos se preparan de nuevo: 21 pasan a N3 y 11 siguen «por clasificar»",
                "mantenimiento (72102900) → 601-03 · papelería (44121600) → 601-07 · energía (83101800) no tiene criterio · la v1 queda obsoleta")

        self.titulo("4 · El auxiliar confirma con un clic a los tres proveedores nuevos")
        with self.como():
            por_proveedor = {x.documento.emisor_rfc: x.id for x in Propuesta.objects.filter(estado="preparada", documento__rol="recibido")
                             .select_related("documento").order_by("-id")}
        textos = []
        for rfc in (SERVICIOS_REGIO[0], PAPELERIA_MITRAS[0], ENERGIA_DEL_NORESTE[0]):
            r = aux.post(f"{BASE}/bandeja/confirmar-tercero/", {"propuesta_id": por_proveedor[rfc]}, follow=True)
            textos.append(re.search(r"[A-ZÁÉÍÓÚ ]+ confirmado como proveedor con la subcuenta [\d-]+", texto(r.content.decode())).group(0).strip())
        with self.como():
            listas = Propuesta.objects.filter(estado="preparada", pendiente="", documento__rol="recibido").count()
            faltan = Propuesta.objects.filter(estado="preparada", documento__rol="recibido").exclude(pendiente="").count()
        self.ok(len(textos) == 3 and (listas, faltan) == (21, 11), "Tres proveedores con su subcuenta de 201: 21 compras listas para validar y 11 por clasificar",
                " · ".join(textos))

        self.titulo("5 · La cola se ordena por exposición = (1 − límite inferior de Wilson) × importe")
        pagina = self.ficha(aux, todo=1).content.decode()
        cola = renglones(pagina)
        with self.como():
            vivos = list(Propuesta.objects.filter(estado__in=("preparada", "devuelta", "en_revision")))
            formula = all(x.exposicion == confianza.exposicion(x.total, x.confianza or 0) for x in vivos)
        expos = [x[3] for x in cola]
        self.ok(len(cola) == 48 and expos == sorted(expos, reverse=True) and formula,
                "48 pendientes (15 ventas, 1 nota de crédito y 32 compras) de mayor a menor exposición", "cada exposición sale de su total y su límite inferior")
        for ref, total, nivel, exp, estado in cola[:5]:
            self.stdout.write(f"     {ref:<7} total {dinero(total):>10}   {nivel:<28} exposición {dinero(exp):>10}   {estado}")
        self.ok("validar todas" not in pagina.lower().replace("no existe «validar todas»", "") and pagina.count('id="btn_validar"') == 1,
                "La bandeja abre una sola ficha con un solo botón: «Validar esta póliza y abrir la siguiente»", "no existe «validar todas»")

        self.titulo("6 · Alt+E: el auxiliar corrige «siempre este RFC» → regla en borrador → la aprueba el contador")
        with self.como():
            energia = list(Propuesta.objects.filter(estado="preparada", documento__emisor_rfc=ENERGIA_DEL_NORESTE[0]).order_by("-exposicion", "id"))
        e1 = energia[0]
        ficha = self.ficha(aux, e1.id)
        r = aux.post(f"{BASE}/bandeja/corregir/", {"propuesta_id": e1.id, "cuenta_0": "601-09", "alcance_0": "rfc", "abierta": self.oculto(ficha, "abierta")},
                     follow=True)
        t = texto(r.content.decode())
        with self.como():
            v2 = self.viva(e1.referencia)
            regla = ReglaClasificacion.objects.get(estado="borrador")
            otras = set(Propuesta.objects.filter(estado="preparada", documento__emisor_rfc=ENERGIA_DEL_NORESTE[0]).exclude(pk=v2.pk).values_list("nivel", flat=True))
            linea_v2 = ClasificacionLinea.objects.get(propuesta=v2)
        self.ok((v2.version, v2.nivel, linea_v2.cuenta_id, v2.pendiente) == (e1.version + 1, "MANUAL", SERV, "")
                and "Se propuso al contador la regla" in t and (regla.alcance, regla.rfc, regla.cuenta_id, regla.propuesta_por) == ("rfc", ENERGIA_DEL_NORESTE[0], SERV, "aux_norte"),
                f"{e1.referencia} queda en 601-09 Servicios (v{v2.version}, corrección manual) y nace la regla en borrador", linea_v2.razon)
        self.ok(otras == {"N6"}, "Mientras nadie la apruebe, el borrador no clasifica: las otras 10 facturas de energía siguen «por clasificar»", "")
        r = aux.post(f"{BASE}/reglas/{regla.id}/aprobar/")
        antes = self.diario()
        self.ok(r.status_code == 403, "El auxiliar propone; no aprueba", "403")
        r = con.post(f"{BASE}/reglas/{regla.id}/aprobar/", follow=True)
        t = texto(r.content.decode())
        with self.como():
            regla.refresh_from_db()
            de_energia = Propuesta.objects.filter(estado="preparada", documento__emisor_rfc=ENERGIA_DEL_NORESTE[0])
            n1 = de_energia.filter(nivel="N1", pendiente="").count()
            manual = de_energia.filter(nivel="MANUAL").count()
            razon = ClasificacionLinea.objects.filter(propuesta__in=de_energia, nivel="N1").first().razon
            obsoletas = Propuesta.objects.filter(estado="obsoleta", documento__emisor_rfc=ENERGIA_DEL_NORESTE[0],
                                                 motivo__startswith="Se preparó la versión").count()
        self.ok("Regla aprobada v1" in t and (regla.estado, regla.aprobada_por, regla.vigente_desde) == ("aprobada", "contador", date(2026, 12, 1))
                and (n1, manual) == (10, 1) and self.diario() == antes,
                "El contador aprueba la regla v1: las 10 facturas de energía pasan a N1 y lo publicado no cambia", razon)
        self.ok(obsoletas >= 10, "Cambió la regla: la versión anterior de cada propuesta queda obsoleta y se prepara una nueva", f"{obsoletas} versiones obsoletas con su motivo")

        self.titulo("7 · Diez pólizas seguidas con «Validar esta póliza y abrir la siguiente» (Alt+V) y tiempo por ficha")
        r = soc.post(f"{BASE}/bandeja/validar/", {"propuesta_id": e1.id, "huella_vista": "x"})
        self.ok(r.status_code == 403 and self.polizas() == 0, "Francisco es socio: consulta la bandeja, pero no valida",
                "403 · en la demostración valida aux_norte, el auxiliar asignado")
        ficha = self.ficha(aux, sentido="compras")
        hechas, de_una_en_una = [], True
        for i in range(10):
            antes_n = self.polizas()
            ref = re.search(r'id="titulo_ficha">([\w-]+)', ficha.content.decode()).group(1)
            r = self.validar(aux, ficha, hace=18 + 3 * i)
            de_una_en_una = de_una_en_una and r.status_code == 302 and self.polizas() == antes_n + 1
            ficha = aux.get(r["Location"]) if r.status_code == 302 else ficha
            hechas.append(ref)
        with self.como():
            folios = list(Poliza.objects.filter(tipo="diario").order_by("id").values_list("folio", flat=True))
            validadas = list(Propuesta.objects.filter(estado="validada").order_by("decidida_en").values_list("referencia", "decidida_por"))
            tiempos = clasificacion.tiempos_del_dia(timezone.localdate())
            medidas = RevisionTiempo.objects.filter(resultado="validada", usuario="aux_norte").count()
            cxp = DocumentoCartera.objects.filter(tipo="CXP").count()
        self.ok(de_una_en_una and folios == [f"D-{i:02d}" for i in range(1, 11)] and [x[0] for x in validadas] == hechas
                and {x[1] for x in validadas} == {"aux_norte"} and cxp == 10,
                "Diez decisiones, diez pólizas: D-01 a D-10, cada una con su documento por pagar", " · ".join(hechas))
        self.ok(medidas == 10 and tiempos["n"] == 10 and tiempos["promedio"] == 31 and "✓ Póliza D-10 publicada." in texto(ficha.content.decode()),
                "Tiempo por ficha medido en las diez",
                f"promedio 0:{tiempos['promedio']:02d} · mediana 0:{tiempos['mediana']:02d} (en la demostración se simulan de 18 a 45 s por ficha; en el navegador es el tiempo real)")
        sig = re.search(r'id="titulo_ficha">([\w-]+)', ficha.content.decode())
        self.ok(sig is not None and sig.group(1) not in hechas and "sentido=compras" in r["Location"],
                "Después de la décima, la bandeja abre la siguiente pendiente del mismo filtro (Compras)", sig.group(1) if sig else "")

        self.titulo("8 · Lo validado ya es historial: el proveedor habitual sube a N2 con su «k de n»")
        with self.como():
            hist = {}
            for rfc, nombre in (SERVICIOS_REGIO, PAPELERIA_MITRAS, ENERGIA_DEL_NORESTE):
                k = Propuesta.objects.filter(estado="validada", documento__emisor_rfc=rfc).count()
                vivas = list(Propuesta.objects.filter(estado="preparada", documento__emisor_rfc=rfc).order_by("id"))
                hist[nombre] = (k, sorted({x.nivel for x in vivas}), vivas[0] if vivas else None)
            self.stdout.write("     " + " · ".join(f"{nombre}: {k} validadas, vivas en {niv}" for nombre, (k, niv, _) in hist.items()))
            # Se completa el historial del proveedor de mantenimiento hasta tres facturas validadas, una por una.
            faltan = max(0, 3 - hist[SERVICIOS_REGIO[1]][0])
        for _ in range(faltan):
            with self.como():
                x = Propuesta.objects.filter(estado="preparada", pendiente="", documento__emisor_rfc=SERVICIOS_REGIO[0]).order_by("-exposicion", "id").first()
            self.validar(aux, self.ficha(aux, x.id), hace=20)
        with self.como():
            k = Propuesta.objects.filter(estado="validada", documento__emisor_rfc=SERVICIOS_REGIO[0]).count()
            x = Propuesta.objects.filter(estado="preparada", documento__emisor_rfc=SERVICIOS_REGIO[0]).order_by("id").first()
            l = ClasificacionLinea.objects.get(propuesta=x)
            esperado = (confianza.cuatro(confianza.wilson_inferior(k, k)), confianza.exposicion(x.total, confianza.wilson_inferior(k, k)))
        self.ok(k >= 3 and (x.nivel, l.cuenta_id, x.evidencia_k, x.evidencia_n) == ("N2", MANT, k, k) and (x.confianza, x.exposicion) == esperado,
                f"Servicios Regio: {k} de {k} validadas a 601-03 → {x.referencia} es N2 con límite inferior {x.confianza}",
                f"{l.razon} · exposición {dinero(x.exposicion)} de {dinero(x.total)}")
        self.k_regio = k

        self.titulo("9 · Proveedor habitual con un concepto distinto → no hereda: baja a N3 «variante»")
        r = self.subir(aux, [self.compra(101, SERVICIOS_REGIO, [concepto("Papelería para el reporte de servicio", "640.00", clave="44121600")])])
        with self.como():
            x = self.viva("G-101")
            l = ClasificacionLinea.objects.get(propuesta=x)
        self.ok((x.nivel, l.nivel, l.cuenta_id, l.variante) == ("N3", "N3", PAPEL, True) and "variante" in l.razon.lower(),
                "G-101 de Servicios Regio trae papelería: va a 601-07 por su ClaveProdServ, no a 601-03 por costumbre", l.razon)

        self.titulo("10 · V-24: tres correcciones seguidas suspenden la regla y la revisa el contador")
        self.subir(aux, [self.compra(200 + i, TECNOLOGIA, [concepto("Licencia anual de software", f"{1200 + 100 * i}.00", clave="43231500")]) for i in (1, 2, 3)])
        with self.como():
            g201 = self.viva("G-201")
            regla_soft = ReglaClasificacion.objects.get(alcance="clave", clave_prod_serv="43231500")
            nivel0 = (g201.nivel, ClasificacionLinea.objects.get(propuesta=g201).cuenta_id)
        aux.post(f"{BASE}/bandeja/confirmar-tercero/", {"propuesta_id": g201.id})
        avisos = []
        for i in (1, 2, 3):
            with self.como():
                x = self.viva(f"G-20{i}")
            r = aux.post(f"{BASE}/bandeja/corregir/", {"propuesta_id": x.id, "cuenta_0": SERV, "alcance_0": "factura"}, follow=True)
            avisos.append("quedó suspendida: tres correcciones seguidas (V-24)" in texto(r.content.decode()))
        with self.como():
            regla_soft.refresh_from_db()
            ev = Bitacora.objects.filter(evento="REGLA_SUSPENDIDA").count()
        self.ok(nivel0 == ("N3", SOFT) and avisos == [False, False, True] and (regla_soft.estado, regla_soft.decidida_por) == ("suspendida", "sistema") and ev == 1,
                "La tercera corrección seguida suspende la regla N3 de software (43231500 → 601-08)", regla_soft.motivo)
        self.subir(aux, [self.compra(204, TECNOLOGIA, [concepto("Licencia anual de software", "1600.00", clave="43231500")])])
        with self.como():
            l4 = ClasificacionLinea.objects.select_related("regla").get(propuesta=self.viva("G-204"))
        pagina = texto(con.get(f"{BASE}/reglas/").content.decode())
        self.ok((l4.nivel, l4.regla.alcance, l4.cuenta_id) == ("N4", "criterio", SOFT) and "Suspendidas (tres correcciones seguidas, V-24)" in pagina,
                "Suspendida, deja de clasificar: G-204 cae al criterio N4 de la familia 4323", l4.razon)
        r = con.post(f"{BASE}/reglas/{regla_soft.id}/reactivar/", {"motivo": "Revisada con el auxiliar: las licencias sí van a 601-08"}, follow=True)
        with self.como():
            regla_soft.refresh_from_db()
            l4 = ClasificacionLinea.objects.get(propuesta=self.viva("G-204"))
            seguidas = clasificacion.correcciones_seguidas(regla_soft)
        self.ok((regla_soft.estado, l4.nivel, seguidas) == ("aprobada", "N3", 0), "El contador la revisa y la reactiva con su motivo: vuelve a clasificar",
                "la cuenta de correcciones seguidas empieza de cero")

        self.titulo("11 · DEC-14: un concepto pequeño sólo se agrupa con política aprobada por el contador")
        self.subir(aux, [self.compra(301, SERVICIOS_REGIO, [concepto("Servicio de mantenimiento a instalaciones", "5000.00", clave="72102900"),
                                                             concepto("Hojas para el reporte", "80.00", clave="44121600")])])
        gasto = lambda prop: [(l["cuenta"], D(str(l["debe"]))) for l in prop.contenido["lineas"] if l["cuenta"].startswith("601")]
        with self.como():
            sin_politica = gasto(self.viva("G-301"))
        r = aux.post(f"{BASE}/reglas/politica/", {"tope": "100.00", "fuente": "x"})
        r2 = con.post(f"{BASE}/reglas/politica/", {"tope": "100.00", "fuente": "Acuerdo del despacho del 10/12/2026"}, follow=True)
        with self.como():
            g301 = self.viva("G-301")
            con_politica = gasto(g301)
            l2 = ClasificacionLinea.objects.get(propuesta=g301, renglon=1)
            pol = PoliticaAgrupacion.objects.get(estado="aprobada")
            iva = [D(str(l["debe"])) for l in g301.contenido["lineas"] if l["cuenta"] == "119-01-000"]
        self.ok(sin_politica == [(MANT, D("5000.00")), (PAPEL, D("80.00"))] and r.status_code == 403,
                "Sin política, cada concepto va a su cuenta: 601-03 5,000.00 y 601-07 80.00", "el auxiliar no puede aprobar la política (403)")
        self.ok(con_politica == [(MANT, D("5080.00"))] and l2.agrupada and (pol.tope, pol.aprobada_por) == (D("100.00"), "contador") and iva == [D("812.80")]
                and "Política de conceptos pequeños v1 aprobada: hasta 100.00." in texto(r2.content.decode()),
                "Con la política (tope 100.00) el concepto de 80.00 se agrupa en la cuenta del principal: 601-03 5,080.00",
                f"{l2.razon} · el IVA no cambia: 812.80")

        self.titulo("12 · Alt+A: aclaración. La propuesta queda «en revisión» hasta que el contador responda")
        ficha = self.ficha(aux, g301.id)
        r = aux.post(f"{BASE}/bandeja/aclarar/", {"propuesta_id": g301.id, "pregunta": "¿Las hojas se agrupan con el mantenimiento o van a papelería?",
                                                  "abierta": self.oculto(ficha, "abierta")}, follow=True)
        n_antes = self.polizas()
        forzado = self.validar(aux, ficha)
        with self.como():
            estado1 = self.viva("G-301").estado
            acl = Aclaracion.objects.get()
        self.ok(estado1 == "en_revision" and forzado.status_code == 422 and "tiene una aclaración abierta: la responde el contador" in texto(forzado.content.decode())
                and self.polizas() == n_antes and "Aclaración pedida sobre G-301" in texto(r.content.decode()),
                "G-301 queda «en revisión»: el auxiliar no puede validarla mientras la duda esté abierta", "C12 · 0 pólizas nuevas")
        r = con.post(f"{BASE}/bandeja/responder/", {"aclaracion_id": acl.id, "respuesta": "Se agrupan: aplica la política de conceptos pequeños."}, follow=True)
        with self.como():
            estado2 = self.viva("G-301").estado
        r2 = self.validar(aux, self.ficha(aux, g301.id), hace=25)
        with self.como():
            final = self.viva("G-301")
            pol301 = Poliza.objects.get(pk=final.poliza_id)
            lineas = sorted(PolizaLinea.objects.filter(poliza=pol301).values_list("cuenta_id", "debe", "haber"))
        self.ok(estado2 == "devuelta" and r2.status_code == 302 and final.estado == "validada"
                and lineas == [("119-01-000", D("812.80"), D("0.00")), ("201-01-001", D("0.00"), D("5892.80")), (MANT, D("5080.00"), D("0.00"))],
                f"El contador responde, vuelve como «devuelta» y aux_norte la valida: {pol301.folio}",
                "601-03 5,080.00 · IVA acreditable pendiente 812.80 · Proveedor 5,892.80")

        self.titulo("13 · Ningún atajo publica más de una póliza")
        with self.como():
            dos = list(Propuesta.objects.filter(estado="preparada", pendiente="").order_by("-exposicion", "id")[:2])
        n_antes = self.polizas()
        r = aux.post(f"{BASE}/bandeja/validar/", {"propuesta_id": [dos[0].id, dos[1].id], "huella_vista": dos[0].hash})
        nombres = sorted(k for k in get_resolver().namespace_dict["libro"][1].reverse_dict.keys() if isinstance(k, str))
        with self.como():
            validadas = Propuesta.objects.filter(estado="validada").count()
            una_a_una = Propuesta.objects.filter(estado="validada").values("poliza_id").annotate(n=Count("id")).filter(n__gt=1).count()
            decisiones = Bitacora.objects.filter(evento="POLIZA_CONTABILIZADA", usuario="aux_norte").count()
        self.ok(r.status_code == 400 and "Se valida una póliza a la vez." in r.content.decode() and self.polizas() == n_antes,
                "Enviar dos propuestas en una sola petición se rechaza", "400 · «Se valida una póliza a la vez.» · 0 pólizas nuevas")
        self.ok(validadas == self.polizas() == decisiones and una_a_una == 0 and len(nombres) > 20 and not any("todas" in x or "masiv" in x or "lote_validar" in x for x in nombres),
                f"{validadas} propuestas validadas = {self.polizas()} pólizas de diario; ninguna póliza viene de dos decisiones",
                f"{decisiones} eventos POLIZA_CONTABILIZADA de aux_norte en la bitácora, uno por decisión")

        self.titulo("14 · Recuperación de sesión: la bandeja retoma el filtro en su primer pendiente")
        otro = self.cliente(self.u["aux_norte"])
        otro.get(f"{BASE}/bandeja/", {"sentido": "compras", "nivel": "N1"})
        vuelve = otro.get(f"{BASE}/bandeja/", follow=True).content.decode()
        cola = renglones(vuelve)
        abierta = re.search(r'id="titulo_ficha">([\w-]+)', vuelve)
        self.ok(cola and {x[2].split(" ")[0] for x in cola} == {"N1"} and abierta is not None and abierta.group(1) == cola[0][0]
                and 'value="compras" selected' in vuelve,
                "Al volver sin parámetros se recupera «Compras · N1» y se abre su primer pendiente", f"{abierta.group(1) if abierta else ''} · {len(cola)} en el filtro")
        todo = renglones(otro.get(f"{BASE}/bandeja/", {"todo": 1}).content.decode())
        self.ok(len(todo) > len(cola), "«Ver todo» quita el filtro", f"{len(todo)} pendientes")

        self.titulo("15 · Estado en que queda Servicios Norte")
        with self.como("contador", "contador"):
            v = bit.verificar()
            fiel = consultas.verificar_saldos() == []
            b = consultas.balanza(PER, 1)
            self.ok(v["ok"] and fiel and b.cuadra, f"Bitácora íntegra ({v['total']} registros), caché de saldos fiel y balanza cuadrada", "")
            cxp = DocumentoCartera.objects.filter(tipo="CXP").aggregate(n=Count("id"), t=Sum("insoluto"))
            proveedores = -consultas.saldo("201-00-000")
            self.ok(cxp["t"] == proveedores, f"Proveedores (201) = suma de los {cxp['n']} documentos por pagar", dinero(proveedores))
        resumen = self.niveles()
        self.stdout.write("     Pendientes por nivel: " + " · ".join(f"{k} {v_}" for k, v_ in sorted(resumen.items())))

    # ══════════════════════════════════════════════════════════════════════ Parte B
    def parte_b(self):
        u = self.u
        gv = gen_vol()
        with override_settings(FECHA_OPERATIVA="2027-02-02"):
            self.titulo("16 · GEN-VOL (M06): 250 borradores no mueven un saldo; validar tres produce tres pólizas")
            with self.vol("contador", "contador"):
                clasificacion.cargar_criterios_del_despacho()
                for rfc, nombre in gv["proveedores"].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=("proveedor",))
                for rfc, nombre in gv["clientes"].values():
                    terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=("cliente",))
            with self.vol():
                lotes.procesar_zip("emitidos_enero.zip", zip_de([(f"{folio}.xml", xml) for folio, _, xml in gv["ventas"]]))
                lotes.procesar_zip("recibidos_enero.zip", zip_de([(f"{folio}.xml", xml) for folio, _, xml in gv["compras"]]))
                listas = Propuesta.objects.filter(estado="preparada", pendiente="").count()
                niveles = dict(Propuesta.objects.values_list("documento__rol", "nivel").annotate(n=Count("id")).values_list("nivel", "n"))
                esperadas = {folio: fila["cuenta"] for folio, fila, _ in gv["compras"]}
                propuestas = dict(ClasificacionLinea.objects.values_list("propuesta__referencia", "cuenta_id"))
                inventario = ClasificacionLinea.objects.filter(cuenta_id="115-01-000").aggregate(t=Sum("importe"))["t"]
                quieto = (Poliza.objects.count(), PolizaLinea.objects.count(), DocumentoCartera.objects.count(), consultas.balanza(PER_VOL).renglones)
                self.ok(listas == 250 and quieto == (0, 0, 0, []), "250 facturas → 250 borradores listos; el mayor sigue intacto",
                        "0 pólizas · 0 líneas · 0 documentos de cartera · balanza vacía")
                self.ok(propuestas == esperadas and inventario == D("1182794.74"),
                        "Las 150 compras van a la cuenta que espera el laboratorio (columna «cuenta» de compras.csv)",
                        f"inventario propuesto 1,182,794.74 · niveles {niveles}")
                repetido = preparacion.preparar_lote()
                self.ok((repetido.documentos, repetido.nuevas) == (0, 0), "«Preparar propuestas» otra vez no duplica borradores", "0 documentos · 0 nuevas")
            can = self.cliente(u["aux_norte"])
            base = f"/e/{RCN}/{PER_VOL}"
            ficha = can.get(f"{base}/bandeja/")
            hechas = []
            for _ in range(3):
                pid = self.oculto(ficha, "propuesta_id")
                hechas.append(re.search(r'id="titulo_ficha">([\w-]+)', ficha.content.decode()).group(1))
                r = can.post(f"{base}/bandeja/validar/", {"propuesta_id": pid, "huella_vista": self.oculto(ficha, "huella_vista"), "abierta": self.oculto(ficha, "abierta")})
                ficha = can.get(r["Location"])
            with self.vol():
                cuenta = (Poliza.objects.count(), Propuesta.objects.filter(estado="validada").count(), Propuesta.objects.filter(estado="preparada").count(),
                          DocumentoCartera.objects.count())
                fiel = consultas.verificar_saldos() == []
            self.ok(cuenta == (3, 3, 247, 3) and fiel, "Validar tres (las de mayor exposición) produce exactamente tres pólizas",
                    f"{' · '.join(hechas)} · 247 borradores siguen sin afectar saldos")
            with self.vol("contador", "contador"):
                v = bit.verificar()
                self.ok(v["ok"], f"Bitácora de RCN íntegra ({v['total']} registros)", "")
