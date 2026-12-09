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
// "Visualise": every hypervisor as a dot coloured by state, inside one large circle per
// aggregate (plus the grey "unassigned" group). Circles aren't labelled: the legend beside the map
// names them by colour, and hovering either highlights both. Dotted circles share hypervisors. A hypervisor in several aggregates is
// pulled between them, so their circles overlap where they share hypervisors.
//
// The layout is a small position-based simulation, run once when the dialog first opens:
// each dot is drawn towards the centre of every group it belongs to, pushed out of every group
// circle it doesn't belong to, and kept apart from the other dots. Data comes from the
// <script id="agg-map-data"> JSON (viewmodel.build()["map"]).
(function () {
  "use strict";
  var SVG = "http://www.w3.org/2000/svg";
  // Aggregates are told apart by colour, named in the legend: --agg-1..8 in aggregates.css, in
  // the page's order (largest first); any beyond that are neutral (the legend and hovering still
  // identify them). A dotted outline means the aggregate shares hypervisors with another one.
  var HUES = 8;
  var DOTTED = [0, 4];   // round caps turn zero-length dashes into dots

  function el(name, attrs, parent) {
    var node = document.createElementNS(SVG, name);
    Object.keys(attrs || {}).forEach(function (k) { node.setAttribute(k, attrs[k]); });
    if (parent) parent.appendChild(node);
    return node;
  }

  // Deterministic jitter, so the same data always gives the same picture.
  function random(seed) {
    var x = Math.sin(seed * 9301 + 49297) * 233280;
    return x - Math.floor(x);
  }

  function compute(data) {
    var real = 0;
    var groups = data.aggregates.map(function (a) {
      var hue = null;
      if (!a.synthetic) {
        if (real < HUES) hue = "var(--agg-" + (real + 1) + ")";
        real++;
      }
      return { id: a.id, name: a.name, synthetic: a.synthetic, count: a.count, hue: hue, dash: null,
               shared: false, members: [], regions: [] };
    });
    var byId = {};
    groups.forEach(function (g) { byId[g.id] = g; });
    var n = data.hypervisors.length;
    var r = n > 400 ? 4 : n > 150 ? 6 : 9;
    var gap = r * 0.8, pad = r * 1.4, step = 2 * r + gap * 0.5;

    // Regions: hypervisors with exactly the same groups, packed into one rigid blob.
    var regions = [], byKey = {};
    var nodes = data.hypervisors.map(function (h) {
      var mine = h.groups.map(function (id) { return byId[id]; }).filter(Boolean);
      var key = mine.map(function (g) { return g.id; }).sort().join("\u0000");
      var region = byKey[key];
      if (!region) {
        region = byKey[key] = { groups: mine, nodes: [], x: 0, y: 0 };
        regions.push(region);
        mine.forEach(function (g) { g.regions.push(region); });
      }
      var node = { h: h, groups: mine, region: region };
      region.nodes.push(node);
      mine.forEach(function (g) { g.members.push(node); });
      return node;
    });
    groups = groups.filter(function (g) { return g.members.length; });
    nodes.forEach(function (m) {
      var real = m.groups.filter(function (g) { return !g.synthetic; });
      if (real.length > 1) real.forEach(function (g) { g.shared = true; g.dash = DOTTED; });
    });
    regions.forEach(function (region) {     // a sunflower spiral: dense and round
      region.rad = r;
      region.nodes.forEach(function (m, i) {
        var d = i ? step * 0.56 * Math.sqrt(i + 0.3) : 0, angle = i * 2.39996;
        m.dx = Math.cos(angle) * d; m.dy = Math.sin(angle) * d;
        region.rad = Math.max(region.rad, d + r);
      });
    });

    var spread = Math.sqrt(n) * r * 3 + 40;
    groups.forEach(function (g, i) {
      var angle = (2 * Math.PI * i) / groups.length;
      g.seed = { x: Math.cos(angle) * spread, y: Math.sin(angle) * spread };
    });
    regions.forEach(function (region, i) {
      region.groups.forEach(function (g) { region.x += g.seed.x; region.y += g.seed.y; });
      if (region.groups.length) { region.x /= region.groups.length; region.y /= region.groups.length; }
      region.x += (random(i) - 0.5) * spread * 0.2;
      region.y += (random(i + 7919) - 0.5) * spread * 0.2;
    });

    // Each group's circle: the smallest circle around its regions (Badoiu-Clarkson
    // approximation, starting from the size-weighted centre).
    function circles() {
      groups.forEach(function (g) {
        var cx = 0, cy = 0, total = 0;
        g.regions.forEach(function (q) { cx += q.x * q.nodes.length; cy += q.y * q.nodes.length; total += q.nodes.length; });
        cx /= total; cy /= total;
        var far, worst;
        function farthest() {
          far = -1;
          g.regions.forEach(function (q) {
            var d = Math.hypot(q.x - cx, q.y - cy) + q.rad;
            if (d > far) { far = d; worst = q; }
          });
        }
        if (g.regions.length > 1) {
          for (var k = 1; k <= 24; k++) {
            farthest();
            var d = Math.hypot(worst.x - cx, worst.y - cy) || 1;
            var move = (far - worst.rad) / (k + 1);   // towards the far edge's centre
            cx += ((worst.x - cx) / d) * move; cy += ((worst.y - cy) / d) * move;
          }
        }
        farthest();
        g.cx = cx; g.cy = cy; g.r = far + pad;
      });
    }

    // Push regions out of the circles of groups they aren't in; capped, so it can't run away.
    function exclude(strength) {
      groups.forEach(function (g) {
        regions.forEach(function (q) {
          if (q.groups.indexOf(g) !== -1) return;
          var dx = q.x - g.cx, dy = q.y - g.cy, d = Math.hypot(dx, dy) || 0.01;
          var need = g.r + q.rad + gap;
          if (d < need) {
            var push = Math.min((need - d) * strength, step * 1.5);
            q.x += (dx / d) * push; q.y += (dy / d) * push;
          }
        });
      });
    }

    function collide() {
      for (var i = 0; i < regions.length; i++) {
        var a = regions[i];
        for (var j = i + 1; j < regions.length; j++) {
          var b = regions[j], dx = b.x - a.x, dy = b.y - a.y, d = Math.hypot(dx, dy);
          var min = a.rad + b.rad + gap;
          if (d >= min) continue;
          if (d < 0.01) { dx = random(i + j) - 0.5; dy = random(i * j + 1) - 0.5; d = Math.hypot(dx, dy); }
          var wa = b.nodes.length / (a.nodes.length + b.nodes.length), push = min - d;
          a.x -= (dx / d) * push * wa; a.y -= (dy / d) * push * wa;
          b.x += (dx / d) * push * (1 - wa); b.y += (dy / d) * push * (1 - wa);
        }
      }
    }

    // Attraction and gravity never fade, so they balance the (capped) exclusion: a
    // configuration that can't be drawn without overlap (dense random overlaps) settles
    // instead of inflating.
    var ticks = 360;
    for (var t = 0; t < ticks; t++) {
      var alpha = 1 - t / ticks;
      circles();
      regions.forEach(function (q) {
        q.groups.forEach(function (g) {
          q.x += (g.cx - q.x) * (0.1 * alpha + 0.03);
          q.y += (g.cy - q.y) * (0.1 * alpha + 0.03);
        });
        q.x -= q.x * 0.01;   // weak gravity keeps unrelated groups near each other
        q.y -= q.y * 0.01;
      });
      exclude(0.4 * alpha + 0.15);
      collide();
    }
    for (t = 0; t < 40; t++) collide();
    circles();
    nodes.forEach(function (m) { m.x = m.region.x + m.dx; m.y = m.region.y + m.dy; });
    return { nodes: nodes, groups: groups, r: r };
  }

  window.osvizAggregateLayout = compute;   // pure: also run by the tests' layout check

  var dialog = document.getElementById("agg-map");
  var source = document.getElementById("agg-map-data");
  var button = document.querySelector("[data-open-map]");
  if (!dialog || !source || !button || typeof dialog.showModal !== "function") return;
  button.hidden = false;
  var data = JSON.parse(source.textContent);
  var canvas = dialog.querySelector(".map-canvas");
  var tip = dialog.querySelector(".map-tip");
  var legend = dialog.querySelector(".map-aggs ul");
  var layout = null, svg = null;

  function bounds(l) {
    var b = { x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity };
    l.groups.forEach(function (g) {
      b.x0 = Math.min(b.x0, g.cx - g.r); b.x1 = Math.max(b.x1, g.cx + g.r);
      b.y0 = Math.min(b.y0, g.cy - g.r); b.y1 = Math.max(b.y1, g.cy + g.r);
    });
    l.nodes.forEach(function (m) {
      b.x0 = Math.min(b.x0, m.x - l.r); b.x1 = Math.max(b.x1, m.x + l.r);
      b.y0 = Math.min(b.y0, m.y - l.r); b.y1 = Math.max(b.y1, m.y + l.r);
    });
    return b;
  }

  function describe(m) {
    var names = m.groups.filter(function (g) { return !g.synthetic; }).map(function (g) { return g.name; });
    return m.h.name + " — " + (m.h.state || "?") + ", " + (m.h.status || "?") +
      (m.h.vms === null || m.h.vms === undefined ? "" : " — " + m.h.vms + " instance" + (m.h.vms === 1 ? "" : "s")) +
      " — " + (names.length ? names.join(", ") : "no aggregate");
  }

  function showTip(text, ev) {
    tip.textContent = text;
    tip.hidden = false;
    var box = dialog.getBoundingClientRect();
    var x = ev.clientX - box.left + 14, y = ev.clientY - box.top + 14;
    tip.style.left = Math.min(x, box.width - tip.offsetWidth - 8) + "px";
    tip.style.top = Math.min(y, box.height - tip.offsetHeight - 8) + "px";
  }

  function hideTip() { tip.hidden = true; }

  // One aggregate (circle, its hypervisors and its legend entry) stands out; null clears it.
  function highlight(group) {
    if (svg) {
      svg.classList.toggle("focusing", !!group);
      svg.querySelectorAll(".hv").forEach(function (dot) {
        dot.classList.toggle("lit", !!group && dot.__node.groups.indexOf(group) !== -1);
      });
      svg.querySelectorAll(".agg").forEach(function (c) { c.classList.toggle("lit", c.__group === group); });
    }
    legend.querySelectorAll("li").forEach(function (li) { li.classList.toggle("lit", li.__group === group); });
  }

  function summary(g) {
    return g.name + (g.synthetic ? " (not in any aggregate)" : "") + " — " + g.members.length +
      " hypervisor" + (g.members.length === 1 ? "" : "s") + (g.shared ? ", some also in other aggregates" : "");
  }

  function paint(circle, g, scale) {
    circle.setAttribute("class", "agg" + (g.synthetic ? " synthetic" : "") + (g.hue ? "" : " neutral") +
                        (g.shared ? " shared" : ""));
    if (g.hue) circle.style.setProperty("--hue", g.hue);
    if (g.dash) circle.setAttribute("stroke-dasharray", g.dash.map(function (v) { return v * scale; }).join(" "));
  }

  function buildLegend() {
    legend.textContent = "";
    layout.groups.forEach(function (g) {
      var li = document.createElement("li");
      li.__group = g;
      li.tabIndex = 0;
      li.title = summary(g);
      var swatch = el("svg", { viewBox: "0 0 20 20", width: "20", height: "20", "aria-hidden": "true" }, li);
      paint(el("circle", { cx: 10, cy: 10, r: 7.5 }, swatch), g, 0.75);
      swatch.setAttribute("style", "--ring: 2px");
      var name = document.createElement("span");
      name.className = "name";
      name.textContent = g.name;
      var count = document.createElement("span");
      count.className = "count";
      count.textContent = g.members.length;
      li.append(name, count);
      li.addEventListener("pointerenter", function () { highlight(g); });
      li.addEventListener("pointerleave", function () { highlight(null); });
      li.addEventListener("focus", function () { highlight(g); });
      li.addEventListener("blur", function () { highlight(null); });
      legend.appendChild(li);
    });
  }

  function open(m) {
    var g = m.groups[0];
    dialog.close();
    if (g && window.osvizAggregates) window.osvizAggregates.openAt(g.id, m.h.rows[g.id]);
  }

  function render() {
    if (!layout) {
      layout = compute(data);
      buildLegend();
    }
    canvas.textContent = "";
    var b = bounds(layout);
    var margin = layout.r * 2 + 24;
    var w = b.x1 - b.x0 + margin * 2, h = b.y1 - b.y0 + margin * 2;
    svg = el("svg", { viewBox: [b.x0 - margin, b.y0 - margin, w, h].join(" "), role: "img",
                      "aria-label": "Hypervisors grouped by aggregate; see the legend" }, canvas);
    var px = canvas.clientWidth && canvas.clientHeight
      ? Math.max(w / canvas.clientWidth, h / canvas.clientHeight) : 1;   // viewBox units per pixel

    var circleLayer = el("g", {}, svg);
    var dotLayer = el("g", {}, svg);
    layout.groups.slice().sort(function (a, c) { return c.r - a.r; }).forEach(function (g) {
      var c = el("circle", { cx: g.cx, cy: g.cy, r: g.r }, circleLayer);
      paint(c, g, px);
      c.__group = g;
      c.addEventListener("pointermove", function (ev) { showTip(summary(g), ev); highlight(g); });
      c.addEventListener("pointerleave", function () { hideTip(); highlight(null); });
    });

    layout.nodes.forEach(function (m) {
      var multi = m.groups.filter(function (g) { return !g.synthetic; }).length > 1;
      var dot = el("g", { "class": "hv st-" + m.h.status_class + (multi ? " ringed" : ""), tabindex: "0",
                          role: "button", "aria-label": describe(m) }, dotLayer);
      dot.__node = m;
      el("circle", { cx: m.x, cy: m.y, r: layout.r + 4, "class": "hit" }, dot);
      el("circle", { cx: m.x, cy: m.y, r: layout.r, "class": "mark" }, dot);
      dot.addEventListener("pointermove", function (ev) { showTip(describe(m), ev); });
      dot.addEventListener("pointerleave", hideTip);
      dot.addEventListener("click", function () { open(m); });
      dot.addEventListener("keydown", function (ev) {
        if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(m); }
      });
    });
    svg.setAttribute("style", "--ring:" + (1.5 * px) + "px; --multi-ring:" + (2.5 * px) + "px");
  }

  button.addEventListener("click", function () {
    dialog.showModal();
    render();
  });
  dialog.addEventListener("click", function (ev) {
    if (ev.target === dialog || ev.target.closest("[data-close-map]")) dialog.close();
  });
  dialog.addEventListener("close", hideTip);
  if (window.ResizeObserver) {
    new ResizeObserver(function () { if (dialog.open && layout) render(); }).observe(canvas);
  }
})();
