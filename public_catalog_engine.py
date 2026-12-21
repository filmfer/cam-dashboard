"""On-demand background public camera discovery, health checking, auto-disable, and 3-day auto-prune engine.

Pure Python 3 standard library module for CamGuard NVR.

Persistence & security guarantees:
- Stores persisted public camera catalog + health state at `data/public_catalog.json`
  using atomic writes (`os.fsync` + `os.replace`) with `0o700` directory permissions
  and `0o600` file permissions.
- Thread-safe across concurrent HTTP requests and background refresh threads.
- Gracefully degrades on read-only serverless filesystems (e.g. Vercel `/var/task`)
  by falling back to `/tmp` or in-memory state when the configured path is read-only.
- Strictly handles intentionally public camera feeds only; no credential probing,
  auth bypass, or private IP scanning.
"""

from __future__ import annotations

import concurrent.futures
import copy
import importlib
import json
import os
import secrets
import ssl
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable

from file_utils import replace_with_retry

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

FEED_CATEGORY_LIVE_ON = "live_on"
FEED_CATEGORY_LIVE_INTERMITTENT = "live_intermittent"
FEED_CATEGORY_STATIC_REFRESH = "static_refresh"
FEED_CATEGORY_OFFLINE_DISABLED = "offline_disabled"

VALID_FEED_CATEGORIES: tuple[str, ...] = (
    FEED_CATEGORY_LIVE_ON,
    FEED_CATEGORY_LIVE_INTERMITTENT,
    FEED_CATEGORY_STATIC_REFRESH,
    FEED_CATEGORY_OFFLINE_DISABLED,
)

LIVE_STREAM_TYPES: frozenset[str] = frozenset({"hls", "mjpeg", "video", "rtsp", "local", "demo"})
STEADY_LIVE_STREAM_TYPES: frozenset[str] = frozenset({"hls", "mjpeg", "rtsp", "local", "demo"})

PRUNE_AFTER_SECONDS: int = 3 * 86400  # 3 days (72 hours)
DEFAULT_PROBE_TIMEOUT: float = 4.0
CLOUD_PROBE_TIMEOUT: float = 2.2
CLOUD_BUDGET_SECONDS: float = 6.5
RECENT_CHECKS_WINDOW: int = 6
INTERMITTENT_LATENCY_MS: float = 2500.0

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_DATA_DIR = BASE_DIR / "data"
DEFAULT_CATALOG_FILENAME = "public_catalog.json"

_USER_AGENT = "CamGuard-NVR/1.0 (+public-open-data-health-probe)"
_SSL_CONTEXT = ssl.create_default_context()


# ---------------------------------------------------------------------------
# Timestamp Helpers
# ---------------------------------------------------------------------------

def _utc_now(now: datetime | None = None) -> datetime:
    if now is None:
        return datetime.now(timezone.utc)
    if now.tzinfo is None:
        return now.replace(tzinfo=timezone.utc)
    return now.astimezone(timezone.utc)


def _format_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    utc = _utc_now(dt)
    return utc.isoformat().replace("+00:00", "Z")


def _parse_iso(ts: str | None) -> datetime | None:
    if not ts or not isinstance(ts, str):
        return None
    raw = ts.strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


# ---------------------------------------------------------------------------
# Deterministic Feed Category Classification
# ---------------------------------------------------------------------------

def classify_feed_category(cam: dict[str, Any]) -> str:
    """Classify a camera into one of four canonical feed categories.

    Categories:
      - `"offline_disabled"`: `disabled` is True, or `transmitting` is False,
        or dashboard state is `"disabled"` / `disabled_reason == "not_transmitting"`.
      - `"static_refresh"`: transmitting and `stream_type == "snapshot"`.
      - `"live_intermittent"`: transmitting and `stream_type in ("hls", "mjpeg", "video", ...)`
        AND any of:
          (a) `stream_type == "video"` (periodic rolling video clips such as TfL JamCams),
          (b) `intermittent` flag is truthy,
          (c) recent health history has mixed success/failures
              (`0 < recent_failures < recent_total`) or `consecutive_failures > 0`,
          (d) slow/unstable probe latency (`latency_ms >= INTERMITTENT_LATENCY_MS`).
      - `"live_on"`: transmitting steadily with `stream_type in ("hls", "mjpeg", ...)`
        and healthy recent checks.
    """
    if not isinstance(cam, dict):
        return FEED_CATEGORY_STATIC_REFRESH

    if cam.get("disabled") is True:
        return FEED_CATEGORY_OFFLINE_DISABLED
    if cam.get("transmitting") is False:
        return FEED_CATEGORY_OFFLINE_DISABLED
    state = str(cam.get("state") or "").strip().lower()
    if state == "disabled" or str(cam.get("disabled_reason") or "").strip().lower() == "not_transmitting":
        return FEED_CATEGORY_OFFLINE_DISABLED

    stream_type = str(cam.get("stream_type") or "snapshot").strip().lower()
    if stream_type == "snapshot":
        return FEED_CATEGORY_STATIC_REFRESH

    if stream_type in LIVE_STREAM_TYPES:
        # (a) Rolling video clips (e.g. TfL JamCams periodic MP4 segments)
        if stream_type == "video":
            return FEED_CATEGORY_LIVE_INTERMITTENT

        # (b) Explicit intermittent flag
        if bool(cam.get("intermittent")):
            return FEED_CATEGORY_LIVE_INTERMITTENT

        # (c) Recent health history has mixed success/failures or active failure streak
        recent_checks = cam.get("recent_checks")
        if isinstance(recent_checks, list) and len(recent_checks) > 0:
            recent_total = len(recent_checks)
            recent_failures = sum(1 for item in recent_checks if not bool(item))
            if 0 < recent_failures < recent_total:
                return FEED_CATEGORY_LIVE_INTERMITTENT
            if recent_failures == recent_total:
                # All recent checks failed yet transmitting wasn't flagged False
                return FEED_CATEGORY_LIVE_INTERMITTENT

        try:
            consec_fail = int(cam.get("consecutive_failures") or 0)
        except (TypeError, ValueError):
            consec_fail = 0
        if consec_fail > 0:
            return FEED_CATEGORY_LIVE_INTERMITTENT

        # (d) Slow / unstable latency
        latency = cam.get("latency_ms")
        if isinstance(latency, (int, float)) and latency >= INTERMITTENT_LATENCY_MS:
            return FEED_CATEGORY_LIVE_INTERMITTENT

        return FEED_CATEGORY_LIVE_ON

    return FEED_CATEGORY_STATIC_REFRESH


# ---------------------------------------------------------------------------
# Lightweight HTTP Health Probe (Pure stdlib)
# ---------------------------------------------------------------------------

def _is_valid_media_payload(raw: bytes, content_type: str, stream_type: str) -> bool:
    """Validate that response bytes look like a real image, HLS manifest, MP4, or MJPEG stream."""
    if not raw:
        return False

    ct = (content_type or "").split(";", 1)[0].strip().lower()
    head = raw[:512]
    head_stripped = head.lstrip()
    head_low = head_stripped[:128].lower()

    # Explicitly reject HTML error/landing pages
    if ct in ("text/html", "application/xhtml+xml") or head_low.startswith((b"<!doctype html", b"<html", b"<head", b"<body")):
        return False

    # JPEG
    if raw[:3] == b"\xff\xd8\xff":
        return True
    # PNG
    if raw[:8] == b"\x89PNG\r\n\x1a\n":
        return True
    # WebP
    if len(raw) >= 12 and raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return True
    # GIF
    if raw[:6] in (b"GIF87a", b"GIF89a"):
        return True
    # HLS m3u8 playlist
    if b"#EXTM3U" in head or (b"#EXT-X-" in head):
        return True
    # MP4 / ISO BMFF / QuickTime
    if len(raw) >= 12 and (b"ftyp" in raw[:32] or b"moov" in head):
        return True
    # WebM / Matroska EBML header
    if raw[:4] == b"\x1a\x45\xdf\xa3":
        return True
    # MPEG-TS sync bytes
    if len(raw) >= 189 and raw[0] == 0x47 and raw[188] == 0x47:
        return True
    # MJPEG multipart stream
    if ct.startswith("multipart/") or (head_stripped.startswith(b"--") and (b"\xff\xd8\xff" in raw or b"image/jpeg" in raw.lower() or b"content-type" in raw.lower())):
        return True

    # Fallback by trustworthy media Content-Type when bytes are non-empty and non-HTML
    if ct.startswith("image/") and len(raw) >= 16:
        return True
    if ct in ("video/mp4", "video/webm", "video/mp2t", "video/quicktime", "application/vnd.apple.mpegurl", "application/x-mpegurl"):
        return True
    if stream_type == "video" and ct.startswith("video/") and len(raw) >= 16:
        return True

    return False


def probe_camera_feed(
    cam: dict[str, Any],
    *,
    timeout: float = DEFAULT_PROBE_TIMEOUT,
) -> tuple[bool, float | None, str]:
    """Probe a public camera URL with a short timeout and validate media bytes.

    Returns:
        `(ok, latency_ms, detail)`
    """
    stream_url = str(cam.get("stream_url") or "").strip()
    snapshot_url = str(cam.get("snapshot_url") or "").strip()
    stream_type = str(cam.get("stream_type") or "snapshot").strip().lower()

    target_url = stream_url or snapshot_url
    parsed = urllib.parse.urlsplit(target_url)
    if parsed.scheme.lower() not in ("http", "https") or not parsed.netloc:
        return False, None, "invalid_url"

    t0 = time.monotonic()
    req = urllib.request.Request(
        target_url,
        headers={
            "User-Agent": _USER_AGENT,
            "Accept": "image/*, video/*, application/vnd.apple.mpegurl, application/x-mpegurl, multipart/x-mixed-replace, */*;q=0.5",
        },
        method="GET",
    )
    try:
        ctx = _SSL_CONTEXT if parsed.scheme.lower() == "https" else None
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            status = getattr(resp, "status", None)
            if status is None:
                status = resp.getcode()
            content_type = str(resp.headers.get("Content-Type") or "")
            sample = resp.read(8192)
            latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
            if status is None or not (200 <= int(status) < 300):
                return False, latency_ms, f"http_{status}"
            if _is_valid_media_payload(sample, content_type, stream_type):
                return True, latency_ms, "ok"
            return False, latency_ms, f"invalid_payload:{content_type or 'unknown'}"
    except urllib.error.HTTPError as exc:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return False, latency_ms, f"http_{exc.code}"
    except Exception as exc:
        latency_ms = round((time.monotonic() - t0) * 1000.0, 1)
        return False, latency_ms, f"error:{type(exc).__name__}"


def _coerce_probe_result(result: Any) -> tuple[bool, float | None, str]:
    """Normalize flexible `probe_fn` return values into `(ok, latency_ms, detail)`."""
    if isinstance(result, bool):
        return result, None, ("ok" if result else "failed")
    if isinstance(result, dict):
        ok = bool(result.get("ok", result.get("transmitting", False)))
        lat = result.get("latency_ms")
        lat_val = float(lat) if isinstance(lat, (int, float)) else None
        detail = str(result.get("detail") or ("ok" if ok else "failed"))
        return ok, lat_val, detail
    if isinstance(result, (tuple, list)):
        if len(result) == 0:
            return False, None, "empty"
        ok = bool(result[0])
        lat_val: float | None = None
        if len(result) >= 2 and isinstance(result[1], (int, float)):
            lat_val = float(result[1])
        detail = str(result[2]) if len(result) >= 3 else ("ok" if ok else "failed")
        return ok, lat_val, detail
    return bool(result), None, ("ok" if result else "failed")


# ---------------------------------------------------------------------------
# Record Normalization
# ---------------------------------------------------------------------------

def _normalize_catalog_record(raw: dict[str, Any]) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    cid = str(raw.get("id") or "").strip()
    stream_url = str(raw.get("stream_url") or "").strip()
    if not cid or not stream_url:
        return None

    snapshot_url = str(raw.get("snapshot_url") or stream_url).strip()
    stream_type = str(raw.get("stream_type") or "snapshot").strip().lower() or "snapshot"

    disabled_raw = raw.get("disabled")
    transmitting_raw = raw.get("transmitting")
    if disabled_raw is True or transmitting_raw is False:
        disabled = True
        transmitting = False
    else:
        disabled = False
        transmitting = True

    recent_raw = raw.get("recent_checks")
    if isinstance(recent_raw, list):
        recent_checks = [bool(x) for x in recent_raw[-RECENT_CHECKS_WINDOW:]]
    else:
        recent_checks = []

    try:
        consecutive_failures = max(0, int(raw.get("consecutive_failures") or 0))
    except (TypeError, ValueError):
        consecutive_failures = 0

    lat_raw = raw.get("latency_ms")
    latency_ms = float(lat_raw) if isinstance(lat_raw, (int, float)) else None

    rec: dict[str, Any] = {
        "id": cid,
        "name": str(raw.get("name") or cid).strip(),
        "city": str(raw.get("city") or "").strip(),
        "country": str(raw.get("country") or "").strip(),
        "region": str(raw.get("region") or "Europe").strip(),
        "category": str(raw.get("category") or "scenic").strip().lower(),
        "provider": str(raw.get("provider") or "Public Webcam").strip(),
        "stream_url": stream_url,
        "snapshot_url": snapshot_url,
        "stream_type": stream_type,
        "attribution": str(raw.get("attribution") or "Official public webcam").strip(),
        "is_public": True,
        "transmitting": transmitting,
        "disabled": disabled,
        "last_checked_at": raw.get("last_checked_at") if isinstance(raw.get("last_checked_at"), str) else None,
        "last_seen_ok": raw.get("last_seen_ok") if isinstance(raw.get("last_seen_ok"), str) else None,
        "first_failed_at": raw.get("first_failed_at") if isinstance(raw.get("first_failed_at"), str) else None,
        "consecutive_failures": consecutive_failures,
        "recent_checks": recent_checks,
        "latency_ms": latency_ms,
        "intermittent": bool(raw.get("intermittent", False)),
    }
    if raw.get("_tags"):
        rec["_tags"] = str(raw["_tags"])
    if raw.get("_curated") is not None:
        rec["_curated"] = bool(raw["_curated"])
    rec["feed_category"] = classify_feed_category(rec)
    return rec


def _export_camera_record(rec: dict[str, Any]) -> dict[str, Any]:
    """Return a clean copy suitable for search merging and API responses."""
    out = {
        "id": rec["id"],
        "name": rec["name"],
        "city": rec["city"],
        "country": rec["country"],
        "region": rec["region"],
        "category": rec["category"],
        "provider": rec["provider"],
        "stream_url": rec["stream_url"],
        "snapshot_url": rec["snapshot_url"],
        "stream_type": rec["stream_type"],
        "attribution": rec["attribution"],
        "is_public": True,
        "transmitting": bool(rec.get("transmitting", True)),
        "disabled": bool(rec.get("disabled", False)),
        "feed_category": classify_feed_category(rec),
        "last_checked_at": rec.get("last_checked_at"),
        "last_seen_ok": rec.get("last_seen_ok"),
        "first_failed_at": rec.get("first_failed_at"),
        "consecutive_failures": int(rec.get("consecutive_failures") or 0),
        "recent_checks": list(rec.get("recent_checks") or []),
        "latency_ms": rec.get("latency_ms"),
        "intermittent": bool(rec.get("intermittent", False)),
    }
    if rec.get("_tags"):
        out["_tags"] = rec["_tags"]
    if rec.get("_curated") is not None:
        out["_curated"] = bool(rec["_curated"])
    return out


# ---------------------------------------------------------------------------
# PublicCatalogEngine
# ---------------------------------------------------------------------------

class PublicCatalogEngine:
    """Thread-safe persisted public camera catalog with background discovery, health checks, and 3-day auto-prune."""

    def __init__(
        self,
        data_dir: str | Path | None = None,
        *,
        catalog_file: str | Path | None = None,
        probe_fn: Callable[[dict[str, Any]], Any] | None = None,
        discover_fn: Callable[[], list[dict[str, Any]]] | None = None,
        probe_timeout: float = DEFAULT_PROBE_TIMEOUT,
        max_workers: int = 12,
        prune_after_seconds: float = PRUNE_AFTER_SECONDS,
    ) -> None:
        if catalog_file is not None:
            self.catalog_file = Path(catalog_file)
        elif data_dir is not None:
            dp = Path(data_dir)
            if dp.suffix.lower() == ".json":
                self.catalog_file = dp
            else:
                self.catalog_file = dp / DEFAULT_CATALOG_FILENAME
        else:
            self.catalog_file = DEFAULT_DATA_DIR / DEFAULT_CATALOG_FILENAME

        self._probe_fn = probe_fn
        self._discover_fn = discover_fn
        self._probe_timeout = max(0.5, float(probe_timeout))
        self._max_workers = max(1, min(32, int(max_workers)))
        self._prune_after_seconds = max(0.0, float(prune_after_seconds))

        self._lock = threading.RLock()
        self._records: dict[str, dict[str, Any]] = {}
        self._url_index: dict[str, str] = {}  # normalized stream_url -> cam_id
        self._thread: threading.Thread | None = None

        self._status: dict[str, Any] = {
            "running": False,
            "stage": "idle",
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
        }

        self._load_from_disk()

    # ------------------------------------------------------------------
    # Persistence (0o700 dir, 0o600 atomic JSON file)
    # ------------------------------------------------------------------

    def _ensure_secure_dir_locked(self, target_file: Path) -> None:
        parent = target_file.parent
        parent.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(parent, 0o700)
        except OSError:
            pass

    def _load_from_disk(self) -> None:
        with self._lock:
            self._records.clear()
            self._url_index.clear()
            if not self.catalog_file.exists():
                self._status["catalog_total"] = 0
                return
            try:
                raw = self.catalog_file.read_text(encoding="utf-8")
                payload = json.loads(raw) if raw.strip() else {}
            except (OSError, ValueError, TypeError):
                self._status["catalog_total"] = 0
                return

            cams_obj = payload.get("cameras", {}) if isinstance(payload, dict) else {}
            items: list[Any]
            if isinstance(cams_obj, dict):
                items = list(cams_obj.values())
            elif isinstance(cams_obj, list):
                items = cams_obj
            else:
                items = []

            for item in items:
                norm = _normalize_catalog_record(item)
                if norm is None:
                    continue
                url_key = norm["stream_url"].strip().lower()
                if norm["id"] in self._records or url_key in self._url_index:
                    continue
                self._records[norm["id"]] = norm
                self._url_index[url_key] = norm["id"]

            self._status["catalog_total"] = len(self._records)

    def _save_locked(self) -> None:
        payload = {
            "version": 1,
            "updated_at": _format_iso(_utc_now()),
            "cameras": {
                cid: _export_camera_record(rec)
                for cid, rec in sorted(self._records.items())
            },
        }
        serialized = json.dumps(payload, indent=2, sort_keys=True) + "\n"
        try:
            self._atomic_write_file(self.catalog_file, serialized)
        except OSError:
            # Serverless / read-only filesystem fallback (e.g. Vercel /var/task)
            fallback = Path("/tmp") / "camguard_public_catalog.json"
            if fallback != self.catalog_file:
                try:
                    self._atomic_write_file(fallback, serialized)
                except OSError:
                    pass

    def _atomic_write_file(self, target_file: Path, serialized: str) -> None:
        self._ensure_secure_dir_locked(target_file)
        tmp_path = target_file.with_name(
            f".{target_file.name}.{os.getpid()}.{secrets.token_hex(4)}.tmp"
        )
        fd = os.open(str(tmp_path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(serialized)
                fh.flush()
                os.fsync(fh.fileno())
            try:
                os.chmod(tmp_path, 0o600)
            except OSError:
                pass
            replace_with_retry(tmp_path, target_file)
            try:
                os.chmod(target_file, 0o600)
            except OSError:
                pass
        except Exception:
            try:
                if tmp_path.exists():
                    tmp_path.unlink()
            except OSError:
                pass
            raise

    # ------------------------------------------------------------------
    # Read / Mutate Helpers
    # ------------------------------------------------------------------

    def get_status(self) -> dict[str, Any]:
        """Return a snapshot of the background discovery & health check job status."""
        with self._lock:
            snap = dict(self._status)
            snap["catalog_total"] = len(self._records)
            return snap

    def get_merged_cameras(self) -> list[dict[str, Any]]:
        """Return all persisted catalog cameras with current health state and `feed_category`."""
        with self._lock:
            return [_export_camera_record(rec) for rec in self._records.values()]

    def list_catalog_cameras(self) -> list[dict[str, Any]]:
        """Alias for `get_merged_cameras()`."""
        return self.get_merged_cameras()

    def get_camera(self, camera_id: str) -> dict[str, Any] | None:
        """Look up a single persisted catalog camera by ID."""
        cid = str(camera_id or "").strip()
        if not cid:
            return None
        with self._lock:
            rec = self._records.get(cid)
            return _export_camera_record(rec) if rec is not None else None

    def upsert_camera(
        self,
        cam: dict[str, Any],
        *,
        save: bool = True,
    ) -> tuple[dict[str, Any] | None, bool]:
        """Insert a camera if not already present (by ID or stream_url), or merge metadata.

        Never duplicates by `id` or normalized `stream_url`. Preserves existing health
        state when updating an already-known camera.

        Returns:
            `(record, was_added)`
        """
        norm = _normalize_catalog_record(cam)
        if norm is None:
            return None, False

        with self._lock:
            cid = norm["id"]
            url_key = norm["stream_url"].strip().lower()
            existing_id = cid if cid in self._records else self._url_index.get(url_key)

            if existing_id is None:
                self._records[cid] = norm
                self._url_index[url_key] = cid
                self._status["catalog_total"] = len(self._records)
                if save:
                    self._save_locked()
                return _export_camera_record(norm), True

            # Preserve existing health history while refreshing display metadata
            existing = self._records[existing_id]
            for meta_key in ("name", "city", "country", "region", "category", "provider", "snapshot_url", "attribution"):
                val = norm.get(meta_key)
                if val:
                    existing[meta_key] = val
            if norm.get("_tags") and not existing.get("_tags"):
                existing["_tags"] = norm["_tags"]
            if norm.get("_curated"):
                existing["_curated"] = True
            existing["feed_category"] = classify_feed_category(existing)
            if save:
                self._save_locked()
            return _export_camera_record(existing), False

    def record_probe_result(
        self,
        camera_id: str,
        ok: bool,
        latency_ms: float | None = None,
        *,
        now: datetime | None = None,
        save: bool = False,
    ) -> dict[str, Any] | None:
        """Apply a single health probe outcome to a catalog camera record."""
        cid = str(camera_id or "").strip()
        ts = _format_iso(_utc_now(now))
        with self._lock:
            rec = self._records.get(cid)
            if rec is None:
                return None

            rec["last_checked_at"] = ts
            if latency_ms is not None:
                rec["latency_ms"] = round(float(latency_ms), 1)

            recent = list(rec.get("recent_checks") or [])
            recent.append(bool(ok))
            rec["recent_checks"] = recent[-RECENT_CHECKS_WINDOW:]

            if ok:
                rec["transmitting"] = True
                rec["disabled"] = False
                rec["last_seen_ok"] = ts
                rec["first_failed_at"] = None
                rec["consecutive_failures"] = 0
            else:
                rec["transmitting"] = False
                rec["disabled"] = True
                if not rec.get("first_failed_at"):
                    rec["first_failed_at"] = ts
                rec["consecutive_failures"] = int(rec.get("consecutive_failures") or 0) + 1

            rec["feed_category"] = classify_feed_category(rec)
            if save:
                self._save_locked()
            return _export_camera_record(rec)

    def prune_stale_cameras(
        self,
        now: datetime | None = None,
        max_down_days: float = 3.0,
    ) -> list[str]:
        """Remove cameras that have been failing (`not transmitting`) for >= `max_down_days` (default 3 days / 72h).

        Returns:
            List of pruned camera IDs.
        """
        now_dt = _utc_now(now)
        cutoff_seconds = float(max_down_days) * 86400.0
        pruned_ids: list[str] = []

        with self._lock:
            for cid, rec in list(self._records.items()):
                is_down = (rec.get("transmitting") is False) or (rec.get("disabled") is True)
                if not is_down:
                    continue
                failed_dt = _parse_iso(rec.get("first_failed_at"))
                if failed_dt is None:
                    continue
                down_seconds = (now_dt - failed_dt).total_seconds()
                if down_seconds >= cutoff_seconds:
                    pruned_ids.append(cid)

            if pruned_ids:
                for cid in pruned_ids:
                    removed = self._records.pop(cid, None)
                    if removed is not None:
                        url_key = removed["stream_url"].strip().lower()
                        if self._url_index.get(url_key) == cid:
                            self._url_index.pop(url_key, None)
                self._status["catalog_total"] = len(self._records)
                self._save_locked()

        return pruned_ids

    # ------------------------------------------------------------------
    # Discovery & Health Check Execution
    # ------------------------------------------------------------------

    def _discover_cameras(self, *, include_live_apis: bool, timeout_budget: float | None = None) -> list[dict[str, Any]]:
        if self._discover_fn is not None:
            if not include_live_apis:
                return []
            res = self._discover_fn()
            return list(res) if isinstance(res, list) else []

        pub_mod = importlib.import_module("public_cameras")
        if include_live_apis:
            discover_all = getattr(pub_mod, "discover_all_public_cameras", None)
            if callable(discover_all):
                return discover_all(
                    include_live_apis=True,
                    max_workers=self._max_workers,
                    timeout_budget=timeout_budget,
                )
            curated = list(getattr(pub_mod, "_CURATED_RAW", []))
            return curated

        # discover_apis=False: only seed curated cameras if catalog is currently empty
        with self._lock:
            if self._records:
                return []
        get_curated = getattr(pub_mod, "get_curated_cameras", None)
        if callable(get_curated):
            return get_curated()
        return list(getattr(pub_mod, "_CURATED_RAW", []))

    def _select_sample_locked(self, verify_sample: int) -> list[dict[str, Any]]:
        limit = max(0, int(verify_sample))
        if limit == 0 or not self._records:
            return []

        records = list(self._records.values())

        def sort_key(rec: dict[str, Any]) -> tuple[int, int, int, str]:
            # Priority:
            # 0 = currently disabled (check for recovery or confirm still down)
            # 1 = never checked yet (prefer live video & curated)
            # 2 = previously checked (oldest check first)
            if rec.get("disabled") or rec.get("transmitting") is False:
                bucket = 0
            elif not rec.get("last_checked_at"):
                bucket = 1
            else:
                bucket = 2
            is_live = 0 if str(rec.get("stream_type") or "").lower() in ("hls", "mjpeg", "video") else 1
            is_curated = 0 if rec.get("_curated") else 1
            checked_ts = str(rec.get("last_checked_at") or "")
            return (bucket, is_live, is_curated, checked_ts)

        records.sort(key=sort_key)

        # Diversify unchecked candidates across providers so a single large API doesn't fill the whole sample
        selected: list[dict[str, Any]] = []
        seen: set[str] = set()
        buckets_by_provider: dict[str, list[dict[str, Any]]] = {}

        # Always include disabled cameras first (up to half the budget) so recovery is prompt
        disabled_cap = max(1, limit // 2)
        for rec in records:
            if len(selected) >= disabled_cap:
                break
            if rec.get("disabled") or rec.get("transmitting") is False:
                selected.append(copy.deepcopy(rec))
                seen.add(rec["id"])

        for rec in records:
            if rec["id"] in seen:
                continue
            prov = str(rec.get("provider") or "other")
            buckets_by_provider.setdefault(prov, []).append(rec)

        prov_keys = list(buckets_by_provider.keys())
        while len(selected) < limit and any(buckets_by_provider.values()):
            for pk in prov_keys:
                if len(selected) >= limit:
                    break
                q = buckets_by_provider.get(pk)
                if q:
                    rec = q.pop(0)
                    selected.append(copy.deepcopy(rec))
                    seen.add(rec["id"])

        return selected[:limit]

    def _execute_probe(self, cam: dict[str, Any], *, timeout: float) -> tuple[bool, float | None, str]:
        if self._probe_fn is not None:
            try:
                return _coerce_probe_result(self._probe_fn(cam))
            except Exception as exc:
                return False, None, f"probe_error:{type(exc).__name__}"
        return probe_camera_feed(cam, timeout=timeout)

    def _run_refresh(
        self,
        *,
        verify_sample: int = 80,
        discover_apis: bool = True,
        probe_timeout: float | None = None,
        total_budget_seconds: float | None = None,
    ) -> dict[str, Any]:
        eff_timeout = self._probe_timeout if probe_timeout is None else max(0.5, float(probe_timeout))
        deadline = (time.monotonic() + total_budget_seconds) if total_budget_seconds else None

        try:
            # 1. Discover new cameras from curated + keyless open-data APIs
            with self._lock:
                self._status["stage"] = "discovering"

            discover_budget = None
            if deadline is not None:
                discover_budget = max(1.0, (deadline - time.monotonic()) * 0.45)

            discovered = self._discover_cameras(
                include_live_apis=discover_apis,
                timeout_budget=discover_budget,
            )

            added_count = 0
            if discovered:
                with self._lock:
                    for item in discovered:
                        _, was_added = self.upsert_camera(item, save=False)
                        if was_added:
                            added_count += 1
                    self._status["added"] = added_count
                    self._status["catalog_total"] = len(self._records)

            # 2. Bounded concurrent HTTP health probes
            with self._lock:
                sample = self._select_sample_locked(verify_sample)
                self._status["stage"] = "verifying"
                self._status["total_to_check"] = len(sample)

            if sample:
                workers = min(self._max_workers, len(sample))
                pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
                timed_out = False
                try:
                    fut_to_cam = {
                        pool.submit(self._execute_probe, cam, timeout=eff_timeout): cam
                        for cam in sample
                    }
                    try:
                        remaining = max(0.2, deadline - time.monotonic()) if deadline is not None else None
                        for fut in concurrent.futures.as_completed(fut_to_cam, timeout=remaining):
                            cam = fut_to_cam[fut]
                            try:
                                ok, lat_ms, _ = fut.result()
                            except Exception:
                                ok, lat_ms = False, None

                            with self._lock:
                                self.record_probe_result(cam["id"], ok, lat_ms, save=False)
                                self._status["checked"] += 1
                                self._status["updated"] += 1
                                if not ok:
                                    self._status["disabled"] += 1
                    except concurrent.futures.TimeoutError:
                        timed_out = True
                        for fut in fut_to_cam:
                            fut.cancel()
                finally:
                    pool.shutdown(wait=not timed_out, cancel_futures=True)

            # 3. 3-Day Auto-Prune
            with self._lock:
                self._status["stage"] = "pruning"
            max_days = self._prune_after_seconds / 86400.0
            pruned_ids = self.prune_stale_cameras(max_down_days=max_days)

            # 4. Atomic persist & finalize
            with self._lock:
                self._status["pruned_3d"] = len(pruned_ids)
                self._status["stage"] = "saving"
                self._status["catalog_total"] = len(self._records)
                self._save_locked()
                self._status["stage"] = "done"
                self._status["running"] = False
                self._status["finished_at"] = _format_iso(_utc_now())
                return dict(self._status)
        except Exception as exc:
            with self._lock:
                self._status["last_error"] = str(exc)
                self._status["stage"] = "error"
                self._status["running"] = False
                self._status["finished_at"] = _format_iso(_utc_now())
                self._status["catalog_total"] = len(self._records)
                return dict(self._status)

    def start_background_refresh(
        self,
        verify_sample: int = 80,
        discover_apis: bool = True,
    ) -> dict[str, Any]:
        """Launch an on-demand background daemon thread to discover, probe, disable, and prune cameras.

        If a refresh job is already running, returns the live status immediately without starting a second thread.
        """
        with self._lock:
            if self._status["running"]:
                return self.get_status()

            self._status.update(
                {
                    "running": True,
                    "stage": "starting",
                    "started_at": _format_iso(_utc_now()),
                    "finished_at": None,
                    "checked": 0,
                    "total_to_check": 0,
                    "added": 0,
                    "updated": 0,
                    "disabled": 0,
                    "pruned_3d": 0,
                    "catalog_total": len(self._records),
                    "last_error": None,
                }
            )
            t = threading.Thread(
                target=self._run_refresh,
                kwargs={
                    "verify_sample": max(0, int(verify_sample)),
                    "discover_apis": bool(discover_apis),
                },
                name="public-catalog-refresh",
                daemon=True,
            )
            self._thread = t
            t.start()
            return self.get_status()

    def run_refresh_sync(
        self,
        verify_sample: int = 80,
        discover_apis: bool = True,
    ) -> dict[str, Any]:
        """Execute a full discovery, probe, auto-disable, and 3-day prune cycle synchronously."""
        with self._lock:
            if self._status["running"]:
                return self.get_status()
            self._status.update(
                {
                    "running": True,
                    "stage": "starting",
                    "started_at": _format_iso(_utc_now()),
                    "finished_at": None,
                    "checked": 0,
                    "total_to_check": 0,
                    "added": 0,
                    "updated": 0,
                    "disabled": 0,
                    "pruned_3d": 0,
                    "catalog_total": len(self._records),
                    "last_error": None,
                }
            )
        return self._run_refresh(
            verify_sample=max(0, int(verify_sample)),
            discover_apis=bool(discover_apis),
        )

    def sync_cloud_refresh(
        self,
        verify_sample: int = 20,
        discover_apis: bool = True,
    ) -> dict[str, Any]:
        """Fast synchronous refresh tailored for serverless (Vercel) invocations without lingering threads."""
        with self._lock:
            if self._status["running"]:
                return self.get_status()
            self._status.update(
                {
                    "running": True,
                    "stage": "starting",
                    "started_at": _format_iso(_utc_now()),
                    "finished_at": None,
                    "checked": 0,
                    "total_to_check": 0,
                    "added": 0,
                    "updated": 0,
                    "disabled": 0,
                    "pruned_3d": 0,
                    "catalog_total": len(self._records),
                    "last_error": None,
                }
            )
        return self._run_refresh(
            verify_sample=max(0, min(40, int(verify_sample))),
            discover_apis=bool(discover_apis),
            probe_timeout=CLOUD_PROBE_TIMEOUT,
            total_budget_seconds=CLOUD_BUDGET_SECONDS,
        )

    def wait_for_refresh(self, timeout: float = 15.0) -> dict[str, Any]:
        """Wait for an active background refresh thread to finish (useful in tests)."""
        t = self._thread
        if t is not None and t.is_alive():
            t.join(timeout=timeout)
        return self.get_status()
