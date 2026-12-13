"""Genera el informe PDF con las capturas originales de la simulación."""
from pathlib import Path
from reportlab.pdfgen import canvas
from reportlab.lib.colors import HexColor
from reportlab.lib.pagesizes import A4
from reportlab.pdfbase import pdfmetrics as fm
from reportlab.pdfbase.ttfonts import TTFont
import os

BASE=Path(__file__).resolve().parents[1]
FONT_DIR=Path(os.environ.get("DEJAVU_DIR","/usr/share/fonts/truetype/dejavu"))
for font,sub in [('R',''),('B','-Bold')]:
    fm.registerFont(TTFont(font, str(FONT_DIR/('DejaVuSans'+sub+'.ttf'))))
W,H=A4
L=36
A=W-2*L
nav='#142D3A'
ink='#1D3442'
dim='#475F6E'
green='#116B61'
mint='#E7F5F0'
grey='#EFF4F7'
line='#D4E0E6'
white='#FFFFFF'
colors=[('#952D2C','#FCEAE8'),('#805200','#FFF3D7'),(green,mint)]
items=[
('Expediente','Aviso de sustitución y acuse','Separar la publicación del acuse',
 'El historial de la v1 decía «Recibió la versión v2 (portal)» mientras la entrega de la v2 indicaba «Sin acuse». En ese momento la fecha de recepción de v2 seguía vacía. El dueño confirmó después.',
 '37-antes-acuse','Comparar la columna Recibido con la última fila del historial, antes del segundo acuse.',
 'v2 publicada en el portal · Acuse pendiente',
 'Al sustituir el paquete, conservar la fecha de aviso y usar «Se publicó la v2» para el portal. Mostrar «Recibido» únicamente cuando exista el acuse, con fecha y responsable. Mantener intactas las constancias históricas y las entregas por otros medios.',
 'Publicar dos versiones para el mismo dueño. Antes del segundo acuse, ninguna fila debe afirmar que recibió la v2. Al confirmar en el portal, solo la entrega correspondiente cambia a recibida. Repetir el envío del formulario sin duplicar el acuse.',
 'libro/expediente.py · entregar()   /   libro/templates/libro/expediente.html'),
('Bancos','Recuperación tras un importe incorrecto','Corregir un centavo sin recapturar',
 'Al repartir el cobro M-0102 de $8,700.00, se aplicaron $5,800.00 y $2,899.99. El rechazo LAY-SUMA fue correcto. Se perdieron los dos importes y la evidencia. El auxiliar tuvo que volver a escribir los tres campos.',
 '05-rechazo','La alerta cuantifica el error. La tabla de aplicaciones vuelve vacía y la columna de captura apenas cabe.',
 'Falta aplicar $0.01 · Revisa los importes de este cobro',
 'En el rechazo, volver a mostrar los valores enviados en la misma respuesta del servidor. Asociarlos por identificador de documento y conservar la evidencia. Dar espacio a los importes y llevar el foco al error. Evitar datos sensibles en URL o almacenamiento del navegador.',
 'Cambiar solo A-103 a $2,900.00. Verificar que A-102 y la evidencia sigan intactas. Al reenviar, comprobar saldos, permisos y vigencia. El rechazo debe dejar cero pólizas y la validación individual posterior debe generar una sola.',
 'libro/views_bancos.py · identificar() y _ficha_movimiento()   /   banco_movimiento.html'),
('Por validar','Propuestas en periodos cerrados','Explicar qué impide publicar',
 'Al cargar F-9001, la bandeja mostraba «1 lista para validar» y el aviso C03 de periodo cerrado. El botón estaba deshabilitado. La propuesta estaba preparada, pero nadie podía publicarla en ese periodo.',
 '31-tardia','El contador de propuestas, el estado del libro y la acción disponible deben comunicar la misma restricción.',
 '1 propuesta preparada · Periodo cerrado (C03)',
 'Nombrar el contador según lo que mide. Mostrar la restricción junto a la propuesta y enlazar la solicitud de reapertura solo a quien tenga permiso. Mantener en el servidor las comprobaciones de función, periodo, huella y validación individual.',
 'Con la v1 publicada, registrar la factura sin publicar su póliza. Comprobar el bloqueo por botón y Alt+V. La primera firma debe mantener C03. Tras la segunda, volver a evaluar la ficha y permitir publicar únicamente si cumple todos los requisitos.',
 'libro/views_documentos.py · listas   /   libro/templates/libro/bandeja.html · n_listas'),
('Portal del dueño','Alcance de la versión publicada','Aclarar qué versión ve el dueño',
 'Ya se había emitido el cierre v2 con resultado de $9,650.00. Mientras el nuevo paquete esperaba publicación, el dueño veía «Vigente» junto a la v1 con $11,650.00. Esa era la última copia autorizada para el cliente.',
 '36-cierre-cambiado','La copia congelada debe permanecer disponible sin revelar trabajo interno del despacho.',
 'Última versión publicada · Diciembre 2026 · v1',
 'Usar la publicación como referencia explícita. Mostrar versión, fecha de corte y fecha de publicación junto al resultado. Al publicar la v2, identificar la v1 como sustituida y conservar su historial. No exponer borradores, reaperturas ni cifras internas pendientes de aprobación.',
 'Reabrir y emitir v2 sin publicarla. El dueño solo debe ver la v1 autorizada. Después de publicar, v2 debe encabezar el portal y cada descarga debe conservar sus cifras, versión y huella originales.',
 'libro/views_reportes.py · dueno()   /   libro/templates/libro/dueno.html'),
('Cierre','Continuidad al documentar seguimientos','Volver al control recién guardado',
 'En los ocho seguimientos de la v1 y el adicional de la v2, guardar devolvió la pantalla al inicio. En una ocasión, el salto fue de 1,169 píxeles. A 1280 px de ancho, la nota disponía de 222 px útiles en una sola línea.',
 '22-seguimiento','Las nueve posiciones antes y después del guardado constan en sesion.jsonl, en los eventos retorno.',
 'Nota guardada · Ir al siguiente control sin documentar',
 'Redirigir a un ancla estable del control, con foco visible bajo la barra. Ampliar la nota a varias líneas y ofrecer el siguiente pendiente solo cuando exista. Si la lista cambia de orden, localizar el control por su clave y conservar la confirmación de guardado.',
 'Repetir los nueve guardados con teclado y en móvil. La fila y la confirmación deben quedar visibles. Verificar el recuento actualizado, la autoría y una evidencia independiente por control. Al terminar, mantener la confirmación de periodo.',
 'libro/views_cierre.py · accion()   /   libro/templates/libro/cierre.html · t_lista'),
('Conciliación','Diferencia monetaria y partidas pendientes','Explicar por qué un saldo cero sigue abierto',
 'En la tarjeta 9015, tres cargos de $1,160.00, $580.00 y $450.00 compensaban un pago de $2,190.00. La pantalla decía «No cuadra» con diferencia de $0.00. Los cuatro movimientos aún carecían de póliza.',
 '03-cero-pendientes','El bloqueo de revisión era correcto. Su causa aparece más abajo, separada de la diferencia monetaria.',
 'Diferencia $0.00 · 4 movimientos sin póliza',
 'Presentar juntos la diferencia, el número de movimientos pendientes y la cobertura del corte. Enlazar a la tabla de partidas sin póliza. Reservar «Cuadra · por revisar» para cuando el servidor confirme el cuadre y la cobertura completa.',
 'Repetir los cuatro movimientos compensados. Mantener la revisión bloqueada mientras falten pólizas. Al completar el corte con diferencia cero, habilitar la revisión autorizada. Probar también diferencia distinta de cero y corte incompleto.',
 'libro/templates/libro/ · bancos.html, banco_cuenta.html y banco_conciliacion.html'),
('Caja chica','Identificación del origen de los vales','Mostrar la fuente real del consumo',
 'La propuesta DC-0001 por $698.00 se rotuló «Origen (banco y layout)». Correspondía al consumo de los vales V-01 y V-02. La reposición bancaria M-0206 fue un hecho posterior con póliza propia.',
 '08-caja','La captura muestra los vales. El encabezado de la propuesta se registró en sesion.jsonl, evento decision DC-0001.',
 'Caja chica · Consumo de vales V-01 y V-02',
 'Resolver el origen por tipo de evento. Para CONSUMO_CAJA mostrar el fondo y sus vales con acceso autorizado a la evidencia. Si el origen no se reconoce, usar una etiqueta neutral. Conservar las referencias bancarias en el fondeo y la reposición.',
 'Comprobar que DC-0001 muestre los vales por $348.00 y $350.00 y que M-0206 conserve su retiro bancario. Revisar también traspasos, anticipos y XML. Los importes, la huella y la decisión de validación deben permanecer iguales.',
 'libro/caja.py · CONSUMO_CAJA   /   libro/templates/libro/bandeja.html · titulo_ficha'),
('Inicio','Mensajes de disponibilidad','Retirar la hoja de ruta de la operación',
 'El inicio del auxiliar dice que Bancos, reportes y cierre «llegan en las fases siguientes». Los tres módulos ya estaban disponibles y se usaron en la misma simulación. El texto puede hacer dudar de la disponibilidad real.',
 '01-inicio','La nota histórica figura debajo de Sucursales y contradice los destinos del menú.',
 'Operación diaria · Accesos según tu función',
 'Tras aprobar el cambio del texto contractual, trasladar la cronología a la documentación de versiones. Mantener los accesos por función, el estado de empresa, las advertencias de perfil y los permisos de consulta. Reutilizar los enlaces existentes.',
 'Abrir Inicio como auxiliar, contador, fiscalista y socio. Comprobar cada destino anunciado y los avisos de perfil cuando correspondan. El dueño debe seguir entrando a su portal sin el menú interno. Revisar las pruebas de texto antes de publicar.',
 'libro/templates/libro/inicio.html · nota histórica   /   docs/fases/ESTADO.md')]

p=canvas.Canvas(str(BASE/'CONTA-BALLEZA_Mejoras_y_soluciones.pdf'),pagesize=A4,pageCompression=1)
p.setTitle('CONTA-BALLEZA | Mejoras de diseño y funcionamiento')
p.setAuthor('CONTA-BALLEZA · Evaluación de la simulación')
def box(x,y,w,h,c,r=0):
    p.setFillColor(HexColor(c))
    p.roundRect(x,H-y-h,w,h,r,fill=1,stroke=0)
def text(x,y,s,size=10,c=ink,f='R',right=False,maxw=None):
    width=fm.stringWidth(s,f,size)
    if maxw: assert width<=maxw,(s,width,maxw)
    if right:x-=width
    assert 0<=x and x+width<W+1,(s,x,width)
    p.setFont(f,size)
    p.setFillColor(HexColor(c))
    p.drawString(x,H-y,s)
def para(x,y,s,w=A,size=10.5,lh=15,c=ink,f='R'):
    buf=''
    for word in s.split():
        v=(buf+' '+word).strip()
        if fm.stringWidth(v,f,size)>w:
            text(x,y,buf,size,c,f,maxw=w)
            y+=lh
            buf=word
        else:buf=v
    if buf:text(x,y,buf,size,c,f,maxw=w)
    return y+lh
def start(i,title):
    p.bookmarkPage(str(i))
    p.addOutlineEntry(title,str(i),0)
    box(0,0,W,5,green)
    box(L,21,22,22,nav,5)
    text(L+5,38,'B',15,'#8ADEC2','B')
    text(L+30,36,'CONTA-BALLEZA',11,nav,'B')
    text(W-L,35,'MEJORAS DE DISEÑO Y FUNCIONAMIENTO',8,dim,'B',True)
    box(L,54,A,.7,line)
    box(L,H-42,A,.7,line)
    text(L,H-24,'Simulación contable   /   Diciembre 2026   /   Datos sintéticos en MXN',8,dim)
    text(W-L,H-24,f'{i:02}   /   10',8,green,'B',True)
    if i>1:
        text(W-L-58,H-24,'Volver al índice',8,dim,'R',True)
        p.linkRect('', '1',(W-L-125,12,W-L-52,35),relative=0,thickness=0)
def priority(i):
    j=0 if i<=3 else (1 if i<=7 else 2)
    return ['Alta','Media','Baja'][j],*colors[j]
def title(s,y,maxsize=24):
    size=min(maxsize,A/fm.stringWidth(s,'B',1))
    text(L,y,s,size,nav,'B')
def tag(x,y,label,fg,bg):
    box(x,y,60,18,bg,8)
    text(x+30-fm.stringWidth(label,'B',8)/2,y+12,label,8,fg,'B')
start(1,'Índice y prioridades')
text(L,83,'EVALUACIÓN DEL CIERRE MENSUAL     /     13 DIC 2026',9,green,'B')
title('Ocho mejoras para CONTA-BALLEZA',121,26)
para(L,148,'Primero conviene corregir el historial de entrega. La aplicación registró la publicación de un paquete como si el dueño ya lo hubiera recibido, aunque el acuse seguía pendiente.',size=11.4,lh=16.3)
box(L,207,A,72,nav,9)
for k,(value,label) in enumerate([('5','roles simulados'),('31','pólizas finales'),('19','movimientos bancarios'),('2','versiones del cierre')]):
    x=L+14+k*A/4
    if k:box(x-14,220,.5,46,'#456474')
    text(x,239,value,21,'#93E7C7','B')
    text(x,261,label,8.2,white)
text(L,310,'Plan de mejoras',15,nav,'B')
text(W-L,309,'Selecciona una fila para abrir su ficha',8.2,dim,'R',True)
for i,(area,desc,*_) in enumerate(items,1):
    y=324+(i-1)*39
    text(L+1,y+23,f'{i:02}',9,dim,'B')
    text(L+27,y+23,area,9,green,'B')
    text(L+123,y+23,desc,9.3,nav)
    tag(W-L-96,y+10,*priority(i))
    text(W-L-3,y+23,f'{i+1:02}',9,dim,'B',True)
    box(L,y+38,A,.6,line)
    p.linkRect('',str(i+1),(L,H-y-38,W-L,H-y),relative=0,thickness=0)
box(L,652,A,46,mint,7)
text(L+15,680,'Prueba adicional   /   Regresar a pendientes de la misma cuenta',10,green,'B')
text(W-L-13,680,'10',9,green,'B',True)
p.linkRect('', '10',(L,H-698,W-L,H-652),relative=0,thickness=0)
text(L,726,'Cómo leer el informe',10.5,nav,'B')
para(L,745,'Las capturas corresponden al sistema entregado. Los textos en verde son propuestas para la próxima iteración. La prioridad refleja el riesgo de confundir estados, el trabajo repetido y la frecuencia observada en esta simulación de una empresa.',size=9.8,lh=14.5,c=dim)
p.showPage()
for i,(area,desc,headline,issue,img,caption,example,fix,qa,code) in enumerate(items,1):
    start(i+1,area+' · '+desc)
    text(L,79,f'{i:02}     /     '+area.upper(),9,green,'B')
    text(W-L-71,79,'PRIORIDAD',8,dim,'B',True)
    tag(W-L-60,67,*priority(i))
    title(headline,111,21)
    end=para(L,135,issue,size=10.3,lh=14.4)
    assert end<198,(i,end)
    h=294
    w=h*1.6
    x=(W-w)/2
    box(x-1,189,w+2,h+2,line,3)
    p.drawImage(str(BASE/'Simulacion'/'capturas'/(img+'.png')),x,H-190-h,w,h)
    end=para(L,501,caption,size=8.45,lh=10,c=dim)
    assert end<=522,(i,end)
    box(L,527,A,45,mint,7)
    text(L+14,543,'TEXTO PROPUESTO',7.6,green,'B')
    text(L+14,561,example,11.3,green,'B',maxw=A-28)
    text(L,596,'Solución recomendada',12,nav,'B')
    end=para(L,615,fix,size=10,lh=14)
    assert end<=672,(i,end)
    text(L,684,'Cómo comprobarla',12,nav,'B')
    end=para(L,703,qa,size=10,lh=14)
    assert end<=761,(i,end)
    box(L,764,A,24,grey,4)
    text(L+10,780,code,8.3,dim,maxw=A-20)
    p.showPage()
start(10,'Prueba de navegación y criterios de entrega')
text(L,80,'OPORTUNIDAD ADICIONAL     /     BANCOS',9,green,'B')
title('Volver a la cuenta después de validar',117,22)
para(L,145,'El auxiliar activó Bancos 26 veces durante el ejercicio. El recorrido elegido influyó en ese número. Hace falta comparar dos flujos antes de calcular el ahorro.',size=11,lh=16)
box(L,193,A,68,mint,7)
text(L+16,216,'ENLACE PROPUESTO TRAS LA CONFIRMACIÓN',8,green,'B')
text(L+16,242,'Volver a pendientes de BBVA ···4471',15,green,'B')
text(L,292,'Prueba de navegación',13,nav,'B')
end=para(L,314,'Ofrecer el enlace como alternativa a seguir en la bandeja. Recuperar la cuenta, el filtro y la posición mediante una ruta autorizada del mismo RFC y periodo. Si cambian los permisos, regresar a la lista accesible sin mostrar datos ajenos.',size=10.5,lh=15)
for i,(lab,detail) in enumerate([
 ('Comparar','Repetir los mismos movimientos con los mismos saldos, rol y pantalla, primero con la ruta actual y después con el enlace propuesto. Alternar el orden entre usuarios.'),
 ('Medir','Contar clics y segundos desde cada confirmación hasta abrir el siguiente movimiento correcto. Registrar errores de cuenta, pérdida de filtro y retrocesos.'),
 ('Decidir','Adoptar el enlace si reduce las acciones sin aumentar los errores. Abrir dos empresas en paralelo y comprobar que ninguna pestaña cambie de contexto.')]):
    y=377+i*65
    box(L,y,A,.7,line)
    text(L,y+21,lab,10,green,'B')
    end=para(L+90,y+20,detail,A-90,9.5,13.4)
    assert end<=y+64
box(L,584,A,194,grey,9)
text(L+16,612,'Condiciones para liberar una nueva versión',12,nav,'B')
end=para(L+16,635,'Repetir la suite de Django y las 17 demostraciones en bases desechables. Añadir pruebas para los ocho casos. Mantener aislados los RFC, la validación de una póliza a la vez, el control de firmas, los archivos congelados y la cadena de bitácora.',A-32,10,14)
end=para(L+16,end+8,'En el caso de referencia, conservar 31 pólizas, 93 renglones, $181,397.04 por cada lado, resultado de $9,650.00 y proveedores por $7,080.00. Mantener el estado fiscal preliminar y la DIOT bloqueada mientras persistan los faltantes.',A-32,10,14)
end=para(L+16,end+8,'Evidencia en el ZIP: docs/entrega/Simulacion/Guia.md e index.html.',A-32,9,13,dim)
assert end<785,end
p.showPage()
p.save()
