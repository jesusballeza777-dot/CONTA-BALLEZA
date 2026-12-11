"""F03.2 · Confianza N2: de semáforo a orden de revisión (biblia §4.3, DEC-33, HZ-13).

La confianza ORDENA la cola; nunca autoriza. Con k aciertos en n casos:

    estimación de la V4 (Laplace)        (k + 1) / (n + 2)
    cifra prudente de la V6              límite inferior del intervalo de Wilson al 95 %
    exposición                           (1 − estimación) × importe

La cola se ordena por la exposición calculada con el límite inferior: lo que más puede costar si la propuesta
está mal se revisa primero. Aun con 300 aciertos de 300 cada póliza se valida una por una.

Todo se calcula con `Decimal`: la exposición es dinero.
"""
from decimal import ROUND_HALF_UP, Decimal, localcontext

Z_95 = Decimal("1.96")                 # cuantil de la normal para el intervalo de Wilson al 95 % (el del laboratorio)
CENT = Decimal("0.01")
DIEZMIL = Decimal("0.0001")
CERO = Decimal("0")
UNO = Decimal("1")

# Lectura para la persona (tabla 4.3). Es una etiqueta de orden: ningún nivel valida solo.
LECTURAS = ((Decimal("0.95"), "fuerte", "Evidencia fuerte: al final de la cola"),
            (Decimal("0.80"), "media", "Evidencia media"),
            (CERO, "debil", "Evidencia débil: revisar primero"))


def laplace(k, n):
    """(k + 1) / (n + 2): la estimación de la V4. 14 de 15 → 0.8824."""
    _validar(k, n)
    return Decimal(k + 1) / Decimal(n + 2)


def wilson_inferior(k, n, z=Z_95):
    """Límite inferior del intervalo de Wilson. 14 de 15 → 0.7018. Sin casos (n = 0) no hay evidencia: 0."""
    _validar(k, n)
    if n == 0:
        return CERO
    with localcontext() as ctx:
        ctx.prec = 40
        k, n = Decimal(k), Decimal(n)
        p = k / n
        z2 = z * z
        raiz = (p * (UNO - p) / n + z2 / (4 * n * n)).sqrt()
        valor = (p + z2 / (2 * n) - z * raiz) / (UNO + z2 / n)
    return max(CERO, min(UNO, +valor))


def exposicion(importe, estimacion):
    """(1 − estimación) × importe, al centavo. $50,000 con 14 de 15: 14,908.54 (Wilson) o 5,882.35 (Laplace)."""
    return (Decimal(importe) * (UNO - Decimal(estimacion))).quantize(CENT, ROUND_HALF_UP)


def cuatro(x):
    return Decimal(x).quantize(DIEZMIL, ROUND_HALF_UP)


def lectura(limite_inferior):
    """(clave, texto) de la tabla 4.3 para un límite inferior."""
    for desde, clave, texto in LECTURAS:
        if Decimal(limite_inferior) >= desde:
            return clave, texto
    return LECTURAS[-1][1:]


def _validar(k, n):
    if not (isinstance(k, int) and isinstance(n, int)) or k < 0 or n < 0 or k > n:
        raise ValueError(f"Historial inválido: {k} de {n}.")


def tabla(importe=Decimal("50000"), historiales=((3, 3), (5, 5), (14, 15), (29, 30), (59, 60), (119, 120), (300, 300))):
    """La tabla 4.3 completa: (k, n, Laplace, Wilson, exposición con Wilson, lectura)."""
    filas = []
    for k, n in historiales:
        w = wilson_inferior(k, n)
        filas.append(dict(k=k, n=n, laplace=cuatro(laplace(k, n)), wilson=cuatro(w), exposicion=exposicion(importe, w),
                          exposicion_laplace=exposicion(importe, laplace(k, n)), lectura=lectura(w)[1]))
    return filas
