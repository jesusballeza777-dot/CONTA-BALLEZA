"""Modelos comunes del despacho (esquema public). Lo contable de cada empresa vive en su propio esquema (app «libro»)."""
from django.conf import settings
from django.db import models
from django.utils import timezone

ROLES = [("auxiliar", "Auxiliar"), ("contador", "Contador"), ("fiscalista", "Fiscalista"), ("socio", "Socio"),
         ("dueno", "Dueño")]          # F11 · el dueño de la empresa: sólo ve los paquetes publicados de su empresa (§12)
ESTADOS_EMPRESA = [("borrador", "Borrador"), ("por_confirmar", "Por confirmar"), ("activa", "Activa"), ("suspendida", "Suspendida")]


class PerfilUsuario(models.Model):
    usuario = models.OneToOneField(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="perfil")
    es_socio = models.BooleanField(default=False, help_text="Puede crear empresas y administrar accesos.")

    def __str__(self):
        return f"{self.usuario.username} ({'socio' if self.es_socio else 'usuario'})"


class Empresa(models.Model):
    rfc = models.CharField(max_length=13, unique=True)
    razon_social = models.CharField(max_length=200)
    esquema = models.CharField(max_length=63, unique=True)
    estado = models.CharField(max_length=20, choices=ESTADOS_EMPRESA, default="borrador")
    moneda_registro = models.CharField(max_length=3, default="MXN")
    creada_por = models.CharField(max_length=150)
    creada_en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["razon_social"]

    def __str__(self):
        return f"{self.razon_social} · {self.rfc}"


class Asignacion(models.Model):
    """M16 · Función de un usuario en una empresa, con vigencia y revocación."""
    usuario = models.ForeignKey(settings.AUTH_USER_MODEL, on_delete=models.CASCADE, related_name="asignaciones")
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="asignaciones")
    rol = models.CharField(max_length=20, choices=ROLES)
    vigente_desde = models.DateField(default=timezone.localdate)
    vigente_hasta = models.DateField(null=True, blank=True)
    revocada_en = models.DateTimeField(null=True, blank=True)
    asignada_por = models.CharField(max_length=150)

    class Meta:
        ordering = ["empresa__razon_social", "rol"]

    def vigente(self, fecha=None):
        fecha = fecha or timezone.localdate()
        return (self.revocada_en is None and self.vigente_desde <= fecha
                and (self.vigente_hasta is None or fecha <= self.vigente_hasta))


class BitacoraDespacho(models.Model):
    """Bitácora encadenada del despacho (accesos denegados, altas, tareas). No admite UPDATE ni DELETE."""
    momento = models.DateTimeField()
    usuario = models.CharField(max_length=150)
    rol = models.CharField(max_length=20, default="", blank=True)
    evento = models.CharField(max_length=60)
    detalle = models.JSONField(default=dict)
    hash_prev = models.CharField(max_length=64)
    hash = models.CharField(max_length=64, unique=True)

    class Meta:
        ordering = ["id"]


class MigracionEmpresa(models.Model):
    """V-32 · Registro de cada migración SQL aplicada al esquema de cada empresa."""
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="migraciones")
    version = models.CharField(max_length=60)
    estado = models.CharField(max_length=10, choices=[("ok", "Aplicada"), ("error", "Error")])
    detalle = models.TextField(blank=True, default="")
    aplicada_en = models.DateTimeField(default=timezone.now)

    class Meta:
        unique_together = [("empresa", "version")]


class DiaInhabil(models.Model):
    """F02 · Calendario bancario común del despacho (regla 9: en tabla, con fuente). Sábados y domingos no se guardan."""
    fecha = models.DateField(unique=True)
    motivo = models.CharField(max_length=120)
    fuente = models.CharField(max_length=240)
    estado = models.CharField(max_length=12, default="preliminar", choices=[("vigente", "Vigente"), ("preliminar", "Preliminar")])
    registrado_en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["fecha"]

    def __str__(self):
        return f"{self.fecha:%d/%m/%Y} {self.motivo}"


class InterruptorIA(models.Model):
    """F08 · Interruptor global de IA del despacho. Sólo se agregan renglones: el último manda. Sin renglones = apagada."""
    encendida = models.BooleanField()
    motivo = models.TextField()
    por = models.CharField(max_length=150)
    en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]

    def __str__(self):
        return f"IA {'encendida' if self.encendida else 'apagada'} por {self.por}"


class PruebaRestauracion(models.Model):
    """F12.3 · M18 · Constancia de una restauración de prueba: el respaldo de UN RFC restaurado en una base aislada y cuadrado
    contra su manifiesto. «Restauración con diferencias → no se da por exitosa». Sólo se agregan renglones."""
    empresa = models.ForeignKey(Empresa, on_delete=models.CASCADE, related_name="pruebas_restauracion")
    archivo = models.CharField(max_length=200)
    huella = models.CharField(max_length=64)
    ok = models.BooleanField()
    firma = models.CharField(max_length=10)
    errores = models.JSONField(default=list)
    conteos = models.JSONField(default=dict)
    bitacora_cabeza = models.CharField(max_length=64, blank=True, default="")
    originales = models.IntegerField(default=0)
    por = models.CharField(max_length=150)
    en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]


# ══════════════════════════════════════════════════════════════════════════════ F13 · Automatización
CAPACIDADES = [
    ("buzon_correo", "Buzón por correo (IMAP): leer adjuntos de remitentes autorizados"),
    ("buzon_carpeta", "Buzón por carpeta: leer archivos de una carpeta del servidor"),
    ("correo_saliente", "Correo saliente: el botón «Enviar» de un borrador (siempre con el clic de una persona)"),
    ("ia_lotes", "Lotes de la API de IA para la corrida nocturna (no elegibles para retención cero)"),
    ("descarga_sat_agente", "Agente de descarga del SAT en el equipo del cliente (token de carga)"),
    ("banco_agregador", "Conexión bancaria por agregador autorizado (sólo lectura)"),
    ("portal_cliente", "Portal del cliente para insumos y aclaraciones"),
]


class Capacidad(models.Model):
    """F13.3 · Interruptor de una capacidad que toca a terceros. Sólo se agregan renglones: el último de cada clave manda.
    Sin renglones = apagada. Sólo la mueve el socio, con motivo (regla 7 del prompt maestro)."""
    clave = models.CharField(max_length=40, choices=CAPACIDADES)
    encendida = models.BooleanField()
    motivo = models.TextField()
    por = models.CharField(max_length=150)
    en = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["-id"]
        indexes = [models.Index(fields=["clave", "-id"])]

    def __str__(self):
        return f"{self.clave} {'encendida' if self.encendida else 'apagada'} por {self.por}"


ESTADOS_TRABAJO = [("encolada", "Encolada"), ("corriendo", "Corriendo"), ("terminada", "Terminada"), ("fallida", "Fallida"),
                   ("cancelada", "Cancelada")]
VIVOS = ("encolada", "corriendo", "terminada")


class TrabajoCola(models.Model):
    """F13.1 · Un trabajo de la cola: qué tarea, en qué RFC, como qué usuario, con qué clave de idempotencia y cómo terminó.

    La misma clave (RFC|tarea|clave) con un trabajo vivo o terminado no crea otro: encolar dos veces lo mismo deja uno solo.
    Un trabajo fallido o cancelado sí admite uno nuevo con la misma clave (reintento de una persona o de la siguiente corrida).
    """
    nombre = models.CharField(max_length=80)
    rfc = models.CharField(max_length=13)
    usuario = models.CharField(max_length=150)
    periodo = models.CharField(max_length=7, blank=True, default="")
    argumentos = models.JSONField(default=dict)
    clave = models.CharField(max_length=300)
    cola = models.CharField(max_length=40, default="general")
    estado = models.CharField(max_length=12, choices=ESTADOS_TRABAJO, default="encolada")
    intentos = models.IntegerField(default=0)
    max_intentos = models.IntegerField(default=1)
    creada_en = models.DateTimeField(default=timezone.now)
    iniciada_en = models.DateTimeField(null=True, blank=True)
    terminada_en = models.DateTimeField(null=True, blank=True)
    duracion_ms = models.IntegerField(null=True, blank=True)
    error = models.CharField(max_length=300, blank=True, default="")
    resultado = models.JSONField(default=dict)

    class Meta:
        ordering = ["-id"]
        constraints = [models.UniqueConstraint(fields=["clave"], condition=models.Q(estado__in=VIVOS), name="trabajo_clave_viva")]
        indexes = [models.Index(fields=["rfc", "-id"])]

    def __str__(self):
        return f"{self.nombre} {self.rfc} {self.estado}"
