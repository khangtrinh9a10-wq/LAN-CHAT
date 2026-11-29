"""Kiểm tra chọn mạng, tính subnet broadcast và cấu hình discovery."""

from ipaddress import IPv4Interface
import json
import subprocess
import unittest
from unittest.mock import Mock, patch

from lan_chat.network.network_config import detect_lan_interface
from lan_chat.network.peer_registry import PeerRegistry
from lan_chat.network.udp_discovery import UDPDiscovery


class BroadcastAutoTests(unittest.TestCase):
    def detect(self, records):
        with patch("lan_chat.network.network_config.sys.platform", "win32"), patch(
            "lan_chat.network.network_config.subprocess.run", return_value=Mock(stdout=json.dumps(records))
        ):
            return detect_lan_interface()

    def test_subnets_and_gateway_priority(self):
        for ip, prefix, expected in (("10.0.13.15", 16, "10.0.255.255"),
                                      ("192.168.1.20", 24, "192.168.1.255"),
                                      ("172.20.130.5", 20, "172.20.143.255")):
            with self.subTest(prefix=prefix):
                interface = self.detect([
                    {"ip": "192.168.56.1", "prefix": 24, "gateway": False, "metric": 1},
                    {"ip": ip, "prefix": prefix, "gateway": True, "metric": 50},
                ])
                self.assertEqual(str(interface.network.broadcast_address), expected)

    def test_connected_lan_without_gateway(self):
        interface = self.detect([{"ip": "192.168.4.10", "prefix": 24,
                                  "gateway": False, "metric": 20}])
        self.assertEqual(str(interface.ip), "192.168.4.10")

    def test_empty_or_non_broadcast_network_is_reported(self):
        for records in ([], [{"ip": "127.0.0.1", "prefix": 8, "gateway": False, "metric": 1}],
                        [{"ip": "10.1.1.1", "prefix": 32, "gateway": True, "metric": 1}]):
            with self.subTest(records=records), self.assertRaises(OSError):
                self.detect(records)

    def test_read_failure_is_actionable(self):
        with patch("lan_chat.network.network_config.sys.platform", "win32"), patch(
            "lan_chat.network.network_config.subprocess.run", side_effect=subprocess.TimeoutExpired("powershell", 30)
        ), self.assertRaisesRegex(OSError, "--broadcast"):
            detect_lan_interface()

    def test_auto_binds_sender_to_selected_interface_and_refreshes_on_restart(self):
        discovery = UDPDiscovery("a", "A", 5001, PeerRegistry())
        with patch("lan_chat.network.udp_discovery.detect_lan_interface", side_effect=[
            IPv4Interface("10.0.13.15/16"), IPv4Interface("192.168.1.10/24")
        ]), patch("lan_chat.network.udp_discovery.socket.socket") as factory, patch("lan_chat.network.udp_discovery.threading.Thread") as thread:
            thread.return_value.is_alive.return_value = False
            discovery.start()
            discovery._send_single_broadcast()
            self.assertEqual(factory.return_value.sendto.call_args.args[1], ("10.0.255.255", 9999))
            factory.return_value.bind.assert_called_with(("10.0.13.15", 0))
            discovery.stop()
            discovery.start()
            self.assertEqual(discovery.broadcast_ip, "192.168.1.255")
            discovery.stop()

    def test_manual_override_skips_detection(self):
        discovery = UDPDiscovery("a", "A", 5001, PeerRegistry(), broadcast_ip="127.0.0.1")
        with patch("lan_chat.network.udp_discovery.detect_lan_interface") as detect, patch(
            "lan_chat.network.udp_discovery.socket.socket"
        ) as factory, patch("lan_chat.network.udp_discovery.threading.Thread"):
            discovery.start()
            discovery._send_single_broadcast()
            detect.assert_not_called()
            self.assertEqual(factory.return_value.sendto.call_args.args[1], ("127.0.0.1", 9999))
            discovery.stop()

    def test_auto_failure_does_not_open_listener(self):
        with patch("lan_chat.network.udp_discovery.detect_lan_interface", side_effect=OSError("offline")), patch(
            "lan_chat.network.udp_discovery.socket.socket"
        ) as factory, self.assertRaises(OSError):
            UDPDiscovery("a", "A", 5001, PeerRegistry()).start()
        factory.assert_not_called()
