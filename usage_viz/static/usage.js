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
// Sorting, filtering and expand/collapse for the usage pages (ported from
// hypervisor_usage.py's inline scripts, wired with event delegation instead of
// onclick attributes).
(function () {
  "use strict";

  // Expandable lists: clicking a heading sorts by that column; clicking it again
  // reverses. Numeric columns start descending (busiest first), names ascending.
  function sortList(button) {
    var head = button.closest(".list-head");
    var list = head.parentElement;
    var key = button.dataset.key;
    var dir;
    if (head.dataset.sortKey === key) {
      dir = head.dataset.sortDir === "asc" ? "desc" : "asc";
    } else {
      dir = key === "name" ? "asc" : "desc";
    }
    head.dataset.sortKey = key;
    head.dataset.sortDir = dir;
    head.querySelectorAll("[aria-sort]").forEach(function (h) { h.setAttribute("aria-sort", "none"); });
    button.parentElement.setAttribute("aria-sort", dir === "asc" ? "ascending" : "descending");

    var sign = dir === "asc" ? 1 : -1;
    var items = Array.from(list.querySelectorAll(":scope > details"));
    items.sort(function (a, b) {
      var byName = a.dataset.name.localeCompare(b.dataset.name, undefined, { numeric: true });
      if (key === "name") return sign * byName;
      return sign * (Number(a.dataset[key]) - Number(b.dataset[key])) || byName;
    });
    items.forEach(function (d) { list.appendChild(d); });
  }

  // Instance tables: sort on each cell's data-sort value; blank values always go last.
  function sortTable(button) {
    var th = button.closest("th");
    var tbody = th.closest("table").tBodies[0];
    var col = Array.prototype.indexOf.call(th.parentElement.children, th);
    var dir = th.getAttribute("aria-sort") === "ascending" ? "descending" : "ascending";
    th.parentElement.querySelectorAll("th").forEach(function (h) { h.setAttribute("aria-sort", "none"); });
    th.setAttribute("aria-sort", dir);
    var sign = dir === "ascending" ? 1 : -1;
    var rows = Array.from(tbody.rows);
    rows.sort(function (a, b) {
      var x = a.cells[col].dataset.sort, y = b.cells[col].dataset.sort;
      if (x === y) return 0;  // stable sort keeps the previous order for ties
      if (!x) return 1;
      if (!y) return -1;
      return sign * x.localeCompare(y, undefined, { numeric: true });
    });
    rows.forEach(function (r) { tbody.appendChild(r); });
  }

  // The state filter applies to every table on the page.
  function filterState(value) {
    document.querySelectorAll("select.state-filter").forEach(function (s) { s.value = value; });
    document.querySelectorAll("table.filterable").forEach(function (table) {
      var rows = Array.from(table.tBodies[0].rows);
      var shown = 0;
      rows.forEach(function (r) {
        var match = !value || r.dataset.status === value;
        r.hidden = !match;
        if (match) shown++;
      });
      var size = table.closest("details");
      size.querySelector(".shown").textContent =
        value ? " · " + shown + " of " + rows.length + " shown" : "";
      table.closest(".scroll").hidden = shown === 0;
    });
  }

  function setAll(open) {
    document.querySelectorAll("details.hv, details.flavor").forEach(function (d) { d.open = open; });
  }

  // Open the size a link points at (the flavors page links to <type>#size-N).
  function openLinked() {
    var target = location.hash && document.getElementById(location.hash.slice(1));
    if (target && target.tagName === "DETAILS") {
      target.open = true;
      target.scrollIntoView();
    }
  }

  // -- Floating hypervisor panel -------------------------------------------
  var panel = document.getElementById("usage-panel");
  var panelBody = panel && panel.querySelector(".usage-panel-body");
  var opener = null;      // the link that opened the panel, for focus on close
  var request = 0;        // ignore responses to links clicked before the latest one

  function openPanel(link) {
    var id = ++request;
    if (opener) opener.classList.remove("active");
    opener = link;
    link.classList.add("active");
    panel.querySelector("#usage-panel-title").textContent = link.dataset.title || link.textContent;
    panel.querySelector(".usage-panel-page").href = link.href;
    panelBody.innerHTML = '<div class="panel-loading"><div class="spinner" aria-hidden="true"></div>Loading…</div>';
    var wasHidden = panel.hidden;
    panel.hidden = false;
    if (wasHidden) panel.querySelector(".usage-panel-close").focus({ preventScroll: true });
    fetch(link.dataset.panel, { headers: { Accept: "text/html" }, cache: "no-store" })
      .then(function (r) { return r.text().then(function (html) { return { status: r.status, html: html }; }); })
      .then(function (res) {
        if (id !== request) return;
        // 200 details, 202 "collecting" and 502 error are fragments rendered (and
        // escaped) by this app's templates; anything else gets a plain message.
        if (res.status === 200 || res.status === 202 || res.status === 502) {
          panelBody.innerHTML = res.html;
          if (window.osvizCopy) window.osvizCopy.refresh(panelBody);  // re-mark what is on the clipboard
        } else if (res.status === 404) {
          panelBody.innerHTML = '<p class="panel-message">This hypervisor is no longer in the usage data. ' +
            "Reload the page to see the latest data.</p>";
        } else {
          panelBody.innerHTML = '<p class="panel-message">Could not load the details (HTTP ' + res.status + ").</p>";
        }
        panelBody.scrollTop = 0;
      })
      .catch(function () {
        if (id === request) panelBody.innerHTML = '<p class="panel-message">Could not reach the server.</p>';
      });
  }

  function closePanel() {
    if (!panel || panel.hidden) return;
    panel.hidden = true;
    request++;
    if (opener) {
      opener.classList.remove("active");
      opener.focus({ preventScroll: true });
      opener = null;
    }
  }

  if (panel) {
    panel.querySelector(".usage-panel-close").addEventListener("click", closePanel);
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closePanel();
    });
    // Drag by the header (not on small screens, where the panel fills the screen).
    var head = panel.querySelector(".usage-panel-head");
    var drag = null;
    head.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0 || ev.target.closest("a, button") || window.matchMedia("(max-width: 640px)").matches) return;
      var r = panel.getBoundingClientRect();
      drag = { dx: ev.clientX - r.left, dy: ev.clientY - r.top, w: r.width };
      head.setPointerCapture(ev.pointerId);
      panel.classList.add("dragging");
    });
    head.addEventListener("pointermove", function (ev) {
      if (!drag) return;
      panel.style.left = Math.min(Math.max(ev.clientX - drag.dx, 0), window.innerWidth - Math.min(drag.w, 120)) + "px";
      panel.style.top = Math.min(Math.max(ev.clientY - drag.dy, 0), window.innerHeight - 40) + "px";
      panel.style.right = "auto";
    });
    head.addEventListener("pointerup", function () {
      drag = null;
      panel.classList.remove("dragging");
    });
  }

  document.addEventListener("click", function (ev) {
    var link = ev.target.closest("a.hv-link[data-panel]");
    if (link && panel && ev.button === 0 && !ev.metaKey && !ev.ctrlKey && !ev.shiftKey && !ev.altKey) {
      ev.preventDefault();  // also keeps the loading overlay away
      if (opener === link && !panel.hidden) closePanel();
      else openPanel(link);
      return;
    }
    var b = ev.target.closest("button");
    if (!b) return;
    if (b.dataset.setAll) setAll(b.dataset.setAll === "true");
    else if (b.classList.contains("sort") && b.dataset.key) sortList(b);
    else if (b.classList.contains("sort") && b.hasAttribute("data-sort-table")) sortTable(b);
  });
  document.addEventListener("change", function (ev) {
    if (ev.target.matches("select.state-filter")) filterState(ev.target.value);
    else if (ev.target.matches("select[data-autosubmit]")) ev.target.form.requestSubmit();
  });
  window.addEventListener("hashchange", openLinked);
  openLinked();
})();
