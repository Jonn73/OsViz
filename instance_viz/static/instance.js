// Instance network diagram: connector lines between cards, and mouseover popups.
// Any element with data-pop="<template id>" shows that template's content in #pop when
// hovered or focused; clicking it (or Enter/Space) pins the popup until it is closed
// with ×, Esc or a click elsewhere.
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var SPREAD = 0.6;        // fraction of a card's width used to fan out multiple connectors
  var SHOW_DELAY = 120;    // ms of hovering before a popup appears
  var HIDE_DELAY = 220;    // ms to move the pointer from a card into its popup

  // -- Popups -------------------------------------------------------------------
  var pop = document.getElementById("pop");
  var popBody = pop.querySelector(".pop-body");
  var shownFor = null;     // element whose popup is showing
  var pinned = false;
  var showTimer = null, hideTimer = null;
  var refocusing = false;  // returning focus to a card must not reopen its popup

  function refocus(el) {
    if (!el) return;
    refocusing = true;
    el.focus({ preventScroll: true });
    refocusing = false;
  }

  function place(target) {
    var r = target.getBoundingClientRect();
    var gap = 10, vw = window.innerWidth, vh = window.innerHeight;
    pop.style.left = "0px";
    pop.style.top = "0px";
    var w = pop.offsetWidth, h = pop.offsetHeight;
    var left = r.right + gap;                                   // right of the target,
    if (left + w > vw - 8) left = r.left - gap - w;             // else left of it,
    if (left < 8) left = Math.min(Math.max(8, r.left), vw - w - 8);  // else over it
    var top = left >= r.right || left + w <= r.left ? r.top : r.bottom + gap;
    top = Math.min(Math.max(8, top), Math.max(8, vh - h - 8));
    pop.style.left = Math.round(left) + "px";
    pop.style.top = Math.round(top) + "px";
  }

  function show(target, pin) {
    var tpl = document.getElementById(target.dataset.pop);
    if (!tpl) return;
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    if (shownFor !== target) {
      if (shownFor) shownFor.classList.remove("pinned");
      popBody.replaceChildren(tpl.content.cloneNode(true));
      shownFor = target;
    }
    pinned = !!pin;
    pop.classList.toggle("pinned", pinned);
    target.classList.toggle("pinned", pinned);
    pop.hidden = false;
    place(target);
    var node = target.closest(".node");
    highlight(node ? node.id : null);
  }

  function hide() {
    clearTimeout(showTimer);
    clearTimeout(hideTimer);
    if (pop.hidden) return;
    var was = shownFor;
    pop.hidden = true;
    pinned = false;
    pop.classList.remove("pinned");
    if (shownFor) shownFor.classList.remove("pinned");
    shownFor = null;
    highlight(null);
    return was;
  }

  function popTarget(el) {
    return el && el.closest ? el.closest("[data-pop]") : null;
  }

  document.addEventListener("mouseover", function (ev) {
    if (pinned) return;
    if (pop.contains(ev.target)) { clearTimeout(hideTimer); return; }
    var target = popTarget(ev.target);
    if (!target) return;
    clearTimeout(hideTimer);
    clearTimeout(showTimer);
    if (target === shownFor) return;
    // Move straight between targets once a popup is up; wait a moment otherwise.
    if (!pop.hidden) show(target, false);
    else showTimer = setTimeout(function () { show(target, false); }, SHOW_DELAY);
  });
  document.addEventListener("mouseout", function (ev) {
    if (pinned) return;
    var to = ev.relatedTarget;
    if (to && (pop.contains(to) || popTarget(to) === shownFor)) return;
    if (popTarget(ev.target) || pop.contains(ev.target)) {
      clearTimeout(showTimer);
      hideTimer = setTimeout(hide, HIDE_DELAY);
    }
  });

  document.addEventListener("click", function (ev) {
    if (ev.target.closest(".pop-close")) {
      refocus(hide());
      return;
    }
    if (pop.contains(ev.target)) return;
    var target = popTarget(ev.target);
    if (target) {
      if (pinned && shownFor === target) hide();
      else show(target, true);
    } else if (!pop.hidden) {
      hide();
    }
  });
  document.addEventListener("keydown", function (ev) {
    if (ev.key === "Escape" && !pop.hidden) {
      refocus(hide());
      return;
    }
    var target = popTarget(ev.target);
    if (target && ev.target === target && (ev.key === "Enter" || ev.key === " ")) {
      ev.preventDefault();
      if (pinned && shownFor === target) hide();
      else show(target, true);
    }
  });
  document.addEventListener("focusin", function (ev) {
    if (pinned || refocusing || pop.contains(ev.target)) return;
    var target = popTarget(ev.target);
    if (target && ev.target === target) show(target, false);
  });
  document.addEventListener("focusout", function (ev) {
    if (pinned) return;
    if (!ev.relatedTarget || (!pop.contains(ev.relatedTarget) && popTarget(ev.relatedTarget) !== shownFor)) {
      if (popTarget(ev.target) === shownFor) hide();
    }
  });
  // A hover popup would drift away from its card; a pinned one stays where it is.
  window.addEventListener("scroll", function (ev) {
    if (!pinned && !(ev.target instanceof Node && pop.contains(ev.target))) hide();
  }, true);

  // -- Connector lines ------------------------------------------------------------
  var result = document.querySelector(".result");
  if (!result) return;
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

  // Emphasise the lines of the card whose popup is showing.
  function highlight(nodeId) {
    if (!svg) return;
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
      if (shownFor) {
        var node = shownFor.closest(".node");
        highlight(node ? node.id : null);
      }
    });
  }
  if ("ResizeObserver" in window) new ResizeObserver(redraw).observe(diagram);
  window.addEventListener("resize", redraw);
  redraw();
})();
