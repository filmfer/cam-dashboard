"""Shared file helpers for CamGuard NVR (pure Python standard library)."""

from __future__ import annotations

import os
import time
from pathlib import Path

# Waits between attempts to replace a file on Windows (about 1.3 s in total).
WINDOWS_REPLACE_RETRY_DELAYS: tuple[float, ...] = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64)


def replace_with_retry(src: Path, dst: Path) -> None:
    """Atomically replace `dst` with `src`, waiting out brief Windows file locks.

    On Windows, antivirus or indexing tools can hold a just-written file open for a moment, which
    makes `os.replace` raise PermissionError. Elsewhere that error is genuine, so it is not retried.
    """
    delays = WINDOWS_REPLACE_RETRY_DELAYS if os.name == "nt" else ()
    for delay in delays:
        try:
            os.replace(src, dst)
            return
        except PermissionError:
            time.sleep(delay)
    os.replace(src, dst)
