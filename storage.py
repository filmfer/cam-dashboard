"""Secure per-camera configuration and credential storage for CamGuard NVR.

Security guarantees:
- Persists to cam-dashboard/data/cameras.json with 0o700 on data/ and 0o600 on the file.
- Never includes plaintext passwords in sanitized API representations.
- Strips embedded user:pass@ credentials from stored/returned URLs and redacts secrets from text.
- No default-password lists, credential spraying, or auth bypasses.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable
from urllib.parse import quote, unquote, urlsplit, urlunsplit

from file_utils import replace_with_retry

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_FILE = BASE_DIR / "data" / "cameras.json"

_CREDENTIAL_URL_RE = re.compile(
    r"((?:rtsp|rtsps|http|https)://)(?:[^\s/:?#]+:[^\s/]+|[^\s/:?#]+)@",
    re.IGNORECASE,
)

_HOSTPORT_PATH_RE = re.compile(r"^(\[[0-9a-fA-F:]+\]|[A-Za-z0-9._-]+)(?::\d{1,5})?(?:/|$|\?|#)")

VALID_STREAM_TYPES: tuple[str, ...] = (
    "hls",
    "mjpeg",
    "video",
    "rtsp",
    "local",
    "demo",
    "snapshot",
)
VALID_FEED_CATEGORIES: tuple[str, ...] = (
    "live_on",
    "live_intermittent",
    "static_refresh",
    "offline_disabled",
)
_UNSET = object()
VALID_MOBILE_DEVICE_TYPES: tuple[str, ...] = (
    "phone",
    "tablet",
    "mobile",
)
VALID_CONFIDENCE_LEVELS: tuple[str, ...] = (
    "high",
    "medium",
    "low",
)
_MAC_SEP_RE = re.compile(r"^[0-9a-fA-F]{1,2}(?:[:-][0-9a-fA-F]{1,2}){5}$")
_MAC_PLAIN_RE = re.compile(r"^[0-9a-fA-F]{12}$")
LIVE_VIDEO_STREAM_TYPES: tuple[str, ...] = (
    "hls",
    "mjpeg",
    "video",
    "rtsp",
    "local",
    "demo",
)

_VIDEO_EXTENSIONS: tuple[str, ...] = (
    ".mp4",
    ".webm",
    ".m4v",
    ".mov",
    ".mkv",
    ".ogv",
    ".flv",
)
_IMAGE_EXTENSIONS: tuple[str, ...] = (
    ".jpg",
    ".jpeg",
    ".png",
    ".webp",
    ".bmp",
    ".gif",
)
_MJPEG_PATH_HINTS: tuple[str, ...] = (
    "/mjpg/",
    "/mjpeg",
    "/mjpegfeed",
    "/videofeed",
    "/video.cgi",
    "/nphmotionjpeg",
    "/axis-cgi/mjpg",
    "/cgi-bin/mjpg",
)
_SNAPSHOT_PATH_HINTS: tuple[str, ...] = (
    "snapshot",
    "/snap",
    "/picture",
    "/shot",
    "getimage",
    "/still",
    "/current",
)


def detect_stream_type(
    stream_url: str = "",
    snapshot_url: str = "",
    protocols: Iterable[str] | None = None,
    explicit_type: str | None = None,
) -> str:
    """Detect canonical stream_type: hls | mjpeg | video | rtsp | local | demo | snapshot."""
    clean_stream, _, _ = strip_url_credentials(stream_url or "")
    clean_snap, _, _ = strip_url_credentials(snapshot_url or "")
    low_stream = clean_stream.strip().lower()
    low_snap = clean_snap.strip().lower()
    path_part = low_stream.split("?", 1)[0].split("#", 1)[0]
    protos = {str(p).strip().lower() for p in (protocols or ()) if p}
    exp = str(explicit_type or "").strip().lower()

    if low_stream.startswith(("test://", "demo://")):
        return "demo"
    if low_stream.startswith(("avfoundation://", "v4l2://")):
        return "local"
    if low_stream.startswith(("rtsp://", "rtsps://")):
        return "rtsp"

    if low_stream.startswith(("http://", "https://")):
        if path_part.endswith(".m3u8") or ".m3u8/" in path_part:
            return "hls"
        if path_part.endswith(_VIDEO_EXTENSIONS):
            return "video"

    if exp in VALID_STREAM_TYPES:
        return exp

    if "hls" in protos:
        return "hls"
    if "video" in protos or "mp4" in protos:
        return "video"
    if "mjpeg" in protos:
        return "mjpeg"
    if "rtsp" in protos:
        return "rtsp"
    if "local" in protos or "avfoundation" in protos or "v4l2" in protos:
        return "local"
    if "demo" in protos:
        return "demo"

    if low_stream.startswith(("http://", "https://")):
        if path_part.endswith((".mjpg", ".mjpeg")) or path_part.endswith("/faststream.jpg"):
            return "mjpeg"
        if path_part.endswith(_IMAGE_EXTENSIONS):
            return "snapshot"
        if any(hint in path_part for hint in _MJPEG_PATH_HINTS) or path_part.endswith("/video"):
            return "mjpeg"
        if "snapshot" in protos or "http-snapshot" in protos:
            return "snapshot"
        if any(hint in path_part for hint in _SNAPSHOT_PATH_HINTS):
            return "snapshot"
        if low_snap and low_stream == low_snap:
            return "snapshot"
        return "mjpeg"

    if low_snap.startswith(("http://", "https://")):
        return "snapshot"
    if "snapshot" in protos or "http-snapshot" in protos:
        return "snapshot"
    return "snapshot"


def infer_feed_category(
    stream_type: str = "",
    explicit: str | None = None,
    *,
    transmitting: bool = True,
    disabled: bool = False,
    intermittent: bool = False,
    consecutive_failures: int = 0,
) -> str:
    """Return canonical feed_category: live_on | live_intermittent | static_refresh | offline_disabled."""
    if disabled or not transmitting:
        return "offline_disabled"

    exp = str(explicit or "").strip().lower()
    st = str(stream_type or "").strip().lower()

    if exp in ("live_on", "live_intermittent", "static_refresh"):
        if exp == "live_on" and (intermittent or consecutive_failures > 0):
            return "live_intermittent"
        return exp

    if st == "snapshot":
        return "static_refresh"
    if st == "video" or intermittent or consecutive_failures > 0:
        return "live_intermittent"
    if st in LIVE_VIDEO_STREAM_TYPES:
        return "live_on"
    return "static_refresh"



def utc_now_iso() -> str:
    """Return current UTC timestamp in ISO-8601 format."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_coordinate(
    value: Any,
    *,
    field: str = "coordinate",
    min_val: float = -180.0,
    max_val: float = 180.0,
) -> float | None:
    """Validate and parse a GPS coordinate into float or None (to clear)."""
    if value is None:
        return None
    if isinstance(value, str) and not value.strip():
        return None
    if isinstance(value, bool):
        raise ValueError(f"{field} must be a valid number between {min_val:g} and {max_val:g}.")
    try:
        num = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{field} must be a valid number between {min_val:g} and {max_val:g}.") from exc
    if not math.isfinite(num) or num < min_val or num > max_val:
        raise ValueError(f"{field} must be between {min_val:g} and {max_val:g}.")
    return float(num)


def _safe_coord(value: Any, *, min_val: float, max_val: float) -> float | None:
    try:
        return parse_coordinate(value, min_val=min_val, max_val=max_val)
    except ValueError:
        return None


def strip_url_credentials(url: str) -> tuple[str, str, str]:
    """Strip embedded username/password from a URL.

    Handles special characters like `#`, `?`, `@`, and `/` inside unencoded
    embedded passwords by splitting the `scheme://authority/rest` structure before
    falling back to `urlsplit()`.

    Returns (clean_url, extracted_username, extracted_password).
    """
    if not url or not isinstance(url, str):
        return "", "", ""
    raw = url.strip()
    if not raw or "://" not in raw:
        return raw, "", ""

    scheme, after_scheme = raw.split("://", 1)
    if not scheme or not after_scheme:
        return raw, "", ""

    slash_idx = after_scheme.find("/")
    if slash_idx == -1:
        authority_part = after_scheme
        rest = ""
    else:
        authority_part = after_scheme[:slash_idx]
        rest = after_scheme[slash_idx:]

    if "@" in authority_part:
        userinfo, host_part = authority_part.rsplit("@", 1)
        # Guard against no-path query/fragment containing '@' (e.g. http://host?email=a@b.com)
        before_qf = userinfo.split("?", 1)[0].split("#", 1)[0]
        is_query_at = (not rest) and (("?" in userinfo) or ("#" in userinfo)) and (":" not in before_qf)
        if not is_query_at and host_part:
            if ":" in userinfo:
                raw_user, raw_pass = userinfo.split(":", 1)
            else:
                raw_user, raw_pass = userinfo, ""
            clean = f"{scheme}://{host_part}{rest}"
            return clean, unquote(raw_user), unquote(raw_pass)

    # Secondary check: unencoded '/' inside password (e.g. rtsp://admin:p/s@192.168.1.55:554/stream)
    if "@" in after_scheme and ":" in authority_part:
        _, maybe_port = authority_part.split(":", 1)
        is_valid_port = maybe_port.isdigit() and 0 <= int(maybe_port) <= 65535
        if not is_valid_port:
            # Find the last '@' whose right-hand side begins with a valid host[:port](/|$|?|#)
            search_end = len(after_scheme)
            while True:
                at_idx = after_scheme.rfind("@", 0, search_end)
                if at_idx == -1:
                    break
                candidate_host_rest = after_scheme[at_idx + 1 :]
                if _HOSTPORT_PATH_RE.match(candidate_host_rest):
                    userinfo = after_scheme[:at_idx]
                    raw_user, raw_pass = userinfo.split(":", 1)
                    clean = f"{scheme}://{candidate_host_rest}"
                    return clean, unquote(raw_user), unquote(raw_pass)
                search_end = at_idx

    return raw, "", ""


def inject_url_credentials(url: str, username: str = "", password: str = "") -> str:
    """Inject user-supplied credentials into a URL in memory ONLY.

    Never persist or log the returned string.
    """
    clean, _, _ = strip_url_credentials(url)
    if not clean or "://" not in clean:
        return clean
    if not username and not password:
        return clean
    try:
        parsed = urlsplit(clean)
    except ValueError:
        return clean

    hostname = parsed.hostname or ""
    if not hostname:
        return clean
    if ":" in hostname and not hostname.startswith("["):
        host_part = f"[{hostname}]"
    else:
        host_part = hostname
    try:
        port = parsed.port
    except ValueError:
        port = None
    host_with_port = f"{host_part}:{port}" if port is not None else host_part

    enc_user = quote(username or "", safe="")
    enc_pass = quote(password or "", safe="")
    if password:
        auth = f"{enc_user}:{enc_pass}"
    else:
        auth = enc_user
    netloc = f"{auth}@{host_with_port}"
    return urlunsplit((parsed.scheme, netloc, parsed.path, parsed.query, parsed.fragment))


def redact_secrets(text: str, secret_values: Iterable[str] = ()) -> str:
    """Remove credentials from URLs and scrub explicit secret strings from text."""
    if not text:
        return ""
    sanitized = _CREDENTIAL_URL_RE.sub(r"\1***:***@", str(text))
    for secret in secret_values:
        if secret and len(secret) >= 2:
            sanitized = sanitized.replace(secret, "***")
            encoded = quote(secret, safe="")
            if encoded and encoded != secret:
                sanitized = sanitized.replace(encoded, "***")
    return sanitized


def _clean_url_list(urls: Any) -> list[str]:
    if not isinstance(urls, list):
        return []
    result: list[str] = []
    seen: set[str] = set()
    for item in urls:
        if not isinstance(item, str):
            continue
        clean, _, _ = strip_url_credentials(item)
        if clean and clean not in seen:
            seen.add(clean)
            result.append(clean)
    return result


def _slugify(value: str) -> str:
    slug = re.sub(r"[^a-zA-Z0-9]+", "-", (value or "").strip().lower()).strip("-")
    return slug[:40] or "camera"


def _normalize_mac_str(mac: Any) -> str:
    """Normalize a MAC address string to uppercase AA:BB:CC:DD:EE:FF when possible."""
    if not mac or not isinstance(mac, str):
        return ""
    raw = mac.strip()
    if not raw or raw.lower() in {"(incomplete)", "incomplete", "none", "unknown"}:
        return ""
    if _MAC_SEP_RE.match(raw):
        parts = re.split(r"[:-]", raw)
        return ":".join(p.zfill(2).upper() for p in parts)
    if _MAC_PLAIN_RE.match(raw):
        return ":".join(raw[i : i + 2].upper() for i in range(0, 12, 2))
    return raw.upper()


def normalize_mobile_device(
    item: dict[str, Any],
    default_ts: str | None = None,
    existing_ids: set[str] | None = None,
) -> dict[str, Any] | None:
    """Validate and normalize a mobile device record to the canonical 11-key schema."""
    if not isinstance(item, dict):
        return None

    ip = str(item.get("ip") or "").strip()
    mac = _normalize_mac_str(item.get("mac"))
    raw_id = str(item.get("id") or "").strip()
    name = str(item.get("name") or "").strip()
    if not raw_id and not ip and not mac and not name:
        return None

    randomized_mac = bool(item.get("randomized_mac", False))
    brand = str(item.get("brand") or "").strip()
    if not brand:
        brand = "Private MAC" if randomized_mac else "Unknown"

    model = str(item.get("model") or "").strip() or "Unknown"

    raw_type = str(item.get("device_type") or "mobile").strip().lower()
    device_type = raw_type if raw_type in VALID_MOBILE_DEVICE_TYPES else "mobile"

    if not name:
        if model and model != "Unknown":
            name = model
        elif brand and brand not in {"Unknown", "Private MAC"}:
            name = f"{brand} Mobile"
        elif ip:
            name = f"Mobile ({ip})"
        else:
            name = "Mobile Device"

    raw_sources = item.get("discovery_sources")
    discovery_sources: list[str] = []
    if isinstance(raw_sources, (list, tuple, set)):
        seen_src: set[str] = set()
        for src in raw_sources:
            clean_src = str(src or "").strip()
            if clean_src and clean_src not in seen_src:
                seen_src.add(clean_src)
                discovery_sources.append(clean_src)

    raw_conf = str(item.get("confidence") or "medium").strip().lower()
    confidence = raw_conf if raw_conf in VALID_CONFIDENCE_LEVELS else "medium"
    last_seen = str(item.get("last_seen") or default_ts or utc_now_iso()).strip()

    taken = existing_ids if existing_ids is not None else set()
    if raw_id:
        base_id = raw_id
    else:
        seed = ip or mac or name or "device"
        slug = _slugify(seed)
        base_id = slug if slug.startswith(("mob-", "mobile-")) else f"mob-{slug}"

    dev_id = base_id
    if dev_id in taken:
        for idx in range(2, 100):
            candidate = f"{base_id}-{idx}"
            if candidate not in taken:
                dev_id = candidate
                break
        else:
            dev_id = f"{base_id}-{secrets.token_hex(3)}"
    taken.add(dev_id)

    return {
        "id": dev_id,
        "name": name,
        "brand": brand,
        "model": model,
        "device_type": device_type,
        "ip": ip,
        "mac": mac,
        "randomized_mac": randomized_mac,
        "discovery_sources": discovery_sources,
        "confidence": confidence,
        "last_seen": last_seen,
    }


def make_camera_id(ip: str, name: str, existing_ids: set[str], preferred_id: str | None = None) -> str:
    """Generate a deterministic, URL-safe unique camera ID."""
    if preferred_id:
        candidate = _slugify(preferred_id)
        if not candidate.startswith("cam-"):
            candidate = f"cam-{candidate}"
        if candidate not in existing_ids:
            return candidate

    base_seed = ip.strip() if ip and ip.strip() and ip.strip() not in {"127.0.0.1", "localhost", "local"} else name
    slug = _slugify(base_seed or name or "camera")
    base_id = slug if slug.startswith("cam-") else f"cam-{slug}"
    if base_id not in existing_ids:
        return base_id

    for idx in range(2, 100):
        candidate = f"{base_id}-{idx}"
        if candidate not in existing_ids:
            return candidate
    return f"{base_id}-{secrets.token_hex(3)}"


def sanitize_camera(record: dict[str, Any], runtime: dict[str, Any] | None = None) -> dict[str, Any]:
    """Build a public API camera dictionary.

    STRICTLY omits plaintext password and strips any credentials from URLs.
    """
    runtime = runtime or {}
    password = record.get("password") or ""
    username = record.get("username") or ""
    has_credentials = bool(password)
    requires_auth = bool(record.get("requires_auth", False))
    requires_permission = bool(record.get("requires_permission", False))
    permission_granted = bool(record.get("permission_granted", False))
    is_public = bool(record.get("is_public", False))
    enabled = bool(record.get("enabled", False))

    stream_url, _, _ = strip_url_credentials(record.get("stream_url") or "")
    snapshot_url, _, _ = strip_url_credentials(record.get("snapshot_url") or "")
    rtsp_urls = _clean_url_list(record.get("rtsp_urls"))
    snapshot_urls = _clean_url_list(record.get("snapshot_urls"))

    runtime_stream_type = str(runtime.get("stream_type") or "").strip().lower()
    if runtime_stream_type in VALID_STREAM_TYPES:
        stream_type = runtime_stream_type
    else:
        stream_type = detect_stream_type(
            stream_url=stream_url,
            snapshot_url=snapshot_url,
            protocols=record.get("protocols"),
            explicit_type=record.get("stream_type"),
        )

    disabled_reason_raw = runtime["disabled_reason"] if "disabled_reason" in runtime else record.get("disabled_reason")
    disabled_reason: str | None = str(disabled_reason_raw).strip() if disabled_reason_raw else None

    try:
        consecutive_failures = max(
            0,
            int(
                runtime["consecutive_failures"]
                if "consecutive_failures" in runtime and runtime["consecutive_failures"] is not None
                else record.get("consecutive_failures", 0) or 0
            ),
        )
    except (TypeError, ValueError):
        consecutive_failures = 0

    state = runtime.get("state")
    if not state:
        if requires_permission and not permission_granted:
            state = "permission_required"
        elif enabled:
            state = "connecting"
        elif disabled_reason:
            state = "disabled"
        elif requires_auth and not has_credentials:
            state = "auth_required"
        else:
            state = "off"

    if "transmitting" in runtime and runtime["transmitting"] is not None:
        transmitting = bool(runtime["transmitting"])
    elif state == "live":
        transmitting = True
    elif state == "disabled" or disabled_reason is not None:
        transmitting = False
    else:
        transmitting = bool(record.get("transmitting", True))

    runtime_feed_cat = str(runtime.get("feed_category") or "").strip().lower()
    if state == "disabled" or not transmitting:
        feed_category = "offline_disabled"
    elif runtime_feed_cat in VALID_FEED_CATEGORIES:
        feed_category = runtime_feed_cat
    else:
        feed_category = infer_feed_category(
            stream_type=stream_type,
            explicit=record.get("feed_category"),
            transmitting=transmitting,
            disabled=(state == "disabled" or disabled_reason is not None),
            intermittent=bool(record.get("intermittent", False)),
            consecutive_failures=consecutive_failures,
        )

    error_val = runtime.get("error")
    if error_val:
        error_val = redact_secrets(str(error_val), [password] if password else ())
    elif state == "disabled" and disabled_reason == "not_transmitting":
        error_val = "Auto-disabled: camera is not transmitting"
    else:
        error_val = None

    return {
        "id": str(record.get("id", "")),
        "ip": str(record.get("ip", "")),
        "mac": record.get("mac"),
        "vendor": str(record.get("vendor", "Unknown") or "Unknown"),
        "model": str(record.get("model", "") or ""),
        "name": str(record.get("name", "") or record.get("ip", "") or "Camera"),
        "location": str(record.get("location") or "").strip(),
        "latitude": _safe_coord(record.get("latitude"), min_val=-90.0, max_val=90.0),
        "longitude": _safe_coord(record.get("longitude"), min_val=-180.0, max_val=180.0),
        "open_ports": list(record.get("open_ports") or []),
        "protocols": list(record.get("protocols") or []),
        "rtsp_urls": rtsp_urls,
        "snapshot_urls": snapshot_urls,
        "requires_auth": requires_auth,
        "requires_permission": requires_permission,
        "permission_granted": permission_granted,
        "is_public": is_public,
        "discovery_sources": list(record.get("discovery_sources") or []),
        "confidence": str(record.get("confidence", "medium") or "medium"),
        "last_seen": record.get("last_seen"),
        "enabled": enabled,
        "state": state,
        "has_credentials": has_credentials,
        "username": username,
        "stream_url": stream_url,
        "snapshot_url": snapshot_url,
        "stream_type": stream_type,
        "feed_category": feed_category,
        "transmitting": transmitting,
        "disabled_reason": disabled_reason,
        "consecutive_failures": consecutive_failures,
        "error": error_val,
    }


class CameraStorage:
    """Thread-safe JSON storage for discovered/manual cameras and per-camera credentials."""

    def __init__(self, data_file: str | Path | None = None) -> None:
        self.data_file = Path(data_file) if data_file else DEFAULT_DATA_FILE
        self._lock = threading.RLock()
        self._cameras: dict[str, dict[str, Any]] = {}
        self._mobile_devices: list[dict[str, Any]] = []
        self._last_scan: str | None = None
        self._load()

    def _ensure_secure_dir_locked(self) -> None:
        parent = self.data_file.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    def _load(self) -> None:
        with self._lock:
            self._ensure_secure_dir_locked()
            if not self.data_file.exists():
                return
            try:
                os.chmod(self.data_file, 0o600)
            except OSError:
                pass
            try:
                raw_text = self.data_file.read_text(encoding="utf-8")
                payload = json.loads(raw_text) if raw_text.strip() else {}
            except (OSError, json.JSONDecodeError):
                return

            if isinstance(payload, dict):
                self._last_scan = payload.get("last_scan")
                cameras_data = payload.get("cameras", {})
                if isinstance(cameras_data, dict):
                    for cam_id, rec in cameras_data.items():
                        if isinstance(rec, dict):
                            rec = copy.deepcopy(rec)
                            rec.setdefault("id", str(cam_id))
                            rec.setdefault("requires_permission", False)
                            rec.setdefault("permission_granted", False)
                            rec.setdefault("is_public", False)
                            rec["location"] = str(rec.get("location") or "").strip()
                            rec["latitude"] = _safe_coord(rec.get("latitude"), min_val=-90.0, max_val=90.0)
                            rec["longitude"] = _safe_coord(rec.get("longitude"), min_val=-180.0, max_val=180.0)
                            self._normalize_record_urls(rec)
                            rec["stream_type"] = detect_stream_type(
                                stream_url=rec.get("stream_url") or "",
                                snapshot_url=rec.get("snapshot_url") or "",
                                protocols=rec.get("protocols"),
                                explicit_type=rec.get("stream_type"),
                            )
                            self._normalize_health_fields(rec)
                            self._cameras[str(rec["id"])] = rec
                elif isinstance(cameras_data, list):
                    for rec in cameras_data:
                        if isinstance(rec, dict) and rec.get("id"):
                            rec = copy.deepcopy(rec)
                            rec.setdefault("requires_permission", False)
                            rec.setdefault("permission_granted", False)
                            rec.setdefault("is_public", False)
                            rec["location"] = str(rec.get("location") or "").strip()
                            rec["latitude"] = _safe_coord(rec.get("latitude"), min_val=-90.0, max_val=90.0)
                            rec["longitude"] = _safe_coord(rec.get("longitude"), min_val=-180.0, max_val=180.0)
                            self._normalize_record_urls(rec)
                            rec["stream_type"] = detect_stream_type(
                                stream_url=rec.get("stream_url") or "",
                                snapshot_url=rec.get("snapshot_url") or "",
                                protocols=rec.get("protocols"),
                                explicit_type=rec.get("stream_type"),
                            )
                            self._normalize_health_fields(rec)
                            self._cameras[str(rec["id"])] = rec

                mobile_data = payload.get("mobile_devices", [])
                if isinstance(mobile_data, list):
                    self._mobile_devices = self._normalize_mobile_devices_list(
                        mobile_data,
                        default_ts=self._last_scan,
                    )
                elif isinstance(mobile_data, dict):
                    self._mobile_devices = self._normalize_mobile_devices_list(
                        list(mobile_data.values()),
                        default_ts=self._last_scan,
                    )
                else:
                    self._mobile_devices = []

    @staticmethod
    def _normalize_mobile_devices_list(
        devices: Iterable[Any] | None,
        default_ts: str | None = None,
    ) -> list[dict[str, Any]]:
        if not devices:
            return []
        result: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        for item in devices:
            if not isinstance(item, dict):
                continue
            normalized = normalize_mobile_device(item, default_ts=default_ts, existing_ids=seen_ids)
            if normalized is not None:
                result.append(normalized)
        return result

    @staticmethod
    def _normalize_record_urls(rec: dict[str, Any]) -> None:
        """Ensure stored URLs never carry embedded plaintext passwords."""
        for field in ("stream_url", "snapshot_url"):
            val = rec.get(field)
            if isinstance(val, str) and val:
                clean, u, p = strip_url_credentials(val)
                rec[field] = clean
                if u and not rec.get("username"):
                    rec["username"] = u
                if p and not rec.get("password"):
                    rec["password"] = p
        rec["rtsp_urls"] = _clean_url_list(rec.get("rtsp_urls"))
        rec["snapshot_urls"] = _clean_url_list(rec.get("snapshot_urls"))

    @staticmethod
    def _normalize_health_fields(rec: dict[str, Any]) -> None:
        """Ensure feed_category, transmitting, disabled_reason, and consecutive_failures are well-typed."""
        raw_reason = rec.get("disabled_reason")
        disabled_reason = str(raw_reason).strip() if raw_reason else None
        rec["disabled_reason"] = disabled_reason

        try:
            failures = max(0, int(rec.get("consecutive_failures", 0) or 0))
        except (TypeError, ValueError):
            failures = 0
        rec["consecutive_failures"] = failures

        if "transmitting" in rec and rec["transmitting"] is not None:
            transmitting = bool(rec["transmitting"])
        else:
            transmitting = disabled_reason is None
        if disabled_reason is not None:
            transmitting = False
        rec["transmitting"] = transmitting

        rec["feed_category"] = infer_feed_category(
            stream_type=rec.get("stream_type") or "",
            explicit=rec.get("feed_category"),
            transmitting=transmitting,
            disabled=(disabled_reason is not None),
            intermittent=bool(rec.get("intermittent", False)),
            consecutive_failures=failures,
        )

    def _save_locked(self) -> None:
        self._ensure_secure_dir_locked()
        payload = {
            "version": 1,
            "last_scan": self._last_scan,
            "cameras": self._cameras,
            "mobile_devices": self._mobile_devices,
        }
        serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        tmp_path = self.data_file.with_name(f".{self.data_file.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp")
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            os.chmod(tmp_path, 0o600)
            replace_with_retry(tmp_path, self.data_file)
            os.chmod(self.data_file, 0o600)
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    def list_cameras(self) -> list[dict[str, Any]]:
        """Return deep copies of internal camera records (for backend use only)."""
        with self._lock:
            return [copy.deepcopy(c) for c in self._cameras.values()]

    def get_camera(self, cam_id: str) -> dict[str, Any] | None:
        """Return a deep copy of an internal camera record (for backend use only)."""
        with self._lock:
            rec = self._cameras.get(cam_id)
            return copy.deepcopy(rec) if rec is not None else None

    def camera_count(self) -> int:
        with self._lock:
            return len(self._cameras)

    def list_mobile_devices(self) -> list[dict[str, Any]]:
        """Return deep copies of persisted mobile devices."""
        with self._lock:
            return [copy.deepcopy(d) for d in self._mobile_devices]

    def mobile_device_count(self) -> int:
        with self._lock:
            return len(self._mobile_devices)

    def set_mobile_devices(
        self,
        devices: list[dict[str, Any]],
        scan_time: str | None = None,
    ) -> list[dict[str, Any]]:
        """Validate, normalize, and persist discovered mobile devices."""
        ts = scan_time or utc_now_iso()
        normalized = self._normalize_mobile_devices_list(
            devices if isinstance(devices, (list, tuple)) else [],
            default_ts=ts,
        )
        with self._lock:
            self._mobile_devices = normalized
            if scan_time is not None:
                self._last_scan = scan_time
            self._save_locked()
            return [copy.deepcopy(d) for d in self._mobile_devices]

    def get_last_scan(self) -> str | None:
        with self._lock:
            return self._last_scan

    def set_last_scan(self, scan_time: str | None = None) -> str:
        with self._lock:
            self._last_scan = scan_time or utc_now_iso()
            self._save_locked()
            return self._last_scan

    def merge_discovered(self, discovered: list[dict[str, Any]], scan_time: str | None = None) -> list[dict[str, Any]]:
        """Merge scanner results into storage without wiping existing credentials or enabled state."""
        ts = scan_time or utc_now_iso()
        with self._lock:
            for item in discovered or []:
                if not isinstance(item, dict):
                    continue
                ip = str(item.get("ip", "") or "").strip()
                raw_id = str(item.get("id", "") or "").strip()
                if not raw_id and not ip:
                    continue
                cam_id = raw_id or make_camera_id(ip, str(item.get("name", "")), set())

                rtsp_urls = _clean_url_list(item.get("rtsp_urls"))
                snapshot_urls = _clean_url_list(item.get("snapshot_urls"))
                open_ports = [int(p) for p in (item.get("open_ports") or []) if isinstance(p, (int, str)) and str(p).isdigit()]
                protocols = [str(p) for p in (item.get("protocols") or []) if p]
                discovery_sources = [str(s) for s in (item.get("discovery_sources") or []) if s]
                requires_auth = bool(item.get("requires_auth", False))
                requires_permission = bool(item.get("requires_permission", False))
                vendor = str(item.get("vendor") or "Unknown")
                model = str(item.get("model") or "")
                name = str(item.get("name") or f"{vendor} ({ip})" if ip else vendor)
                mac = item.get("mac")
                confidence = str(item.get("confidence") or "medium")
                last_seen = str(item.get("last_seen") or ts)

                existing = self._cameras.get(cam_id)
                if existing is not None:
                    # Preserve user-supplied credentials, permission_granted, enabled state,
                    # custom URLs, and manual name.
                    existing["ip"] = ip or existing.get("ip", "")
                    if mac:
                        existing["mac"] = mac
                    if vendor and vendor != "Unknown":
                        existing["vendor"] = vendor
                    elif not existing.get("vendor"):
                        existing["vendor"] = vendor
                    if model:
                        existing["model"] = model
                    if not existing.get("custom_name") and name:
                        existing["name"] = name
                    existing["location"] = str(existing.get("location") or item.get("location") or "").strip()
                    if existing.get("latitude") is None:
                        existing["latitude"] = _safe_coord(item.get("latitude"), min_val=-90.0, max_val=90.0)
                    else:
                        existing["latitude"] = _safe_coord(existing.get("latitude"), min_val=-90.0, max_val=90.0)
                    if existing.get("longitude") is None:
                        existing["longitude"] = _safe_coord(item.get("longitude"), min_val=-180.0, max_val=180.0)
                    else:
                        existing["longitude"] = _safe_coord(existing.get("longitude"), min_val=-180.0, max_val=180.0)
                    existing["open_ports"] = open_ports
                    existing["protocols"] = protocols
                    existing["rtsp_urls"] = rtsp_urls
                    existing["snapshot_urls"] = snapshot_urls
                    existing["requires_auth"] = bool(existing.get("requires_auth") or requires_auth)
                    existing["requires_permission"] = bool(
                        existing.get("requires_permission", False) or requires_permission
                    )
                    # NEVER wipe permission_granted on re-scan
                    existing["permission_granted"] = bool(existing.get("permission_granted", False))
                    if existing["requires_permission"] and not existing["permission_granted"]:
                        existing["enabled"] = False
                    existing["discovery_sources"] = discovery_sources
                    existing["confidence"] = confidence
                    existing["last_seen"] = last_seen

                    if not existing.get("stream_url"):
                        existing["stream_url"] = rtsp_urls[0] if rtsp_urls else (snapshot_urls[0] if snapshot_urls else "")
                    if not existing.get("snapshot_url") and snapshot_urls:
                        existing["snapshot_url"] = snapshot_urls[0]
                    if not existing.get("stream_type"):
                        existing["stream_type"] = detect_stream_type(
                            stream_url=existing.get("stream_url") or "",
                            snapshot_url=existing.get("snapshot_url") or "",
                            protocols=existing.get("protocols"),
                        )
                    self._normalize_health_fields(existing)
                else:
                    default_stream = rtsp_urls[0] if rtsp_urls else (snapshot_urls[0] if snapshot_urls else "")
                    default_snap = snapshot_urls[0] if snapshot_urls else ""
                    default_stream_type = detect_stream_type(
                        stream_url=default_stream,
                        snapshot_url=default_snap,
                        protocols=protocols,
                        explicit_type=item.get("stream_type"),
                    )
                    default_feed_category = infer_feed_category(
                        stream_type=default_stream_type,
                        explicit=item.get("feed_category"),
                        transmitting=True,
                        disabled=False,
                    )
                    self._cameras[cam_id] = {
                        "id": cam_id,
                        "ip": ip,
                        "mac": mac,
                        "vendor": vendor,
                        "model": model,
                        "name": name,
                        "custom_name": False,
                        "location": str(item.get("location") or "").strip(),
                        "latitude": _safe_coord(item.get("latitude"), min_val=-90.0, max_val=90.0),
                        "longitude": _safe_coord(item.get("longitude"), min_val=-180.0, max_val=180.0),
                        "open_ports": open_ports,
                        "protocols": protocols,
                        "rtsp_urls": rtsp_urls,
                        "snapshot_urls": snapshot_urls,
                        "requires_auth": requires_auth,
                        "requires_permission": requires_permission,
                        "permission_granted": False,
                        "is_public": False,
                        "discovery_sources": discovery_sources,
                        "confidence": confidence,
                        "last_seen": last_seen,
                        "enabled": False,
                        "username": "",
                        "password": "",
                        "stream_url": default_stream,
                        "snapshot_url": default_snap,
                        "stream_type": default_stream_type,
                        "feed_category": default_feed_category,
                        "transmitting": True,
                        "disabled_reason": None,
                        "consecutive_failures": 0,
                    }

            self._last_scan = ts
            self._save_locked()
            return [copy.deepcopy(c) for c in self._cameras.values()]

    def add_camera(self, payload: dict[str, Any]) -> dict[str, Any]:
        """Manually add a camera to storage."""
        if not isinstance(payload, dict):
            raise ValueError("Camera payload must be a JSON object.")

        raw_stream = str(payload.get("stream_url") or "").strip()
        raw_snapshot = str(payload.get("snapshot_url") or "").strip()
        clean_stream, s_user, s_pass = strip_url_credentials(raw_stream)
        clean_snapshot, sn_user, sn_pass = strip_url_credentials(raw_snapshot)

        is_demo = clean_stream.lower().startswith(("test://", "demo://"))
        is_local = clean_stream.lower().startswith(("avfoundation://", "v4l2://"))
        is_public = bool(payload.get("is_public", False))
        ip = str(payload.get("ip") or "").strip()
        if not ip:
            if is_demo or is_local:
                ip = "127.0.0.1"
            elif clean_stream and "://" in clean_stream:
                try:
                    ip = urlsplit(clean_stream).hostname or ""
                except ValueError:
                    ip = ""
            elif clean_snapshot and "://" in clean_snapshot:
                try:
                    ip = urlsplit(clean_snapshot).hostname or ""
                except ValueError:
                    ip = ""

        if not clean_stream and not clean_snapshot and not ip:
            raise ValueError("Provide at least a stream_url, snapshot_url, or ip.")

        name = str(payload.get("name") or "").strip()
        if not name:
            name = "Demo Test Camera" if is_demo else (f"Camera ({ip})" if ip else "Manual Camera")

        username = str(payload.get("username") if payload.get("username") is not None else (s_user or sn_user or "")).strip()
        password = str(payload.get("password") if payload.get("password") is not None else (s_pass or sn_pass or ""))

        if "requires_auth" in payload and payload["requires_auth"] is not None:
            requires_auth = bool(payload["requires_auth"])
        elif is_demo or is_local or is_public:
            requires_auth = False
        elif password:
            requires_auth = True
        else:
            requires_auth = False

        if is_local:
            # Local capture devices ALWAYS require explicit opt-in permission
            requires_permission = True
            permission_granted = False
        else:
            if "requires_permission" in payload and payload["requires_permission"] is not None:
                requires_permission = bool(payload["requires_permission"])
            else:
                requires_permission = False
            permission_granted = bool(payload.get("permission_granted", False))

        vendor = str(
            payload.get("vendor")
            or payload.get("provider")
            or ("Virtual Demo" if is_demo else ("Local Device" if is_local else ("Public Cam" if is_public else "Manual")))
        ).strip()
        model = str(payload.get("model") or ("Synthetic Feed" if is_demo else "")).strip()
        location = str(payload.get("location") or "").strip()
        latitude = parse_coordinate(payload.get("latitude"), field="latitude", min_val=-90.0, max_val=90.0)
        longitude = parse_coordinate(payload.get("longitude"), field="longitude", min_val=-180.0, max_val=180.0)

        protocols = list(payload.get("protocols") or [])
        stream_type = detect_stream_type(
            stream_url=clean_stream,
            snapshot_url=clean_snapshot,
            protocols=protocols,
            explicit_type=payload.get("stream_type"),
        )
        if not protocols:
            lower = clean_stream.lower()
            if is_demo:
                protocols = ["demo"]
            elif lower.startswith("avfoundation://"):
                protocols = ["local", "avfoundation"]
            elif lower.startswith("v4l2://"):
                protocols = ["local", "v4l2"]
            elif lower.startswith(("rtsp://", "rtsps://")):
                protocols = ["rtsp"]
            elif stream_type == "hls":
                protocols = ["hls", "http"]
            elif stream_type == "video":
                protocols = ["video", "http"]
            elif stream_type == "mjpeg":
                protocols = ["mjpeg", "http"]
            elif lower.startswith(("http://", "https://")):
                protocols = ["snapshot", "http"] if stream_type == "snapshot" else ["http"]
            elif clean_snapshot.lower().startswith(("http://", "https://")):
                protocols = ["http-snapshot"]

        rtsp_urls = _clean_url_list(
            payload.get("rtsp_urls")
            or (
                [clean_stream]
                if clean_stream.lower().startswith(("rtsp://", "rtsps://", "avfoundation://", "v4l2://"))
                else []
            )
        )
        snapshot_urls = _clean_url_list(payload.get("snapshot_urls") or ([clean_snapshot] if clean_snapshot else []))

        requested_enabled = bool(payload.get("enabled", False))
        # Auth-required and permission-required cameras cannot start enabled until satisfied.
        enabled = (
            requested_enabled
            and (not requires_auth or bool(password))
            and (not requires_permission or permission_granted)
        )

        raw_disabled_reason = payload.get("disabled_reason")
        disabled_reason = str(raw_disabled_reason).strip() if raw_disabled_reason else None
        try:
            consecutive_failures = max(0, int(payload.get("consecutive_failures", 0) or 0))
        except (TypeError, ValueError):
            consecutive_failures = 0
        transmitting = bool(payload.get("transmitting", disabled_reason is None))
        if disabled_reason is not None:
            transmitting = False
            enabled = False
        feed_category = infer_feed_category(
            stream_type=stream_type,
            explicit=payload.get("feed_category"),
            transmitting=transmitting,
            disabled=(disabled_reason is not None),
            intermittent=bool(payload.get("intermittent", False)),
            consecutive_failures=consecutive_failures,
        )

        with self._lock:
            cam_id = make_camera_id(
                ip=ip,
                name=name,
                existing_ids=set(self._cameras.keys()),
                preferred_id=str(payload.get("id") or "") or ("cam-demo" if is_demo else None),
            )
            record = {
                "id": cam_id,
                "ip": ip,
                "mac": payload.get("mac"),
                "vendor": vendor,
                "model": model,
                "name": name,
                "custom_name": True,
                "location": location,
                "latitude": latitude,
                "longitude": longitude,
                "open_ports": list(payload.get("open_ports") or []),
                "protocols": protocols,
                "rtsp_urls": rtsp_urls,
                "snapshot_urls": snapshot_urls,
                "requires_auth": requires_auth,
                "requires_permission": requires_permission,
                "permission_granted": permission_granted,
                "is_public": is_public,
                "discovery_sources": list(
                    payload.get("discovery_sources") or (["public_catalog"] if is_public else ["manual"])
                ),
                "confidence": str(payload.get("confidence") or "high"),
                "last_seen": utc_now_iso(),
                "enabled": enabled,
                "username": username,
                "password": password,
                "stream_url": clean_stream,
                "snapshot_url": clean_snapshot,
                "stream_type": stream_type,
                "feed_category": feed_category,
                "transmitting": transmitting,
                "disabled_reason": disabled_reason,
                "consecutive_failures": consecutive_failures,
            }
            self._cameras[cam_id] = record
            self._save_locked()
            return copy.deepcopy(record)

    def update_credentials(
        self,
        cam_id: str,
        username: str | None = None,
        password: str | None = None,
        stream_url: str | None = None,
        snapshot_url: str | None = None,
        stream_type: str | None = None,
    ) -> dict[str, Any] | None:
        """Update per-camera credentials and optional stream/snapshot URLs."""
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None

            extracted_u = ""
            extracted_p = ""
            url_changed = False
            if stream_url is not None:
                prev_stream = str(rec.get("stream_url") or "")
                clean_s, u, p = strip_url_credentials(str(stream_url))
                rec["stream_url"] = clean_s
                if clean_s != prev_stream:
                    url_changed = True
                if clean_s.lower().startswith(("rtsp://", "rtsps://")) and clean_s not in rec.get("rtsp_urls", []):
                    rec.setdefault("rtsp_urls", []).insert(0, clean_s)
                if clean_s.lower().startswith(("avfoundation://", "v4l2://")) and clean_s != prev_stream:
                    rec["requires_permission"] = True
                    rec["permission_granted"] = False
                    rec["enabled"] = False
                extracted_u = extracted_u or u
                extracted_p = extracted_p or p

            if snapshot_url is not None:
                prev_snap = str(rec.get("snapshot_url") or "")
                clean_sn, u, p = strip_url_credentials(str(snapshot_url))
                rec["snapshot_url"] = clean_sn
                if clean_sn != prev_snap:
                    url_changed = True
                if clean_sn and clean_sn not in rec.get("snapshot_urls", []):
                    rec.setdefault("snapshot_urls", []).insert(0, clean_sn)
                extracted_u = extracted_u or u
                extracted_p = extracted_p or p

            if stream_type is not None or url_changed or not rec.get("stream_type"):
                rec["stream_type"] = detect_stream_type(
                    stream_url=rec.get("stream_url") or "",
                    snapshot_url=rec.get("snapshot_url") or "",
                    protocols=None if url_changed else rec.get("protocols"),
                    explicit_type=stream_type if stream_type is not None else (None if url_changed else rec.get("stream_type")),
                )

            if username is not None:
                rec["username"] = str(username).strip()
            elif extracted_u:
                rec["username"] = extracted_u

            if password is not None:
                # If caller passes non-empty password, update it.
                # If caller passes empty string "" explicitly AND had no password or wants to clear,
                # preserve existing password only when password is None; empty string clears it only if intended.
                # Wait: in edit forms users sometimes leave password blank to keep existing password when changing stream_url.
                if str(password) != "":
                    rec["password"] = str(password)
                elif not rec.get("password"):
                    rec["password"] = ""
            elif extracted_p:
                rec["password"] = extracted_p

            self._save_locked()
            return copy.deepcopy(rec)

    def update_location(
        self,
        cam_id: str,
        *,
        name: Any = _UNSET,
        location: Any = _UNSET,
        latitude: Any = _UNSET,
        longitude: Any = _UNSET,
    ) -> dict[str, Any] | None:
        """Update optional camera display name, human location string, and GPS coordinates."""
        new_lat = (
            parse_coordinate(latitude, field="latitude", min_val=-90.0, max_val=90.0)
            if latitude is not _UNSET
            else _UNSET
        )
        new_lon = (
            parse_coordinate(longitude, field="longitude", min_val=-180.0, max_val=180.0)
            if longitude is not _UNSET
            else _UNSET
        )
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None
            if name is not _UNSET and name is not None:
                clean_name = str(name).strip()
                if clean_name:
                    rec["name"] = clean_name
                    rec["custom_name"] = True
            if location is not _UNSET:
                rec["location"] = "" if location is None else str(location).strip()
            if new_lat is not _UNSET:
                rec["latitude"] = new_lat
            if new_lon is not _UNSET:
                rec["longitude"] = new_lon
            self._save_locked()
            return copy.deepcopy(rec)

    def set_enabled(
        self,
        cam_id: str,
        enabled: bool,
        *,
        clear_disabled_reason: bool = False,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None
            rec["enabled"] = bool(enabled)
            if enabled or clear_disabled_reason:
                rec["disabled_reason"] = None
                rec["consecutive_failures"] = 0
                rec["transmitting"] = True
                if rec.get("feed_category") == "offline_disabled" or not rec.get("feed_category"):
                    rec["feed_category"] = infer_feed_category(
                        stream_type=rec.get("stream_type") or "",
                        transmitting=True,
                        disabled=False,
                    )
            self._save_locked()
            return copy.deepcopy(rec)

    def mark_auto_disabled(
        self,
        cam_id: str,
        reason: str = "not_transmitting",
        consecutive_failures: int = 3,
    ) -> dict[str, Any] | None:
        """Persist auto-disabled state for a non-transmitting camera."""
        return self.set_health_state(
            cam_id,
            enabled=False,
            transmitting=False,
            disabled_reason=reason,
            consecutive_failures=consecutive_failures,
            feed_category="offline_disabled",
        )

    def set_health_state(
        self,
        cam_id: str,
        *,
        transmitting: bool | None = None,
        disabled_reason: Any = _UNSET,
        consecutive_failures: int | None = None,
        feed_category: str | None = None,
        enabled: bool | None = None,
    ) -> dict[str, Any] | None:
        """Update persisted health/transmission fields for a camera."""
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None
            if enabled is not None:
                rec["enabled"] = bool(enabled)
            if transmitting is not None:
                rec["transmitting"] = bool(transmitting)
            if disabled_reason is not _UNSET:
                rec["disabled_reason"] = str(disabled_reason).strip() if disabled_reason else None
            if consecutive_failures is not None:
                rec["consecutive_failures"] = max(0, int(consecutive_failures))
            if feed_category is not None and feed_category in VALID_FEED_CATEGORIES:
                rec["feed_category"] = feed_category
            else:
                self._normalize_health_fields(rec)
            self._save_locked()
            return copy.deepcopy(rec)

    def set_requires_auth(self, cam_id: str, requires_auth: bool) -> dict[str, Any] | None:
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None
            rec["requires_auth"] = bool(requires_auth)
            self._save_locked()
            return copy.deepcopy(rec)

    def set_permission(
        self,
        cam_id: str,
        granted: bool,
        requires_permission: bool | None = None,
    ) -> dict[str, Any] | None:
        with self._lock:
            rec = self._cameras.get(cam_id)
            if rec is None:
                return None
            rec["permission_granted"] = bool(granted)
            if requires_permission is not None:
                rec["requires_permission"] = bool(requires_permission)
            if not granted and rec.get("requires_permission"):
                rec["enabled"] = False
            self._save_locked()
            return copy.deepcopy(rec)

    def delete_camera(self, cam_id: str) -> bool:
        with self._lock:
            if cam_id not in self._cameras:
                return False
            del self._cameras[cam_id]
            self._save_locked()
            return True
