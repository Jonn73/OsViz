// Draws connector lines between diagram cards and wires up the expand/collapse links.
(function () {
  "use strict";
  var SVG_NS = "http://www.w3.org/2000/svg";
  var ANCHOR_Y = 22; // connect at the card header so lines stay put when sections expand

  function setOpen(link, open) {
    var target = document.getElementById(link.dataset.target);
    if (!target) return;
    target.hidden = !open;
    link.setAttribute("aria-expanded", open ? "true" : "false");
    link.classList.toggle("open", open);
  }

  function draw(result, edges) {
    var diagram = result.querySelector(".diagram");
    var svg = diagram.querySelector("svg.edges");
    var box = diagram.getBoundingClientRect();
    svg.setAttribute("width", diagram.scrollWidth);
    svg.setAttribute("height", diagram.scrollHeight);
    while (svg.firstChild) svg.removeChild(svg.firstChild);

    edges.forEach(function (e) {
      var a = document.getElementById(e.from);
      var b = document.getElementById(e.to);
      if (!a || !b) return;
      var ra = a.getBoundingClientRect();
      var rb = b.getBoundingClientRect();
      var x1 = ra.right - box.left, y1 = ra.top - box.top + ANCHOR_Y;
      var x2 = rb.left - box.left, y2 = rb.top - box.top + ANCHOR_Y;
      var dx = Math.max(24, (x2 - x1) / 2);
      var path = document.createElementNS(SVG_NS, "path");
      path.setAttribute("d", "M" + x1 + "," + y1 + " C" + (x1 + dx) + "," + y1 + " " +
        (x2 - dx) + "," + y2 + " " + x2 + "," + y2);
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

    result.addEventListener("click", function (ev) {
      var link = ev.target.closest(".toggle");
      if (link) {
        ev.preventDefault();
        setOpen(link, link.getAttribute("aria-expanded") !== "true");
        redraw();
        return;
      }
      if (ev.target.closest("[data-expand-all]") || ev.target.closest("[data-collapse-all]")) {
        var open = !!ev.target.closest("[data-expand-all]");
        result.querySelectorAll(".toggle").forEach(function (l) { setOpen(l, open); });
        redraw();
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

  // Deep links such as #pool-<id>--details open that section.
  if (location.hash) {
    var link = document.querySelector('.toggle[data-target="' + CSS.escape(location.hash.slice(1)) + '"]');
    if (link) {
      setOpen(link, true);
      link.closest(".node").scrollIntoView({ block: "center" });
    }
  }
})();
