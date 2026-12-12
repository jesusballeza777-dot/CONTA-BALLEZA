"""make demo-f05 · Consultas, auxiliares y sucursales (M09 · M11 · M35 · biblia §11.6 · A22 · A29 · A40 · A49), con datos sintéticos.

  1 P2 por el camino real: Refacciones del Centro Norte, enero de 2027, sucursales A y B. Cada póliza con su decisión.
  2 La línea lleva su sucursal: la venta la hereda del lugar de expedición, la renta se reparte 60/40 con regla aprobada
    y los honorarios, que nadie sabe de quién son, quedan «Por asignar».
  3 Cifras de aceptación de P2 y resultados por sucursal: sucursales + «Por asignar» = consolidado.
  4 Auxiliar con saldo corrido y saldo a una fecha; Σ auxiliar = mayor; Σ documentos = cuenta de control.
  5 Búsqueda universal por folio, UUID, importe (con y sin IVA) y RFC; el mismo folio en dos empresas.
  6 Filtros visibles y guardables por rol; exportar imprime filtros, rango, moneda y RFC.
  7 De la balanza al XML y al renglón bancario; el instrumento que cuenta clics y segundos (la medición la hace una persona).
  8 «Por asignar»: Σ asignaciones = importe original; regla nueva con vigencia; lo publicado no se mueve.
  9 Costo de ventas con reporte de almacén: del resultado con costo pendiente al definitivo.
 10 Barreras: permisos, aislamiento, base de datos y bitácora.
"""
import hashlib
import logging
import re
from datetime import date
from decimal import Decimal as D

from django.contrib.auth import get_user_model
from django.db import connection, transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from despacho import bitacora as bit
from despacho.contexto import contexto_empresa
from despacho.esquemas import ident, reiniciar_datos_de_demostracion
from despacho.models import PerfilUsuario
from despacho.servicios import confirmar_perfil, crear_empresa
from libro import busqueda, cartera, catalogo, consultas, recorrido, soporte, sucursales
from libro.contabilidad import clave_idempotente, contabilizar, fm, huella_propuesta, linea, propuesta
from libro.escenario_p2 import (B, BASE_REPARTO, COSTO, ENE, HONORARIOS, I8, INVENTARIO, RENTA, SUCURSALES, V, costo, p2)
from libro.models import (AsignacionDimension, Bitacora, Cuenta, DocumentoCartera, DocumentoFiscal, FiltroGuardado, MedicionRecorrido,
                          MovimientoBancario, Poliza, PolizaLinea, ReglaReparto)
from libro.sucursales import ErrorSucursal

from .demo_f02 import CLAVE
from .demo_f03a import Command as F03A, plano

SNO, RCN = "SNO2001019X1", "RCN1905153K7"
HOY = "2027-02-05"                                # fecha operativa de la demostración: enero ya terminó y se está revisando
R, S = f"/e/{RCN}/{ENE}", f"/e/{SNO}/{ENE}"
INI, FIN = date(2027, 1, 1), date(2027, 1, 31)
CXC_TALLERES = "105-01-001"


class Command(F03A):
    help = "Demostración de F05: búsqueda, filtros, auxiliar a una fecha, de la cifra al soporte y sucursales (P2)."

    def handle(self, *a, **o):
        logging.getLogger("django.request").setLevel(logging.ERROR)      # los 403/404 son parte de la demostración
        self.resultados = []
        with override_settings(FECHA_OPERATIVA=HOY):
            self.recorrido()
        total, buenos = len(self.resultados), sum(self.resultados)
        self.stdout.write("\n" + "─" * 72)
        estilo = self.style.SUCCESS if total == buenos else self.style.ERROR
        self.stdout.write(estilo(f"F05 · {buenos} de {total} comprobaciones correctas"))
        self.stdout.write("\nPENDIENTE DE UNA PERSONA (criterio de cierre de F05): medir el recorrido «de la cifra al soporte» en ≤ 4 clics y 60 s.")
        self.stdout.write("  El sistema sólo trae el instrumento; esta demostración no deja ninguna medición terminada para no darla por hecha.")
        self.stdout.write("\nPara verlo en el navegador (la demostración ocurre el 05/02/2027, por eso se fija la fecha operativa):")
        self.stdout.write(f"  DESPACHO_HOY={HOY} make run → http://127.0.0.1:8000{R}/balanza/   (contraseña de todos: {CLAVE})")
        self.stdout.write("  1 contador · Balanza → «Medir recorrido desde esta balanza» → abre 401 Ventas → 401-01-000 → D-01 → «XML de V-101».")
        self.stdout.write("    Al llegar, la balanza muestra los clics y los segundos de TU recorrido contra la meta (4 clics, 60 s).")
        self.stdout.write(f"  2 aux_centro · http://127.0.0.1:8000{R}/sucursales/ : resultados por sucursal, «Por asignar» 10,000.00 (honorarios de D-06)")
        self.stdout.write("    y las reglas de reparto de la renta (60/40 en enero; 50/50 desde febrero).")
        self.stdout.write(f"  3 cualquiera · pulsa «/» y busca 23,200.00 · 20000 · V-101 · TUN160415AB7 · D-01 (en {RCN} y en {SNO} son pólizas distintas)")
        self.stdout.write(f"  4 contador · http://127.0.0.1:8000{R}/auxiliares/?cuenta={B}&al=2027-01-15 : saldo del banco al 15/01 = 120,800.00")
        self.stdout.write(f"  5 aux_centro · http://127.0.0.1:8000{R}/polizas/?cliente=TALLERES : filtros visibles; ↑ ↓ Enter abren; Alt+← regresa igual")
        if total != buenos:
            raise SystemExit(1)

    # ───────────────────────────────────────────────────────────────── utilidad
    def escenario(self):
        U = get_user_model()
        reiniciar_datos_de_demostracion()
        u = {}
        for nombre, socio in [("francisco", True), ("contador", False), ("aux_norte", False), ("aux_centro", False), ("fiscal", False)]:
            u[nombre] = U.objects.create_user(nombre, password=CLAVE)
            PerfilUsuario.objects.create(usuario=u[nombre], es_socio=socio)
        self.sno = crear_empresa(rfc=SNO, razon_social="Servicios Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 12, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_norte"]], fiscalista=u["fiscal"])
        self.rcn = crear_empresa(rfc=RCN, razon_social="Refacciones del Centro Norte, S.A. de C.V.", regimen="601", vigente_desde=date(2026, 1, 1),
                                 creada_por=u["francisco"], contador=u["contador"], auxiliares=[u["aux_centro"]], fiscalista=u["fiscal"],
                                 sucursales=SUCURSALES)
        for empresa in (self.sno, self.rcn):
            confirmar_perfil(empresa, u["contador"])
            with contexto_empresa(empresa, u["contador"], "contador", ENE):
                catalogo.aplicar_plantilla("base")
                catalogo.aprobar_mapa()
        self.u = u
        return u

    def rc(self, rol="auxiliar"):
        nombre = {"auxiliar": "aux_centro", "contador": "contador", "socio": "francisco", "fiscalista": "fiscal"}[rol]
        return self.en(nombre, rol, ENE, self.rcn)

    def L(self, nombre):
        with self.rc("contador"):
            return [(l.cuenta_id, f"{l.debe:.2f}", f"{l.haber:.2f}", l.sucursal)
                    for l in PolizaLinea.objects.filter(poliza_id=self.k.polizas[nombre].poliza_id).order_by("renglon")]

    def imprimir(self, nombre):
        with self.rc("contador"):
            pz = Poliza.objects.get(pk=self.k.polizas[nombre].poliza_id)
            self.stdout.write(f"      {pz.folio} · {pz.fecha_economica:%d/%m/%Y} · {pz.concepto[:86]}")
            for l in PolizaLinea.objects.filter(poliza=pz).select_related("cuenta").order_by("renglon"):
                suc = f"   sucursal {l.sucursal}" if l.sucursal else ("   «Por asignar»" if l.cuenta.tipo == "resultados" else "")
                self.stdout.write(f"        {l.cuenta_id}  {fm(l.debe) if l.debe else '':>12}  {fm(l.haber) if l.haber else '':>12}{suc}")

    @staticmethod
    def href(r, patron):
        m = re.search(rf'href="([^"]*{patron}[^"]*)"', r.content.decode())
        return m.group(1).replace("&amp;", "&") if m else ""

    def sql_dueno(self, sql, params=None):
        """SQL como dueño de la base, fuera de todo contexto, para probar las barreras de la propia base."""
        try:
            with transaction.atomic(), connection.cursor() as c:
                c.execute(sql.replace("@.", ident(self.rcn.esquema) + "."), params)
                c.execute("SET CONSTRAINTS ALL IMMEDIATE")
            return None
        except DatabaseError as e:
            return str(e).splitlines()[0]

    # ════════════════════════════════════════════════════════════════════
    def recorrido(self):
        u = self.escenario()
        aux, con, fran, norte = (self.cliente(u[n]) for n in ("aux_centro", "contador", "francisco", "aux_norte"))

        # ───────────────────────────────────────────────────────────── 1 · P2 por el camino real
        self.titulo("1 · P2: Refacciones del Centro Norte, enero de 2027, con sucursales A y B — cada póliza con su decisión")

        def rq19():
            malas = [x for x in cartera.verificar_control() if not x["coincide"]]         # dentro del contexto de quien validó
            assert not malas, malas
        self.k = k = p2(self.rcn, u["contador"], u["aux_centro"], hasta="enero", tras_validar=rq19)
        with self.rc():
            folios = [p.folio for p in consultas.diario(ENE)]
            validadores = set(Poliza.objects.values_list("validado_por", flat=True))
        self.ok(folios == ["AP-00", "D-01", "D-02", "D-03", "I-01", "D-04", "D-05", "D-06", "I-02", "E-01", "E-02", "E-03", "I-03"],
                "Trece pólizas publicadas (apertura, seis provisiones, tres cobros y tres pagos), una decisión por póliza", " ".join(folios))
        self.ok(validadores == {"aux_centro", "contador"}, "Cada póliza lleva quién la validó; tras cada una, Σ documentos = cuenta de control (RQ-19)")

        # ───────────────────────────────────────────────────────────── 2 · la sucursal vive en la línea
        self.titulo("2 · La sucursal es una dimensión de la línea de resultados (M35): heredada, repartida o «Por asignar»")
        for n in ("D-01", "D-05", "D-06", "I-02"):
            self.imprimir(n)
        self.ok(self.L("D-01") == [(CXC_TALLERES, "23200.00", "0.00", None), (V, "0.00", "20000.00", "A"), ("209-01-000", "0.00", "3200.00", None)],
                "V-101 hereda la sucursal A de su lugar de expedición (CP 64000); el cliente y el IVA no llevan sucursal")
        self.ok(self.L("D-05")[:2] == [(RENTA, "6000.00", "0.00", "A"), (RENTA, "4000.00", "0.00", "B")],
                "G-301 renta 10,000.00: la regla aprobada 60/40 la reparte en 6,000.00 (A) y 4,000.00 (B)", BASE_REPARTO)
        self.ok(self.L("D-06")[0] == (HONORARIOS, "10000.00", "0.00", None), "G-302 honorarios 10,000.00: nadie dijo de quién son → «Por asignar»")
        self.ok(all(s is None for _, _, _, s in self.L("I-02")),
                "MB-302: la venta de A se cobra en la cuenta central; el banco es de tesorería y la venta conserva A")
        with self.rc():
            regla = k.regla
            v101 = DocumentoFiscal.objects.get(referencia="V-101")
            origen = sucursales.del_documento(v101)
        self.ok((regla.estado, regla.propuesta_por, regla.decidida_por) == ("aprobada", "aux_centro", "contador") and origen == ("A", "lugar de expedición"),
                "La regla la propuso el auxiliar con su base y la aprobó el contador; la sucursal de V-101 dice de dónde sale")

        # ───────────────────────────────────────────────────────────── 3 · cifras de aceptación
        self.titulo("3 · Cifras de aceptación de P2 (laboratorio) y resultados por sucursal")
        with self.rc("contador"):
            banco = consultas.saldo(B, hasta=FIN)
            ins = {f: DocumentoCartera.objects.get(folio=f).insoluto for f in ("V-101", "V-102")}
            cxp = sum((d.insoluto for d in DocumentoCartera.objects.filter(tipo="CXP")), D("0.00"))
            iva_mb302 = PolizaLinea.objects.get(poliza_id=k.polizas["I-02"].poliza_id, cuenta_id=I8).haber
            rep = sucursales.reporte(INI, FIN)
            cuadra = consultas.balanza(ENE, 1).cuadra and not consultas.verificar_saldos()
        self.ok(banco == D("66366.67"), "Banco al 31/01/2027", fm(banco))
        self.ok((ins["V-101"], ins["V-102"], cxp) == (D("5880.00"), D("0.00"), D("0.00")), "Saldo de V-101, de V-102 y cuentas por pagar",
                f"{fm(ins['V-101'])} · {fm(ins['V-102'])} · {fm(cxp)}")
        self.ok(iva_mb302 == D("2068.97"), "IVA cobrado en MB-302 (parcialidad de 15,000.00 sobre V-101)", fm(iva_mb302))
        ing, gas = rep.seccion("INGRESOS"), rep.seccion("GASTOS_GENERALES")
        self.stdout.write(f"      {'':28}{'A':>12}{'B':>12}{'Por asignar':>14}{'Consolidado':>14}")
        for nombre, f in (("Ventas netas", ing.totales), ("Gastos generales", gas.totales), ("Resultado", rep.resultado)):
            tot = sum(f.values(), D("0.00"))
            self.stdout.write(f"      {nombre:28}{fm(f.get('A', 0)):>12}{fm(f.get('B', 0)):>12}{fm(f.get(None, 0)):>14}{fm(tot):>14}")
        self.ok((ing.totales["A"], ing.totales["B"]) == (D("18000.00"), D("5000.00")), "Ventas netas: A 18,000.00 (20,000.00 − 2,000.00 de la nota) y B 5,000.00")
        self.ok((rep.celda(RENTA, "A"), rep.celda(RENTA, "B")) == (D("6000.00"), D("4000.00")), "Renta: A 6,000.00 y B 4,000.00; el consolidado es la factura (10,000.00)")
        self.ok(rep.por_asignar == D("10000.00") and rep.celda(HONORARIOS, None) == D("10000.00"), "«Por asignar»: 10,000.00 (honorarios)")
        self.ok(rep.consolidado == D("3000.00") and sum(rep.resultado.values()) == rep.consolidado and cuadra,
                "Sucursales + «Por asignar» = consolidado = resultado de la empresa con costo pendiente", fm(rep.consolidado))

        # ───────────────────────────────────────────────────────────── 4 · auxiliar y cuadres
        self.titulo("4 · Auxiliar con saldo corrido y saldo a una fecha (M11): Σ auxiliar = mayor; Σ documentos = cuenta de control")
        with self.rc("contador"):
            a = consultas.auxiliar(B, INI, FIN)
            corrido = [fm(l.saldo) for l in a.movimientos]
            al15, al14 = consultas.auxiliar(B, INI, date(2027, 1, 15)).final, consultas.auxiliar(B, INI, date(2027, 1, 14)).final
            acumulativas = [c.codigo for c in Cuenta.objects.filter(afectable=False)]
            cuadres = [consultas.cuadre_auxiliares(c, FIN) for c in acumulativas]
            bal = consultas.balanza(ENE, 3)
            iguales = all(consultas.auxiliar(r.codigo, INI, FIN).final == r.final for r in bal.renglones)
            c105 = consultas.cuadre_auxiliares("105-00-000", FIN)
        self.ok(corrido == ["105,800.00", "120,800.00", "86,000.00", "76,466.67", "64,866.67", "66,366.67"] and a.inicial == D("100000.00"),
                "Auxiliar del banco: saldo inicial 100,000.00 y saldo corrido renglón por renglón", " → ".join(corrido))
        self.ok((al15, al14) == (D("120800.00"), D("105800.00")), "Saldo a una fecha pasada, reconstruido desde las líneas: al 15/01 y al 14/01",
                f"{fm(al15)} · {fm(al14)}")
        self.ok(all(c.cuadra for c in cuadres) and iguales, "Σ auxiliares = mayor en todas las cuentas acumulativas, y cada auxiliar llega a su renglón de balanza",
                f"{len(cuadres)} cuentas acumulativas · {len(bal.renglones)} auxiliares")
        self.ok((c105.suma, c105.mayor) == (D("5880.00"), D("5880.00")), "Clientes: Σ de sus auxiliares 5,880.00 = mayor 5,880.00")
        pag = con.get(f"{R}/auxiliares/?cuenta=105-00-000")
        t = plano(pag)
        self.ok("✓ Coincide Al 31/01/2027: Σ de 2 auxiliares 5,880.00 D · mayor 5,880.00 D" in t
                and "✓ Coincide Al 31/01/2027: documentos con saldo 5,880.00 · mayor 5,880.00 (RQ-19)" in t,
                "La pantalla del mayor muestra los dos cuadres: Σ auxiliares = mayor y Σ documentos = cuenta de control")
        pag = con.get(f"{R}/auxiliares/?cuenta={B}&al=2027-01-15")
        self.ok("Saldo al 15/01/2027" in plano(pag) and re.search(r'id="saldo_final">\s*120,800\.00 D', pag.content.decode()) is not None,
                "…/auxiliares/?cuenta=102-01-001&al=2027-01-15 muestra el saldo a esa fecha; lo posterior al corte no aparece")
        # Una póliza revertida y su contrapartida aparecen las dos, enlazadas.
        with self.rc("contador"):
            p = propuesta("diario", date(2027, 1, 29), "Depósito registrado por error", ("MANUAL", "demo-f05-error", 1),
                          [linea(B, debe="100.00", documento="DEP-X"), linea("205-99-000", haber="100.00")], evidencia="Ficha de depósito")
            o = contabilizar(p, clave_idem=clave_idempotente(RCN, "MANUAL", "demo-f05-error"), huella_vista=huella_propuesta(p), rfc_ruta=RCN)
            esp = propuesta("diario", date(2027, 1, 30), f"Contrapartida de {o.folio}", ("REVERSION", str(o.poliza_id), 1),
                            [linea(B, haber="100.00", documento="DEP-X"), linea("205-99-000", debe="100.00")],
                            evidencia="El depósito era de otra empresa", revierte_a=o.poliza_id)
            c = contabilizar(esp, clave_idem=clave_idempotente(RCN, "REVERSION", o.poliza_id), huella_vista=huella_propuesta(esp), rfc_ruta=RCN)
            final = consultas.auxiliar(B, INI, FIN).final
        t = plano(con.get(f"{R}/auxiliares/?cuenta={B}"))
        self.ok(f"{o.folio} revertida por {c.folio}" in t and f"{c.folio} revierte a {o.folio}" in t and final == D("66366.67"),
                f"{o.folio} y su contrapartida {c.folio} aparecen las dos, enlazadas, y el saldo no cambia", fm(final))

        # ───────────────────────────────────────────────────────────── 5 · búsqueda universal
        self.titulo("5 · Búsqueda universal «/» (M09): folio, UUID, importe con y sin IVA y RFC — limitada al RFC de la pestaña")
        with self.rc():
            def motivos(q, lista="documentos"):
                return [(getattr(x, "referencia", None) or getattr(x, "folio", None) or getattr(x, "mov_id", None), x.motivos)
                        for x in getattr(busqueda.buscar(q), lista)]
            por_folio = motivos("d-01", "polizas")
            por_uuid = motivos(str(v101.uuid)[:13])
            con_iva, sin_iva = motivos("23,200.00"), motivos("$20000")
            por_rfc = motivos("tun160415ab7")
            por_mov = motivos("MB-302", "polizas")
            vacio = busqueda.buscar("  ").total
        self.ok(por_folio == [("D-01", ["folio de la póliza"])], "Por folio de póliza: «d-01» → D-01")
        self.ok(por_uuid == [("V-101", ["UUID"])], f"Por un fragmento de UUID: «{str(v101.uuid)[:13]}» → V-101")
        self.ok(con_iva == [("V-101", ["total (con impuestos)"])] and sin_iva == [("V-101", ["subtotal (sin IVA)"])],
                "Por importe: «23,200.00» lo encuentra por su total y «$20000» por su subtotal sin IVA — y dice por cuál coincide")
        self.ok(por_rfc == [("V-101", ["RFC del receptor"]), ("NC-101", ["RFC del receptor"])], "Por RFC: «tun160415ab7» → V-101 y NC-101")
        self.ok(por_mov and por_mov[0][0] == "I-02" and "aplica el movimiento MB-302" in por_mov[0][1] and vacio == 0,
                "Por renglón bancario: «MB-302» lleva a la póliza I-02; una búsqueda vacía no devuelve «todo»")
        # El mismo folio en dos empresas.
        with self.en("aux_norte", "auxiliar", ENE, self.sno):
            p = propuesta("diario", date(2027, 1, 4), "Renta de enero de Servicios Norte", ("MANUAL", "demo-f05-sno", 1),
                          [linea(RENTA, debe="777.00"), linea(B, haber="777.00")], evidencia="Recibo de renta")
            sno = contabilizar(p, clave_idem=clave_idempotente(SNO, "MANUAL", "demo-f05-sno"), huella_vista=huella_propuesta(p), rfc_ruta=SNO)
            en_sno = [x.concepto for x in busqueda.buscar("D-01").polizas]
            ajeno = busqueda.buscar("V-101").total + busqueda.buscar("23,200.00").total + busqueda.buscar("TUN160415AB7").total
        with self.rc():
            en_rcn = [x.concepto for x in busqueda.buscar("D-01").polizas]
            ajeno += busqueda.buscar("777.00").total
        self.ok(sno.folio == "D-01" and en_sno == ["Renta de enero de Servicios Norte"] and en_rcn == ["V-101 TALLERES UNIDOS (PPD)"] and ajeno == 0,
                "El mismo folio D-01 existe en las dos empresas: cada pestaña ve el suyo y nada de la otra",
                f"{SNO}: «{en_sno[0]}» · {RCN}: «{en_rcn[0]}»")
        p_rcn, p_sno = con.get(f"{R}/buscar/?q=D-01"), con.get(f"{S}/buscar/?q=D-01")
        self.ok("V-101 TALLERES UNIDOS" in plano(p_rcn) and "Servicios Norte" not in plano(p_rcn).split("M09")[1]
                and "Renta de enero de Servicios Norte" in plano(p_sno) and "TALLERES" not in plano(p_sno),
                "En pantalla, la misma búsqueda en dos pestañas del mismo contador da dos resultados distintos")
        self.ok(norte.get(f"{R}/buscar/?q=D-01").status_code in (403, 404),
                "aux_norte no está asignado a Refacciones: no entra a su búsqueda, busque lo que busque")

        # ───────────────────────────────────────────────────────────── 6 · filtros y exportación
        self.titulo("6 · Filtros visibles y guardables por rol (A49); exportar imprime filtros, rango, moneda y RFC")
        pag = aux.get(f"{R}/polizas/?cliente=TALLERES&tipo=ingreso")
        t = plano(pag)
        self.ok("Filtros activos: Tipo: Ingreso × Tercero: TALLERES × Quitar todos" in t and "Total · 1 póliza 17,068.97 17,068.97" in t,
                "…/polizas/?cliente=TALLERES&tipo=ingreso: los filtros que acotan la lista se ven en pantalla y viajan en la ruta")
        pag = aux.get(f"{R}/polizas/?tipo=egreso&sucursal=Z&importe=abc")
        self.ok("La sucursal «Z» no existe en esta empresa: no se aplicó." in plano(pag) and "«abc» no es un importe: no se aplicó." in plano(pag),
                "Un filtro ilegible no se aplica y se avisa: nunca se muestra «todo» en silencio")
        aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="Egresos de A", consulta=f"tipo=egreso&sucursal=A&rfc={SNO}&periodo=2026-12"))
        aux.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="Egresos de A", consulta="sucursal=A&tipo=egreso"))
        with self.rc():
            guardados = [(f.rol, f.nombre, f.consulta) for f in FiltroGuardado.objects.all()]
        self.ok(guardados == [("auxiliar", "Egresos de A", "tipo=egreso&sucursal=A")],
                "El auxiliar guarda «Egresos de A»: se guarda la consulta, nunca la empresa ni el periodo; repetirlo no duplica", guardados[0][2] if guardados else "")
        self.ok("Egresos de A" in plano(aux.get(f"{R}/polizas/")) and "Egresos de A" not in plano(con.get(f"{R}/polizas/"))
                and fran.post(f"{R}/filtros/guardar/", dict(pantalla="polizas", nombre="x", consulta="tipo=egreso")).status_code == 403,
                "El filtro es de la función que lo guardó: el contador no lo ve y el socio, que sólo consulta, no guarda filtros")
        csv_ = con.get(f"{R}/polizas/exportar.csv?tipo=egreso&desde=2027-01-20&proveedor=garza").content.decode("utf-8-sig").splitlines()
        for x in csv_[:7]:
            self.stdout.write(f"      {x}")
        self.ok(csv_[:6] == [f"# RFC: {RCN}", '"# Razón social: Refacciones del Centro Norte, S.A. de C.V."', f"# Periodo: {ENE}",
                             "# Rango: 2027-01-20 a 2027-01-31", "# Moneda: importes en MXN", "# Filtros: Tipo=Egreso; Tercero=garza; Desde=20/01/2027"]
                and csv_[-1] == "TOTALES,,,1 pólizas,,,,,,,,11133.33,11133.33",
                "La exportación respeta rango, moneda y RFC e imprime los filtros activos; sólo trae lo filtrado (E-02)")

        # ───────────────────────────────────────────────────────────── 7 · de la cifra al soporte
        self.titulo("7 · De la cifra al soporte (A22): balanza → mayor → auxiliar → póliza → XML o renglón bancario")
        d01, i02 = k.polizas["D-01"], k.polizas["I-02"]
        r0 = con.get(f"{R}/balanza/")
        self.ok("Sin mediciones: nadie ha medido todavía este recorrido en esta empresa. La meta no se da por cumplida." in plano(r0),
                "Antes de medir, la balanza lo dice: «Sin mediciones… La meta no se da por cumplida»")
        con.post(f"{R}/recorrido/iniciar/", dict(origen=f"{R}/balanza/"))
        r0 = con.get(f"{R}/balanza/")
        r1 = con.get(self.href(r0, r"auxiliares/\?cuenta=401-00-000"))
        r2 = con.get(f"{R}/auxiliares/" + self.href(r1, rf"\?cuenta={V}"))
        r3 = con.get(self.href(r2, rf"/polizas/{d01.poliza_id}/"))
        with self.rc("contador"):
            m = recorrido.en_curso()
            clics = (m.clics, [p["ruta"].replace(R, "…") for p in m.pasos]) if m else (None, [])
            fa = v101.fuente
        self.ok(clics[0] == 3 and "XML de V-101" in plano(r3), "El instrumento cuenta cada pantalla: balanza → mayor de Ventas → auxiliar 401-01-000 → D-01",
                " · ".join(clics[1]))
        con.post(f"{R}/recorrido/abandonar/")                 # la demostración no deja una medición terminada: la meta la mide una persona
        x = con.get(self.href(r3, r"/originales/\d+/ver/"))
        self.ok(x.status_code == 200 and x["Content-Type"] == "text/plain; charset=utf-8" and hashlib.sha256(x.content).hexdigest() == fa.huella
                and x["X-Content-Type-Options"] == "nosniff" and "sandbox" in x["Content-Security-Policy"],
                "Cuarta pantalla: el XML de V-101 tal como se recibió, byte por byte (misma huella), servido como texto y nunca como página",
                f"huella {fa.huella[:16]}…")
        r1 = aux.get(self.href(aux.get(f"{R}/balanza/"), r"auxiliares/\?cuenta=102-00-000"))
        r2 = aux.get(f"{R}/auxiliares/" + self.href(r1, rf"\?cuenta={B}"))
        r3 = aux.get(self.href(r2, rf"/polizas/{i02.poliza_id}/"))
        with self.rc():
            mov = MovimientoBancario.objects.get(mov_id="MB-302")
            sop = [(s.clase, s.titulo) for s in soporte.de_poliza(Poliza.objects.get(pk=i02.poliza_id))]
        r4 = aux.get(self.href(r3, rf"/bancos/movimiento/{mov.id}/"))
        self.ok(r4.status_code == 200 and "MB-302" in plano(r4) and [c for c, _ in sop] == ["xml", "banco"],
                "La otra ruta: balanza → Bancos → 102-01-001 → I-02 → renglón MB-302 del estado; la póliza de cobro también enlaza el XML de V-101",
                " · ".join(t for _, t in sop))
        with self.rc("contador"):
            estados = sorted(MedicionRecorrido.objects.values_list("estado", flat=True))
            res = recorrido.resumen()
        self.ok(estados == ["abandonada"] and res == dict(mediciones=0, cumplen=0, meta_clics=4, meta_segundos=60, personas=[]),
                "La meta (4 clics, 60 s) es un parámetro con fuente y vigencia; la demostración no deja mediciones terminadas: la mide una persona")
        self.ok(con.get(f"{S}/originales/{fa.id}/ver/").status_code == 404, "El original de una empresa no existe en la pestaña de otra (404)")

        # ───────────────────────────────────────────────────────────── 8 · «Por asignar» y reglas con vigencia
        self.titulo("8 · «Por asignar» con responsable: Σ asignaciones = importe original; reglas de reparto con vigencia")
        with self.rc():
            pend = sucursales.pendientes(INI, FIN)
            linea_id = pend[0].linea.id
        antes = self.L("D-06")
        self.ok([(p.linea.poliza.folio, p.importe, p.responsable) for p in pend] == [("D-06", D("10000.00"), "aux_centro")],
                "La línea de honorarios de D-06 está «Por asignar» y tiene responsable: quien validó la póliza")
        pag = aux.post(f"{R}/sucursales/accion/", dict(accion="asignar", linea=linea_id, imp_A="6000.00", imp_B="", motivo="Asesoría"), follow=True)
        self.ok("SUC-8 · Σ asignaciones 6,000.00 ≠ importe original 10,000.00: la línea se asigna completa." in plano(pag),
                "Asignar sólo 6,000.00 de 10,000.00 se rechaza (SUC-8): la línea se asigna completa")
        err = self.sql_dueno("WITH a AS (INSERT INTO @.asignacion_dimension (linea_id, motivo, asignado_por) VALUES (%s, 'x', 'x') RETURNING id) "
                             "INSERT INTO @.asignacion_dimension_parte (asignacion_id, sucursal, importe) SELECT id, 'A', 4000 FROM a", [linea_id])
        self.ok(err is not None and "≠ importe original" in err, "La propia base de datos rechaza una asignación parcial, aunque no pase por la pantalla", err or "")
        aux.post(f"{R}/sucursales/accion/", dict(accion="asignar", linea=linea_id, imp_A="5000.00", imp_B="5000.00", motivo="Asesoría para las dos sucursales"))
        with self.rc():
            rep2 = sucursales.reporte(INI, FIN)
            asig = AsignacionDimension.objects.get()
        self.ok((rep2.celda(HONORARIOS, "A"), rep2.celda(HONORARIOS, "B"), rep2.por_asignar, rep2.consolidado) == (D("5000.00"), D("5000.00"), D("0.00"), D("3000.00"))
                and self.L("D-06") == antes,
                "Asignada 5,000.00 / 5,000.00 con un evento: se mueve la columna, no el consolidado (3,000.00), y la póliza D-06 no cambió")
        aux.post(f"{R}/sucursales/accion/", dict(accion="anular", asignacion=asig.id, motivo="Falta confirmar con el socio de quién fue la asesoría"))
        with self.rc():
            pend = sucursales.pendientes(INI, FIN)
            eventos = list(Bitacora.objects.filter(evento__startswith="SUCURSAL_ASIGN").order_by("id").values_list("evento", flat=True))
        self.ok(len(pend) == 1 and eventos == ["SUCURSAL_ASIGNADA", "SUCURSAL_ASIGNACION_ANULADA"],
                "Cambiar de opinión no borra nada: la asignación se anula con motivo y la línea vuelve a «Por asignar» (queda así para verla)")
        d05 = self.L("D-05")
        aux.post(f"{R}/sucursales/accion/", dict(accion="regla_proponer", cuenta=RENTA, pct_A="50", pct_B="50", desde="2027-02-01",
                                                 motivo="Nuevo contrato: mitad y mitad desde febrero"))
        with self.rc():
            nueva = ReglaReparto.objects.order_by("-id").first()
            sin_aprobar = sucursales.regla_vigente(RENTA, date(2027, 2, 15)).id
        negado = plano(aux.post(f"{R}/sucursales/accion/", dict(accion="regla_aprobar", regla=nueva.id), follow=True))
        con.post(f"{R}/sucursales/accion/", dict(accion="regla_aprobar", regla=nueva.id))
        with self.rc("contador"):
            vieja = ReglaReparto.objects.get(pk=regla.id)
            rige = (sucursales.regla_vigente(RENTA, date(2027, 1, 31)).id, sucursales.regla_vigente(RENTA, date(2027, 2, 1)).id)
        self.ok(sin_aprobar == regla.id and "SUC-1 · Las reglas de reparto las aprueba el contador." in negado,
                "El auxiliar propone la regla 50/50 desde febrero; mientras el contador no la apruebe, no rige (y el auxiliar no la aprueba)")
        self.ok(vieja.vigente_hasta == date(2027, 1, 31) and rige == (regla.id, nueva.id) and self.L("D-05") == d05,
                "Aprobada: la regla 60/40 cierra su vigencia el 31/01 y la 50/50 rige desde el 01/02; la renta de enero ya publicada no se mueve")
        err = self.sql_dueno("UPDATE @.regla_reparto_parte SET porcentaje = 90 WHERE regla_id = %s AND sucursal = 'A'", [regla.id])
        self.ok(err is not None and "no se editan" in err, "Una regla aprobada no se edita ni en la base: se propone otra con su vigencia", err or "")

        # ───────────────────────────────────────────────────────────── 9 · costo de ventas
        self.titulo("9 · Costo de ventas con reporte de almacén (AJ-01): del resultado con costo pendiente al definitivo")
        costo(k)
        self.imprimir("AJ-01")
        with self.rc("contador"):
            rep3 = sucursales.reporte(INI, FIN)
            inv = consultas.saldo(INVENTARIO, hasta=FIN)
            margen = rep3.seccion("INGRESOS").total - rep3.seccion("COSTO_DE_VENTAS").total
        self.ok((rep3.celda(COSTO, "A"), rep3.celda(COSTO, "B"), inv) == (D("10800.00"), D("7200.00"), D("12000.00")),
                "El contador valida AJ-01: costo 10,800.00 (A) y 7,200.00 (B); inventario final 12,000.00")
        self.ok((margen, rep3.consolidado) == (D("5000.00"), D("-15000.00")), "Margen bruto 5,000.00 y resultado definitivo (15,000.00)",
                f"A {fm(rep3.resultado['A'])} · B {fm(rep3.resultado['B'])} · por asignar {fm(rep3.resultado[None])}")
        t = plano(con.get(f"{R}/sucursales/"))
        self.ok("Resultado (ingresos − costos − gastos) 1,200.00 (6,200.00) (10,000.00) (15,000.00)" in t and "Por asignar · 1 línea · 10,000.00" in t,
                "La pantalla de Sucursales muestra el reporte, lo pendiente con su responsable y las reglas con su vigencia")
        csv_ = con.get(f"{R}/sucursales/exportar.csv").content.decode("utf-8-sig").splitlines()
        self.ok(csv_[0] == f"# RFC: {RCN}" and "# Rango: 2027-01-01 a 2027-01-31" in csv_ and csv_[-1] == ",RESULTADO,1200.00,-6200.00,-10000.00,-15000.00",
                "Su exportación lleva RFC, rango y moneda, y sus columnas suman el consolidado", csv_[-1])

        # ───────────────────────────────────────────────────────────── 10 · barreras
        self.titulo("10 · Barreras: la empresa sin sucursales no ve la dimensión; permisos; base de datos; bitácora")
        pag = con.get(f"{S}/polizas/")
        self.ok('name="sucursal"' not in pag.content.decode() and f"{S}/sucursales/" not in pag.content.decode()
                and "Esta empresa no lleva sucursales." in plano(con.get(f"{S}/sucursales/")),
                "Servicios Norte no lleva sucursales: ni columna, ni filtro, ni menú (la dimensión sólo aparece donde se activó)")
        with self.rc("socio"):
            try:
                sucursales.asignar(linea_id, {"A": "10000.00"}, "Lo decide el socio")
                cod = None
            except ErrorSucursal as e:
                cod = e.codigo
        self.ok(cod == "SUC-1" and fran.get(f"{R}/sucursales/").status_code == 200, "El socio consulta el reporte por sucursal y no asigna (SUC-1)")
        negados = sum(self.sql_dueno(sql) is not None for sql in (
            "DELETE FROM @.asignacion_dimension", "UPDATE @.asignacion_dimension SET motivo = 'otro'", "DELETE FROM @.regla_reparto",
            "UPDATE @.dimension SET activa = false, vigente_desde = NULL, activada_por = NULL, activada_en = NULL", "DELETE FROM @.filtro_guardado",
            "DELETE FROM @.medicion_recorrido", "UPDATE @.poliza_linea SET sucursal = 'B' WHERE sucursal = 'A'"))
        self.ok(negados == 7, "Ni el dueño de la base borra asignaciones, reglas, filtros o mediciones, desactiva la dimensión o cambia la sucursal de una línea publicada",
                f"{negados} de 7 rechazados")
        cuadran, cadenas, total_ev, eventos = True, True, 0, set()
        for empresa in (self.sno, self.rcn):
            with self.en("contador", "contador", ENE, empresa):
                cuadran = cuadran and consultas.balanza(ENE, 1).cuadra and consultas.verificar_saldos() == [] \
                    and not [c for c in cartera.verificar_control() if not c["coincide"]]
                cadena = bit.verificar()
                cadenas, total_ev = cadenas and cadena["ok"], total_ev + cadena["total"]
                eventos |= set(Bitacora.objects.values_list("evento", flat=True))
        self.ok(cuadran, "Las dos balanzas cuadran, los saldos coinciden con las líneas y cada submayor de tercero es igual a su mayor (RQ-19)")
        self.ok(cadenas and {"REPARTO_APROBADO", "SUCURSAL_ASIGNADA", "FILTRO_GUARDADO", "EXPORTACION", "RECORRIDO_INICIADO"} <= eventos,
                "La bitácora encadenada está íntegra y registra reglas, asignaciones, filtros, exportaciones y mediciones", f"{total_ev} eventos")


__all__ = ["Command"]
