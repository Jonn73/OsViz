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
// Provider network commands: rewrite the commands as the form changes (/networks/commands
// renders them; only #net-output is replaced, so the inputs keep focus), keep the form in the
// URL, and filter the project list as you type. Without JavaScript the form's button submits
// it to the page.
(function () {
  "use strict";
  var form = document.querySelector("[data-network-form]");
  if (!form) return;
  var output = document.getElementById("net-output");

  // Projects: the filter hides non-matching ones (chosen ones stay), and the count follows.
  var filter = form.querySelector("[data-project-filter]");
  var list = form.querySelector("[data-project-list]");
  var count = form.querySelector("[data-project-count]");
  function applyFilter() {
    if (!list) return;
    var words = (filter && filter.value || "").toLowerCase().split(/\s+/).filter(Boolean);
    list.querySelectorAll("li").forEach(function (li) {
      var box = li.querySelector("input");
      var text = li.dataset.search || "";
      li.hidden = !(box.checked || words.every(function (w) { return text.indexOf(w) !== -1; }));
    });
  }
  function updateCount() {
    if (count) count.textContent = form.querySelectorAll('input[name="project"]:checked').length + " chosen";
  }
  if (filter) {
    filter.addEventListener("input", applyFilter);
    filter.addEventListener("keydown", function (ev) { if (ev.key === "Enter") ev.preventDefault(); });
  }

  var reset = form.querySelector("[data-reset-dns]");
  if (reset) {
    reset.addEventListener("click", function () {
      form.elements.dns.value = reset.dataset.resetDns;
      schedule();
    });
  }

  if (!window.fetch || !window.URLSearchParams || !window.FormData) return;
  var ask = 0;
  var timer = null;

  function query() {
    var params = new URLSearchParams();
    new FormData(form).forEach(function (value, key) { params.append(key, value); });
    return params.toString();
  }

  function update() {
    var mine = ++ask;
    var q = query();
    var url = new URL(location.href);
    url.search = "?" + q;
    history.replaceState(null, "", url);
    form.parentNode.classList.add("working");
    fetch(form.dataset.fragment + "?" + q, { headers: { Accept: "text/html" } })
      .then(function (r) { return r.text().then(function (html) { return { ok: r.ok, html: html }; }); })
      .then(function (res) {
        if (mine !== ask) return;
        form.parentNode.classList.remove("working");
        output.innerHTML = res.html;  // a server-rendered fragment (escaped by Jinja)
        if (window.osvizCopy) window.osvizCopy.refresh(output);
      })
      .catch(function (err) {
        if (mine !== ask) return;
        form.parentNode.classList.remove("working");
        output.textContent = "";
        var p = document.createElement("p");
        p.className = "alert";
        p.textContent = "Couldn't write the commands: " + err;
        output.appendChild(p);
      });
  }

  function schedule() {
    clearTimeout(timer);
    timer = setTimeout(update, 250);
  }

  form.addEventListener("input", function (ev) {
    if (ev.target.matches("[data-project-filter]")) return;
    schedule();
  });
  form.addEventListener("change", function (ev) {
    if (ev.target.name === "project") updateCount();
    if (ev.target.matches("[data-project-filter]")) return;
    schedule();
  });
  form.addEventListener("submit", function (ev) {
    ev.preventDefault();
    clearTimeout(timer);
    update();
  });
})();
