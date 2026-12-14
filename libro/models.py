"""Tablas que viven en el esquema de cada empresa. Las crea el SQL versionado (despacho/sql/empresa), no Django.

Sólo se pueden consultar dentro de `contexto_empresa()`: el search_path apunta al esquema del RFC de la ruta.
"""
from django.contrib.postgres.fields import ArrayField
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
    lugar_expedicion = models.TextField(null=True)      # F05 · código postal: una emitida hereda su sucursal del CFDI

    class Meta:
        managed = False
        db_table = "sucursal"
        ordering = ["codigo"]


class Periodo(models.Model):
    anio_mes = models.CharField(max_length=7, unique=True)
    estado = models.TextField(default="abierto")
    solo_apertura = models.BooleanField(default=False)     # mes anterior al inicio: sólo recibe la póliza de apertura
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
    diot_tipo_tercero = models.TextField(null=True)        # F10 · se capturan una vez y se reutilizan (M03)
    diot_tipo_operacion = models.TextField(null=True)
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
    # F03A · ejes comercial y fiscal (A45): vencimiento, IVA del documento y lo que falta por trasladar o acreditar.
    iva = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    iva_pendiente = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    vence = models.DateField(null=True)
    metodo = models.TextField(null=True)           # PUE | PPD
    iva_en_transito = models.DecimalField(max_digits=18, decimal_places=2, default=0)   # F04 · DEC-25: IVA de cheques que el banco no refleja
    total_original = models.DecimalField(max_digits=18, decimal_places=2, null=True)    # F04FX · unidades de la moneda del documento
    insoluto_original = models.DecimalField(max_digits=18, decimal_places=2, null=True)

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
    # F04 · M23: qué es el movimiento, de quién y con qué se liga. Lo que no es factura se desglosa por cuenta.
    naturaleza = models.TextField(null=True)
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, null=True, related_name="+")
    clave = models.TextField(null=True)
    partida = models.ForeignKey("PartidaTransito", on_delete=models.DO_NOTHING, null=True, related_name="+")
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, null=True, related_name="+")
    nota = models.TextField(default="")
    tipo_cambio = models.DecimalField(max_digits=18, decimal_places=6, null=True)      # F04FX · tipo del movimiento y su fuente
    tc_fuente = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "layout_version"
        ordering = ["mov_id", "version"]


class LayoutAplicacion(models.Model):
    layout_version = models.ForeignKey(LayoutVersion, on_delete=models.DO_NOTHING, related_name="aplicaciones")
    linea = models.IntegerField()
    documento = models.ForeignKey(DocumentoCartera, on_delete=models.DO_NOTHING, null=True)
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, null=True, db_column="cuenta", related_name="+")
    concepto = models.TextField(default="")
    saldo_anterior = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    saldo_posterior = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    uuid_cfdi = models.UUIDField(null=True)       # F15.1 · DEC-38: CFDI PUE del mismo día aún sin provisión (propuesta combinada)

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
    clase = models.TextField(default="cobro")      # cobro | pago | nota | anticipo | cancelacion | reversion | cheque | iva_cheque | rectificacion
    revierte_a = models.ForeignKey("self", on_delete=models.DO_NOTHING, null=True, related_name="reversiones", db_column="revierte_a")
    uuid_cfdi = models.UUIDField(null=True)
    iva_transito = models.DecimalField(max_digits=18, decimal_places=2, default=0)      # F04 · DEC-25: IVA de un cheque en tránsito
    rectificacion = models.ForeignKey("Rectificacion", on_delete=models.DO_NOTHING, null=True, related_name="aplicaciones")
    importe_original = models.DecimalField(max_digits=18, decimal_places=2, null=True)  # F04FX · unidades liquidadas; `importe` es su valor en libros

    class Meta:
        managed = False
        db_table = "aplicacion"
        ordering = ["id"]


class Parametro(models.Model):
    """Plazo o política con fuente y vigencia (regla 9). Se lee por fecha; nunca vive en el código."""
    pk = models.CompositePrimaryKey("clave", "vigente_desde")
    clave = models.TextField()
    valor = models.TextField()
    fuente = models.TextField()
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)
    definido_por = models.TextField()
    definido_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "parametro"
        ordering = ["clave", "-vigente_desde"]


class CarteraMarca(models.Model):
    """Eje comercial: un documento «en disputa», con motivo y autor. No toca el saldo."""
    documento = models.ForeignKey(DocumentoCartera, on_delete=models.DO_NOTHING, related_name="marcas")
    marca = models.TextField(default="disputa")
    motivo = models.TextField()
    puesta_por = models.TextField()
    puesta_en = models.DateTimeField()
    retirada_por = models.TextField(null=True)
    retirada_en = models.DateTimeField(null=True)
    retiro_motivo = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "cartera_marca"
        ordering = ["-id"]


class ComparacionExterna(models.Model):
    """F03A.5 · Resultado de comparar la cartera contra la relación del cliente o de su agente, por UUID."""
    tipo = models.TextField()
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, null=True, related_name="comparaciones")
    corte = models.DateField()
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING)
    renglones = models.IntegerField()
    coinciden = models.IntegerField()
    diferentes = models.IntegerField()
    solo_despacho = models.IntegerField()
    solo_externo = models.IntegerField()
    saldo_despacho = models.DecimalField(max_digits=18, decimal_places=2)
    saldo_externo = models.DecimalField(max_digits=18, decimal_places=2)
    detalle = models.JSONField(default=list)
    hecha_por = models.TextField()
    hecha_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "comparacion_externa"
        ordering = ["-id"]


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
    cancelado_en = models.DateTimeField(null=True)                 # F02 · fecha de cancelación según metadatos (sin zona)
    cancelacion_carga = models.ForeignKey("MetadatoCarga", on_delete=models.DO_NOTHING, null=True, related_name="+")
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, null=True, related_name="documentos_fiscales")
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING)
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField()
    lugar_expedicion = models.TextField(null=True)      # F05 · dato del XML; NULL en lo registrado antes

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
    lote = models.ForeignKey("IngestaLote", on_delete=models.DO_NOTHING, null=True, related_name="rechazos")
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
    # F03 · DEC-33: datos de presentación que ordenan la cola (nunca autorizan). Se recalculan mientras la propuesta vive.
    nivel = models.TextField(default="N1")
    evidencia_k = models.IntegerField(default=0)
    evidencia_n = models.IntegerField(default=0)
    confianza = models.DecimalField(max_digits=7, decimal_places=4, default=0)
    exposicion = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        managed = False
        db_table = "propuesta"
        ordering = ["fecha", "id"]


class ReglaClasificacion(models.Model):
    """F03 · M20. A qué cuenta va un concepto. Borrador → aprobada vN → suspendida / reemplazada / descartada."""
    nivel = models.TextField()                     # N1 | N3 | N4
    alcance = models.TextField()                   # rfc | rfc_clave | clave | criterio
    rfc = models.TextField(default="")
    clave_prod_serv = models.TextField(default="")
    uso_cfdi = models.TextField(default="")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    version = models.IntegerField(default=1)
    estado = models.TextField(default="borrador")
    vigente_desde = models.DateField(null=True)
    vigente_hasta = models.DateField(null=True)
    fuente = models.TextField()
    origen_documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True, related_name="+")
    propuesta_por = models.TextField()
    propuesta_en = models.DateTimeField(auto_now_add=True)
    aprobada_por = models.TextField(null=True)
    aprobada_en = models.DateTimeField(null=True)
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)
    motivo = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "regla_clasificacion"
        ordering = ["nivel", "rfc", "clave_prod_serv", "uso_cfdi", "-version"]

    @property
    def llave(self):
        return (self.alcance, self.rfc, self.clave_prod_serv, self.uso_cfdi)

    @property
    def condicion(self):
        """La condición en palabras, para la persona."""
        if self.alcance == "rfc":
            return f"Siempre el RFC {self.rfc}"
        if self.alcance == "rfc_clave":
            return f"RFC {self.rfc} + ClaveProdServ {self.clave_prod_serv}"
        if self.alcance == "clave":
            return f"ClaveProdServ {self.clave_prod_serv}"
        partes = ([f"ClaveProdServ que empieza con {self.clave_prod_serv}"] if self.clave_prod_serv else []) + (
            [f"uso del CFDI {self.uso_cfdi}"] if self.uso_cfdi else [])
        return "Criterio del despacho: " + " y ".join(partes)


class ClasificacionLinea(models.Model):
    """RQ-21 · Por qué un concepto de la propuesta va a su cuenta: nivel, razón, evidencia y versión de la regla."""
    propuesta = models.ForeignKey(Propuesta, on_delete=models.DO_NOTHING, related_name="clasificacion")
    renglon = models.IntegerField()
    clave_prod_serv = models.TextField(default="")
    descripcion = models.TextField(default="")
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", null=True, related_name="+")
    cuenta_propia = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_propia", null=True, related_name="+")
    nivel = models.TextField()
    razon = models.TextField()
    evidencia = models.JSONField(default=dict)
    regla = models.ForeignKey(ReglaClasificacion, on_delete=models.DO_NOTHING, null=True, related_name="lineas")
    regla_version = models.IntegerField(null=True)
    variante = models.BooleanField(default=False)
    agrupada = models.BooleanField(default=False)

    class Meta:
        managed = False
        db_table = "clasificacion_linea"
        ordering = ["propuesta_id", "renglon"]


class CorreccionClasificacion(models.Model):
    """F03.4 · La persona cambió la cuenta de un concepto. Manda en ese documento; puede proponer una regla."""
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="correcciones")
    renglon = models.IntegerField()
    propuesta = models.ForeignKey(Propuesta, on_delete=models.DO_NOTHING, related_name="+")
    cuenta_antes = models.TextField(null=True)
    nivel_antes = models.TextField(default="")
    regla_antes = models.ForeignKey(ReglaClasificacion, on_delete=models.DO_NOTHING, null=True, related_name="correcciones")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    alcance = models.TextField()                   # factura | rfc | rfc_clave
    regla_propuesta = models.ForeignKey(ReglaClasificacion, on_delete=models.DO_NOTHING, null=True, related_name="+")
    corregida_por = models.TextField()
    corregida_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "correccion_clasificacion"
        ordering = ["id"]


class PoliticaAgrupacion(models.Model):
    """DEC-14 · Política de conceptos pequeños que aprobó el contador: tope, fuente y versión."""
    version = models.IntegerField()
    tope = models.DecimalField(max_digits=18, decimal_places=2)
    estado = models.TextField(default="aprobada")
    fuente = models.TextField()
    aprobada_por = models.TextField()
    aprobada_en = models.DateTimeField(auto_now_add=True)
    retirada_por = models.TextField(null=True)
    retirada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "politica_agrupacion"
        ordering = ["-version"]


class Aclaracion(models.Model):
    """B-16 · Alt+A. Pregunta del auxiliar sobre una propuesta; la responde el contador."""
    evento_tipo = models.TextField()
    evento_origen = models.TextField()
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True, related_name="aclaraciones")
    propuesta = models.ForeignKey(Propuesta, on_delete=models.DO_NOTHING, related_name="+")
    referencia = models.TextField()
    pregunta = models.TextField()
    pedida_por = models.TextField()
    pedida_en = models.DateTimeField(auto_now_add=True)
    respuesta = models.TextField(null=True)
    respondida_por = models.TextField(null=True)
    respondida_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "aclaracion"
        ordering = ["-id"]


class LotePreparacion(models.Model):
    """M06 · Una operación que prepara los borradores de muchos documentos. Preparar no autoriza."""
    iniciado_por = models.TextField()
    iniciado_en = models.DateTimeField(auto_now_add=True)
    documentos = models.IntegerField(default=0)
    nuevas = models.IntegerField(default=0)
    sin_cambio = models.IntegerField(default=0)
    listas = models.IntegerField(default=0)
    por_clasificar = models.IntegerField(default=0)
    requieren_dato = models.IntegerField(default=0)

    class Meta:
        managed = False
        db_table = "lote_preparacion"
        ordering = ["-id"]


class RevisionTiempo(models.Model):
    """F03.3 · Tiempo por ficha: desde que se le muestra a la persona hasta que decide."""
    propuesta = models.ForeignKey(Propuesta, on_delete=models.DO_NOTHING, related_name="+")
    usuario = models.TextField()
    abierta_en = models.DateTimeField()
    cerrada_en = models.DateTimeField(auto_now_add=True)
    segundos = models.IntegerField()
    resultado = models.TextField()

    class Meta:
        managed = False
        db_table = "revision_tiempo"
        ordering = ["-id"]


# ════════════════════════════════════════════════════════════════════ F02 · lotes, metadatos, cobertura y relaciones
class IngestaLote(models.Model):
    """Un intento de carga de un ZIP. Los contadores avanzan XML por XML; un lote terminado no se modifica."""
    nombre = models.TextField()
    huella = models.CharField(max_length=64)
    tamano = models.BigIntegerField()
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, null=True)
    intento = models.IntegerField(default=1)
    total = models.IntegerField()
    procesados = models.IntegerField(default=0)
    nuevos = models.IntegerField(default=0)
    duplicados = models.IntegerField(default=0)
    rechazados = models.IntegerField(default=0)
    estado = models.TextField(default="en_proceso")        # en_proceso | completo | interrumpido
    nota = models.TextField(default="")
    iniciado_por = models.TextField()
    iniciado_en = models.DateTimeField(auto_now_add=True)
    terminado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "ingesta_lote"
        ordering = ["-id"]


class IngestaLoteItem(models.Model):
    lote = models.ForeignKey(IngestaLote, on_delete=models.DO_NOTHING, related_name="items")
    orden = models.IntegerField()
    nombre = models.TextField()
    huella = models.CharField(max_length=64)
    resultado = models.TextField()                         # nuevo | duplicado | rechazado
    codigo = models.TextField(default="")
    mensaje = models.TextField(default="")
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True)

    class Meta:
        managed = False
        db_table = "ingesta_lote_item"
        ordering = ["lote_id", "orden"]


class DocumentoRecarga(models.Model):
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="recargas")
    nombre = models.TextField()
    huella = models.CharField(max_length=64)
    difiere = models.BooleanField(default=False)
    lote = models.ForeignKey(IngestaLote, on_delete=models.DO_NOTHING, null=True)
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "documento_recarga"
        ordering = ["id"]


class MetadatoCarga(models.Model):
    """Un archivo de metadatos del SAT con el sentido y el rango de fechas de emisión que cubre."""
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING)
    sentido = models.TextField()                           # emitido | recibido
    desde = models.DateField()
    hasta = models.DateField()
    filas = models.IntegerField()
    nuevos = models.IntegerField(default=0)
    cancelaciones = models.IntegerField(default=0)
    discrepancias = models.IntegerField(default=0)
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField(auto_now_add=True)
    anulada_en = models.DateTimeField(null=True)           # el rango declarado fue un error: ya no cuenta como cobertura
    anulada_por = models.TextField(null=True)
    anulada_motivo = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "metadato_carga"
        ordering = ["-id"]


class CfdiMetadato(models.Model):
    """Lo que el SAT dice que existe: un renglón por (uuid, sentido). Se inserta con SQL (horas sin zona)."""
    uuid = models.UUIDField()
    sentido = models.TextField()
    emisor_rfc = models.TextField()
    emisor_nombre = models.TextField(default="")
    receptor_rfc = models.TextField()
    receptor_nombre = models.TextField(default="")
    rfc_pac = models.TextField(default="")
    fecha_emision = models.DateTimeField()
    dia = models.DateField()
    fecha_certificacion = models.DateTimeField(null=True)
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    efecto = models.TextField(default="")
    estatus = models.TextField()                           # vigente | cancelado
    fecha_cancelacion = models.DateTimeField(null=True)
    carga = models.ForeignKey(MetadatoCarga, on_delete=models.DO_NOTHING, related_name="metadatos")
    cancelacion_carga = models.ForeignKey(MetadatoCarga, on_delete=models.DO_NOTHING, null=True, related_name="+")

    class Meta:
        managed = False
        db_table = "cfdi_metadato"
        ordering = ["fecha_emision", "id"]

    @property
    def contraparte_nombre(self):
        return self.receptor_nombre if self.sentido == "emitido" else self.emisor_nombre

    @property
    def contraparte_rfc(self):
        return self.receptor_rfc if self.sentido == "emitido" else self.emisor_rfc

    @property
    def uuid_corto(self):
        return "…" + str(self.uuid)[-4:].upper()


class DocumentoRelacion(models.Model):
    """Lo que un comprobante dice de otro (REP, nota, sustitución). destino NULL = «pendiente de vinculación»."""
    origen = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="relaciones")
    tipo = models.TextField()                              # pago | nota | sustitucion | otra
    clave_sat = models.TextField(default="")
    ordinal = models.IntegerField(default=1)
    uuid_destino = models.UUIDField()
    destino = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True, related_name="relaciones_recibidas")
    datos = models.JSONField(default=dict)
    registrada_en = models.DateTimeField(auto_now_add=True)
    vinculada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "documento_relacion"
        ordering = ["id"]

    @property
    def uuid_corto(self):
        return "…" + str(self.uuid_destino)[-4:].upper()


class Hallazgo(models.Model):
    """Un hecho que una persona debe decidir. El recorrido completo (confirmar, descartar, resolver) es F07."""
    clave = models.TextField(unique=True)
    tipo = models.TextField()
    severidad = models.TextField(default="alta")
    titulo = models.TextField()
    detalle = models.JSONField(default=dict)
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, null=True, related_name="hallazgos")
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, related_name="hallazgos")
    estado = models.TextField(default="abierto")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "hallazgo"
        ordering = ["-id"]


class CoberturaDia(models.Model):
    """Resultado guardado del cruce metadatos ↔ XML por día y sentido. Lo recalcula libro/cobertura.py."""
    pk = models.CompositePrimaryKey("fecha", "sentido")
    fecha = models.DateField()
    sentido = models.TextField()
    estado = models.TextField()
    con_metadatos = models.BooleanField()
    esperados = models.IntegerField(default=0)
    encontrados = models.IntegerField(default=0)
    faltantes = models.IntegerField(default=0)
    cancelados = models.IntegerField(default=0)
    duplicados = models.IntegerField(default=0)
    sin_metadato = models.IntegerField(default=0)
    actualizado_en = models.DateTimeField(auto_now=True)

    class Meta:
        managed = False
        db_table = "cobertura_dia"
        ordering = ["fecha", "sentido"]


# ══════════════════════════════════════════════════════════════════ F04 · Bancos, layout y conciliación
class CuentaBancaria(models.Model):
    """Una cuenta de banco o una tarjeta de crédito: una cuenta contable afectable con su estado de cuenta propio."""
    cuenta = models.OneToOneField(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="bancaria")
    tipo = models.TextField(default="banco")           # banco | tarjeta
    signo = models.SmallIntegerField(default=1)        # +1 el saldo crece con abonos; −1 es deuda y crece con cargos
    banco = models.TextField()
    alias = models.TextField()
    terminacion = models.TextField(default="")
    moneda = models.CharField(max_length=3, default="MXN")
    mapeo_clave = models.TextField(default="contrato")
    estado = models.TextField(default="activa")
    rfc_cfdi = models.TextField(null=True)              # F15.3 · RFC con que el banco emite el CFDI mensual de sus comisiones
    creada_por = models.TextField()
    creada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "cuenta_bancaria"
        ordering = ["cuenta_id"]

    def __str__(self):
        return self.alias


class MapeoBancario(models.Model):
    clave = models.TextField()
    version = models.IntegerField()
    definicion = models.JSONField()
    fuente = models.TextField()
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "mapeo_bancario"
        ordering = ["clave", "-version"]


class CorteBancario(models.Model):
    corte_id = models.TextField(unique=True)
    cuenta_bancaria = models.ForeignKey(CuentaBancaria, on_delete=models.DO_NOTHING, related_name="cortes")
    clase = models.TextField(default="corte")          # corte | definitivo
    signo = models.SmallIntegerField()
    fecha_ini = models.DateField()
    fecha_fin = models.DateField()
    saldo_ini = models.DecimalField(max_digits=18, decimal_places=2)
    saldo_fin = models.DecimalField(max_digits=18, decimal_places=2)
    abonos = models.DecimalField(max_digits=18, decimal_places=2)
    cargos = models.DecimalField(max_digits=18, decimal_places=2)
    renglones = models.IntegerField()
    nuevos = models.IntegerField()
    reconocidos = models.IntegerField()
    origen = models.TextField()
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="+")
    hash_archivo = models.CharField(max_length=64)
    mapeo_clave = models.TextField()
    mapeo_version = models.IntegerField()
    preparo = models.TextField()
    confirmo = models.TextField()
    importado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "corte_bancario"
        ordering = ["cuenta_bancaria_id", "fecha_ini", "id"]


class MovimientoBancario(models.Model):
    """Un renglón del estado original, literal. Nunca se edita; lo que significa lo dice su layout."""
    cuenta_bancaria = models.ForeignKey(CuentaBancaria, on_delete=models.DO_NOTHING, related_name="movimientos")
    mov_id = models.TextField(unique=True)
    id_banco = models.TextField(null=True)
    corte = models.ForeignKey(CorteBancario, on_delete=models.DO_NOTHING, related_name="movimientos")
    ordinal = models.IntegerField()
    fecha_op = models.DateField()
    fecha_valor = models.DateField(null=True)
    referencia = models.TextField(default="")
    descripcion = models.TextField(default="")
    cargo = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    abono = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    saldo_corrido = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    importe_original = models.DecimalField(max_digits=18, decimal_places=2, null=True)
    moneda = models.CharField(max_length=3, default="MXN")
    huella = models.CharField(max_length=64)

    class Meta:
        managed = False
        db_table = "movimiento_bancario"
        ordering = ["cuenta_bancaria_id", "fecha_op", "id"]

    @property
    def importe(self):
        return self.cargo or self.abono

    @property
    def es_abono(self):
        return self.abono > 0


class CorteMovimiento(models.Model):
    corte = models.ForeignKey(CorteBancario, on_delete=models.DO_NOTHING, related_name="apariciones")
    ordinal = models.IntegerField()
    movimiento = models.ForeignKey(MovimientoBancario, on_delete=models.DO_NOTHING, related_name="apariciones")
    nuevo = models.BooleanField()
    pk = models.CompositePrimaryKey("corte_id", "ordinal")

    class Meta:
        managed = False
        db_table = "corte_movimiento"
        ordering = ["corte_id", "ordinal"]


class PartidaTransito(models.Model):
    """Cheque entregado o depósito hecho que el banco aún no refleja. Vive en libros con su fecha."""
    clave = models.TextField(unique=True)
    cuenta_bancaria = models.ForeignKey(CuentaBancaria, on_delete=models.DO_NOTHING, related_name="partidas")
    tipo = models.TextField()                          # cheque | deposito
    fecha_libro = models.DateField()
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    concepto = models.TextField()
    evidencia = models.TextField()
    creada_por = models.TextField()
    creada_en = models.DateTimeField(auto_now_add=True)
    movimiento = models.OneToOneField(MovimientoBancario, on_delete=models.DO_NOTHING, null=True, related_name="partida")
    ligada_por = models.TextField(null=True)
    ligada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "partida_transito"
        ordering = ["fecha_libro", "id"]


class AclaracionBancaria(models.Model):
    clave = models.TextField(unique=True)
    movimiento = models.ForeignKey(MovimientoBancario, on_delete=models.DO_NOTHING, related_name="aclaraciones")
    motivo = models.TextField()
    detalle = models.JSONField(default=dict)
    vence = models.DateField()
    pedida_por = models.TextField()
    pedida_en = models.DateTimeField(auto_now_add=True)
    estado = models.TextField(default="abierta")       # abierta | respondida | por_identificar
    respuesta = models.TextField(null=True)
    respondida_por = models.TextField(null=True)
    respondida_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "aclaracion_bancaria"
        ordering = ["-id"]


class Rectificacion(models.Model):
    """A36 · El evento RECTIFICA_APLICACION: el layout vN+1 corrige el folio de una aplicación ya publicada (DEC-31)."""
    mov_id = models.TextField()
    layout_anterior = models.IntegerField()
    layout_nuevo = models.IntegerField()
    clase = models.TextField()                         # evento (sin póliza) | reclasificacion (con póliza)
    estado = models.TextField(default="pendiente")     # pendiente | aprobada | sustituida
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="rectificaciones")
    detalle = models.JSONField()
    solicitada_por = models.TextField()
    solicitada_en = models.DateTimeField(auto_now_add=True)
    motivo = models.TextField(null=True)
    aprobada_por = models.TextField(null=True)
    aprobada_en = models.DateTimeField(null=True)
    huella = models.CharField(max_length=64, null=True)
    poliza_ajuste = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, related_name="+")

    class Meta:
        managed = False
        db_table = "rectificacion"
        ordering = ["-id"]


class Conciliacion(models.Model):
    cuenta_bancaria = models.ForeignKey(CuentaBancaria, on_delete=models.DO_NOTHING, related_name="conciliaciones")
    periodo = models.CharField(max_length=7)
    saldo_banco = models.DecimalField(max_digits=18, decimal_places=2)
    cheques_transito = models.DecimalField(max_digits=18, decimal_places=2)
    depositos_transito = models.DecimalField(max_digits=18, decimal_places=2)
    saldo_conciliado = models.DecimalField(max_digits=18, decimal_places=2)
    saldo_libros = models.DecimalField(max_digits=18, decimal_places=2)
    diferencia = models.DecimalField(max_digits=18, decimal_places=2)
    detalle = models.JSONField()
    revisada_por = models.TextField()
    revisada_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "conciliacion"
        ordering = ["-id"]


class FondoCaja(models.Model):
    clave = models.TextField(unique=True)
    cuenta = models.OneToOneField(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="fondo")
    custodio = models.TextField()
    monto = models.DecimalField(max_digits=18, decimal_places=2)
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "fondo_caja"
        ordering = ["clave"]


class ValeCaja(models.Model):
    fondo = models.ForeignKey(FondoCaja, on_delete=models.DO_NOTHING, related_name="vales")
    folio = models.TextField()
    fecha = models.DateField()
    concepto = models.TextField()
    cuenta_gasto = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_gasto", related_name="+")
    subtotal = models.DecimalField(max_digits=18, decimal_places=2)
    iva = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    no_deducible = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    total = models.DecimalField(max_digits=18, decimal_places=2)
    comprobante = models.TextField(default="")
    motivo = models.TextField(default="")
    capturado_por = models.TextField()
    capturado_en = models.DateTimeField(auto_now_add=True)
    consumo = models.TextField(null=True)
    reposicion = models.TextField(null=True)
    uuid_cfdi = models.UUIDField(null=True)             # F15.3 · lo que la persona anotó del CFDI del vale (se coteja con los recibidos)
    rfc_emisor = models.TextField(default="")
    lectura = models.ForeignKey("LecturaDocumento", null=True, on_delete=models.PROTECT, related_name="+")   # F15.4 · ticket leído por AG-11

    class Meta:
        managed = False
        db_table = "vale_caja"
        ordering = ["fondo_id", "fecha", "id"]


class ArqueoCaja(models.Model):
    fondo = models.ForeignKey(FondoCaja, on_delete=models.DO_NOTHING, related_name="arqueos")
    fecha = models.DateField()
    efectivo = models.DecimalField(max_digits=18, decimal_places=2)
    vales = models.DecimalField(max_digits=18, decimal_places=2)
    fondo_monto = models.DecimalField(max_digits=18, decimal_places=2, db_column="fondo")
    diferencia = models.DecimalField(max_digits=18, decimal_places=2)
    nota = models.TextField(default="")
    hecho_por = models.TextField()
    hecho_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "arqueo_caja"
        ordering = ["-id"]


class Prestamo(models.Model):
    clave = models.TextField(unique=True)
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, related_name="prestamos")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    moneda = models.CharField(max_length=3, default="MXN")
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    fecha = models.DateField()
    en_efectivo = models.BooleanField(default=False)
    condiciones = models.TextField(default="")
    contrato = models.TextField()
    cuenta_interes = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_interes", null=True, related_name="+")
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "prestamo"
        ordering = ["fecha", "id"]


class PrestamoPago(models.Model):
    prestamo = models.ForeignKey(Prestamo, on_delete=models.DO_NOTHING, related_name="tabla")
    numero = models.IntegerField()
    fecha = models.DateField()
    capital = models.DecimalField(max_digits=18, decimal_places=2)
    interes = models.DecimalField(max_digits=18, decimal_places=2, default=0)

    class Meta:
        managed = False
        db_table = "prestamo_pago"
        ordering = ["prestamo_id", "numero"]


# ════════════════════════════════════════════════════════════════════ F04FX · Dólares (M34)
class TipoCambio(models.Model):
    moneda = models.CharField(max_length=3)
    finalidad = models.TextField()                       # contable | fiscal (RQ-35)
    fecha = models.DateField()                           # fecha de uso
    fecha_determinacion = models.DateField()
    fecha_publicacion = models.DateField()
    valor = models.DecimalField(max_digits=18, decimal_places=6)
    fuente = models.TextField()                          # FIX | DOF | banco | pactado
    referencia = models.TextField()
    estado = models.TextField(default="vigente")
    sustituye_a = models.ForeignKey("self", on_delete=models.DO_NOTHING, null=True, db_column="sustituye_a", related_name="+")
    motivo = models.TextField(default="")
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "tipo_cambio"
        ordering = ["-fecha", "moneda", "finalidad", "-id"]


class Valuacion(models.Model):
    """Sólo lectura desde el ORM: la escribe contabilizar() junto con la póliza de valuación."""
    periodo = models.CharField(max_length=7)
    fecha = models.DateField()
    documento = models.ForeignKey(DocumentoCartera, on_delete=models.DO_NOTHING, null=True, related_name="valuaciones")
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    moneda = models.CharField(max_length=3)
    unidades = models.DecimalField(max_digits=18, decimal_places=2)
    valor_libros = models.DecimalField(max_digits=18, decimal_places=2)
    tipo_cambio = models.DecimalField(max_digits=18, decimal_places=6)
    tipo_cambio_ref = models.ForeignKey(TipoCambio, on_delete=models.DO_NOTHING, db_column="tipo_cambio_id", related_name="+")
    valor_valuado = models.DecimalField(max_digits=18, decimal_places=2)
    diferencia = models.DecimalField(max_digits=18, decimal_places=2)
    politica = models.TextField()
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="valuaciones")
    revertida_por = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, db_column="revertida_por", related_name="+")

    class Meta:
        managed = False
        db_table = "valuacion"
        ordering = ["periodo", "id"]


# ════════════════════════════════════════════════════════════════════ F05 · Consultas y sucursales (M09, M11, M35)
class FiltroGuardado(models.Model):
    """Una consulta con nombre, por pantalla y rol. La empresa y el periodo no se guardan: viajan en la ruta (A49)."""
    pantalla = models.TextField()
    rol = models.TextField()
    nombre = models.TextField()
    consulta = models.TextField()
    creado_por = models.TextField()
    creado_en = models.DateTimeField(auto_now_add=True)
    retirado_por = models.TextField(null=True)
    retirado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "filtro_guardado"
        ordering = ["pantalla", "nombre"]


class Dimension(models.Model):
    clave = models.TextField(primary_key=True)
    nombre = models.TextField()
    activa = models.BooleanField(default=False)
    vigente_desde = models.DateField(null=True)
    activada_por = models.TextField(null=True)
    activada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "dimension"


class DocumentoSucursal(models.Model):
    """La sucursal de un documento dicha por una persona. Sólo se agrega: vale la última."""
    documento = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="sucursales_dichas")
    sucursal = models.TextField(null=True)
    motivo = models.TextField()
    asignado_por = models.TextField()
    asignado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "documento_sucursal"
        ordering = ["documento_id", "id"]


class ReglaReparto(models.Model):
    """A29 · Porcentajes aprobados con que un gasto compartido se reparte entre sucursales, con vigencia."""
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, null=True, related_name="+")
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)
    estado = models.TextField(default="propuesta")
    motivo = models.TextField()
    propuesta_por = models.TextField()
    propuesta_en = models.DateTimeField(auto_now_add=True)
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "regla_reparto"
        ordering = ["cuenta_id", "vigente_desde", "id"]


class ReglaRepartoParte(models.Model):
    pk = models.CompositePrimaryKey("regla_id", "sucursal")
    regla = models.ForeignKey(ReglaReparto, on_delete=models.DO_NOTHING, related_name="partes")
    sucursal = models.TextField()
    porcentaje = models.DecimalField(max_digits=7, decimal_places=4)

    class Meta:
        managed = False
        db_table = "regla_reparto_parte"
        ordering = ["regla_id", "sucursal"]


class AsignacionDimension(models.Model):
    """«Por asignar» resuelto: un evento que reparte TODO el importe de una línea publicada sin sucursal (M35)."""
    linea = models.ForeignKey(PolizaLinea, on_delete=models.DO_NOTHING, related_name="asignaciones")
    motivo = models.TextField()
    regla = models.ForeignKey(ReglaReparto, on_delete=models.DO_NOTHING, null=True, related_name="+")
    asignado_por = models.TextField()
    asignado_en = models.DateTimeField(auto_now_add=True)
    anulada_por = models.TextField(null=True)
    anulada_en = models.DateTimeField(null=True)
    motivo_anulacion = models.TextField(null=True)

    class Meta:
        managed = False
        db_table = "asignacion_dimension"
        ordering = ["linea_id", "id"]


class AsignacionDimensionParte(models.Model):
    pk = models.CompositePrimaryKey("asignacion_id", "sucursal")
    asignacion = models.ForeignKey(AsignacionDimension, on_delete=models.DO_NOTHING, related_name="partes")
    sucursal = models.TextField()
    importe = models.DecimalField(max_digits=18, decimal_places=2)

    class Meta:
        managed = False
        db_table = "asignacion_dimension_parte"
        ordering = ["asignacion_id", "sucursal"]


class ResponsableDimension(models.Model):
    linea = models.ForeignKey(PolizaLinea, on_delete=models.DO_NOTHING, related_name="responsables")
    responsable = models.TextField()
    nombrado_por = models.TextField()
    nombrado_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "responsable_dimension"
        ordering = ["linea_id", "id"]


class MedicionRecorrido(models.Model):
    """A22 · Cuántas pantallas y cuántos segundos tardó una persona real de la cifra a su soporte."""
    usuario = models.TextField()
    rol = models.TextField()
    origen = models.TextField()
    inicio_en = models.DateTimeField()
    clics = models.IntegerField(default=0)
    pasos = models.JSONField(default=list)
    estado = models.TextField(default="en_curso")
    destino = models.TextField(null=True)
    fin_en = models.DateTimeField(null=True)
    segundos = models.DecimalField(max_digits=9, decimal_places=1, null=True)

    class Meta:
        managed = False
        db_table = "medicion_recorrido"
        ordering = ["-id"]


# ════════════════════════════════════════════════════════════════════ F06 · Estados financieros (M10)
class EmisionEstado(models.Model):
    """A50 · Emisión congelada: los estados que el contador aprobó, con su huella, su mapa y su aprobador."""
    periodo = models.TextField()
    version = models.IntegerField()
    presentacion = models.TextField()
    mapa_version = models.ForeignKey(MapaVersion, on_delete=models.DO_NOTHING, db_column="mapa_version", related_name="+")
    hash = models.CharField(max_length=64)
    huella_libro = models.CharField(max_length=64)
    contenido = models.JSONField()
    diferencias = models.JSONField(default=list)
    motivo = models.TextField(default="")
    nota = models.TextField(default="")
    estado = models.TextField(default="emitido")
    sustituye = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, related_name="sustituida_por")
    aprobado_por = models.TextField()
    emitido_en = models.DateTimeField()
    sustituido_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "emision_estado"
        ordering = ["periodo", "-version"]


# ════════════════════════════════════════════════════════════════════ F06A · Activos fijos (M26)
class Activo(models.Model):
    """Ficha que confirma el contador: costo, vida, fecha de inicio de uso y tasa fiscal. No se edita: se anula con motivo."""
    clave = models.TextField(unique=True)
    descripcion = models.TextField()
    categoria = models.TextField()
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", related_name="+")
    cuenta_depreciacion = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_depreciacion", related_name="+")
    cuenta_gasto = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta_gasto", related_name="+")
    sucursal = models.TextField(null=True)
    poliza = models.ForeignKey(Poliza, null=True, on_delete=models.DO_NOTHING, related_name="+")
    renglon = models.SmallIntegerField(null=True)
    evidencia = models.TextField(default="")
    fecha_adquisicion = models.DateField()
    fecha_uso = models.DateField()
    costo = models.DecimalField(max_digits=18, decimal_places=2)
    valor_residual = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    vida_meses = models.IntegerField()
    primer_mes = models.CharField(max_length=7)
    meses_previos = models.IntegerField(default=0)
    depreciacion_previa = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    tasa_fiscal = models.DecimalField(max_digits=6, decimal_places=2)
    moi_deducible = models.DecimalField(max_digits=18, decimal_places=2)
    fuente_fiscal = models.TextField()
    estado = models.TextField(default="confirmado")
    motivo_anulacion = models.TextField(default="")
    confirmado_por = models.TextField()
    confirmado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "activo"
        ordering = ["id"]


class ActivoMejora(models.Model):
    """Mejora capitalizable: aumenta el costo desde un mes y lo pendiente se reparte en los meses que restan."""
    activo = models.ForeignKey(Activo, on_delete=models.DO_NOTHING, related_name="mejoras")
    fecha = models.DateField()
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    desde_mes = models.CharField(max_length=7)
    meses_adicionales = models.IntegerField(default=0)
    poliza = models.ForeignKey(Poliza, null=True, on_delete=models.DO_NOTHING, related_name="+")
    renglon = models.SmallIntegerField(null=True)
    evidencia = models.TextField(default="")
    registrada_por = models.TextField()
    registrada_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "activo_mejora"
        ordering = ["id"]


class Depreciacion(models.Model):
    """Sólo lectura desde el ORM: la escribe contabilizar() con la póliza de la cuota. Única por activo y mes (RQ-27)."""
    activo = models.ForeignKey(Activo, on_delete=models.DO_NOTHING, related_name="cuotas")
    mes = models.CharField(max_length=7)
    numero = models.IntegerField()
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="depreciaciones")
    revertida_por = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, db_column="revertida_por", related_name="+")

    class Meta:
        managed = False
        db_table = "depreciacion"
        ordering = ["mes", "id"]


class ActivoBaja(models.Model):
    """Sólo lectura desde el ORM: la escribe contabilizar() con la póliza de la baja o venta."""
    activo = models.ForeignKey(Activo, on_delete=models.DO_NOTHING, related_name="bajas")
    clase = models.TextField()
    fecha = models.DateField()
    costo = models.DecimalField(max_digits=18, decimal_places=2)
    depreciacion_acumulada = models.DecimalField(max_digits=18, decimal_places=2)
    valor_libros = models.DecimalField(max_digits=18, decimal_places=2)
    precio = models.DecimalField(max_digits=18, decimal_places=2)
    resultado = models.DecimalField(max_digits=18, decimal_places=2)
    motivo = models.TextField()
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="bajas_de_activo")
    revertida_por = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, null=True, db_column="revertida_por", related_name="+")

    class Meta:
        managed = False
        db_table = "activo_baja"
        ordering = ["id"]


class DeclaracionActivos(models.Model):
    """HZ-19 · Declaración del contador para cerrar sin activos (o con conciliación externa). Se retira con motivo."""
    periodo = models.CharField(max_length=7)
    clase = models.TextField()
    texto = models.TextField()
    declarada_por = models.TextField()
    declarada_en = models.DateTimeField()
    retirada_por = models.TextField(null=True)
    retirada_en = models.DateTimeField(null=True)
    motivo_retiro = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "declaracion_activos"
        ordering = ["periodo", "id"]


# ══════════════════════════════════════════════════════════════════ F07 · cierre, reapertura, informe y expediente
class Cierre(models.Model):
    """M13 · Liberación del contador: balanza congelada con su huella, la lista como estaba y las cifras clave."""
    periodo = models.CharField(max_length=7)
    version = models.IntegerField()
    estado = models.TextField(default="cerrado")          # cerrado | reabierto | sustituido
    hash_balanza = models.CharField(max_length=64)
    balanza = models.JSONField()
    lista = models.JSONField()
    cifras = models.JSONField()
    fiscal = models.TextField()                           # preliminar | sin_pendientes
    diferencias = models.JSONField(default=list)
    motivo = models.TextField(default="")
    sustituye = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, related_name="sustituido_por")
    cerrado_por = models.TextField()
    cerrado_en = models.DateTimeField()
    reabierto_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "cierre"
        ordering = ["periodo", "-version"]


class PendienteCierre(models.Model):
    """El contador documenta un seguimiento de la lista de cierre. Sólo se agrega."""
    periodo = models.CharField(max_length=7)
    clave = models.TextField()
    categoria = models.TextField()
    control = models.TextField()
    resultado = models.TextField()
    huella = models.CharField(max_length=64)
    nota = models.TextField()
    evidencia = models.TextField(default="")
    documentado_por = models.TextField()
    documentado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "pendiente_cierre"
        ordering = ["-id"]


class EfectoExterno(models.Model):
    """M31 · Declaración presentada o balanza enviada con las cifras del periodo: reabrir pide dos firmas."""
    periodo = models.CharField(max_length=7)
    clase = models.TextField()
    referencia = models.TextField()
    fecha = models.DateField()
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "efecto_externo"
        ordering = ["id"]


class Reapertura(models.Model):
    """M31 · Solicitud de reapertura con evidencia, diferencia esperada, efectos y firmas."""
    periodo = models.CharField(max_length=7)
    cierre = models.ForeignKey(Cierre, on_delete=models.DO_NOTHING, related_name="reaperturas")
    motivo = models.TextField()
    evidencia = models.TextField()
    diferencia_esperada = models.TextField()
    efectos = models.JSONField(default=list)
    requiere_socio = models.BooleanField(default=False)
    estado = models.TextField(default="solicitada")
    solicitada_por = models.TextField()
    solicitada_rol = models.TextField()
    solicitada_en = models.DateTimeField()
    autorizada_por = models.TextField(null=True)
    autorizada_en = models.DateTimeField(null=True)
    cofirmada_por = models.TextField(null=True)
    cofirmada_en = models.DateTimeField(null=True)
    resuelta_por = models.TextField(null=True)
    resuelta_en = models.DateTimeField(null=True)
    motivo_resolucion = models.TextField(default="")
    cierre_nuevo = models.ForeignKey(Cierre, null=True, on_delete=models.DO_NOTHING, related_name="+")

    class Meta:
        managed = False
        db_table = "reapertura"
        ordering = ["-id"]


class PolizaPeriodoAnterior(models.Model):
    """§10.7 opción B · Sólo lectura desde el ORM: la escribe contabilizar() con la póliza rotulada."""
    poliza = models.OneToOneField(Poliza, primary_key=True, on_delete=models.DO_NOTHING, related_name="periodo_anterior")
    periodo = models.CharField(max_length=7)
    motivo = models.TextField()
    reapertura = models.ForeignKey(Reapertura, null=True, on_delete=models.DO_NOTHING, related_name="polizas")

    class Meta:
        managed = False
        db_table = "poliza_periodo_anterior"


class DocumentoTardio(models.Model):
    """§10.7 opción B · El contador decidió registrar el comprobante en el periodo abierto: su propuesta lleva esa fecha y el rótulo."""
    documento = models.OneToOneField(DocumentoFiscal, primary_key=True, on_delete=models.DO_NOTHING, related_name="tardio")
    periodo = models.CharField(max_length=7)
    fecha = models.DateField()
    motivo = models.TextField()
    reapertura = models.ForeignKey(Reapertura, null=True, on_delete=models.DO_NOTHING, related_name="documentos")
    decidido_por = models.TextField()
    decidido_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "documento_tardio"


class InformeDiario(models.Model):
    """A53 · Informe D+1 determinista de un día, con su huella. Sólo se agrega."""
    fecha = models.DateField()
    version = models.IntegerField()
    hash = models.CharField(max_length=64)
    contenido = models.JSONField()
    generado_por = models.TextField()
    generado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "informe_diario"
        ordering = ["-fecha", "-version"]


class HallazgoResolucion(models.Model):
    """M19 · Un paso del recorrido del hallazgo: quién, cuándo y por qué."""
    hallazgo = models.ForeignKey(Hallazgo, on_delete=models.DO_NOTHING, related_name="pasos")
    accion = models.TextField()
    de = models.TextField()
    a = models.TextField()
    motivo = models.TextField(default="")
    asignado_a = models.TextField(default="")
    por = models.TextField()
    rol = models.TextField()
    en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "hallazgo_resolucion"
        ordering = ["id"]


class Paquete(models.Model):
    """M15 · Paquete del dueño: Borrador → Aprobado → Publicado → Sustituido, con manifiesto de huellas."""
    periodo = models.CharField(max_length=7)
    version = models.IntegerField()
    cierre = models.ForeignKey(Cierre, on_delete=models.DO_NOTHING, related_name="paquetes")
    emision = models.ForeignKey(EmisionEstado, on_delete=models.DO_NOTHING, related_name="paquetes")
    estado = models.TextField(default="borrador")
    audiencia = models.TextField()
    nota_ejecutiva = models.TextField(default="")
    nota_origen = models.JSONField(default=dict)      # F11.5 · quién redactó el texto que el contador aprobó (contador o borrador de AG-08)
    contenido = models.JSONField()
    manifiesto = models.JSONField()
    hash = models.CharField(max_length=64)
    diferencias = models.JSONField(default=list)
    motivo = models.TextField(default="")
    sustituye = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, related_name="sustituido_por")
    preparado_por = models.TextField()
    preparado_en = models.DateTimeField()
    aprobado_por = models.TextField(null=True)
    aprobado_en = models.DateTimeField(null=True)
    publicado_por = models.TextField(null=True)
    publicado_en = models.DateTimeField(null=True)
    sustituido_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "paquete"
        ordering = ["periodo", "-version"]


class Entrega(models.Model):
    """M15 · Registro de entrega: «publicado» (a quién y cómo) no es «recibido» (su acuse)."""
    paquete = models.ForeignKey(Paquete, on_delete=models.DO_NOTHING, related_name="entregas")
    destinatario = models.TextField()
    medio = models.TextField()
    referencia = models.TextField(default="")
    publicada_por = models.TextField()
    publicada_en = models.DateTimeField()
    recibida_en = models.DateTimeField(null=True)
    acuse = models.TextField(default="")
    acuse_por = models.TextField(null=True)
    aviso_en = models.DateTimeField(null=True)
    aviso_por = models.TextField(null=True)
    aviso_referencia = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "entrega"
        ordering = ["id"]


class Evaluacion(models.Model):
    """F08.5 · Medición de un agente contra casos ya dictaminados, con los umbrales con que se juzgó."""
    agente = models.TextField()
    conjunto = models.TextField()
    modelo = models.TextField()
    prompt_version = models.TextField()
    casos = models.IntegerField()
    respondidos = models.IntegerField()
    aciertos = models.IntegerField()
    resultado = models.JSONField()
    umbrales = models.JSONField()
    aprobada = models.BooleanField()
    creado_por = models.TextField()
    creado_en = models.DateTimeField()
    costo = models.DecimalField(max_digits=18, decimal_places=6, default=0)      # F13.8

    class Meta:
        managed = False
        db_table = "evaluacion"
        ordering = ["-id"]


class AgenteEstado(models.Model):
    """M30 · Observación → Sugerencia activa → Suspendido. El último renglón de cada agente manda."""
    agente = models.TextField()
    estado = models.TextField()
    motivo = models.TextField()
    evaluacion = models.ForeignKey(Evaluacion, null=True, on_delete=models.DO_NOTHING, related_name="estados")
    por = models.TextField()
    rol = models.TextField()
    en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "agente_estado"
        ordering = ["-id"]


class PropuestaIA(models.Model):
    """M30 · Lo que un agente leyó, lo que respondió el modelo, si pasó la verificación (RQ-26) y la decisión humana."""
    agente = models.TextField()
    clave = models.TextField()
    entrada_hash = models.CharField(max_length=64)
    disparador = models.TextField()
    modo = models.TextField()
    modelo = models.TextField()
    prompt_version = models.TextField()
    reglas_version = models.TextField()
    entrada = models.JSONField()
    salida = models.JSONField(null=True)
    intentos = models.IntegerField(default=0)
    verificada = models.BooleanField()
    resultado = models.TextField()
    motivo = models.TextField(default="")
    contenido = models.JSONField(default=dict)
    alerta = models.TextField(default="")
    creado_por = models.TextField()
    creado_en = models.DateTimeField()
    decision = models.TextField(null=True)
    decision_motivo = models.TextField(default="")
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)
    hallazgo = models.ForeignKey(Hallazgo, null=True, on_delete=models.DO_NOTHING, related_name="propuestas_ia")
    # F13.4 · uso y costo estimado de la consulta (precios en parámetros, con fuente y vigencia)
    tokens_entrada = models.IntegerField(default=0)
    tokens_salida = models.IntegerField(default=0)
    tokens_cache = models.IntegerField(default=0)
    latencia_ms = models.IntegerField(default=0)
    costo_estimado = models.DecimalField(max_digits=18, decimal_places=6, default=0)

    class Meta:
        managed = False
        db_table = "propuesta_ia"
        ordering = ["-id"]


class IAConsulta(models.Model):
    """M08 · Pregunta en español, sus filtros visibles y las citas con que se respondió (AG-07)."""
    pregunta = models.TextField()
    propuesta = models.ForeignKey(PropuestaIA, null=True, on_delete=models.DO_NOTHING, related_name="consultas")
    filtros = models.JSONField(default=dict)
    citas = models.JSONField(default=list)
    respuesta = models.TextField()
    resultado = models.TextField()
    usuario = models.TextField()
    rol = models.TextField()
    en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "ia_consulta"
        ordering = ["-id"]


# ════════════════════════════════════════════════════════════════════════════════ F09 · Papeles fiscales (M14)
class ParametroFiscal(models.Model):
    """Tasa, tope, factor o umbral con fuente, fecha de consulta, vigencia y firma del fiscalista (regla 9 · RQ-36)."""
    clave = models.TextField()
    valor = models.DecimalField(max_digits=18, decimal_places=6)
    unidad = models.TextField()
    fuente = models.TextField()
    consultado_el = models.DateField()
    vigente_desde = models.DateField()
    vigente_hasta = models.DateField(null=True)
    propuesto_por = models.TextField()
    propuesto_en = models.DateTimeField()
    firmado_por = models.TextField(null=True)
    firmado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "parametro_fiscal"
        ordering = ["clave", "vigente_desde"]


class PapelFiscal(models.Model):
    """La versión del papel que el fiscalista revisó, congelada con su huella: Revisado → Presentado (acuse) → Sustituido."""
    periodo = models.CharField(max_length=7)
    clase = models.TextField()                     # iva | retenciones | isr
    version = models.IntegerField()
    estado = models.TextField(default="revisado")
    contenido = models.JSONField()
    cifras = models.JSONField()
    hash = models.CharField(max_length=64)
    nota = models.TextField(default="")
    motivo = models.TextField(default="")
    revisado_por = models.TextField()
    revisado_rol = models.TextField()
    revisado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "papel_fiscal"
        ordering = ["periodo", "clase", "version"]


class AcuseFiscal(models.Model):
    """A51 · El acuse de la presentación que hizo una persona. La aplicación lo conserva; no presenta."""
    papel = models.OneToOneField(PapelFiscal, on_delete=models.DO_NOTHING, related_name="acuse")
    numero_operacion = models.TextField()
    fecha_presentacion = models.DateField()
    presento = models.TextField()
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    fuente = models.ForeignKey(FuenteArchivo, null=True, on_delete=models.DO_NOTHING, related_name="+")
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "acuse_fiscal"
        ordering = ["id"]


class ResolucionFiscal(models.Model):
    """A10 · Lo que el fiscalista resolvió de un faltante del papel. La última de cada clave es la que vale."""
    periodo = models.CharField(max_length=7)
    clase = models.TextField()
    clave = models.TextField()
    decision = models.TextField()
    motivo = models.TextField()
    por = models.TextField()
    rol = models.TextField()
    en = models.DateTimeField()
    huella = models.TextField(null=True)        # F8 (auditoría 4) · lo que la resolución ampara; None en las anteriores

    class Meta:
        managed = False
        db_table = "resolucion_fiscal"
        ordering = ["id"]


# ════════════════════════════════════════════════════════════════════════════════ F10 · DIOT y contabilidad electrónica
class EnvioSat(models.Model):
    """Archivo generado para que una persona lo presente: XML del Anexo 24 o DIOT. Generado → Presentado (acuse) → Sustituido."""
    periodo = models.CharField(max_length=7)
    clase = models.TextField()                     # catalogo | balanza | polizas | auxiliar_cuentas | auxiliar_folios | diot
    variante = models.TextField(default="")        # número de orden o de trámite en los archivos a requerimiento
    version = models.IntegerField()
    estado = models.TextField(default="generado")
    tipo_envio = models.CharField(max_length=1, null=True)   # balanza: N normal | C complementaria
    fecha_modificacion = models.DateField(null=True)
    solicitud = models.JSONField(default=dict)
    nombre_archivo = models.TextField()
    contenido = models.BinaryField()
    bytes = models.IntegerField()
    hash = models.CharField(max_length=64)
    esquema = models.TextField()
    esquema_hash = models.CharField(max_length=64)
    origen = models.JSONField()
    cuadre = models.JSONField()
    resumen = models.JSONField(default=dict)
    motivo = models.TextField(default="")
    generado_por = models.TextField()
    generado_rol = models.TextField()
    generado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "envio_sat"
        ordering = ["periodo", "clase", "variante", "version"]


class AcuseEnvio(models.Model):
    """F10.4 · El acuse de la presentación que hizo una persona fuera de la aplicación."""
    envio = models.OneToOneField(EnvioSat, on_delete=models.DO_NOTHING, related_name="acuse")
    folio = models.TextField()
    fecha_presentacion = models.DateField()
    presento = models.TextField()
    fuente = models.ForeignKey(FuenteArchivo, null=True, on_delete=models.DO_NOTHING, related_name="+")
    registrado_por = models.TextField()
    registrado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "acuse_envio"
        ordering = ["id"]


class PlantillaReporte(models.Model):
    """F11 · M12 · Definición declarativa de un reporte a medida, con versión: borrador → publicada → sustituida | retirada."""
    clave = models.TextField()
    nombre = models.TextField()
    version = models.IntegerField()
    estado = models.TextField(default="borrador")
    definicion = models.JSONField()
    hash = models.CharField(max_length=64)
    contraste = models.JSONField(default=list)
    motivo = models.TextField(default="")
    creada_por = models.TextField()
    creada_rol = models.TextField()
    creada_en = models.DateTimeField()
    publicada_por = models.TextField(null=True)
    publicada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "plantilla_reporte"
        ordering = ["clave", "-version"]


# ════════════════════════════════════════════════════════════════════ F12 · Paralelo, migración y nómina externa (M17 · M33)
class ActaApertura(models.Model):
    """F12.1 · M17 · A52 · Lo exportado de CONTPAQi, conciliado: borrador | con_diferencias → firmada → sustituida."""
    version = models.IntegerField()
    estado = models.TextField()
    fecha_corte = models.DateField()
    periodo_inicio = models.CharField(max_length=7)
    balanza = models.JSONField()
    partidas = models.JSONField()
    conciliacion = models.JSONField()
    diferencias = models.JSONField(default=list)
    resumen = models.JSONField(default=dict)
    sin_uuid = models.IntegerField(default=0)
    fuente_balanza = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="+")
    fuente_partidas = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="+")
    hash = models.CharField(max_length=64)
    cargada_por = models.TextField()
    cargada_en = models.DateTimeField()
    firmada_por = models.TextField(null=True)
    firmada_en = models.DateTimeField(null=True)
    nota_sin_uuid = models.TextField(default="")
    poliza = models.ForeignKey(Poliza, null=True, on_delete=models.DO_NOTHING, related_name="+")

    class Meta:
        managed = False
        db_table = "acta_apertura"
        ordering = ["-version"]


class Comparacion(models.Model):
    """F12.2 · M17 · A27 · Un mes del paralelo: CONTPAQi contra el cierre liberado, por cuenta y por documento."""
    periodo = models.CharField(max_length=7)
    version = models.IntegerField()
    estado = models.TextField(default="en_revision")       # en_revision | firmada | sustituida
    cierre = models.ForeignKey(Cierre, on_delete=models.DO_NOTHING, related_name="+")
    cierre_version = models.IntegerField()
    cierre_hash = models.CharField(max_length=64)
    cuentas = models.JSONField()
    documentos = models.JSONField()
    diferencias = models.JSONField()
    clasificaciones = models.JSONField(default=dict)
    resumen = models.JSONField(default=dict)
    fuente_balanza = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="+")
    fuente_documentos = models.ForeignKey(FuenteArchivo, null=True, on_delete=models.DO_NOTHING, related_name="+")
    hash = models.CharField(max_length=64)
    cargada_por = models.TextField()
    cargada_en = models.DateTimeField()
    firmada_por = models.TextField(null=True)
    firmada_en = models.DateTimeField(null=True)
    hash_firma = models.CharField(max_length=64, null=True)

    class Meta:
        managed = False
        db_table = "comparacion"
        ordering = ["periodo", "-version"]


class ActaTransicion(models.Model):
    """F12.2 · §17.2 · DEC-01 · La propone el contador con seis cierres conciliados y la decide el socio."""
    version = models.IntegerField()
    estado = models.TextField(default="propuesta")         # propuesta | aprobada | rechazada
    oficial_desde = models.CharField(max_length=7)
    cierres = models.JSONField()
    restauracion = models.JSONField()
    acta_apertura = models.ForeignKey(ActaApertura, on_delete=models.DO_NOTHING, related_name="+")
    hash = models.CharField(max_length=64)
    propuesta_por = models.TextField()
    propuesta_en = models.DateTimeField()
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)
    motivo = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "acta_transicion"
        ordering = ["-version"]


class NominaExterna(models.Model):
    """F12.4 · M33 · V-16 · Resumen con totales de una nómina calculada fuera. Nunca datos por persona."""
    clave = models.TextField(unique=True)
    periodo = models.CharField(max_length=7)
    fecha = models.DateField()
    descripcion = models.TextField()
    percepciones = models.DecimalField(max_digits=18, decimal_places=2)
    cuotas_patronales = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    isr_retenido = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    cuotas_obreras = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    otras_deducciones = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    neto = models.DecimalField(max_digits=18, decimal_places=2)
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="+")
    hash = models.CharField(max_length=64)
    estado = models.TextField(default="registrada")        # registrada | retirada
    motivo_retiro = models.TextField(default="")
    registrada_por = models.TextField()
    registrada_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "nomina_externa"
        ordering = ["-fecha", "-id"]


# ═══════════════════════════════════════════════════════════════════════ F13 · buzón, lecturas, mapeos y borradores
class Insumo(models.Model):
    """F13.2 · N-02 · Un archivo que llegó al buzón: canal, tipo, qué se hizo con él o por qué no."""
    fuente = models.ForeignKey(FuenteArchivo, on_delete=models.DO_NOTHING, related_name="insumos")
    canal = models.TextField()
    remitente = models.TextField(default="")
    asunto = models.TextField(default="")
    recibido_por = models.TextField()
    recibido_en = models.DateTimeField()
    tipo = models.TextField(null=True)
    tipo_por = models.TextField(null=True)
    estado = models.TextField(default="recibido")
    destino = models.TextField(default="")
    resultado = models.JSONField(default=dict)
    datos = models.JSONField(default=dict)
    codigo = models.TextField(default="")
    motivo = models.TextField(default="")
    periodo = models.CharField(max_length=7, null=True)
    duplicado_de = models.ForeignKey("self", null=True, on_delete=models.DO_NOTHING, related_name="duplicados", db_column="duplicado_de")
    procesado_por = models.TextField(null=True)
    procesado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "insumo"
        ordering = ["-id"]


class RemitenteAutorizado(models.Model):
    correo = models.TextField()
    nombre = models.TextField()
    tipos = ArrayField(models.TextField(), default=list)
    alta_por = models.TextField()
    alta_en = models.DateTimeField()
    baja_por = models.TextField(null=True)
    baja_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "remitente_autorizado"
        ordering = ["correo", "-id"]


class LecturaDocumento(models.Model):
    """F13.5 · N-03 · Lo que AG-11 leyó de un documento no estructurado; sólo una persona lo acepta o lo corrige."""
    insumo = models.ForeignKey(Insumo, on_delete=models.DO_NOTHING, related_name="lecturas")
    tipo = models.TextField()
    propuesta_ia = models.ForeignKey(PropuestaIA, null=True, on_delete=models.DO_NOTHING, related_name="+")
    datos = models.JSONField(default=dict)
    cuadra = models.BooleanField()
    estado = models.TextField(default="propuesta")
    motivo = models.TextField(default="")
    datos_confirmados = models.JSONField(null=True)
    huella_vista = models.CharField(max_length=64, null=True)
    decidida_por = models.TextField(null=True)
    decidida_en = models.DateTimeField(null=True)
    creado_por = models.TextField()
    creado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "lectura_documento"
        ordering = ["-id"]


class MapeoArchivo(models.Model):
    """F13.6 · N-04 · Mapeo de columnas de un archivo que no es bancario (cartera, almacén, vales), por versión."""
    clave = models.TextField()
    tipo = models.TextField()
    tercero = models.ForeignKey(Tercero, null=True, on_delete=models.DO_NOTHING, related_name="+")
    version = models.IntegerField()
    definicion = models.JSONField()
    fuente = models.TextField()
    propuesta_ia = models.ForeignKey(PropuestaIA, null=True, on_delete=models.DO_NOTHING, related_name="+")
    aprobado_por = models.TextField()
    aprobado_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "mapeo_archivo"
        ordering = ["clave", "-version"]


class BorradorMensaje(models.Model):
    """F13.7 · N-05 · Borrador de un mensaje al cliente: lo redacta la máquina, lo edita y lo envía una persona."""
    clave = models.TextField()
    tipo = models.TextField()
    periodo = models.CharField(max_length=7, null=True)
    destinatario = models.TextField(default="")
    asunto = models.TextField()
    cuerpo = models.TextField()
    cifras = models.JSONField(default=list)
    citas = models.JSONField(default=list)
    origen = models.TextField()
    propuesta_ia = models.ForeignKey(PropuestaIA, null=True, on_delete=models.DO_NOTHING, related_name="+")
    estado = models.TextField(default="borrador")
    editado_por = models.TextField(null=True)
    editado_en = models.DateTimeField(null=True)
    enviado_por = models.TextField(null=True)
    enviado_en = models.DateTimeField(null=True)
    medio = models.TextField(null=True)
    huella_final = models.CharField(max_length=64, null=True)
    motivo = models.TextField(default="")
    creado_por = models.TextField()
    creado_en = models.DateTimeField()
    aprobado_por = models.TextField(null=True)               # F15.11 · un seguimiento (o una nota) no se envía: lo aprueba el contador
    aprobado_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "borrador_mensaje"
        ordering = ["-id"]


class SeguimientoRep(models.Model):
    """F14.5 · MA-20 · REP pendientes de un tercero en un periodo: documentos, IVA detenido y estado. No es el diario."""
    tercero = models.ForeignKey(Tercero, on_delete=models.DO_NOTHING, related_name="+")
    tipo = models.CharField(max_length=3)
    periodo = models.CharField(max_length=7)
    documentos = models.JSONField(default=list)
    iva_detenido = models.DecimalField(max_digits=18, decimal_places=2, default=0)
    estado = models.TextField(default="abierto")
    borrador = models.ForeignKey(BorradorMensaje, null=True, on_delete=models.DO_NOTHING, related_name="+")
    abierto_en = models.DateTimeField()
    actualizado_en = models.DateTimeField()
    cerrado_por = models.TextField(null=True)
    cerrado_en = models.DateTimeField(null=True)
    motivo_cierre = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "seguimiento_rep"
        ordering = ["periodo", "tipo", "tercero_id"]



class SenalPropuesta(models.Model):
    """F14.6 · MA-05 · La marca de AG-05 (atípico) o AG-09 (sin CFDI) sobre una propuesta antes de validarla. Ordena la cola y pide
    atención; nunca valida ni cambia la propuesta, su huella o su Wilson."""
    propuesta = models.ForeignKey(Propuesta, on_delete=models.DO_NOTHING, related_name="senales")
    agente = models.TextField()
    propuesta_ia = models.ForeignKey(PropuestaIA, on_delete=models.DO_NOTHING, related_name="+")
    creada_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "senal_propuesta"
        ordering = ["id"]


class Muestra(models.Model):
    """F14.6 · MA-05 · V-18 · La muestra semanal de lo validado que revisa el contador (semilla de la semana y el RFC)."""
    semana = models.CharField(max_length=8)
    desde = models.DateField()
    hasta = models.DateField()
    porcentaje = models.DecimalField(max_digits=5, decimal_places=2)
    criterio = models.TextField()
    semilla = models.CharField(max_length=64)
    universo = models.IntegerField()
    elegidas = models.IntegerField()
    creada_por = models.TextField()
    creada_en = models.DateTimeField()

    class Meta:
        managed = False
        db_table = "muestra"
        ordering = ["-semana"]


class MuestraPoliza(models.Model):
    muestra = models.ForeignKey(Muestra, on_delete=models.DO_NOTHING, related_name="polizas")
    poliza = models.ForeignKey(Poliza, on_delete=models.DO_NOTHING, related_name="+")
    peso = models.DecimalField(max_digits=9, decimal_places=4)
    motivos = models.JSONField(default=list)
    resultado = models.TextField(null=True)
    nota = models.TextField(default="")
    revisada_por = models.TextField(null=True)
    revisada_en = models.DateTimeField(null=True)

    class Meta:
        managed = False
        db_table = "muestra_poliza"
        ordering = ["muestra_id", "id"]


class ReglaBanco(models.Model):
    """F15.2 · MA-06. Qué es un movimiento del banco por su concepto. Borrador → aprobada vN → suspendida / reemplazada / descartada."""
    clave = models.TextField()
    version = models.IntegerField(default=1)
    patron = models.TextField()
    sentido = models.TextField()                   # cargo | abono
    naturaleza = models.TextField()                # comision | otro | fondeo | reposicion
    cuenta = models.ForeignKey(Cuenta, on_delete=models.DO_NOTHING, db_column="cuenta", null=True, related_name="+")
    fondo = models.ForeignKey(FondoCaja, on_delete=models.DO_NOTHING, null=True, related_name="+")
    cuenta_bancaria = models.ForeignKey(CuentaBancaria, on_delete=models.DO_NOTHING, null=True, related_name="+")
    estado = models.TextField(default="borrador")
    evidencia = models.TextField()
    origen = models.TextField(default="despacho")
    propuesta_ia = models.ForeignKey(PropuestaIA, on_delete=models.DO_NOTHING, null=True, related_name="+")
    propuesta_por = models.TextField()
    propuesta_en = models.DateTimeField(auto_now_add=True)
    aprobada_por = models.TextField(null=True)
    aprobada_en = models.DateTimeField(null=True)
    cerrada_por = models.TextField(null=True)
    cerrada_en = models.DateTimeField(null=True)
    motivo = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "regla_banco"
        ordering = ["clave", "-version"]


class ComprobanteLigado(models.Model):
    """F15.3 · MA-07. Un CFDI recibido que ampara gastos ya registrados por otra vía (comisión del banco o vale de caja)."""
    documento_fiscal = models.ForeignKey(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="+")
    origen = models.TextField()                    # comision | vale
    mov_id = models.TextField(null=True)
    vale = models.ForeignKey(ValeCaja, on_delete=models.DO_NOTHING, null=True, related_name="+")
    periodo = models.CharField(max_length=7)
    importe = models.DecimalField(max_digits=18, decimal_places=2)
    iva = models.DecimalField(max_digits=18, decimal_places=2)
    criterio = models.TextField()
    estado = models.TextField(default="vigente")
    ligado_por = models.TextField()
    ligado_en = models.DateTimeField(auto_now_add=True)
    deshecha_por = models.TextField(null=True)
    deshecha_en = models.DateTimeField(null=True)
    motivo = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "comprobante_ligado"
        ordering = ["periodo", "id"]


class CfdiBancoAparte(models.Model):
    """Auditoría F13–F16 · C2. El contador decidió que un CFDI del banco que no se ligó a sus comisiones se provisiona aparte."""
    documento_fiscal = models.OneToOneField(DocumentoFiscal, on_delete=models.DO_NOTHING, related_name="+")
    motivo = models.TextField()
    decidido_por = models.TextField()
    decidido_en = models.DateTimeField(auto_now_add=True)

    class Meta:
        managed = False
        db_table = "cfdi_banco_aparte"


class ExpedientePapeles(models.Model):
    """F15.7 · MA-17. El ZIP de papeles de trabajo de un periodo: se pide, la cola lo genera y queda con su manifiesto y huella."""
    periodo = models.CharField(max_length=7)
    version = models.IntegerField()
    huella_libro = models.CharField(max_length=64)
    estado = models.TextField(default="en_cola")   # en_cola | listo | error
    solicitado_por = models.TextField()
    solicitado_en = models.DateTimeField(auto_now_add=True)
    generado_en = models.DateTimeField(null=True)
    nombre = models.TextField(default="")
    ruta = models.TextField(default="")
    huella = models.TextField(default="")
    tamano = models.BigIntegerField(null=True)
    manifiesto = models.JSONField(default=dict)
    error = models.TextField(default="")

    class Meta:
        managed = False
        db_table = "expediente_papeles"
        ordering = ["periodo", "-version"]
