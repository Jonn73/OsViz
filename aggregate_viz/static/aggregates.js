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
// Aggregate cards select one aggregate at a time; its hypervisor table appears below.
// Hypervisor rows expand to a details row. The URL hash tracks the selection so links
// such as #agg-1 or #agg-1--hv-<id> can be shared.
(function () {
  "use strict";
  var selected = null; // currently open aggregate card

  function listFor(card) { return document.getElementById(card.dataset.list); }

  function setHash(hash) {
    history.replaceState(null, "", hash ? "#" + hash : location.pathname + location.search);
  }

  function select(card, opts) {
    opts = opts || {};
    if (selected && selected !== card) close(selected, true);
    var list = listFor(card);
    if (!list) return;
    card.classList.add("selected");
    card.setAttribute("aria-expanded", "true");
    list.classList.add("open");
    selected = card;
    if (!opts.keepHash) setHash(card.id);
    if (opts.scroll !== false) list.scrollIntoView({ block: "nearest", behavior: "smooth" });
  }

  function close(card, switching) {
    var list = listFor(card);
    card.classList.remove("selected");
    card.setAttribute("aria-expanded", "false");
    if (list) list.classList.remove("open");
    if (selected === card) selected = null;
    if (!switching) setHash(null);
  }

  function toggleCard(card) {
    if (selected === card) close(card);
    else select(card);
  }

  function setRow(row, open) {
    var details = document.getElementById(row.dataset.details);
    if (!details) return;
    details.classList.toggle("open", open);
    row.classList.toggle("open", open);
    var link = row.querySelector(".hv-toggle");
    if (link) link.setAttribute("aria-expanded", open ? "true" : "false");
    if (open) setHash(details.id);
    else if (selected) setHash(selected.id);
  }

  // Open an aggregate and expand one hypervisor's row in it (links in the
  // "more than one aggregate" list).
  function openAt(cardId, rowId) {
    var card = document.getElementById(cardId);
    if (!card) return;
    select(card, { keepHash: true, scroll: false });
    var row = document.querySelector('.hv-row[data-details="' + CSS.escape(rowId) + '"]');
    if (!row) {
      listFor(card).scrollIntoView({ block: "start", behavior: "smooth" });
      return;
    }
    if (row.hidden) {  // hidden by that table's filter: clear it
      var filter = listFor(card).querySelector(".filter");
      if (filter) {
        filter.value = "";
        filter.dispatchEvent(new Event("input", { bubbles: true }));
      }
    }
    setRow(row, true);
    row.scrollIntoView({ block: "center", behavior: "smooth" });
  }

  window.osvizAggregates = { openAt: openAt };   // used by aggregates-map.js

  document.addEventListener("click", function (ev) {
    var aggLink = ev.target.closest(".agg-link");
    if (aggLink) {
      ev.preventDefault();
      openAt(aggLink.dataset.agg, aggLink.dataset.row);
      return;
    }
    var card = ev.target.closest(".agg-card");
    if (card) {
      ev.preventDefault();
      toggleCard(card);
      return;
    }
    var closeBtn = ev.target.closest(".close-detail");
    if (closeBtn && selected) {
      var card_ = selected;
      close(card_);
      card_.focus();
      return;
    }
    var row = ev.target.closest(".hv-row[data-details]");
    if (row && !String(window.getSelection())) {
      ev.preventDefault();
      setRow(row, !row.classList.contains("open"));
    }
  });

  document.addEventListener("keydown", function (ev) {
    var card = ev.target.closest && ev.target.closest(".agg-card");
    if (card && (ev.key === "Enter" || ev.key === " ")) {
      ev.preventDefault();
      toggleCard(card);
    } else if (ev.key === "Escape" && selected && !ev.target.closest(".filter")) {
      var card_ = selected;
      close(card_);
      card_.focus();
    }
  });

  // Filter rows within one aggregate's table.
  document.addEventListener("input", function (ev) {
    if (!ev.target.classList.contains("filter")) return;
    var section = ev.target.closest(".agg-detail");
    var terms = ev.target.value.toLowerCase().split(/\s+/).filter(Boolean);
    var shown = 0;
    section.querySelectorAll(".hv-row").forEach(function (row) {
      var text = row.dataset.search || row.textContent.toLowerCase();
      var match = terms.every(function (t) { return text.indexOf(t) !== -1; });
      row.hidden = !match;
      var details = row.dataset.details && document.getElementById(row.dataset.details);
      if (details) details.hidden = !match;
      if (match) shown++;
    });
    var none = section.querySelector(".no-match");
    if (none) none.hidden = shown !== 0;
  });

  // Restore a selection from the URL: #agg-<id> or #agg-<id>--hv-<id>.
  if (location.hash) {
    var id = decodeURIComponent(location.hash.slice(1));
    var card = document.getElementById(id.split("--")[0]);
    if (card && card.classList.contains("agg-card")) {
      select(card, { keepHash: true, scroll: false });
      var details = id.indexOf("--hv-") !== -1 && document.getElementById(id);
      var row = details && document.querySelector('.hv-row[data-details="' + CSS.escape(id) + '"]');
      if (row) {
        setRow(row, true);
        row.scrollIntoView({ block: "center" });
      } else {
        listFor(card).scrollIntoView({ block: "start" });
      }
    }
  }
})();
