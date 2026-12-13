# Fuentes de la simulación de diciembre de 2026

Referencia técnica para revisar la preparación con Django, las sesiones de Playwright, la extracción de evidencia y el informe. Las rutas y los identificadores corresponden al entorno temporal. Se omitieron las claves de prueba y la consola interactiva. El registro de comandos contiene reintentos e inspecciones de pantalla. Reproducirlo de principio a fin duplicaría acciones. Usa la [guía del caso](../Simulacion/Guia.md) para repetir el recorrido y sesion.jsonl para revisar el resultado.

La preparación reinicia datos. Utilizar únicamente en un entorno desechable y aislado. Estos fragmentos son documentación de desarrollo. Para comprobar los resultados archivados, usa herramientas/verificar.py desde la entrega.

## seed.py

```python
import django,os
from pathlib import Path
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from libro.management.commands.demo_f11 import Command, DUENO, CLAVE, get_user_model, PerfilUsuario, asignar, date, STM
from libro.escenario_v4 import *
from libro.escenario_v4 import _doc, _mov
from django.conf import settings
assert settings.DATABASES['default']['NAME']=='simulacion' and settings.DATABASES['default']['HOST']=='/tmp/mes'
P=Path('/tmp/mes')
c=Command()
users=c.escenario()
asignar(users["fiscal"],c.mic,"fiscalista",users["francisco"],desde=date(2025,1,1))
from despacho.servicios import dar_acceso_dueno
dar_acceso_dueno(c.mic,DUENO,"<clave del dueño>",users["francisco"])
def diciembre_v4(empresa, contador, auxiliar, tras_validar=None):
    """Recorre diciembre en `empresa` (ya con catálogo, mapa aprobado y criterios). `tras_validar()` se llama dentro del
    contexto después de cada póliza (las pruebas verifican ahí RQ-19). Devuelve terceros, la propuesta del anticipo y la partida."""
    rfc_e = empresa.rfc                               # (el recorrido usa «rfc» para los terceros)
    salida = {}

    def en(rol="auxiliar"):
        return contexto_empresa(empresa, contador if rol == "contador" else auxiliar, rol, PER)

    def hecho():
        if tras_validar is not None:
            tras_validar()

    def directa(fecha, concepto_, evento, lineas, rol="auxiliar", **extra):
        """Una póliza con su decisión (las provisiones: el camino del CFDI ya se demostró en F03 y F03A)."""
        with en(rol):
            p = propuesta("diario" if evento[0] != "APERTURA" else "apertura", fecha, concepto_, evento, lineas, evidencia="CFDI o balanza firmada", **extra)
            r = contabilizar(p, clave_idem=clave_idempotente(rfc_e, evento[0], evento[1], 1), huella_vista=huella_propuesta(p), rfc_ruta=rfc_e, periodo=PER)
            hecho()
            return r

    def venta(folio, tercero_id, cuenta, total, iva, dia, metodo="PPD"):
        base = D(total) - D(iva)
        return directa(date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                       [linea(cuenta, debe=total, documento=folio), linea(V, haber=f"{base:.2f}"), linea(I9, haber=iva)],
                       altas=[dict(tipo="CXC", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])

    def compra(folio, tercero_id, cuenta, gasto, total, iva, dia, metodo="PPD"):
        base = D(total) - D(iva)
        return directa(date(2026, 12, dia), f"{folio} {metodo}", ("PROVISION", f"uuid-{folio}", 1, folio),
                       [linea(gasto, debe=f"{base:.2f}"), linea(A9, debe=iva), linea(cuenta, haber=total, documento=folio)],
                       altas=[dict(tipo="CXP", folio=folio, tercero_id=tercero_id, cuenta=cuenta, total=total, iva=iva, metodo=metodo)])

    def importa(movs, saldo_ini, cuenta, nombre, **kw):
        with en():
            return bancos.importar_corte(CuentaBancaria.objects.get(cuenta_id=cuenta), nombre, estado_csv(movs, saldo_ini, **kw))

    def identifica(mov_id, naturaleza, aplicaciones=(), desglose=(), evidencia="Correo del cliente con la relación de pagos", **kw):
        with en():
            pares = [(_doc(f), D(i)) for f, i in aplicaciones]
            return bancos.identificar(_mov(mov_id), naturaleza, aplicaciones=pares, desglose=desglose, evidencia=evidencia, **kw)

    def publica(prop, rol="auxiliar"):
        """Una propuesta, su huella, una decisión: lo que hace «Validar esta póliza»."""
        with en(rol):
            prop = Propuesta.objects.get(pk=prop.pk)
            assert not prop.pendiente, prop.pendiente
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=rfc_e, periodo=PER)
            hecho()
            return r

    def pub(r):
        return publica(r.propuesta)

    def entra(clave):
        nombre, xml = CFDI[clave]
        with en():
            return registrar_cfdi(nombre, xml).propuesta

    def valida(referencia):
        with en():
            prop = Propuesta.objects.exclude(estado="obsoleta").select_related("documento", "documento__tercero").get(referencia=referencia)
            prop = preparacion.preparar(prop.documento) or prop
            assert not prop.pendiente, f"{referencia}: {prop.pendiente}"
            r = contabilizar(prop.contenido, clave_idem=prop.clave_idem, huella_vista=prop.hash, rfc_ruta=rfc_e, periodo=PER)
            preparacion.actualizar_relacionados(prop.documento)
            hecho()
            return r

    with en("contador"):
        t = {}
        for clave, rfc, nombre, rol in (("GAN", "GAN100101AA1", "Grupo Acerero del Norte", "cliente"), ("EPA", "EPA110202BB2", "Envases Plásticos Apodaca", "cliente"),
                                        ("TES", TES[0], "Talleres Escobedo", "cliente"), ("STM", "STM120303CC3", "Suministros Técnicos Mitras", "proveedor"),
                                        ("RIG", "RIG130404DD4", "Refacciones Ind. Guadalupe", "proveedor"), ("FLI", "FLI140505EE5", "Ferretería Lincoln", "proveedor")):
            t[clave] = terceros.alta_tercero(rfc=rfc, nombre=nombre, roles=(rol,)).id
        socio = terceros.alta_tercero(rfc="XAXX010101000", nombre="Socio Francisco B.", roles=("socio",))
        salida["t"] = t
        catalogo.crear_cuenta(codigo=TDC, nombre="Tarjeta de crédito ···9015", moneda="MXN", afectable=True)
        bancos.alta_cuenta_bancaria(BB, "BBVA", "BBVA ···4471", "4471")
        bancos.alta_cuenta_bancaria(BN, "Banorte", "Banorte ···8830", "8830")
        bancos.alta_cuenta_bancaria(TDC, "BBVA", "Tarjeta ···9015", "9015", tipo="tarjeta")
        caja.abrir_fondo("CAJA-01", CJ, "Recepción", "3000.00")
        caja.registrar_prestamo("P-01", socio, "50000.00", date(2026, 12, 3), "Contrato de mutuo P-01 del 03/12/2026", condiciones="Sin intereses, a 12 meses")
    # Apertura: saldos de noviembre, con A-101 migrada con saldo insoluto (23,200 de total, 11,600 por cobrar) y F-8790 por pagar.
    directa(date(2026, 11, 30), "Saldos de noviembre v2", ("APERTURA", PER, 1), [
        linea(BB, debe="12312.00"), linea(G, debe="11600.00", documento="A-101"), linea(A8, debe="3088.00"), linea(A9, debe="160.00"),
        linea("601-03-000", debe="5000.00"), linea("601-10-000", debe="15000.00"), linea("601-20-000", debe="300.00"),
        linea(S, haber="1160.00", documento="F-8790"), linea("216-04-000", haber="1500.00"), linea("216-10-000", haber="1600.00"),
        linea(I9, haber="1600.00"), linea(I8, haber="1600.00"), linea("301-01-000", haber="20000.00"), linea(V, haber="20000.00")], rol="contador",
        altas=[dict(tipo="CXC", folio="A-101", tercero_id=t["GAN"], cuenta=G, total="23200.00", insoluto="11600.00", iva="3200.00", iva_pendiente="1600.00",
                    fecha="2026-11-10"),
               dict(tipo="CXP", folio="F-8790", tercero_id=t["STM"], cuenta=S, total="1160.00", iva="160.00", fecha="2026-11-20")])
    # Provisiones del mes
    venta("A-102", t["EPA"], E, "5800.00", "800.00", 1)
    venta("A-103", t["EPA"], E, "3480.00", "480.00", 2)
    with en():
        a103 = _doc("A-103")
    directa(date(2026, 12, 3), "NC-02 descuento sobre A-103", ("NOTA_CREDITO", "uuid-NC-02", 1, "NC-02"),
             [linea(NC, debe="500.00"), linea(I9, debe="80.00"), linea(E, haber="580.00", documento="A-103")],
             aplicaciones=[dict(documento_id=a103.id, importe="580.00", tercero_id=t["EPA"], clase="nota", iva="80.00")])
    venta("A-104", t["TES"], T, "2320.00", "320.00", 5, "PUE")
    compra("F-8840", t["STM"], S, "601-03-000", "4640.00", "640.00", 1)
    compra("R-310", t["RIG"], R, "601-04-000", "3480.00", "480.00", 6)
    compra("R-322", t["RIG"], R, "601-04-000", "5800.00", "800.00", 7)
    compra("FL-77", t["FLI"], F, "601-05-000", "1160.00", "160.00", 11, "PUE")
    compra("F-8851", t["STM"], S, "601-03-000", "2320.00", "320.00", 20)
    # Los tres estados del mes
from libro import cartera
from libro.models import Poliza
def check():
 assert all(x['coincide'] for x in cartera.verificar_control())
diciembre_v4(c.mic,users['contador'],users['aux_cumbres'],check)
with c.con(c.mic,PER):print("INICIO",Poliza.objects.count())
for archivo,filas,inicial,signo in [('bbva',BBVA,'12312.00',1),('banorte',BANORTE,'0.00',1),('tarjeta',TARJETA,'0.00',-1)]:
 (P/(archivo+'.csv')).write_bytes(estado_csv(filas,inicial,signo=signo,**DIC))
for nombre,datos in CFDI.values():(P/nombre).write_bytes(datos)
(P/'uuid').write_text(str(u('AN-01')))
(P/'F-9001.xml').write_bytes(c.cfdi(STM,'F','9001','2026-12-28T10:00:00','2000.00','Refacciones para prensa'))
```

## driver.py

```python
from playwright.sync_api import sync_playwright
import time, json,sys,traceback,re,os,hashlib
from pathlib import Path
from urllib.parse import urlsplit
P=Path('/tmp/mes')
O=Path('/workspace/Simulacion')
B='http://127.0.0.1:8957'
R='/e/MIC180522AB3/2026-12/'
U=dict(a='aux_cumbres',c='contador',f='fiscal',s='francisco',d='dueno_cumbres')
pw=sync_playwright().start()
b=pw.chromium.launch(executable_path='/usr/bin/chromium')
pages={}
def log(kind,*data):
 with (O/'sesion.jsonl').open('a') as f:f.write(json.dumps([kind,*data],ensure_ascii=False)+'\n')
def response(r,who):
 if r.request.resource_type=='document':
  log('http',who,r.request.method,urlsplit(r.url).path,r.status)
def user(who):
 global p,w
 w=who
 if who not in pages:
  p=pages[w]=b.new_context(viewport={'width':1280,'height':800},locale='es-MX').new_page()
  p.set_default_timeout(4000)
  p.on('response',lambda r:response(r,who))
  p.on('pageerror',lambda e:log('error',who,str(e)))
  p.on('request',lambda r:log('externo',who,urlsplit(r.url).netloc) if not r.url.startswith(B) else None)
  go('/entrar/');fill('[name=username]',U[w]);p.fill('[name=password]','<clave del dueño>' if w=='d' else '<clave de demostración>');click('button.p')
  if p.url==B+'/':click('a[href$="/MIC180522AB3/"]')
  print('login',who,p.url)
 p=pages[w]
def loc(x):return p.locator(x) if isinstance(x,str) else x
def txt(x='main'):return loc(x).inner_text()
def msg():
 m=' '.join(p.locator('.msgs,#hecha,#rechazo,.errorlist').all_inner_texts())
 if m:print(w,m[:230]);log('aviso',w,m[:320])
 return m
def go(x):
 url=x if x.startswith('/') else R+x
 r=p.goto(B+url);log('ruta',w,url,r.status)
 if r.status!=200:print('HTTP',r.status,url)
def click(x):
 a=loc(x);label=a.inner_text().strip()[:70];before=p.url
 t=time.perf_counter();a.click();p.wait_for_load_state()
 log('clic',w,label,urlsplit(before).path,urlsplit(p.url).path,round(time.perf_counter()-t,3))
def fill(x,v):
 a=loc(x);a.fill(v);log('campo',w,a.get_attribute('name'))
def sel(x,v):
 a=loc(x);a.select_option(value=str(v));log('opcion',w,a.get_attribute('name'),str(v))
def opt(x,key):
 a=loc(x);sel(a,a.locator('option').filter(has_text=key).first.get_attribute('value'))
def mod(module):
 if not p.locator('.menu').is_visible():click('#abrir_menu')
 click('.menu a[href$="/'+module+'/"]')
 assert R in p.url,p.url
def shot(n,sel=None,top=False,full=False):
 if top:p.evaluate('scrollTo(0,0)')
 if sel:loc(sel).evaluate('e=>e.scrollIntoView({block:"center"})')
 p.screenshot(path=O/'capturas'/(n+'.png'),full_page=full)
 log('captura',w,n,urlsplit(p.url).path,p.evaluate('[innerWidth,innerHeight,scrollY,document.documentElement.scrollHeight,document.documentElement.scrollWidth]'))
def bank(name):
 mod('bancos');click(p.locator('#cuentas a').filter(has_text=name).first)
def importbank(name,archivo):
 bank(name)
 p.set_input_files('#importar [type=file]',P/(archivo+'.csv'))
 click('#importar button');m=msg()
 print(name,txt('#saldo_banco'),p.locator('#movimientos tr[id]').count())
def mv(ref):
 bank(dict(M='4471',N='8830',T='9015')[ref[0]])
 click(p.locator('#movimientos a').get_by_text(ref,exact=True) if False else p.get_by_role('link',name=ref,exact=True))
def upload(ref):
 mod('facturas');click('a[href="#carga"]')
 p.set_input_files('#carga [name=archivo]',P/(ref+'.xml'));click('#btn_cargar');return msg()
def action(f,**kw):
 for k,v in kw.items():fill(f+' [name='+k+']',v)
 click(f+' button');return msg()
def small():p.set_viewport_size(dict(width=390,height=844))
def wide():p.set_viewport_size(dict(width=1280,height=800))
def glance():print(p.url,txt()[:550],txt()[-320:])
def proposal(ref):
 if p.locator('#ir_bandeja').count():click('#ir_bandeja')
 else:mod('bandeja')
 print('propuesta',txt('#titulo_ficha'),p.is_enabled('#btn_validar'))
 assert ref in txt('#titulo_ficha') or ref in txt('.ficha'),ref
def approve():
 assert p.is_enabled('#btn_validar'),txt()[-520:]
 assert p.locator('#efecto tr').count()>1
 log('decision',w,txt('#titulo_ficha'),txt('#efecto'))
 click('#btn_validar');m=msg()
 assert p.locator('#hecha').count(),m
 return m
def ident(nat,ev,ap={},des=[],otras=None,**args):
 sel('#naturaleza',nat)
 for key,v in ap.items():fill('[aria-label="Importe a '+key+'"]',v)
 for i,(cta,imp,conc) in enumerate(des,1):
  for name,v in zip(('cuenta','importe','concepto'),(cta,imp,conc)):fill(f'[name=d_{name}_{i}]',v)
 if otras:opt('select[name=otra]',otras)
 for key,v in args.items():
  field='#identificar [name='+key+']'
  if key=='clave':fill(field,v)
  else:sel(field,v)
 fill('#identificar [name=evidencia]',ev)
 click('#btn_identificar');return msg()
def entry(ref,nat,ev='Relación sintética de movimientos del cliente',validate=True,**args):
 mv(ref);ident(nat,ev,**args)
 if validate:proposal(ref);approve()
```

## Historial de acciones y reintentos · paso_de_laboratorio indica el fragmento usado

```python
user('a');shot('01-inicio');print(txt()[-400:]);importbank('4471','bbva');importbank('8830','banorte');importbank('9015','tarjeta');mod('bancos');shot('02-bancos',top=True);print(txt('#cuentas'))
bank('9015');print(txt('#resumen'));click('#ir_conciliacion');shot('03-cero-pendientes',top=True);print(txt()[:580]);mv('M-0101');print(txt('#naturaleza'));print(txt('[name=fondo]'));ident('caja','Vale de fondo fijo firmado',fondo=1,caja_accion='fondeo');proposal('M-0101');print(txt('#efecto'))
shot('04-validacion');approve();entry('N-0101','prestamo','Contrato P-01 firmado',prestamo='P-01');mv('M-0102');ident('cobro','Pago de dos facturas — prueba de diferencia',ap={'A-102':'5800.00','A-103':'2899.99'});shot('05-rechazo',top=True);print("valores",p.locator('[name^=ap_]').evaluate_all('els=>els.map(x=>x.value)'),p.input_value('#identificar [name=evidencia]'))
ident('cobro','Pago de dos facturas en un depósito',ap={'A-102':'5800.00','A-103':'2900.00'});proposal('M-0102');approve();entry('N-0103','cobro',ap={'A-104':'2320.00'});upload('AN-01');upload('AN-01');shot('06-duplicado',top=True);entry('M-0104','anticipo','CFDI AN-01 y ficha de depósito',clave=(P/'uuid').read_text());entry('M-0105','cobro',ap={'A-101':'6000.00'});entry('N-0202','pago',ap={'FL-77':'1160.00'});entry('M-0203','pago',ap={'R-310':'3480.00','R-322':'4520.00'});entry('M-0204','traspaso',otras='8830',clave='TR-01');entry('N-0204','traspaso',otras='4471',clave='TR-01',validate=False);entry('M-0205','impuestos','Acuse noviembre de prueba',des=[('216-04-000','1500.00','ISR noviembre'),('216-10-000','1600.00','IVA noviembre')])
print(txt('#titulo_ficha'));print(txt('#efecto'));print('mov','M-0104' in txt());shot('07-anticipo',top=True)
assert 'AN-01' in txt('#titulo_ficha') and 'M-0104' in txt();approve()
entry('M-0105','cobro',ap={'A-101':'6000.00'})
entry('N-0202','pago',ap={'FL-77':'1160.00'})
entry('M-0203','pago',ap={'R-310':'3480.00','R-322':'4520.00'})
entry('M-0204','traspaso',otras='8830',clave='TR-01')
entry('N-0204','traspaso',otras='4471',clave='TR-01',validate=False)
entry('M-0205','impuestos','Acuse noviembre de prueba',des=[('216-04-000','1500.00','ISR noviembre'),('216-10-000','1600.00','IVA noviembre')])
for doc in ['A-105','EG-01']:
 upload(doc);proposal(doc);approve()
print(txt('#titulo_ficha'));assert 'TR-01' in txt('#titulo_ficha') and '5,000.00' in txt('#efecto');approve()
def proposal(ref):
 if p.locator('#ir_bandeja').count():click('#ir_bandeja')
 else:mod('bandeja')
 print('propuesta',txt('#titulo_ficha'),p.is_enabled('#btn_validar'))
 assert {'M-0207':'TDC-DIC','M-0206':'CAJA','N-0106':'N-0106'}.get(ref,ref) in txt('#titulo_ficha') or ref in txt(),ref
entry('N-0204','traspaso',otras='4471',clave='TR-01',validate=False)
entry('M-0205','impuestos','Acuse noviembre de prueba',des=[('216-04-000','1500.00','ISR noviembre'),('216-10-000','1600.00','IVA noviembre')])
for doc in ['A-105','EG-01']:
 upload(doc);proposal(doc);approve()
paso_de_laboratorio('tarjeta.py')
assert 'DC-0001' in txt('#titulo_ficha');paso_de_laboratorio('resto.py')
paso_de_laboratorio('review.py')
print('pendientes',pending() if 'pending' in globals() else p.url);print(txt('#no_liberable')[:350]);print(txt('[data-clave=activos]'));print(p.locator('main a[href*="/2027-01/"]').count());small();shot('20-movil',top=True);wide()
print(txt('#conteo'),[a[0] for a in pending()]);print([x for x in txt('#t_lista').splitlines() if 'fiscal' in x.lower()][:5]);click('[data-clave=activos] a');print('declaración',p.locator('#f_declarar').is_visible(),p.locator('#f_declarar').bounding_box(),p.evaluate('scrollY'));shot('21-declarar');print(txt()[-460:])
paso_de_laboratorio('close.py');sel('#f_declarar [name=clase]','sin_activos');action('#f_declarar');mod('cierre');document();close(1);issue(1);package(1);receipt(1)
paso_de_laboratorio('late.py')
document();close(2);issue(2)
user('d');p.reload();print('antes de sustituir',txt()[:380]);shot('36-cierre-cambiado',top=True);user('c');package(2)
shot('37-aviso','#avisos_pendientes');receipt(2)
small();shot('38-movil-cliente',top=True);wide()
user('c');action('#avisos_pendientes',referencia='Simulación local. El dueño ya acusó recibo de la v2 en el portal de prueba.')
shot('39-historial','#historial')
print(txt('#t_historial')[:480])
print(w,p.url);print(txt()[:550],txt()[-750:]);print(p.locator('[id^=aviso],[id^=estado_paquete]').all_inner_texts())
shot('37-antes-acuse','#historial');log('historial_antes',txt()[-850:]);receipt(2)
small();shot('38-movil-cliente',top=True);wide()
user('c');p.reload();shot('39-historial','#historial')
user('f');mod('envios');shot('40-envios-cierre',top=True);print(txt()[:1050]);print('generables',p.locator('form[id^=generar_]').evaluate_all('els=>els.map(x=>x.id)'))
click('#abrir_diot');shot('41-diot',top=True);print(txt()[:350])
print(txt()[-370:]);mod('fiscal');print(txt('#papeles')[:470]);log('fiscal',txt('#papeles'));shot('42-papeles',top=True)
mod('envios')
for key in ['catalogo','balanza']:
 click('#generar_'+key+' button');msg()
shot('43-archivos',top=True)
for sel2 in p.locator('a[id^="descargar_"]').all():
 name=sel2.inner_text();print(name);download(sel2,name.split('.')[0])
click('#abrir_diot');shot('44-faltantes','#faltantes');log('diot',txt()[txt().find('Lo que la detiene'):][:950]);print(txt()[txt().find('Lo que la detiene'):][:550])
user('c');mod('bitacora');shot('45-bitacora',top=True)
user('d');go('polizas/');print('dueño',txt()[:160]);go('/e/SNO2001019X1/2026-12/dueno/');print('otra',txt()[:110]);go('dueno/')
user('a');mod('bandeja');print(txt()[:410]);shot('46-bandeja-final',top=True)
user('c');mod('bancos');click('#ir_caja');print(txt()[:360]);mod('cierre');print('conteo',txt('#conteo'));print('links a otros meses',p.locator('a[href*="/e/"]:not([href*="/2026-12/"])').evaluate_all('els=>els.map(x=>x.pathname)'));print('campo de periodo',p.locator('input[type=month],select[name=periodo]').count());mod('facturas');shot('47-cobertura',top=True);print(txt('#avance')[:260]);print('cargar desde inicio',p.locator('a[href="#carga"]').all_inner_texts());click('a[href="#carga"]');print('y',p.evaluate('scrollY'));shot('48-carga')
```

## tarjeta.py

```python
entry('T-01','tarjeta','CFDI G-5521',des=[('601-06-000','1000.00','Gasolina G-5521'),('118-01-000','160.00','IVA')])
entry('T-02','tarjeta','CFDI SW-901',des=[('601-08-000','500.00','Software'),('118-01-000','80.00','IVA')])
entry('T-03','tarjeta','Voucher sin CFDI',des=[('601-99-000','450.00','Restaurante sin CFDI')])
entry('M-0207','traspaso','Pago tarjeta 9015',otras='9015',clave='TDC-DIC')
entry('T-04','traspaso','Pago de BBVA',otras='4471',clave='TDC-DIC',validate=False)
mod('bancos');click('#ir_caja')
action('#vale_1',folio='V-01',fecha='2026-12-18',concepto='Papelería',cuenta_gasto='601-07-000',total='348.00',iva='48.00',comprobante='CFDI P-881')
click('details:has(#vale_1) summary')
action('#vale_1',folio='V-02',fecha='2026-12-19',concepto='Comida del personal',cuenta_gasto='601-07-000',total='350.00')
shot('08-caja',top=True);action('#consumo_1',fecha='2026-12-20')
user('c');mod('bandeja');print(txt('#titulo_ficha'),txt('#efecto'))
```

## resto.py

```python
assert '698.00' in txt('#efecto')
approve()
user('a')
entry('M-0206','caja','Reposición de vales V-01 y V-02',fondo='1',caja_accion='reposicion')
mv('N-0106')
click('details:has(#aclarar) summary')
action('#aclarar',motivo='Depósito en efectivo sin referencia. Falta identificar al cliente.')
shot('09-aclaracion',top=True)
user('c');mv('N-0106')
action('#por_identificar',motivo='No hay respuesta al corte del caso simulado. Investigar el origen en enero.')
user('a');proposal('N-0106');approve()
bank('4471');click('details:has(#cheque) summary')
opt('#cheque [name=documento]','F-8840')
action('#cheque',numero='0012',fecha='2026-12-30',importe='4640.00',evidencia='Cheque 0012 entregado según recibo sintético')
mod('bandeja');print(txt('#titulo_ficha'));assert '4,640.00' in txt('#efecto');approve()
entry('M-0209','comision','CFDI del banco',des=[('601-20-000','250.00','Comisión'),('118-01-000','40.00','IVA')])
user('c');mod('bancos');shot('10-cuadre');print(txt('#cuentas'))
```

## review.py

```python
user('c')
for bankid in ['4471','8830','9015']:
 bank(bankid);click('#ir_conciliacion')
 assert txt('#c_diferencia')=='0.00'
 if p.locator('#btn_revisar').count():click('#btn_revisar');msg()
 print(bankid,txt('#estado_conciliacion'))
 if bankid=='4471':shot('11-conciliacion',top=True)
mod('bancos');click('#ir_caja')
action('#arqueo_1',fecha='2026-12-31',efectivo='3000.00',nota='Arqueo al cierre del caso')
mod('balanza');shot('12-balanza',top=True);print(txt()[:200])
for rol,name in [('cliente','clientes'),('proveedor','proveedores')]:
 click('.menu a[href$="?rol='+rol+'"]');click('#ir_cartera');shot('13-'+name,top=True);print(name,txt()[:290])
mod('reportes');click('#cat_ventas_cobros');shot('14-ventas');print(txt()[-200:])
def download(a,name):
 with p.expect_download() as evt: click(a)
 d=evt.value;assert not d.failure()
 d.save_as(O/(name+'.'+d.suggested_filename.split('.')[-1]))
 log('archivo',w,name,d.suggested_filename,hashlib.sha256(d.path().read_bytes()).hexdigest())
download('#exportar_xlsx','ventas');download('#exportar_pdf','ventas')
user('f');mod('fiscal');shot('15-fiscal',top=True);print(txt('#papeles')[:600])
for papel in ['iva','isr','retenciones']:
 mod('fiscal');click('#abrir_'+papel);shot('16-'+papel,top=True)
mod('envios');shot('17-sat',top=True)
user('c');mod('madre');shot('18-madre',top=True)
mod('cierre');shot('19-bloqueos',top=True)
def pending():
 return p.locator('tr[data-clave]').evaluate_all("""els=>els.filter(x=>x.innerText.includes('sin documentar')).map(x=>[x.dataset.clave,x.cells[0].innerText,x.cells[1].innerText.slice(0,100)])""")
print('cierre',txt('#conteo'),pending())
```

## close.py

```python
def describe(key):
 if key.endswith('provisional'):return 'Corte al 31 de diciembre conciliado. Solicitar estado definitivo y cotejar en enero.'
 if key.endswith('transito'):return 'Cheque 0012 entregado por 4,640.00. Verificar cobro en el siguiente estado.'
 if key.startswith('cobertura|'):return 'Faltan metadatos. Solicitar el archivo SAT de '+('emitidos' if 'emitido' in key else 'recibidos')+' y cotejar los 22 días. Cobertura sin confirmar.'
 if key=='por_identificar':return 'Depósito N-0106 por 1,500.00 en 205-99. Mantener en seguimiento hasta recibir referencia.'
 if key=='cierre_anual':return 'Cierre mensual. El asiento anual se revisará por separado al concluir el ejercicio.'
 if key.startswith('estados'):return 'La factura tardía F-9001 cambia el resultado. Emitir nuevamente después del cierre corregido.'
 raise ValueError(key)
def document():
 for key,ctrl,item in pending():
  row='tr[data-clave="'+key+'"]'
  click(row+' summary')
  note=describe(key)
  if key.endswith('transito'):
   shot('22-seguimiento',row+' [name=nota]')
   print('campos',p.locator(row+' input[type=text]').evaluate_all('els=>els.map(x=>x.clientWidth)'))
  fill(row+' [name=nota]',note)
  y=p.evaluate('scrollY')
  click(row+' button')
  m=msg()
  assert 'Seguimiento documentado' in m
  log('retorno',key,y,p.evaluate('scrollY'))
  assert key not in [x[0] for x in pending()]
 print('liberable',p.locator('#f_liberar').count(),txt('#conteo'))
def close(ver):
 assert not pending() and txt('#n_bloqueos')=='0'
 if ver==1:
  action('#f_liberar',confirmacion='2027-01');shot('23-periodo-invalido',top=True)
  assert p.locator('#f_liberar').count()
 shot('24-liberar-v'+str(ver),'#f_liberar')
 action('#f_liberar',confirmacion='2026-12')
 assert 'v'+str(ver) in txt('#estado_cierre')
 shot('25-cierre-v'+str(ver),top=True)
 if ver==2:shot('26-diferencias','#t_dif_v2')
def issue(ver):
 mod('estados')
 expected='11,650.00' if ver==1 else '9,650.00'
 assert expected in txt() and p.is_enabled('#emitir button')
 shot('27-estados-v'+str(ver),top=True)
 if ver==2:fill('#emitir [name=motivo]','Reapertura por F-9001 del 28 de diciembre.')
 action('#emitir',nota='Simulación de diciembre. Fiscal preliminar. Revisar complementos y perfil.')
 print('estados',txt()[:260])
def package(ver):
 mod('cierre');click('main a[href$="/expediente/"]')
 if not p.locator('#nota_ejecutiva').is_visible():click('#preparar summary')
 fill('#preparar [name=audiencia]','Dueño de Cumbres · ejercicio simulado')
 if ver==2:fill('#preparar [name=motivo]','Se incluye la factura F-9001 en diciembre')
 base=p.input_value('#nota_ejecutiva')
 print(base[:260])
 assert ('11,650.00' if ver==1 else '9,650.00') in base
 fill('#nota_ejecutiva',base+' El depósito de 1,500.00 sigue por identificar. El cheque 0012 por 4,640.00 está en tránsito. Fiscal preliminar.'+(' Esta versión incluye la factura F-9001.' if ver==2 else ''))
 click('#preparar button');msg()
 shot('28-paquete-v'+str(ver),top=True)
 click('#aprobar button');msg()
 assert 'Aprobado' in txt('#estado_paquete')
 sel('#entregar [name=medio]','portal')
 action('#entregar',destinatario='Dueño de Cumbres',referencia='Portal de prueba, versión '+str(ver))
 assert 'Publicado' in txt('#estado_paquete')
def receipt(ver):
 user('d')
 if ver==2:p.reload()
 assert not p.locator('.menu').count()
 pr=p.locator('.paquete_publicado').first
 print(pr.inner_text()[:260])
 assert 'versión '+str(ver) in pr.inner_text()
 shot('29-portal-v'+str(ver),top=True)
 for ext in ['pdf','xlsx']:
  download(pr.locator('a[href$=".'+ext+'"]').first,'estados-v'+str(ver))
 assert pr.locator('.acuse_portal button').count()==1
 click(pr.locator('.acuse_portal button'));msg()
 assert 'Recibido' in pr.locator('.acuse_portal').inner_text()
 shot('30-acuse-v'+str(ver),pr.locator('.acuse_portal'))
```

## late.py

```python
user('a')
upload('F-9001');mod('bandeja')
print('tardía',txt()[:500])
shot('31-tardia',top=True)
assert 'F-9001' in txt('#titulo_ficha') and p.is_disabled('#btn_validar')
mod('cierre')
print('tardíos',txt('#t_tardios')[:280])
click('#solicitar summary')
action('#solicitar',motivo='Factura tardía F-9001 de diciembre',evidencia='CFDI F-9001 por 2,320.00 del 28 de diciembre',diferencia_esperada='Resultado baja 2,000.00 y el pasivo sube 2,320.00')
user('c');mod('cierre')
click('button[value=autorizar]');msg()
assert not p.locator('button[value=cofirmar]').count()
shot('32-firmas','#firmas')
user('s');mod('cierre');click('button[value=cofirmar]');msg()
shot('33-reabierto',top=True)
user('d');p.reload();shot('34-durante-reapertura',top=True)
print('portal al reabrir',txt()[:420])
user('a');mod('bandeja')
if not p.locator('[name=cuenta_0]').is_visible():click('#btn_editar')
fill('[name=cuenta_0]','601-03-000');sel('[name=alcance_0]','factura')
click('#btn_corregir');msg();print(txt('#efecto'))
assert '601-03-000' in txt('#efecto') and '2,320.00' in txt('#efecto')
shot('35-clasificar','#efecto')
approve()
user('c');mod('cierre');print('pendiente v2',pending())
```

## check.py

```python
import django,os,json,sys,csv
from pathlib import Path
os.environ.setdefault('DJANGO_SETTINGS_MODULE','config.settings')
django.setup()
from django.contrib.auth import get_user_model
from django.db.models import Sum
from despacho.models import Empresa
from despacho import bitacora
from despacho.contexto import contexto_empresa
from libro import cartera, consultas,cierre,expediente
from libro.models import Poliza,PolizaLinea,MovimientoBancario,Entrega,Paquete,Cierre,Reapertura,Periodo
from django.conf import settings
assert settings.DATABASES['default']['HOST']=='/tmp/mes'
out=Path('/workspace/Simulacion')
mes='2026-12'
with contexto_empresa(Empresa.objects.get(rfc='MIC180522AB3'),get_user_model().objects.get(username='contador'),'contador',mes):
 ps=Poliza.objects.filter(periodo=mes)
 d=dict(periodo=mes,estado=Periodo.objects.get(anio_mes=mes).estado,polizas=ps.count(),movimientos=MovimientoBancario.objects.count(),bitacora=bitacora.verificar())
 d['lineas']=PolizaLinea.objects.filter(poliza__in=ps).count()
 d['diario']=list(ps.order_by('id').annotate(debe=Sum('lineas__debe'),haber=Sum('lineas__haber')).values('folio','tipo','fecha_economica','concepto','debe','haber','validado_rol'))
 d['saldos_diferencias']=consultas.verificar_saldos()
 d['controles_cartera']=len(cartera.verificar_control())
 d['cartera_coincide']=all(x['coincide'] for x in cartera.verificar_control())
 d['cargos_sin_apertura']=sum(x['debe'] for x in d['diario'] if x['tipo']!='apertura')
 d['abonos_sin_apertura']=sum(x['haber'] for x in d['diario'] if x['tipo']!='apertura')
 d['cierres']=list(Cierre.objects.values('version','estado','cifras','fiscal','diferencias','hash_balanza').order_by('version'))
 d['paquetes']=[dict(version=x.version,estado=x.estado,verificacion=expediente.verificar(x)) for x in Paquete.objects.order_by('version')]
 d['entregas']=list(Entrega.objects.values('paquete__version','medio','recibida_en','aviso_referencia','aviso_en','acuse_por'))
 d['reapertura']=list(Reapertura.objects.values('estado','motivo','solicitada_por','autorizada_por','cofirmada_por'))
 d['balanceados']=all(x['debe']==x['haber'] for x in d['diario'])
 print({k:v for k,v in d.items() if k not in ['diario','cierres','paquetes']})
 for x in d['cierres']:print(x['version'],x['estado'],x['cifras'])
 print('paquetes',str(d['paquetes'])[:620])
 print('apertura',d['diario'][0])
 print('última',d['diario'][-1])
 assert not d['saldos_diferencias'] and d['cartera_coincide'] and d['balanceados'] and d['bitacora']['ok']
 (out/('auditoria-'+sys.argv[1]+'.json')).write_text(json.dumps(d,ensure_ascii=False,indent=2,default=str))
 with (out/'diario.csv').open('w',encoding='utf-8-sig') as g:
  q=csv.DictWriter(g,fieldnames=list(d['diario'][0]));q.writeheader();q.writerows(d['diario'])
 if sys.argv[1]=='final':
  vals=list(PolizaLinea.objects.filter(poliza__in=ps).order_by('poliza__id','renglon').values('poliza__folio','renglon','cuenta_id','cuenta__nombre','debe','haber','moneda','documento'))
  with (out/'movimientos.csv').open('w',encoding='utf-8-sig') as g:
   q=csv.writer(g);q.writerow(['Póliza','Renglón','Cuenta','Nombre','Debe','Haber','Moneda','Documento'])
   for row in vals:q.writerow(row.values())
  assert len(vals)==93
```

## informe.py

```python
from pathlib import Path
import html,json
from decimal import Decimal as D
O=Path('/workspace/Simulacion')
src="""<!doctype html><html lang="es-MX"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1"><title>CONTA-BALLEZA · Simulación del cierre mensual</title>
<style>
*{box-sizing:border-box}body{margin:0;background:#edf2f4;color:#1d3442;font:18px/1.5 system-ui,sans-serif;font-variant-numeric:tabular-nums}article,nav,aside{max-width:1024px;background:white;margin:24px auto;padding:42px 52px;position:relative}nav{background:#142d3a;display:flex;flex-wrap:wrap;gap:12px 24px;padding-block:22px}nav a{color:white}a{color:#116b61}header,footer{display:flex;align-items:center;justify-content:space-between;gap:12px;color:#536776;font-size:15px}header{font-weight:700;letter-spacing:1.2px;border-bottom:1px solid #c6d5dc;padding-bottom:17px;margin-bottom:24px}header b{color:#116b61}footer{margin-top:28px;border-top:1px solid #dbe4e6;padding-top:14px}h1,h2,h3,p{margin:0}h1,h2{font-weight:740;color:#142d3a;line-height:1.18;letter-spacing:-1px;margin-bottom:14px}h1{font-size:45px}h2{font-size:34px}h3{font-size:21px;margin:20px 0 6px}p{margin:8px 0 12px}small,.muted,figcaption{color:#536776;font-size:16px}.lead{font-size:21px;color:#334f60}figure{margin:18px 0}img{display:block;width:100%;border:1px solid #cfdde0;border-radius:6px}figcaption{margin-top:6px}.kpis,.two{display:grid;gap:14px;grid-template-columns:repeat(3,1fr);margin:21px 0}.two{grid-template-columns:1fr 1fr}.kpis div,.two section{background:#eef5f7;border-radius:10px;padding:18px}.kpis b{display:block;font-size:33px;line-height:1.1;color:#116b61;margin-bottom:6px}.kpis div:first-child{background:#142d3a;color:white}.kpis div:first-child b{color:#89e5c9}.two b{color:#116b61}.call{padding:15px 20px;background:#e7f5f0;border-left:5px solid #116b61;margin:20px 0}.warning{background:#fff4da;border-color:#8a5800}.label{display:inline-block;background:#e7f5f0;color:#11574e;font-size:14px;letter-spacing:1px;font-weight:bold;border-radius:5px;padding:5px 10px;margin-bottom:11px}.alta{color:#902b26;background:#fdeceb}table{width:100%;border-collapse:collapse;margin:16px 0;font-size:17px}th,td{padding:10px 12px;text-align:left;border-bottom:1px solid #dfe6e9;vertical-align:top}th{color:#304c5c;background:#e8eff3}td:not(:first-child),th:not(:first-child){text-align:right}.text td,.text th{text-align:left}.text td:first-child{font-weight:bold;color:#116b61;width:23%}.text td:last-child{width:36%}tr:nth-child(even){background:#f8fafb}.item{padding:14px 0;border-bottom:1px solid #dfe6e9}.item b{color:#116b61;font-size:20px}.gallery{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:18px}.gallery img{height:175px;object-fit:contain;background:#edf2f4}.gallery a{font-size:15px}code{font-size:15px;overflow-wrap:anywhere}
@media screen and (max-width:780px){article,aside,nav{padding:18px;margin:10px auto}body{font-size:16px}h1{font-size:34px}h2{font-size:26px}.kpis,.two{grid-template-columns:1fr}.scroll{overflow:auto}table{min-width:680px}header,footer{font-size:12px}}
#p2 td,#p2 th,#p12 td,#p12 th{padding:6px 10px}#p1 h1{font-size:39px}#p1 .kpis div{padding:14px}#p1 .lead{font-size:19px}#p3 .text td:last-child,#p3 .text th:last-child{width:10%;text-align:right}@page{size:1024px 1300px;margin:0}@media print{*{print-color-adjust:exact}body{background:white}article{margin:0;width:1024px;height:1300px;break-after:page}article:last-of-type{break-after:auto}nav,aside{display:none}footer{position:absolute;left:52px;bottom:34px;right:52px}img{break-inside:avoid}}
</style></head><body><nav><a href="#p1">Resumen</a><a href="#p2">Cifras</a><a href="#p3">Recorrido</a><a href="#p4">Hallazgos</a><a href="#plan">Plan de pruebas</a><a href="#galeria">57 capturas</a></nav>"""
pages=[]
def page(title,body,tag='SIMULACIÓN',anchor=None):
 n=len(pages)+1
 pages.append(f'<article id="{anchor or "p"+str(n)}"><header><b>CONTA-BALLEZA &nbsp; / &nbsp; {tag}</b><span>DICIEMBRE 2026 &nbsp; · &nbsp; {n:02d}</span></header><h{1 if n==1 else 2}>{title}</h{1 if n==1 else 2}>{body}<footer><span>Mantenimiento Industrial Cumbres · MIC180522AB3</span><span>Prueba local con datos sintéticos · MXN</span></footer></article>')
def tb(s,cl=''):
 rows=s.splitlines()
 return f'<div class="scroll"><table class="{cl}">'+''.join('<tr>'+''.join(f'<{t}>{html.escape(x)}</{t}>' for x in r.split('|'))+'</tr>' for i,r in enumerate(rows) for t in ['th' if i==0 else 'td'])+'</table></div>'
def pic(n,c):
 url='capturas/'+n+'.png'
 assert (O/url).exists()
 return f'<figure><a href="{url}"><img src="{url}" alt="{c}"></a><figcaption>{c}</figcaption></figure>'
def cards(x):return '<div class="kpis">'+''.join(f'<div><b>{a}</b>{b}</div>' for a,b in x)+'</div>'
def call(x,w=False):return '<div class="call'+(' warning' if w else '')+'">'+x+'</div>'
page('Un mes de contabilidad con cinco roles',"""<p class="lead">El equipo simulado cerró diciembre, atendió una factura tardía y entregó una segunda versión al dueño. El libro cuadró. La mayor ambigüedad apareció al comunicar qué versión recibió el cliente.</p>"""+cards([('31','pólizas del mes'),('19','movimientos bancarios'),('2','cierres con acuse del paquete')])+pic('26-diferencias','La factura F-9001 cambió el resultado y el saldo de proveedores. La versión anterior permaneció disponible.')+call('<b>Primera decisión recomendada</b><br>Separar publicación, aviso y acuse en el historial. Después, conservar la captura ante rechazos y distinguir las propuestas preparadas de las que el periodo permite publicar.')+'<p class="muted">Evaluación del sistema rediseñado. Los hallazgos incluyen pruebas de aceptación para una siguiente iteración. La aplicación se mantuvo sin cambios.</p>')
page('El efecto de una factura de $2,320.00','<p class="lead">F-9001, fechada el 28 de diciembre, llegó después del primer cierre. El auxiliar la registró como mantenimiento. La póliza D-18 se publicó tras la autorización del contador y la cofirma del socio.</p>'+tb("""Concepto|Cierre v1|Cierre v2|Cambio
Pólizas de diciembre|30|31|+1
Renglones del diario|90|93|+3
Cargos, iguales a abonos|179,077.04|181,397.04|+2,320.00
Ventas sin IVA|29,500.00|29,500.00|0.00
Resultado del mes|11,650.00|9,650.00|−2,000.00
Por cobrar|17,200.00|17,200.00|0.00
Por pagar|4,760.00|7,080.00|+2,320.00
Activo|95,530.00|95,850.00|+320.00
Pasivo|64,180.00|66,500.00|+2,320.00
Capital|31,350.00|29,350.00|−2,000.00""")+'<h3>Asiento adicional</h3>'+tb("""Cuenta|Debe|Haber
601-03-000 · Mantenimiento|2,000.00|—
119-01-000 · IVA pendiente de pago|320.00|—
201-01-001 · Proveedores|—|2,320.00""")+call('<b>Comprobación independiente</b><br>Los 30 asientos iniciales de diciembre se conservaron. Las 31 pólizas finales cuadraron individualmente. Los siete controles de cartera coincidieron con el mayor, sin diferencias en la caché de saldos. La bitácora verificada contenía 182 registros.')+'<p>Los dos paquetes pasaron cinco comprobaciones de integridad cada uno. En los PDF se cotejaron resultado y cuentas por pagar. En los Excel se comprobaron cuentas por cobrar y por pagar.</p>','CONTROL CONTABLE')
page('Cómo se hizo la simulación','<p>Se usó el escenario DIC-V4 del repositorio. La apertura del 30 de noviembre y nueve pólizas de diciembre se prepararon con los servicios de prueba del proyecto. Las otras 22 pólizas se validaron individualmente en Chromium, incluida la factura tardía. Cada cuenta usó una sesión independiente.</p>'+tb("""Rol|Trabajo realizado|Clics
Auxiliar|Importó tres cortes y los XML, repartió cobros y pagos, clasificó movimientos, registró vales y solicitó la reapertura.|167
Contador|Validó el consumo de caja, resolvió la aclaración, revisó conciliaciones, documentó seguimientos, cerró y aprobó ambas entregas.|83
Fiscalista|Consultó IVA, ISR, retenciones y DIOT. Generó y descargó los XML permitidos.|19
Socio|Revisó la solicitud y cofirmó la reapertura.|4
Dueño|Descargó los documentos y acusó por separado cada versión en el portal local.|8""",'text')+"""<h3>Casos que pusieron a prueba los controles</h3>
<p>Se volvió a cargar AN-01, se intentó aplicar un cobro con un centavo de diferencia y se intentó liberar diciembre escribiendo enero. El sistema detectó el duplicado sin efectos, rechazó la suma y pidió corregir el periodo. El dueño recibió 403 al pedir el diario y 404 al solicitar otra empresa.</p>"""+call('Los 281 clics registrados incluyen navegación, descargas, correcciones y pruebas de error. Se registraron además 115 entradas con el ayudante de formularios y 33 selecciones. Estos datos describen esta ejecución automatizada. No miden la productividad de una persona.')+"""<p class="muted">Django y PostgreSQL aislados en el mismo equipo. Fecha operativa simulada del 15 de enero de 2027. El reloj real del entorno y las fechas de emisión muestran el 13 de diciembre de 2026. Se evaluó un cierre mensual en MXN, sin asiento anual, nómina ni operaciones en otras monedas. Las capturas principales son de 1280 × 800, con muestras de 390 × 844.</p>""",'MÉTODO')
def finding(n,level,title,observation,screen,caption,change,proof,origin):
 page(title,f'<div class="label {"alta" if level=="Alta" else ""}">PRIORIDAD {level.upper()} &nbsp; · &nbsp; {n:02d}</div><p>{observation}</p>'+pic(screen,caption)+f'<div class="two"><section><b>Cambio recomendado</b><br>{change}</section><section><b>Prueba de aceptación</b><br>{proof}</section></div><div class="muted">Dónde revisarlo &nbsp; <code>{origin}</code></div>','HALLAZGOS')
finding(1,'Alta','El historial anticipa la recepción','Al publicar la v2 para el mismo destinatario, la fila v1 indicó «Recibió la versión v2 (portal)» y la fila v2 decía «Sin acuse». La base confirmó que recibida_en aún era nulo para v2. El dueño acusó después.','37-antes-acuse','Antes del segundo acuse se leen ambas frases en el historial. El control de recepción sí se mantuvo separado.','Conservar el aviso de sustitución. Mientras falte el acuse, indicar «v2 publicada en el portal · recepción pendiente». Mostrar quién recibió y cuándo sólo al existir constancia.','Publicar dos versiones para el mismo dueño. Antes de acusar la v2, ninguna leyenda debe afirmar que la recibió. Después debe aparecer su identidad y fecha, sin modificar el paquete anterior.','libro/expediente.py · entregar() y libro/templates/libro/expediente.html')
finding(2,'Alta','Un centavo obliga a repetir la captura','Se aplicaron $5,800.00 a A-102 y $2,899.99 a A-103 sobre el cobro M-0102 de $8,700.00. LAY-SUMA explicó la diferencia de $0.01. Al volver, los dos importes y la evidencia estaban vacíos. Se recapturaron los tres datos para publicar I-02.','05-rechazo','El mensaje identifica la diferencia, pero la última columna de aplicaciones apenas cabe en el panel derecho.','Devolver el formulario con los datos enviados y el error junto al campo. Validar de nuevo los documentos y permisos al reenviar. Evitar guardar información contable en el navegador.','Repetir el error. Debe bastar cambiar A-103 a $2,900.00 y confirmar. Verificar que el primer intento genere cero pólizas y la validación individual posterior genere sólo una.','libro/views_bancos.py · manejo de ErrorBanco y banco_movimiento.html')
finding(3,'Alta','Una factura figura lista en un mes cerrado','Tras cargar F-9001, la bandeja indicó «1 lista para validar». En la misma pantalla apareció C03 y el botón Validar estaba deshabilitado. La operación quedó protegida. El resumen sugería una acción imposible en ese momento.','31-tardia','La indicación de preparación, el aviso de cierre y la disponibilidad del botón deben usar términos compatibles.','Conservar la cifra de preparación y etiquetarla «1 preparada · publicación bloqueada por cierre». Enlazar con el proceso de reapertura sólo cuando el rol tenga permiso.','Con el libro cerrado, mostrar C03 y la razón junto al contador y al botón. Tras la primera firma el bloqueo continúa. Después de la segunda, volver a evaluar los requisitos de la ficha.','libro/templates/libro/bandeja.html y contexto de la bandeja')
finding(4,'Media','“Vigente” puede referirse a dos cosas','El portal siguió mostrando v1 como «Vigente» con $11,650.00 durante la reapertura y después de emitir el cierre v2 con $9,650.00, hasta publicar el nuevo paquete. La versión que veía el dueño era la última publicada para él.','36-cierre-cambiado','La copia publicada permaneció congelada. Evitar que el cliente interprete que está viendo el libro en tiempo real.','Usar «Última versión publicada» y destacar versión, fecha de corte y fecha de publicación. Conservar la separación entre el trabajo interno del despacho y el portal.','Reabrir y emitir v2 sin publicarla. El dueño debe ver el paquete v1 con su alcance explícito, sin datos internos de v2. Al publicar v2 se identifica la sustitución.','libro/views_reportes.py · dueno() y libro/templates/libro/dueno.html')
finding(5,'Media','Cada nota devuelve al inicio de la lista','Guardar los ocho seguimientos de v1 y el nuevo de v2 devolvió la vista a la posición vertical 0 en los nueve casos. El último seguimiento de v1 se guardó desde 1,169 px. La casilla de nota midió 222 px útiles a 1280 px de ancho.','22-seguimiento','El contador vuelve a buscar la sección después de cada nota. El historial técnico conserva las nueve posiciones.','Anclar la respuesta al control documentado. Ofrecer «Siguiente sin documentar» y una caja de texto multilínea para revisar la nota. Mantener una decisión y una evidencia por control.','Guardar una nota al final de la lista con teclado. La confirmación, el foco y el control actualizado deben quedar visibles. Repetir en móvil y comprobar el contador de pendientes.','libro/views_cierre.py · retorno de documentar y libro/templates/libro/cierre.html')
finding(6,'Media','Diferencia cero con cuatro registros pendientes','En la tarjeta 9015 los tres cargos de $1,160.00, $580.00 y $450.00 se compensaban con el pago de $2,190.00. La diferencia era cero aun sin clasificar los cuatro movimientos. El estado decía «No cuadra».','03-cero-pendientes','Los importes se compensan, pero las operaciones todavía no están registradas. El bloqueo de la revisión fue correcto.','Mostrar dos datos independientes, «Diferencia $0.00» y «4 movimientos sin póliza». Añadir un acceso a esas partidas y mantener deshabilitada la revisión hasta cumplir los requisitos.','Conservar cero de diferencia antes y después. Al registrar las cuatro partidas y completar el corte, debe aparecer «Cuadra · por revisar». Después, registrar al revisor.','libro/templates/libro/bancos.html y banco_conciliacion.html')
finding(7,'Media','Los vales de caja aparecen como banco','La ficha DC-0001 decía «Origen (banco y layout)» al revisar el consumo de dos vales por $698.00. El retiro de reposición M-0206 se registró por separado. La etiqueta agrupa hechos que el propio flujo de caja distingue.','08-caja','El origen del consumo son los vales V-01 y V-02. El texto de la ficha se registró en sesion.jsonl, evento decision DC-0001.','Rotular el origen con el evento real. Para DC-0001, indicar «Caja chica · consumo de vales» y permitir revisar V-01 y V-02 desde la ficha con el permiso correspondiente.','Verificar por separado consumo, fondeo, reposición y traspaso. En cada ficha se debe reconocer la fuente sin alterar los asientos ni la validación individual.','libro/templates/libro/bandeja.html · titulo_ficha')
finding(8,'Baja','Inicio muestra una hoja de ruta obsoleta','Al entrar como auxiliar se lee que «Bancos, reportes y cierre llegan en las fases siguientes». En esta misma sesión el equipo usó los tres módulos. La nota histórica puede hacer dudar de qué funciones están disponibles.','01-inicio','La nota de desarrollo aparece después de las sucursales. El menú ya tiene enlaces a los módulos indicados.','Mover el historial de desarrollo a la documentación cuando se autorice cambiar los textos originales. En Inicio, conservar los atajos por rol y los avisos vigentes.','Entrar con los cuatro roles internos. El mensaje de disponibilidad debe ser consistente con los módulos habilitados y no debe ocultar los permisos ni un perfil pendiente.','libro/templates/libro/inicio.html · nota histórica')
page('Qué quedó pendiente al cerrar','<p>Se revisaron BBVA, Banorte y la tarjeta. Las tres conciliaciones terminaron con diferencia cero y el arqueo confirmó $3,000.00. La conciliación utilizó cortes del mes. La comprobación contra estados definitivos quedó documentada para seguimiento.</p>'+tb("""Cuenta|Saldo del corte|Tránsito|Saldo en libros
BBVA 4471|16,334.00|−4,640.00|11,694.00
Banorte 8830|57,660.00|0.00|57,660.00
Tarjeta 9015|0.00|0.00|0.00""")+'<h3>Cierre mensual y cumplimiento fiscal</h3><p>Se resolvió HZ-19 con la declaración de ausencia de activos del supuesto de prueba. El contador documentó el cheque en tránsito, tres cortes provisionales, dos faltantes de cobertura SAT, el depósito de $1,500.00 sin identificar y el cierre anual pendiente. Al reabrir apareció otro seguimiento por la diferencia con la emisión anterior.</p>'+tb("""Papel o salida|Resultado observado|Decisión
IVA por flujo|$2,356.14 preliminares. Cuatro faltantes impiden la revisión.|No usar como declaración definitiva.
ISR provisional|Sin cifra por parámetro sin firmar. Seis faltantes bloquean la revisión.|No interpretar el guion como cero.
Retenciones|$0.00 preliminares y un faltante que impide revisar.|Conservar el indicador preliminar.
DIOT|Cinco faltantes. Entre ellos, IVA sin revisar, renglones sin comprobante o tasa firmada y $328.00 de IVA sin tercero identificado.|No generar ni simular un acuse.
Catálogo y balanza|XML generados localmente y validados con el XSD 1.3 del proyecto. Los 31 registros de detalle de la balanza suman $181,397.04 en cada lado.|Conservar como prueba sintética sin presentación externa.""",'text')+call('<b>El cierre contable mantuvo dos pendientes fiscales</b><br>Faltan complementos de pago de A-102 y A-103, y el perfil fiscal sigue preliminar. La lista de cierre y los papeles fiscales aplican controles de distinto alcance.',True),'CONCILIACIÓN Y FISCAL')
page('Orden propuesto para la siguiente iteración','<p>El orden responde al riesgo de interpretar mal una entrega o una autorización, al costo de recapturar y a la frecuencia observada en este caso. Las prioridades son una valoración de diseño.</p>'+tb("""Orden|Trabajo|Criterio para avanzar
1 · Mensajes de control|Hacer inequívocos aviso y acuse, el alcance de «Vigente» y el bloqueo C03. Hallazgos 1, 3 y 4.|Verificar dos versiones, un acuse pendiente, dos firmantes y una sesión externa.
2 · Recuperación|Conservar los valores tras LAY-SUMA y la ubicación después de documentar. Hallazgos 2 y 5.|Corregir un único campo y retomar el mismo control en los nueve guardados.
3 · Orientación|Distinguir registros pendientes de diferencias monetarias, identificar la fuente de caja y retirar la nota obsoleta. Hallazgos 6, 7 y 8.|Repetir el caso de la tarjeta y los vales. Comprobar títulos y permisos por rol.""",'text')+'<h3>Una oportunidad adicional que requiere comparación</h3><p>El auxiliar activó «Bancos» 26 veces. En esta prueba volvió al módulo para localizar cada movimiento. Se puede probar un enlace «Volver a pendientes de esta cuenta» que conserve banco, empresa, periodo y filtro. Medir dos recorridos equivalentes antes de atribuirle un ahorro. El número de clics registrado depende de la estrategia del usuario digital.</p><h3>Evidencia incluida en el ZIP</h3><p>El archivo <b>index.html</b> contiene la galería local. <b>diario.csv</b> y <b>movimientos.csv</b> permiten consultar pólizas y líneas. Los archivos <b>auditoria-*.json</b> distinguen el libro inicial, la primera entrega y la segunda antes y después del acuse. <b>sesion.jsonl</b> conserva las acciones y <b>descargas.json</b> identifica los ocho archivos originales y sus huellas SHA-256.</p>'+call('La guía del caso describe cómo reproducir las operaciones en un entorno de prueba. Los resultados corresponden a una empresa y un mes. Una prueba con personas debe complementar los hallazgos antes de estimar tiempos o facilidad de aprendizaje.')+'<p class="muted">Los archivos fiscales son muestras sintéticas. No se usaron credenciales fiscales ni servicios externos. No se modificaron el código de la aplicación ni sus reglas contables.</p>','PLAN DE TRABAJO','plan')
src+=''.join(pages)+'<aside id="galeria"><h2>Galería de la sesión</h2><p>Selecciona una captura para abrirla a su tamaño original.</p><div class="gallery">'
for f in sorted((O/'capturas').glob('*.png')):
 url='capturas/'+f.name
 src+=f'<a href="{url}"><img loading="lazy" src="{url}" alt="{f.stem}">{f.stem.replace("-"," ")}</a>'
(O/'index.html').write_text(src+'</div></aside></body></html>')
print(len(pages))
```

## print.py

```python
import http.server,functools,threading,fitz
from playwright.sync_api import sync_playwright
from pathlib import Path
O=Path('/workspace/Simulacion')
class Quiet(http.server.SimpleHTTPRequestHandler):
 def log_message(self,*a):pass
srv=http.server.ThreadingHTTPServer(('127.0.0.1',0),functools.partial(Quiet,directory=str(O)))
threading.Thread(target=srv.serve_forever,daemon=True).start()
with sync_playwright() as pl:
 b=pl.chromium.launch(executable_path='/usr/bin/chromium')
 p=b.new_page(viewport={'width':390,'height':844})
 p.goto('http://127.0.0.1:'+str(srv.server_port)+'/index.html')
 print('móvil',p.evaluate('[innerWidth,document.documentElement.scrollWidth]'))
 p.emulate_media(media='print')
 p.set_viewport_size({'width':1024,'height':1300})
 p.evaluate('document.querySelectorAll("a").forEach(a=>a.removeAttribute("href"))')
 print('holgura',p.evaluate("""Array.from(document.querySelectorAll('article'),a=>Math.round(a.lastElementChild.getBoundingClientRect().top-a.lastElementChild.previousElementSibling.getBoundingClientRect().bottom))"""))
 p.pdf(path='/workspace/Informe_simulacion.pdf',print_background=True,prefer_css_page_size=True)
 b.close()
srv.shutdown()
z=fitz.open('/workspace/Informe_simulacion.pdf')
print(len(z),[len(p.get_images()) for p in z])
for i in [0,3,11,12]:
 if i<len(z):z[i].get_pixmap(matrix=fitz.Matrix(.78,.78)).save('/tmp/mes/revision%d.png'%i)
```

