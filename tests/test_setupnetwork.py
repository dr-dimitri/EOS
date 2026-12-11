"""Tests for guided setup's read-only local device discovery."""

import socket
from contextlib import nullcontext
from http.client import HTTPConnection, HTTPResponse
from unittest.mock import Mock, call

import dns.message
import dns.rrset
import pytest

from akkudoktoreos.adapter import setupnetwork


class TestDiscoverSetupNetworkDevices:
    """Test manual address restrictions and automatic discovery boundaries."""

    @pytest.mark.parametrize(
        "host",
        [
            "",
            "http://192.168.10.8",
            "192.168.10.8:8080",
            "localhost",
            "device.local",
            "127.0.0.1",
            "8.8.8.8",
            "100.100.100.200",
            "169.254.169.254",
            "::1",
            "::ffff:192.168.10.8",
            "fd00:ec2::254",
        ],
    )
    def test_invalid_manual_address_does_not_contact_devices(
        self, host: str, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        identity = Mock()
        monkeypatch.setattr(setupnetwork, "_read_identity", identity)

        with pytest.raises(ValueError, match="private IPv4"):
            setupnetwork.discover_setup_network_devices(host)

        identity.assert_not_called()

    def test_manual_shelly_with_friendly_name(self, monkeypatch: pytest.MonkeyPatch) -> None:
        identity = Mock(
            return_value={
                "id": "shellypro4pm-f008d1d8b8b8",
                "mac": "F008D1D8B8B8",
                "model": "SPSW-004PE16EU",
                "gen": 2,
                "name": " Utility room ",
            }
        )
        monkeypatch.setattr(setupnetwork, "_read_identity", identity)

        assert setupnetwork.discover_setup_network_devices(" 192.168.10.8 ") == [
            {
                "id": "network:shelly:f008d1d8b8b8",
                "name": "Utility room",
                "manufacturer": "Shelly",
                "model": "SPSW-004PE16EU",
                "source": "network",
                "host": "192.168.10.8",
                "entities": [],
            }
        ]
        identity.assert_called_once_with("192.168.10.8", "/shelly")

    def test_manual_fronius(self, monkeypatch: pytest.MonkeyPatch) -> None:
        identity = Mock(side_effect=[{}, {"APIVersion": 1, "BaseURL": "/solar_api/v1/"}])
        monkeypatch.setattr(setupnetwork, "_read_identity", identity)

        devices = setupnetwork.discover_setup_network_devices("172.16.20.8")

        assert devices[0]["id"] == "network:fronius:172.16.20.8"
        assert devices[0]["manufacturer"] == "Fronius"
        assert devices[0]["host"] == "172.16.20.8"
        assert devices[0]["entities"] == []
        assert identity.call_args_list == [
            call("172.16.20.8", "/shelly"),
            call("172.16.20.8", "/solar_api/GetAPIVersion.cgi"),
        ]

    def test_automatic_probes_only_valid_advertisements(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        sock = Mock()

        def replies(packet: bytes, address: tuple[str, int]) -> None:
            assert address == ("224.0.0.251", 5353)
            query = dns.message.from_wire(packet)
            response = dns.message.make_response(query)
            response.answer.append(
                dns.rrset.from_text(
                    "_shelly._tcp.local.", 120, "IN", "PTR", "shellypm._shelly._tcp.local."
                )
            )
            response.additional.append(
                dns.rrset.from_text("wrong-target.local.", 120, "IN", "A", "192.168.10.7")
            )
            answer = response.to_wire()
            response.id ^= 1
            sock.recvfrom.side_effect = [
                (b"invalid DNS", ("192.168.10.6", 5353)),
                (answer, ("192.168.10.7", 53)),
                (answer, ("169.254.169.254", 5353)),
                (response.to_wire(), ("192.168.10.7", 5353)),
                (answer, ("192.168.10.8", 5353)),
                (answer, ("192.168.10.8", 5353)),
                TimeoutError,
            ]

        sock.sendto.side_effect = replies
        monkeypatch.setattr(setupnetwork.socket, "socket", Mock(return_value=nullcontext(sock)))
        identity = Mock(return_value={"type": "SHSW-21", "mac": "5ECF7F1632E8", "fw": "20230913"})
        monkeypatch.setattr(setupnetwork, "_read_identity", identity)

        devices = setupnetwork.discover_setup_network_devices()

        assert [device["id"] for device in devices] == ["network:shelly:5ecf7f1632e8"]
        identity.assert_called_once_with("192.168.10.8", "/shelly")


class TestReadIdentity:
    """Test HTTP identity response limits without contacting the LAN."""

    def test_deadline_interrupts_detached_response(self, monkeypatch: pytest.MonkeyPatch) -> None:
        timer = Mock()
        start_timer = Mock(return_value=timer)
        monotonic = Mock(side_effect=[0.0, 0.25, 1.5])
        monkeypatch.setattr(setupnetwork, "Timer", start_timer)
        monkeypatch.setattr(setupnetwork, "time", Mock(monotonic=monotonic))

        client, peer = socket.socketpair()
        with client, peer:
            client.settimeout(0.1)
            peer.sendall(
                b'HTTP/1.1 200 OK\r\nConnection: close\r\nContent-Length: 128\r\n\r\n{"ok": true}'
            )
            connection = HTTPConnection("192.168.10.8")
            read_response = connection.getresponse

            def connect_pair() -> None:
                connection.sock = client

            def expired_response() -> HTTPResponse:
                response = read_response()
                assert connection.sock is None
                delay, interrupt, arguments = start_timer.call_args.args
                assert delay == 1.25
                interrupt(*arguments)
                return response

            monkeypatch.setattr(connection, "connect", connect_pair)
            monkeypatch.setattr(connection, "getresponse", expired_response)
            monkeypatch.setattr(setupnetwork, "HTTPConnection", Mock(return_value=connection))

            assert setupnetwork._read_identity("192.168.10.8", "/shelly") == {}

        assert monotonic.call_count == 3
        assert timer.method_calls == [call.start(), call.cancel(), call.join()]

    @pytest.mark.parametrize("status", [302, 401])
    def test_ignores_redirects_and_auth(self, status: int, monkeypatch: pytest.MonkeyPatch) -> None:
        response = Mock(status=status)
        connection = Mock()
        connection.getresponse.return_value = nullcontext(response)
        http_connection = Mock(return_value=connection)
        monkeypatch.setattr(setupnetwork, "HTTPConnection", http_connection)

        assert setupnetwork._read_identity("192.168.10.8", "/shelly") == {}
        http_connection.assert_called_once_with("192.168.10.8", port=80, timeout=1.5)
        connection.request.assert_called_once_with(
            "GET", "/shelly", headers={"Accept": "application/json"}
        )
        response.read.assert_not_called()
        connection.close.assert_called_once()

    def test_rejects_oversized_body(self, monkeypatch: pytest.MonkeyPatch) -> None:
        response = Mock(status=200)
        response.read.return_value = b" " * (setupnetwork._MAX_BODY_BYTES + 1)
        connection = Mock()
        connection.getresponse.return_value = nullcontext(response)
        monkeypatch.setattr(setupnetwork, "HTTPConnection", Mock(return_value=connection))

        assert setupnetwork._read_identity("192.168.10.8", "/shelly") == {}
        response.read.assert_called_once_with(setupnetwork._MAX_BODY_BYTES + 1)
