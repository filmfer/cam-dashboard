"""SQLite persistence for CamGuard NVR Hybrid Traffic & People Counter.

Pure Python 3 standard library (`sqlite3`).

Security & reliability guarantees:
- Stores events and per-camera counting configuration in `data/analytics.db`.
- Enforces `0o700` on the data directory and `0o600` on the database file.
- Thread-safe via reentrant lock and safe SQLite transactions (WAL where supported).
- Graceful ephemeral `:memory:` fallback when filesystem is read-only.
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import time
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
