// Copy buttons: put the button's data-copy text (an instance ID) on the
// clipboard, with "Copied" feedback beside the button's icon and for screen
// readers.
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

  function show(button, ok) {
    var msg = button.querySelector(".copy-msg");
    clearTimeout(button._copyTimer);
    button.classList.remove("copied", "failed");
    button.classList.add(ok ? "copied" : "failed");
    if (msg) { msg.textContent = ok ? "Copied" : "Failed"; msg.hidden = false; }
    if (status) status.textContent = ok ? "Copied " + button.getAttribute("data-copy") : "Copying failed";
    button._copyTimer = setTimeout(function () {
      button.classList.remove("copied", "failed");
      if (msg) { msg.hidden = true; msg.textContent = ""; }
    }, 1500);
  }

  document.addEventListener("click", function (ev) {
    var button = ev.target.closest && ev.target.closest("button.copy[data-copy]");
    if (!button) return;
    ev.preventDefault();
    copy(button.getAttribute("data-copy")).then(function () { show(button, true); },
                                                function () { show(button, false); });
  });
})();
