import os
"""Ejecuta todo el laboratorio V6 y escribe resultados, fixtures y el registro de comprobaciones."""
import sys, json, csv, os
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import motor, casos1, casos2
A = os.path.join(os.path.dirname(os.path.abspath(__file__)), "salida")
casos1.mx01(); casos1.usd01(); casos1.dicv4(); casos1.n2(); casos2.p1(); casos2.p2(); casos2.p3(); casos2.genvol(A + "/casos/GEN-VOL")
os.makedirs(A + "/casos", exist_ok=True); os.makedirs(A, exist_ok=True)
with open(A + "/registro_comprobaciones.csv", "w", newline="", encoding="utf8") as f:
    w = csv.DictWriter(f, fieldnames=["n", "caso", "descripcion", "esperado", "obtenido", "estado"]); w.writeheader(); w.writerows(motor.CHK)
por = {}
for c in motor.CHK:
    a = por.setdefault(c["caso"], [0, 0]); a[0] += 1; a[1] += c["estado"] == "OK"
casos1.OUT["chk"] = dict(total=len(motor.CHK), ok=sum(c["estado"] == "OK" for c in motor.CHK), por=por, filas=motor.CHK)
json.dump(casos1.OUT, open(A + "/lab.json", "w", encoding="utf8"), ensure_ascii=False)
print("comprobaciones:", len(motor.CHK), "OK:", casos1.OUT["chk"]["ok"], por)
for c in motor.CHK:
    if c["estado"] != "OK": print("DIF", c)
print(json.dumps(casos1.OUT["genvol"]["resumen"], ensure_ascii=False)); print(casos1.OUT["genvol"]["control"])
