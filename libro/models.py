"""Tablas que viven en el esquema de cada empresa. Las crea el SQL versionado (despacho/sql/empresa), no Django.

Sólo se pueden consultar dentro de `contexto_empresa()`: el search_path apunta al esquema del RFC de la ruta.
"""
from django.db import models


class Moneda(models.Model):
    codigo = models.CharField(max_length=3, primary_key=True)
    nombre = models.TextField()

    class Meta:
        managed = False
        db_table = "moneda"


class Sucursal(models.Model):
    codigo = models.TextField(primary_key=True)
    nombre = models.TextField()
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)

    class Meta:
        managed = False
        db_table = "sucursal"
        ordering = ["codigo"]


class Periodo(models.Model):
    anio_mes = models.CharField(max_length=7, unique=True)
    estado = models.TextField(default="abierto")
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "periodo"
        ordering = ["anio_mes"]


class PerfilVigencia(models.Model):
    regimen = models.TextField()
    actividad = models.TextField(default="")
    moneda_registro = models.CharField(max_length=3, default="MXN")
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)
    estado_fiscal = models.TextField(default="preliminar")
    motivo = models.TextField(default="")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)
    confirmado_por = models.TextField(null=True)
    confirmado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "perfil_vigencia"
        ordering = ["vigente_desde"]


class FuenteArchivo(models.Model):
    huella = models.CharField(max_length=64, unique=True)
    nombre = models.TextField()
    tipo = models.TextField()
    tamano = models.BigIntegerField()
    ruta = models.TextField()
    origen = models.TextField(default="carga")
    version = models.IntegerField(default=1)
    moneda = models.CharField(max_length=3, null=True)
    sucursal = models.TextField(null=True)
    recibido_por = models.TextField()
    recibido_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "fuente_archivo"
        ordering = ["-recibido_en", "-id"]


class Bitacora(models.Model):
    """Sólo lectura desde el ORM. Se escribe con despacho.bitacora.registrar()."""
    momento = models.DateTimeField()
    usuario = models.TextField()
    rol = models.TextField()
    evento = models.TextField()
    detalle = models.JSONField()
    hash_prev = models.CharField(max_length=64)
    hash = models.CharField(max_length=64)

    class Meta:
        managed = False
        db_table = "bitacora"
        ordering = ["-id"]


# ════════════════════════════════════════════════════════════════════ F01 · Catálogo (M02)
class Rubro(models.Model):
    clave = models.TextField(primary_key=True)
    presentacion = models.TextField()          # B3 (vigente) | B3_2028 (DEC-36)
    estado_financiero = models.TextField()     # situacion | resultados
    nombre = models.TextField()
    orden = models.IntegerField()

    class Meta:
        managed = False
        db_table = "rubro"
        ordering = ["presentacion", "orden"]

    def __str__(self):
        return self.nombre


class Cuenta(models.Model):
    codigo = models.CharField(max_length=10, primary_key=True)
    nombre = models.TextField()
    nivel = models.SmallIntegerField()
    padre = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, db_column="padre", related_name="hijas")
    tipo = models.TextField()
    naturaleza = models.TextField()
    afectable = models.BooleanField()
    agrupador_sat = models.TextField()
    clase_flujo = models.TextField()
    moneda = models.CharField(max_length=3, default="MXN")
    estado = models.TextField(default="activa")
    pendiente_mapeo = models.BooleanField(default=False)
    creada_por = models.TextField()
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "cuenta"
        ordering = ["codigo"]

    @property
    def codigo_corto(self):
        """Como se lee en la balanza: 102 · 102-01 · 102-01-001. Una cuenta afectable siempre muestra su código completo."""
        if self.afectable or self.nivel == 3:
            return self.codigo
        return self.codigo[:3] if self.nivel == 1 else self.codigo[:6]

    @property
    def es_resultados(self):
        return self.tipo == "resultados"

    def __str__(self):
        return f"{self.codigo_corto} {self.nombre}"


class EquivalenciaExterna(models.Model):
    pk = models.CompositePrimaryKey("sistema", "codigo_externo")
    sistema = models.TextField()
    codigo_externo = models.TextField()
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta")

    class Meta:
        managed = False
        db_table = "equivalencia_externa"


class MapaVersion(models.Model):
    version = models.IntegerField(primary_key=True)
    estado = models.TextField(default="borrador")
    vigente_desde = models.DateField()
    motivo = models.TextField(default="")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)
    aprobado_por = models.TextField(null=True)
    aprobado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "mapa_version"
        ordering = ["version"]


class MapaRubro(models.Model):
    pk = models.CompositePrimaryKey("cuenta_id", "version_id")
    version = models.ForeignKey(MapaVersion, on_delete=models.DO_NOTHING, db_column="version")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta")
    rubro_b3 = models.ForeignKey(Rubro, on_delete=models.DO_NOTHING, db_column="rubro_b3", related_name="+")
    rubro_b3_2028 = models.ForeignKey(Rubro, on_delete=models.DO_NOTHING, db_column="rubro_b3_2028", related_name="+")

    class Meta:
        managed = False
        db_table = "mapa_rubro"


# ════════════════════════════════════════════════════════════════════ F01 · Terceros (M03)
class Tercero(models.Model):
    rfc = models.CharField(max_length=13)
    nombre = models.TextField()
    residencia = models.CharField(max_length=3, default="MEX")
    id_fiscal = models.TextField(null=True)
    estado = models.TextField(default="activo")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "tercero"
        ordering = ["nombre", "id"]

    def __str__(self):
        return f"{self.nombre} · {self.rfc}"


class TerceroRol(models.Model):
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, related_name="roles")
    rol = models.TextField()
    moneda = models.CharField(max_length=3, default="MXN")
    subcuenta = models.OneToOneField(Cuenta, on_delete=models.DO_NOTHING, db_column="subcuenta", related_name="rol_tercero")

    class Meta:
        managed = False
        db_table = "tercero_rol"
        ordering = ["rol", "moneda"]


class TerceroAlias(models.Model):
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, related_name="alias")
    alias = models.TextField()
    tipo = models.TextField(default="alias")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "tercero_alias"
        ordering = ["alias"]


class ControlTercero(models.Model):
    pk = models.CompositePrimaryKey("rol", "moneda")
    rol = models.TextField()
    moneda = models.CharField(max_length=3, default="MXN")
    cuenta_padre = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_padre")
    prefijo = models.TextField()

    class Meta:
        managed = False
        db_table = "control_tercero"


# ════════════════════════════════════════════════════════════════════ F01 · Diario (M05)
# Sólo lectura desde el ORM: estas tablas las escribe únicamente libro.contabilidad.contabilizar().
class Poliza(models.Model):
    clave_idem = models.TextField(unique=True)
    tipo = models.TextField()
    folio = models.TextField()
    ejercicio = models.IntegerField()
    numero = models.IntegerField()
    periodo = models.CharField(max_length=7)
    fecha_economica = models.DateField()
    concepto = models.TextField()
    evidencia = models.TextField()
    fuente = models.ForeignKey(FuenteArchivo, null=True, on_delete=models.DO_NOTHING)
    version = models.IntegerField(default=1)
    huella_propuesta = models.CharField(max_length=64)
    validado_por = models.TextField()
    validado_rol = models.TextField()
    validado_en = models.DateTimeField()
    revierte_a = models.OneToOneField("self", null=True, on_delete=models.DO_NOTHING, db_column="revierte_a",
                                      related_name="contrapartida")

    class Meta:
        managed = False
        db_table = "poliza"
        ordering = ["fecha_economica", "id"]

    def __str__(self):
        return self.folio


class PolizaLinea(models.Model):
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="lineas")
    renglon = models.IntegerField()
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="lineas")
    debe = models.DecimalField(max_digits=18, decimal_places=2)
    haber = models.DecimalField(max_digits=18, decimal_places=2)
    moneda = models.CharField(max_length=3, default="MXN")
    importe_original = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    tipo_cambio = models.DecimalField(max_digits=18, decimal_places=6, null=True)
    tc_fuente = models.TextField(null=True)
    sucursal = models.TextField(null=True)
    concepto = models.TextField(default="")
    tercero = models.ForeignKey(Tercero, null=True, on_delete=models.DO_NOTHING)
    documento = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "poliza_linea"
        ordering = ["poliza_id", "renglon"]


class EventoEconomico(models.Model):
    tipo = models.TextField()
    origen = models.TextField()
    version = models.TextField(default="1")
    referencia = models.TextField(default="")
    poliza = models.OneToOneField(Poliza, on_delete=models.DO_NOTHING, related_name="evento")

    class Meta:
        managed = False
        db_table = "evento_economico"


class SaldoCuenta(models.Model):
    pk = models.CompositePrimaryKey("periodo", "cuenta_id", "apertura")
    periodo = models.CharField(max_length=7)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta")
    apertura = models.BooleanField(default=False)
    debe = models.DecimalField(max_digits=18, decimal_places=2)
    haber = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        managed = False
        db_table = "saldo_cuenta"


class DocumentoCartera(models.Model):
    tipo = models.TextField()                  # CXC | CXP
    folio = models.TextField()
    uuid_cfdi = models.UUIDField(null=True)
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, related_name="documentos")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta")
    moneda = models.CharField(max_length=3, default="MXN")
    total = models.DecimalField(max_digits=18, decimal_places=2)
    insoluto = models.DecimalField(max_digits=18, decimal_places=2)
    fecha = models.DateField()
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="documentos")

    class Meta:
        managed = False
        db_table = "documento_cartera"
        ordering = ["fecha", "id"]


class LayoutVersion(models.Model):
    mov_id = models.TextField()
    version = models.IntegerField()
    estado = models.TextField(default="borrador")
    origen = models.TextField(default="despacho")
    preparo = models.TextField()
    confirmo = models.TextField(null=True)
    confirmado_en = models.DateTimeField(null=True)
    evidencia = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "layout_version"
        ordering = ["mov_id", "version"]


class LayoutAplicacion(models.Model):
    layout_version = models.ForeignKey(LayoutVersion, on_delete=models.DO_NOTHING, related_name="aplicaciones")
    linea = models.IntegerField()
    documento = models.ForeignKey(DocumentoCartera, on_delete=models.DO_NOTHING)
    importe = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        managed = False
        db_table = "layout_aplicacion"
        ordering = ["layout_version_id", "linea"]


class Aplicacion(models.Model):
    documento = models.ForeignKey(DocumentoCartera, on_delete=models.DO_NOTHING, related_name="aplicaciones")
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="aplicaciones")
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    iva_trasladado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    mov_id = models.TextField(null=True)
    layout_version = models.IntegerField(null=True)
    fecha_efecto = models.DateField()

    class Meta:
        managed = False
        db_table = "aplicacion"
        ordering = ["id"]


# ════════════════════════════════════════════════════════════════════ F01V · documento fiscal y propuesta
class CuentaFuncion(models.Model):
    """Cuenta que usa la preparación automática para una función contable. La define el contador, con versión."""
    funcion = models.TextField(primary_key=True)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta")
    version = models.IntegerField(default=1)
    fuente = models.TextField()
    definida_por = models.TextField()
    definida_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "cuenta_funcion"
        ordering = ["funcion"]


class DocumentoFiscal(models.Model):
    """Un CFDI registrado una sola vez por (uuid, rol). Se inserta con SQL para conservar la hora tal como viene."""
    uuid = models.UUIDField()
    rol = models.TextField()                       # emitido | recibido
    tipo = models.TextField()                      # I | E | P | T | N
    version = models.TextField()
    serie = models.TextField(default="")
    folio = models.TextField(default="")
    referencia = models.TextField()
    fecha_emision = models.DateTimeField()         # columna sin zona: hora local del lugar de expedición
    fecha_timbrado = models.DateTimeField(null=True)
    fecha_economica = models.DateField()
    emisor_rfc = models.TextField()
    emisor_nombre = models.TextField(default="")
    receptor_rfc = models.TextField()
    receptor_nombre = models.TextField(default="")
    uso_cfdi = models.TextField(default="")
    metodo_pago = models.TextField(null=True)
    forma_pago = models.TextField(default="")
    moneda = models.CharField(max_length=3)
    tipo_cambio = models.DecimalField(max_digits=18, decimal_places=6, null=True)
    subtotal = models.DecimalField(max_digits=18, decimal_places=2)
    descuento = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=18, decimal_places=2)
    iva_trasladado = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    iva_retenido = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    isr_retenido = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    impuestos = models.JSONField(default=dict)
    conceptos = models.JSONField(default=list)
    relacionados = models.JSONField(default=list)
    estado_sat = models.TextField(default="vigente")
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, null=True, related_name="documentos_fiscales")
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING)
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "documento_fiscal"
        ordering = ["fecha_emision", "id"]

    @property
    def contraparte_nombre(self):
        return self.receptor_nombre if self.rol == "emitido" else self.emisor_nombre

    @property
    def contraparte_rfc(self):
        return self.receptor_rfc if self.rol == "emitido" else self.emisor_rfc

    @property
    def uuid_corto(self):
        return "…" + str(self.uuid)[-4:].upper()


class IngestaRechazo(models.Model):
    nombre = models.TextField()
    huella = models.CharField(max_length=64)
    codigo = models.TextField()
    mensaje = models.TextField()
    contenedor = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, null=True)
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "ingesta_rechazo"
        ordering = ["-id"]


class Propuesta(models.Model):
    """Borrador de póliza con la huella de lo que se muestra (C12). No mueve saldos: lo hace contabilizar()."""
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True, related_name="propuestas")
    evento_tipo = models.TextField()
    evento_origen = models.TextField()
    version = models.IntegerField(default=1)
    clave_idem = models.TextField()
    hash = models.CharField(max_length=64)
    contenido = models.JSONField()
    regla_version = models.TextField()
    referencia = models.TextField()
    fecha = models.DateField()
    total = models.DecimalField(max_digits=18, decimal_places=2)
    estado = models.TextField(default="preparada")
    pendiente = models.TextField(default="")
    error = models.TextField(default="")
    motivo = models.TextField(default="")
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, related_name="propuestas")
    preparada_por = models.TextField()
    preparada_en = models.DateTimeField(auto_now_add=True)
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "propuesta"
        ordering = ["fecha", "id"]
