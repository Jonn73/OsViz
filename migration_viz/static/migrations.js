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
// Refreshes the migrations table every data-refresh seconds (and on "Refresh
// now") by fetching data-url and swapping it in, and ticks the "running for"
// times every second in between. Refreshing pauses while the tab is hidden and
// catches up when it is shown again. Without JavaScript, a <noscript> meta
// refresh reloads the page instead.
(function () {
  "use strict";
  var box = document.getElementById("migration-data");
  if (!box) return;
  var url = box.getAttribute("data-url");
  var every = parseInt(box.getAttribute("data-refresh"), 10) || 30;
  var stateEl = document.getElementById("refresh-state");
  var status = stateEl.parentNode;
  var button = document.getElementById("refresh-now");
  var next = every, busy = false, last = Date.now();
  var skew = 0;  // server clock minus browser clock, so the running times match Nova's

  function syncClock() {
    var el = box.querySelector("[data-server-now]");
    var server = el && Date.parse(el.getAttribute("data-server-now"));
    if (server) skew = server - Date.now();
  }

  function pad(n) { return n < 10 ? "0" + n : String(n); }

  // Same format as the server's viewmodel.duration().
  function duration(seconds) {
    seconds = Math.max(0, Math.floor(seconds));
    var h = Math.floor(seconds / 3600), m = Math.floor(seconds % 3600 / 60), s = seconds % 60;
    if (h) return h + "h " + pad(m) + "m " + pad(s) + "s";
    return m ? m + "m " + pad(s) + "s" : s + "s";
  }

  function tick() {
    box.querySelectorAll(".elapsed[data-since]").forEach(function (el) {
      var since = Date.parse(el.getAttribute("data-since"));
      if (!isNaN(since)) el.textContent = duration((Date.now() + skew - since) / 1000);
    });
  }

  function showState(text, failed) {
    stateEl.textContent = text;
    status.classList.toggle("failed", !!failed);
  }

  function refresh() {
    if (busy) return;
    busy = true;
    showState("Refreshing…");
    fetch(url, {headers: {Accept: "text/html"}, cache: "no-store"})
      .then(function (r) {
        return r.text().then(function (html) {
          // A 502 still carries the table fragment with the error message.
          if (!r.ok && html.indexOf("alert") < 0) throw new Error("HTTP " + r.status);
          box.innerHTML = html;
          if (window.osvizCopy) window.osvizCopy.refresh(box);  // keep the copied ID marked
          last = Date.now();
          syncClock();
          tick();
          showState(r.ok ? "Updated " + new Date().toLocaleTimeString() : "Refresh failed; retrying", !r.ok);
        });
      })
      .catch(function () {
        showState("Refresh failed; retrying", true);
      })
      .finally(function () {
        busy = false;
        next = every;
      });
  }

  setInterval(function () {
    tick();
    if (document.hidden) return;
    next -= 1;
    if (next <= 0) refresh();
    else if (!busy && !status.classList.contains("failed")) {
      showState("Updated " + new Date(last).toLocaleTimeString() + " · next refresh in " + next + " s");
    }
  }, 1000);

  syncClock();
  document.addEventListener("visibilitychange", function () {
    if (!document.hidden && Date.now() - last > every * 1000) refresh();
  });
  button.addEventListener("click", refresh);
})();
