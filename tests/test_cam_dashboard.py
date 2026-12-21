#!/usr/bin/env python3
"""Comprehensive unit and integration test suite for CamGuard NVR (cam-dashboard).

Run with:
    python3 -m unittest discover -s cam-dashboard/tests -v
or:
    python3 cam-dashboard/tests/test_cam_dashboard.py -v
"""

from __future__ import annotations

import base64
import http.client
import json
import os
from pathlib import Path
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from unittest import mock

_DEFAULT_DASHBOARD_DIR = Path(__file__).resolve().parent.parent
CAM_DASHBOARD_DIR = (
    _DEFAULT_DASHBOARD_DIR
    if (_DEFAULT_DASHBOARD_DIR / "server.py").is_file()
    else Path(os.environ.get("CAM_DASHBOARD_DIR", str(_DEFAULT_DASHBOARD_DIR)))
)
if str(CAM_DASHBOARD_DIR) not in sys.path:
    sys.path.insert(0, str(CAM_DASHBOARD_DIR))

import analytics_storage  # noqa: E402
import camera_manager  # noqa: E402
import file_utils  # noqa: E402
import oui_vendors  # noqa: E402
import public_cameras  # noqa: E402
import public_catalog_engine  # noqa: E402
import scanner  # noqa: E402
import server  # noqa: E402
import storage  # noqa: E402
import traffic_analytics  # noqa: E402

# External files the page would load by itself. Plain <a> links are fine: they load only when clicked.
# Quotes are optional in HTML, and "//host" also points to another site.
_EXTERNAL_RESOURCE_RE = (
    r'''(?i)\bsrc\s*=\s*["']?\s*(?:https?:)?//|<(?!a\s)[a-z][^>]*\bhref\s*=\s*["']?\s*(?:https?:)?//'''
)

_GUARDED_OPTIONAL_AI_IMPORTS: dict[str, frozenset[str]] = {
    "traffic_analytics.py": frozenset({"onnxruntime", "numpy", "PIL", "ultralytics"}),
}


def _assert_stdlib_or_guarded_optional_imports(
    test_case: unittest.TestCase,
    py_path: Path,
    local_mods: set[str],
) -> None:
    """Assert core modules use pure Python 3 stdlib and optional AI imports are guarded."""
    import ast

    stdlib = sys.stdlib_module_names
    allowed_optional = _GUARDED_OPTIONAL_AI_IMPORTS.get(py_path.name, frozenset())
    tree = ast.parse(py_path.read_text(encoding="utf-8"), filename=str(py_path))

    guarded_import_ids: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Try):
            catches_import_error = any(
                (isinstance(h.type, ast.Name) and h.type.id in ("ImportError", "ModuleNotFoundError"))
                or (
                    isinstance(h.type, ast.Tuple)
                    and any(
                        isinstance(elt, ast.Name) and elt.id in ("ImportError", "ModuleNotFoundError")
                        for elt in h.type.elts
                    )
                )
                for h in node.handlers
            )
            if catches_import_error:
                for stmt in node.body:
                    for sub in ast.walk(stmt):
                        guarded_import_ids.add(id(sub))

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                top = alias.name.split(".")[0]
                if top in stdlib or top in local_mods:
                    continue
                test_case.assertIn(
                    top,
                    allowed_optional,
                    f"Non-stdlib import {top} in {py_path}",
                )
                test_case.assertIn(
                    id(node),
                    guarded_import_ids,
                    f"Optional import {top} in {py_path} must be guarded by try/except ImportError",
                )
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            top = node.module.split(".")[0]
            if top in stdlib or top in local_mods:
                continue
            test_case.assertIn(
                top,
                allowed_optional,
                f"Non-stdlib import {top} in {py_path}",
            )
            test_case.assertIn(
                id(node),
                guarded_import_ids,
                f"Optional import {top} in {py_path} must be guarded by try/except ImportError",
            )


EXPECTED_SCANNER_KEYS = {
    "id",
    "ip",
    "mac",
    "vendor",
    "model",
    "name",
    "open_ports",
    "protocols",
    "rtsp_urls",
    "snapshot_urls",
    "requires_auth",
    "requires_permission",
    "discovery_sources",
    "confidence",
    "last_seen",
}

EXPECTED_API_CAMERA_KEYS = EXPECTED_SCANNER_KEYS | {
    "location",
    "latitude",
    "longitude",
    "permission_granted",
    "is_public",
    "enabled",
    "state",
    "has_credentials",
    "username",
    "stream_url",
    "snapshot_url",
    "stream_type",
    "feed_category",
    "transmitting",
    "disabled_reason",
    "consecutive_failures",
    "error",
}


def _http_request(
    port: int,
    method: str,
    path: str,
    body: dict | None = None,
    timeout: float = 8.0,
) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=timeout)
    try:
        headers = {"Accept": "application/json"}
        payload = None
        if body is not None:
            payload = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
            headers["Content-Length"] = str(len(payload))
        conn.request(method, path, body=payload, headers=headers)
        resp = conn.getresponse()
        data = resp.read()
        resp_headers = {k.lower(): v for k, v in resp.getheaders()}
        return resp.status, resp_headers, data
    finally:
        conn.close()


class TestOUIAndScanner(unittest.TestCase):
    """Tests for oui_vendors.py and scanner.py schema, OUI lookup, probes, and filtering."""

    def test_mac_normalization_and_vendor_lookup(self) -> None:
        # macOS arp omits leading zeros on single-digit hex octets
        self.assertEqual(oui_vendors.normalize_mac("4:cf:8c:1:2:3"), "04:CF:8C:01:02:03")
        self.assertEqual(oui_vendors.normalize_mac("a4-14-37-aa-bb-cc"), "A4:14:37:AA:BB:CC")
        self.assertEqual(oui_vendors.normalize_mac("ec71db112233"), "EC:71:DB:11:22:33")
        self.assertEqual(oui_vendors.normalize_mac("(incomplete)"), "")
        self.assertEqual(oui_vendors.normalize_mac("ff:ff:ff:ff:ff:ff"), "")
        self.assertEqual(oui_vendors.normalize_mac("00:00:00:00:00:00"), "")
        self.assertEqual(oui_vendors.normalize_mac("not-a-mac"), "")

        self.assertEqual(oui_vendors.lookup_vendor("A4:14:37:11:22:33"), "Hikvision")
        self.assertEqual(oui_vendors.lookup_vendor("3c:ef:8c:00:11:22"), "Dahua")
        self.assertEqual(oui_vendors.lookup_vendor("ec:71:db:01:02:03"), "Reolink")
        self.assertEqual(oui_vendors.lookup_vendor("00:40:8c:12:34:56"), "Axis")
        self.assertEqual(oui_vendors.lookup_vendor("4:cf:8c:aa:bb:cc"), "Xiaomi")
        self.assertEqual(oui_vendors.lookup_vendor("50:c7:bf:10:20:30"), "TP-Link/Tapo")
        self.assertEqual(oui_vendors.lookup_vendor("02:11:22:33:44:55"), "Unknown")

        self.assertTrue(oui_vendors.is_dedicated_camera_vendor("Hikvision"))
        self.assertTrue(oui_vendors.is_dedicated_camera_vendor("Reolink"))
        self.assertFalse(oui_vendors.is_dedicated_camera_vendor("TP-Link/Tapo"))
        self.assertTrue(oui_vendors.is_camera_capable_vendor("TP-Link/Tapo"))
        self.assertFalse(oui_vendors.is_camera_capable_vendor("Unknown"))

    def test_candidate_urls_generation(self) -> None:
        rtsp_urls, snap_urls = oui_vendors.get_candidate_urls(
            "192.168.1.78", vendor="Hikvision", open_ports=[80, 554]
        )
        self.assertTrue(any("rtsp://192.168.1.78:554/Streaming/Channels/101" == u for u in rtsp_urls))
        self.assertTrue(any("http://192.168.1.78/ISAPI/Streaming/channels/101/picture" == u for u in snap_urls))

        rtsp_alt, snap_alt = oui_vendors.get_candidate_urls(
            "192.168.1.79", vendor="Dahua", open_ports=[8080, 8554]
        )
        self.assertTrue(all(u.startswith("rtsp://192.168.1.79:8554/") for u in rtsp_alt))
        self.assertTrue(all(u.startswith("http://192.168.1.79:8080/") for u in snap_alt))

    def test_classify_host_schema_and_filtering(self) -> None:
        # 1. Valid Hikvision camera with RTSP 401 -> high confidence, exact 14-key schema
        cam_host = scanner.HostRecord(
            ip="192.168.1.78",
            mac="A4:14:37:11:22:33",
            vendor="Hikvision",
            model="DS-2CD2143G2-I",
            open_ports={80, 554, 8000},
            protocols={"rtsp", "http"},
            discovery_sources={"arp", "port_scan", "onvif"},
            rtsp_confirmed=True,
            rtsp_requires_auth=True,
        )
        record = scanner.classify_host(cam_host, gateway_ip="192.168.1.1")
        self.assertIsNotNone(record)
        assert record is not None
        self.assertEqual(set(record.keys()), EXPECTED_SCANNER_KEYS)
        self.assertEqual(record["id"], "cam-192-168-1-78")
        self.assertEqual(record["vendor"], "Hikvision")
        self.assertTrue(record["requires_auth"])
        self.assertEqual(record["confidence"], "high")
        self.assertIsInstance(record["open_ports"], list)
        self.assertIsInstance(record["protocols"], list)
        self.assertIsInstance(record["rtsp_urls"], list)
        self.assertIsInstance(record["snapshot_urls"], list)
        self.assertIsInstance(record["discovery_sources"], list)
        self.assertTrue(record["last_seen"].endswith("Z"))

        # 2. Router / gateway should be filtered out
        router = scanner.HostRecord(
            ip="192.168.1.1",
            vendor="Unknown",
            open_ports={80, 443},
            non_camera_hints=["http:80:ASUSWRT"],
        )
        self.assertIsNone(scanner.classify_host(router, gateway_ip="192.168.1.1"))

        # 3. Printer / NAS / Smart speaker should be filtered out
        nas = scanner.HostRecord(
            ip="192.168.1.180",
            vendor="Unknown",
            open_ports={80, 443, 8080},
            non_camera_hints=["http:80:TrueNAS"],
        )
        self.assertIsNone(scanner.classify_host(nas, gateway_ip="192.168.1.1"))

        # 4. Mixed vendor (TP-Link AP/switch) with only port 80 -> filtered out
        tplink_switch = scanner.HostRecord(
            ip="192.168.1.44",
            mac="50:C7:BF:11:22:33",
            vendor="TP-Link/Tapo",
            open_ports={80},
            discovery_sources={"arp", "port_scan"},
        )
        self.assertIsNone(scanner.classify_host(tplink_switch, gateway_ip="192.168.1.1"))

        # 5. TP-Link Tapo camera with Tapo ONVIF port 2020 -> detected
        tapo_cam = scanner.HostRecord(
            ip="192.168.1.90",
            mac="50:C7:BF:44:55:66",
            vendor="TP-Link/Tapo",
            open_ports={443, 554, 2020},
            discovery_sources={"arp", "port_scan"},
        )
        tapo_rec = scanner.classify_host(tapo_cam, gateway_ip="192.168.1.1")
        self.assertIsNotNone(tapo_rec)
        assert tapo_rec is not None
        self.assertIn("onvif", tapo_rec["protocols"])
        self.assertIn("rtsp", tapo_rec["protocols"])

    def test_onvif_xml_and_arp_parsing(self) -> None:
        soap_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
        <s:Envelope xmlns:s="http://www.w3.org/2003/05/soap-envelope"
                    xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery">
          <s:Body>
            <d:ProbeMatches>
              <d:ProbeMatch>
                <d:Types>dn:NetworkVideoTransmitter</d:Types>
                <d:Scopes>onvif://www.onvif.org/name/Front%20Door onvif://www.onvif.org/hardware/IPC-HDW5442T onvif://www.onvif.org/manufacturer/Dahua onvif://www.onvif.org/MAC/3c:ef:8c:11:22:33</d:Scopes>
                <d:XAddrs>http://192.168.1.60:80/onvif/device_service</d:XAddrs>
              </d:ProbeMatch>
            </d:ProbeMatches>
          </s:Body>
        </s:Envelope>"""
        parsed = scanner._parse_onvif_probe_match(soap_xml, "192.168.1.60")
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed["ip"], "192.168.1.60")
        self.assertEqual(parsed["name"], "Front Door")
        self.assertEqual(parsed["model"], "IPC-HDW5442T")
        self.assertEqual(parsed["vendor"], "Dahua")
        self.assertEqual(parsed["mac"], "3C:EF:8C:11:22:33")
        self.assertIn(80, parsed["ports"])

        arp_sample = (
            "? (192.168.1.1) at aa:bb:cc:1:2:3 on en0 ifscope [ethernet]\n"
            "? (192.168.1.2) at (incomplete) on en0 ifscope [ethernet]\n"
            "192.168.1.50 0x1 0x2 ec:71:db:0a:0b:0c * eth0\n"
        )
        arp_map = scanner.parse_arp_table(arp_sample)
        self.assertEqual(arp_map["192.168.1.1"], "AA:BB:CC:01:02:03")
        self.assertNotIn("192.168.1.2", arp_map)
        self.assertEqual(arp_map["192.168.1.50"], "EC:71:DB:0A:0B:0C")

    def test_windows_arp_table_parsing(self) -> None:
        arp_map = scanner.parse_arp_table(
            "Interface: 192.168.1.10 --- 0x11\n"
            "  Internet Address      Physical Address      Type\n"
            "  192.168.1.50          ec-71-db-0a-0b-0c     dynamic\n"
            "  192.168.1.255         ff-ff-ff-ff-ff-ff     static\n"
        )
        self.assertEqual(arp_map, {"192.168.1.50": "EC:71:DB:0A:0B:0C"})

    def test_windows_ping_requires_a_real_reply(self) -> None:
        replies = {
            b"Reply from 192.168.1.50: bytes=32 time<1ms TTL=64": True,
            b"Reply from 192.168.1.10: Destination host unreachable.": False,
        }
        for output, expected in replies.items():
            done = subprocess.CompletedProcess([], 0, stdout=output)
            with (
                mock.patch.object(scanner.sys, "platform", "win32"),
                mock.patch.object(scanner.subprocess, "run", return_value=done) as run,
            ):
                self.assertIs(scanner._ping_host("192.168.1.50"), expected)
            self.assertEqual(run.call_args.args[0][:3], ["ping", "-n", "1"])

    def test_socket_budget_without_resource_module(self) -> None:
        with mock.patch.object(scanner, "resource", None):
            self.assertEqual(scanner._safe_socket_budget(), 64)

    def test_rtsp_and_http_probes_are_non_intrusive(self) -> None:
        received_rtsp: list[str] = []

        srv_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        srv_sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        srv_sock.bind(("127.0.0.1", 0))
        rtsp_port = srv_sock.getsockname()[1]
        srv_sock.listen(2)

        def _rtsp_mock() -> None:
            try:
                conn, _ = srv_sock.accept()
                with conn:
                    req1 = conn.recv(2048).decode("utf-8", errors="replace")
                    received_rtsp.append(req1)
                    conn.sendall(
                        b"RTSP/1.0 200 OK\r\n"
                        b"CSeq: 1\r\n"
                        b"Server: Hikvision-RTSP\r\n"
                        b"Public: OPTIONS, DESCRIBE, SETUP, PLAY\r\n\r\n"
                    )
                    req2 = conn.recv(2048).decode("utf-8", errors="replace")
                    received_rtsp.append(req2)
                    conn.sendall(
                        b"RTSP/1.0 401 Unauthorized\r\n"
                        b"CSeq: 2\r\n"
                        b'WWW-Authenticate: Digest realm="IP Camera"\r\n\r\n'
                    )
            finally:
                srv_sock.close()

        t = threading.Thread(target=_rtsp_mock, daemon=True)
        t.start()

        info = scanner.probe_rtsp("127.0.0.1", rtsp_port, timeout=2.0)
        t.join(timeout=2.0)

        self.assertTrue(info["is_rtsp"])
        self.assertTrue(info["requires_auth"])
        self.assertEqual(info["server"], "Hikvision-RTSP")
        # Strictly verify ZERO Authorization headers were sent (no credential spraying)
        for req in received_rtsp:
            self.assertNotIn("authorization:", req.lower())

        # Mock HTTP server
        http_auth_headers: list[str | None] = []

        class _MockCamHTTP(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                http_auth_headers.append(self.headers.get("Authorization"))
                body = b"<html><head><title>Reolink IP Camera</title></head><body>Login</body></html>"
                self.send_response(401)
                self.send_header("Server", "Reolink-Web")
                self.send_header("WWW-Authenticate", 'Basic realm="Reolink Admin"')
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockCamHTTP)
        http_port = httpd.server_address[1]
        ht = threading.Thread(target=httpd.serve_forever, daemon=True)
        ht.start()
        try:
            hinfo = scanner.probe_http("127.0.0.1", http_port, use_tls=False, timeout=2.0)
        finally:
            httpd.shutdown()
            httpd.server_close()

        self.assertTrue(hinfo["responded"])
        self.assertTrue(hinfo["requires_auth"])
        self.assertEqual(hinfo["realm"], "Reolink Admin")
        self.assertEqual(hinfo["title"], "Reolink IP Camera")
        self.assertEqual(http_auth_headers, [None])


class TestStorageAndSecurity(unittest.TestCase):
    """Tests for storage.py persistence, 0700/0600 permissions, redaction, and security rules."""

    def _run_replace(self, os_name: str, failures: int) -> tuple[int, Exception | None]:
        """Run `replace_with_retry` with `failures` simulated locks; return (attempts, error)."""
        effects = [PermissionError("locked")] * failures + [None]
        error: Exception | None = None
        with (
            mock.patch.object(file_utils.os, "name", os_name),
            mock.patch.object(file_utils.os, "replace", side_effect=effects) as replace,
            mock.patch.object(file_utils.time, "sleep"),
        ):
            try:
                file_utils.replace_with_retry("src", "dst")
            except PermissionError as exc:
                error = exc
        return replace.call_count, error

    def test_replace_retries_brief_windows_locks(self) -> None:
        self.assertEqual(self._run_replace("nt", 2), (3, None))

    def test_replace_gives_up_on_permanent_windows_lock(self) -> None:
        attempts, error = self._run_replace("nt", 50)
        self.assertEqual(attempts, len(file_utils.WINDOWS_REPLACE_RETRY_DELAYS) + 1)
        self.assertIsInstance(error, PermissionError)

    def test_replace_does_not_retry_on_posix(self) -> None:
        attempts, error = self._run_replace("posix", 1)
        self.assertEqual(attempts, 1)
        self.assertIsInstance(error, PermissionError)

    def test_permissions_persistence_and_redaction(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir) / "data"
            data_file = data_dir / "cameras.json"
            store = storage.CameraStorage(data_file=data_file)

            secret_pw = "UltraSecretAdmin#2026!"
            rec = store.add_camera(
                {
                    "name": "Driveway Cam",
                    "ip": "192.168.1.55",
                    "stream_url": f"rtsp://camadmin:{secret_pw}@192.168.1.55:554/stream1",
                    "snapshot_url": f"http://camadmin:{secret_pw}@192.168.1.55/snap.jpg",
                    "enabled": False,
                }
            )

            # Check directory (0700) and file (0600) permissions
            dir_mode = stat.S_IMODE(os.stat(data_dir).st_mode)
            file_mode = stat.S_IMODE(os.stat(data_file).st_mode)
            self.assertEqual(dir_mode, 0o700, f"Expected data/ mode 0700, got {oct(dir_mode)}")
            self.assertEqual(file_mode, 0o600, f"Expected cameras.json mode 0600, got {oct(file_mode)}")

            # Stored URLs must have credentials stripped
            self.assertEqual(rec["stream_url"], "rtsp://192.168.1.55:554/stream1")
            self.assertEqual(rec["snapshot_url"], "http://192.168.1.55/snap.jpg")
            self.assertEqual(rec["username"], "camadmin")
            self.assertEqual(rec["password"], secret_pw)

            # Sanitized API output must NEVER contain password or secret text
            sanitized = storage.sanitize_camera(
                rec,
                runtime={"state": "error", "error": f"Failed connecting to rtsp://camadmin:{secret_pw}@192.168.1.55:554/stream1"},
            )
            self.assertEqual(set(sanitized.keys()), EXPECTED_API_CAMERA_KEYS)
            self.assertNotIn("password", sanitized)
            self.assertTrue(sanitized["has_credentials"])
            self.assertEqual(sanitized["username"], "camadmin")
            serialized = json.dumps(sanitized)
            self.assertNotIn(secret_pw, serialized)
            self.assertNotIn("camadmin:", serialized)

            # Reload from disk and verify persistence
            reloaded = storage.CameraStorage(data_file=data_file)
            loaded = reloaded.get_camera(rec["id"])
            self.assertIsNotNone(loaded)
            assert loaded is not None
            self.assertEqual(loaded["username"], "camadmin")
            self.assertEqual(loaded["password"], secret_pw)
            self.assertEqual(loaded["stream_url"], "rtsp://192.168.1.55:554/stream1")

    def test_merge_discovered_preserves_credentials_and_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            store = storage.CameraStorage(data_file=Path(tmpdir) / "data" / "cameras.json")
            discovered = [
                {
                    "id": "cam-192-168-1-78",
                    "ip": "192.168.1.78",
                    "mac": "A4:14:37:AA:BB:CC",
                    "vendor": "Hikvision",
                    "model": "DS-2CD2143",
                    "name": "Hikvision DS-2CD2143",
                    "open_ports": [80, 554],
                    "protocols": ["http", "rtsp"],
                    "rtsp_urls": ["rtsp://192.168.1.78:554/Streaming/Channels/101"],
                    "snapshot_urls": ["http://192.168.1.78/ISAPI/Streaming/channels/101/picture"],
                    "requires_auth": True,
                    "discovery_sources": ["onvif", "port_scan"],
                    "confidence": "high",
                    "last_seen": "2026-12-14T00:00:00Z",
                }
            ]
            store.merge_discovered(discovered)
            store.update_credentials(
                "cam-192-168-1-78",
                username="admin",
                password="CustomOwnerPassword!",
                stream_url="rtsp://192.168.1.78:554/Streaming/Channels/102",
            )
            store.set_enabled("cam-192-168-1-78", True)

            # Second scan updates last_seen and ports; must NOT wipe credentials, enabled, or chosen stream_url
            discovered[0]["open_ports"] = [80, 443, 554]
            discovered[0]["last_seen"] = "2026-12-14T01:00:00Z"
            store.merge_discovered(discovered)

            cam = store.get_camera("cam-192-168-1-78")
            self.assertIsNotNone(cam)
            assert cam is not None
            self.assertEqual(cam["username"], "admin")
            self.assertEqual(cam["password"], "CustomOwnerPassword!")
            self.assertTrue(cam["enabled"])
            self.assertEqual(cam["stream_url"], "rtsp://192.168.1.78:554/Streaming/Channels/102")
            self.assertEqual(cam["open_ports"], [80, 443, 554])

    def test_gitignore_covers_data_and_secrets(self) -> None:
        gitignore_path = CAM_DASHBOARD_DIR / ".gitignore"
        self.assertTrue(gitignore_path.is_file())
        content = gitignore_path.read_text(encoding="utf-8")
        self.assertIn("data/", content)
        self.assertIn("__pycache__/", content)
        self.assertIn(".venv/", content)


class TestRestApiLifecycle(unittest.TestCase):
    """End-to-end integration tests for server.py, camera_manager.py, streaming, and static UI."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_file = Path(self._tmpdir.name) / "data" / "cameras.json"

        self.mock_discovered = [
            {
                "id": "cam-192-168-1-78",
                "ip": "192.168.1.78",
                "mac": "A4:14:37:11:22:33",
                "vendor": "Hikvision",
                "model": "DS-2CD2143G2-I",
                "name": "Front Gate Cam",
                "open_ports": [80, 554, 8000],
                "protocols": ["http", "onvif", "rtsp"],
                "rtsp_urls": [
                    "rtsp://192.168.1.78:554/Streaming/Channels/101",
                    "rtsp://192.168.1.78:554/Streaming/Channels/102",
                ],
                "snapshot_urls": [
                    "http://192.168.1.78/ISAPI/Streaming/channels/101/picture",
                ],
                "requires_auth": True,
                "discovery_sources": ["arp", "onvif", "port_scan"],
                "confidence": "high",
                "last_seen": "2026-12-14T00:10:00Z",
            }
        ]

        def _fake_discover(subnet: str | None = None, timeout: float = 4.0) -> list[dict]:
            return list(self.mock_discovered)

        self.srv = server.create_server(
            host="127.0.0.1",
            port=0,
            data_file=self.data_file,
            discover_fn=_fake_discover,
            quiet=True,
            start_enabled=False,
        )
        self.port = self.srv.server_address[1]
        self._srv_thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.close_all()
        self._srv_thread.join(timeout=3.0)
        self._tmpdir.cleanup()

    def test_full_rest_lifecycle_with_auth_and_demo_stream(self) -> None:
        # 1. GET /api/health
        status, _, raw = _http_request(self.port, "GET", "/api/health")
        self.assertEqual(status, 200)
        health = json.loads(raw)
        self.assertEqual(health["status"], "ok")
        self.assertIsInstance(health["ffmpeg"], bool)
        self.assertEqual(health["camera_count"], 0)

        # 2. GET /api/cameras (empty initially)
        status, _, raw = _http_request(self.port, "GET", "/api/cameras")
        self.assertEqual(status, 200)
        cams_payload = json.loads(raw)
        self.assertEqual(cams_payload["cameras"], [])
        self.assertFalse(cams_payload["scanning"])
        self.assertIsNone(cams_payload["last_scan"])

        # 3. POST /api/scan discovers auth-required camera
        status, _, raw = _http_request(self.port, "POST", "/api/scan", {})
        self.assertEqual(status, 200)
        scan_res = json.loads(raw)
        self.assertFalse(scan_res["scanning"])
        self.assertIsNotNone(scan_res["last_scan"])
        self.assertEqual(len(scan_res["cameras"]), 1)
        cam = scan_res["cameras"][0]
        self.assertEqual(cam["id"], "cam-192-168-1-78")
        self.assertTrue(cam["requires_auth"])
        self.assertFalse(cam["enabled"])
        self.assertFalse(cam["has_credentials"])
        self.assertEqual(cam["state"], "auth_required")
        self.assertNotIn("password", cam)

        # 4. Toggle ON without creds -> 401 auth_required
        status, _, raw = _http_request(
            self.port, "POST", "/api/cameras/cam-192-168-1-78/toggle", {"enabled": True}
        )
        self.assertEqual(status, 401)
        err = json.loads(raw)
        self.assertEqual(err["error"], "auth_required")

        # Stream & snapshot also enforce 401 when locked
        status, _, raw = _http_request(self.port, "GET", "/api/cameras/cam-192-168-1-78/stream")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw)["error"], "auth_required")

        status, _, raw = _http_request(self.port, "GET", "/api/cameras/cam-192-168-1-78/snapshot")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(raw)["error"], "auth_required")

        # 5. Save per-camera admin creds + demo stream URL -> turn ON
        secret_pass = "PerCameraAdminPass!8842"
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/cameras/cam-192-168-1-78/credentials",
            {
                "username": "camadmin",
                "password": secret_pass,
                "stream_url": "test://demo",
                "turn_on": True,
            },
        )
        self.assertEqual(status, 200)
        self.assertNotIn(secret_pass, raw.decode("utf-8"))
        cred_res = json.loads(raw)
        self.assertTrue(cred_res["enabled"])
        self.assertTrue(cred_res["has_credentials"])
        self.assertEqual(cred_res["username"], "camadmin")
        self.assertIn(cred_res["state"], ("live", "connecting"))
        self.assertNotIn("password", cred_res)

        # Verify file permissions on persisted data/cameras.json
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file.parent).st_mode), 0o700)

        # 6. Verify /snapshot returns valid JPEG
        status, hdrs, snap_bytes = _http_request(
            self.port, "GET", "/api/cameras/cam-192-168-1-78/snapshot"
        )
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("content-type"), "image/jpeg")
        self.assertTrue(snap_bytes.startswith(b"\xff\xd8"), "Snapshot must start with JPEG SOI")
        self.assertTrue(snap_bytes.endswith(b"\xff\xd9"), "Snapshot must end with JPEG EOI")

        # 7. Verify /stream returns multipart/x-mixed-replace MJPEG with valid JPEG frames
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=6.0)
        try:
            conn.request("GET", "/api/cameras/cam-192-168-1-78/stream")
            resp = conn.getresponse()
            self.assertEqual(resp.status, 200)
            ct = resp.getheader("Content-Type", "")
            self.assertIn("multipart/x-mixed-replace", ct)
            self.assertIn("boundary=frame", ct)

            stream_buf = bytearray()
            frames: list[bytes] = []
            deadline = time.monotonic() + 5.0
            while len(frames) < 2 and time.monotonic() < deadline:
                chunk = resp.read(4096)
                if not chunk:
                    break
                stream_buf.extend(chunk)
                frames.extend(camera_manager.extract_jpeg_frames(bytearray(stream_buf)))
                if len(frames) >= 2:
                    break
            self.assertGreaterEqual(len(frames), 1, "Expected at least 1 valid JPEG frame from MJPEG stream")
            self.assertTrue(frames[0].startswith(b"\xff\xd8"))
            self.assertTrue(frames[0].endswith(b"\xff\xd9"))
        finally:
            conn.close()

        # 8. Verify GET /api/cameras never exposes password
        status, _, raw = _http_request(self.port, "GET", "/api/cameras")
        self.assertEqual(status, 200)
        self.assertNotIn(secret_pass, raw.decode("utf-8"))

        # 9. Toggle OFF
        status, _, raw = _http_request(
            self.port, "POST", "/api/cameras/cam-192-168-1-78/toggle", {"enabled": False}
        )
        self.assertEqual(status, 200)
        off_res = json.loads(raw)
        self.assertFalse(off_res["enabled"])
        self.assertEqual(off_res["state"], "off")

        # 10. Delete camera
        status, _, raw = _http_request(self.port, "DELETE", "/api/cameras/cam-192-168-1-78")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(raw)["deleted"])

        status, _, _ = _http_request(self.port, "GET", "/api/cameras/cam-192-168-1-78")
        self.assertEqual(status, 404)

    def test_manual_add_and_http_basic_auth_camera_flow(self) -> None:
        valid_jpeg = camera_manager.generate_synthetic_jpeg(0)
        expected_auth = "Basic " + base64.b64encode(b"owner:CorrectPass#77").decode("ascii")

        class _AuthCameraHandler(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                if self.headers.get("Authorization") != expected_auth:
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="Test Camera"')
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(valid_jpeg)))
                self.end_headers()
                self.wfile.write(valid_jpeg)

        cam_srv = ThreadingHTTPServer(("127.0.0.1", 0), _AuthCameraHandler)
        cam_port = cam_srv.server_address[1]
        cam_thread = threading.Thread(target=cam_srv.serve_forever, daemon=True)
        cam_thread.start()
        try:
            snap_url = f"http://127.0.0.1:{cam_port}/snap.jpg"
            # Add camera with WRONG password -> worker should stop on 401 and enter auth_required
            status, _, raw = _http_request(
                self.port,
                "POST",
                "/api/cameras",
                {
                    "name": "Garage HTTP Cam",
                    "ip": "127.0.0.1",
                    "stream_url": snap_url,
                    "snapshot_url": snap_url,
                    "username": "owner",
                    "password": "WrongPassword99",
                    "enabled": True,
                },
            )
            self.assertEqual(status, 201)
            self.assertNotIn("WrongPassword99", raw.decode("utf-8"))
            cam_id = json.loads(raw)["id"]

            # Wait briefly for worker to receive HTTP 401 and transition to auth_required
            deadline = time.monotonic() + 4.0
            final_state = ""
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", f"/api/cameras/{cam_id}")
                cam_data = json.loads(r)
                final_state = cam_data["state"]
                if final_state == "auth_required":
                    break
                time.sleep(0.1)
            self.assertEqual(final_state, "auth_required")

            # Supply correct password -> transitions to live and serves JPEG snapshot
            status, _, raw = _http_request(
                self.port,
                "POST",
                f"/api/cameras/{cam_id}/credentials",
                {"username": "owner", "password": "CorrectPass#77", "turn_on": True},
            )
            self.assertEqual(status, 200)
            self.assertNotIn("CorrectPass#77", raw.decode("utf-8"))

            deadline = time.monotonic() + 4.0
            live_state = ""
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", f"/api/cameras/{cam_id}")
                live_state = json.loads(r)["state"]
                if live_state == "live":
                    break
                time.sleep(0.1)
            self.assertEqual(live_state, "live")

            status, hdrs, body = _http_request(self.port, "GET", f"/api/cameras/{cam_id}/snapshot")
            self.assertEqual(status, 200)
            self.assertEqual(hdrs.get("content-type"), "image/jpeg")
            self.assertEqual(body, valid_jpeg)
        finally:
            cam_srv.shutdown()
            cam_srv.server_close()

    def test_static_assets_and_path_traversal_protection(self) -> None:
        status, hdrs, html_bytes = _http_request(self.port, "GET", "/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", hdrs.get("content-type", ""))
        html = html_bytes.decode("utf-8")
        self.assertIn("CamGuard NVR", html)
        self.assertIn("/static/styles.css", html)
        self.assertIn("/static/app.js", html)

        status, hdrs, css_bytes = _http_request(self.port, "GET", "/static/styles.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", hdrs.get("content-type", ""))
        self.assertGreater(len(css_bytes), 500)

        status, hdrs, js_bytes = _http_request(self.port, "GET", "/static/app.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("content-type", ""))
        self.assertGreater(len(js_bytes), 500)

        # Path traversal attempt must NOT escape static/
        status, _, _ = _http_request(self.port, "GET", "/static/../server.py")
        self.assertEqual(status, 404)


class TestLocalWebcamAndPhoneApps(unittest.TestCase):
    """Tests for local AVFoundation/V4L2 webcam discovery and DroidCam / IP Webcam LAN fingerprinting."""

    SAMPLE_AVFOUNDATION_STDERR = """
[AVFoundation indev @ 0x7f8c1b404080] AVFoundation video devices:
[AVFoundation indev @ 0x7f8c1b404080] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f8c1b404080] [1] OBS Virtual Camera
[AVFoundation indev @ 0x7f8c1b404080] [2] Capture screen 0
[AVFoundation indev @ 0x7f8c1b404080] [3] Capture screen 1
[AVFoundation indev @ 0x7f8c1b404080] [4] Screen 0
[AVFoundation indev @ 0x7f8c1b404080] AVFoundation audio devices:
[AVFoundation indev @ 0x7f8c1b404080] [0] MacBook Pro Microphone
[AVFoundation indev @ 0x7f8c1b404080] [1] BlackHole 2ch
: Input/output error
"""

    def test_parse_avfoundation_video_devices_filters_audio_and_screens(self) -> None:
        parsed = scanner.parse_avfoundation_video_devices(self.SAMPLE_AVFOUNDATION_STDERR)
        self.assertEqual(
            parsed,
            [
                (0, "FaceTime HD Camera"),
                (1, "OBS Virtual Camera"),
            ],
        )

    def test_discover_local_webcams_macos_schema(self) -> None:
        fake_proc = subprocess.CompletedProcess(
            args=["ffmpeg"],
            returncode=1,
            stdout="",
            stderr=self.SAMPLE_AVFOUNDATION_STDERR,
        )
        with (
            mock.patch.object(scanner.sys, "platform", "darwin"),
            mock.patch.object(scanner.shutil, "which", return_value="/usr/local/bin/ffmpeg"),
            mock.patch.object(scanner.subprocess, "run", return_value=fake_proc) as run_mock,
        ):
            cams = scanner.discover_local_webcams(last_seen="2026-12-15T00:00:00Z")

        self.assertEqual(run_mock.call_count, 1)
        cmd = run_mock.call_args[0][0]
        self.assertIn("-list_devices", cmd)
        self.assertEqual(len(cams), 2)

        cam0 = cams[0]
        self.assertEqual(set(cam0.keys()), EXPECTED_SCANNER_KEYS)
        self.assertEqual(cam0["id"], "cam-local-0")
        self.assertEqual(cam0["ip"], "127.0.0.1")
        self.assertEqual(cam0["mac"], "")
        self.assertEqual(cam0["vendor"], "Local Device")
        self.assertEqual(cam0["model"], "FaceTime HD Camera")
        self.assertEqual(cam0["name"], "FaceTime HD Camera (This Mac)")
        self.assertEqual(cam0["open_ports"], [])
        self.assertEqual(cam0["protocols"], ["local", "avfoundation"])
        self.assertEqual(cam0["rtsp_urls"], ["avfoundation://0"])
        self.assertEqual(cam0["snapshot_urls"], [])
        self.assertFalse(cam0["requires_auth"])
        self.assertTrue(cam0["requires_permission"])
        self.assertEqual(cam0["discovery_sources"], ["local_avfoundation"])
        self.assertEqual(cam0["confidence"], "high")
        self.assertEqual(cam0["last_seen"], "2026-12-15T00:00:00Z")

        cam1 = cams[1]
        self.assertEqual(cam1["id"], "cam-local-1")
        self.assertEqual(cam1["rtsp_urls"], ["avfoundation://1"])
        self.assertTrue(cam1["requires_permission"])

    def test_droidcam_and_ip_webcam_lan_fingerprinting(self) -> None:
        # 1. DroidCam on port 4747 (mocked non-intrusive HTTP GET /)
        droid_host = scanner.HostRecord(
            ip="192.168.1.120",
            open_ports={4747},
            discovery_sources={"arp", "port_scan"},
        )
        droid_http = {
            "responded": True,
            "status_code": 200,
            "server": "DroidCam",
            "www_authenticate": "",
            "realm": "",
            "title": "DroidCam Video Feed",
            "location": "",
            "body_snippet": '<html><body><img src="/video"><a href="/mjpegfeed">MJPEG</a></body></html>',
            "requires_auth": False,
        }
        with mock.patch.object(scanner, "probe_http", return_value=droid_http):
            scanner._fingerprint_host(droid_host, probe_timeout=1.0)
        droid_rec = scanner.classify_host(droid_host, gateway_ip="192.168.1.1")
        self.assertIsNotNone(droid_rec)
        assert droid_rec is not None
        self.assertEqual(set(droid_rec.keys()), EXPECTED_SCANNER_KEYS)
        self.assertEqual(droid_rec["vendor"], "DroidCam")
        self.assertEqual(droid_rec["model"], "DroidCam")
        self.assertEqual(droid_rec["confidence"], "high")
        self.assertFalse(droid_rec["requires_auth"])
        self.assertFalse(droid_rec["requires_permission"])
        self.assertIn("mjpeg", droid_rec["protocols"])
        self.assertIn("http://192.168.1.120:4747/video", droid_rec["rtsp_urls"])
        self.assertIn("http://192.168.1.120:4747/mjpegfeed", droid_rec["rtsp_urls"])

        # 2. Android IP Webcam on port 8080 (mocked non-intrusive HTTP GET /)
        ipw_host = scanner.HostRecord(
            ip="192.168.1.121",
            open_ports={8080},
            discovery_sources={"arp", "port_scan"},
        )
        ipw_http = {
            "responded": True,
            "status_code": 200,
            "server": "IP Webcam Server",
            "www_authenticate": "",
            "realm": "",
            "title": "Android Webcam Server",
            "location": "",
            "body_snippet": '<html><body><a href="/video">Browser</a><a href="/shot.jpg">Photo</a></body></html>',
            "requires_auth": False,
        }
        with mock.patch.object(scanner, "probe_http", return_value=ipw_http):
            scanner._fingerprint_host(ipw_host, probe_timeout=1.0)
        ipw_rec = scanner.classify_host(ipw_host, gateway_ip="192.168.1.1")
        self.assertIsNotNone(ipw_rec)
        assert ipw_rec is not None
        self.assertEqual(set(ipw_rec.keys()), EXPECTED_SCANNER_KEYS)
        self.assertEqual(ipw_rec["vendor"], "IP Webcam")
        self.assertEqual(ipw_rec["model"], "Android IP Webcam")
        self.assertEqual(ipw_rec["confidence"], "high")
        self.assertFalse(ipw_rec["requires_auth"])
        self.assertFalse(ipw_rec["requires_permission"])
        self.assertIn("mjpeg", ipw_rec["protocols"])
        self.assertIn("http://192.168.1.121:8080/video", ipw_rec["rtsp_urls"])
        self.assertIn("http://192.168.1.121:8080/shot.jpg", ipw_rec["snapshot_urls"])

        # 3. Live local HTTP GET / check confirming zero Authorization headers sent for DroidCam
        seen_auth: list[str | None] = []

        class _MockDroidCam(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                seen_auth.append(self.headers.get("Authorization"))
                body = b"<html><head><title>DroidCam Video Feed</title></head><body>/video /mjpegfeed</body></html>"
                self.send_response(200)
                self.send_header("Content-Type", "text/html")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        httpd = ThreadingHTTPServer(("127.0.0.1", 0), _MockDroidCam)
        port = httpd.server_address[1]
        t = threading.Thread(target=httpd.serve_forever, daemon=True)
        t.start()
        try:
            res = scanner.probe_http("127.0.0.1", port, use_tls=False, timeout=2.0)
        finally:
            httpd.shutdown()
            httpd.server_close()

        self.assertTrue(res["responded"])
        self.assertEqual(res["title"], "DroidCam Video Feed")
        self.assertEqual(seen_auth, [None])


class TestPermissionLifecycleAndPublicCams(unittest.TestCase):
    """Integration tests for local webcam opt-in permission lifecycle, ffmpeg termination, and public cameras."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_file = Path(self._tmpdir.name) / "data" / "cameras.json"

        self.mock_discovered = [
            {
                "id": "cam-local-0",
                "ip": "127.0.0.1",
                "mac": "",
                "vendor": "Local Device",
                "model": "FaceTime HD Camera",
                "name": "FaceTime HD Camera (This Mac)",
                "open_ports": [],
                "protocols": ["local", "avfoundation"],
                "rtsp_urls": ["avfoundation://0"],
                "snapshot_urls": [],
                "requires_auth": False,
                "requires_permission": True,
                "discovery_sources": ["local_avfoundation"],
                "confidence": "high",
                "last_seen": "2026-12-15T00:00:00Z",
            }
        ]

        def _fake_discover(subnet: str | None = None, timeout: float = 4.0) -> list[dict]:
            return list(self.mock_discovered)

        def _offline_public_search(
            query: str = "", region: str = "", limit: int = 40, live_only: bool = False
        ) -> dict:
            return public_cameras.search_public_cameras(
                query=query, region=region, limit=limit, live_apis=False, live_only=live_only
            )

        self.srv = server.create_server(
            host="127.0.0.1",
            port=0,
            data_file=self.data_file,
            discover_fn=_fake_discover,
            public_search_fn=_offline_public_search,
            quiet=True,
            start_enabled=False,
        )
        self.port = self.srv.server_address[1]
        self._srv_thread = threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        self._srv_thread.start()

    def tearDown(self) -> None:
        self.srv.shutdown()
        self.srv.close_all()
        self._srv_thread.join(timeout=3.0)
        self._tmpdir.cleanup()

    def test_permission_required_403_grant_rescan_and_revoke(self) -> None:
        # 1. Scan discovers local webcam -> NEVER auto-starts, state=permission_required
        status, _, raw = _http_request(self.port, "POST", "/api/scan", {})
        self.assertEqual(status, 200)
        scan_data = json.loads(raw)
        self.assertEqual(len(scan_data["cameras"]), 1)
        cam = scan_data["cameras"][0]
        self.assertEqual(set(cam.keys()), EXPECTED_API_CAMERA_KEYS)
        self.assertEqual(cam["id"], "cam-local-0")
        self.assertTrue(cam["requires_permission"])
        self.assertFalse(cam["permission_granted"])
        self.assertFalse(cam["enabled"])
        self.assertEqual(cam["state"], "permission_required")

        # 2. Toggle ON without permission -> 403 permission_required
        status, _, raw = _http_request(
            self.port, "POST", "/api/cameras/cam-local-0/toggle", {"enabled": True}
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        # Stream, snapshot, and credentials(turn_on=True) also return 403
        status, _, raw = _http_request(self.port, "GET", "/api/cameras/cam-local-0/stream")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        status, _, raw = _http_request(self.port, "GET", "/api/cameras/cam-local-0/snapshot")
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        status, _, raw = _http_request(
            self.port, "POST", "/api/cameras/cam-local-0/credentials", {"turn_on": True}
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        # 3. Invalid permission payload -> 400
        status, _, _ = _http_request(
            self.port, "POST", "/api/cameras/cam-local-0/permission", {"granted": "yes"}
        )
        self.assertEqual(status, 400)

        # 4. Grant permission (without auto-starting) -> permission_granted=True, state=off
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/cameras/cam-local-0/permission",
            {"granted": True, "turn_on": False},
        )
        self.assertEqual(status, 200)
        granted = json.loads(raw)
        self.assertTrue(granted["permission_granted"])
        self.assertFalse(granted["enabled"])
        self.assertEqual(granted["state"], "off")

        # 5. Re-scan must PRESERVE permission_granted=True
        status, _, raw = _http_request(self.port, "POST", "/api/scan", {})
        self.assertEqual(status, 200)
        rescan_cam = json.loads(raw)["cameras"][0]
        self.assertTrue(rescan_cam["requires_permission"])
        self.assertTrue(rescan_cam["permission_granted"])
        self.assertEqual(rescan_cam["state"], "off")

        # 6. Revoke permission -> permission_granted=False, enabled=False, state=permission_required
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/cameras/cam-local-0/permission",
            {"granted": False, "turn_on": False},
        )
        self.assertEqual(status, 200)
        revoked = json.loads(raw)
        self.assertFalse(revoked["permission_granted"])
        self.assertFalse(revoked["enabled"])
        self.assertEqual(revoked["state"], "permission_required")

        # Toggle ON returns 403 again after revoke
        status, _, raw = _http_request(
            self.port, "POST", "/api/cameras/cam-local-0/toggle", {"enabled": True}
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        # Storage directory (0700) and file (0600) perms remain intact
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file).st_mode), 0o600)

    def test_local_camera_off_and_revoke_terminate_ffmpeg_and_handle_os_denial(self) -> None:
        # Discover local camera
        status, _, _ = _http_request(self.port, "POST", "/api/scan", {})
        self.assertEqual(status, 200)

        # Ensure CameraManager treats ffmpeg as installed even on hosts without ffmpeg
        self.srv.camera_manager.ffmpeg_path = "/usr/bin/fake-ffmpeg"
        self.srv.camera_manager.has_ffmpeg = True

        # Helper script that emits synthetic JPEG frames to stdout and sleeps until terminated
        fake_jpeg = camera_manager.generate_synthetic_jpeg(0)
        stream_script = (
            "import base64, sys, time; "
            f"frame = base64.b64decode({base64.b64encode(fake_jpeg)!r}); "
            "sys.stdout.buffer.write(frame); sys.stdout.buffer.flush(); "
            "time.sleep(30)"
        )
        real_popen = subprocess.Popen
        spawned: list[subprocess.Popen[bytes]] = []
        captured_cmds: list[list[str]] = []

        def _fake_stream_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[bytes]:
            captured_cmds.append(list(cmd))
            proc = real_popen([sys.executable, "-c", stream_script], *args, **kwargs)
            spawned.append(proc)
            return proc

        with mock.patch.object(camera_manager.subprocess, "Popen", side_effect=_fake_stream_popen):
            # Grant permission & turn ON -> spawns ffmpeg avfoundation stream
            status, _, raw = _http_request(
                self.port,
                "POST",
                "/api/cameras/cam-local-0/permission",
                {"granted": True, "turn_on": True},
            )
            self.assertEqual(status, 200)

            deadline = time.monotonic() + 4.0
            state_now = ""
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", "/api/cameras/cam-local-0")
                state_now = json.loads(r)["state"]
                if state_now == "live":
                    break
                time.sleep(0.05)
            self.assertEqual(state_now, "live")
            self.assertGreaterEqual(len(spawned), 1)
            self.assertIn("avfoundation", captured_cmds[0])
            self.assertIn("0:none", captured_cmds[0])
            first_proc = spawned[-1]
            self.assertIsNone(first_proc.poll(), "Expected fake ffmpeg process to be running while ON")

            # Turn OFF -> ffmpeg must be terminated immediately so camera LED turns off
            status, _, raw = _http_request(
                self.port, "POST", "/api/cameras/cam-local-0/toggle", {"enabled": False}
            )
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(raw)["state"], "off")
            self.assertIsNotNone(first_proc.poll(), "Expected ffmpeg process to terminate immediately on OFF")

            # Turn ON again, then revoke permission -> must also terminate immediately
            status, _, _ = _http_request(
                self.port, "POST", "/api/cameras/cam-local-0/toggle", {"enabled": True}
            )
            self.assertEqual(status, 200)
            deadline = time.monotonic() + 4.0
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", "/api/cameras/cam-local-0")
                if json.loads(r)["state"] == "live":
                    break
                time.sleep(0.05)
            second_proc = spawned[-1]
            self.assertIsNone(second_proc.poll())

            status, _, raw = _http_request(
                self.port,
                "POST",
                "/api/cameras/cam-local-0/permission",
                {"granted": False, "turn_on": False},
            )
            self.assertEqual(status, 200)
            revoked = json.loads(raw)
            self.assertEqual(revoked["state"], "permission_required")
            self.assertFalse(revoked["permission_granted"])
            self.assertIsNotNone(second_proc.poll(), "Expected ffmpeg process to terminate immediately on revoke")

        # Now simulate macOS denying OS camera access in ffmpeg stderr
        deny_script = (
            "import sys; "
            "sys.stderr.write('[avfoundation @ 0x1] AVCaptureDevice: not authorized for media type vide\\n'); "
            "sys.stderr.flush(); sys.exit(1)"
        )

        def _fake_deny_popen(cmd: list[str], *args: object, **kwargs: object) -> subprocess.Popen[bytes]:
            return real_popen([sys.executable, "-c", deny_script], *args, **kwargs)

        with mock.patch.object(camera_manager.subprocess, "Popen", side_effect=_fake_deny_popen):
            status, _, _ = _http_request(
                self.port,
                "POST",
                "/api/cameras/cam-local-0/permission",
                {"granted": True, "turn_on": True},
            )
            self.assertEqual(status, 200)
            deadline = time.monotonic() + 4.0
            cam_after = {}
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", "/api/cameras/cam-local-0")
                cam_after = json.loads(r)
                if cam_after.get("state") == "permission_required" and cam_after.get("error"):
                    break
                time.sleep(0.05)
            self.assertEqual(cam_after.get("state"), "permission_required")
            self.assertFalse(cam_after.get("permission_granted"))
            self.assertFalse(cam_after.get("enabled"))
            self.assertIn("System Settings", cam_after.get("error") or "")

    def test_local_permission_cannot_be_bypassed_via_add_credentials_or_public_add(self) -> None:
        # 1. Manual POST /api/cameras with avfoundation://0 + requires_permission=False must STILL require permission
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/cameras",
            {
                "name": "Manual Mac Cam",
                "stream_url": "avfoundation://0",
                "requires_permission": False,
                "enabled": True,
            },
        )
        self.assertEqual(status, 201)
        cam = json.loads(raw)
        self.assertTrue(cam["requires_permission"])
        self.assertFalse(cam["permission_granted"])
        self.assertFalse(cam["enabled"])
        self.assertEqual(cam["state"], "permission_required")

        # 2. Updating a regular camera's stream_url to avfoundation://0 via /credentials must enforce permission
        status, _, raw = _http_request(
            self.port,
            "POST",
            "/api/cameras",
            {"name": "Normal Demo", "stream_url": "test://demo", "enabled": False},
        )
        self.assertEqual(status, 201)
        demo_id = json.loads(raw)["id"]

        status, _, raw = _http_request(
            self.port,
            "POST",
            f"/api/cameras/{demo_id}/credentials",
            {"stream_url": "avfoundation://0", "turn_on": True},
        )
        self.assertEqual(status, 403)
        self.assertEqual(json.loads(raw)["error"], "permission_required")

        # 3. POST /api/public-cameras/add must reject non-HTTP(S) schemes (avfoundation://, v4l2://, file://)
        for bad_url in ("avfoundation://0", "v4l2:///dev/video0", "file:///etc/passwd", "rtsp://127.0.0.1:554/s"):
            status, _, raw = _http_request(
                self.port,
                "POST",
                "/api/public-cameras/add",
                {"name": "Bad Scheme", "stream_url": bad_url},
            )
            self.assertEqual(status, 400, f"Expected 400 for public stream_url={bad_url}, got {status}: {raw}")

    def test_public_cameras_catalog_and_rest_api_and_hls_detection(self) -> None:
        # 1. Unit tests for public_cameras.py (curated catalog, accent-insensitive search, no live network needed)
        regions = public_cameras.list_regions()
        self.assertIn("All", regions)
        self.assertIn("Portugal & Azores", regions)
        self.assertIn("Europe", regions)
        self.assertIn("North America", regions)
        self.assertIn("Asia", regions)
        self.assertIn("Oceania", regions)
        self.assertIn("South America", regions)
        self.assertIn("Space / Earth", regions)

        all_curated = public_cameras.search_public_cameras(limit=100, live_apis=False)
        self.assertGreaterEqual(all_curated["total"], 25)
        self.assertIn("curated_verified", all_curated["sources"])
        for c in all_curated["cameras"]:
            self.assertTrue(c["is_public"])
            self.assertTrue(c["stream_url"].startswith("https://"))
            self.assertTrue(c["snapshot_url"].startswith("https://"))

        # Accent-insensitive & bilingual search
        for q in ("acores", "açores", "lisboa", "lisbon", "nazare", "nazaré"):
            res = public_cameras.search_public_cameras(query=q, live_apis=False)
            self.assertGreaterEqual(res["total"], 1, f"Expected match for query={q!r}")

        pt_only = public_cameras.search_public_cameras(region="Portugal & Azores", live_apis=False)
        self.assertGreaterEqual(pt_only["total"], 4)
        self.assertTrue(all(c["region"] == "Portugal & Azores" for c in pt_only["cameras"]))

        found = public_cameras.get_public_camera("pub-pt-lisbon-senhora-monte")
        self.assertIsNotNone(found)
        assert found is not None
        self.assertEqual(found["country"], "Portugal")

        # HLS URL helper checks
        self.assertTrue(camera_manager._is_hls_url("https://wzmedia.dot.ca.gov/D4/N280.stream/playlist.m3u8"))
        self.assertTrue(camera_manager._is_hls_url("https://example.com/live/index.m3u8?token=abc"))
        self.assertFalse(camera_manager._is_hls_url("https://example.com/snap.jpg"))
        self.assertFalse(camera_manager._is_hls_url("rtsp://192.168.1.10/stream.m3u8"))

        # 2. GET /api/public-cameras
        status, _, raw = _http_request(
            self.port, "GET", "/api/public-cameras?q=lisboa&region=Portugal%20%26%20Azores&limit=10"
        )
        self.assertEqual(status, 200)
        pub_payload = json.loads(raw)
        self.assertGreaterEqual(pub_payload["total"], 1)
        self.assertTrue(
            any(c["city"] == "Lisbon" or "lisbon" in c["name"].lower() for c in pub_payload["cameras"])
        )

        # 3. POST /api/public-cameras/add using a local mock JPEG server + deduplication check
        valid_jpeg = camera_manager.generate_synthetic_jpeg(1)

        class _MockPublicSnap(BaseHTTPRequestHandler):
            def log_message(self, fmt: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                self.send_response(200)
                self.send_header("Content-Type", "image/jpeg")
                self.send_header("Content-Length", str(len(valid_jpeg)))
                self.end_headers()
                self.wfile.write(valid_jpeg)

        pub_srv = ThreadingHTTPServer(("127.0.0.1", 0), _MockPublicSnap)
        pub_port = pub_srv.server_address[1]
        pt = threading.Thread(target=pub_srv.serve_forever, daemon=True)
        pt.start()
        try:
            snap_url = f"http://127.0.0.1:{pub_port}/recent.jpg"
            pub_body = {
                "id": "pub-test-lisbon",
                "name": "Lisbon Test Panorama",
                "city": "Lisbon",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "Test Open Data",
                "stream_url": snap_url,
                "snapshot_url": snap_url,
                "stream_type": "snapshot",
                "is_public": True,
            }
            status, _, raw = _http_request(self.port, "POST", "/api/public-cameras/add", pub_body)
            self.assertEqual(status, 201)
            added = json.loads(raw)
            self.assertFalse(added["already_added"])
            self.assertTrue(added["is_public"])
            self.assertTrue(added["enabled"])
            self.assertFalse(added["requires_auth"])
            self.assertFalse(added["requires_permission"])
            added_id = added["id"]

            # Wait briefly for snapshot worker to reach live
            deadline = time.monotonic() + 4.0
            st = ""
            while time.monotonic() < deadline:
                _, _, r = _http_request(self.port, "GET", f"/api/cameras/{added_id}")
                st = json.loads(r)["state"]
                if st == "live":
                    break
                time.sleep(0.05)
            self.assertEqual(st, "live")

            # Adding the same public camera again deduplicates (200 + already_added=True)
            status, _, raw = _http_request(self.port, "POST", "/api/public-cameras/add", pub_body)
            self.assertEqual(status, 200)
            dup = json.loads(raw)
            self.assertTrue(dup["already_added"])
            self.assertEqual(dup["id"], added_id)
        finally:
            pub_srv.shutdown()
            pub_srv.server_close()


class TestSyntaxChecks(unittest.TestCase):
    """Syntax, HTML/JS ID alignment, and zero-CDN verification for cam-dashboard."""

    def test_external_resource_guard_allows_only_plain_links(self) -> None:
        for tag in (
            '<script src="https://cdn.example.com/x.js"></script>',
            '<link rel="stylesheet" href="https://cdn.example.com/x.css">',
            '<img alt="" src="http://example.com/x.png">',
            "<script src=https://cdn.example.com/x.js></script>",
            "<link rel=stylesheet href=https://cdn.example.com/x.css>",
            '<script src="//cdn.example.com/x.js"></script>',
        ):
            self.assertRegex(tag, _EXTERNAL_RESOURCE_RE)
        self.assertNotRegex('<a href="https://github.com/filmfer/cam-dashboard">Source code</a>', _EXTERNAL_RESOURCE_RE)

    def test_dashboard_links_to_source_code_and_license(self) -> None:
        html = (CAM_DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('href="https://github.com/filmfer/cam-dashboard"', html)
        self.assertIn('href="https://github.com/filmfer/cam-dashboard/blob/main/LICENSE"', html)
        self.assertTrue((CAM_DASHBOARD_DIR / "LICENSE").is_file())

    def test_third_party_notices_cover_bundled_files(self) -> None:
        notices = (CAM_DASHBOARD_DIR / "THIRD_PARTY_NOTICES.txt").read_text(encoding="utf-8")
        bundled = [p for p in (CAM_DASHBOARD_DIR / "public" / "models").iterdir() if p.is_file()]
        bundled.append(CAM_DASHBOARD_DIR / "static" / "hls.min.js")
        for path in bundled:
            self.assertIn(path.relative_to(CAM_DASHBOARD_DIR).as_posix(), notices)
        self.assertIn("regenerator-runtime", notices)  # bundled inside hls.min.js

    def test_python_compile_all_modules(self) -> None:
        py_files = sorted(CAM_DASHBOARD_DIR.glob("*.py")) + sorted((CAM_DASHBOARD_DIR / "tests").glob("*.py"))
        self.assertGreaterEqual(len(py_files), 7)
        res = subprocess.run(
            [sys.executable, "-m", "py_compile", *[str(p) for p in py_files]],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"py_compile failed:\n{res.stderr}")

    def test_javascript_syntax_with_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed on PATH")
        app_js = CAM_DASHBOARD_DIR / "static" / "app.js"
        res = subprocess.run(
            [node_bin, "--check", str(app_js)],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(res.returncode, 0, f"node --check failed:\n{res.stderr}")

    def test_html_js_id_alignment_permission_and_public_modals_and_no_cdn(self) -> None:
        import re

        html = (CAM_DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        css = (CAM_DASHBOARD_DIR / "static" / "styles.css").read_text(encoding="utf-8")
        js = (CAM_DASHBOARD_DIR / "static" / "app.js").read_text(encoding="utf-8")

        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        js_qs = set(re.findall(r'\bqs\("([^"]+)"\)', js))
        js_modals = set(re.findall(r'(?:openModal|closeModal)\("([^"]+)"\)', js))
        html_close = set(re.findall(r'data-close-modal="([^"]+)"', html))
        html_pw = set(re.findall(r'data-toggle-pw="([^"]+)"', html))

        self.assertEqual(sorted(js_qs - html_ids), [], "JS qs() references missing HTML IDs")
        self.assertEqual(sorted((js_modals | html_close) - html_ids), [], "Modal ID mismatch between HTML and JS")
        self.assertEqual(sorted(html_pw - html_ids), [], "Password toggle target ID missing in HTML")

        # Verify key Permission modal and Public Cams modal IDs exist in both HTML and JS
        required_new_js_ids = {
            "count-permission",
            "permission-modal",
            "perm-cam-name",
            "perm-cam-ip",
            "perm-cam-vendor",
            "perm-explanation",
            "perm-error-banner",
            "btn-perm-grant",
            "btn-focus-revoke",
            "btn-public-cams",
            "public-cams-modal",
            "public-search-input",
            "btn-public-search",
            "public-region-pills",
            "public-cams-grid",
            "public-live-only",
            "public-live-only-wrap",
        }
        required_new_html_ids = required_new_js_ids | {"stat-permission"}
        self.assertTrue(
            required_new_html_ids.issubset(html_ids),
            f"Missing HTML IDs: {required_new_html_ids - html_ids}",
        )
        self.assertTrue(
            required_new_js_ids.issubset(js_qs | js_modals),
            f"New modal IDs not wired in app.js: {required_new_js_ids - (js_qs | js_modals)}",
        )
        self.assertIn('data-stat-filter="permission_required"', html)
        self.assertIn('data-filter="permission_required"', html)

        # Zero external CDN dependencies in HTML/CSS
        self.assertNotRegex(html, _EXTERNAL_RESOURCE_RE)
        self.assertNotRegex(css, r"@import\s+|https?://")

        # Dynamic public camera stream_type must NOT be interpolated into innerHTML
        self.assertNotIn("cam.stream_type", "\n".join(line for line in js.splitlines() if "innerHTML" in line))



class TestLivestreamVideoUpgrade(unittest.TestCase):
    """Tests for the Livestream Video upgrade across public_cameras, storage, camera_manager, and server."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_file = Path(self._tmpdir.name) / "data" / "cameras.json"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_public_cameras_live_only_and_live_video_region_and_ethics(self) -> None:
        import ipaddress
        from urllib.parse import urlparse

        regions = public_cameras.list_regions()
        self.assertGreaterEqual(len(regions), 3)
        self.assertEqual(regions[0], "All")
        self.assertEqual(regions[1], "Live Video")

        live_types = {"hls", "mjpeg", "video"}

        # live_only=True returns ONLY live video streams, zero snapshots
        res_flag = public_cameras.search_public_cameras(limit=200, live_apis=False, live_only=True)
        self.assertGreaterEqual(res_flag["total"], 60)
        self.assertEqual(res_flag["live_video_count"], res_flag["total"])
        self.assertTrue(len(res_flag["cameras"]) >= 60)
        for cam in res_flag["cameras"]:
            self.assertIn(
                cam["stream_type"],
                live_types,
                f"Expected live video stream_type for {cam['id']}, got {cam['stream_type']!r}",
            )

        # region="Live Video" returns ONLY live video streams, zero snapshots
        res_region = public_cameras.search_public_cameras(region="Live Video", limit=200, live_apis=False)
        self.assertEqual(res_region["total"], res_flag["total"])
        self.assertEqual(res_region["live_video_count"], res_region["total"])
        for cam in res_region["cameras"]:
            self.assertIn(cam["stream_type"], live_types)

        # Default "All" and "Traffic" prioritize live video streams above snapshots
        res_all = public_cameras.search_public_cameras(limit=60, live_apis=False)
        self.assertGreaterEqual(res_all["live_video_count"], 60)
        self.assertTrue(all(c["stream_type"] in live_types for c in res_all["cameras"][:10]))

        res_traffic = public_cameras.search_public_cameras(region="Traffic", limit=60, live_apis=False)
        self.assertGreaterEqual(res_traffic["live_video_count"], 50)
        self.assertTrue(all(c["stream_type"] in live_types for c in res_traffic["cameras"][:10]))

        # Strict security/ethics audit over ALL curated entries
        curated = getattr(public_cameras, "_CURATED_RAW", getattr(public_cameras, "_CURATED_CAMERAS", []))
        self.assertGreaterEqual(len(curated), 250)
        seen_ids: set[str] = set()
        seen_urls: set[str] = set()
        for cam in curated:
            cid = cam["id"]
            self.assertNotIn(cid, seen_ids, f"Duplicate curated camera id: {cid}")
            seen_ids.add(cid)
            su = cam["stream_url"]
            self.assertNotIn(su, seen_urls, f"Duplicate curated stream_url: {su}")
            seen_urls.add(su)
            for field in ("stream_url", "snapshot_url", "source_url"):
                u = cam.get(field) or ""
                if not u:
                    self.assertNotEqual(field, "stream_url")
                    continue
                parsed = urlparse(u)
                self.assertEqual(parsed.scheme, "https", f"Non-HTTPS URL in {cid}.{field}: {u}")
                self.assertIsNone(parsed.username, f"Embedded credentials in {cid}.{field}")
                self.assertIsNone(parsed.password, f"Embedded credentials in {cid}.{field}")
                host = parsed.hostname or ""
                try:
                    ipaddress.ip_address(host)
                    self.fail(f"Bare IP address not allowed in curated catalog: {cid}.{field}={u}")
                except ValueError:
                    pass

    def test_storage_detect_stream_type_and_permissions(self) -> None:
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/live/playlist.m3u8"), "hls")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/clips/cam1.mp4"), "video")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/axis-cgi/mjpg/video.cgi"), "mjpeg")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/cam.jpg"), "snapshot")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/live", explicit_type="hls"), "hls")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/live", explicit_type="video"), "video")
        self.assertEqual(storage.detect_stream_type("https://cdn.example.com/live", explicit_type="mjpeg"), "mjpeg")
        self.assertEqual(storage.detect_stream_type("rtsp://192.168.1.50/stream1"), "rtsp")
        self.assertEqual(storage.detect_stream_type("avfoundation://0"), "local")
        self.assertEqual(storage.detect_stream_type("test://demo"), "demo")

        store = storage.CameraStorage(self.data_file)
        rec = store.add_camera(
            {
                "id": "pub-hls-test",
                "name": "Test HLS Cam",
                "stream_url": "https://cdn.example.com/live/index.m3u8",
                "snapshot_url": "https://cdn.example.com/live/thumb.jpg",
                "stream_type": "hls",
                "protocols": ["public", "hls"],
                "is_public": True,
                "enabled": False,
            }
        )
        self.assertEqual(rec["stream_type"], "hls")
        sanitized = storage.sanitize_camera(rec)
        self.assertEqual(sanitized["stream_type"], "hls")
        self.assertEqual(set(sanitized.keys()), EXPECTED_API_CAMERA_KEYS)

        # Verify 0700 dir and 0600 file perms remain intact
        self.assertEqual(stat.S_IMODE(self.data_file.parent.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(self.data_file.stat().st_mode), 0o600)

        # Reload from disk preserves stream_type
        store2 = storage.CameraStorage(self.data_file)
        reloaded = store2.get_camera(rec["id"])
        self.assertIsNotNone(reloaded)
        assert reloaded is not None
        self.assertEqual(reloaded["stream_type"], "hls")

    def test_camera_worker_routes_hls_and_video_through_ffmpeg_not_snapshot(self) -> None:
        import io
        frame_a = camera_manager.generate_synthetic_jpeg(1)
        frame_b = camera_manager.generate_synthetic_jpeg(2)
        self.assertNotEqual(frame_a, frame_b)

        # --- Case 1: HLS (.m3u8) routes via _run_ffmpeg_stream (ffmpeg), NOT snapshot polling ---
        hls_cmds: list[list[str]] = []

        class _FakeFfmpegProc:
            def __init__(self, payload: bytes) -> None:
                self.stdout = io.BytesIO(payload)
                self.stderr = io.BytesIO(b"")
                self.returncode = 0

            def poll(self) -> int:
                return 0

            def terminate(self) -> None:
                return

            def wait(self, timeout: float | None = None) -> int:
                return 0

            def kill(self) -> None:
                return

        def _fake_popen_hls(cmd: list[str], *args: object, **kwargs: object) -> _FakeFfmpegProc:
            hls_cmds.append(list(cmd))
            return _FakeFfmpegProc(frame_a + frame_b)

        hls_record = {
            "id": "pub-hls-route",
            "name": "Route HLS",
            "stream_url": "https://cdn.example.com/live/playlist.m3u8",
            "snapshot_url": "https://cdn.example.com/live/snap.jpg",
            "stream_type": "hls",
            "protocols": ["public", "hls"],
            "is_public": True,
        }
        with mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
            "subprocess.Popen", side_effect=_fake_popen_hls
        ), mock.patch.object(
            camera_manager.CameraWorker,
            "_run_snapshot_poll_loop",
            side_effect=AssertionError("HLS stream must NOT fall back to snapshot polling"),
        ):
            worker = camera_manager.CameraWorker(hls_record, "/usr/bin/ffmpeg", lambda *a: None)
            worker.start()
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and worker.frame_seq < 2:
                    time.sleep(0.02)
                self.assertGreaterEqual(worker.frame_seq, 2)
                self.assertEqual(worker.stream_type, "hls")
                self.assertEqual(worker.state, "live")
            finally:
                worker.stop()

        self.assertGreaterEqual(len(hls_cmds), 1)
        cmd0 = hls_cmds[0]
        self.assertIn("-reconnect", cmd0)
        self.assertIn("-reconnect_streamed", cmd0)
        self.assertIn("-rw_timeout", cmd0)
        self.assertIn("mjpeg", cmd0)
        self.assertIn("https://cdn.example.com/live/playlist.m3u8", cmd0)

        # --- Case 2: MP4 video (stream_type="video") routes via _run_video_clip_loop (ffmpeg -re), loops cleanly on EOF ---
        mp4_cmds: list[list[str]] = []
        mp4_calls = 0

        def _fake_popen_mp4(cmd: list[str], *args: object, **kwargs: object) -> _FakeFfmpegProc:
            nonlocal mp4_calls
            mp4_calls += 1
            mp4_cmds.append(list(cmd))
            return _FakeFfmpegProc(frame_a + frame_b)

        mp4_record = {
            "id": "pub-mp4-route",
            "name": "Route TfL MP4",
            "stream_url": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.mp4",
            "snapshot_url": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.jpg",
            "stream_type": "video",
            "protocols": ["public", "video"],
            "is_public": True,
        }
        with mock.patch("shutil.which", return_value="/usr/bin/ffmpeg"), mock.patch(
            "subprocess.Popen", side_effect=_fake_popen_mp4
        ), mock.patch.object(
            camera_manager.CameraWorker,
            "_run_snapshot_poll_loop",
            side_effect=AssertionError("MP4 video stream must NOT fall back to snapshot polling"),
        ):
            worker = camera_manager.CameraWorker(mp4_record, "/usr/bin/ffmpeg", lambda *a: None)
            worker.start()
            try:
                deadline = time.monotonic() + 3.0
                while time.monotonic() < deadline and (worker.frame_seq < 4 or mp4_calls < 2):
                    time.sleep(0.03)
                self.assertGreaterEqual(mp4_calls, 2, "Video clip loop should cleanly re-fetch after EOF")
                self.assertGreaterEqual(worker.frame_seq, 4)
                self.assertEqual(worker.stream_type, "video")
                self.assertEqual(worker.state, "live")
                self.assertIsNone(worker.error)
            finally:
                worker.stop()

        self.assertIn("-re", mp4_cmds[0])
        self.assertIn("mjpeg", mp4_cmds[0])
        self.assertIn("https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.mp4", mp4_cmds[0])

    def test_api_public_cameras_live_only_and_add_preserves_stream_type_and_protocols(self) -> None:
        # Verify _call_public_search compatibility with legacy search_fn lacking live_only
        def _legacy_search(query: str = "", region: str = "", limit: int = 60) -> dict:
            return {
                "cameras": [
                    {"id": "c1", "stream_type": "hls"},
                    {"id": "c2", "stream_type": "snapshot"},
                    {"id": "c3", "stream_type": "video"},
                ],
                "regions": ["All"],
                "total": 3,
                "sources": ["legacy"],
                "windy_configured": False,
            }

        compat = server._call_public_search(_legacy_search, live_only=True)
        self.assertEqual([c["id"] for c in compat["cameras"]], ["c1", "c3"])
        self.assertEqual(compat["live_video_count"], 2)

        # Full HTTP API tests with isolated server
        def _offline_search(query: str = "", region: str = "", limit: int = 60, live_only: bool = False) -> dict:
            return public_cameras.search_public_cameras(
                query=query, region=region, limit=limit, live_apis=False, live_only=live_only
            )

        srv = server.create_server(
            host="127.0.0.1",
            port=0,
            data_file=self.data_file,
            discover_fn=lambda subnet=None, timeout=1.0: [],
            public_search_fn=_offline_search,
            quiet=True,
            start_enabled=False,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        try:
            # 1. GET /api/public-cameras?live_only=1
            status, _, raw = _http_request(port, "GET", "/api/public-cameras?live_only=1&limit=100")
            self.assertEqual(status, 200)
            payload = json.loads(raw)
            self.assertGreaterEqual(payload["total"], 60)
            self.assertEqual(payload["live_video_count"], payload["total"])
            self.assertTrue(
                all(c["stream_type"] in ("hls", "mjpeg", "video") for c in payload["cameras"])
            )

            # 2. GET /api/public-cameras?region=Live%20Video
            status, _, raw = _http_request(port, "GET", "/api/public-cameras?region=Live%20Video&limit=100")
            self.assertEqual(status, 200)
            payload_reg = json.loads(raw)
            self.assertEqual(payload_reg["total"], payload["total"])
            self.assertTrue(
                all(c["stream_type"] in ("hls", "mjpeg", "video") for c in payload_reg["cameras"])
            )

            # 3. POST /api/public-cameras/add preserves stream_type & protocols for hls, video, mjpeg
            with mock.patch.object(
                srv.camera_manager,
                "turn_on",
                side_effect=lambda cid, restart=False: srv.camera_manager.get_sanitized_camera(cid),
            ):
                cases = [
                    (
                        {
                            "id": "pub-test-hls",
                            "name": "Test Live HLS",
                            "city": "Los Angeles",
                            "country": "USA",
                            "region": "North America",
                            "provider": "Caltrans",
                            "stream_type": "hls",
                            "stream_url": "https://wzmedia.dot.ca.gov/D7/CCTV-101.stream/playlist.m3u8",
                            "snapshot_url": "https://cwwp2.dot.ca.gov/data/d7/cctv/image/test.jpg",
                        },
                        "hls",
                        "hls",
                    ),
                    (
                        {
                            "id": "pub-test-video",
                            "name": "Test Live MP4",
                            "city": "London",
                            "country": "UK",
                            "region": "Europe",
                            "provider": "TfL",
                            "stream_type": "video",
                            "stream_url": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.mp4",
                            "snapshot_url": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.jpg",
                        },
                        "video",
                        "video",
                    ),
                    (
                        {
                            "id": "pub-test-mjpeg",
                            "name": "Test Live MJPEG",
                            "city": "Zurich",
                            "country": "Switzerland",
                            "region": "Europe",
                            "provider": "CityCam",
                            "stream_type": "mjpeg",
                            "stream_url": "https://cam.example.ch/axis-cgi/mjpg/video.cgi",
                            "snapshot_url": "https://cam.example.ch/snap.jpg",
                        },
                        "mjpeg",
                        "mjpeg",
                    ),
                ]
                for body, expected_st, expected_proto in cases:
                    status, _, raw = _http_request(port, "POST", "/api/public-cameras/add", body)
                    self.assertEqual(status, 201, f"Unexpected status for {body['id']}: {raw}")
                    added = json.loads(raw)
                    self.assertEqual(added["stream_type"], expected_st)
                    self.assertIn(expected_proto, added["protocols"])
                    self.assertIn("public", added["protocols"])
                    self.assertTrue(added["is_public"])
                    self.assertFalse(added["requires_permission"])
                    self.assertEqual(set(added["camera"].keys()), EXPECTED_API_CAMERA_KEYS)
        finally:
            srv.shutdown()
            srv.close_all()
            t.join(timeout=3.0)


EXPECTED_MOBILE_DEVICE_KEYS = {
    "id",
    "name",
    "brand",
    "model",
    "device_type",
    "ip",
    "mac",
    "randomized_mac",
    "discovery_sources",
    "confidence",
    "last_seen",
}


class TestMobileDevicesDiscoveryAndUI(unittest.TestCase):
    """Comprehensive tests for Mobile Devices LAN Discovery, Storage, REST API, CLI, and UI safety."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_file = Path(self._tmpdir.name) / "data" / "cameras.json"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_mobile_oui_randomized_mac_apple_model_and_hostname_inference(self) -> None:
        # 1. MOBILE_OUI_VENDORS size and globally-administered unicast OUI validity
        self.assertGreaterEqual(len(oui_vendors.MOBILE_OUI_VENDORS), 200)
        for prefix, brand in oui_vendors.MOBILE_OUI_VENDORS.items():
            self.assertRegex(prefix, r"^[0-9A-F]{2}:[0-9A-F]{2}:[0-9A-F]{2}$")
            first_octet = int(prefix[:2], 16)
            self.assertEqual(first_octet & 0x03, 0, f"OUI {prefix} ({brand}) must be globally administered unicast")
            self.assertTrue(brand)

        # 2. lookup_mobile_vendor across major phone/tablet brands
        self.assertEqual(oui_vendors.lookup_mobile_vendor("A4:83:E7:11:22:33"), "Apple")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("a0-82-1f-01-02-03"), "Samsung")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("04:cf:8c:aa:bb:cc"), "Xiaomi")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("54:60:09:12:34:56"), "Google")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("C0:EE:FB:11:22:33"), "OnePlus")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("00:18:82:11:22:33"), "Huawei")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("2C:55:D3:11:22:33"), "Honor")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("0C:8F:FF:11:22:33"), "OPPO")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("04:B4:29:11:22:33"), "Realme")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("00:0C:E5:11:22:33"), "Motorola")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("08:1C:6E:11:22:33"), "Vivo")
        self.assertEqual(oui_vendors.lookup_mobile_vendor("2C:BE:EB:11:22:33"), "Nothing")
        self.assertIsNone(oui_vendors.lookup_mobile_vendor("A2:B4:C6:D8:E0:F2"))  # randomized MAC
        self.assertIsNone(oui_vendors.lookup_mobile_vendor("not-a-mac"))
        self.assertIsNone(oui_vendors.lookup_mobile_vendor(""))

        # 3. is_randomized_mac (locally administered unicast: bit 1 set, bit 0 clear -> nibbles 2, 6, A, E)
        for rmac in (
            "02:11:22:33:44:55",
            "06:aa:bb:cc:dd:ee",
            "a2:b4:c6:d8:e0:f2",
            "da:12:34:56:78:9a",
            "fe:00:11:22:33:44",
        ):
            self.assertTrue(oui_vendors.is_randomized_mac(rmac), f"Expected randomized: {rmac}")
        for non_rmac in (
            "A4:83:E7:11:22:33",  # globally administered unicast
            "04:CF:8C:01:02:03",
            "03:11:22:33:44:55",  # multicast (bit 0 set)
            "01:00:5E:00:00:FB",  # multicast
            "FF:FF:FF:FF:FF:FF",
            "",
            "(incomplete)",
        ):
            self.assertFalse(oui_vendors.is_randomized_mac(non_rmac), f"Expected non-randomized: {non_rmac}")

        # 4. decode_apple_model (iPhones & iPads included, Macs / AppleTV / HomePod excluded)
        self.assertEqual(oui_vendors.decode_apple_model("iPhone15,2"), ("iPhone 14 Pro", "phone"))
        self.assertEqual(oui_vendors.decode_apple_model("iphone16,1"), ("iPhone 15 Pro", "phone"))
        self.assertEqual(oui_vendors.decode_apple_model("iPhone17,1"), ("iPhone 16 Pro", "phone"))
        self.assertEqual(oui_vendors.decode_apple_model("iPhone99,1"), ("iPhone", "phone"))
        ipad_dec = oui_vendors.decode_apple_model("iPad16,3")
        self.assertIsNotNone(ipad_dec)
        assert ipad_dec is not None
        self.assertEqual(ipad_dec[1], "tablet")
        self.assertIn("iPad", ipad_dec[0])
        self.assertEqual(oui_vendors.decode_apple_model("iPad99,2"), ("iPad", "tablet"))

        for excluded_apple in (
            "MacBookPro18,3",
            "MacBookAir10,1",
            "Mac14,2",
            "Macmini9,1",
            "iMac21,1",
            "AppleTV11,1",
            "AudioAccessory5,1",
            "",
            "UnknownModel",
        ):
            self.assertIsNone(
                oui_vendors.decode_apple_model(excluded_apple),
                f"Non-mobile Apple ID must return None: {excluded_apple}",
            )

        # 5. infer_mobile_from_hostname (phones/tablets matched; Macs/TVs/NAS/routers/cameras excluded)
        positive_hostnames = [
            ("iPhone-de-Joao.local", "Apple", "phone"),
            ("iPad-Air.local", "Apple", "tablet"),
            ("Galaxy-S24-Ultra.lan", "Samsung", "phone"),
            ("SM-S928B", "Samsung", "phone"),
            ("SM-X910", "Samsung", "tablet"),
            ("Pixel-8-Pro.local", "Google", "phone"),
            ("Pixel-Tablet.local", "Google", "tablet"),
            ("Redmi-Note-13-Pro", "Xiaomi", "phone"),
            ("POCO-F6", "Xiaomi", "phone"),
            ("OnePlus-12", "OnePlus", "phone"),
            ("HUAWEI-P60-Pro", "Huawei", "phone"),
            ("HONOR-Magic6", "Honor", "phone"),
            ("moto-g84", "Motorola", "phone"),
            ("OPPO-Find-X7", "OPPO", "phone"),
            ("Realme-GT6", "Realme", "phone"),
            ("Nothing-Phone-2", "Nothing", "phone"),
            ("vivo-X100", "Vivo", "phone"),
            ("android-a1b2c3d4e5f6", "Android", "phone"),
        ]
        for hn, exp_brand, exp_type in positive_hostnames:
            brand, model, dtype = oui_vendors.infer_mobile_from_hostname(hn)
            self.assertEqual(brand, exp_brand, f"Brand mismatch for {hn}")
            self.assertTrue(model, f"Model missing for {hn}")
            self.assertEqual(dtype, exp_type, f"Device type mismatch for {hn}")

        negative_hostnames = [
            "MacBook-Pro.local",
            "iMac-Studio.local",
            "AppleTV-LivingRoom.local",
            "Google-Home-Mini.local",
            "Samsung-TV-QLED",
            "Hisense-4K-TV",
            "truenas.local",
            "synology-nas.lan",
            "pihole.local",
            "yeelight-bulb-1",
            "router.lan",
            "HP-LaserJet-Pro",
            "hikvision-frontdoor",
            "",
        ]
        for hn in negative_hostnames:
            self.assertEqual(
                oui_vendors.infer_mobile_from_hostname(hn),
                (None, None, None),
                f"Non-mobile hostname must be rejected: {hn}",
            )

    def test_discover_network_and_mobile_devices_mocked_lan_exclusions(self) -> None:
        fake_net = {
            "interface": "en0",
            "local_ip": "192.168.1.10",
            "gateway_ip": "192.168.1.1",
            "subnet": "192.168.1.0/24",
        }
        fake_arp = {
            "192.168.1.1": "AA:BB:CC:00:00:01",    # Router / gateway -> excluded
            "192.168.1.10": "A4:83:E7:00:00:10",   # Local host Mac -> excluded
            "192.168.1.20": "A4:14:37:11:22:33",   # Hikvision IP camera -> camera only, excluded from mobile
            "192.168.1.30": "A4:83:E7:22:33:44",   # MacBook Pro (mDNS rpMd=MacBookPro18,3) -> excluded
            "192.168.1.31": "D0:03:4B:11:22:33",   # Apple TV (mDNS rpMd=AppleTV11,1) -> excluded
            "192.168.1.32": "00:11:32:AA:BB:CC",   # TrueNAS server -> excluded
            "192.168.1.33": "A0:82:1F:99:88:77",   # Samsung Smart TV -> excluded
            "192.168.1.34": "54:60:09:44:55:66",   # Google Home Mini -> excluded
            "192.168.1.35": "04:CF:8C:77:88:99",   # Yeelight bulb (Xiaomi OUI) -> excluded
            "192.168.1.42": "A2:B4:C6:D8:E0:F2",   # iPhone (randomized MAC + mDNS _companion-link rpMd=iPhone15,2) -> INCLUDED
            "192.168.1.43": "A0:82:1F:11:22:33",   # Samsung Galaxy S24 (hostname + OUI) -> INCLUDED
            "192.168.1.44": "06:AA:BB:CC:DD:EE",   # Randomized MAC only -> INCLUDED (low conf)
            "192.168.1.45": "54:60:09:12:34:56",   # Google Pixel 8 (mDNS _googcrossdevice + hostname) -> INCLUDED
            "192.168.1.46": "DA:12:34:56:78:9A",   # Weird XSS mDNS name + iPhone16,1 -> INCLUDED safely
        }
        fake_open_ports = {
            "192.168.1.20": {80, 554, 8000},
        }
        fake_onvif = {
            "192.168.1.20": {
                "xaddrs": ["http://192.168.1.20/onvif/device_service"],
                "ports": [80, 554],
                "vendor": "Hikvision",
                "model": "DS-2CD2143G2-I",
                "name": "Front Door Cam",
                "mac": "A4:14:37:11:22:33",
            }
        }
        fake_ssdp = {
            "192.168.1.1": {
                "name": "Home Wi-Fi Router",
                "device_type": "InternetGatewayDevice",
                "is_camera": False,
                "non_camera_hint": "InternetGatewayDevice",
            },
            "192.168.1.33": {
                "name": "Living Room Samsung TV",
                "model": "QN55Q80B",
                "device_type": "MediaRenderer",
                "server": "Samsung Tizen UPnP",
                "is_camera": False,
                "non_camera_hint": "Samsung TV",
            },
        }
        fake_mdns = {
            "192.168.1.30": {
                "ip": "192.168.1.30",
                "services": ["_companion-link._tcp"],
                "service_names": {"_companion-link._tcp": "Joao MacBook Pro"},
                "hostname": "MacBook-Pro.local",
                "name": "Joao MacBook Pro",
                "model": "MacBookPro18,3",
                "mac": "",
                "vendor": "Unknown",
                "is_camera": False,
                "non_camera_hint": "MacBookPro18,3",
                "non_mobile_hint": "MacBookPro18,3",
                "txt": {"rpmd": "MacBookPro18,3"},
            },
            "192.168.1.31": {
                "ip": "192.168.1.31",
                "services": ["_companion-link._tcp", "_airplay._tcp"],
                "service_names": {"_companion-link._tcp": "Living Room Apple TV"},
                "hostname": "AppleTV.local",
                "name": "Living Room Apple TV",
                "model": "AppleTV11,1",
                "mac": "",
                "vendor": "Unknown",
                "is_camera": False,
                "non_camera_hint": "AppleTV11,1",
                "non_mobile_hint": "AppleTV11,1",
                "txt": {"rpmd": "AppleTV11,1"},
            },
            "192.168.1.35": {
                "ip": "192.168.1.35",
                "services": ["_miio._udp"],
                "service_names": {"_miio._udp": "yeelight-bulb-color"},
                "hostname": "yeelight-bulb.local",
                "name": "yeelight-bulb-color",
                "model": "",
                "mac": "",
                "vendor": "Xiaomi",
                "is_camera": False,
                "non_camera_hint": "",
                "non_mobile_hint": "yeelight",
                "txt": {},
            },
            "192.168.1.42": {
                "ip": "192.168.1.42",
                "services": ["_companion-link._tcp"],
                "service_names": {"_companion-link._tcp": "iPhone de Joao"},
                "hostname": "iPhone-de-Joao.local",
                "name": "iPhone de Joao",
                "model": "iPhone15,2",
                "mac": "",
                "vendor": "Unknown",
                "is_camera": False,
                "non_camera_hint": "",
                "non_mobile_hint": "",
                "txt": {"rpmd": "iPhone15,2"},
            },
            "192.168.1.45": {
                "ip": "192.168.1.45",
                "services": ["_googcrossdevice._tcp"],
                "service_names": {"_googcrossdevice._tcp": "Pixel 8"},
                "hostname": "Pixel-8.local",
                "name": "Pixel 8",
                "model": "",
                "mac": "",
                "vendor": "Unknown",
                "is_camera": False,
                "non_camera_hint": "",
                "non_mobile_hint": "",
                "txt": {},
            },
            "192.168.1.46": {
                "ip": "192.168.1.46",
                "services": ["_companion-link._tcp"],
                "service_names": {"_companion-link._tcp": "<img src=x onerror=alert(1)> iPhone"},
                "hostname": "weird-device.local",
                "name": "<img src=x onerror=alert(1)> iPhone",
                "model": "iPhone16,1",
                "mac": "",
                "vendor": "Unknown",
                "is_camera": False,
                "non_camera_hint": "",
                "non_mobile_hint": "",
                "txt": {"rpmd": "iPhone16,1"},
            },
        }
        fake_rdns = {
            "192.168.1.32": "truenas.local",
            "192.168.1.34": "Google-Home-Mini.local",
            "192.168.1.43": "Galaxy-S24.lan",
        }

        def _fake_fingerprint(host: scanner.HostRecord, _timeout: float) -> None:
            if host.ip == "192.168.1.20":
                host.rtsp_checked = True
                host.rtsp_confirmed = True
                host.rtsp_requires_auth = True
                host.protocols.add("rtsp")

        patches = [
            mock.patch.object(scanner, "detect_local_network", return_value=fake_net),
            mock.patch.object(scanner, "discover_onvif", return_value=fake_onvif),
            mock.patch.object(scanner, "discover_ssdp", return_value=fake_ssdp),
            mock.patch.object(scanner, "discover_mdns", return_value=fake_mdns),
            mock.patch.object(
                scanner,
                "sweep_subnet",
                return_value=(fake_open_ports, fake_arp, set(fake_arp.keys())),
            ),
            mock.patch.object(scanner, "tcp_scan_targets", return_value={}),
            mock.patch.object(scanner, "read_arp_table", return_value=dict(fake_arp)),
            mock.patch.object(scanner, "_resolve_hostnames", return_value=fake_rdns),
            mock.patch.object(scanner, "discover_local_webcams", return_value=[]),
            mock.patch.object(scanner, "_fingerprint_host", side_effect=_fake_fingerprint),
        ]
        with patches[0], patches[1], patches[2], patches[3], patches[4], patches[5], patches[6], patches[7], patches[8], patches[9]:
            net_res = scanner.discover_network(subnet="192.168.1.0/24", timeout=2.0, include_local=False)
            cams_compat = scanner.discover_cameras(subnet="192.168.1.0/24", timeout=2.0, include_local=False)
            mobiles_direct = scanner.discover_mobile_devices(subnet="192.168.1.0/24", timeout=2.0)

        self.assertIn("cameras", net_res)
        self.assertIn("mobile_devices", net_res)
        self.assertEqual([c["ip"] for c in net_res["cameras"]], ["192.168.1.20"])
        self.assertEqual([c["ip"] for c in cams_compat], ["192.168.1.20"])

        mobiles = net_res["mobile_devices"]
        self.assertEqual({m["ip"] for m in mobiles}, {"192.168.1.42", "192.168.1.43", "192.168.1.44", "192.168.1.45", "192.168.1.46"})
        self.assertEqual({m["ip"] for m in mobiles_direct}, {m["ip"] for m in mobiles})

        # Excluded non-mobile hosts must NEVER appear in mobile_devices
        excluded_ips = {
            "192.168.1.1",   # router
            "192.168.1.10",  # local host
            "192.168.1.20",  # dedicated IP camera
            "192.168.1.30",  # MacBook Pro
            "192.168.1.31",  # Apple TV
            "192.168.1.32",  # TrueNAS
            "192.168.1.33",  # Samsung TV
            "192.168.1.34",  # Google Home Mini
            "192.168.1.35",  # Yeelight bulb
        }
        self.assertTrue(excluded_ips.isdisjoint({m["ip"] for m in mobiles}))

        by_ip = {m["ip"]: m for m in mobiles}
        for dev in mobiles:
            self.assertEqual(set(dev.keys()), EXPECTED_MOBILE_DEVICE_KEYS)

        # Verify iPhone with _companion-link._tcp (rpMd=iPhone15,2) + randomized MAC
        iphone = by_ip["192.168.1.42"]
        self.assertEqual(iphone["id"], "mob-192-168-1-42")
        self.assertEqual(iphone["name"], "iPhone de Joao")
        self.assertEqual(iphone["brand"], "Apple")
        self.assertEqual(iphone["model"], "iPhone 14 Pro")
        self.assertEqual(iphone["device_type"], "phone")
        self.assertEqual(iphone["mac"], "A2:B4:C6:D8:E0:F2")
        self.assertTrue(iphone["randomized_mac"])
        self.assertEqual(iphone["confidence"], "high")
        self.assertIn("mdns_companion", iphone["discovery_sources"])
        self.assertIn("arp", iphone["discovery_sources"])

        # Verify Android hostname + Samsung OUI
        galaxy = by_ip["192.168.1.43"]
        self.assertEqual(galaxy["brand"], "Samsung")
        self.assertIn("Galaxy S24", galaxy["model"])
        self.assertEqual(galaxy["device_type"], "phone")
        self.assertFalse(galaxy["randomized_mac"])
        self.assertEqual(galaxy["confidence"], "high")
        self.assertIn("hostname", galaxy["discovery_sources"])

        # Verify randomized MAC fallback (no mDNS, no hostname)
        priv = by_ip["192.168.1.44"]
        self.assertEqual(priv["brand"], "Private MAC (Mobile/Laptop)")
        self.assertEqual(priv["model"], "Unknown (Randomized MAC)")
        self.assertEqual(priv["device_type"], "mobile")
        self.assertTrue(priv["randomized_mac"])
        self.assertEqual(priv["confidence"], "low")

        # Verify Google Pixel with _googcrossdevice._tcp
        pixel = by_ip["192.168.1.45"]
        self.assertEqual(pixel["brand"], "Google")
        self.assertEqual(pixel["model"], "Pixel 8")
        self.assertEqual(pixel["device_type"], "phone")
        self.assertEqual(pixel["confidence"], "high")
        self.assertIn("mdns_googcrossdevice", pixel["discovery_sources"])

        # Verify run_scan.py CLI table and --json output
        import io
        import run_scan

        with mock.patch.object(scanner, "detect_local_network", return_value=fake_net), mock.patch.object(
            scanner, "discover_network", return_value=net_res
        ):
            buf_table = io.StringIO()
            with mock.patch("sys.stdout", buf_table):
                rc = run_scan.main(["--subnet", "192.168.1.0/24", "--no-local"])
            self.assertEqual(rc, 0)
            table_out = buf_table.getvalue()
            self.assertIn("=== Cameras ===", table_out)
            self.assertIn("=== Mobile Devices on Network ===", table_out)
            self.assertIn("iPhone de Joao", table_out)
            self.assertIn("A2:B4:C6:D8:E0:F2", table_out)

            buf_json = io.StringIO()
            with mock.patch("sys.stdout", buf_json):
                rc_json = run_scan.main(["--subnet", "192.168.1.0/24", "--no-local", "--json"])
            self.assertEqual(rc_json, 0)
            parsed = json.loads(buf_json.getvalue())
            self.assertEqual(set(parsed.keys()), {"cameras", "mobile_devices"})
            self.assertEqual(len(parsed["cameras"]), 1)
            self.assertEqual(len(parsed["mobile_devices"]), 5)

    def test_storage_mobile_devices_persistence_legacy_migration_and_permissions(self) -> None:
        # 1. Legacy cameras.json without mobile_devices key loads cleanly
        self.data_file.parent.mkdir(parents=True, exist_ok=True)
        legacy_payload = {
            "version": 1,
            "last_scan": "2026-12-10T00:00:00Z",
            "cameras": {
                "cam-legacy-1": {
                    "id": "cam-legacy-1",
                    "ip": "192.168.1.50",
                    "name": "Legacy Cam",
                    "vendor": "Hikvision",
                    "stream_url": "rtsp://192.168.1.50:554/stream1",
                }
            },
        }
        self.data_file.write_text(json.dumps(legacy_payload), encoding="utf-8")
        os.chmod(self.data_file, 0o644)

        store = storage.CameraStorage(self.data_file)
        self.assertEqual(store.list_mobile_devices(), [])
        self.assertEqual(store.mobile_device_count(), 0)
        self.assertEqual(store.camera_count(), 1)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file).st_mode), 0o600)

        # 2. Persist mobile devices with normalization, dedup, invalid-entry skip, and XSS-safe string storage
        sample_devices = [
            {
                "id": "mob-192-168-1-42",
                "name": "iPhone de Joao",
                "brand": "Apple",
                "model": "iPhone 15 Pro",
                "device_type": "phone",
                "ip": "192.168.1.42",
                "mac": "a2-b4-c6-d8-e0-f2",
                "randomized_mac": True,
                "discovery_sources": ["mdns_companion", "arp", "arp"],
                "confidence": "high",
                "last_seen": "2026-12-15T09:00:00Z",
            },
            {
                "id": "mob-192-168-1-42",  # duplicate ID should get deduplicated cleanly
                "name": "<script>alert(1)</script> Pad",
                "brand": "",
                "model": "",
                "device_type": "tablet",
                "ip": "192.168.1.43",
                "mac": "06aabbccddee",
                "randomized_mac": True,
                "discovery_sources": ["arp"],
                "confidence": "invalid-conf",
            },
            {},  # empty invalid record must be ignored
        ]
        saved = store.set_mobile_devices(sample_devices, scan_time="2026-12-15T09:30:00Z")
        self.assertEqual(len(saved), 2)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file.parent).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(self.data_file).st_mode), 0o600)

        # Verify normalization details
        self.assertEqual(saved[0]["mac"], "A2:B4:C6:D8:E0:F2")
        self.assertEqual(saved[0]["discovery_sources"], ["mdns_companion", "arp"])
        self.assertEqual(saved[1]["id"], "mob-192-168-1-42-2")
        self.assertEqual(saved[1]["brand"], "Private MAC")
        self.assertEqual(saved[1]["model"], "Unknown")
        self.assertEqual(saved[1]["mac"], "06:AA:BB:CC:DD:EE")
        self.assertEqual(saved[1]["confidence"], "medium")
        for d in saved:
            self.assertEqual(set(d.keys()), EXPECTED_MOBILE_DEVICE_KEYS)

        # Mutating returned copy must not mutate internal store
        saved[0]["name"] = "MUTATED"
        self.assertEqual(store.list_mobile_devices()[0]["name"], "iPhone de Joao")

        # 3. Reload from disk and verify full persistence + legacy camera intact
        reloaded = storage.CameraStorage(self.data_file)
        self.assertEqual(reloaded.camera_count(), 1)
        self.assertEqual(reloaded.mobile_device_count(), 2)
        self.assertEqual(reloaded.list_mobile_devices()[0]["name"], "iPhone de Joao")
        self.assertEqual(reloaded.list_mobile_devices()[1]["name"], "<script>alert(1)</script> Pad")
        self.assertEqual(reloaded.get_last_scan(), "2026-12-15T09:30:00Z")

    def test_rest_api_scan_cameras_and_mobile_devices_endpoints(self) -> None:
        mock_network_result = {
            "cameras": [
                {
                    "id": "cam-192-168-1-78",
                    "ip": "192.168.1.78",
                    "mac": "A4:14:37:11:22:33",
                    "vendor": "Hikvision",
                    "model": "DS-2CD2143",
                    "name": "Driveway Cam",
                    "open_ports": [80, 554],
                    "protocols": ["rtsp", "http"],
                    "rtsp_urls": ["rtsp://192.168.1.78:554/Streaming/Channels/101"],
                    "snapshot_urls": ["http://192.168.1.78/ISAPI/Streaming/channels/101/picture"],
                    "requires_auth": True,
                    "requires_permission": False,
                    "discovery_sources": ["arp", "onvif"],
                    "confidence": "high",
                    "last_seen": "2026-12-15T09:30:00Z",
                }
            ],
            "mobile_devices": [
                {
                    "id": "mob-192-168-1-42",
                    "name": "iPhone de Joao",
                    "brand": "Apple",
                    "model": "iPhone 15 Pro",
                    "device_type": "phone",
                    "ip": "192.168.1.42",
                    "mac": "A2:B4:C6:D8:E0:F2",
                    "randomized_mac": True,
                    "discovery_sources": ["mdns_companion", "arp"],
                    "confidence": "high",
                    "last_seen": "2026-12-15T09:30:00Z",
                },
                {
                    "id": "mob-192-168-1-43",
                    "name": "<img src=x onerror=alert(1)> Galaxy",
                    "brand": "Samsung",
                    "model": "Galaxy S24",
                    "device_type": "phone",
                    "ip": "192.168.1.43",
                    "mac": "A0:82:1F:11:22:33",
                    "randomized_mac": False,
                    "discovery_sources": ["hostname", "oui", "arp"],
                    "confidence": "high",
                    "last_seen": "2026-12-15T09:30:00Z",
                },
            ],
        }

        srv = server.create_server(
            host="127.0.0.1",
            port=0,
            data_file=self.data_file,
            discover_fn=lambda subnet=None, timeout=1.0: mock_network_result,
            quiet=True,
            start_enabled=False,
        )
        port = srv.server_address[1]
        t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t.start()
        try:
            # Before scan: empty lists and expected keys
            status, _, raw = _http_request(port, "GET", "/api/cameras")
            self.assertEqual(status, 200)
            pre_cams = json.loads(raw)
            self.assertEqual(set(pre_cams.keys()), {"cameras", "mobile_devices", "scanning", "last_scan"})
            self.assertEqual(pre_cams["cameras"], [])
            self.assertEqual(pre_cams["mobile_devices"], [])

            status, _, raw = _http_request(port, "GET", "/api/mobile-devices")
            self.assertEqual(status, 200)
            pre_mob = json.loads(raw)
            self.assertEqual(set(pre_mob.keys()), {"mobile_devices", "count", "scanning", "last_scan"})
            self.assertEqual(pre_mob["count"], 0)
            self.assertEqual(pre_mob["mobile_devices"], [])

            # POST /api/scan discovers both cameras and mobile devices
            status, _, raw = _http_request(port, "POST", "/api/scan", {"timeout": 1.0})
            self.assertEqual(status, 200)
            scan_res = json.loads(raw)
            self.assertFalse(scan_res["scanning"])
            self.assertIsNotNone(scan_res["last_scan"])
            self.assertEqual(scan_res["discovered_count"], 1)
            self.assertEqual(scan_res["mobile_discovered_count"], 2)
            self.assertEqual(len(scan_res["cameras"]), 1)
            self.assertEqual(len(scan_res["mobile_devices"]), 2)
            self.assertEqual(set(scan_res["cameras"][0].keys()), EXPECTED_API_CAMERA_KEYS)
            for dev in scan_res["mobile_devices"]:
                self.assertEqual(set(dev.keys()), EXPECTED_MOBILE_DEVICE_KEYS)

            # GET /api/cameras keeps all existing keys + includes mobile_devices
            status, _, raw = _http_request(port, "GET", "/api/cameras")
            self.assertEqual(status, 200)
            post_cams = json.loads(raw)
            self.assertEqual(set(post_cams.keys()), {"cameras", "mobile_devices", "scanning", "last_scan"})
            self.assertEqual(len(post_cams["cameras"]), 1)
            self.assertEqual(len(post_cams["mobile_devices"]), 2)
            self.assertEqual(post_cams["mobile_devices"][0]["brand"], "Apple")

            # GET /api/mobile-devices returns exact schema and count
            status, _, raw = _http_request(port, "GET", "/api/mobile-devices")
            self.assertEqual(status, 200)
            post_mob = json.loads(raw)
            self.assertEqual(post_mob["count"], 2)
            self.assertEqual(len(post_mob["mobile_devices"]), 2)
            self.assertFalse(post_mob["scanning"])
            self.assertEqual(post_mob["last_scan"], scan_res["last_scan"])

            # GET /api/health reports mobile_device_count
            status, _, raw = _http_request(port, "GET", "/api/health")
            self.assertEqual(status, 200)
            health = json.loads(raw)
            self.assertEqual(health["camera_count"], 1)
            self.assertEqual(health["mobile_device_count"], 2)
        finally:
            srv.shutdown()
            srv.close_all()
            t.join(timeout=3.0)

        # Backwards-compat: legacy list-returning discover_fn still works cleanly
        legacy_file = Path(self._tmpdir.name) / "data2" / "cameras.json"
        srv2 = server.create_server(
            host="127.0.0.1",
            port=0,
            data_file=legacy_file,
            discover_fn=lambda subnet=None, timeout=1.0: mock_network_result["cameras"],
            quiet=True,
            start_enabled=False,
        )
        port2 = srv2.server_address[1]
        t2 = threading.Thread(target=srv2.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        t2.start()
        try:
            status, _, raw = _http_request(port2, "POST", "/api/scan", {"timeout": 1.0})
            self.assertEqual(status, 200)
            res2 = json.loads(raw)
            self.assertEqual(len(res2["cameras"]), 1)
            self.assertEqual(res2["mobile_devices"], [])
            self.assertEqual(res2["mobile_discovered_count"], 0)
        finally:
            srv2.shutdown()
            srv2.close_all()
            t2.join(timeout=3.0)

    def test_mobile_ui_ids_xss_safety_stdlib_and_syntax(self) -> None:
        import ast
        import re

        html = (CAM_DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        css = (CAM_DASHBOARD_DIR / "static" / "styles.css").read_text(encoding="utf-8")
        js = (CAM_DASHBOARD_DIR / "static" / "app.js").read_text(encoding="utf-8")

        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        js_qs = set(re.findall(r'\bqs\("([^"]+)"\)', js))

        required_mobile_ids = {
            "stat-mobile",
            "count-mobile",
            "mobile-devices-section",
            "mobile-section-toggle",
            "mobile-section-count",
            "mobile-toggle-label",
            "mobile-section-body",
            "mobile-empty-state",
            "mobile-empty-text",
            "mobile-no-match",
            "mobile-table-wrap",
            "mobile-devices-tbody",
        }
        self.assertTrue(
            required_mobile_ids.issubset(html_ids),
            f"Missing mobile HTML IDs: {required_mobile_ids - html_ids}",
        )
        self.assertTrue(
            required_mobile_ids.issubset(js_qs),
            f"Missing mobile JS qs() bindings: {required_mobile_ids - js_qs}",
        )
        self.assertEqual(sorted(js_qs - html_ids), [])

        # Zero external CDN deps
        self.assertNotRegex(html, _EXTERNAL_RESOURCE_RE)
        self.assertNotRegex(css, r"@import\s+|https?://")

        # Verify renderMobileDevices uses .textContent and NEVER innerHTML/outerHTML/insertAdjacentHTML
        m_fn = re.search(
            r"function renderMobileDevices\(\)\s*\{.*?\n  \}\n",
            js,
            re.DOTALL,
        )
        self.assertIsNotNone(m_fn, "renderMobileDevices() function not found in app.js")
        assert m_fn is not None
        fn_body = m_fn.group(0)
        for unsafe_sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write"):
            self.assertNotIn(unsafe_sink, fn_body, f"Unsafe DOM sink {unsafe_sink} in renderMobileDevices()")
        self.assertIn("nameText.textContent", fn_body)
        self.assertIn("brandSpan.textContent", fn_body)
        self.assertIn("modelSpan.textContent", fn_body)
        self.assertIn("ipSpan.textContent", fn_body)
        self.assertIn("macSpan.textContent", fn_body)
        self.assertIn("chip.textContent", fn_body)

        # Pure Python 3 stdlib check across all top-level modules (with guarded optional AI imports)
        local_mods = {p.stem for p in CAM_DASHBOARD_DIR.glob("*.py")}
        for py_path in sorted(CAM_DASHBOARD_DIR.glob("*.py")):
            _assert_stdlib_or_guarded_optional_imports(self, py_path, local_mods)


def _invoke_vercel_handler(
    handler_cls: type[BaseHTTPRequestHandler],
    method: str,
    path: str,
    body: bytes = b"",
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Invoke a BaseHTTPRequestHandler subclass completely in-process (zero sockets)."""
    import io

    req_headers = {"Host": "camguard.vercel.app"}
    if headers:
        req_headers.update(headers)
    if body:
        req_headers.setdefault("Content-Length", str(len(body)))

    raw_req = f"{method} {path} HTTP/1.1\r\n".encode("ascii")
    for k, v in req_headers.items():
        raw_req += f"{k}: {v}\r\n".encode("ascii")
    raw_req += b"\r\n" + body

    rfile = io.BytesIO(raw_req)
    wfile = io.BytesIO()

    class _FakeSocket:
        def makefile(self, mode: str, *args: object, **kwargs: object) -> io.BytesIO:
            return rfile if "r" in mode else wfile

        def sendall(self, data: bytes) -> None:
            wfile.write(data)

        def close(self) -> None:
            return

    handler_cls(_FakeSocket(), ("127.0.0.1", 0), None)  # type: ignore[arg-type]
    raw_resp = wfile.getvalue()
    head_bytes, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            hk, hv = line.split(":", 1)
            resp_headers[hk.strip().lower()] = hv.strip()
    return status_code, resp_headers, resp_body


class TestVercelCloudModeAndSSRF(unittest.TestCase):
    """Tests for Vercel Cloud Mode serverless API (api/index.py), SSRF defenses, and GitHub readiness."""

    @classmethod
    def setUpClass(cls) -> None:
        import importlib.util

        api_path = CAM_DASHBOARD_DIR / "api" / "index.py"
        spec = importlib.util.spec_from_file_location("camguard_vercel_api_index", api_path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        cls.cloud_api = mod

    def test_cloud_api_health_public_cameras_and_501_scan(self) -> None:
        h_cls = self.cloud_api.handler

        # 1. GET /api/health -> Cloud Mode payload + security & CORS headers
        status, hdrs, body = _invoke_vercel_handler(h_cls, "GET", "/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertEqual(hdrs.get("x-frame-options"), "SAMEORIGIN")
        self.assertEqual(hdrs.get("referrer-policy"), "no-referrer")
        self.assertEqual(hdrs.get("access-control-allow-origin"), "*")
        health = json.loads(body)
        self.assertEqual(health["status"], "ok")
        self.assertEqual(health["mode"], "cloud")
        self.assertFalse(health["ffmpeg"])
        self.assertEqual(health["camera_count"], 0)
        self.assertEqual(health["mobile_device_count"], 0)

        # 2. GET /api/public-cameras?featured=1 -> 4 curated live streams
        status, hdrs, body = _invoke_vercel_handler(h_cls, "GET", "/api/public-cameras?featured=1")
        self.assertEqual(status, 200)
        self.assertIn("max-age=", hdrs.get("cache-control", ""))
        featured = json.loads(body)
        self.assertTrue(featured["featured"])
        self.assertEqual(len(featured["cameras"]), 4)
        self.assertEqual(featured["total"], 4)
        self.assertEqual(
            [c["id"] for c in featured["cameras"]],
            list(self.cloud_api.FEATURED_CLOUD_CAMERA_IDS),
        )

        # 3. GET /api/public-cameras?q=London&live_only=1&live_apis=0&limit=10
        status, hdrs, body = _invoke_vercel_handler(
            h_cls, "GET", "/api/public-cameras?q=London&live_only=1&live_apis=0&limit=10"
        )
        self.assertEqual(status, 200)
        self.assertIn("max-age=", hdrs.get("cache-control", ""))
        pub = json.loads(body)
        self.assertGreater(len(pub["cameras"]), 0)
        self.assertLessEqual(len(pub["cameras"]), 10)
        for cam in pub["cameras"]:
            self.assertIn(cam.get("stream_type"), ("hls", "mjpeg", "video"))

        # 4. GET /api/cameras and /api/mobile-devices -> graceful empty Cloud Mode responses
        status, _, body = _invoke_vercel_handler(h_cls, "GET", "/api/cameras")
        self.assertEqual(status, 200)
        cams_res = json.loads(body)
        self.assertEqual(cams_res["mode"], "cloud")
        self.assertEqual(cams_res["cameras"], [])
        self.assertEqual(cams_res["mobile_devices"], [])
        self.assertFalse(cams_res["scanning"])
        self.assertIsNone(cams_res["last_scan"])

        status, _, body = _invoke_vercel_handler(h_cls, "GET", "/api/mobile-devices")
        self.assertEqual(status, 200)
        mob_res = json.loads(body)
        self.assertEqual(mob_res["mode"], "cloud")
        self.assertEqual(mob_res["mobile_devices"], [])
        self.assertEqual(mob_res["count"], 0)

        # 5. POST /api/scan -> HTTP 501 cloud_mode guidance
        status, _, body = _invoke_vercel_handler(h_cls, "POST", "/api/scan", b"{}")
        self.assertEqual(status, 501)
        scan_err = json.loads(body)
        self.assertEqual(scan_err["error"], "cloud_mode")
        self.assertIn("./start.sh", scan_err["message"])
        self.assertIn("Public Cams", scan_err["message"])

        # 6. POST /api/cameras and DELETE /api/cameras/cam-1 -> 501 cloud_mode; OPTIONS -> 204; unknown -> 404
        status, _, body = _invoke_vercel_handler(h_cls, "POST", "/api/cameras", b"{}")
        self.assertEqual(status, 501)
        self.assertEqual(json.loads(body)["error"], "cloud_mode")

        status, _, body = _invoke_vercel_handler(h_cls, "DELETE", "/api/cameras/cam-1")
        self.assertEqual(status, 501)
        self.assertEqual(json.loads(body)["error"], "cloud_mode")

        status, hdrs, _ = _invoke_vercel_handler(h_cls, "OPTIONS", "/api/health")
        self.assertEqual(status, 204)
        self.assertEqual(hdrs.get("access-control-allow-origin"), "*")

        status, _, body = _invoke_vercel_handler(h_cls, "GET", "/api/does-not-exist")
        self.assertEqual(status, 404)
        self.assertEqual(json.loads(body)["error"], "not_found")

    def test_proxy_image_ssrf_blocks_private_loopback_metadata_and_schemes(self) -> None:
        from urllib.parse import quote

        h_cls = self.cloud_api.handler

        forbidden_urls = [
            "http://127.0.0.1/snap.jpg",
            "https://127.0.0.1:8443/snap.jpg",
            "http://127.1/snap.jpg",
            "http://2130706433/snap.jpg",
            "http://0x7f000001/snap.jpg",
            "http://0177.0.0.1/snap.jpg",
            "http://0.0.0.0/snap.jpg",
            "http://localhost/snap.jpg",
            "http://LOCALHOST./snap.jpg",
            "http://api.localhost/snap.jpg",
            "http://printer.local/snap.jpg",
            "http://10.0.0.1/snap.jpg",
            "http://172.16.0.1/snap.jpg",
            "http://192.168.1.1/snap.jpg",
            "http://169.254.169.254/latest/meta-data/",
            "http://metadata.google.internal/computeMetadata/v1/",
            "http://100.100.100.200/latest/meta-data/",
            "http://[::1]/snap.jpg",
            "http://[::]/snap.jpg",
            "http://[::ffff:127.0.0.1]/snap.jpg",
            "http://[::ffff:169.254.169.254]/latest/meta-data/",
            "http://[fe80::1]/snap.jpg",
            "http://[fc00::1]/snap.jpg",
            "http://[fd00:ec2::254]/latest/meta-data/",
            "http://93.184.216.34:22/snap.jpg",
        ]

        bad_request_urls = [
            "",
            "file:///etc/passwd",
            "ftp://example.com/cam.jpg",
            "gopher://127.0.0.1:6379/_INFO",
            "javascript:alert(1)",
            "data:image/jpeg;base64,/9j/4AAQ",
            "//127.0.0.1/snap.jpg",
            "http://user:pass@93.184.216.34/snap.jpg",
            "http://93.184.216.34@127.0.0.1/snap.jpg",
            "http://93.184.216.34/a\r\nX-Injected: 1",
        ]

        # Ensure ZERO outbound HTTP/HTTPS connections are ever created for blocked URLs
        with (
            mock.patch.object(http.client, "HTTPConnection", side_effect=AssertionError("Must not connect")) as _,
            mock.patch.object(self.cloud_api, "_PinnedHTTPSConnection", side_effect=AssertionError("Must not connect")) as _,
        ):
            for bad_url in forbidden_urls:
                status, _, body = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote(bad_url, safe='')}"
                )
                self.assertEqual(status, 403, f"Expected 403 for SSRF target {bad_url!r}, got {status}: {body!r}")
                payload = json.loads(body)
                self.assertIn(payload["error"], ("blocked_host", "blocked_ip", "blocked_port"))

            for bad_url in bad_request_urls:
                status, _, body = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote(bad_url, safe='')}"
                )
                self.assertEqual(status, 400, f"Expected 400 for invalid URL {bad_url!r}, got {status}: {body!r}")

            # DNS resolving to private IP or mixed [public, loopback] must be rejected with 403
            mixed_dns = [
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 80)),
                (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", 80)),
            ]
            with mock.patch.object(socket, "getaddrinfo", return_value=mixed_dns):
                status, _, body = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote('http://rebind.example.com/cam.jpg', safe='')}"
                )
                self.assertEqual(status, 403)
                self.assertEqual(json.loads(body)["error"], "blocked_ip")

    def test_proxy_image_redirects_content_types_size_limit_and_pinned_public_fetch(self) -> None:
        from urllib.parse import quote

        h_cls = self.cloud_api.handler
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]
        sample_jpeg = camera_manager.generate_synthetic_jpeg(0)

        class _FakeResp:
            def __init__(self, status: int, headers: dict[str, str], payload: bytes) -> None:
                self.status = status
                self._headers = {k.lower(): v for k, v in headers.items()}
                self._payload = payload
                self._offset = 0

            def getheader(self, name: str, default: str | None = None) -> str | None:
                return self._headers.get(name.lower(), default)

            def read(self, amt: int = -1) -> bytes:
                if amt < 0:
                    out = self._payload[self._offset :]
                    self._offset = len(self._payload)
                    return out
                out = self._payload[self._offset : self._offset + amt]
                self._offset += len(out)
                return out

        def _make_conn_factory(responses: list[_FakeResp], calls: list[dict[str, object]]):
            idx = {"n": 0}

            class _FakeConn:
                def __init__(self, *args: object, **kwargs: object) -> None:
                    self._init_args = args
                    self._init_kwargs = kwargs

                def request(self, method: str, target: str, headers: dict[str, str] | None = None) -> None:
                    calls.append(
                        {
                            "args": self._init_args,
                            "kwargs": self._init_kwargs,
                            "method": method,
                            "target": target,
                            "headers": dict(headers or {}),
                        }
                    )

                def getresponse(self) -> _FakeResp:
                    r = responses[min(idx["n"], len(responses) - 1)]
                    idx["n"] += 1
                    return r

                def close(self) -> None:
                    return

            return _FakeConn

        # 1. Unsafe redirects (loopback, metadata, protocol-relative private IP, file://) must be blocked BEFORE second connect
        unsafe_redirects = [
            ("http://127.0.0.1/secret.jpg", 403),
            ("http://169.254.169.254/latest/meta-data/", 403),
            ("http://localhost:8080/admin", 403),
            ("//192.168.1.1/snap.jpg", 403),
            ("file:///etc/passwd", 400),
        ]
        for location, exp_status in unsafe_redirects:
            calls: list[dict[str, object]] = []
            factory = _make_conn_factory([_FakeResp(302, {"Location": location}, b"")], calls)
            with (
                mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
                mock.patch.object(self.cloud_api, "_PinnedHTTPSConnection", factory),
                mock.patch.object(http.client, "HTTPConnection", factory),
            ):
                status, _, _ = _invoke_vercel_handler(
                    h_cls,
                    "GET",
                    f"/api/proxy-image?url={quote('https://public-cam.example.com/live.jpg', safe='')}",
                )
            self.assertEqual(status, exp_status, f"Redirect to {location!r} should return {exp_status}, got {status}")
            self.assertEqual(len(calls), 1, f"Must not open second connection for unsafe redirect {location!r}")

        # 2. Disallowed Content-Types (text/html, image/svg+xml, application/json) -> 403
        for bad_ctype in ("text/html; charset=utf-8", "image/svg+xml", "application/json"):
            calls = []
            factory = _make_conn_factory([_FakeResp(200, {"Content-Type": bad_ctype}, b"<svg/>")], calls)
            with (
                mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
                mock.patch.object(self.cloud_api, "_PinnedHTTPSConnection", factory),
            ):
                status, _, body = _invoke_vercel_handler(
                    h_cls,
                    "GET",
                    f"/api/proxy-image?url={quote('https://public-cam.example.com/bad', safe='')}",
                )
            self.assertEqual(status, 403, f"Content-Type {bad_ctype!r} must be rejected")
            self.assertEqual(json.loads(body)["error"], "disallowed_content_type")

        # 3. Oversize response (> 5 MB) -> 413 payload_too_large
        oversize_payload = b"\xff\xd8" + (b"\x00" * (self.cloud_api.MAX_PROXY_BYTES + 1024))
        calls = []
        factory = _make_conn_factory([_FakeResp(200, {"Content-Type": "image/jpeg"}, oversize_payload)], calls)
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
            mock.patch.object(self.cloud_api, "_PinnedHTTPSConnection", factory),
        ):
            status, _, body = _invoke_vercel_handler(
                h_cls,
                "GET",
                f"/api/proxy-image?url={quote('https://public-cam.example.com/huge.jpg', safe='')}",
            )
        self.assertEqual(status, 413)
        self.assertEqual(json.loads(body)["error"], "payload_too_large")

        # 4. Valid public JPEG fetch -> 200, pinned to resolved IP 93.184.216.34, sandbox CSP + nosniff
        calls = []
        factory = _make_conn_factory(
            [_FakeResp(200, {"Content-Type": "image/jpeg", "Content-Length": str(len(sample_jpeg))}, sample_jpeg)],
            calls,
        )
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
            mock.patch.object(self.cloud_api, "_PinnedHTTPSConnection", factory),
        ):
            status, hdrs, body = _invoke_vercel_handler(
                h_cls,
                "GET",
                f"/api/proxy-image?url={quote('https://public-cam.example.com/cam.jpg', safe='')}",
            )
        self.assertEqual(status, 200)
        self.assertEqual(body, sample_jpeg)
        self.assertEqual(hdrs.get("content-type"), "image/jpeg")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertIn("sandbox", hdrs.get("content-security-policy", ""))
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]["kwargs"].get("resolved_ip"), "93.184.216.34")
        self.assertEqual(calls[0]["kwargs"].get("sni_hostname"), "public-cam.example.com")
        self.assertEqual(calls[0]["headers"].get("Host"), "public-cam.example.com")

    def test_vercel_config_github_safety_cloud_ui_and_stdlib_all_py(self) -> None:
        import ast
        import py_compile
        import re

        # 1. vercel.json routing & function config
        vercel_cfg = json.loads((CAM_DASHBOARD_DIR / "vercel.json").read_text(encoding="utf-8"))
        rewrites = {(r["source"], r["destination"]) for r in vercel_cfg.get("rewrites", [])}
        self.assertIn(("/api/(.*)", "/api/index.py?__route=/api/$1"), rewrites)
        self.assertIn(("/static/(.*)", "/api/index.py?__route=/static/$1"), rewrites)
        self.assertIn(("/", "/api/index.py?__route=/"), rewrites)
        fn_cfg = vercel_cfg.get("functions", {}).get("api/index.py", {})
        self.assertGreaterEqual(fn_cfg.get("maxDuration", 0), 10)
        include_files = str(fn_cfg.get("includeFiles", ""))
        self.assertIn("public_cameras.py", include_files)
        self.assertIn("public_catalog_engine.py", include_files)
        self.assertIn("file_utils.py", include_files)
        self.assertIn("static/**", include_files)
        self.assertNotIn("public/models", include_files, "vercel.json must NOT bundle public/models/** into api/index.py")
        self.assertNotIn("models/**", include_files, "vercel.json must NOT bundle models/** into api/index.py")

        # 2. requirements.txt has zero third-party packages
        req_lines = [
            ln.strip()
            for ln in (CAM_DASHBOARD_DIR / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        ]
        self.assertEqual(req_lines, [], f"Expected pure-stdlib empty requirements.txt, got: {req_lines}")

        # 3. .gitignore covers all sensitive runtime & Vercel artifacts
        gitignore_lines = {
            ln.strip()
            for ln in (CAM_DASHBOARD_DIR / ".gitignore").read_text(encoding="utf-8").splitlines()
            if ln.strip() and not ln.strip().startswith("#")
        }
        for required_entry in ("data/", ".vercel/", ".env", ".env.*", "__pycache__/", ".venv/", ".DS_Store"):
            self.assertIn(required_entry, gitignore_lines, f"Missing .gitignore rule: {required_entry}")

        # 4. Cloud Mode UI IDs, localStorage persistence, zero external CDN URLs
        html = (CAM_DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        css = (CAM_DASHBOARD_DIR / "static" / "styles.css").read_text(encoding="utf-8")
        js = (CAM_DASHBOARD_DIR / "static" / "app.js").read_text(encoding="utf-8")

        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        js_qs = set(re.findall(r'\bqs\("([^"]+)"\)', js))
        required_cloud_ids = {
            "cloud-mode-badge",
            "cloud-info-banner",
            "btn-cloud-browse",
            "btn-cloud-banner-dismiss",
            "btn-empty-seed",
            "focus-video",
        }
        self.assertTrue(required_cloud_ids.issubset(html_ids), f"Missing Cloud HTML IDs: {required_cloud_ids - html_ids}")
        self.assertTrue(required_cloud_ids.issubset(js_qs), f"Missing Cloud JS qs() IDs: {required_cloud_ids - js_qs}")
        self.assertEqual(sorted(js_qs - html_ids), [])
        self.assertIn("camguard_cloud_cameras_v1", js)
        self.assertNotRegex(html, _EXTERNAL_RESOURCE_RE)
        self.assertNotRegex(css, r"@import\s+|https?://")
        self.assertNotRegex(js, r"https?://(?:cdn|unpkg|cdnjs|jsdelivr)")

        # 5. Pure Python 3 stdlib & py_compile check across ALL .py files including api/index.py
        local_mods = {p.stem for p in CAM_DASHBOARD_DIR.glob("*.py")}
        py_files = sorted(list(CAM_DASHBOARD_DIR.glob("*.py")) + list((CAM_DASHBOARD_DIR / "api").glob("*.py")))
        self.assertTrue(any(p.name == "index.py" and p.parent.name == "api" for p in py_files))
        for py_path in py_files:
            py_compile.compile(str(py_path), doraise=True)
            _assert_stdlib_or_guarded_optional_imports(self, py_path, local_mods)


class _InProcessDashboardServer:
    """Lightweight in-process stand-in for CamDashboardServer to invoke CamDashboardRequestHandler with zero sockets."""

    def __init__(
        self,
        *,
        data_file: Path,
        catalog_engine: public_catalog_engine.PublicCatalogEngine,
        public_search_fn: object = None,
        models_dir: Path | None = None,
        public_models_dir: Path | None = None,
        analytics_storage_obj: analytics_storage.AnalyticsStorage | None = None,
        analytics_manager_obj: traffic_analytics.AnalyticsManager | None = None,
    ) -> None:
        self.storage = storage.CameraStorage(data_file=data_file)
        self.camera_manager = camera_manager.CameraManager(storage=self.storage)
        self.static_dir = (CAM_DASHBOARD_DIR / "static").resolve()
        self.models_dir = (
            Path(models_dir).resolve()
            if models_dir is not None
            else (data_file.parent / "models").resolve()
        )
        self.public_models_dir = (
            Path(public_models_dir).resolve()
            if public_models_dir is not None
            else (self.models_dir.parent / "public" / "models").resolve()
        )
        self.discover_fn = lambda subnet=None, timeout=1.0: {"cameras": [], "mobile_devices": []}
        self.public_search_fn = public_search_fn or server._default_search_public_cameras
        self.catalog_engine = catalog_engine
        self.analytics_storage = (
            analytics_storage_obj
            if analytics_storage_obj is not None
            else analytics_storage.AnalyticsStorage(db_file=data_file.parent / "analytics.db")
        )
        self.analytics_manager = (
            analytics_manager_obj
            if analytics_manager_obj is not None
            else traffic_analytics.AnalyticsManager(
                camera_manager=self.camera_manager,
                storage=self.analytics_storage,
                models_dir=self.models_dir,
            )
        )
        self.quiet = True
        self.is_scanning = False

    def close(self) -> None:
        self.analytics_manager.stop_all()
        self.analytics_storage.close()
        self.camera_manager.shutdown()


def _invoke_server_handler(
    srv_obj: _InProcessDashboardServer,
    method: str,
    path: str,
    body: dict | None = None,
) -> tuple[int, dict[str, str], bytes]:
    """Invoke server.CamDashboardRequestHandler completely in-process (zero sockets)."""
    import io

    payload = b""
    req_headers: dict[str, str] = {"Host": "127.0.0.1:8787", "Accept": "application/json"}
    if body is not None:
        payload = json.dumps(body).encode("utf-8")
        req_headers["Content-Type"] = "application/json"
        req_headers["Content-Length"] = str(len(payload))

    raw_req = f"{method} {path} HTTP/1.1\r\n".encode("ascii")
    for k, v in req_headers.items():
        raw_req += f"{k}: {v}\r\n".encode("ascii")
    raw_req += b"\r\n" + payload

    rfile = io.BytesIO(raw_req)
    wfile = io.BytesIO()

    class _FakeSocket:
        def makefile(self, mode: str, *args: object, **kwargs: object) -> io.BytesIO:
            return rfile if "r" in mode else wfile

        def sendall(self, data: bytes) -> None:
            wfile.write(data)

        def close(self) -> None:
            return

    server.CamDashboardRequestHandler(_FakeSocket(), ("127.0.0.1", 0), srv_obj)  # type: ignore[arg-type]
    raw_resp = wfile.getvalue()
    head_bytes, _, resp_body = raw_resp.partition(b"\r\n\r\n")
    lines = head_bytes.decode("iso-8859-1").split("\r\n")
    status_code = int(lines[0].split(" ", 2)[1])
    resp_headers: dict[str, str] = {}
    for line in lines[1:]:
        if ":" in line:
            hk, hv = line.split(":", 1)
            resp_headers[hk.strip().lower()] = hv.strip()
    return status_code, resp_headers, resp_body


class TestCatalogEngineAndFeedCategories(unittest.TestCase):
    """Focused tests for PublicCatalogEngine, 4 feed categories, search upgrades, refresh APIs, and auto-disable."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmpdir.name) / "data"
        self.data_file = self.data_dir / "cameras.json"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_classify_feed_category_all_four_categories(self) -> None:
        classify = public_catalog_engine.classify_feed_category

        # 1. live_on: healthy continuous streams
        self.assertEqual(
            classify({"stream_type": "hls", "transmitting": True, "recent_checks": [True, True], "latency_ms": 180.0}),
            "live_on",
        )
        self.assertEqual(classify({"stream_type": "mjpeg", "transmitting": True}), "live_on")
        self.assertEqual(classify({"stream_type": "rtsp", "transmitting": True}), "live_on")

        # 2. live_intermittent: rolling video clips, explicit flag, mixed checks, failures, or high latency
        self.assertEqual(classify({"stream_type": "video", "transmitting": True}), "live_intermittent")
        self.assertEqual(
            classify({"stream_type": "hls", "transmitting": True, "intermittent": True}),
            "live_intermittent",
        )
        self.assertEqual(
            classify({"stream_type": "hls", "transmitting": True, "recent_checks": [True, False, True]}),
            "live_intermittent",
        )
        self.assertEqual(
            classify({"stream_type": "mjpeg", "transmitting": True, "consecutive_failures": 1}),
            "live_intermittent",
        )
        self.assertEqual(
            classify({"stream_type": "hls", "transmitting": True, "latency_ms": 2800.0}),
            "live_intermittent",
        )

        # 3. static_refresh: transmitting snapshot feeds
        self.assertEqual(classify({"stream_type": "snapshot", "transmitting": True}), "static_refresh")

        # 4. offline_disabled: disabled, non-transmitting, or dashboard auto-disabled state
        self.assertEqual(classify({"stream_type": "hls", "disabled": True}), "offline_disabled")
        self.assertEqual(classify({"stream_type": "mjpeg", "transmitting": False}), "offline_disabled")
        self.assertEqual(classify({"stream_type": "snapshot", "state": "disabled"}), "offline_disabled")
        self.assertEqual(
            classify({"stream_type": "hls", "disabled_reason": "not_transmitting"}),
            "offline_disabled",
        )

        # storage.infer_feed_category aligns with all 4 canonical categories
        self.assertEqual(storage.infer_feed_category("hls", transmitting=True), "live_on")
        self.assertEqual(storage.infer_feed_category("video", transmitting=True), "live_intermittent")
        self.assertEqual(storage.infer_feed_category("hls", transmitting=True, consecutive_failures=1), "live_intermittent")
        self.assertEqual(storage.infer_feed_category("snapshot", transmitting=True), "static_refresh")
        self.assertEqual(storage.infer_feed_category("hls", transmitting=False), "offline_disabled")
        self.assertEqual(storage.infer_feed_category("hls", disabled=True), "offline_disabled")

    def test_catalog_engine_background_discovery_health_perms_and_3day_prune(self) -> None:
        from datetime import datetime, timedelta, timezone

        discovered_batch = [
            {
                "id": "pub-eng-hls-ok",
                "name": "Lisbon Harbor Live",
                "city": "Lisbon",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "OpenPort",
                "stream_url": "https://cam.example.org/lisbon/index.m3u8",
                "snapshot_url": "https://cam.example.org/lisbon/thumb.jpg",
                "stream_type": "hls",
            },
            {
                "id": "pub-eng-hls-flaky",
                "name": "Porto Bridge Live",
                "city": "Porto",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "OpenPort",
                "stream_url": "https://cam.example.org/porto/index.m3u8",
                "snapshot_url": "https://cam.example.org/porto/thumb.jpg",
                "stream_type": "hls",
            },
            {
                "id": "pub-eng-snap-down",
                "name": "Faro Coast Snap",
                "city": "Faro",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "CoastCam",
                "stream_url": "https://cam.example.org/faro/snap.jpg",
                "snapshot_url": "https://cam.example.org/faro/snap.jpg",
                "stream_type": "snapshot",
            },
        ]

        probe_outcomes: dict[str, tuple[bool, float | None, str]] = {
            "pub-eng-hls-ok": (True, 140.0, "ok"),
            "pub-eng-hls-flaky": (False, 520.0, "http_503"),
            "pub-eng-snap-down": (False, 800.0, "http_502"),
        }

        engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: list(discovered_batch),
            probe_fn=lambda cam: probe_outcomes.get(cam["id"], (True, 100.0, "ok")),
            max_workers=4,
        )

        # 1. Background discovery adds cameras and disables non-transmitting ones
        start_st = engine.start_background_refresh(verify_sample=10, discover_apis=True)
        self.assertIn("running", start_st)
        final_st = engine.wait_for_refresh(timeout=10.0)
        self.assertFalse(final_st["running"])
        self.assertEqual(final_st["stage"], "done")
        self.assertEqual(final_st["added"], 3)
        self.assertEqual(final_st["checked"], 3)
        self.assertEqual(final_st["disabled"], 2)
        self.assertEqual(final_st["catalog_total"], 3)
        self.assertIsNone(final_st["last_error"])

        ok_cam = engine.get_camera("pub-eng-hls-ok")
        flaky_cam = engine.get_camera("pub-eng-hls-flaky")
        down_cam = engine.get_camera("pub-eng-snap-down")
        assert ok_cam is not None and flaky_cam is not None and down_cam is not None

        self.assertTrue(ok_cam["transmitting"])
        self.assertFalse(ok_cam["disabled"])
        self.assertEqual(ok_cam["feed_category"], "live_on")

        self.assertFalse(flaky_cam["transmitting"])
        self.assertTrue(flaky_cam["disabled"])
        self.assertEqual(flaky_cam["feed_category"], "offline_disabled")
        self.assertIsNotNone(flaky_cam["first_failed_at"])

        # 2. Verify 0o700 dir and 0o600 catalog file permissions
        self.assertTrue(engine.catalog_file.is_file())
        self.assertEqual(stat.S_IMODE(os.stat(self.data_dir).st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(os.stat(engine.catalog_file).st_mode), 0o600)

        # 3. Recovering flaky HLS camera becomes transmitting + live_intermittent (mixed recent_checks)
        probe_outcomes["pub-eng-hls-flaky"] = (True, 220.0, "ok")
        st2 = engine.run_refresh_sync(verify_sample=10, discover_apis=True)
        self.assertEqual(st2["added"], 0, "Re-discovery must not duplicate existing cameras")
        recovered = engine.get_camera("pub-eng-hls-flaky")
        assert recovered is not None
        self.assertTrue(recovered["transmitting"])
        self.assertFalse(recovered["disabled"])
        self.assertIsNone(recovered["first_failed_at"])
        self.assertEqual(recovered["consecutive_failures"], 0)
        self.assertEqual(recovered["feed_category"], "live_intermittent")

        # 4. Exact 3-day auto-prune boundary: 71h kept disabled vs 73h pruned
        now_dt = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
        t_71h_ago = now_dt - timedelta(hours=71)
        t_73h_ago = now_dt - timedelta(hours=73)

        engine.upsert_camera(
            {
                "id": "pub-eng-down-71h",
                "name": "Kept 71h Down",
                "stream_url": "https://cam.example.org/down71.jpg",
                "stream_type": "snapshot",
            },
            save=False,
        )
        engine.upsert_camera(
            {
                "id": "pub-eng-down-73h",
                "name": "Pruned 73h Down",
                "stream_url": "https://cam.example.org/down73.jpg",
                "stream_type": "snapshot",
            },
            save=False,
        )
        engine.record_probe_result("pub-eng-down-71h", False, now=t_71h_ago, save=False)
        engine.record_probe_result("pub-eng-down-73h", False, now=t_73h_ago, save=True)

        pruned_ids = engine.prune_stale_cameras(now=now_dt, max_down_days=3.0)
        self.assertIn("pub-eng-down-73h", pruned_ids)
        self.assertNotIn("pub-eng-down-71h", pruned_ids)
        self.assertIsNone(engine.get_camera("pub-eng-down-73h"))
        kept_71 = engine.get_camera("pub-eng-down-71h")
        self.assertIsNotNone(kept_71)
        assert kept_71 is not None
        self.assertTrue(kept_71["disabled"])
        self.assertEqual(kept_71["feed_category"], "offline_disabled")

        # Reload from disk confirms pruned camera is gone and kept camera persists with 0600 perms
        reloaded = public_catalog_engine.PublicCatalogEngine(data_dir=self.data_dir)
        self.assertIsNone(reloaded.get_camera("pub-eng-down-73h"))
        self.assertIsNotNone(reloaded.get_camera("pub-eng-down-71h"))
        self.assertEqual(stat.S_IMODE(os.stat(reloaded.catalog_file).st_mode), 0o600)

    def test_improved_search_feed_category_filter_hides_disabled_and_counts(self) -> None:
        # Overlay one curated Lisbon camera as offline_disabled + add custom multi-category extra cameras
        extra = [
            {
                "id": "pub-pt-lisbon-senhora-monte",
                "name": "Lisbon — Miradouro da Senhora do Monte",
                "city": "Lisbon",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "Test Overlay",
                "stream_url": "https://cam.example.org/overlay-lisbon-disabled.jpg",
                "snapshot_url": "https://cam.example.org/overlay-lisbon-disabled.jpg",
                "stream_type": "snapshot",
                "transmitting": False,
                "disabled": True,
                "feed_category": "offline_disabled",
            },
            {
                "id": "pub-extra-lisbon-live-on",
                "name": "Lisbon Tagus River Steady HLS",
                "city": "Lisbon",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "TagusLive",
                "stream_url": "https://cam.example.org/tagus-steady/index.m3u8",
                "snapshot_url": "https://cam.example.org/tagus-steady/thumb.jpg",
                "stream_type": "hls",
                "transmitting": True,
                "disabled": False,
                "recent_checks": [True, True],
            },
            {
                "id": "pub-extra-lisbon-intermittent",
                "name": "Lisbon Harbor Rolling Video",
                "city": "Lisbon",
                "country": "Portugal",
                "region": "Portugal & Azores",
                "provider": "TagusLive",
                "stream_url": "https://cam.example.org/tagus-clip/cam.mp4",
                "snapshot_url": "https://cam.example.org/tagus-clip/thumb.jpg",
                "stream_type": "video",
                "transmitting": True,
                "disabled": False,
            },
        ]

        # 1. Default search for "lisboa" (accent/alias-aware) hides disabled camera and returns accurate counts
        res_default = public_cameras.search_public_cameras(
            query="lisboa",
            limit=50,
            live_apis=False,
            extra_cameras=extra,
        )
        ids_default = [c["id"] for c in res_default["cameras"]]
        self.assertNotIn("pub-pt-lisbon-senhora-monte", ids_default, "Disabled camera must be hidden by default")
        self.assertIn("pub-extra-lisbon-live-on", ids_default)
        self.assertIn("pub-extra-lisbon-intermittent", ids_default)
        self.assertTrue(all(c["feed_category"] != "offline_disabled" for c in res_default["cameras"]))

        counts = res_default["feed_category_counts"]
        self.assertEqual(set(counts.keys()), {"live_on", "live_intermittent", "static_refresh", "offline_disabled"})
        self.assertGreaterEqual(counts["live_on"], 1)
        self.assertGreaterEqual(counts["live_intermittent"], 1)
        self.assertGreaterEqual(counts["offline_disabled"], 1)
        self.assertEqual(
            res_default["total"],
            counts["live_on"] + counts["live_intermittent"] + counts["static_refresh"],
        )

        # 2. feed_category filters return strictly matching category
        for target_cat in ("live_on", "live_intermittent", "static_refresh", "offline_disabled"):
            filtered = public_cameras.search_public_cameras(
                query="lisboa",
                limit=50,
                live_apis=False,
                feed_category=target_cat,
                extra_cameras=extra,
            )
            if target_cat == "offline_disabled":
                self.assertIn("pub-pt-lisbon-senhora-monte", [c["id"] for c in filtered["cameras"]])
            self.assertEqual(filtered["total"], counts[target_cat])
            for cam in filtered["cameras"]:
                self.assertEqual(cam["feed_category"], target_cat)

        # 3. Multi-token search ranks exact all-token match first
        multi = public_cameras.search_public_cameras(
            query="lisbon tagus steady",
            limit=20,
            live_apis=False,
            extra_cameras=extra,
        )
        self.assertGreaterEqual(multi["total"], 1)
        self.assertEqual(multi["cameras"][0]["id"], "pub-extra-lisbon-live-on")

    def test_refresh_endpoints_server_and_vercel_and_409_disabled_add(self) -> None:
        import importlib.util

        discovered = [
            {
                "id": "pub-api-live-1",
                "name": "Madrid Plaza Live",
                "city": "Madrid",
                "country": "Spain",
                "region": "Europe",
                "provider": "OpenCam",
                "stream_url": "https://cam.example.org/madrid/live.m3u8",
                "snapshot_url": "https://cam.example.org/madrid/snap.jpg",
                "stream_type": "hls",
            },
            {
                "id": "pub-api-down-1",
                "name": "Madrid Broken Cam",
                "city": "Madrid",
                "country": "Spain",
                "region": "Europe",
                "provider": "OpenCam",
                "stream_url": "https://cam.example.org/madrid/broken.m3u8",
                "snapshot_url": "https://cam.example.org/madrid/broken.jpg",
                "stream_type": "hls",
            },
        ]

        def _mock_probe(cam: dict) -> tuple[bool, float, str]:
            if cam["id"] == "pub-api-down-1":
                return False, 400.0, "http_503"
            return True, 120.0, "ok"

        # --- Part A: server.py in-process handler ---
        srv_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: list(discovered),
            probe_fn=_mock_probe,
            max_workers=2,
        )
        inproc_srv = _InProcessDashboardServer(
            data_file=self.data_file,
            catalog_engine=srv_engine,
        )
        try:
            # 1. POST /api/public-cameras/refresh -> 202 Accepted
            status, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                "/api/public-cameras/refresh",
                {"verify_sample": 10, "discover_apis": True},
            )
            self.assertEqual(status, 202)
            srv_engine.wait_for_refresh(timeout=10.0)

            # 2. GET /api/public-cameras/refresh/status -> 200 OK with completed counts
            status, _, raw = _invoke_server_handler(inproc_srv, "GET", "/api/public-cameras/refresh/status")
            self.assertEqual(status, 200)
            st_data = json.loads(raw)
            self.assertFalse(st_data["running"])
            self.assertEqual(st_data["stage"], "done")
            self.assertEqual(st_data["added"], 2)
            self.assertEqual(st_data["checked"], 2)
            self.assertEqual(st_data["disabled"], 1)

            # 3. GET /api/public-cameras hides disabled by default and exposes them under offline_disabled
            status, _, raw = _invoke_server_handler(
                inproc_srv, "GET", "/api/public-cameras?q=madrid&live_apis=0"
            )
            self.assertEqual(status, 200)
            pub_active = json.loads(raw)
            self.assertIn("feed_category_counts", pub_active)
            self.assertIn("refresh_status", pub_active)
            self.assertNotIn("pub-api-down-1", [c["id"] for c in pub_active["cameras"]])
            self.assertIn("pub-api-live-1", [c["id"] for c in pub_active["cameras"]])

            status, _, raw = _invoke_server_handler(
                inproc_srv, "GET", "/api/public-cameras?q=madrid&feed_category=offline_disabled&live_apis=0"
            )
            self.assertEqual(status, 200)
            pub_off = json.loads(raw)
            self.assertIn("pub-api-down-1", [c["id"] for c in pub_off["cameras"]])

            # 4. POST /api/public-cameras/add rejects disabled camera with 409 camera_disabled (by id AND full payload)
            status, _, raw = _invoke_server_handler(
                inproc_srv, "POST", "/api/public-cameras/add", {"id": "pub-api-down-1"}
            )
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(raw)["error"], "camera_disabled")

            status, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                "/api/public-cameras/add",
                {
                    "id": "pub-api-down-1",
                    "name": "Madrid Broken Cam",
                    "stream_url": "https://cam.example.org/madrid/broken.m3u8",
                    "disabled": True,
                    "transmitting": False,
                    "feed_category": "offline_disabled",
                },
            )
            self.assertEqual(status, 409)
            self.assertEqual(json.loads(raw)["error"], "camera_disabled")

            # 5. Adding active camera preserves feed_category (with turn_on mocked to avoid network)
            with mock.patch.object(
                inproc_srv.camera_manager,
                "turn_on",
                side_effect=lambda cid, restart=False: inproc_srv.camera_manager.get_sanitized_camera(cid),
            ):
                status, _, raw = _invoke_server_handler(
                    inproc_srv, "POST", "/api/public-cameras/add", {"id": "pub-api-live-1"}
                )
            self.assertEqual(status, 201)
            added = json.loads(raw)
            self.assertEqual(added["feed_category"], "live_on")
            self.assertEqual(set(added["camera"].keys()), EXPECTED_API_CAMERA_KEYS)
        finally:
            inproc_srv.close()

        # --- Part B: Vercel api/index.py Cloud Mode refresh & status endpoints ---
        api_path = CAM_DASHBOARD_DIR / "api" / "index.py"
        spec = importlib.util.spec_from_file_location("camguard_vercel_api_refresh_test", api_path)
        assert spec is not None and spec.loader is not None
        cloud_api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cloud_api)

        cloud_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=Path(self._tmpdir.name) / "cloud-data",
            discover_fn=lambda: list(discovered),
            probe_fn=_mock_probe,
            max_workers=2,
        )
        with mock.patch.object(cloud_api, "_get_cloud_catalog_engine", return_value=cloud_engine):
            status, _, raw = _invoke_vercel_handler(
                cloud_api.handler,
                "POST",
                "/api/public-cameras/refresh",
                body=json.dumps({"verify_sample": 10, "discover_apis": True}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            self.assertEqual(status, 200)
            cloud_ref = json.loads(raw)
            self.assertEqual(cloud_ref["mode"], "cloud")
            self.assertEqual(cloud_ref["stage"], "done")
            self.assertEqual(cloud_ref["checked"], 2)
            self.assertEqual(cloud_ref["disabled"], 1)
            self.assertIn("feed_category_counts", cloud_ref)

            status, _, raw = _invoke_vercel_handler(
                cloud_api.handler, "GET", "/api/public-cameras/refresh/status"
            )
            self.assertEqual(status, 200)
            cloud_st = json.loads(raw)
            self.assertEqual(cloud_st["mode"], "cloud")
            self.assertFalse(cloud_st["running"])
            self.assertEqual(cloud_st["checked"], 2)

            status, _, raw = _invoke_vercel_handler(
                cloud_api.handler,
                "GET",
                "/api/public-cameras?q=madrid&feed_category=offline_disabled&live_apis=0",
            )
            self.assertEqual(status, 200)
            cloud_off = json.loads(raw)
            self.assertIn("pub-api-down-1", [c["id"] for c in cloud_off["cameras"]])
            self.assertIn("refresh_status", cloud_off)

    def test_dashboard_camera_worker_auto_disable_after_3_failures_preserves_auth_and_permission(self) -> None:
        import urllib.error

        self.assertEqual(camera_manager.MAX_CONSECUTIVE_FAILURES, 3)

        store = storage.CameraStorage(data_file=self.data_file)
        mgr = camera_manager.CameraManager(storage=store)
        try:
            # --- Case A: Non-transmitting camera (HTTP 503 x3) -> auto-disabled ---
            rec_down = store.add_camera(
                {
                    "id": "cam-non-tx",
                    "name": "Broken Public Snap",
                    "stream_url": "https://cam.example.org/broken.jpg",
                    "snapshot_url": "https://cam.example.org/broken.jpg",
                    "stream_type": "snapshot",
                    "is_public": True,
                    "enabled": False,
                }
            )
            down_id = rec_down["id"]

            class _Failing503Opener:
                def open(self, req: object, timeout: float = 6.0) -> object:
                    raise urllib.error.HTTPError(
                        "https://cam.example.org/broken.jpg", 503, "Service Unavailable", {}, None
                    )

            with (
                mock.patch.object(camera_manager.CameraWorker, "RETRY_BACKOFF_INITIAL", 0.01),
                mock.patch.object(camera_manager, "_build_http_opener", return_value=_Failing503Opener()),
            ):
                mgr.turn_on(down_id)
                deadline = time.monotonic() + 4.0
                cam_snap = None
                while time.monotonic() < deadline:
                    cam_snap = mgr.get_sanitized_camera(down_id)
                    if cam_snap and cam_snap["state"] == "disabled":
                        break
                    time.sleep(0.02)

            assert cam_snap is not None
            self.assertEqual(cam_snap["state"], "disabled")
            self.assertFalse(cam_snap["enabled"])
            self.assertFalse(cam_snap["transmitting"])
            self.assertEqual(cam_snap["disabled_reason"], "not_transmitting")
            self.assertEqual(cam_snap["feed_category"], "offline_disabled")
            self.assertEqual(cam_snap["consecutive_failures"], 3)
            self.assertNotIn(down_id, mgr._workers, "Auto-disabled worker must be stopped and removed")

            # Verify persisted on disk with 0600 permissions
            persisted = storage.CameraStorage(data_file=self.data_file).get_camera(down_id)
            assert persisted is not None
            self.assertFalse(persisted["enabled"])
            self.assertEqual(persisted["disabled_reason"], "not_transmitting")
            self.assertEqual(stat.S_IMODE(os.stat(self.data_file).st_mode), 0o600)

            # --- Case B: HTTP 401 -> auth_required (must NOT auto-disable) ---
            rec_auth = store.add_camera(
                {
                    "id": "cam-auth-401",
                    "name": "Locked Cam",
                    "stream_url": "http://192.168.1.99/snap.jpg",
                    "snapshot_url": "http://192.168.1.99/snap.jpg",
                    "username": "admin",
                    "password": "wrong",
                    "requires_auth": True,
                    "enabled": False,
                }
            )
            auth_id = rec_auth["id"]

            class _Auth401Opener:
                def open(self, req: object, timeout: float = 6.0) -> object:
                    raise urllib.error.HTTPError(
                        "http://192.168.1.99/snap.jpg", 401, "Unauthorized", {}, None
                    )

            with (
                mock.patch.object(camera_manager.CameraWorker, "RETRY_BACKOFF_INITIAL", 0.01),
                mock.patch.object(camera_manager, "_build_http_opener", return_value=_Auth401Opener()),
            ):
                mgr.turn_on(auth_id)
                deadline = time.monotonic() + 3.0
                auth_snap = None
                while time.monotonic() < deadline:
                    auth_snap = mgr.get_sanitized_camera(auth_id)
                    if auth_snap and auth_snap["state"] == "auth_required":
                        break
                    time.sleep(0.02)

            assert auth_snap is not None
            self.assertEqual(auth_snap["state"], "auth_required")
            self.assertIsNone(auth_snap["disabled_reason"])

            # --- Case C: Local AVFoundation OS denial -> permission_required (must NOT auto-disable) ---
            rec_perm = store.add_camera(
                {
                    "id": "cam-local-perm",
                    "name": "Local Mac Cam",
                    "stream_url": "avfoundation://0",
                    "enabled": False,
                }
            )
            perm_id = rec_perm["id"]
            mgr.ffmpeg_path = "/usr/bin/fake-ffmpeg"
            mgr.has_ffmpeg = True

            import io

            class _FakeDenyProc:
                def __init__(self) -> None:
                    self.stdout = io.BytesIO(b"")
                    self.stderr = io.BytesIO(b"AVCaptureDevice: not authorized for media type vide\n")

                def poll(self) -> int:
                    return 1

                def terminate(self) -> None:
                    return

                def wait(self, timeout: float | None = None) -> int:
                    return 1

                def kill(self) -> None:
                    return

            with mock.patch.object(camera_manager.subprocess, "Popen", return_value=_FakeDenyProc()):
                mgr.set_permission(perm_id, granted=True, turn_on=True)
                deadline = time.monotonic() + 3.0
                perm_snap = None
                while time.monotonic() < deadline:
                    perm_snap = mgr.get_sanitized_camera(perm_id)
                    if perm_snap and perm_snap["state"] == "permission_required" and perm_snap.get("error"):
                        break
                    time.sleep(0.02)

            assert perm_snap is not None
            self.assertEqual(perm_snap["state"], "permission_required")
            self.assertFalse(perm_snap["permission_granted"])
            self.assertIsNone(perm_snap["disabled_reason"])
        finally:
            mgr.shutdown()


class TestHybridTrafficAndPeopleCounter(unittest.TestCase):
    """Focused tests for Hybrid Traffic & People Counter (tracker, SQLite windows, REST, Vercel Cloud Mode, UI)."""

    def _run_browser_tracker(self, frames: list[list[dict]], motion: bool = False) -> list[list[dict]]:
        """Feed detection frames to the real browser LineCrossingTracker in Node; return its tracks."""
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node is not installed")
        script = """
const fs = require("fs");
const input = JSON.parse(fs.readFileSync(0, "utf8"));
const hook = "  window.CamGuardAnalytics = {";
const src = fs.readFileSync(input.path, "utf8");
if (!src.includes(hook)) throw new Error("export hook not found");
const window = {};
const document = { readyState: "loading", addEventListener() {} };
new Function("window", "document", src.replace(hook, "  window.Tracker = LineCrossingTracker;\\n" + hook))(window, document);
const tracker = new window.Tracker({});
const out = input.frames.map((dets, i) => tracker.update(dets, i * 0.2, input.motion).activeTracks);
console.log(JSON.stringify(out));
"""
        payload = {
            "path": str(CAM_DASHBOARD_DIR / "static" / "traffic_counter.js"),
            "frames": frames,
            "motion": motion,
        }
        res = subprocess.run(
            [node_bin, "-e", script], input=json.dumps(payload), capture_output=True, text=True, timeout=30
        )
        self.assertEqual(res.returncode, 0, res.stderr)
        return json.loads(res.stdout)

    def test_browser_tracker_never_labels_a_car_as_person(self) -> None:
        person = {"obj_class": "person", "confidence": 0.6, "bbox": [0.30, 0.50, 0.34, 0.62], "fromModel": True}
        car = {"obj_class": "car", "confidence": 0.83, "bbox": [0.28, 0.50, 0.44, 0.64], "fromModel": True}

        # A pedestrian is hidden by a passing car: the car needs its own track
        frames = self._run_browser_tracker([[person], [person], [person], [car]])
        by_class = {tr["obj_class"]: tr for tr in frames[-1]}
        self.assertEqual(by_class["car"]["bbox"], car["bbox"])
        self.assertEqual(by_class["person"]["bbox"], person["bbox"])
        self.assertNotEqual(by_class["car"]["id"], by_class["person"]["id"])

        # The reverse must hold too, and the person keeps the same ID when visible again
        frames = self._run_browser_tracker([[car], [car], [person]])
        self.assertEqual({tr["obj_class"] for tr in frames[-1]}, {"car", "person"})
        frames = self._run_browser_tracker([[person], [person], [car], [person, car]])
        self.assertEqual([tr["id"] for tr in frames[-1] if tr["obj_class"] == "person"], [1])

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.tmp_root = Path(self._tmpdir.name)
        self.data_dir = self.tmp_root / "data"
        self.data_file = self.data_dir / "cameras.json"
        self.db_file = self.data_dir / "analytics.db"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_line_crossing_tracker_directions_invert_no_double_count_toggles_and_refine_class(self) -> None:
        line = {"x1": 0.15, "y1": 0.55, "x2": 0.85, "y2": 0.55}

        # 1. Directional IN/OUT both ways + no double-counting the same track ID
        tracker = traffic_analytics.LineCrossingTracker(
            line=line,
            invert_direction=False,
            count_people=True,
            count_vehicles=True,
            estimate_subtypes=False,
        )
        # Frame 1: car above line (y=0.45 -> side -1) and person below line (y=0.65 -> side +1)
        ev1, tr1 = tracker.update(
            [
                {"obj_class": "car", "confidence": 0.91, "bbox": [0.25, 0.40, 0.37, 0.50]},
                {"obj_class": "person", "confidence": 0.88, "bbox": [0.60, 0.60, 0.66, 0.70]},
            ]
        )
        self.assertEqual(ev1, [])
        self.assertEqual(len(tr1), 2)
        car_tid = next(t["id"] for t in tr1 if t["obj_class"] == "car")
        person_tid = next(t["id"] for t in tr1 if t["obj_class"] == "person")

        # Frame 2: car crosses downward (-1 -> +1 => "in"); person crosses upward (+1 -> -1 => "out")
        ev2, tr2 = tracker.update(
            [
                {"obj_class": "car", "confidence": 0.92, "bbox": [0.25, 0.58, 0.37, 0.68]},
                {"obj_class": "person", "confidence": 0.89, "bbox": [0.60, 0.42, 0.66, 0.52]},
            ]
        )
        self.assertEqual(len(ev2), 2)
        by_tid = {e["track_id"]: e for e in ev2}
        self.assertEqual(by_tid[car_tid]["direction"], "in")
        self.assertEqual(by_tid[car_tid]["obj_class"], "car")
        self.assertEqual(by_tid[person_tid]["direction"], "out")
        self.assertEqual(by_tid[person_tid]["obj_class"], "person")
        self.assertTrue(all(t["crossed"] for t in tr2))

        # Frame 3: same track IDs cross back over the line -> MUST NOT double-count
        ev3, _ = tracker.update(
            [
                {"obj_class": "car", "confidence": 0.90, "bbox": [0.25, 0.42, 0.37, 0.52]},
                {"obj_class": "person", "confidence": 0.87, "bbox": [0.60, 0.60, 0.66, 0.70]},
            ]
        )
        self.assertEqual(ev3, [], "A track ID that already crossed must never be double-counted")

        # 2. invert_direction=True flips IN <-> OUT cleanly
        inv_tracker = traffic_analytics.LineCrossingTracker(
            line=line,
            invert_direction=True,
            estimate_subtypes=False,
        )
        inv_tracker.update(
            [
                {"obj_class": "truck", "confidence": 0.85, "bbox": [0.20, 0.40, 0.36, 0.50]},
                {"obj_class": "person", "confidence": 0.84, "bbox": [0.55, 0.60, 0.61, 0.70]},
            ]
        )
        inv_events, _ = inv_tracker.update(
            [
                {"obj_class": "truck", "confidence": 0.86, "bbox": [0.20, 0.58, 0.36, 0.68]},
                {"obj_class": "person", "confidence": 0.84, "bbox": [0.55, 0.42, 0.61, 0.52]},
            ]
        )
        inv_by_cls = {e["obj_class"]: e["direction"] for e in inv_events}
        self.assertEqual(inv_by_cls["truck"], "out")
        self.assertEqual(inv_by_cls["person"], "in")

        # 3. count_people / count_vehicles toggles independently filter crossings
        people_only = traffic_analytics.LineCrossingTracker(
            line=line, count_people=True, count_vehicles=False
        )
        people_only.update(
            [
                {"obj_class": "car", "confidence": 0.9, "bbox": [0.20, 0.40, 0.32, 0.50]},
                {"obj_class": "person", "confidence": 0.9, "bbox": [0.50, 0.40, 0.56, 0.50]},
            ]
        )
        ev_po, tr_po = people_only.update(
            [
                {"obj_class": "car", "confidence": 0.9, "bbox": [0.20, 0.58, 0.32, 0.68]},
                {"obj_class": "person", "confidence": 0.9, "bbox": [0.50, 0.58, 0.56, 0.68]},
            ]
        )
        self.assertEqual([e["obj_class"] for e in ev_po], ["person"])
        self.assertEqual([t["obj_class"] for t in tr_po], ["person"])

        veh_only = traffic_analytics.LineCrossingTracker(
            line=line, count_people=False, count_vehicles=True, estimate_subtypes=False
        )
        veh_only.update(
            [
                {"obj_class": "car", "confidence": 0.9, "bbox": [0.20, 0.40, 0.32, 0.50]},
                {"obj_class": "person", "confidence": 0.9, "bbox": [0.50, 0.40, 0.56, 0.50]},
            ]
        )
        ev_vo, tr_vo = veh_only.update(
            [
                {"obj_class": "car", "confidence": 0.9, "bbox": [0.20, 0.58, 0.32, 0.68]},
                {"obj_class": "person", "confidence": 0.9, "bbox": [0.50, 0.58, 0.56, 0.68]},
            ]
        )
        self.assertEqual([e["obj_class"] for e in ev_vo], ["car"])
        self.assertEqual([t["obj_class"] for t in tr_vo], ["car"])

        # 4. Canonical 5-class taxonomy + refine_vehicle_class() normalization
        self.assertEqual(
            analytics_storage.ALL_CLASSES,
            ("person", "car", "bus", "truck", "motorbike"),
        )
        self.assertEqual(
            analytics_storage.VEHICLE_CLASSES,
            ("car", "bus", "truck", "motorbike"),
        )
        self.assertEqual(
            traffic_analytics.COCO_TRAFFIC_CLASS_MAP,
            {0: "person", 2: "car", 3: "motorbike", 5: "bus", 7: "truck"},
        )
        self.assertNotIn(1, traffic_analytics.COCO_TRAFFIC_CLASS_MAP, "COCO bicycle (1) must be excluded")

        refine = traffic_analytics.refine_vehicle_class
        self.assertEqual(refine("person", (0.1, 0.1, 0.15, 0.3)), "person")
        self.assertEqual(refine("car", (0.1, 0.1, 0.25, 0.22)), "car")
        self.assertEqual(refine("suv", (0.1, 0.1, 0.25, 0.22)), "car")
        self.assertEqual(refine("pickup", (0.1, 0.1, 0.25, 0.22)), "car")
        self.assertEqual(refine("van", (0.1, 0.1, 0.25, 0.22)), "car")
        self.assertEqual(refine("truck", (0.1, 0.1, 0.4, 0.35)), "truck")
        self.assertEqual(refine("bus", (0.1, 0.1, 0.5, 0.35)), "bus")
        self.assertEqual(refine("motorcycle", (0.1, 0.1, 0.2, 0.2)), "motorbike")
        self.assertEqual(refine("motorbike", (0.1, 0.1, 0.2, 0.2)), "motorbike")
        self.assertEqual(refine("scooter", (0.1, 0.1, 0.2, 0.2)), "motorbike")
        self.assertEqual(refine("moped", (0.1, 0.1, 0.2, 0.2)), "motorbike")
        # Bicycle and unrelated classes are excluded in 5-class taxonomy
        self.assertEqual(refine("bicycle", (0.1, 0.1, 0.18, 0.2)), "")
        self.assertEqual(refine("potted_plant", (0.1, 0.1, 0.2, 0.2)), "")
        # estimate_subtypes kwarg retained for backwards compatibility, never splits cars into SUV/pickup
        self.assertEqual(refine("car", (0.10, 0.20, 0.27, 0.35), estimate_subtypes=True), "car")
        self.assertEqual(refine("car", (0.10, 0.20, 0.316, 0.29), estimate_subtypes=True), "car")
        self.assertEqual(refine("car", (0.10, 0.20, 0.27, 0.35), estimate_subtypes=False), "car")

    def test_analytics_storage_sqlite_perms_exact_rolling_windows_reset_and_24h_prune(self) -> None:
        store = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        try:
            # 1. Verify 0o700 dir and 0o600 SQLite file permissions
            self.assertFalse(store.is_memory)
            self.assertEqual(stat.S_IMODE(os.stat(self.data_dir).st_mode), 0o700)
            self.assertEqual(stat.S_IMODE(os.stat(self.db_file).st_mode), 0o600)

            # Verify 5-class synonym normalization & bicycle rejection
            self.assertEqual(analytics_storage.normalize_obj_class("suv"), "car")
            self.assertEqual(analytics_storage.normalize_obj_class("pickup"), "car")
            self.assertEqual(analytics_storage.normalize_obj_class("van"), "car")
            self.assertEqual(analytics_storage.normalize_obj_class("motorcycle"), "motorbike")
            self.assertEqual(analytics_storage.normalize_obj_class("scooter"), "motorbike")
            with self.assertRaises(ValueError):
                analytics_storage.normalize_obj_class("bicycle")

            now = 1_760_000_000.0
            # Controlled timestamps across rolling windows:
            #   -30s  -> in 1m, 15m, 30m, 1h
            #   -5m   -> in 15m, 30m, 1h
            #   -20m  -> in 30m, 1h
            #   -45m  -> in 1h only
            #   -90m  -> outside all rolling windows (kept until >24h prune)
            events = [
                (-30, "in", "person"),
                (-30, "out", "car"),
                (-300, "in", "suv"),      # normalizes to car
                (-300, "in", "pickup"),   # normalizes to car
                (-1200, "out", "truck"),
                (-1200, "in", "motorbike"),
                (-2700, "out", "bus"),
                (-2700, "in", "motorcycle"),  # normalizes to motorbike
                (-5400, "in", "car"),     # -90m: must NOT appear in 1m/15m/30m/1h
            ]
            for idx, (offset_s, direction, cls_name) in enumerate(events, start=1):
                store.record_crossing(
                    "cam-road-1",
                    direction=direction,
                    obj_class=cls_name,
                    confidence=0.9,
                    track_id=idx,
                    ts=now + offset_s,
                )
            # Add another camera's event to confirm isolation
            store.record_crossing("cam-other", "in", "car", ts=now - 10)

            win = store.get_window_stats("cam-road-1", now=now)
            self.assertEqual(set(win.keys()), {"1m", "15m", "30m", "1h"})

            # 1m bucket: person(in), car(out) -> in=1, out=1, total=2; people=(1,0,1), vehicles=(0,1,1)
            w1 = win["1m"]
            self.assertEqual((w1["in"], w1["out"], w1["total"]), (1, 1, 2))
            self.assertEqual(w1["people"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w1["vehicles"], {"in": 0, "out": 1, "total": 1})
            self.assertEqual(set(w1["by_type"].keys()), {"person", "car", "bus", "truck", "motorbike"})
            self.assertEqual(w1["by_type"]["person"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w1["by_type"]["car"], {"in": 0, "out": 1, "total": 1})
            self.assertEqual(w1["by_type"]["bus"], {"in": 0, "out": 0, "total": 0})

            # 15m bucket: + 2x car(in) -> in=3, out=1, total=4; people=(1,0,1), vehicles=(2,1,3)
            w15 = win["15m"]
            self.assertEqual((w15["in"], w15["out"], w15["total"]), (3, 1, 4))
            self.assertEqual(w15["people"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w15["vehicles"], {"in": 2, "out": 1, "total": 3})
            self.assertEqual(w15["by_type"]["car"], {"in": 2, "out": 1, "total": 3})
            self.assertEqual(w15["by_type"]["truck"], {"in": 0, "out": 0, "total": 0})

            # 30m bucket: + truck(out), motorbike(in) -> in=4, out=2, total=6; vehicles=(3,2,5)
            w30 = win["30m"]
            self.assertEqual((w30["in"], w30["out"], w30["total"]), (4, 2, 6))
            self.assertEqual(w30["people"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w30["vehicles"], {"in": 3, "out": 2, "total": 5})
            self.assertEqual(w30["by_type"]["truck"], {"in": 0, "out": 1, "total": 1})
            self.assertEqual(w30["by_type"]["motorbike"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w30["by_type"]["bus"], {"in": 0, "out": 0, "total": 0})

            # 1h bucket: + bus(out), motorbike(in) -> in=5, out=3, total=8 (-90m car excluded!)
            w1h = win["1h"]
            self.assertEqual((w1h["in"], w1h["out"], w1h["total"]), (5, 3, 8))
            self.assertEqual(w1h["people"], {"in": 1, "out": 0, "total": 1})
            self.assertEqual(w1h["vehicles"], {"in": 4, "out": 3, "total": 7})
            self.assertEqual(w1h["by_type"]["bus"], {"in": 0, "out": 1, "total": 1})
            self.assertEqual(w1h["by_type"]["motorbike"], {"in": 2, "out": 0, "total": 2})
            self.assertEqual(w1h["by_type"]["car"], {"in": 2, "out": 1, "total": 3})

            # 2. Config persistence
            saved_cfg = store.save_config(
                "cam-road-1",
                {"line": {"x1": 0.1, "y1": 0.5, "x2": 0.9, "y2": 0.5}, "invert_direction": True},
            )
            self.assertEqual(store.get_config("cam-road-1"), saved_cfg)

            # 3. 24h pruning: 25h-old event pruned, 23h-old event kept
            store.record_crossing("cam-prune", "in", "car", ts=now - (25 * 3600))
            store.record_crossing("cam-prune", "out", "person", ts=now - (23 * 3600))
            pruned = store.prune_old_events(max_age_hours=24.0, now=now)
            self.assertEqual(pruned, 1)
            self.assertEqual(store.count_events("cam-prune"), 1)

            # 4. Reset clears only the specified camera
            deleted = store.reset_camera("cam-road-1")
            self.assertEqual(deleted, len(events))
            self.assertEqual(store.count_events("cam-road-1"), 0)
            self.assertEqual(store.count_events("cam-other"), 1)
            self.assertEqual(store.get_window_stats("cam-road-1", now=now)["1h"]["total"], 0)
        finally:
            store.close()

    def test_analytics_manager_and_server_rest_endpoints_and_models_traversal_blocked(self) -> None:
        models_dir = self.tmp_root / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        (models_dir / "classes.json").write_text(json.dumps({"0": "person", "2": "car"}), encoding="utf-8")
        (models_dir / "secret.txt").write_text("do-not-serve", encoding="utf-8")
        (self.tmp_root / "outside.json").write_text('{"leak": true}', encoding="utf-8")

        # Synthetic worker feeding 2 frames to AnalyticsManager without any network/ffmpeg
        frame_step = {"n": 0}

        class _FakeWorker:
            def get_runtime(self) -> dict[str, object]:
                return {"state": "online", "fps": 10.0, "error": None, "transmitting": True}

            def stop(self) -> None:
                return

            def wait_for_frame(self, last_seq: int, timeout: float = 0.35) -> tuple[bytes | None, int]:
                if last_seq < 2:
                    next_seq = last_seq + 1
                    frame_step["n"] = next_seq
                    return f"FRAME-{next_seq}".encode("ascii"), next_seq
                time.sleep(0.02)
                return None, last_seq

        def _fake_detector(frame: bytes, conf: float) -> list[dict[str, object]]:
            if frame == b"FRAME-1":
                return [{"obj_class": "car", "confidence": 0.93, "bbox": [0.30, 0.40, 0.44, 0.50]}]
            if frame == b"FRAME-2":
                return [{"obj_class": "car", "confidence": 0.94, "bbox": [0.30, 0.58, 0.44, 0.68]}]
            return []

        cat_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: [],
            probe_fn=lambda cam: (True, 10.0, "ok"),
        )
        an_storage = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        inproc_srv = _InProcessDashboardServer(
            data_file=self.data_file,
            catalog_engine=cat_engine,
            models_dir=models_dir,
            analytics_storage_obj=an_storage,
        )
        # Replace analytics_manager with pluggable detector_fn wired to the same camera_manager + storage
        inproc_srv.analytics_manager = traffic_analytics.AnalyticsManager(
            camera_manager=inproc_srv.camera_manager,
            storage=an_storage,
            models_dir=models_dir,
            detector_fn=_fake_detector,
            engine_name="test_detector",
            target_fps=25.0,
        )

        try:
            rec = inproc_srv.storage.add_camera(
                {
                    "id": "cam-traffic-1",
                    "name": "Highway Gate",
                    "stream_url": "https://cam.example.org/highway/live.m3u8",
                    "stream_type": "hls",
                    "is_public": True,
                    "enabled": True,
                }
            )
            cam_id = rec["id"]
            inproc_srv.camera_manager._workers[cam_id] = _FakeWorker()  # type: ignore[assignment]

            # 1. GET /api/analytics/status
            status, _, raw = _invoke_server_handler(inproc_srv, "GET", "/api/analytics/status")
            self.assertEqual(status, 200)
            st = json.loads(raw)
            self.assertEqual(st["mode"], "local")
            self.assertTrue(st["backend_supported"])
            self.assertTrue(st["browser_ai_supported"])
            self.assertEqual(st["classes"], list(analytics_storage.ALL_CLASSES))
            self.assertIn("engines", st)

            # 2. POST /api/cameras/{id}/analytics/start -> worker consumes frames and counts 1 car IN
            status, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                f"/api/cameras/{cam_id}/analytics/start",
                {
                    "line": {"x1": 0.15, "y1": 0.55, "x2": 0.85, "y2": 0.55},
                    "invert_direction": False,
                    "estimate_subtypes": False,
                },
            )
            self.assertEqual(status, 200)
            started = json.loads(raw)
            self.assertTrue(started["running"])
            self.assertEqual(started["engine"], "test_detector")

            # Wait for background analytics worker to process FRAME-1 & FRAME-2
            deadline = time.monotonic() + 3.0
            snap = None
            while time.monotonic() < deadline:
                status, _, raw = _invoke_server_handler(inproc_srv, "GET", f"/api/cameras/{cam_id}/analytics")
                self.assertEqual(status, 200)
                snap = json.loads(raw)
                if snap["windows"]["1m"]["total"] >= 1:
                    break
                time.sleep(0.03)

            assert snap is not None
            self.assertEqual(snap["camera_id"], cam_id)
            self.assertTrue(snap["running"])
            self.assertEqual(snap["windows"]["1m"]["in"], 1)
            self.assertEqual(snap["windows"]["1m"]["vehicles"]["in"], 1)
            self.assertEqual(snap["windows"]["1m"]["by_type"]["car"]["in"], 1)
            self.assertEqual(len(snap["active_tracks"]), 1)
            self.assertEqual(
                snap["in_frame"],
                {
                    "total": 1,
                    "vehicles": 1,
                    "people": 0,
                    "by_type": {"person": 0, "car": 1, "bus": 0, "truck": 0, "motorbike": 0},
                },
            )

            # 3. PUT /api/cameras/{id}/analytics/line updates line & invert_direction
            status, _, raw = _invoke_server_handler(
                inproc_srv,
                "PUT",
                f"/api/cameras/{cam_id}/analytics/line",
                {"line": {"x1": 0.10, "y1": 0.60, "x2": 0.90, "y2": 0.60}, "invert_direction": True},
            )
            self.assertEqual(status, 200)
            updated = json.loads(raw)
            self.assertEqual(updated["config"]["line"]["y1"], 0.6)
            self.assertTrue(updated["config"]["invert_direction"])

            # 4. POST /api/cameras/{id}/analytics/reset clears counts
            status, _, raw = _invoke_server_handler(inproc_srv, "POST", f"/api/cameras/{cam_id}/analytics/reset")
            self.assertEqual(status, 200)
            reset_res = json.loads(raw)
            self.assertEqual(reset_res["windows"]["1h"]["total"], 0)

            # 5. POST /api/cameras/{id}/analytics/stop stops background worker
            status, _, raw = _invoke_server_handler(inproc_srv, "POST", f"/api/cameras/{cam_id}/analytics/stop")
            self.assertEqual(status, 200)
            stopped = json.loads(raw)
            self.assertFalse(stopped["running"])

            # 6. /models/<filename>: valid asset served, traversal & disallowed extensions strictly blocked
            status, hdrs, raw = _invoke_server_handler(inproc_srv, "GET", "/models/classes.json")
            self.assertEqual(status, 200)
            self.assertIn("application/json", hdrs.get("content-type", ""))
            self.assertEqual(json.loads(raw)["0"], "person")

            for bad_path in (
                "/models/../outside.json",
                "/models/%2e%2e/outside.json",
                "/models/%2e%2e%2foutside.json",
                "/models/sub/classes.json",
                "/models/..%5coutside.json",
            ):
                status, _, raw = _invoke_server_handler(inproc_srv, "GET", bad_path)
                self.assertEqual(status, 400, f"Path traversal {bad_path} must be blocked with 400")
                self.assertEqual(json.loads(raw)["error"], "invalid_path")

            status, _, raw = _invoke_server_handler(inproc_srv, "GET", "/models/secret.txt")
            self.assertEqual(status, 403)
            self.assertEqual(json.loads(raw)["error"], "forbidden")

            status, _, raw = _invoke_server_handler(inproc_srv, "GET", "/models/missing.onnx")
            self.assertEqual(status, 404)
        finally:
            inproc_srv.camera_manager._workers.clear()
            inproc_srv.close()

    def test_vercel_cloud_analytics_status_static_serving_and_501_guards(self) -> None:
        import importlib.util

        api_path = CAM_DASHBOARD_DIR / "api" / "index.py"
        spec = importlib.util.spec_from_file_location("camguard_vercel_api_analytics_test", api_path)
        assert spec is not None and spec.loader is not None
        cloud_api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cloud_api)

        # 1. GET /api/analytics/status -> Cloud Mode payload with 5 canonical classes
        status, _, raw = _invoke_vercel_handler(cloud_api.handler, "GET", "/api/analytics/status")
        self.assertEqual(status, 200)
        payload = json.loads(raw)
        self.assertEqual(payload["mode"], "cloud")
        self.assertFalse(payload["backend_supported"])
        self.assertTrue(payload["browser_ai_supported"])
        self.assertEqual(payload["classes"], ["person", "car", "bus", "truck", "motorbike"])
        self.assertEqual(payload["engines"]["active_default"], "browser_ai")
        self.assertIn("Browser AI", payload["message"])

        # 2. GET /static/traffic_counter.js and /static/hls.min.js served cleanly on Vercel
        status, hdrs, raw = _invoke_vercel_handler(cloud_api.handler, "GET", "/static/traffic_counter.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("content-type", ""))
        self.assertIn(b"LineCrossingTracker", raw)

        status, hdrs, raw = _invoke_vercel_handler(cloud_api.handler, "GET", "/static/hls.min.js")
        self.assertEqual(status, 200)
        self.assertIn("javascript", hdrs.get("content-type", ""))
        self.assertGreater(len(raw), 10000)

        # 3. Server-side analytics endpoints return 501 cloud_mode on Vercel
        for method, route in (
            ("GET", "/api/cameras/cam1/analytics"),
            ("POST", "/api/cameras/cam1/analytics/start"),
            ("PUT", "/api/cameras/cam1/analytics/line"),
        ):
            status, _, raw = _invoke_vercel_handler(cloud_api.handler, method, route)
            self.assertEqual(status, 501, f"{method} {route} must return 501 in Cloud Mode")
            self.assertEqual(json.loads(raw)["error"], "cloud_mode")

        # 4. vercel.json serves /models/ with cache/WASM/MJS headers without bundling public/models into api/index.py
        vercel_cfg = json.loads((CAM_DASHBOARD_DIR / "vercel.json").read_text(encoding="utf-8"))
        inc_files = str(vercel_cfg.get("functions", {}).get("api/index.py", {}).get("includeFiles", ""))
        self.assertNotIn("public/models", inc_files)
        self.assertNotIn("models/**", inc_files)
        header_sources = {h["source"]: {e["key"].lower(): e["value"] for e in h.get("headers", [])} for h in vercel_cfg.get("headers", [])}
        self.assertIn("/models/(.*)", header_sources)
        self.assertIn("max-age=", header_sources["/models/(.*)"].get("cache-control", ""))

        # 5. Verify .gitignore ignores data/ and models/*.onnx and optional AI files exist
        gitignore = (CAM_DASHBOARD_DIR / ".gitignore").read_text(encoding="utf-8")
        self.assertIn("data/", gitignore)
        self.assertIn("models/*.onnx", gitignore)
        self.assertTrue((CAM_DASHBOARD_DIR / "requirements-ai.txt").is_file())
        self.assertTrue((CAM_DASHBOARD_DIR / "setup_ai.sh").is_file())

    def test_proxy_hls_playlist_rewriting_segments_and_ssrf_enforcement(self) -> None:
        import importlib.util
        from urllib.parse import quote

        api_path = CAM_DASHBOARD_DIR / "api" / "index.py"
        spec = importlib.util.spec_from_file_location("camguard_vercel_api_hls_test", api_path)
        assert spec is not None and spec.loader is not None
        cloud_api = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cloud_api)

        h_cls = cloud_api.handler
        public_dns = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", 443))]

        class _FakeResp:
            def __init__(self, status: int, headers: dict[str, str], payload: bytes) -> None:
                self.status = status
                self._headers = {k.lower(): v for k, v in headers.items()}
                self._payload = payload
                self._offset = 0

            def getheader(self, name: str, default: str | None = None) -> str | None:
                return self._headers.get(name.lower(), default)

            def read(self, amt: int = -1) -> bytes:
                if amt < 0:
                    out = self._payload[self._offset :]
                    self._offset = len(self._payload)
                    return out
                out = self._payload[self._offset : self._offset + amt]
                self._offset += len(out)
                return out

        def _make_conn_factory(responses: list[_FakeResp]):
            idx = {"n": 0}

            class _FakeConn:
                def __init__(self, *args: object, **kwargs: object) -> None:
                    pass

                def request(self, method: str, target: str, headers: dict[str, str] | None = None) -> None:
                    pass

                def getresponse(self) -> _FakeResp:
                    r = responses[min(idx["n"], len(responses) - 1)]
                    idx["n"] += 1
                    return r

                def close(self) -> None:
                    return

            return _FakeConn

        # 1. HLS .m3u8 playlist rewriting (relative .ts/.m4s, root-relative, absolute, variant, URI="...", and SSRF segment trap)
        sample_m3u8 = (
            "#EXTM3U\n"
            "#EXT-X-VERSION:7\n"
            '#EXT-X-MAP:URI="init.mp4",BYTERANGE="720@0"\n'
            '#EXT-X-KEY:METHOD=AES-128,URI="https://keys.example.com/k.key"\n'
            "#EXTINF:4.0,\n"
            "seg001.ts\n"
            "#EXTINF:4.0,\n"
            "../chunks/seg002.m4s\n"
            "#EXTINF:4.0,\n"
            "https://cdn.example.com/live/seg003.ts\n"
            "#EXT-X-STREAM-INF:BANDWIDTH=1200000\n"
            "720p/playlist.m3u8\n"
            "#EXTINF:4.0,\n"
            "http://127.0.0.1/internal.ts\n"
        )
        base_playlist_url = "https://hls.example.com/cams/cam1/index.m3u8"
        factory = _make_conn_factory(
            [_FakeResp(200, {"Content-Type": "application/vnd.apple.mpegurl"}, sample_m3u8.encode("utf-8"))]
        )
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
            mock.patch.object(cloud_api, "_PinnedHTTPSConnection", factory),
        ):
            status, hdrs, raw = _invoke_vercel_handler(
                h_cls, "GET", f"/api/proxy-image?url={quote(base_playlist_url, safe='')}"
            )
        self.assertEqual(status, 200)
        self.assertEqual(hdrs.get("content-type"), "application/vnd.apple.mpegurl")
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertEqual(hdrs.get("access-control-allow-origin"), "*")
        self.assertEqual(hdrs.get("x-content-type-options"), "nosniff")
        self.assertIn("sandbox", hdrs.get("content-security-policy", ""))

        rewritten_lines = raw.decode("utf-8").splitlines()
        expected_map = f'/api/proxy-image?url={quote("https://hls.example.com/cams/cam1/init.mp4", safe="")}'
        expected_key = f'/api/proxy-image?url={quote("https://keys.example.com/k.key", safe="")}'
        expected_seg1 = f'/api/proxy-image?url={quote("https://hls.example.com/cams/cam1/seg001.ts", safe="")}'
        expected_seg2 = f'/api/proxy-image?url={quote("https://hls.example.com/cams/chunks/seg002.m4s", safe="")}'
        expected_seg3 = f'/api/proxy-image?url={quote("https://cdn.example.com/live/seg003.ts", safe="")}'
        expected_var = f'/api/proxy-image?url={quote("https://hls.example.com/cams/cam1/720p/playlist.m3u8", safe="")}'
        expected_ssrf_seg = f'/api/proxy-image?url={quote("http://127.0.0.1/internal.ts", safe="")}'

        self.assertIn(f'#EXT-X-MAP:URI="{expected_map}",BYTERANGE="720@0"', rewritten_lines)
        self.assertIn(f'#EXT-X-KEY:METHOD=AES-128,URI="{expected_key}"', rewritten_lines)
        self.assertIn(expected_seg1, rewritten_lines)
        self.assertIn(expected_seg2, rewritten_lines)
        self.assertIn(expected_seg3, rewritten_lines)
        self.assertIn(expected_var, rewritten_lines)
        self.assertIn(expected_ssrf_seg, rewritten_lines)

        # 2. Fetching the rewritten loopback/private/metadata .ts/.m3u8 URL MUST be rejected with 403/400 and ZERO connections
        with (
            mock.patch.object(http.client, "HTTPConnection", side_effect=AssertionError("Must not connect")),
            mock.patch.object(cloud_api, "_PinnedHTTPSConnection", side_effect=AssertionError("Must not connect")),
        ):
            for ssrf_target in (
                expected_ssrf_seg,
                f'/api/proxy-image?url={quote("http://192.168.1.10/live.m3u8", safe="")}',
                f'/api/proxy-image?url={quote("http://169.254.169.254/latest/meta-data/seg.ts", safe="")}',
                f'/api/proxy-image?url={quote("http://[::1]/seg.m4s", safe="")}',
            ):
                st_code, _, err_body = _invoke_vercel_handler(h_cls, "GET", ssrf_target)
                self.assertEqual(st_code, 403, f"SSRF segment/playlist {ssrf_target} must be blocked with 403")
                self.assertIn(json.loads(err_body)["error"], ("blocked_ip", "blocked_host"))

            for bad_scheme in ("file:///etc/passwd.m3u8", "ftp://example.com/seg.ts"):
                st_code, _, _ = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote(bad_scheme, safe='')}"
                )
                self.assertEqual(st_code, 400)

        # 3. Allowed segment MIME types (.ts video/mp2t, .m4s video/iso.segment, .mp4 Range 206) & disallowed octet-stream/HTML/SVG
        for seg_url, seg_ctype in (
            ("https://hls.example.com/seg001.ts", "video/mp2t"),
            ("https://hls.example.com/seg002.m4s", "video/iso.segment"),
            ("https://hls.example.com/seg003.ts", "application/octet-stream"),
        ):
            seg_bytes = b"\x47\x40\x11\x10" * 32
            with (
                mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
                mock.patch.object(
                    cloud_api,
                    "_PinnedHTTPSConnection",
                    _make_conn_factory([_FakeResp(200, {"Content-Type": seg_ctype}, seg_bytes)]),
                ),
            ):
                st_code, seg_hdrs, seg_body = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote(seg_url, safe='')}"
                )
            self.assertEqual(st_code, 200)
            self.assertEqual(seg_hdrs.get("content-type"), seg_ctype)
            self.assertEqual(seg_body, seg_bytes)

        # MP4 byte-range 206 support
        mp4_bytes = b"0123456789ABCDEF"
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
            mock.patch.object(
                cloud_api,
                "_PinnedHTTPSConnection",
                _make_conn_factory([_FakeResp(200, {"Content-Type": "video/mp4"}, mp4_bytes)]),
            ),
        ):
            st_code, r_hdrs, r_body = _invoke_vercel_handler(
                h_cls,
                "GET",
                f"/api/proxy-image?url={quote('https://cdn.example.com/cam.mp4', safe='')}",
                headers={"Range": "bytes=2-5"},
            )
        self.assertEqual(st_code, 206)
        self.assertEqual(r_body, b"2345")
        self.assertEqual(r_hdrs.get("content-range"), "bytes 2-5/16")

        # Non-media application/octet-stream, fake non-#EXTM3U .m3u8, text/html, and image/svg+xml -> 403
        for bad_url, bad_ctype, bad_body in (
            ("https://cdn.example.com/malware.bin", "application/octet-stream", b"MZ\x90\x00"),
            ("https://cdn.example.com/fake.m3u8", "application/octet-stream", b"<html>not a playlist</html>"),
            ("https://cdn.example.com/live.m3u8", "text/html", b"<html>xss</html>"),
            ("https://cdn.example.com/icon.svg", "image/svg+xml", b"<svg onload=alert(1)/>"),
        ):
            with (
                mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
                mock.patch.object(
                    cloud_api,
                    "_PinnedHTTPSConnection",
                    _make_conn_factory([_FakeResp(200, {"Content-Type": bad_ctype}, bad_body)]),
                ),
            ):
                st_code, _, err_raw = _invoke_vercel_handler(
                    h_cls, "GET", f"/api/proxy-image?url={quote(bad_url, safe='')}"
                )
            self.assertEqual(st_code, 403, f"Expected 403 for {bad_url} ({bad_ctype})")
            self.assertEqual(json.loads(err_raw)["error"], "disallowed_content_type")

        # 4. 5 MiB cap enforced on HLS segments and post-rewrite playlist expansion
        oversize_seg = b"\x47" * (cloud_api.MAX_PROXY_BYTES + 16)
        with (
            mock.patch.object(socket, "getaddrinfo", return_value=public_dns),
            mock.patch.object(
                cloud_api,
                "_PinnedHTTPSConnection",
                _make_conn_factory([_FakeResp(200, {"Content-Type": "video/mp2t"}, oversize_seg)]),
            ),
        ):
            st_code, _, err_raw = _invoke_vercel_handler(
                h_cls, "GET", f"/api/proxy-image?url={quote('https://hls.example.com/huge.ts', safe='')}"
            )
        self.assertEqual(st_code, 413)
        self.assertEqual(json.loads(err_raw)["error"], "payload_too_large")

    def test_yolo_onnx_letterbox_unletterbox_stopped_in_frame_and_fast_velocity_tracker(self) -> None:
        # 1. Exact aspect-preserving letterbox + un-letterbox coordinate math for [1, 3, 480, 640]
        # 16:9 1920x1080 -> 640x480: scale=1/3, new_w=640, new_h=360, pad_x=0, pad_y=60
        scale, new_w, new_h, pad_x, pad_y = traffic_analytics.compute_letterbox(1920, 1080, 640, 480)
        self.assertAlmostEqual(scale, 640.0 / 1920.0, places=6)
        self.assertEqual((new_w, new_h, pad_x, pad_y), (640, 360, 0, 60))

        # Normalized box [0.20, 0.25, 0.50, 0.75] in 1920x1080 -> letterbox pixels:
        # x: 0.20*640=128 .. 0.50*640=320 (cx=224, bw=192)
        # y: 60 + 0.25*360=150 .. 60 + 0.75*360=330 (cy=240, bh=180)
        x1, y1, x2, y2 = traffic_analytics.unletterbox_xywh_to_norm_xyxy(
            224.0, 240.0, 192.0, 180.0, 1920, 1080, scale, pad_x, pad_y
        )
        self.assertAlmostEqual(x1, 0.20, places=5)
        self.assertAlmostEqual(y1, 0.25, places=5)
        self.assertAlmostEqual(x2, 0.50, places=5)
        self.assertAlmostEqual(y2, 0.75, places=5)

        # Portrait 9:16 720x1280 -> 640x480: scale=480/1280=0.375, new_w=270, new_h=480, pad_x=185, pad_y=0
        p_scale, p_nw, p_nh, p_px, p_py = traffic_analytics.compute_letterbox(720, 1280, 640, 480)
        self.assertEqual((p_nw, p_nh, p_px, p_py), (270, 480, 185, 0))
        px1, py1, px2, py2 = traffic_analytics.unletterbox_xywh_to_norm_xyxy(
            185.0 + 135.0, 240.0, 135.0, 240.0, 720, 1280, p_scale, p_px, p_py
        )
        self.assertAlmostEqual(px1, 0.25, places=5)
        self.assertAlmostEqual(py1, 0.25, places=5)
        self.assertAlmostEqual(px2, 0.75, places=5)
        self.assertAlmostEqual(py2, 0.75, places=5)

        # 2. YoloOnnxDetector dynamic [1, 3, 480, 640] input shape parsing & model discovery in public/models/
        pub_models = self.tmp_root / "public" / "models"
        pub_models.mkdir(parents=True, exist_ok=True)
        fake_onnx = pub_models / "yolov8n.onnx"
        fake_onnx.write_bytes(b"fake-onnx")
        found_onnx, _ = traffic_analytics._discover_model_files(self.tmp_root / "models")
        self.assertEqual([p.resolve() for p in found_onnx], [fake_onnx.resolve()])

        class _FakeInput:
            name = "images"
            shape = [1, 3, 480, 640]

        class _FakeSession:
            def __init__(self, *args: object, **kwargs: object) -> None:
                pass

            def get_inputs(self) -> list[_FakeInput]:
                return [_FakeInput()]

        class _FakeOrt:
            class SessionOptions:
                log_severity_level = 3

            InferenceSession = _FakeSession

        with (
            mock.patch.object(traffic_analytics, "_ort", _FakeOrt()),
            mock.patch.object(traffic_analytics, "_np", object()),
            mock.patch.object(traffic_analytics, "_PILImage", object()),
        ):
            det = traffic_analytics.YoloOnnxDetector(fake_onnx)
            self.assertEqual((det.input_h, det.input_w), (480, 640))
            self.assertEqual(det.class_names, traffic_analytics.COCO_TRAFFIC_CLASS_MAP)

        # 3. Fast highway traffic velocity-predicted tracking across the counting line (including 1-frame occlusion)
        line = {"x1": 0.10, "y1": 0.55, "x2": 0.90, "y2": 0.55}
        fast_tracker = traffic_analytics.LineCrossingTracker(line=line, invert_direction=False)
        self.assertGreaterEqual(fast_tracker.max_centroid_dist, 0.24)
        self.assertGreaterEqual(fast_tracker.max_missed, 12)

        # Fast car moving downward at +0.18/frame: y=0.14 -> 0.32 -> (missed 1 frame) -> 0.68 (velocity predicts 0.32 + 2*0.18 = 0.68!)
        ev1, tr1 = fast_tracker.update([{"obj_class": "car", "confidence": 0.89, "bbox": [0.40, 0.10, 0.52, 0.18]}])
        self.assertEqual(ev1, [])
        fast_tid = tr1[0]["id"]

        ev2, tr2 = fast_tracker.update([{"obj_class": "car", "confidence": 0.91, "bbox": [0.40, 0.28, 0.52, 0.36]}])
        self.assertEqual(ev2, [])
        self.assertEqual(tr2[0]["id"], fast_tid)
        self.assertGreater(tr2[0]["vy"], 0.10)

        # 1-frame occlusion (0 detections): track stays alive in memory (not dropped)
        ev_miss, _ = fast_tracker.update([])
        self.assertEqual(ev_miss, [])

        # Reappears at y=0.68 (raw distance 0.36 > max_centroid_dist 0.24, but velocity-predicted distance ~0.00!)
        ev3, tr3 = fast_tracker.update([{"obj_class": "car", "confidence": 0.92, "bbox": [0.40, 0.64, 0.52, 0.72]}])
        self.assertEqual(len(ev3), 1, "Fast highway car must keep track_id and count via velocity prediction")
        self.assertEqual(ev3[0]["track_id"], fast_tid)
        self.assertEqual(ev3[0]["direction"], "in")
        self.assertEqual(ev3[0]["obj_class"], "car")
        self.assertEqual(tr3[0]["id"], fast_tid)

        # 4. Stopped vehicles & pedestrians: 0 crossings, stable IDs, exact live `in_frame` counts
        stopped_tracker = traffic_analytics.LineCrossingTracker(line=line)
        stopped_dets = [
            {"obj_class": "car", "confidence": 0.91, "bbox": [0.15, 0.25, 0.27, 0.35]},
            {"obj_class": "car", "confidence": 0.87, "bbox": [0.35, 0.28, 0.47, 0.38]},
            {"obj_class": "truck", "confidence": 0.84, "bbox": [0.55, 0.20, 0.75, 0.36]},
            {"obj_class": "person", "confidence": 0.88, "bbox": [0.80, 0.65, 0.85, 0.80]},
        ]
        initial_ids = None
        for _ in range(8):
            s_ev, s_tr = stopped_tracker.update(stopped_dets)
            self.assertEqual(s_ev, [])
            cur_ids = sorted(t["id"] for t in s_tr)
            if initial_ids is None:
                initial_ids = cur_ids
            else:
                self.assertEqual(cur_ids, initial_ids, "Stopped vehicles must retain stable track IDs")

        in_frame = stopped_tracker.get_in_frame_summary()
        self.assertEqual(
            in_frame,
            {
                "total": 4,
                "vehicles": 3,
                "people": 1,
                "by_type": {"person": 1, "car": 2, "bus": 0, "truck": 1, "motorbike": 0},
            },
        )

    def test_server_serves_public_models_wasm_mjs_head_and_blocks_traversal(self) -> None:
        models_dir = self.tmp_root / "models"
        models_dir.mkdir(parents=True, exist_ok=True)
        pub_models_dir = self.tmp_root / "public" / "models"
        pub_models_dir.mkdir(parents=True, exist_ok=True)

        (pub_models_dir / "ort-wasm-simd-threaded.wasm").write_bytes(b"\x00asm\x01\x00\x00\x00")
        (pub_models_dir / "ort-wasm-simd-threaded.mjs").write_text("export default function() {}", encoding="utf-8")
        (pub_models_dir / "ort.wasm.min.js").write_text("window.ort = {};", encoding="utf-8")
        (pub_models_dir / "yolov8n.onnx").write_bytes(b"ONNXDATA")
        (pub_models_dir / "secret.py").write_text("print('nope')", encoding="utf-8")
        (self.tmp_root / "public" / "escape.wasm").write_bytes(b"\x00asm")

        cat_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: [],
            probe_fn=lambda cam: (True, 10.0, "ok"),
        )
        an_storage = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        inproc_srv = _InProcessDashboardServer(
            data_file=self.data_file,
            catalog_engine=cat_engine,
            models_dir=models_dir,
            public_models_dir=pub_models_dir,
            analytics_storage_obj=an_storage,
        )
        try:
            # 1. GET & HEAD for .wasm, .mjs, .js, .onnx served cleanly from public/models/
            expected_assets = (
                ("/models/ort-wasm-simd-threaded.wasm", "application/wasm", b"\x00asm\x01\x00\x00\x00"),
                ("/models/ort-wasm-simd-threaded.mjs", "application/javascript", b"export default function() {}"),
                ("/models/ort.wasm.min.js", "application/javascript", b"window.ort = {};"),
                ("/models/yolov8n.onnx", "application/octet-stream", b"ONNXDATA"),
            )
            for path, exp_ctype, exp_body in expected_assets:
                st, hdrs, body = _invoke_server_handler(inproc_srv, "GET", path)
                self.assertEqual(st, 200, f"GET {path} failed with {st}")
                self.assertIn(exp_ctype, hdrs.get("content-type", ""))
                self.assertIn("max-age=86400", hdrs.get("cache-control", ""))
                self.assertEqual(body, exp_body)

                st_h, hdrs_h, body_h = _invoke_server_handler(inproc_srv, "HEAD", path)
                self.assertEqual(st_h, 200, f"HEAD {path} failed with {st_h}")
                self.assertEqual(body_h, b"")
                self.assertEqual(hdrs_h.get("content-length"), str(len(exp_body)))

            # 2. /static/hls.min.js served cleanly
            st, hdrs, body = _invoke_server_handler(inproc_srv, "GET", "/static/hls.min.js")
            self.assertEqual(st, 200)
            self.assertIn("javascript", hdrs.get("content-type", ""))
            self.assertGreater(len(body), 10000)

            # 3. Traversal blocked (400) and disallowed extension blocked (403)
            for bad in (
                "/models/../escape.wasm",
                "/models/%2e%2e/escape.wasm",
                "/models/%2e%2e%2fescape.wasm",
                "/models/sub/ort.wasm.min.js",
            ):
                st, _, raw = _invoke_server_handler(inproc_srv, "GET", bad)
                self.assertEqual(st, 400, f"Traversal {bad} must return 400")
                self.assertEqual(json.loads(raw)["error"], "invalid_path")

            st, _, raw = _invoke_server_handler(inproc_srv, "GET", "/models/secret.py")
            self.assertEqual(st, 403)
            self.assertEqual(json.loads(raw)["error"], "forbidden")
        finally:
            inproc_srv.close()

    def test_frontend_analytics_syntax_ids_zero_cdn_and_safe_dom(self) -> None:
        import re

        static_dir = CAM_DASHBOARD_DIR / "static"
        html = (static_dir / "index.html").read_text(encoding="utf-8")
        css = (static_dir / "styles.css").read_text(encoding="utf-8")
        app_js = (static_dir / "app.js").read_text(encoding="utf-8")
        tc_js = (static_dir / "traffic_counter.js").read_text(encoding="utf-8")

        # 1. node --check syntax validation on both app.js and traffic_counter.js
        node_bin = shutil.which("node")
        if node_bin:
            for js_path in (static_dir / "app.js", static_dir / "traffic_counter.js"):
                res = subprocess.run(
                    [node_bin, "--check", str(js_path)],
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    text=True,
                    check=False,
                )
                self.assertEqual(res.returncode, 0, f"node --check failed for {js_path.name}: {res.stderr}")

        # 2. HTML/JS ID alignment for #analytics-modal and all qs() references
        html_ids = set(re.findall(r'\bid="([^"]+)"', html))
        tc_qs_ids = set(re.findall(r'\bqs\(\s*["\']([^"\']+)["\']\s*\)', tc_js))
        app_qs_ids = set(re.findall(r'\bqs\(\s*["\']([^"\']+)["\']\s*\)', app_js))
        self.assertEqual(sorted(tc_qs_ids - html_ids), [], "Missing HTML IDs referenced by traffic_counter.js")
        self.assertEqual(sorted(app_qs_ids - html_ids), [], "Missing HTML IDs referenced by app.js")

        required_analytics_ids = {
            "analytics-modal",
            "analytics-canvas",
            "analytics-feed-img",
            "analytics-feed-video",
            "analytics-inframe-card",
            "analytics-inframe-dot",
            "analytics-inframe-summary",
            "analytics-inframe-chips",
            "btn-engine-browser",
            "btn-engine-backend",
            "btn-analytics-toggle",
            "btn-analytics-flip",
            "btn-analytics-reset",
            "btn-analytics-export",
            "analytics-count-vehicles",
            "analytics-count-people",
            "analytics-confidence",
            "analytics-breakdown-tabs",
            "analytics-type-list",
            "btn-focus-analytics",
        } | {
            f"stat-{metric}-{win}"
            for win in ("1m", "15m", "30m", "1h")
            for metric in ("in", "out", "total", "veh", "ppl")
        }
        self.assertTrue(
            required_analytics_ids.issubset(html_ids),
            f"Missing required analytics modal HTML IDs: {sorted(required_analytics_ids - html_ids)}",
        )
        self.assertIn('<script src="/static/hls.min.js" defer></script>', html)
        self.assertIn('<script src="/static/traffic_counter.js" defer></script>', html)

        # 3. Same-origin hls.js + ONNX Runtime WASM + YOLOv8n wiring & zero crossOrigin block
        self.assertIn("/models/ort.wasm.min.js", tc_js)
        self.assertIn('wasmPaths = "/models/"', tc_js)
        self.assertIn("numThreads = 1", tc_js)
        self.assertIn("/models/yolov8n.onnx", tc_js)
        self.assertNotIn("crossorigin", html.lower())
        self.assertNotRegex(app_js, r"crossOrigin\s*=")
        self.assertNotRegex(tc_js, r"crossOrigin\s*=")
        self.assertIn("attachCloudVideo", app_js)
        self.assertIn("syncBackgroundGridPause", app_js)

        # 4. 5-class taxonomy enforced in UI (Person + Car, Bus, Truck, Motorbike; no SUV/Pickup/Bicycle cards)
        self.assertNotIn("analytics-estimate-subtypes", html)
        self.assertNotIn("analytics-estimate-subtypes", tc_js)
        for cls_name in ("person", "car", "bus", "truck", "motorbike"):
            self.assertIn(f'"{cls_name}"', tc_js)

        # 5. Zero external CDN URLs across all static/* files
        self.assertNotRegex(html, _EXTERNAL_RESOURCE_RE)
        self.assertNotRegex(css, r"@import\s+|https?://")
        self.assertNotRegex(app_js, r"https?://(?:cdn|unpkg|cdnjs|jsdelivr|fonts\.googleapis)")
        self.assertNotRegex(tc_js, r"https?://")

        # 6. Safe DOM rendering (zero unsafe sinks in traffic_counter.js; static-only innerHTML in app.js)
        for unsafe_sink in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function"):
            self.assertNotIn(unsafe_sink, tc_js, f"Unsafe DOM/JS sink {unsafe_sink} found in traffic_counter.js")
        for line in app_js.splitlines():
            if ".innerHTML" in line:
                rhs = line.split("=", 1)[1].strip()
                # Every innerHTML assignment in app.js must only use "", ICONS.*, or hardcoded static literals
                self.assertNotRegex(
                    rhs,
                    r"\$\{(?!ICONS\.)",
                    f"Dynamic interpolation in app.js innerHTML: {line.strip()}",
                )

        # 7. Balanced CSS braces, CamGuardApp bridge alignment, and start.sh .venv auto-detect
        self.assertEqual(css.count("{"), css.count("}"), "Unbalanced CSS braces in styles.css")
        self.assertIn("window.CamGuardApp", app_js)
        start_sh = (CAM_DASHBOARD_DIR / "start.sh").read_text(encoding="utf-8")
        self.assertIn(".venv/bin/python3", start_sh)

    def test_saved_count_reports_and_csv_export_formula_safety(self) -> None:
        import csv
        import io

        store = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        try:
            now_ts = 1765800000.0
            store.record_crossing("cam-lisbon", "in", "car", confidence=0.92, track_id=1, ts=now_ts - 20.0)
            store.record_crossing("cam-lisbon", "in", "bus", confidence=0.88, track_id=2, ts=now_ts - 400.0)
            store.record_crossing("cam-lisbon", "out", "person", confidence=0.85, track_id=3, ts=now_ts - 1200.0)

            rep1 = store.save_report(
                camera_id="cam-lisbon",
                camera_name="=SUM(1,2) Lisbon A5",
                location="+Lisbon, Portugal",
                latitude=38.7223,
                longitude=-9.1393,
                engine="yolo-onnx",
                in_frame={"total": 2, "vehicles": 2, "people": 0},
                note="@check-rush-hour",
                saved_at=now_ts,
            )
            self.assertGreater(rep1["id"], 0)
            self.assertEqual(rep1["latitude"], 38.7223)
            self.assertEqual(rep1["longitude"], -9.1393)
            self.assertEqual(rep1["windows"]["1m"]["in"], 1)
            self.assertEqual(rep1["windows"]["15m"]["in"], 2)
            self.assertEqual(rep1["windows"]["30m"]["out"], 1)
            self.assertEqual(rep1["windows"]["1h"]["total"], 3)

            custom_win = {
                label: analytics_storage.empty_window_bucket()
                for label, _ in analytics_storage.ROLLING_WINDOWS
            }
            custom_win["1h"]["in"] = 5
            custom_win["1h"]["total"] = 5
            custom_win["1h"]["vehicles"]["in"] = 5
            custom_win["1h"]["vehicles"]["total"] = 5
            custom_win["1h"]["by_type"]["truck"]["in"] = 5
            custom_win["1h"]["by_type"]["truck"]["total"] = 5

            rep2 = store.save_report(
                camera_id="cam-london",
                camera_name="-London Piccadilly",
                location="",
                latitude=51.5101,
                longitude=-0.1342,
                engine="browser-wasm",
                windows=custom_win,
                note="+note-shift",
                saved_at=now_ts + 5.0,
            )

            all_reports = store.list_reports()
            self.assertEqual(len(all_reports), 2)
            self.assertEqual(all_reports[0]["id"], rep2["id"])
            lisbon_only = store.list_reports(camera_id="cam-lisbon")
            self.assertEqual([r["id"] for r in lisbon_only], [rep1["id"]])

            cam_lookup = {
                "cam-lisbon": {
                    "id": "cam-lisbon",
                    "name": "=SUM(1,2) Lisbon A5",
                    "location": "+Lisbon, Portugal",
                    "latitude": 38.7223,
                    "longitude": -9.1393,
                },
                "cam-london": {
                    "id": "cam-london",
                    "name": "-London Piccadilly",
                    "location": "\tLondon, United Kingdom",
                    "latitude": 51.5101,
                    "longitude": -0.1342,
                },
            }
            csv_text = store.build_export_csv(cam_lookup, include_events=True)
            reader = csv.DictReader(io.StringIO(csv_text))
            self.assertEqual(tuple(reader.fieldnames or ()), analytics_storage.EXPORT_CSV_COLUMNS)
            rows = list(reader)

            rep1_rows = [r for r in rows if r["record_type"] == "saved_report" and r["camera_id"] == "cam-lisbon"]
            self.assertEqual([r["window"] for r in rep1_rows], ["1m", "15m", "30m", "1h"])
            row_1h = next(r for r in rep1_rows if r["window"] == "1h")
            # Negative GPS longitude MUST stay numeric (never formula-prefixed)
            self.assertEqual(row_1h["latitude"], "38.7223")
            self.assertEqual(row_1h["longitude"], "-9.1393")
            self.assertEqual(row_1h["count_in"], "2")
            self.assertEqual(row_1h["count_out"], "1")
            self.assertEqual(row_1h["count_total"], "3")
            self.assertEqual(row_1h["vehicles_in"], "2")
            self.assertEqual(row_1h["people_out"], "1")
            self.assertEqual(row_1h["car_in"], "1")
            self.assertEqual(row_1h["bus_in"], "1")
            self.assertEqual(row_1h["person_out"], "1")

            # Formula-injection neutralization on text cells (=, +, -, @, \t, \r)
            self.assertEqual(row_1h["camera_name"], "'=SUM(1,2) Lisbon A5")
            self.assertEqual(row_1h["location"], "'+Lisbon, Portugal")
            self.assertEqual(row_1h["note"], "'@check-rush-hour")

            rep2_1h = next(
                r for r in rows if r["record_type"] == "saved_report" and r["camera_id"] == "cam-london" and r["window"] == "1h"
            )
            self.assertEqual(rep2_1h["camera_name"], "'-London Piccadilly")
            self.assertEqual(rep2_1h["location"], "'\tLondon, United Kingdom")
            self.assertEqual(rep2_1h["note"], "'+note-shift")
            self.assertEqual(rep2_1h["longitude"], "-0.1342")
            self.assertEqual(rep2_1h["truck_in"], "5")
            self.assertEqual(analytics_storage._csv_safe_text("\rcr-inject"), "'\rcr-inject")

            event_rows = [r for r in rows if r["record_type"] == "crossing_event"]
            self.assertEqual(len(event_rows), 3)
            self.assertTrue(all(r["longitude"] == "-9.1393" for r in event_rows))

            self.assertTrue(store.delete_report(rep2["id"]))
            self.assertFalse(store.delete_report(rep2["id"]))
            self.assertEqual(len(store.list_reports()), 1)
        finally:
            store.close()

    def test_server_location_saved_reports_csv_endpoint_and_public_gps(self) -> None:
        import csv
        import io

        # 1. Curated public camera GPS + location (including Space/orbit -> None)
        lisbon_pub = public_cameras.get_public_camera("pub-pt-lisbon-senhora-monte")
        self.assertIsNotNone(lisbon_pub)
        assert lisbon_pub is not None
        self.assertEqual(lisbon_pub["location"], "Lisbon, Portugal")
        self.assertAlmostEqual(lisbon_pub["latitude"], 38.7192, places=4)
        self.assertAlmostEqual(lisbon_pub["longitude"], -9.1328, places=4)

        piccadilly_pub = public_cameras.get_public_camera("pub-traffic-eu-uk-london-piccadilly")
        self.assertIsNotNone(piccadilly_pub)
        assert piccadilly_pub is not None
        self.assertEqual(piccadilly_pub["location"], "London, United Kingdom")
        self.assertAlmostEqual(piccadilly_pub["latitude"], 51.5101, places=4)
        self.assertAlmostEqual(piccadilly_pub["longitude"], -0.1342, places=4)

        goes_pub = public_cameras.get_public_camera("pub-sp-goes19-earth")
        self.assertIsNotNone(goes_pub)
        assert goes_pub is not None
        self.assertIsNone(goes_pub["latitude"])
        self.assertIsNone(goes_pub["longitude"])
        self.assertEqual(goes_pub["location"], "Earth Orbit, Space")

        search_res = public_cameras.search_public_cameras(query="lisbon", live_apis=False, limit=10)
        self.assertTrue(search_res["cameras"])
        for c in search_res["cameras"]:
            self.assertIn("location", c)
            self.assertIn("latitude", c)
            self.assertIn("longitude", c)

        # 2. Live open-data API GPS extractors (TfL, Caltrans, Finland Digitraffic, Singapore LTA)
        tfl_sample = [
            {
                "id": "JamCams_00001.04501",
                "commonName": "Piccadilly Circus",
                "lat": 51.510067,
                "lon": -0.133869,
                "additionalProperties": [
                    {"key": "available", "value": "true"},
                    {"key": "videoUrl", "value": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/test.mp4"},
                    {"key": "imageUrl", "value": "https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/test.jpg"},
                ],
            }
        ]
        with mock.patch.object(public_cameras, "_http_get_json", return_value=tfl_sample):
            tfl_cams = public_cameras._fetch_tfl_london()
        self.assertEqual(len(tfl_cams), 1)
        self.assertAlmostEqual(tfl_cams[0]["latitude"], 51.510067, places=5)
        self.assertAlmostEqual(tfl_cams[0]["longitude"], -0.133869, places=5)
        self.assertEqual(tfl_cams[0]["location"], "London, United Kingdom")

        caltrans_sample = {
            "data": [
                {
                    "cctv": {
                        "index": "101",
                        "inService": "true",
                        "location": {
                            "nearbyPlace": "Santa Monica",
                            "locationName": "I-10 McClure",
                            "latitude": "34.01012",
                            "longitude": "-118.49123",
                        },
                        "imageData": {
                            "streamingVideoURL": "https://wzmedia.dot.ca.gov/D7/test.m3u8",
                            "static": {"currentImageURL": "https://cwwp2.dot.ca.gov/data/d7/test.jpg"},
                        },
                    }
                }
            ]
        }
        with mock.patch.object(public_cameras, "_http_get_json", return_value=caltrans_sample):
            ct_cams = public_cameras._fetch_caltrans_district("D7", "https://example.invalid/d7.json")
        self.assertEqual(len(ct_cams), 1)
        self.assertAlmostEqual(ct_cams[0]["latitude"], 34.01012, places=5)
        self.assertAlmostEqual(ct_cams[0]["longitude"], -118.49123, places=5)

        fi_sample = {
            "features": [
                {
                    "geometry": {"type": "Point", "coordinates": [24.9384, 60.1699, 10.0]},
                    "properties": {
                        "collectionStatus": "GATHERING",
                        "name": "vt1_Helsinki_Center",
                        "presets": [{"id": "C0150101", "inCollection": True}],
                    },
                }
            ]
        }
        with mock.patch.object(public_cameras, "_http_get_json", return_value=fi_sample):
            fi_cams = public_cameras._fetch_digitraffic_fi()
        self.assertEqual(len(fi_cams), 1)
        self.assertAlmostEqual(fi_cams[0]["latitude"], 60.1699, places=4)
        self.assertAlmostEqual(fi_cams[0]["longitude"], 24.9384, places=4)

        sg_sample = {
            "items": [
                {
                    "cameras": [
                        {
                            "camera_id": "1001",
                            "image": "https://images.data.gov.sg/api/traffic-images/test.jpg",
                            "location": {"latitude": 1.295313, "longitude": 103.871146},
                        }
                    ]
                }
            ]
        }
        with mock.patch.object(public_cameras, "_http_get_json", return_value=sg_sample):
            sg_cams = public_cameras._fetch_singapore_lta()
        self.assertEqual(len(sg_cams), 1)
        self.assertAlmostEqual(sg_cams[0]["latitude"], 1.295313, places=5)
        self.assertAlmostEqual(sg_cams[0]["longitude"], 103.871146, places=5)
        self.assertEqual(sg_cams[0]["location"], "Singapore")

        # 3. Server endpoints: public add GPS copy, PUT/POST location, analytics/save, reports, export.csv
        cat_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: [],
            probe_fn=lambda cam: (True, 10.0, "ok"),
        )
        an_storage = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        inproc_srv = _InProcessDashboardServer(
            data_file=self.data_file,
            catalog_engine=cat_engine,
            analytics_storage_obj=an_storage,
        )
        try:
            st, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                "/api/public-cameras/add",
                {"id": "pub-pt-lisbon-senhora-monte"},
            )
            self.assertEqual(st, 201)
            added = json.loads(raw)
            cam_id = added["id"]
            self.assertEqual(set(added["camera"].keys()), EXPECTED_API_CAMERA_KEYS)
            self.assertEqual(added["location"], "Lisbon, Portugal")
            self.assertAlmostEqual(added["latitude"], 38.7192, places=4)
            self.assertAlmostEqual(added["longitude"], -9.1328, places=4)

            # Update location via PUT
            st, _, raw = _invoke_server_handler(
                inproc_srv,
                "PUT",
                f"/api/cameras/{cam_id}/location",
                {
                    "name": "Lisbon Central Overlook",
                    "location": "Alfama, Lisbon, Portugal",
                    "latitude": 38.7223,
                    "longitude": -9.1393,
                },
            )
            self.assertEqual(st, 200)
            updated = json.loads(raw)
            self.assertEqual(updated["name"], "Lisbon Central Overlook")
            self.assertEqual(updated["location"], "Alfama, Lisbon, Portugal")
            self.assertEqual(updated["latitude"], 38.7223)
            self.assertEqual(updated["longitude"], -9.1393)

            # Invalid GPS coordinate rejected with 400
            st, _, _ = _invoke_server_handler(
                inproc_srv,
                "PUT",
                f"/api/cameras/{cam_id}/location",
                {"latitude": 99.5},
            )
            self.assertEqual(st, 400)

            # Record a crossing event and save count report via POST /api/cameras/{id}/analytics/save
            an_storage.record_crossing(cam_id, "in", "car", confidence=0.95, track_id=7)
            st, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                f"/api/cameras/{cam_id}/analytics/save",
                {"engine": "yolo-onnx", "note": "morning-peak"},
            )
            self.assertEqual(st, 201)
            saved_rep = json.loads(raw)["report"]
            self.assertEqual(saved_rep["camera_name"], "Lisbon Central Overlook")
            self.assertEqual(saved_rep["location"], "Alfama, Lisbon, Portugal")
            self.assertEqual(saved_rep["latitude"], 38.7223)
            self.assertEqual(saved_rep["longitude"], -9.1393)
            self.assertEqual(saved_rep["windows"]["1m"]["in"], 1)

            # List saved reports
            st, _, raw = _invoke_server_handler(inproc_srv, "GET", f"/api/analytics/reports?camera_id={cam_id}")
            self.assertEqual(st, 200)
            rep_list = json.loads(raw)
            self.assertEqual(rep_list["count"], 1)
            self.assertEqual(rep_list["reports"][0]["id"], saved_rep["id"])

            # Export all data CSV
            st, hdrs, csv_bytes = _invoke_server_handler(inproc_srv, "GET", "/api/analytics/export.csv")
            self.assertEqual(st, 200)
            self.assertIn("text/csv", hdrs.get("content-type", ""))
            self.assertIn('filename="camguard_counts_all.csv"', hdrs.get("content-disposition", ""))
            rows = list(csv.DictReader(io.StringIO(csv_bytes.decode("utf-8"))))
            self.assertTrue(any(r["record_type"] == "saved_report" and r["window"] == "1h" and r["longitude"] == "-9.1393" for r in rows))
            self.assertTrue(any(r["record_type"] == "crossing_event" and r["object_type"] == "car" for r in rows))

            # Clear GPS via POST /api/cameras/{id}/location and delete report
            st, _, raw = _invoke_server_handler(
                inproc_srv,
                "POST",
                f"/api/cameras/{cam_id}/location",
                {"latitude": None, "longitude": None},
            )
            self.assertEqual(st, 200)
            self.assertIsNone(json.loads(raw)["latitude"])
            self.assertIsNone(json.loads(raw)["longitude"])

            st, _, raw = _invoke_server_handler(inproc_srv, "DELETE", f"/api/analytics/reports/{saved_rep['id']}")
            self.assertEqual(st, 200)
            self.assertTrue(json.loads(raw)["deleted"])

            st, _, _ = _invoke_server_handler(inproc_srv, "DELETE", f"/api/analytics/reports/{saved_rep['id']}")
            self.assertEqual(st, 404)
        finally:
            inproc_srv.close()


class TestGlobalLiveSearchAndCountryFilter(unittest.TestCase):
    """Verify expanded global non-UK/US HLS feeds, Italy Autostrade MP4 API, country facets/filtering, bilingual aliases, and diversified ranking."""

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self.data_dir = Path(self._tmpdir.name) / "data"
        self.data_file = self.data_dir / "cameras.json"
        self.db_file = self.data_dir / "analytics.db"

    def tearDown(self) -> None:
        self._tmpdir.cleanup()

    def test_global_non_uk_us_hls_feeds_autostrade_it_country_filter_aliases_and_diversity(self) -> None:
        # 1. Verify all 24 Portugal MEO Beachcam HLS cameras + 5 global non-UK/US HLS cameras
        expected_pt_slugs = {
            "carcavelos", "tamariz", "parede", "praiagrande", "santacruz", "fontedatelha",
            "sesimbra", "carvalhal", "saotorpes", "arrifana", "cordoama", "meiapraia",
            "alvor", "praiadarocha", "ferragudo", "carvoeiro", "armacaodepera", "vilamoura",
            "figueiradafoz", "torreira", "furadouro", "esmoriz", "espinho", "matosinhos",
        }
        curated = public_cameras.get_curated_cameras()
        by_id = {c["id"]: c for c in curated}
        pt_beachcams = [
            c for c in curated
            if c.get("provider") == "MEO Beachcam" and c.get("country") == "Portugal"
        ]
        self.assertEqual(len(pt_beachcams), 24)
        found_slugs = set()
        for cam in pt_beachcams:
            self.assertEqual(cam["stream_type"], "hls")
            self.assertEqual(cam["feed_category"], "live_on")
            self.assertEqual(cam["region"], "Portugal & Azores")
            self.assertIsNotNone(cam["latitude"])
            self.assertIsNotNone(cam["longitude"])
            self.assertTrue(cam["stream_url"].startswith("https://video-auth1.iol.pt/beachcam/"))
            self.assertTrue(cam["stream_url"].endswith("/playlist.m3u8"))
            slug = cam["stream_url"].split("/beachcam/", 1)[1].split("/", 1)[0]
            found_slugs.add(slug)
        self.assertEqual(found_slugs, expected_pt_slugs)

        global_hls_checks = {
            "pub-live-eu-es-catalonia-3cat": ("Spain", "Europe", "directes-tv-int.3catdirectes.cat"),
            "pub-live-eu-at-schladming-dachstein": ("Austria", "Europe", "m317.video-stream-hosting.de"),
            "pub-live-eu-it-south-tyrol-dolomites": ("Italy", "Europe", "iptv.peer.biz"),
            "pub-live-as-jp-weathernews-live": ("Japan", "Asia", "rch01e-alive-hls.akamaized.net"),
            "pub-live-space-iss-earth-live": ("Space", "Space / Earth", "linear-1224.frequency.stream"),
        }
        for cid, (exp_country, exp_region, exp_host) in global_hls_checks.items():
            self.assertIn(cid, by_id, f"Missing global HLS camera {cid}")
            cam = by_id[cid]
            self.assertEqual(cam["stream_type"], "hls")
            self.assertEqual(cam["feed_category"], "live_on")
            self.assertEqual(cam["country"], exp_country)
            self.assertEqual(cam["region"], exp_region)
            self.assertIn(exp_host, cam["stream_url"])
            if exp_country == "Space":
                self.assertIsNone(cam["latitude"])
                self.assertIsNone(cam["longitude"])
            else:
                self.assertIsNotNone(cam["latitude"])
                self.assertIsNotNone(cam["longitude"])

        # 2. Verify Italy Autostrade (autostrade_it) live MP4 parser + registry membership
        self.assertIn("autostrade_it", public_cameras._LIVE_VIDEO_API_KEYS)
        self.assertIn("autostrade_it", public_cameras._ALL_LIVE_REGISTRY)
        autostrade_sample = {
            "webcams": [
                {
                    "c_cam": "101",
                    "t_des_str": "A56 Tangenziale di Napoli",
                    "t_des_pub": "km 1+800 Dir. Pozzuoli",
                    "n_crd_lat": "40.8518",
                    "n_crd_lon": "14.2681",
                    "frames": {
                        "V": {"t_url": "abc123/napoli.mp4"},
                        "T": {"t_url": "abc123/napoli_thumb.jpg"},
                    },
                },
                {
                    "c_cam": "202",
                    "t_des_str": "A4 Milano-Brescia",
                    "t_des_pub": "Milano Cormano km 129+5",
                    "n_crd_lat": 45.5416,
                    "n_crd_lon": 9.1672,
                    "frames": {
                        "V": {"t_url": "/def456/milano.mp4"},
                        "F_0": {"t_url": "def456/milano_f0.jpg"},
                    },
                },
                {
                    "c_cam": "303",
                    "t_des_str": "A1 Milano-Napoli",
                    "t_des_pub": "No video frame",
                    "n_crd_lat": 41.9028,
                    "n_crd_lon": 12.4964,
                    "frames": {"T": {"t_url": "only_thumb.jpg"}},
                },
            ]
        }
        with mock.patch.object(public_cameras, "_http_get_json", return_value=autostrade_sample):
            it_cams = public_cameras._fetch_autostrade_it()
        self.assertEqual(len(it_cams), 2)
        self.assertEqual(it_cams[0]["stream_type"], "video")
        self.assertEqual(it_cams[0]["category"], "traffic")
        self.assertEqual(it_cams[0]["country"], "Italy")
        self.assertEqual(it_cams[0]["region"], "Europe")
        self.assertEqual(it_cams[0]["city"], "Naples")
        self.assertEqual(it_cams[0]["stream_url"], "https://video.autostrade.it/video-mp4_hq/abc123/napoli.mp4")
        self.assertEqual(it_cams[0]["snapshot_url"], "https://video.autostrade.it/video-mp4_hq/abc123/napoli_thumb.jpg")
        self.assertAlmostEqual(it_cams[0]["latitude"], 40.8518, places=4)
        self.assertAlmostEqual(it_cams[0]["longitude"], 14.2681, places=4)
        self.assertEqual(it_cams[1]["city"], "Milan")
        self.assertEqual(it_cams[1]["stream_url"], "https://video.autostrade.it/video-mp4_hq/def456/milano.mp4")
        self.assertEqual(it_cams[1]["snapshot_url"], "https://video.autostrade.it/video-mp4_hq/def456/milano_f0.jpg")

        # 3. Verify country-diversified Live Feed (Online) top 20 results (multiple non-UK/US countries!)
        live_on_res = public_cameras.search_public_cameras(
            feed_category="live_on",
            live_apis=False,
            limit=20,
        )
        top20_countries = {c["country"] for c in live_on_res["cameras"]}
        non_uk_us = top20_countries - {"United States", "United Kingdom"}
        self.assertGreaterEqual(
            len(non_uk_us),
            6,
            f"Expected >= 6 non-UK/US countries in Live Feed (Online) top 20, got {sorted(top20_countries)}",
        )
        for expected_c in ("Portugal", "Italy", "Spain", "Austria", "Brazil", "Japan", "Space"):
            self.assertIn(expected_c, top20_countries)

        # 4. Verify country filtering + countries facet list (sorted desc & computed BEFORE country filter)
        all_live_countries = live_on_res["countries"]
        self.assertIsInstance(all_live_countries, list)
        self.assertGreaterEqual(len(all_live_countries), 7)
        counts_seq = [item["count"] for item in all_live_countries]
        self.assertEqual(counts_seq, sorted(counts_seq, reverse=True))

        pt_live_res = public_cameras.search_public_cameras(
            feed_category="live_on",
            country="Portugal",
            live_apis=False,
            limit=60,
        )
        self.assertGreaterEqual(pt_live_res["total"], 24)
        self.assertTrue(all(c["country"] == "Portugal" for c in pt_live_res["cameras"]))
        # Countries facet list must still include other countries so dropdown remains populated!
        self.assertEqual(pt_live_res["countries"], all_live_countries)

        # 5. Verify bilingual Portuguese/Spanish/multilingual search aliases
        alias_expectations = {
            "espanha": "Spain",
            "italia": "Italy",
            "japao": "Japan",
            "lisboa": "Portugal",
            "brasil": "Brazil",
            "franca": "France",
            "alemanha": "Germany",
            "suica": "Switzerland",
            "londres": "United Kingdom",
            "nova iorque": "United States",
            "reino unido": "United Kingdom",
            "eua": "United States",
        }
        for q, exp_country in alias_expectations.items():
            res = public_cameras.search_public_cameras(query=q, live_apis=False, limit=20)
            self.assertGreater(res["total"], 0, f"Bilingual alias query '{q}' returned 0 results")
            self.assertTrue(
                any(c["country"] == exp_country for c in res["cameras"]),
                f"Expected '{exp_country}' in results for alias query '{q}', got {[c['country'] for c in res['cameras'][:5]]}",
            )
        praia_res = public_cameras.search_public_cameras(query="praia", live_apis=False, limit=30)
        self.assertGreaterEqual(praia_res["total"], 20)
        autoestrada_res = public_cameras.search_public_cameras(query="autoestrada", live_apis=False, limit=20)
        self.assertGreater(autoestrada_res["total"], 0)
        self.assertTrue(any(c["category"] == "traffic" for c in autoestrada_res["cameras"]))

        # 6. Verify local server.py & cloud api/index.py forward ?country= and return countries facet
        cat_engine = public_catalog_engine.PublicCatalogEngine(
            data_dir=self.data_dir,
            discover_fn=lambda: [],
            probe_fn=lambda cam: (True, 10.0, "ok"),
        )
        an_storage = analytics_storage.AnalyticsStorage(db_file=self.db_file)
        inproc_srv = _InProcessDashboardServer(
            data_file=self.data_file,
            catalog_engine=cat_engine,
            analytics_storage_obj=an_storage,
        )
        try:
            st, _, raw = _invoke_server_handler(
                inproc_srv,
                "GET",
                "/api/public-cameras?live_apis=0&feed_category=live_on&country=Portugal&limit=30",
            )
            self.assertEqual(st, 200)
            srv_payload = json.loads(raw)
            self.assertGreaterEqual(srv_payload["total"], 24)
            self.assertTrue(all(c["country"] == "Portugal" for c in srv_payload["cameras"]))
            self.assertIn("countries", srv_payload)
            self.assertGreaterEqual(len(srv_payload["countries"]), 7)
        finally:
            inproc_srv.close()

        import importlib.util

        api_path = CAM_DASHBOARD_DIR / "api" / "index.py"
        spec = importlib.util.spec_from_file_location("camguard_vercel_api_index_global_test", api_path)
        assert spec is not None and spec.loader is not None
        cloud_mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cloud_mod)
        cloud_st, _, cloud_raw = _invoke_vercel_handler(
            cloud_mod.handler,
            "GET",
            "/api/public-cameras?live_apis=0&feed_category=live_on&country=Japan&limit=10",
        )
        self.assertEqual(cloud_st, 200)
        cloud_payload = json.loads(cloud_raw)
        self.assertGreaterEqual(cloud_payload["total"], 1)
        self.assertTrue(all(c["country"] == "Japan" for c in cloud_payload["cameras"]))
        self.assertIn("countries", cloud_payload)
        self.assertGreaterEqual(len(cloud_payload["countries"]), 7)

        # 7. Verify UI wiring for #public-country-filter and .public-country-pill
        html_text = (CAM_DASHBOARD_DIR / "static" / "index.html").read_text(encoding="utf-8")
        css_text = (CAM_DASHBOARD_DIR / "static" / "styles.css").read_text(encoding="utf-8")
        js_text = (CAM_DASHBOARD_DIR / "static" / "app.js").read_text(encoding="utf-8")
        self.assertIn('id="public-country-filter"', html_text)
        self.assertIn('qs("public-country-filter")', js_text)
        self.assertIn(".public-country-select", css_text)
        self.assertIn(".public-country-pill", css_text)


if __name__ == "__main__":
    unittest.main()
