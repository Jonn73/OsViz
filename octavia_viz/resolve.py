"""Validate user input and turn it into a list of IP addresses."""

import ipaddress
import re
import socket

# RFC 1123 hostname: dot-separated labels of letters, digits and hyphens.
_LABEL = r"(?!-)[A-Za-z0-9-]{1,63}(?<!-)"
_HOSTNAME_RE = re.compile(rf"^{_LABEL}(\.{_LABEL})*\.?$")


class InvalidQuery(ValueError):
    """The input is neither an IP address nor a valid DNS name."""


class ResolutionError(LookupError):
    """The DNS name could not be resolved."""


def resolve(query):
    """Return ``(kind, [ip, ...])`` for an IP address or DNS name.

    ``kind`` is ``"ip"`` or ``"dns"``. Addresses are returned in the order
    the resolver gave them, without duplicates.
    """
    query = (query or "").strip()
    if not query:
        raise InvalidQuery("Enter an IP address or DNS name.")
    if len(query) > 253:
        raise InvalidQuery("Input is too long to be an IP address or DNS name.")

    try:
        return "ip", [str(ipaddress.ip_address(query))]
    except ValueError:
        pass

    if not _HOSTNAME_RE.match(query):
        raise InvalidQuery(f"'{query}' is not a valid IP address or DNS name.")

    try:
        infos = socket.getaddrinfo(query, None, proto=socket.IPPROTO_TCP)
    except socket.gaierror as exc:
        raise ResolutionError(f"Could not resolve '{query}': {exc.strerror}") from exc

    addresses = []
    for _family, _type, _proto, _canon, sockaddr in infos:
        # Drop any IPv6 zone index ("fe80::1%eth0").
        addr = str(ipaddress.ip_address(sockaddr[0].split("%", 1)[0]))
        if addr not in addresses:
            addresses.append(addr)
    if not addresses:
        raise ResolutionError(f"'{query}' did not resolve to any address.")
    return "dns", addresses
