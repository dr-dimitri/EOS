"""Discover supported local devices for guided setup without changing device settings."""

import ipaddress
import json
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, suppress
from http.client import HTTPConnection, HTTPException
from threading import Timer

import dns.exception
import dns.flags
import dns.message
import dns.name
import dns.rdatatype

from akkudoktoreos.adapter.setuphomeassistant import DiscoveredSetupDevice

_PRIVATE_NETWORKS = tuple(
    ipaddress.IPv4Network(network) for network in ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16")
)
_MDNS_ADDRESS = ("224.0.0.251", 5353)
_SHELLY_SERVICE = dns.name.from_text("_shelly._tcp.local.")
_MDNS_TIMEOUT = 1.5
_HTTP_TIMEOUT = 1.5
_MAX_DEVICES = 12
_MAX_MDNS_PACKETS = 128
_MAX_BODY_BYTES = 16 * 1024
_SHELLY_INFO = "/shelly"
_FRONIUS_API_VERSION = "/solar_api/GetAPIVersion.cgi"
_FRONIUS_BASE_URLS = {0: "/solar_api/", 1: "/solar_api/v1/"}
_MAC_ADDRESS = re.compile(r"[0-9a-f]{12}", re.IGNORECASE | re.ASCII)


def _private_ip(host: str) -> str:
    """Validate a numeric private IPv4 address and return its canonical spelling."""
    error_message = "Enter a private IPv4 address."
    try:
        address = ipaddress.IPv4Address(host.strip())
    except ValueError as error:
        raise ValueError(error_message) from error
    if not any(address in network for network in _PRIVATE_NETWORKS):
        raise ValueError(error_message)
    return str(address)


def _advertises_shelly(packet: bytes, query_id: int) -> bool:
    """Check that the packet answers our request for the Shelly service."""
    try:
        message = dns.message.from_wire(packet)
    except (dns.exception.DNSException, ValueError):
        return False
    return bool(
        message.id == query_id
        and message.flags & dns.flags.QR
        and message.rcode() == 0
        and any(
            record.name == _SHELLY_SERVICE and record.rdtype == dns.rdatatype.PTR
            for record in message.answer
        )
    )


def _advertised_shelly_hosts() -> list[str]:
    """Collect private IPv4 senders that advertise the Shelly mDNS service."""
    query = dns.message.make_query(_SHELLY_SERVICE, dns.rdatatype.PTR, flags=0)
    hosts: set[str] = set()
    try:
        # An ephemeral source port requests legacy-unicast mDNS replies (RFC 6762 §6.7).
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
            sock.sendto(query.to_wire(), _MDNS_ADDRESS)
            deadline = time.monotonic() + _MDNS_TIMEOUT
            for _ in range(_MAX_MDNS_PACKETS):
                remaining = deadline - time.monotonic()
                if remaining <= 0 or len(hosts) >= _MAX_DEVICES:
                    break
                sock.settimeout(remaining)
                packet, (sender, port) = sock.recvfrom(9216)
                if port != _MDNS_ADDRESS[1] or not _advertises_shelly(packet, query.id):
                    continue
                try:
                    hosts.add(_private_ip(sender))
                except ValueError:
                    continue
    except OSError:
        # Local multicast may be unavailable to the EOS process.
        pass
    return sorted(hosts)


def _read_identity(host: str, path: str) -> dict[str, object]:
    """Read a fixed identity endpoint with neither redirects nor a proxy."""
    deadline = time.monotonic() + _HTTP_TIMEOUT
    try:
        with closing(HTTPConnection(host, port=80, timeout=_HTTP_TIMEOUT)) as connection:
            connection.connect()
            sock = connection.sock
            remaining = deadline - time.monotonic()
            if sock is None or remaining <= 0:
                return {}
            # Keep the socket itself. getresponse() can detach it from the connection
            # when the response is read through a file with Connection: close.
            timeout = Timer(remaining, _shutdown_socket, (sock,))
            timeout.start()
            try:
                connection.request("GET", path, headers={"Accept": "application/json"})
                with connection.getresponse() as response:
                    if response.status != 200:
                        return {}
                    body = response.read(_MAX_BODY_BYTES + 1)
            finally:
                timeout.cancel()
                timeout.join()
        if time.monotonic() >= deadline or len(body) > _MAX_BODY_BYTES:
            return {}
        data = json.loads(body)
    except (OSError, HTTPException, ValueError, RecursionError):
        return {}
    return data if isinstance(data, dict) else {}


def _shutdown_socket(sock: socket.socket) -> None:
    """Interrupt an exchange, allowing for a socket that has already closed."""
    with suppress(OSError):
        sock.shutdown(socket.SHUT_RDWR)


def _device_text(value: object) -> str | None:
    """Return bounded, non-empty device-provided display text."""
    if isinstance(value, str):
        return value.strip()[:120] or None
    return None


def _shelly_device(host: str) -> DiscoveredSetupDevice | None:
    """Read the identity endpoint shared by Shelly Gen1 and later devices."""
    identity = _read_identity(host, _SHELLY_INFO)
    mac = identity.get("mac")
    if not isinstance(mac, str) or not _MAC_ADDRESS.fullmatch(mac):
        return None
    model = _device_text(identity.get("model")) or _device_text(identity.get("type"))
    device_id = _device_text(identity.get("id"))
    if not model or not (model.startswith("SH") or (device_id and device_id.startswith("shelly"))):
        return None
    return {
        "id": f"network:shelly:{mac.lower()}",
        "name": _device_text(identity.get("name")) or f"Shelly {model}",
        "manufacturer": "Shelly",
        "model": model,
        "source": "network",
        "host": host,
        "entities": [],
    }


def _fronius_device(host: str) -> DiscoveredSetupDevice | None:
    """Identify a Fronius device exposing the Solar API version endpoint."""
    identity = _read_identity(host, _FRONIUS_API_VERSION)
    version = identity.get("APIVersion")
    if type(version) is not int or version not in _FRONIUS_BASE_URLS:
        return None
    if identity.get("BaseURL") != _FRONIUS_BASE_URLS[version]:
        return None
    return {
        "id": f"network:fronius:{host}",
        "name": "Fronius Solar API",
        "manufacturer": "Fronius",
        "model": None,
        "source": "network",
        "host": host,
        "entities": [],
    }


def discover_setup_network_devices(host: str | None = None) -> list[DiscoveredSetupDevice]:
    """Find advertised Shelly devices or check the identity at one private IPv4 address.

    Args:
        host: Optional private IPv4 address to check for Shelly or Fronius.

    Returns:
        Identified devices. A network-only device has no Home Assistant entity IDs.

    Raises:
        ValueError: The supplied host is not a private IPv4 address.
    """
    if host is not None:
        address = _private_ip(host)
        device = _shelly_device(address) or _fronius_device(address)
        return [device] if device else []

    hosts = _advertised_shelly_hosts()
    if not hosts:
        return []
    with ThreadPoolExecutor(max_workers=len(hosts)) as executor:
        devices = {device["id"]: device for device in executor.map(_shelly_device, hosts) if device}
    return sorted(devices.values(), key=lambda device: (device["name"].casefold(), device["id"]))
