"""Instancias estáticas (Regular y Bold) de la Manrope del sistema para los rótulos del video.

libass no elige bien el peso de una fuente variable; aquí se fijan dos pesos con fontTools.
Uso:  <python con fonttools y brotli> fuentes.py <trabajo>/fuentes
La Manrope se distribuye con la licencia SIL OFL (despacho/static/despacho/fuentes/OFL.txt); se renombra «CC Manrope»
como pide la OFL para una versión modificada.
"""
import shutil
import sys
from pathlib import Path

from fontTools.ttLib import TTFont
from fontTools.varLib import instancer

ORIGEN = Path(__file__).resolve().parents[3] / "despacho" / "static" / "despacho" / "fuentes"


def main():
    sal = Path(sys.argv[1])
    sal.mkdir(parents=True, exist_ok=True)
    for peso, estilo in [(500, "Regular"), (800, "Bold")]:
        f = TTFont(ORIGEN / "manrope-latin.woff2")
        f.flavor = None
        g = instancer.instantiateVariableFont(f, {"wght": peso})
        for r in g["name"].names:
            if r.nameID in (1, 16):
                r.string = "CC Manrope"
            elif r.nameID in (2, 17):
                r.string = estilo
            elif r.nameID == 4:
                r.string = f"CC Manrope {estilo}"
            elif r.nameID == 6:
                r.string = f"CCManrope-{estilo}"
        g["OS/2"].usWeightClass = 700 if estilo == "Bold" else 400
        if estilo == "Bold":
            g["OS/2"].fsSelection = (g["OS/2"].fsSelection | 0x20) & ~0x40
            g["head"].macStyle |= 1
        g.save(sal / f"CCManrope-{estilo}.ttf")
    shutil.copy(ORIGEN / "OFL.txt", sal / "OFL.txt")
    print("listo:", sorted(p.name for p in sal.iterdir()))


if __name__ == "__main__":
    main()
