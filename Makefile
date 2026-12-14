PY ?= python3
.PHONY: setup migrate test demo-f00 demo-f01 demo-f01v demo-f02 demo-f03 demo-f03a demo-f04 demo-f04fx demo-f05 demo-f06 demo-f06a demo-f07 demo-f08 demo-f09 demo-f10 demo-f11 demo-f12 demo-f13 demo-f14 demo-f15 demo-f16 worker run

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

demo-f02:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f02

demo-f03:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f03

demo-f03a:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f03a

demo-f04:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f04

demo-f04fx:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f04fx

demo-f05:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f05

demo-f06:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f06

demo-f06a:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f06a

demo-f07:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f07

demo-f08:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f08

demo-f09:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f09

demo-f10:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f10

demo-f11:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f11

demo-f12:
	$(PY) manage.py migrate --verbosity 0
	$(PY) manage.py demo_f12

demo-f13:
	$(PY) manage.py migrate --verbosity 0
	DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=simulado $(PY) manage.py demo_f13

demo-f14:
	$(PY) manage.py migrate --verbosity 0
	DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=simulado $(PY) manage.py demo_f14

demo-f15:
	$(PY) manage.py migrate --verbosity 0
	DESPACHO_HOY=2027-02-05 DESPACHO_IA_PROVEEDOR=simulado $(PY) manage.py demo_f15

demo-f16:
	$(PY) manage.py migrate --verbosity 0
	DESPACHO_HOY=2027-02-05 $(PY) manage.py demo_f16

worker:
	DESPACHO_COLA=procrastinate $(PY) manage.py procrastinate worker

run:
	$(PY) manage.py runserver 127.0.0.1:8000
