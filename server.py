#!/usr/bin/env python3
"""CamGuard NVR — Local Security Camera Dashboard HTTP Server & REST API.

Runs on Python 3 standard library (`http.server.ThreadingHTTPServer`).
Default address: http://127.0.0.1:8787 (override with HOST/PORT env vars or CLI flags).
"""

from __future__ import annotations

import argparse
import atexit
import importlib
import inspect
import json
import mimetypes
import os
import re
import signal
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.parse import parse_qs, unquote, urlsplit

BASE_DIR = Path(__file__).resolve().parent
STATIC_DIR = BASE_DIR / "static"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from camera_manager import (
    AuthRequiredError,
    CameraManager,
    CameraNotFoundError,
    PermissionRequiredError,
)
from storage import CameraStorage, detect_stream_type, redact_secrets, utc_now_iso

MAX_JSON_BODY_BYTES = 1024 * 1024  # 1 MiB

# Pre-register MIME types cleanly for offline serving
mimetypes.add_type("application/javascript; charset=utf-8", ".js")
mimetypes.add_type("text/css; charset=utf-8", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

_CAM_ID_RE = re.compile(r"^/api/cameras/([^/]+)$")
_CAM_ACTION_RE = re.compile(r"^/api/cameras/([^/]+)/(credentials|toggle|permission|stream|snapshot)$")


def _default_discover_cameras(subnet: str | None = None, timeout: float = 4.0) -> list[dict[str, Any]]:
    """Dynamically load and call `scanner.discover_cameras`."""
    scanner = importlib.import_module("scanner")
    discover_fn = getattr(scanner, "discover_cameras", None)
    if discover_fn is None:
        raise RuntimeError("scanner.py does not export discover_cameras()")
    return list(discover_fn(subnet=subnet, timeout=timeout))


def _default_discover_network(
    subnet: str | None = None,
    timeout: float = 4.0,
) -> dict[str, list[dict[str, Any]]]:
    """Dynamically load and call `scanner.discover_network` with fallback to `discover_cameras`."""
    scanner = importlib.import_module("scanner")
    discover_net = getattr(scanner, "discover_network", None)
    if callable(discover_net):
        res = discover_net(subnet=subnet, timeout=timeout, include_local=True)
        if isinstance(res, dict):
            return {
                "cameras": list(res.get("cameras") or []),
                "mobile_devices": list(res.get("mobile_devices") or []),
            }
        if isinstance(res, (list, tuple)):
            return {"cameras": list(res), "mobile_devices": []}
    return {
        "cameras": _default_discover_cameras(subnet=subnet, timeout=timeout),
        "mobile_devices": [],
    }


_PUBLIC_LIVE_VIDEO_TYPES = ("hls", "mjpeg", "video")


def _call_public_search(
    search_fn: Callable[..., dict[str, Any]],
    query: str = "",
    region: str = "",
    limit: int = 60,
    live_only: bool = False,
) -> dict[str, Any]:
    """Invoke public camera search cleanly across both old and live_only-aware signatures."""
    effective_live_only = bool(live_only or region.strip().lower() == "live video")
    accepts_live_only = False
    try:
        sig = inspect.signature(search_fn)
        accepts_live_only = "live_only" in sig.parameters or any(
            param.kind == inspect.Parameter.VAR_KEYWORD for param in sig.parameters.values()
        )
    except (TypeError, ValueError):
        accepts_live_only = False

    if accepts_live_only:
        result = dict(search_fn(query=query, region=region, limit=limit, live_only=effective_live_only))
    else:
        compat_region = "" if region.strip().lower() == "live video" else region
        result = dict(search_fn(query=query, region=compat_region, limit=limit))
        if effective_live_only and isinstance(result.get("cameras"), list):
            all_cams = list(result["cameras"])
            live_cams = [
                c for c in all_cams
                if isinstance(c, dict)
                and str(c.get("stream_type") or "").strip().lower() in _PUBLIC_LIVE_VIDEO_TYPES
            ]
            result["cameras"] = live_cams
            if "total" in result:
                result["total"] = len(live_cams)

    if "live_video_count" not in result and isinstance(result.get("cameras"), list):
        result["live_video_count"] = sum(
            1
            for c in result["cameras"]
            if isinstance(c, dict)
            and str(c.get("stream_type") or "").strip().lower() in _PUBLIC_LIVE_VIDEO_TYPES
        )
    return result


def _default_search_public_cameras(
    query: str = "",
    region: str = "",
    limit: int = 60,
    live_only: bool = False,
) -> dict[str, Any]:
    """Dynamically load and call `public_cameras.search_public_cameras`."""
    pub_mod = importlib.import_module("public_cameras")
    search_fn = getattr(pub_mod, "search_public_cameras", None)
    if search_fn is None:
        raise RuntimeError("public_cameras.py does not export search_public_cameras()")
    return _call_public_search(search_fn, query=query, region=region, limit=limit, live_only=live_only)


class CamDashboardServer(ThreadingHTTPServer):
    """Multi-threaded HTTP server holding shared storage, camera manager, and scan state."""

    daemon_threads = True
    allow_reuse_address = True

    def __init__(
        self,
        server_address: tuple[str, int],
        storage: CameraStorage,
        camera_manager: CameraManager,
        static_dir: Path = STATIC_DIR,
        discover_fn: Callable[..., list[dict[str, Any]] | dict[str, Any]] | None = None,
        public_search_fn: Callable[..., dict[str, Any]] | None = None,
        quiet: bool = False,
    ) -> None:
        self.storage = storage
        self.camera_manager = camera_manager
        self.static_dir = Path(static_dir).resolve()
        self.discover_fn = discover_fn or _default_discover_network
        self.public_search_fn = public_search_fn or _default_search_public_cameras
        self.quiet = quiet

        self._scan_lock = threading.Lock()
        self._scanning = False
        self._shutdown_called = False
        super().__init__(server_address, CamDashboardRequestHandler)

    @property
    def is_scanning(self) -> bool:
        with self._scan_lock:
            return self._scanning

    def run_scan(self, subnet: str | None = None, timeout: float = 4.0) -> dict[str, Any]:
        with self._scan_lock:
            if self._scanning:
                raise RuntimeError("scan_in_progress")
            self._scanning = True
        try:
            raw_result = self.discover_fn(subnet=subnet, timeout=timeout)
            if isinstance(raw_result, dict):
                discovered_cameras = list(raw_result.get("cameras") or [])
                discovered_mobiles = list(raw_result.get("mobile_devices") or [])
            elif isinstance(raw_result, (list, tuple)):
                discovered_cameras = list(raw_result)
                discovered_mobiles = []
            else:
                discovered_cameras = []
                discovered_mobiles = []

            scan_ts = utc_now_iso()
            self.storage.merge_discovered(discovered_cameras, scan_time=scan_ts)
            stored_mobiles = self.storage.set_mobile_devices(discovered_mobiles, scan_time=scan_ts)
            return {
                "cameras": self.camera_manager.list_sanitized_cameras(),
                "mobile_devices": stored_mobiles,
                "scanning": False,
                "last_scan": self.storage.get_last_scan(),
                "discovered_count": len(discovered_cameras),
                "mobile_discovered_count": len(stored_mobiles),
            }
        finally:
            with self._scan_lock:
                self._scanning = False

    def close_all(self) -> None:
        if self._shutdown_called:
            return
        self._shutdown_called = True
        try:
            self.camera_manager.shutdown()
        except Exception:
            pass
        try:
            self.server_close()
        except Exception:
            pass


class CamDashboardRequestHandler(BaseHTTPRequestHandler):
    """HTTP handler for static UI assets, REST API, MJPEG streams, and JPEG snapshots."""

    protocol_version = "HTTP/1.1"
    server: CamDashboardServer  # type: ignore[assignment]

    def log_message(self, fmt: str, *args: Any) -> None:
        if getattr(self.server, "quiet", False):
            return
        # Never log query secrets or credentials
        msg = redact_secrets(fmt % args if args else fmt)
        sys.stderr.write(f"[cam-dashboard] {self.address_string()} - {msg}\n")

    # ---- Response helpers ----

    def _send_security_headers(self) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")

    def _send_json(self, status: int, payload: dict[str, Any]) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._send_security_headers()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, error_code: str, message: str, extra: dict[str, Any] | None = None) -> None:
        payload: dict[str, Any] = {
            "error": error_code,
            "message": redact_secrets(message),
        }
        if extra:
            payload.update(extra)
        self._send_json(status, payload)

    def _read_json_body(self, optional: bool = False) -> dict[str, Any]:
        length_hdr = self.headers.get("Content-Length")
        if not length_hdr:
            if optional:
                return {}
            return {}
        try:
            length = int(length_hdr)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length < 0 or length > MAX_JSON_BODY_BYTES:
            raise ValueError("Request body exceeds maximum allowed size.")
        if length == 0:
            return {}
        raw = self.rfile.read(length)
        if not raw.strip():
            return {}
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError("Request body must be valid JSON.") from exc
        if not isinstance(data, dict):
            raise ValueError("JSON body must be an object.")
        return data

    def _serve_static_file(self, rel_path: str) -> None:
        clean_rel = rel_path.lstrip("/")
        if not clean_rel:
            clean_rel = "index.html"
        static_root = self.server.static_dir
        try:
            target = (static_root / clean_rel).resolve()
        except OSError:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "invalid_path", "Invalid path.")
            return

        if not target.is_relative_to(static_root) or not target.is_file():
            if clean_rel == "favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.send_header("Content-Length", "0")
                self.send_header("Connection", "close")
                self.end_headers()
                return
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Static asset not found: {clean_rel}")
            return

        try:
            content = target.read_bytes()
        except OSError:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "read_error", "Unable to read asset.")
            return

        ctype, _ = mimetypes.guess_type(str(target))
        if not ctype:
            ctype = "application/octet-stream"
        elif ctype.startswith("text/") and "charset=" not in ctype:
            ctype = f"{ctype}; charset=utf-8"

        self.send_response(HTTPStatus.OK)
        self._send_security_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(content)

    # ---- HTTP Verb Dispatch ----

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, POST, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path
        query = parse_qs(parsed.query)

        # Static UI routes
        if path in ("/", "/index.html"):
            self._serve_static_file("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static_file(unquote(path[len("/static/"):]))
            return
        if path in ("/styles.css", "/app.js", "/favicon.ico"):
            self._serve_static_file(path.lstrip("/"))
            return

        # Health & Camera list
        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "ffmpeg": self.server.camera_manager.has_ffmpeg,
                    "camera_count": self.server.storage.camera_count(),
                    "mobile_device_count": self.server.storage.mobile_device_count(),
                },
            )
            return

        if path == "/api/public-cameras":
            self._handle_public_cameras_search(query)
            return

        if path == "/api/mobile-devices":
            mobiles = self.server.storage.list_mobile_devices()
            self._send_json(
                HTTPStatus.OK,
                {
                    "mobile_devices": mobiles,
                    "count": len(mobiles),
                    "scanning": self.server.is_scanning,
                    "last_scan": self.server.storage.get_last_scan(),
                },
            )
            return

        if path == "/api/cameras":
            self._send_json(
                HTTPStatus.OK,
                {
                    "cameras": self.server.camera_manager.list_sanitized_cameras(),
                    "mobile_devices": self.server.storage.list_mobile_devices(),
                    "scanning": self.server.is_scanning,
                    "last_scan": self.server.storage.get_last_scan(),
                },
            )
            return

        # Single camera lookup
        m_id = _CAM_ID_RE.match(path)
        if m_id:
            cam_id = unquote(m_id.group(1))
            cam = self.server.camera_manager.get_sanitized_camera(cam_id)
            if cam is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
                return
            self._send_json(HTTPStatus.OK, {**cam, "camera": cam})
            return

        # Streaming & snapshot routes
        m_act = _CAM_ACTION_RE.match(path)
        if m_act:
            cam_id = unquote(m_act.group(1))
            action = m_act.group(2)
            if action == "stream":
                self._handle_stream(cam_id)
                return
            if action == "snapshot":
                download = query.get("download", ["0"])[0] in ("1", "true", "yes")
                self._handle_snapshot(cam_id, download=download)
                return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        if path == "/api/scan":
            self._handle_scan()
            return

        if path == "/api/public-cameras/add":
            self._handle_add_public_camera()
            return

        if path == "/api/cameras":
            self._handle_add_camera()
            return

        m_act = _CAM_ACTION_RE.match(path)
        if m_act:
            cam_id = unquote(m_act.group(1))
            action = m_act.group(2)
            if action == "credentials":
                self._handle_credentials(cam_id)
                return
            if action == "toggle":
                self._handle_toggle(cam_id)
                return
            if action == "permission":
                self._handle_permission(cam_id)
                return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_DELETE(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        m_id = _CAM_ID_RE.match(path)
        if m_id:
            cam_id = unquote(m_id.group(1))
            removed = self.server.camera_manager.remove_camera(cam_id)
            if not removed:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
                return
            self._send_json(HTTPStatus.OK, {"deleted": True, "id": cam_id})
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    # ---- Endpoint implementations ----

    def _handle_scan(self) -> None:
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        subnet = body.get("subnet")
        if subnet is not None:
            subnet = str(subnet).strip() or None
        timeout_raw = body.get("timeout", 4.0)
        try:
            timeout = max(1.0, min(30.0, float(timeout_raw)))
        except (TypeError, ValueError):
            timeout = 4.0

        try:
            result = self.server.run_scan(subnet=subnet, timeout=timeout)
        except RuntimeError as exc:
            if str(exc) == "scan_in_progress":
                self._send_error_json(
                    HTTPStatus.CONFLICT,
                    "scan_in_progress",
                    "A network scan is already running.",
                )
                return
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "scan_failed", str(exc))
            return
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "scan_failed", f"Network scan failed: {exc}")
            return

        self._send_json(HTTPStatus.OK, result)

    def _handle_add_camera(self) -> None:
        try:
            body = self._read_json_body()
            rec = self.server.storage.add_camera(body)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return
        except Exception as exc:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "add_failed", f"Failed to add camera: {exc}")
            return

        cam_id = rec["id"]
        if rec.get("enabled"):
            try:
                cam = self.server.camera_manager.turn_on(cam_id)
            except (AuthRequiredError, PermissionRequiredError):
                self.server.storage.set_enabled(cam_id, False)
                cam = self.server.camera_manager.get_sanitized_camera(cam_id)
        else:
            cam = self.server.camera_manager.get_sanitized_camera(cam_id)

        assert cam is not None
        self._send_json(HTTPStatus.CREATED, {**cam, "camera": cam})

    def _handle_public_cameras_search(self, query: dict[str, list[str]]) -> None:
        q = (query.get("q") or [""])[0].strip()
        region = (query.get("region") or [""])[0].strip()
        if region.lower() == "all":
            region = ""
        live_only_raw = (query.get("live_only") or [""])[0].strip().lower()
        live_only = live_only_raw in ("1", "true", "yes", "on") or region.lower() == "live video"
        limit_raw = (query.get("limit") or ["60"])[0]
        try:
            limit = max(1, min(200, int(limit_raw)))
        except (TypeError, ValueError):
            limit = 60

        try:
            payload = _call_public_search(
                self.server.public_search_fn,
                query=q,
                region=region,
                limit=limit,
                live_only=live_only,
            )
        except ModuleNotFoundError:
            self._send_error_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "public_catalog_unavailable",
                "Public cameras catalog module is not installed.",
            )
            return
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "public_search_failed",
                f"Failed to search public cameras: {exc}",
            )
            return

        self._send_json(HTTPStatus.OK, payload)

    def _handle_add_public_camera(self) -> None:
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        pub_id = str(body.get("id") or "").strip()
        stream_url = str(body.get("stream_url") or "").strip()
        snapshot_url = str(body.get("snapshot_url") or "").strip()

        # Allow callers to pass only {"id": "pub-..."} and resolve from public_cameras catalog
        if pub_id and not stream_url and not snapshot_url:
            try:
                pub_mod = importlib.import_module("public_cameras")
                get_pub = getattr(pub_mod, "get_public_camera", None)
                resolved = get_pub(pub_id) if callable(get_pub) else None
                if isinstance(resolved, dict):
                    merged = dict(resolved)
                    merged.update({k: v for k, v in body.items() if v not in (None, "")})
                    body = merged
                    stream_url = str(body.get("stream_url") or "").strip()
                    snapshot_url = str(body.get("snapshot_url") or "").strip()
            except Exception:
                pass

        if not stream_url and not snapshot_url:
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "bad_request",
                "Public camera payload must include stream_url, snapshot_url, or a valid public camera id.",
            )
            return

        # Public cameras MUST only use http:// or https:// URLs (never local devices or file/rtsp schemes)
        def _is_valid_public_http_url(u: str) -> bool:
            try:
                p = urlsplit(u)
            except ValueError:
                return False
            return p.scheme.lower() in ("http", "https") and bool(p.netloc)

        if stream_url and not _is_valid_public_http_url(stream_url):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "bad_request",
                "Public camera stream_url must use http:// or https://.",
            )
            return
        if snapshot_url and not _is_valid_public_http_url(snapshot_url):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "bad_request",
                "Public camera snapshot_url must use http:// or https://.",
            )
            return

        name = str(body.get("name") or "").strip() or "Public Camera"
        city = str(body.get("city") or "").strip()
        country = str(body.get("country") or "").strip()
        region = str(body.get("region") or "").strip()
        provider = str(body.get("provider") or "Public Webcam").strip()
        raw_stream_type = str(body.get("stream_type") or "").strip().lower()
        effective_stream_url = stream_url or snapshot_url
        stream_type = detect_stream_type(
            stream_url=effective_stream_url,
            snapshot_url=snapshot_url,
            explicit_type=raw_stream_type,
        )

        # Deduplicate if already added with the same public ID or identical public stream URL
        existing_id: str | None = None
        if pub_id:
            normalized_pub_id = pub_id if pub_id.startswith("cam-") else f"cam-{pub_id}"
            for candidate_id in (pub_id, normalized_pub_id):
                if self.server.storage.get_camera(candidate_id) is not None:
                    existing_id = candidate_id
                    break
        if existing_id is None:
            for existing in self.server.storage.list_cameras():
                if existing.get("is_public") and (
                    (stream_url and existing.get("stream_url") == stream_url)
                    or (snapshot_url and not stream_url and existing.get("snapshot_url") == snapshot_url)
                ):
                    existing_id = existing["id"]
                    break

        if existing_id is not None:
            cam = self.server.camera_manager.turn_on(existing_id)
            self._send_json(HTTPStatus.OK, {**cam, "camera": cam, "already_added": True})
            return

        protocols = ["public"]
        if stream_type == "hls":
            protocols.append("hls")
        elif stream_type == "mjpeg":
            protocols.append("mjpeg")
        elif stream_type == "video":
            protocols.append("video")
        elif stream_type == "snapshot":
            protocols.extend(["snapshot", "http"])
        else:
            protocols.append("http")

        location_parts = [p for p in (city, country, region) if p]
        model_label = ", ".join(location_parts[:2]) if location_parts else region

        add_payload = {
            "id": pub_id or None,
            "name": name,
            "vendor": provider,
            "model": model_label,
            "stream_url": effective_stream_url,
            "snapshot_url": snapshot_url,
            "stream_type": stream_type,
            "protocols": protocols,
            "discovery_sources": ["public_catalog"],
            "confidence": "high",
            "requires_auth": False,
            "requires_permission": False,
            "permission_granted": False,
            "is_public": True,
            "enabled": True,
        }

        try:
            rec = self.server.storage.add_camera(add_payload)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        cam_id = rec["id"]
        cam = self.server.camera_manager.turn_on(cam_id)
        self._send_json(HTTPStatus.CREATED, {**cam, "camera": cam, "already_added": False})

    def _handle_credentials(self, cam_id: str) -> None:
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        username = body.get("username") if "username" in body else None
        password = body.get("password") if "password" in body else None
        stream_url = body.get("stream_url") if "stream_url" in body else None
        snapshot_url = body.get("snapshot_url") if "snapshot_url" in body else None
        turn_on = bool(body.get("turn_on", True))

        updated = self.server.storage.update_credentials(
            cam_id=cam_id,
            username=username,
            password=password,
            stream_url=stream_url,
            snapshot_url=snapshot_url,
        )
        if updated is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return

        if updated.get("requires_permission") and not updated.get("permission_granted"):
            self.server.camera_manager.turn_off(cam_id)

        if turn_on:
            try:
                cam = self.server.camera_manager.turn_on(cam_id, restart=True)
            except AuthRequiredError as exc:
                self._send_error_json(
                    HTTPStatus.UNAUTHORIZED,
                    "auth_required",
                    str(exc),
                    extra={"camera_id": cam_id},
                )
                return
            except PermissionRequiredError as exc:
                self._send_error_json(
                    HTTPStatus.FORBIDDEN,
                    "permission_required",
                    str(exc),
                    extra={"camera_id": cam_id},
                )
                return
        else:
            cam = self.server.camera_manager.get_sanitized_camera(cam_id)

        assert cam is not None
        self._send_json(HTTPStatus.OK, {**cam, "camera": cam})

    def _handle_permission(self, cam_id: str) -> None:
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        if "granted" not in body or not isinstance(body["granted"], bool):
            self._send_error_json(
                HTTPStatus.BAD_REQUEST,
                "bad_request",
                "Request body must include boolean field 'granted'.",
            )
            return

        granted = bool(body["granted"])
        turn_on = bool(body.get("turn_on", False))

        try:
            cam = self.server.camera_manager.set_permission(cam_id, granted=granted, turn_on=turn_on)
        except CameraNotFoundError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        except AuthRequiredError as exc:
            self._send_error_json(
                HTTPStatus.UNAUTHORIZED,
                "auth_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return
        except PermissionRequiredError as exc:
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "permission_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return

        self._send_json(HTTPStatus.OK, {**cam, "camera": cam})

    def _handle_toggle(self, cam_id: str) -> None:
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        existing = self.server.storage.get_camera(cam_id)
        if existing is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return

        if "enabled" in body:
            target_enabled = bool(body["enabled"])
        else:
            target_enabled = not bool(existing.get("enabled", False))

        try:
            if target_enabled:
                cam = self.server.camera_manager.turn_on(cam_id)
            else:
                cam = self.server.camera_manager.turn_off(cam_id)
        except CameraNotFoundError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        except AuthRequiredError as exc:
            self._send_error_json(
                HTTPStatus.UNAUTHORIZED,
                "auth_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return
        except PermissionRequiredError as exc:
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "permission_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return

        self._send_json(HTTPStatus.OK, {**cam, "camera": cam})

    def _handle_stream(self, cam_id: str) -> None:
        cam = self.server.camera_manager.get_sanitized_camera(cam_id)
        if cam is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return

        if cam.get("requires_permission") and not cam.get("permission_granted"):
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "permission_required",
                "Permission is required before connecting to this camera.",
                extra={"camera_id": cam_id},
            )
            return

        if not cam["enabled"]:
            if cam["requires_auth"] and not cam["has_credentials"]:
                self._send_error_json(
                    HTTPStatus.UNAUTHORIZED,
                    "auth_required",
                    "Admin credentials are required to stream this camera.",
                    extra={"camera_id": cam_id},
                )
            else:
                self._send_error_json(
                    HTTPStatus.SERVICE_UNAVAILABLE,
                    "camera_off",
                    "Camera is turned off.",
                    extra={"camera_id": cam_id},
                )
            return

        self.send_response(HTTPStatus.OK)
        self._send_security_headers()
        self.send_header("Content-Type", "multipart/x-mixed-replace; boundary=frame")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate, max-age=0")
        self.send_header("Pragma", "no-cache")
        self.send_header("Connection", "close")
        self.end_headers()

        try:
            for jpeg_bytes in self.server.camera_manager.iter_frames(cam_id, timeout=15.0):
                header = (
                    b"--frame\r\n"
                    b"Content-Type: image/jpeg\r\n"
                    + f"Content-Length: {len(jpeg_bytes)}\r\n\r\n".encode("ascii")
                )
                self.wfile.write(header)
                self.wfile.write(jpeg_bytes)
                self.wfile.write(b"\r\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
            pass

    def _handle_snapshot(self, cam_id: str, download: bool = False) -> None:
        try:
            frame = self.server.camera_manager.get_snapshot(cam_id, timeout=4.0)
        except CameraNotFoundError:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        except AuthRequiredError as exc:
            self._send_error_json(
                HTTPStatus.UNAUTHORIZED,
                "auth_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return
        except PermissionRequiredError as exc:
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "permission_required",
                str(exc),
                extra={"camera_id": cam_id},
            )
            return

        if not frame:
            self._send_error_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "no_frame",
                "No snapshot frame is currently available for this camera.",
                extra={"camera_id": cam_id},
            )
            return

        safe_name = re.sub(r"[^a-zA-Z0-9._-]+", "_", cam_id) or "camera"
        disposition = "attachment" if download else "inline"

        self.send_response(HTTPStatus.OK)
        self._send_security_headers()
        self.send_header("Content-Type", "image/jpeg")
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Content-Disposition", f'{disposition}; filename="{safe_name}-snapshot.jpg"')
        self.send_header("Content-Length", str(len(frame)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(frame)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def create_server(
    host: str = "127.0.0.1",
    port: int = 8787,
    data_file: str | Path | None = None,
    static_dir: Path = STATIC_DIR,
    discover_fn: Callable[..., list[dict[str, Any]] | dict[str, Any]] | None = None,
    public_search_fn: Callable[..., dict[str, Any]] | None = None,
    quiet: bool = False,
    start_enabled: bool = True,
) -> CamDashboardServer:
    """Create and configure a CamDashboardServer instance."""
    storage = CameraStorage(data_file=data_file)
    manager = CameraManager(storage=storage)
    if start_enabled:
        manager.start_enabled_cameras()
    return CamDashboardServer(
        server_address=(host, port),
        storage=storage,
        camera_manager=manager,
        static_dir=static_dir,
        discover_fn=discover_fn,
        public_search_fn=public_search_fn,
        quiet=quiet,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="CamGuard NVR Local Security Camera Dashboard Server")
    parser.add_argument("--host", default=os.environ.get("HOST", "127.0.0.1"), help="Bind host (default: 127.0.0.1)")
    parser.add_argument(
        "--port",
        type=int,
        default=int(os.environ.get("PORT", "8787")),
        help="Bind port (default: 8787)",
    )
    parser.add_argument(
        "--data-file",
        default=os.environ.get("DATA_FILE") or None,
        help="Path to cameras.json storage file",
    )
    parser.add_argument("--quiet", action="store_true", help="Suppress HTTP request logging")
    args = parser.parse_args(argv)

    server = create_server(
        host=args.host,
        port=args.port,
        data_file=args.data_file,
        quiet=args.quiet,
    )

    atexit.register(server.close_all)

    def _handle_signal(signum: int, _frame: Any) -> None:
        threading.Thread(target=server.shutdown, daemon=True).start()

    signal.signal(signal.SIGINT, _handle_signal)
    signal.signal(signal.SIGTERM, _handle_signal)

    actual_host, actual_port = server.server_address
    ffmpeg_status = "available" if server.camera_manager.has_ffmpeg else "not found (RTSP disabled)"
    print(f"CamGuard NVR Dashboard running at http://{actual_host}:{actual_port}")
    print(f"FFmpeg: {ffmpeg_status} | Storage: {server.storage.data_file}")
    sys.stdout.flush()

    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.close_all()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
