/* F01.5 · Captura manual al estilo CONTPAQi (B-23).
   Ins nueva línea · F3 buscar cuenta · Alt+V revisar/validar · Alt+E editar.
   Los importes se suman en centavos enteros (BigInt): nunca con punto flotante.
   Esto sólo ayuda a capturar: quien decide si la póliza entra es contabilizar(), en el servidor. */
(function () {
  "use strict";
  // ── Ficha de validación ──────────────────────────────────────────────────────────────
  var validar = document.getElementById("validar");
  if (validar) {
    var bv = document.getElementById("btn_validar"), ed = document.getElementById("editar");
    validar.addEventListener("submit", function () { setTimeout(function () { bv.disabled = true; }, 0); });   // un clic, una decisión
    document.addEventListener("keydown", function (e) {
      if (!e.altKey) return;
      var k = e.key.toLowerCase();
      if (k === "v") { e.preventDefault(); if (!bv.disabled) validar.requestSubmit(bv); }
      if (k === "e" && ed) { e.preventDefault(); ed.requestSubmit(); }
    });
    if (!bv.disabled) bv.focus();
    return;
  }

  // ── Captura ──────────────────────────────────────────────────────────────────────────
  var form = document.getElementById("captura");
  if (!form) return;
  var tbody = form.querySelector("#lineas tbody"), plantilla = document.getElementById("fila");
  var bRevisar = document.getElementById("revisar"), dlg = document.getElementById("f3"), f3q = document.getElementById("f3_q");
  var f3res = document.getElementById("f3_res"), filaF3 = null;

  function centavos(txt) {
    var t = String(txt || "").replace(/[,\s$]/g, "");
    if (t === "") return 0n;
    if (!/^\d+(\.\d{1,2})?$/.test(t)) return null;
    var p = t.split(".");
    return BigInt(p[0]) * 100n + BigInt(((p[1] || "") + "00").slice(0, 2));
  }
  function fmt(c) {
    var neg = c < 0n; if (neg) c = -c;
    var e = (c / 100n).toString().replace(/\B(?=(\d{3})+(?!\d))/g, ","), d = (c % 100n).toString().padStart(2, "0");
    return (neg ? "-" : "") + e + "." + d;
  }
  function filas() { return Array.prototype.slice.call(tbody.querySelectorAll("tr")); }
  function campo(tr, nombre) { return tr.querySelector('[name="' + nombre + '"]'); }

  function totales() {
    var cargos = 0n, abonos = 0n, valido = true, lineas = 0;
    filas().forEach(function (tr, i) {
      tr.querySelector(".num").textContent = i + 1;
      var d = campo(tr, "debe"), h = campo(tr, "haber"), cd = centavos(d.value), ch = centavos(h.value);
      d.classList.toggle("mal", cd === null); h.classList.toggle("mal", ch === null);
      if (cd === null || ch === null) { valido = false; return; }
      var cta = campo(tr, "cuenta").value.trim();
      if (!cta && cd === 0n && ch === 0n) return;                 // línea en blanco: no cuenta
      lineas += 1;
      var ambos = cd > 0n && ch > 0n, ninguno = cd === 0n && ch === 0n;
      d.classList.toggle("mal", ambos || ninguno); h.classList.toggle("mal", ambos || ninguno);
      if (ambos || ninguno || !cta) valido = false;
      cargos += cd; abonos += ch;
    });
    var dif = cargos - abonos, eDif = document.getElementById("t_dif");
    document.getElementById("t_cargos").textContent = fmt(cargos);
    document.getElementById("t_abonos").textContent = fmt(abonos);
    eDif.textContent = fmt(dif < 0n ? -dif : dif);
    eDif.className = dif === 0n ? "bien" : "mal";
    bRevisar.disabled = !(valido && dif === 0n && cargos > 0n && lineas >= 2);
  }

  function nuevaFila(despuesDe) {
    var tr = plantilla.content.firstElementChild.cloneNode(true);
    if (despuesDe && despuesDe.nextSibling) tbody.insertBefore(tr, despuesDe.nextSibling); else tbody.appendChild(tr);
    totales();
    campo(tr, "cuenta").focus();
    return tr;
  }

  function mostrarCuenta(tr, d) {
    var nom = tr.querySelector(".nom");
    if (d && d.ok) {
      campo(tr, "cuenta").value = d.codigo;
      nom.textContent = d.nombre + (d.tercero ? " · " + d.tercero : "") + (d.moneda !== "MXN" ? " · " + d.moneda : "");
      nom.classList.remove("err");
      tr.classList.toggle("ext", d.moneda !== "MXN");
    } else {
      nom.textContent = d ? d.mensaje : "";
      nom.classList.toggle("err", !!d);
      tr.classList.remove("ext");
    }
  }
  function consultar(tr) {
    var v = campo(tr, "cuenta").value.trim();
    if (!v) { mostrarCuenta(tr, null); totales(); return; }
    fetch(form.dataset.consulta + "?codigo=" + encodeURIComponent(v), { headers: { "X-Requested-With": "fetch" } })
      .then(function (r) { return r.json(); }).then(function (d) { mostrarCuenta(tr, d); totales(); })
      .catch(function () { /* sin red: el servidor valida al enviar */ });
  }

  function abrirF3(tr) {
    filaF3 = tr || tbody.querySelector("tr");
    var v = campo(filaF3, "cuenta").value.trim();
    f3q.value = v; f3res.innerHTML = "";
    dlg.showModal(); f3q.focus(); f3q.select();
    f3q.dispatchEvent(new Event("buscar"));
  }
  function elegir(boton) {
    mostrarCuenta(filaF3, { ok: true, codigo: boton.dataset.codigo, nombre: boton.dataset.nombre, moneda: boton.dataset.moneda, tercero: "" });
    dlg.close(); consultar(filaF3); campo(filaF3, "concepto_linea").focus();
  }

  tbody.addEventListener("input", function (e) { if (e.target.classList.contains("imp") || e.target.name === "cuenta") totales(); });
  tbody.addEventListener("focusout", function (e) { if (e.target.name === "cuenta") consultar(e.target.closest("tr")); });
  tbody.addEventListener("click", function (e) {
    if (!e.target.classList.contains("quitar")) return;
    var tr = e.target.closest("tr");
    if (filas().length > 2) tr.remove(); else tr.querySelectorAll("input").forEach(function (i) { i.value = ""; });
    totales();
  });
  document.getElementById("agregar").addEventListener("click", function () { nuevaFila(null); });
  f3q.addEventListener("input", function () { f3res.innerHTML = ""; });      // Enter nunca elige un resultado de la búsqueda anterior
  f3res.addEventListener("click", function (e) { var b = e.target.closest("button"); if (b) elegir(b); });
  dlg.addEventListener("keydown", function (e) {
    var botones = Array.prototype.slice.call(f3res.querySelectorAll("button")), i = botones.indexOf(document.activeElement);
    if (e.key === "ArrowDown") { e.preventDefault(); (botones[i + 1] || botones[0] || f3q).focus(); }
    if (e.key === "ArrowUp") { e.preventDefault(); (i > 0 ? botones[i - 1] : f3q).focus(); }
    if (e.key === "Enter" && document.activeElement === f3q) { e.preventDefault(); if (botones[0]) elegir(botones[0]); }
  });
  document.addEventListener("keydown", function (e) {
    var tr = document.activeElement && document.activeElement.closest ? document.activeElement.closest("#lineas tbody tr") : null;
    if (e.key === "Insert") { e.preventDefault(); nuevaFila(tr); }
    else if (e.key === "F3") { e.preventDefault(); if (!dlg.open) abrirF3(tr); }
    else if (e.altKey && e.key.toLowerCase() === "v") { e.preventDefault(); if (!bRevisar.disabled) form.requestSubmit(bRevisar); }
  });
  form.addEventListener("submit", function (e) { totales(); if (bRevisar.disabled) e.preventDefault(); });
  form.addEventListener("keydown", function (e) {                 // Enter avanza de campo, como en CONTPAQi; no envía a medias
    if (e.key !== "Enter" || e.target.tagName !== "INPUT") return;
    e.preventDefault();
    var campos = Array.prototype.slice.call(form.querySelectorAll("input:not([type=hidden]),select,button.p")).filter(function (x) { return x.offsetParent !== null && x.tabIndex !== -1; });
    var sig = campos[campos.indexOf(e.target) + 1];
    if (sig) sig.focus();
  });

  totales();
  var primero = form.querySelector('[name="concepto"]');
  if (primero && !primero.value) primero.focus();
})();
