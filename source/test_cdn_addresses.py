"""Exercise the CDN address opener without contacting any network service."""

import io
import socket
import ssl
import threading
import unittest
from unittest.mock import Mock, patch
import urllib.request

import cdn_addresses as cdn


HOST = "tlu.dl.delivery.mp.microsoft.com"
OTHER_HOST = "dl.delivery.mp.microsoft.com"
IPV4 = "58.216.46.6"
IPV6 = "240e:978:304:101::10"
URL = "http://" + HOST + "/package?fixture"
NO_RESPONSE = b"HTTP/1.1 200 OK\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"


def dns_record(ip, port=80):
    family = socket.AF_INET6 if ":" in ip else socket.AF_INET
    address = (ip, port, 0, 0) if family == socket.AF_INET6 else (ip, port)
    return family, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", address


def fake_socket(response=NO_RESPONSE):
    peer = Mock()
    peer.makefile.return_value = io.BytesIO(response)
    return peer


class CdnAddressesTests(unittest.TestCase):
    def setUp(self):
        proxies = patch.object(urllib.request, "getproxies", return_value={})
        self.proxies = proxies.start()
        self.addCleanup(proxies.stop)

    def openers(self, url=URL, *, limit=2):
        return cdn.address_openers(url, urllib.request.HTTPRedirectHandler, limit=limit)

    def test_discovery_keeps_only_distinct_public_addresses_and_both_families(self):
        records = [dns_record(address) for address in ("127.0.0.1", "224.0.0.1", "10.0.0.1", IPV4,
                   IPV4, "218.91.226.160", IPV6, "::ffff:8.8.8.8", "fe80::1%7")]
        with patch.object(socket, "getaddrinfo", return_value=records) as resolver:
            self.assertEqual([address for address, _ in self.openers()], [IPV4, IPV6])
        resolver.assert_called_once_with(HOST, 80, type=socket.SOCK_STREAM, proto=socket.IPPROTO_TCP)

    def test_one_address_is_not_an_alternate_path(self):
        with patch.object(socket, "getaddrinfo", return_value=[dns_record(IPV4), dns_record(IPV4)]):
            self.assertEqual(self.openers(limit=1), [])
        with patch.object(socket, "getaddrinfo", return_value=[dns_record(IPV4), dns_record(IPV6)]):
            self.assertEqual([address for address, _ in self.openers(limit=1)], [IPV4])

    def test_active_proxy_prevents_address_lookup(self):
        self.proxies.return_value = {"http": "http://proxy.example:8080"}
        with patch.object(urllib.request, "proxy_bypass", return_value=False), patch.object(socket, "getaddrinfo") as resolver:
            self.assertEqual(self.openers(), [])
        resolver.assert_not_called()

    def test_http_keeps_full_url_and_host_header_when_pin_changes_socket_endpoint(self):
        peer = fake_socket()
        with patch.object(socket, "getaddrinfo", return_value=[dns_record(IPV4), dns_record(IPV6)]):
            (_, opener), _ = self.openers()
        with patch.object(socket, "create_connection", return_value=peer) as connect:
            with opener.open(URL, timeout=2) as response:
                self.assertEqual(response.geturl(), URL)
        self.assertEqual(connect.call_args.args[0], (IPV4, 80))
        request = peer.sendall.call_args.args[0]
        self.assertIn(b"GET /package?fixture HTTP/1.1", request)
        self.assertIn(b"Host: " + HOST.encode("ascii"), request)

    def test_https_preserves_original_tls_server_name_and_verification(self):
        url = URL.replace("http:", "https:")
        peer = fake_socket()
        context = ssl.create_default_context()
        with patch.object(socket, "create_connection", return_value=peer) as connect, \
                patch.object(ssl, "_create_default_https_context", return_value=context), \
                patch.object(context, "wrap_socket", return_value=peer) as wrap:
            with patch.object(socket, "getaddrinfo", return_value=[dns_record(IPV4, 443), dns_record(IPV6, 443)]):
                (_, opener), _ = self.openers(url)
            with opener.open(url, timeout=2) as response:
                self.assertEqual(response.geturl(), url)
        self.assertEqual(connect.call_args.args[0], (IPV4, 443))
        self.assertEqual(wrap.call_args.kwargs["server_hostname"], HOST)
        self.assertTrue(context.check_hostname)
        self.assertEqual(context.verify_mode, ssl.CERT_REQUIRED)

    def test_redirect_to_an_origin_that_uses_a_proxy_does_not_pin_that_connection(self):
        self.proxies.return_value = {"http": "http://proxy.example:8080", "no": HOST}
        destination = "http://" + OTHER_HOST + "/new"
        redirect = fake_socket(("HTTP/1.1 302 Found\r\nLocation: " + destination +
                                "\r\nContent-Length: 0\r\nConnection: close\r\n\r\n").encode("ascii"))
        final = fake_socket()
        with patch.object(urllib.request, "proxy_bypass", side_effect=lambda host: host == HOST):
            with patch.object(socket, "getaddrinfo", return_value=[dns_record(IPV4), dns_record(IPV6)]):
                (_, opener), _ = self.openers()
            with patch.object(socket, "create_connection", side_effect=[redirect, final]) as connect:
                with opener.open(URL, timeout=2) as response:
                    self.assertEqual(response.geturl(), destination)
        self.assertEqual([call.args[0] for call in connect.call_args_list], [(IPV4, 80), ("proxy.example", 8080)])
        self.assertIn(("GET " + destination + " HTTP/1.1").encode("ascii"), final.sendall.call_args.args[0])

    def test_timed_out_dns_keeps_at_most_one_lookup_active(self):
        release = threading.Event()
        slot = threading.BoundedSemaphore(1)

        def slow_lookup(*args, **kwargs):
            release.wait(2)
            return []

        with patch.object(cdn, "DNS_TIMEOUT", .02), patch.object(cdn, "_DNS_SLOT", slot), \
                patch.object(socket, "getaddrinfo", side_effect=slow_lookup) as resolver:
            try:
                self.assertEqual(self.openers(), [])
                self.assertEqual(self.openers(), [])
                resolver.assert_called_once()
            finally:
                release.set()
                if slot.acquire(timeout=1):
                    slot.release()


if __name__ == "__main__":
    unittest.main(verbosity=2)
