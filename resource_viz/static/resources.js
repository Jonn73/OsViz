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
// Resource inventory: filter the hypervisor grid as you type. The server applies
// the same filter for ?filter= (a case-insensitive substring of the cell's name or
// compute host, from data-search), so links and the no-JS form give the same result.
// The URL keeps the filter (replaceState), so a reload or shared link shows the same.
(function () {
  "use strict";
  var input = document.getElementById("filter");
  var grid = document.querySelector("[data-grid]");
  if (!input || !grid) return;
  var cells = grid.querySelectorAll(".cell");
  var shown = document.querySelector("[data-shown]");
  var noMatch = document.querySelector(".no-match");
  var noMatchText = document.querySelector("[data-filter-text]");

  function apply() {
    var text = input.value.trim().toLowerCase();
    var count = 0;
    cells.forEach(function (cell) {
      var on = !text || (cell.dataset.search || "").indexOf(text) !== -1;
      cell.hidden = !on;
      if (on) count++;
    });
    if (shown) shown.textContent = count;
    if (noMatch) noMatch.hidden = count > 0;
    if (noMatchText) noMatchText.textContent = input.value.trim();
    var url = new URL(location.href);
    if (text) url.searchParams.set("filter", input.value.trim());
    else url.searchParams.delete("filter");
    history.replaceState(null, "", url);
  }

  // An open Details makes its cell span the whole row (CSS); mark it for browsers without :has(),
  // and keep the cell in view.
  grid.addEventListener("toggle", function (ev) {
    var details = ev.target;
    if (!details.classList || !details.classList.contains("cell-details")) return;
    var cell = details.closest(".cell");
    cell.classList.toggle("expanded", details.open);
    cell.scrollIntoView({ block: "nearest" });  // spanning (or shrinking back) moves it
  }, true);  // toggle doesn't bubble

  // "Close details" at the end of a long Details: same as clicking its summary.
  grid.addEventListener("click", function (ev) {
    var button = ev.target.closest("[data-close-details]");
    if (!button) return;
    var details = button.closest("details");
    details.open = false;
    details.querySelector("summary").focus();
  });

  input.addEventListener("input", apply);
  input.form.addEventListener("submit", function (ev) {
    ev.preventDefault();  // already applied while typing; no need to query Placement again
    apply();
  });
  input.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && input.value) {
      input.value = "";
      apply();
    }
  });
})();
