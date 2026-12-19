// Popups (<dialog>) and small helpers. No inline scripts: the site's security policy forbids them.
(function () {
  function byId(id) { return document.getElementById(id); }
  document.addEventListener("click", function (e) {
    var t = e.target;
    var opener = t.closest && t.closest("[data-open]");
    if (opener) {
      var d = byId(opener.getAttribute("data-open"));
      if (d && d.showModal && !d.open) d.showModal();
      return;
    }
    var closer = t.closest && t.closest("[data-close]");
    if (closer) {
      var dd = closer.closest("dialog");
      if (dd) dd.close();
      return;
    }
    if (t.tagName === "DIALOG" && t.open) { t.close(); return; }  // click on the dimmed backdrop
    var copier = t.closest && t.closest("[data-copy]");
    if (copier && navigator.clipboard) {
      navigator.clipboard.writeText(copier.getAttribute("data-copy")).then(function () {
        var old = copier.getAttribute("title");
        copier.setAttribute("title", "Copied!");
        copier.classList.add("done");
        setTimeout(function () { copier.classList.remove("done"); if (old) copier.setAttribute("title", old); }, 1400);
      });
      return;
    }
    // close any open row menu when clicking elsewhere
    var menus = document.querySelectorAll("details.gd-menu[open]");
    for (var i = 0; i < menus.length; i++) if (!menus[i].contains(t)) menus[i].open = false;
  });
  var auto = document.querySelector("dialog[data-autoopen]");
  if (auto && auto.showModal) auto.showModal();
})();

// Ask before a form marked data-confirm is sent (e.g. ending a Gate Pass cover).
document.addEventListener("submit", function (e) {
  var f = e.target;
  if (f && f.getAttribute && f.getAttribute("data-confirm") && !window.confirm(f.getAttribute("data-confirm"))) {
    e.preventDefault();
  }
}, true);
