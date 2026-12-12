"""F07 · Expediente y paquete del dueño (M15 · B-28 · RQ-38), informe D+1 determinista (A53), recorrido del hallazgo (M19)
y vista madre del contador (B-17), sobre Diciembre V4."""
from datetime import date
from io import StringIO
from unittest import mock

from django.core.management import call_command
from django.db import transaction
from django.db.utils import DatabaseError
from django.test import override_settings

from libro import cierre, estados, expediente, informe, metadatos
from libro.escenario_v4 import CFDI
from libro.expediente import ErrorExpediente
from libro.informe import ErrorInforme
from libro.models import Bitacora, Entrega, Hallazgo, HallazgoResolucion, InformeDiario, Paquete, Periodo
from libro.sintetico import metadatos_sat

from .base import MIC, PER, SNO, ajustes, cliente, sql_dueno
from .test_cierre import ENE, HOY, Base, f9001, libera, publica


def cerrado_y_emitido(obj, motivo=""):
    c = libera(obj)
    with obj.con():
        e, _ = estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3", motivo=motivo)
    return c, e


def paquete_publicado(obj, destinatario="Ing. Dueño de MIC"):
    cerrado_y_emitido(obj)
    with obj.con():
        p = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
        p = expediente.aprobar(p.id, p.hash)
        expediente.entregar(p.id, destinatario, "correo", "Paquete diciembre 2026")
        return Paquete.objects.get(pk=p.pk)


@ajustes
@HOY
class PaqueteDelDueno(Base):
    def assertExp(self, codigo, fn, *a, **k):
        return self.assertError(codigo, fn, *a, clase=ErrorExpediente, **k)

    def test_el_paquete_sale_de_un_periodo_cerrado_y_de_la_emision_congelada(self):
        with self.con():
            self.assertEqual([c for c, _ in expediente.requisitos(PER)], ["EXP-1"])
            self.assertExp("EXP-1", expediente.preparar, PER, "Dueño", "Nota")
        libera(self)
        with self.con():
            self.assertEqual([c for c, _ in expediente.requisitos(PER)], ["EXP-2"])       # cerrado, pero sin estados emitidos
            self.assertExp("EXP-2", expediente.preparar, PER, "Dueño", "Nota")
            estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3")
            self.assertEqual(expediente.requisitos(PER), [])
            self.assertEqual(Paquete.objects.count(), 0)

    def test_borrador_aprobado_publicado_y_publicado_no_es_recibido(self):
        c, e = cerrado_y_emitido(self)
        with self.con("auxiliar"):
            self.assertExp("EXP-PERMISO", expediente.preparar, PER, "Dueño", "Nota")
        with self.con():
            self.assertExp("EXP-3", expediente.preparar, PER, " ", "Nota")
            p = expediente.preparar(PER, "Dueño", "")
            self.assertEqual((p.version, p.estado, p.cierre_id, p.emision_id, p.preparado_por, p.sustituye_id), (1, "borrador", c.id, e.id, "contador", None))
            self.assertEqual(p.contenido["kpis"], dict(ventas="29500.00", resultado="11650.00", efectivo="72354.00", por_cobrar="17200.00"))
            self.assertEqual(p.contenido["ventas_y_cobros"], dict(facturado="34800.00", cobrado="17020.00", por_cobrar="17200.00"))
            self.assertEqual(p.contenido["compras_y_pagos"], dict(recibido="17400.00", pagado="13800.00", por_pagar="4760.00"))
            self.assertEqual([(x["tercero"], x["saldo"], x["parte"]) for x in p.contenido["concentracion"]],
                             [("Talleres Escobedo", "11600.00", "67.4"), ("Grupo Acerero del Norte", "5600.00", "32.6")])
            self.assertEqual(p.contenido["pendientes_del_cliente"][0], "Identificar depósitos por 1500.00: ¿de qué cliente son?")
            self.assertEqual([(m["documento"], m["version"], m["aprobo"], m["formato"]) for m in p.manifiesto][:2],
                             [("Estados financieros", "v1", "contador", "Emisión congelada"), ("Balanza de comprobación", "v1", "contador", "Balanza congelada")])
            self.assertEqual({m["documento"]: m["hash"] for m in p.manifiesto}["Balanza de comprobación"], c.hash_balanza)
            # La auditoría interna no viaja.
            self.assertFalse({"lista", "hallazgos", "bitacora"} & set(p.contenido))
            self.assertExp("EXP-NOTA", expediente.aprobar, p.id, p.hash)
            p2 = expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.")
            self.assertEqual((p2.id, p2.version, Paquete.objects.count()), (p.id, 1, 1))  # el borrador se actualiza: no nace otro
            self.assertEqual(expediente.preparar(PER, "Dueño", "Diciembre cierra con utilidad de 11,650.00.").hash, p2.hash)
            self.assertExp("EXP-HUELLA", expediente.aprobar, p.id, p.hash)               # aprobó viendo la nota anterior
            self.assertExp("EXP-7", expediente.entregar, p.id, "Ing. Dueño de MIC", "correo")
        with self.con("auxiliar"):
            self.assertExp("EXP-PERMISO", expediente.aprobar, p.id, p2.hash)
        with self.con():
            a = expediente.aprobar(p.id, p2.hash)
            self.assertEqual((a.estado, a.aprobado_por, a.publicado_en), ("aprobado", "contador", None))
            self.assertEqual(expediente.aprobar(p.id, p2.hash).aprobado_en, a.aprobado_en)
            self.assertExp("EXP-4", expediente.preparar, PER, "Dueño", "Otra nota")       # aprobado: se entrega tal cual
            self.assertEqual([ok for _, ok in expediente.verificar(a)], [True] * 5)       # F11 añade la comprobación de los reportes
        with self.con("fiscalista"):
            self.assertExp("EXP-PERMISO", expediente.entregar, p.id, "Ing. Dueño de MIC", "correo")
        with self.con("auxiliar"):
            self.assertExp("EXP-8", expediente.entregar, p.id, "", "correo")
            self.assertExp("EXP-8", expediente.entregar, p.id, "Ing. Dueño de MIC", "paloma")
            en = expediente.entregar(p.id, "Ing. Dueño de MIC", "correo", "Paquete diciembre 2026")
            a.refresh_from_db()
            self.assertEqual((a.estado, a.publicado_por, en.publicada_por, en.recibida_en, en.acuse), ("publicado", "aux_b", "aux_b", None, ""))
            self.assertEqual(expediente.entregar(p.id, "Ing. Dueño de MIC", "correo").id, en.id)             # repetir no duplica
            otra = expediente.entregar(p.id, "Banco acreedor", "impreso")
            self.assertEqual(Entrega.objects.count(), 2)
            self.assertExp("EXP-9", expediente.acusar, en.id, "")
            en = expediente.acusar(en.id, "Respondió el correo el 15/01/2027")
            self.assertEqual((en.recibida_en is not None, en.acuse_por, Entrega.objects.get(pk=otra.pk).recibida_en), (True, "aux_b", None))
            self.assertEqual(expediente.acusar(en.id, "Otra constancia").acuse, "Respondió el correo el 15/01/2027")
            self.assertExp("EXP-10", expediente.avisar, en.id, "Correo")                  # sigue vigente: no hay sustitución que avisar
            self.assertEqual(list(Bitacora.objects.filter(evento__startswith="PAQUETE_").order_by("id").values_list("evento", flat=True)),
                             ["PAQUETE_BORRADOR", "PAQUETE_BORRADOR", "PAQUETE_APROBADO", "PAQUETE_ENTREGADO", "PAQUETE_ENTREGADO", "PAQUETE_RECIBIDO"])
            self.assertEqual([x["clase"] for x in cierre.efectos_externos(PER)], ["paquete_publicado", "paquete_publicado"])

    def test_la_base_congela_el_paquete_aprobado_y_el_registro_de_entrega(self):
        p = paquete_publicado(self)
        en = sql_dueno(self.b, "SELECT id FROM @.entrega")[0][0]
        for sql, par in (("UPDATE @.paquete SET contenido = '{}'::jsonb WHERE id = %s", [p.id]), ("UPDATE @.paquete SET hash = repeat('0', 64) WHERE id = %s", [p.id]),
                         ("UPDATE @.paquete SET nota_ejecutiva = 'otra' WHERE id = %s", [p.id]), ("UPDATE @.paquete SET estado = 'borrador' WHERE id = %s", [p.id]),
                         ("DELETE FROM @.paquete WHERE id = %s", [p.id]), ("DELETE FROM @.entrega WHERE id = %s", [en]),
                         ("UPDATE @.entrega SET destinatario = 'Otro' WHERE id = %s", [en]),
                         ("UPDATE @.entrega SET aviso_en = now(), aviso_por = 'x', aviso_referencia = 'x' WHERE id = %s", [en])):   # vigente: no hay aviso
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql, par)
        with self.con():
            expediente.acusar(en, "Firma de recibido")
        with self.assertRaises(DatabaseError), transaction.atomic():                     # el acuse se anota una vez
            sql_dueno(self.b, "UPDATE @.entrega SET acuse = 'otro' WHERE id = %s", [en])
        with self.con():
            self.assertEqual([ok for _, ok in expediente.verificar(Paquete.objects.get(pk=p.pk))], [True] * 5)
            with mock.patch.object(expediente, "_h", lambda x: "0" * 64):                 # RQ-38: una huella distinta se nota
                self.assertEqual([ok for _, ok in expediente.verificar(Paquete.objects.get(pk=p.pk))][0], False)

    def test_con_paquete_publicado_reabrir_lleva_dos_firmas_y_el_v2_sustituye_con_aviso(self):
        p1 = paquete_publicado(self)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001 de STM fechada el 28/12", "CFDI F-9001 por 2,320.00", "Resultado −2,000.00")
            self.assertEqual((r.requiere_socio, [x["clase"] for x in r.efectos]), (True, ["paquete_publicado"]))
        with self.con():
            self.assertEqual(cierre.autorizar_reapertura(r.id).estado, "por_cofirmar")
        with self.con("socio"):
            cierre.cofirmar_reapertura(r.id)
        with self.con():
            self.assertEqual((Paquete.objects.get(pk=p1.pk).estado, Periodo.objects.get(anio_mes=PER).estado), ("publicado", "abierto"))
            self.assertEqual([c for c, _ in expediente.requisitos(PER)], ["EXP-1"])       # reabierto: nada nuevo sale
            self.assertExp("EXP-RET", expediente.entregar, p1.id, "Otro destinatario", "correo")
        publica(self, f9001(self))
        libera(self)
        with self.con():
            self.assertEqual([c for c, _ in expediente.requisitos(PER)], ["EXP-2"])       # la emisión v1 ya no corresponde al cierre v2
            estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3", motivo="Reapertura por F-9001")
            self.assertExp("EXP-MOTIVO", expediente.preparar, PER, "Dueño", "Diciembre corregido.")
            p2 = expediente.preparar(PER, "Dueño", "Diciembre corregido: utilidad de 9,650.00.", "Reapertura por F-9001 de STM")
            self.assertEqual((p2.version, p2.sustituye_id, p2.contenido["kpis"]["resultado"], p2.contenido["compras_y_pagos"]["por_pagar"]),
                             (2, p1.id, "9650.00", "7080.00"))
            difs = {d["concepto"]: (d["antes"], d["ahora"], d["diferencia"]) for d in p2.diferencias}
            self.assertEqual(difs["Resultado"], ("11650.00", "9650.00", "-2000.00"))
            self.assertEqual(difs["Compras y pagos · por pagar"], ("4760.00", "7080.00", "2320.00"))
            p2 = expediente.aprobar(p2.id, p2.hash)
            self.assertEqual(Paquete.objects.get(pk=p1.pk).estado, "publicado")           # hasta que el v2 se entregue, el v1 sigue en manos del dueño
            self.assertEqual(expediente.avisos_pendientes(PER), [])
            expediente.entregar(p2.id, "Banco acreedor", "impreso")
            p1.refresh_from_db()
            self.assertEqual((p1.estado, Paquete.objects.get(pk=p2.pk).estado, p1.contenido["kpis"]["resultado"]), ("sustituido", "publicado", "11650.00"))
            pendientes = expediente.avisos_pendientes(PER)
            self.assertEqual([x.destinatario for x in pendientes], ["Ing. Dueño de MIC"])  # recibió el v1 y nadie le ha dicho que cambió
            self.assertExp("EXP-10", expediente.avisar, pendientes[0].id, "")
            self.assertExp("EXP-7", expediente.entregar, p1.id, "Otro", "correo")         # el sustituido ya no se entrega
            en = expediente.avisar(pendientes[0].id, "Llamada del 20/01/2027 a las 10:15")
            self.assertEqual((en.aviso_por, expediente.avisos_pendientes(PER)), ("contador", []))
            self.assertEqual(Bitacora.objects.get(evento="PAQUETE_SUSTITUIDO").detalle["recibieron"], ["Ing. Dueño de MIC"])
            self.assertEqual([(x.version, x.estado) for x in expediente.paquetes(PER)], [(2, "publicado"), (1, "sustituido")])
            self.assertEqual([ok for _, ok in expediente.verificar(p1)], [True] * 5)      # el v1 sigue siendo comprobable

    def test_entregar_la_version_nueva_al_mismo_destinatario_es_su_aviso(self):
        p1 = paquete_publicado(self)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
        with self.con():
            cierre.autorizar_reapertura(r.id)
        with self.con("socio"):
            cierre.cofirmar_reapertura(r.id)
        publica(self, f9001(self))
        libera(self)
        with self.con():
            estados.emitir(PER, estados.calcular(PER, "B3").hash, "B3", motivo="Reapertura por F-9001")
            p2 = expediente.preparar(PER, "Dueño", "Diciembre corregido.", "Reapertura por F-9001")
            expediente.aprobar(p2.id, p2.hash)
            expediente.entregar(p2.id, "Ing. Dueño de MIC", "correo")
            vieja = Entrega.objects.get(paquete=p1)
            self.assertEqual((vieja.aviso_por, vieja.aviso_referencia, expediente.avisos_pendientes(PER)), ("contador", "Recibió la versión v2 (correo)", []))

    def test_reabrir_retira_el_paquete_que_no_llego_a_entregarse(self):
        cerrado_y_emitido(self)
        with self.con():
            p = expediente.preparar(PER, "Dueño", "Nota de diciembre.")
            p = expediente.aprobar(p.id, p.hash)
        with self.con("auxiliar"):
            r = cierre.solicitar_reapertura(PER, "Llegó F-9001", "CFDI F-9001", "Resultado −2,000.00")
            self.assertFalse(r.requiere_socio)                                            # aprobado no es publicado: nada salió
        with self.con():
            cierre.autorizar_reapertura(r.id)
            self.assertEqual((Paquete.objects.get(pk=p.pk).estado, expediente.vigente(PER)), ("sustituido", None))
            self.assertExp("EXP-7", expediente.entregar, p.id, "Ing. Dueño de MIC", "correo")

    def test_pantallas_del_expediente(self):
        c, x = cliente(self.contador), cliente(self.aux_b)
        u = f"/e/{MIC}/{PER}/expediente/"
        r = c.get(u)
        for texto in ('id="requisitos"', "EXP-1", "Sin preparar"):
            self.assertContains(r, texto)
        self.assertNotContains(r, 'id="preparar"')
        cerrado_y_emitido(self)
        self.assertContains(c.get(u), 'id="preparar"')
        self.assertNotContains(x.get(u), 'id="preparar"')
        self.assertContains(x.post(f"{u}accion/", dict(accion="preparar", audiencia="Dueño", nota_ejecutiva="Nota"), follow=True), "EXP-PERMISO ·")
        r = c.post(f"{u}accion/", dict(accion="preparar", audiencia="Dueño", nota_ejecutiva="Diciembre cierra con utilidad."), follow=True)
        for texto in ("Borrador del paquete v1 listo", 'id="estado_paquete">Borrador · v1', '<b id="k_resultado">11,650.00</b>', '<b id="k_ventas">29,500.00</b>',
                      '<b id="k_efectivo">72,354.00</b>', '<b id="k_por_cobrar">17,200.00</b>', 'id="t_manifiesto"', "Emisión congelada", 'id="aprobar"',
                      'id="sin_entregas"', "no se ha entregado a nadie"):
            self.assertContains(r, texto)
        with self.con():
            p = Paquete.objects.get()
        r = c.post(f"{u}accion/", dict(accion="aprobar", paquete=p.id, huella_vista=p.hash), follow=True)
        self.assertContains(r, "Paquete v1 aprobado: su contenido quedó congelado. Aún no se ha entregado a nadie.")
        self.assertContains(r, 'id="entregar"')
        r = x.post(f"{u}accion/", dict(accion="entregar", paquete=p.id, destinatario="Ing. Dueño de MIC", medio="correo", referencia="Paquete dic"), follow=True)
        for texto in ("Entrega registrada a Ing. Dueño de MIC: publicado, todavía sin acuse de recibo.", 'id="estado_paquete">Publicado · v1', "Sin acuse"):
            self.assertContains(r, texto)
        with self.con():
            en = Entrega.objects.get()
        r = x.post(f"{u}accion/", dict(accion="acusar", entrega=en.id, acuse="Respondió el correo"), follow=True)
        self.assertContains(r, "Acuse de Ing. Dueño de MIC registrado: recibido.")
        self.assertContains(r, '<span class="st ok">Recibido</span>')
        # El paquete tal como viaja: cifras, estados, nota y pendientes; nada de la auditoría interna.
        r = c.get(f"{u}paquete/{p.id}/")
        for texto in ("Paquete del dueño", "Diciembre cierra con utilidad.", 'id="resultados"', 'id="situacion"', 'id="t_concentracion"', "Talleres Escobedo",
                      "Identificar depósitos por 1500.00", p.hash, "no incluye la auditoría interna"):
            self.assertContains(r, texto)
        for texto in ("Lista de cierre", "Hallazgo", "CIERRE_LIBERADO"):
            self.assertNotContains(r, texto)
        self.assertEqual(c.get(f"/e/{MIC}/{ENE}/expediente/paquete/{p.id}/").status_code, 404)     # el paquete se ve en su periodo
        self.assertIn(cliente(self.aux_a).get(f"{u}paquete/{p.id}/").status_code, (403, 404))      # y sólo en su empresa
        with self.con(empresa=self.a):
            self.assertEqual((Paquete.objects.count(), Entrega.objects.count()), (0, 0))


@ajustes
@HOY
class InformeD1(Base):
    def assertInf(self, codigo, fn, *a, **k):
        return self.assertError(codigo, fn, *a, clase=ErrorInforme, **k)

    def test_informe_determinista_misma_huella_y_no_duplica(self):
        with self.con("auxiliar"):
            self.assertInf("HAL-PERMISO", informe.generar)
        with self.con():
            contenido, huella = informe.calcular()
            self.assertEqual((Hallazgo.objects.count(), InformeDiario.objects.count()), (0, 0))   # calcular no escribe
            inf, nuevo = informe.generar()
            self.assertEqual((nuevo, inf.version, inf.fecha, inf.generado_por, inf.hash), (True, 1, date(2027, 1, 8), "contador", huella))
            self.assertEqual([(h["clave"], h["severidad"], h["expuesto"]) for h in inf.contenido["hallazgos"]],
                             [("COB|emitido|2025-01-01", "alta", None), ("COB|recibido|2025-01-01", "alta", None),
                              ("REP|A-102", "media", "5800.00"), ("REP|A-103", "media", "3480.00")])
            self.assertEqual(inf.contenido["resumen"], dict(abiertos=4, altos=2, expuesto="9280.00", sin_cifra=2))
            self.assertEqual((inf.contenido["universo"]["polizas"], inf.contenido["universo"]["renglones_bancarios"], inf.contenido["corte"]), (31, 19, "06:00"))   # 30 de diciembre y la apertura
            self.assertEqual([(c["clave"], c["ok"]) for c in inf.contenido["cuadres"]], [("saldos", True), ("cartera", True), ("layout", True)])   # RQ-19 · RQ-29
            self.assertEqual(inf.contenido["actividad"]["dia"], inf.contenido["esperada"])
            self.assertEqual(set(inf.contenido["actividad"]), {"dia", "validadas", "devueltas", "corregidas", "contrapartidas", "bancos_identificados", "bancos_total"})
            self.assertEqual(Hallazgo.objects.count(), 4)
            otra, nuevo = informe.generar()                                               # mismas entradas → mismo informe, 0 efectos
            self.assertEqual((nuevo, otra.id, otra.hash, InformeDiario.objects.count(), Hallazgo.objects.count()), (False, inf.id, inf.hash, 1, 4))
            self.assertEqual(Bitacora.objects.filter(evento="INFORME_D1").count(), 1)
            self.assertTrue(informe.integro(inf))
            # Cambia una entrada (el contador confirma un hallazgo): nace la v2 y la v1 se conserva.
            h = Hallazgo.objects.get(clave="REP|A-102")
            informe.confirmar(h.id, "aux_b")
            v2, nuevo = informe.generar()
            self.assertEqual((nuevo, v2.version, InformeDiario.objects.count(), Hallazgo.objects.count()), (True, 2, 2, 4))
            self.assertNotEqual(v2.hash, inf.hash)
            self.assertEqual(next(x["estado"] for x in v2.contenido["hallazgos"] if x["clave"] == "REP|A-102"), "confirmado")
        for sql in ("UPDATE @.informe_diario SET hash = repeat('0', 64)", "DELETE FROM @.informe_diario"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql)

    def test_recorrido_abierto_confirmado_resuelto_verificado(self):
        with self.con():
            informe.generar()
            h = Hallazgo.objects.get(clave="REP|A-103")
            self.assertInf("HAL-2", informe.resolver, h.id, "Ya llegó el REP")            # primero se confirma
        with self.con("auxiliar"):
            self.assertInf("HAL-PERMISO", informe.confirmar, h.id)
        with self.con():
            self.assertInf("HAL-1", informe.confirmar, 999999)
            self.assertEqual(informe.confirmar(h.id, "aux_b").estado, "confirmado")
        with self.con("auxiliar"):
            self.assertInf("HAL-3", informe.resolver, h.id, " ")
            self.assertEqual(informe.resolver(h.id, "Se pidió el REP al cliente por correo").estado, "resuelto")
            self.assertInf("HAL-PERMISO", informe.verificar, h.id)
        with self.con():
            e = self.assertInf("HAL-4", informe.verificar, h.id)                          # la regla lo sigue viendo: no se verifica
            self.assertIn("sigue observándose", e.mensaje)
            self.assertEqual(informe.devolver(h.id, "El REP no ha llegado").estado, "confirmado")
        with self.con("auxiliar"):
            informe.resolver(h.id, "El REP llegó y se registró")
        with self.con(), mock.patch.object(informe, "detectar", return_value=[]):         # la regla ya no lo observa
            self.assertEqual(informe.verificar(h.id).estado, "verificado")
        with self.con():
            self.assertEqual([(p.accion, p.de, p.a, p.por, p.rol) for p in HallazgoResolucion.objects.filter(hallazgo=h).order_by("id")],
                             [("confirmar", "abierto", "confirmado", "contador", "contador"), ("resolver", "confirmado", "resuelto", "aux_b", "auxiliar"),
                              ("devolver", "resuelto", "confirmado", "contador", "contador"), ("resolver", "confirmado", "resuelto", "aux_b", "auxiliar"),
                              ("verificar", "resuelto", "verificado", "contador", "contador")])
            self.assertInf("HAL-2", informe.descartar, h.id, "Ya está cerrado")
            otro = Hallazgo.objects.get(clave="COB|recibido|2025-01-01")
            self.assertInf("HAL-3", informe.descartar, otro.id, "")
            self.assertEqual(informe.descartar(otro.id, "La empresa no recibía CFDI antes de noviembre de 2026").estado, "descartado")
            self.assertEqual(len(informe.hallazgos("vivos")), 2)
            self.assertEqual(Hallazgo.objects.count(), 4)                                 # descartar no borra
            informe.generar()
            # El descartado no vuelve a nacer. El verificado sí (auditoría F06A–F12 · I1): arriba se verificó con la regla en
            # silencio, pero el REP sigue faltando, así que la regla lo observa otra vez y reincide como «…|R2».
            self.assertEqual((Hallazgo.objects.count(), Hallazgo.objects.filter(clave=f"{h.clave}|R2", estado="abierto").count(),
                              Hallazgo.objects.filter(clave__startswith="COB|recibido|2025-01-01").count(), Hallazgo.objects.get(pk=h.id).estado),
                             (5, 1, 1, "verificado"))
        # La base exige la anotación: nadie cambia el estado de un hallazgo sin decir quién y por qué.
        for sql in ("UPDATE @.hallazgo SET estado = 'verificado' WHERE clave = 'REP|A-102'", "UPDATE @.hallazgo SET estado = 'abierto' WHERE clave = 'REP|A-103'",
                    "DELETE FROM @.hallazgo WHERE clave = 'REP|A-102'", "UPDATE @.hallazgo_resolucion SET motivo = 'otro'", "DELETE FROM @.hallazgo_resolucion"):
            with self.assertRaises(DatabaseError, msg=sql), transaction.atomic():
                sql_dueno(self.b, sql)

    def test_un_hueco_intermedio_sigue_siendo_el_pendiente(self):
        """«Fecha continua completa»: con días posteriores ya cargados, el hueco de en medio sigue visible."""
        with self.con("auxiliar"):
            for nombre, xmls, desde, hasta in (("m2025.csv", [], date(2025, 1, 1), date(2025, 12, 31)),
                                               ("m2026.csv", [CFDI["AN-01"][1]], date(2026, 1, 1), date(2026, 12, 10)),
                                               ("mfin.csv", [CFDI["A-105"][1], CFDI["EG-01"][1]], date(2026, 12, 15), date(2027, 1, 7))):
                r = metadatos.cargar_metadatos(nombre, metadatos_sat(xmls=xmls), sentido="emitido", desde=desde, hasta=hasta)
                self.assertEqual(r.estado, "nuevo", r.mensaje)
            fila = next(c for c in informe.cobertura_por_fuente() if c["clave"] == "cfdi|emitido")
            self.assertEqual((fila["esperada"], fila["continua"], fila["al_dia"], fila["pendiente"]),
                             (date(2027, 1, 7), date(2026, 12, 10), False, "Sin metadatos del SAT desde el 11/12/2026"))
            claves = [h["clave"] for h in informe.detectar()]
            self.assertIn("COB|emitido|2026-12-11", claves)
            self.assertNotIn("COB|emitido|2025-01-01", claves)
            recibidos = next(c for c in informe.cobertura_por_fuente() if c["clave"] == "cfdi|recibido")
            self.assertEqual((recibidos["continua"], recibidos["al_dia"]), (None, False))  # «sin datos» se dice; no es cero

    def test_vista_madre(self):
        with override_settings(FECHA_OPERATIVA="2026-12-31"), self.con():
            m = informe.madre("mes")
            self.assertEqual((m["desde"], m["hasta"], m["validadas"], m["devueltas"], m["bancos_identificados"], m["bancos_total"], m["por_validar"]),
                             (date(2026, 12, 1), date(2026, 12, 30), 28, 0, 18, 18, 0))
            d = informe.madre("dia")
            self.assertEqual((d["desde"], d["hasta"], d["validadas"], d["bancos_total"]), (date(2026, 12, 30), date(2026, 12, 30), 1, 0))
            self.assertEqual(informe.madre("otro")["rango"], "dia")
        with self.con():
            m = informe.madre()
            self.assertEqual((m["desde"], m["abiertos"], m["informe"]), (date(2027, 1, 7), 0, None))    # sin informe todavía: no hay hallazgos dados de alta
            self.assertEqual([c["clave"] for c in m["cobertura"]], ["cfdi|emitido", "cfdi|recibido", "banco|102-01-001", "banco|102-01-002", "banco|205-06-001"])
            informe.generar()
            m = informe.madre()
            self.assertEqual((m["abiertos"], m["altos"], m["informe"].version), (4, 2, 1))

    def test_pantallas_madre_y_hallazgos(self):
        c, x = cliente(self.contador), cliente(self.aux_b)
        um, uh = f"/e/{MIC}/{PER}/madre/", f"/e/{MIC}/{PER}/hallazgos/"
        r = c.get(um)
        for texto in ("Vista madre", 'id="t_cobertura"', "Sin datos", "sin generar", "Generar informe D+1", 'id="sin_hallazgos"', "«sin hallazgos» no es «sin revisar»",
                      'id="accesos"'):
            self.assertContains(r, texto)
        self.assertNotContains(x.get(um), "Generar informe D+1")
        self.assertContains(x.post(f"{um}accion/", follow=True), "HAL-PERMISO ·")
        r = c.post(f"{um}accion/", follow=True)
        for texto in ("Informe D+1 del 08/01/2027 generado (v1): 4 hallazgo(s) sin cerrar, 2 alto(s).", '<b id="t_hallazgos">4 · 2</b>', "generado v1 por contador",
                      "expuesto 9,280.00 más 2 sin cifra"):
            self.assertContains(r, texto)
        self.assertContains(c.post(f"{um}accion/", dict(volver="hallazgos"), follow=True), "ya estaba generado con estas mismas entradas (v1)")
        with override_settings(FECHA_OPERATIVA="2026-12-31"):
            r = c.get(f"{um}?rango=mes")
            self.assertContains(r, '<b id="t_validadas">28</b>')
            self.assertContains(r, '<b id="t_bancos">18/18</b>')
        r = c.get(uh)
        for texto in ('id="informe_d1"', '<b id="n_abiertos">4</b> abiertos', '<b id="n_vivos">4</b>', "✓ íntegro", "REP|A-102".split("|")[0], "Confirmar",
                      "Descartar", "detectado por la regla"):
            self.assertContains(r, texto)
        self.assertNotContains(x.get(uh), "Confirmar</button>")
        with self.con():
            h = Hallazgo.objects.get(clave="REP|A-102")
        self.assertContains(x.post(f"{uh}{h.id}/accion/", dict(accion="confirmar"), follow=True), "HAL-PERMISO ·")
        self.assertContains(c.post(f"{uh}{h.id}/accion/", dict(accion="confirmar", asignado_a="aux_b"), follow=True), "Hallazgo confirmado.")
        r = x.post(f"{uh}{h.id}/accion/", dict(accion="resolver", motivo="Se pidió el REP al cliente"), follow=True)
        self.assertContains(r, "Marcado resuelto: falta que el contador lo verifique.")
        self.assertContains(r, f'id="pasos_{h.id}"')
        self.assertContains(r, "asignado a aux_b")
        self.assertContains(c.post(f"{uh}{h.id}/accion/", dict(accion="verificar"), follow=True), "HAL-4 ·")
        self.assertContains(c.post(f"{uh}{h.id}/accion/", dict(accion="devolver", motivo="El REP no ha llegado"), follow=True), "Devuelto: vuelve a «confirmado».")
        self.assertIn(cliente(self.aux_a).get(um).status_code, (403, 404))
        self.assertIn(cliente(self.aux_a).post(f"{uh}{h.id}/accion/", dict(accion="descartar", motivo="No aplica")).status_code, (403, 404))

    def test_tarea_de_las_06_con_el_usuario_del_contador(self):
        salida = StringIO()
        call_command("informe_d1", stdout=salida)
        self.assertIn(f"{MIC}: informe del 08/01/2027 v1 generado · 4 sin cerrar · 2 alto(s)", salida.getvalue())
        self.assertIn(f"{SNO}: informe del 08/01/2027 v1 generado", salida.getvalue())
        salida = StringIO()
        call_command("informe_d1", MIC, stdout=salida)                                    # repetir la tarea no duplica nada
        self.assertIn(f"{MIC}: informe del 08/01/2027 v1 sin cambios", salida.getvalue())
        self.assertNotIn(SNO, salida.getvalue())
        with self.con():
            self.assertEqual((InformeDiario.objects.count(), Hallazgo.objects.count(), InformeDiario.objects.get().generado_por), (1, 4, "contador"))
        with self.con(empresa=self.a):                                                    # cada empresa tiene su informe, en su esquema
            self.assertEqual(InformeDiario.objects.count(), 1)
            self.assertEqual(Hallazgo.objects.filter(clave__startswith="REP|").count(), 0)
