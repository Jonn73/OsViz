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
// The "collecting usage data" page: poll the status endpoint until the
// background collection finishes, then load the page that was asked for.
(function () {
  "use strict";
  var box = document.querySelector(".collecting");
  if (!box) return;
  var POLL_MS = 2000, SLOW_HINT_S = 20;
  var started = Date.now();
  var elapsed = box.querySelector(".loading-elapsed");
  var hint = box.querySelector(".loading-hint");
  var title = box.querySelector(".loading-title");
  var spinner = box.querySelector(".spinner");
  var errorBox = box.querySelector(".loading-error");
  var retry = box.querySelector(".retry");
  var failures = 0;

  function tick() {
    var s = Math.round((Date.now() - started) / 1000);
    elapsed.textContent = s < 60 ? s + " s" : Math.floor(s / 60) + " min " + (s % 60) + " s";
    hint.hidden = s < SLOW_HINT_S || !errorBox.hidden;
  }

  function showError(message) {
    title.textContent = "Collecting usage data failed";
    spinner.hidden = true;
    errorBox.textContent = message;
    errorBox.hidden = false;
    retry.hidden = false;
    hint.hidden = true;
  }

  function poll() {
    fetch(box.dataset.statusUrl, { headers: { Accept: "application/json" }, cache: "no-store" })
      .then(function (r) { return r.json(); })
      .then(function (state) {
        failures = 0;
        if (state.state === "ready") { location.replace(box.dataset.next); return; }
        if (state.state === "error") { showError(state.error || "Collection failed."); return; }
        setTimeout(poll, POLL_MS);
      })
      .catch(function () {
        // The server may be restarting; keep trying for a while.
        if (++failures > 15) { showError("Lost contact with the server. Reload the page to try again."); return; }
        setTimeout(poll, POLL_MS * 2);
      });
  }

  if (errorBox.hidden) {
    tick();
    setInterval(tick, 1000);
    setTimeout(poll, POLL_MS);
  }
})();
