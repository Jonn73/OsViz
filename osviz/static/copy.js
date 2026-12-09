/*
 * SPDX-License-Identifier: GPL-3.0-or-later
 * This file is part of OpenStack Visualiser (osviz).
 *
 * osviz is free software: you can redistribute it and/or modify it under the terms of the
 * GNU General Public License as published by the Free Software Foundation, either version 3
 * of the License, or (at your option) any later version.
 *
 * osviz is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without
 * even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
 * GNU General Public License for more details. You should have received a copy of it in the
 * LICENSE file; if not, see <https://www.gnu.org/licenses/>.
 */
// Copy buttons (osviz/_copy.html): put a button's data-copy text (an ID or a
// command line) on the clipboard. Buttons with the text copied last keep a
// coloured background (.in-clipboard) until something else is copied; a failed
// copy flashes red. The icon itself never changes. Screen readers hear the
// result via #copy-status (created if the page has none).
// navigator.clipboard needs a secure context (HTTPS or localhost); elsewhere
// it falls back to a hidden textarea and execCommand("copy").
// Pages that add buttons later (e.g. cloned into a side panel) call
// window.osvizCopy.refresh(root) so the copied one shows as such again.
(function () {
  "use strict";
  var copied = null;   // the text this page put on the clipboard last

  function statusEl() {
    var el = document.getElementById("copy-status");
    if (!el) {
      el = document.createElement("p");
      el.id = "copy-status";
      el.className = "visually-hidden";
      el.setAttribute("aria-live", "polite");
      document.body.appendChild(el);
    }
    return el;
  }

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

  function mark(button, on) {
    if (button.dataset.title === undefined) button.dataset.title = button.title;
    button.classList.toggle("in-clipboard", on);
    button.title = on ? "This is on the clipboard" : button.dataset.title;
  }

  // Mark the buttons under root whose text is the one copied last, and only those.
  function refresh(root) {
    (root || document).querySelectorAll("button.copy[data-copy]").forEach(function (b) {
      var on = copied !== null && b.getAttribute("data-copy") === copied;
      if (on || b.classList.contains("in-clipboard")) mark(b, on);
    });
  }

  function show(button, ok) {
    var text = button.getAttribute("data-copy");
    if (ok) {
      copied = text;
      refresh(document);
    } else {
      clearTimeout(button._failTimer);
      button.classList.add("failed");
      button._failTimer = setTimeout(function () { button.classList.remove("failed"); }, 1500);
    }
    statusEl().textContent = ok ? "Copied " + text : "Copying failed";
  }

  document.addEventListener("click", function (ev) {
    var button = ev.target.closest && ev.target.closest("button.copy[data-copy]");
    if (!button) return;
    ev.preventDefault();
    copy(button.getAttribute("data-copy")).then(function () { show(button, true); },
                                                function () { show(button, false); });
  });

  window.osvizCopy = { refresh: refresh };
})();
