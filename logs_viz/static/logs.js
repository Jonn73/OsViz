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
// Time range: the From/To fields are only shown for "Custom range…", which
// starts from the last 24 hours (in UTC, like the server) when they are empty.
(function () {
  "use strict";
  var range = document.getElementById("range");
  var custom = document.getElementById("custom-range");
  if (!range || !custom) return;
  var from = custom.querySelector('[name="from"]');

  function utc(ms) { return new Date(ms).toISOString().slice(0, 19); }

  function sync(chosen) {
    var on = range.value === "custom";
    custom.hidden = !on;
    custom.querySelectorAll("input").forEach(function (el) { el.disabled = !on; });
    if (on && chosen && !from.value) {
      from.value = utc(Date.now() - 24 * 3600 * 1000);
      from.focus();
    }
  }

  range.addEventListener("change", function () { sync(true); });
  sync(false);
})();

// Host box autocomplete: as the user types, suggest the hypervisors and control
// nodes OpenStack knows (GET data-suggest?q=). Arrow keys move through the
// suggestions, Enter or a click picks one, Esc closes the list. Any host name
// can still be typed; without JavaScript the box is a plain text field.
(function () {
  "use strict";
  var input = document.getElementById("host");
  var list = document.getElementById("host-list");
  if (!input || !list) return;
  var url = input.getAttribute("data-suggest");
  var DEBOUNCE_MS = 120;
  var cache = {};        // query -> response, for this page view
  var timer = null, seq = 0, active = -1, options = [];

  function open() {
    list.hidden = false;
    input.setAttribute("aria-expanded", "true");
  }

  function close() {
    list.hidden = true;
    input.setAttribute("aria-expanded", "false");
    input.removeAttribute("aria-activedescendant");
    active = -1;
  }

  function note(text) {
    list.innerHTML = "";
    options = [];
    var li = document.createElement("li");
    li.className = "note";
    li.textContent = text;
    list.appendChild(li);
    open();
  }

  // The host name with the typed text in bold.
  function nameNode(name, query) {
    var span = document.createElement("span");
    span.className = "name";
    var at = query ? name.toLowerCase().indexOf(query.toLowerCase()) : -1;
    if (at < 0) {
      span.textContent = name;
    } else {
      var b = document.createElement("b");
      b.textContent = name.slice(at, at + query.length);
      span.append(name.slice(0, at), b, name.slice(at + query.length));
    }
    return span;
  }

  function render(data, query) {
    if (data.error) return note(data.error);
    list.innerHTML = "";
    options = data.hosts;
    active = -1;
    input.removeAttribute("aria-activedescendant");
    if (!options.length) {
      if (data.warnings && data.warnings.length) return note(data.warnings.join(" "));
      return query ? note("No OpenStack host matches; it will be searched as typed.") : close();
    }
    options.forEach(function (h, i) {
      var li = document.createElement("li");
      li.id = "host-opt-" + i;
      li.setAttribute("role", "option");
      li.setAttribute("aria-selected", "false");
      li.title = h.services.join(", ");
      var role = document.createElement("span");
      role.className = "role role-" + h.role;
      role.textContent = h.role;
      var services = document.createElement("span");
      services.className = "services";
      services.textContent = h.services.join(", ");
      li.append(nameNode(h.name, query), role, services);
      // mousedown, not click, so the input keeps focus and doesn't close the list first.
      li.addEventListener("mousedown", function (e) {
        e.preventDefault();
        choose(i);
      });
      list.appendChild(li);
    });
    open();
  }

  function fetchHosts() {
    var query = input.value.trim();
    var mine = ++seq;
    if (cache[query]) return render(cache[query], query);
    if (!Object.keys(cache).length) note("Loading hosts from OpenStack…");
    fetch(url + "?q=" + encodeURIComponent(query), {headers: {Accept: "application/json"}})
      .then(function (r) { return r.json(); })
      .then(function (data) {
        if (!data.error) cache[query] = data;
        if (mine === seq && document.activeElement === input) render(data, query);
      })
      .catch(function () {
        if (mine === seq) note("Couldn't load host suggestions.");
      });
  }

  function highlight(i) {
    var items = list.querySelectorAll('[role="option"]');
    if (!items.length) return;
    active = (i + items.length) % items.length;
    items.forEach(function (li, n) { li.setAttribute("aria-selected", n === active ? "true" : "false"); });
    input.setAttribute("aria-activedescendant", items[active].id);
    items[active].scrollIntoView({block: "nearest"});
  }

  function choose(i) {
    input.value = options[i].name;
    close();
    var q = document.getElementById("q");
    if (q) q.focus();
  }

  input.addEventListener("input", function () {
    clearTimeout(timer);
    timer = setTimeout(fetchHosts, DEBOUNCE_MS);
  });
  input.addEventListener("focus", fetchHosts);
  input.addEventListener("blur", function () {
    clearTimeout(timer);
    seq++;  // ignore responses still on their way
    close();
  });
  input.addEventListener("keydown", function (e) {
    if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      if (list.hidden) return fetchHosts();
      highlight(active + (e.key === "ArrowDown" ? 1 : -1));
    } else if (e.key === "Enter" && !list.hidden && active >= 0) {
      e.preventDefault();  // pick the suggestion instead of submitting the form
      choose(active);
    } else if (e.key === "Escape" && !list.hidden) {
      e.preventDefault();
      close();
    }
  });
})();
