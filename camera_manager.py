"""Per-camera stream manager, RTSP/HTTP/MJPEG/HLS/AVFoundation/snapshot proxy, and demo generator.

Supports:
  a) RTSP / RTSPS and HLS (.m3u8) streams via FFmpeg subprocess transcoding to MJPEG frames.
  b) HTTP / HTTPS MJPEG passthrough with HTTP Basic & Digest authentication.
  c) HTTP / HTTPS JPEG snapshot polling fallback converted to MJPEG frames.
  d) Local macOS (`avfoundation://<index>`) and Linux (`v4l2://<path>`) webcams via FFmpeg with opt-in permission.
  e) Local synthetic demo camera (`test://demo`) via FFmpeg testsrc2 or pure-Python JPEG fallback.

Security guarantees:
  - Credentials are injected into RTSP/HTTP requests strictly in memory and never logged.
  - All FFmpeg stderr / HTTP errors are scrubbed of passwords and embedded URL credentials.
  - 401/403 authentication failures immediately halt retries and set state="auth_required".
  - Local cameras require explicit permission_granted=True before opening, and terminate FFmpeg immediately on OFF.
"""

from __future__ import annotations

import collections
import shutil
import ssl
import struct
import subprocess
import threading
import time
import urllib.error
import urllib.request
from typing import Any, Iterator

from storage import (
    CameraStorage,
    VALID_STREAM_TYPES,
    detect_stream_type,
    infer_feed_category,
    inject_url_credentials,
    redact_secrets,
    sanitize_camera,
    strip_url_credentials,
)

MAX_CONSECUTIVE_FAILURES = 3


class AuthRequiredError(Exception):
    """Raised when a camera requires admin credentials that are missing or rejected."""


class PermissionRequiredError(Exception):
    """Raised when explicit user or OS permission is required before connecting to a camera."""


class CameraNotFoundError(Exception):
    """Raised when a requested camera ID does not exist."""


# ---------------------------------------------------------------------------
# Pure-Python valid Baseline JPEG fallback generator (zero external deps)
# Used for `test://demo` if FFmpeg is unavailable on the host machine.
# ---------------------------------------------------------------------------

_STD_LUMA_QUANT = bytes([
    16, 11, 10, 16, 24, 40, 51, 61,
    12, 12, 14, 19, 26, 58, 60, 55,
    14, 13, 16, 24, 40, 57, 69, 56,
    14, 17, 22, 29, 51, 87, 80, 62,
    18, 22, 37, 56, 68, 109, 103, 77,
    24, 35, 55, 64, 81, 104, 113, 92,
    49, 64, 78, 87, 103, 121, 120, 101,
    72, 92, 95, 98, 112, 100, 103, 99,
])

_STD_CHROMA_QUANT = bytes([
    17, 18, 24, 47, 99, 99, 99, 99,
    18, 21, 26, 66, 99, 99, 99, 99,
    24, 26, 56, 99, 99, 99, 99, 99,
    47, 66, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
    99, 99, 99, 99, 99, 99, 99, 99,
])

# Standard JPEG DC Huffman tables (Annex K.3.3.1 & K.3.3.2)
_DC_LUMA_BITS = bytes([0, 1, 5, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0, 0, 0])
_DC_LUMA_VALS = bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])
_DC_CHROMA_BITS = bytes([0, 3, 1, 1, 1, 1, 1, 1, 1, 1, 1, 0, 0, 0, 0, 0])
_DC_CHROMA_VALS = bytes([0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11])

# Minimal AC Huffman tables containing only EOB (0x00) with 1-bit code `0`
_AC_MIN_BITS = bytes([1, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0])
_AC_MIN_VALS = bytes([0x00])


def _build_huffman_map(bits: bytes, vals: bytes) -> dict[int, tuple[int, int]]:
    mapping: dict[int, tuple[int, int]] = {}
    code = 0
    idx = 0
    for length_minus_1, count in enumerate(bits):
        bit_len = length_minus_1 + 1
        for _ in range(count):
            mapping[vals[idx]] = (code, bit_len)
            code += 1
            idx += 1
        code <<= 1
    return mapping


_DC_LUMA_MAP = _build_huffman_map(_DC_LUMA_BITS, _DC_LUMA_VALS)
_DC_CHROMA_MAP = _build_huffman_map(_DC_CHROMA_BITS, _DC_CHROMA_VALS)


class _JpegBitWriter:
    __slots__ = ("buf", "acc", "nbits")

    def __init__(self) -> None:
        self.buf = bytearray()
        self.acc = 0
        self.nbits = 0

    def write_bits(self, value: int, count: int) -> None:
        self.acc = (self.acc << count) | (value & ((1 << count) - 1))
        self.nbits += count
        while self.nbits >= 8:
            self.nbits -= 8
            byte = (self.acc >> self.nbits) & 0xFF
            self.buf.append(byte)
            if byte == 0xFF:
                self.buf.append(0x00)

    def flush(self) -> bytes:
        if self.nbits > 0:
            pad = 8 - self.nbits
            self.write_bits((1 << pad) - 1, pad)
        return bytes(self.buf)


def _encode_dc(bw: _JpegBitWriter, diff: int, huff: dict[int, tuple[int, int]]) -> None:
    if diff == 0:
        code, blen = huff[0]
        bw.write_bits(code, blen)
    else:
        abs_d = abs(diff)
        cat = abs_d.bit_length()
        code, blen = huff[cat]
        bw.write_bits(code, blen)
        bits = diff if diff > 0 else ((1 << cat) - 1 + diff)
        bw.write_bits(bits, cat)
    # AC EOB (1-bit code `0` in our minimal AC table)
    bw.write_bits(0, 1)


def generate_synthetic_jpeg(frame_index: int = 0) -> bytes:
    """Generate a valid animated 320x176 SMPTE-style color-bar Baseline JPEG in pure Python."""
    blocks_x, blocks_y = 40, 22  # 320 x 176 (16:9-ish)
    width, height = blocks_x * 8, blocks_y * 8

    # SMPTE-style color bars in RGB
    bars_rgb = [
        (210, 210, 210),  # light gray
        (210, 210, 20),   # yellow
        (20, 200, 210),   # cyan
        (20, 195, 45),    # green
        (195, 35, 195),   # magenta
        (205, 35, 35),    # red
        (35, 55, 210),    # blue
        (28, 34, 44),     # dark slate
    ]
    scan_col = frame_index % blocks_x
    pulse_row = (frame_index // 2) % blocks_y

    out = bytearray()
    out += b"\xff\xd8"  # SOI
    # JFIF APP0
    out += b"\xff\xe0" + struct.pack(">H", 16) + b"JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00"
    # DQT (luma id=0, chroma id=1)
    out += b"\xff\xdb" + struct.pack(">H", 67) + b"\x00" + _STD_LUMA_QUANT
    out += b"\xff\xdb" + struct.pack(">H", 67) + b"\x01" + _STD_CHROMA_QUANT
    # SOF0 (8-bit, 3 components, 4:4:4 sampling 1x1)
    out += b"\xff\xc0" + struct.pack(">HBHHB", 17, 8, height, width, 3)
    out += bytes([1, 0x11, 0, 2, 0x11, 1, 3, 0x11, 1])
    # DHT tables: DC0, DC1, AC0, AC1
    out += b"\xff\xc4" + struct.pack(">H", 3 + 16 + len(_DC_LUMA_VALS)) + b"\x00" + _DC_LUMA_BITS + _DC_LUMA_VALS
    out += b"\xff\xc4" + struct.pack(">H", 3 + 16 + len(_DC_CHROMA_VALS)) + b"\x01" + _DC_CHROMA_BITS + _DC_CHROMA_VALS
    out += b"\xff\xc4" + struct.pack(">H", 3 + 16 + len(_AC_MIN_VALS)) + b"\x10" + _AC_MIN_BITS + _AC_MIN_VALS
    out += b"\xff\xc4" + struct.pack(">H", 3 + 16 + len(_AC_MIN_VALS)) + b"\x11" + _AC_MIN_BITS + _AC_MIN_VALS
    # SOS
    out += b"\xff\xda" + struct.pack(">HB", 12, 3) + bytes([1, 0x00, 2, 0x11, 3, 0x11, 0, 63, 0])

    bw = _JpegBitWriter()
    prev_y = prev_cb = prev_cr = 0
    for by in range(blocks_y):
        for bx in range(blocks_x):
            if by < 15:
                r, g, b = bars_rgb[(bx * len(bars_rgb)) // blocks_x]
            elif by < 18:
                # Dark control-room strip with moving radar/scan indicator
                if bx == scan_col or bx == (scan_col + 1) % blocks_x:
                    r, g, b = (34, 211, 153)  # emerald accent
                else:
                    r, g, b = (22, 28, 38)
            else:
                # Gradient footer strip
                val = int(20 + (bx / max(1, blocks_x - 1)) * 180)
                r, g, b = (val, val, min(255, val + 15))

            # Subtle animated scanline highlight
            if bx == scan_col and by < 15:
                r = min(255, r + 40)
                g = min(255, g + 40)
                b = min(255, b + 40)
            if by == pulse_row and bx in (1, 2):
                r, g, b = (239, 68, 68)  # live REC blink block

            # RGB -> YCbCr centered around 0 (-128..127), scaled by 8 for 8x8 DCT DC term, quantized
            y_val = (0.299 * r + 0.587 * g + 0.114 * b) - 128.0
            cb_val = -0.168736 * r - 0.331264 * g + 0.5 * b
            cr_val = 0.5 * r - 0.418688 * g - 0.081312 * b

            q_y = max(-512, min(511, int(round((y_val * 8.0) / 16.0))))
            q_cb = max(-512, min(511, int(round((cb_val * 8.0) / 17.0))))
            q_cr = max(-512, min(511, int(round((cr_val * 8.0) / 17.0))))

            _encode_dc(bw, q_y - prev_y, _DC_LUMA_MAP)
            _encode_dc(bw, q_cb - prev_cb, _DC_CHROMA_MAP)
            _encode_dc(bw, q_cr - prev_cr, _DC_CHROMA_MAP)
            prev_y, prev_cb, prev_cr = q_y, q_cb, q_cr

    out += bw.flush()
    out += b"\xff\xd9"  # EOI
    return bytes(out)


# ---------------------------------------------------------------------------
# JPEG stream parser (handles FFmpeg image2pipe and HTTP MJPEG streams)
# ---------------------------------------------------------------------------

def extract_jpeg_frames(buf: bytearray, max_buffer_bytes: int = 8 * 1024 * 1024) -> list[bytes]:
    """Extract all complete JPEG frames from a mutable bytearray buffer in-place.

    Safely skips marker payload lengths (e.g. EXIF APP1 thumbnails) until SOS,
    then locates the true EOI (`\\xff\\xd9`).
    """
    frames: list[bytes] = []
    while True:
        soi = buf.find(b"\xff\xd8")
        if soi == -1:
            if len(buf) > 2:
                del buf[:-1]
            break
        if soi > 0:
            del buf[:soi]

        pos = 2
        n = len(buf)
        in_entropy = False
        eoi_end = -1

        while pos < n:
            if not in_entropy:
                if buf[pos] != 0xFF:
                    pos += 1
                    continue
                while pos < n and buf[pos] == 0xFF:
                    pos += 1
                if pos >= n:
                    break
                marker = buf[pos]
                pos += 1
                if marker == 0x00 or (0xD0 <= marker <= 0xD7) or marker == 0x01:
                    continue
                if marker == 0xD8:
                    # Unexpected nested SOI before EOI: restart from this SOI
                    del buf[: pos - 2]
                    n = len(buf)
                    pos = 2
                    continue
                if marker == 0xD9:
                    eoi_end = pos
                    break
                # Marker with 2-byte length field
                if pos + 2 > n:
                    break
                seg_len = (buf[pos] << 8) | buf[pos + 1]
                if seg_len < 2:
                    pos += 2
                    continue
                if pos + seg_len > n:
                    break
                pos += seg_len
                if marker == 0xDA:  # Start Of Scan -> entropy coded data follows
                    in_entropy = True
            else:
                eoi = buf.find(b"\xff\xd9", pos)
                if eoi == -1:
                    break
                eoi_end = eoi + 2
                break

        if eoi_end != -1:
            frame = bytes(buf[:eoi_end])
            del buf[:eoi_end]
            if len(frame) > 64:
                frames.append(frame)
        else:
            if len(buf) > max_buffer_bytes:
                del buf[:]
            break

    return frames


# ---------------------------------------------------------------------------
# HTTP helper with Basic + Digest auth & LAN self-signed TLS tolerance
# ---------------------------------------------------------------------------

def _build_http_opener(url: str, username: str = "", password: str = "") -> urllib.request.OpenerDirector:
    ssl_ctx = ssl.create_default_context()
    ssl_ctx.check_hostname = False
    ssl_ctx.verify_mode = ssl.CERT_NONE
    handlers: list[Any] = [urllib.request.HTTPSHandler(context=ssl_ctx)]

    if username or password:
        pw_mgr = urllib.request.HTTPPasswordMgrWithDefaultRealm()
        pw_mgr.add_password(None, url, username or "", password or "")
        handlers.append(urllib.request.HTTPBasicAuthHandler(pw_mgr))
        handlers.append(urllib.request.HTTPDigestAuthHandler(pw_mgr))

    opener = urllib.request.build_opener(*handlers)
    opener.addheaders = [("User-Agent", "CamGuard-NVR/1.0")]
    return opener


def _looks_like_auth_error(text: str) -> bool:
    low = (text or "").lower()
    patterns = (
        "401 unauthorized",
        "http/1.1 401",
        "rtsp/1.0 401",
        "status 401",
        "code 401",
        "server returned 401",
        "authorization failed",
        "authentication failed",
        "unauthorized",
        "403 forbidden",
        "server returned 403",
    )
    return any(p in low for p in patterns)


def _looks_like_permission_error(text: str) -> bool:
    low = (text or "").lower()
    patterns = (
        "not authorized",
        "operation not permitted",
        "permission denied",
        "access to the camera",
        "authorization status",
        "cannot open device",
        "eacces",
        "eperm",
    )
    return any(p in low for p in patterns)


def _is_hls_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith(("http://", "https://")):
        return False
    path_only = low.split("?", 1)[0].split("#", 1)[0]
    return path_only.endswith(".m3u8") or ".m3u8/" in path_only


def _is_video_url(url: str) -> bool:
    low = (url or "").strip().lower()
    if not low.startswith(("http://", "https://")):
        return False
    path_only = low.split("?", 1)[0].split("#", 1)[0]
    return path_only.endswith((".mp4", ".webm", ".m4v", ".mov", ".mkv", ".ogv", ".flv"))


# ---------------------------------------------------------------------------
# CameraWorker: single background streaming worker per enabled camera
# ---------------------------------------------------------------------------

class CameraWorker:
    """Runs a dedicated background reader/transcoder thread for one camera."""

    MAX_CONSECUTIVE_FAILURES: int = MAX_CONSECUTIVE_FAILURES
    RETRY_BACKOFF_INITIAL: float = 2.0

    def __init__(
        self,
        cam_record: dict[str, Any],
        ffmpeg_path: str | None,
        on_auth_failure: Any,
        on_permission_failure: Any = None,
        on_non_transmitting: Any = None,
        max_consecutive_failures: int | None = None,
        retry_backoff_initial: float | None = None,
    ) -> None:
        self.cam_id = str(cam_record["id"])
        self._record = dict(cam_record)
        self._ffmpeg_path = ffmpeg_path
        self._on_auth_failure = on_auth_failure
        self._on_permission_failure = on_permission_failure
        self._on_non_transmitting = on_non_transmitting
        self.max_consecutive_failures = max(
            1,
            int(max_consecutive_failures if max_consecutive_failures is not None else self.MAX_CONSECUTIVE_FAILURES),
        )
        self._retry_backoff_initial = max(
            0.01,
            float(retry_backoff_initial if retry_backoff_initial is not None else self.RETRY_BACKOFF_INITIAL),
        )

        self._stop_event = threading.Event()
        self._cond = threading.Condition()
        self._proc_lock = threading.Lock()
        self._proc: subprocess.Popen[bytes] | None = None

        self.state: str = "connecting"
        self.error: str | None = None
        self.stream_type: str = detect_stream_type(
            stream_url=self._record.get("stream_url") or "",
            snapshot_url=self._record.get("snapshot_url") or "",
            protocols=self._record.get("protocols"),
            explicit_type=self._record.get("stream_type"),
        )
        self.consecutive_failures: int = 0
        self.transmitting: bool = True
        self.disabled_reason: str | None = None
        self._had_failure: bool = False
        self.feed_category: str = infer_feed_category(
            stream_type=self.stream_type,
            explicit=self._record.get("feed_category"),
            transmitting=True,
            disabled=False,
        )
        self.latest_frame: bytes | None = None
        self.latest_frame_time: float = 0.0
        self.frame_seq: int = 0

        self._thread = threading.Thread(
            target=self._run,
            name=f"cam-worker-{self.cam_id}",
            daemon=True,
        )

    def start(self) -> None:
        self._thread.start()

    def stop(self, timeout: float = 3.0) -> None:
        self._stop_event.set()
        self._terminate_proc()
        with self._cond:
            self._cond.notify_all()
        if self._thread.is_alive() and threading.current_thread() is not self._thread:
            self._thread.join(timeout=timeout)

    def _terminate_proc(self) -> None:
        with self._proc_lock:
            proc = self._proc
        if proc is None:
            return
        try:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=0.8)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait(timeout=1.0)
        except OSError:
            pass
        for pipe in (proc.stdout, proc.stderr):
            if pipe is not None:
                try:
                    pipe.close()
                except OSError:
                    pass
        with self._proc_lock:
            if self._proc is proc:
                self._proc = None

    def _set_status(self, state: str, error: str | None = None) -> None:
        password = self._record.get("password") or ""
        safe_err = redact_secrets(error, [password] if password else ()) if error else None
        with self._cond:
            self.state = state
            self.error = safe_err
            self._cond.notify_all()

    def _publish_frame(self, frame: bytes) -> None:
        with self._cond:
            self.latest_frame = frame
            self.latest_frame_time = time.monotonic()
            self.frame_seq += 1
            self.consecutive_failures = 0
            self.transmitting = True
            self.disabled_reason = None
            self.feed_category = infer_feed_category(
                stream_type=self.stream_type,
                explicit=None if self.feed_category == "offline_disabled" else self.feed_category,
                transmitting=True,
                disabled=False,
                intermittent=self._had_failure,
            )
            if self.state != "live" or self.error is not None:
                self.state = "live"
                self.error = None
            self._cond.notify_all()

    def _set_stream_type(self, stream_type: str) -> None:
        norm = (stream_type or "").strip().lower()
        if norm not in VALID_STREAM_TYPES:
            return
        with self._cond:
            self.stream_type = norm
            if self.transmitting and self.disabled_reason is None:
                self.feed_category = infer_feed_category(
                    stream_type=norm,
                    explicit=None if self.feed_category == "offline_disabled" else self.feed_category,
                    transmitting=True,
                    disabled=False,
                    intermittent=self._had_failure,
                    consecutive_failures=self.consecutive_failures,
                )

    def get_runtime(self) -> dict[str, Any]:
        with self._cond:
            return {
                "state": self.state,
                "error": self.error,
                "has_frame": self.latest_frame is not None,
                "stream_type": self.stream_type,
                "feed_category": self.feed_category,
                "transmitting": self.transmitting,
                "disabled_reason": self.disabled_reason,
                "consecutive_failures": self.consecutive_failures,
            }

    def wait_for_frame(self, last_seq: int, timeout: float = 10.0) -> tuple[bytes | None, int]:
        deadline = time.monotonic() + timeout
        with self._cond:
            while not self._stop_event.is_set() and self.frame_seq == last_seq:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return None, last_seq
                self._cond.wait(timeout=min(remaining, 0.5))
            if self._stop_event.is_set():
                return None, self.frame_seq
            return self.latest_frame, self.frame_seq

    def get_latest_frame(self, wait_timeout: float = 4.0) -> bytes | None:
        with self._cond:
            if self.latest_frame is not None:
                return self.latest_frame
            if self._stop_event.is_set() or self.state in ("auth_required", "permission_required", "off", "disabled"):
                return None
        frame, _ = self.wait_for_frame(0, timeout=wait_timeout)
        return frame

    def _handle_auth_rejection(self, message: str) -> None:
        self._set_status("auth_required", message)
        self._stop_event.set()
        try:
            self._on_auth_failure(self.cam_id, message)
        except Exception:
            pass

    def _handle_permission_rejection(self, message: str) -> None:
        self._set_status("permission_required", message)
        self._stop_event.set()
        if self._on_permission_failure is not None:
            try:
                self._on_permission_failure(self.cam_id, message)
            except Exception:
                pass

    def _record_stream_failure(self) -> bool:
        """Increment consecutive failure counter; auto-disable when threshold is reached.

        Returns True if the camera has been auto-disabled (or already stopped).
        """
        with self._cond:
            if self._stop_event.is_set() or self.state in ("auth_required", "permission_required", "disabled", "off"):
                return True
            self.consecutive_failures += 1
            self._had_failure = True
            if self.feed_category == "live_on":
                self.feed_category = "live_intermittent"
            failures = self.consecutive_failures
            reached = failures >= self.max_consecutive_failures
        if reached:
            self._handle_non_transmitting_disable(
                "Auto-disabled: camera is not transmitting",
                failures=failures,
            )
            return True
        return False

    def _handle_non_transmitting_disable(
        self,
        message: str = "Auto-disabled: camera is not transmitting",
        failures: int | None = None,
    ) -> None:
        with self._cond:
            if failures is not None:
                self.consecutive_failures = failures
            self.transmitting = False
            self.disabled_reason = "not_transmitting"
            self.feed_category = "offline_disabled"
            self.state = "disabled"
            self.error = message
            self._cond.notify_all()
        self._stop_event.set()
        self._terminate_proc()
        if self._on_non_transmitting is not None:
            try:
                self._on_non_transmitting(self.cam_id, message, self.consecutive_failures)
            except Exception:
                pass

    def _run(self) -> None:
        stream_url, _, _ = strip_url_credentials(self._record.get("stream_url") or "")
        snapshot_url, _, _ = strip_url_credentials(self._record.get("snapshot_url") or "")
        username = self._record.get("username") or ""
        password = self._record.get("password") or ""
        protos = {str(p).lower() for p in (self._record.get("protocols") or [])}
        configured_type = self.stream_type

        if not stream_url and not snapshot_url:
            self._set_status("error", "No stream URL or snapshot URL configured for this camera.")
            return

        backoff = self._retry_backoff_initial
        while not self._stop_event.is_set():
            frames_before = self.frame_seq
            failures_before = self.consecutive_failures
            lower_stream = stream_url.lower()
            is_http_stream = lower_stream.startswith(("http://", "https://"))

            if lower_stream.startswith(("test://", "demo://")):
                self._set_stream_type("demo")
                self._run_demo_loop()
                break

            if lower_stream.startswith("avfoundation://"):
                self._set_stream_type("local")
                if self._ffmpeg_path:
                    should_retry = self._run_avfoundation_stream(stream_url)
                else:
                    self._set_status("error", "FFmpeg is not installed; install ffmpeg to access local macOS cameras.")
                    return
            elif lower_stream.startswith("v4l2://"):
                self._set_stream_type("local")
                if self._ffmpeg_path:
                    should_retry = self._run_v4l2_stream(stream_url)
                else:
                    self._set_status("error", "FFmpeg is not installed; install ffmpeg to access local Linux cameras.")
                    return
            elif lower_stream.startswith(("rtsp://", "rtsps://")):
                self._set_stream_type("rtsp")
                if self._ffmpeg_path:
                    should_retry = self._run_ffmpeg_stream(stream_url, username, password, is_rtsp=True)
                elif snapshot_url.lower().startswith(("http://", "https://")):
                    self._set_stream_type("snapshot")
                    should_retry = self._run_snapshot_poll_loop(snapshot_url, username, password)
                else:
                    self._set_status("error", "FFmpeg is not installed; install ffmpeg to view RTSP streams.")
                    return
            elif is_http_stream and (_is_hls_url(stream_url) or configured_type == "hls" or "hls" in protos):
                self._set_stream_type("hls")
                if self._ffmpeg_path:
                    should_retry = self._run_ffmpeg_stream(stream_url, username, password, is_rtsp=False, is_hls=True)
                elif snapshot_url.lower().startswith(("http://", "https://")):
                    self._set_stream_type("snapshot")
                    should_retry = self._run_snapshot_poll_loop(snapshot_url, username, password)
                else:
                    self._set_status("error", "FFmpeg is not installed; install ffmpeg to view HLS (.m3u8) streams.")
                    return
            elif is_http_stream and (_is_video_url(stream_url) or configured_type == "video" or "video" in protos or "mp4" in protos):
                self._set_stream_type("video")
                if self._ffmpeg_path:
                    should_retry = self._run_video_clip_loop(stream_url, username, password)
                elif snapshot_url.lower().startswith(("http://", "https://")):
                    self._set_stream_type("snapshot")
                    should_retry = self._run_snapshot_poll_loop(snapshot_url, username, password)
                else:
                    self._set_status("error", "FFmpeg is not installed; install ffmpeg to view MP4/video livestreams.")
                    return
            elif is_http_stream:
                should_retry = self._run_http_stream(stream_url, snapshot_url, username, password)
            elif snapshot_url.lower().startswith(("http://", "https://")):
                self._set_stream_type("snapshot")
                should_retry = self._run_snapshot_poll_loop(snapshot_url, username, password)
            else:
                self._set_status("error", f"Unsupported stream scheme: {redact_secrets(stream_url)}")
                return

            if not should_retry or self._stop_event.is_set():
                break

            if self.state in ("auth_required", "permission_required", "disabled", "off"):
                break

            if self.frame_seq > frames_before:
                backoff = min(self._retry_backoff_initial, 1.5)
            else:
                if self.consecutive_failures == failures_before:
                    if self._record_stream_failure():
                        break
                elif self.consecutive_failures >= self.max_consecutive_failures:
                    self._handle_non_transmitting_disable(
                        "Auto-disabled: camera is not transmitting",
                        failures=self.consecutive_failures,
                    )
                    break

            # Wait with backoff before retrying
            self._stop_event.wait(timeout=backoff)
            backoff = min(backoff * 1.5, 10.0)
            if not self._stop_event.is_set() and self.latest_frame is None:
                self._set_status("connecting", None)

    def _run_demo_loop(self) -> None:
        """Stream local synthetic test pattern (`test://demo`)."""
        if self._ffmpeg_path:
            cmd = [
                self._ffmpeg_path,
                "-hide_banner",
                "-loglevel", "error",
                "-re",
                "-f", "lavfi",
                "-i", "testsrc2=size=640x360:rate=10",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "pipe:1",
            ]
            try:
                proc = subprocess.Popen(
                    cmd,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    stdin=subprocess.DEVNULL,
                    bufsize=0,
                )
                with self._proc_lock:
                    self._proc = proc
                buf = bytearray()
                got_frame = False
                assert proc.stdout is not None
                while not self._stop_event.is_set():
                    chunk = proc.stdout.read(8192)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    for frame in extract_jpeg_frames(buf):
                        got_frame = True
                        self._publish_frame(frame)
                self._terminate_proc()
                if self._stop_event.is_set() or got_frame:
                    return
            except OSError:
                self._terminate_proc()

        # Pure-Python fallback animated JPEG test feed
        frame_idx = 0
        while not self._stop_event.is_set():
            frame = generate_synthetic_jpeg(frame_idx)
            self._publish_frame(frame)
            frame_idx += 1
            self._stop_event.wait(timeout=0.15)

    def _run_local_ffmpeg_cmd(self, cmd: list[str]) -> tuple[bool, list[str]]:
        """Run a local capture FFmpeg command. Returns (got_any_frame, stderr_lines)."""
        stderr_lines: collections.deque[str] = collections.deque(maxlen=30)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            return False, [f"Failed to launch FFmpeg: {exc}"]

        with self._proc_lock:
            self._proc = proc

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for raw_line in iter(proc.stderr.readline, b""):
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line:
                        stderr_lines.append(redact_secrets(line))
            except OSError:
                pass

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()

        buf = bytearray()
        got_frame = False
        try:
            assert proc.stdout is not None
            while not self._stop_event.is_set():
                chunk = proc.stdout.read(16384)
                if not chunk:
                    break
                buf.extend(chunk)
                for frame in extract_jpeg_frames(buf):
                    got_frame = True
                    self._publish_frame(frame)
        except OSError:
            pass
        finally:
            self._terminate_proc()
            err_thread.join(timeout=1.0)

        return got_frame, list(stderr_lines)

    def _run_avfoundation_stream(self, stream_url: str) -> bool:
        """Capture a local macOS AVFoundation camera via FFmpeg with resolution/fps fallback."""
        assert self._ffmpeg_path is not None
        raw_spec = stream_url.split("://", 1)[1].strip().strip("/")
        if not raw_spec:
            self._set_status("error", "Invalid avfoundation:// device index.")
            return False
        input_spec = raw_spec if ":" in raw_spec else f"{raw_spec}:none"

        # Primary command with 1280x720@30, then fallbacks without explicit video_size / framerate
        attempts: list[list[str]] = [
            [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-f", "avfoundation",
                "-framerate", "30",
                "-video_size", "1280x720",
                "-i", input_spec,
                "-f", "mjpeg",
                "-q:v", "5",
                "pipe:1",
            ],
            [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-f", "avfoundation",
                "-framerate", "30",
                "-i", input_spec,
                "-f", "mjpeg",
                "-q:v", "5",
                "pipe:1",
            ],
            [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-f", "avfoundation",
                "-i", input_spec,
                "-f", "mjpeg",
                "-q:v", "5",
                "pipe:1",
            ],
        ]

        last_err_lines: list[str] = []
        for idx, cmd in enumerate(attempts):
            if self._stop_event.is_set():
                return False
            got_frame, err_lines = self._run_local_ffmpeg_cmd(cmd)
            if self._stop_event.is_set():
                return False
            if err_lines:
                last_err_lines = err_lines

            combined_err = " | ".join(err_lines)
            if _looks_like_permission_error(combined_err):
                self._handle_permission_rejection(
                    "Camera access was denied by macOS. Allow Camera access in "
                    "System Settings -> Privacy & Security -> Camera, then try again."
                )
                return False

            if got_frame:
                # Stream was running and later disconnected; let outer loop retry cleanly
                if err_lines:
                    self._set_status("error", f"Local camera disconnected: {err_lines[-1][:220]}")
                else:
                    self._set_status("error", "Local camera stream ended unexpectedly.")
                return True

            # If ffmpeg exited immediately with 0 frames (e.g. unsupported resolution/framerate),
            # try the next fallback profile immediately.
            if idx + 1 < len(attempts):
                continue

        if last_err_lines:
            self._set_status("error", f"Local camera failed: {last_err_lines[-1][:220]}")
        else:
            self._set_status("error", "Unable to open local macOS camera device.")
        return False

    def _run_v4l2_stream(self, stream_url: str) -> bool:
        """Capture a local Linux V4L2 camera via FFmpeg."""
        assert self._ffmpeg_path is not None
        dev_path = stream_url.split("://", 1)[1].strip()
        if not dev_path:
            self._set_status("error", "Invalid v4l2:// device path.")
            return False
        if not dev_path.startswith("/"):
            dev_path = "/" + dev_path

        cmd = [
            self._ffmpeg_path,
            "-nostdin",
            "-hide_banner",
            "-loglevel", "error",
            "-f", "v4l2",
            "-i", dev_path,
            "-f", "mjpeg",
            "-q:v", "5",
            "pipe:1",
        ]
        got_frame, err_lines = self._run_local_ffmpeg_cmd(cmd)
        if self._stop_event.is_set():
            return False
        combined_err = " | ".join(err_lines)
        if _looks_like_permission_error(combined_err):
            self._handle_permission_rejection(
                "Permission denied accessing local camera device. Check video device permissions and try again."
            )
            return False
        if err_lines:
            self._set_status("error", f"Local camera error: {err_lines[-1][:220]}")
        else:
            self._set_status("error", "Local camera stream ended.")
        return got_frame

    def _run_ffmpeg_cmd(
        self,
        cmd: list[str],
        secrets_to_scrub: list[str],
    ) -> tuple[bool, list[str]]:
        """Run an FFmpeg image2pipe MJPEG transcode command and publish frames."""
        stderr_lines: collections.deque[str] = collections.deque(maxlen=25)
        try:
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                stdin=subprocess.DEVNULL,
                bufsize=0,
            )
        except OSError as exc:
            return False, [f"Failed to launch FFmpeg: {exc}"]

        with self._proc_lock:
            self._proc = proc

        def _drain_stderr() -> None:
            if proc.stderr is None:
                return
            try:
                for raw_line in iter(proc.stderr.readline, b""):
                    line = raw_line.decode("utf-8", errors="replace").strip()
                    if line:
                        stderr_lines.append(redact_secrets(line, secrets_to_scrub))
            except OSError:
                pass

        err_thread = threading.Thread(target=_drain_stderr, daemon=True)
        err_thread.start()

        buf = bytearray()
        got_frame = False
        try:
            assert proc.stdout is not None
            while not self._stop_event.is_set():
                chunk = proc.stdout.read(16384)
                if not chunk:
                    break
                buf.extend(chunk)
                for frame in extract_jpeg_frames(buf):
                    got_frame = True
                    self._publish_frame(frame)
        except OSError:
            pass
        finally:
            self._terminate_proc()
            err_thread.join(timeout=1.0)

        return got_frame, list(stderr_lines)

    def _run_ffmpeg_stream(
        self,
        clean_url: str,
        username: str,
        password: str,
        is_rtsp: bool,
        is_hls: bool = False,
    ) -> bool:
        """Transcode RTSP, HLS (.m3u8), or FFmpeg-handled HTTP video into smooth MJPEG frames."""
        assert self._ffmpeg_path is not None
        # Credentials are injected ONLY in memory for this subprocess call.
        authed_url = inject_url_credentials(clean_url, username, password)
        if is_rtsp:
            cmd = [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "warning",
                "-rtsp_transport", "tcp",
                "-timeout", "8000000",
                "-i", authed_url,
                "-an",
                "-vf", "scale='min(1280,iw)':-2",
                "-r", "12",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "pipe:1",
            ]
        elif is_hls:
            cmd = [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5",
                "-rw_timeout", "15000000",
                "-user_agent", "CamGuard-NVR/1.0",
                "-i", authed_url,
                "-an",
                "-vf", "scale='min(1280,iw)':-2",
                "-r", "12",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "pipe:1",
            ]
        else:
            cmd = [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-reconnect", "1",
                "-reconnect_streamed", "1",
                "-reconnect_delay_max", "5",
                "-rw_timeout", "15000000",
                "-user_agent", "CamGuard-NVR/1.0",
                "-i", authed_url,
                "-an",
                "-vf", "scale='min(1280,iw)':-2",
                "-r", "12",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "pipe:1",
            ]

        secrets_to_scrub = [password] if password else []
        got_frame, err_lines = self._run_ffmpeg_cmd(cmd, secrets_to_scrub)

        if self._stop_event.is_set():
            return False

        combined_err = " | ".join(err_lines)
        if _looks_like_auth_error(combined_err):
            self._handle_auth_rejection(
                "Authentication failed (401 Unauthorized). Check admin username and password."
            )
            return False

        if err_lines and err_lines[0].startswith("Failed to launch FFmpeg:"):
            self._set_status("error", err_lines[0])
            return False

        # For HLS livestreams that delivered frames and hit a clean segment/playlist rollover,
        # reconnect silently without flashing an error state.
        if is_hls and got_frame and not combined_err:
            return True

        if combined_err:
            last_line = err_lines[-1]
            self._set_status("error", f"Stream disconnected: {last_line[:220]}")
        else:
            self._set_status("error", "Stream connection closed unexpectedly.")
        return True

    def _run_video_clip_loop(
        self,
        clean_url: str,
        username: str,
        password: str,
    ) -> bool:
        """Continuously play rolling live MP4/WebM clips (e.g. TfL JamCams) via FFmpeg.

        When a short live clip finishes cleanly, re-fetches the URL seamlessly without
        showing an error so the user watches continuous live video.
        """
        assert self._ffmpeg_path is not None
        authed_url = inject_url_credentials(clean_url, username, password)
        secrets_to_scrub = [password] if password else []
        consecutive_errors = 0

        while not self._stop_event.is_set():
            cmd = [
                self._ffmpeg_path,
                "-nostdin",
                "-hide_banner",
                "-loglevel", "error",
                "-rw_timeout", "15000000",
                "-user_agent", "CamGuard-NVR/1.0",
                "-re",
                "-i", authed_url,
                "-an",
                "-vf", "scale='min(1280,iw)':-2",
                "-r", "12",
                "-f", "image2pipe",
                "-vcodec", "mjpeg",
                "-q:v", "6",
                "pipe:1",
            ]
            got_frame, err_lines = self._run_ffmpeg_cmd(cmd, secrets_to_scrub)
            if self._stop_event.is_set():
                return False

            combined_err = " | ".join(err_lines)
            if _looks_like_auth_error(combined_err):
                self._handle_auth_rejection(
                    "Authentication failed (401 Unauthorized). Check admin username and password."
                )
                return False

            if err_lines and err_lines[0].startswith("Failed to launch FFmpeg:"):
                self._set_status("error", err_lines[0])
                return False

            if got_frame:
                consecutive_errors = 0
                # Clip completed cleanly — immediately re-fetch updated live clip without error.
                self._stop_event.wait(timeout=0.2)
                continue

            consecutive_errors += 1
            if combined_err:
                self._set_status("error", f"Video stream error: {err_lines[-1][:220]}")
            else:
                self._set_status("error", "Live video clip returned no frames.")
            if self._record_stream_failure():
                return False
            if consecutive_errors >= 2 or self.latest_frame is None:
                return True

            self._stop_event.wait(timeout=min(1.0, self._retry_backoff_initial))

        return False

    def _run_http_stream(
        self,
        clean_url: str,
        snapshot_url: str,
        username: str,
        password: str,
    ) -> bool:
        """Handle HTTP/HTTPS MJPEG streams, HLS/MP4 endpoints, or JPEG snapshots."""
        opener = _build_http_opener(clean_url, username, password)
        req = urllib.request.Request(clean_url)
        try:
            resp = opener.open(req, timeout=8.0)
        except urllib.error.HTTPError as exc:
            code, reason = exc.code, exc.reason
            exc.close()
            if code in (401, 403):
                self._handle_auth_rejection(
                    f"Authentication failed (HTTP {code}). Check admin username and password."
                )
                return False
            self._set_status("error", f"HTTP {code}: {reason}")
            return True
        except urllib.error.URLError as exc:
            self._set_status("error", f"Connection error: {exc.reason}")
            return True
        except Exception as exc:
            self._set_status("error", f"HTTP stream error: {exc}")
            return True

        try:
            content_type = (resp.headers.get("Content-Type") or "").lower()
            if "multipart/x-mixed-replace" in content_type or "multipart/" in content_type:
                self._set_stream_type("mjpeg")
                buf = bytearray()
                got_frame = False
                while not self._stop_event.is_set():
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    for frame in extract_jpeg_frames(buf):
                        got_frame = True
                        self._publish_frame(frame)
                if self._stop_event.is_set():
                    return False
                if not got_frame:
                    self._set_status("error", "MJPEG stream ended without frames.")
                else:
                    self._set_status("error", "MJPEG stream ended.")
                return True

            if "mpegurl" in content_type and self._ffmpeg_path:
                self._set_stream_type("hls")
                resp.close()
                return self._run_ffmpeg_stream(
                    clean_url,
                    username,
                    password,
                    is_rtsp=False,
                    is_hls=True,
                )

            if "video/" in content_type and self._ffmpeg_path:
                self._set_stream_type("video")
                resp.close()
                return self._run_video_clip_loop(clean_url, username, password)

            if "image/jpeg" in content_type or "image/jpg" in content_type:
                self._set_stream_type("snapshot")
                data = resp.read(8 * 1024 * 1024)
                if data.startswith(b"\xff\xd8"):
                    self._publish_frame(data)
                resp.close()
                return self._run_snapshot_poll_loop(clean_url, username, password)

            # Sniff first bytes in case camera omitted Content-Type or sent octet-stream
            sample = resp.read(4096)
            if sample.lstrip().startswith(b"#EXTM3U") and self._ffmpeg_path:
                self._set_stream_type("hls")
                resp.close()
                return self._run_ffmpeg_stream(
                    clean_url,
                    username,
                    password,
                    is_rtsp=False,
                    is_hls=True,
                )

            if (
                ((len(sample) >= 8 and sample[4:8] == b"ftyp") or sample.startswith(b"\x1a\x45\xdf\xa3"))
                and self._ffmpeg_path
            ):
                self._set_stream_type("video")
                resp.close()
                return self._run_video_clip_loop(clean_url, username, password)

            if b"--" in sample and b"image/jpeg" in sample.lower():
                self._set_stream_type("mjpeg")
                buf = bytearray(sample)
                for frame in extract_jpeg_frames(buf):
                    self._publish_frame(frame)
                while not self._stop_event.is_set():
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    buf.extend(chunk)
                    for frame in extract_jpeg_frames(buf):
                        self._publish_frame(frame)
                if self._stop_event.is_set():
                    return False
                self._set_status("error", "MJPEG stream ended.")
                return True

            if sample.startswith(b"\xff\xd8"):
                self._set_stream_type("snapshot")
                rest = resp.read(8 * 1024 * 1024)
                self._publish_frame(sample + rest)
                resp.close()
                return self._run_snapshot_poll_loop(clean_url, username, password)

            if snapshot_url and snapshot_url != clean_url:
                self._set_stream_type("snapshot")
                resp.close()
                return self._run_snapshot_poll_loop(snapshot_url, username, password)

            ct_display = content_type or "unknown"
            self._set_status(
                "error",
                f"URL returned '{ct_display}' instead of an MJPEG/HLS/MP4/JPEG feed. Choose a valid stream URL.",
            )
            return True
        except Exception as exc:
            if not self._stop_event.is_set():
                self._set_status("error", f"Stream read error: {exc}")
            return True
        finally:
            try:
                resp.close()
            except Exception:
                pass

    def _run_snapshot_poll_loop(self, clean_url: str, username: str, password: str) -> bool:
        """Poll an HTTP/HTTPS JPEG snapshot URL and publish frames as an MJPEG stream."""
        self._set_stream_type("snapshot")
        poll_interval = 1.5 if self._record.get("is_public") else 0.5
        error_wait = min(poll_interval, max(0.02, self._retry_backoff_initial))
        while not self._stop_event.is_set():
            opener = _build_http_opener(clean_url, username, password)
            try:
                with opener.open(urllib.request.Request(clean_url), timeout=6.0) as resp:
                    data = resp.read(8 * 1024 * 1024)
                    if data.startswith(b"\xff\xd8"):
                        self._publish_frame(data)
                    else:
                        ct = (resp.headers.get("Content-Type") or "unknown").lower()
                        self._set_status("error", f"Snapshot endpoint did not return JPEG ({ct}).")
                        if self._record_stream_failure():
                            return False
                        self._stop_event.wait(timeout=error_wait)
                        continue
            except urllib.error.HTTPError as exc:
                code, reason = exc.code, exc.reason
                exc.close()
                if code in (401, 403):
                    self._handle_auth_rejection(
                        f"Authentication failed (HTTP {code}). Check admin username and password."
                    )
                    return False
                self._set_status("error", f"Snapshot HTTP {code}: {reason}")
                if self._record_stream_failure():
                    return False
                self._stop_event.wait(timeout=error_wait)
                continue
            except Exception as exc:
                self._set_status("error", f"Snapshot fetch failed: {exc}")
                if self._record_stream_failure():
                    return False
                self._stop_event.wait(timeout=error_wait)
                continue

            self._stop_event.wait(timeout=poll_interval)
        return False


# ---------------------------------------------------------------------------
# CameraManager: coordinates all CameraWorkers with CameraStorage
# ---------------------------------------------------------------------------

class CameraManager:
    """Manages turning individual cameras ON/OFF, live MJPEG streaming, and snapshots."""

    def __init__(self, storage: CameraStorage) -> None:
        self.storage = storage
        self.ffmpeg_path: str | None = shutil.which("ffmpeg")
        self.has_ffmpeg: bool = bool(self.ffmpeg_path)
        self._lock = threading.RLock()
        self._workers: dict[str, CameraWorker] = {}
        self._sticky_state: dict[str, dict[str, Any]] = {}

    def start_enabled_cameras(self) -> None:
        """Start workers for any cameras persisted as enabled=True (if permission & credentials allow)."""
        for rec in self.storage.list_cameras():
            if rec.get("enabled"):
                if rec.get("disabled_reason"):
                    self.storage.set_enabled(rec["id"], False)
                    continue
                if rec.get("requires_permission") and not rec.get("permission_granted"):
                    self.storage.set_enabled(rec["id"], False)
                    continue
                if rec.get("requires_auth") and not rec.get("password"):
                    self.storage.set_enabled(rec["id"], False)
                    continue
                try:
                    self.turn_on(rec["id"])
                except Exception:
                    pass

    def _on_worker_auth_failure(self, cam_id: str, message: str) -> None:
        self.storage.set_requires_auth(cam_id, True)
        self.storage.set_enabled(cam_id, False)
        with self._lock:
            self._workers.pop(cam_id, None)
            self._sticky_state[cam_id] = {
                "state": "auth_required",
                "error": message,
            }

    def _on_worker_permission_failure(self, cam_id: str, message: str) -> None:
        self.storage.set_permission(cam_id, granted=False, requires_permission=True)
        self.storage.set_enabled(cam_id, False)
        with self._lock:
            self._workers.pop(cam_id, None)
            self._sticky_state[cam_id] = {
                "state": "permission_required",
                "error": message,
            }

    def _on_worker_non_transmitting(
        self,
        cam_id: str,
        message: str = "Auto-disabled: camera is not transmitting",
        failures: int = MAX_CONSECUTIVE_FAILURES,
    ) -> None:
        self.storage.mark_auto_disabled(
            cam_id,
            reason="not_transmitting",
            consecutive_failures=failures,
        )
        with self._lock:
            self._workers.pop(cam_id, None)
            self._sticky_state[cam_id] = {
                "state": "disabled",
                "error": message,
                "transmitting": False,
                "disabled_reason": "not_transmitting",
                "consecutive_failures": failures,
                "feed_category": "offline_disabled",
            }

    def get_sanitized_camera(self, cam_id: str) -> dict[str, Any] | None:
        rec = self.storage.get_camera(cam_id)
        if rec is None:
            return None
        return self._format_camera(rec)

    def list_sanitized_cameras(self) -> list[dict[str, Any]]:
        records = self.storage.list_cameras()
        return [self._format_camera(r) for r in records]

    def _format_camera(self, rec: dict[str, Any]) -> dict[str, Any]:
        cam_id = rec["id"]
        with self._lock:
            worker = self._workers.get(cam_id)
            sticky = self._sticky_state.get(cam_id)

        if rec.get("requires_permission") and not rec.get("permission_granted"):
            if sticky is not None and sticky.get("state") == "permission_required":
                runtime = dict(sticky)
            else:
                runtime = {"state": "permission_required", "error": None}
        elif worker is not None and rec.get("enabled"):
            runtime = worker.get_runtime()
        elif sticky is not None:
            runtime = dict(sticky)
        elif not rec.get("enabled") and rec.get("disabled_reason"):
            runtime = {
                "state": "disabled",
                "error": "Auto-disabled: camera is not transmitting"
                if rec.get("disabled_reason") == "not_transmitting"
                else f"Disabled: {rec.get('disabled_reason')}",
                "transmitting": False,
                "disabled_reason": rec.get("disabled_reason"),
                "consecutive_failures": int(rec.get("consecutive_failures", 0) or 0),
                "feed_category": "offline_disabled",
            }
        else:
            if rec.get("requires_auth") and not rec.get("password"):
                runtime = {"state": "auth_required", "error": None}
            else:
                runtime = {"state": "off", "error": None}
        return sanitize_camera(rec, runtime)

    def set_permission(self, cam_id: str, granted: bool, turn_on: bool = False) -> dict[str, Any]:
        """Grant or revoke explicit connection permission for a camera."""
        rec = self.storage.get_camera(cam_id)
        if rec is None:
            raise CameraNotFoundError(cam_id)

        if not granted:
            # Immediately stop any active stream/ffmpeg process before revoking permission
            self.turn_off(cam_id)
            updated = self.storage.set_permission(cam_id, granted=False)
            if updated is None:
                raise CameraNotFoundError(cam_id)
            with self._lock:
                self._sticky_state.pop(cam_id, None)
            return self._format_camera(updated)

        updated = self.storage.set_permission(cam_id, granted=True)
        if updated is None:
            raise CameraNotFoundError(cam_id)
        with self._lock:
            self._sticky_state.pop(cam_id, None)

        if turn_on:
            return self.turn_on(cam_id, restart=True)
        return self._format_camera(updated)

    def turn_on(self, cam_id: str, restart: bool = False) -> dict[str, Any]:
        rec = self.storage.get_camera(cam_id)
        if rec is None:
            raise CameraNotFoundError(cam_id)

        if rec.get("requires_permission") and not rec.get("permission_granted"):
            with self._lock:
                self._sticky_state[cam_id] = {
                    "state": "permission_required",
                    "error": "Permission is required before connecting to this camera.",
                }
            raise PermissionRequiredError("Permission is required before connecting to this camera.")

        if rec.get("requires_auth") and not rec.get("password"):
            with self._lock:
                self._sticky_state[cam_id] = {
                    "state": "auth_required",
                    "error": "Admin credentials required to turn on this camera.",
                }
            raise AuthRequiredError("Admin credentials are required to turn on this camera.")

        old_worker: CameraWorker | None = None
        with self._lock:
            existing = self._workers.get(cam_id)
            if existing is not None and not restart and rec.get("enabled"):
                return self._format_camera(rec)
            if existing is not None:
                old_worker = self._workers.pop(cam_id)
            self._sticky_state.pop(cam_id, None)

        if old_worker is not None:
            old_worker.stop()

        rec = self.storage.set_enabled(cam_id, True, clear_disabled_reason=True)
        if rec is None:
            raise CameraNotFoundError(cam_id)

        worker = CameraWorker(
            cam_record=rec,
            ffmpeg_path=self.ffmpeg_path,
            on_auth_failure=self._on_worker_auth_failure,
            on_permission_failure=self._on_worker_permission_failure,
            on_non_transmitting=self._on_worker_non_transmitting,
        )
        with self._lock:
            self._workers[cam_id] = worker
        worker.start()

        # Give fast local sources (e.g. test://demo) a tiny moment to produce their first frame
        # so immediate API callers often see state="live" right away.
        if (rec.get("stream_url") or "").lower().startswith(("test://", "demo://")):
            worker.wait_for_frame(0, timeout=0.6)

        return self._format_camera(rec)

    def turn_off(self, cam_id: str) -> dict[str, Any]:
        rec = self.storage.get_camera(cam_id)
        if rec is None:
            raise CameraNotFoundError(cam_id)

        with self._lock:
            worker = self._workers.pop(cam_id, None)
            self._sticky_state.pop(cam_id, None)

        if worker is not None:
            worker.stop()

        rec = self.storage.set_enabled(cam_id, False, clear_disabled_reason=True)
        if rec is None:
            raise CameraNotFoundError(cam_id)
        return self._format_camera(rec)

    def remove_camera(self, cam_id: str) -> bool:
        with self._lock:
            worker = self._workers.pop(cam_id, None)
            self._sticky_state.pop(cam_id, None)
        if worker is not None:
            worker.stop()
        return self.storage.delete_camera(cam_id)

    def iter_frames(self, cam_id: str, timeout: float = 15.0) -> Iterator[bytes]:
        """Yield JPEG frames continuously for an enabled camera."""
        with self._lock:
            worker = self._workers.get(cam_id)
        if worker is None:
            return

        # Emit current frame immediately if available so browser renders without delay
        last_seq = 0
        first = worker.get_latest_frame(wait_timeout=min(timeout, 8.0))
        if first is not None:
            last_seq = worker.frame_seq
            yield first
        else:
            return

        while True:
            with self._lock:
                current = self._workers.get(cam_id)
            if current is not worker:
                break
            frame, new_seq = worker.wait_for_frame(last_seq, timeout=timeout)
            if frame is None:
                # Re-check whether worker is still active
                if worker.get_runtime()["state"] in ("off", "auth_required", "permission_required", "disabled"):
                    break
                continue
            last_seq = new_seq
            yield frame

    def get_snapshot(self, cam_id: str, timeout: float = 4.0) -> bytes | None:
        """Return a single JPEG frame for a camera (live frame or one-shot fetch)."""
        rec = self.storage.get_camera(cam_id)
        if rec is None:
            raise CameraNotFoundError(cam_id)

        if rec.get("requires_permission") and not rec.get("permission_granted"):
            raise PermissionRequiredError("Permission is required before connecting to this camera.")

        with self._lock:
            worker = self._workers.get(cam_id)

        if worker is not None and rec.get("enabled"):
            frame = worker.get_latest_frame(wait_timeout=timeout)
            if frame is not None:
                return frame

        if rec.get("requires_auth") and not rec.get("password"):
            raise AuthRequiredError("Admin credentials are required for this camera.")

        stream_url = (rec.get("stream_url") or "").strip()
        if stream_url.lower().startswith(("test://", "demo://")):
            return generate_synthetic_jpeg(int(time.time() * 4) % 1000)

        snap_url = (rec.get("snapshot_url") or "").strip()
        if snap_url.lower().startswith(("http://", "https://")):
            opener = _build_http_opener(snap_url, rec.get("username") or "", rec.get("password") or "")
            try:
                with opener.open(urllib.request.Request(snap_url), timeout=min(timeout, 6.0)) as resp:
                    data = resp.read(8 * 1024 * 1024)
                    if data.startswith(b"\xff\xd8"):
                        return data
            except urllib.error.HTTPError as exc:
                code = exc.code
                exc.close()
                if code in (401, 403):
                    self._on_worker_auth_failure(
                        cam_id,
                        f"Authentication failed (HTTP {code}). Check admin username and password.",
                    )
                    raise AuthRequiredError("Authentication failed (401 Unauthorized).") from exc
            except Exception:
                return None

        return None

    def shutdown(self) -> None:
        """Cleanly terminate all background workers and FFmpeg subprocesses."""
        with self._lock:
            workers = list(self._workers.values())
            self._workers.clear()
        for w in workers:
            w._stop_event.set()
            w._terminate_proc()
        for w in workers:
            w.stop(timeout=2.0)
