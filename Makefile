PY ?= python3
.PHONY: setup migrate test demo-f00 demo-f01 demo-f01v run

setup:
	$(PY) -m pip install -r requirements.txt
	$(PY) manage.py migrate
	$(PY) manage.py migrar_empresas

migrate:
	$(PY) manage.py migrate
	$(PY) manage.py migrar_empresas

test:
	$(PY) manage.py test despacho libro

demo-f00:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f00

demo-f01:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f01

demo-f01v:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f01v

run:
	$(PY) manage.py runserver 127.0.0.1:8000
