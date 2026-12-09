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
// Draws top-to-bottom connector lines between diagram cards, expands pool members, and shows card
// sections in a floating details panel.
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var SPREAD = 0.6; // fraction of a card's width used to fan out multiple connectors

  // -- Floating details panel -------------------------------------------------
  // Each card's sections are rendered hidden inside the card; the panel shows a copy
  // of one of them, with a tab per section of that card.
  var panel = document.getElementById("detail-panel");
  var current = null; // { node, link } currently shown

  function copyText(selector, from) {
    var src = from.querySelector(selector);
    return src ? src.textContent : "";
  }

  function openPanel(link) {
    var node = link.closest(".node");
    var section = document.getElementById(link.dataset.target);
    if (!panel || !node || !section) return;
    if (current && current.node !== node) current.node.classList.remove("active");
    var firstOpen = panel.hidden;
    current = { node: node, link: link };
    node.classList.add("active");

    panel.querySelector(".panel-kind").textContent = copyText(".node-kind", node);
    panel.querySelector("#panel-title").textContent = copyText(".node-title", node);
    panel.querySelector(".panel-sub").textContent = copyText(".node-sub", node);
    var badges = panel.querySelector(".panel-badges");
    var nodeBadges = node.querySelector(".badges");
    badges.replaceChildren.apply(badges, nodeBadges
      ? Array.prototype.map.call(nodeBadges.children, function (b) { return b.cloneNode(true); })
      : []);

    var tabs = panel.querySelector(".panel-tabs");
    var items = [];
    node.querySelectorAll(".toggle").forEach(function (t) {
      var tab = document.createElement("button");
      tab.type = "button";
      tab.className = "panel-tab";
      tab.setAttribute("role", "tab");
      tab.dataset.target = t.dataset.target;
      tab.textContent = t.textContent;
      var selected = t === link;
      tab.setAttribute("aria-selected", selected ? "true" : "false");
      tab.tabIndex = selected ? 0 : -1;
      items.push(tab);
    });
    node.querySelectorAll(".external").forEach(function (a) { items.push(a.cloneNode(true)); });
    tabs.replaceChildren.apply(tabs, items);

    var copy = section.cloneNode(true);
    copy.removeAttribute("id");
    copy.hidden = false;
    var title = copy.querySelector(".section-title");
    if (title) title.remove();
    var body = panel.querySelector(".panel-body");
    body.replaceChildren(copy);
    if (window.osvizCopy) window.osvizCopy.refresh(body);  // re-mark what is on the clipboard
    body.scrollTop = 0;

    document.querySelectorAll(".toggle").forEach(function (t) {
      var on = t === link;
      t.setAttribute("aria-expanded", on ? "true" : "false");
      t.classList.toggle("open", on);
    });
    panel.hidden = false;
    if (firstOpen) panel.querySelector(".panel-close").focus({ preventScroll: true });
    history.replaceState(null, "", "#" + link.dataset.target);
  }

  function closePanel() {
    if (!panel || panel.hidden) return;
    panel.hidden = true;
    document.querySelectorAll(".toggle.open").forEach(function (t) {
      t.classList.remove("open");
      t.setAttribute("aria-expanded", "false");
    });
    if (current) {
      current.node.classList.remove("active");
      current.link.focus({ preventScroll: true });
      current = null;
    }
    history.replaceState(null, "", location.pathname + location.search);
  }

  if (panel) {
    panel.querySelector(".panel-close").addEventListener("click", closePanel);
    panel.querySelector(".panel-tabs").addEventListener("click", function (ev) {
      var tab = ev.target.closest(".panel-tab");
      if (!tab || !current) return;
      var link = current.node.querySelector('.toggle[data-target="' + CSS.escape(tab.dataset.target) + '"]');
      if (link) openPanel(link);
      var active = panel.querySelector('.panel-tab[aria-selected="true"]');
      if (active) active.focus();
    });
    panel.querySelector(".panel-tabs").addEventListener("keydown", function (ev) {
      if (ev.key !== "ArrowRight" && ev.key !== "ArrowLeft") return;
      var tabs = Array.prototype.slice.call(panel.querySelectorAll(".panel-tab"));
      var i = tabs.indexOf(document.activeElement);
      if (i < 0) return;
      var next = tabs[(i + (ev.key === "ArrowRight" ? 1 : tabs.length - 1)) % tabs.length];
      next.click();
    });
    document.addEventListener("keydown", function (ev) {
      if (ev.key === "Escape") closePanel();
    });

    // Drag by the header (desktop only; on small screens the panel is a full-screen sheet).
    var head = panel.querySelector(".panel-head");
    var drag = null;
    head.addEventListener("pointerdown", function (ev) {
      if (ev.button !== 0 || ev.target.closest("button, a") || window.matchMedia("(max-width: 640px)").matches) return;
      var r = panel.getBoundingClientRect();
      drag = { dx: ev.clientX - r.left, dy: ev.clientY - r.top, w: r.width, h: r.height };
      head.setPointerCapture(ev.pointerId);
      panel.classList.add("dragging");
    });
    head.addEventListener("pointermove", function (ev) {
      if (!drag) return;
      var maxX = window.innerWidth - Math.min(drag.w, 120), maxY = window.innerHeight - 40;
      panel.style.left = Math.min(Math.max(ev.clientX - drag.dx, 0), maxX) + "px";
      panel.style.top = Math.min(Math.max(ev.clientY - drag.dy, 0), maxY) + "px";
      panel.style.right = "auto";
    });
    head.addEventListener("pointerup", function () {
      drag = null;
      panel.classList.remove("dragging");
    });
  }

  // Show or hide a pool's health monitor and members (the "Members (n)" expander).
  function setChildren(result, link, open) {
    var group = document.getElementById(link.dataset.children);
    if (!group) return;
    group.classList.toggle("open", open);
    link.setAttribute("aria-expanded", open ? "true" : "false");
    link.classList.toggle("open", open);
    link.closest(".node").classList.toggle("selected", open);
    var tier = result.querySelector(".tier-members");
    if (tier) tier.classList.toggle("has-open", !!tier.querySelector(".pool-children.open"));
  }

  function centerX(r) { return (r.left + r.right) / 2; }

  // x position on `ownId`'s edge for each connector, ordered by where the other end is,
  // so lines meeting the same card fan out instead of crossing at one point.
  function fanOut(groups, rects, otherKey, out) {
    Object.keys(groups).forEach(function (ownId) {
      var list = groups[ownId].sort(function (a, b) {
        return centerX(rects[a[otherKey]]) - centerX(rects[b[otherKey]]);
      });
      var r = rects[ownId];
      var span = (r.right - r.left) * SPREAD;
      list.forEach(function (e, i) {
        var offset = list.length === 1 ? 0 : span * (i / (list.length - 1) - 0.5);
        out.set(e, centerX(r) + offset);
      });
    });
  }

  function draw(result, edges) {
    var diagram = result.querySelector(".diagram");
    var svg = diagram.querySelector("svg.edges");
    var box = diagram.getBoundingClientRect();
    svg.setAttribute("width", diagram.scrollWidth);
    svg.setAttribute("height", diagram.scrollHeight);
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    var rects = {}, outgoing = {}, incoming = {};
    var drawable = edges.filter(function (e) {
      [e.from, e.to].forEach(function (id) {
        if (!(id in rects)) {
          var el = document.getElementById(id);
          rects[id] = el && el.getClientRects().length ? el.getBoundingClientRect() : null;
        }
      });
      if (!rects[e.from] || !rects[e.to]) return false;
      (outgoing[e.from] = outgoing[e.from] || []).push(e);
      (incoming[e.to] = incoming[e.to] || []).push(e);
      return true;
    });
    var startX = new Map(), endX = new Map();
    fanOut(outgoing, rects, "to", startX);
    fanOut(incoming, rects, "from", endX);

    drawable.forEach(function (e) {
      // From the bottom of the parent card to the top of the child card.
      var x1 = startX.get(e) - box.left, y1 = rects[e.from].bottom - box.top;
      var x2 = endX.get(e) - box.left, y2 = rects[e.to].top - box.top;
      var dy = Math.max(20, (y2 - y1) / 2);
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", "M" + x1 + "," + y1 + " C" + x1 + "," + (y1 + dy) + " " +
        x2 + "," + (y2 - dy) + " " + x2 + "," + y2);
      path.setAttribute("class", "edge e-" + e.kind + (e.status ? " st-" + e.status : ""));
      path.dataset.from = e.from;
      path.dataset.to = e.to;
      var title = document.createElementNS(SVG_NS, "title");
      title.textContent = e.label || e.kind;
      path.appendChild(title);
      svg.appendChild(path);
    });
  }

  function highlight(result, nodeId, on) {
    result.querySelectorAll("path.edge").forEach(function (p) {
      var hit = p.dataset.from === nodeId || p.dataset.to === nodeId;
      p.classList.toggle("hl", on && hit);
      p.classList.toggle("dim", on && !hit);
    });
  }

  document.querySelectorAll(".lb-result").forEach(function (result) {
    var edges = JSON.parse(result.querySelector(".edge-data").textContent);
    var pending = false;
    function redraw() {
      if (pending) return;
      pending = true;
      requestAnimationFrame(function () { pending = false; draw(result, edges); });
    }

    function toggleChildren(link) {
      var open = link.getAttribute("aria-expanded") !== "true";
      setChildren(result, link, open);
      redraw();
      var group = document.getElementById(link.dataset.children);
      if (open && group) group.scrollIntoView({ block: "nearest", behavior: "smooth" });
    }

    result.addEventListener("click", function (ev) {
      var link = ev.target.closest(".toggle");
      if (link) {
        ev.preventDefault();
        if (current && current.link === link) closePanel();
        else openPanel(link);
        return;
      }
      var expander = ev.target.closest(".expander");
      if (expander) {
        ev.preventDefault();
        toggleChildren(expander);
        return;
      }
      if (ev.target.closest("[data-expand-all]") || ev.target.closest("[data-collapse-all]")) {
        var open = !!ev.target.closest("[data-expand-all]");
        result.querySelectorAll(".expander").forEach(function (l) { setChildren(result, l, open); });
        redraw();
        return;
      }
      // Clicking anywhere else on a pool card (outside its links, or after selecting
      // text) toggles its members too.
      var pool = ev.target.closest(".node-pool");
      if (pool && !ev.target.closest("a") && !String(window.getSelection())) {
        var own = pool.querySelector(".expander");
        if (own) toggleChildren(own);
      }
    });

    result.querySelectorAll(".node").forEach(function (n) {
      n.addEventListener("mouseenter", function () { highlight(result, n.id, true); });
      n.addEventListener("mouseleave", function () { highlight(result, n.id, false); });
    });

    if ("ResizeObserver" in window) {
      new ResizeObserver(redraw).observe(result.querySelector(".diagram"));
    }
    window.addEventListener("resize", redraw);
    redraw();
  });

  // Deep links such as #pool-<id>--details open that section in the panel, first revealing
  // the pool's members if the section belongs to a member or health monitor.
  if (location.hash) {
    var link = document.querySelector('.toggle[data-target="' + CSS.escape(location.hash.slice(1)) + '"]');
    if (link) {
      var group = link.closest(".pool-children");
      if (group) {
        var expander = document.querySelector('.expander[data-children="' + CSS.escape(group.id) + '"]');
        if (expander) setChildren(expander.closest(".lb-result"), expander, true);
        window.dispatchEvent(new Event("resize"));  // redraw lines to the revealed members
      }
      link.closest(".node").scrollIntoView({ block: "center" });
      openPanel(link);
    }
  }
})();
