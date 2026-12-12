/* F05 · Consultas con teclado (M09, M11 · A49).
   «/»        lleva el cursor a la búsqueda universal (limitada a la empresa de la ruta).
   ↑ ↓ (j k)  recorren los renglones de una lista de consulta; Enter abre su detalle.
   Alt+←      es el «atrás» del navegador: como los filtros, el orden y la fecha de corte viajan en la ruta, la lista
              regresa igual; aquí sólo se recuerda la posición (renglón y desplazamiento) de esa misma ruta.
   No se guarda empresa, periodo ni dato contable en el navegador: la clave es la ruta completa y el valor, dos números. */
(function () {
  "use strict";
  var clave = "pos:" + location.pathname + location.search;
  var tabla = document.querySelector("table[data-nav]");
  var filas = tabla ? Array.prototype.filter.call(tabla.querySelectorAll("tr"), function (tr) { return tr.querySelector("a.abre"); }) : [];
  var actual = -1;

  function escribiendo(e) {
    var t = e.target, n = t && t.tagName;
    // Un botón o un enlace con el foco hacen lo suyo con Enter: no se abre el renglón marcado en su lugar.
    return n === "INPUT" || n === "TEXTAREA" || n === "SELECT" || n === "BUTTON" || n === "A" || (t && t.isContentEditable);
  }
  function marca(i, mover) {
    if (!filas.length) return;
    if (actual >= 0 && filas[actual]) filas[actual].classList.remove("cur");
    actual = Math.max(0, Math.min(filas.length - 1, i));
    filas[actual].classList.add("cur");
    if (mover) filas[actual].scrollIntoView({ block: "nearest" });
  }
  function guarda() {
    try { sessionStorage.setItem(clave, JSON.stringify({ y: window.scrollY, fila: actual })); } catch (x) { /* sin almacenamiento: se pierde sólo la posición */ }
  }
  function restaura() {
    var nav = performance.getEntriesByType && performance.getEntriesByType("navigation")[0];
    if (!nav || nav.type !== "back_forward") return;
    try {
      var p = JSON.parse(sessionStorage.getItem(clave) || "null");
      if (!p) return;
      if (p.fila >= 0) marca(p.fila, false);
      window.scrollTo(0, p.y || 0);
    } catch (x) { /* posición ilegible: se ignora */ }
  }

  document.addEventListener("keydown", function (e) {
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (e.key === "/" && !escribiendo(e)) {
      var q = document.getElementById("q_buscar") || document.getElementById("buscar_q");
      if (q) { e.preventDefault(); q.focus(); q.select(); }
      return;
    }
    if (escribiendo(e) || !filas.length) return;
    if (e.key === "ArrowDown" || e.key === "j") { e.preventDefault(); marca(actual + 1, true); }
    else if (e.key === "ArrowUp" || e.key === "k") { e.preventDefault(); marca(actual < 0 ? 0 : actual - 1, true); }
    else if (e.key === "Enter" && actual >= 0) { e.preventDefault(); guarda(); location.href = filas[actual].querySelector("a.abre").href; }
  });
  window.addEventListener("pagehide", guarda);
  window.addEventListener("pageshow", function (e) { if (e.persisted) { var p; try { p = JSON.parse(sessionStorage.getItem(clave) || "null"); } catch (x) { p = null; } if (p && p.fila >= 0) marca(p.fila, false); } });
  restaura();
})();
