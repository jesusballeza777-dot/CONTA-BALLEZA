# Montaje del video de capacitación

Scripts para volver a grabar y montar `../CONTA-BALLEZA_Capacitacion_Operativa.mp4` con la interfaz real del sistema.
Estos archivos no forman parte de la aplicación: no importan nada de `despacho/` ni de `libro/` salvo los dos scripts
de preparación, que corren dentro de `manage.py shell` contra una base desechable.

| Archivo | Qué hace |
|---|---|
| `preparar_mx01.py` | Deja Servicios Norte (SNO2001019X1) al 08/12/2026 listo para la toma y escribe los insumos sintéticos en `insumos/`. Se niega si la base no empieza con `grab_`. |
| `preparar_cumbres.py` | Deja Mantenimiento Industrial Cumbres (MIC180522AB3) con diciembre V4 capturado, IA apagada y el acceso del dueño. Misma protección. |
| `guion.py` → `guion.json` | Escenas, tiempos, subtítulos, quién actúa en cada tiempo y rótulos. |
| `voz.py` | Lectura fonética (importes, folios, siglas) y síntesis local con Piper `es_MX-claude-high`. |
| `grabar.js` | Recorre las pantallas con Playwright, una pestaña por usuario, y guarda los cuadros del screencast con su hora. |
| `fuentes.py` | Pesos estáticos de la Manrope del sistema (OFL) para los rótulos. |
| `montar.py` | Arma MP4 (H.264 1920×1080 30 fps + AAC), SRT y `marcas.json`. |

## Reproducir

```bash
# 0. Dos instancias locales con bases y carpetas desechables (nunca producción)
createdb grab_main; createdb grab_cierre     # con el rol del proyecto
G=$TRABAJO/grab
DB_NAME=grab_main  ORIGINALES_DIR=$G/main/o  RESPALDOS_DIR=$G/main/r  python manage.py migrate
DB_NAME=grab_cierre ORIGINALES_DIR=$G/cierre/o RESPALDOS_DIR=$G/cierre/r python manage.py migrate
DB_NAME=grab_main  ORIGINALES_DIR=$G/main/o  RESPALDOS_DIR=$G/main/r  DESPACHO_HOY=2026-12-08 python manage.py runserver 127.0.0.1:8101 --noreload &
DB_NAME=grab_cierre ORIGINALES_DIR=$G/cierre/o RESPALDOS_DIR=$G/cierre/r DESPACHO_HOY=2027-01-15 DESPACHO_IA_PROVEEDOR=simulado python manage.py runserver 127.0.0.1:8102 --noreload &

# 1. Estado de arranque (las demos reinician sus datos: comprueba DB_NAME antes)
DB_NAME=grab_main ... python manage.py shell -c "exec(open('artifacts/capacitacion/montaje/preparar_mx01.py').read())"
DB_NAME=grab_cierre ... python manage.py shell -c "exec(open('artifacts/capacitacion/montaje/preparar_cumbres.py').read())"

# 2. Voz (venv aparte con piper-tts; voz es_MX-claude-high de los modelos Piper)
python3 guion.py
$VENV/bin/python voz.py --modelo es_MX-claude-high.onnx --salida $TRABAJO/audio --escala 0.88
$VENV/bin/python fuentes.py $TRABAJO/fuentes        # requiere fonttools y brotli

# 3. Ensayo (opcional; modifica las bases: repite el paso 1 después) y grabación
NODE_PATH=$(npm root -g) node grabar.js $TRABAJO --ensayo
NODE_PATH=$(npm root -g) node grabar.js $TRABAJO

# 4. Montaje
python3 montar.py $TRABAJO ..
```

`$TRABAJO` guarda los intermedios (cuadros, audio, clips): no van al repositorio.
