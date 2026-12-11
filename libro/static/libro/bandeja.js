/* F03.3 · Bandeja «Por validar» (B-16): una ficha, una decisión, con teclado.
   Alt+V valida ESTA póliza y abre la siguiente · Alt+E corrige la clasificación · Alt+A pide una aclaración.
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
  if (be) be.addEventListener("click", editar);
  if (ba) ba.addEventListener("click", preguntar);

  document.addEventListener("keydown", function (e) {
    if (!e.altKey || e.ctrlKey || e.metaKey) return;
    var k = e.key.toLowerCase();
    if (k === "v") { e.preventDefault(); if (validar && bv && !bv.disabled && !enviado) validar.requestSubmit(bv); }
    if (k === "e") { e.preventDefault(); editar(); }
    if (k === "a") { e.preventDefault(); preguntar(); }
  });
  if (bv && !bv.disabled) bv.focus();
})();
