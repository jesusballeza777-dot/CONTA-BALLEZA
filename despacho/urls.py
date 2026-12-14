from django.contrib.auth import views as auth_views
from django.urls import path

from . import views

urlpatterns = [
    path("", views.portafolio, name="portafolio"),
    path("entrar/", auth_views.LoginView.as_view(template_name="despacho/entrar.html"), name="entrar"),
    path("salir/", auth_views.LogoutView.as_view(next_page="entrar"), name="salir"),
    path("despacho/empresas/nueva/", views.nueva_empresa, name="nueva_empresa"),
    path("despacho/empresas/<str:rfc>/confirmar/", views.confirmar, name="confirmar_perfil"),
    path("despacho/empresas/<str:rfc>/dueno/", views.acceso_dueno, name="acceso_dueno"),
    path("despacho/mi-dia/", views.mi_dia, name="mi_dia"),
    path("despacho/ia/", views.interruptor_ia, name="interruptor_ia"),
    path("despacho/capacidades/", views.capacidades_vista, name="capacidades"),
    path("despacho/tareas/", views.tareas_vista, name="tareas"),
    path("despacho/respaldos/", views.respaldos, name="respaldos"),
    path("despacho/respaldos/<str:nombre>/descargar/", views.descargar_respaldo, name="descargar_respaldo"),
]
