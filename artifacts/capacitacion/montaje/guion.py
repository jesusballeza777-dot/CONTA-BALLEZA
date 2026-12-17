"""Guion del video de capacitación de CONT CAPITAL (repositorio CONTA-BALLEZA).

Una escena = una toma con un usuario, una empresa y un periodo. Un tiempo («beat») = una frase narrada y la acción que
la acompaña en pantalla (la acción vive en grabar.js con el mismo id). El subtítulo se escribe con la grafía normal;
voz.py lo convierte a lectura fonética (importes, folios, siglas) para la voz es_MX.

Los textos describen lo que se comprobó en la aplicación con los permisos reales de cada rol (ensayo del 16/12/2026).
Salida: guion.json junto a este archivo.
"""
import json
from pathlib import Path

NORTE = dict(servidor="N", empresa="Servicios Norte, S.A. de C.V.", rfc="SNO2001019X1", periodo="Diciembre 2026", hoy="08/12/2026")
CUMBRES = dict(servidor="C", empresa="Mantenimiento Industrial Cumbres, S.A. de C.V.", rfc="MIC180522AB3", periodo="Diciembre 2026",
               hoy="15/01/2027")
TARJETA = dict(servidor="T", empresa="", rfc="", periodo="", hoy="")

CAPITULOS = {
    1: "Qué te ahorra",
    2: "Inicio del día y D+1",
    3: "Del XML a la póliza",
    4: "Banco, conciliación y cartera",
    5: "Cómo corre el sistema y la IA",
    6: "Revisión, fiscal, cierre y entrega",
    7: "La primera jornada",
}


def b(id, sub, actor="Sistema", **kw):
    return dict(id=id, sub=sub, actor=actor, **kw)


ESCENAS = [
    # ─────────────────────────────────────────────── 1 · Qué te ahorra
    dict(id="s01", cap=1, usuario=None, rol="", **TARJETA, beats=[
        b("s01_1", "Bienvenido a CONT CAPITAL, el sistema contable del despacho. En este video aprendes la rutina diaria del auxiliar, "
                   "de principio a fin, con la interfaz real y con datos de prueba."),
        b("s01_2", "¿Qué te ahorra? El sistema lee cada CFDI y prepara su póliza, importa el estado bancario, propone a qué factura se "
                   "aplica cada movimiento y te avisa lo que falta. Tú ya no capturas: revisas, decides y validas, una póliza a la vez."),
        b("s01_3", "Vamos a seguir un caso completo de Servicios Norte: la factura V-002 por $12,000.00, su cobro MB-01 por "
                   "$11,600.00 y el saldo de $400.00 que queda abierto."),
    ]),
    # ─────────────────────────────────────────────── 2 · Inicio del día y D+1
    dict(id="s02", cap=2, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s02_1", "Cada mañana procesas el día hábil anterior: eso es la rutina D+1. Hoy es 8 de diciembre de 2026 y trabajas lo "
                   "del día 7. Entra con tu usuario de auxiliar.", "Auxiliar"),
        b("s02_2", "El portafolio te muestra sólo las empresas que tienes asignadas. Cada empresa se abre en su propia dirección, "
                   "con su RFC y su periodo: así no mezclas datos de dos clientes.", "Sistema"),
        b("s02_3", "«Mi día» reúne lo pendiente y lo vencido de cada empresa a tu cargo. Hoy no hay nada vencido. "
                   "Abre Servicios Norte.", "Auxiliar"),
        b("s02_4", "Fíjate en la dirección y en el encabezado: la empresa, el RFC y el periodo, diciembre de 2026. La empresa sale de "
                   "la dirección, nunca de algo guardado en tu navegador.", "Sistema"),
    ]),
    dict(id="s03", cap=2, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s03_1", "Primer paso del día: la cobertura. Abre Facturas. Antes de revisar pólizas, comprueba que tienes todo lo que el "
                   "SAT dice que existe.", "Auxiliar"),
        b("s03_2", "Sube los metadatos del SAT de los CFDI emitidos del 1 al 7 de diciembre. Es el archivo de texto que se descarga "
                   "del portal del SAT; el sistema no entra al SAT por ti.", "Auxiliar"),
        b("s03_3", "El sistema cruza los metadatos contra lo registrado, día por día. El 3 de diciembre dice «Parcial: falta 1». "
                   "El SAT conoce una factura emitida que aquí todavía no está: la V-002.", "Sistema"),
        b("s03_4", "Fíjate en la diferencia: «sin movimientos» quiere decir que los metadatos confirman que ese día no hubo nada; "
                   "un día sin datos sería un pendiente. Lo que falta, se ve.", "Sistema"),
    ]),
    # ─────────────────────────────────────────────── 3 · Del XML a la póliza
    dict(id="s04", cap=3, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s04_1", "Sube el XML de la V-002. El sistema lo guarda como original con su huella, revisa el RFC y el UUID y prepara "
                   "la propuesta de póliza.", "Auxiliar"),
        b("s04_2", "Llegas a la bandeja «Por validar». La ficha muestra lo que dice el CFDI: subtotal $10,344.83, IVA $1,655.17 "
                   "y total $12,000.00, con método PPD, es decir, a plazo.", "Sistema"),
        b("s04_3", "Abajo está el asiento propuesto: cargo a Clientes, Operadora SASB, por $12,000.00; abono a Ventas por "
                   "$10,344.83 y al IVA trasladado no cobrado por $1,655.17. Como es a plazo, el IVA todavía no se cobra.", "Sistema"),
        b("s04_4", "Ahora una pausa importante. Esto es sólo una propuesta. Preparar no autoriza: mientras no la valides, la "
                   "balanza no cambia.", "Sistema", pausa=True),
        b("s04_5", "Compruébalo en la balanza: Clientes sigue en $12,000.00, que es sólo la V-001. La V-002 no está ahí.",
          "Auxiliar", pausa=True),
        b("s04_6", "Antes de validar, revisa: el cliente, las cuentas y que el importe coincida con el XML. En una venta las cuentas "
                   "salen de las cuentas de función que define el contador; por eso aquí el botón de editar está apagado. En una "
                   "compra sí puedes corregir la cuenta.", "Auxiliar"),
        b("s04_7", "Si algo no cuadra, no valides: pide una aclaración. La propuesta se queda detenida hasta que alguien responda.",
          "Auxiliar"),
        b("s04_8", "Todo cuadra. Valida con el botón o con Alt+V. Lee el botón: «Validar esta póliza». No existe «validar todas»: "
                   "cada póliza es una decisión tuya, con tu nombre y tu hora.", "Auxiliar"),
        b("s04_9", "El sistema publica la póliza D-03. Sólo esa. El motor contable es el único que escribe en el diario, y sólo "
                   "después de tu decisión.", "Sistema"),
    ]),
    dict(id="s05", cap=3, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s05_1", "Ahora sí, el efecto publicado: en la balanza, Clientes pasa de $12,000.00 a $24,000.00, y la balanza sigue "
                   "cuadrada.", "Sistema"),
        b("s05_2", "De la cifra bajas al soporte. Abre la cuenta: el auxiliar muestra la D-01 y la D-03 y comprueba que la suma de "
                   "los documentos es igual al mayor.", "Auxiliar"),
        b("s05_3", "Abre la D-03: dice quién la validó, cuándo y con qué evidencia. La hora es el reloj real del servidor, no la "
                   "fecha simulada de esta demostración.", "Auxiliar"),
        b("s05_4", "Y de la póliza llegas al XML original, tal como llegó, sin editar.", "Auxiliar"),
        b("s05_5", "¿Y si por error vuelves a subir el mismo XML? El sistema lo reconoce por su UUID: «duplicado, 0 efectos». "
                   "Y el 3 de diciembre ya aparece completo.", "Sistema"),
    ]),
    # ─────────────────────────────────────────────── 4 · Banco, conciliación y cartera
    dict(id="s06", cap=4, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s06_1", "Segundo bloque del día: el banco. Abre Bancos y entra a la cuenta BBVA terminación 4471.", "Auxiliar"),
        b("s06_2", "Sube el estado bancario del 1 al 7 de diciembre. Puede venir en CSV, en Excel o en PDF.", "Auxiliar"),
        b("s06_3", "El sistema cuadra el corte: saldo inicial $30,000.00, más abonos, menos cargos, da $42,584.00, igual que el "
                   "banco. Cinco movimientos nuevos. Si subes el mismo archivo otra vez, no se duplica nada.", "Sistema"),
        b("s06_4", "Ahora el layout de identificación: el cliente nos dice qué paga o qué cobra cada movimiento. Súbelo.",
          "Auxiliar"),
        b("s06_5", "Dos movimientos confirmados y uno a aclaración: MB-05, un depósito en efectivo de $5,000.00, llegó con el "
                   "folio vacío.", "Sistema"),
        b("s06_6", "La tabla muestra el estado de cada renglón: MB-01 y MB-02 por validar, MB-03 y MB-04 sin identificar, y "
                   "MB-05 en aclaración.", "Sistema"),
    ]),
    dict(id="s07", cap=4, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s07_1", "Abre MB-01. Ves el renglón original del banco, la línea del layout con su evidencia, y el efecto: la V-002 "
                   "baja de $12,000.00 a $400.00.", "Auxiliar"),
        b("s07_2", "El sistema también marca las facturas candidatas, pero las marcas sólo ayudan a buscar: ninguna elige por ti. "
                   "Manda el layout del cliente.", "Sistema"),
        b("s07_3", "Ahora la excepción. MB-05 no tiene evidencia de a qué factura corresponde. El sistema no adivina: abre la "
                   "aclaración ACL-0001, con fecha de vencimiento, y no genera propuesta.", "Sistema", excepcion=True),
        b("s07_4", "Tu trabajo aquí es pedir la información al cliente, no asignarla a la factura que se parezca. Si nadie "
                   "responde, el contador decide si va a «por identificar».", "Auxiliar", excepcion=True),
    ]),
    dict(id="s08", cap=4, usuario="aux_norte", rol="Auxiliar", **NORTE, beats=[
        b("s08_1", "De vuelta en «Por validar», la propuesta del cobro: cargo a Bancos por $11,600.00 contra Clientes, V-002. Y "
                   "como el cobro realiza el IVA, $1,600.00 pasan de IVA no cobrado a IVA cobrado.", "Sistema"),
        b("s08_2", "Revisa y valida. Póliza I-01, sólo esa. El sistema abre la siguiente: el pago MB-02 a Servicios Regio. Esa es "
                   "otra decisión y la tomas aparte.", "Auxiliar"),
        b("s08_3", "En Bancos, la conciliación compara el saldo del banco con el de libros. La diferencia que queda son los "
                   "movimientos que todavía no tienen póliza: el pago por validar, los dos sin identificar y el depósito en "
                   "aclaración.", "Sistema"),
        b("s08_4", "Por último, la cartera de clientes. Operadora SASB debe $12,400.00 en dos documentos abiertos: la V-001 y los "
                   "$400.00 de la V-002.", "Auxiliar"),
        b("s08_5", "Y el sistema te avisa: la V-002 se cobró y es PPD, así que el cliente debe emitir el complemento de pago, el "
                   "REP. Vence el 5 de enero.", "Sistema"),
        b("s08_6", "El estado de cuenta a una fecha muestra cada factura, su cobro y su saldo. Los $400.00 quedan abiertos y "
                   "visibles hasta que se cobren o se aclaren.", "Auxiliar"),
    ]),
    # ─────────────────────────────────────────────── 5 · Cómo corre el sistema y la IA
    dict(id="s09", cap=5, usuario=None, rol="", **TARJETA, beats=[
        b("s09_1", "Ahora mira por dentro. Cada automatización responde cuatro preguntas: qué la dispara, qué insumo necesita, qué "
                   "produce y quién decide el siguiente paso."),
        b("s09_2", "La preparación de pólizas: la dispara subir un XML, un estado bancario o un layout; produce una propuesta; "
                   "decide el auxiliar, una por una."),
        b("s09_3", "El motor contable: lo dispara tu validación; publica la póliza y es el único que escribe en el diario."),
        b("s09_4", "El informe D+1: en producción lo dispara un programador a las 6 de la mañana, sólo si el despacho corre la cola "
                   "de tareas con su trabajador. En esta instancia no hay programador: lo disparamos a mano. Lee el libro, produce "
                   "hallazgos y decide el contador."),
        b("s09_5", "Los agentes de IA: los dispara el contador. Necesitan dos llaves: el interruptor que mueve el socio y un "
                   "proveedor configurado. Aquí el proveedor es simulado. Sólo observan; decide el contador."),
    ]),
    dict(id="s10", cap=5, usuario="francisco", rol="Socio", **dict(CUMBRES, empresa="Despacho · todas las empresas", rfc="interruptor global de IA"), beats=[
        b("s10_1", "Para ver la supervisión cambiamos de empresa y de fecha: Mantenimiento Industrial Cumbres, con diciembre ya "
                   "capturado, y hoy es 15 de enero de 2027.", "Sistema", cambio=True),
        b("s10_2", "Primero, el socio. En la pantalla de inteligencia artificial ve que la IA está apagada. Con la IA apagada, todo "
                   "el sistema funciona igual.", "Socio", ia=True),
        b("s10_3", "La enciende con un motivo, que queda en el historial. El proveedor es simulado: en esta capacitación no hay un "
                   "modelo real conectado.", "Socio", ia=True),
    ]),
    dict(id="s11", cap=5, usuario="contador", rol="Contador", **CUMBRES, periodo_ruta="Enero 2027 (vista del día)", beats=[
        b("s11_1", "El contador abre su vista madre: cobertura por fuente, cuadres y hallazgos. El informe D+1 de hoy dice «sin "
                   "generar».", "Contador"),
        b("s11_2", "Lo dispara a mano con este botón, que corre la misma tarea que el programador de las 6:00. Son reglas fijas, "
                   "sin IA: con las mismas entradas da la misma huella.", "Contador", manual=True),
        b("s11_3", "Resultado: cuatro hallazgos sin cerrar, dos de severidad alta. Cada uno con su evidencia; una persona decide "
                   "qué hacer con él.", "Sistema", manual=True),
    ]),
    dict(id="s12", cap=5, usuario="contador", rol="Contador", **CUMBRES, beats=[
        b("s12_1", "En Agentes, el contador corre el análisis de diciembre. Los agentes leen la empresa con un rol de sólo "
                   "lectura: no contabilizan, no firman y no envían.", "IA", ia=True),
        b("s12_2", "Mira la comparación: el informe sin IA y con IA tienen la misma huella. La IA comenta aparte; nunca cambia el "
                   "informe.", "IA", ia=True),
        b("s12_3", "Cada observación cita el registro en que se apoya, y sus cifras se recalculan en el servidor antes de "
                   "mostrarse. Ésta dice que la D-05 lleva $4,000.00 a gastos sin un CFDI enlazado.", "IA", ia=True, periodo="Enero 2027 (hallazgos del día)"),
        b("s12_4", "El contador decide: procede. Se abre un hallazgo asignado al auxiliar.", "Contador", ia=True, periodo="Enero 2027 (hallazgos del día)"),
        b("s12_5", "Esta otra, la D-13, no procede: su evidencia es el estado de la tarjeta con el CFDI G-5521. El contador lo "
                   "anota como motivo. La IA propone; la persona decide.", "Contador", ia=True, periodo="Enero 2027 (hallazgos del día)"),
    ]),
    # ─────────────────────────────────────────────── 6 · Revisión, fiscal, cierre y entrega
    dict(id="s13", cap=6, usuario="fiscal", rol="Fiscalista", **CUMBRES, beats=[
        b("s13_1", "El fiscalista abre los papeles fiscales de diciembre. Nada se presenta desde la aplicación: cada papel se "
                   "calcula del libro y lo revisa una persona.", "Fiscalista"),
        b("s13_2", "El IVA por flujo: $2,356.14 a cargo, con un renglón por documento y su puente a libros.", "Fiscalista"),
        b("s13_3", "Lo marca revisado: queda la versión 1, congelada con su huella. La declaración la presenta una persona, fuera "
                   "de aquí; en el sistema sólo se registra su acuse.", "Fiscalista"),
    ]),
    dict(id="s14", cap=6, usuario="contador", rol="Contador", **CUMBRES, beats=[
        b("s14_1", "El contador abre la lista de cierre, que se calcula del libro: un bloqueo de integridad, doce seguimientos sin "
                   "documentar, un pendiente fiscal y tres avisos.", "Contador"),
        b("s14_2", "El bloqueo es de activos fijos: falta declarar que la empresa no tiene. Lo declara el contador.", "Contador"),
        b("s14_3", "Para los seguimientos, el sistema propone un borrador con sus cifras. Ninguno queda documentado hasta que el "
                   "contador lo apruebe.", "Sistema"),
        b("s14_4", "Los revisa uno por uno: abre el seguimiento, lee el borrador, lo ajusta si hace falta y lo guarda con su "
                   "nombre.", "Contador"),
        b("s14_5", "Los demás se documentan igual, uno por uno. En el video los omitimos para ahorrar tiempo.", "Contador",
          corte=True),
        b("s14_6", "Sin bloqueos ni seguimientos sin documentar aparece «Liberar cierre», con lo que se va a congelar: la balanza "
                   "y su huella. El contador escribe el periodo y libera.", "Contador"),
        b("s14_7", "Diciembre queda cerrado: cierre versión 1. Lo fiscal queda «preliminar» porque tiene un pendiente. Desde ahora "
                   "diciembre rechaza pólizas; para cambiar algo habría que pedir una reapertura con firmas.", "Sistema"),
    ]),
    dict(id="s15", cap=6, usuario="contador", rol="Contador", **CUMBRES, beats=[
        b("s15_1", "Con el periodo cerrado, el contador emite los estados financieros. La emisión queda congelada con su huella.",
          "Contador"),
        b("s15_2", "Y prepara el paquete del dueño. La nota ejecutiva es un borrador del sistema con las cifras del cierre, sin IA: "
                   "ventas por $29,500.00 y resultado de $11,650.00.", "Contador"),
        b("s15_3", "La aprueba, y el contenido del paquete se congela con su huella.", "Contador"),
        b("s15_4", "Registra la entrega por el portal. Publicado no es lo mismo que recibido: falta el acuse del dueño.",
          "Contador"),
    ]),
    dict(id="s16", cap=6, usuario="dueno_cumbres", rol="Dueño", **CUMBRES, beats=[
        b("s16_1", "El dueño entra a su portal y ve sólo lo publicado para su empresa: sus cifras, la nota y los documentos, cada "
                   "uno con su huella.", "Dueño"),
        b("s16_2", "Acusa de recibido. Ahora sí, el ciclo del mes está completo.", "Dueño"),
    ]),
    # ─────────────────────────────────────────────── 7 · La primera jornada
    dict(id="s17", cap=7, usuario=None, rol="", **TARJETA, beats=[
        b("s17_1", "Repasa tu primera jornada. Uno: la cobertura contra los metadatos del SAT. Dos: el XML, que revisas y validas "
                   "póliza por póliza. Tres: el banco y el layout; lo que no tiene evidencia va a aclaración. Cuatro: la cartera "
                   "y los REP pendientes."),
        b("s17_2", "Una pregunta para ti: si la póliza está preparada y el banco aún no tiene referencia, ¿qué puedes validar y "
                   "qué debes aclarar?"),
        b("s17_3", "Respuesta: puedes validar la póliza de la factura si el XML, el cliente y las cuentas cuadran, porque eso no "
                   "depende del banco. Lo que no puedes es aplicar el movimiento sin evidencia: ése se aclara con el cliente."),
        b("s17_4", "El sistema prepara y calcula. El auxiliar revisa, valida y concilia. El contador supervisa y autoriza el "
                   "cierre. Y el fiscalista revisa los papeles fiscales y deja constancia de lo que una persona presenta fuera."),
    ]),
]

if __name__ == "__main__":
    out = Path(__file__).with_name("guion.json")
    out.write_text(json.dumps(dict(capitulos=CAPITULOS, escenas=ESCENAS), ensure_ascii=False, indent=1), encoding="utf-8")
    n = sum(len(e["beats"]) for e in ESCENAS)
    c = sum(len(x["sub"]) for e in ESCENAS for x in e["beats"])
    print(f"{len(ESCENAS)} escenas · {n} tiempos · {c} caracteres → {out}")
