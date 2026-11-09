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
