"""F01.2 · Terceros (M03): expediente por RFC, roles, alias y subcuenta por tercero; el RFC genérico no se fusiona."""
from decimal import Decimal as D

from django.test import TestCase

from libro import catalogo, consultas, terceros
from libro.contabilidad import linea
from libro.models import Bitacora, Cuenta, PolizaLinea, Tercero, TerceroAlias, TerceroRol
from libro.terceros import ErrorTercero, alta_tercero

from .base import BANCO, MIC, PER, RCN, SNO, TEC, VENTAS, Nucleo, ajustes, nucleo

GENERICO = "XAXX010101000"


@ajustes
class Terceros(Nucleo, TestCase):
    @classmethod
    def setUpTestData(cls):
        nucleo(cls)                       # ya trae RCN (cliente 105-01-001) y TEC (proveedor 201-01-001)

    def error(self, codigo, **datos):
        with self.assertRaises(ErrorTercero) as cm:
            alta_tercero(**datos)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        return cm.exception

    def test_subcuenta_por_tercero_y_por_rol(self):
        with self.ctx():
            t = alta_tercero(rfc="mic180522ab3", nombre="  Mantenimiento   Industrial Cumbres ", roles=("cliente", "proveedor", "socio"))
            self.assertEqual((t.rfc, t.nombre, t.estado, t.creado_por), (MIC, "Mantenimiento Industrial Cumbres", "activo", "aux_a"))
            self.assertEqual(sorted(t.roles.values_list("rol", "subcuenta_id")),
                             [("cliente", "105-01-002"), ("proveedor", "201-01-002"), ("socio", "205-02-001")])
            sub = Cuenta.objects.get(codigo="105-01-002")
            self.assertEqual((sub.nombre, sub.padre_id, sub.afectable, sub.tipo, sub.naturaleza, sub.agrupador_sat, sub.pendiente_mapeo),
                             ("Clientes · Mantenimiento Industrial Cumbres", "105-01-000", True, "activo", "deudora", "105.01", False))
            self.assertEqual(Cuenta.objects.get(codigo="201-01-002").naturaleza, "acreedora")
            self.assertEqual(catalogo.rubro_efectivo("205-02-001"), ("PRESTAMOS", "N_PRESTAMOS"))
            self.assertEqual(terceros.agregar_rol(t, "cliente").subcuenta_id, "105-01-002")     # pedirlo otra vez no crea otra
            self.assertEqual(terceros.tercero_de_subcuenta("201-01-002"), t)
            # La subcuenta recibe pólizas y la línea queda ligada al tercero.
            r = self.val(self.pol([linea("105-01-002", debe="116.00", documento="V-1"), linea(VENTAS, haber="116.00")],
                                  altas=[dict(tipo="CXC", folio="V-1", tercero_id=t.id, cuenta="105-01-002", total="116.00")]))
            self.assertEqual(PolizaLinea.objects.get(poliza_id=r.poliza_id, cuenta_id="105-01-002").tercero_id, t.id)
            self.assertEqual((consultas.saldo("105-01-002"), consultas.saldo("105")), (D("116.00"), D("116.00")))

    def test_un_expediente_por_rfc(self):
        with self.ctx():
            e = self.error("TER-DUPLICADO", rfc=RCN, nombre="Refacciones del Centro SA de CV", roles=("proveedor",))
            self.assertEqual(e.tercero.id, self.cli_id)
            self.assertEqual(Tercero.objects.filter(rfc=RCN).count(), 1)
            # El mismo RFC como proveedor: se agrega el rol al expediente que ya existe.
            self.assertEqual(terceros.agregar_rol(e.tercero, "proveedor").subcuenta_id, "201-01-002")
            self.error("TER-RFC", rfc="NO-ES-RFC", nombre="X")
            self.error("TER-RFC", rfc="", nombre="X")
            self.error("TER-NOMBRE", rfc="AAA010101AAA", nombre="  ")
            with self.assertRaises(ErrorTercero) as cm:
                terceros.agregar_rol(e.tercero, "empleado")
            self.assertEqual(cm.exception.codigo, "TER-ROL")

    def test_rfc_generico_no_se_fusiona(self):
        with self.ctx():
            a = alta_tercero(rfc=GENERICO, nombre="Público en general", roles=("cliente",))
            b = alta_tercero(rfc=GENERICO, nombre="Público en general", roles=("cliente",))           # mismo RFC y mismo nombre
            c = alta_tercero(rfc="XEXX010101000", nombre="Acme Tools LLC", roles=("proveedor",), residencia="usa", id_fiscal="98-7654321")
            self.assertEqual(len({a.id, b.id, c.id}), 3)
            self.assertEqual([t.roles.get().subcuenta_id for t in (a, b)], ["105-01-002", "105-01-003"])
            self.assertEqual(list(Cuenta.objects.filter(codigo__in=["105-01-002", "105-01-003"]).values_list("nombre", flat=True)),
                             ["Clientes · Público en general", f"Clientes · Público en general (#{b.id})"])
            self.assertEqual((c.residencia, c.id_fiscal), ("USA", "98-7654321"))
            self.assertEqual(Tercero.objects.filter(rfc=GENERICO).count(), 2)

    def test_alias_y_busqueda(self):
        with self.ctx():
            rcn = Tercero.objects.get(pk=self.cli_id)
            tec = Tercero.objects.get(pk=self.prov_id)
            terceros.agregar_alias(rcn, "Refaccionaria El Centro")
            terceros.agregar_alias(rcn, "CTE-0042", tipo="referencia_externa")
            self.assertEqual(terceros.agregar_alias(rcn, "refaccionaria el centro").alias, "Refaccionaria El Centro")     # ya era suyo
            with self.assertRaises(ErrorTercero) as cm:
                terceros.agregar_alias(tec, "CTE-0042")                             # un alias pertenece a un solo expediente
            self.assertEqual((cm.exception.codigo, cm.exception.tercero), ("TER-ALIAS", rcn))
            busca = lambda q, rol=None: [t.rfc for t in terceros.buscar_terceros(q, rol)]
            self.assertEqual(busca("cte-0042"), [RCN])
            self.assertEqual(busca("el centro"), [RCN])
            self.assertEqual(busca("RCN19"), [RCN])
            self.assertEqual(busca("tecnolog"), [TEC])
            self.assertEqual(busca("", "cliente"), [RCN])
            self.assertEqual(busca("", "proveedor"), [TEC])
            self.assertEqual(busca("no existe"), [])
            alta = alta_tercero(rfc="AAA010101AAA", nombre="Con alias", alias=("El de la esquina",))
            self.assertEqual(busca("esquina"), ["AAA010101AAA"])
            self.assertEqual(alta.alias.count(), 1)

    def test_cambio_de_razon_social_conserva_la_anterior(self):
        with self.ctx():
            rcn = Tercero.objects.get(pk=self.cli_id)
            with self.assertRaises(ErrorTercero) as cm:
                terceros.renombrar_tercero(rcn, "Otro nombre")                      # la corrección es del contador
            self.assertEqual(cm.exception.codigo, "TER-PERMISO")
            with self.assertRaises(ErrorTercero):
                terceros.cambiar_estado_tercero(rcn, "inactivo")
        with self.ctx(rol="contador"):
            terceros.renombrar_tercero(rcn, "Refacciones del Centro, S.A. de C.V.")
            self.assertEqual(list(rcn.alias.values_list("alias", "tipo")), [("Refacciones del Centro", "razon_social_anterior")])
            self.assertEqual([t.id for t in terceros.buscar_terceros("Refacciones del Centro")], [rcn.id])
            self.assertEqual(Tercero.objects.filter(rfc=RCN).count(), 1)
            self.assertEqual(terceros.cambiar_estado_tercero(rcn, "inactivo").estado, "inactivo")
            self.assertEqual(Bitacora.objects.filter(evento__in=["TERCERO_RENOMBRADO", "TERCERO_ESTADO"]).count(), 2)

    def test_permisos_y_propuesto(self):
        with self.ctx(rol="fiscalista"):
            self.error("TER-PERMISO", rfc="AAA010101AAA", nombre="X")
        with self.ctx():
            t = alta_tercero(rfc="AAA010101AAA", nombre="Detectado en un CFDI", roles=(), estado="propuesto")
            self.assertEqual((t.estado, t.roles.count()), ("propuesto", 0))
            self.assertEqual(terceros.cambiar_estado_tercero(t, "activo").estado, "activo")           # lo confirma el auxiliar
            self.error("TER-ESTADO", rfc="BBB010101BBB", nombre="X", estado="inactivo")

    def test_cada_empresa_tiene_sus_terceros(self):
        with self.ctx(self.a):
            alta_tercero(rfc="AAA010101AAA", nombre="Sólo de Servicios Norte", roles=("cliente",))
            self.assertEqual(Tercero.objects.count(), 3)
        with self.ctx(self.b):
            self.assertEqual(Tercero.objects.count(), 2)
            self.assertEqual(terceros.buscar_terceros("Servicios Norte"), [])
            t = alta_tercero(rfc="AAA010101AAA", nombre="El mismo RFC en otra empresa", roles=("cliente",))     # no choca
            self.assertEqual(t.roles.get().subcuenta_id, "105-01-002")
            self.assertEqual(TerceroRol.objects.count(), 3)
