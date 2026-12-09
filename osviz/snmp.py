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

"""Hypervisor kernel versions over SNMP (``SNMPv2-MIB::sysDescr.0``).

A minimal SNMPv2c ``GET`` client with no dependencies: :func:`get_many` sends
one request per host from a single UDP socket per address family and collects
the answers until all have replied or the timeout passes (then it retransmits
to the rest, ``retries`` times), so a hundred hosts take about as long as one.

The settings (the community above all, which is a password) are in a YAML
file, ``OSVIZ_SNMP_CONFIG`` (default ``/etc/osviz/snmp.yaml``, root:osviz
0640, re-read when it changes; see ``deploy/snmp.yaml.example``). Without the
file, or with no community in it, SNMP is off and nothing is queried.

:class:`KernelProbe` caches each host's answer for ``cache_seconds``, and a
failure for at most :data:`ERROR_CACHE_SECONDS`, in ``snmp-kernels.json`` in
the cache directory (``OSVIZ_CACHE_DIR``; see :mod:`osviz.shared`), shared by
every worker and tool: :meth:`KernelProbe.shared` is the one probe every
tool uses, and a file lock lets one worker query while the others wait for
its answers. An unusable directory falls back to memory per worker.
On Linux, ``sysDescr.0`` is ``uname -a`` without the node name repeated:
``Linux <node> <release> <version> <machine>``; :func:`kernel_version`
takes the release from it.

Every new answer is also added to the permanent kernel history
(:class:`osviz.kernel_history.KernelHistory`, keyed by hypervisor name), and
each result carries that hypervisor's ``history``.
"""

import contextlib
import dataclasses
import json
import logging
import os
import random
import selectors
import socket
import threading
import time

log = logging.getLogger(__name__)

DEFAULT_PATH = "/etc/osviz/snmp.yaml"
SYS_DESCR = "1.3.6.1.2.1.1.1.0"
ERROR_CACHE_SECONDS = 60
CACHE_FILE = "snmp-kernels.json"
# Which hypervisor field is the SNMP agent's address.
ADDRESSES = ("host_ip", "hypervisor_hostname", "service_host")

_INTEGER, _OCTETS, _NULL, _OID, _SEQUENCE = 0x02, 0x04, 0x05, 0x06, 0x30
_GET, _RESPONSE = 0xA0, 0xA2
_EXCEPTIONS = {0x80: "no such object", 0x81: "no such instance", 0x82: "end of MIB view"}
_ERRORS = {1: "tooBig", 2: "noSuchName", 3: "badValue", 4: "readOnly", 5: "genErr", 6: "noAccess"}


class SnmpError(Exception):
    """One host's query failed (no answer, an SNMP error, or a malformed reply)."""


class ConfigError(RuntimeError):
    """The SNMP settings file is unreadable or invalid."""


# --- BER encoding ----------------------------------------------------------------------------

def _length(n):
    if n < 0x80:
        return bytes([n])
    body = n.to_bytes((n.bit_length() + 7) // 8, "big")
    return bytes([0x80 | len(body)]) + body


def _tlv(tag, value):
    return bytes([tag]) + _length(len(value)) + value


def _int(n):
    return _tlv(_INTEGER, n.to_bytes(max(1, (n.bit_length() + 8) // 8), "big", signed=True))


def _oid(dotted):
    arcs = [int(a) for a in dotted.split(".")]
    out = bytearray([40 * arcs[0] + arcs[1]])
    for arc in arcs[2:]:
        chunk = [arc & 0x7F]
        arc >>= 7
        while arc:
            chunk.append(0x80 | (arc & 0x7F))
            arc >>= 7
        out += bytes(reversed(chunk))
    return _tlv(_OID, bytes(out))


def encode_get(community, request_id, oid):
    """An SNMPv2c GetRequest message for one OID."""
    varbind = _tlv(_SEQUENCE, _oid(oid) + _tlv(_NULL, b""))
    pdu = _tlv(_GET, _int(request_id) + _int(0) + _int(0) + _tlv(_SEQUENCE, varbind))
    return _tlv(_SEQUENCE, _int(1) + _tlv(_OCTETS, community.encode()) + pdu)


def _read(data, pos=0):
    """``(tag, value, next position)`` of the TLV at ``pos``."""
    if pos + 2 > len(data):
        raise SnmpError("truncated reply")
    tag, n = data[pos], data[pos + 1]
    pos += 2
    if n & 0x80:
        size = n & 0x7F
        if not 1 <= size <= 4 or pos + size > len(data):
            raise SnmpError("malformed reply")
        n = int.from_bytes(data[pos:pos + size], "big")
        pos += size
    if pos + n > len(data):
        raise SnmpError("truncated reply")
    return tag, data[pos:pos + n], pos + n


def _items(data):
    pos, out = 0, []
    while pos < len(data):
        tag, value, pos = _read(data, pos)
        out.append((tag, value))
    return out


def decode_response(data):
    """``(request_id, value)`` from a GetResponse; ``value`` is text, or an :class:`SnmpError`."""
    tag, body, _ = _read(data)
    if tag != _SEQUENCE:
        raise SnmpError("not an SNMP message")
    parts = _items(body)
    if len(parts) != 3 or parts[2][0] != _RESPONSE:
        raise SnmpError("not an SNMP response")
    pdu = _items(parts[2][1])
    if len(pdu) != 4 or any(t != _INTEGER for t, _ in pdu[:3]) or pdu[3][0] != _SEQUENCE:
        raise SnmpError("malformed response PDU")
    request_id, status, index = (int.from_bytes(v, "big", signed=True) for _, v in pdu[:3])
    if status:
        return request_id, SnmpError(f"agent returned {_ERRORS.get(status, status)} (index {index})")
    varbinds = _items(pdu[3][1])
    if not varbinds or varbinds[0][0] != _SEQUENCE:
        return request_id, SnmpError("empty response")
    pair = _items(varbinds[0][1])
    if len(pair) != 2:
        return request_id, SnmpError("malformed variable binding")
    vtag, value = pair[1]
    if vtag in _EXCEPTIONS:
        return request_id, SnmpError(f"agent has {_EXCEPTIONS[vtag]} for this OID")
    if vtag != _OCTETS:
        return request_id, SnmpError(f"unexpected value type 0x{vtag:02x}")
    return request_id, value.decode("utf-8", "replace")


# --- Querying ------------------------------------------------------------------------------------

def get_many(hosts, oid, community, port=161, timeout=1.0, retries=1):
    """GET ``oid`` from every host at once: ``{host: text or SnmpError}``."""
    results, pending = {}, {}   # pending: request id -> (host, sockaddr, socket)
    socks = {}
    base = random.randrange(1, 2**30)
    try:
        for i, host in enumerate(dict.fromkeys(hosts)):
            try:
                family, _, _, _, addr = socket.getaddrinfo(host, port, type=socket.SOCK_DGRAM)[0]
            except (OSError, UnicodeError) as exc:
                results[host] = SnmpError(f"cannot resolve {host}: {exc}")
                continue
            if family not in socks:
                socks[family] = socket.socket(family, socket.SOCK_DGRAM)
                socks[family].setblocking(False)
            pending[base + i] = (host, addr, socks[family])
        if pending:
            _exchange(pending, results, socks, oid, community, timeout, retries)
    finally:
        for s in socks.values():
            s.close()
    return results


def _exchange(pending, results, socks, oid, community, timeout, retries):
    with selectors.DefaultSelector() as sel:
        for s in socks.values():
            sel.register(s, selectors.EVENT_READ)
        for _ in range(retries + 1):
            for rid, (host, addr, s) in list(pending.items()):
                try:
                    s.sendto(encode_get(community, rid, oid), addr)
                except OSError as exc:
                    results[host] = SnmpError(f"cannot send: {exc.strerror or exc}")
                    del pending[rid]
            deadline = time.monotonic() + timeout
            while pending and (left := deadline - time.monotonic()) > 0:
                for key, _ in sel.select(left):
                    _receive(key.fileobj, pending, results)
            if not pending:
                return
    for host, _, _ in pending.values():
        results[host] = SnmpError(f"no answer within {timeout:g} s × {retries + 1} "
                                  f"(agent down, UDP blocked or wrong community)")


def _receive(sock, pending, results):
    while True:
        try:
            data, source = sock.recvfrom(65535)
        except (BlockingIOError, InterruptedError):
            return
        except OSError:  # e.g. ICMP port unreachable reported on the socket
            return
        try:
            rid, value = decode_response(data)
        except SnmpError:
            continue
        entry = pending.get(rid)
        if entry and source[:2] == entry[1][:2]:
            del pending[rid]
            results[entry[0]] = value


def kernel_version(sys_descr):
    """The kernel release from a Linux ``sysDescr``, else None."""
    words = (sys_descr or "").split()
    return words[2] if len(words) >= 3 and words[0] == "Linux" else None


# --- Settings ------------------------------------------------------------------------------------

@dataclasses.dataclass(frozen=True)
class Config:
    community: str = dataclasses.field(repr=False)
    port: int = 161
    timeout: float = 1.0          # seconds per attempt
    retries: int = 1              # extra attempts for hosts that haven't answered
    address: str = "host_ip"      # which hypervisor field to query (ADDRESSES)
    cache_seconds: float = 600.0  # how long an answer is reused


def config_path():
    return os.environ.get("OSVIZ_SNMP_CONFIG") or DEFAULT_PATH


def parse(data, path="the configuration"):
    """A :class:`Config` from parsed YAML, None when no community is set, or raise :class:`ConfigError`."""
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ConfigError(f"{path} must be a YAML mapping (community:, port:, ...)")
    community = "" if data.get("community") is None else str(data.get("community"))
    if community.strip() in ("", "REPLACE_ME"):
        return None
    problems = []
    try:
        port = int(data.get("port", Config.port))
        timeout = float(data.get("timeout", Config.timeout))
        retries = int(data.get("retries", Config.retries))
        cache_seconds = float(data.get("cache_seconds", Config.cache_seconds))
        if not 0 < port < 65536 or not 0 < timeout <= 30 or not 0 <= retries <= 5 or cache_seconds < 0:
            raise ValueError
    except (TypeError, ValueError):
        problems.append("port: must be 1-65535, timeout: 0-30 seconds, retries: 0-5 and cache_seconds: >= 0")
        port = timeout = retries = cache_seconds = None
    address = str(data.get("address") or Config.address)
    if address not in ADDRESSES:
        problems.append(f"address: must be one of {', '.join(ADDRESSES)}")
    if problems:
        raise ConfigError(f"{path}: " + "; ".join(problems))
    return Config(community=community, port=port, timeout=timeout, retries=retries,
                  address=address, cache_seconds=cache_seconds)


class ConfigFile:
    """The settings file, re-parsed when its modification time changes. Missing = SNMP off."""

    def __init__(self, path=None):
        self.path = path or config_path()
        self._lock = threading.Lock()
        self._stamp = self._config = self._error = None

    def load(self):
        """The current :class:`Config`, None when SNMP is off, or raise :class:`ConfigError`."""
        try:
            stamp = os.stat(self.path).st_mtime_ns
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise ConfigError(f"{self.path}: {exc.strerror}") from None
        with self._lock:
            if stamp != self._stamp:
                self._config = self._error = None
                try:
                    self._config = parse(self._read(), self.path)
                except ConfigError as exc:
                    self._error = exc
                self._stamp = stamp
            if self._error:
                raise self._error
            return self._config

    def _read(self):
        import yaml

        try:
            with open(self.path, encoding="utf-8") as f:
                return yaml.safe_load(f)
        except PermissionError:
            import pwd

            user = pwd.getpwuid(os.geteuid()).pw_name
            raise ConfigError(f"{self.path} is not readable by user {user!r} "
                              f"(it should be root:osviz 0640)") from None
        except OSError as exc:
            raise ConfigError(f"{self.path}: {exc.strerror}") from None
        except yaml.YAMLError as exc:
            raise ConfigError(f"{self.path} is not valid YAML: {exc}") from None


class KernelProbe:
    """Kernel versions of hypervisors over SNMP, cached per host in a file every worker and tool shares."""

    _shared = {}
    _shared_lock = threading.Lock()

    def __init__(self, config_file=None, query=get_many, clock=time.time, history=None, wall=time.time,
                 cache_dir=None):
        from .kernel_history import KernelHistory
        from .shared import default_cache_dir

        self.config_file = config_file if config_file is not None else ConfigFile()
        self.history = history if history is not None else KernelHistory()
        self.query, self.clock, self.wall = query, clock, wall
        self.cache_path = os.path.join(cache_dir or default_cache_dir(), CACHE_FILE)
        self._lock = threading.Lock()
        self._memory = None    # {"key", "hosts": {address: [expires, result]}} when the file can't be used
        self._memo = None      # (mtime_ns, data) of the last file read

    @classmethod
    def shared(cls):
        """The probe every tool in this process uses (one per settings file, state and cache directory)."""
        from .kernel_history import default_state_dir
        from .shared import default_cache_dir

        key = (os.environ.get("OSVIZ_SNMP_CONFIG") or DEFAULT_PATH, default_state_dir(), default_cache_dir())
        with cls._shared_lock:
            if key not in cls._shared:
                cls._shared[key] = cls()
            return cls._shared[key]

    def address(self, hv, config):
        """The address to query for one hypervisor (API-name dict), or None to skip it."""
        if str(hv.get("hypervisor_type") or "").lower() == "ironic":
            return None   # a bare metal node: host_ip is its conductor's
        if config.address == "service_host":
            return (hv.get("service") or {}).get("host")
        return hv.get(config.address) or hv.get("hypervisor_hostname")

    @staticmethod
    def name(hv):
        """The hypervisor's name in the kernel history."""
        return hv.get("hypervisor_hostname") or str(hv.get("id"))

    def lookup(self, hypervisors):
        """``{"results": {hv id: {address, sys_descr, kernel, error, history}}, "warnings": [...]}``.

        ``history`` is the hypervisor's recorded versions, oldest first (see
        :mod:`osviz.kernel_history`).

        None when SNMP is off. Never raises: a configuration problem gives ``results`` None and a warning.
        """
        try:
            config = self.config_file.load()
        except ConfigError as exc:
            return {"results": None, "warnings": [f"SNMP kernel versions unavailable: {exc}"]}
        if config is None:
            return None
        hvs = [hv for hv in hypervisors if hv.get("id") is not None]
        targets = {hv["id"]: self.address(hv, config) for hv in hvs}
        answers, new = self._answers(config, {a for a in targets.values() if a})
        discovered = {self.name(hv): (answers[a]["kernel"], answers[a]["sys_descr"])
                      for hv in hvs if (a := targets[hv["id"]]) in new and not answers[a]["error"]}
        self.history.record(discovered, self.wall())
        recorded = self.history.all()
        results = {hv["id"]: dict(answers[a], address=a, history=list(recorded.get(self.name(hv)) or []))
                   for hv in hvs if (a := targets[hv["id"]])}
        warnings = [p for p in [self.history.problem()] if p]
        if results and all(r["error"] for r in results.values()):
            warnings.append(f"No hypervisor answered SNMP on UDP port {config.port}: check the community "
                            f"in {self.config_file.path}, the agents and the firewall.")
        return {"results": results, "warnings": warnings}

    @staticmethod
    def _key(config):
        """Identifies the settings answers were obtained with, without storing the community."""
        import hashlib

        return hashlib.sha256(f"{config.community}\0{config.port}".encode()).hexdigest()

    def _load(self, key):
        """``{address: [expires, result]}`` cached for these settings."""
        if self._memory is not None:
            return dict(self._memory["hosts"]) if self._memory["key"] == key else {}
        try:
            mtime = os.stat(self.cache_path).st_mtime_ns
            if self._memo and self._memo[0] == mtime:
                data = self._memo[1]
            else:
                with open(self.cache_path, encoding="utf-8") as f:
                    data = json.load(f)
                self._memo = (mtime, data)
            return dict(data.get("hosts") or {}) if data.get("key") == key else {}
        except FileNotFoundError:
            return {}
        except (OSError, ValueError, AttributeError) as exc:
            log.warning("Ignoring unreadable SNMP cache %s: %s", self.cache_path, exc)
            return {}

    def _store(self, key, hosts):
        from .shared import write_json

        if self._memory is None:
            try:
                write_json(self.cache_path, {"key": key, "hosts": hosts}, prefix=".snmp-")
                return
            except OSError as exc:
                log.error("SNMP cache %s can't be written (%s); caching in memory", self.cache_path, exc)
        self._memory = {"key": key, "hosts": hosts}

    @contextlib.contextmanager
    def _exclusive(self):
        """This process's lock, plus the file lock shared with the other workers when it can be used."""
        import fcntl

        with self._lock:
            lock = None
            if self._memory is None:
                try:
                    os.makedirs(os.path.dirname(self.cache_path), exist_ok=True)
                    lock = open(self.cache_path + ".lock", "a")
                    fcntl.flock(lock, fcntl.LOCK_EX)
                except OSError as exc:
                    log.error("SNMP cache lock %s unusable (%s); caching in memory", self.cache_path, exc)
                    if lock:
                        lock.close()
                    lock, self._memory = None, {"key": None, "hosts": {}}
            try:
                yield
            finally:
                if lock:
                    lock.close()   # releases the flock

    def _answers(self, config, addresses):
        """``(results by address, the addresses just queried)``."""
        key = self._key(config)

        def fresh_in(hosts):
            now = self.clock()
            return {a: r for a, (expires, r) in hosts.items() if a in addresses and expires > now}

        fresh = fresh_in(self._load(key))
        missing = addresses - fresh.keys()
        if not missing:
            return fresh, set()
        with self._exclusive():
            # Another worker may have asked while this one waited for the lock.
            hosts = self._load(key)
            fresh = fresh_in(hosts)
            missing = addresses - fresh.keys()
            if missing:
                now = self.clock()
                started = time.monotonic()
                replies = self.query(sorted(missing), SYS_DESCR, config.community, port=config.port,
                                     timeout=config.timeout, retries=config.retries)
                failed = 0
                for a in missing:
                    value = replies.get(a, SnmpError("no result"))
                    if isinstance(value, Exception):
                        failed += 1
                        result = {"sys_descr": None, "kernel": None, "error": str(value)}
                        ttl = min(config.cache_seconds, ERROR_CACHE_SECONDS)
                    else:
                        result = {"sys_descr": value, "kernel": kernel_version(value), "error": None}
                        ttl = config.cache_seconds
                    hosts[a] = [now + ttl, result]
                    fresh[a] = result
                now = self.clock()
                self._store(key, {a: v for a, v in hosts.items() if v[0] > now})
                log.info("SNMP sysDescr from %d host(s) in %.2f s, %d failed",
                         len(missing), time.monotonic() - started, failed)
        return fresh, missing
