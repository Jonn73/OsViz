// Console icons (osviz/_console.html): open /console/<id> in one popup window
// ("osviz-console", reused for every instance) instead of a tab. Delegated, so
// icons added later (side panels, refreshed tables) work too. Loaded on every
// page by _nav.html; without JavaScript the link's target opens a new tab.
(function () {
  "use strict";
  var FEATURES = "popup,width=980,height=720,resizable,scrollbars";
  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var link = ev.target.closest && ev.target.closest("a[data-console]");
    if (!link) return;
    var win = window.open(link.href, link.target || "osviz-console", FEATURES);
    if (!win) return;  // popup blocked: let the link open normally
    ev.preventDefault();
    ev.stopPropagation();  // don't also toggle a card or row the icon sits in
    win.focus();
  });
})();
