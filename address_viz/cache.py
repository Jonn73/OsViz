# SPDX-License-Identifier: GPL-3.0-or-later
# This file is part of OpenStack Visualiser (osviz).
#
# osviz is free software: you can redistribute it and/or modify it under the terms of the
# GNU General Public License as published by the Free Software Foundation, either version 3
# of the License, or (at your option) any later version.
#
# osviz is distributed in the hope that it will be useful, but WITHOUT ANY WARRANTY; without
# even the implied warranty of MERCHANTABILITY or FITNESS FOR A PARTICULAR PURPOSE. See the
# GNU General Public License for more details. You should have received a copy of it in the
# LICENSE file; if not, see <https://www.gnu.org/licenses/>.

"""A short-lived cache of instance search results, shared by the gunicorn workers.

Each search page stores its result here, and the CSV export reads it back,
so downloading what is on screen doesn't repeat the Neutron, Nova and
Keystone calls. The export request usually reaches a different worker
from the page, so results are JSON files in
``<cache dir>/instance-search/`` (the usage tool's ``OSVIZ_CACHE_DIR``),
one per cloud, region, mode and query, named by a hash of those. A file
older than the TTL counts as missing, and stale files are removed now and
then. If the directory can't be used, each worker caches in memory instead.
"""

import hashlib
import json
import logging
import os
import tempfile
import threading
import time

log = logging.getLogger(__name__)

SUBDIR = "instance-search"
PURGE_EVERY = 60  # seconds between sweeps for stale files, per worker
MEMORY_LIMIT = 200  # entries kept per worker when caching in memory


def cache_minutes():
    """``OSVIZ_SEARCH_CACHE_MINUTES`` (default 10; 0 turns the cache off)."""
    try:
        return max(float(os.environ.get("OSVIZ_SEARCH_CACHE_MINUTES") or 10), 0.0)
    except ValueError:
        return 10.0


class ResultCache:
    def __init__(self, directory, ttl, scope=""):
        """``ttl`` in seconds (0: never cache); ``scope`` (cloud and region) is part of every key."""
        self.ttl, self.scope = ttl, scope
        self.directory = os.path.join(directory, SUBDIR) if directory else None
        self.problem = self._check() if self.directory and ttl else None
        self._memory = {}  # key -> (stored at, result), when the directory is unusable
        self._lock = threading.Lock()
        self._purged = 0.0

    def _check(self):
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            if os.access(self.directory, os.W_OK | os.X_OK):
                return None
            error = "not writable"
        except OSError as exc:
            error = exc.strerror or str(exc)
        log.warning("Instance search cache directory %s unusable (%s); caching in memory", self.directory, error)
        return error

    def _key(self, mode, query, deleted=False):
        raw = json.dumps([self.scope, mode, query] + (["deleted"] if deleted else []))
        return hashlib.sha256(raw.encode()).hexdigest()

    def _path(self, key):
        return os.path.join(self.directory, key + ".json")

    @property
    def on_disk(self):
        return bool(self.directory and not self.problem)

    def get(self, mode, query, deleted=False):
        """The cached result for this search, or None if missing or older than the TTL."""
        if not self.ttl:
            return None
        key = self._key(mode, query, deleted)
        if not self.on_disk:
            with self._lock:
                stored = self._memory.get(key)
            return stored[1] if stored and time.time() - stored[0] <= self.ttl else None
        path = self._path(key)
        try:
            if time.time() - os.stat(path).st_mtime > self.ttl:
                return None
            with open(path, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return None

    def put(self, mode, query, result, deleted=False):
        if not self.ttl:
            return
        key = self._key(mode, query, deleted)
        if not self.on_disk:
            with self._lock:
                self._memory[key] = (time.time(), result)
                if len(self._memory) > MEMORY_LIMIT:  # drop the oldest
                    del self._memory[min(self._memory, key=lambda k: self._memory[k][0])]
            return
        try:
            fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".tmp-", suffix=".json")
            with os.fdopen(fd, "w", encoding="utf-8") as f:  # mkstemp: mode 0600
                json.dump(result, f)
            os.replace(tmp, self._path(key))  # atomic, so readers never see half a file
        except OSError as exc:
            log.warning("Couldn't cache instance search result: %s", exc)
            try:
                os.unlink(tmp)
            except (OSError, UnboundLocalError):
                pass
        self._purge()

    def _purge(self):
        now = time.time()
        if now - self._purged < PURGE_EVERY:
            return
        self._purged = now
        try:
            names = os.listdir(self.directory)
        except OSError:
            return
        for name in names:
            if not name.endswith(".json"):
                continue
            path = os.path.join(self.directory, name)
            try:
                if now - os.stat(path).st_mtime > max(self.ttl, 60) * 2:
                    os.unlink(path)
            except OSError:
                pass  # another worker got there first
