from django.urls import path

from . import views, views_bancos as b, views_cartera as c, views_documentos as d, views_nucleo as n

app_name = "libro"
urlpatterns = [
    path("", views.inicio_empresa, name="inicio_empresa"),
    path("<str:periodo>/", views.inicio, name="inicio"),
    path("<str:periodo>/originales/", views.originales, name="originales"),
    path("<str:periodo>/originales/exportar.csv", views.exportar_originales, name="exportar_originales"),
    path("<str:periodo>/buscar/", views.buscar, name="buscar"),
    path("<str:periodo>/bitacora/", views.bitacora, name="bitacora"),
    # F01V / F02 · M04 facturas y cobertura (B-20), hallazgos y M06 bandeja «Por validar»
    path("<str:periodo>/facturas/", d.facturas, name="facturas"),
    path("<str:periodo>/facturas/<int:documento_id>/", d.factura, name="factura"),
    path("<str:periodo>/hallazgos/", d.hallazgos, name="hallazgos"),
    path("<str:periodo>/facturas/metadatos/<int:carga_id>/anular/", d.metadatos_anular, name="metadatos_anular"),
    path("<str:periodo>/bandeja/", d.bandeja, name="bandeja"),
    path("<str:periodo>/bandeja/validar/", d.bandeja_validar, name="bandeja_validar"),
    path("<str:periodo>/bandeja/confirmar-tercero/", d.bandeja_confirmar_tercero, name="bandeja_confirmar_tercero"),
    # F03 · M06/M20: corrección (Alt+E), aclaración (Alt+A), preparación en lote y reglas de clasificación
    path("<str:periodo>/bandeja/corregir/", d.bandeja_corregir, name="bandeja_corregir"),
    path("<str:periodo>/bandeja/aclarar/", d.bandeja_aclarar, name="bandeja_aclarar"),
    path("<str:periodo>/bandeja/responder/", d.bandeja_responder, name="bandeja_responder"),
    path("<str:periodo>/bandeja/preparar/", d.bandeja_preparar, name="bandeja_preparar"),
    path("<str:periodo>/reglas/", d.reglas, name="reglas"),
    path("<str:periodo>/reglas/criterios/", d.reglas_criterios, name="reglas_criterios"),
    path("<str:periodo>/reglas/politica/", d.reglas_politica, name="reglas_politica"),
    path("<str:periodo>/reglas/<int:regla_id>/<str:accion>/", d.regla_decidir, name="regla_decidir"),
    # F01 · M02 catálogo
    path("<str:periodo>/cuentas/", n.cuentas, name="cuentas"),
    path("<str:periodo>/cuentas/f3/", n.cuentas_f3, name="cuentas_f3"),
    path("<str:periodo>/cuentas/consulta/", n.cuenta_consulta, name="cuenta_consulta"),
    path("<str:periodo>/cuentas/<str:codigo>/", n.cuenta, name="cuenta"),
    # F01 · M03 terceros
    path("<str:periodo>/terceros/", n.terceros, name="terceros"),
    path("<str:periodo>/terceros/<int:tercero_id>/", n.tercero, name="tercero"),
    # F03A · M21/M22 cartera: antigüedad, estado de cuenta a una fecha (B-22), comparación externa y marcas
    path("<str:periodo>/cartera/documento/<int:documento_id>/disputa/", c.disputa, name="cartera_disputa"),
    path("<str:periodo>/cartera/<str:clave>/", c.cartera_general, name="cartera"),
    path("<str:periodo>/cartera/<str:clave>/comparar/", c.comparar, name="cartera_comparar"),
    path("<str:periodo>/cartera/<str:clave>/parametro/", c.definir_parametro, name="cartera_parametro"),
    path("<str:periodo>/cartera/<str:clave>/<int:tercero_id>/", c.estado_de_cuenta, name="estado_de_cuenta"),
    path("<str:periodo>/cartera/<str:clave>/<int:tercero_id>/exportar.csv", c.exportar_estado_de_cuenta, name="exportar_estado_de_cuenta"),
    # F04 · M07/M23/M27/M28/M29 bancos: estados, layout, rectificación (A36), conciliación (B-24), caja chica y préstamos
    path("<str:periodo>/bancos/", b.inicio, name="bancos"),
    path("<str:periodo>/bancos/alta/", b.cuenta_alta, name="banco_alta"),
    path("<str:periodo>/bancos/prestamo/", b.prestamo_alta, name="prestamo_alta"),
    path("<str:periodo>/bancos/caja/", b.caja_chica, name="caja"),
    path("<str:periodo>/bancos/caja/abrir/", b.caja_abrir, name="caja_abrir"),
    path("<str:periodo>/bancos/caja/<int:fondo_id>/vale/", b.caja_vale, name="caja_vale"),
    path("<str:periodo>/bancos/caja/<int:fondo_id>/consumo/", b.caja_consumo, name="caja_consumo"),
    path("<str:periodo>/bancos/caja/<int:fondo_id>/arqueo/", b.caja_arqueo, name="caja_arqueo"),
    path("<str:periodo>/bancos/movimiento/<int:mov_pk>/", b.movimiento, name="banco_movimiento"),
    path("<str:periodo>/bancos/movimiento/<int:mov_pk>/identificar/", b.identificar, name="banco_identificar"),
    path("<str:periodo>/bancos/movimiento/<int:mov_pk>/aclarar/", b.aclarar, name="banco_aclarar"),
    path("<str:periodo>/bancos/movimiento/<int:mov_pk>/ligar/", b.ligar, name="banco_ligar"),
    path("<str:periodo>/bancos/aclaracion/<int:acl_id>/por-identificar/", b.por_identificar, name="banco_por_identificar"),
    path("<str:periodo>/bancos/rectificacion/<int:rect_id>/", b.rectificacion, name="banco_rectificacion"),
    path("<str:periodo>/bancos/rectificacion/<int:rect_id>/aprobar/", b.rectificacion_aprobar, name="banco_rectificacion_aprobar"),
    path("<str:periodo>/bancos/<int:cb_id>/", b.cuenta, name="banco_cuenta"),
    path("<str:periodo>/bancos/<int:cb_id>/importar/", b.importar, name="banco_importar"),
    path("<str:periodo>/bancos/<int:cb_id>/layout/", b.importar_layout, name="banco_layout"),
    path("<str:periodo>/bancos/<int:cb_id>/plantilla.csv", b.plantilla, name="banco_plantilla"),
    path("<str:periodo>/bancos/<int:cb_id>/cheque/", b.cheque, name="banco_cheque"),
    path("<str:periodo>/bancos/<int:cb_id>/conciliacion/", b.conciliacion, name="banco_conciliacion"),
    path("<str:periodo>/bancos/<int:cb_id>/conciliacion/revisar/", b.conciliacion_revisar, name="banco_conciliacion_revisar"),
    # F01 · M05 diario
    path("<str:periodo>/polizas/", n.polizas, name="polizas"),
    path("<str:periodo>/polizas/nueva/", n.poliza_nueva, name="poliza_nueva"),
    path("<str:periodo>/polizas/validar/", n.poliza_validar, name="poliza_validar"),
    path("<str:periodo>/polizas/<int:poliza_id>/", n.poliza, name="poliza"),
    path("<str:periodo>/polizas/<int:poliza_id>/contrapartida/", n.poliza_contrapartida, name="poliza_contrapartida"),
    # F01 · M11 auxiliares y balanza
    path("<str:periodo>/auxiliares/", n.mayor, name="mayor"),
    path("<str:periodo>/balanza/", n.balanza, name="balanza"),
    path("<str:periodo>/balanza/exportar.csv", n.exportar_balanza, name="exportar_balanza"),
]
