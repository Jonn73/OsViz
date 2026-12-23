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

"""The permanent record of each hypervisor's kernel versions, as SNMP discovers them.

One JSON file, ``kernel-history.json`` in the state directory (``OSVIZ_STATE_DIR``,
else systemd's ``StateDirectory`` (``$STATE_DIRECTORY``, ``/var/lib/osviz``),
else ``~/.local/state/osviz``), shared by every worker and tool. It is never
pruned::

    {"version": 1,
     "hosts": {"<hypervisor_hostname>": [
         {"kernel": "6.8.0-45-generic", "sys_descr": "Linux ...", "first_seen": 1.7e9, "last_seen": 1.7e9},
         {"kernel": "6.8.0-48-generic", ...}]}}       # oldest first

:meth:`KernelHistory.record` extends the last entry's ``last_seen`` while the
version stays the same and appends an entry when it changes. Writes take an
``fcntl`` lock and replace the file atomically (mode 0600). If the directory
can't be used, the history is kept in memory for this worker and
:meth:`KernelHistory.problem` says why.
"""

import contextlib
import fcntl
import json
import logging
import os
import tempfile
import threading

log = logging.getLogger(__name__)

FILE_NAME = "kernel-history.json"
VERSION = 1


def default_state_dir():
    """OSVIZ_STATE_DIR, systemd's StateDirectory= ($STATE_DIRECTORY), or ~/.local/state/osviz."""
    if os.environ.get("OSVIZ_STATE_DIR"):
        return os.environ["OSVIZ_STATE_DIR"]
    if os.environ.get("STATE_DIRECTORY"):
        return os.environ["STATE_DIRECTORY"].split(":")[0]
    base = os.environ.get("XDG_STATE_HOME") or os.path.expanduser("~/.local/state")
    return os.path.join(base, "osviz")


def version_key(entry):
    """What identifies a version: the kernel release, else the whole sysDescr."""
    return entry.get("kernel") or entry.get("sys_descr")


def changed(entries):
    """True when more than one version has been recorded."""
    return len(entries or []) > 1


class KernelHistory:
    def __init__(self, directory=None):
        self.directory = directory or default_state_dir()
        self.path = os.path.join(self.directory, FILE_NAME)
        self._lock = threading.Lock()
        self._memo = None      # (mtime_ns, hosts) of the last file read
        self._memory = None    # hosts, when the directory can't be used
        self._problem = None

    def problem(self):
        """Why the history can't be saved to its file (it is then kept in memory), or None."""
        return self._problem

    def _usable(self):
        try:
            os.makedirs(self.directory, mode=0o700, exist_ok=True)
            if not os.access(self.directory, os.W_OK | os.X_OK):
                raise PermissionError("not writable")
            self._problem = None
            return True
        except OSError as exc:
            reason = exc.strerror or str(exc)
            if self._problem is None:
                log.error("Kernel history directory %s can't be used: %s", self.directory, reason)
            self._problem = (f"The kernel version history can't be saved in {self.directory} ({reason}); "
                             f"it is kept in memory until the service restarts. Set OSVIZ_STATE_DIR or run "
                             f"under the osviz systemd unit (StateDirectory=osviz).")
            return False

    def _read_file(self):
        try:
            mtime = os.stat(self.path).st_mtime_ns
        except FileNotFoundError:
            return {}
        if self._memo and self._memo[0] == mtime:
            return self._memo[1]
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
            hosts = data["hosts"] if data.get("version") == VERSION else {}
            if not isinstance(hosts, dict):
                raise ValueError("hosts is not a mapping")
        except (OSError, ValueError, KeyError, AttributeError) as exc:
            log.warning("Ignoring unreadable kernel history %s: %s", self.path, exc)
            return {}
        self._memo = (mtime, hosts)
        return hosts

    def _write_file(self, hosts):
        fd, tmp = tempfile.mkstemp(dir=self.directory, prefix=".kernel-history-", suffix=".json")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"version": VERSION, "hosts": hosts}, f, indent=1, sort_keys=True)
            os.replace(tmp, self.path)
        except BaseException:
            with contextlib.suppress(OSError):
                os.unlink(tmp)
            raise

    def all(self):
        """``{hypervisor name: [entries, oldest first]}``."""
        with self._lock:
            if self._memory is not None or not self._usable():
                return dict(self._memory or {})
            return dict(self._read_file())

    def get(self, name):
        return list(self.all().get(name) or [])

    def record(self, answers, at):
        """Record ``{hypervisor name: (kernel, sys_descr)}`` discovered at time ``at``."""
        if not answers:
            return
        with self._lock:
            if self._memory is None and self._usable():
                try:
                    with open(self.path + ".lock", "a") as lock:
                        fcntl.flock(lock, fcntl.LOCK_EX)
                        hosts = json.loads(json.dumps(self._read_file()))  # a copy to change
                        _merge(hosts, answers, at)
                        self._write_file(hosts)
                    return
                except OSError as exc:
                    log.error("Could not save the kernel history %s: %s", self.path, exc)
                    self._problem = f"The kernel version history can't be saved in {self.path}: {exc}"
                    self._memory = json.loads(json.dumps(self._read_file()))
            if self._memory is None:
                self._memory = {}
            _merge(self._memory, answers, at)


def _merge(hosts, answers, at):
    for name, (kernel, sys_descr) in answers.items():
        entries = hosts.setdefault(name, [])
        new = {"kernel": kernel, "sys_descr": sys_descr}
        if entries and version_key(entries[-1]) == version_key(new):
            entries[-1]["last_seen"] = max(entries[-1].get("last_seen") or at, at)
            entries[-1]["sys_descr"] = sys_descr
        else:
            entries.append({**new, "first_seen": at, "last_seen": at})


def _when(ts):
    import datetime

    if not ts:
        return "–"
    return datetime.datetime.fromtimestamp(ts, datetime.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def view(entries):
    """Recorded versions for display, newest first: ``[{kernel, sys_descr, first_seen, last_seen, current}]``.

    ``kernel`` falls back to the sysDescr (non-Linux agents); times are UTC text.
    """
    out = []
    for i, e in enumerate(reversed(entries or [])):
        out.append({"kernel": e.get("kernel") or e.get("sys_descr") or "?", "sys_descr": e.get("sys_descr"),
                    "first_seen": _when(e.get("first_seen")), "last_seen": _when(e.get("last_seen")),
                    "first_seen_ts": e.get("first_seen"), "last_seen_ts": e.get("last_seen"),
                    "current": i == 0})
    return out
