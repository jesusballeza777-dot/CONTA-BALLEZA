/* F03.3 · Bandeja «Por validar» (B-16): una ficha, una decisión, con teclado.
   Alt+V valida ESTA póliza y abre la siguiente · Alt+E corrige la clasificación · Alt+A pide una aclaración ·
   Alt+D despliega todo lo plegado de la ficha ágil (F14.6: lo igual se pliega, no se oculta).
   Ningún atajo publica más de una póliza: Alt+V envía el único formulario de la ficha, una sola vez. */
(function () {
  "use strict";
  var validar = document.getElementById("validar"), bv = document.getElementById("btn_validar");
  var be = document.getElementById("btn_editar"), ba = document.getElementById("btn_aclarar");
  var aclarar = document.getElementById("aclarar"), corregir = document.getElementById("corregir");
  var enviado = false;

  function unaVez(form) {
    if (!form) return;
    form.addEventListener("submit", function (e) {
      if (enviado) { e.preventDefault(); return; }                 // un clic o una tecla, una decisión
      enviado = true;
      setTimeout(function () { form.querySelectorAll("button").forEach(function (b) { b.disabled = true; }); }, 0);
    });
  }
  unaVez(validar); unaVez(aclarar); unaVez(corregir);

  function editar() {
    if (!corregir || !be || be.disabled) return;
    corregir.querySelectorAll(".edicion").forEach(function (x) { x.hidden = false; });
    var primero = corregir.querySelector('input[name^="cuenta_"]');
    if (primero) primero.focus();
  }
  function preguntar() {
    if (!aclarar || !ba || ba.disabled) return;
    aclarar.hidden = false;
    document.getElementById("pregunta").focus();
  }
  function desplegar() {
    document.querySelectorAll("details.pliegue").forEach(function (d) { d.open = true; });
  }
  var bd = document.getElementById("btn_desplegar");
  if (bd) bd.addEventListener("click", desplegar);
  if (be) be.addEventListener("click", editar);
  if (ba) ba.addEventListener("click", preguntar);

  document.addEventListener("keydown", function (e) {
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    var k = e.key.toLowerCase();
    if (k === "v") { e.preventDefault(); if (validar && bv && !bv.disabled && !enviado) validar.requestSubmit(bv); }
    if (k === "e") { e.preventDefault(); editar(); }
    if (k === "a") { e.preventDefault(); preguntar(); }
    if (k === "d") { e.preventDefault(); desplegar(); }
  });
  if (bv && !bv.disabled) bv.focus();
})();
