"""F12 · Lo que se exporta de CONTPAQi, sintético, para pruebas y demostraciones (M17 · A27 · A52 · V-40).

`exportado()` arma la balanza y la relación de partidas abiertas al corte de la apertura; `balanza_contpaqi()` y
`documentos_contpaqi()` arman el cierre de un mes «como saldría de CONTPAQi»: parten del cierre liberado del sistema y
le aplican los cambios que se quieran simular (un gasto de más, un documento que allá ya se cobró). Datos sintéticos.
"""
from datetime import date, timedelta
from decimal import Decimal as D

from . import cierre, consultas, paralelo
from .sintetico import uuid_sintetico

RCN, TEC = "RCN1905153K7", "TEC2103087Q2"


def rfc_n(letra, i):
    """RFC sintético de persona moral: CAA200101AB0, CAB200101AB1…"""
    return f"{letra}{chr(65 + i // 26)}{chr(65 + i % 26)}200101AB{i % 10}"


def exportado(n_cxc=3, n_cxp=2, clientes=1, proveedores=1, banco="50000.00", sin_uuid=(), cada=7, descuadre="0.00", moneda=None):
    """Lo que se exporta de CONTPAQi al corte: balanza y relación de partidas abiertas. Devuelve (balanza, partidas, datos).

    Cada partida es 1,000 + i de base con IVA al 16 %; una de cada `cada` trae la mitad cobrada (saldo e IVA pendiente a la
    mitad). El primer cliente es RCN y el primer proveedor TEC, que ya existen; los demás nacen con la apertura.
    """
    filas, suma = [], {"CXC": D(0), "CXP": D(0), "IVA_CXC": D(0), "IVA_CXP": D(0)}
    uuids, folios = [], []
    for i in range(n_cxc + n_cxp):
        es_cxc = i < n_cxc
        k = i if es_cxc else i - n_cxc
        t = k % (clientes if es_cxc else proveedores)
        if es_cxc:
            rfc, nombre = (RCN, "Refacciones del Centro") if t == 0 else (rfc_n("C", t), f"Cliente migrado {t:02d}")
        else:
            rfc, nombre = (TEC, "Tecnología Empresarial") if t == 0 else (rfc_n("P", t), f"Proveedor migrado {t:02d}")
        base = D(1000 + i)
        total, iva = base * D("1.16"), base * D("0.16")
        saldo, iva_p = (total / 2, iva / 2) if cada and i % cada == cada - 1 else (total, iva)
        folio = f"A-{1000 + i}" if es_cxc else f"F-{2000 + i}"
        uuid = "" if folio in sin_uuid else str(uuid_sintetico(f"MIG/{folio}"))
        fecha = date(2026, 9 + i % 3, 1 + i % 28)
        filas.append(["cliente" if es_cxc else "proveedor", rfc, nombre, folio, uuid, fecha.isoformat(), (fecha + timedelta(days=30)).isoformat(),
                      f"{total:.2f}", f"{saldo:.2f}", f"{iva:.2f}", f"{iva_p:.2f}", "PPD"] + ([moneda] if moneda else []))
        suma["CXC" if es_cxc else "CXP"] += saldo
        suma["IVA_CXC" if es_cxc else "IVA_CXP"] += iva_p
        folios.append(folio)
        if uuid:
            uuids.append(uuid)
    cab = "tipo,rfc,nombre,folio,uuid,fecha,vence,total,saldo,iva,iva pendiente,metodo" + (",moneda" if moneda else "")
    partidas = ("\r\n".join([cab] + [",".join(f) for f in filas]) + "\r\n").encode("utf8")
    control = suma["CXC"] + D(descuadre)
    capital = D(banco) + control + suma["IVA_CXP"] - suma["CXP"] - suma["IVA_CXC"]
    balanza = ("\r\n".join([
        "cuenta,nombre,saldo deudor,saldo acreedor",
        f"102,Bancos,{D(banco):.2f},",
        f"102-01-001,Banco MXN 1,{D(banco):.2f},",
        f"105-01-000,Clientes nacionales,{control:.2f},",
        f"119-01-000,IVA pendiente de pago,{suma['IVA_CXP']:.2f},",
        f"201-01-000,Proveedores nacionales,,{suma['CXP']:.2f}",
        f"209-01-000,IVA trasladado no cobrado,,{suma['IVA_CXC']:.2f}",
        f"301-01-000,Capital social,,{capital:.2f}"]) + "\r\n").encode("utf8")
    return balanza, partidas, dict(suma, uuids=uuids, folios=folios, capital=capital, banco=D(banco))


def balanza_contpaqi(periodo, cambios=None):
    """La balanza del mes como saldría de CONTPAQi: la del cierre del sistema, con los `cambios` {cuenta: importe} que se
    quieran simular. Se llama dentro del contexto."""
    saldos = paralelo._saldos_sistema(cierre.vigente(periodo))
    for cuenta, delta in (cambios or {}).items():
        saldos[cuenta] = saldos.get(cuenta, D(0)) + D(delta)
    filas = ["cuenta,nombre,saldo"] + [f"{c},Cuenta {c},{s:.2f}" for c, s in sorted(saldos.items())]
    return ("\r\n".join(filas) + "\r\n").encode("utf8")


def documentos_contpaqi(periodo, sin=(), cambios=None):
    """Los documentos abiertos al cierre como saldrían de CONTPAQi (sin los folios de `sin`; con `cambios` {folio: saldo})."""
    filas = ["tipo,rfc,nombre,folio,uuid,saldo"]
    for d in paralelo._documentos_sistema(consultas.limites(periodo)[1]).values():
        if d["folio"] in sin:
            continue
        saldo = D((cambios or {}).get(d["folio"], d["saldo"]))
        filas.append(f"{d['tipo']},{d['rfc']},{d['nombre']},{d['folio']},{d['uuid'] or ''},{saldo:.2f}")
    return ("\r\n".join(filas) + "\r\n").encode("utf8")
