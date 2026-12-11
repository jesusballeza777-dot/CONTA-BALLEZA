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
