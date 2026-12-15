"""MAC OUI vendor database and vendor-specific candidate URL templates for IP cameras.

Pure Python 3 standard library module. Covers major surveillance camera, NVR,
and smart-camera / IoT manufacturers.
"""

from __future__ import annotations

import re

# Mapping of 3-byte uppercase OUI prefix ("XX:XX:XX") -> canonical vendor name.
# Carefully de-duplicated; mixed-use IoT/networking vendors are tracked separately
# via DEDICATED_CAMERA_VENDORS vs MIXED_CAMERA_VENDORS to prevent false positives.
OUI_VENDORS: dict[str, str] = {
    # --- Hikvision ---
    "00:BC:1B": "Hikvision",
    "04:03:12": "Hikvision",
    "08:3B:C1": "Hikvision",
    "08:54:11": "Hikvision",
    "08:A1:89": "Hikvision",
    "08:CC:81": "Hikvision",
    "0C:75:D2": "Hikvision",
    "10:12:FB": "Hikvision",
    "18:68:CB": "Hikvision",
    "18:80:25": "Hikvision",
    "24:0F:9B": "Hikvision",
    "24:28:FD": "Hikvision",
    "24:32:AE": "Hikvision",
    "24:48:45": "Hikvision",
    "28:57:BE": "Hikvision",
    "2C:A5:9C": "Hikvision",
    "34:09:62": "Hikvision",
    "38:AF:29": "Hikvision",
    "3C:1B:F8": "Hikvision",
    "40:AC:BF": "Hikvision",
    "44:19:B6": "Hikvision",
    "44:47:CC": "Hikvision",
    "44:A6:42": "Hikvision",
    "4C:BD:8F": "Hikvision",
    "4C:F5:DC": "Hikvision",
    "50:E5:38": "Hikvision",
    "54:8C:81": "Hikvision",
    "54:C4:15": "Hikvision",
    "58:03:FB": "Hikvision",
    "58:50:ED": "Hikvision",
    "5C:34:5B": "Hikvision",
    "64:DB:8B": "Hikvision",
    "68:6D:BC": "Hikvision",
    "74:3F:C2": "Hikvision",
    "80:48:9F": "Hikvision",
    "80:7C:62": "Hikvision",
    "80:BE:AF": "Hikvision",
    "80:F5:AE": "Hikvision",
    "84:94:59": "Hikvision",
    "84:9A:40": "Hikvision",
    "88:DE:39": "Hikvision",
    "8C:E7:48": "Hikvision",
    "94:E1:AC": "Hikvision",
    "98:8B:0A": "Hikvision",
    "98:9D:E5": "Hikvision",
    "98:DF:82": "Hikvision",
    "A0:FF:0C": "Hikvision",
    "A4:14:37": "Hikvision",
    "A4:29:02": "Hikvision",
    "A4:4B:D5": "Hikvision",
    "A4:D5:C2": "Hikvision",
    "AC:B9:2F": "Hikvision",
    "AC:CB:51": "Hikvision",
    "B4:A3:82": "Hikvision",
    "BC:5E:33": "Hikvision",
    "BC:AD:28": "Hikvision",
    "BC:BA:C2": "Hikvision",
    "C0:51:7E": "Hikvision",
    "C0:56:E3": "Hikvision",
    "C0:6D:ED": "Hikvision",
    "C4:2F:90": "Hikvision",
    "C8:A7:02": "Hikvision",
    "D4:E8:53": "Hikvision",
    "DC:07:F8": "Hikvision",
    "DC:D2:6A": "Hikvision",
    "E0:BA:AD": "Hikvision",
    "E0:CA:3C": "Hikvision",
    "E4:D5:8B": "Hikvision",
    "E8:A0:ED": "Hikvision",
    "EC:A9:71": "Hikvision",
    "EC:C8:9C": "Hikvision",
    "F8:4D:FC": "Hikvision",
    "FC:9F:FD": "Hikvision",
    # --- Ezviz ---
    "00:59:DC": "Ezviz",
    "4C:31:2D": "Ezviz",
    "68:DB:54": "Ezviz",
    "7C:F1:7E": "Ezviz",
    "94:D9:B3": "Ezviz",
    "A0:4F:85": "Ezviz",
    "B0:6E:BF": "Ezviz",
    "D4:8A:39": "Ezviz",
    "E4:A7:A0": "Ezviz",
    "F4:54:20": "Ezviz",
    "FC:A6:CD": "Ezviz",
    # --- Dahua / Imou ---
    "00:1F:54": "Dahua",
    "08:ED:ED": "Dahua",
    "14:A7:8B": "Dahua",
    "24:52:6A": "Dahua",
    "30:DD:AA": "Dahua",
    "3C:EF:8C": "Dahua",
    "40:F4:13": "Dahua",
    "4C:11:BF": "Dahua",
    "54:E0:19": "Dahua",
    "5C:F2:07": "Dahua",
    "64:FD:96": "Dahua",
    "6C:1C:71": "Dahua",
    "74:C9:29": "Dahua",
    "78:A5:DD": "Dahua",
    "90:02:A9": "Dahua",
    "94:F6:D6": "Dahua",
    "9C:14:63": "Dahua",
    "A0:BD:1D": "Dahua",
    "B4:4C:3B": "Dahua",
    "BC:32:5F": "Dahua",
    "C0:39:5A": "Dahua",
    "D4:43:0E": "Dahua",
    "E0:50:8B": "Dahua",
    "E4:24:6C": "Dahua",
    "F4:B1:C2": "Dahua",
    "FC:5F:49": "Dahua",
    # --- Amcrest ---
    "9C:8E:CD": "Amcrest",
    # --- Reolink ---
    "EC:71:DB": "Reolink",
    "8C:F7:10": "Reolink",
    "B4:FB:E3": "Reolink",
    "2C:E4:12": "Reolink",
    # --- TP-Link / Tapo ---
    "00:31:92": "TP-Link/Tapo",
    "0C:80:63": "TP-Link/Tapo",
    "10:27:F5": "TP-Link/Tapo",
    "14:CC:20": "TP-Link/Tapo",
    "14:EB:B6": "TP-Link/Tapo",
    "18:A6:F7": "TP-Link/Tapo",
    "1C:3B:F3": "TP-Link/Tapo",
    "1C:61:B4": "TP-Link/Tapo",
    "20:23:51": "TP-Link/Tapo",
    "24:2F:D0": "TP-Link/Tapo",
    "28:87:BA": "TP-Link/Tapo",
    "30:B5:C2": "TP-Link/Tapo",
    "30:DE:4B": "TP-Link/Tapo",
    "34:60:F9": "TP-Link/Tapo",
    "38:6B:1C": "TP-Link/Tapo",
    "3C:52:A1": "TP-Link/Tapo",
    "3C:84:6A": "TP-Link/Tapo",
    "40:3F:8C": "TP-Link/Tapo",
    "48:22:54": "TP-Link/Tapo",
    "50:C7:BF": "TP-Link/Tapo",
    "50:D4:F7": "TP-Link/Tapo",
    "54:AF:97": "TP-Link/Tapo",
    "58:D5:6E": "TP-Link/Tapo",
    "5C:A6:E6": "TP-Link/Tapo",
    "60:32:B1": "TP-Link/Tapo",
    "60:A4:B7": "TP-Link/Tapo",
    "64:66:B3": "TP-Link/Tapo",
    "68:FF:7B": "TP-Link/Tapo",
    "6C:5A:B0": "TP-Link/Tapo",
    "70:4F:57": "TP-Link/Tapo",
    "74:DA:88": "TP-Link/Tapo",
    "78:8C:B5": "TP-Link/Tapo",
    "84:D8:1B": "TP-Link/Tapo",
    "8C:A6:DF": "TP-Link/Tapo",
    "90:9A:4A": "TP-Link/Tapo",
    "98:25:4A": "TP-Link/Tapo",
    "98:DA:C4": "TP-Link/Tapo",
    "9C:A2:F4": "TP-Link/Tapo",
    "A4:2B:B0": "TP-Link/Tapo",
    "A8:42:A1": "TP-Link/Tapo",
    "AC:15:A2": "TP-Link/Tapo",
    "AC:84:C6": "TP-Link/Tapo",
    "B0:4E:26": "TP-Link/Tapo",
    "B0:95:75": "TP-Link/Tapo",
    "B0:A7:B9": "TP-Link/Tapo",
    "B0:BE:76": "TP-Link/Tapo",
    "B4:B0:24": "TP-Link/Tapo",
    "C0:06:C3": "TP-Link/Tapo",
    "C0:25:E9": "TP-Link/Tapo",
    "C4:6E:1F": "TP-Link/Tapo",
    "CC:32:E5": "TP-Link/Tapo",
    "D4:6E:0E": "TP-Link/Tapo",
    "D8:07:B6": "TP-Link/Tapo",
    "D8:47:32": "TP-Link/Tapo",
    "DC:62:79": "TP-Link/Tapo",
    "E4:C3:2A": "TP-Link/Tapo",
    "E8:48:B8": "TP-Link/Tapo",
    "E8:94:F6": "TP-Link/Tapo",
    "EC:08:6B": "TP-Link/Tapo",
    "F0:A7:31": "TP-Link/Tapo",
    "F4:F2:6D": "TP-Link/Tapo",
    "F8:1A:67": "TP-Link/Tapo",
    # --- Xiaomi / Mijia / Yi / Chuangmi ---
    "04:CF:8C": "Xiaomi",
    "14:F6:5A": "Xiaomi",
    "28:6C:07": "Xiaomi",
    "34:CE:00": "Xiaomi",
    "40:31:3C": "Xiaomi",
    "44:23:7C": "Xiaomi",
    "50:EC:50": "Xiaomi",
    "54:48:E6": "Xiaomi",
    "58:44:98": "Xiaomi",
    "60:7E:A4": "Xiaomi",
    "64:09:80": "Xiaomi",
    "64:90:C1": "Xiaomi",
    "64:B4:73": "Xiaomi",
    "68:DF:DD": "Xiaomi",
    "74:23:44": "Xiaomi",
    "78:11:DC": "Xiaomi",
    "7C:49:EB": "Xiaomi",
    "8C:BE:BE": "Xiaomi",
    "9C:99:A0": "Xiaomi",
    "A4:77:33": "Xiaomi",
    "B0:E2:35": "Xiaomi",
    "C4:0B:CB": "Xiaomi",
    "D4:97:0B": "Xiaomi",
    "EC:41:18": "Xiaomi",
    "F0:B4:29": "Xiaomi",
    "F8:A4:5F": "Xiaomi",
    # --- Aqara / Lumi United ---
    "54:EF:44": "Aqara",
    "00:15:8D": "Aqara",
    # --- Axis Communications ---
    "00:40:8C": "Axis",
    "AC:CC:8E": "Axis",
    "B8:A4:4F": "Axis",
    "E8:27:25": "Axis",
    # --- Ubiquiti / UniFi ---
    "00:15:6D": "Ubiquiti",
    "00:27:22": "Ubiquiti",
    "04:18:D6": "Ubiquiti",
    "18:E8:29": "Ubiquiti",
    "24:5A:4C": "Ubiquiti",
    "24:A4:3C": "Ubiquiti",
    "44:D9:E7": "Ubiquiti",
    "60:22:32": "Ubiquiti",
    "68:72:51": "Ubiquiti",
    "68:D7:9A": "Ubiquiti",
    "70:A7:41": "Ubiquiti",
    "74:83:C2": "Ubiquiti",
    "74:AC:B9": "Ubiquiti",
    "78:45:58": "Ubiquiti",
    "78:8A:20": "Ubiquiti",
    "80:2A:A8": "Ubiquiti",
    "9C:05:D6": "Ubiquiti",
    "AC:8B:A9": "Ubiquiti",
    "B4:FB:E4": "Ubiquiti",
    "D0:21:F9": "Ubiquiti",
    "DC:9F:DB": "Ubiquiti",
    "E0:63:DA": "Ubiquiti",
    "E4:38:83": "Ubiquiti",
    "F0:9F:C2": "Ubiquiti",
    "FC:EC:DA": "Ubiquiti",
    # --- Foscam ---
    "00:62:6E": "Foscam",
    "00:0D:C5": "Foscam",
    "C4:D6:55": "Foscam",
    "E8:AB:FA": "Foscam",
    # --- Wyze ---
    "2C:AA:8E": "Wyze",
    "7C:78:B2": "Wyze",
    "D0:3F:27": "Wyze",
    "80:48:2C": "Wyze",
    # --- Vivotek ---
    "00:02:D1": "Vivotek",
    "00:1C:B8": "Vivotek",
    # --- Bosch Security Systems ---
    "00:07:5F": "Bosch",
    "00:1C:44": "Bosch",
    "60:45:BD": "Bosch",
    # --- Sony ---
    "00:01:4A": "Sony",
    "00:13:A9": "Sony",
    "00:1A:80": "Sony",
    "00:1D:BA": "Sony",
    "00:24:BE": "Sony",
    "04:5D:4B": "Sony",
    "10:4F:A8": "Sony",
    "30:F9:ED": "Sony",
    "54:42:49": "Sony",
    "78:84:3C": "Sony",
    "AC:9B:0A": "Sony",
    "D8:D4:3C": "Sony",
    "FC:0F:E6": "Sony",
    # --- Panasonic / i-PRO ---
    "00:80:F0": "Panasonic",
    "08:00:23": "Panasonic",
    "1C:4B:D6": "Panasonic",
    "20:C6:EB": "Panasonic",
    "4C:32:75": "Panasonic",
    "50:92:B9": "Panasonic",
    "6C:5D:63": "Panasonic",
    "70:58:12": "Panasonic",
    "8C:C1:21": "Panasonic",
    "B4:22:00": "Panasonic",
    "BC:C3:42": "Panasonic",
    "CC:07:AB": "Panasonic",
    "D4:4B:5E": "Panasonic",
    "E0:B9:4D": "Panasonic",
    # --- Hanwha Vision / Samsung Techwin ---
    "00:09:18": "Hanwha/Samsung",
    "00:16:6C": "Hanwha/Samsung",
    "14:A7:2B": "Hanwha/Samsung",
    "44:4E:1A": "Hanwha/Samsung",
    "8C:11:CB": "Hanwha/Samsung",
    "E4:30:22": "Hanwha/Samsung",
    # --- Espressif (ESP32-CAM / ESP8266) ---
    "08:3A:F2": "Espressif",
    "08:B6:1F": "Espressif",
    "0C:B8:15": "Espressif",
    "10:52:1C": "Espressif",
    "18:FE:34": "Espressif",
    "24:0A:C4": "Espressif",
    "24:62:AB": "Espressif",
    "24:6F:28": "Espressif",
    "24:D7:EB": "Espressif",
    "2C:F4:32": "Espressif",
    "30:AE:A4": "Espressif",
    "34:85:18": "Espressif",
    "3C:61:05": "Espressif",
    "3C:71:BF": "Espressif",
    "40:22:D8": "Espressif",
    "40:91:51": "Espressif",
    "48:3F:DA": "Espressif",
    "4C:11:AE": "Espressif",
    "4C:75:25": "Espressif",
    "54:43:B2": "Espressif",
    "5C:CF:7F": "Espressif",
    "60:01:94": "Espressif",
    "68:C6:3A": "Espressif",
    "70:03:9F": "Espressif",
    "7C:87:CE": "Espressif",
    "7C:9E:BD": "Espressif",
    "80:7D:3A": "Espressif",
    "84:0D:8E": "Espressif",
    "84:CC:A8": "Espressif",
    "84:F3:EB": "Espressif",
    "8C:AA:B5": "Espressif",
    "94:B5:55": "Espressif",
    "94:B9:7E": "Espressif",
    "98:CD:AC": "Espressif",
    "A0:20:A6": "Espressif",
    "A4:CF:12": "Espressif",
    "AC:67:B2": "Espressif",
    "B4:E6:2D": "Espressif",
    "BC:DD:C2": "Espressif",
    "C4:4F:33": "Espressif",
    "C4:5B:BE": "Espressif",
    "C8:2B:96": "Espressif",
    "CC:50:E3": "Espressif",
    "D8:A0:1D": "Espressif",
    "DC:4F:22": "Espressif",
    "E0:98:06": "Espressif",
    "E8:DB:84": "Espressif",
    "EC:FA:BC": "Espressif",
    "F0:08:D1": "Espressif",
    "F4:CF:A2": "Espressif",
    "FC:F5:C4": "Espressif",
    # --- Uniview (UNV) ---
    "48:EA:63": "Uniview",
    "6C:F1:7E": "Uniview",
    "C4:79:05": "Uniview",
    # --- Eufy / Anker ---
    "8C:85:80": "Eufy",
    "98:8E:79": "Eufy",
    "A4:E5:7C": "Eufy",
    # --- Arlo ---
    "9C:3D:CF": "Arlo",
    "A4:11:62": "Arlo",
    "B0:39:56": "Arlo",
    # --- Ring ---
    "34:3E:A4": "Ring",
    "64:9A:63": "Ring",
    "9C:76:13": "Ring",
    # --- Lorex / FLIR ---
    "00:40:7F": "FLIR/Lorex",
    # --- D-Link ---
    "00:1B:11": "D-Link",
    "00:26:5A": "D-Link",
    "14:D6:4D": "D-Link",
    "1C:7E:E5": "D-Link",
    "28:10:7B": "D-Link",
    "34:08:04": "D-Link",
    "B0:C5:54": "D-Link",
    "C8:BE:19": "D-Link",
    "F0:7D:68": "D-Link",
    # --- Other Enterprise IP Camera Vendors ---
    "00:03:C5": "Mobotix",
    "00:04:7D": "Pelco",
    "00:0B:82": "Grandstream",
    "C0:74:AD": "Grandstream",
    "00:0F:7C": "ACTi",
    "00:13:E2": "GeoVision",
    "00:18:85": "Avigilon",
    "70:1A:D5": "Avigilon",
    "00:1A:07": "Arecont Vision",
    "20:57:9E": "Verkada",
}

# Vendors that predominantly manufacture surveillance cameras / NVRs.
DEDICATED_CAMERA_VENDORS: frozenset[str] = frozenset(
    {
        "Hikvision",
        "Ezviz",
        "Dahua",
        "Amcrest",
        "Reolink",
        "Axis",
        "Foscam",
        "Wyze",
        "Vivotek",
        "Hanwha/Samsung",
        "Uniview",
        "Eufy",
        "Arlo",
        "Ring",
        "FLIR/Lorex",
        "Mobotix",
        "Pelco",
        "ACTi",
        "GeoVision",
        "Avigilon",
        "Arecont Vision",
        "Verkada",
    }
)

# Vendors that make cameras AND routers / phones / general IoT devices.
# These require additional camera evidence (camera ports, protocols, or signatures)
# before being reported as a camera.
MIXED_CAMERA_VENDORS: frozenset[str] = frozenset(
    {
        "TP-Link/Tapo",
        "Xiaomi",
        "Aqara",
        "Ubiquiti",
        "Bosch",
        "Sony",
        "Panasonic",
        "Espressif",
        "D-Link",
        "Grandstream",
    }
)

# Vendor-specific candidate RTSP paths and HTTP snapshot paths.
# Paths are relative to rtsp://<ip>:<rtsp_port> and http://<ip>:<http_port>.
VENDOR_STREAM_TEMPLATES: dict[str, dict[str, list[str]]] = {
    "Hikvision": {
        "rtsp": [
            "/Streaming/Channels/101",
            "/Streaming/Channels/102",
            "/h264/ch1/main/av_stream",
        ],
        "snapshot": [
            "/ISAPI/Streaming/channels/101/picture",
            "/Streaming/channels/1/picture",
        ],
    },
    "Ezviz": {
        "rtsp": [
            "/h264_stream",
            "/Streaming/Channels/101",
            "/Streaming/Channels/102",
        ],
        "snapshot": [
            "/ISAPI/Streaming/channels/101/picture",
        ],
    },
    "Dahua": {
        "rtsp": [
            "/cam/realmonitor?channel=1&subtype=0",
            "/cam/realmonitor?channel=1&subtype=1",
        ],
        "snapshot": [
            "/cgi-bin/snapshot.cgi?channel=1",
            "/cgi-bin/snapshot.cgi",
        ],
    },
    "Amcrest": {
        "rtsp": [
            "/cam/realmonitor?channel=1&subtype=0",
            "/cam/realmonitor?channel=1&subtype=1",
        ],
        "snapshot": [
            "/cgi-bin/snapshot.cgi?channel=1",
            "/cgi-bin/snapshot.cgi",
        ],
    },
    "Reolink": {
        "rtsp": [
            "/h264Preview_01_main",
            "/h264Preview_01_sub",
            "/Preview_01_main",
        ],
        "snapshot": [
            "/cgi-bin/api.cgi?cmd=Snap&channel=0",
        ],
    },
    "TP-Link/Tapo": {
        "rtsp": [
            "/stream1",
            "/stream2",
        ],
        "snapshot": [
            "/snapshot.jpg",
        ],
    },
    "Xiaomi": {
        "rtsp": [
            "/live/ch00_0",
            "/live/ch00_1",
            "/unicast",
        ],
        "snapshot": [
            "/cgi-bin/snapshot.cgi",
            "/snapshot.jpg",
        ],
    },
    "Aqara": {
        "rtsp": [
            "/live/ch00_0",
            "/stream1",
        ],
        "snapshot": [
            "/snapshot.jpg",
        ],
    },
    "Axis": {
        "rtsp": [
            "/axis-media/media.amp",
            "/axis-media/media.amp?videocodec=h264",
        ],
        "snapshot": [
            "/axis-cgi/jpg/image.cgi",
        ],
    },
    "Ubiquiti": {
        "rtsp": [
            "/s0",
            "/s1",
            "/s2",
        ],
        "snapshot": [
            "/snap.jpeg",
        ],
    },
    "Foscam": {
        "rtsp": [
            "/videoMain",
            "/videoSub",
        ],
        "snapshot": [
            "/cgi-bin/CGIProxy.fcgi?cmd=snapPicture2",
            "/snapshot.cgi",
        ],
    },
    "Wyze": {
        "rtsp": [
            "/live",
            "/stream1",
        ],
        "snapshot": [
            "/snapshot.jpg",
        ],
    },
    "Vivotek": {
        "rtsp": [
            "/live.sdp",
            "/live2.sdp",
        ],
        "snapshot": [
            "/cgi-bin/viewer/video.jpg",
        ],
    },
    "Bosch": {
        "rtsp": [
            "/rtsp_tunnel",
            "/h264",
        ],
        "snapshot": [
            "/snap.jpg",
        ],
    },
    "Sony": {
        "rtsp": [
            "/media/video1",
            "/video1",
        ],
        "snapshot": [
            "/oneshotimage1",
        ],
    },
    "Panasonic": {
        "rtsp": [
            "/MediaInput/h264",
            "/MediaInput/stream_1",
        ],
        "snapshot": [
            "/cgi-bin/camera",
        ],
    },
    "Hanwha/Samsung": {
        "rtsp": [
            "/profile2/media.smp",
            "/onvif/profile2/media.smp",
        ],
        "snapshot": [
            "/stw-cgi/video.cgi?msubmenu=snapshot&action=view",
        ],
    },
    "Uniview": {
        "rtsp": [
            "/media/video1",
            "/media/video2",
        ],
        "snapshot": [
            "/LAPI/V1.0/Channels/0/Media/Video/Streams/0/Snapshot",
        ],
    },
    "Espressif": {
        "rtsp": [
            "/mjpeg/1",
            "/stream",
        ],
        "snapshot": [
            "/capture",
            "/jpg",
            "/cam-hi.jpg",
        ],
    },
    "D-Link": {
        "rtsp": [
            "/live1.sdp",
            "/play1.sdp",
        ],
        "snapshot": [
            "/image/jpeg.cgi",
        ],
    },
    "Grandstream": {
        "rtsp": [
            "/0",
            "/4",
        ],
        "snapshot": [
            "/snapshot/view0.jpg",
        ],
    },
    "Generic": {
        "rtsp": [
            "/stream1",
            "/live",
            "/h264",
            "/onvif1",
            "/Streaming/Channels/101",
            "/cam/realmonitor?channel=1&subtype=0",
        ],
        "snapshot": [
            "/snapshot.jpg",
            "/snap.jpg",
            "/cgi-bin/snapshot.cgi",
            "/image.jpg",
        ],
    },
}

_MAC_HEX_RE = re.compile(r"^[0-9A-Fa-f]{1,2}$")


def normalize_mac(mac: str | None) -> str:
    """Normalize a MAC address to uppercase colon-separated 'AA:BB:CC:DD:EE:FF'.

    Handles macOS `arp -an` output which omits leading zeros (e.g. '4:cf:8c:1:2:3')
    as well as hyphenated or compact 12-hex-char formats.
    Returns '' if the input is empty or not a valid 6-octet MAC address.
    """
    if not mac:
        return ""
    cleaned = mac.strip()
    if not cleaned or cleaned.lower() in {"(incomplete)", "incomplete", "ff:ff:ff:ff:ff:ff"}:
        return ""

    if ":" in cleaned or "-" in cleaned:
        sep = ":" if ":" in cleaned else "-"
        parts = cleaned.split(sep)
        if len(parts) != 6 or not all(_MAC_HEX_RE.match(p) for p in parts):
            return ""
        normalized = ":".join(p.zfill(2).upper() for p in parts)
    else:
        hex_only = re.sub(r"[^0-9A-Fa-f]", "", cleaned)
        if len(hex_only) != 12:
            return ""
        normalized = ":".join(hex_only[i : i + 2].upper() for i in range(0, 12, 2))

    if normalized in {"00:00:00:00:00:00", "FF:FF:FF:FF:FF:FF"}:
        return ""
    return normalized


def lookup_vendor(mac: str | None) -> str:
    """Return canonical camera/IoT vendor name from a MAC address, or 'Unknown'."""
    norm = normalize_mac(mac)
    if not norm:
        return "Unknown"
    prefix = norm[:8]
    return OUI_VENDORS.get(prefix, "Unknown")


def is_dedicated_camera_vendor(vendor: str | None) -> bool:
    """Return True if the vendor is predominantly a camera / NVR manufacturer."""
    return bool(vendor and vendor in DEDICATED_CAMERA_VENDORS)


def is_camera_capable_vendor(vendor: str | None) -> bool:
    """Return True if the vendor manufactures IP cameras (dedicated or mixed IoT)."""
    return bool(vendor and (vendor in DEDICATED_CAMERA_VENDORS or vendor in MIXED_CAMERA_VENDORS))


def canonicalize_vendor_name(raw: str | None) -> str:
    """Map free-form manufacturer/banner strings to a canonical vendor name if recognized."""
    if not raw:
        return "Unknown"
    low = raw.lower()
    patterns: list[tuple[str, str]] = [
        ("hikvision", "Hikvision"),
        ("ezviz", "Ezviz"),
        ("dahua", "Dahua"),
        ("imou", "Dahua"),
        ("amcrest", "Amcrest"),
        ("reolink", "Reolink"),
        ("tapo", "TP-Link/Tapo"),
        ("tp-link", "TP-Link/Tapo"),
        ("tplink", "TP-Link/Tapo"),
        ("xiaomi", "Xiaomi"),
        ("mijia", "Xiaomi"),
        ("chuangmi", "Xiaomi"),
        ("aqara", "Aqara"),
        ("lumi", "Aqara"),
        ("axis", "Axis"),
        ("ubiquiti", "Ubiquiti"),
        ("unifi", "Ubiquiti"),
        ("foscam", "Foscam"),
        ("wyze", "Wyze"),
        ("vivotek", "Vivotek"),
        ("bosch", "Bosch"),
        ("sony", "Sony"),
        ("panasonic", "Panasonic"),
        ("i-pro", "Panasonic"),
        ("hanwha", "Hanwha/Samsung"),
        ("wisenet", "Hanwha/Samsung"),
        ("techwin", "Hanwha/Samsung"),
        ("uniview", "Uniview"),
        ("espressif", "Espressif"),
        ("esp32", "Espressif"),
        ("eufy", "Eufy"),
        ("arlo", "Arlo"),
        ("ring", "Ring"),
        ("d-link", "D-Link"),
        ("dlink", "D-Link"),
        ("mobotix", "Mobotix"),
        ("pelco", "Pelco"),
        ("avigilon", "Avigilon"),
        ("geovision", "GeoVision"),
        ("grandstream", "Grandstream"),
        ("lorex", "FLIR/Lorex"),
        ("flir", "FLIR/Lorex"),
    ]
    for needle, canonical in patterns:
        if needle in low:
            return canonical
    return "Unknown"


def get_candidate_urls(
    ip: str,
    vendor: str = "Unknown",
    open_ports: list[int] | None = None,
) -> tuple[list[str], list[str]]:
    """Build vendor-specific candidate RTSP and HTTP snapshot URLs for a camera IP."""
    ports = set(open_ports or [])
    if 554 in ports:
        rtsp_port = 554
    elif 8554 in ports:
        rtsp_port = 8554
    else:
        rtsp_port = 554

    if 80 in ports:
        http_scheme, http_port = "http", 80
    elif 8080 in ports:
        http_scheme, http_port = "http", 8080
    elif 8000 in ports:
        http_scheme, http_port = "http", 8000
    elif 443 in ports:
        http_scheme, http_port = "https", 443
    else:
        http_scheme, http_port = "http", 80

    templates = VENDOR_STREAM_TEMPLATES.get(vendor, VENDOR_STREAM_TEMPLATES["Generic"])

    rtsp_base = f"rtsp://{ip}:{rtsp_port}"
    rtsp_urls = [f"{rtsp_base}{path}" for path in templates["rtsp"]]

    if (http_scheme == "http" and http_port == 80) or (http_scheme == "https" and http_port == 443):
        http_base = f"{http_scheme}://{ip}"
    else:
        http_base = f"{http_scheme}://{ip}:{http_port}"
    snapshot_urls = [f"{http_base}{path}" for path in templates["snapshot"]]

    return rtsp_urls, snapshot_urls


# ---------------------------------------------------------------------------
# Mobile Device OUI Database, Randomized MAC Detection, & Model Inference
# ---------------------------------------------------------------------------

# Comprehensive mapping of 3-byte uppercase IEEE OUI prefixes ("XX:XX:XX")
# for major smartphone and tablet manufacturers (280+ prefixes).
# All entries are globally administered unicast OUIs (bit 1 of first octet == 0).
MOBILE_OUI_VENDORS: dict[str, str] = {
    # --- Apple (iPhone / iPad) ---
    "00:03:93": "Apple",
    "00:1C:B3": "Apple",
    "00:21:E9": "Apple",
    "00:23:12": "Apple",
    "00:25:00": "Apple",
    "00:26:BB": "Apple",
    "04:0C:CE": "Apple",
    "04:15:52": "Apple",
    "04:26:65": "Apple",
    "04:4B:ED": "Apple",
    "08:66:98": "Apple",
    "0C:3E:9F": "Apple",
    "10:40:F3": "Apple",
    "14:10:9F": "Apple",
    "18:AF:61": "Apple",
    "1C:36:BB": "Apple",
    "20:78:F0": "Apple",
    "24:A0:74": "Apple",
    "28:CF:E9": "Apple",
    "2C:F0:EE": "Apple",
    "34:15:9E": "Apple",
    "38:C9:86": "Apple",
    "3C:15:C2": "Apple",
    "40:30:04": "Apple",
    "44:D8:84": "Apple",
    "48:D7:05": "Apple",
    "4C:57:CA": "Apple",
    "50:EA:D6": "Apple",
    "54:26:96": "Apple",
    "58:55:CA": "Apple",
    "5C:95:AE": "Apple",
    "60:03:08": "Apple",
    "64:B9:E8": "Apple",
    "68:96:7B": "Apple",
    "6C:40:08": "Apple",
    "70:56:81": "Apple",
    "74:E1:B6": "Apple",
    "78:31:C1": "Apple",
    "7C:D1:C3": "Apple",
    "80:E6:50": "Apple",
    "84:38:35": "Apple",
    "88:66:A5": "Apple",
    "8C:85:90": "Apple",
    "90:72:40": "Apple",
    "94:E9:6A": "Apple",
    "98:01:A7": "Apple",
    "9C:20:7B": "Apple",
    "A4:83:E7": "Apple",
    "A8:66:7F": "Apple",
    "AC:BC:32": "Apple",
    "B0:34:95": "Apple",
    "B4:F0:AB": "Apple",
    "B8:E8:56": "Apple",
    "BC:52:B7": "Apple",
    "C0:CE:CD": "Apple",
    "C8:2A:14": "Apple",
    "CC:08:8D": "Apple",
    "D0:03:4B": "Apple",
    "D4:9A:20": "Apple",
    "D8:9E:3F": "Apple",
    "DC:2B:2A": "Apple",
    "E0:AC:CB": "Apple",
    "E4:CE:8F": "Apple",
    "E8:06:88": "Apple",
    "EC:35:86": "Apple",
    "F0:18:98": "Apple",
    "F4:5C:89": "Apple",
    "F8:1E:DF": "Apple",
    "FC:25:3F": "Apple",
    # --- Samsung (Galaxy phones & tablets) ---
    "00:07:AB": "Samsung",
    "00:12:FB": "Samsung",
    "00:15:99": "Samsung",
    "00:17:C9": "Samsung",
    "00:1D:25": "Samsung",
    "00:21:19": "Samsung",
    "00:23:39": "Samsung",
    "00:26:37": "Samsung",
    "08:08:C2": "Samsung",
    "08:D4:2B": "Samsung",
    "0C:14:20": "Samsung",
    "10:1D:C0": "Samsung",
    "14:49:E0": "Samsung",
    "18:3A:2D": "Samsung",
    "1C:62:B8": "Samsung",
    "20:13:E0": "Samsung",
    "24:4B:03": "Samsung",
    "28:98:7B": "Samsung",
    "2C:AE:2B": "Samsung",
    "30:CD:A7": "Samsung",
    "34:23:BA": "Samsung",
    "38:01:97": "Samsung",
    "3C:5A:37": "Samsung",
    "40:0E:85": "Samsung",
    "44:4E:6D": "Samsung",
    "48:44:F7": "Samsung",
    "4C:BC:A5": "Samsung",
    "50:01:BB": "Samsung",
    "54:88:0E": "Samsung",
    "58:C3:8B": "Samsung",
    "5C:0A:5B": "Samsung",
    "60:AF:6D": "Samsung",
    "64:B8:53": "Samsung",
    "68:EB:AE": "Samsung",
    "6C:F3:73": "Samsung",
    "70:F9:27": "Samsung",
    "74:45:8A": "Samsung",
    "78:47:1D": "Samsung",
    "7C:0B:C6": "Samsung",
    "80:18:A7": "Samsung",
    "84:25:DB": "Samsung",
    "88:32:9B": "Samsung",
    "8C:77:12": "Samsung",
    "90:18:7C": "Samsung",
    "94:35:0A": "Samsung",
    "98:52:B1": "Samsung",
    "9C:02:98": "Samsung",
    "A0:82:1F": "Samsung",
    "A4:EB:D3": "Samsung",
    "A8:06:00": "Samsung",
    "AC:5F:3E": "Samsung",
    "B0:EC:71": "Samsung",
    "B4:07:F9": "Samsung",
    "B8:5E:7B": "Samsung",
    "BC:14:85": "Samsung",
    "C0:BD:D1": "Samsung",
    "C4:42:02": "Samsung",
    "C8:19:F7": "Samsung",
    "CC:07:AB": "Samsung",
    "D0:22:BE": "Samsung",
    "D4:87:D8": "Samsung",
    "D8:90:E8": "Samsung",
    "DC:71:44": "Samsung",
    "E0:99:71": "Samsung",
    "E4:92:FB": "Samsung",
    "E8:50:8B": "Samsung",
    "EC:1F:72": "Samsung",
    "F0:25:B7": "Samsung",
    "F4:42:8F": "Samsung",
    "F8:04:2E": "Samsung",
    "FC:A1:3E": "Samsung",
    # --- Xiaomi / Redmi / POCO ---
    "00:9E:C8": "Xiaomi",
    "04:CF:8C": "Xiaomi",
    "0C:1D:AF": "Xiaomi",
    "10:2A:B3": "Xiaomi",
    "14:F6:5A": "Xiaomi",
    "18:59:36": "Xiaomi",
    "20:82:C0": "Xiaomi",
    "28:6C:07": "Xiaomi",
    "28:E3:1F": "Xiaomi",
    "34:80:B3": "Xiaomi",
    "34:CE:00": "Xiaomi",
    "38:A4:ED": "Xiaomi",
    "3C:BD:3E": "Xiaomi",
    "44:23:7C": "Xiaomi",
    "50:8F:4C": "Xiaomi",
    "58:44:98": "Xiaomi",
    "64:09:80": "Xiaomi",
    "64:B4:73": "Xiaomi",
    "64:CC:2E": "Xiaomi",
    "68:DF:DD": "Xiaomi",
    "74:23:44": "Xiaomi",
    "74:51:BA": "Xiaomi",
    "78:02:F8": "Xiaomi",
    "7C:1D:D9": "Xiaomi",
    "80:AD:16": "Xiaomi",
    "8C:BE:BE": "Xiaomi",
    "98:FA:E3": "Xiaomi",
    "9C:99:A0": "Xiaomi",
    "A0:86:C6": "Xiaomi",
    "AC:C1:EE": "Xiaomi",
    "B0:E2:35": "Xiaomi",
    "C4:0B:CB": "Xiaomi",
    "D4:97:0B": "Xiaomi",
    "EC:D0:9F": "Xiaomi",
    "F0:B4:29": "Xiaomi",
    "F4:8B:32": "Xiaomi",
    "F8:A4:5F": "Xiaomi",
    "FC:64:BA": "Xiaomi",
    # --- Google (Pixel phones & tablets) ---
    "00:1A:11": "Google",
    "08:9E:08": "Google",
    "14:C1:4E": "Google",
    "1C:F2:9A": "Google",
    "20:DF:B9": "Google",
    "30:FD:38": "Google",
    "3C:5A:B4": "Google",
    "44:07:0B": "Google",
    "48:D6:D5": "Google",
    "54:60:09": "Google",
    "58:CB:52": "Google",
    "64:16:66": "Google",
    "70:3A:CB": "Google",
    "7C:2E:BD": "Google",
    "88:3D:24": "Google",
    "94:EB:2C": "Google",
    "A4:77:33": "Google",
    "B4:F1:DA": "Google",
    "CC:F4:11": "Google",
    "D8:6C:63": "Google",
    "E4:F0:42": "Google",
    "F0:EF:86": "Google",
    "F4:F5:D8": "Google",
    "F8:8F:CA": "Google",
    # --- OnePlus ---
    "1C:15:1F": "OnePlus",
    "20:32:33": "OnePlus",
    "34:14:5F": "OnePlus",
    "48:9D:D1": "OnePlus",
    "58:B1:0F": "OnePlus",
    "64:A2:F9": "OnePlus",
    "94:65:2D": "OnePlus",
    "A0:91:A2": "OnePlus",
    "AC:37:43": "OnePlus",
    "C0:EE:FB": "OnePlus",
    "DC:0B:34": "OnePlus",
    "E4:B0:21": "OnePlus",
    "F4:28:53": "OnePlus",
    # --- Huawei ---
    "00:18:82": "Huawei",
    "00:25:9E": "Huawei",
    "00:46:4B": "Huawei",
    "04:BD:70": "Huawei",
    "08:19:A6": "Huawei",
    "0C:37:DC": "Huawei",
    "10:47:80": "Huawei",
    "14:B9:68": "Huawei",
    "18:C5:8A": "Huawei",
    "20:F3:A3": "Huawei",
    "24:09:95": "Huawei",
    "28:31:52": "Huawei",
    "30:D1:7E": "Huawei",
    "34:6B:D3": "Huawei",
    "40:4D:8E": "Huawei",
    "48:46:FB": "Huawei",
    "54:89:98": "Huawei",
    "60:DE:44": "Huawei",
    "70:72:3C": "Huawei",
    "80:B6:86": "Huawei",
    "88:E3:AB": "Huawei",
    "9C:28:EF": "Huawei",
    "AC:E2:15": "Huawei",
    "C8:D1:5E": "Huawei",
    "D4:6A:A8": "Huawei",
    "E0:24:7F": "Huawei",
    "F4:55:9C": "Huawei",
    # --- Honor ---
    "00:34:FE": "Honor",
    "10:C6:1F": "Honor",
    "2C:55:D3": "Honor",
    "4C:1F:CC": "Honor",
    "64:A6:51": "Honor",
    "7C:A2:3E": "Honor",
    "94:04:9C": "Honor",
    "B4:43:26": "Honor",
    "D0:7A:B5": "Honor",
    "E8:CD:2D": "Honor",
    # --- OPPO ---
    "0C:8F:FF": "OPPO",
    "1C:77:F6": "OPPO",
    "2C:5B:B8": "OPPO",
    "3C:A3:08": "OPPO",
    "4C:18:9A": "OPPO",
    "5C:2E:59": "OPPO",
    "6C:5C:14": "OPPO",
    "7C:7A:91": "OPPO",
    "8C:0E:E3": "OPPO",
    "A4:3D:78": "OPPO",
    "B8:37:65": "OPPO",
    "C8:F2:30": "OPPO",
    "DC:6D:CD": "OPPO",
    "E8:BB:A8": "OPPO",
    # --- Realme ---
    "04:B4:29": "Realme",
    "24:18:1D": "Realme",
    "44:04:44": "Realme",
    "60:F1:89": "Realme",
    "84:20:96": "Realme",
    "A0:D7:F3": "Realme",
    "C4:61:8B": "Realme",
    "E4:47:90": "Realme",
    # --- Motorola ---
    "00:0C:E5": "Motorola",
    "00:1A:DE": "Motorola",
    "00:24:95": "Motorola",
    "14:30:C6": "Motorola",
    "1C:56:FE": "Motorola",
    "24:DA:9B": "Motorola",
    "34:BB:26": "Motorola",
    "40:78:6A": "Motorola",
    "5C:51:88": "Motorola",
    "60:BE:B5": "Motorola",
    "68:C4:4D": "Motorola",
    "80:6C:1B": "Motorola",
    "90:68:C3": "Motorola",
    "B0:79:94": "Motorola",
    "CC:C3:EA": "Motorola",
    "E0:75:7D": "Motorola",
    "F8:CF:C5": "Motorola",
    # --- Vivo ---
    "08:1C:6E": "Vivo",
    "1C:48:CE": "Vivo",
    "28:FA:A0": "Vivo",
    "3C:86:D1": "Vivo",
    "54:09:10": "Vivo",
    "6C:38:A1": "Vivo",
    "80:C5:E6": "Vivo",
    "9C:65:F9": "Vivo",
    "B0:05:94": "Vivo",
    "C8:3A:6B": "Vivo",
    "DC:E5:5B": "Vivo",
    "F0:C3:71": "Vivo",
    # --- Nothing ---
    "2C:BE:EB": "Nothing",
    "48:27:EA": "Nothing",
    "74:8F:3C": "Nothing",
    "B8:9A:2A": "Nothing",
    # --- Sony Mobile ---
    "00:0A:D9": "Sony",
    "00:0E:07": "Sony",
    "00:12:EE": "Sony",
    "00:16:20": "Sony",
    "00:19:63": "Sony",
    "00:1E:DC": "Sony",
    "00:21:9E": "Sony",
    "00:24:EF": "Sony",
    "18:00:2D": "Sony",
    "20:54:76": "Sony",
    "30:17:C8": "Sony",
    "40:B8:37": "Sony",
    "58:48:22": "Sony",
    "6C:0E:0D": "Sony",
    "84:8E:DF": "Sony",
    "B4:52:7E": "Sony",
    # --- LG Mobile ---
    "00:1C:62": "LG",
    "00:1E:75": "LG",
    "00:22:A9": "LG",
    "00:26:E2": "LG",
    "10:68:3F": "LG",
    "20:3D:BD": "LG",
    "34:4D:F7": "LG",
    "40:B0:FA": "LG",
    "58:A2:B5": "LG",
    "64:BC:0C": "LG",
    "78:5D:C8": "LG",
    "88:C9:D0": "LG",
    "A8:16:B2": "LG",
    "C4:9A:02": "LG",
    "F8:A9:D0": "LG",
    # --- Nokia / HMD Global ---
    "00:11:9F": "Nokia",
    "00:17:4B": "Nokia",
    "00:1B:AF": "Nokia",
    "00:1F:DF": "Nokia",
    "00:24:03": "Nokia",
    "14:9D:09": "Nokia",
    "20:D6:07": "Nokia",
    "48:5A:B6": "Nokia",
    "7C:B1:5D": "Nokia",
    "A4:D9:31": "Nokia",
    "D8:75:33": "Nokia",
    # --- Asus Mobile ---
    "00:15:F2": "Asus",
    "04:92:26": "Asus",
    "10:BF:48": "Asus",
    "1C:87:2C": "Asus",
    "2C:4D:54": "Asus",
    "38:D5:47": "Asus",
    "50:46:5D": "Asus",
    "60:45:CB": "Asus",
    "74:D0:2B": "Asus",
    "AC:9E:17": "Asus",
    "F0:79:59": "Asus",
    # --- Lenovo Mobile ---
    "00:12:FE": "Lenovo",
    "14:36:C6": "Lenovo",
    "20:76:93": "Lenovo",
    "38:BC:1A": "Lenovo",
    "50:3C:C4": "Lenovo",
    "6C:5F:1C": "Lenovo",
    "88:70:8C": "Lenovo",
    "A4:70:D6": "Lenovo",
    "C8:DD:C9": "Lenovo",
    "EC:89:F5": "Lenovo",
    # --- Amazon Fire ---
    "00:FC:8B": "Amazon",
    "0C:47:C9": "Amazon",
    "18:74:2E": "Amazon",
    "34:D2:70": "Amazon",
    "40:B4:CD": "Amazon",
    "44:65:0D": "Amazon",
    "50:DC:E7": "Amazon",
    "68:54:FD": "Amazon",
    "74:75:48": "Amazon",
    "84:D6:D0": "Amazon",
    "A0:02:DC": "Amazon",
    "F0:27:2D": "Amazon",
    # --- HTC ---
    "00:09:2D": "HTC",
    "00:23:76": "HTC",
    "18:87:96": "HTC",
    "2C:8A:72": "HTC",
    "38:E7:D8": "HTC",
    "64:A7:69": "HTC",
    "7C:61:93": "HTC",
    "90:21:55": "HTC",
    "A0:F4:50": "HTC",
    "D8:B3:77": "HTC",
    "E8:99:C4": "HTC",
}

# Mapping of Apple mobile hardware identifiers (from mDNS rpMd / model TXT records)
# to (friendly_model, device_type). Non-mobile Apple devices (Mac*, iMac*, AppleTV*,
# AudioAccessory*) are intentionally excluded and return None from decode_apple_model().
APPLE_MOBILE_MODELS: dict[str, tuple[str, str]] = {
    # iPhones
    "iPhone8,1": ("iPhone 6s", "phone"),
    "iPhone8,2": ("iPhone 6s Plus", "phone"),
    "iPhone8,4": ("iPhone SE (1st gen)", "phone"),
    "iPhone9,1": ("iPhone 7", "phone"),
    "iPhone9,2": ("iPhone 7 Plus", "phone"),
    "iPhone9,3": ("iPhone 7", "phone"),
    "iPhone9,4": ("iPhone 7 Plus", "phone"),
    "iPhone10,1": ("iPhone 8", "phone"),
    "iPhone10,2": ("iPhone 8 Plus", "phone"),
    "iPhone10,3": ("iPhone X", "phone"),
    "iPhone10,4": ("iPhone 8", "phone"),
    "iPhone10,5": ("iPhone 8 Plus", "phone"),
    "iPhone10,6": ("iPhone X", "phone"),
    "iPhone11,2": ("iPhone XS", "phone"),
    "iPhone11,4": ("iPhone XS Max", "phone"),
    "iPhone11,6": ("iPhone XS Max", "phone"),
    "iPhone11,8": ("iPhone XR", "phone"),
    "iPhone12,1": ("iPhone 11", "phone"),
    "iPhone12,3": ("iPhone 11 Pro", "phone"),
    "iPhone12,5": ("iPhone 11 Pro Max", "phone"),
    "iPhone12,8": ("iPhone SE (2nd gen)", "phone"),
    "iPhone13,1": ("iPhone 12 mini", "phone"),
    "iPhone13,2": ("iPhone 12", "phone"),
    "iPhone13,3": ("iPhone 12 Pro", "phone"),
    "iPhone13,4": ("iPhone 12 Pro Max", "phone"),
    "iPhone14,2": ("iPhone 13 Pro", "phone"),
    "iPhone14,3": ("iPhone 13 Pro Max", "phone"),
    "iPhone14,4": ("iPhone 13 mini", "phone"),
    "iPhone14,5": ("iPhone 13", "phone"),
    "iPhone14,6": ("iPhone SE (3rd gen)", "phone"),
    "iPhone14,7": ("iPhone 14", "phone"),
    "iPhone14,8": ("iPhone 14 Plus", "phone"),
    "iPhone15,2": ("iPhone 14 Pro", "phone"),
    "iPhone15,3": ("iPhone 14 Pro Max", "phone"),
    "iPhone15,4": ("iPhone 15", "phone"),
    "iPhone15,5": ("iPhone 15 Plus", "phone"),
    "iPhone16,1": ("iPhone 15 Pro", "phone"),
    "iPhone16,2": ("iPhone 15 Pro Max", "phone"),
    "iPhone17,1": ("iPhone 16 Pro", "phone"),
    "iPhone17,2": ("iPhone 16 Pro Max", "phone"),
    "iPhone17,3": ("iPhone 16", "phone"),
    "iPhone17,4": ("iPhone 16 Plus", "phone"),
    "iPhone17,5": ("iPhone 16e", "phone"),
    "iPhone18,1": ("iPhone 17 Pro", "phone"),
    "iPhone18,2": ("iPhone 17 Pro Max", "phone"),
    "iPhone18,3": ("iPhone 17", "phone"),
    "iPhone18,4": ("iPhone 17 Air", "phone"),
    # iPads
    "iPad7,1": ("iPad Pro 12.9\" (2nd gen)", "tablet"),
    "iPad7,2": ("iPad Pro 12.9\" (2nd gen)", "tablet"),
    "iPad7,3": ("iPad Pro 10.5\"", "tablet"),
    "iPad7,4": ("iPad Pro 10.5\"", "tablet"),
    "iPad7,5": ("iPad (6th gen)", "tablet"),
    "iPad7,6": ("iPad (6th gen)", "tablet"),
    "iPad7,11": ("iPad (7th gen)", "tablet"),
    "iPad7,12": ("iPad (7th gen)", "tablet"),
    "iPad8,1": ("iPad Pro 11\" (1st gen)", "tablet"),
    "iPad8,2": ("iPad Pro 11\" (1st gen)", "tablet"),
    "iPad8,3": ("iPad Pro 11\" (1st gen)", "tablet"),
    "iPad8,4": ("iPad Pro 11\" (1st gen)", "tablet"),
    "iPad8,5": ("iPad Pro 12.9\" (3rd gen)", "tablet"),
    "iPad8,6": ("iPad Pro 12.9\" (3rd gen)", "tablet"),
    "iPad8,7": ("iPad Pro 12.9\" (3rd gen)", "tablet"),
    "iPad8,8": ("iPad Pro 12.9\" (3rd gen)", "tablet"),
    "iPad8,9": ("iPad Pro 11\" (2nd gen)", "tablet"),
    "iPad8,10": ("iPad Pro 11\" (2nd gen)", "tablet"),
    "iPad8,11": ("iPad Pro 12.9\" (4th gen)", "tablet"),
    "iPad8,12": ("iPad Pro 12.9\" (4th gen)", "tablet"),
    "iPad11,1": ("iPad mini (5th gen)", "tablet"),
    "iPad11,2": ("iPad mini (5th gen)", "tablet"),
    "iPad11,3": ("iPad Air (3rd gen)", "tablet"),
    "iPad11,4": ("iPad Air (3rd gen)", "tablet"),
    "iPad11,6": ("iPad (8th gen)", "tablet"),
    "iPad11,7": ("iPad (8th gen)", "tablet"),
    "iPad12,1": ("iPad (9th gen)", "tablet"),
    "iPad12,2": ("iPad (9th gen)", "tablet"),
    "iPad13,1": ("iPad Air (4th gen)", "tablet"),
    "iPad13,2": ("iPad Air (4th gen)", "tablet"),
    "iPad13,4": ("iPad Pro 11\" (3rd gen)", "tablet"),
    "iPad13,5": ("iPad Pro 11\" (3rd gen)", "tablet"),
    "iPad13,6": ("iPad Pro 11\" (3rd gen)", "tablet"),
    "iPad13,7": ("iPad Pro 11\" (3rd gen)", "tablet"),
    "iPad13,8": ("iPad Pro 12.9\" (5th gen)", "tablet"),
    "iPad13,9": ("iPad Pro 12.9\" (5th gen)", "tablet"),
    "iPad13,10": ("iPad Pro 12.9\" (5th gen)", "tablet"),
    "iPad13,11": ("iPad Pro 12.9\" (5th gen)", "tablet"),
    "iPad13,16": ("iPad Air (5th gen)", "tablet"),
    "iPad13,17": ("iPad Air (5th gen)", "tablet"),
    "iPad13,18": ("iPad (10th gen)", "tablet"),
    "iPad13,19": ("iPad (10th gen)", "tablet"),
    "iPad14,1": ("iPad mini (6th gen)", "tablet"),
    "iPad14,2": ("iPad mini (6th gen)", "tablet"),
    "iPad14,3": ("iPad Pro 11\" (4th gen)", "tablet"),
    "iPad14,4": ("iPad Pro 11\" (4th gen)", "tablet"),
    "iPad14,5": ("iPad Pro 12.9\" (6th gen)", "tablet"),
    "iPad14,6": ("iPad Pro 12.9\" (6th gen)", "tablet"),
    "iPad14,8": ("iPad Air 11\" (M2)", "tablet"),
    "iPad14,9": ("iPad Air 11\" (M2)", "tablet"),
    "iPad14,10": ("iPad Air 13\" (M2)", "tablet"),
    "iPad14,11": ("iPad Air 13\" (M2)", "tablet"),
    "iPad15,3": ("iPad Air 11\" (M3)", "tablet"),
    "iPad15,4": ("iPad Air 11\" (M3)", "tablet"),
    "iPad15,5": ("iPad Air 13\" (M3)", "tablet"),
    "iPad15,6": ("iPad Air 13\" (M3)", "tablet"),
    "iPad15,7": ("iPad (A16)", "tablet"),
    "iPad15,8": ("iPad (A16)", "tablet"),
    "iPad16,1": ("iPad mini (A17 Pro)", "tablet"),
    "iPad16,2": ("iPad mini (A17 Pro)", "tablet"),
    "iPad16,3": ("iPad Pro 11\" (M4)", "tablet"),
    "iPad16,4": ("iPad Pro 11\" (M4)", "tablet"),
    "iPad16,5": ("iPad Pro 13\" (M4)", "tablet"),
    "iPad16,6": ("iPad Pro 13\" (M4)", "tablet"),
    # iPod touch
    "iPod9,1": ("iPod touch (7th gen)", "mobile"),
}

_APPLE_MOBILE_MODELS_LOWER: dict[str, tuple[str, str]] = {
    k.lower(): v for k, v in APPLE_MOBILE_MODELS.items()
}

_NON_MOBILE_APPLE_PREFIXES: tuple[str, ...] = (
    "macbook",
    "macmini",
    "macpro",
    "macstudio",
    "mac",
    "imac",
    "appletv",
    "audioaccessory",
    "realitydevice",
    "airport",
)

# Popular Samsung SM- model code prefixes -> friendly marketing names
_SAMSUNG_MODEL_MAP: dict[str, tuple[str, str]] = {
    "SM-S938": ("Galaxy S25 Ultra", "phone"),
    "SM-S936": ("Galaxy S25+", "phone"),
    "SM-S931": ("Galaxy S25", "phone"),
    "SM-S928": ("Galaxy S24 Ultra", "phone"),
    "SM-S926": ("Galaxy S24+", "phone"),
    "SM-S921": ("Galaxy S24", "phone"),
    "SM-S721": ("Galaxy S24 FE", "phone"),
    "SM-S918": ("Galaxy S23 Ultra", "phone"),
    "SM-S916": ("Galaxy S23+", "phone"),
    "SM-S911": ("Galaxy S23", "phone"),
    "SM-S711": ("Galaxy S23 FE", "phone"),
    "SM-S908": ("Galaxy S22 Ultra", "phone"),
    "SM-S906": ("Galaxy S22+", "phone"),
    "SM-S901": ("Galaxy S22", "phone"),
    "SM-G998": ("Galaxy S21 Ultra", "phone"),
    "SM-G996": ("Galaxy S21+", "phone"),
    "SM-G991": ("Galaxy S21", "phone"),
    "SM-G990": ("Galaxy S21 FE", "phone"),
    "SM-F956": ("Galaxy Z Fold6", "phone"),
    "SM-F946": ("Galaxy Z Fold5", "phone"),
    "SM-F936": ("Galaxy Z Fold4", "phone"),
    "SM-F741": ("Galaxy Z Flip6", "phone"),
    "SM-F731": ("Galaxy Z Flip5", "phone"),
    "SM-F721": ("Galaxy Z Flip4", "phone"),
    "SM-A556": ("Galaxy A55", "phone"),
    "SM-A546": ("Galaxy A54", "phone"),
    "SM-A536": ("Galaxy A53", "phone"),
    "SM-A356": ("Galaxy A35", "phone"),
    "SM-A346": ("Galaxy A34", "phone"),
    "SM-A256": ("Galaxy A25", "phone"),
    "SM-A155": ("Galaxy A15", "phone"),
    "SM-A156": ("Galaxy A15 5G", "phone"),
    "SM-X920": ("Galaxy Tab S10 Ultra", "tablet"),
    "SM-X820": ("Galaxy Tab S10+", "tablet"),
    "SM-X910": ("Galaxy Tab S9 Ultra", "tablet"),
    "SM-X810": ("Galaxy Tab S9+", "tablet"),
    "SM-X710": ("Galaxy Tab S9", "tablet"),
    "SM-X210": ("Galaxy Tab A9+", "tablet"),
}

_NON_MOBILE_HOSTNAME_RE = re.compile(
    r"(?:macbook|imac|mac[-_\s]?mini|mac[-_\s]?studio|mac[-_\s]?pro|"
    r"apple[-_\s]?tv|appletv|homepod|audioaccessory|"
    r"chromecast|google[-_\s]?home|nest[-_\s]?(?:mini|audio|hub|cam)|"
    r"samsung[-_\s]?tv|lg[-_\s]?(?:tv|webos)|hisense|bravia|roku|fire[-_\s]?tv|firetv|"
    r"smart[-_\s]?tv|android[-_\s]?tv|mi[-_\s]?box|shield[-_\s]?tv|"
    r"truenas|freenas|synology|diskstation|qnap|unraid|proxmox|esxi|"
    r"pi[-_\s]?hole|pihole|adguard|home[-_\s]?assistant|homeassistant|"
    r"yeelight|philips[-_\s]?hue|shelly|tasmota|espressif|esp32|"
    r"router|gateway|openwrt|mikrotik|routeros|pfsense|opnsense|unifi|ubiquiti|asuswrt|fritz|"
    r"printer|laserjet|deskjet|officejet|epson|brother|canon|xerox|cups|"
    r"playstation|xbox|nintendo|sonos|echo[-_\s]?(?:dot|show|pop|studio)|"
    r"ip[-_\s]?cam|ipcam|nvr|dvr|hikvision|dahua|reolink|tapo|foscam|wyze)",
    re.IGNORECASE,
)


def is_randomized_mac(mac: str | None) -> bool:
    """Return True if `mac` is a locally administered (randomized/private Wi-Fi) MAC address.

    Checks IEEE 802.3 locally administered unicast bit: bit 1 of the first octet is 1
    and bit 0 (multicast) is 0 (second hex nibble in {'2', '6', 'A', 'E'}).
    """
    norm = normalize_mac(mac)
    if not norm:
        return False
    first_octet = int(norm[:2], 16)
    return bool((first_octet & 0x02) and not (first_octet & 0x01))


def lookup_mobile_vendor(mac: str | None) -> str | None:
    """Return mobile device manufacturer brand from a MAC address, or None if unknown/randomized."""
    norm = normalize_mac(mac)
    if not norm or is_randomized_mac(norm):
        return None
    return MOBILE_OUI_VENDORS.get(norm[:8])


def is_non_mobile_apple_model(model_id: str | None) -> bool:
    """Return True if an Apple hardware model identifier denotes a Mac, Apple TV, or HomePod."""
    if not model_id:
        return False
    low = model_id.strip().lower()
    if not low:
        return False
    return any(low.startswith(prefix) for prefix in _NON_MOBILE_APPLE_PREFIXES)


def decode_apple_model(model_id: str | None) -> tuple[str, str] | None:
    """Map Apple hardware identifiers (mDNS `rpMd`/`model` TXT) to `(friendly_model, device_type)`.

    Returns `None` for non-mobile Apple hardware (`MacBook*`, `Mac*`, `iMac*`, `AppleTV*`,
    `AudioAccessory*`) or unrecognized identifiers.
    """
    if not model_id:
        return None
    cleaned = model_id.strip()
    if not cleaned:
        return None
    low = cleaned.lower()

    if is_non_mobile_apple_model(low):
        return None

    exact = _APPLE_MOBILE_MODELS_LOWER.get(low)
    if exact is not None:
        return exact

    if re.match(r"^iphone\d+,\d+$", low):
        return ("iPhone", "phone")
    if re.match(r"^ipad\d+,\d+$", low):
        return ("iPad", "tablet")
    if re.match(r"^ipod\d+,\d+$", low):
        return ("iPod touch", "mobile")
    return None


def _clean_hostname_label(hostname: str) -> str:
    """Strip common local DNS suffixes (`.local`, `.lan`, `.home`) and outer punctuation."""
    s = hostname.strip().rstrip(".")
    for suffix in (".local", ".lan", ".home", ".localdomain", ".arpa"):
        if s.lower().endswith(suffix):
            s = s[: -len(suffix)]
            break
    return s.strip()


def _prettify_model_token(raw: str) -> str:
    """Convert hyphen/underscore-delimited hostname tokens into clean spacing."""
    cleaned = re.sub(r"[-_]+", " ", raw).strip()
    cleaned = re.sub(r"\s+", " ", cleaned)
    return cleaned


def infer_mobile_from_hostname(
    hostname: str | None,
) -> tuple[str | None, str | None, str | None]:
    """Infer `(brand, model, device_type)` from a LAN/mDNS hostname if it matches a mobile device.

    Returns `(None, None, None)` for non-mobile hosts (MacBooks, TVs, NAS, routers, speakers)
    or unrecognized hostnames.
    """
    if not hostname:
        return (None, None, None)
    label = _clean_hostname_label(hostname)
    if not label:
        return (None, None, None)

    if _NON_MOBILE_HOSTNAME_RE.search(label):
        return (None, None, None)

    low = label.lower()

    # Direct Apple hardware identifier embedded as hostname/model
    direct_apple = decode_apple_model(label)
    if direct_apple is not None:
        return ("Apple", direct_apple[0], direct_apple[1])

    # Apple iPhone / iPad / iPod
    m_iphone = re.search(
        r"\biphone(?:[-_\s]*(?:se|xr|xs(?:\s*max)?|x|\d{1,2}(?:[-_\s]*(?:pro[-_\s]*max|pro|plus|mini|air|e))?))?\b",
        label,
        re.IGNORECASE,
    )
    if m_iphone or "iphone" in low:
        if m_iphone:
            raw_m = _prettify_model_token(m_iphone.group(0))
            # Normalize casing of "iPhone" prefix
            model = "iPhone" + raw_m[6:]
        else:
            model = "iPhone"
        return ("Apple", model, "phone")

    m_ipad = re.search(
        r"\bipad(?:[-_\s]*(?:pro|air|mini)(?:[-_\s]*\d{1,2})?)?\b",
        label,
        re.IGNORECASE,
    )
    if m_ipad or "ipad" in low:
        if m_ipad:
            raw_m = _prettify_model_token(m_ipad.group(0))
            model = "iPad" + raw_m[4:]
        else:
            model = "iPad"
        return ("Apple", model, "tablet")

    if "ipod" in low:
        return ("Apple", "iPod touch", "mobile")

    # Samsung SM-* model codes (e.g. SM-S928B, SM-A546E, SM-X910)
    m_sm = re.search(r"\b(SM[-_]?([A-Z]\d{3}[A-Z0-9]*))\b", label, re.IGNORECASE)
    if m_sm:
        code = f"SM-{m_sm.group(2).upper()}"
        prefix7 = code[:7]
        mapped = _SAMSUNG_MODEL_MAP.get(prefix7)
        if mapped:
            return ("Samsung", f"{mapped[0]} ({code})", mapped[1])
        dtype = "tablet" if code.startswith(("SM-T", "SM-X", "SM-P")) else "phone"
        return ("Samsung", code, dtype)

    # Samsung Galaxy Tab / Galaxy phones
    m_gtab = re.search(r"\bgalaxy[-_\s]*tab(?:[-_\s]*[a-z0-9+]+){0,3}\b", label, re.IGNORECASE)
    if m_gtab:
        return ("Samsung", _prettify_model_token(m_gtab.group(0)), "tablet")

    m_galaxy = re.search(
        r"\bgalaxy(?:[-_\s]*(?:z[-_\s]*(?:fold|flip)|s|a|m|f|note)[-_a-z0-9+]*)?(?:[-_\s]*(?:ultra|plus|fe|5g))?\b",
        label,
        re.IGNORECASE,
    )
    if m_galaxy:
        model = _prettify_model_token(m_galaxy.group(0))
        if model.lower() == "galaxy":
            model = "Galaxy"
        return ("Samsung", model, "phone")

    # Google Pixel
    m_ptab = re.search(r"\bpixel[-_\s]*tablet\b", label, re.IGNORECASE)
    if m_ptab:
        return ("Google", "Pixel Tablet", "tablet")

    m_pixel = re.search(
        r"\bpixel(?:[-_\s]*(?:fold|\d{1,2}a?(?:[-_\s]*(?:pro[-_\s]*xl|pro|xl|a))?))?\b",
        label,
        re.IGNORECASE,
    )
    if m_pixel:
        raw_p = _prettify_model_token(m_pixel.group(0))
        model = "Pixel" + raw_p[5:]
        return ("Google", model, "phone")

    # Xiaomi / Redmi / POCO
    m_xpad = re.search(r"\b(?:xiaomi|mi|redmi)[-_.\s]*pad(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_xpad:
        return ("Xiaomi", _prettify_model_token(m_xpad.group(0)), "tablet")

    m_redmi = re.search(
        r"\bredmi(?:[-_\s]*(?:note|k|a|c|turbo)?[-_\s]*\d{1,2}[a-z]?(?:[-_\s]*(?:pro\+?|plus|ultra|5g))?)?\b",
        label,
        re.IGNORECASE,
    )
    if m_redmi:
        return ("Xiaomi", _prettify_model_token(m_redmi.group(0)), "phone")

    m_poco = re.search(
        r"\bpoco(?:[-_\s]*[a-z]\d{1,2}[a-z]?(?:[-_\s]*(?:pro|gt|ultra|5g))?)?\b",
        label,
        re.IGNORECASE,
    )
    if m_poco:
        return ("Xiaomi", _prettify_model_token(m_poco.group(0)), "phone")

    m_xiaomi_phone = re.search(
        r"\b(?:xiaomi[-_\s]*(?:1\d|mix|civi|phone)[-_a-z0-9]*|mi[-_\s]*(?:1\d|9|note|mix)[-_a-z0-9]*)\b",
        label,
        re.IGNORECASE,
    )
    if m_xiaomi_phone:
        return ("Xiaomi", _prettify_model_token(m_xiaomi_phone.group(0)), "phone")

    # OnePlus
    m_op_pad = re.search(r"\boneplus[-_\s]*pad(?:[-_\s]*\d+)?\b", label, re.IGNORECASE)
    if m_op_pad:
        return ("OnePlus", _prettify_model_token(m_op_pad.group(0)), "tablet")

    m_oneplus = re.search(
        r"\boneplus(?:[-_\s]*(?:nord|open|ace|\d{1,2}[rt]?)(?:[-_\s]*(?:pro|ce|lite|\d+))?)?\b",
        label,
        re.IGNORECASE,
    )
    if m_oneplus:
        raw_op = _prettify_model_token(m_oneplus.group(0))
        model = "OnePlus" + raw_op[7:]
        return ("OnePlus", model, "phone")

    # Huawei
    m_hpad = re.search(r"\b(?:huawei[-_\s]*)?(?:matepad|mediapad)(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_hpad:
        return ("Huawei", _prettify_model_token(m_hpad.group(0)), "tablet")

    m_huawei = re.search(
        r"\bhuawei(?:[-_\s]*(?:p|mate|pura|nova|y)[-_a-z0-9]*)?(?:[-_\s]*(?:pro\+?|ultra|lite|5g))?\b",
        label,
        re.IGNORECASE,
    )
    if m_huawei:
        return ("Huawei", _prettify_model_token(m_huawei.group(0)), "phone")

    # Honor
    m_hon_pad = re.search(r"\bhonor[-_\s]*pad(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_hon_pad:
        return ("Honor", _prettify_model_token(m_hon_pad.group(0)), "tablet")

    m_honor = re.search(
        r"\bhonor(?:[-_\s]*(?:magic|x|\d{2,3})[-_a-z0-9]*)?(?:[-_\s]*(?:pro|lite|ultra|5g))?\b",
        label,
        re.IGNORECASE,
    )
    if m_honor:
        return ("Honor", _prettify_model_token(m_honor.group(0)), "phone")

    # Motorola
    m_moto = re.search(
        r"\b(?:motorola(?:[-_\s]*(?:edge|razr|one|g|e)[-_a-z0-9]*)?|moto[-_\s]*(?:g|e|edge|razr|z|x)[-_a-z0-9]*)\b",
        label,
        re.IGNORECASE,
    )
    if m_moto:
        return ("Motorola", _prettify_model_token(m_moto.group(0)), "phone")

    # OPPO
    m_oppo_pad = re.search(r"\boppo[-_\s]*pad(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_oppo_pad:
        return ("OPPO", _prettify_model_token(m_oppo_pad.group(0)), "tablet")

    m_oppo = re.search(
        r"\b(?:oppo(?:[-_\s]*(?:find|reno|a|f|k)[-_a-z0-9]*)?(?:[-_\s]*(?:pro|ultra|5g))?|cph\d{4})\b",
        label,
        re.IGNORECASE,
    )
    if m_oppo:
        return ("OPPO", _prettify_model_token(m_oppo.group(0)), "phone")

    # Realme
    m_rm_pad = re.search(r"\brealme[-_\s]*pad(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_rm_pad:
        return ("Realme", _prettify_model_token(m_rm_pad.group(0)), "tablet")

    m_realme = re.search(
        r"\b(?:realme(?:[-_\s]*(?:gt|narzo|c|\d{1,2})[-_a-z0-9]*)?(?:[-_\s]*(?:pro\+?|neo|5g))?|rmx\d{4})\b",
        label,
        re.IGNORECASE,
    )
    if m_realme:
        return ("Realme", _prettify_model_token(m_realme.group(0)), "phone")

    # Nothing / CMF
    m_nothing = re.search(
        r"\b(?:nothing[-_\s]*phone(?:[-_\s]*[0-9a-z()]+){0,2}|cmf[-_\s]*phone(?:[-_\s]*\d+)?)\b",
        label,
        re.IGNORECASE,
    )
    if m_nothing:
        return ("Nothing", _prettify_model_token(m_nothing.group(0)), "phone")

    # Vivo / iQOO
    m_vpad = re.search(r"\bvivo[-_\s]*pad(?:[-_\s]*[a-z0-9]+){0,2}\b", label, re.IGNORECASE)
    if m_vpad:
        return ("Vivo", _prettify_model_token(m_vpad.group(0)), "tablet")

    m_vivo = re.search(
        r"\b(?:vivo(?:[-_\s]*[vxyt]\d{1,3}[a-z]?(?:[-_\s]*(?:pro|ultra|5g))?)?|iqoo[-_\s]*[a-z0-9]+)\b",
        label,
        re.IGNORECASE,
    )
    if m_vivo:
        return ("Vivo", _prettify_model_token(m_vivo.group(0)), "phone")

    # Sony Xperia
    m_xperia = re.search(r"\bxperia(?:[-_\s]*[0-9ivx]+){0,3}\b", label, re.IGNORECASE)
    if m_xperia:
        return ("Sony", _prettify_model_token(m_xperia.group(0)), "phone")

    # Asus ROG Phone / Zenfone
    m_asus = re.search(
        r"\b(?:rog[-_\s]*phone(?:[-_\s]*\d+[a-z]?)?|zenfone(?:[-_\s]*\d+[a-z]?)?)\b",
        label,
        re.IGNORECASE,
    )
    if m_asus:
        return ("Asus", _prettify_model_token(m_asus.group(0)), "phone")

    # Nokia / HMD
    m_nokia = re.search(r"\bnokia[-_\s]*([a-z]{0,2}\d{1,3}[a-z]?)\b", label, re.IGNORECASE)
    if m_nokia:
        code = m_nokia.group(1).upper()
        dtype = "tablet" if code.startswith("T") else "phone"
        return ("Nokia", f"Nokia {code}", dtype)

    # LG Mobile (strictly mobile model patterns, excluding LG TVs)
    m_lg = re.search(
        r"\b(?:lg[-_\s]*(?:velvet|wing|v\d{2}|g\d{1,2}|k\d{2}|stylo\d*)|lm[-_][gvq]\d{3}[a-z]*)\b",
        label,
        re.IGNORECASE,
    )
    if m_lg:
        return ("LG", _prettify_model_token(m_lg.group(0)), "phone")

    # Lenovo Tablets
    m_lenovo = re.search(
        r"\b(?:lenovo[-_\s]*tab|yoga[-_\s]*tab)(?:[-_\s]*[a-z0-9+]+){0,2}\b",
        label,
        re.IGNORECASE,
    )
    if m_lenovo:
        return ("Lenovo", _prettify_model_token(m_lenovo.group(0)), "tablet")

    # Amazon Fire Tablet (Fire TV already filtered by _NON_MOBILE_HOSTNAME_RE)
    m_fire = re.search(
        r"\b(?:amazon[-_\s]*)?(?:fire[-_\s]*hd(?:[-_\s]*\d+)?|kindle[-_\s]*fire|fire[-_\s]*tablet)\b",
        label,
        re.IGNORECASE,
    )
    if m_fire:
        return ("Amazon", _prettify_model_token(m_fire.group(0)), "tablet")

    # HTC
    m_htc = re.search(r"\bhtc[-_\s]*(?:u\d+|desire[-_\s]*\d+|one[-_\s]*[a-z0-9]+)\b", label, re.IGNORECASE)
    if m_htc:
        return ("HTC", _prettify_model_token(m_htc.group(0)), "phone")

    # Generic Android DHCP hostname (e.g. android-a1b2c3d4e5f6, Android-Phone)
    if re.search(r"(?:^|[-_\s])android(?:[-_\s][0-9a-z]+)?$", low):
        return ("Android", "Android Device", "phone")

    return (None, None, None)
