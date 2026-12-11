"""make demo-f04 · Bancos, layout, rectificación y conciliación (M07, M23, M27, M28, M29 · A36 · B-18, B-21, B-24), con datos sintéticos.

  1 Servicios Norte (MX-01): V-001, V-002 y G-001 se validan una por una; el contador declara la cuenta BBVA y el fondo de caja.
  2 El estado del 01 al 07/12: si no cuadra no entra nada (V-38); el de otra empresa no entra; repetirlo son 0 efectos.
  3 Cada movimiento se identifica con su layout y se valida, uno por uno. Un cobro a V-001 cuando el layout dice V-002 → C11.
  4 El cliente corrige el folio: layout v2 → rectificación sin póliza que aprueba el contador (R01). Mientras tanto, no hay cierre.
  5 Segunda semana: un depósito con folio vacío va a aclaración; la conciliación muestra lo que el banco trae y los libros no.
  6 Cumbres, diciembre V4: BBVA 16,334.00 − 4,640.00 en tránsito = 11,694.00; el contador revisa la conciliación.
  7 El cheque 0012 aparece en el estado de enero (PDF): deja de estar en tránsito y su IVA se propone al cobro (DEC-25).
  8 Aislamiento, privilegios y bitácora.

Quien identifica y valida es aux_norte (auxiliar): Francisco es socio y sólo consulta. Reinicia los datos de demostración.
"""
import logging
from datetime import date
from decimal import Decimal as D

from django.core.files.uploadedfile import SimpleUploadedFile
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from despacho import bitacora as bit
from libro import bancos, cartera, consultas, periodos
from libro.contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta
from libro.escenario_v4 import BB, BN, CJ, TDC, diciembre_v4
from libro.models import (AclaracionBancaria, Aplicacion, Bitacora, Conciliacion, CuentaBancaria, DocumentoCartera, FondoCaja, FuenteArchivo, MovimientoBancario,
                          PartidaTransito, Poliza, Propuesta, Rectificacion)
from libro.sintetico import MX01_BANCO, estado_csv, estado_pdf, p1

from .demo_f02 import CLAVE
from .demo_f03a import Command as F03A, plano

SNO, MIC = "SNO2001019X1", "MIC180522AB3"
DIC, ENE = "2026-12", "2027-01"
HOY = "2027-01-08"                                # fecha operativa de la demostración: diciembre terminó y sigue abierto
A, A_ENE, B, B_ENE = f"/e/{SNO}/{DIC}", f"/e/{SNO}/{ENE}", f"/e/{MIC}/{DIC}", f"/e/{MIC}/{ENE}"
BANCO, CAJA, SASB, REGIO = "102-01-001", "101-01-000", "105-01-001", "201-01-001"
VENTAS, IVA_NC, IVA_C, IVA_PEND, IVA_PAG, COMISION = "401-01-000", "209-01-000", "208-01-000", "119-01-000", "118-01-000", "601-20-000"
SEMANA_2 = [("MB-05", "2026-12-15", "SPEI RECIBIDO OPERADORA SASB OSA190312AB1", "0", "400.00"),
            ("MB-06", "2026-12-18", "DEPOSITO EN EFECTIVO SIN REFERENCIA", "0", "5000.00")]


def csv(nombre, datos):
    return {"archivo": SimpleUploadedFile(nombre, datos, content_type="text/csv")}


class Command(F03A):
    help = "Demostración de F04: estado bancario con cotejo, layout, C11, rectificación con layout v2 y conciliación."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F04 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 08/01/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{A}/bancos/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 aux_norte · Bancos → BBVA: MB-05 está «Por validar» (400.00 a V-001); MB-06 espera la aclaración ACL-0001")
        self.stdout.write("  2 contador · Bancos → ACL-0001: «Registrar como por identificar (205-99)»; luego valida su propuesta")
        self.stdout.write("  3 aux_norte · movimiento MB-01: su layout v1 y v2, la rectificación aprobada y la póliza I-01 que no cambió")
        self.stdout.write(f"  4 francisco (socio) · http://127.0.0.1:8000{B}/bancos/ → BBVA → Conciliación: 16,334.00 − 4,640.00 = 11,694.00, revisada")
        self.stdout.write(f"  5 aux_cumbres · http://127.0.0.1:8000{B_ENE}/bancos/ : el cheque 0012 ya se cobró; su IVA (640.00) está «Por validar» en enero")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidades
    def saldo(self, cuenta, periodo=DIC, empresa=None):
        with self.en("contador", "contador", periodo, empresa):
            return consultas.saldo(cuenta)

    def lineas4(self, folio, periodo=DIC, empresa=None):
        with self.en("contador", "contador", periodo, empresa):
            return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}", l.documento) for l in Poliza.objects.get(folio=folio).lineas.order_by("renglon")]

    def mov(self, clave, empresa=None):
        with self.en("contador", "contador", DIC, empresa):
            return MovimientoBancario.objects.get(mov_id=clave).id

    def identificar(self, c, clave, datos, base=A):
        datos.setdefault("evidencia", "Correo del cliente con la relación de pagos")
        return c.post(f"{base}/bancos/movimiento/{self.mov(clave)}/identificar/", datos, follow=True)

    def validar_mov(self, c, clave, base=A, periodo=DIC):
        _, r = self.validar_en_pantalla(c, base, clave, periodo)
        return plano(r)

    def imprimir_conciliacion(self, c):
        self.stdout.write(f"      {c['cuenta'].alias} · conciliación al {c['al']:%d/%m/%Y}")
        self.stdout.write(f"      Saldo según el banco (estado al {c['fecha_banco']:%d/%m/%Y}){fm(c['saldo_banco']):>22}")
        self.stdout.write(f"      − cheques y cargos en tránsito{fm(c['cheques']):>32}")
        self.stdout.write(f"      + depósitos en tránsito{fm(c['depositos']):>39}")
        self.stdout.write(f"      = saldo conciliado{fm(c['conciliado']):>44}")
        self.stdout.write(f"      Saldo en libros ({c['cuenta'].cuenta_id}){fm(c['libros']):>35}   diferencia {fm(c['diferencia'])}")
        for x in c["transito"]:
            self.stdout.write(f"        en tránsito · {x['ref']} · póliza {x['poliza'].folio} · {x['fecha']:%d/%m} · {fm(x['importe'])} · {x['concepto']}")
        for x in c["sin_poliza"]:
            self.stdout.write(f"        en el banco y no en libros · {x['mov'].mov_id} · {x['mov'].fecha_op:%d/%m} · {fm(x['falta'])} · {x['mov'].descripcion}")

    # ══════════════════════════════════════════════════════════════════════ Recorrido
    def recorrido(self):
        u = self.escenario()
        aux, con, fran, fis = (self.cliente(u[n]) for n in ("aux_norte", "contador", "francisco", "fiscal"))
        cum = self.cliente(u["aux_cumbres"])
        P = p1()

        # ───────────────────────────────────────────────────────────── 1 · MX-01 antes del banco
        self.titulo("1 · Servicios Norte (MX-01): las tres facturas se validan una por una; el contador declara la cuenta de banco y el fondo de caja")
        for clave in ("V-001", "V-002", "G-001"):
            self.cargar(aux, A, P[clave])
            self.validar_en_pantalla(aux, A, clave, DIC)
        self.ok((self.doc("V-001", DIC).insoluto, self.doc("V-002", DIC).insoluto, self.doc("G-001", DIC).insoluto) == (D("12000.00"), D("12000.00"), D("5800.00")),
                "V-001 y V-002 nacen con saldo 12,000.00 y G-001 con 5,800.00 (pólizas D-01, D-02 y D-03)")
        alta = {"cuenta": BANCO, "banco": "BBVA", "alias": "BBVA ···4471", "terminacion": "4471", "tipo": "banco"}
        negado = aux.post(f"{A}/bancos/alta/", alta).status_code
        r = plano(con.post(f"{A}/bancos/alta/", alta, follow=True))
        r2 = plano(con.post(f"{A}/bancos/caja/abrir/", {"clave": "CAJA-01", "cuenta": CAJA, "custodio": "Recepción", "monto": "1000.00"}, follow=True))
        self.ok(negado == 403 and "BBVA ···4471 quedó registrada sobre la cuenta 102-01-001" in r and "Fondo CAJA-01 de 1,000.00" in r2,
                "El contador registra BBVA ···4471 (102-01-001) y el fondo CAJA-01 de 1,000.00; el auxiliar no puede (403)")
        with self.en("contador", "contador", DIC):
            cb = CuentaBancaria.objects.get().id
        r = plano(aux.get(f"{A}/bancos/{cb}/"))
        self.ok("«Sin estado» no es «sin movimientos»" in r and "Sin datos:" in r, "Sin estado bancario la pantalla dice «Sin datos», no cero (regla 7)")

        # ───────────────────────────────────────────────────────────── 2 · el estado
        self.titulo("2 · El estado de BBVA del 01 al 07/12 (CSV): se coteja antes de entrar")
        bueno = estado_csv(MX01_BANCO, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07")
        malo = estado_csv(MX01_BANCO[:3], "30000.00", saldo_fin="37584.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07")
        ajeno = estado_csv(MX01_BANCO, "30000.00", fecha_ini="2026-12-01", fecha_fin="2026-12-07", meta=(("rfc", MIC),))
        r = plano(aux.post(f"{A}/bancos/{cb}/importar/", csv("bbva_incompleto.csv", malo), follow=True))
        with self.en(periodo=DIC):
            n0 = MovimientoBancario.objects.count()
        self.ok("BAN-SALDO" in r and n0 == 0, "Falta un renglón: saldo inicial + abonos − cargos ≠ saldo final → BAN-SALDO y no entra nada (V-38)",
                r[r.index("BAN-SALDO"):][:170])
        r = plano(aux.post(f"{A}/bancos/{cb}/importar/", csv("bbva_de_cumbres.csv", ajeno), follow=True))
        self.ok("BAN-RFC" in r, "Un estado que dice ser de otra empresa no entra (BAN-RFC)", r[r.index("BAN-RFC"):][:90])
        self.ok(fis.post(f"{A}/bancos/{cb}/importar/", csv("bbva.csv", bueno)).status_code == 403, "El fiscalista consulta: no importa estados (403)")
        r = plano(aux.post(f"{A}/bancos/{cb}/importar/", csv("bbva_2026-12-07.csv", bueno), follow=True))
        self.ok("4 movimiento(s) nuevo(s), 0 ya conocido(s)" in r and "30,000.00 + abonos 11,600.00 − cargos 4,016.00 = 37,584.00 ✓" in r,
                "El corte entra completo: 30,000.00 + abonos 11,600.00 − cargos 4,016.00 = 37,584.00 ✓", "4 movimientos nuevos")
        r = plano(aux.post(f"{A}/bancos/{cb}/importar/", csv("bbva_otra_vez.csv", bueno), follow=True))
        with self.en(periodo=DIC):
            n1 = MovimientoBancario.objects.count()
            original = FuenteArchivo.objects.get(origen="banco", nombre="bbva_2026-12-07.csv")
            sin_layout = Propuesta.objects.filter(evento_tipo__in=bancos.EVENTOS_BANCO).count()
        self.ok("ya estaba importado" in r and n1 == 4, "El mismo corte otra vez: 0 efectos, siguen siendo 4 movimientos (regla 6)")
        self.ok(len(original.huella) == 64 and sin_layout == 0,
                "El original se guarda con su huella y ningún movimiento genera propuesta sin layout confirmado (M23)", f"huella {original.huella[:16]}…")

        # ───────────────────────────────────────────────────────────── 3 · layout, C11 y validación uno por uno
        self.titulo("3 · Cada movimiento se identifica con su layout y se valida, uno por uno")
        v1, v2, g1 = (self.doc(f, DIC).id for f in ("V-001", "V-002", "G-001"))
        cruda = aux.get(f"{A}/bancos/movimiento/{self.mov('MB-01')}/")
        ficha, cruda = plano(cruda), cruda.content.decode()
        self.ok("SPEI RECIBIDO OPERADORA SASB OSA190312AB1" in ficha and "en la descripción" in ficha and f'name="ap_{v1}"' in cruda and f'name="ap_{v2}"' in cruda,
                "MB-01: el renglón literal del banco y las dos facturas de Operadora SASB como candidatas; ninguna se elige sola",
                "decide el layout confirmado, no el importe ni la antigüedad")
        r = plano(self.identificar(aux, "MB-01", {"naturaleza": "cobro", "origen": "cliente", f"ap_{v2}": "11000.00"}))
        self.ok("LAY-SUMA" in r, "Un layout que no suma el importe del movimiento se rechaza (LAY-SUMA)", r[r.index("LAY-SUMA"):][:110])
        r = plano(self.identificar(aux, "MB-01", {"naturaleza": "cobro", "origen": "cliente", f"ap_{v2}": "11600.00"}))
        self.ok("Layout v1 confirmado. La propuesta de MB-01 está en «Por validar»" in r, "El cliente indica V-002: layout v1 confirmado y UNA propuesta en «Por validar»")
        antes = self.conteo_cartera()
        with self.en(periodo=DIC):
            p = cartera.propuesta_de_aplicacion("MB-01", date(2026, 12, 4), BANCO, [(DocumentoCartera.objects.get(folio="V-001"), D("11600.00"))])
            p["lineas"][0]["documento"] = "MB-01"
            p["evento"]["origen"] = "MB-01-a-mano"
            codigo, mensaje = self.rechazo(lambda: contabilizar(p, clave_idem=clave_idempotente(SNO, "COBRO", "MB-01-a-mano", 1),
                                                                huella_vista=huella_propuesta(p), rfc_ruta=SNO, periodo=DIC))
        self.ok(codigo == "C11" and self.conteo_cartera() == antes, "Cobro a V-001 cuando el layout dice V-002 → C11, sin escribir nada (HZ-14)", mensaje or "")
        r = self.validar_mov(aux, "MB-01")
        self.ok("Póliza I-01 publicada: MB-01. Sólo esa." in r and self.lineas4("I-01") == [(BANCO, "11600.00", "0.00", "MB-01"), (IVA_NC, "1600.00", "0.00", None),
                                                                              (SASB, "0.00", "11600.00", "V-002"), (IVA_C, "0.00", "1600.00", None)],
                "MB-01 validado: póliza I-01 · Bancos + 209 / Clientes + 208, con el ID del movimiento en la línea del banco")
        r = plano(self.identificar(aux, "MB-02", {"naturaleza": "pago", f"ap_{g1}": "2900.00", "evidencia": "Transferencia a Servicios Regio"}))
        e1 = self.validar_mov(aux, "MB-02")
        with self.en(periodo=DIC):
            fondo = FondoCaja.objects.get().id
        self.identificar(aux, "MB-03", {"naturaleza": "caja", "fondo": fondo, "caja_accion": "fondeo", "evidencia": "Vale de fondo fijo firmado por Recepción"})
        d4 = self.validar_mov(aux, "MB-03")
        self.identificar(aux, "MB-04", {"naturaleza": "comision", "d_cuenta_1": COMISION, "d_importe_1": "100.00", "d_concepto_1": "Comisión por manejo de cuenta",
                                        "d_cuenta_2": IVA_PAG, "d_importe_2": "16.00", "d_concepto_2": "IVA de la comisión", "evidencia": "CFDI de la comisión del banco"})
        e2 = self.validar_mov(aux, "MB-04")
        self.ok(all(f"Póliza {f} publicada: {m}. Sólo esa." in t for f, m, t in (("E-01", "MB-02", e1), ("D-04", "MB-03", d4), ("E-02", "MB-04", e2))),
                "MB-02 pago a G-001 (E-01), MB-03 fondeo de caja (D-04) y MB-04 comisión con su IVA (E-02): tres decisiones, tres pólizas")
        with self.en("contador", "contador", DIC):
            b = consultas.balanza(DIC)
            ins = lambda f: DocumentoCartera.objects.get(folio=f).insoluto                                 # noqa: E731
            cifras = (consultas.saldo(BANCO), ins("V-001"), ins("V-002"), ins("G-001"), b.debe, b.final_d, consultas.saldo(CAJA))
        self.ok(cifras == (D("37584.00"), D("12000.00"), D("400.00"), D("2900.00"), D("47416.00"), D("56900.00"), D("1000.00")) and b.cuadra,
                "MX-01 completo: banco 37,584.00 · V-001 12,000.00 · V-002 400.00 · G-001 2,900.00 · movimientos 47,416.00 · saldos 56,900.00",
                "caja chica 1,000.00")
        self.ok(self.control() == [], "RQ-19: cada subcuenta de tercero coincide con la suma de sus documentos")

        # ───────────────────────────────────────────────────────────── 4 · rectificación con layout v2
        self.titulo("4 · El cliente corrige el folio: el depósito era de V-001. Layout v2 → rectificación (A36, DEC-31)")
        with self.en("contador", "contador", DIC):
            foto = (Poliza.objects.count(), consultas.saldo(BANCO), consultas.saldo(VENTAS), consultas.saldo(SASB))
        r = self.identificar(aux, "MB-01", {"naturaleza": "cobro", "origen": "cliente", f"ap_{v1}": "11600.00", "evidencia": "El cliente corrige el folio en el layout v2"})
        with self.en("contador", "contador", DIC):
            rect = Rectificacion.objects.get()
            props = Propuesta.objects.filter(evento_origen="MB-01").exclude(estado="obsoleta").count()
        pagina = plano(r)
        self.ok((rect.clase, rect.estado, rect.layout_anterior, rect.layout_nuevo, props) == ("evento", "pendiente", 1, 2, 1)
                and "Evento sin póliza (RECTIFICA_APLICACION)" in pagina,
                "La v2 no crea otra propuesta ni otro depósito (RQ-30): abre una rectificación sin póliza, pendiente del contador")
        self.ok('id="btn_aprobar"' not in pagina and aux.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/", {"motivo": "yo", "huella": "x"}).status_code == 403,
                "R01: el auxiliar la solicita; no la puede aprobar (403)")
        with self.en("contador", "contador", DIC):
            try:
                periodos.cerrar_periodo(DIC, "Cierre de diciembre")
                cierre = ("", "")
            except periodos.ErrorPeriodo as e:
                cierre = (e.codigo, e.mensaje)
            dif = bancos.verificar_layout(DIC)
        self.ok(cierre[0] == "C11" and dif == ["MB-01: I-01 aplicó a V-002 11,600.00 y el layout v2 dice V-001 11,600.00"],
                "C11 también al cerrar (RQ-29): diciembre no se cierra con una aplicación que contradice a su layout", dif[0] if dif else "")
        ficha = con.get(f"{A}/bancos/rectificacion/{rect.id}/")
        pagina = plano(ficha)
        with self.en("contador", "contador", DIC):
            efecto = [(x["doc"].folio, x["antes"], x["despues"]) for x in bancos.ficha_rectificacion(rect)["efecto"]]
        self.ok(efecto == [("V-002", D("400.00"), D("12000.00")), ("V-001", D("12000.00"), D("400.00"))] and "Aprobar la rectificación (0 pólizas)" in pagina,
                "El contador ve el saldo de cada factura antes y después: V-002 400.00 → 12,000.00 y V-001 12,000.00 → 400.00")
        huella = self.oculto(ficha, "huella")
        sin_motivo = plano(con.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/", {"motivo": "", "huella": huella}, follow=True))
        r = plano(con.post(f"{A}/bancos/rectificacion/{rect.id}/aprobar/",
                           {"motivo": "El cliente corrigió el folio (correo del 12/12): el depósito paga V-001", "huella": huella}, follow=True))
        with self.en("contador", "contador", DIC):
            ahora = (Poliza.objects.count(), consultas.saldo(BANCO), consultas.saldo(VENTAS), consultas.saldo(SASB))
            saldos = (DocumentoCartera.objects.get(folio="V-002").insoluto, DocumentoCartera.objects.get(folio="V-001").insoluto)
            evento = Bitacora.objects.filter(evento="RECTIFICA_APLICACION").get()
            filas = [(a.documento.folio, a.clase, a.importe, a.iva_trasladado, a.layout_version, a.poliza.folio) for a in Aplicacion.objects.filter(
                mov_id="MB-01").order_by("id")] + [(a.documento.folio, a.clase, a.importe, a.iva_trasladado, a.layout_version, a.poliza.folio)
                                                   for a in Aplicacion.objects.filter(clase="rectificacion")]
            limpio = bancos.verificar_layout(DIC)
        self.ok("C12" in sin_motivo and "aprobada: 0 pólizas nuevas" in r, "Sin motivo no se aprueba (C12); con motivo y huella: aprobada con 0 pólizas nuevas")
        self.ok(ahora == foto and foto[1:] == (D("37584.00"), D("-20689.66"), D("12400.00")),
                "Banco 37,584.00, ventas 20,689.66 y cuenta 105 en 12,400.00: sin cambio; el número de pólizas tampoco cambia", f"{ahora[0]} pólizas")
        self.ok(saldos == (D("12000.00"), D("400.00")) and limpio == [], "V-002 vuelve a 12,000.00 y V-001 queda en 400.00; ya nada contradice al layout")
        for f in filas:
            self.stdout.write(f"      aplicación · {f[0]} · {f[1]:<14} {fm(f[2]):>11} · IVA {fm(f[3]):>9} · layout v{f[4] or '—'} · póliza {f[5]}")
        d = evento.detalle
        self.ok(evento.usuario == "contador" and d.get("motivo", "").startswith("El cliente corrigió") and d.get("layout_nuevo") == 2 and len(d.get("huella", "")) == 64,
                "El evento RECTIFICA_APLICACION guarda quién, motivo, versiones y huella; la v1 queda preservada", f"poliza {d.get('poliza')}")
        r = plano(aux.get(f"{A}/bancos/movimiento/{self.mov('MB-01')}/"))
        self.ok("v1 · sustituido" in r and "v2 · vigente" in r and "aprobada por contador" in r, "La ficha de MB-01 muestra el layout v1 (sustituido), el v2 (vigente) y la rectificación aprobada")

        # ───────────────────────────────────────────────────────────── 5 · segunda semana, aclaración y conciliación
        self.titulo("5 · Segunda parte del mes: un layout por archivo, un folio vacío que va a aclaración y la conciliación de BBVA")
        resto = estado_csv(SEMANA_2, "37584.00", fecha_ini="2026-12-08", fecha_fin="2026-12-31")
        aux.post(f"{A}/bancos/{cb}/importar/", csv("bbva_2026-12-31.csv", resto), follow=True)
        r = aux.get(f"{A}/bancos/{cb}/plantilla.csv")
        plantilla = r.content.decode("utf-8-sig").splitlines()
        self.ok(r.status_code == 200 and SNO in r["Content-Disposition"] and [l.split(",")[0] for l in plantilla[2:]] == ["MB-05", "MB-06"],
                "Plantilla prellenada para el cliente: sólo los movimientos sin identificar (MB-05 y MB-06), con RFC en el nombre")
        layout = b"mov_id,linea,folio,importe_aplicado,evidencia\r\nMB-05,1,V-001,400.00,Correo del 15/12\r\nMB-06,1,,5000.00,Correo del 18/12\r\n"
        r = plano(aux.post(f"{A}/bancos/{cb}/layout/", {"archivo": SimpleUploadedFile("layout_sasb.csv", layout)}, follow=True))
        with self.en(periodo=DIC):
            acl = AclaracionBancaria.objects.get()
            p6 = Propuesta.objects.filter(evento_origen="MB-06").count()
        self.ok("Layout: 1 confirmado(s), 1 a aclaración" in r and acl.clave == "ACL-0001" and p6 == 0,
                "El layout del cliente: MB-05 confirmado a V-001; MB-06 con folio vacío → aclaración ACL-0001 y ninguna propuesta (A39)",
                f"vence el {acl.vence:%d/%m/%Y}")
        with self.en("francisco", "socio", DIC):
            c = bancos.conciliar(CuentaBancaria.objects.get(pk=cb), DIC)
            self.imprimir_conciliacion(c)
        r = plano(fran.get(f"{A}/bancos/{cb}/conciliacion/"))
        self.ok((c["saldo_banco"], c["libros"], c["diferencia"], len(c["sin_poliza"]), c["cuadra"]) == (D("42984.00"), D("37584.00"), D("5400.00"), 2, False)
                and "✕ No cuadra" in r and 'id="btn_revisar"' not in r,
                "Francisco consulta: banco 42,984.00, libros 37,584.00; la diferencia de 5,400.00 son dos movimientos del banco aún sin póliza")
        r = plano(con.post(f"{A}/bancos/{cb}/conciliacion/revisar/", follow=True))
        self.ok("CON-DIF" in r, "Con diferencia no se puede marcar revisada (CON-DIF)", r[r.index("CON-DIF"):][:120])

        # ───────────────────────────────────────────────────────────── 6 · Cumbres, diciembre V4
        self.titulo("6 · Cumbres, diciembre V4: dos bancos, tarjeta, caja, préstamo, anticipo, traspaso y un cheque en tránsito")
        v4 = diciembre_v4(self.mic, u["contador"], u["aux_cumbres"])
        with self.en("contador", "contador", DIC, self.mic):
            bbva = CuentaBancaria.objects.get(cuenta_id=BB)
            c = bancos.conciliar(bbva, DIC)
            self.imprimir_conciliacion(c)
            b = consultas.balanza(DIC)
            otros = (consultas.saldo(BN), consultas.saldo(CJ), consultas.saldo(TDC), Poliza.objects.exclude(tipo="apertura").count(), b.debe, b.final_d)
            banorte = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=BN), DIC)
            tarjeta = bancos.conciliar(CuentaBancaria.objects.get(cuenta_id=TDC), DIC)
        self.ok((c["saldo_banco"], c["cheques"], c["depositos"], c["conciliado"], c["libros"], c["diferencia"], c["cuadra"])
                == (D("16334.00"), D("4640.00"), D("0.00"), D("11694.00"), D("11694.00"), D("0.00"), True),
                "BBVA: 16,334.00 en el banco − 4,640.00 en tránsito (cheque 0012) = 11,694.00 en libros; diferencia 0.00")
        self.ok(otros == (D("57660.00"), D("3000.00"), D("0.00"), 30, D("179077.04"), D("134180.00")) and b.cuadra,
                "Banorte 57,660.00 · caja chica 3,000.00 · tarjeta 0.00 · 30 pólizas · movimientos 179,077.04 · balanza 134,180.00")
        self.ok(banorte["cuadra"] and tarjeta["cuadra"] and (banorte["saldo_banco"], tarjeta["saldo_banco"]) == (D("57660.00"), D("0.00")),
                "Banorte y la tarjeta también concilian: el traspaso y el pago de la tarjeta son una sola póliza con dos piernas")
        url = f"{B}/bancos/{bbva.id}/conciliacion/"
        pagina = plano(con.get(url))
        self.ok(all(f'id="{k}">{v}</td>' in con.get(url).content.decode() for k, v in (("c_banco", "16,334.00"), ("c_cheques", "4,640.00"), ("c_libros", "11,694.00"),
                                                                                         ("c_diferencia", "0.00"))) and "CH-0012" in pagina,
                "B-24 en pantalla: las cuatro cifras y el cheque CH-0012 en «En libros y aún no en el banco»")
        negado = cum.post(f"{B}/bancos/{bbva.id}/conciliacion/revisar/").status_code
        r = plano(con.post(f"{B}/bancos/{bbva.id}/conciliacion/revisar/", follow=True))
        with self.en("contador", "contador", DIC, self.mic):
            rev = Conciliacion.objects.get()
        self.ok(negado == 403 and "✓ Revisada" in r and (rev.saldo_banco, rev.cheques_transito, rev.saldo_libros, rev.revisada_por) == (
            D("16334.00"), D("4640.00"), D("11694.00"), "contador"),
            "El contador revisa la conciliación de BBVA: queda la fotografía con su nombre y hora; el auxiliar no puede (403)")
        self.ok("✓ Revisada" in plano(fran.get(f"{B}/bancos/")), "Francisco (socio) la ve revisada en el tablero de Bancos de Cumbres")

        # ───────────────────────────────────────────────────────────── 7 · el cheque se cobra en enero (PDF)
        self.titulo("7 · Enero: el estado de BBVA llega en PDF; el cheque 0012 ya se cobró (DEC-25)")
        enero = [("M-0301", "2027-01-05", "CHEQUE PAGADO 0012", "4640.00", "0")]
        roto = estado_pdf(enero + [("M-0302", "2027-01-06", "SPEI RECIBIDO", "0", "100.00")], "16334.00", "2027-01-01", "2027-01-07", omitir=("M-0302",))
        r = plano(cum.post(f"{B_ENE}/bancos/{bbva.id}/importar/", {"archivo": SimpleUploadedFile("bbva_enero.pdf", roto, content_type="application/pdf")}, follow=True))
        self.ok("BAN-SALDO" in r, "PDF al que le falta un renglón: la prueba de saldo lo detiene y no entra nada (V-38)")
        pdf = estado_pdf(enero, "16334.00", "2027-01-01", "2027-01-07")
        r = plano(cum.post(f"{B_ENE}/bancos/{bbva.id}/importar/", {"archivo": SimpleUploadedFile("bbva_enero.pdf", pdf, content_type="application/pdf")}, follow=True))
        self.ok("1 movimiento(s) nuevo(s)" in r and "= 11,694.00 ✓" in r, "El PDF correcto entra: 16,334.00 − 4,640.00 = 11,694.00 ✓")
        m301 = self.mov("M-0301", self.mic)
        ficha = plano(cum.get(f"{B_ENE}/bancos/movimiento/{m301}/"))
        r = plano(cum.post(f"{B_ENE}/bancos/movimiento/{m301}/ligar/", {"partida": v4["partida"].id}, follow=True))
        with self.en("contador", "contador", ENE, self.mic):
            c = bancos.conciliar(bbva, ENE)
            iva = Propuesta.objects.get(evento_tipo="IVA_CHEQUE")
            f8840 = DocumentoCartera.objects.get(folio="F-8840")
            ligada = PartidaTransito.objects.get().movimiento_id
        self.ok("¿Es CH-0012?" in ficha and "ya no está en tránsito" in r and ligada == m301 and (c["transito"], c["cuadra"]) == ([], True),
                "El renglón M-0301 se liga con CH-0012: deja de estar en tránsito y enero concilia en 11,694.00")
        self.ok((iva.total, iva.estado, f8840.iva_en_transito) == (D("640.00"), "preparada", D("640.00")),
                "El IVA del cheque (640.00) pasa de 119 a 118 hasta que una persona valide su propuesta: queda en «Por validar» de enero")

        # ───────────────────────────────────────────────────────────── 8 · aislamiento, privilegios y bitácora
        self.titulo("8 · Aislamiento por empresa, privilegios y bitácora")
        self.ok(cum.get(f"{A}/bancos/").status_code == 404 and aux.get(f"{B}/bancos/").status_code == 404
                and aux.get(f"{B_ENE}/bancos/movimiento/{m301}/").status_code == 404,
                "Cada auxiliar sólo entra a los bancos de su empresa (404 en la otra)")
        negados = 0
        with self.en(periodo=DIC):
            for sql in ("UPDATE movimiento_bancario SET abono = 1", "DELETE FROM corte_bancario", "UPDATE rectificacion SET estado = 'pendiente'",
                        "DELETE FROM layout_version", "UPDATE conciliacion SET diferencia = 0", "UPDATE aplicacion SET importe = 1"):
                try:
                    with transaction.atomic(), connection.cursor() as cur:
                        cur.execute(sql)
                except DatabaseError:
                    negados += 1
        self.ok(negados == 6, "El rol web no edita el original bancario, el layout, la rectificación ni las aplicaciones")
        with self.en("contador", "contador", DIC):
            cuadra = consultas.balanza(DIC, 1).cuadra and consultas.verificar_saldos() == []
            cadena = bit.verificar()
            eventos = set(Bitacora.objects.values_list("evento", flat=True))
        with self.en("contador", "contador", DIC, self.mic):
            cuadra_mic = consultas.balanza(DIC, 1).cuadra and consultas.verificar_saldos() == []
            cadena_mic = bit.verificar()
        cuadra_mic = cuadra_mic and self.control(self.mic) == [] and self.control() == []
        self.ok(cuadra and cuadra_mic, "Las balanzas de ambas empresas cuadran y los saldos coinciden con las líneas; RQ-19 sin diferencias")
        self.ok(cadena["ok"] and cadena_mic["ok"] and {"CORTE_IMPORTADO", "CORTE_RECHAZADO", "CORTE_REPETIDO", "LAYOUT_CONFIRMADO", "RECTIFICACION_SOLICITADA",
                                                       "RECTIFICA_APLICACION", "ACLARACION_BANCARIA", "CIERRE_DETENIDO", "EXPORTACION"} <= eventos,
                "La bitácora encadenada está íntegra y registra cortes, rechazos, layouts, la rectificación y el cierre detenido",
                f"{cadena['total']} + {cadena_mic['total']} eventos")
        self.ok(self.prop("MB-05", DIC).pendiente == "", "Queda MB-05 (400.00 a V-001) lista en «Por validar» de diciembre para recorrerla a mano")
