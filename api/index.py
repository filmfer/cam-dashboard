#!/usr/bin/env python3
"""CamGuard NVR — Vercel Python Serverless API Handler (Cloud Mode).

Pure Python 3 standard library implementation exposing:
- GET  /api/health
- GET  /api/analytics/status
- GET  /api/public-cameras
- GET  /api/proxy-image?url=<encoded_url>   (SSRF-hardened public webcam media proxy)
- GET  /api/cameras
- GET  /api/mobile-devices
- POST /api/scan                            (501 cloud_mode guidance)

Local LAN discovery, per-camera credentials, and FFmpeg RTSP transcoding remain
available when running CamGuard locally via `./start.sh` (`server.py`).
"""

from __future__ import annotations

import http.client
import inspect
import ipaddress
import json
import os
import re
import socket
import ssl
import sys
import tempfile
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler
from typing import Any
from urllib.parse import parse_qs, quote, urljoin, urlsplit

_ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT_DIR not in sys.path:
    sys.path.insert(0, _ROOT_DIR)

import public_cameras  # noqa: E402

try:
    import public_catalog_engine  # noqa: E402
except ImportError:  # pragma: no cover - fallback if engine module absent
    public_catalog_engine = None  # type: ignore[assignment]

MAX_PROXY_URL_LENGTH = 2048
MAX_PROXY_BYTES = 5 * 1024 * 1024  # 5 MiB
MAX_PROXY_REDIRECTS = 3
PROXY_TIMEOUT_SEC = 10.0
MAX_CLOUD_JSON_BODY_BYTES = 64 * 1024  # 64 KiB

_VALID_FEED_CATEGORIES: tuple[str, ...] = (
    "live_on",
    "live_intermittent",
    "static_refresh",
    "offline_disabled",
)
_CLOUD_ENGINE_LOCK = threading.Lock()
_CLOUD_CATALOG_ENGINE: Any = None


def _get_cloud_catalog_engine() -> Any:
    """Return a lazily initialized PublicCatalogEngine stored in writable temp dir for serverless."""
    global _CLOUD_CATALOG_ENGINE
    if _CLOUD_CATALOG_ENGINE is not None:
        return _CLOUD_CATALOG_ENGINE
    if public_catalog_engine is None:
        return None
    engine_cls = getattr(public_catalog_engine, "PublicCatalogEngine", None)
    if engine_cls is None:
        return None
    with _CLOUD_ENGINE_LOCK:
        if _CLOUD_CATALOG_ENGINE is None:
            cloud_data_dir = os.path.join(tempfile.gettempdir(), "camguard-cloud-data")
            _CLOUD_CATALOG_ENGINE = engine_cls(data_dir=cloud_data_dir)
    return _CLOUD_CATALOG_ENGINE


def _empty_refresh_status() -> dict[str, Any]:
    return {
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


def _compute_cloud_feed_counts(cameras: list[dict[str, Any]]) -> dict[str, int]:
    counts = {
        "live_on": 0,
        "live_intermittent": 0,
        "static_refresh": 0,
        "offline_disabled": 0,
    }
    classify_fn = getattr(public_catalog_engine, "classify_feed_category", None) if public_catalog_engine else None
    for cam in cameras:
        if not isinstance(cam, dict):
            continue
        cat = str(cam.get("feed_category") or "").strip().lower()
        if cat not in counts:
            if callable(classify_fn):
                cat = str(classify_fn(cam))
            elif cam.get("disabled") or cam.get("transmitting") is False:
                cat = "offline_disabled"
            elif str(cam.get("stream_type") or "").lower() == "snapshot":
                cat = "static_refresh"
            elif str(cam.get("stream_type") or "").lower() == "video":
                cat = "live_intermittent"
            else:
                cat = "live_on"
        if cat in counts:
            counts[cat] += 1
    return counts


def _compute_cloud_country_facets(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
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


def _call_cloud_public_search(
    query: str = "",
    region: str = "",
    limit: int = 60,
    live_apis: bool = True,
    live_only: bool = False,
    feed_category: str = "",
    include_disabled: bool = False,
    extra_cameras: list[dict[str, Any]] | None = None,
    country: str = "",
) -> dict[str, Any]:
    """Call public_cameras.search_public_cameras across both upgraded and legacy signatures."""
    search_fn = public_cameras.search_public_cameras
    norm_cat = str(feed_category or "").strip().lower()
    if norm_cat not in _VALID_FEED_CATEGORIES:
        norm_cat = ""
    norm_country = str(country or "").strip()
    if norm_country.lower() in ("all", "all countries"):
        norm_country = ""
    eff_include_disabled = bool(include_disabled or norm_cat == "offline_disabled")

    params: set[str] = set()
    has_var_kw = False
    try:
        sig = inspect.signature(search_fn)
        params = set(sig.parameters.keys())
        has_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.parameters.values())
    except (TypeError, ValueError):
        pass

    def _supports(name: str) -> bool:
        return has_var_kw or name in params

    kwargs: dict[str, Any] = {
        "query": query,
        "region": region,
        "limit": limit,
        "live_apis": live_apis,
        "live_only": live_only,
    }
    if _supports("feed_category"):
        kwargs["feed_category"] = norm_cat
    if _supports("include_disabled"):
        kwargs["include_disabled"] = eff_include_disabled
    if _supports("extra_cameras") and extra_cameras is not None:
        kwargs["extra_cameras"] = extra_cameras
    if _supports("country"):
        kwargs["country"] = norm_country

    payload = dict(search_fn(**kwargs))
    cams = payload.get("cameras") if isinstance(payload.get("cameras"), list) else []
    if "feed_category_counts" not in payload:
        payload["feed_category_counts"] = _compute_cloud_feed_counts(cams)
    if "countries" not in payload:
        payload["countries"] = _compute_cloud_country_facets(cams)
    return payload

FEATURED_CLOUD_CAMERA_IDS: tuple[str, ...] = (
    "pub-traffic-eu-uk-london-piccadilly",
    "pub-live-eu-uk-london-tower-bridge",
    "pub-live-space-nasa-tv-public",
    "pub-traffic-am-ca-d7-101",
)

_HLS_PLAYLIST_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "application/vnd.apple.mpegurl",
        "application/x-mpegurl",
        "audio/mpegurl",
        "audio/x-mpegurl",
    }
)

_ALLOWED_NON_IMAGE_CONTENT_TYPES: frozenset[str] = _HLS_PLAYLIST_CONTENT_TYPES | frozenset(
    {
        "video/mp4",
    }
)

_PATH_GATED_MEDIA_CONTENT_TYPES: frozenset[str] = frozenset(
    {
        "video/mp2t",
        "video/iso.segment",
        "audio/mp4",
        "application/octet-stream",
    }
)

_ALLOWED_SEGMENT_EXTENSIONS: tuple[str, ...] = (".ts", ".m4s", ".mp4", ".m3u8")
_HLS_URI_ATTR_RE = re.compile(r'URI="([^"]+)"')
_BYTE_RANGE_RE = re.compile(r"^bytes=(\d*)-(\d*)$")

_BLOCKED_EXACT_HOSTS: frozenset[str] = frozenset(
    {
        "localhost",
        "ip6-localhost",
        "ip6-loopback",
        "metadata",
        "metadata.google.internal",
        "metadata.goog",
        "instance-data",
        "0.0.0.0",
        "169.254.169.254",
    }
)

_BLOCKED_HOST_SUFFIXES: tuple[str, ...] = (
    ".localhost",
    ".local",
    ".internal",
    ".localdomain",
    ".home.arpa",
)

_BLOCKED_IPV4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.ip_network("0.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("100.64.0.0/10"),
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.0.0.0/24"),
    ipaddress.ip_network("192.0.2.0/24"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("198.18.0.0/15"),
    ipaddress.ip_network("198.51.100.0/24"),
    ipaddress.ip_network("203.0.113.0/24"),
    ipaddress.ip_network("224.0.0.0/4"),
    ipaddress.ip_network("240.0.0.0/4"),
)

_BLOCKED_IPV6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.ip_network("::/128"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("::ffff:0:0/96"),
    ipaddress.ip_network("64:ff9b::/96"),
    ipaddress.ip_network("100::/64"),
    ipaddress.ip_network("2001::/32"),
    ipaddress.ip_network("2001:db8::/32"),
    ipaddress.ip_network("2002::/16"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
    ipaddress.ip_network("ff00::/8"),
)

_REDIRECT_STATUSES: frozenset[int] = frozenset({301, 302, 303, 307, 308})


class ProxyValidationError(Exception):
    """Raised when a proxy target URL fails SSRF or format validation."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


def _is_public_global_ip(ip_str: str) -> bool:
    """Return True strictly if `ip_str` is a globally routable public IP address."""
    raw = str(ip_str or "").strip()
    if not raw or "%" in raw:
        return False

    try:
        addr = ipaddress.ip_address(raw)
    except ValueError:
        return False

    if isinstance(addr, ipaddress.IPv6Address):
        if addr.ipv4_mapped is not None:
            return _is_public_global_ip(str(addr.ipv4_mapped))
        if addr.sixtofour is not None or addr.teredo is not None:
            return False
        if not (
            addr.is_global
            and not addr.is_private
            and not addr.is_loopback
            and not addr.is_link_local
            and not addr.is_multicast
            and not addr.is_reserved
            and not addr.is_unspecified
        ):
            return False
        for net in _BLOCKED_IPV6_NETWORKS:
            if addr in net:
                return False
        return True

    # IPv4
    if not (
        addr.is_global
        and not addr.is_private
        and not addr.is_loopback
        and not addr.is_link_local
        and not addr.is_multicast
        and not addr.is_reserved
        and not addr.is_unspecified
    ):
        return False
    for net in _BLOCKED_IPV4_NETWORKS:
        if addr in net:
            return False
    return True


def _is_allowed_content_type(raw_content_type: str, url_path: str = "") -> str | None:
    """Validate and return normalized media content type if allowlisted, else None."""
    ctype = str(raw_content_type or "").split(";", 1)[0].strip().lower()
    if not ctype:
        return None
    if ctype.startswith("image/"):
        # Block SVG/XML image types to prevent scriptable payloads through the proxy
        if "svg" in ctype or "xml" in ctype:
            return None
        return ctype
    if ctype in _ALLOWED_NON_IMAGE_CONTENT_TYPES:
        return ctype
    if ctype in _PATH_GATED_MEDIA_CONTENT_TYPES:
        clean_path = urlsplit(str(url_path or "")).path.lower()
        if clean_path.endswith(_ALLOWED_SEGMENT_EXTENSIONS):
            return ctype
    return None


def _proxy_wrap_uri(raw_uri: str, base_url: str, proxy_prefix: str = "/api/proxy-image?url=") -> str:
    """Resolve a playlist URI against `base_url` and wrap it in the same-origin proxy URL."""
    trimmed = str(raw_uri or "").strip()
    if not trimmed:
        return trimmed
    if trimmed.startswith(proxy_prefix):
        return trimmed
    abs_url = urljoin(base_url, trimmed)
    return f"{proxy_prefix}{quote(abs_url, safe='')}"


def rewrite_hls_playlist(
    playlist_text: str,
    base_url: str,
    proxy_prefix: str = "/api/proxy-image?url=",
) -> str:
    """Rewrite all media segment, variant playlist, and tag URI="..." references in an M3U8."""
    cleaned = playlist_text.lstrip("\ufeff")
    out_lines: list[str] = []
    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            out_lines.append("")
            continue
        if stripped.startswith("#"):
            if 'URI="' in raw_line:
                rewritten = _HLS_URI_ATTR_RE.sub(
                    lambda m: f'URI="{_proxy_wrap_uri(m.group(1), base_url, proxy_prefix)}"',
                    raw_line,
                )
                out_lines.append(rewritten)
            else:
                out_lines.append(raw_line)
        else:
            out_lines.append(_proxy_wrap_uri(stripped, base_url, proxy_prefix))
    return "\n".join(out_lines) + ("\n" if cleaned.endswith("\n") else "")


def _parse_literal_ip_candidate(hostname: str) -> str | None:
    """Return normalized IP string if `hostname` is an IP literal (including shorthand/int IPv4)."""
    clean = hostname.strip()
    if not clean:
        return None
    try:
        return str(ipaddress.ip_address(clean))
    except ValueError:
        pass
    # Catch integer / octal / hex / shorthand IPv4 literals (e.g. 2130706433, 0x7f000001, 127.1)
    if all(ch in "0123456789abcdefABCDEFxX." for ch in clean):
        try:
            packed = socket.inet_aton(clean)
            return socket.inet_ntoa(packed)
        except OSError:
            pass
    return None


def validate_and_resolve_proxy_url(raw_url: str) -> tuple[str, str, int, str, str, list[str]]:
    """Validate an HTTP/HTTPS proxy URL and resolve it strictly to public global IPs.

    Returns:
        (scheme, hostname, port, host_header, request_target, resolved_public_ips)

    Raises:
        ProxyValidationError: HTTP 400 for malformed/unsupported URLs or HTTP 403 for
        non-public/private/loopback/metadata/internal targets.
    """
    url = str(raw_url or "").strip()
    if not url:
        raise ProxyValidationError(HTTPStatus.BAD_REQUEST, "missing_url", "Query parameter 'url' is required.")
    if len(url) > MAX_PROXY_URL_LENGTH:
        raise ProxyValidationError(HTTPStatus.BAD_REQUEST, "url_too_long", "URL exceeds maximum allowed length.")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in url):
        raise ProxyValidationError(HTTPStatus.BAD_REQUEST, "invalid_url", "URL contains invalid control characters.")

    parsed = urlsplit(url)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ProxyValidationError(
            HTTPStatus.BAD_REQUEST,
            "invalid_scheme",
            "Only http:// and https:// URLs are permitted.",
        )

    if parsed.username is not None or parsed.password is not None:
        raise ProxyValidationError(
            HTTPStatus.BAD_REQUEST,
            "credentials_not_allowed",
            "Embedded URL credentials are not permitted.",
        )

    hostname = (parsed.hostname or "").strip().lower()
    if not hostname or any(ch.isspace() for ch in hostname):
        raise ProxyValidationError(HTTPStatus.BAD_REQUEST, "invalid_host", "URL must specify a valid hostname.")

    normalized_host = hostname.rstrip(".")
    if normalized_host in _BLOCKED_EXACT_HOSTS or any(
        normalized_host.endswith(suffix) for suffix in _BLOCKED_HOST_SUFFIXES
    ):
        raise ProxyValidationError(
            HTTPStatus.FORBIDDEN,
            "blocked_host",
            "Access to local, private, or metadata hosts is forbidden.",
        )

    try:
        explicit_port = parsed.port
    except ValueError as exc:
        raise ProxyValidationError(HTTPStatus.BAD_REQUEST, "invalid_port", "URL contains an invalid port.") from exc

    default_port = 443 if scheme == "https" else 80
    port = explicit_port if explicit_port is not None else default_port
    if port < 1 or port > 65535 or (port < 1024 and port not in (80, 443)):
        raise ProxyValidationError(
            HTTPStatus.FORBIDDEN,
            "blocked_port",
            "Target port is not allowed for webcam media proxying.",
        )

    # Check literal IPs BEFORE DNS lookup so private/loopback/metadata IPs are rejected immediately
    literal_ip = _parse_literal_ip_candidate(hostname)
    if literal_ip is not None:
        if not _is_public_global_ip(literal_ip):
            raise ProxyValidationError(
                HTTPStatus.FORBIDDEN,
                "blocked_ip",
                "Target IP address is not a globally routable public address.",
            )
        resolved_ips = [literal_ip]
    else:
        try:
            addr_infos = socket.getaddrinfo(hostname, port, type=socket.SOCK_STREAM)
        except OSError as exc:
            raise ProxyValidationError(
                HTTPStatus.BAD_GATEWAY,
                "dns_resolution_failed",
                "Unable to resolve target hostname.",
            ) from exc

        resolved_ips = []
        seen_ips: set[str] = set()
        for info in addr_infos:
            sockaddr = info[4]
            if not sockaddr:
                continue
            ip_val = str(sockaddr[0])
            if not _is_public_global_ip(ip_val):
                raise ProxyValidationError(
                    HTTPStatus.FORBIDDEN,
                    "blocked_ip",
                    "Target resolves to a private, loopback, link-local, or reserved IP address.",
                )
            if ip_val not in seen_ips:
                seen_ips.add(ip_val)
                resolved_ips.append(ip_val)

        if not resolved_ips:
            raise ProxyValidationError(
                HTTPStatus.BAD_GATEWAY,
                "dns_resolution_failed",
                "Hostname did not resolve to any routable public address.",
            )

    host_header = hostname
    if ":" in hostname and not hostname.startswith("["):
        host_header = f"[{hostname}]"
    if explicit_port is not None and explicit_port != default_port:
        host_header = f"{host_header}:{explicit_port}"

    req_path = parsed.path or "/"
    if not req_path.startswith("/"):
        req_path = "/" + req_path
    if parsed.query:
        req_path = f"{req_path}?{parsed.query}"

    return scheme, hostname, port, host_header, req_path, resolved_ips


class _PinnedHTTPSConnection(http.client.HTTPSConnection):
    """HTTPSConnection pinned to a pre-validated IP while verifying TLS against the hostname."""

    def __init__(
        self,
        resolved_ip: str,
        port: int,
        sni_hostname: str,
        timeout: float = PROXY_TIMEOUT_SEC,
        context: ssl.SSLContext | None = None,
    ) -> None:
        super().__init__(
            resolved_ip,
            port=port,
            timeout=timeout,
            context=context or ssl.create_default_context(),
        )
        self._resolved_ip = resolved_ip
        self._sni_hostname = sni_hostname

    def connect(self) -> None:
        raw_sock = socket.create_connection(
            (self._resolved_ip, self.port),
            self.timeout,
            self.source_address,
        )
        if self._tunnel_host:
            self.sock = raw_sock
            self._tunnel()
        self.sock = self._context.wrap_socket(raw_sock, server_hostname=self._sni_hostname)


def fetch_proxied_media(raw_url: str) -> tuple[bytes, str]:
    """Fetch image or HLS/MP4 media with full SSRF validation on initial URL and every redirect."""
    current_url = str(raw_url or "").strip()
    ssl_ctx = ssl.create_default_context()

    for hop in range(MAX_PROXY_REDIRECTS + 1):
        scheme, hostname, port, host_header, req_target, resolved_ips = validate_and_resolve_proxy_url(current_url)
        target_ip = resolved_ips[0]

        conn: http.client.HTTPConnection | None = None
        try:
            if scheme == "https":
                conn = _PinnedHTTPSConnection(
                    resolved_ip=target_ip,
                    port=port,
                    sni_hostname=hostname,
                    timeout=PROXY_TIMEOUT_SEC,
                    context=ssl_ctx,
                )
            else:
                conn = http.client.HTTPConnection(
                    target_ip,
                    port=port,
                    timeout=PROXY_TIMEOUT_SEC,
                )

            conn.request(
                "GET",
                req_target,
                headers={
                    "Host": host_header,
                    "User-Agent": "CamGuard-NVR-Cloud/1.0 (+https://github.com)",
                    "Accept": (
                        "image/*, application/vnd.apple.mpegurl, application/x-mpegurl, "
                        "video/mp4, video/mp2t, video/iso.segment, application/octet-stream;q=0.7"
                    ),
                    "Accept-Encoding": "identity",
                    "Connection": "close",
                },
            )
            resp = conn.getresponse()

            if resp.status in _REDIRECT_STATUSES:
                location = resp.getheader("Location")
                resp.read(4096)
                if not location:
                    raise ProxyValidationError(
                        HTTPStatus.BAD_GATEWAY,
                        "invalid_redirect",
                        "Upstream returned a redirect without a Location header.",
                    )
                if hop >= MAX_PROXY_REDIRECTS:
                    raise ProxyValidationError(
                        HTTPStatus.BAD_GATEWAY,
                        "too_many_redirects",
                        "Upstream exceeded maximum allowed redirects.",
                    )
                current_url = urljoin(current_url, location.strip())
                continue

            if resp.status != HTTPStatus.OK:
                raise ProxyValidationError(
                    HTTPStatus.BAD_GATEWAY,
                    "upstream_error",
                    f"Upstream media server returned HTTP {resp.status}.",
                )

            final_path = urlsplit(current_url).path
            raw_ctype = resp.getheader("Content-Type", "")
            allowed_ctype = _is_allowed_content_type(raw_ctype, url_path=final_path)
            if allowed_ctype is None:
                raise ProxyValidationError(
                    HTTPStatus.FORBIDDEN,
                    "disallowed_content_type",
                    "Upstream returned a content type not permitted by the media proxy.",
                )

            content_len_hdr = resp.getheader("Content-Length")
            if content_len_hdr:
                try:
                    if int(content_len_hdr) > MAX_PROXY_BYTES:
                        raise ProxyValidationError(
                            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                            "payload_too_large",
                            f"Upstream media exceeds {MAX_PROXY_BYTES // (1024 * 1024)} MB limit.",
                        )
                except ValueError:
                    pass

            chunks: list[bytes] = []
            total = 0
            while True:
                chunk = resp.read(65536)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_PROXY_BYTES:
                    raise ProxyValidationError(
                        HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                        "payload_too_large",
                        f"Upstream media exceeds {MAX_PROXY_BYTES // (1024 * 1024)} MB limit.",
                    )
                chunks.append(chunk)

            payload = b"".join(chunks)
            is_hls_candidate = allowed_ctype in _HLS_PLAYLIST_CONTENT_TYPES or final_path.lower().endswith(".m3u8")
            if is_hls_candidate:
                text = payload.decode("utf-8", errors="replace")
                trimmed_head = text.lstrip("\ufeff \t\r\n")
                if trimmed_head.startswith("#EXTM3U"):
                    rewritten_bytes = rewrite_hls_playlist(text, base_url=current_url).encode("utf-8")
                    if len(rewritten_bytes) > MAX_PROXY_BYTES:
                        raise ProxyValidationError(
                            HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                            "payload_too_large",
                            f"Rewritten HLS playlist exceeds {MAX_PROXY_BYTES // (1024 * 1024)} MB limit.",
                        )
                    return rewritten_bytes, "application/vnd.apple.mpegurl"
                if allowed_ctype == "application/octet-stream":
                    raise ProxyValidationError(
                        HTTPStatus.FORBIDDEN,
                        "disallowed_content_type",
                        "Upstream .m3u8 payload is not a valid #EXTM3U playlist.",
                    )

            return payload, allowed_ctype
        except ProxyValidationError:
            raise
        except (OSError, http.client.HTTPException, ssl.SSLError) as exc:
            raise ProxyValidationError(
                HTTPStatus.BAD_GATEWAY,
                "upstream_fetch_failed",
                f"Failed to fetch upstream media: {type(exc).__name__}",
            ) from exc
        finally:
            if conn is not None:
                try:
                    conn.close()
                except Exception:
                    pass

    raise ProxyValidationError(
        HTTPStatus.BAD_GATEWAY,
        "too_many_redirects",
        "Upstream exceeded maximum allowed redirects.",
    )


def get_featured_cloud_cameras() -> list[dict[str, Any]]:
    """Return curated live video public cameras for first-visit Cloud Mode seeding."""
    featured: list[dict[str, Any]] = []
    for cid in FEATURED_CLOUD_CAMERA_IDS:
        cam = public_cameras.get_public_camera(cid)
        if isinstance(cam, dict):
            featured.append(cam)
    return featured


class handler(BaseHTTPRequestHandler):
    """Vercel Python Serverless HTTP handler for CamGuard NVR Cloud Mode."""

    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet serverless stdout logging (never log proxied URLs or query args)
        return

    def _send_common_headers(self, cors: bool = True) -> None:
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "SAMEORIGIN")
        self.send_header("Referrer-Policy", "no-referrer")
        if cors:
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, HEAD, POST, PUT, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Accept, Range")

    def _send_json(
        self,
        status: int,
        payload: dict[str, Any],
        cache_control: str = "no-store",
    ) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(int(status))
        self._send_common_headers(cors=True)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Cache-Control", cache_control)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def _send_error_json(self, status: int, code: str, message: str) -> None:
        self._send_json(status, {"error": code, "message": message}, cache_control="no-store")

    def do_OPTIONS(self) -> None:
        self.send_response(HTTPStatus.NO_CONTENT)
        self._send_common_headers(cors=True)
        self.send_header("Allow", "GET, POST, PUT, OPTIONS")
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def _resolve_request(self) -> tuple[str, dict[str, list[str]]]:
        parsed = urlsplit(self.path)
        query = parse_qs(parsed.query, keep_blank_values=True)
        override = (query.get("__route") or [""])[0].strip()
        if override:
            raw_path = urlsplit(override).path
        else:
            raw_path = parsed.path
        path = raw_path.rstrip("/") or "/"
        return path, query

    def _serve_static(self, rel_name: str, head_only: bool = False) -> None:
        allowed = {
            "index.html": "text/html; charset=utf-8",
            "styles.css": "text/css; charset=utf-8",
            "app.js": "application/javascript; charset=utf-8",
            "traffic_counter.js": "application/javascript; charset=utf-8",
            "hls.min.js": "application/javascript; charset=utf-8",
        }
        content_type = allowed.get(rel_name)
        if not content_type:
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Static asset not found: {rel_name}")
            return
        static_path = os.path.join(_ROOT_DIR, "static", rel_name)
        if not os.path.isfile(static_path):
            self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Static file missing: {rel_name}")
            return
        with open(static_path, "rb") as fh:
            data = fh.read()
        self.send_response(HTTPStatus.OK)
        self._send_common_headers(cors=False)
        self.send_header("Content-Type", content_type)
        self.send_header("Cache-Control", "public, max-age=60")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def do_HEAD(self) -> None:
        path, _ = self._resolve_request()
        if path in ("/", "/index.html", "/static/index.html"):
            self._serve_static("index.html", head_only=True)
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):], head_only=True)
            return
        self.send_response(
            HTTPStatus.OK if path in ("/api/health", "/api/analytics/status") else HTTPStatus.NOT_FOUND
        )
        self._send_common_headers(cors=True)
        self.send_header("Content-Length", "0")
        self.send_header("Connection", "close")
        self.end_headers()

    def do_GET(self) -> None:
        path, query = self._resolve_request()

        if path in ("/", "/index.html", "/static/index.html"):
            self._serve_static("index.html")
            return
        if path.startswith("/static/"):
            self._serve_static(path[len("/static/"):])
            return

        if path == "/api/health":
            self._send_json(
                HTTPStatus.OK,
                {
                    "status": "ok",
                    "mode": "cloud",
                    "ffmpeg": False,
                    "camera_count": 0,
                    "mobile_device_count": 0,
                },
                cache_control="no-store",
            )
            return

        if path == "/api/analytics/status":
            self._send_json(
                HTTPStatus.OK,
                {
                    "mode": "cloud",
                    "backend_supported": False,
                    "browser_ai_supported": True,
                    "engines": {
                        "active_default": "browser_ai",
                        "yolo_onnx": {"available": False},
                        "ultralytics": {"available": False},
                        "motion_fallback": {"available": False},
                    },
                    "active_cameras": [],
                    "classes": [
                        "person",
                        "car",
                        "bus",
                        "truck",
                        "motorbike",
                    ],
                    "message": "Client-side Browser AI counting runs directly on your device on Vercel Free.",
                },
                cache_control="no-store",
            )
            return

        if path == "/api/public-cameras":
            self._handle_public_cameras(query)
            return

        if path == "/api/public-cameras/refresh/status":
            self._handle_public_cameras_refresh_status()
            return

        if path == "/api/proxy-image":
            self._handle_proxy_image(query)
            return

        if path == "/api/cameras":
            self._send_json(
                HTTPStatus.OK,
                {
                    "cameras": [],
                    "mobile_devices": [],
                    "scanning": False,
                    "last_scan": None,
                    "mode": "cloud",
                },
                cache_control="no-store",
            )
            return

        if path == "/api/mobile-devices":
            self._send_json(
                HTTPStatus.OK,
                {
                    "cameras": [],
                    "mobile_devices": [],
                    "count": 0,
                    "scanning": False,
                    "last_scan": None,
                    "mode": "cloud",
                },
                cache_control="no-store",
            )
            return

        if path.startswith("/api/cameras/") and path.endswith("/analytics"):
            self._send_json(
                HTTPStatus.NOT_IMPLEMENTED,
                {
                    "error": "cloud_mode",
                    "message": (
                        "Server-side 24/7 counting is only available locally (./start.sh). "
                        "Use Client-side Browser AI counting directly in your browser on Vercel Free."
                    ),
                },
                cache_control="no-store",
            )
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_POST(self) -> None:
        path, _ = self._resolve_request()

        if path == "/api/scan":
            self._send_json(
                HTTPStatus.NOT_IMPLEMENTED,
                {
                    "error": "cloud_mode",
                    "message": (
                        "LAN camera & mobile scanning is only available when running CamGuard "
                        "locally (./start.sh). Use Public Cams to watch live worldwide feeds on Vercel."
                    ),
                },
                cache_control="no-store",
            )
            return

        if path == "/api/public-cameras/refresh":
            self._handle_public_cameras_refresh()
            return

        if path.startswith("/api/cameras") or path.startswith("/api/public-cameras"):
            self._send_json(
                HTTPStatus.NOT_IMPLEMENTED,
                {
                    "error": "cloud_mode",
                    "message": (
                        "In Cloud Mode, your camera wall is stored in your browser (localStorage). "
                        "Run ./start.sh locally for server-side NVR storage, RTSP streams, and LAN scanning."
                    ),
                },
                cache_control="no-store",
            )
            return

        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_PUT(self) -> None:
        path, _ = self._resolve_request()
        if path.startswith("/api/cameras"):
            self._send_json(
                HTTPStatus.NOT_IMPLEMENTED,
                {
                    "error": "cloud_mode",
                    "message": (
                        "Server-side counting line storage is only available locally (./start.sh). "
                        "In Cloud Mode, Browser AI settings are saved in your browser."
                    ),
                },
                cache_control="no-store",
            )
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def do_DELETE(self) -> None:
        path, _ = self._resolve_request()
        if path.startswith("/api/cameras"):
            self._send_json(
                HTTPStatus.NOT_IMPLEMENTED,
                {
                    "error": "cloud_mode",
                    "message": "Cameras are managed in browser localStorage in Cloud Mode.",
                },
                cache_control="no-store",
            )
            return
        self._send_error_json(HTTPStatus.NOT_FOUND, "not_found", f"Route not found: {path}")

    def _read_optional_json_body(self) -> dict[str, Any]:
        length_hdr = self.headers.get("Content-Length")
        if not length_hdr:
            return {}
        try:
            length = int(length_hdr)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header.") from exc
        if length <= 0:
            return {}
        if length > MAX_CLOUD_JSON_BODY_BYTES:
            raise ValueError("Request body too large.")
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

    def _handle_public_cameras(self, query: dict[str, list[str]]) -> None:
        engine = _get_cloud_catalog_engine()
        extra_cameras: list[dict[str, Any]] | None = None
        if engine is not None:
            getter = getattr(engine, "get_merged_cameras", None) or getattr(engine, "list_catalog_cameras", None)
            if callable(getter):
                try:
                    cams = getter()
                    if isinstance(cams, list):
                        extra_cameras = cams
                except Exception:
                    pass

        featured_raw = (query.get("featured") or [""])[0].strip().lower()
        if featured_raw in ("1", "true", "yes"):
            featured = get_featured_cloud_cameras()
            self._send_json(
                HTTPStatus.OK,
                {
                    "cameras": featured,
                    "regions": public_cameras.list_regions(),
                    "countries": _compute_cloud_country_facets(featured),
                    "total": len(featured),
                    "live_video_count": len(featured),
                    "feed_category_counts": _compute_cloud_feed_counts(featured),
                    "sources": ["curated_verified"],
                    "featured": True,
                },
                cache_control="public, max-age=300, s-maxage=600",
            )
            return

        q = (query.get("q") or [""])[0].strip()
        region = (query.get("region") or [""])[0].strip()
        if region.lower() == "all":
            region = ""
        country = (query.get("country") or [""])[0].strip()
        if country.lower() in ("all", "all countries"):
            country = ""
        live_only_raw = (query.get("live_only") or [""])[0].strip().lower()
        live_only = live_only_raw in ("1", "true", "yes", "on") or region.lower() == "live video"
        live_apis_raw = (query.get("live_apis") or ["1"])[0].strip().lower()
        live_apis = live_apis_raw not in ("0", "false", "no", "off")
        feed_category = (query.get("feed_category") or [""])[0].strip().lower()
        if feed_category not in _VALID_FEED_CATEGORIES:
            feed_category = ""
        include_disabled_raw = (query.get("include_disabled") or [""])[0].strip().lower()
        include_disabled = include_disabled_raw in ("1", "true", "yes", "on") or feed_category == "offline_disabled"
        limit_raw = (query.get("limit") or ["60"])[0]
        try:
            limit = max(1, min(200, int(limit_raw)))
        except (TypeError, ValueError):
            limit = 60

        try:
            payload = _call_cloud_public_search(
                query=q,
                region=region,
                limit=limit,
                live_apis=live_apis,
                live_only=live_only,
                feed_category=feed_category,
                include_disabled=include_disabled,
                extra_cameras=extra_cameras,
                country=country,
            )
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "public_search_failed",
                f"Failed to search public cameras: {type(exc).__name__}",
            )
            return

        if engine is not None and callable(getattr(engine, "get_status", None)):
            try:
                payload["refresh_status"] = engine.get_status()
            except Exception:
                pass

        self._send_json(
            HTTPStatus.OK,
            payload,
            cache_control="public, max-age=30, s-maxage=60, stale-while-revalidate=300",
        )

    def _handle_public_cameras_refresh(self) -> None:
        engine = _get_cloud_catalog_engine()
        if engine is None:
            self._send_error_json(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "catalog_engine_unavailable",
                "Public catalog discovery engine is unavailable in this deployment.",
            )
            return

        try:
            body = self._read_optional_json_body()
        except ValueError as exc:
            self._send_error_json(HTTPStatus.BAD_REQUEST, "bad_request", str(exc))
            return

        try:
            verify_sample = max(1, min(40, int(body.get("verify_sample", 20))))
        except (TypeError, ValueError):
            verify_sample = 20
        discover_apis = bool(body.get("discover_apis", True))

        try:
            sync_fn = getattr(engine, "sync_cloud_refresh", None)
            if callable(sync_fn):
                sig = inspect.signature(sync_fn)
                if "discover_apis" in sig.parameters:
                    status = dict(sync_fn(verify_sample=verify_sample, discover_apis=discover_apis))
                else:
                    status = dict(sync_fn(verify_sample=verify_sample))
            else:
                status = dict(engine.get_status())
        except Exception as exc:
            self._send_error_json(
                HTTPStatus.INTERNAL_SERVER_ERROR,
                "refresh_failed",
                f"Cloud camera verification failed: {type(exc).__name__}",
            )
            return

        try:
            getter = getattr(engine, "get_merged_cameras", None) or getattr(engine, "list_catalog_cameras", None)
            extra_cams = getter() if callable(getter) else None
            counts_res = _call_cloud_public_search(
                limit=1,
                live_apis=False,
                include_disabled=True,
                extra_cameras=extra_cams if isinstance(extra_cams, list) else None,
            )
            feed_counts = counts_res.get("feed_category_counts") or {}
        except Exception:
            feed_counts = {}

        self._send_json(
            HTTPStatus.OK,
            {
                **status,
                "feed_category_counts": feed_counts,
                "mode": "cloud",
            },
            cache_control="no-store",
        )

    def _handle_public_cameras_refresh_status(self) -> None:
        engine = _get_cloud_catalog_engine()
        if engine is None:
            self._send_json(
                HTTPStatus.OK,
                {**_empty_refresh_status(), "mode": "cloud"},
                cache_control="no-store",
            )
            return
        try:
            status = dict(engine.get_status())
        except Exception:
            status = _empty_refresh_status()
        self._send_json(
            HTTPStatus.OK,
            {**status, "mode": "cloud"},
            cache_control="no-store",
        )

    def _handle_proxy_image(self, query: dict[str, list[str]]) -> None:
        raw_url = (query.get("url") or [""])[0]
        try:
            data, content_type = fetch_proxied_media(raw_url)
        except ProxyValidationError as exc:
            self._send_error_json(exc.status, exc.code, exc.message)
            return

        is_playlist = content_type in _HLS_PLAYLIST_CONTENT_TYPES
        cache_hdr = "no-store" if is_playlist else "public, max-age=5"

        # Support single HTTP byte-range requests for smooth MP4 <video> playback (e.g. Safari)
        range_hdr = (self.headers.get("Range") or "").strip() if not is_playlist else ""
        if range_hdr and data:
            m = _BYTE_RANGE_RE.match(range_hdr)
            if m:
                start_s, end_s = m.group(1), m.group(2)
                total_len = len(data)
                if start_s == "" and end_s != "":
                    suffix_len = int(end_s)
                    start = max(0, total_len - suffix_len)
                    end = total_len - 1
                elif start_s != "":
                    start = int(start_s)
                    end = int(end_s) if end_s != "" else total_len - 1
                else:
                    start, end = 0, -1

                if 0 <= start < total_len:
                    end = min(end, total_len - 1)
                    if end >= start:
                        slice_bytes = data[start : end + 1]
                        self.send_response(HTTPStatus.PARTIAL_CONTENT)
                        self._send_common_headers(cors=True)
                        self.send_header("Content-Type", content_type)
                        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
                        self.send_header("Accept-Ranges", "bytes")
                        self.send_header("Content-Range", f"bytes {start}-{end}/{total_len}")
                        self.send_header("Cache-Control", cache_hdr)
                        self.send_header("Content-Length", str(len(slice_bytes)))
                        self.send_header("Connection", "close")
                        self.end_headers()
                        self.wfile.write(slice_bytes)
                        return

        self.send_response(HTTPStatus.OK)
        self._send_common_headers(cors=True)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Security-Policy", "default-src 'none'; sandbox")
        if not is_playlist:
            self.send_header("Accept-Ranges", "bytes")
        self.send_header("Cache-Control", cache_hdr)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(data)
