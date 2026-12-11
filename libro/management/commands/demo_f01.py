"""make demo-f01 · Recorre la fase F01 de punta a punta con datos sintéticos e imprime ✓ o ✗ por comprobación.

Catálogo 3-2-3, terceros, apertura AP-00, una póliza manual por la misma ruta que usa la pantalla,
y los rechazos C05, C07 ($0.01), C02 y C03. Reinicia los datos de demostración.
"""
import html
import re
import shutil
from datetime import date
from decimal import Decimal as D

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.management.base import BaseCommand
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import Client

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import eliminar_todas_las_estructuras, esquema_al_dia, rol_empresa, rol_servicio
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import catalogo, consultas, terceros
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.models import Bitacora, Cuenta, DocumentoCartera, FuenteArchivo, MapaRubro, MapaVersion, Periodo, Poliza, PolizaLinea, Tercero
from libro.periodos import cerrar_periodo, reabrir_periodo

SNO, MIC, RCN = "SNO2001019X1", "MIC180522AB3", "RCN1905153K7"
PER = "2026-12"
CLAVE = "demo1234"
BANCO, CAPITAL, RENTA = "102-01-001", "301-01-000", "601-02-000"
CSV_MIC = ("Código,Nombre,Tipo,Cuenta superior,Agrupador\n"
           "10200000,Bancos,Activo Deudora,,102\n10201000,Bancos nacionales,A,10200000,102.01\n10201001,Banco del Norte 4471,A,10201000,102.01\n"
           "30100000,Capital social,Capital Acreedora,,301\n60100000,Gastos generales,Resultados Deudora,,601\n60102000,Renta,G,60100000,601.02\n"
           "10200000,Bancos (repetida),Activo Deudora,,102\n60103000,Mantenimiento,G,60100000,60X\n60201000,Gasto sin superior,G,60200000,602.01\n").encode()


class Command(BaseCommand):
    help = "Demostración de F01: catálogo, terceros, contabilizar() con C01–C12, diario, mayor y balanza."

    def ok(self, cond, texto, detalle=""):
        self.resultados.append(bool(cond))
        marca = self.style.SUCCESS("✓") if cond else self.style.ERROR("✗")
        self.stdout.write(f"  {marca} {texto}" + (f"  · {detalle}" if detalle else ""))

    def titulo(self, t):
        self.stdout.write("\n" + self.style.MIGRATE_HEADING(t))

    def cliente(self, usuario):
        c = Client()
        c.force_login(usuario)
        return c

    def rechazo(self, fn):
        try:
            fn()
        except Rechazo as e:
            return e
        return None

    @staticmethod
    def oculto(r, nombre):
        return html.unescape(re.search(rf'name="{nombre}" value="([^"]*)"', r.content.decode()).group(1))

    def capturar(self, c, lineas, **cab):
        """La misma ruta que recorre la persona: captura → ficha → «Validar esta póliza»."""
        base = f"/e/{SNO}/{PER}/polizas"
        clave = self.oculto(c.get(f"{base}/nueva/"), "clave")
        datos = dict(clave=clave, tipo="diario", fecha="2026-12-05", concepto="", evidencia="")
        datos.update(cab)
        datos.update({"cuenta": [l[0] for l in lineas], "debe": [l[1] for l in lineas], "haber": [l[2] for l in lineas],
                      "concepto_linea": [""] * len(lineas), "importe_original": [""] * len(lineas), "tipo_cambio": [""] * len(lineas),
                      "tc_fuente": [""] * len(lineas)})
        ficha = c.post(f"{base}/nueva/", datos)
        envio = {k: self.oculto(ficha, k) for k in ("propuesta", "clave", "huella_vista")}
        return c.post(f"{base}/validar/", envio), envio

    def imprimir_balanza(self, b):
        sal = lambda x: f"{fm(abs(x))} {'D' if x > 0 else 'A'}" if x else "0.00"
        fila = "      {:<30}{:>24}{:>13}{:>13}{:>24}"
        self.stdout.write(fila.format("Cuenta", "Inicial", "Debe", "Haber", "Final"))
        for r in b.renglones:
            self.stdout.write(fila.format(f"{r.corto} {r.nombre}"[:29], sal(r.inicial), fm(r.debe), fm(r.haber), sal(r.final)))
        self.stdout.write(fila.format("Totales", f"{fm(b.inicial_d)} = {fm(b.inicial_a)}", fm(b.debe), fm(b.haber), f"{fm(b.final_d)} = {fm(b.final_a)}"))

    def handle(self, *a, **o):
        import logging
        logging.getLogger("django.request").setLevel(logging.ERROR)  # los 403/404/422 son parte de la demostración
        self.resultados = []
        U = get_user_model()

        self.titulo("0 · Reinicio de los datos de demostración")
        eliminar_todas_las_estructuras()
        call_command("flush", interactive=False, verbosity=0)
        for d in (settings.ORIGINALES_DIR, settings.RESPALDOS_DIR):
            shutil.rmtree(d, ignore_errors=True)
        usuarios = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_cumbres", False), ("fiscal", False)]:
            u = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u, es_socio=socio)
            usuarios[nombre] = u
        F, CO, AN, AC, FI = (usuarios[k] for k in ("francisco", "contador", "aux_norte", "aux_cumbres", "fiscal"))
        sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                            creada_por=F, contador=CO, auxiliares=[AN], fiscalista=FI)
        mic = crear_empresa(rfc=MIC, razon_social="Mantenimiento Industrial Cumbres, S.A. de C.V.", regimen="601",
                            vigente_desde=date(2025, 1, 1), sucursales=[("MTZ", "Matriz"), ("NTE", "Norte")], creada_por=F, contador=CO, auxiliares=[AC])
        confirmar_perfil(sno, CO)
        confirmar_perfil(mic, CO)
        self.ok(esquema_al_dia(sno) and esquema_al_dia(mic), "Dos empresas activas con su esquema al día", "0001_base + 0002_nucleo")
        can, cco, cfi = self.cliente(AN), self.cliente(CO), self.cliente(FI)
        como = lambda usuario, rol, empresa=sno: contexto_empresa(empresa, usuario, rol, PER)

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("1 · Catálogo 3-2-3 y mapa de rubros (F01.1 · M02)")
        r = can.get(f"/e/{SNO}/{PER}/polizas/")
        self.ok("Sin catálogo." in r.content.decode(), "Antes de la plantilla la pantalla dice «Sin catálogo» (lo que falta se ve)")
        r = can.post(f"/e/{SNO}/{PER}/cuentas/", {"accion": "plantilla"}, follow=True)
        self.ok("CAT-7" in r.content.decode(), "El auxiliar no puede elegir la plantilla", "CAT-7 · la elige el contador")
        with como(CO, "contador"):
            n = catalogo.aplicar_plantilla("base")
            niveles = [Cuenta.objects.filter(nivel=k).count() for k in (1, 2, 3)]
            self.ok(n == 71 and niveles == [25, 43, 3], "El contador aplica la plantilla base", f"{n} cuentas · nivel 1: {niveles[0]} · nivel 2: {niveles[1]} · nivel 3: {niveles[2]}")
            heredan = all((c.tipo, c.naturaleza) == (c.padre.tipo, c.padre.naturaleza) for c in Cuenta.objects.exclude(nivel=1).select_related("padre"))
            con_hijas = set(Cuenta.objects.exclude(padre=None).values_list("padre_id", flat=True))
            solo_hojas = not Cuenta.objects.filter(afectable=True, codigo__in=con_hijas).exists()
            self.ok(heredan, "Naturaleza y tipo heredados de la cuenta superior en todas las subcuentas (regla 1)")
            self.ok(solo_hojas, "Sólo el último nivel es afectable: ninguna cuenta con subcuentas recibe pólizas (regla 2)")
            for tipo, nat in (("activo", "deudora"), ("activo", "acreedora"), ("pasivo", "acreedora"), ("capital", "acreedora"),
                              ("resultados", "acreedora"), ("resultados", "deudora")):
                mayores = list(Cuenta.objects.filter(nivel=1, tipo=tipo, naturaleza=nat).values_list("codigo", flat=True))
                self.stdout.write(f"      {tipo:<11}{nat:<10} {' '.join(c[:3] for c in mayores)}")
            v = catalogo.aprobar_mapa()
            presentaciones = {(m.rubro_b3.presentacion, m.rubro_b3_2028.presentacion) for m in MapaRubro.objects.select_related("rubro_b3", "rubro_b3_2028")}
            self.ok(v.estado == "aprobado" and not catalogo.cuentas_sin_mapa() and presentaciones == {("B3", "B3_2028")},
                    "Mapa de rubros v1 aprobado, con doble presentación NIF B-3 vigente y B-3 2028 (DEC-36)", "0 cuentas pendientes de mapeo")
        with como(AN, "auxiliar"):
            for esperado, datos, texto in (
                    ("CAT-7", dict(codigo="601-55", nombre="Capacitación"), "El auxiliar pide una cuenta de resultados"),
                    ("CAT-4", dict(codigo="102-01-003", nombre="banco mxn 1"), "Nombre repetido bajo la misma cuenta superior"),
                    ("CAT-2", dict(codigo="610-01-001", nombre="Sin cuenta superior"), "Subcuenta sin su cuenta superior")):
                try:
                    catalogo.crear_cuenta(**datos)
                    e = None
                except catalogo.ErrorCatalogo as exc:
                    e = exc
                self.ok(e is not None and e.codigo == esperado, f"{texto} → rechazo {esperado}", e.mensaje if e else "")
            sub = catalogo.crear_cuenta(codigo="102-01-003", nombre="Banco MXN 3")
            self.ok(sub.naturaleza == "deudora" and not sub.pendiente_mapeo, "El auxiliar sí abre una subcuenta de balance", f"{sub.codigo} {sub.nombre}")
        with como(CO, "contador"):
            c = catalogo.crear_cuenta(codigo="601-55", nombre="Capacitación")
            try:
                catalogo.borrar_cuenta(c.codigo)
                e = None
            except catalogo.ErrorCatalogo as exc:
                e = exc
            self.ok(c.tipo == "resultados" and e is not None and e.codigo == "CAT-5", "El contador crea 601-55; una cuenta no se borra, se inactiva",
                    e.mensaje if e else "")
        with como(CO, "contador", mic):
            r = catalogo.importar_contpaqi("catalogo_contpaqi_mic.csv", CSV_MIC)
            self.ok(len(r["creadas"]) == 6 and len(r["aisladas"]) == 3 and FuenteArchivo.objects.filter(origen="catalogo_contpaqi").count() == 1,
                    "MIC importa su catálogo de CONTPAQi: lo bueno entra y cada fila con problema se aísla",
                    f"{len(r['creadas'])} cuentas · {len(r['aisladas'])} filas aisladas · original guardado")
            for fila, codigo, motivo in r["aisladas"]:
                self.stdout.write(f"      fila {fila} · {codigo}: {motivo}")
            self.ok(len(catalogo.cuentas_sin_mapa()) == 3, "Las cuentas importadas quedan «pendiente de mapeo» hasta que el contador asigne rubro",
                    f"{len(catalogo.cuentas_sin_mapa())} afectables sin rubro")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("2 · Terceros (F01.2 · M03)")
        with como(AN, "auxiliar"):
            t = terceros.alta_tercero(rfc=RCN, nombre="Refacciones del Centro, S.A. de C.V.", roles=("cliente", "proveedor"), alias=("Refa Centro",))
            subs = dict(t.roles.values_list("rol", "subcuenta_id"))
            self.ok(subs == {"cliente": "105-01-001", "proveedor": "201-01-001"}, "Un expediente por RFC con una subcuenta por rol",
                    f"cliente {subs.get('cliente')} · proveedor {subs.get('proveedor')}")
            try:
                terceros.alta_tercero(rfc=RCN, nombre="Refacciones Centro", roles=("cliente",))
                e = None
            except terceros.ErrorTercero as exc:
                e = exc
            self.ok(e is not None and e.codigo == "TER-DUPLICADO" and Tercero.objects.filter(rfc=RCN).count() == 1,
                    "El mismo RFC otra vez no crea otro expediente", e.mensaje if e else "")
            g1 = terceros.alta_tercero(rfc="XAXX010101000", nombre="Público en general", roles=("cliente",))
            g2 = terceros.alta_tercero(rfc="XAXX010101000", nombre="Venta de mostrador", roles=("cliente",))
            self.ok(g1.id != g2.id and g1.roles.get().subcuenta_id != g2.roles.get().subcuenta_id, "El RFC genérico no se fusiona: dos expedientes",
                    f"{g1.roles.get().subcuenta_id} y {g2.roles.get().subcuenta_id}")
            self.ok([x.id for x in terceros.buscar_terceros("refa centro")] == [t.id], "Se encuentra por alias, nombre o RFC")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("3 · Un solo escritor del diario (F01.3 · regla 1)")
        with como(AN, "auxiliar"):
            try:
                with transaction.atomic(), connection.cursor() as c:
                    c.execute("INSERT INTO poliza (clave_idem, tipo, folio, ejercicio, numero, periodo, fecha_economica, concepto, evidencia, "
                              "huella_propuesta, validado_por, validado_rol) VALUES ('x', 'diario', 'D-99', 2026, 99, '2026-12', '2026-12-05', 'x', 'x', "
                              "repeat('a', 64), 'intruso', 'auxiliar')")
                error = ""
            except DatabaseError as exc:
                error = str(exc).splitlines()[0]
            self.ok("permission denied" in error, "El rol web no puede insertar en «poliza» aunque lo intente con SQL", error)
        with connection.cursor() as c:
            matriz = []
            for tabla in ("poliza", "poliza_linea", "aplicacion", "evento_economico"):
                c.execute("SELECT has_table_privilege(%s, %s, 'INSERT'), has_table_privilege(%s, %s, 'INSERT')",
                          [rol_empresa(sno), f"{sno.esquema}.{tabla}", rol_servicio(sno), f"{sno.esquema}.{tabla}"])
                matriz.append(c.fetchone())
            c.execute("SELECT has_schema_privilege(%s, %s, 'USAGE')", [rol_servicio(sno), mic.esquema])
            ajeno = c.fetchone()[0]
        self.ok(matriz == [(False, True)] * 4 and not ajeno, "INSERT en póliza, líneas, aplicaciones y eventos: sólo el rol del servicio contable de SU empresa",
                f"{rol_servicio(sno)}")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("4 · Apertura AP-00 de Servicios Norte (F01.5 · MX-01)")
        r, _ = self.capturar(can, [(BANCO, "30,000.00", ""), (CAPITAL, "", "30,000.00")], tipo="apertura", fecha="2026-11-30",
                             concepto="Apertura de Servicios Norte", evidencia="Acta constitutiva y estado de cuenta inicial")
        with como(CO, "contador"):
            ap = Poliza.objects.filter(folio="AP-00").first()
            lineas = list(ap.lineas.values_list("cuenta_id", "debe", "haber")) if ap else []
            self.ok(r.status_code == 302 and lineas == [(BANCO, D("30000.00"), D("0.00")), (CAPITAL, D("0.00"), D("30000.00"))],
                    "AP-00 · Banco 30,000.00 / Capital 30,000.00", f"fechada {ap.fecha_economica:%d/%m/%Y} · validó {ap.validado_por}" if ap else "")
            b = consultas.balanza(PER, 1)
            self.ok(b.cuadra and (b.inicial_d, b.inicial_a) == (D("30000.00"), D("30000.00")), "Balanza cuadrada con la apertura como saldo inicial",
                    f"{fm(b.inicial_d)} = {fm(b.inicial_a)}")
            self.ok(Periodo.objects.filter(anio_mes="2026-11", estado="abierto").exists(), "El mes anterior al inicio se abrió sólo para recibir la apertura")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("5 · Una póliza manual, de la captura al diario (F01.5 · B-23)")
        r = can.get(f"/e/{SNO}/{PER}/polizas/nueva/")
        txt = r.content.decode()
        self.ok(all(x in txt for x in ("<kbd>Ins</kbd>", "<kbd>F3</kbd>", "<kbd>Alt</kbd>+<kbd>V</kbd>", 'id="t_dif"')),
                "Captura estilo CONTPAQi: Ins nueva línea, F3 cuenta, Alt+V y diferencia en vivo")
        self.ok(cfi.get(f"/e/{SNO}/{PER}/polizas/nueva/").status_code == 403, "El fiscalista consulta pero no captura", "HTTP 403")
        r, envio = self.capturar(can, [("601-02", "12,000.00", ""), ("10201001", "", "12,000.00")], concepto="Renta de oficina, diciembre",
                                 evidencia="Contrato de arrendamiento y recibo")
        with como(CO, "contador"):
            d01 = Poliza.objects.filter(folio="D-01").first()
            self.ok(r.status_code == 302 and d01 is not None and d01.validado_por == "aux_norte" and d01.huella_propuesta == envio["huella_vista"],
                    "D-01 publicada por una decisión individual sobre la ficha visible", f"huella {envio['huella_vista'][:12]}… · validó aux_norte")
        r2 = can.post(f"/e/{SNO}/{PER}/polizas/validar/", envio, follow=True)
        with como(CO, "contador"):
            self.ok("0 efectos" in r2.content.decode() and Poliza.objects.count() == 2, "Reintento con la misma clave → mismo folio, 0 efectos (V-36)", "D-01")
            aux = consultas.mayor(BANCO, PER)
            self.ok((aux.inicial, aux.haber, aux.final) == (D("30000.00"), D("12000.00"), D("18000.00")), "Auxiliar 102-01-001 con saldo corrido",
                    f"inicial {fm(aux.inicial)} − {fm(aux.haber)} = {fm(aux.final)}")
            b1, b2, b3 = (consultas.balanza(PER, k) for k in (1, 2, 3))
            self.ok(all(x.cuadra and (x.debe, x.final_d) == (D("12000.00"), D("30000.00")) for x in (b1, b2, b3)), "Balanza cuadrada a niveles 1, 2 y 3",
                    f"{len(b1.renglones)}, {len(b2.renglones)} y {len(b3.renglones)} renglones")
            self.imprimir_balanza(b1)
            self.ok(consultas.verificar_saldos() == [], "La tabla de saldos (caché) coincide con las líneas publicadas")
        r = can.get(f"/e/{SNO}/{PER}/balanza/")
        self.ok("✓ Cuadrada" in r.content.decode() and "validar todas" not in r.content.decode().lower(), "La pantalla de balanza muestra «✓ Cuadrada»; no existe «validar todas»")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("6 · Lo que no entra: rechazos con código, cifra y acción")
        with como(CO, "contador"):
            antes = (Poliza.objects.count(), PolizaLinea.objects.count())

        def validar(p, clave):
            return lambda: contabilizar(p, clave_idem=clave, huella_vista=huella_propuesta(p), rfc_ruta=SNO)

        with como(AN, "auxiliar"):
            # C05 · el mismo evento económico dos veces
            prov = propuesta("diario", date(2026, 12, 3), "Provisión V-001", ("PROVISION", "5f0c7a52-0001", 1, "V-001"),
                             [linea("105-01-001", debe="11600.00", documento="V-001"), linea("401-01-000", haber="10000.00"),
                              linea("209-01-000", haber="1600.00")], evidencia="CFDI V-001",
                             altas=[dict(tipo="CXC", folio="V-001", tercero_id=t.id, cuenta="105-01-001", total="11600.00")])
            d02 = contabilizar(prov, clave_idem=clave_idempotente(SNO, "PROVISION", "5f0c7a52-0001", 1), huella_vista=huella_propuesta(prov), rfc_ruta=SNO)
            antes = (antes[0] + 1, antes[1] + 3)
            e = self.rechazo(validar(prov, clave_idempotente(SNO, "PROVISION", "otra-clave", 1)))
            self.ok(e is not None and e.codigo == "C05" and e.mensaje == f"V-001 ya tiene provisión: {d02.folio}.", "C05 · evento repetido", e.mensaje if e else "")
            ap2 = propuesta("apertura", date(2026, 11, 30), "Otra apertura", ("APERTURA", "segunda", 1, "Apertura"),
                            [linea(BANCO, debe="1.00"), linea(CAPITAL, haber="1.00")], evidencia="x")
            e = self.rechazo(validar(ap2, clave_idempotente(SNO, "APERTURA", "segunda")))
            self.ok(e is not None and e.codigo == "C05", "C05 · segunda apertura", e.mensaje if e else "")
        # C07 · un centavo, por la pantalla
        r, _ = self.capturar(can, [(RENTA, "12,000.00", ""), (BANCO, "", "11,999.99")], concepto="Renta descuadrada", evidencia="Contrato")
        txt = html.unescape(r.content.decode())
        self.ok(r.status_code == 422 and "C07 · Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01)." in txt and "No se escribió nada." in txt,
                "C07 · descuadre de $0.01", "Cargos 12,000.00 ≠ abonos 11,999.99 (diferencia 0.01).")
        with como(AC, "auxiliar", mic):
            pm = propuesta("diario", date(2026, 12, 5), "Renta MIC", ("MANUAL", "mic-1", 1), [linea("601-02-000", debe="500.00"), linea("102-01-001", haber="500.00")],
                           evidencia="Contrato")
            clave_mic = clave_idempotente(MIC, "MANUAL", "mic-1")
            folio_mic = contabilizar(pm, clave_idem=clave_mic, huella_vista=huella_propuesta(pm), rfc_ruta=MIC).folio
        with como(AN, "auxiliar"):
            p = propuesta("diario", date(2026, 12, 5), "Con clave ajena", ("MANUAL", "ajena", 1), [linea(RENTA, debe="500.00"), linea(BANCO, haber="500.00")],
                          evidencia="Contrato")
            e = self.rechazo(validar(p, clave_mic))
            self.ok(e is not None and e.codigo == "C02" and e.mensaje == "La clave pertenece a otra empresa." and folio_mic not in e.mensaje + e.accion,
                    "C02 · clave idempotente de otra empresa, sin revelar su folio", e.mensaje if e else "")
        with como(CO, "contador"):
            cerrar_periodo(PER, "Demostración de C03")
        r, _ = self.capturar(can, [(RENTA, "100.00", ""), (BANCO, "", "100.00")], concepto="En periodo cerrado", evidencia="Contrato")
        txt = html.unescape(r.content.decode())
        self.ok(r.status_code == 422 and "C03 · Diciembre 2026 está cerrado. Solicita reapertura." in txt, "C03 · periodo cerrado",
                "Diciembre 2026 está cerrado. Solicita reapertura.")
        with como(CO, "contador"):
            reabrir_periodo(PER, "Fin de la demostración de C03")
            self.ok((Poliza.objects.count(), PolizaLinea.objects.count()) == antes and Periodo.objects.get(anio_mes=PER).estado == "abierto",
                    "Ningún rechazo escribió nada; el contador reabre el periodo con motivo en bitácora", f"{antes[0]} pólizas · {antes[1]} líneas")
            doc = DocumentoCartera.objects.get(folio="V-001")
            self.ok(doc.insoluto == D("11600.00") and consultas.saldo("105-01-001") == D("11600.00"), "La provisión V-001 dejó su documento con saldo en la subcuenta del cliente",
                    f"insoluto {fm(doc.insoluto)}")

        # ───────────────────────────────────────────────────────────────────────────────────────────
        self.titulo("7 · Bitácora y aislamiento")
        with como(CO, "contador"):
            v = bit.verificar()
            eventos = {e: Bitacora.objects.filter(evento=e).count() for e in ("POLIZA_CONTABILIZADA", "POLIZA_REPETIDA", "CONTABILIZAR_DENEGADO",
                                                                                "PERIODO_CERRADO", "PERIODO_REABIERTO")}
            self.ok(v["ok"] and eventos == {"POLIZA_CONTABILIZADA": 3, "POLIZA_REPETIDA": 1, "CONTABILIZAR_DENEGADO": 1, "PERIODO_CERRADO": 1,
                                             "PERIODO_REABIERTO": 1},
                    f"Bitácora de SNO íntegra ({v['total']} registros)", "3 pólizas, 1 reintento, 1 clave ajena, cierre y reapertura")
            b = consultas.balanza(PER, 1)
            self.ok(b.cuadra and consultas.verificar_saldos() == [], "Balanza final de SNO cuadrada", f"{fm(b.final_d)} = {fm(b.final_a)}")
            self.imprimir_balanza(b)
        with como(CO, "contador", mic):
            self.ok(list(Poliza.objects.values_list("folio", flat=True)) == ["D-01"] and Tercero.objects.count() == 0 and Cuenta.objects.count() == 6,
                    "MIC sólo ve lo suyo: su propia D-01, su catálogo importado y ningún tercero de SNO")
        r = cco.get(f"/e/{MIC}/{PER}/buscar/?q=Refacciones")
        self.ok("Refacciones del Centro" not in r.content.decode(), "La búsqueda en MIC no encuentra al tercero de SNO")

        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F01 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write(f"\nPara probarlo en el navegador: make run → http://127.0.0.1:8000  (contraseña de todos: {CLAVE})")
        self.stdout.write("  aux_norte · captura pólizas en SNO (Pólizas → Ins; F3 busca cuenta; Alt+V valida)      contador · catálogo, mapa y contrapartidas")
        self.stdout.write("  francisco · socio (administra accesos; no captura)      fiscal · sólo consulta")
        if total != buenos:
            raise SystemExit(1)
