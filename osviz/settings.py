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

"""The suite's own settings file, ``OSVIZ_CONFIG`` (default ``/etc/osviz/osviz.yaml``).

A YAML mapping with one section per tool that has settings (see
``deploy/osviz.yaml.example``); each tool reads and checks its own section.
The file is optional (missing = every tool's built-in defaults) and re-read
when it changes (modification time, size or inode), so edits need no
restart. Credentials never go here: they stay in ``clouds.yaml``,
``opensearch.yaml`` and ``snmp.yaml``.
"""

import os
import threading

DEFAULT_PATH = "/etc/osviz/osviz.yaml"


class SettingsError(RuntimeError):
    """The settings file exists but can't be used (unreadable, invalid YAML, not a mapping)."""


def settings_path():
    return os.environ.get("OSVIZ_CONFIG") or DEFAULT_PATH


class SettingsFile:
    """The settings file, re-parsed when its modification time changes."""

    _shared = {}
    _shared_lock = threading.Lock()

    def __init__(self, path=None):
        self.path = path or settings_path()
        self._lock = threading.Lock()
        self._stamp = self._data = self._error = None

    @classmethod
    def shared(cls):
        """One reader per path in this process."""
        path = settings_path()
        with cls._shared_lock:
            if path not in cls._shared:
                cls._shared[path] = cls(path)
            return cls._shared[path]

    def load(self):
        """The whole mapping (``{}`` when the file is missing), or raise :class:`SettingsError`."""
        try:
            st = os.stat(self.path)
            stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise SettingsError(f"{self.path}: {exc.strerror}") from None
        with self._lock:
            if stamp != self._stamp:
                self._data = self._error = None
                try:
                    self._data = self._read()
                except SettingsError as exc:
                    self._error = exc
                self._stamp = stamp
            if self._error:
                raise self._error
            return self._data

    def section(self, name):
        """One tool's section (``{}`` when absent), or raise :class:`SettingsError`."""
        value = self.load().get(name)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise SettingsError(f"{self.path}: {name}: must be a mapping")
        return value

    def _read(self):
        import yaml

        try:
            with open(self.path, encoding="utf-8") as f:
                data = yaml.safe_load(f)
        except PermissionError:
            import pwd

            user = pwd.getpwuid(os.geteuid()).pw_name
            raise SettingsError(f"{self.path} is not readable by user {user!r} "
                                f"(it should be root:osviz 0640)") from None
        except OSError as exc:
            raise SettingsError(f"{self.path}: {exc.strerror}") from None
        except yaml.YAMLError as exc:
            raise SettingsError(f"{self.path} is not valid YAML: {exc}") from None
        if data is None:
            return {}
        if not isinstance(data, dict):
            raise SettingsError(f"{self.path} must be a YAML mapping (networks:, ...)")
        return data
