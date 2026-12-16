"""SQLite persistence for CamGuard NVR Hybrid Traffic & People Counter.

Pure Python 3 standard library (`sqlite3`).

Security & reliability guarantees:
- Stores events and per-camera counting configuration in `data/analytics.db`.
- Enforces `0o700` on the data directory and `0o600` on the database file.
- Thread-safe via reentrant lock and safe SQLite transactions (WAL where supported).
- Graceful ephemeral `:memory:` fallback when filesystem is read-only.
"""

from __future__ import annotations

import csv
import io
import json
import math
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

BASE_DIR = Path(__file__).resolve().parent
DEFAULT_ANALYTICS_DB_FILE = BASE_DIR / "data" / "analytics.db"

ALL_CLASSES: tuple[str, ...] = (
    "person",
    "car",
    "bus",
    "truck",
    "motorbike",
)
ALL_CLASSES_SET: frozenset[str] = frozenset(ALL_CLASSES)
PEOPLE_CLASSES: frozenset[str] = frozenset({"person"})
VEHICLE_CLASSES: tuple[str, ...] = (
    "car",
    "bus",
    "truck",
    "motorbike",
)
VEHICLE_CLASSES_SET: frozenset[str] = frozenset(VEHICLE_CLASSES)
VALID_DIRECTIONS: frozenset[str] = frozenset({"in", "out"})

ROLLING_WINDOWS: tuple[tuple[str, int], ...] = (
    ("1m", 60),
    ("15m", 900),
    ("30m", 1800),
    ("1h", 3600),
)

EXPORT_CSV_COLUMNS: tuple[str, ...] = (
    "record_type",
    "timestamp_utc",
    "camera_id",
    "camera_name",
    "location",
    "latitude",
    "longitude",
    "engine",
    "window",
    "direction",
    "object_type",
    "count_in",
    "count_out",
    "count_total",
    "vehicles_in",
    "vehicles_out",
    "people_in",
    "people_out",
    "car_in",
    "car_out",
    "bus_in",
    "bus_out",
    "truck_in",
    "truck_out",
    "motorbike_in",
    "motorbike_out",
    "person_in",
    "person_out",
    "note",
)

_CSV_FORMULA_PREFIXES: tuple[str, ...] = ("=", "+", "-", "@", "\t", "\r")

_CLASS_SYNONYMS: dict[str, str] = {
    "person": "person",
    "pedestrian": "person",
    "human": "person",
    "people": "person",
    "walker": "person",
    "car": "car",
    "sedan": "car",
    "hatchback": "car",
    "coupe": "car",
    "auto": "car",
    "automobile": "car",
    "vehicle": "car",
    "suv": "car",
    "crossover": "car",
    "jeep": "car",
    "mpv": "car",
    "minivan": "car",
    "wagon": "car",
    "van": "car",
    "pickup": "car",
    "pickup_truck": "car",
    "ute": "car",
    "bus": "bus",
    "coach": "bus",
    "minibus": "bus",
    "shuttle": "bus",
    "truck": "truck",
    "lorry": "truck",
    "semi": "truck",
    "heavy_truck": "truck",
    "delivery_truck": "truck",
    "motorbike": "motorbike",
    "motorcycle": "motorbike",
    "scooter": "motorbike",
    "moped": "motorbike",
}


def normalize_obj_class(obj_class: str) -> str:
    """Normalize an object class into one of the 5 canonical classes."""
    key = str(obj_class or "").strip().lower().replace("-", "_").replace(" ", "_")
    canonical = _CLASS_SYNONYMS.get(key)
    if canonical is None or canonical not in ALL_CLASSES_SET:
        raise ValueError(
            f"Unsupported obj_class '{obj_class}'. Expected one of: {', '.join(ALL_CLASSES)}."
        )
    return canonical


def category_group_for_class(obj_class: str) -> str:
    """Return 'people' for person, 'vehicles' for all 4 vehicle classes."""
    canonical = normalize_obj_class(obj_class)
    return "people" if canonical in PEOPLE_CLASSES else "vehicles"


def empty_window_bucket() -> dict[str, Any]:
    """Return a zero-initialized rolling window statistics structure."""
    return {
        "in": 0,
        "out": 0,
        "total": 0,
        "vehicles": {"in": 0, "out": 0, "total": 0},
        "people": {"in": 0, "out": 0, "total": 0},
        "by_type": {
            cls_name: {"in": 0, "out": 0, "total": 0}
            for cls_name in ALL_CLASSES
        },
    }


def _safe_chmod(path: Path, mode: int) -> None:
    try:
        if path.exists():
            os.chmod(path, mode)
    except OSError:
        pass


def _ts_to_utc_iso(ts: float) -> str:
    return datetime.fromtimestamp(float(ts), tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _validate_coord(
    value: Any,
    *,
    field: str,
    min_val: float,
    max_val: float,
) -> float | None:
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
        return _validate_coord(value, field="coordinate", min_val=min_val, max_val=max_val)
    except ValueError:
        return None


def _format_coord_csv(value: Any) -> str:
    """Format a GPS coordinate numerically (preserving negative values like -9.1393)."""
    if value is None or isinstance(value, bool):
        return ""
    try:
        num = float(value)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(num):
        return ""
    if num == 0.0:
        return "0"
    formatted = f"{num:.6f}".rstrip("0").rstrip(".")
    return "0" if formatted in ("", "-0") else formatted


def _csv_safe_text(value: Any) -> str:
    """Neutralize CSV formula injection on text cells (leading =, +, -, @, tab, CR)."""
    if value is None:
        return ""
    text = str(value)
    if text and text[0] in _CSV_FORMULA_PREFIXES:
        return "'" + text
    return text


def _safe_int(value: Any) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return 0


def _normalize_window_bucket(raw: Any) -> dict[str, Any]:
    bucket = empty_window_bucket()
    if not isinstance(raw, dict):
        return bucket
    bucket["in"] = _safe_int(raw.get("in", 0))
    bucket["out"] = _safe_int(raw.get("out", 0))
    bucket["total"] = _safe_int(raw.get("total", bucket["in"] + bucket["out"]))

    for grp in ("vehicles", "people"):
        raw_grp = raw.get(grp)
        if isinstance(raw_grp, dict):
            g_in = _safe_int(raw_grp.get("in", 0))
            g_out = _safe_int(raw_grp.get("out", 0))
            bucket[grp] = {
                "in": g_in,
                "out": g_out,
                "total": _safe_int(raw_grp.get("total", g_in + g_out)),
            }

    raw_by_type = raw.get("by_type")
    if isinstance(raw_by_type, dict):
        for cls_name in ALL_CLASSES:
            raw_cls = raw_by_type.get(cls_name)
            if isinstance(raw_cls, dict):
                c_in = _safe_int(raw_cls.get("in", 0))
                c_out = _safe_int(raw_cls.get("out", 0))
                bucket["by_type"][cls_name] = {
                    "in": c_in,
                    "out": c_out,
                    "total": _safe_int(raw_cls.get("total", c_in + c_out)),
                }
    return bucket


def _normalize_windows_payload(raw_windows: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {
        label: _normalize_window_bucket(raw_windows.get(label))
        for label, _ in ROLLING_WINDOWS
    }


class AnalyticsStorage:
    """Thread-safe SQLite store for directional line-crossing events and configs."""

    def __init__(self, db_file: str | Path | None = None) -> None:
        self._lock = threading.RLock()
        self.db_file: Path | None = (
            None
            if db_file == ":memory:"
            else Path(db_file).resolve() if db_file is not None else DEFAULT_ANALYTICS_DB_FILE
        )
        self.is_memory: bool = self.db_file is None
        self._closed: bool = False
        self._conn: sqlite3.Connection = self._open_connection()
        self._init_schema()

    def _open_connection(self) -> sqlite3.Connection:
        if self.db_file is None:
            self.is_memory = True
            return sqlite3.connect(":memory:", check_same_thread=False)

        try:
            parent = self.db_file.parent
            parent.mkdir(parents=True, exist_ok=True)
            _safe_chmod(parent, 0o700)

            # Pre-create with 0o600 permissions so the file is never world-readable.
            if not self.db_file.exists():
                fd = os.open(str(self.db_file), os.O_CREAT | os.O_RDWR, 0o600)
                os.close(fd)
            else:
                _safe_chmod(self.db_file, 0o600)

            conn = sqlite3.connect(
                str(self.db_file),
                timeout=10.0,
                check_same_thread=False,
            )
            conn.execute("PRAGMA busy_timeout=5000")
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.DatabaseError:
                pass
            conn.execute("PRAGMA synchronous=NORMAL")
            self._harden_db_files()
            self.is_memory = False
            return conn
        except (OSError, sqlite3.Error):
            # Read-only or ephemeral filesystem fallback
            self.is_memory = True
            self.db_file = None
            return sqlite3.connect(":memory:", check_same_thread=False)

    def _harden_db_files(self) -> None:
        if self.db_file is None:
            return
        _safe_chmod(self.db_file.parent, 0o700)
        _safe_chmod(self.db_file, 0o600)
        for suffix in ("-wal", "-shm"):
            sidecar = Path(f"{self.db_file}{suffix}")
            _safe_chmod(sidecar, 0o600)

    def _init_schema(self) -> None:
        with self._lock:
            self._conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS crossing_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    camera_id TEXT NOT NULL,
                    ts REAL NOT NULL,
                    direction TEXT NOT NULL,
                    obj_class TEXT NOT NULL,
                    category_group TEXT NOT NULL,
                    confidence REAL NOT NULL DEFAULT 1.0,
                    track_id INTEGER NOT NULL DEFAULT 0
                );
                CREATE INDEX IF NOT EXISTS idx_crossing_events_cam_ts
                    ON crossing_events (camera_id, ts);
                CREATE INDEX IF NOT EXISTS idx_crossing_events_ts
                    ON crossing_events (ts);

                CREATE TABLE IF NOT EXISTS analytics_config (
                    camera_id TEXT PRIMARY KEY,
                    config_json TEXT NOT NULL,
                    updated_at REAL NOT NULL
                );

                CREATE TABLE IF NOT EXISTS saved_count_reports (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    saved_at REAL NOT NULL,
                    camera_id TEXT NOT NULL,
                    camera_name TEXT NOT NULL DEFAULT '',
                    location TEXT NOT NULL DEFAULT '',
                    latitude REAL,
                    longitude REAL,
                    engine TEXT NOT NULL DEFAULT '',
                    windows_json TEXT NOT NULL DEFAULT '{}',
                    in_frame_json TEXT NOT NULL DEFAULT '{}',
                    note TEXT NOT NULL DEFAULT ''
                );
                CREATE INDEX IF NOT EXISTS idx_saved_count_reports_cam_ts
                    ON saved_count_reports (camera_id, saved_at);
                CREATE INDEX IF NOT EXISTS idx_saved_count_reports_ts
                    ON saved_count_reports (saved_at);
                """
            )
            self._conn.commit()
            self._harden_db_files()

    def record_crossing(
        self,
        camera_id: str,
        direction: str,
        obj_class: str,
        confidence: float = 1.0,
        track_id: int = 0,
        ts: float | None = None,
    ) -> int:
        """Persist a single directional crossing event and return its row ID."""
        cam_id = str(camera_id or "").strip()
        if not cam_id:
            raise ValueError("camera_id must be a non-empty string.")

        norm_dir = str(direction or "").strip().lower()
        if norm_dir not in VALID_DIRECTIONS:
            raise ValueError(f"Invalid direction '{direction}'. Expected 'in' or 'out'.")

        norm_cls = normalize_obj_class(obj_class)
        cat_group = "people" if norm_cls in PEOPLE_CLASSES else "vehicles"
        conf = max(0.0, min(1.0, float(confidence)))
        tid = int(track_id)
        event_ts = time.time() if ts is None else float(ts)

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO crossing_events
                    (camera_id, ts, direction, obj_class, category_group, confidence, track_id)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (cam_id, event_ts, norm_dir, norm_cls, cat_group, conf, tid),
            )
            self._conn.commit()
            return int(cur.lastrowid or 0)

    def get_window_stats(
        self,
        camera_id: str,
        now: float | None = None,
    ) -> dict[str, dict[str, Any]]:
        """Compute exact rolling totals for 1m, 15m, 30m, and 1h windows."""
        cam_id = str(camera_id or "").strip()
        now_ts = time.time() if now is None else float(now)
        max_window_sec = max(sec for _, sec in ROLLING_WINDOWS)
        oldest_cutoff = now_ts - float(max_window_sec)

        windows: dict[str, dict[str, Any]] = {
            label: empty_window_bucket()
            for label, _ in ROLLING_WINDOWS
        }
        if not cam_id:
            return windows

        with self._lock:
            rows = self._conn.execute(
                """
                SELECT ts, direction, obj_class, category_group
                FROM crossing_events
                WHERE camera_id = ? AND ts >= ?
                """,
                (cam_id, oldest_cutoff),
            ).fetchall()

        cutoffs = [(label, now_ts - float(sec)) for label, sec in ROLLING_WINDOWS]

        for row_ts, direction, raw_obj_class, category_group in rows:
            if direction not in VALID_DIRECTIONS:
                continue
            obj_class = raw_obj_class
            if obj_class not in ALL_CLASSES_SET:
                key = str(raw_obj_class or "").strip().lower().replace("-", "_").replace(" ", "_")
                obj_class = _CLASS_SYNONYMS.get(key)
                if obj_class not in ALL_CLASSES_SET:
                    continue
            group = "people" if (category_group == "people" or obj_class in PEOPLE_CLASSES) else "vehicles"

            for label, cutoff in cutoffs:
                if row_ts >= cutoff:
                    bucket = windows[label]
                    bucket[direction] += 1
                    bucket["total"] += 1

                    grp_bucket = bucket[group]
                    grp_bucket[direction] += 1
                    grp_bucket["total"] += 1

                    type_bucket = bucket["by_type"][obj_class]
                    type_bucket[direction] += 1
                    type_bucket["total"] += 1

        return windows

    def reset_camera(self, camera_id: str) -> int:
        """Delete all recorded crossing events for `camera_id`."""
        cam_id = str(camera_id or "").strip()
        if not cam_id:
            return 0
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM crossing_events WHERE camera_id = ?",
                (cam_id,),
            )
            self._conn.commit()
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    def save_config(self, camera_id: str, config: dict[str, Any]) -> dict[str, Any]:
        """Persist per-camera analytics configuration JSON."""
        cam_id = str(camera_id or "").strip()
        if not cam_id:
            raise ValueError("camera_id must be a non-empty string.")
        if not isinstance(config, dict):
            raise ValueError("config must be a dictionary.")

        serialized = json.dumps(config, ensure_ascii=False, sort_keys=True)
        now_ts = time.time()
        with self._lock:
            self._conn.execute(
                """
                INSERT INTO analytics_config (camera_id, config_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(camera_id) DO UPDATE SET
                    config_json = excluded.config_json,
                    updated_at = excluded.updated_at
                """,
                (cam_id, serialized, now_ts),
            )
            self._conn.commit()
            self._harden_db_files()
        return json.loads(serialized)

    def get_config(self, camera_id: str) -> dict[str, Any] | None:
        """Return stored per-camera analytics config dict, or None if not saved."""
        cam_id = str(camera_id or "").strip()
        if not cam_id:
            return None
        with self._lock:
            row = self._conn.execute(
                "SELECT config_json FROM analytics_config WHERE camera_id = ?",
                (cam_id,),
            ).fetchone()
        if not row:
            return None
        try:
            data = json.loads(row[0])
            return data if isinstance(data, dict) else None
        except (TypeError, json.JSONDecodeError):
            return None

    def prune_old_events(self, max_age_hours: float = 24.0, now: float | None = None) -> int:
        """Delete crossing events older than `max_age_hours` and return deleted count."""
        age_hours = max(0.0, float(max_age_hours))
        now_ts = time.time() if now is None else float(now)
        cutoff = now_ts - (age_hours * 3600.0)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM crossing_events WHERE ts < ?",
                (cutoff,),
            )
            self._conn.commit()
            return int(cur.rowcount if cur.rowcount is not None and cur.rowcount >= 0 else 0)

    def count_events(self, camera_id: str | None = None) -> int:
        """Return total stored crossing events (optionally filtered by camera_id)."""
        with self._lock:
            if camera_id is None:
                row = self._conn.execute("SELECT COUNT(*) FROM crossing_events").fetchone()
            else:
                row = self._conn.execute(
                    "SELECT COUNT(*) FROM crossing_events WHERE camera_id = ?",
                    (str(camera_id).strip(),),
                ).fetchone()
        return int(row[0]) if row else 0

    def save_report(
        self,
        camera_id: str,
        camera_name: str = "",
        location: str = "",
        latitude: float | None = None,
        longitude: float | None = None,
        engine: str = "",
        windows: dict[str, Any] | None = None,
        in_frame: dict[str, Any] | None = None,
        note: str = "",
        saved_at: float | None = None,
    ) -> dict[str, Any]:
        """Persist a timestamped count report snapshot and return the saved record."""
        cam_id = str(camera_id or "").strip()
        if not cam_id:
            raise ValueError("camera_id must be a non-empty string.")

        ts = time.time() if saved_at is None else float(saved_at)
        cam_name = str(camera_name or "").strip() or cam_id
        loc_str = str(location or "").strip()
        lat_val = _validate_coord(latitude, field="latitude", min_val=-90.0, max_val=90.0)
        lon_val = _validate_coord(longitude, field="longitude", min_val=-180.0, max_val=180.0)
        eng_str = str(engine or "").strip()
        note_str = str(note or "").strip()

        if windows is None:
            norm_windows = self.get_window_stats(cam_id, now=ts)
        else:
            norm_windows = _normalize_windows_payload(windows if isinstance(windows, dict) else {})

        norm_in_frame = dict(in_frame) if isinstance(in_frame, dict) else {}
        windows_json = json.dumps(norm_windows, ensure_ascii=False, sort_keys=True)
        in_frame_json = json.dumps(norm_in_frame, ensure_ascii=False, sort_keys=True)

        with self._lock:
            cur = self._conn.execute(
                """
                INSERT INTO saved_count_reports (
                    saved_at, camera_id, camera_name, location, latitude, longitude,
                    engine, windows_json, in_frame_json, note
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ts,
                    cam_id,
                    cam_name,
                    loc_str,
                    lat_val,
                    lon_val,
                    eng_str,
                    windows_json,
                    in_frame_json,
                    note_str,
                ),
            )
            self._conn.commit()
            self._harden_db_files()
            report_id = int(cur.lastrowid or 0)

        return {
            "id": report_id,
            "saved_at": ts,
            "saved_at_utc": _ts_to_utc_iso(ts),
            "camera_id": cam_id,
            "camera_name": cam_name,
            "location": loc_str,
            "latitude": lat_val,
            "longitude": lon_val,
            "engine": eng_str,
            "windows": norm_windows,
            "in_frame": norm_in_frame,
            "note": note_str,
        }

    def list_reports(
        self,
        camera_id: str | None = None,
        limit: int = 500,
    ) -> list[dict[str, Any]]:
        """Return saved count reports ordered newest-first."""
        lim = max(1, min(10000, int(limit)))
        with self._lock:
            if camera_id is None or not str(camera_id).strip():
                rows = self._conn.execute(
                    """
                    SELECT id, saved_at, camera_id, camera_name, location, latitude,
                           longitude, engine, windows_json, in_frame_json, note
                    FROM saved_count_reports
                    ORDER BY saved_at DESC, id DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, saved_at, camera_id, camera_name, location, latitude,
                           longitude, engine, windows_json, in_frame_json, note
                    FROM saved_count_reports
                    WHERE camera_id = ?
                    ORDER BY saved_at DESC, id DESC
                    LIMIT ?
                    """,
                    (str(camera_id).strip(), lim),
                ).fetchall()

        results: list[dict[str, Any]] = []
        for row in rows:
            try:
                raw_win = json.loads(row[8]) if row[8] else {}
            except (TypeError, json.JSONDecodeError):
                raw_win = {}
            try:
                raw_inf = json.loads(row[9]) if row[9] else {}
            except (TypeError, json.JSONDecodeError):
                raw_inf = {}
            saved_ts = float(row[1])
            results.append(
                {
                    "id": int(row[0]),
                    "saved_at": saved_ts,
                    "saved_at_utc": _ts_to_utc_iso(saved_ts),
                    "camera_id": str(row[2] or ""),
                    "camera_name": str(row[3] or ""),
                    "location": str(row[4] or ""),
                    "latitude": _safe_coord(row[5], min_val=-90.0, max_val=90.0),
                    "longitude": _safe_coord(row[6], min_val=-180.0, max_val=180.0),
                    "engine": str(row[7] or ""),
                    "windows": _normalize_windows_payload(raw_win if isinstance(raw_win, dict) else {}),
                    "in_frame": raw_inf if isinstance(raw_inf, dict) else {},
                    "note": str(row[10] or ""),
                }
            )
        return results

    def delete_report(self, report_id: int) -> bool:
        """Delete a saved count report by ID. Returns True if a row was deleted."""
        rid = int(report_id)
        with self._lock:
            cur = self._conn.execute(
                "DELETE FROM saved_count_reports WHERE id = ?",
                (rid,),
            )
            self._conn.commit()
            return bool(cur.rowcount is not None and cur.rowcount > 0)

    def list_all_events(
        self,
        camera_id: str | None = None,
        limit: int = 10000,
    ) -> list[dict[str, Any]]:
        """Return stored crossing events ordered newest-first."""
        lim = max(1, min(100000, int(limit)))
        with self._lock:
            if camera_id is None or not str(camera_id).strip():
                rows = self._conn.execute(
                    """
                    SELECT id, camera_id, ts, direction, obj_class, category_group, confidence, track_id
                    FROM crossing_events
                    ORDER BY ts DESC, id DESC
                    LIMIT ?
                    """,
                    (lim,),
                ).fetchall()
            else:
                rows = self._conn.execute(
                    """
                    SELECT id, camera_id, ts, direction, obj_class, category_group, confidence, track_id
                    FROM crossing_events
                    WHERE camera_id = ?
                    ORDER BY ts DESC, id DESC
                    LIMIT ?
                    """,
                    (str(camera_id).strip(), lim),
                ).fetchall()

        events: list[dict[str, Any]] = []
        for row in rows:
            ev_ts = float(row[2])
            events.append(
                {
                    "id": int(row[0]),
                    "camera_id": str(row[1] or ""),
                    "ts": ev_ts,
                    "timestamp_utc": _ts_to_utc_iso(ev_ts),
                    "direction": str(row[3] or ""),
                    "obj_class": str(row[4] or ""),
                    "category_group": str(row[5] or ""),
                    "confidence": float(row[6]),
                    "track_id": int(row[7]),
                }
            )
        return events

    def build_export_csv(
        self,
        camera_lookup: dict[str, dict[str, Any]] | None = None,
        *,
        camera_id: str | None = None,
        include_events: bool = True,
    ) -> str:
        """Build a clean UTF-8 CSV containing all saved count reports and crossing events.

        Neutralizes CSV formula injection (leading =, +, -, @, tab, CR) on text cells
        while preserving negative GPS coordinates (e.g. -9.1393) as clean numeric values.
        """
        lookup = camera_lookup if isinstance(camera_lookup, dict) else {}
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\n")
        writer.writerow(EXPORT_CSV_COLUMNS)

        reports = self.list_reports(camera_id=camera_id, limit=10000)
        for rep in reports:
            cid = rep["camera_id"]
            cam_meta = lookup.get(cid) if isinstance(lookup.get(cid), dict) else {}
            cam_name = rep["camera_name"] or str(cam_meta.get("name") or cid)
            location = rep["location"] or str(cam_meta.get("location") or "")
            lat = rep["latitude"] if rep["latitude"] is not None else cam_meta.get("latitude")
            lon = rep["longitude"] if rep["longitude"] is not None else cam_meta.get("longitude")
            windows = rep.get("windows") or {}

            for label, _ in ROLLING_WINDOWS:
                bucket = _normalize_window_bucket(windows.get(label))
                by_type = bucket["by_type"]
                writer.writerow(
                    [
                        _csv_safe_text("saved_report"),
                        _csv_safe_text(rep["saved_at_utc"]),
                        _csv_safe_text(cid),
                        _csv_safe_text(cam_name),
                        _csv_safe_text(location),
                        _format_coord_csv(lat),
                        _format_coord_csv(lon),
                        _csv_safe_text(rep["engine"]),
                        _csv_safe_text(label),
                        "",
                        "",
                        bucket["in"],
                        bucket["out"],
                        bucket["total"],
                        bucket["vehicles"]["in"],
                        bucket["vehicles"]["out"],
                        bucket["people"]["in"],
                        bucket["people"]["out"],
                        by_type["car"]["in"],
                        by_type["car"]["out"],
                        by_type["bus"]["in"],
                        by_type["bus"]["out"],
                        by_type["truck"]["in"],
                        by_type["truck"]["out"],
                        by_type["motorbike"]["in"],
                        by_type["motorbike"]["out"],
                        by_type["person"]["in"],
                        by_type["person"]["out"],
                        _csv_safe_text(rep["note"]),
                    ]
                )

        if include_events:
            events = self.list_all_events(camera_id=camera_id, limit=10000)
            for ev in events:
                cid = ev["camera_id"]
                cam_meta = lookup.get(cid) if isinstance(lookup.get(cid), dict) else {}
                cam_name = str(cam_meta.get("name") or cid)
                location = str(cam_meta.get("location") or "")
                lat = cam_meta.get("latitude")
                lon = cam_meta.get("longitude")
                direction = ev["direction"]
                obj_cls = ev["obj_class"]
                cat_grp = ev["category_group"]
                is_in = 1 if direction == "in" else 0
                is_out = 1 if direction == "out" else 0
                veh_in = is_in if cat_grp == "vehicles" else 0
                veh_out = is_out if cat_grp == "vehicles" else 0
                ppl_in = is_in if cat_grp == "people" else 0
                ppl_out = is_out if cat_grp == "people" else 0

                def _cls_pair(name: str) -> tuple[int, int]:
                    return (is_in, is_out) if obj_cls == name else (0, 0)

                car_in, car_out = _cls_pair("car")
                bus_in, bus_out = _cls_pair("bus")
                truck_in, truck_out = _cls_pair("truck")
                moto_in, moto_out = _cls_pair("motorbike")
                person_in, person_out = _cls_pair("person")
                ev_note = f"track_id={ev['track_id']} conf={ev['confidence']:.2f}"

                writer.writerow(
                    [
                        _csv_safe_text("crossing_event"),
                        _csv_safe_text(ev["timestamp_utc"]),
                        _csv_safe_text(cid),
                        _csv_safe_text(cam_name),
                        _csv_safe_text(location),
                        _format_coord_csv(lat),
                        _format_coord_csv(lon),
                        "",
                        "",
                        _csv_safe_text(direction),
                        _csv_safe_text(obj_cls),
                        is_in,
                        is_out,
                        1,
                        veh_in,
                        veh_out,
                        ppl_in,
                        ppl_out,
                        car_in,
                        car_out,
                        bus_in,
                        bus_out,
                        truck_in,
                        truck_out,
                        moto_in,
                        moto_out,
                        person_in,
                        person_out,
                        _csv_safe_text(ev_note),
                    ]
                )

        return buf.getvalue()

    def close(self) -> None:
        """Close the underlying SQLite connection cleanly."""
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._conn.close()
            except Exception:
                pass
