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
// Instance network diagram: connector lines between cards, and the details side panel.
// Clicking (or Enter/Space on) any element with data-pop="<template id>" shows that
// template's content in #info-panel. Another click on the same element, × or Esc closes it.
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var SPREAD = 0.6;        // fraction of a card's width used to fan out multiple connectors

  var result = document.querySelector(".result");
  if (!result) return;

  // -- Side panel -----------------------------------------------------------------
  var panel = document.getElementById("info-panel");
  var panelBody = panel.querySelector(".info-panel-body");
  var openFor = null;      // card or chip whose details the panel is showing
  var hovered = null;      // id of the card under the pointer

  function select(target, on) {
    target.classList.toggle("selected", on);
    target.setAttribute("aria-expanded", on ? "true" : "false");
  }

  function open(target) {
    if (openFor) select(openFor, false);
    panelBody.replaceChildren(document.getElementById(target.dataset.pop).content.cloneNode(true));
    if (window.osvizCopy) window.osvizCopy.refresh(panelBody);  // re-mark what is on the clipboard
    panelBody.scrollTop = 0;
    panel.hidden = false;
    document.body.classList.add("info-open");   // makes room, so the diagram stays visible
    select(target, true);
    openFor = target;
    target.scrollIntoView({ block: "nearest", inline: "nearest" });  // the narrowed page may reflow
    panel.focus({ preventScroll: true });
    highlightCurrent();
  }

  function close() {
    var target = openFor;
    panel.hidden = true;
    document.body.classList.remove("info-open");
    select(target, false);
    openFor = null;
    target.focus({ preventScroll: true });
    highlightCurrent();
  }

  function toggle(target) {
    if (openFor === target) close();
    else open(target);
  }

  document.addEventListener("click", function (ev) {
    if (ev.target.closest(".info-panel-close")) {
      close();
      return;
    }
    var target = ev.target.closest("[data-pop]");
    if (target) toggle(target);
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && openFor) {
      close();
    } else if ((ev.key === "Enter" || ev.key === " ") && ev.target.matches("[data-pop]")) {
      ev.preventDefault();
      toggle(ev.target);
    }
  });
  document.addEventListener("mouseover", function (ev) {
    var node = ev.target.closest(".node");
    var id = node ? node.id : null;
    if (id !== hovered) {
      hovered = id;
      highlightCurrent();
    }
  });

  // -- Connector lines ------------------------------------------------------------
  var edges = JSON.parse(result.querySelector(".edge-data").textContent);
  var diagram = result.querySelector(".diagram");
  var svg = diagram.querySelector("svg.edges");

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

  function draw() {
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
      // From the bottom of the upper card to the top of the lower one.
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

  // Emphasise the lines of the card under the pointer, else of the one in the panel.
  function highlightCurrent() {
    var node = openFor && openFor.closest(".node");
    var nodeId = hovered || (node ? node.id : null);
    svg.querySelectorAll("path.edge").forEach(function (p) {
      var hit = nodeId && (p.dataset.from === nodeId || p.dataset.to === nodeId);
      p.classList.toggle("hl", !!hit);
      p.classList.toggle("dim", !!nodeId && !hit);
    });
  }

  var pending = false;
  function redraw() {
    if (pending) return;
    pending = true;
    requestAnimationFrame(function () {
      pending = false;
      draw();
      highlightCurrent();
    });
  }
  if ("ResizeObserver" in window) new ResizeObserver(redraw).observe(diagram);
  window.addEventListener("resize", redraw);
  redraw();
})();
