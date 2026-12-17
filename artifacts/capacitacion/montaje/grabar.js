// Grabación del video de capacitación de CONT CAPITAL con la interfaz real (Playwright + CDP screencast).
//
//   NODE_PATH=$(npm root -g) node grabar.js <trabajo> [--ensayo] [--desde s07]
//
// Lee guion.json y <trabajo>/audio/duraciones.json. Cada escena se graba en su propia pestaña (un usuario, una empresa);
// cada tiempo («beat») dura lo que su narración más una pausa. Escribe <trabajo>/frames/<escena>/NNNNN.jpg y log.json
// con la hora de cada cuadro y de cada tiempo; montar.py arma el MP4 con eso.
// Con --ensayo no guarda cuadros: corre las acciones con tiempos cortos y deja una captura por tiempo en <trabajo>/ensayo.
//
// Sólo habla con las dos instancias locales de capacitación (127.0.0.1:8101 y :8102) con datos sintéticos. Cada decisión
// (validar, encender la IA, decidir una observación, revisar, liberar, aprobar, entregar, acusar) es un clic de la persona
// del rol correspondiente, en pantalla, con su usuario: nada se valida, firma ni cierra por detrás.
const { chromium } = require('playwright');
const fs = require('fs');
const path = require('path');

const AQUI = __dirname;
const TRABAJO = path.resolve(process.argv[2] || '.');
const ENSAYO = process.argv.includes('--ensayo');
const DESDE = (() => { const i = process.argv.indexOf('--desde'); return i > 0 ? process.argv[i + 1] : null; })();
const INS = path.join(AQUI, 'insumos');
const SERV = { N: 'http://127.0.0.1:8101', C: 'http://127.0.0.1:8102' };
const CLAVE = { dueno_cumbres: 'portal-demo-2027' };
const EN = '/e/SNO2001019X1/2026-12', EC = '/e/MIC180522AB3';
const W = 1920, H = 936, PAUSA = 0.5;

const guion = JSON.parse(fs.readFileSync(path.join(AQUI, 'guion.json'), 'utf8'));
const DUR = JSON.parse(fs.readFileSync(path.join(TRABAJO, 'audio', 'duraciones.json'), 'utf8'));
for (const b of Object.values(SERV)) if (!/^http:\/\/127\.0\.0\.1:\d+$/.test(b)) throw new Error('Destino no local: ' + b);

// ───────────────────────────────────────────── capa visual dentro de la página: cursor, foco y zoom (sólo presentación)
const CAPA = () => {
  const poner = () => {
    if (document.getElementById('__cur') || !document.documentElement) return;
    const st = document.createElement('style');
    st.textContent = `#__cur{position:fixed;left:0;top:0;width:28px;height:28px;z-index:2147483647;pointer-events:none;
      transition:transform .05s linear;will-change:transform}
      #__cur svg{filter:drop-shadow(0 2px 3px rgba(0,0,0,.45))}
      #__clic{position:fixed;width:46px;height:46px;margin:-23px 0 0 -23px;border-radius:50%;border:3px solid #C9A24D;
      z-index:2147483646;pointer-events:none;opacity:0}
      #__clic.on{animation:__on .55s ease-out}
      @keyframes __on{0%{opacity:1;transform:scale(.3)}100%{opacity:0;transform:scale(1.5)}}
      #__spot{position:fixed;z-index:2147483640;pointer-events:none;border:4px solid #C9A24D;border-radius:10px;
      box-shadow:0 0 0 6000px rgba(11,31,51,.38);opacity:0;transition:all .45s ease}
      body{transition:transform .8s cubic-bezier(.4,0,.2,1)}`;
    document.documentElement.appendChild(st);
    const c = document.createElement('div'); c.id = '__cur';
    c.innerHTML = '<svg width="28" height="28" viewBox="0 0 28 28"><path d="M3 2 L3 22 L8.5 17 L12.5 26 L16 24.5 L12 15.8 L19.5 15.8 Z" fill="#fff" stroke="#0B1F33" stroke-width="1.8" stroke-linejoin="round"/></svg>';
    document.documentElement.appendChild(c);
    const k = document.createElement('div'); k.id = '__clic'; document.documentElement.appendChild(k);
    const s = document.createElement('div'); s.id = '__spot'; document.documentElement.appendChild(s);
    const pos = JSON.parse(sessionStorage.getItem('__pos') || '[960,520]');
    c.style.transform = `translate(${pos[0] - 3}px,${pos[1] - 2}px)`;
    document.addEventListener('mousemove', (e) => {
      c.style.transform = `translate(${e.clientX - 3}px,${e.clientY - 2}px)`;
      sessionStorage.setItem('__pos', JSON.stringify([e.clientX, e.clientY]));
    }, true);
    document.addEventListener('mousedown', (e) => {
      k.style.left = e.clientX + 'px'; k.style.top = e.clientY + 'px'; k.classList.remove('on'); void k.offsetWidth; k.classList.add('on');
    }, true);
  };
  window.__cc = {
    spot(r, pad = 8) {
      const s = document.getElementById('__spot'); if (!s) return;
      Object.assign(s.style, { left: (r.x - pad) + 'px', top: (r.y - pad) + 'px', width: (r.width + 2 * pad) + 'px', height: (r.height + 2 * pad) + 'px', opacity: 1 });
    },
    limpia() { const s = document.getElementById('__spot'); if (s) s.style.opacity = 0; },
    zoom(r, k) {
      const cx = r.x + r.width / 2 + window.scrollX, cy = r.y + r.height / 2 + window.scrollY;
      document.body.style.transformOrigin = `${cx}px ${cy}px`; document.body.style.transform = `scale(${k})`;
    },
    sinzoom() { document.body.style.transform = ''; },
    pinta() { document.documentElement.style.outline = document.documentElement.style.outline ? '' : '0px solid transparent'; },
  };
  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', poner); else poner();
};

// ───────────────────────────────────────────── tarjetas (portada, cómo corre el sistema, repaso)
const LOGO = fs.readFileSync(path.join(AQUI, '..', '..', '..', 'despacho', 'static', 'despacho', 'cont-capital.svg'), 'utf8');
const FUENTE = 'data:font/woff2;base64,' + fs.readFileSync(path.join(AQUI, '..', '..', '..', 'despacho', 'static', 'despacho', 'fuentes', 'manrope-latin.woff2')).toString('base64');
const CSS_T = `@font-face{font-family:M;src:url(${FUENTE}) format('woff2');font-weight:200 800}
*{box-sizing:border-box;margin:0}body{width:${W}px;height:${H}px;overflow:hidden;font-family:M,sans-serif;color:#102A3C;
background:radial-gradient(1200px 700px at 85% -10%,#E6F4EF 0%,transparent 60%),linear-gradient(180deg,#F7F9FC,#EEF2F7)}
.f{position:absolute;left:0;right:0;top:0;height:8px;background:linear-gradient(90deg,#0E6E5C 0%,#1E8F76 48%,#C9A24D 100%)}
.w{padding:70px 120px}.k{font-size:22px;letter-spacing:.18em;text-transform:uppercase;color:#7E5E19;font-weight:800}
h1{font-size:76px;font-weight:800;letter-spacing:-.02em;margin:14px 0 8px}h2{font-size:52px;font-weight:800;margin:10px 0 26px}
p.s{font-size:30px;color:#52677A;font-weight:500}.x{opacity:0;transform:translateY(16px);transition:all .7s ease}.x.v{opacity:1;transform:none}
.g{display:grid;grid-template-columns:repeat(3,1fr);gap:28px;margin-top:46px}
.c{background:#fff;border-radius:18px;padding:30px 32px;box-shadow:0 1px 2px #0b1f330d,0 10px 28px -10px #0b1f3333;border-top:6px solid #0E6E5C}
.c b{display:block;font-size:30px;margin-bottom:10px}.c span{font-size:25px;color:#52677A;line-height:1.35}
table{border-collapse:separate;border-spacing:0 10px;width:100%;font-size:25px}th{text-align:left;color:#52677A;font-weight:700;padding:0 18px;font-size:22px}
td{background:#fff;padding:20px 18px;vertical-align:top;line-height:1.3;transition:all .5s}td:first-child{border-radius:14px 0 0 14px;font-weight:800;width:250px}
td:last-child{border-radius:0 14px 14px 0}tr.on td{background:#FFF8E6;box-shadow:inset 0 3px 0 #C9A24D,inset 0 -3px 0 #C9A24D}
tr.on td:first-child{box-shadow:inset 6px 0 0 #C9A24D,inset 0 3px 0 #C9A24D,inset 0 -3px 0 #C9A24D}
.tag{display:inline-block;font-size:19px;font-weight:800;padding:4px 12px;border-radius:99px;margin-left:8px;vertical-align:middle}
.sim{background:#F3E8FF;color:#6B21A8}.man{background:#FFF4DA;color:#8A5800}
ol{font-size:34px;line-height:1.5;padding-left:50px;font-weight:600}ol li{margin:8px 0}
.q{font-size:40px;font-weight:800;line-height:1.35;background:#fff;border-left:10px solid #C9A24D;padding:30px 40px;border-radius:14px;margin-top:28px}
.a{font-size:32px;line-height:1.45;margin-top:26px;color:#0A5547;font-weight:600}
.l{font-size:46px;font-weight:800;line-height:1.7}.l i{font-style:normal;color:#0E6E5C}.fi{font-size:32px;color:#52677A;margin-top:26px;font-weight:600}`;

const TARJETAS = {
  s01: `<div class="f"></div><div class="w"><div style="height:90px">${LOGO.replace('<svg', '<svg style="height:90px;width:auto"')}</div>
    <div class="k" style="margin-top:40px">Capacitación operativa · auxiliar contable</div><h1>Del XML a la póliza, del banco al cierre</h1>
    <p class="s">Instancia local de capacitación · datos sintéticos · interfaz real del sistema</p>
    <div class="g"><div class="c x" id="g1"><b>Lee y prepara</b><span>Cada CFDI llega con su póliza propuesta; el estado bancario, con su aplicación propuesta.</span></div>
    <div class="c x" id="g2"><b>Te avisa lo que falta</b><span>Cruza la cobertura contra los metadatos del SAT y abre aclaraciones cuando no hay evidencia.</span></div>
    <div class="c x" id="g3"><b>Tú decides</b><span>Revisas, validas y concilias una póliza a la vez. El caso: V-002 por $12,000.00, cobro MB-01 por $11,600.00, saldo $400.00.</span></div></div></div>`,
  s09: `<div class="f"></div><div class="w" style="padding-top:50px"><div class="k">Cómo corre el sistema</div><h2>Cuatro preguntas para cada automatización</h2>
    <table><tr><th></th><th>Qué la dispara</th><th>Qué insumo requiere</th><th>Qué produce</th><th>Quién decide</th></tr>
    <tr id="r2"><td>Preparación de pólizas</td><td>Subir un XML, un estado bancario o un layout</td><td>CFDI, estado del banco, layout del cliente</td><td>Una propuesta por documento o movimiento</td><td>El auxiliar, póliza por póliza</td></tr>
    <tr id="r3"><td>Motor contable <span class="small">contabilizar()</span></td><td>La validación de una persona</td><td>La propuesta validada</td><td>La póliza publicada: único escritor del diario</td><td>Quien validó; corregir es contrapartida</td></tr>
    <tr id="r4"><td>Informe D+1 <span class="tag man">en la demo: disparo manual</span></td><td>Programador a las 6:00 si corre la cola con su trabajador; aquí, el botón</td><td>El libro del día hábil anterior</td><td>Hallazgos con evidencia y huella (reglas fijas, sin IA)</td><td>El contador</td></tr>
    <tr id="r5"><td>Agentes de IA <span class="tag sim">IA simulada</span></td><td>El contador, con el interruptor del socio encendido y un proveedor configurado</td><td>Lectura de la empresa con rol de sólo lectura</td><td>Observaciones aparte, con citas verificadas</td><td>El contador: procede o no procede</td></tr></table></div>`,
  s17: `<div class="f"></div><div class="w" style="padding-top:56px"><div class="k">La primera jornada</div>
    <div id="p1" class="x"><ol><li>Cobertura: metadatos del SAT y faltantes por día</li><li>XML → revisa y valida póliza por póliza</li>
    <li>Banco y layout; sin evidencia → aclaración</li><li>Cartera y REP pendientes</li></ol></div>
    <div id="p2" class="q x">Si la póliza está preparada y el banco aún no tiene referencia, ¿qué puedes validar y qué debes aclarar?</div>
    <div id="p3" class="a x">Validas la póliza de la factura si el XML, el cliente y las cuentas cuadran. El movimiento sin evidencia no se aplica: se aclara con el cliente.</div></div>
    <div class="w x" id="p4" style="position:absolute;inset:0;background:linear-gradient(180deg,#F7F9FC,#EEF2F7);padding-top:150px">
    <div class="f"></div><div style="height:70px;margin-bottom:50px">${LOGO.replace('<svg', '<svg style="height:70px;width:auto"')}</div>
    <div class="l">El <i>sistema</i> prepara y calcula.</div><div class="l">El <i>auxiliar</i> revisa, valida y concilia.</div>
    <div class="l">El <i>contador</i> supervisa y autoriza el cierre.</div>
    <div class="fi">El fiscalista revisa los papeles fiscales y deja constancia de lo que una persona presenta fuera.</div></div>`,
};

// ───────────────────────────────────────────── utilidades de la toma
const espera = (s) => new Promise((r) => setTimeout(r, Math.max(0, s * 1000)));
let B, paginas = {};

async function pagina(usuario, serv, escenaId) {
  const k = usuario + '@' + serv;
  if (paginas[k]) return paginas[k];
  const ctx = await B.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1, locale: 'es-MX' });
  await ctx.addInitScript(CAPA);
  const p = await ctx.newPage();
  if (escenaId !== 's02') {           // aux_norte entra en cuadro (s02_1); los demás, antes de su escena
    await p.goto(SERV[serv] + '/entrar/');
    await p.fill('input[name=username]', usuario); await p.fill('input[name=password]', CLAVE[usuario] || 'demo1234');
    await Promise.all([p.waitForNavigation(), p.click('button[type=submit]')]);
  } else await p.goto(SERV[serv] + '/entrar/');
  paginas[k] = p;
  return p;
}

function herramientas(p, base, tb) {
  const loc = (x) => (typeof x === 'string' ? p.locator(x).first() : x);
  const T = {
    p, base,
    hasta: async (f) => espera(tb.t0 + f * tb.dur - Date.now() / 1000),
    ir: async (url) => { await p.goto(base + url); await p.waitForLoadState('networkidle').catch(() => {}); await espera(0.35); },
    ver: async (x) => {
      const l = loc(x);
      await l.evaluate((e) => e.scrollIntoView({ behavior: 'smooth', block: 'center' })).catch(() => aviso('no encontrado: ' + x));
      await espera(0.8);
    },
    foco: async (x, pad = 8) => {
      const l = loc(x);
      if (!(await l.count().catch(() => 0))) return aviso('sin foco: ' + x);
      await T.ver(l);
      const r = await l.boundingBox(); if (r) await p.evaluate(([r, pad]) => window.__cc && window.__cc.spot(r, pad), [r, pad]);
      await espera(0.5);
    },
    limpia: async () => { await p.evaluate(() => window.__cc && window.__cc.limpia()); await espera(0.3); },
    zoom: async (x, k = 1.35) => {
      const l = loc(x); if (!(await l.count().catch(() => 0))) return aviso('sin zoom: ' + x);
      await T.ver(l); const r = await l.boundingBox();
      await T.limpia(); if (r) await p.evaluate(([r, k]) => window.__cc.zoom(r, k), [r, k]); await espera(0.9);
      const r2 = await l.boundingBox(); if (r2) await p.evaluate((r) => window.__cc.spot(r, 8), r2); await espera(0.4);
    },
    sinzoom: async () => { await p.evaluate(() => window.__cc && window.__cc.sinzoom()); await espera(0.8); },
    mover: async (x) => {
      const l = loc(x); await T.ver(l); const r = await l.boundingBox();
      if (!r) return aviso('no visible: ' + x);
      await p.mouse.move(r.x + r.width / 2, r.y + r.height / 2, { steps: 28 }); await espera(0.35);
    },
    clic: async (x, nav = true) => {
      const l = loc(x); await T.mover(l); await T.limpia();
      if (nav) await Promise.all([p.waitForNavigation({ timeout: 60000 }), l.click()]); else await l.click();
      await p.waitForLoadState('networkidle').catch(() => {}); await espera(0.5);
    },
    escribe: async (x, texto) => { const l = loc(x); await T.mover(l); await l.click(); await l.fill(''); await l.type(texto, { delay: 32 }); await espera(0.3); },
    sube: async (x, archivo) => { const l = loc(x); await T.foco(l, 6); await l.setInputFiles(path.join(INS, archivo)); await espera(0.6); },
    cima: async () => { await p.evaluate(() => window.scrollTo({ top: 0, behavior: 'smooth' })); await espera(0.7); },
  };
  return T;
}
const avisos = [];
function aviso(m) { avisos.push(m); console.log('  ⚠', m); }

// ───────────────────────────────────────────── acciones por tiempo (mismo id que guion.json)
const A = {
  // 1 · Qué te ahorra (tarjeta)
  s01_1: async ({ p }) => {},
  s01_2: async ({ p }) => { for (const id of ['g1', 'g2']) { await p.evaluate((id) => document.getElementById(id).classList.add('v'), id); await espera(2.2); } },
  s01_3: async ({ p }) => { await p.evaluate(() => document.getElementById('g3').classList.add('v')); },
  // 2 · Inicio del día
  s02_1: async (T) => { await T.hasta(0.55); await T.escribe('input[name=username]', 'aux_norte'); await T.p.fill('input[name=password]', 'demo1234'); await T.clic('button[type=submit]'); },
  s02_2: async (T) => { await T.foco('main table'); await T.hasta(0.6); await T.foco('main tr:has-text("SNO2001019X1")', 4); },
  s02_3: async (T) => { await T.clic('a:has-text("Mi día")'); await T.foco('main h1'); await T.hasta(0.75); await T.limpia(); await T.ir('/'); await T.clic('main tr:has-text("SNO2001019X1") a:has-text("Abrir")'); },
  s02_4: async (T) => { await T.foco('.entidad', 6); await T.hasta(0.3); await T.foco('.periodo', 6); await T.hasta(0.55); await T.foco('main h1'); },
  s03_1: async (T) => { await T.limpia(); await T.clic('a:text-is("Facturas")'); await T.foco('main h1'); },
  s03_2: async (T) => {
    await T.foco('form:has(input[name=metadatos])', 6); await T.p.selectOption('form:has(input[name=metadatos]) select[name=sentido]', 'emitido');
    await T.p.locator('input[name=metadatos]').setInputFiles(path.join(INS, 'metadatos_emitidos_2026-12-01_07.txt'));
    await T.hasta(0.6); await T.clic('form:has(input[name=metadatos]) #btn_cargar');
  },
  s03_3: async (T) => { await T.zoom('tr:has(a:text-is("03/12"))', 1.3); },
  s03_4: async (T) => { await T.sinzoom(); await T.foco('tr:has(a:text-is("01/12"))', 4); await T.hasta(0.5); await T.foco('tr:has(a:text-is("05/12"))', 4); },
  // 3 · Del XML a la póliza
  s04_1: async (T) => { await T.limpia(); await T.cima(); await T.sube('input[name=archivo]', 'V-002.xml'); await T.hasta(0.5); await T.clic('form:has(input[name=archivo]) #btn_cargar'); },
  s04_2: async (T) => { await T.foco('.ficha, dl', 6); },
  s04_3: async (T) => { await T.foco('table:has-text("105-01-001")', 6); },
  s04_4: async (T) => { await T.foco('text=/Preparar no autoriza/', 6); },
  s04_5: async (T) => { await T.sinzoom(); await T.limpia(); await T.ir(EN + '/balanza/'); await T.zoom('main tr:has(a:text-is("105"))', 1.3); },
  s04_6: async (T) => { await T.sinzoom(); await T.ir(EN + '/bandeja/'); await T.foco('table:has-text("105-01-001")', 6); await T.hasta(0.45); await T.foco('#btn_editar', 6); await T.mover('#btn_editar'); },
  s04_7: async (T) => { await T.foco('#btn_aclarar', 6); await T.mover('#btn_aclarar'); },
  s04_8: async (T) => { await T.foco('#btn_validar', 6); await T.mover('#btn_validar'); await T.hasta(0.85); await T.clic('#btn_validar'); },
  s04_9: async (T) => { await T.foco('.messages, .box.ok, [role=status]', 6); },
  s05_1: async (T) => { await T.limpia(); await T.ir(EN + '/balanza/'); await T.zoom('main tr:has(a:text-is("105"))', 1.3); await T.hasta(0.7); await T.sinzoom(); await T.foco('main tr:has-text("Totales")', 4); },
  s05_2: async (T) => { await T.limpia(); await T.clic('main a:text-is("105")'); await T.foco('main table', 6); },
  s05_3: async (T) => { await T.limpia(); await T.clic('main a:text-is("D-03")'); await T.foco('text=/Validó/', 6); },
  s05_4: async (T) => { await T.limpia(); await T.clic('main a:has-text("XML de V-002")'); await T.p.evaluate(() => { document.body.style.zoom = '1.75'; }); await T.foco('pre', 4); },
  s05_5: async (T) => {
    await T.limpia(); await T.ir(EN + '/facturas/'); await T.sube('input[name=archivo]', 'V-002.xml'); await T.clic('form:has(input[name=archivo]) #btn_cargar');
    await T.foco('text=/duplicado/', 6); await T.hasta(0.62); await T.foco('tr:has(a:text-is("03/12"))', 4);
  },
  // 4 · Banco, conciliación y cartera
  s06_1: async (T) => { await T.limpia(); await T.ir(EN + '/bancos/'); await T.foco('main tr:has-text("4471")', 4); await T.hasta(0.6); await T.clic('main a:has-text("BBVA ···4471")'); },
  s06_2: async (T) => { await T.sube('#importar input[name=archivo]', 'BBVA_4471_2026-12-01_07.csv'); await T.hasta(0.55); await T.clic('#importar button'); },
  s06_3: async (T) => { await T.foco('.messages, .box.ok, [role=status]', 6); },
  s06_4: async (T) => { await T.limpia(); await T.sube('#layout input[name=archivo]', 'layout_servicios_norte_2026-12-07.csv'); await T.hasta(0.6); await T.clic('#layout button'); },
  s06_5: async (T) => { await T.foco('.messages, .box, [role=status]', 6); },
  s06_6: async (T) => { await T.foco('#movimientos, #movs', 6); },
  s07_1: async (T) => { await T.limpia(); await T.ir(EN + '/bancos/movimiento/1/'); await T.foco('#original', 6); await T.hasta(0.4); await T.foco('#propuesta, #estado', 6); },
  s07_2: async (T) => { await T.foco('#candidatos', 6); },
  s07_3: async (T) => { await T.limpia(); await T.ir(EN + '/bancos/movimiento/5/'); await T.foco('text=/no indica a qué factura/', 6); await T.zoom('text=/no indica a qué factura/', 1.2); },
  s07_4: async (T) => { await T.sinzoom(); await T.foco('.box:has-text("ACL-0001")', 6); },
  s08_1: async (T) => { await T.limpia(); await T.ir(EN + '/bandeja/'); await T.foco('table:has-text("102-01-001")', 6); },
  s08_2: async (T) => { await T.foco('#btn_validar', 6); await T.mover('#btn_validar'); await T.hasta(0.25); await T.clic('#btn_validar'); await T.foco('.messages, .box.ok, [role=status]', 6); },
  s08_3: async (T) => { await T.limpia(); await T.ir(EN + '/bancos/'); await T.foco('main tr:has-text("4471")', 4); await T.zoom('main tr:has-text("4471")', 1.25); },
  s08_4: async (T) => { await T.sinzoom(); await T.limpia(); await T.ir(EN + '/cartera/clientes/'); await T.foco('main tr:has-text("Operadora")', 4); },
  s08_5: async (T) => { await T.foco('text=/sin REP/', 6); },
  s08_6: async (T) => { await T.limpia(); await T.ir(EN + '/cartera/clientes/1/?corte=2026-12-08'); await T.foco('main table', 6); await T.hasta(0.55); await T.foco('main tr:has-text("V-002")', 4); },
  // 5 · Cómo corre el sistema y la IA
  s09_1: async () => {},
  s09_2: async ({ p }) => { await p.evaluate(() => document.getElementById('r2').classList.add('on')); },
  s09_3: async ({ p }) => { await p.evaluate(() => { r2.classList.remove('on'); r3.classList.add('on'); }); },
  s09_4: async ({ p }) => { await p.evaluate(() => { r3.classList.remove('on'); r4.classList.add('on'); }); },
  s09_5: async ({ p }) => { await p.evaluate(() => { r4.classList.remove('on'); r5.classList.add('on'); }); },
  s10_1: async (T) => { await T.ir('/'); await T.foco('main table', 6); },
  s10_2: async (T) => { await T.limpia(); await T.ir('/despacho/ia/'); await T.foco('main h1', 6); await T.hasta(0.5); await T.foco('#mover_ia', 6); },
  s10_3: async (T) => { await T.escribe('#mover_ia [name=motivo]', 'Capacitación del auxiliar con el proveedor simulado'); await T.clic('#mover_ia button[value=encender]'); await T.foco('.box:has-text("Encendida.")', 6); },
  s11_1: async (T) => { await T.ir(EC + '/2027-01/madre/'); await T.foco('main h1', 6); await T.hasta(0.45); await T.foco('text=/sin generar/', 6); },
  s11_2: async (T) => { await T.foco('button:has-text("Generar informe D+1")', 6); await T.mover('button:has-text("Generar informe D+1")'); await T.hasta(0.35); await T.clic('button:has-text("Generar informe D+1")'); },
  s11_3: async (T) => { await T.limpia(); await T.ir(EC + '/2027-01/hallazgos/'); await T.foco('text=/Revisó .* póliza/', 6); },
  s12_1: async (T) => { await T.limpia(); await T.ir(EC + '/2026-12/agentes/'); await T.foco('button[value=analizar]', 6); await T.hasta(0.3); await T.clic('button[value=analizar]'); },
  s12_2: async (T) => { await T.foco('text=/Huella recalculada ahora/', 6); },
  s12_3: async (T) => { await T.limpia(); await T.ir(EC + '/2027-01/hallazgos/'); await T.foco('div:has(> form button[value=procede]):has-text("D-05 del 01/12/2026")', 6); },
  s12_4: async (T) => {
    const o = T.p.locator('div:has(> form button[value=procede]):has-text("D-05 del 01/12/2026")').last();
    await T.escribe(o.locator('[name=asignado_a]'), 'aux_cumbres'); await T.clic(o.locator('button[value=procede]'));
    await T.foco('.messages, .box.ok, [role=status]', 6);
  },
  s12_5: async (T) => {
    await T.limpia(); const o = T.p.locator('div:has(> form button[value=no_procede]):has-text("D-13 del 05/12/2026")').last();
    await T.ver(o); await T.escribe(o.locator('[name=motivo]'), 'Tiene evidencia: estado de la Tarjeta ···9015 y CFDI G-5521');
    await T.clic(o.locator('button[value=no_procede]')); await T.foco('.messages, .box.ok, [role=status]', 6);
  },
  // 6 · Revisión, fiscal, cierre y entrega
  s13_1: async (T) => { await T.ir(EC + '/2026-12/fiscal/'); await T.foco('main h1', 6); await T.hasta(0.4); await T.foco('text=/Nada se presenta desde la aplicación/', 6); },
  s13_2: async (T) => { await T.limpia(); await T.clic('a[href$="/fiscal/iva/"]'); await T.foco('text=/IVA a cargo por flujo/', 30); },
  s13_3: async (T) => { await T.limpia(); await T.escribe('#revisar [name=nota]', 'Cotejado contra los documentos del papel'); await T.clic('#revisar button[value=revisar]'); await T.foco('.messages, .box.ok, [role=status]', 6); },
  s14_1: async (T) => { await T.ir(EC + '/2026-12/cierre/'); await T.foco('#conteo', 8); },
  s14_2: async (T) => {
    await T.limpia(); await T.ir(EC + '/2026-12/activos/'); await T.foco('#f_declarar', 6);
    await T.p.selectOption('#f_declarar [name=clase]', 'sin_activos'); await T.escribe('#f_declarar [name=texto]', 'La empresa no tiene activos fijos a diciembre de 2026');
    await T.clic('#f_declarar button');
  },
  s14_3: async (T) => { await T.limpia(); await T.ir(EC + '/2026-12/cierre/'); await T.foco('#form_borradores_seguimiento', 6); await T.hasta(0.35); await T.clic('#form_borradores_seguimiento button'); await T.foco('.messages, .box.ok, [role=status]', 6); },
  s14_4: async (T) => {
    await T.limpia(); const d = T.p.locator('details:has(summary:text-is("Documentar seguimiento"))').first();
    await T.mover(d.locator('summary')); await d.locator('summary').click(); await T.foco(d, 6); await T.hasta(0.7); await T.limpia();
    await T.clic(d.locator('button'));
  },
  s14_5: async (T) => {      // Corte: los demás se documentan en otra pestaña del mismo contador, fuera de cuadro, uno por uno
    const q = await T.p.context().newPage();
    await q.goto(T.base + EC + '/2026-12/cierre/');
    for (let i = 0; i < 20; i++) {
      const d = q.locator('details:has(summary:text-is("Documentar seguimiento"))').first();
      if (!(await d.count())) break;
      await d.locator('summary').click(); const ta = d.locator('textarea[name=nota]');
      if (!(await ta.inputValue()).trim()) await ta.fill('Revisado por el contador: queda como seguimiento del cierre.');
      await Promise.all([q.waitForNavigation(), d.locator('button').click()]);
    }
    await q.close();
  },
  s14_6: async (T) => { await T.ir(EC + '/2026-12/cierre/#liberar'); await T.foco('#por_congelar', 6); await T.hasta(0.55); await T.escribe('#f_liberar [name=confirmacion]', '2026-12'); await T.clic('#f_liberar button'); },
  s14_7: async (T) => { await T.foco('.messages, .box.ok, [role=status]', 6); await T.hasta(0.5); await T.foco('text=/Balanza congelada/', 30); },
  s15_1: async (T) => { await T.limpia(); await T.ir(EC + '/2026-12/estados/'); await T.foco('#emitir', 6); await T.clic('#emitir button'); await T.foco('text=/la copia coincide con su huella/', 10); },
  s15_2: async (T) => { await T.limpia(); await T.ir(EC + '/2026-12/expediente/'); await T.escribe('[name=audiencia]', 'Dueño de Mantenimiento Industrial Cumbres'); await T.foco('#nota_ejecutiva', 6); await T.hasta(0.8); await T.clic('button:text-is("Guardar borrador")'); },
  s15_3: async (T) => { await T.foco('button:text-is("Aprobar paquete")', 6); await T.clic('button:text-is("Aprobar paquete")'); await T.foco('text=/Huella/', 30); },
  s15_4: async (T) => {
    await T.limpia(); await T.escribe('[name=destinatario]', 'Dueño de Mantenimiento Industrial Cumbres'); await T.p.selectOption('[name=medio]', 'portal');
    await T.clic('button:text-is("Registrar entrega")'); await T.foco('.messages, .box.ok, [role=status]', 6);
  },
  s16_1: async (T) => { await T.ir(EC + '/2026-12/dueno/'); await T.foco('main h1, main h2', 6); await T.hasta(0.5); await T.foco('text=/Nota ejecutiva/', 40); },
  s16_2: async (T) => { await T.limpia(); await T.clic('button:has-text("Acuso de recibido")'); await T.foco('.messages, .box.ok, [role=status]', 6); },
  // 7 · La primera jornada (tarjeta)
  s17_1: async ({ p }) => { await p.evaluate(() => p1.classList.add('v')); },
  s17_2: async ({ p }) => { await p.evaluate(() => p2.classList.add('v')); },
  s17_3: async ({ p }) => { await p.evaluate(() => p3.classList.add('v')); },
  s17_4: async ({ p }) => { await p.evaluate(() => p4.classList.add('v')); },
};

// ───────────────────────────────────────────── grabación de una escena
async function escena(e) {
  const tarjeta = e.servidor === 'T';
  let p;
  if (tarjeta) {
    const ctx = await B.newContext({ viewport: { width: W, height: H }, deviceScaleFactor: 1 });
    p = await ctx.newPage(); await p.setContent(`<html><head><style>${CSS_T}</style></head><body>${TARJETAS[e.id]}</body></html>`);
    await p.waitForTimeout(600);
  } else p = await pagina(e.usuario, e.servidor, e.id);
  const dir = path.join(TRABAJO, ENSAYO ? 'ensayo' : 'frames', e.id);
  fs.rmSync(dir, { recursive: true, force: true }); fs.mkdirSync(dir, { recursive: true });
  const log = { escena: e.id, cuadros: [], beats: [] };
  let cdp = null, n = 0;
  if (!ENSAYO) {
    cdp = await p.context().newCDPSession(p);
    cdp.on('Page.screencastFrame', async (f) => {
      n++; const nom = String(n).padStart(5, '0') + '.jpg';
      fs.writeFileSync(path.join(dir, nom), Buffer.from(f.data, 'base64'));
      log.cuadros.push([nom, f.metadata.timestamp]);
      cdp.send('Page.screencastFrameAck', { sessionId: f.sessionId }).catch(() => {});
    });
    await cdp.send('Page.startScreencast', { format: 'jpeg', quality: 90, maxWidth: W, maxHeight: H, everyNthFrame: 1 });
    await p.evaluate(() => window.__cc && window.__cc.pinta()).catch(() => {});
  }
  log.inicio = Date.now() / 1000;
  await espera(0.4);
  for (const bt of e.beats) {
    const dur = ENSAYO ? Math.min(DUR[bt.id], 1.2) : DUR[bt.id];
    const tb = { t0: Date.now() / 1000, dur };
    const T = tarjeta ? { p, hasta: async () => {} } : herramientas(p, SERV[e.servidor], tb);
    if (tarjeta) T.hasta = async (f) => espera(tb.t0 + f * dur - Date.now() / 1000);
    try { await (A[bt.id] || (async () => {}))(T); } catch (err) { aviso(`${bt.id}: ${err.message.split('\n')[0]}`); }
    const resta = tb.t0 + dur + PAUSA - Date.now() / 1000;
    if (resta > 0) await espera(resta);
    tb.t1 = Date.now() / 1000;
    if (tb.t1 - tb.t0 > dur + PAUSA + 0.3) console.log(`  · ${bt.id}: la acción tomó ${(tb.t1 - tb.t0).toFixed(1)} s (narración ${dur.toFixed(1)} s)`);
    log.beats.push({ id: bt.id, t0: tb.t0, t1: tb.t1, dur });
    if (ENSAYO) await p.screenshot({ path: path.join(dir, bt.id + '.png') });
  }
  await espera(0.3);
  log.fin = Date.now() / 1000;
  if (cdp) { await cdp.send('Page.stopScreencast'); await espera(0.3); await cdp.detach().catch(() => {}); }
  fs.writeFileSync(path.join(dir, 'log.json'), JSON.stringify(log));
  console.log(`${e.id}: ${(log.fin - log.inicio).toFixed(1)} s · ${n} cuadros`);
  if (tarjeta) await p.context().close();
}

(async () => {
  B = await chromium.launch();
  let activo = !DESDE;
  for (const e of guion.escenas) {
    if (e.id === DESDE) activo = true;
    if (activo) await escena(e);
  }
  await B.close();
  fs.writeFileSync(path.join(TRABAJO, ENSAYO ? 'avisos_ensayo.json' : 'avisos.json'), JSON.stringify(avisos, null, 1));
  console.log(avisos.length ? `${avisos.length} aviso(s)` : 'sin avisos');
})();
