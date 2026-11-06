// Copy buttons: put the button's data-copy text (an instance ID) on the
// clipboard. The button whose ID was copied last keeps a coloured background
// (.in-clipboard) until another one is copied; a failed copy flashes red. The
// icon itself never changes. Screen readers hear the result via #copy-status.
// navigator.clipboard needs a secure context (HTTPS or localhost); elsewhere
// it falls back to a hidden textarea and execCommand("copy").
(function () {
  "use strict";
  var status = document.getElementById("copy-status");

  function fallback(text) {
    var area = document.createElement("textarea");
    area.value = text;
    area.setAttribute("readonly", "");
    area.style.position = "fixed";
    area.style.opacity = "0";
    document.body.appendChild(area);
    area.select();
    var ok = false;
    try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
    document.body.removeChild(area);
    return ok ? Promise.resolve() : Promise.reject(new Error("copy refused"));
  }

  function copy(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).catch(function () { return fallback(text); });
    }
    return fallback(text);
  }

  var TITLE = "Copy the instance ID";

  function show(button, ok) {
    var id = button.getAttribute("data-copy");
    if (ok) {
      document.querySelectorAll("button.copy.in-clipboard").forEach(function (b) {
        b.classList.remove("in-clipboard");
        b.title = TITLE;
      });
      button.classList.add("in-clipboard");
      button.title = "This instance ID is on the clipboard";
    } else {
      clearTimeout(button._failTimer);
      button.classList.add("failed");
      button._failTimer = setTimeout(function () { button.classList.remove("failed"); }, 1500);
    }
    if (status) status.textContent = ok ? "Copied " + id : "Copying failed";
  }

  document.addEventListener("click", function (ev) {
    var button = ev.target.closest && ev.target.closest("button.copy[data-copy]");
    if (!button) return;
    ev.preventDefault();
    copy(button.getAttribute("data-copy")).then(function () { show(button, true); },
                                                function () { show(button, false); });
  });
})();
