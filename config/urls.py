from django.urls import include, path

urlpatterns = [
    path("", include("despacho.urls")),
    path("e/<str:rfc>/", include("libro.urls")),
]
