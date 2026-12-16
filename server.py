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
MODELS_DIR = BASE_DIR / "models"
PUBLIC_MODELS_DIR = BASE_DIR / "public" / "models"

if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

from analytics_storage import AnalyticsStorage
from camera_manager import (
    AuthRequiredError,
    CameraManager,
    CameraNotFoundError,
    PermissionRequiredError,
)
from storage import (
    CameraStorage,
    VALID_FEED_CATEGORIES,
    detect_stream_type,
    infer_feed_category,
    redact_secrets,
    utc_now_iso,
)
from traffic_analytics import AnalyticsManager

MAX_JSON_BODY_BYTES = 1024 * 1024  # 1 MiB

# Pre-register MIME types cleanly for offline serving
mimetypes.add_type("application/javascript; charset=utf-8", ".js")
mimetypes.add_type("application/javascript; charset=utf-8", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")
mimetypes.add_type("text/css; charset=utf-8", ".css")
mimetypes.add_type("image/svg+xml", ".svg")

_CAM_ID_RE = re.compile(r"^/api/cameras/([^/]+)$")
_CAM_ACTION_RE = re.compile(r"^/api/cameras/([^/]+)/(credentials|toggle|permission|stream|snapshot|analytics|location)$")
_CAM_ANALYTICS_ACTION_RE = re.compile(r"^/api/cameras/([^/]+)/analytics/(start|stop|reset|line|save)$")
_ANALYTICS_REPORT_ID_RE = re.compile(r"^/api/analytics/reports/(\d+)$")
_MODEL_FILENAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$")
_ALLOWED_MODEL_EXTENSIONS: dict[str, str] = {
    ".onnx": "application/octet-stream",
    ".json": "application/json; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
    ".mjs": "application/javascript; charset=utf-8",
    ".wasm": "application/wasm",
}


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


def _create_default_catalog_engine(data_dir: Path) -> Any:
    """Create a PublicCatalogEngine backed by `data_dir/public_catalog.json` if available."""
    try:
        mod = importlib.import_module("public_catalog_engine")
        engine_cls = getattr(mod, "PublicCatalogEngine", None)
        if engine_cls is not None:
            return engine_cls(data_dir=data_dir)
    except Exception:
        pass
    return None


def _get_engine_extra_cameras(catalog_engine: Any) -> list[dict[str, Any]] | None:
    if catalog_engine is None:
        return None
    getter = getattr(catalog_engine, "get_merged_cameras", None) or getattr(
        catalog_engine, "list_catalog_cameras", None
    )
    if callable(getter):
        try:
            cams = getter()
            if isinstance(cams, list):
                return cams
        except Exception:
            pass
    return None


def _compute_feed_category_counts(cameras: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "live_on": 0,
        "live_intermittent": 0,
        "static_refresh": 0,
        "offline_disabled": 0,
    }
    for cam in cameras:
        if not isinstance(cam, dict):
            continue
        cat = str(cam.get("feed_category") or "").strip().lower()
        if cat not in counts:
            cat = infer_feed_category(
                stream_type=str(cam.get("stream_type") or ""),
                transmitting=bool(cam.get("transmitting", not cam.get("disabled", False))),
                disabled=bool(cam.get("disabled", False)),
                intermittent=bool(cam.get("intermittent", False)),
                consecutive_failures=int(cam.get("consecutive_failures", 0) or 0),
            )
        counts[cat] += 1
    return counts


def _compute_country_facets_fallback(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    counts: dict[str, int] = {}
    display: dict[str, str] = {}
    for cam in cameras:
        if not isinstance(cam, dict):
            continue
        raw = str(cam.get("country") or "").strip()
        if not raw:
            continue
        key = raw.lower()
        counts[key] = counts.get(key, 0) + 1
        display.setdefault(key, raw)
    return [
        {"name": display[k], "count": cnt}
        for k, cnt in sorted(counts.items(), key=lambda kv: (-kv[1], display[kv[0]].lower()))
    ]


def _call_public_search(
    search_fn: Callable[..., dict[str, Any]],
    query: str = "",
    region: str = "",
    limit: int = 60,
    live_only: bool = False,
    feed_category: str = "",
    include_disabled: bool = False,
    extra_cameras: list[dict[str, Any]] | None = None,
    live_apis: bool | None = None,
    country: str = "",
) -> dict[str, Any]:
    """Invoke public camera search cleanly across both legacy and upgraded signatures."""
    effective_live_only = bool(live_only or region.strip().lower() == "live video")
    norm_cat = str(feed_category or "").strip().lower()
    if norm_cat not in VALID_FEED_CATEGORIES:
        norm_cat = ""
    norm_country = str(country or "").strip()
    if norm_country.lower() in ("all", "all countries"):
        norm_country = ""
    effective_include_disabled = bool(include_disabled or norm_cat == "offline_disabled")

    params: set[str] = set()
    has_var_kw = False
    try:
        sig = inspect.signature(search_fn)
        params = set(sig.parameters.keys())
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except (TypeError, ValueError):
        params = set()
        has_var_kw = False

    def _supports(name: str) -> bool:
        return has_var_kw or name in params

    kwargs: dict[str, Any] = {
        "query": query,
        "region": region if (_supports("live_only") or region.strip().lower() != "live video") else "",
        "limit": limit,
    }
    if _supports("live_only"):
        kwargs["live_only"] = effective_live_only
    if _supports("feed_category"):
        kwargs["feed_category"] = norm_cat
    if _supports("include_disabled"):
        kwargs["include_disabled"] = effective_include_disabled
    if _supports("extra_cameras") and extra_cameras is not None:
        kwargs["extra_cameras"] = extra_cameras
    if _supports("live_apis") and live_apis is not None:
        kwargs["live_apis"] = live_apis
    if _supports("country"):
        kwargs["country"] = norm_country

    result = dict(search_fn(**kwargs))

    if isinstance(result.get("cameras"), list):
        cams_list = [dict(c) for c in result["cameras"] if isinstance(c, dict)]
        # Ensure feed_category / transmitting / disabled fields exist on every item
        for c in cams_list:
            disabled_flag = bool(c.get("disabled", False) or c.get("transmitting") is False)
            c.setdefault("disabled", disabled_flag)
            c.setdefault("transmitting", not disabled_flag)
            if not c.get("feed_category") or c.get("feed_category") not in VALID_FEED_CATEGORIES:
                c["feed_category"] = infer_feed_category(
                    stream_type=str(c.get("stream_type") or ""),
                    transmitting=bool(c["transmitting"]),
                    disabled=bool(c["disabled"]),
                    intermittent=bool(c.get("intermittent", False)),
                    consecutive_failures=int(c.get("consecutive_failures", 0) or 0),
                )

        if "feed_category_counts" not in result:
            result["feed_category_counts"] = _compute_feed_category_counts(cams_list)

        filtered = cams_list
        if not _supports("live_only") and effective_live_only:
            filtered = [
                c
                for c in filtered
                if str(c.get("stream_type") or "").strip().lower() in _PUBLIC_LIVE_VIDEO_TYPES
            ]
        if not _supports("include_disabled") and not effective_include_disabled:
            filtered = [c for c in filtered if not c.get("disabled") and c.get("feed_category") != "offline_disabled"]
        if not _supports("feed_category") and norm_cat:
            filtered = [c for c in filtered if c.get("feed_category") == norm_cat]
        if "countries" not in result:
            result["countries"] = _compute_country_facets_fallback(filtered)
        if not _supports("country") and norm_country:
            target_country = norm_country.lower()
            filtered = [
                c for c in filtered if str(c.get("country") or "").strip().lower() == target_country
            ]

        result["cameras"] = filtered
        if (
            not _supports("live_only")
            or not _supports("feed_category")
            or not _supports("include_disabled")
            or (norm_country and not _supports("country"))
        ):
            if len(filtered) != len(cams_list) and "total" in result:
                result["total"] = len(filtered)

    if "countries" not in result:
        result["countries"] = []

    if "feed_category_counts" not in result:
        result["feed_category_counts"] = {
            "live_on": 0,
            "live_intermittent": 0,
            "static_refresh": 0,
            "offline_disabled": 0,
        }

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
    feed_category: str = "",
    include_disabled: bool = False,
    extra_cameras: list[dict[str, Any]] | None = None,
    live_apis: bool | None = None,
    country: str = "",
) -> dict[str, Any]:
    """Dynamically load and call `public_cameras.search_public_cameras`."""
    pub_mod = importlib.import_module("public_cameras")
    search_fn = getattr(pub_mod, "search_public_cameras", None)
    if search_fn is None:
        raise RuntimeError("public_cameras.py does not export search_public_cameras()")
    return _call_public_search(
        search_fn,
        query=query,
        region=region,
        limit=limit,
        live_only=live_only,
        feed_category=feed_category,
        include_disabled=include_disabled,
        extra_cameras=extra_cameras,
        live_apis=live_apis,
        country=country,
    )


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
        models_dir: Path = MODELS_DIR,
        public_models_dir: Path | None = None,
        discover_fn: Callable[..., list[dict[str, Any]] | dict[str, Any]] | None = None,
        public_search_fn: Callable[..., dict[str, Any]] | None = None,
        catalog_engine: Any = None,
        analytics_storage: AnalyticsStorage | None = None,
        analytics_manager: AnalyticsManager | None = None,
        quiet: bool = False,
    ) -> None:
        self.storage = storage
        self.camera_manager = camera_manager
        self.static_dir = Path(static_dir).resolve()
        self.models_dir = Path(models_dir).resolve()
        if public_models_dir is not None:
            self.public_models_dir = Path(public_models_dir).resolve()
        elif self.models_dir == MODELS_DIR.resolve():
            self.public_models_dir = PUBLIC_MODELS_DIR.resolve()
        else:
            self.public_models_dir = (self.models_dir.parent / "public" / "models").resolve()
        self.discover_fn = discover_fn or _default_discover_network
        self.public_search_fn = public_search_fn or _default_search_public_cameras
        self.catalog_engine = (
            catalog_engine
            if catalog_engine is not None
            else _create_default_catalog_engine(storage.data_file.parent)
        )
        self.analytics_storage = (
            analytics_storage
            if analytics_storage is not None
            else AnalyticsStorage(db_file=storage.data_file.parent / "analytics.db")
        )
        self.analytics_manager = (
            analytics_manager
            if analytics_manager is not None
            else AnalyticsManager(
                camera_manager=camera_manager,
                storage=self.analytics_storage,
                models_dir=self.models_dir,
            )
        )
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
            self.analytics_manager.stop_all()
        except Exception:
            pass
        try:
            self.analytics_storage.close()
        except Exception:
            pass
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

    def _serve_static_file(self, rel_path: str, head_only: bool = False) -> None:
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
        if not head_only:
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    def _serve_model_file(self, raw_rel_path: str, head_only: bool = False) -> None:
        """Safely serve local ONNX/WASM/JS/JSON assets from `public/models/` and `models/`."""
        raw_tail = raw_rel_path or ""
        decoded = unquote(raw_tail)
        if (
            not decoded
            or "/" in raw_tail
            or "\\" in raw_tail
            or "/" in decoded
            or "\\" in decoded
            or ".." in raw_tail
            or ".." in decoded
            or "\x00" in decoded
            or not _MODEL_FILENAME_RE.match(decoded)
        ):
            self._send_error_json(HTTPStatus.BAD_REQUEST, "invalid_path", "Invalid model filename.")
            return

        ext = Path(decoded).suffix.lower()
        ctype = _ALLOWED_MODEL_EXTENSIONS.get(ext)
        if not ctype:
            self._send_error_json(
                HTTPStatus.FORBIDDEN,
                "forbidden",
                "Only .onnx, .json, .js, .mjs, and .wasm files may be served from /models/.",
            )
            return

        models_root = Path(self.server.models_dir).resolve()
        explicit_public = getattr(self.server, "public_models_dir", None)
        public_root = (
            Path(explicit_public).resolve()
            if explicit_public is not None
            else (models_root.parent / "public" / "models").resolve()
        )
        candidate_roots: list[Path] = [models_root]
        if public_root not in candidate_roots:
            candidate_roots.append(public_root)

        target: Path | None = None
        for root in candidate_roots:
            try:
                cand = (root / decoded).resolve()
            except OSError:
                continue
            if cand.is_relative_to(root) and cand.is_file():
                target = cand
                break

        if target is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Model asset not found: {decoded}")
            return

        try:
            content_len = target.stat().st_size
            content = b"" if head_only else target.read_bytes()
            if not head_only:
                content_len = len(content)
        except OSError:
            self._send_error_json(HTTPStatus.INTERNAL_SERVER_ERROR, "read_error", "Unable to read model asset.")
            return

        self.send_response(HTTPStatus.OK)
        self._send_security_headers()
        self.send_header("Content-Type", ctype)
        self.send_header("Cache-Control", "public, max-age=86400")
        self.send_header("Content-Length", str(content_len))
        self.send_header("Connection", "close")
        self.end_headers()
        if not head_only:
            try:
                self.wfile.write(content)
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

    # ---- HTTP Verb Dispatch ----

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self.send_header("Allow", "GET, HEAD, POST, PUT, DELETE, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_HEAD(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        if path in ("/", "/index.html"):
            self._serve_static_file("index.html", head_only=True)
            return
        if path.startswith("/static/"):
            self._serve_static_file(unquote(path[len("/static/"):]), head_only=True)
            return
        if path.startswith("/models/"):
            self._serve_model_file(path[len("/models/"):], head_only=True)
            return
        if path in ("/styles.css", "/app.js", "/traffic_counter.js", "/hls.min.js", "/favicon.ico"):
            self._serve_static_file(path.lstrip("/"), head_only=True)
            return

        status = HTTPStatus.OK if path in ("/api/health", "/api/analytics/status") else HTTPStatus.NOT_FOUND
        self.send_response(status)
        self._send_security_headers()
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
        if path.startswith("/models/"):
            self._serve_model_file(path[len("/models/"):])
            return
        if path in ("/styles.css", "/app.js", "/traffic_counter.js", "/hls.min.js", "/favicon.ico"):
            self._serve_static_file(path.lstrip("/"))
            return

        # Health & Analytics Status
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

        if path == "/api/analytics/status":
            self._send_json(HTTPStatus.OK, self.server.analytics_manager.get_capabilities())
            return

        if path == "/api/analytics/reports":
            self._handle_list_analytics_reports(query)
            return

        if path == "/api/analytics/export.csv":
            self._handle_export_analytics_csv(query)
            return

        if path == "/api/public-cameras":
            self._handle_public_cameras_search(query)
            return

        if path == "/api/public-cameras/refresh/status":
            self._handle_public_cameras_refresh_status()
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
        m_rep = _ANALYTICS_REPORT_ID_RE.match(path)
        if m_rep:
            report_id = int(m_rep.group(1))
            self._handle_delete_analytics_report(report_id)
            return

        m_id = _CAM_ID_RE.match(path)
        if m_id:
            cam_id = unquote(m_id.group(1))
            cam = self.server.camera_manager.get_sanitized_camera(cam_id)
            if cam is None:
                self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
                return
            self._send_json(HTTPStatus.OK, {**cam, "camera": cam})
            return

        # Streaming, snapshot & analytics routes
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
            if action == "analytics":
                self._handle_get_camera_analytics(cam_id)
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

        if path == "/api/public-cameras/refresh":
            self._handle_public_cameras_refresh()
            return

        if path == "/api/cameras":
            self._handle_add_camera()
            return

        m_an = _CAM_ANALYTICS_ACTION_RE.match(path)
        if m_an:
            cam_id = unquote(m_an.group(1))
            an_action = m_an.group(2)
            if an_action == "start":
                self._handle_analytics_start(cam_id)
                return
            if an_action == "stop":
                self._handle_analytics_stop(cam_id)
                return
            if an_action == "reset":
                self._handle_analytics_reset(cam_id)
                return
            if an_action == "line":
                self._handle_analytics_line(cam_id)
                return
            if an_action == "save":
                self._handle_analytics_save(cam_id)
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
            if action == "location":
                self._handle_update_location(cam_id)
                return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_PUT(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        m_an = _CAM_ANALYTICS_ACTION_RE.match(path)
        if m_an:
            cam_id = unquote(m_an.group(1))
            an_action = m_an.group(2)
            if an_action == "line":
                self._handle_analytics_line(cam_id)
                return

        m_act = _CAM_ACTION_RE.match(path)
        if m_act:
            cam_id = unquote(m_act.group(1))
            action = m_act.group(2)
            if action == "location":
                self._handle_update_location(cam_id)
                return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_DELETE(self) -> None:
        parsed = urlsplit(self.path)
        path = parsed.path

        m_rep = _ANALYTICS_REPORT_ID_RE.match(path)
        if m_rep:
            report_id = int(m_rep.group(1))
            self._handle_delete_analytics_report(report_id)
            return

        m_id = _CAM_ID_RE.match(path)
        if m_id:
            cam_id = unquote(m_id.group(1))
            try:
                self.server.analytics_manager.stop_camera(cam_id)
            except Exception:
                pass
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
        country = (query.get("country") or [""])[0].strip()
        if country.lower() in ("all", "all countries"):
            country = ""
        live_only_raw = (query.get("live_only") or [""])[0].strip().lower()
        live_only = live_only_raw in ("1", "true", "yes", "on") or region.lower() == "live video"
        feed_category = (query.get("feed_category") or [""])[0].strip().lower()
        if feed_category not in VALID_FEED_CATEGORIES:
            feed_category = ""
        include_disabled_raw = (query.get("include_disabled") or [""])[0].strip().lower()
        include_disabled = include_disabled_raw in ("1", "true", "yes", "on") or feed_category == "offline_disabled"
        live_apis_param = (query.get("live_apis") or [""])[0].strip().lower()
        live_apis: bool | None = None
        if live_apis_param:
            live_apis = live_apis_param not in ("0", "false", "no", "off")
        limit_raw = (query.get("limit") or ["60"])[0]
        try:
            limit = max(1, min(200, int(limit_raw)))
        except (TypeError, ValueError):
            limit = 60

        extra_cameras = _get_engine_extra_cameras(self.server.catalog_engine)

        try:
            payload = _call_public_search(
                self.server.public_search_fn,
                query=q,
                region=region,
                limit=limit,
                live_only=live_only,
                feed_category=feed_category,
                include_disabled=include_disabled,
                extra_cameras=extra_cameras,
                live_apis=live_apis,
                country=country,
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

        if self.server.catalog_engine is not None and callable(getattr(self.server.catalog_engine, "get_status", None)):
            try:
                payload["refresh_status"] = self.server.catalog_engine.get_status()
            except Exception:
                pass

        self._send_json(HTTPStatus.OK, payload)

    def _handle_public_cameras_refresh(self) -> None:
        engine = self.server.catalog_engine
        if engine is None:
            self._send_error_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "catalog_engine_unavailable",
                "Public catalog discovery engine is not available.",
            )
            return

        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        try:
            verify_sample = max(1, min(500, int(body.get("verify_sample", 80))))
        except (TypeError, ValueError):
            verify_sample = 80
        discover_apis = bool(body.get("discover_apis", True))

        try:
            status = engine.start_background_refresh(
                verify_sample=verify_sample,
                discover_apis=discover_apis,
            )
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "refresh_failed",
                f"Failed to start public camera refresh: {exc}",
            )
            return

        self._send_json(HTTPStatus.ACCEPTED, dict(status))

    def _handle_public_cameras_refresh_status(self) -> None:
        engine = self.server.catalog_engine
        if engine is None:
            self._send_json(
                HTTPStatus.OK,
                {
                    "running": False,
                    "stage": "unavailable",
                    "started_at": None,
                    "finished_at": None,
                    "checked": 0,
                    "total_to_check": 0,
                    "added": 0,
                    "updated": 0,
                    "disabled": 0,
                    "pruned_3d": 0,
                    "catalog_total": 0,
                    "last_error": None,
                },
            )
            return

        try:
            status = engine.get_status()
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "refresh_status_failed",
                f"Failed to read refresh status: {exc}",
            )
            return

        self._send_json(HTTPStatus.OK, dict(status))

    def _handle_add_public_camera(self) -> None:
        try:
            body = self._read_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        pub_id = str(body.get("id") or "").strip()
        stream_url = str(body.get("stream_url") or "").strip()
        snapshot_url = str(body.get("snapshot_url") or "").strip()

        # Allow callers to pass only {"id": "pub-..."} and resolve from catalog_engine or public_cameras
        if pub_id and not stream_url and not snapshot_url:
            resolved: dict[str, Any] | None = None
            if self.server.catalog_engine is not None and callable(getattr(self.server.catalog_engine, "get_camera", None)):
                try:
                    found = self.server.catalog_engine.get_camera(pub_id)
                    if isinstance(found, dict):
                        resolved = found
                except Exception:
                    pass
            if resolved is None:
                try:
                    pub_mod = importlib.import_module("public_cameras")
                    get_pub = getattr(pub_mod, "get_public_camera", None)
                    if callable(get_pub):
                        extra_cams = _get_engine_extra_cameras(self.server.catalog_engine)
                        sig = inspect.signature(get_pub)
                        if "extra_cameras" in sig.parameters and extra_cams is not None:
                            found = get_pub(pub_id, extra_cameras=extra_cams)
                        else:
                            found = get_pub(pub_id)
                        if isinstance(found, dict):
                            resolved = found
                except Exception:
                    pass
            if isinstance(resolved, dict):
                merged = dict(resolved)
                merged.update({k: v for k, v in body.items() if v not in (None, "")})
                body = merged
                stream_url = str(body.get("stream_url") or "").strip()
                snapshot_url = str(body.get("snapshot_url") or "").strip()

        # Reject adding disabled / offline non-transmitting cameras unless explicitly forced
        is_marked_disabled = (
            bool(body.get("disabled", False))
            or body.get("transmitting") is False
            or str(body.get("feed_category") or "").strip().lower() == "offline_disabled"
        )
        if is_marked_disabled and not bool(body.get("force", False)):
            self._send_error_json(
                HTTPStatus.CONFLICT,
                "camera_disabled",
                "This public camera is currently offline/disabled (not transmitting). Pass force=true to add anyway.",
            )
            return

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
        explicit_location = str(body.get("location") or "").strip()
        if explicit_location:
            location_label = explicit_location
        elif city and country:
            location_label = city if city.lower() == country.lower() else f"{city}, {country}"
        else:
            location_label = city or country or region

        raw_feed_cat = str(body.get("feed_category") or "").strip().lower()
        feed_category = infer_feed_category(
            stream_type=stream_type,
            explicit=raw_feed_cat if raw_feed_cat in VALID_FEED_CATEGORIES else None,
            transmitting=True,
            disabled=False,
            intermittent=bool(body.get("intermittent", False)),
        )

        add_payload = {
            "id": pub_id or None,
            "name": name,
            "vendor": provider,
            "model": model_label,
            "location": location_label,
            "latitude": body.get("latitude"),
            "longitude": body.get("longitude"),
            "stream_url": effective_stream_url,
            "snapshot_url": snapshot_url,
            "stream_type": stream_type,
            "feed_category": feed_category,
            "transmitting": True,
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

    # ---- Traffic & People Analytics endpoints ----

    def _handle_get_camera_analytics(self, cam_id: str) -> None:
        if self.server.storage.get_camera(cam_id) is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        payload = self.server.analytics_manager.get_camera_analytics(cam_id)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_analytics_start(self, cam_id: str) -> None:
        cam = self.server.camera_manager.get_sanitized_camera(cam_id)
        if cam is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return

        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        # Auto-enable the camera when permitted/authed so background analytics gets live frames
        if not cam.get("enabled"):
            try:
                self.server.camera_manager.turn_on(cam_id)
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

        try:
            payload = self.server.analytics_manager.start_camera(cam_id, config=body)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        self._send_json(HTTPStatus.OK, payload)

    def _handle_analytics_stop(self, cam_id: str) -> None:
        if self.server.storage.get_camera(cam_id) is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        payload = self.server.analytics_manager.stop_camera(cam_id)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_analytics_reset(self, cam_id: str) -> None:
        if self.server.storage.get_camera(cam_id) is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        payload = self.server.analytics_manager.reset_camera(cam_id)
        self._send_json(HTTPStatus.OK, payload)

    def _handle_analytics_line(self, cam_id: str) -> None:
        if self.server.storage.get_camera(cam_id) is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        line = body.get("line") if "line" in body else None
        invert_direction = body.get("invert_direction") if "invert_direction" in body else None
        extra_keys = ("count_people", "count_vehicles", "confidence", "estimate_subtypes")
        extra_config = {k: body[k] for k in extra_keys if k in body}

        try:
            payload = self.server.analytics_manager.update_line(
                cam_id,
                line=line,
                invert_direction=invert_direction,
                extra_config=extra_config or None,
            )
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        self._send_json(HTTPStatus.OK, payload)

    def _handle_update_location(self, cam_id: str) -> None:
        if self.server.storage.get_camera(cam_id) is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        kwargs: dict[str, Any] = {}
        for key in ("name", "location", "latitude", "longitude"):
            if key in body:
                kwargs[key] = body[key]

        try:
            updated = self.server.storage.update_location(cam_id, **kwargs)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        if updated is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return

        cam = self.server.camera_manager.get_sanitized_camera(cam_id)
        assert cam is not None
        self._send_json(HTTPStatus.OK, {**cam, "camera": cam})

    def _handle_analytics_save(self, cam_id: str) -> None:
        cam = self.server.camera_manager.get_sanitized_camera(cam_id)
        if cam is None:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Camera '{cam_id}' not found.")
            return
        try:
            body = self._read_json_body(optional=True)
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        live_state: dict[str, Any] = {}
        need_live = ("engine" not in body or not body.get("engine")) or ("in_frame" not in body)
        if need_live:
            try:
                live_state = self.server.analytics_manager.get_camera_analytics(cam_id) or {}
            except Exception:
                live_state = {}

        camera_name = str(body.get("camera_name") or "").strip() or str(cam.get("name") or cam_id)
        location = (
            str(body.get("location") or "").strip()
            if "location" in body and body.get("location") is not None
            else str(cam.get("location") or "").strip()
        )
        latitude = body["latitude"] if "latitude" in body else cam.get("latitude")
        longitude = body["longitude"] if "longitude" in body else cam.get("longitude")
        engine = str(body.get("engine") or "").strip() or str(live_state.get("engine") or "")
        windows = body.get("windows") if isinstance(body.get("windows"), dict) else None
        in_frame = (
            body.get("in_frame")
            if isinstance(body.get("in_frame"), dict)
            else (live_state.get("in_frame") if isinstance(live_state.get("in_frame"), dict) else None)
        )
        note = str(body.get("note") or "").strip()

        try:
            report = self.server.analytics_storage.save_report(
                camera_id=cam_id,
                camera_name=camera_name,
                location=location,
                latitude=latitude,
                longitude=longitude,
                engine=engine,
                windows=windows,
                in_frame=in_frame,
                note=note,
            )
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        self._send_json(HTTPStatus.CREATED, {"report": report})

    def _handle_list_analytics_reports(self, query: dict[str, list[str]]) -> None:
        camera_id = (query.get("camera_id") or [""])[0].strip() or None
        limit_raw = (query.get("limit") or ["500"])[0]
        try:
            limit = max(1, min(5000, int(limit_raw)))
        except (TypeError, ValueError):
            limit = 500
        reports = self.server.analytics_storage.list_reports(camera_id=camera_id, limit=limit)
        self._send_json(HTTPStatus.OK, {"reports": reports, "count": len(reports)})

    def _handle_delete_analytics_report(self, report_id: int) -> None:
        deleted = self.server.analytics_storage.delete_report(report_id)
        if not deleted:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Report '{report_id}' not found.")
            return
        self._send_json(HTTPStatus.OK, {"deleted": True, "id": report_id})

    def _handle_export_analytics_csv(self, query: dict[str, list[str]]) -> None:
        camera_id = (query.get("camera_id") or [""])[0].strip() or None
        include_events_raw = (query.get("include_events") or ["1"])[0].strip().lower()
        include_events = include_events_raw not in ("0", "false", "no", "off")
        camera_lookup = {
            cam["id"]: cam
            for cam in self.server.camera_manager.list_sanitized_cameras()
            if isinstance(cam, dict) and cam.get("id")
        }
        csv_text = self.server.analytics_storage.build_export_csv(
            camera_lookup,
            camera_id=camera_id,
            include_events=include_events,
        )
        body = csv_text.encode("utf-8")
        self.send_response(HTTPStatus.OK)
        self._send_security_headers()
        self.send_header("Content-Type", "text/csv; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Disposition", 'attachment; filename="camguard_counts_all.csv"')
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        try:
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass


def create_server(
    host: str = "127.0.0.1",
    port: int = 8787,
    data_file: str | Path | None = None,
    static_dir: Path = STATIC_DIR,
    models_dir: Path = MODELS_DIR,
    public_models_dir: Path | None = None,
    discover_fn: Callable[..., list[dict[str, Any]] | dict[str, Any]] | None = None,
    public_search_fn: Callable[..., dict[str, Any]] | None = None,
    catalog_engine: Any = None,
    analytics_storage: AnalyticsStorage | None = None,
    analytics_manager: AnalyticsManager | None = None,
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
        models_dir=models_dir,
        public_models_dir=public_models_dir,
        discover_fn=discover_fn,
        public_search_fn=public_search_fn,
        catalog_engine=catalog_engine,
        analytics_storage=analytics_storage,
        analytics_manager=analytics_manager,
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
