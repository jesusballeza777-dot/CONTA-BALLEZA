"""CONT CAPITAL · la identidad del sistema en un solo lugar: nombre, lema y los colores de los reportes.

Es sólo presentación: ningún cálculo, regla, cifra ni huella depende de este módulo. Los colores son los mismos de
`despacho/static/despacho/app.css` (azul medianoche para el marco, verde capital para lo que cuadra y oro para la firma).
"""
NOMBRE = "CONT CAPITAL"
DESCRIPCION = "Sistema contable del despacho"
LEMA = "Contabilidad en orden. Decisiones con certeza."

# Colores (hex sin «#» para Excel; con «#» para PDF y pantalla).
TINTA = "#0B1F33"          # azul medianoche: encabezados y títulos
TEXTO = "#102A3C"          # texto de las cifras
TENUE = "#52677A"          # etiquetas y notas
VERDE = "#0E6E5C"          # verde capital: totales y «Cuadra»
VERDE_SUAVE = "#E6F4EF"
ORO = "#C9A24D"            # firma de la marca (nunca un estado)
ROJO = "#A12B2B"           # «NO CUADRA»
LINEA = "#DCE3EA"
FONDO = "#EEF2F6"          # columna de etiquetas
CEBRA = "#F7F9FB"


def sin_gato(color):
    return color.lstrip("#").upper()
