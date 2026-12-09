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
// Console icons (osviz/_console.html): open /console/<id> in one popup window
// ("osviz-console", reused for every instance) instead of a tab. Delegated, so
// icons added later (side panels, refreshed tables) work too. Loaded on every
// page by _nav.html; without JavaScript the link's target opens a new tab.
(function () {
  "use strict";
  var FEATURES = "popup,width=980,height=720,resizable,scrollbars";
  document.addEventListener("click", function (ev) {
    if (ev.defaultPrevented || ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey) return;
    var link = ev.target.closest && ev.target.closest("a[data-console]");
    if (!link) return;
    var win = window.open(link.href, link.target || "osviz-console", FEATURES);
    if (!win) return;  // popup blocked: let the link open normally
    ev.preventDefault();
    ev.stopPropagation();  // don't also toggle a card or row the icon sits in
    win.focus();
  });
})();
