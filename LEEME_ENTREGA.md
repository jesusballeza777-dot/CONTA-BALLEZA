# CONTA-BALLEZA · Entrega compacta del 13 de diciembre de 2026

La raíz contiene el proyecto completo con el rediseño aplicado. El parche se incluye para consultar los cambios. No vuelvas a aplicarlo sobre esta versión.

Esta edición conserva todo el software y las pruebas, los informes de mejoras y de simulación, los registros contables y el Plan Maestro. Las 126 capturas sueltas y el PDF comparativo están en Balleza-Visual.zip. Ese complemento solo hace falta para consultar las galerías originales, regenerar el informe ilustrado o reconstruir la entrega completa. Para restaurarla, extrae los dos ZIP en la misma ubicación, primero el compacto y después el visual, y acepta reemplazar los archivos de documentación y el manifiesto. Usa una carpeta nueva para preservar tus ediciones.

## Revisión sin instalar

- [Informe de mejoras M01–M08](docs/entrega/Informe_mejoras_M01-M08.md): las ocho fichas ya están implementadas en esta versión. Resume el problema, la solución, los archivos y la prueba de cada una, la evidencia por versión, cómo revertir y los límites. El experimento de navegación queda pendiente de una prueba con personas.
- [Mejoras y soluciones](docs/entrega/CONTA-BALLEZA_Mejoras_y_soluciones.pdf) reúne los ocho hallazgos de la simulación y una hipótesis de navegación para evaluar. El índice lleva a cada ficha.
- El [índice de pantallas](docs/ui-ux/capturas/index.html) resume el rediseño ya realizado. La [regresión](docs/ui-ux/qa-regresion.md) documenta las pruebas ejecutadas durante su desarrollo.
- [Simulación interactiva](docs/entrega/Simulacion/index.html) e [informe del cierre](docs/entrega/Simulacion/Informe_simulacion.pdf) documentan el caso de diciembre de 2026. Extrae el ZIP completo antes de abrir los enlaces. Los archivos de entrada, reportes y datos de auditoría son sintéticos y carecen de validez fiscal.
- La [guía](docs/entrega/Simulacion/Guia.md) describe el recorrido manual. Las [fuentes de laboratorio](docs/entrega/laboratorio/Fuentes_simulacion.md) documentan la automatización usada durante la prueba.

## Instalación y comprobaciones

Sigue el [README](README.md) para preparar Python 3.12 o superior y PostgreSQL 16 en desarrollo. En un entorno virtual con una base independiente configurada, ejecuta desde esta carpeta:

```sh
make setup
python manage.py check
make test
make run
```

Las demostraciones reinician datos. Usa exclusivamente bases y directorios de prueba aislados. La entrega excluye bases activas, entornos virtuales y secretos del entorno.

Para verificar la copia recién extraída sin iniciar PostgreSQL, instala las dependencias de requirements.txt en un entorno virtual y ejecuta `python docs/entrega/herramientas/verificar.py`. El script coteja los archivos con MANIFIESTO.sha256, comprueba los dos cierres y revisa los reportes, acuses y XML de prueba. El manifiesto excluye su propio archivo. Si modificas o regeneras archivos, sus huellas pueden cambiar.

El generador del informe de mejoras es `docs/entrega/herramientas/mejoras.py`. Requiere las fuentes DejaVuSans.ttf y DejaVuSans-Bold.ttf. Define DEJAVU_DIR si están fuera de /usr/share/fonts/truetype/dejavu. Ejecútalo en una copia para conservar el PDF original.
