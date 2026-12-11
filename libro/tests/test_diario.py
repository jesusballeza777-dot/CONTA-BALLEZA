"""F01.3–F01.5 · Apertura, propiedad de cuadre, único escritor del diario, inmutabilidad, mayor, balanza y caché."""
import random
from datetime import date
from decimal import Decimal as D

from django.db import DatabaseError, IntegrityError, connection, transaction
from django.test import TestCase

from despacho.bitacora import verificar
from despacho.esquemas import ident, rol_empresa, rol_servicio
from libro import consultas
from libro.contabilidad import Rechazo, huella_propuesta, linea, proponer_contrapartida
from libro.models import Periodo, Poliza, PolizaLinea, SaldoCuenta

from .base import BANCO, CAPITAL, MIC, PER, RENTA, SNO, VENTAS, Nucleo, ajustes, nucleo, sql_dueno


class ConNucleo(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)

    def apertura(self, empresa=None, fecha=date(2026, 11, 30)):
        p = self.pol([linea(BANCO, debe=D("30000.00")), linea(CAPITAL, haber=D("30000.00"))], tipo="apertura", fecha=fecha,
                     concepto="Apertura", evento=("APERTURA", PER, 1, "Apertura"), evidencia="Acta constitutiva")
        return self.val(p, empresa=empresa or self.a)


@ajustes
class Apertura(ConNucleo):
    def test_ap00_banco_30000_capital_30000_y_balanza_cuadrada(self):
        """MX-01 · AP-00: Banco 30,000.00 / Capital 30,000.00."""
        with self.ctx():
            r = self.apertura()
            self.assertEqual((r.folio, r.nuevo), ("AP-00", True))
            pol = Poliza.objects.get(pk=r.poliza_id)
            self.assertEqual((pol.fecha_economica, pol.periodo, pol.numero), (date(2026, 11, 30), "2026-11", 0))
            self.assertEqual(list(pol.lineas.values_list("cuenta_id", "debe", "haber")),
                             [(BANCO, D("30000.00"), D("0.00")), (CAPITAL, D("0.00"), D("30000.00"))])
            for nivel, esperado in ((1, [("102", D("30000.00")), ("301", D("-30000.00"))]),
                                    (2, [("102-01", D("30000.00")), ("301-01-000", D("-30000.00"))]),
                                    (3, [("102-01-001", D("30000.00")), ("301-01-000", D("-30000.00"))])):
                b = consultas.balanza(PER, nivel)
                self.assertEqual([(x.corto, x.inicial) for x in b.renglones], esperado)
                self.assertTrue(b.cuadra)
                self.assertEqual((b.inicial_d, b.inicial_a, b.debe, b.haber, b.final_d, b.final_a),
                                 (D("30000.00"), D("30000.00"), D("0.00"), D("0.00"), D("30000.00"), D("30000.00")))
            self.assertEqual(consultas.saldo("102"), D("30000.00"))
            self.assertEqual(consultas.verificar_saldos(), [])

    def test_la_apertura_dentro_del_periodo_tambien_es_saldo_inicial(self):
        with self.ctx():
            self.apertura(fecha=date(2026, 12, 1))
            self.val(self.simple("12000.00"))
            b = consultas.balanza(PER, 1)
            self.assertEqual([(x.corto, x.inicial, x.debe, x.haber, x.final) for x in b.renglones],
                             [("102", D("30000.00"), D("0.00"), D("12000.00"), D("18000.00")),
                              ("301", D("-30000.00"), D("0.00"), D("0.00"), D("-30000.00")),
                              ("601", D("0.00"), D("12000.00"), D("0.00"), D("12000.00"))])
            self.assertTrue(b.cuadra)

    def test_el_mes_anterior_al_inicio_se_abre_solo_para_la_apertura(self):
        # La empresa A inicia en 2026-01: no existe 2025-12 hasta que la apertura lo necesita.
        with self.ctx(periodo="2026-01"):
            self.assertFalse(Periodo.objects.filter(anio_mes="2025-12").exists())
            self.assertRechazo("C04", "La fecha 31/12 no pertenece a enero.", self.simple(fecha=date(2025, 12, 31)), periodo="2026-01")
            self.assertFalse(Periodo.objects.filter(anio_mes="2025-12").exists(), "Un rechazo no abre periodos")
            p = self.pol([linea(BANCO, debe="500.00"), linea(CAPITAL, haber="500.00")], tipo="apertura", fecha=date(2025, 12, 31),
                         evento=("APERTURA", "2026-01", 1, "Apertura"))
            self.assertEqual(self.val(p, periodo="2026-01").folio, "AP-00")
            self.assertEqual(Periodo.objects.get(anio_mes="2025-12").estado, "abierto")
            self.assertEqual(consultas.balanza("2026-01", 1).inicial_d, D("500.00"))


@ajustes
class Propiedades(ConNucleo):
    def test_propiedad_sigma_debe_igual_sigma_haber(self):
        """Pólizas aleatorias: sólo entran las cuadradas; nunca una línea con ambos lados."""
        azar = random.Random(20261205)
        cuentas = [BANCO, "101-01-000", RENTA, "601-07-000", VENTAS, CAPITAL, "118-01-000", "208-01-000"]
        centavos = lambda: D(azar.randint(1, 5_000_000)) / 100
        aceptadas = rechazadas = 0
        with self.ctx():
            for i in range(80):
                n = azar.randint(1, 3)
                cargos = [centavos() for _ in range(n)]
                total = sum(cargos)
                partes = sorted(azar.sample(range(1, int(total * 100)), k=min(azar.randint(0, 2), max(int(total * 100) - 1, 0))))
                abonos = [D(b - a) / 100 for a, b in zip([0] + partes, partes + [int(total * 100)])]
                lineas = [linea(azar.choice(cuentas), debe=c) for c in cargos] + [linea(azar.choice(cuentas), haber=a) for a in abonos]
                caso = azar.choice(["cuadrada", "cuadrada", "descuadrada", "ambos_lados"])
                if caso == "descuadrada":
                    lineas[-1]["haber"] += D(azar.choice(["0.01", "-0.01", "1.00", "100.00"]))
                elif caso == "ambos_lados":
                    extra = centavos()
                    lineas[0]["haber"] = extra                     # la línea lleva cargo y abono…
                    lineas.append(linea(azar.choice(cuentas), debe=extra))   # …aunque la póliza completa cuadre
                p = self.pol(lineas, fecha=date(2026, 12, azar.randint(1, 31)))
                antes = self.conteos()
                try:
                    r = self.val(p)
                except Rechazo as e:
                    rechazadas += 1
                    self.assertEqual(e.codigo, "C07", (caso, e.mensaje))
                    self.assertNotEqual(caso, "cuadrada", e.mensaje)
                    self.assertEqual(self.conteos(), antes)
                    continue
                aceptadas += 1
                self.assertEqual(caso, "cuadrada")
                d, h = (sum(x) for x in zip(*PolizaLinea.objects.filter(poliza_id=r.poliza_id).values_list("debe", "haber")))
                self.assertEqual(d, h)
            self.assertGreater(aceptadas, 20)
            self.assertGreater(rechazadas, 20)
            with connection.cursor() as c:
                c.execute("SELECT count(*), sum(debe), sum(haber), count(*) FILTER (WHERE debe > 0 AND haber > 0), "
                          "count(*) FILTER (WHERE debe = 0 AND haber = 0) FROM poliza_linea")
                n, d, h, ambos, ceros = c.fetchone()
                c.execute("SELECT count(*) FROM (SELECT poliza_id FROM poliza_linea GROUP BY 1 HAVING sum(debe) <> sum(haber)) x")
                self.assertEqual(c.fetchone()[0], 0)
            self.assertEqual((d, ambos, ceros), (h, 0, 0))
            self.assertEqual(Poliza.objects.count(), aceptadas)
            for nivel in (1, 2, 3):
                b = consultas.balanza(PER, nivel)
                self.assertTrue(b.cuadra)
                self.assertEqual((b.debe, b.haber), (d, h))
            self.assertEqual(consultas.verificar_saldos(), [])
            self.assertTrue(verificar()["ok"])

    def test_folio_consecutivo_por_tipo_y_ejercicio(self):
        with self.ctx():
            folios = [self.val(self.simple(tipo=t)).folio for t in ("diario", "diario", "ingreso", "egreso", "diario", "orden")]
            self.assertEqual(folios, ["D-01", "D-02", "I-01", "E-01", "D-03", "OR-01"])
            self.assertEqual(self.apertura().folio, "AP-00")
        with self.ctx(periodo="2027-01"):
            self.assertEqual(self.val(self.simple(fecha=date(2027, 1, 4)), periodo="2027-01").folio, "D-01")     # otro ejercicio

    def test_mismo_folio_en_dos_empresas_sin_mezcla(self):
        """DEC-19 · Cada empresa lleva su propio diario: D-01 existe en las dos y no se ven entre sí."""
        with self.ctx(self.a):
            self.apertura(self.a)
            self.assertEqual(self.val(self.simple("100.00"), empresa=self.a).folio, "D-01")
        with self.ctx(self.b):
            self.assertEqual(Poliza.objects.count(), 0)
            self.assertTrue(consultas.balanza(PER, 1).sin_movimientos)
            self.assertEqual(self.val(self.simple("777.00"), empresa=self.b).folio, "D-01")
            self.assertEqual(consultas.saldo("102"), D("-777.00"))
        with self.ctx(self.a):
            self.assertEqual(consultas.saldo("102"), D("29900.00"))


@ajustes
class UnSoloEscritor(ConNucleo):
    """Regla 1 · Sólo el servicio contable escribe el diario; un permiso de base de datos lo garantiza."""

    def test_el_rol_web_no_puede_escribir_el_diario_ni_con_sql(self):
        intentos = {
            "poliza": "INSERT INTO poliza (clave_idem, tipo, folio, ejercicio, numero, periodo, fecha_economica, concepto, evidencia, "
                      "huella_propuesta, validado_por, validado_rol) VALUES ('SNO2001019X1|x', 'diario', 'D-99', 2026, 99, '2026-12', "
                      "'2026-12-05', 'x', 'x', repeat('a', 64), 'intruso', 'auxiliar')",
            "poliza_linea": "INSERT INTO poliza_linea (poliza_id, renglon, cuenta, debe, haber) VALUES (1, 9, '102-01-001', 1, 0)",
            "evento_economico": "INSERT INTO evento_economico (tipo, origen, poliza_id) VALUES ('X', 'x', 1)",
            "aplicacion": "INSERT INTO aplicacion (documento_id, poliza_id, importe, fecha_efecto) VALUES (1, 1, 1, '2026-12-05')",
            "documento_cartera": "UPDATE documento_cartera SET insoluto = 0",
            "saldo_cuenta": "INSERT INTO saldo_cuenta (periodo, cuenta, debe, haber) VALUES ('2026-12', '102-01-001', 1, 0)",
            "folio_consecutivo": "INSERT INTO folio_consecutivo (ejercicio, tipo, ultimo) VALUES (2026, 'diario', 50)",
            "periodo": "UPDATE periodo SET estado = 'abierto'",
            "poliza (update)": "UPDATE poliza SET concepto = 'alterado'",
            "poliza (delete)": "DELETE FROM poliza",
            "bitacora (delete)": "DELETE FROM bitacora",
        }
        for rol in ("auxiliar", "contador"):
            with self.ctx(rol=rol):
                self.val(self.simple())
                for tabla, sql in intentos.items():
                    with self.subTest(rol=rol, tabla=tabla), self.assertRaises(DatabaseError) as cm, transaction.atomic(), connection.cursor() as c:
                        c.execute(sql)
                    self.assertIn("permission denied", str(cm.exception))
                self.assertEqual(Poliza.objects.count(), 1 if rol == "auxiliar" else 2)

    def test_privilegios_de_cada_rol_en_el_catalogo_de_postgres(self):
        with connection.cursor() as c:
            for tabla in ("poliza", "poliza_linea", "aplicacion", "evento_economico"):
                tb = f"{self.a.esquema}.{tabla}"
                c.execute("SELECT has_table_privilege(%s, %s, 'INSERT'), has_table_privilege(%s, %s, 'INSERT'), "
                          "has_table_privilege(%s, %s, 'UPDATE'), has_table_privilege(%s, %s, 'DELETE')",
                          [rol_empresa(self.a), tb, rol_servicio(self.a), tb, rol_servicio(self.a), tb, rol_servicio(self.a), tb])
                self.assertEqual(c.fetchone(), (False, True, False, False), tabla)
            # El servicio de una empresa no alcanza el esquema de otra.
            c.execute("SELECT has_schema_privilege(%s, %s, 'USAGE'), has_schema_privilege(%s, %s, 'USAGE')",
                      [rol_servicio(self.a), self.b.esquema, rol_empresa(self.a), self.b.esquema])
            self.assertEqual(c.fetchone(), (False, False))

    def test_lo_publicado_no_se_edita_ni_siendo_dueno_de_la_base(self):
        with self.ctx():
            self.val(self.simple())
        for sql in ("UPDATE @.poliza SET concepto = 'alterado'", "DELETE FROM @.poliza_linea", "UPDATE @.poliza_linea SET debe = debe + 1 WHERE debe > 0",
                    "DELETE FROM @.evento_economico", "DELETE FROM @.cuenta WHERE codigo = '601-99-000'"):
            with self.subTest(sql), self.assertRaises(DatabaseError), transaction.atomic():
                sql_dueno(self.a, sql)
        with self.ctx():
            self.assertEqual(Poliza.objects.get().concepto, "Póliza de prueba")

    INSERTA_POLIZA = ("INSERT INTO @.poliza (clave_idem, tipo, folio, ejercicio, numero, periodo, fecha_economica, concepto, evidencia, "
                      "huella_propuesta, validado_por, validado_rol) VALUES (%s, 'diario', %s, 2026, %s, '2026-12', '2026-12-05', 'directa', 'x', "
                      "repeat('a', 64), 'dueño', 'contador') RETURNING id")

    def test_disparador_diferido_de_cuadre(self):
        """Aunque alguien salte el servicio, la base no confirma una póliza descuadrada o sin líneas."""
        casos = {"descuadrada": [(RENTA, "100.00", "0"), (BANCO, "0", "99.99")], "sin líneas": [], "una línea": [(RENTA, "5.00", "0")]}
        for i, (nombre, lineas) in enumerate(casos.items(), start=90):
            with self.subTest(nombre), self.assertRaises(IntegrityError) as cm, transaction.atomic():
                pid = sql_dueno(self.a, self.INSERTA_POLIZA, [f"SNO2001019X1|directa|{i}", f"D-{i}", i])[0][0]
                for r, (cuenta, d, h) in enumerate(lineas, start=1):
                    sql_dueno(self.a, "INSERT INTO @.poliza_linea (poliza_id, renglon, cuenta, debe, haber) VALUES (%s, %s, %s, %s, %s)", [pid, r, cuenta, d, h])
                sql_dueno(self.a, "SET CONSTRAINTS ALL IMMEDIATE")          # lo que haría el COMMIT
            self.assertIn("descuadrada o incompleta", str(cm.exception))
        with transaction.atomic():                                           # una cuadrada sí pasa el disparador
            pid = sql_dueno(self.a, self.INSERTA_POLIZA, ["SNO2001019X1|directa|ok", "D-80", 80])[0][0]
            sql_dueno(self.a, "INSERT INTO @.poliza_linea (poliza_id, renglon, cuenta, debe, haber) VALUES (%s, 1, %s, 7, 0), (%s, 2, %s, 0, 7)",
                      [pid, RENTA, pid, BANCO])
            sql_dueno(self.a, "SET CONSTRAINTS ALL IMMEDIATE")
            sql_dueno(self.a, "SET CONSTRAINTS ALL DEFERRED")

    def test_la_base_rechaza_linea_con_ambos_lados_cuenta_acumulativa_y_periodo_cerrado(self):
        with transaction.atomic():
            pid = sql_dueno(self.a, self.INSERTA_POLIZA, ["SNO2001019X1|directa|b", "D-70", 70])[0][0]
            for cuenta, d, h in ((RENTA, "10", "10"), (RENTA, "0", "0"), ("102-01-000", "10", "0"), ("999-99-999", "10", "0")):
                with self.subTest(cuenta=cuenta, d=d, h=h), self.assertRaises(IntegrityError), transaction.atomic():
                    sql_dueno(self.a, "INSERT INTO @.poliza_linea (poliza_id, renglon, cuenta, debe, haber) VALUES (%s, 1, %s, %s, %s)", [pid, cuenta, d, h])
            transaction.set_rollback(True)
        sql_dueno(self.a, "UPDATE @.periodo SET estado = 'cerrado' WHERE anio_mes = '2026-12'")
        with self.assertRaises(IntegrityError) as cm, transaction.atomic():
            sql_dueno(self.a, self.INSERTA_POLIZA, ["SNO2001019X1|directa|c", "D-71", 71])
        self.assertIn("no está abierto", str(cm.exception))


@ajustes
class MayorBalanzaYCache(ConNucleo):
    def movimientos(self):
        self.apertura()
        self.val(self.simple("12000.00", fecha=date(2026, 12, 5), concepto="Renta"))                       # D-01
        self.val(self.simple("350.10", cargo="601-07-000", abono="101-01-000", fecha=date(2026, 12, 8)))   # D-02
        self.val(self.simple("5000.00", cargo="101-01-000", abono=BANCO, fecha=date(2026, 12, 2)))         # D-03
        self.val(self.simple("2500.00", cargo="102-01-002", abono=VENTAS, fecha=date(2026, 12, 9), tipo="ingreso"))   # I-01

    def test_balanza_a_tres_niveles(self):
        with self.ctx():
            self.movimientos()
            n1, n2, n3 = (consultas.balanza(PER, n) for n in (1, 2, 3))
            self.assertEqual([(r.corto, r.inicial, r.debe, r.haber, r.final) for r in n1.renglones], [
                ("101", D("0.00"), D("5000.00"), D("350.10"), D("4649.90")),
                ("102", D("30000.00"), D("2500.00"), D("17000.00"), D("15500.00")),
                ("301", D("-30000.00"), D("0.00"), D("0.00"), D("-30000.00")),
                ("401", D("0.00"), D("0.00"), D("2500.00"), D("-2500.00")),
                ("601", D("0.00"), D("12350.10"), D("0.00"), D("12350.10"))])
            self.assertEqual([r.corto for r in n2.renglones], ["101-01-000", "102-01", "301-01-000", "401-01-000", "601-02-000", "601-07-000"])
            self.assertEqual([(r.corto, r.final) for r in n3.renglones if r.corto.startswith("102")],
                             [("102-01-001", D("13000.00")), ("102-01-002", D("2500.00"))])
            for b in (n1, n2, n3):
                self.assertTrue(b.cuadra)
                self.assertEqual((b.inicial_d, b.inicial_a, b.debe, b.haber, b.final_d, b.final_a),
                                 (D("30000.00"), D("30000.00"), D("19850.10"), D("19850.10"), D("32500.00"), D("32500.00")))
            self.assertEqual(n1.renglones[0].nombre, "Caja")
            self.assertFalse(any(r.contra_naturaleza for r in n3.renglones))

    def test_periodo_siguiente_arrastra_saldos_y_distingue_sin_movimientos(self):
        with self.ctx():
            self.assertTrue(consultas.balanza(PER, 1).sin_movimientos)             # «sin movimientos» ≠ saldos en cero
            self.movimientos()
            b = consultas.balanza("2027-01", 1)
            self.assertEqual([(r.corto, r.inicial, r.debe, r.haber) for r in b.renglones][:2],
                             [("101", D("4649.90"), D("0.00"), D("0.00")), ("102", D("15500.00"), D("0.00"), D("0.00"))])
            self.assertTrue(b.cuadra)
            self.assertTrue(consultas.balanza("2026-10", 1).sin_movimientos)

    def test_mayor_y_auxiliar_con_saldo_corrido(self):
        with self.ctx():
            self.movimientos()
            aux = consultas.mayor(BANCO, PER)
            self.assertEqual(aux.inicial, D("30000.00"))
            self.assertEqual([(l.poliza.folio, l.debe, l.haber, l.saldo) for l in aux.movimientos],
                             [("D-03", D("0.00"), D("5000.00"), D("25000.00")), ("D-01", D("0.00"), D("12000.00"), D("13000.00"))])
            self.assertEqual((aux.debe, aux.haber, aux.final), (D("0.00"), D("17000.00"), D("13000.00")))
            may = consultas.mayor("102", PER)                                      # el mayor incluye a sus subcuentas
            self.assertEqual([l.poliza.folio for l in may.movimientos], ["D-03", "D-01", "I-01"])
            self.assertEqual((may.inicial, may.final), (D("30000.00"), D("15500.00")))
            self.assertEqual(consultas.mayor("102-01", PER).final, D("15500.00"))
            self.assertEqual(consultas.mayor("601", PER).final, consultas.balanza(PER, 1).renglones[-1].final)
            self.assertEqual(consultas.saldo(BANCO, hasta=date(2026, 12, 4)), D("25000.00"))   # saldo a fecha
            self.assertEqual(consultas.saldo("401"), D("-2500.00"))

    def test_diario_del_periodo_incluye_la_apertura(self):
        with self.ctx():
            self.movimientos()
            d = consultas.diario(PER)
            self.assertEqual([p.folio for p in d], ["AP-00", "D-03", "D-01", "D-02", "I-01"])
            self.assertEqual(consultas.totales_diario(d), (D("49850.10"), D("49850.10")))
            self.assertEqual([p.folio for p in consultas.diario(PER, tipo="ingreso")], ["I-01"])
            self.assertEqual([p.folio for p in consultas.diario(PER, q="renta")], ["D-01"])
            self.assertEqual([p.folio for p in consultas.diario(PER, q="d-02")], ["D-02"])

    def test_la_tabla_de_saldos_es_cache_y_se_reconstruye_desde_las_lineas(self):
        with self.ctx():
            self.movimientos()
            self.assertEqual(consultas.verificar_saldos(), [])
            antes = consultas.balanza(PER, 3)
        sql_dueno(self.a, "UPDATE @.saldo_cuenta SET debe = debe + 999 WHERE cuenta = %s AND NOT apertura", [RENTA])
        sql_dueno(self.a, "DELETE FROM @.saldo_cuenta WHERE cuenta = %s", [VENTAS])
        with self.ctx(rol="contador"):
            dif = consultas.verificar_saldos()
            self.assertEqual([(x["cuenta"], x["cache"], x["lineas"]) for x in dif],
                             [(VENTAS, (None, None), (D("0.00"), D("2500.00"))), (RENTA, (D("12999.00"), D("0.00")), (D("12000.00"), D("0.00")))])
            despues = consultas.balanza(PER, 3)                                     # la balanza no depende de la caché
            self.assertEqual([(r.codigo, r.final) for r in despues.renglones], [(r.codigo, r.final) for r in antes.renglones])
            self.assertEqual(consultas.reconstruir_saldos(), SaldoCuenta.objects.count())
            self.assertEqual(consultas.verificar_saldos(), [])


@ajustes
class Contrapartida(ConNucleo):
    """A16 · Lo publicado no se edita: se corrige con una contrapartida enlazada que aprueba el contador."""

    def test_contrapartida_enlazada_devuelve_los_saldos(self):
        with self.ctx():
            self.apertura()
            r = self.val(self.simple("12000.00"))
            original = Poliza.objects.get(pk=r.poliza_id)
            p = proponer_contrapartida(original, date(2026, 12, 6), "Importe equivocado")
            self.assertRechazo("C12", "La contrapartida de D-01 la aprueba el contador.", p, clave=f"{SNO}|REVERSION|{original.id}")
        with self.ctx(rol="contador"):
            alterada = dict(p, lineas=[linea(BANCO, debe="11000.00"), linea(RENTA, haber="11000.00")])
            self.assertRechazo("C12", "La contrapartida debe ser el espejo exacto de D-01.", alterada)
            rc = self.val(p, clave=f"{SNO}|REVERSION|{original.id}")
            contra = Poliza.objects.get(pk=rc.poliza_id)
            self.assertEqual((contra.folio, contra.revierte_a_id, contra.validado_rol), ("D-02", original.id, "contador"))
            self.assertEqual(list(contra.lineas.values_list("cuenta_id", "debe", "haber")),
                             [(RENTA, D("0.00"), D("12000.00")), (BANCO, D("12000.00"), D("0.00"))])
            self.assertEqual((consultas.saldo(BANCO), consultas.saldo(RENTA)), (D("30000.00"), D("0.00")))
            self.assertEqual(Poliza.objects.get(pk=original.id).concepto, "Póliza de prueba")          # la original sigue intacta
            otra = proponer_contrapartida(original, date(2026, 12, 7), "Otra vez")
            otra["evento"]["origen"] = "segunda"
            self.assertRechazo("C05", "D-01 ya fue revertida.", otra)
            self.assertTrue(consultas.balanza(PER, 1).cuadra)

    def test_poliza_con_cartera_se_revierte_y_su_documento_queda_cancelado(self):
        """F03A · la contrapartida de una provisión deja su documento en cero, con efecto en la fecha de la contrapartida."""
        from libro.models import Aplicacion, DocumentoCartera
        with self.ctx():
            r, _ = self.provision("V-001", "11600.00", "10000.00", "1600.00")
        with self.ctx(rol="contador"):
            p = proponer_contrapartida(Poliza.objects.get(pk=r.poliza_id), date(2026, 12, 6), "Factura cancelada")
            c = self.val(p)
            d = DocumentoCartera.objects.get(folio="V-001")
            a = Aplicacion.objects.get(documento=d)
            self.assertEqual((d.total, d.insoluto, a.clase, a.importe, a.fecha_efecto, a.poliza_id),
                             (D("11600.00"), D("0.00"), "cancelacion", D("11600.00"), date(2026, 12, 6), c.poliza_id))
            self.assertEqual(consultas.saldo(self.CXC), D("0.00"))
