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
// Suite-wide loading overlay. Pages are rendered on the server after querying
// OpenStack, so following a link or submitting a form can leave the old page on
// screen for a while. After a short delay this covers it with a "Loading…" card
// (spinner, message, elapsed time, Cancel). The message comes from the nearest
// data-loading attribute on the link/form or an ancestor; data-no-loading opts out.
(function () {
  "use strict";
  var DELAY_MS = 250;       // fast pages never show the overlay
  var SLOW_HINT_S = 10;     // then explain that big clouds take a while
  var overlay = null, showTimer = null, tickTimer = null;

  function build() {
    overlay = document.createElement("div");
    overlay.className = "loading-overlay";
    overlay.hidden = true;
    overlay.setAttribute("role", "status");
    overlay.setAttribute("aria-live", "polite");
    overlay.innerHTML =
      '<div class="loading-card">' +
      '<div class="spinner" aria-hidden="true"></div>' +
      '<div class="loading-title"></div>' +
      '<div class="loading-elapsed"></div>' +
      '<div class="loading-hint" hidden>Still working. Large clouds can take a while.</div>' +
      '<button type="button" class="loading-cancel">Cancel</button>' +
      "</div>";
    overlay.querySelector(".loading-cancel").addEventListener("click", function () {
      window.stop();
      hide();
    });
    document.body.appendChild(overlay);
  }

  function show(message) {
    if (!overlay) build();
    var started = Date.now();
    overlay.querySelector(".loading-title").textContent = message;
    var elapsed = overlay.querySelector(".loading-elapsed");
    var hint = overlay.querySelector(".loading-hint");
    function tick() {
      var s = Math.round((Date.now() - started) / 1000);
      elapsed.textContent = s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
      hint.hidden = s < SLOW_HINT_S;
    }
    clearTimeout(showTimer);
    showTimer = setTimeout(function () {
      tick();
      overlay.hidden = false;
      document.documentElement.classList.add("is-loading");
      tickTimer = setInterval(tick, 1000);
    }, DELAY_MS);
  }

  function hide() {
    clearTimeout(showTimer);
    clearInterval(tickTimer);
    if (overlay) overlay.hidden = true;
    document.documentElement.classList.remove("is-loading");
  }

  function messageFor(el) {
    var holder = el.closest("[data-loading]");
    return (holder && holder.dataset.loading) || "Loading…";
  }

  function sameSiteNavigation(url) {
    if (url.origin !== location.origin || !/^https?:$/.test(url.protocol)) return false;
    // A link to a fragment of this same page doesn't load anything.
    return !(url.pathname === location.pathname && url.search === location.search && url.hash);
  }

  // Listen on window so every page script (on elements or document) has already
  // run and had the chance to handle the click itself (preventDefault).
  window.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var a = ev.target.closest && ev.target.closest("a[href]");
    if (!a || a.hasAttribute("download") || a.closest("[data-no-loading]")) return;
    if (a.target && a.target !== "_self") return;
    if (sameSiteNavigation(new URL(a.href, location.href))) show(messageFor(a));
  });

  window.addEventListener("submit", function (ev) {
    var form = ev.target;
    if (ev.defaultPrevented || form.closest("[data-no-loading]")) return;
    if (form.target && form.target !== "_self") return;
    if (sameSiteNavigation(new URL(form.action || location.href, location.href))) show(messageFor(form));
  });

  // Coming back with the Back button can restore this page with the overlay up.
  window.addEventListener("pageshow", hide);
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && overlay && !overlay.hidden) hide();
  });
})();
