"""Narración: convierte cada subtítulo a lectura fonética y lo sintetiza con Piper (voz es_MX, local, sin red).

Uso:  <venv con piper-tts>/python voz.py --modelo es_MX-claude-high.onnx --salida <trabajo>/audio [--solo-texto]
Escribe <salida>/<id>.wav y <salida>/duraciones.json. Con --solo-texto imprime la lectura fonética y los fonemas para
revisarlos (no hay que escuchar: espeak-ng da los fonemas que la voz pronunciará).
"""
import argparse
import json
import re
import wave
from pathlib import Path

AQUI = Path(__file__).parent

UNIDADES = "cero uno dos tres cuatro cinco seis siete ocho nueve diez once doce trece catorce quince dieciséis diecisiete " \
           "dieciocho diecinueve veinte veintiuno veintidós veintitrés veinticuatro veinticinco veintiséis veintisiete " \
           "veintiocho veintinueve".split()
DECENAS = {30: "treinta", 40: "cuarenta", 50: "cincuenta", 60: "sesenta", 70: "setenta", 80: "ochenta", 90: "noventa"}
CENTENAS = {100: "ciento", 200: "doscientos", 300: "trescientos", 400: "cuatrocientos", 500: "quinientos",
            600: "seiscientos", 700: "setecientos", 800: "ochocientos", 900: "novecientos"}
MESES = "enero febrero marzo abril mayo junio julio agosto septiembre octubre noviembre diciembre".split()
LETRAS = dict(A="a", B="be", C="ce", D="de", E="e", F="efe", G="ge", H="hache", I="i", J="jota", K="ka", L="ele", M="eme",
              N="ene", O="o", P="pe", Q="cu", R="erre", S="ese", T="te", U="u", V="ve", W="doble ve", X="equis", Y="ye", Z="zeta")


def _menor_mil(n):
    if n < 30:
        return UNIDADES[n]
    if n < 100:
        d, u = divmod(n, 10)
        return DECENAS[d * 10] + ("" if u == 0 else " y " + UNIDADES[u])
    if n == 100:
        return "cien"
    c, r = divmod(n, 100)
    return CENTENAS[c * 100] + ("" if r == 0 else " " + _menor_mil(r))


def numero(n):
    if n < 1000:
        return _menor_mil(n)
    if n < 1_000_000:
        m, r = divmod(n, 1000)
        txt = "mil" if m == 1 else _menor_mil(m).replace("uno", "un").replace("veintiun", "veintiún") + " mil"
        return txt + ("" if r == 0 else " " + _menor_mil(r))
    mm, r = divmod(n, 1_000_000)
    txt = "un millón" if mm == 1 else numero(mm) + " millones"
    return txt + ("" if r == 0 else " " + numero(r))


def importe(m):
    entero, cent = m.group(1).replace(",", ""), int(m.group(2))
    e = int(entero)
    txt = numero(e).replace("uno", "un") + (" peso" if e == 1 else " pesos")
    return txt + ("" if cent == 0 else f" con {numero(cent)} centavos")


def folio(m):
    letras = " ".join(LETRAS[c] for c in m.group(1))
    d = m.group(2)
    cifras = " ".join(UNIDADES[int(x)] for x in d) if d.startswith("0") or len(d) > 3 else numero(int(d))
    return letras + " " + cifras


REEMPLAZOS = [
    ("«", ""), ("»", ""), ("¿", ""),
    ("D+1", "de más uno"),
    ("Alt+V", "alt más ve"), ("Alt+E", "alt más e"), ("Alt+A", "alt más a"),
    ("6:00", "seis de la mañana"),
    ("UUID", "u u i de"), ("ISR", "i ese erre"), ("SASB", "ese a ese be"), ("BBVA", "be be uve a"),
    ("IA", "i a"), ("layout", "léiaut"), ("REP", "rep"),
]


def fonetica(t):
    t = re.sub(r"\$([\d,]+)\.(\d\d)", importe, t)
    t = re.sub(r"\b([A-Z]{1,3})-(\d{2,4})\b", folio, t)
    for a, b in REEMPLAZOS:
        t = re.sub(r"(?<![A-Za-zÁÉÍÓÚáéíóúñ])" + re.escape(a) + r"(?![A-Za-zÁÉÍÓÚáéíóúñ])", b, t) if a[0].isalnum() else t.replace(a, b)
    t = re.sub(r"\bterminación (\d)(\d)(\d)(\d)\b", lambda m: "terminación " + " ".join(UNIDADES[int(x)] for x in m.groups()), t)
    t = re.sub(r"\b(\d{1,2}) de (enero|febrero|marzo|abril|mayo|junio|julio|agosto|septiembre|octubre|noviembre|diciembre)\b",
               lambda m: numero(int(m.group(1))).replace("uno", "primero" if m.group(1) == "1" else "uno") + " de " + m.group(2), t)
    t = re.sub(r"\b(20\d\d)\b", lambda m: numero(int(m.group(1))), t)
    t = re.sub(r"\b(\d+)\b", lambda m: numero(int(m.group(1))), t)
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--modelo", required=True)
    ap.add_argument("--salida", required=True)
    ap.add_argument("--solo-texto", action="store_true")
    ap.add_argument("--escala", type=float, default=1.0, help="length_scale de Piper: >1 más lento")
    a = ap.parse_args()
    guion = json.loads((AQUI / "guion.json").read_text(encoding="utf-8"))
    from piper import PiperVoice, SynthesisConfig
    voz = PiperVoice.load(a.modelo)
    sal = Path(a.salida)
    sal.mkdir(parents=True, exist_ok=True)
    dur = {}
    for e in guion["escenas"]:
        for bt in e["beats"]:
            texto = bt.get("voz") or fonetica(bt["sub"])
            if a.solo_texto:
                print(f"[{bt['id']}] {texto}\n    /{' '.join(''.join(p) for p in voz.phonemize(texto))}/")
                continue
            ruta = sal / f"{bt['id']}.wav"
            with wave.open(str(ruta), "wb") as w:
                voz.synthesize_wav(texto, w, syn_config=SynthesisConfig(length_scale=a.escala))
            with wave.open(str(ruta)) as w:
                dur[bt["id"]] = round(w.getnframes() / w.getframerate(), 3)
            print(bt["id"], dur[bt["id"]], "s")
    if not a.solo_texto:
        (sal / "duraciones.json").write_text(json.dumps(dur, indent=1), encoding="utf-8")
        print("total narración:", round(sum(dur.values()), 1), "s")


if __name__ == "__main__":
    main()
