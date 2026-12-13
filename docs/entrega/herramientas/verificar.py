"""Comprueba la entrega y el caso contable archivado sin abrir la base de datos."""
import hashlib
import json
import os
import sys
from decimal import Decimal as D
from pathlib import Path

sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[3]
CASE = Path(__file__).resolve().parents[1] / "Simulacion"
sys.path.insert(0, str(ROOT))


def verificar(ok, motivo):
    if not ok:
        raise ValueError(motivo)


def leer(archivo):
    return json.loads((CASE / archivo).read_text(encoding="utf-8"))


def revisar_archivos():
    lineas = (ROOT / "MANIFIESTO.sha256").read_text(encoding="utf-8").splitlines()
    for linea in lineas:
        sha, nombre = linea.split("  ", 1)
        archivo = (ROOT / nombre).resolve()
        verificar(archivo.is_relative_to(ROOT), nombre)
        verificar(hashlib.sha256(archivo.read_bytes()).hexdigest() == sha, nombre)
    print(f"{len(lineas)} archivos coinciden con el manifiesto.")


def revisar_simulacion():
    import django
    import openpyxl
    from lxml import etree
    from pypdf import PdfReader

    os.environ["DJANGO_SETTINGS_MODULE"] = "config.settings"
    django.setup()
    from libro import electronica

    log = [json.loads(line) for line in (CASE / "sesion.jsonl").read_text(encoding="utf-8").splitlines()]
    inicial, publicada, final = [leer(f"auditoria-{v}.json") for v in ("v1", "v2-publicado", "final")]
    verificar(inicial["diario"] == final["diario"][:-1] and len(final["diario"]) == 31, "Diario")
    verificar(inicial["cierres"][0]["cifras"] == final["cierres"][0]["cifras"], "Cierre inicial")
    verificar(len(final["cierres"]) == 2, "Versiones")
    for v, cierre in enumerate(final["cierres"], 1):
        cifras = cierre["cifras"]
        verificar(D(cifras["activo"]) == D(cifras["pasivo"]) + D(cifras["capital"]), f"Balance v{v}")
        controles = final["paquetes"][v-1]["verificacion"]
        verificar(controles and all(item[1] for item in controles), f"Paquete v{v}")
        pdf = PdfReader(CASE / f"estados-v{v}.pdf")
        texto = " ".join(" ".join(p.extract_text() for p in pdf.pages).split())
        for valor in (f"Paquete v{v} · estados v{v} · cierre v{v}", f"{D(cifras['resultado']):,.2f}",
                      f"{D(cifras['por_pagar']):,.2f}"):
            verificar(valor in texto, f"PDF v{v}, {valor}")
        libro = openpyxl.load_workbook(CASE / f"estados-v{v}.xlsx", read_only=True, data_only=True)
        try:
            for hoja, columna, nombre in [(0, -1, "por_cobrar"), (1, 7, "por_pagar")]:
                fila = next(r for r in libro.worksheets[hoja].values if r[0] == "Total")
                verificar(D(str(fila[columna])) == D(cifras[nombre]), f"XLSX v{v}, {nombre}")
        finally:
            libro.close()
        print(f"Cierre v{v} verificado. Resultado {cifras['resultado']} MXN.")
    verificar(publicada["entregas"][1]["recibida_en"] is None, "Acuse antes de recepción")
    verificar(all(x["acuse_por"] == "dueno_cumbres" for x in final["entregas"]), "Acuses")
    verificar(not any(x[0] in ("externo", "error") for x in log), "Sesión")
    verificar(sum(x[0] == "decision" for x in log) == 22, "Decisiones")
    archivos = []
    for evento in log:
        if evento[0] != "archivo":
            continue
        nombre = evento[3]
        ruta = CASE / (evento[2] + Path(nombre).suffix)
        verificar(ruta.resolve().parent == CASE, nombre)
        huella = hashlib.sha256(ruta.read_bytes()).hexdigest()
        verificar(huella == evento[4], nombre)
        archivos.append(dict(archivo=ruta.name, nombre_en_aplicacion=nombre, sha256=huella))
    verificar(len(archivos) == 8 and archivos == leer("descargas.json"), "Descargas")
    xmls = {}
    for tipo, sufijo in [("catalogo", "CT"), ("balanza", "BN")]:
        xml = (CASE / f"MIC180522AB3202612{sufijo}.xml").read_bytes()
        verificar(not electronica.validar(tipo, xml), tipo)
        raiz = etree.fromstring(xml, parser=etree.XMLParser(resolve_entities=False, no_network=True))
        verificar([raiz.get(k) for k in ("RFC", "Anio", "Mes")] == ["MIC180522AB3", "2026", "12"], tipo)
        xmls[tipo] = raiz
    padres = {n.get("SubCtaDe") for n in xmls["catalogo"]}
    detalle = [n for n in xmls["balanza"] if n.get("NumCta") not in padres]
    for columna in ("Debe", "Haber"):
        total = sum(D(n.get(columna)) for n in detalle)
        verificar(total == D("181397.04"), columna)
        print(columna, total, "MXN")
    print("Sesión, acuses, ocho descargas y dos XML verificados.")


if __name__ == "__main__":
    revisar_archivos()
    revisar_simulacion()
