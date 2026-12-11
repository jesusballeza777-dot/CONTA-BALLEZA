from django.urls import path

from . import views

app_name = "libro"
urlpatterns = [
    path("", views.inicio_empresa, name="inicio_empresa"),
    path("<str:periodo>/", views.inicio, name="inicio"),
    path("<str:periodo>/originales/", views.originales, name="originales"),
    path("<str:periodo>/originales/exportar.csv", views.exportar_originales, name="exportar_originales"),
    path("<str:periodo>/buscar/", views.buscar, name="buscar"),
    path("<str:periodo>/bitacora/", views.bitacora, name="bitacora"),
]
