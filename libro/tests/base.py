"""Escenario común de pruebas F01: las dos empresas de F00 con catálogo, mapa aprobado y terceros sintéticos."""
from datetime import date
from decimal import Decimal as D

from django.db import connection, transaction

from despacho.contexto import contexto_empresa
from despacho.esquemas import ident
from despacho.tests.base import MIC, PER, SNO, ajustes, cliente, escenario, usuario  # noqa: F401  (se reexportan)
from libro import catalogo, terceros
from libro.contabilidad import Rechazo, clave_idempotente, contabilizar, huella_propuesta, linea, propuesta
from libro.models import Aplicacion, DocumentoCartera, EventoEconomico, Poliza, PolizaLinea

RCN, TEC = "RCN1905153K7", "TEC2103087Q2"
BANCO, BANCO_USD, CAPITAL, RENTA, VENTAS, IVA_NC, IVA_C = ("102-01-001", "102-02-001", "301-01-000", "601-02-000", "401-01-000",
                                                           "209-01-000", "208-01-000")


def nucleo(obj, confirmar=True):
    """Dos empresas activas con plantilla, mapa v1 aprobado y un cliente (RCN) y un proveedor (TEC) en cada una."""
    escenario(obj, confirmar=confirmar)
    for empresa in (obj.a, obj.b):
        with contexto_empresa(empresa, obj.contador, "contador", PER):
            catalogo.aplicar_plantilla("base")
            catalogo.aprobar_mapa()
            cli = terceros.alta_tercero(rfc=RCN, nombre="Refacciones del Centro", roles=("cliente",))
            prov = terceros.alta_tercero(rfc=TEC, nombre="Tecnología Empresarial", roles=("proveedor",))
    obj.cli_id, obj.prov_id = cli.id, prov.id          # mismos identificadores en ambas (secuencias propias por esquema)
    obj.CXC, obj.CXP = "105-01-001", "201-01-001"


class Nucleo:
    """Mezcla para TestCase/TransactionTestCase con atajos de contexto, propuesta y validación."""

    def ctx(self, empresa=None, usuario_=None, rol="auxiliar", periodo=PER):
        empresa = empresa or self.a
        if usuario_ is None:
            usuario_ = {"auxiliar": self.aux_a if empresa == self.a else self.aux_b, "contador": self.contador,
                        "fiscalista": self.fiscal, "socio": self.socio}[rol]
        return contexto_empresa(empresa, usuario_, rol, periodo)

    def pol(self, lineas, tipo="diario", fecha=date(2026, 12, 5), concepto="Póliza de prueba", evento=None, evidencia="Soporte de prueba", **extra):
        self._n = getattr(self, "_n", 0) + 1
        return propuesta(tipo, fecha, concepto, evento or ("MANUAL", f"prueba-{self._n}", 1), lineas, evidencia=evidencia, **extra)

    def val(self, p, clave=None, huella=None, rfc=None, periodo=None, empresa=None):
        """Llama a contabilizar() dentro del contexto ya abierto."""
        empresa = empresa or self.a
        self._k = getattr(self, "_k", 0) + 1
        return contabilizar(p, clave_idem=clave_idempotente(empresa.rfc, "PRUEBA", self._k) if clave is None else clave,
                            huella_vista=huella_propuesta(p) if huella is None else huella, rfc_ruta=rfc or empresa.rfc, periodo=periodo)

    def simple(self, importe="1000.00", cargo=RENTA, abono=BANCO, **kw):
        return self.pol([linea(cargo, debe=importe), linea(abono, haber=importe)], **kw)

    def conteos(self):
        return (Poliza.objects.count(), PolizaLinea.objects.count(), EventoEconomico.objects.count(), Aplicacion.objects.count(),
                DocumentoCartera.objects.count())

    def assertRechazo(self, codigo, mensaje, p, **kw):
        """El rechazo trae el código y el mensaje exactos, y no deja nada escrito."""
        antes = self.conteos()
        with self.assertRaises(Rechazo) as cm:
            self.val(p, **kw)
        self.assertEqual(cm.exception.codigo, codigo, cm.exception.mensaje)
        if mensaje is not None:
            self.assertEqual(cm.exception.mensaje, mensaje)
        self.assertTrue(cm.exception.accion, "Todo rechazo dice qué hacer")
        self.assertEqual(self.conteos(), antes, "Un rechazo no escribe nada")
        return cm.exception

    def provision(self, folio, total, base, iva, tipo="CXC"):
        """Provisión que crea un documento de cartera con saldo (la versión completa es F03A)."""
        if tipo == "CXC":
            lineas = [linea(self.CXC, debe=total, documento=folio), linea(VENTAS, haber=base), linea(IVA_NC, haber=iva)]
            alta = dict(tipo="CXC", folio=folio, tercero_id=self.cli_id, cuenta=self.CXC, total=total)
        else:
            lineas = [linea(RENTA, debe=base), linea("119-01-000", debe=iva), linea(self.CXP, haber=total, documento=folio)]
            alta = dict(tipo="CXP", folio=folio, tercero_id=self.prov_id, cuenta=self.CXP, total=total)
        p = self.pol(lineas, evento=("PROVISION", f"uuid-{folio}", 1, folio), concepto=f"Provisión {folio}", altas=[alta])
        r = self.val(p)
        return r, DocumentoCartera.objects.get(folio=folio)

    def cobro(self, doc, importe, mov=None, tercero_id=None):
        apl = dict(documento_id=doc.id, importe=importe, tercero_id=tercero_id or doc.tercero_id)
        if mov:
            apl["mov_id"] = mov
        return self.pol([linea(BANCO, debe=importe), linea(doc.cuenta_id, haber=importe, documento=doc.folio)], tipo="ingreso",
                        evento=("COBRO", mov or f"cobro-{doc.folio}-{importe}", 1, mov or doc.folio), concepto=f"Cobro {doc.folio}",
                        aplicaciones=[apl])


def sql_dueno(empresa, sql, params=None):
    """SQL como dueño de la base (fuera de todo contexto) para probar las barreras de la propia base.

    «@.» se sustituye por el esquema de la empresa: INSERT INTO @.poliza …
    """
    with connection.cursor() as c:
        c.execute(sql.replace("@.", ident(empresa.esquema) + "."), params)
        return c.fetchall() if c.description else None
