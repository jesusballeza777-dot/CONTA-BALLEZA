/* Sólo presentación. La empresa y la selección vienen del servidor. */
(() => {
  "use strict";
  const menu = document.getElementById("modulos");
  const toggle = document.getElementById("abrir_menu");
  const active = menu.querySelector("a.on");
  const compact = matchMedia("(max-width: 1279px)");
  const bar = document.querySelector(".bar");
  if (active) active.setAttribute("aria-current", "page");

  function displayMenu(open) {
    menu.hidden = !open;
    toggle.setAttribute("aria-expanded", String(open));
    if (open && active) menu.scrollTop = Math.max(0, active.offsetTop - menu.clientHeight / 2);
  }
  function layout() {
    toggle.hidden = !compact.matches;
    displayMenu(!compact.matches);
  }
  layout();
  compact.addEventListener("change", layout);
  toggle.addEventListener("click", () => {
    displayMenu(menu.hidden);
    if (!menu.hidden) (active || menu.querySelector("a")).focus();
  });
  document.addEventListener("keydown", e => {
    if (e.key === "Escape" && compact.matches && !menu.hidden && !document.querySelector("dialog[open]")) {
      displayMenu(false);
      toggle.focus();
    }
  });
  document.querySelector(".salto").addEventListener("click", () => {
    if (compact.matches) displayMenu(false);
  });
  // Una lista excepcional de sucursales no debe tapar la zona de trabajo.
  new ResizeObserver(() => {
    bar.classList.toggle("alta", bar.offsetHeight > 100);
  }).observe(bar);
})();
