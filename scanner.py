"""Standards-based local network IP camera & NVR discovery module.

Pure Python 3 standard library only (macOS & Linux compatible).
Performs ONLY authorized, non-intrusive discovery:
  - ONVIF WS-Discovery (UDP multicast 239.255.255.250:3702)
  - SSDP / UPnP (UDP multicast 239.255.255.250:1900)
  - mDNS / Bonjour (`dns-sd` on macOS, `avahi-browse` on Linux)
  - Fast concurrent subnet sweep (ping + TCP connect on standard camera ports)
  - ARP table MAC OUI vendor lookup
  - Non-intrusive HTTP GET `/` and RTSP `OPTIONS` fingerprinting

No credential guessing, no default password testing, and no authentication bypass.
"""

from __future__ import annotations

import concurrent.futures
from dataclasses import dataclass, field
from datetime import datetime, timezone
import errno
import glob
import http.client
import ipaddress
import os
import re
import selectors
import shutil
import socket
import ssl
import subprocess
import sys
import time
import urllib.parse
import urllib.request
import uuid
import xml.etree.ElementTree as ET

try:
    import resource
except ImportError:  # Unix-only module; not available on Windows
    resource = None  # type: ignore[assignment]

try:
    from . import oui_vendors
except ImportError:
    import oui_vendors


# Standard camera / NVR TCP ports to probe
CAMERA_PORTS: tuple[int, ...] = (554, 8554, 80, 443, 8000, 8080, 8899, 37777, 34567, 1935)
EXTRA_CAMERA_PORTS: tuple[int, ...] = (2020, 4747)
PRIMARY_DISCOVERY_PORTS: tuple[int, ...] = (554, 80, 8899, 8000, 37777, 8554, 443, 8080, 34567, 1935)
DEDICATED_CAMERA_PORTS: frozenset[int] = frozenset({554, 8554, 8899, 37777, 34567, 1935})
RTSP_PORTS: tuple[int, ...] = (554, 8554)
HTTP_PORTS: tuple[int, ...] = (80, 8080, 4747, 8000, 8899, 443)

MDNS_SERVICE_TYPES: tuple[str, ...] = (
    "_rtsp._tcp",
    "_onvif._tcp",
    "_axis-video._tcp",
    "_hap._tcp",
    "_http._tcp",
    "_miio._udp",
)

MDNS_MOBILE_SERVICE_TYPES: tuple[str, ...] = (
    "_companion-link._tcp",
    "_apple-mobdev2._tcp",
    "_rdlink._tcp",
    "_googcrossdevice._tcp",
    "_nearbypresence._tcp",
    "_device-info._tcp",
    "_airplay._tcp",
)

ALL_MDNS_SERVICE_TYPES: tuple[str, ...] = MDNS_SERVICE_TYPES + MDNS_MOBILE_SERVICE_TYPES

MDNS_MOBILE_SOURCE_NAMES: dict[str, str] = {
    "_companion-link._tcp": "mdns_companion",
    "_apple-mobdev2._tcp": "mdns_apple_mobdev",
    "_rdlink._tcp": "mdns_rdlink",
    "_googcrossdevice._tcp": "mdns_googcrossdevice",
    "_nearbypresence._tcp": "mdns_nearbypresence",
    "_device-info._tcp": "mdns_device_info",
    "_airplay._tcp": "mdns_airplay",
}

PHONE_ONLY_BRANDS: frozenset[str] = frozenset(
    {
        "OnePlus",
        "Motorola",
        "OPPO",
        "Realme",
        "Vivo",
        "Nothing",
        "HTC",
        "Nokia",
    }
)

# HTTP/SSDP/mDNS signatures strongly indicating an IP camera or NVR
CAMERA_TEXT_PATTERNS: tuple[tuple[str, str | None], ...] = (
    (r"\bhikvision\b|\bdnvrs-webs\b|\bapp-webs\b|doc/page/login\.asp", "Hikvision"),
    (r"\bezviz\b", "Ezviz"),
    (r"\bdahua\b|\bnetsurveillance\b|\bweb service\b.*\bdahua\b", "Dahua"),
    (r"\bamcrest\b", "Amcrest"),
    (r"\breolink\b", "Reolink"),
    (r"\btapo\b|tp-link\s+ipc|tp-link.*camera", "TP-Link/Tapo"),
    (r"\baxis\b.*(?:network|camera|video|communications)|\baxis-cgi\b", "Axis"),
    (r"\bunifi\s+(?:protect|video)\b|\bairvision\b|\buvc\s+(?:g3|g4|g5)\b", "Ubiquiti"),
    (r"\bfoscam\b", "Foscam"),
    (r"\bwyze\b.*(?:cam|camera)", "Wyze"),
    (r"\bvivotek\b", "Vivotek"),
    (r"\bbosch\b.*(?:camera|flexidome|autodome|dinion)", "Bosch"),
    (r"\bsony\b.*(?:network camera|snc-)", "Sony"),
    (r"\bi-pro\b|\bpanasonic\b.*(?:network camera|wv-)", "Panasonic"),
    (r"\bwisenet\b|\bhanwha\b|\bsamsung\s+techwin\b", "Hanwha/Samsung"),
    (r"\buniview\b|\bezstation\b", "Uniview"),
    (r"\besp32-?cam\b|\bov2640\b|\bcamera\s+webserver\b", "Espressif"),
    (r"\bmobotix\b", "Mobotix"),
    (r"\bgrandstream\b.*(?:gxv|camera)", "Grandstream"),
    (r"\b(?:chuangmi|isa|mijia|imilab|yi)\b.*(?:camera|cam)\b", "Xiaomi"),
    (r"\baqara\b.*(?:camera|g2h|g3|g4)\b", "Aqara"),
    (r"\bdroidcam\b", "DroidCam"),
    (r"\bip\s*webcam\b|\bipwebcam\b|\bandroid\s+webcam\s+server\b", "IP Webcam"),
    (r"\b(?:ip\s*camera|ipcam|network\s*camera|netcam|video\s*server|doorbell|nvr|dvr|surveillance|blue\s*iris|frigate|motioneye|shinobi|zoneminder|go2rtc|mediamtx)\b", None),
)

# Signatures strongly indicating non-camera LAN devices (routers, NAS, printers, speakers, etc.)
NON_CAMERA_TEXT_PATTERNS: tuple[str, ...] = (
    r"\brouteros\b|\bmikrotik\b|\bopenwrt\b|\bluci\b|\bpfsense\b|\bopnsense\b",
    r"\basuswrt\b|\bnetgear\b|\blinksys\b|\bfritz!box\b|\bedgeos\b|\bomada\b|\beero\b|\bairport\b",
    r"\btp-link\s+(?:archer|deco|tl-|re\d|router|extender|modem|switch|eap)\b",
    r"\binternet\s*gateway\s*device\b|\bwanconnectiondevice\b|\bwi-?fi\s+router\b|\bcable\s+modem\b",
    r"\bsynology\b(?!.*surveillance)|\bdiskstation\b|\bqnap\b|\btruenas\b|\bfreenas\b|\bunraid\b",
    r"\bproxmox\b|\bvmware\s+esxi\b|\bhome\s+assistant\b|\bpi-?hole\b|\badguard\s+home\b",
    r"\bportainer\b|\bgrafana\b|\bjenkins\b|\bgitlab\b|\bplex\b|\bjellyfin\b",
    r"\bhp\s+(?:laserjet|officejet|deskjet|envy|color|smart\s+tank|photosmart)\b",
    r"\bepson\b|\bbrother\s+(?:hl|mfc|dcp)\b|\bcanon\s+(?:pixma|imageclass|mx|mg)\b|\bxerox\b|\bcups\b|\bprint\s*server\b|\bprinter\b",
    r"\bsonos\b|\bchromecast\b|\bgoogle\s+(?:home|cast|nest\s+mini|nest\s+audio)\b",
    r"\bapple\s*tv\b|\bairplay\b|\bhomepod\b|\broku\b|\bfire\s*tv\b|\bsamsung\s+tv\b|\blg\s+webos\b|\bmediarenderer\b",
    r"\bplaystation\b|\bxbox\b|\bnintendo\b|\bspotify\b",
    r"\bunifi\s+(?:network|os|dream\s+machine|gateway|controller)\b",
)

# Signatures strongly indicating non-mobile LAN hosts (excluded from mobile_devices)
NON_MOBILE_TEXT_PATTERNS: tuple[str, ...] = (
    r"\bmacbook\b|\bimac\b|\bmac[-_\s]?mini\b|\bmac[-_\s]?studio\b|\bmac[-_\s]?pro\b",
    r"\bapple[-_\s]?tv\b|\bappletv\b|\bhomepod\b|\baudioaccessory\b",
    r"\bhisense\b|\bsamsung[-_\s]?tv\b|\blg[-_\s]?(?:tv|webos)\b|\bbravia\b|\bwebos\b|\btizen\b",
    r"\bsmart[-_\s]?tv\b|\bandroid[-_\s]?tv\b|\broku\b|\bfire[-_\s]?tv\b|\bfiretv\b|\bmediarenderer\b",
    r"\bchromecast\b|\bgoogle[-_\s]?(?:home|cast)\b|\bnest[-_\s]?(?:mini|audio|hub)\b|\bsonos\b",
    r"\becho[-_\s]?(?:dot|show|pop|studio)\b",
    r"\btruenas\b|\bfreenas\b|\bsynology\b|\bdiskstation\b|\bqnap\b|\bunraid\b",
    r"\bpi[-_\s]?hole\b|\bpihole\b|\badguard\b|\bproxmox\b|\bvmware\s+esxi\b|\bhome[-_\s]?assistant\b",
    r"\brouteros\b|\bmikrotik\b|\bopenwrt\b|\bluci\b|\bpfsense\b|\bopnsense\b",
    r"\basuswrt\b|\bnetgear\b|\blinksys\b|\bfritz!box\b|\bedgeos\b|\bomada\b|\beero\b|\bairport\b",
    r"\btp-link\s+(?:archer|deco|tl-|re\d|router|extender|modem|switch|eap)\b",
    r"\binternet\s*gateway\s*device\b|\bwanconnectiondevice\b|\bwi-?fi\s+router\b|\bcable\s+modem\b",
    r"\bunifi\s+(?:network|os|dream\s+machine|gateway|controller|ap|switch)\b|\bubiquiti\b",
    r"\byeelight\b|\bphilips[-_\s]?hue\b|\bshelly\b|\btasmota\b|\bespressif\b|\besp32\b",
    r"\bhp\s+(?:laserjet|officejet|deskjet|envy|color|smart\s+tank|photosmart)\b",
    r"\bepson\b|\bbrother\s+(?:hl|mfc|dcp)\b|\bcanon\s+(?:pixma|imageclass|mx|mg)\b|\bxerox\b|\bcups\b|\bprint\s*server\b|\bprinter\b",
    r"\bplaystation\b|\bxbox\b|\bnintendo\b",
)

_TITLE_RE = re.compile(r"<title[^>]*>(.*?)</title>", re.IGNORECASE | re.DOTALL)
_REALM_RE = re.compile(r'realm\s*=\s*"([^"]+)"', re.IGNORECASE)
_ARP_LINE_RE = re.compile(
    r"\((\d{1,3}(?:\.\d{1,3}){3})\)\s+at\s+([0-9a-fA-F:.-]+|\(incomplete\))",
)
_LINUX_ARP_LINE_RE = re.compile(
    r"^(\d{1,3}(?:\.\d{1,3}){3})\s+\S+\s+\S+\s+([0-9a-fA-F:]{11,17})",
)
_WINDOWS_ARP_LINE_RE = re.compile(
    r"^(\d{1,3}(?:\.\d{1,3}){3})\s+((?:[0-9a-fA-F]{2}-){5}[0-9a-fA-F]{2})\s+\S+",
)


@dataclass
class HostRecord:
    """Aggregated discovery data for a single IPv4 host."""

    ip: str
    mac: str = ""
    vendor: str = "Unknown"
    model: str = ""
    name: str = ""
    open_ports: set[int] = field(default_factory=set)
    protocols: set[str] = field(default_factory=set)
    discovery_sources: set[str] = field(default_factory=set)
    onvif_xaddrs: list[str] = field(default_factory=list)
    rtsp_checked: bool = False
    rtsp_confirmed: bool = False
    rtsp_requires_auth: bool | None = None
    rtsp_server: str = ""
    http_checked: bool = False
    http_requires_auth: bool | None = None
    http_signatures: list[str] = field(default_factory=list)
    ssdp_camera: bool = False
    mdns_camera: bool = False
    non_camera_hints: list[str] = field(default_factory=list)
    camera_hints: list[str] = field(default_factory=list)
    extra_rtsp_urls: list[str] = field(default_factory=list)
    extra_snapshot_urls: list[str] = field(default_factory=list)
    hostname: str = ""
    mdns_services: set[str] = field(default_factory=set)
    mdns_service_names: dict[str, str] = field(default_factory=dict)
    mdns_txt: dict[str, str] = field(default_factory=dict)
    mdns_name: str = ""
    ssdp_name: str = ""
    ssdp_model: str = ""
    ssdp_device_type: str = ""
    ssdp_server: str = ""
    non_mobile_hints: list[str] = field(default_factory=list)


def _utc_now_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def _safe_socket_budget() -> int:
    """Return a safe concurrent socket count respecting OS RLIMIT_NOFILE."""
    if resource is None:
        return 64
    try:
        soft, _ = resource.getrlimit(resource.RLIMIT_NOFILE)
        if soft <= 0 or soft > 65536:
            return 128
        return max(32, min(128, soft // 2 - 16))
    except Exception:
        return 64


def detect_local_network(subnet_override: str | None = None) -> dict[str, str]:
    """Auto-detect active LAN interface, local IPv4, default gateway, and /24 subnet.

    Returns dict with keys: `interface`, `local_ip`, `gateway_ip`, `subnet`.
    """
    local_ip = ""
    interface = ""
    gateway_ip = ""

    # 1. Primary outbound route lookup via UDP socket (no packets transmitted)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(0.5)
            s.connect(("8.8.8.8", 80))
            local_ip = s.getsockname()[0]
    except OSError:
        pass

    # 2. Platform-specific interface & default gateway detection
    if sys.platform == "darwin":
        try:
            out = subprocess.check_output(
                ["route", "-n", "get", "default"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            )
            m_gw = re.search(r"gateway:\s*(\d{1,3}(?:\.\d{1,3}){3})", out)
            m_if = re.search(r"interface:\s*(\S+)", out)
            if m_gw:
                gateway_ip = m_gw.group(1)
            if m_if:
                interface = m_if.group(1)
        except Exception:
            pass

        if not local_ip:
            for cand_if in ([interface] if interface else []) + ["en0", "en1", "en2"]:
                if not cand_if:
                    continue
                try:
                    out = subprocess.check_output(
                        ["ifconfig", cand_if],
                        stderr=subprocess.DEVNULL,
                        text=True,
                        timeout=1.5,
                    )
                    m_ip = re.search(r"\binet\s+(\d{1,3}(?:\.\d{1,3}){3})\b", out)
                    if m_ip and not m_ip.group(1).startswith("127."):
                        local_ip = m_ip.group(1)
                        interface = cand_if
                        break
                except Exception:
                    continue
    else:
        try:
            out = subprocess.check_output(
                ["ip", "route", "show", "default"],
                stderr=subprocess.DEVNULL,
                text=True,
                timeout=1.5,
            )
            m_gw = re.search(r"default via (\d{1,3}(?:\.\d{1,3}){3})", out)
            m_if = re.search(r"\bdev\s+(\S+)", out)
            if m_gw:
                gateway_ip = m_gw.group(1)
            if m_if:
                interface = m_if.group(1)
        except Exception:
            pass

    if not local_ip:
        try:
            hostname_ip = socket.gethostbyname(socket.gethostname())
            if hostname_ip and not hostname_ip.startswith("127."):
                local_ip = hostname_ip
        except OSError:
            pass

    if not local_ip:
        local_ip = "192.168.1.100"

    if subnet_override:
        network = ipaddress.IPv4Network(subnet_override.strip(), strict=False)
    else:
        network = ipaddress.IPv4Network(f"{local_ip}/24", strict=False)

    if not gateway_ip:
        # Typical .1 gateway on the detected subnet
        hosts_iter = network.hosts()
        try:
            gateway_ip = str(next(hosts_iter))
        except StopIteration:
            gateway_ip = ""

    return {
        "interface": interface or "auto",
        "local_ip": local_ip,
        "gateway_ip": gateway_ip,
        "subnet": str(network),
    }


def _extract_ip_from_url(url: str) -> tuple[str, int | None]:
    try:
        parsed = urllib.parse.urlparse(url)
        host = parsed.hostname or ""
        port = parsed.port
        ipaddress.IPv4Address(host)
        return host, port
    except Exception:
        return "", None


def _match_camera_text(text: str) -> tuple[bool, str]:
    """Check if text matches a known camera/NVR signature. Returns (matched, vendor_hint)."""
    if not text:
        return False, "Unknown"
    for pattern, vendor_hint in CAMERA_TEXT_PATTERNS:
        if re.search(pattern, text, re.IGNORECASE):
            return True, vendor_hint or "Unknown"
    return False, "Unknown"


def _match_non_camera_text(text: str) -> str | None:
    """Return matching non-camera pattern name if text clearly indicates router/NAS/printer/speaker."""
    if not text:
        return None
    for pattern in NON_CAMERA_TEXT_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            return m.group(0).strip()
    return None


def _match_non_mobile_text(text: str) -> str | None:
    """Return matching non-mobile pattern if text clearly indicates a Mac, TV, NAS, router, speaker, bulb, or printer."""
    if not text:
        return None
    for pattern in NON_MOBILE_TEXT_PATTERNS:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            return m.group(0).strip()
    return None


# ---------------------------------------------------------------------------
# 1. ONVIF WS-Discovery (UDP Multicast 239.255.255.250:3702)
# ---------------------------------------------------------------------------

def _build_ws_discovery_probe(types_value: str) -> bytes:
    msg_id = f"urn:uuid:{uuid.uuid4()}"
    xml = (
        '<?xml version="1.0" encoding="UTF-8"?>'
        '<e:Envelope xmlns:e="http://www.w3.org/2003/05/soap-envelope"'
        ' xmlns:w="http://schemas.xmlsoap.org/ws/2004/08/addressing"'
        ' xmlns:d="http://schemas.xmlsoap.org/ws/2005/04/discovery"'
        ' xmlns:dn="http://www.onvif.org/ver10/network/wsdl"'
        ' xmlns:tds="http://www.onvif.org/ver10/device/wsdl">'
        "<e:Header>"
        f"<w:MessageID>{msg_id}</w:MessageID>"
        "<w:To>urn:schemas-xmlsoap-org:ws:2005:04:discovery</w:To>"
        "<w:Action>http://schemas.xmlsoap.org/ws/2005/04/discovery/Probe</w:Action>"
        "</e:Header>"
        "<e:Body>"
        "<d:Probe>"
        f"<d:Types>{types_value}</d:Types>"
        "</d:Probe>"
        "</e:Body>"
        "</e:Envelope>"
    )
    return xml.encode("utf-8")


def _parse_onvif_probe_match(xml_bytes: bytes, source_ip: str) -> dict | None:
    """Extract ONVIF XAddrs, Scopes (name, hardware, manufacturer, MAC) from SOAP ProbeMatch."""
    try:
        root = ET.fromstring(xml_bytes)
    except ET.ParseError:
        return None

    xaddrs_list: list[str] = []
    scopes_list: list[str] = []
    types_text = ""

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if tag == "XAddrs" and elem.text:
            xaddrs_list.extend(elem.text.strip().split())
        elif tag == "Scopes" and elem.text:
            scopes_list.extend(elem.text.strip().split())
        elif tag == "Types" and elem.text:
            types_text += " " + elem.text.strip()

    if not xaddrs_list and not scopes_list and "onvif" not in types_text.lower():
        return None

    info: dict = {
        "ip": source_ip,
        "xaddrs": xaddrs_list,
        "ports": [],
        "name": "",
        "model": "",
        "vendor": "Unknown",
        "mac": "",
    }

    for url in xaddrs_list:
        ip_in_url, port = _extract_ip_from_url(url)
        if ip_in_url:
            info["ip"] = ip_in_url
        if port:
            info["ports"].append(port)

    for scope in scopes_list:
        decoded = urllib.parse.unquote(scope)
        low = decoded.lower()
        if "/hardware/" in low:
            idx = low.find("/hardware/")
            val = decoded[idx + len("/hardware/") :].strip("/")
            if val and not info["model"]:
                info["model"] = val
        elif "/name/" in low:
            idx = low.find("/name/")
            val = decoded[idx + len("/name/") :].strip("/")
            if val and not info["name"]:
                info["name"] = val
        elif "/manufacturer/" in low:
            idx = low.find("/manufacturer/")
            val = decoded[idx + len("/manufacturer/") :].strip("/")
            canon = oui_vendors.canonicalize_vendor_name(val)
            info["vendor"] = canon if canon != "Unknown" else (val or info["vendor"])
        elif "/mac/" in low:
            idx = low.find("/mac/")
            val = decoded[idx + len("/mac/") :].strip("/")
            mac = oui_vendors.normalize_mac(val)
            if mac:
                info["mac"] = mac

        if info["vendor"] == "Unknown":
            canon = oui_vendors.canonicalize_vendor_name(decoded)
            if canon != "Unknown":
                info["vendor"] = canon

    return info


def discover_onvif(local_ip: str, timeout: float = 2.0) -> dict[str, dict]:
    """Send ONVIF WS-Discovery multicast probes and collect responding IP cameras."""
    results: dict[str, dict] = {}
    mcast_addr = ("239.255.255.250", 3702)

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return results

    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
            sock.bind((local_ip, 0))
        except OSError:
            sock.bind(("", 0))

        probes = [
            _build_ws_discovery_probe("dn:NetworkVideoTransmitter"),
            _build_ws_discovery_probe("tds:Device"),
        ]
        for probe in probes:
            try:
                sock.sendto(probe, mcast_addr)
            except OSError:
                return results

        deadline = time.monotonic() + max(0.5, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(0.4, remaining))
            try:
                data, addr = sock.recvfrom(65535)
            except socket.timeout:
                continue
            except OSError:
                break

            src_ip = addr[0]
            parsed = _parse_onvif_probe_match(data, src_ip)
            if not parsed:
                continue
            ip = parsed["ip"]
            if ip not in results:
                results[ip] = parsed
            else:
                existing = results[ip]
                existing["xaddrs"] = list(dict.fromkeys(existing["xaddrs"] + parsed["xaddrs"]))
                existing["ports"] = list(dict.fromkeys(existing["ports"] + parsed["ports"]))
                if not existing["name"] and parsed["name"]:
                    existing["name"] = parsed["name"]
                if not existing["model"] and parsed["model"]:
                    existing["model"] = parsed["model"]
                if existing["vendor"] == "Unknown" and parsed["vendor"] != "Unknown":
                    existing["vendor"] = parsed["vendor"]
                if not existing["mac"] and parsed["mac"]:
                    existing["mac"] = parsed["mac"]
    finally:
        sock.close()

    return results


# ---------------------------------------------------------------------------
# 2. SSDP / UPnP Discovery (UDP Multicast 239.255.255.250:1900)
# ---------------------------------------------------------------------------

def _parse_ssdp_headers(raw: bytes) -> dict[str, str]:
    headers: dict[str, str] = {}
    try:
        text = raw.decode("utf-8", errors="replace")
    except Exception:
        return headers
    for line in text.splitlines()[1:]:
        if ":" in line:
            k, v = line.split(":", 1)
            headers[k.strip().lower()] = v.strip()
    return headers


def _fetch_ssdp_description(location: str, timeout: float = 1.0) -> dict[str, str]:
    """Safely fetch UPnP XML device descriptor and extract friendlyName/manufacturer/model/deviceType."""
    info: dict[str, str] = {}
    parsed = urllib.parse.urlparse(location)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return info
    try:
        ctx = ssl._create_unverified_context() if parsed.scheme == "https" else None
        req = urllib.request.Request(location, headers={"User-Agent": "CamGuard-Scanner/1.0"})
        with urllib.request.urlopen(req, timeout=timeout, context=ctx) as resp:
            body = resp.read(32768)
    except Exception:
        return info

    try:
        root = ET.fromstring(body)
    except ET.ParseError:
        return info

    for elem in root.iter():
        tag = elem.tag.rsplit("}", 1)[-1]
        if elem.text and elem.text.strip():
            val = elem.text.strip()
            if tag == "friendlyName" and "friendly_name" not in info:
                info["friendly_name"] = val
            elif tag == "manufacturer" and "manufacturer" not in info:
                info["manufacturer"] = val
            elif tag == "modelName" and "model" not in info:
                info["model"] = val
            elif tag == "modelDescription" and "description" not in info:
                info["description"] = val
            elif tag == "deviceType" and "device_type" not in info:
                info["device_type"] = val
    return info


def discover_ssdp(local_ip: str, timeout: float = 2.0) -> dict[str, dict]:
    """Send SSDP M-SEARCH probes and inspect UPnP camera / non-camera descriptors."""
    raw_by_ip: dict[str, dict] = {}
    mcast_addr = ("239.255.255.250", 1900)

    try:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    except OSError:
        return {}

    try:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        try:
            sock.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_IF, socket.inet_aton(local_ip))
            sock.bind((local_ip, 0))
        except OSError:
            sock.bind(("", 0))

        mx = max(1, min(2, int(timeout)))
        search_targets = [
            "urn:schemas-upnp-org:device:DigitalSecurityCamera:1",
            "ssdp:all",
        ]
        for st in search_targets:
            payload = (
                "M-SEARCH * HTTP/1.1\r\n"
                "HOST: 239.255.255.250:1900\r\n"
                'MAN: "ssdp:discover"\r\n'
                f"MX: {mx}\r\n"
                f"ST: {st}\r\n"
                "USER-AGENT: CamGuard-Scanner/1.0\r\n"
                "\r\n"
            ).encode("ascii")
            try:
                sock.sendto(payload, mcast_addr)
            except OSError:
                return {}

        deadline = time.monotonic() + max(0.5, timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            sock.settimeout(min(0.35, remaining))
            try:
                data, addr = sock.recvfrom(8192)
            except socket.timeout:
                continue
            except OSError:
                break

            ip = addr[0]
            if ip == local_ip:
                continue
            hdrs = _parse_ssdp_headers(data)
            entry = raw_by_ip.setdefault(
                ip,
                {"ip": ip, "locations": set(), "servers": set(), "sts": set(), "usns": set()},
            )
            if hdrs.get("location"):
                entry["locations"].add(hdrs["location"])
            if hdrs.get("server"):
                entry["servers"].add(hdrs["server"])
            if hdrs.get("st"):
                entry["sts"].add(hdrs["st"])
            if hdrs.get("usn"):
                entry["usns"].add(hdrs["usn"])
    finally:
        sock.close()

    # Fetch XML descriptions concurrently (max 1 descriptor per host, short timeout)
    results: dict[str, dict] = {}

    def _enrich(ip: str, entry: dict) -> tuple[str, dict]:
        desc: dict[str, str] = {}
        for loc in list(entry["locations"])[:2]:
            desc = _fetch_ssdp_description(loc, timeout=min(1.0, timeout))
            if desc:
                break

        combined = " ".join(
            [
                *entry["servers"],
                *entry["sts"],
                *entry["usns"],
                desc.get("friendly_name", ""),
                desc.get("manufacturer", ""),
                desc.get("model", ""),
                desc.get("description", ""),
                desc.get("device_type", ""),
            ]
        )
        is_cam_type = "digitalsecuritycamera" in combined.lower()
        cam_match, vendor_hint = _match_camera_text(combined)
        non_cam = _match_non_camera_text(combined)

        vendor = vendor_hint
        if vendor == "Unknown" and desc.get("manufacturer"):
            vendor = oui_vendors.canonicalize_vendor_name(desc["manufacturer"])

        return ip, {
            "ip": ip,
            "name": desc.get("friendly_name", ""),
            "model": desc.get("model", ""),
            "vendor": vendor,
            "is_camera": bool(is_cam_type or cam_match),
            "non_camera_hint": non_cam or "",
            "device_type": desc.get("device_type", ""),
            "server": next(iter(entry["servers"]), ""),
        }

    if raw_by_ip:
        with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, len(raw_by_ip))) as pool:
            futs = [pool.submit(_enrich, ip, entry) for ip, entry in raw_by_ip.items()]
            for fut in concurrent.futures.as_completed(futs):
                try:
                    ip, info = fut.result()
                    results[ip] = info
                except Exception:
                    pass

    return results


# ---------------------------------------------------------------------------
# 3. mDNS / Bonjour Discovery (`dns-sd` on macOS, `avahi-browse` fallback)
# ---------------------------------------------------------------------------

def _run_cmd_with_timeout(cmd: list[str], timeout: float) -> str:
    """Run a streaming discovery command (like dns-sd) for `timeout` seconds and return stdout."""
    proc: subprocess.Popen[str] | None = None
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
        )
        try:
            stdout, _ = proc.communicate(timeout=timeout)
            return stdout or ""
        except subprocess.TimeoutExpired:
            proc.terminate()
            try:
                stdout, _ = proc.communicate(timeout=0.4)
                return stdout or ""
            except subprocess.TimeoutExpired:
                proc.kill()
                stdout, _ = proc.communicate(timeout=0.4)
                return stdout or ""
    except Exception:
        if proc and proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        return ""


def _unescape_dnssd_text(value: str) -> str:
    """Unescape macOS `dns-sd` escaped spaces (`\\ `) and decimal byte escapes (`\\ddd`)."""
    if not value or "\\" not in value:
        return value.strip()

    # Convert consecutive \ddd decimal byte escapes into UTF-8 text (e.g. \226\128\153 -> ')
    def _decode_bytes(match: re.Match[str]) -> str:
        raw_bytes = bytes(int(num) for num in re.findall(r"\\(\d{3})", match.group(0)) if int(num) <= 255)
        try:
            return raw_bytes.decode("utf-8", errors="replace")
        except Exception:
            return match.group(0)

    out = re.sub(r"(?:\\\d{3})+", _decode_bytes, value)
    out = out.replace(r"\ ", " ").replace(r"\.", ".").replace(r"\\", "\\")
    return out.strip()


def _parse_dnssd_addr_output(output: str) -> str:
    """Extract the best LAN IPv4 address from `dns-sd -G v4 <hostname>` output."""
    fallback = ""
    for line in output.splitlines():
        if not re.search(r"\bAdd\b", line):
            continue
        for match in re.finditer(r"\b(\d{1,3}(?:\.\d{1,3}){3})\b", line):
            candidate = match.group(1)
            try:
                addr = ipaddress.IPv4Address(candidate)
            except ValueError:
                continue
            if addr.is_unspecified or addr.is_loopback or addr.is_multicast:
                continue
            if addr.is_link_local:
                if not fallback:
                    fallback = candidate
                continue
            return candidate
    return fallback


def _resolve_mdns_hostname(hostname: str, timeout: float = 0.6) -> str:
    """Resolve a .local hostname to an IPv4 address (`getaddrinfo` with `dns-sd -G v4` fallback)."""
    host = hostname.rstrip(".")
    if not host:
        return ""
    try:
        ipaddress.IPv4Address(host)
        return host
    except ValueError:
        pass
    try:
        infos = socket.getaddrinfo(host, None, socket.AF_INET)
        fallback = ""
        for info in infos:
            ip = info[4][0]
            try:
                addr = ipaddress.IPv4Address(ip)
            except ValueError:
                continue
            if addr.is_loopback or addr.is_unspecified:
                continue
            if addr.is_link_local:
                if not fallback:
                    fallback = ip
                continue
            return ip
        if fallback:
            return fallback
    except OSError:
        pass

    # Fallback to macOS `dns-sd -G v4` for Bonjour-only .local names
    if shutil.which("dns-sd"):
        out = _run_cmd_with_timeout(
            ["dns-sd", "-G", "v4", host],
            max(0.35, min(0.8, timeout)),
        )
        ip = _parse_dnssd_addr_output(out)
        if ip:
            return ip
    return ""


def _parse_dnssd_lookup(output: str) -> tuple[str, int | None, dict[str, str]]:
    """Parse `dns-sd -L` output into (hostname, port, txt_dict)."""
    hostname = ""
    port: int | None = None
    txt: dict[str, str] = {}

    for line in output.splitlines():
        m = re.search(r"can be reached at\s+([^\s:]+):(\d+)", line)
        if m:
            hostname = _unescape_dnssd_text(m.group(1).rstrip("."))
            port = int(m.group(2))
            continue
        if hostname and "=" in line:
            for token in re.split(r"(?<!\\)\s+", line.strip()):
                if "=" in token:
                    k, v = token.split("=", 1)
                    key = k.strip().lower()
                    if key:
                        txt[key] = _unescape_dnssd_text(v)
    return hostname, port, txt


def _discover_mdns_macos(timeout: float) -> dict[str, dict]:
    """Use built-in macOS `dns-sd` to browse and resolve camera and mobile mDNS services."""
    results: dict[str, dict] = {}
    browse_timeout = max(0.7, min(1.3, timeout * 0.4))
    lookup_timeout = max(0.5, min(0.9, timeout * 0.3))
    addr_timeout = max(0.35, min(0.6, timeout * 0.2))

    def _browse(svc: str) -> list[tuple[str, str]]:
        out = _run_cmd_with_timeout(["dns-sd", "-B", svc, "local."], browse_timeout)
        found: list[tuple[str, str]] = []
        seen: set[str] = set()
        for line in out.splitlines():
            m = re.match(r"^\s*\S+\s+Add\s+\d+\s+\d+\s+\S+\s+(\S+)\s+(.+?)\s*$", line)
            if m:
                instance = m.group(2).strip()
                if instance and instance not in seen:
                    seen.add(instance)
                    found.append((svc, instance))
        return found

    candidates: list[tuple[str, str]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ALL_MDNS_SERVICE_TYPES)) as pool:
        futs = [pool.submit(_browse, svc) for svc in ALL_MDNS_SERVICE_TYPES]
        for fut in concurrent.futures.as_completed(futs):
            try:
                candidates.extend(fut.result())
            except Exception:
                pass

    if not candidates:
        return results

    # Keep all dedicated camera & mobile service instances; cap generic _http/_hap lookups
    priority_svcs = {"_rtsp._tcp", "_onvif._tcp", "_axis-video._tcp", "_miio._udp"}
    mobile_svcs = set(MDNS_MOBILE_SERVICE_TYPES)
    to_resolve: list[tuple[str, str]] = []
    generic_count = 0
    mobile_count = 0
    for svc, inst in candidates:
        if svc in priority_svcs:
            to_resolve.append((svc, inst))
        elif svc in mobile_svcs:
            if mobile_count < 32:
                to_resolve.append((svc, inst))
                mobile_count += 1
        else:
            is_cam_name, _ = _match_camera_text(inst)
            if is_cam_name or generic_count < 12:
                to_resolve.append((svc, inst))
                if not is_cam_name:
                    generic_count += 1

    def _resolve(svc: str, inst: str) -> dict | None:
        out = _run_cmd_with_timeout(["dns-sd", "-L", inst, svc, "local."], lookup_timeout)
        hostname, port, txt = _parse_dnssd_lookup(out)
        if not hostname:
            return None
        ip = _resolve_mdns_hostname(hostname, timeout=addr_timeout)
        if not ip:
            return None

        clean_inst = _unescape_dnssd_text(inst)
        apple_model_id = txt.get("rpmd", "") or txt.get("model", "")
        is_non_mobile_apple = oui_vendors.is_non_mobile_apple_model(apple_model_id)
        apple_mobile_decoded = oui_vendors.decode_apple_model(apple_model_id)

        # HomeKit Accessory Protocol category IDs: 17 = IP Camera, 18 = Video Doorbell
        hap_ci = txt.get("ci", "")
        is_hap_camera = svc == "_hap._tcp" and hap_ci in {"17", "18"}
        is_hap_non_camera = svc == "_hap._tcp" and bool(hap_ci) and hap_ci not in {"17", "18"}

        combined = (
            f"{clean_inst} {hostname} {txt.get('md', '')} {txt.get('am', '')} "
            f"{txt.get('ty', '')} {apple_model_id}"
        )
        cam_match, vendor_hint = _match_camera_text(combined)
        non_cam = _match_non_camera_text(combined)
        non_mobile = _match_non_mobile_text(combined)

        is_cam_service = svc in {"_rtsp._tcp", "_onvif._tcp", "_axis-video._tcp"}
        is_miio_cam = svc == "_miio._udp" and (
            "camera" in combined.lower() or "cam" in combined.lower() or "chuangmi" in combined.lower()
        )
        is_mobile_only_svc = svc in mobile_svcs

        is_camera = bool(
            (is_cam_service or is_hap_camera or is_miio_cam or (cam_match and not is_mobile_only_svc))
        )
        if is_hap_non_camera and not cam_match:
            non_cam = non_cam or f"HomeKit category {hap_ci}"
        if is_non_mobile_apple:
            non_mobile = non_mobile or apple_model_id
            non_cam = non_cam or apple_model_id
        if svc == "_airplay._tcp" and apple_mobile_decoded is None:
            # AirPlay receivers without iPhone/iPad model are TVs, Apple TVs, speakers, or Macs
            hn_brand, _, _ = oui_vendors.infer_mobile_from_hostname(clean_inst)
            hn_brand2, _, _ = oui_vendors.infer_mobile_from_hostname(hostname)
            if not hn_brand and not hn_brand2:
                non_mobile = non_mobile or f"airplay:{apple_model_id or clean_inst}"

        if svc == "_axis-video._tcp" and vendor_hint == "Unknown":
            vendor_hint = "Axis"
        elif svc == "_miio._udp" and vendor_hint == "Unknown":
            vendor_hint = "Xiaomi"

        mac = oui_vendors.normalize_mac(
            txt.get("id", "") or txt.get("mac", "") or txt.get("deviceid", "")
        )
        model_val = txt.get("md", "") or apple_model_id
        return {
            "ip": ip,
            "service": svc,
            "name": clean_inst,
            "hostname": hostname,
            "model": model_val,
            "port": port,
            "mac": mac,
            "vendor": vendor_hint,
            "is_camera": is_camera,
            "non_camera_hint": non_cam or "",
            "non_mobile_hint": non_mobile or "",
            "txt": txt,
        }

    with concurrent.futures.ThreadPoolExecutor(max_workers=min(16, max(1, len(to_resolve)))) as pool:
        futs = [pool.submit(_resolve, svc, inst) for svc, inst in to_resolve]
        for fut in concurrent.futures.as_completed(futs):
            try:
                rec = fut.result()
            except Exception:
                continue
            if not rec:
                continue
            ip = rec["ip"]
            if ip not in results:
                results[ip] = {
                    "ip": ip,
                    "services": [rec["service"]],
                    "service_names": {rec["service"]: rec["name"]} if rec["name"] else {},
                    "hostname": rec["hostname"],
                    "ports": [rec["port"]] if rec["port"] else [],
                    "name": rec["name"],
                    "model": rec["model"],
                    "mac": rec["mac"],
                    "vendor": rec["vendor"],
                    "is_camera": rec["is_camera"],
                    "non_camera_hint": rec["non_camera_hint"],
                    "non_mobile_hint": rec["non_mobile_hint"],
                    "txt": dict(rec["txt"]),
                }
            else:
                cur = results[ip]
                if rec["service"] not in cur["services"]:
                    cur["services"].append(rec["service"])
                if rec["name"]:
                    cur["service_names"][rec["service"]] = rec["name"]
                if not cur["hostname"] and rec["hostname"]:
                    cur["hostname"] = rec["hostname"]
                if rec["port"] and rec["port"] not in cur["ports"]:
                    cur["ports"].append(rec["port"])
                cur["is_camera"] = cur["is_camera"] or rec["is_camera"]
                if not cur["model"] and rec["model"]:
                    cur["model"] = rec["model"]
                if not cur["mac"] and rec["mac"]:
                    cur["mac"] = rec["mac"]
                if cur["vendor"] == "Unknown" and rec["vendor"] != "Unknown":
                    cur["vendor"] = rec["vendor"]
                if not cur["non_camera_hint"] and rec["non_camera_hint"]:
                    cur["non_camera_hint"] = rec["non_camera_hint"]
                if not cur["non_mobile_hint"] and rec["non_mobile_hint"]:
                    cur["non_mobile_hint"] = rec["non_mobile_hint"]
                for tk, tv in rec["txt"].items():
                    if tv and (tk not in cur["txt"] or not cur["txt"][tk]):
                        cur["txt"][tk] = tv

    return results


def _parse_avahi_txt(txt_raw: str) -> dict[str, str]:
    """Parse Avahi semicolon-output TXT field (`"rpMd=iPhone15,2" "model=..."`) into a dict."""
    txt: dict[str, str] = {}
    if not txt_raw:
        return txt
    for token in re.findall(r'"([^"]+)"', txt_raw):
        if "=" in token:
            k, v = token.split("=", 1)
            key = k.strip().lower()
            if key:
                txt[key] = _unescape_dnssd_text(v)
    return txt


def _discover_mdns_avahi(timeout: float) -> dict[str, dict]:
    """Linux fallback using `avahi-browse -r -t -p` if available."""
    results: dict[str, dict] = {}
    per_svc_timeout = max(0.6, min(1.2, timeout * 0.45))
    mobile_svcs = set(MDNS_MOBILE_SERVICE_TYPES)

    def _browse_one(svc: str) -> list[dict]:
        out = _run_cmd_with_timeout(["avahi-browse", "-r", "-t", "-p", svc], per_svc_timeout)
        recs: list[dict] = []
        for line in out.splitlines():
            if not line.startswith("="):
                continue
            parts = line.split(";")
            if len(parts) < 9:
                continue
            if parts[2] != "IPv4":
                continue
            name, stype, host, ip, port_s, txt_raw = (
                _unescape_dnssd_text(parts[3]),
                parts[4],
                parts[6].rstrip("."),
                parts[7],
                parts[8],
                parts[9] if len(parts) > 9 else "",
            )
            try:
                ipaddress.IPv4Address(ip)
            except ValueError:
                continue
            port = int(port_s) if port_s.isdigit() else None
            txt = _parse_avahi_txt(txt_raw)
            apple_model_id = txt.get("rpmd", "") or txt.get("model", "")
            is_non_mobile_apple = oui_vendors.is_non_mobile_apple_model(apple_model_id)
            combined = f"{name} {host} {txt_raw} {apple_model_id}"
            cam_match, vendor_hint = _match_camera_text(combined)
            non_cam = _match_non_camera_text(combined)
            non_mobile = _match_non_mobile_text(combined)
            if is_non_mobile_apple:
                non_mobile = non_mobile or apple_model_id
                non_cam = non_cam or apple_model_id
            is_camera = bool(
                stype in {"_rtsp._tcp", "_onvif._tcp", "_axis-video._tcp"}
                or (cam_match and stype not in mobile_svcs)
                or (stype == "_hap._tcp" and ("ci=17" in txt_raw or "ci=18" in txt_raw))
            )
            mac = oui_vendors.normalize_mac(
                txt.get("id", "") or txt.get("mac", "") or txt.get("deviceid", "")
            )
            recs.append(
                {
                    "ip": ip,
                    "service": stype,
                    "name": name,
                    "hostname": host,
                    "model": txt.get("md", "") or apple_model_id,
                    "port": port,
                    "mac": mac,
                    "vendor": vendor_hint,
                    "is_camera": is_camera,
                    "non_camera_hint": non_cam or "",
                    "non_mobile_hint": non_mobile or "",
                    "txt": txt,
                }
            )
        return recs

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(ALL_MDNS_SERVICE_TYPES)) as pool:
        futs = [pool.submit(_browse_one, svc) for svc in ALL_MDNS_SERVICE_TYPES]
        for fut in concurrent.futures.as_completed(futs):
            try:
                recs = fut.result()
            except Exception:
                continue
            for rec in recs:
                ip = rec["ip"]
                if ip not in results:
                    results[ip] = {
                        "ip": ip,
                        "services": [rec["service"]],
                        "service_names": {rec["service"]: rec["name"]} if rec["name"] else {},
                        "hostname": rec["hostname"],
                        "ports": [rec["port"]] if rec["port"] else [],
                        "name": rec["name"],
                        "model": rec["model"],
                        "mac": rec["mac"],
                        "vendor": rec["vendor"],
                        "is_camera": rec["is_camera"],
                        "non_camera_hint": rec["non_camera_hint"],
                        "non_mobile_hint": rec["non_mobile_hint"],
                        "txt": dict(rec["txt"]),
                    }
                else:
                    cur = results[ip]
                    if rec["service"] not in cur["services"]:
                        cur["services"].append(rec["service"])
                    if rec["name"]:
                        cur["service_names"][rec["service"]] = rec["name"]
                    if not cur["hostname"] and rec["hostname"]:
                        cur["hostname"] = rec["hostname"]
                    if rec["port"] and rec["port"] not in cur["ports"]:
                        cur["ports"].append(rec["port"])
                    cur["is_camera"] = cur["is_camera"] or rec["is_camera"]
                    if not cur["model"] and rec["model"]:
                        cur["model"] = rec["model"]
                    if not cur["mac"] and rec["mac"]:
                        cur["mac"] = rec["mac"]
                    if cur["vendor"] == "Unknown" and rec["vendor"] != "Unknown":
                        cur["vendor"] = rec["vendor"]
                    if not cur["non_camera_hint"] and rec["non_camera_hint"]:
                        cur["non_camera_hint"] = rec["non_camera_hint"]
                    if not cur["non_mobile_hint"] and rec["non_mobile_hint"]:
                        cur["non_mobile_hint"] = rec["non_mobile_hint"]
                    for tk, tv in rec["txt"].items():
                        if tv and (tk not in cur["txt"] or not cur["txt"][tk]):
                            cur["txt"][tk] = tv

    return results


def discover_mdns(timeout: float = 2.0) -> dict[str, dict]:
    """Discover camera and mobile services via mDNS/Bonjour (`dns-sd` on macOS, `avahi-browse` on Linux)."""
    if shutil.which("dns-sd"):
        return _discover_mdns_macos(timeout)
    if shutil.which("avahi-browse"):
        return _discover_mdns_avahi(timeout)
    return {}


# ---------------------------------------------------------------------------
# 4. ARP Table & Fast Concurrent Subnet Sweep
# ---------------------------------------------------------------------------

def parse_arp_table(arp_output: str) -> dict[str, str]:
    """Parse macOS/Linux `arp -an` or Windows `arp -a` output into `{ip: normalized_mac}`."""
    mapping: dict[str, str] = {}
    for line in arp_output.splitlines():
        m = _ARP_LINE_RE.search(line)
        if m:
            ip, raw_mac = m.group(1), m.group(2)
            mac = oui_vendors.normalize_mac(raw_mac)
            if mac:
                mapping[ip] = mac
            continue
        m2 = _LINUX_ARP_LINE_RE.match(line.strip())
        if m2:
            ip, raw_mac = m2.group(1), m2.group(2)
            mac = oui_vendors.normalize_mac(raw_mac)
            if mac:
                mapping[ip] = mac
            continue
        m3 = _WINDOWS_ARP_LINE_RE.match(line.strip())
        if m3:
            ip, raw_mac = m3.group(1), m3.group(2)
            mac = oui_vendors.normalize_mac(raw_mac)
            # Windows also lists the subnet broadcast address, which is not a device
            if mac and mac != "FF:FF:FF:FF:FF:FF":
                mapping[ip] = mac
    return mapping


def read_arp_table() -> dict[str, str]:
    """Read the OS ARP cache and return `{ip: normalized_mac}`."""
    mapping: dict[str, str] = {}
    if os.path.exists("/proc/net/arp"):
        try:
            with open("/proc/net/arp", "r", encoding="utf-8", errors="replace") as f:
                mapping.update(parse_arp_table(f.read()))
        except OSError:
            pass

    arp_bin = shutil.which("arp") or ("/usr/sbin/arp" if os.path.exists("/usr/sbin/arp") else None)
    if arp_bin:
        try:
            out = subprocess.check_output(
                [arp_bin, "-a" if sys.platform == "win32" else "-an"],
                stderr=subprocess.DEVNULL,
                text=True,
                errors="replace",
                timeout=2.0,
            )
            mapping.update(parse_arp_table(out))
        except Exception:
            pass
    return mapping


def _ping_host(ip: str, timeout_ms: int = 250) -> bool:
    """Send a single ICMP echo request to `ip` (populates OS ARP cache on LAN)."""
    if sys.platform == "win32":
        # Windows ping also exits 0 for "host unreachable"; only a real reply contains "TTL=".
        try:
            out = subprocess.run(
                ["ping", "-n", "1", "-w", str(timeout_ms), ip],
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                timeout=timeout_ms / 1000.0 + 2.0,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            ).stdout
        except (OSError, subprocess.SubprocessError):
            return False
        return b"TTL=" in out.upper()
    if sys.platform == "darwin":
        cmd = ["ping", "-c", "1", "-t", "1", "-W", str(timeout_ms), ip]
    else:
        sec = max(1, (timeout_ms + 999) // 1000)
        cmd = ["ping", "-c", "1", "-W", str(sec), ip]
    try:
        res = subprocess.run(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=max(0.45, timeout_ms / 1000.0 + 0.2),
        )
        return res.returncode == 0
    except Exception:
        return False


def _tcp_scan_batch(targets: list[tuple[str, int]], timeout: float) -> set[tuple[str, int]]:
    """Non-blocking selectors-based TCP connect scan for a batch of (ip, port) pairs."""
    open_pairs: set[tuple[str, int]] = set()
    if not targets:
        return open_pairs

    sel = selectors.DefaultSelector()
    sockets: list[socket.socket] = []

    try:
        for ip, port in targets:
            s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
            s.setblocking(False)
            try:
                err = s.connect_ex((ip, port))
            except OSError:
                s.close()
                continue
            if err == 0:
                open_pairs.add((ip, port))
                s.close()
            elif err in (errno.EINPROGRESS, errno.EALREADY, errno.EWOULDBLOCK):
                try:
                    sel.register(s, selectors.EVENT_WRITE, (ip, port))
                    sockets.append(s)
                except Exception:
                    s.close()
            else:
                s.close()

        deadline = time.monotonic() + timeout
        while sockets:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            events = sel.select(timeout=min(0.1, remaining))
            if not events:
                continue
            for key, _ in events:
                s = key.fileobj
                ip, port = key.data
                try:
                    so_err = s.getsockopt(socket.SOL_SOCKET, socket.SO_ERROR)
                    if so_err == 0:
                        open_pairs.add((ip, port))
                except OSError:
                    pass
                try:
                    sel.unregister(s)
                except Exception:
                    pass
                try:
                    sockets.remove(s)
                except ValueError:
                    pass
                try:
                    s.close()
                except OSError:
                    pass
    finally:
        for s in sockets:
            try:
                sel.unregister(s)
            except Exception:
                pass
            try:
                s.close()
            except OSError:
                pass
        sel.close()

    return open_pairs


def tcp_scan_targets(
    targets: list[tuple[str, int]],
    timeout: float = 0.35,
) -> dict[str, set[int]]:
    """Scan arbitrary (ip, port) pairs in safe FD-bounded non-blocking batches."""
    batch_size = _safe_socket_budget()
    open_by_ip: dict[str, set[int]] = {}
    for i in range(0, len(targets), batch_size):
        batch = targets[i : i + batch_size]
        for ip, port in _tcp_scan_batch(batch, timeout=timeout):
            open_by_ip.setdefault(ip, set()).add(port)
    return open_by_ip


def sweep_subnet(
    network: ipaddress.IPv4Network,
    local_ip: str,
    seed_ips: set[str] | None = None,
    timeout: float = 4.0,
) -> tuple[dict[str, set[int]], dict[str, str], set[str]]:
    """Fast concurrent subnet sweep:
    1. Trigger L2 ARP + liveness across all subnet hosts (TCP probe on 554/80 + concurrent ping).
    2. Read OS ARP table to capture all live L2 hosts (even ICMP-blocking cameras).
    3. Scan all 10 standard camera ports on every live/discovered host.

    Returns `(open_ports_by_ip, arp_mac_by_ip, ping_alive_ips)`.
    """
    hosts = [str(ip) for ip in network.hosts() if str(ip) != local_ip]
    # Safety guard for oversized CIDRs (e.g. /16)
    if len(hosts) > 1024:
        hosts = hosts[:1024]

    connect_timeout = max(0.22, min(0.45, timeout * 0.1))
    ping_timeout_ms = max(180, min(350, int(timeout * 70)))

    # Stage 1: Quick parallel ping + non-blocking TCP probe on primary ports (554, 80)
    # This wakes ARP entries for every online device on the subnet in ~1 second.
    ping_alive: set[str] = set()
    initial_targets = [(ip, p) for ip in hosts for p in (554, 80)]

    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as stage_pool:
        tcp_fut = stage_pool.submit(tcp_scan_targets, initial_targets, connect_timeout)

        def _ping_all() -> set[str]:
            alive: set[str] = set()
            if not shutil.which("ping"):
                return alive
            with concurrent.futures.ThreadPoolExecutor(max_workers=96) as p_pool:
                fut_map = {p_pool.submit(_ping_host, ip, ping_timeout_ms): ip for ip in hosts}
                for f in concurrent.futures.as_completed(fut_map):
                    try:
                        if f.result():
                            alive.add(fut_map[f])
                    except Exception:
                        pass
            return alive

        ping_fut = stage_pool.submit(_ping_all)
        open_ports = tcp_fut.result()
        ping_alive = ping_fut.result()

    # Stage 2: Read OS ARP table (now freshly populated by Stage 1)
    arp_map = read_arp_table()
    # Keep ARP entries belonging to the target subnet
    subnet_arp: dict[str, str] = {}
    for ip, mac in arp_map.items():
        try:
            if ipaddress.IPv4Address(ip) in network and ip != local_ip:
                subnet_arp[ip] = mac
        except ValueError:
            continue

    # Stage 3: Scan remaining camera ports on all live hosts (ARP + ping + TCP + multicast seeds)
    live_ips: set[str] = set(open_ports.keys()) | ping_alive | set(subnet_arp.keys())
    if seed_ips:
        for ip in seed_ips:
            if ip != local_ip:
                live_ips.add(ip)

    remaining_ports = [p for p in CAMERA_PORTS if p not in (554, 80)] + list(EXTRA_CAMERA_PORTS)
    stage2_targets = [(ip, p) for ip in sorted(live_ips) for p in remaining_ports]
    # Also scan 554 & 80 for any seed IPs outside the host list
    extra_seed_ips = [ip for ip in (seed_ips or set()) if ip not in hosts and ip != local_ip]
    for ip in extra_seed_ips:
        stage2_targets.extend([(ip, 554), (ip, 80)])

    stage2_open = tcp_scan_targets(stage2_targets, timeout=max(0.3, min(0.55, timeout * 0.14)))
    for ip, ports in stage2_open.items():
        open_ports.setdefault(ip, set()).update(ports)

    return open_ports, subnet_arp, ping_alive


# ---------------------------------------------------------------------------
# 5. Non-Intrusive Fingerprinting (RTSP OPTIONS + HTTP GET /)
# ---------------------------------------------------------------------------

def probe_rtsp(ip: str, port: int = 554, timeout: float = 1.5) -> dict:
    """Send a standards-based unauthenticated RTSP OPTIONS request to detect RTSP & auth.

    Never sends credentials or guesses passwords. Checks 200 vs 401 Unauthorized.
    """
    result = {
        "is_rtsp": False,
        "status_code": 0,
        "server": "",
        "public": "",
        "www_authenticate": "",
        "requires_auth": False,
    }
    req = (
        f"OPTIONS rtsp://{ip}:{port}/ RTSP/1.0\r\n"
        "CSeq: 1\r\n"
        "User-Agent: CamGuard-Scanner/1.0\r\n"
        "\r\n"
    ).encode("ascii")

    try:
        with socket.create_connection((ip, port), timeout=timeout) as s:
            s.settimeout(timeout)
            s.sendall(req)
            data = s.recv(4096)
            if not data:
                return result
            text = data.decode("utf-8", errors="replace")
            lines = text.splitlines()
            if not lines or not lines[0].upper().startswith("RTSP/"):
                return result

            result["is_rtsp"] = True
            parts = lines[0].split()
            if len(parts) >= 2 and parts[1].isdigit():
                result["status_code"] = int(parts[1])

            for line in lines[1:]:
                if ":" in line:
                    k, v = line.split(":", 1)
                    kl = k.strip().lower()
                    val = v.strip()
                    if kl == "server":
                        result["server"] = val
                    elif kl == "public":
                        result["public"] = val
                    elif kl == "www-authenticate":
                        result["www_authenticate"] = val

            if result["status_code"] == 401 or bool(result["www_authenticate"]):
                result["requires_auth"] = True
            elif result["status_code"] == 200:
                # Some cameras allow unauthenticated OPTIONS per RFC 2326 but enforce
                # 401 on DESCRIBE. Perform a single unauthenticated DESCRIBE check.
                try:
                    desc_req = (
                        f"DESCRIBE rtsp://{ip}:{port}/ RTSP/1.0\r\n"
                        "CSeq: 2\r\n"
                        "Accept: application/sdp\r\n"
                        "User-Agent: CamGuard-Scanner/1.0\r\n"
                        "\r\n"
                    ).encode("ascii")
                    s.sendall(desc_req)
                    desc_data = s.recv(2048)
                    if desc_data:
                        desc_text = desc_data.decode("utf-8", errors="replace")
                        first = desc_text.splitlines()[0] if desc_text.splitlines() else ""
                        dparts = first.split()
                        if len(dparts) >= 2 and dparts[1] == "401":
                            result["requires_auth"] = True
                        elif "www-authenticate:" in desc_text.lower():
                            result["requires_auth"] = True
                except OSError:
                    pass
    except OSError:
        return result

    return result


def probe_http(ip: str, port: int = 80, use_tls: bool = False, timeout: float = 1.5) -> dict:
    """Perform a non-intrusive HTTP GET `/` to inspect Server header, 401 realm, and <title>."""
    result = {
        "responded": False,
        "status_code": 0,
        "server": "",
        "www_authenticate": "",
        "realm": "",
        "title": "",
        "location": "",
        "body_snippet": "",
        "requires_auth": False,
    }
    conn: http.client.HTTPConnection | None = None
    try:
        if use_tls or port == 443:
            ctx = ssl._create_unverified_context()
            conn = http.client.HTTPSConnection(ip, port, timeout=timeout, context=ctx)
        else:
            conn = http.client.HTTPConnection(ip, port, timeout=timeout)

        conn.request("GET", "/", headers={"User-Agent": "CamGuard-Scanner/1.0", "Connection": "close"})
        resp = conn.getresponse()
        result["responded"] = True
        result["status_code"] = resp.status
        result["server"] = resp.getheader("Server") or ""
        result["www_authenticate"] = resp.getheader("WWW-Authenticate") or ""
        result["location"] = resp.getheader("Location") or ""

        if result["www_authenticate"]:
            m_realm = _REALM_RE.search(result["www_authenticate"])
            if m_realm:
                result["realm"] = m_realm.group(1).strip()

        if resp.status == 401 or bool(result["www_authenticate"]):
            result["requires_auth"] = True

        try:
            body_bytes = resp.read(16384)
        except Exception:
            body_bytes = b""
        body = body_bytes.decode("utf-8", errors="replace")
        result["body_snippet"] = body[:2048]

        m_title = _TITLE_RE.search(body)
        if m_title:
            title = re.sub(r"\s+", " ", m_title.group(1)).strip()
            result["title"] = title[:120]
    except Exception:
        return result
    finally:
        if conn is not None:
            try:
                conn.close()
            except Exception:
                pass

    return result


# ---------------------------------------------------------------------------
# 6. Classification & Record Building
# ---------------------------------------------------------------------------

def classify_host(
    host: HostRecord,
    gateway_ip: str = "",
    last_seen: str | None = None,
) -> dict | None:
    """Determine if a HostRecord represents an IP camera/NVR and build its schema dict.

    Returns None for obvious non-cameras or unverified non-camera hosts.
    """
    is_dedicated_vendor = oui_vendors.is_dedicated_camera_vendor(host.vendor)
    is_mixed_vendor = oui_vendors.is_camera_capable_vendor(host.vendor) and not is_dedicated_vendor
    has_rtsp = host.rtsp_confirmed or ("rtsp" in host.protocols)
    has_onvif = "onvif" in host.protocols or ("onvif" in host.discovery_sources)
    has_cam_mdns = host.mdns_camera
    has_cam_ssdp = host.ssdp_camera
    has_cam_signature = bool(host.camera_hints)
    has_dedicated_cam_port = bool(host.open_ports & DEDICATED_CAMERA_PORTS)
    has_any_cam_port = bool(host.open_ports & set(CAMERA_PORTS))

    # Filter out obvious non-cameras (routers, NAS, printers, smart speakers)
    # unless they explicitly expose RTSP, ONVIF, or camera-specific signatures.
    is_gateway = bool(gateway_ip and host.ip == gateway_ip)
    has_strong_camera_override = bool(
        has_rtsp or has_onvif or has_cam_mdns or has_cam_ssdp or has_cam_signature
    )
    if host.non_camera_hints and not has_strong_camera_override:
        return None
    if is_gateway and not has_strong_camera_override:
        return None

    # Determine confidence level (or reject non-camera hosts)
    confidence: str | None = None
    if (
        has_onvif
        or has_rtsp
        or has_cam_mdns
        or has_cam_ssdp
        or has_cam_signature
        or (is_dedicated_vendor and has_any_cam_port)
    ):
        confidence = "high"
    elif is_dedicated_vendor:
        # Known camera-only manufacturer on ARP/LAN (e.g. firewalled or sleeping camera)
        confidence = "medium"
    elif is_mixed_vendor and (
        has_dedicated_cam_port
        or 8000 in host.open_ports
        or (host.vendor == "TP-Link/Tapo" and 2020 in host.open_ports)
    ):
        confidence = "medium"
    elif has_dedicated_cam_port and len(host.open_ports & DEDICATED_CAMERA_PORTS) >= 2:
        confidence = "medium"
    elif has_dedicated_cam_port and not is_gateway:
        # Single camera-specific port (e.g. 8899 ONVIF, 37777 Dahua, 34567 XMeye, 8554 RTSP)
        confidence = "low"
    else:
        return None

    # Populate implied protocols
    if 80 in host.open_ports or 8080 in host.open_ports or 8000 in host.open_ports or 4747 in host.open_ports:
        host.protocols.add("http")
    if 443 in host.open_ports:
        host.protocols.add("https")
    if 554 in host.open_ports or 8554 in host.open_ports:
        host.protocols.add("rtsp")
    if 8899 in host.open_ports or (host.vendor == "TP-Link/Tapo" and 2020 in host.open_ports) or host.onvif_xaddrs:
        host.protocols.add("onvif")
    if 1935 in host.open_ports:
        host.protocols.add("rtmp")
    if 37777 in host.open_ports:
        host.protocols.add("dahua-rpc")
    if 34567 in host.open_ports:
        host.protocols.add("dvrip")

    open_ports_sorted = sorted(host.open_ports)
    if host.extra_rtsp_urls and not has_rtsp and not (host.open_ports & set(RTSP_PORTS)):
        rtsp_urls = list(dict.fromkeys(host.extra_rtsp_urls))
        snapshot_urls = list(dict.fromkeys(host.extra_snapshot_urls))
    else:
        rtsp_urls, snapshot_urls = oui_vendors.get_candidate_urls(
            host.ip,
            vendor=host.vendor,
            open_ports=open_ports_sorted,
        )
        if host.extra_rtsp_urls:
            rtsp_urls = list(dict.fromkeys(host.extra_rtsp_urls + rtsp_urls))
        if host.extra_snapshot_urls:
            snapshot_urls = list(dict.fromkeys(host.extra_snapshot_urls + snapshot_urls))

    # Determine requires_auth conservatively from RTSP & HTTP probes
    if host.rtsp_requires_auth is True or host.http_requires_auth is True:
        requires_auth = True
    elif host.rtsp_requires_auth is False and host.http_requires_auth is not True:
        requires_auth = False
    elif host.http_requires_auth is False and not has_rtsp and not has_onvif:
        requires_auth = False
    else:
        # Unverified RTSP/ONVIF camera — assume credentials may be required
        requires_auth = bool(has_rtsp or has_onvif or has_dedicated_cam_port)

    # Friendly name fallback
    name = host.name.strip()
    if not name:
        if host.vendor != "Unknown" and host.model:
            name = f"{host.vendor} {host.model}"
        elif host.vendor != "Unknown":
            name = f"{host.vendor} Camera ({host.ip})"
        elif host.model:
            name = f"{host.model} ({host.ip})"
        else:
            name = f"IP Camera ({host.ip})"

    return {
        "id": f"cam-{host.ip.replace('.', '-')}",
        "ip": host.ip,
        "mac": host.mac,
        "vendor": host.vendor,
        "model": host.model,
        "name": name,
        "open_ports": open_ports_sorted,
        "protocols": sorted(host.protocols),
        "rtsp_urls": rtsp_urls,
        "snapshot_urls": snapshot_urls,
        "requires_auth": bool(requires_auth),
        "requires_permission": False,
        "discovery_sources": sorted(host.discovery_sources),
        "confidence": confidence,
        "last_seen": last_seen or _utc_now_iso(),
    }


def _fingerprint_host(host: HostRecord, probe_timeout: float) -> None:
    """Run non-intrusive RTSP OPTIONS and HTTP GET `/` probes against a candidate host."""
    # 1. RTSP OPTIONS probe on open 554/8554 ports
    for rtsp_port in RTSP_PORTS:
        if rtsp_port in host.open_ports:
            info = probe_rtsp(host.ip, rtsp_port, timeout=probe_timeout)
            host.rtsp_checked = True
            if info["is_rtsp"]:
                host.rtsp_confirmed = True
                host.protocols.add("rtsp")
                host.rtsp_server = info["server"]
                if info["requires_auth"]:
                    host.rtsp_requires_auth = True
                elif host.rtsp_requires_auth is None:
                    host.rtsp_requires_auth = False
                if info["server"]:
                    cam_hit, v_hint = _match_camera_text(info["server"])
                    if cam_hit:
                        host.camera_hints.append(f"rtsp:{info['server']}")
                    if host.vendor == "Unknown" and v_hint != "Unknown":
                        host.vendor = v_hint
                break

    # 2. HTTP GET `/` probe on open web ports (check up to 4 open HTTP ports, including 4747/8080)
    open_http = [p for p in HTTP_PORTS if p in host.open_ports]
    for port in open_http[:4]:
        info = probe_http(host.ip, port, use_tls=(port == 443), timeout=probe_timeout)
        if not info["responded"]:
            continue
        host.http_checked = True
        host.protocols.add("https" if port == 443 else "http")
        if info["requires_auth"]:
            host.http_requires_auth = True
        elif host.http_requires_auth is None:
            host.http_requires_auth = False

        # Combine Server header, auth realm, <title>, and body snippet for signature matching
        sig_text = " | ".join(
            part
            for part in (
                info["server"],
                info["realm"],
                info["title"],
                info["location"],
                info["body_snippet"][:800],
            )
            if part
        )
        host.http_signatures.append(sig_text[:250])

        sig_low = sig_text.lower()
        body_low = (info.get("body_snippet") or "").lower()
        title_low = (info.get("title") or "").lower()

        # Detect opt-in phone IP-camera apps via non-intrusive GET `/` only (no credential guessing)
        is_droidcam = (
            "droidcam" in sig_low
            or (
                port == 4747
                and any(tok in sig_low or tok in body_low for tok in ("/video", "/mjpegfeed", "dev47apps", "video feed", "mjpeg"))
            )
        )
        is_ip_webcam = (
            "ip webcam" in sig_low
            or "ipwebcam" in sig_low
            or "android webcam server" in sig_low
            or (
                port == 8080
                and ("shot.jpg" in body_low or "/shot.jpg" in sig_low)
                and any(tok in body_low or tok in title_low for tok in ("/video", "videofeed", "webcam", "ipcam"))
            )
        )

        if is_droidcam:
            host.camera_hints.append(f"http:{port}:DroidCam")
            host.protocols.add("mjpeg")
            if host.vendor == "Unknown":
                host.vendor = "DroidCam"
            if not host.model:
                host.model = "DroidCam"
            if not host.name:
                host.name = info["title"] if (info["title"] and "droidcam" in title_low) else f"DroidCam ({host.ip})"
            for url in (f"http://{host.ip}:{port}/video", f"http://{host.ip}:{port}/mjpegfeed"):
                if url not in host.extra_rtsp_urls:
                    host.extra_rtsp_urls.append(url)
        elif is_ip_webcam:
            host.camera_hints.append(f"http:{port}:IP Webcam")
            host.protocols.add("mjpeg")
            if host.vendor == "Unknown":
                host.vendor = "IP Webcam"
            if not host.model:
                host.model = "Android IP Webcam"
            if not host.name:
                host.name = info["title"] if (info["title"] and "webcam" in title_low) else f"IP Webcam ({host.ip})"
            video_url = f"http://{host.ip}:{port}/video"
            shot_url = f"http://{host.ip}:{port}/shot.jpg"
            if video_url not in host.extra_rtsp_urls:
                host.extra_rtsp_urls.append(video_url)
            if shot_url not in host.extra_snapshot_urls:
                host.extra_snapshot_urls.append(shot_url)

        cam_hit, v_hint = _match_camera_text(sig_text)
        if cam_hit:
            label = info["title"] or info["realm"] or info["server"] or "camera-web"
            host.camera_hints.append(f"http:{port}:{label}")
            if host.vendor == "Unknown" and v_hint != "Unknown":
                host.vendor = v_hint
            if not host.name and info["title"] and len(info["title"]) <= 64:
                # Ignore generic login titles
                if info["title"].lower() not in {"login", "index", "home", "document", "web"}:
                    host.name = info["title"]

        # Check for obvious non-camera signatures on headers/title
        header_title_text = " ".join(
            part for part in (info["server"], info["realm"], info["title"]) if part
        )
        non_cam = _match_non_camera_text(header_title_text)
        if non_cam:
            host.non_camera_hints.append(f"http:{port}:{non_cam}")

        # Infer vendor from server/realm even if generic
        if host.vendor == "Unknown":
            v_canon = oui_vendors.canonicalize_vendor_name(header_title_text)
            if v_canon != "Unknown":
                host.vendor = v_canon


# ---------------------------------------------------------------------------
# 7. Local Webcam Discovery (macOS AVFoundation / Linux V4L2)
# ---------------------------------------------------------------------------

_AVFOUNDATION_DEV_RE = re.compile(r"\[AVFoundation[^\]]*\]\s*\[(\d+)\]\s*(.+?)\s*$")
_SCREEN_CAPTURE_RE = re.compile(r"^(?:capture\s+screen\b|screen\s+\d+$)", re.IGNORECASE)


def parse_avfoundation_video_devices(output: str) -> list[tuple[int, str]]:
    """Parse `ffmpeg -f avfoundation -list_devices true -i ""` output for video cameras.

    Extracts only video camera devices (skips audio devices and screen-capture entries
    such as `"Capture screen 0"`).
    """
    devices: list[tuple[int, str]] = []
    seen_indices: set[int] = set()
    in_video_section = False

    for line in (output or "").splitlines():
        low = line.lower()
        if "avfoundation video devices:" in low:
            in_video_section = True
            continue
        if "avfoundation audio devices:" in low:
            in_video_section = False
            continue
        if not in_video_section:
            continue

        m = _AVFOUNDATION_DEV_RE.search(line)
        if not m:
            continue
        idx = int(m.group(1))
        name = m.group(2).strip()
        if not name:
            continue
        if _SCREEN_CAPTURE_RE.match(name) or "capture screen" in name.lower():
            continue
        if idx in seen_indices:
            continue
        seen_indices.add(idx)
        devices.append((idx, name))

    return devices


def discover_local_webcams(last_seen: str | None = None) -> list[dict]:
    """Discover local built-in or USB webcams on this machine (opt-in permission required).

    - macOS: parses `ffmpeg -f avfoundation -list_devices true -i ""` video camera entries.
    - Linux: inspects `/dev/video*` V4L2 device nodes.

    Returned cameras always have `requires_permission=True` and are never opened during scan.
    """
    now_iso = last_seen or _utc_now_iso()
    cameras: list[dict] = []

    if sys.platform == "darwin":
        ffmpeg_bin = shutil.which("ffmpeg")
        if not ffmpeg_bin:
            return cameras
        try:
            proc = subprocess.run(
                [ffmpeg_bin, "-hide_banner", "-f", "avfoundation", "-list_devices", "true", "-i", ""],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                timeout=5.0,
                check=False,
            )
            combined = f"{proc.stderr or ''}\n{proc.stdout or ''}"
        except Exception:
            return cameras

        for idx, device_name in parse_avfoundation_video_devices(combined):
            cameras.append(
                {
                    "id": f"cam-local-{idx}",
                    "ip": "127.0.0.1",
                    "mac": "",
                    "vendor": "Local Device",
                    "model": device_name,
                    "name": f"{device_name} (This Mac)",
                    "open_ports": [],
                    "protocols": ["local", "avfoundation"],
                    "rtsp_urls": [f"avfoundation://{idx}"],
                    "snapshot_urls": [],
                    "requires_auth": False,
                    "requires_permission": True,
                    "discovery_sources": ["local_avfoundation"],
                    "confidence": "high",
                    "last_seen": now_iso,
                }
            )
        return cameras

    if sys.platform.startswith("linux"):
        dev_paths = glob.glob("/dev/video*")

        def _dev_sort_key(p: str) -> tuple[int, str]:
            m = re.search(r"(\d+)$", p)
            return (int(m.group(1)) if m else 9999, p)

        for dev_path in sorted(dev_paths, key=_dev_sort_key):
            m = re.search(r"video(\d+)$", dev_path)
            if not m:
                continue
            idx = int(m.group(1))
            device_name = f"Video Device {idx}"
            sys_name = f"/sys/class/video4linux/video{idx}/name"
            if os.path.isfile(sys_name):
                try:
                    with open(sys_name, "r", encoding="utf-8", errors="replace") as fh:
                        raw_name = fh.read().strip()
                    if raw_name:
                        device_name = raw_name
                except OSError:
                    pass
            cameras.append(
                {
                    "id": f"cam-local-{idx}",
                    "ip": "127.0.0.1",
                    "mac": "",
                    "vendor": "Local Device",
                    "model": device_name,
                    "name": f"{device_name} (Local)",
                    "open_ports": [],
                    "protocols": ["local", "v4l2"],
                    "rtsp_urls": [f"v4l2://{dev_path}"],
                    "snapshot_urls": [],
                    "requires_auth": False,
                    "requires_permission": True,
                    "discovery_sources": ["local_v4l2"],
                    "confidence": "high",
                    "last_seen": now_iso,
                }
            )
        return cameras

    return cameras


# ---------------------------------------------------------------------------
# 8. Mobile Device Classification & Hostname Lookup
# ---------------------------------------------------------------------------

_OPAQUE_TOKEN_RE = re.compile(r"^[0-9a-fA-F:_-]{12,}$")


def _is_friendly_device_name(name: str) -> bool:
    """Return True if `name` is a human-readable device name (not an IP, MAC, or hex UDID)."""
    s = (name or "").strip()
    if not s or len(s) < 2:
        return False
    if "@" in s and ("fe80::" in s.lower() or "::" in s):
        return False
    try:
        ipaddress.IPv4Address(s)
        return False
    except ValueError:
        pass
    if oui_vendors.normalize_mac(s):
        return False
    if _OPAQUE_TOKEN_RE.match(s):
        return False
    return True


def _strip_local_domain(hostname: str) -> str:
    """Strip trailing `.local`/`.lan`/`.home` suffix for clean display."""
    s = (hostname or "").strip().rstrip(".")
    for suffix in (".local", ".lan", ".home", ".localdomain"):
        if s.lower().endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s.strip()


def _resolve_hostnames(ips: list[str], timeout: float = 0.6) -> dict[str, str]:
    """Best-effort, strictly time-bounded reverse DNS lookup for live LAN IPs."""
    if not ips:
        return {}
    resolved: dict[str, str] = {}

    def _lookup(ip: str) -> tuple[str, str]:
        try:
            host, _, _ = socket.gethostbyaddr(ip)
            host = (host or "").strip().rstrip(".")
            if host and host != ip and not host.lower().endswith(".in-addr.arpa"):
                return ip, host
        except Exception:
            pass
        return ip, ""

    pool = concurrent.futures.ThreadPoolExecutor(max_workers=min(24, len(ips)))
    try:
        futs = [pool.submit(_lookup, ip) for ip in ips]
        done, _ = concurrent.futures.wait(futs, timeout=max(0.2, timeout))
        for fut in done:
            try:
                ip, host = fut.result()
                if host:
                    resolved[ip] = host
            except Exception:
                pass
    finally:
        pool.shutdown(wait=False, cancel_futures=True)

    return resolved


def classify_mobile_host(
    host: HostRecord,
    gateway_ip: str = "",
    is_confirmed_camera: bool = False,
    is_phone_camera_app: bool = False,
    last_seen: str | None = None,
) -> dict | None:
    """Determine whether a HostRecord represents a connected phone/tablet on the LAN.

    Excludes routers/gateways, Macs, TVs, NAS, smart speakers, Pi-hole, switches/APs,
    smart bulbs, printers, and confirmed dedicated IP cameras.
    Returns the canonical 11-key mobile device dict, or None if not a mobile device.
    """
    if not host.ip or host.ip.startswith("127."):
        return None

    # Normalize TXT keys case-insensitively
    txt = {str(k).lower(): str(v) for k, v in (host.mdns_txt or {}).items() if v}
    mac = oui_vendors.normalize_mac(host.mac)
    randomized_mac = oui_vendors.is_randomized_mac(mac)
    oui_brand = oui_vendors.lookup_mobile_vendor(mac)

    # Extract Apple hardware model ID from mDNS TXT (`rpMd` / `model`) or host.model
    apple_id_candidates = [
        txt.get("rpmd", ""),
        txt.get("model", ""),
        host.model if (oui_vendors.decode_apple_model(host.model) or oui_vendors.is_non_mobile_apple_model(host.model)) else "",
    ]
    apple_model_id = next((c for c in apple_id_candidates if c), "")
    apple_decoded = oui_vendors.decode_apple_model(apple_model_id)
    is_non_mobile_apple = any(oui_vendors.is_non_mobile_apple_model(c) for c in apple_id_candidates if c)

    # Exclude confirmed dedicated IP cameras (but allow phones running DroidCam / IP Webcam)
    if is_confirmed_camera and not is_phone_camera_app:
        return None
    if oui_vendors.is_dedicated_camera_vendor(host.vendor) and not is_phone_camera_app:
        return None

    # Exclude non-mobile Apple hardware (MacBook, iMac, Mac mini, Apple TV, HomePod)
    if is_non_mobile_apple:
        return None

    # Exclude routers / gateways
    is_gateway = bool((gateway_ip and host.ip == gateway_ip) or host.ip.endswith(".1"))
    if is_gateway:
        return None

    # Exclude explicit non-mobile hosts (TVs, NAS, speakers, Pi-hole, bulbs, printers, APs)
    if host.non_mobile_hints:
        return None

    # Check non_camera_hints (ignoring generic HomeKit category / bare airplay handled separately)
    for hint in host.non_camera_hints:
        h_low = hint.lower()
        if "homekit category" in h_low:
            return None
        if _match_non_mobile_text(hint):
            return None

    # Inspect all descriptive metadata for non-mobile signatures
    combined_meta = " ".join(
        part
        for part in (
            host.hostname,
            host.mdns_name,
            host.name,
            *host.mdns_service_names.values(),
            host.ssdp_name,
            host.ssdp_model,
            host.ssdp_device_type,
            host.ssdp_server,
            *host.http_signatures,
        )
        if part
    )
    if _match_non_mobile_text(combined_meta):
        return None

    # Infer brand/model/type from hostname and friendly mDNS service names
    name_candidates: list[str] = []
    for svc_key in (
        "_companion-link._tcp",
        "_device-info._tcp",
        "_airplay._tcp",
        "_apple-mobdev2._tcp",
        "_rdlink._tcp",
        "_googcrossdevice._tcp",
        "_nearbypresence._tcp",
    ):
        svc_inst = host.mdns_service_names.get(svc_key, "")
        if svc_inst:
            name_candidates.append(svc_inst)
    for extra_name in (host.hostname, host.mdns_name, host.name):
        if extra_name and extra_name not in name_candidates:
            name_candidates.append(extra_name)

    hn_brand: str | None = None
    hn_model: str | None = None
    hn_dtype: str | None = None
    for cand in name_candidates:
        b, m, dt = oui_vendors.infer_mobile_from_hostname(cand)
        if b is not None:
            hn_brand, hn_model, hn_dtype = b, m, dt
            break

    # Evaluate mDNS mobile service signals
    svcs = set(host.mdns_services)
    strong_apple_svcs = svcs & {"_apple-mobdev2._tcp", "_rdlink._tcp"}
    strong_android_svcs = svcs & {"_googcrossdevice._tcp", "_nearbypresence._tcp"}
    companion_svcs = svcs & {"_companion-link._tcp", "_device-info._tcp", "_airplay._tcp"}

    # AirPlay receiver without Apple mobile confirmation or mobile hostname is a TV / Apple TV / Mac
    if "_airplay._tcp" in svcs and not strong_apple_svcs and apple_decoded is None and hn_brand is None:
        return None

    # Companion-link / device-info on Apple devices requires iPhone/iPad rpMd or mobile hostname
    active_companion_svcs: set[str] = set()
    if companion_svcs and (apple_decoded is not None or hn_brand == "Apple"):
        active_companion_svcs = set(companion_svcs)

    has_apple_mdns = bool(strong_apple_svcs or active_companion_svcs)
    has_android_mdns = bool(strong_android_svcs)
    has_mdns_mobile = has_apple_mdns or has_android_mdns
    has_mobile_hostname = hn_brand is not None
    has_mobile_oui = oui_brand is not None
    has_randomized_mac = randomized_mac

    # Inclusion gate: must satisfy (a) mDNS mobile, (b) mobile hostname, (c) mobile OUI, or (d) randomized MAC
    if not (has_mdns_mobile or has_mobile_hostname or has_mobile_oui or has_randomized_mac):
        return None

    # Resolve brand, model, device_type, and confidence
    if apple_decoded is not None:
        brand = "Apple"
        model, device_type = apple_decoded
        confidence = "high"
    elif has_apple_mdns:
        brand = "Apple"
        model = hn_model or ("iPad" if hn_dtype == "tablet" else "iPhone")
        device_type = hn_dtype or "phone"
        confidence = "high"
    elif has_android_mdns:
        brand = (hn_brand if hn_brand and hn_brand != "Android" else None) or oui_brand or hn_brand or "Android"
        model = hn_model or "Android Device"
        device_type = hn_dtype or "phone"
        confidence = "high"
    elif has_mobile_hostname:
        brand = oui_brand if (hn_brand == "Android" and oui_brand) else (hn_brand or "Unknown")
        model = hn_model or "Unknown"
        device_type = hn_dtype or "phone"
        confidence = "high" if (brand != "Android" or has_mobile_oui) else "medium"
    elif has_mobile_oui:
        brand = oui_brand or "Unknown"
        model = "Unknown"
        device_type = "phone" if brand in PHONE_ONLY_BRANDS else "mobile"
        confidence = "medium"
    else:
        brand = "Private MAC (Mobile/Laptop)"
        model = "Unknown (Randomized MAC)"
        device_type = "mobile"
        confidence = "low"

    # Build ordered, deduplicated discovery_sources
    sources: list[str] = []
    contributing_mdns = sorted(strong_apple_svcs | strong_android_svcs | active_companion_svcs)
    for svc in contributing_mdns:
        src_name = MDNS_MOBILE_SOURCE_NAMES.get(svc)
        if src_name and src_name not in sources:
            sources.append(src_name)
    if has_mobile_hostname and "hostname" not in sources:
        sources.append("hostname")
    if has_mobile_oui and "oui" not in sources:
        sources.append("oui")
    if ("arp" in host.discovery_sources or mac) and "arp" not in sources:
        sources.append("arp")
    if not sources:
        sources.append("lan")

    # Pick the cleanest human-readable display name
    display_name = ""
    for svc_key in (
        "_companion-link._tcp",
        "_device-info._tcp",
        "_airplay._tcp",
        "_apple-mobdev2._tcp",
        "_rdlink._tcp",
        "_googcrossdevice._tcp",
        "_nearbypresence._tcp",
    ):
        cand = host.mdns_service_names.get(svc_key, "")
        if _is_friendly_device_name(cand):
            display_name = cand
            break

    if not display_name:
        clean_host = _strip_local_domain(host.hostname)
        if _is_friendly_device_name(clean_host):
            display_name = clean_host
    if not display_name and _is_friendly_device_name(host.mdns_name):
        display_name = host.mdns_name.strip()
    if not display_name and _is_friendly_device_name(host.name):
        display_name = host.name.strip()
    if not display_name:
        if model and model not in {"Unknown", "Unknown (Randomized MAC)"}:
            display_name = model
        elif brand and brand not in {"Unknown", "Private MAC (Mobile/Laptop)"}:
            display_name = f"{brand} Mobile ({host.ip})"
        elif randomized_mac:
            display_name = f"Private Device ({host.ip})"
        else:
            display_name = f"Mobile Device ({host.ip})"

    return {
        "id": f"mob-{host.ip.replace('.', '-')}",
        "name": display_name,
        "brand": brand,
        "model": model,
        "device_type": device_type,
        "ip": host.ip,
        "mac": mac,
        "randomized_mac": bool(randomized_mac),
        "discovery_sources": sources,
        "confidence": confidence,
        "last_seen": last_seen or _utc_now_iso(),
    }


# ---------------------------------------------------------------------------
# 9. Public API: discover_network, discover_cameras, discover_mobile_devices
# ---------------------------------------------------------------------------

def discover_network(
    subnet: str | None = None,
    timeout: float = 4.0,
    include_local: bool = True,
) -> dict[str, list[dict]]:
    """Run a single shared LAN discovery sweep and return both cameras and mobile devices.

    Shares ping/ARP/mDNS/SSDP/ONVIF discovery so total scan time stays fast (~4-5s).

    Returns:
        ``{"cameras": [...], "mobile_devices": [...]}``
    """
    timeout = max(1.0, float(timeout))
    net_info = detect_local_network(subnet_override=subnet)
    local_ip = net_info["local_ip"]
    gateway_ip = net_info["gateway_ip"]
    network = ipaddress.IPv4Network(net_info["subnet"], strict=False)

    multicast_timeout = max(1.0, min(2.5, timeout * 0.55))
    probe_timeout = max(0.8, min(1.8, timeout * 0.35))

    # Run ONVIF, SSDP, mDNS (cameras + mobile), subnet sweep, and optional local webcam discovery concurrently
    with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
        onvif_fut = pool.submit(discover_onvif, local_ip, multicast_timeout)
        ssdp_fut = pool.submit(discover_ssdp, local_ip, multicast_timeout)
        mdns_fut = pool.submit(discover_mdns, multicast_timeout)
        sweep_fut = pool.submit(sweep_subnet, network, local_ip, None, timeout)
        local_fut = pool.submit(discover_local_webcams) if include_local else None

        onvif_res = onvif_fut.result()
        ssdp_res = ssdp_fut.result()
        mdns_res = mdns_fut.result()
        open_ports_by_ip, arp_by_ip, _ping_alive = sweep_fut.result()
        local_cams = local_fut.result() if local_fut is not None else []

    # Merge all evidence by IPv4 address
    hosts: dict[str, HostRecord] = {}

    def _get_host(ip: str) -> HostRecord:
        if ip not in hosts:
            hosts[ip] = HostRecord(ip=ip)
        return hosts[ip]

    # If ONVIF/SSDP/mDNS found a device not yet port-scanned, do a quick targeted port scan on it
    multicast_ips = (set(onvif_res.keys()) | set(ssdp_res.keys()) | set(mdns_res.keys())) - {
        local_ip
    }
    unscanned_mcast = [ip for ip in multicast_ips if ip not in open_ports_by_ip]
    if unscanned_mcast:
        extra_targets = [(ip, p) for ip in unscanned_mcast for p in CAMERA_PORTS]
        extra_open = tcp_scan_targets(extra_targets, timeout=min(0.4, probe_timeout))
        for ip, ports in extra_open.items():
            open_ports_by_ip.setdefault(ip, set()).update(ports)

    # Refresh ARP table once more so any newly contacted multicast hosts get MACs too
    full_arp = read_arp_table()
    full_arp.update(arp_by_ip)

    # Include any newly populated subnet ARP entries from full_arp
    merged_subnet_arp = dict(arp_by_ip)
    for ip, mac in full_arp.items():
        if ip == local_ip or ip in merged_subnet_arp:
            continue
        try:
            if ipaddress.IPv4Address(ip) in network:
                merged_subnet_arp[ip] = mac
        except ValueError:
            continue

    # Apply ARP entries (for subnet hosts)
    for ip, mac in merged_subnet_arp.items():
        if ip == local_ip:
            continue
        rec = _get_host(ip)
        rec.mac = mac
        rec.discovery_sources.add("arp")
        v = oui_vendors.lookup_vendor(mac)
        if v != "Unknown":
            rec.vendor = v

    # Apply TCP port scan results
    for ip, ports in open_ports_by_ip.items():
        if ip == local_ip or not ports:
            continue
        rec = _get_host(ip)
        rec.open_ports.update(ports)
        rec.discovery_sources.add("port_scan")
        if not rec.mac and ip in full_arp:
            rec.mac = full_arp[ip]
            rec.discovery_sources.add("arp")
            v = oui_vendors.lookup_vendor(rec.mac)
            if rec.vendor == "Unknown" and v != "Unknown":
                rec.vendor = v

    # Apply ONVIF WS-Discovery results
    for ip, info in onvif_res.items():
        if ip == local_ip:
            continue
        rec = _get_host(ip)
        rec.discovery_sources.add("onvif")
        rec.protocols.add("onvif")
        rec.onvif_xaddrs.extend(info.get("xaddrs", []))
        rec.open_ports.update(p for p in info.get("ports", []) if isinstance(p, int))
        if info.get("name") and not rec.name:
            rec.name = info["name"]
        if info.get("model") and not rec.model:
            rec.model = info["model"]
        if info.get("mac") and not rec.mac:
            rec.mac = info["mac"]
        if info.get("vendor") and info["vendor"] != "Unknown":
            rec.vendor = info["vendor"]
        if rec.vendor == "Unknown" and rec.mac:
            rec.vendor = oui_vendors.lookup_vendor(rec.mac)

    # Apply SSDP/UPnP results (retain metadata for both camera & non-mobile filtering)
    for ip, info in ssdp_res.items():
        if ip == local_ip:
            continue
        rec = _get_host(ip)
        if info.get("name") and not rec.ssdp_name:
            rec.ssdp_name = info["name"]
        if info.get("model") and not rec.ssdp_model:
            rec.ssdp_model = info["model"]
        if info.get("device_type") and not rec.ssdp_device_type:
            rec.ssdp_device_type = info["device_type"]
        if info.get("server") and not rec.ssdp_server:
            rec.ssdp_server = info["server"]
        if info.get("is_camera"):
            rec.ssdp_camera = True
            rec.discovery_sources.add("ssdp")
            rec.protocols.add("upnp")
            rec.camera_hints.append(f"ssdp:{info.get('device_type') or info.get('name') or 'camera'}")
            if info.get("name") and not rec.name:
                rec.name = info["name"]
            if info.get("model") and not rec.model:
                rec.model = info["model"]
            if info.get("vendor") and info["vendor"] != "Unknown" and rec.vendor == "Unknown":
                rec.vendor = info["vendor"]
        if info.get("non_camera_hint"):
            rec.non_camera_hints.append(f"ssdp:{info['non_camera_hint']}")

    # Apply mDNS/Bonjour results (retain services, TXT records, hostnames for mobile & camera logic)
    for ip, info in mdns_res.items():
        if ip == local_ip:
            continue
        rec = _get_host(ip)
        svcs = info.get("services", [])
        if svcs:
            rec.mdns_services.update(svcs)
        svc_names = info.get("service_names")
        if isinstance(svc_names, dict):
            for sk, sv in svc_names.items():
                if sv:
                    rec.mdns_service_names[sk] = sv
        elif info.get("name") and svcs:
            for sk in svcs:
                rec.mdns_service_names.setdefault(sk, info["name"])
        if info.get("hostname") and not rec.hostname:
            rec.hostname = info["hostname"]
        if info.get("name") and not rec.mdns_name:
            rec.mdns_name = info["name"]
        txt_map = info.get("txt")
        if isinstance(txt_map, dict):
            for tk, tv in txt_map.items():
                if tv:
                    rec.mdns_txt[str(tk).lower()] = str(tv)
        if info.get("model") and not rec.mdns_txt.get("model") and not rec.mdns_txt.get("rpmd"):
            if oui_vendors.decode_apple_model(info["model"]) or oui_vendors.is_non_mobile_apple_model(info["model"]):
                rec.mdns_txt["model"] = str(info["model"])
        if info.get("mac") and not rec.mac:
            rec.mac = oui_vendors.normalize_mac(info["mac"])
        if not rec.mac and ip in full_arp:
            rec.mac = full_arp[ip]
            rec.discovery_sources.add("arp")
        if info.get("is_camera"):
            rec.mdns_camera = True
            rec.discovery_sources.add("mdns")
            rec.protocols.add("mdns")
            if "_rtsp._tcp" in svcs:
                rec.protocols.add("rtsp")
            if "_onvif._tcp" in svcs:
                rec.protocols.add("onvif")
            rec.camera_hints.append(f"mdns:{','.join(svcs)}")
            rec.open_ports.update(p for p in info.get("ports", []) if isinstance(p, int))
            if info.get("name") and not rec.name:
                rec.name = info["name"]
            if info.get("model") and not rec.model:
                rec.model = info["model"]
            if info.get("vendor") and info["vendor"] != "Unknown" and rec.vendor == "Unknown":
                rec.vendor = info["vendor"]
        if info.get("non_camera_hint"):
            rec.non_camera_hints.append(f"mdns:{info['non_camera_hint']}")
        if info.get("non_mobile_hint"):
            rec.non_mobile_hints.append(f"mdns:{info['non_mobile_hint']}")

    # Ensure every host with an ARP entry gets its MAC attached
    for ip, rec in hosts.items():
        if not rec.mac and ip in full_arp:
            rec.mac = full_arp[ip]
            rec.discovery_sources.add("arp")
            v = oui_vendors.lookup_vendor(rec.mac)
            if rec.vendor == "Unknown" and v != "Unknown":
                rec.vendor = v

    # Select candidate hosts worth HTTP/RTSP fingerprinting & hosts needing reverse DNS
    to_fingerprint = [
        rec
        for rec in hosts.values()
        if (rec.open_ports & (set(RTSP_PORTS) | set(HTTP_PORTS)))
        and (
            rec.open_ports & DEDICATED_CAMERA_PORTS
            or "onvif" in rec.discovery_sources
            or rec.ssdp_camera
            or rec.mdns_camera
            or oui_vendors.is_camera_capable_vendor(rec.vendor)
            or bool(rec.open_ports & {80, 443, 8000, 8080, 4747})
        )
    ]
    ips_for_rdns = [
        ip for ip, rec in hosts.items()
        if not rec.hostname and ip != gateway_ip
    ]

    # Run camera fingerprinting and bounded reverse-DNS concurrently
    rdns_timeout = min(0.6, timeout * 0.15)
    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as post_pool:
        rdns_fut = post_pool.submit(_resolve_hostnames, ips_for_rdns, rdns_timeout) if ips_for_rdns else None

        if to_fingerprint:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(24, len(to_fingerprint))) as fp_pool:
                futs = [fp_pool.submit(_fingerprint_host, rec, probe_timeout) for rec in to_fingerprint]
                for fut in concurrent.futures.as_completed(futs):
                    try:
                        fut.result()
                    except Exception:
                        pass

        if rdns_fut is not None:
            try:
                rdns_map = rdns_fut.result()
                for ip, hname in rdns_map.items():
                    if ip in hosts and not hosts[ip].hostname:
                        hosts[ip].hostname = hname
            except Exception:
                pass

    # Classify cameras and mobile devices from the same HostRecords
    now_iso = _utc_now_iso()
    cameras: list[dict] = list(local_cams)
    confirmed_camera_ips: set[str] = set()
    phone_camera_app_ips: set[str] = set()

    for rec in hosts.values():
        cam = classify_host(rec, gateway_ip=gateway_ip, last_seen=now_iso)
        if cam is not None:
            cameras.append(cam)
            confirmed_camera_ips.add(rec.ip)
            if cam.get("vendor") in {"DroidCam", "IP Webcam"}:
                phone_camera_app_ips.add(rec.ip)

    mobile_devices: list[dict] = []
    for rec in hosts.values():
        mob = classify_mobile_host(
            rec,
            gateway_ip=gateway_ip,
            is_confirmed_camera=(rec.ip in confirmed_camera_ips),
            is_phone_camera_app=(rec.ip in phone_camera_app_ips),
            last_seen=now_iso,
        )
        if mob is not None:
            mobile_devices.append(mob)

    # Sort: high -> medium -> low confidence, then numeric IPv4 ascending, then ID
    rank = {"high": 0, "medium": 1, "low": 2}
    cameras.sort(
        key=lambda c: (
            rank.get(c["confidence"], 3),
            int(ipaddress.IPv4Address(c["ip"])),
            c["id"],
        )
    )
    mobile_devices.sort(
        key=lambda m: (
            rank.get(m["confidence"], 3),
            int(ipaddress.IPv4Address(m["ip"])),
            m["id"],
        )
    )
    return {"cameras": cameras, "mobile_devices": mobile_devices}


def discover_cameras(
    subnet: str | None = None,
    timeout: float = 4.0,
    include_local: bool = True,
) -> list[dict]:
    """Discover IP cameras, NVRs, and local webcams using standards-based protocols.

    Args:
        subnet: Optional CIDR subnet override (e.g. ``"192.168.1.0/24"``).
            Auto-detects the active LAN ``/24`` subnet when omitted.
        timeout: Overall scan timeout budget in seconds (default ``4.0``).
        include_local: Whether to include local built-in / USB webcams (default ``True``).

    Returns:
        Sorted list of discovered camera dicts matching the dashboard schema.
    """
    return discover_network(subnet=subnet, timeout=timeout, include_local=include_local)["cameras"]


def discover_mobile_devices(
    subnet: str | None = None,
    timeout: float = 4.0,
) -> list[dict]:
    """Discover phones and tablets connected to the local network.

    Args:
        subnet: Optional CIDR subnet override (e.g. ``"192.168.1.0/24"``).
            Auto-detects the active LAN ``/24`` subnet when omitted.
        timeout: Overall scan timeout budget in seconds (default ``4.0``).

    Returns:
        Sorted list of discovered mobile device dicts matching the dashboard schema.
    """
    return discover_network(subnet=subnet, timeout=timeout, include_local=False)["mobile_devices"]
