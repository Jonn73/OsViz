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
// Flavours: open groups (keeping the open one in the URL hash), and show a flavour's
// eligible hypervisors in a <dialog> fetched from its data-panel URL. Without
// JavaScript (or <dialog>), the flavour links open the same details as a page.
(function () {
  "use strict";
  var groups = document.querySelector("[data-groups]");
  var dialog = document.getElementById("flavor-dialog");
  var title = document.getElementById("flavor-dialog-title");
  var body = document.getElementById("flavor-dialog-body");
  var pending = 0;  // drops responses for a flavour that is no longer the one asked for

  function setHash(id) {
    var url = new URL(location.href);
    url.hash = id ? "#" + id : "";
    history.replaceState(null, "", url);
  }

  if (groups) {
    // A link to #type-m1 opens that group.
    var target = location.hash && document.getElementById(location.hash.slice(1));
    if (target && target.classList.contains("group")) {
      target.open = true;
      target.scrollIntoView({ block: "start" });
    }
    groups.addEventListener("toggle", function (ev) {
      var g = ev.target;
      if (!g.classList || !g.classList.contains("group")) return;
      if (g.open) {
        setHash(g.id);
        g.scrollIntoView({ block: "nearest" });  // an open group spans the row, which can move it
      } else if (location.hash === "#" + g.id) {
        var open = groups.querySelector("details.group[open]");
        setHash(open ? open.id : "");
      }
    }, true);  // toggle doesn't bubble
  }

  if (!dialog || typeof dialog.showModal !== "function") return;

  function show(link) {
    var ask = ++pending;
    title.textContent = link.dataset.title || "Flavour";
    body.innerHTML = '<p class="loading-note">Working out the eligible hypervisors…</p>';
    if (!dialog.open) dialog.showModal();
    fetch(link.dataset.panel, { headers: { Accept: "text/html" } })
      .then(function (r) { return r.text().then(function (html) { return { ok: r.ok, html: html }; }); })
      .then(function (res) {
        if (ask !== pending) return;
        body.innerHTML = res.html;  // a server-rendered fragment (escaped by Jinja), errors included
        if (window.osvizCopy) window.osvizCopy.refresh(body);
      })
      .catch(function (err) {
        if (ask !== pending) return;
        body.innerHTML = "";
        var p = document.createElement("p");
        p.className = "alert";
        p.textContent = "Couldn't load the flavour: " + err;
        body.appendChild(p);
      });
  }

  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var link = ev.target.closest && ev.target.closest("a[data-panel]");
    if (!link) return;
    ev.preventDefault();
    show(link);
  });

  dialog.addEventListener("click", function (ev) {
    // The close button, or a click on the backdrop (outside the dialog's box).
    if (ev.target.closest("[data-close]")) { dialog.close(); return; }
    if (ev.target === dialog) {
      var r = dialog.getBoundingClientRect();
      if (ev.clientX < r.left || ev.clientX > r.right || ev.clientY < r.top || ev.clientY > r.bottom) dialog.close();
    }
  });
  dialog.addEventListener("close", function () { pending++; });
})();
