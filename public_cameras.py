"""Worldwide Free & Public Cameras catalog and live open-data API aggregator.

Provides a broad, live-verified catalog of intentionally public webcams
(tourism panoramas, national parks, volcano observatories, weather stations,
polar research stations, space/Earth satellite imagery, and official municipal
and highway traffic cameras) combined with 20+ keyless official open-data
government camera APIs and optional Windy Webcams API v3 support (via
`WINDY_API_KEY`).

Ethics & safety guarantees:
  - Strictly intentionally public, officially published camera feeds only.
  - Zero private/unsecured IP camera indexing, zero credential/auth bypass,
    zero CAPTCHA/paywall/anti-bot circumvention.
  - Pure Python 3 standard library; short timeouts (<= 3.5s) and thread-safe
    in-memory TTL caching so offline or slow upstreams degrade gracefully.
"""

from __future__ import annotations

import concurrent.futures
import gzip
import json
import math
import os
import re
import ssl
import threading
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from typing import Any

# ---------------------------------------------------------------------------
# Constants & Region Taxonomy
# ---------------------------------------------------------------------------

REGIONS: list[str] = [
    "All",
    "Live Video",
    "Traffic",
    "Portugal & Azores",
    "Europe",
    "North America",
    "South America",
    "Asia",
    "Oceania",
    "Africa & Middle East",
    "Antarctica & Arctic",
    "Space / Earth",
]

_GEO_REGIONS: list[str] = [r for r in REGIONS if r not in ("All", "Live Video", "Traffic")]
_LIVE_VIDEO_TYPES: frozenset[str] = frozenset({"hls", "mjpeg", "video"})

VALID_FEED_CATEGORIES: tuple[str, ...] = (
    "live_on",
    "live_intermittent",
    "static_refresh",
    "offline_disabled",
)


def _fallback_classify_feed_category(cam: dict[str, Any]) -> str:
    """Pure-stdlib fallback matching `public_catalog_engine.classify_feed_category`."""
    if not isinstance(cam, dict):
        return "static_refresh"
    if cam.get("disabled") is True or cam.get("transmitting") is False:
        return "offline_disabled"
    state = str(cam.get("state") or "").strip().lower()
    if state == "disabled" or str(cam.get("disabled_reason") or "").strip().lower() == "not_transmitting":
        return "offline_disabled"
    st = str(cam.get("stream_type") or "snapshot").strip().lower()
    if st == "snapshot":
        return "static_refresh"
    if st in ("hls", "mjpeg", "video", "rtsp", "local", "demo"):
        if st == "video" or bool(cam.get("intermittent")):
            return "live_intermittent"
        recent = cam.get("recent_checks")
        if isinstance(recent, list) and len(recent) > 0:
            failures = sum(1 for item in recent if not bool(item))
            if failures > 0:
                return "live_intermittent"
        try:
            consec = int(cam.get("consecutive_failures") or 0)
        except (TypeError, ValueError):
            consec = 0
        if consec > 0:
            return "live_intermittent"
        lat = cam.get("latency_ms")
        if isinstance(lat, (int, float)) and lat >= 2500.0:
            return "live_intermittent"
        return "live_on"
    return "static_refresh"


try:
    from public_catalog_engine import classify_feed_category  # type: ignore[import-not-found]
except Exception:
    classify_feed_category = _fallback_classify_feed_category


def _is_live_video(cam: dict[str, Any]) -> bool:
    """Return True when a camera provides a continuous video livestream (HLS/MJPEG/MP4)."""
    return str(cam.get("stream_type") or "").strip().lower() in _LIVE_VIDEO_TYPES


_COUNTRY_ALIASES: dict[str, str] = {
    "united states": "usa us america american states eua estados unidos etats unis vereinigte staaten stati uniti",
    "united kingdom": "uk gb great britain britain england wales scotland reino unido inglaterra royaume uni vereinigtes konigreich",
    "portugal": "pt portuguese portugues lusitania",
    "spain": "es espana espanha espagne spanien spagna spanish espanhol",
    "italy": "it italia italie italien italian italiano",
    "france": "fr franca francia frankreich french frances",
    "germany": "de deutschland alemanha alemania allemagne german alemao",
    "switzerland": "ch swiss schweiz suisse suica suiza svizzera",
    "austria": "at osterreich autriche austrian austriaco",
    "netherlands": "nl holland holanda paises baixos pays bas niederlande dutch",
    "belgium": "be belgique belgica belgien belgio belgian",
    "czechia": "cz czech republic czech chequia tchequie tschechien",
    "poland": "pl polska polonia pologne polen polish",
    "croatia": "hr hrvatska croacia croatie kroatien croazia",
    "norway": "no norge noruega norvege norwegen norvegia nordic",
    "sweden": "se sverige suecia suede schweden svezia nordic",
    "finland": "fi suomi finlandia finlande finnland nordic",
    "iceland": "is island islandia islande islanda nordic",
    "lithuania": "lt lietuva lituania lituanie litauen baltic",
    "luxembourg": "lu luxemburg luxemburgo benelux",
    "canada": "ca canadian canadense",
    "brazil": "br brasil bresil brasilien brasile brazilian brasileiro",
    "chile": "cl andes",
    "japan": "jp nippon japao japon giappone japanese japones",
    "nepal": "np himalaya",
    "hong kong": "hk china asia",
    "singapore": "sg cingapura singapour singapur asia",
    "united arab emirates": "uae dubai emirados middle east",
    "egypt": "eg egito egipto egypte agypten africa middle east",
    "israel": "il middle east",
    "south africa": "za africa africa do sul sudafrica afrique du sud sudafrika",
    "australia": "au oz aussie australie australien",
    "new zealand": "nz kiwi nova zelandia nueva zelanda nouvelle zelande",
    "antarctica": "antartida antartica south pole polar ice",
    "space": "espaco espacio espace weltraum spazio iss earth terra orbit",
}

_REGION_ALIASES: dict[str, str] = {
    "portugal & azores": "europe europa iberia portugal azores acores",
    "europe": "europa",
    "north america": "america do norte amerique du nord nordamerika",
    "south america": "america do sul amerique du sud sudamerika",
    "asia": "asie asien",
    "oceania": "oceanie ozeanien",
    "africa & middle east": "africa afrique afrika medio oriente",
    "antarctica & arctic": "antartida antartica artico arktis polar",
    "space / earth": "space espaco espacio espace earth terra iss orbit",
}

_CATEGORY_ALIASES: dict[str, str] = {
    "traffic": "traffic trafego transito highway motorway autoestrada autopista autoroute autobahn autostrada road",
    "scenic": "scenic panorama view coast",
    "space": "space espaco espacio earth terra orbit iss",
}

_QUERY_PHRASE_ALIASES: tuple[tuple[str, str], ...] = (
    ("nova iorque", "new york"),
    ("reino unido", "united kingdom"),
    ("estados unidos", "united states"),
    ("etats unis", "united states"),
    ("stati uniti", "united states"),
    ("africa do sul", "south africa"),
    ("afrique du sud", "south africa"),
    ("nova zelandia", "new zealand"),
    ("nueva zelanda", "new zealand"),
    ("nouvelle zelande", "new zealand"),
    ("paises baixos", "netherlands"),
    ("pays bas", "netherlands"),
    ("cidade do cabo", "cape town"),
    ("ao vivo", "live"),
    ("en directo", "live"),
)

_QUERY_TOKEN_ALIASES: dict[str, str] = {
    "espanha": "spain",
    "espana": "spain",
    "espagne": "spain",
    "spanien": "spain",
    "spagna": "spain",
    "italia": "italy",
    "italie": "italy",
    "italien": "italy",
    "franca": "france",
    "francia": "france",
    "frankreich": "france",
    "alemanha": "germany",
    "alemania": "germany",
    "allemagne": "germany",
    "deutschland": "germany",
    "suica": "switzerland",
    "suiza": "switzerland",
    "schweiz": "switzerland",
    "suisse": "switzerland",
    "svizzera": "switzerland",
    "osterreich": "austria",
    "autriche": "austria",
    "japao": "japan",
    "japon": "japan",
    "giappone": "japan",
    "nippon": "japan",
    "brasil": "brazil",
    "bresil": "brazil",
    "brasilien": "brazil",
    "acores": "azores",
    "lisboa": "lisbon",
    "londres": "london",
    "europa": "europe",
    "eua": "united states",
    "inglaterra": "united kingdom",
    "australia": "australia",
    "australie": "australia",
    "australien": "australia",
    "canada": "canada",
    "trafego": "traffic",
    "transito": "traffic",
    "praia": "beach",
    "playa": "beach",
    "plage": "beach",
    "spiaggia": "beach",
    "autoestrada": "motorway",
    "autopista": "motorway",
    "autoroute": "motorway",
    "autobahn": "motorway",
    "autostrada": "motorway",
    "toquio": "tokyo",
    "tokio": "tokyo",
    "napoles": "naples",
    "napoli": "naples",
    "milao": "milan",
    "milano": "milan",
    "florenca": "florence",
    "firenze": "florence",
    "veneza": "venice",
    "venezia": "venice",
    "turim": "turin",
    "torino": "turin",
    "roma": "rome",
    "genova": "genoa",
    "munique": "munich",
    "viena": "vienna",
    "praga": "prague",
    "varsovia": "warsaw",
    "bruxelas": "brussels",
    "zurique": "zurich",
    "genebra": "geneva",
    "estocolmo": "stockholm",
    "helsinquia": "helsinki",
    "reiquiavique": "reykjavik",
    "espaco": "space",
    "espacio": "space",
    "noruega": "norway",
    "suecia": "sweden",
    "finlandia": "finland",
    "islandia": "iceland",
    "holanda": "netherlands",
    "belgica": "belgium",
    "polonia": "poland",
    "croacia": "croatia",
}

_DIVERSE_COUNTRY_ORDER: list[str] = [
    "portugal",
    "italy",
    "spain",
    "austria",
    "brazil",
    "japan",
    "united kingdom",
    "united states",
    "space",
]

_FEED_CATEGORY_ALIASES: dict[str, str] = {
    "live_on": "live_on live on online livestream video stream continuous active",
    "live_intermittent": "live_intermittent live intermittent rolling clip video stream",
    "static_refresh": "static_refresh static refresh refreshing snapshot image still photo",
    "offline_disabled": "offline_disabled offline disabled down unavailable",
}

_STREAM_TYPE_ALIASES: dict[str, str] = {
    "hls": "hls m3u8 live video livestream stream",
    "mjpeg": "mjpeg mjpg live video livestream stream",
    "video": "video mp4 clip live intermittent stream",
    "snapshot": "snapshot jpg jpeg png static refresh image still",
}

_MODIFIER_TOKENS: frozenset[str] = frozenset({
    "live",
    "online",
    "on",
    "intermittent",
    "static",
    "refresh",
    "refreshing",
    "offline",
    "disabled",
    "hls",
    "mjpeg",
    "video",
    "mp4",
    "snapshot",
    "stream",
    "livestream",
    "cam",
    "cams",
    "camera",
    "cameras",
    "webcam",
    "webcams",
    "feed",
    "feeds",
})

_USER_AGENT = "CamGuard-NVR/1.0 (+public-open-data-viewer)"
_SSL_CONTEXT = ssl.create_default_context()

_API_TIMEOUT_SECONDS = 3.5        # Fast per-endpoint timeout to keep search snappy
_CACHE_TTL_SECONDS = 300.0        # 5 minutes for successful live API fetches
_ERROR_CACHE_TTL_SECONDS = 60.0   # 1 minute backoff when an upstream fails
_CALTRANS_CACHE_TTL_SECONDS = 600.0
_AUTOSTRADE_CACHE_TTL_SECONDS = 600.0

_cache_lock = threading.Lock()
_api_cache: dict[str, tuple[float, list[dict[str, Any]]]] = {}


# ---------------------------------------------------------------------------
# Text Normalization & Accent-Insensitive Matching
# ---------------------------------------------------------------------------

def _normalize_text(text: str) -> str:
    """Fold accents/diacritics and case for forgiving international search."""
    if not text:
        return ""
    decomposed = unicodedata.normalize("NFKD", str(text))
    stripped = "".join(ch for ch in decomposed if unicodedata.category(ch) != "Mn")
    return re.sub(r"\s+", " ", stripped).strip().lower()


def _expand_query_aliases(query_norm: str) -> str:
    """Canonicalize multilingual (EN/PT/ES/FR/DE/IT) phrases and tokens for search & routing."""
    if not query_norm:
        return ""
    expanded = query_norm
    for src_phrase, dst_phrase in _QUERY_PHRASE_ALIASES:
        if src_phrase in expanded:
            expanded = re.sub(rf"\b{re.escape(src_phrase)}\b", dst_phrase, expanded)
    tokens = [tok for tok in re.split(r"[\s,/+-]+", expanded) if tok]
    mapped_tokens: list[str] = []
    for tok in tokens:
        mapped = _QUERY_TOKEN_ALIASES.get(tok, tok)
        mapped_tokens.extend(mapped.split())
    return " ".join(mapped_tokens).strip()


def _normalize_country_filter(country: str) -> str:
    """Normalize optional country filter, resolving 'All'/'All Countries' and bilingual aliases."""
    c_norm = _normalize_text(country)
    if c_norm in ("", "all", "all countries", "worldwide"):
        return ""
    expanded = _expand_query_aliases(c_norm)
    if expanded in _COUNTRY_ALIASES:
        return expanded
    if c_norm in _COUNTRY_ALIASES:
        return c_norm
    if expanded in ("uk", "gb", "britain", "great britain", "england"):
        return "united kingdom"
    if expanded in ("us", "usa", "america"):
        return "united states"
    return expanded or c_norm


# Common bilingual / regional aliases appended to search haystack (internal only)
_SEARCH_SYNONYMS: dict[str, str] = {
    "lisbon": "lisboa portugal tejo tagus",
    "porto": "oporto douro portugal",
    "matosinhos": "porto oporto portugal beach praia coast",
    "cascais": "lisbon lisboa portugal coast beach praia a5",
    "carcavelos": "lisbon lisboa cascais portugal beach praia surf",
    "estoril": "lisbon lisboa cascais tamariz portugal beach praia",
    "parede": "lisbon lisboa cascais portugal beach praia",
    "sintra": "lisbon lisboa praia grande portugal beach surf",
    "torres vedras": "lisbon lisboa santa cruz oeste portugal beach praia",
    "almada": "lisbon lisboa fonte da telha caparica portugal beach praia",
    "sesimbra": "lisbon lisboa setubal arrabida portugal beach praia",
    "comporta": "alentejo carvalhal portugal beach praia",
    "sines": "alentejo sao torpes portugal beach praia",
    "aljezur": "algarve arrifana costa vicentina portugal beach praia",
    "vila do bispo": "algarve cordoama sagres portugal beach praia",
    "lagoa": "algarve ferragudo carvoeiro portugal beach praia",
    "armacao de pera": "algarve silves portugal beach praia",
    "vilamoura": "algarve quarteira loule portugal beach praia",
    "figueira da foz": "coimbra centro portugal beach praia surf",
    "aveiro": "torreira esmoriz ria portugal beach praia",
    "ovar": "aveiro furadouro porto portugal beach praia",
    "espinho": "porto oporto aveiro portugal beach praia surf",
    "angra do heroismo": "azores acores terceira island portugal",
    "ponta delgada": "azores acores sao miguel island portugal",
    "funchal": "madeira machico portugal island",
    "porto santo": "madeira portugal island beach praia",
    "nazare": "portugal giant waves praia do norte beach",
    "coimbra": "portugal centro a1",
    "braga": "portugal minho porto corridor a3",
    "setubal": "portugal lisbon region arrabida",
    "portimao": "algarve alvor praia da rocha portugal beach praia",
    "albufeira": "algarve portugal beach praia",
    "faro": "algarve portugal",
    "lagos": "algarve meia praia portugal beach praia",
    "london": "londres uk united kingdom england britain",
    "cardiff": "uk united kingdom wales britain",
    "newport": "uk united kingdom wales severn",
    "rome": "roma italia italy",
    "milan": "milano milao lombardy lombardia italia italy",
    "naples": "napoli napoles campania italia italy",
    "florence": "firenze florenca tuscany toscana italia italy",
    "bologna": "emilia romagna italia italy",
    "bari": "puglia apulia italia italy",
    "venice": "venezia veneza mestre italia italy lagoon",
    "genoa": "genova liguria italia italy",
    "turin": "torino turim piedmont piemonte italia italy",
    "bolzano": "bozen south tyrol alto adige dolomites italy italia",
    "verona": "italy italia veneto",
    "trento": "italy italia dolomites",
    "barcelona": "catalonia catalunya spain espana espanha",
    "schladming": "dachstein styria steiermark austria osterreich alps",
    "tokyo": "toquio tokio japan japao nippon asia",
    "chamonix": "mont blanc france alps",
    "lyon": "france rhone a7",
    "bilbao": "spain espana basque country euskadi",
    "malaga": "spain espana andalusia costa del sol",
    "la palma": "canary islands canarias spain espana observatory",
    "zurich": "zuerich switzerland swiss",
    "zermatt": "matterhorn switzerland swiss alps",
    "grindelwald": "jungfrau switzerland swiss alps",
    "interlaken": "jungfrau switzerland swiss alps",
    "montreux": "geneva lake geneva switzerland",
    "lucerne": "luzern pilatus switzerland",
    "prague": "praha czechia czech republic",
    "rotterdam": "netherlands holland amsterdam region",
    "munich": "munchen muenchen bavaria germany deutschland",
    "vienna": "wien austria osterreich",
    "innsbruck": "tyrol tirol austria osterreich alps",
    "salzburg": "austria osterreich",
    "dubrovnik": "croatia hrvatska adriatic",
    "warsaw": "warszawa poland polska",
    "oslo": "norway norge nordic fjord",
    "tromso": "norway norge arctic aurora northern lights",
    "nordkapp": "north cape norway arctic",
    "longyearbyen": "svalbard spitsbergen norway arctic polar",
    "stockholm": "sweden sverige nordic",
    "helsinki": "suomi finland nordic",
    "rovaniemi": "lapland arctic finland santa",
    "reykjavik": "iceland island ring road nordic",
    "vilnius": "lithuania lietuva baltic",
    "luxembourg": "luxemburg benelux cita",
    "waterloo": "brussels bruxelles belgium belgique",
    "san francisco": "sf bay area california usa united states",
    "los angeles": "la california hollywood usa united states",
    "santa monica": "los angeles la california usa",
    "north hollywood": "los angeles la california usa",
    "san diego": "california socal usa united states",
    "sacramento": "california tahoe usa united states",
    "eureka": "california north coast redwood usa united states",
    "salinas": "california monterey central coast usa united states",
    "san luis obispo": "california central coast usa united states",
    "montclair": "san bernardino inland empire los angeles california usa united states",
    "lathrop": "stockton central valley california usa united states",
    "buena park": "orange county anaheim los angeles california usa united states",
    "orange": "orange county anaheim los angeles california usa united states",
    "emeryville": "oakland san francisco bay area california usa united states",
    "walnut creek": "san francisco bay area california usa united states",
    "antioch": "san francisco bay area california usa united states",
    "new york": "nyc manhattan brooklyn harbor ny usa united states",
    "seattle": "washington wa puget sound usa united states",
    "bainbridge island": "seattle puget sound ferry washington usa",
    "austin": "texas tx usa united states",
    "las vegas": "nevada nv strip usa united states",
    "reno": "nevada nv tahoe usa united states",
    "winnemucca": "nevada nv i80 usa united states",
    "atlanta": "georgia ga usa united states",
    "sarasota": "florida fl tampa miami usa united states",
    "miami": "florida fl usa united states",
    "new orleans": "louisiana la usa united states",
    "shreveport": "louisiana la i20 usa united states",
    "baton rouge": "louisiana la usa united states",
    "des moines": "iowa ia midwest usa united states",
    "council bluffs": "omaha iowa ia midwest usa united states",
    "dover": "delaware de usa united states",
    "bethany beach": "delaware de beach coast sussex usa united states",
    "fenwick island": "delaware de beach coast sussex usa united states",
    "philadelphia": "pennsylvania pa philly usa united states",
    "wilmington": "delaware de i95 usa united states",
    "toronto": "ontario canada gta",
    "vancouver": "british columbia bc canada",
    "calgary": "alberta canada rockies",
    "banff": "lake louise alberta canada rockies",
    "whistler": "british columbia vancouver canada",
    "yosemite": "california national park usa",
    "grand canyon": "arizona national park usa",
    "acadia": "maine national park usa",
    "kilauea": "hawaii volcano big island usgs usa",
    "mauna loa": "hawaii volcano big island usgs usa",
    "mount fuji": "fuji tokyo japan yamanashi shoji",
    "hakuba": "japan nagano tokyo region alps",
    "furano": "japan hokkaido sapporo",
    "maizuru": "japan kyoto osaka kansai",
    "niigata": "japan honshu highway tokyo region",
    "yuzawa": "japan niigata highway tokyo region",
    "namche bazaar": "mount everest nepal himalaya",
    "hong kong": "hk victoria harbour china asia",
    "singapore": "sg asia expressway",
    "dubai": "uae united arab emirates middle east",
    "cairo": "egypt nile africa middle east",
    "jerusalem": "israel middle east",
    "cape town": "south africa table mountain western cape africa",
    "johannesburg": "south africa gauteng joburg africa",
    "pretoria": "south africa gauteng africa",
    "durban": "south africa kwazulu natal africa",
    "sydney": "nsw australia harbour bridge opera",
    "brisbane": "queensland qld australia",
    "gold coast": "queensland qld australia",
    "hobart": "tasmania australia",
    "auckland": "new zealand nz north island",
    "wellington": "new zealand nz",
    "christchurch": "new zealand nz south island",
    "queenstown": "new zealand nz south island",
    "mount ruapehu": "new zealand nz volcano tongariro",
    "mount taranaki": "new zealand nz volcano",
    "rio de janeiro": "brazil brasil sugarloaf pao de acucar copacabana",
    "sao paulo": "brazil brasil sp dutra",
    "atacama": "chile andes telescope observatory south america",
    "antofagasta": "chile atacama paranal vlt observatory south america",
    "la silla": "chile observatory eso south america",
    "mcmurdo station": "antarctica south pole polar ice usap",
    "south pole": "antarctica polar ice amundsen scott noaa",
    "palmer station": "antarctica peninsula polar ice usap",
    "atka bay": "antarctica neumayer polar ice awi",
    "earth orbit": "space earth satellite planet nasa noaa goes iss",
    "solar orbit": "space sun solar nasa sdo soho",
    "mauna kea": "hawaii space astronomy observatory sky",
}


# ---------------------------------------------------------------------------
# GPS Parsing, Location Formatting & Curated Coordinate Lookups
# ---------------------------------------------------------------------------

_WKT_POINT_RE = re.compile(
    r"POINT\s*\(\s*([-+]?\d+(?:\.\d+)?)\s+([-+]?\d+(?:\.\d+)?)",
    re.IGNORECASE,
)


def _parse_gps(lat_val: Any, lon_val: Any) -> tuple[float | None, float | None]:
    """Parse and validate a (latitude, longitude) pair, rejecting invalid or (0, 0) sentinels."""
    if lat_val is None or lon_val is None:
        return None, None
    if isinstance(lat_val, bool) or isinstance(lon_val, bool):
        return None, None
    try:
        lat = float(lat_val)
        lon = float(lon_val)
    except (TypeError, ValueError):
        return None, None
    if not (math.isfinite(lat) and math.isfinite(lon)):
        return None, None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0):
        return None, None
    if lat == 0.0 and lon == 0.0:
        return None, None
    return lat, lon


def _extract_geojson_coords(geom: Any) -> tuple[float | None, float | None]:
    """Extract (latitude, longitude) from a GeoJSON geometry dict or [lon, lat] sequence."""
    if isinstance(geom, dict):
        coords = geom.get("coordinates")
    elif isinstance(geom, (list, tuple)):
        coords = geom
    else:
        return None, None
    if isinstance(coords, (list, tuple)) and len(coords) >= 2:
        return _parse_gps(coords[1], coords[0])
    return None, None


def _extract_wkt_point(wkt: Any) -> tuple[float | None, float | None]:
    """Extract (latitude, longitude) from WKT 'POINT (lon lat)'."""
    if not isinstance(wkt, str) or not wkt:
        return None, None
    m = _WKT_POINT_RE.search(wkt)
    if not m:
        return None, None
    return _parse_gps(m.group(2), m.group(1))


def _format_location(city: str, country: str, region: str = "") -> str:
    """Build a clean human-readable location label like 'London, United Kingdom'."""
    c = str(city or "").strip()
    co = str(country or "").strip()
    r = str(region or "").strip()
    if c and co:
        if c.lower() == co.lower():
            return c
        return f"{c}, {co}"
    return c or co or r


# Exact landmark / junction GPS coordinates for featured & major curated cameras
_CURATED_EXACT_COORDS: dict[str, tuple[float, float]] = {
    # Portugal & Azores & Madeira
    "pub-pt-lisbon-senhora-monte": (38.7192, -9.1328),
    "pub-traffic-eu-pt-lisbon-a5-miraflores": (38.7142, -9.2225),
    "pub-traffic-eu-pt-lisbon-a5-estadio": (38.7097, -9.2608),
    "pub-pt-porto-douro": (41.1429, -8.6114),
    "pub-pt-matosinhos-coast": (41.1820, -8.6896),
    "pub-pt-azores-angra": (38.6558, -27.2194),
    "pub-pt-azores-pdl": (37.7412, -25.6756),
    "pub-pt-madeira-machico": (32.6496, -16.9087),
    "pub-pt-madeira-portosanto": (33.0622, -16.3340),
    "pub-pt-nazare-suberco": (39.6050, -9.0764),
    "pub-pt-coimbra-city": (40.2033, -8.4103),
    "pub-pt-setubal-sado": (38.5244, -8.8882),
    "pub-pt-portimao-algarve": (37.1180, -8.5360),
    "pub-pt-albufeira-algarve": (37.0882, -8.2503),
    "pub-pt-faro-algarve": (37.0133, -7.9348),
    "pub-pt-lagos-algarve": (37.1028, -8.6730),
    # London featured live traffic video cameras (TfL JamCams)
    "pub-traffic-eu-uk-london-piccadilly": (51.5101, -0.1342),
    "pub-traffic-eu-uk-london-oxford-st": (51.5142, -0.1538),
    "pub-traffic-eu-uk-london-hyde-park": (51.5027, -0.1527),
    "pub-traffic-eu-uk-london-victoria-embankment": (51.5074, -0.1225),
    "pub-traffic-eu-uk-london-euston-rd": (51.5246, -0.1419),
    "pub-live-eu-uk-london-tower-bridge": (51.5055, -0.0754),
    "pub-live-eu-uk-london-westminster-bridge": (51.5007, -0.1219),
    "pub-live-eu-uk-london-waterloo": (51.5032, -0.1123),
    "pub-live-eu-uk-london-trafalgar-greenwich": (51.4834, -0.0046),
    "pub-live-eu-uk-london-victoria": (51.4966, -0.1419),
    "pub-live-eu-uk-london-marble-arch": (51.5132, -0.1586),
    "pub-live-eu-uk-london-camden": (51.5390, -0.1426),
    "pub-live-eu-uk-london-blackfriars": (51.5038, -0.1046),
    # California / US featured
    "pub-traffic-am-ca-d7-101": (34.0101, -118.4912),
    "pub-sp-maunakea-cfht": (19.8253, -155.4689),
    # Iconic European landmarks
    "pub-eu-rome-repubblica": (41.9026, 12.4962),
    "pub-eu-venice-lagoon": (45.4519, 12.5078),
    "pub-eu-chamonix-montblanc": (45.8787, 6.8875),
    "pub-eu-zermatt-matterhorn": (46.0207, 7.7491),
    "pub-eu-gornergrat-matterhorn": (45.9831, 7.7847),
    "pub-eu-zurich-skyline": (47.3769, 8.5417),
}

# City-level GPS lookup for curated cameras (normalized city -> (lat, lon))
# Intentionally excludes Space/orbit entries ("earth orbit", "solar orbit").
_CITY_COORDS: dict[str, tuple[float, float]] = {
    "lisbon": (38.7223, -9.1393),
    "porto": (41.1579, -8.6291),
    "matosinhos": (41.1820, -8.6896),
    "cascais": (38.6979, -9.4215),
    "carcavelos": (38.6786, -9.3358),
    "estoril": (38.7031, -9.4027),
    "parede": (38.6870, -9.3547),
    "sintra": (38.8139, -9.4765),
    "torres vedras": (39.1337, -9.3834),
    "almada": (38.5714, -9.1967),
    "sesimbra": (38.4437, -9.1014),
    "comporta": (38.3106, -8.7988),
    "sines": (37.9182, -8.7988),
    "aljezur": (37.2932, -8.8666),
    "vila do bispo": (37.1120, -8.9380),
    "lagoa": (37.1190, -8.5230),
    "armacao de pera": (37.1011, -8.3607),
    "vilamoura": (37.0748, -8.1225),
    "figueira da foz": (40.1489, -8.8678),
    "aveiro": (40.7610, -8.7131),
    "ovar": (40.8744, -8.6754),
    "espinho": (41.0079, -8.6462),
    "barcelona": (41.3851, 2.1734),
    "schladming": (47.3926, 13.6869),
    "tokyo": (35.6762, 139.6503),
    "milan": (45.4642, 9.1900),
    "naples": (40.8518, 14.2681),
    "florence": (43.7696, 11.2558),
    "bologna": (44.4949, 11.3426),
    "bari": (41.1171, 16.8719),
    "angra do heroismo": (38.6558, -27.2194),
    "ponta delgada": (37.7412, -25.6756),
    "funchal": (32.6669, -16.9241),
    "porto santo": (33.0622, -16.3340),
    "nazare": (39.6012, -9.0706),
    "coimbra": (40.2033, -8.4103),
    "braga": (41.5454, -8.4265),
    "setubal": (38.5244, -8.8882),
    "portimao": (37.1362, -8.5377),
    "albufeira": (37.0891, -8.2479),
    "faro": (37.0194, -7.9304),
    "lagos": (37.1028, -8.6730),
    "london": (51.5074, -0.1278),
    "cardiff": (51.4816, -3.1791),
    "newport": (51.5842, -2.9977),
    "rome": (41.9028, 12.4964),
    "venice": (45.4408, 12.3155),
    "genoa": (44.4056, 8.9463),
    "turin": (45.0703, 7.6869),
    "trieste": (45.6495, 13.7768),
    "cortina d'ampezzo": (46.5405, 12.1357),
    "courmayeur": (45.7969, 6.9689),
    "bardolino": (45.5476, 10.7219),
    "malcesine": (45.7647, 10.8104),
    "sexten": (46.7019, 12.3506),
    "merano": (46.6713, 11.1594),
    "bolzano": (46.4983, 11.3548),
    "brennero": (47.0033, 11.5056),
    "trento": (46.0748, 11.1217),
    "verona": (45.4384, 10.9916),
    "chamonix": (45.9237, 6.8694),
    "courchevel": (45.4150, 6.6347),
    "tignes": (45.4683, 6.9056),
    "val d'isere": (45.4480, 6.9797),
    "lyon": (45.7640, 4.8357),
    "chambery": (45.5646, 5.9178),
    "valence": (44.9334, 4.8924),
    "zermatt": (46.0207, 7.7491),
    "zurich": (47.3769, 8.5417),
    "bern": (46.9480, 7.4474),
    "montreux": (46.4312, 6.9107),
    "lucerne": (47.0502, 8.3093),
    "lugano": (46.0037, 8.9511),
    "interlaken": (46.6863, 7.8632),
    "davos": (46.8027, 9.8360),
    "engelberg": (46.8211, 8.4013),
    "munich": (48.1351, 11.5820),
    "vienna": (48.2082, 16.3738),
    "innsbruck": (47.2692, 11.4041),
    "salzburg": (47.8095, 13.0550),
    "heiligenblut": (47.0402, 12.8423),
    "bilbao": (43.2630, -2.9350),
    "malaga": (36.7213, -4.4214),
    "la palma": (28.6835, -17.7642),
    "baqueira": (42.6994, 0.9336),
    "prague": (50.0755, 14.4378),
    "rotterdam": (51.9244, 4.4777),
    "warsaw": (52.2297, 21.0122),
    "dubrovnik": (42.6507, 18.0944),
    "rovinj": (45.0812, 13.6387),
    "ljubljana": (46.0569, 14.5058),
    "luxembourg": (49.6116, 6.1319),
    "waterloo": (50.7147, 4.3991),
    "liege": (50.6326, 5.5797),
    "charleroi": (50.4108, 4.4446),
    "bastogne": (50.0005, 5.7185),
    "oslo": (59.9139, 10.7522),
    "tromso": (69.6492, 18.9553),
    "nordkapp": (71.1695, 25.7832),
    "longyearbyen": (78.2232, 15.6267),
    "loen": (61.8705, 6.8587),
    "andalsnes": (62.5675, 7.6871),
    "stockholm": (59.3293, 18.0686),
    "helsinki": (60.1699, 24.9384),
    "espoo": (60.2055, 24.6559),
    "tampere": (61.4978, 23.7610),
    "turku": (60.4518, 22.2666),
    "rovaniemi": (66.5039, 25.7294),
    "sodankyla": (67.4160, 26.5890),
    "enontekio": (68.3858, 23.6322),
    "reykjavik": (64.1466, -21.9426),
    "akureyri": (65.6885, -18.1262),
    "keflavik": (64.0049, -22.5624),
    "hveragerdi": (64.0003, -21.1833),
    "vilnius": (54.6872, 25.2797),
    "kaunas": (54.8985, 23.9036),
    "klaipeda": (55.7033, 21.1443),
    "antalya": (36.8969, 30.7133),
    # North America
    "santa monica": (34.0195, -118.4912),
    "los angeles": (34.0522, -118.2437),
    "north hollywood": (34.1870, -118.3813),
    "san francisco": (37.7749, -122.4194),
    "san diego": (32.7157, -117.1611),
    "sacramento": (38.5816, -121.4944),
    "eureka": (40.8021, -124.1637),
    "salinas": (36.6777, -121.6555),
    "san luis obispo": (35.2828, -120.6596),
    "montclair": (34.0775, -117.6898),
    "lathrop": (37.8227, -121.2766),
    "lebec": (34.8414, -118.8654),
    "buena park": (33.8675, -117.9981),
    "orange": (33.7879, -117.8531),
    "emeryville": (37.8313, -122.2852),
    "walnut creek": (37.9101, -122.0652),
    "antioch": (38.0049, -121.8058),
    "new york": (40.7128, -74.0060),
    "boston": (42.3601, -71.0589),
    "philadelphia": (39.9526, -75.1652),
    "seattle": (47.6062, -122.3321),
    "bainbridge island": (47.6262, -122.5212),
    "port angeles": (48.1181, -123.4307),
    "austin": (30.2672, -97.7431),
    "las vegas": (36.1699, -115.1398),
    "reno": (39.5296, -119.8138),
    "winnemucca": (40.9730, -117.7357),
    "atlanta": (33.7490, -84.3880),
    "sarasota": (27.3364, -82.5307),
    "key west": (24.5551, -81.7800),
    "new orleans": (29.9511, -90.0715),
    "shreveport": (32.5252, -93.7502),
    "des moines": (41.5868, -93.6250),
    "council bluffs": (41.2619, -95.8608),
    "cedar rapids": (41.9779, -91.6656),
    "iowa city": (41.6611, -91.5302),
    "sioux city": (42.4963, -96.4049),
    "wilmington": (39.7447, -75.5484),
    "dover": (39.1582, -75.5244),
    "bethany beach": (38.5396, -75.0552),
    "fenwick island": (38.4623, -75.0513),
    "aspen": (39.1911, -106.8175),
    "jackson": (43.4799, -110.7624),
    "salt lake city": (40.7608, -111.8910),
    "killington": (43.6045, -72.8201),
    "honolulu": (21.3069, -157.8583),
    "kilauea": (19.4069, -155.2834),
    "mauna loa": (19.4721, -155.5922),
    "mauna kea": (19.8207, -155.4681),
    "yosemite": (37.8651, -119.5383),
    "sequoia": (36.4864, -118.5658),
    "joshua tree": (33.8734, -115.9010),
    "bryce canyon": (37.5930, -112.1871),
    "big bend": (29.2498, -103.2502),
    "acadia": (44.3386, -68.2733),
    "denali": (63.1148, -151.1926),
    "mount rainier": (46.8523, -121.7603),
    "shenandoah": (38.5326, -78.4353),
    "safford": (32.8340, -109.7076),
    "toronto": (43.6532, -79.3832),
    "vancouver": (49.2827, -123.1207),
    "calgary": (51.0447, -114.0719),
    "banff": (51.1784, -115.5708),
    "canmore": (51.0884, -115.3479),
    "whistler": (50.1163, -122.9574),
    "revelstoke": (50.9981, -118.1957),
    "chatham-kent": (42.4048, -82.1910),
    "essex": (42.1743, -82.8213),
    "southern interior": (50.6745, -120.3273),
    "puerto plata": (19.7934, -70.6884),
    # South America
    "rio de janeiro": (-22.9068, -43.1729),
    "sao paulo": (-23.5505, -46.6333),
    "sao jose dos campos": (-23.2237, -45.9009),
    "taubate": (-23.0205, -45.5565),
    "itatiaia": (-22.4959, -44.5625),
    "atacama": (-23.0234, -67.7538),
    "antofagasta": (-24.6272, -70.4042),
    "la silla": (-29.2563, -70.7380),
    # Asia
    "hong kong": (22.3193, 114.1694),
    "singapore": (1.3521, 103.8198),
    "mount fuji": (35.3606, 138.7274),
    "niigata": (37.9162, 139.0364),
    "yuzawa": (36.9347, 138.8136),
    "nagaoka": (37.4462, 138.8514),
    "joetsu": (37.1479, 138.2361),
    "maizuru": (35.4748, 135.3860),
    "namche bazaar": (27.8069, 86.7140),
    "qusar": (41.4275, 48.4302),
    # Africa & Middle East
    "dubai": (25.2048, 55.2708),
    "cairo": (30.0444, 31.2357),
    "jerusalem": (31.7683, 35.2137),
    "cape town": (-33.9249, 18.4241),
    "johannesburg": (-26.2041, 28.0473),
    "pretoria": (-25.7479, 28.2293),
    "durban": (-29.8587, 31.0218),
    # Oceania
    "sydney": (-33.8688, 151.2093),
    "brisbane": (-27.4705, 153.0260),
    "hobart": (-42.8821, 147.3272),
    "wollongong": (-34.4278, 150.8931),
    "falls creek": (-36.8639, 147.2836),
    "auckland": (-36.8485, 174.7633),
    "wellington": (-41.2865, 174.7762),
    "christchurch": (-43.5321, 172.6362),
    "queenstown": (-45.0312, 168.6626),
    "mount ruapehu": (-39.2817, 175.5685),
    "mount taranaki": (-39.2966, 174.0634),
    "mount tongariro": (-39.1302, 175.6416),
    "mount ngauruhoe": (-39.1568, 175.6321),
    "raoul island": (-29.2700, -177.9200),
    # Antarctica
    "mcmurdo station": (-77.8419, 166.6863),
    "south pole": (-90.0, 0.0),
    "palmer station": (-64.7742, -64.0531),
    "atka bay": (-70.6667, -8.2667),
    "southern ocean": (-60.0, 0.0),
}


# ---------------------------------------------------------------------------
# Curated Verified Catalog (every URL live-verified HTTPS 200 OK JPEG/PNG/HLS)
# ---------------------------------------------------------------------------

def _entry(
    cam_id: str,
    name: str,
    city: str,
    country: str,
    region: str,
    provider: str,
    stream_url: str,
    *,
    snapshot_url: str | None = None,
    stream_type: str = "snapshot",
    category: str = "scenic",
    attribution: str = "Official public webcam",
    tags: str = "",
    curated: bool = True,
    location: str | None = None,
    latitude: float | None = None,
    longitude: float | None = None,
) -> dict[str, Any]:
    lat, lon = _parse_gps(latitude, longitude)
    if lat is None and curated:
        city_norm = _normalize_text(city)
        country_norm = _normalize_text(country)
        if country_norm != "space" and city_norm not in ("earth orbit", "solar orbit"):
            coords = _CURATED_EXACT_COORDS.get(cam_id) or _CITY_COORDS.get(city_norm)
            if coords is not None:
                lat, lon = coords
    loc_label = str(location).strip() if location else _format_location(city, country, region)
    return {
        "id": cam_id,
        "name": name,
        "city": city,
        "country": country,
        "region": region,
        "location": loc_label,
        "latitude": lat,
        "longitude": lon,
        "category": category,
        "provider": provider,
        "stream_url": stream_url,
        "snapshot_url": snapshot_url or stream_url,
        "stream_type": stream_type,
        "attribution": attribution,
        "is_public": True,
        "_tags": tags,
        "_curated": curated,
    }


_CURATED_RAW: list[dict[str, Any]] = [
    _entry(
        'pub-pt-lisbon-senhora-monte',
        'Lisbon (Lisboa) — Miradouro da Senhora do Monte',
        'Lisbon',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/4617/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='lisboa miradouro castelo tejo',
    ),
    _entry(
        'pub-pt-porto-douro',
        'Porto — Paço Episcopal & Douro River',
        'Porto',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/3300/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='oporto ribeira douro ponte dom luis',
    ),
    _entry(
        'pub-pt-matosinhos-coast',
        'Matosinhos — Porto Atlantic Coastline',
        'Matosinhos',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5192/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='porto matosinhos beach surf atlantic',
    ),
    _entry(
        'pub-pt-azores-angra',
        'Azores — Angra do Heroísmo (Terceira Island)',
        'Angra do Heroísmo',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/6845/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='azores acores terceira ilha atlantic',
    ),
    _entry(
        'pub-pt-azores-pdl',
        'Azores — Ponta Delgada / São Miguel Panorama',
        'Ponta Delgada',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/6195/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='azores acores sao miguel ponta delgada ilha atlantic',
    ),
    _entry(
        'pub-pt-madeira-machico',
        'Madeira — Funchal & Fortaleza de São João Baptista',
        'Funchal',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/4911/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='madeira funchal machico island atlantic',
    ),
    _entry(
        'pub-pt-madeira-portosanto',
        'Madeira — Porto Santo Island (Pico de Ana Ferreira)',
        'Porto Santo',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/4920/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='madeira porto santo island beach atlantic',
    ),
    _entry(
        'pub-pt-nazare-suberco',
        'Nazaré — Miradouro do Suberco Coastline',
        'Nazaré',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5001/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='nazare surf waves atlantic silver coast',
    ),
    _entry(
        'pub-pt-coimbra-city',
        'Coimbra — Historic City & Mondego Valley',
        'Coimbra',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/6648/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='coimbra centro portugal university mondego',
    ),
    _entry(
        'pub-pt-setubal-sado',
        'Setúbal — Sado Estuary & Arrábida Coast',
        'Setúbal',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5267/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='setubal troia arrabida lisbon region sado',
    ),
    _entry(
        'pub-pt-portimao-algarve',
        'Portimão — Miradouro dos Três Castelos (Algarve)',
        'Portimão',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5139/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='algarve portimao praia da rocha beach coast',
    ),
    _entry(
        'pub-pt-albufeira-algarve',
        'Albufeira — Miradouro do Pau da Bandeira',
        'Albufeira',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5118/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='algarve beach coast',
    ),
    _entry(
        'pub-pt-faro-algarve',
        'Faro — Igreja de Santa Maria & Ria Formosa',
        'Faro',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5115/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='algarve ria formosa south portugal',
    ),
    _entry(
        'pub-pt-lagos-algarve',
        'Lagos — Cais da Solaria Harbour',
        'Lagos',
        'Portugal',
        'Portugal & Azores',
        'Panomax Portugal',
        'https://live-image.panomax.com/cams/5133/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='algarve marina coast',
    ),
    _entry(
        'pub-eu-rome-repubblica',
        'Rome — Piazza della Repubblica Skyline',
        'Rome',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/5984/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='roma italia centro storico',
    ),
    _entry(
        'pub-eu-venice-lagoon',
        'Venice Lagoon — Cavallino Adriatic Coast',
        'Venice',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/2463/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='venezia venice italy veneto adriatic',
    ),
    _entry(
        'pub-eu-genoa-harbour',
        'Genoa — Porto Antico Harbour',
        'Genoa',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/3693/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° harbour panorama (Panomax)',
        tags='genova liguria italy port',
    ),
    _entry(
        'pub-eu-turin-hills',
        'Turin (Torino) — San Raffaele Panorama',
        'Turin',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/8148/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='torino piedmont alps italy',
    ),
    _entry(
        'pub-eu-trieste-adriatic',
        'Trieste — San Giusto & Adriatic Gulf',
        'Trieste',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/6949/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='italy adriatic friuli',
    ),
    _entry(
        'pub-eu-cortina-dolomites',
        "Cortina d'Ampezzo — Dolomites Panorama",
        "Cortina d'Ampezzo",
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/857/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='dolomites milano cortina italy alps',
    ),
    _entry(
        'pub-eu-courmayeur-montblanc',
        'Courmayeur — Mont Blanc South Face',
        'Courmayeur',
        'Italy',
        'Europe',
        'Panomax Italy',
        'https://live-image.panomax.com/cams/9465/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='aosta mont blanc italy alps',
    ),
    _entry(
        'pub-eu-italy-garda',
        'Bardolino — Lake Garda Panorama',
        'Bardolino',
        'Italy',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/bardolino/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='italy italia lake garda veneto',
    ),
    _entry(
        'pub-eu-italy-malcesine',
        'Malcesine — Lake Garda North',
        'Malcesine',
        'Italy',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/malcesine/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='italy lake garda monte baldo',
    ),
    _entry(
        'pub-eu-dolomites-dreizinnen',
        'Dolomites — Drei Zinnen (Tre Cime di Lavaredo)',
        'Sexten',
        'Italy',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/dreizinnenblick/current/640.jpg',
        category='weather',
        attribution='Public high-res alpine webcam (Foto-Webcam.eu)',
        tags='dolomites south tyrol italy alps',
    ),
    _entry(
        'pub-eu-dolomites-merano',
        'Merano — South Tyrol Alpine Valley',
        'Merano',
        'Italy',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/meran/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='meran dolomites south tyrol italy',
    ),
    _entry(
        'pub-eu-chamonix-montblanc',
        'Chamonix — Aiguille du Midi (Mont Blanc)',
        'Chamonix',
        'France',
        'Europe',
        'Panomax Alps',
        'https://live-image.panomax.com/cams/126/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='france alps mont blanc glacier',
    ),
    _entry(
        'pub-eu-courchevel-alps',
        'Courchevel — French Alps 360° Panorama',
        'Courchevel',
        'France',
        'Europe',
        'Roundshot Livecam',
        'https://courchevel.roundshot.com/cams/197',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='france alps savoie ski',
    ),
    _entry(
        'pub-eu-tignes-alps',
        'Tignes — Le Lac French Alps',
        'Tignes',
        'France',
        'Europe',
        'Roundshot Livecam',
        'https://tignes.roundshot.com/cams/220',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='france alps savoie',
    ),
    _entry(
        'pub-eu-valdisere-alps',
        "Val d'Isère — French Alps",
        "Val d'Isère",
        'France',
        'Europe',
        'Roundshot Livecam',
        'https://valdisere.roundshot.com/cams/226',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='france alps savoie',
    ),
    _entry(
        'pub-eu-zermatt-matterhorn',
        'Zermatt — Matterhorn Peak 360°',
        'Zermatt',
        'Switzerland',
        'Europe',
        'Roundshot Livecam',
        'https://zermatt.roundshot.com/cams/964',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='switzerland swiss alps matterhorn valais',
    ),
    _entry(
        'pub-eu-gornergrat-matterhorn',
        'Gornergrat — Matterhorn Glacier Ridge (3,100m)',
        'Zermatt',
        'Switzerland',
        'Europe',
        'Roundshot Livecam',
        'https://gornergrat.roundshot.com/cams/1586',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='switzerland swiss alps matterhorn glacier',
    ),
    _entry(
        'pub-eu-zurich-skyline',
        'Zurich — City & Lake Zurich Skyline',
        'Zurich',
        'Switzerland',
        'Europe',
        'Zürich Tourismus / Roundshot',
        'https://zuerichtourismus.roundshot.com/cams/86',
        category='scenic',
        attribution='Public 360° city webcam (Zürich Tourismus)',
        tags='switzerland zurich zuerich lake',
    ),
    _entry(
        'pub-eu-bern-city',
        'Bern — Swiss Capital & Alps Horizon',
        'Bern',
        'Switzerland',
        'Europe',
        'Roundshot Livecam',
        'https://bern.roundshot.com/cams/741',
        category='scenic',
        attribution='Public 360° city webcam (Roundshot)',
        tags='switzerland berne capital',
    ),
    _entry(
        'pub-eu-montreux-geneva',
        'Montreux — Lake Geneva Riviera',
        'Montreux',
        'Switzerland',
        'Europe',
        'Roundshot Livecam',
        'https://montreux.roundshot.com/cams/360',
        category='scenic',
        attribution='Public 360° tourism webcam (Roundshot)',
        tags='switzerland lake geneva leman riviera',
    ),
    _entry(
        'pub-eu-lugano-lake',
        'Lugano — Lake Lugano & Ticino',
        'Lugano',
        'Switzerland',
        'Europe',
        'Lugano Turismo / Roundshot',
        'https://lugano.roundshot.com/cams/335',
        category='scenic',
        attribution='Public 360° tourism webcam (Roundshot)',
        tags='switzerland ticino lake',
    ),
    _entry(
        'pub-eu-lucerne-pilatus',
        'Lucerne — Mount Pilatus Summit',
        'Lucerne',
        'Switzerland',
        'Europe',
        'Pilatus / Roundshot',
        'https://pilatus.roundshot.com/cams/155',
        category='scenic',
        attribution='Public 360° summit webcam (Roundshot)',
        tags='switzerland luzern pilatus alps',
    ),
    _entry(
        'pub-eu-jungfrau-interlaken',
        'Interlaken — Harder Kulm & Jungfrau',
        'Interlaken',
        'Switzerland',
        'Europe',
        'Jungfrau / Roundshot',
        'https://jungfrau.roundshot.com/cams/740',
        category='scenic',
        attribution='Public 360° alpine webcam (Jungfrau)',
        tags='switzerland jungfrau bernese oberland',
    ),
    _entry(
        'pub-eu-jungfrau-grindelwald',
        'Grindelwald-First — Jungfrau Swiss Alps',
        'Grindelwald',
        'Switzerland',
        'Europe',
        'Panomax Alps',
        'https://live-image.panomax.com/cams/200/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='switzerland swiss alps jungfrau bernese oberland',
    ),
    _entry(
        'pub-eu-titlis-glacier',
        'Engelberg — Mount Titlis Glacier',
        'Engelberg',
        'Switzerland',
        'Europe',
        'TITLIS / Roundshot',
        'https://titlis.roundshot.com/cams/167',
        category='scenic',
        attribution='Public 360° summit webcam (Roundshot)',
        tags='switzerland alps glacier',
    ),
    _entry(
        'pub-eu-davos-alps',
        'Davos — Graubünden Swiss Alps',
        'Davos',
        'Switzerland',
        'Europe',
        'Roundshot Livecam',
        'https://davos.roundshot.com/cams/338',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='switzerland alps graubunden',
    ),
    _entry(
        'pub-eu-spain-lapalma',
        'La Palma — Gran Telescopio Canarias Observatory',
        'La Palma',
        'Spain',
        'Europe',
        'IAC / Gran Telescopio Canarias',
        'https://www.gtc.iac.es/multimedia/netcam/camaraExt.jpg',
        category='weather',
        attribution='Public astronomical observatory webcam (GTC / IAC)',
        tags='spain espana canary islands canarias roque muchachos',
    ),
    _entry(
        'pub-eu-spain-malaga',
        'Málaga — Costa del Sol Harbour & Skyline',
        'Málaga',
        'Spain',
        'Europe',
        'Panomax Spain',
        'https://live-image.panomax.com/cams/5686/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='spain espana andalusia costa del sol',
    ),
    _entry(
        'pub-eu-spain-baqueira',
        'Baqueira-Beret — Spanish Pyrenees',
        'Baqueira',
        'Spain',
        'Europe',
        'Roundshot Livecam',
        'https://baqueira.roundshot.com/cams/567',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='spain espana pyrenees catalonia',
    ),
    _entry(
        'pub-eu-prague-petrin',
        'Prague — Petřín Lookout Tower Skyline',
        'Prague',
        'Czechia',
        'Europe',
        'Panomax Czechia',
        'https://live-image.panomax.com/cams/4341/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='praha czech republic vltava castle',
    ),
    _entry(
        'pub-eu-rotterdam-erasmus',
        'Rotterdam — Erasmus Bridge (Erasmusbrug)',
        'Rotterdam',
        'Netherlands',
        'Europe',
        'Panomax Netherlands',
        'https://live-image.panomax.com/cams/2038/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='netherlands holland amsterdam region bridge',
    ),
    _entry(
        'pub-eu-munich-city',
        'Munich (München) — City & Alps Horizon',
        'Munich',
        'Germany',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/muenchen/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='germany deutschland bavaria munchen muenchen',
    ),
    _entry(
        'pub-eu-zugspitze-peak',
        "Zugspitze — Germany's Highest Peak (2,962m)",
        'Garmisch-Partenkirchen',
        'Germany',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/zugspitze/current/640.jpg',
        category='weather',
        attribution='Public high-res alpine webcam (Foto-Webcam.eu)',
        tags='germany bavaria alps summit',
    ),
    _entry(
        'pub-eu-eibsee-bavaria',
        'Eibsee & Zugspitze — Bavarian Alps',
        'Grainau',
        'Germany',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/eibsee-nord/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='germany bavaria lake zugspitze',
    ),
    _entry(
        'pub-eu-vienna-city',
        'Vienna (Wien) — City Skyline',
        'Vienna',
        'Austria',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/wien/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='austria osterreich wien danube',
    ),
    _entry(
        'pub-eu-vienna-arsenal',
        'Vienna (Wien) — Arsenal 360° Panorama',
        'Vienna',
        'Austria',
        'Europe',
        'Panomax Austria',
        'https://live-image.panomax.com/cams/131/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='austria osterreich wien',
    ),
    _entry(
        'pub-eu-innsbruck-tyrol',
        'Innsbruck — Tyrolean Alps Skyline',
        'Innsbruck',
        'Austria',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/innsbruck/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='austria tyrol tirol alps',
    ),
    _entry(
        'pub-eu-salzburg-city',
        'Salzburg — Old Town & Fortress',
        'Salzburg',
        'Austria',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/salzburg/current/640.jpg',
        category='weather',
        attribution='Public high-res weather webcam (Foto-Webcam.eu)',
        tags='austria salzburg alps',
    ),
    _entry(
        'pub-eu-grossglockner-peak',
        'Großglockner — Adlersruhe (3,454m Summit)',
        'Heiligenblut',
        'Austria',
        'Europe',
        'Foto-Webcam.eu',
        'https://www.foto-webcam.eu/webcam/adlersruhe/current/640.jpg',
        category='weather',
        attribution='Public high-res alpine webcam (Foto-Webcam.eu)',
        tags='austria grossglockner alps glacier',
    ),
    _entry(
        'pub-eu-dubrovnik-adriatic',
        'Dubrovnik — Adriatic Old City & Coast',
        'Dubrovnik',
        'Croatia',
        'Europe',
        'Panomax Croatia',
        'https://live-image.panomax.com/cams/6189/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='croatia dalmatia adriatic sea',
    ),
    _entry(
        'pub-eu-rovinj-istria',
        'Rovinj — Istrian Coast & Old Town',
        'Rovinj',
        'Croatia',
        'Europe',
        'Panomax Croatia',
        'https://live-image.panomax.com/cams/4449/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='croatia istria adriatic',
    ),
    _entry(
        'pub-eu-ljubljana-skyline',
        'Ljubljana — Nebotičnik City Panorama',
        'Ljubljana',
        'Slovenia',
        'Europe',
        'Panomax Slovenia',
        'https://live-image.panomax.com/cams/5476/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='slovenia castle alps',
    ),
    _entry(
        'pub-eu-warsaw-skyline',
        'Warsaw — Highline City Skyline',
        'Warsaw',
        'Poland',
        'Europe',
        'Panomax Poland',
        'https://live-image.panomax.com/cams/12206/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='poland warszawa skyline',
    ),
    _entry(
        'pub-eu-oslo-holmenkollen',
        'Oslo — Holmenkollen & Oslofjord',
        'Oslo',
        'Norway',
        'Europe',
        'Panomax Norway',
        'https://live-image.panomax.com/cams/5100/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='norway oslo fjord nordic',
    ),
    _entry(
        'pub-eu-loen-fjord',
        'Loen Skylift — Hoven & Nordfjord',
        'Loen',
        'Norway',
        'Europe',
        'Panomax Norway',
        'https://live-image.panomax.com/cams/1941/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° fjord panorama (Panomax)',
        tags='norway fjord mountain nordic',
    ),
    _entry(
        'pub-eu-andalsnes-fjord',
        'Åndalsnes — Romsdalsgondolen Fjord Peak',
        'Åndalsnes',
        'Norway',
        'Europe',
        'Panomax Norway',
        'https://live-image.panomax.com/cams/9570/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° fjord panorama (Panomax)',
        tags='norway romsdal fjord nordic',
    ),
    _entry(
        'pub-eu-stockholm-skyline',
        'Stockholm — City & Archipelago Skyline',
        'Stockholm',
        'Sweden',
        'Europe',
        'Panomax Sweden',
        'https://live-image.panomax.com/cams/4836/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='sweden sverige nordic',
    ),
    _entry(
        'pub-eu-helsinki-shipyard',
        'Helsinki — Harbour & Baltic Sea Panorama',
        'Helsinki',
        'Finland',
        'Europe',
        'Panomax Finland',
        'https://live-image.panomax.com/cams/2506/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° harbour panorama (Panomax)',
        tags='finland suomi baltic sea',
    ),
    _entry(
        'pub-eu-uk-glastonbury',
        'Glastonbury — Somerset Countryside',
        'Glastonbury',
        'United Kingdom',
        'Europe',
        'BBC / Panomax UK',
        'https://live-image.panomax.com/cams/879/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° panorama (BBC / Panomax)',
        tags='uk england somerset',
    ),
    _entry(
        'pub-eu-turkey-antalya',
        'Antalya — Olympos Teleferik Summit (2,365m)',
        'Antalya',
        'Turkey',
        'Europe',
        'Panomax Turkey',
        'https://live-image.panomax.com/cams/10060/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° Mediterranean mountain panorama (Panomax)',
        tags='turkey turkiye mediterranean tahtali',
    ),
    _entry(
        'pub-na-yosemite-np',
        'Yosemite National Park — Sierra Nevada Air Quality Cam',
        'Yosemite',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/yose.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='california sierra nevada nature park',
    ),
    _entry(
        'pub-na-grandcanyon-np',
        'Grand Canyon National Park — South Rim',
        'Grand Canyon',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/grca.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='arizona canyon nature park',
    ),
    _entry(
        'pub-na-acadia-np',
        'Acadia National Park — Maine Coastline',
        'Acadia',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/acad.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='maine atlantic coast nature park',
    ),
    _entry(
        'pub-na-smokymtns-np',
        'Great Smoky Mountains National Park',
        'Gatlinburg',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/grsm.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='tennessee north carolina appalachian park',
    ),
    _entry(
        'pub-na-shenandoah-np',
        'Shenandoah National Park — Blue Ridge Mountains',
        'Shenandoah',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/shen.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='virginia blue ridge mountains park',
    ),
    _entry(
        'pub-na-rainier-paradise',
        'Mount Rainier National Park — Paradise Summit View',
        'Mount Rainier',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/webcams-mora/mountain.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='washington volcano glacier seattle park',
    ),
    _entry(
        'pub-na-olympic-np',
        'Olympic National Park — Pacific Northwest',
        'Port Angeles',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/olym.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='washington olympic peninsula park',
    ),
    _entry(
        'pub-na-sequoia-np',
        'Sequoia National Park — Sierra Nevada',
        'Sequoia',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/seki.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='california sierra nevada forest park',
    ),
    _entry(
        'pub-na-joshuatree-np',
        'Joshua Tree National Park — Mojave Desert',
        'Joshua Tree',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/jotr.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='california desert mojave park',
    ),
    _entry(
        'pub-na-brycecanyon-np',
        'Bryce Canyon National Park — Hoodoo Amphitheater',
        'Bryce Canyon',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/brca.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='utah canyon red rock park',
    ),
    _entry(
        'pub-na-bigbend-np',
        'Big Bend National Park — Chisos Mountains',
        'Big Bend',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/bibe.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='texas desert rio grande park',
    ),
    _entry(
        'pub-na-denali-np',
        'Denali National Park — Alaska Range',
        'Denali',
        'United States',
        'North America',
        'US National Park Service (NPS)',
        'https://www.nps.gov/featurecontent/ard/webcams/images/dena.jpg',
        category='scenic',
        attribution='Public domain park webcam (US National Park Service)',
        tags='alaska mckinley mountain park',
    ),
    _entry(
        'pub-na-kilauea-crater',
        'Kīlauea Volcano — Halemaʻumaʻu Crater',
        'Kīlauea',
        'United States',
        'North America',
        'USGS Hawaiian Volcano Observatory',
        'https://volcanoes.usgs.gov/observatories/hvo/cams/V1cam/images/M.jpg',
        category='weather',
        attribution='Public domain volcano monitoring camera (USGS)',
        tags='hawaii volcano lava crater big island',
    ),
    _entry(
        'pub-na-kilauea-caldera',
        'Kīlauea Volcano — East Caldera Rim',
        'Kīlauea',
        'United States',
        'North America',
        'USGS Hawaiian Volcano Observatory',
        'https://volcanoes.usgs.gov/cams/V2cam/images/M.jpg',
        category='weather',
        attribution='Public domain volcano monitoring camera (USGS)',
        tags='hawaii volcano caldera big island',
    ),
    _entry(
        'pub-na-maunaloa-summit',
        'Mauna Loa Volcano — Mokuʻāweoweo Caldera',
        'Mauna Loa',
        'United States',
        'North America',
        'USGS Hawaiian Volcano Observatory',
        'https://volcanoes.usgs.gov/cams/M1cam/images/M.jpg',
        category='weather',
        attribution='Public domain volcano monitoring camera (USGS)',
        tags='hawaii volcano summit big island',
    ),
    _entry(
        'pub-na-jacksonhole-tetons',
        'Jackson Hole — Grand Teton Mountains 360°',
        'Jackson',
        'United States',
        'North America',
        'Roundshot Livecam',
        'https://jacksonhole.roundshot.com/cams/553',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='wyoming grand teton yellowstone rockies',
    ),
    _entry(
        'pub-na-aspen-rockies',
        'Aspen — Pyramid Peak & Colorado Rockies',
        'Aspen',
        'United States',
        'North America',
        'Roundshot Livecam',
        'https://aspen.roundshot.com/cams/87',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='colorado rockies mountain',
    ),
    _entry(
        'pub-na-snowbird-wasatch',
        'Snowbird — Wasatch Mountains, Utah',
        'Salt Lake City',
        'United States',
        'North America',
        'Roundshot Livecam',
        'https://snowbird.roundshot.com/cams/1003',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='utah salt lake city wasatch',
    ),
    _entry(
        'pub-na-killington-vermont',
        'Killington — Green Mountains, Vermont',
        'Killington',
        'United States',
        'North America',
        'Roundshot Livecam',
        'https://killington.roundshot.com/cams/2017',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='vermont new england mountains',
    ),
    _entry(
        'pub-na-hartford-skyline',
        'Hartford — Travelers Tower City Skyline',
        'Hartford',
        'United States',
        'North America',
        'Panomax USA',
        'https://live-image.panomax.com/cams/11904/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='connecticut new england city',
    ),
    _entry(
        'pub-na-ny-harbor-buoy',
        'New York Harbor Entrance — NOAA Marine Buoy 44065',
        'New York',
        'United States',
        'North America',
        'NOAA National Data Buoy Center',
        'https://www.ndbc.noaa.gov/buoycam.php?station=44065',
        category='weather',
        attribution='Public US government marine weathercam (NOAA NDBC)',
        tags='nyc new york harbor atlantic ocean weather',
    ),
    _entry(
        'pub-na-sf-buoy',
        'San Francisco Offshore — NOAA Marine Buoy 46026',
        'San Francisco',
        'United States',
        'North America',
        'NOAA National Data Buoy Center',
        'https://www.ndbc.noaa.gov/buoycam.php?station=46026',
        category='weather',
        attribution='Public US government marine weathercam (NOAA NDBC)',
        tags='california pacific ocean marine weather',
    ),
    _entry(
        'pub-na-flkeys-buoy',
        'Florida Keys / Gulf — NOAA Marine Buoy 42099',
        'Key West',
        'United States',
        'North America',
        'NOAA National Data Buoy Center',
        'https://www.ndbc.noaa.gov/buoycam.php?station=42099',
        category='weather',
        attribution='Public US government marine weathercam (NOAA NDBC)',
        tags='florida miami gulf ocean marine weather',
    ),
    _entry(
        'pub-na-boston-buoy',
        'Boston Bay — NOAA Marine Buoy 44013',
        'Boston',
        'United States',
        'North America',
        'NOAA National Data Buoy Center',
        'https://www.ndbc.noaa.gov/buoycam.php?station=44013',
        category='weather',
        attribution='Public US government marine weathercam (NOAA NDBC)',
        tags='massachusetts atlantic ocean marine weather',
    ),
    _entry(
        'pub-na-hawaii-buoy',
        'Hawaii Northwest — NOAA Marine Buoy 51001',
        'Honolulu',
        'United States',
        'North America',
        'NOAA National Data Buoy Center',
        'https://www.ndbc.noaa.gov/buoycam.php?station=51001',
        category='weather',
        attribution='Public US government marine weathercam (NOAA NDBC)',
        tags='hawaii pacific ocean marine weather',
    ),
    _entry(
        'pub-na-banff-lakelouise',
        'Banff / Lake Louise — Canadian Rockies 360°',
        'Banff',
        'Canada',
        'North America',
        'Roundshot Livecam',
        'https://skilouise.roundshot.com/cams/585',
        category='scenic',
        attribution='Public 360° alpine webcam (Roundshot)',
        tags='canada alberta lake louise banff rockies',
    ),
    _entry(
        'pub-na-canmore-rockies',
        'Canmore — Canadian Rockies Gateway',
        'Canmore',
        'Canada',
        'North America',
        'Panomax Canada',
        'https://live-image.panomax.com/cams/4480/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° mountain panorama (Panomax)',
        tags='canada alberta banff calgary rockies',
    ),
    _entry(
        'pub-na-whistler-peak',
        'Whistler Peak — Coast Mountains, BC',
        'Whistler',
        'Canada',
        'North America',
        'Panomax Canada',
        'https://live-image.panomax.com/cams/5602/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='canada british columbia vancouver whistler',
    ),
    _entry(
        'pub-na-revelstoke-bc',
        'Revelstoke — Selkirk Mountains, BC',
        'Revelstoke',
        'Canada',
        'North America',
        'Roundshot Livecam',
        'https://revelstoke.roundshot.com/cams/2232',
        category='scenic',
        attribution='Public 360° mountain webcam (Roundshot)',
        tags='canada british columbia mountains',
    ),
    _entry(
        'pub-na-puertoplata-dr',
        'Puerto Plata — Caribbean Coastline',
        'Puerto Plata',
        'Dominican Republic',
        'North America',
        'Panomax Caribbean',
        'https://live-image.panomax.com/cams/3303/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='caribbean dominican republic beach ocean',
    ),
    _entry(
        'pub-sa-rio-sugarloaf',
        'Rio de Janeiro — Sugarloaf Mountain (Pão de Açúcar)',
        'Rio de Janeiro',
        'Brazil',
        'South America',
        'Panomax Brazil',
        'https://live-image.panomax.com/cams/1583/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Parque Bondinho / Panomax)',
        tags='brazil brasil rio sugarloaf guanabara copacabana',
    ),
    _entry(
        'pub-sa-gramado-serra',
        'Canela / Gramado — Serra Gaúcha Observatory',
        'Gramado',
        'Brazil',
        'South America',
        'Panomax Brazil',
        'https://live-image.panomax.com/cams/7311/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° panorama (Panomax)',
        tags='brazil brasil rio grande do sul serra gaucha',
    ),
    _entry(
        'pub-sa-chile-paranal',
        'Atacama — ESO Paranal Very Large Telescope (VLT)',
        'Antofagasta',
        'Chile',
        'South America',
        'European Southern Observatory (ESO)',
        'https://www.eso.org/public/archives/static/pano/latest/pano_PV_960x.jpg',
        category='scenic',
        attribution='Public astronomical observatory panorama (ESO)',
        tags='chile atacama desert paranal vlt telescope andes',
    ),
    _entry(
        'pub-sa-chile-apex',
        'Atacama Desert — APEX Radio Telescope (5,100m Chajnantor)',
        'Atacama',
        'Chile',
        'South America',
        'ESO / APEX Observatory',
        'https://www.apex-telescope.org/camera/images/10.0.6.84/image1.jpg',
        category='weather',
        attribution='Public astronomical observatory webcam (ESO / APEX)',
        tags='chile andes chajnantor alma observatory desert',
    ),
    _entry(
        'pub-sa-chile-lasilla',
        'La Silla Observatory — All-Sky Cam',
        'La Silla',
        'Chile',
        'South America',
        'ESO / Danish 1.54m Observatory',
        'https://allsky-dk154.asu.cas.cz/AllSkyCurrentImage.JPG',
        category='weather',
        attribution='Public astronomical all-sky webcam (La Silla / ESO)',
        tags='chile observatory astronomy night sky',
    ),
    _entry(
        'pub-as-japan-mtfuji',
        'Mount Fuji — Lake Shoji Live View (Greater Tokyo Region)',
        'Mount Fuji',
        'Japan',
        'Asia',
        'Yamanashi Fujisan Watcher / LCNet',
        'https://www.lcnet.jp/~live-cam/shoji/shoji-capt.jpg',
        category='scenic',
        attribution='Public regional weather & mountain camera (Yamanashi)',
        tags='japan tokyo fuji fujisan yamanashi shoji lake',
    ),
    _entry(
        'pub-as-japan-furano',
        'Furano — Hokkaido Alpine Panorama',
        'Furano',
        'Japan',
        'Asia',
        'Panomax Japan',
        'https://live-image.panomax.com/cams/10898/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° mountain panorama (Panomax)',
        tags='japan hokkaido sapporo snow mountain',
    ),
    _entry(
        'pub-as-japan-hakuba',
        'Hakuba — Japanese Alps Mountain Harbor',
        'Hakuba',
        'Japan',
        'Asia',
        'Panomax Japan',
        'https://live-image.panomax.com/cams/7033/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° mountain panorama (Panomax)',
        tags='japan nagano alps tokyo region',
    ),
    _entry(
        'pub-as-japan-maizuru',
        'Kyoto Prefecture — Maizuru Bay Goro Sky Tower',
        'Maizuru',
        'Japan',
        'Asia',
        'Panomax Japan',
        'https://live-image.panomax.com/cams/7092/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° bay panorama (Panomax)',
        tags='japan kyoto osaka kansai sea of japan',
    ),
    _entry(
        'pub-as-nepal-everest',
        'Mount Everest — Hotel Everest View, Namche Bazaar (3,880m)',
        'Namche Bazaar',
        'Nepal',
        'Asia',
        'Panomax Nepal',
        'https://live-image.panomax.com/cams/4623/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° Himalayan panorama (Panomax)',
        tags='nepal himalaya mount everest sagarmatha kathmandu',
    ),
    _entry(
        'pub-as-hk-victoriapeak',
        'Hong Kong — Victoria Peak & Harbour',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/vpb/latest_VPB.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk harbour skyline weather',
    ),
    _entry(
        'pub-as-hk-centralpier',
        'Hong Kong — Central Pier Waterfront',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/cp1/latest_CP1.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk victoria harbour waterfront',
    ),
    _entry(
        'pub-as-hk-kowloon',
        'Hong Kong — Kowloon ICC Skyline',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/ic2/latest_IC2.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk kowloon skyscrapers',
    ),
    _entry(
        'pub-as-hk-taimoshan',
        'Hong Kong — Tai Mo Shan Summit',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/tm2/latest_TM2.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk mountain clouds weather',
    ),
    _entry(
        'pub-as-hk-airport',
        'Hong Kong — Sha Lo Wan & International Airport',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/slw/latest_SLW.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk lantau airport weather',
    ),
    _entry(
        'pub-as-hk-saikung',
        'Hong Kong — Sai Kung Coast & Islands',
        'Hong Kong',
        'China',
        'Asia',
        'Hong Kong Observatory (HKO)',
        'https://www.hko.gov.hk/wxinfo/aws/hko_mica/sk2/latest_SK2.jpg',
        category='weather',
        attribution='Public open-data weather camera (Hong Kong Observatory)',
        tags='hk sai kung coast nature',
    ),
    _entry(
        'pub-as-azerbaijan-shahdag',
        'Shahdag — Greater Caucasus Mountain Horizon',
        'Qusar',
        'Azerbaijan',
        'Asia',
        'Panomax Caucasus',
        'https://live-image.panomax.com/cams/7003/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° mountain panorama (Panomax)',
        tags='azerbaijan caucasus mountains',
    ),
    _entry(
        'pub-af-capetown-tablemtn',
        'Cape Town — Table Mountain & Atlantic Coast',
        'Cape Town',
        'South Africa',
        'Africa & Middle East',
        'Panomax South Africa',
        'https://live-image.panomax.com/cams/5058/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° landmark panorama (Panomax)',
        tags='south africa cape town table mountain africa',
    ),
    _entry(
        'pub-af-cairo-tower',
        'Cairo — Cairo Tower & Nile Skyline',
        'Cairo',
        'Egypt',
        'Africa & Middle East',
        'Panomax Egypt',
        'https://live-image.panomax.com/cams/7691/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='egypt cairo nile africa middle east',
    ),
    _entry(
        'pub-as-dubai-burj',
        'Dubai — Burj Al Arab Coastline',
        'Dubai',
        'United Arab Emirates',
        'Africa & Middle East',
        'Panomax Middle East',
        'https://live-image.panomax.com/cams/2791/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='uae dubai burj al arab jumeirah beach middle east',
    ),
    _entry(
        'pub-me-jerusalem-skyline',
        'Jerusalem — City Skyline Panorama',
        'Jerusalem',
        'Israel',
        'Africa & Middle East',
        'Panomax Middle East',
        'https://live-image.panomax.com/cams/1097/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° city panorama (Panomax)',
        tags='israel jerusalem middle east',
    ),
    _entry(
        'pub-oc-sydney-barrenjoey',
        'Sydney — Barrenjoey Lighthouse & Palm Beach',
        'Sydney',
        'Australia',
        'Oceania',
        'Panomax Australia',
        'https://live-image.panomax.com/cams/1034/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° coastal panorama (Panomax)',
        tags='australia nsw sydney coast ocean northern beaches',
    ),
    _entry(
        'pub-oc-victoria-fallscreek',
        'Falls Creek — Victorian Alps, Australia',
        'Falls Creek',
        'Australia',
        'Oceania',
        'Panomax Australia',
        'https://live-image.panomax.com/cams/1833/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° alpine panorama (Panomax)',
        tags='australia victoria melbourne alps',
    ),
    _entry(
        'pub-oc-nz-queenstown',
        'Queenstown — Skyline & Lake Wakatipu',
        'Queenstown',
        'New Zealand',
        'Oceania',
        'Panomax New Zealand',
        'https://live-image.panomax.com/cams/2168/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° tourism panorama (Panomax)',
        tags='nz south island southern alps lake',
    ),
    _entry(
        'pub-oc-nz-queenstown-rs',
        'Queenstown — Remarkables & Lake Wakatipu 360°',
        'Queenstown',
        'New Zealand',
        'Oceania',
        'Roundshot Livecam',
        'https://queenstown.roundshot.com/cams/484',
        category='scenic',
        attribution='Public 360° tourism webcam (Roundshot)',
        tags='nz south island remarkables lake',
    ),
    _entry(
        'pub-oc-nz-ruapehu',
        'Mount Ruapehu Volcano — North Crater View',
        'Mount Ruapehu',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/ruapehunorth.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz volcano north island tongariro',
    ),
    _entry(
        'pub-oc-nz-ruapehu-south',
        'Mount Ruapehu Volcano — South Slopes',
        'Mount Ruapehu',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/ruapehusouth.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz volcano north island',
    ),
    _entry(
        'pub-oc-nz-taranaki',
        'Mount Taranaki Volcano',
        'Mount Taranaki',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/taranaki.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz volcano north island',
    ),
    _entry(
        'pub-oc-nz-tongariro',
        'Mount Tongariro Volcano — Alpine Crossing',
        'Mount Tongariro',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/tongariro.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz volcano north island national park',
    ),
    _entry(
        'pub-oc-nz-ngauruhoe',
        'Mount Ngauruhoe Volcano',
        'Mount Ngauruhoe',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/ngauruhoe.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz volcano north island tongariro',
    ),
    _entry(
        'pub-oc-nz-raoul-island',
        'Raoul Island — Kermadec Volcanic Caldera',
        'Raoul Island',
        'New Zealand',
        'Oceania',
        'GeoNet (GNS Science NZ)',
        'https://images.geonet.org.nz/volcano/cameras/latest/raoulisland.jpg',
        category='weather',
        attribution='Public open-science volcano camera (GeoNet CC-BY)',
        tags='nz pacific island volcano kermadec',
    ),
    _entry(
        'pub-polar-mcmurdo',
        'McMurdo Station — Observation Hill, Antarctica',
        'McMurdo Station',
        'Antarctica',
        'Antarctica & Arctic',
        'US Antarctic Program (NSF / USAP)',
        'https://www.usap.gov/videoclipsandmaps/images/mcmurdo-from-ob-hill.jpg',
        category='weather',
        attribution='Public domain polar research webcam (NSF USAP)',
        tags='antarctica mcmurdo ross island ice polar',
    ),
    _entry(
        'pub-polar-southpole-noaa',
        'South Pole Station — Amundsen-Scott Observatory',
        'South Pole',
        'Antarctica',
        'Antarctica & Arctic',
        'NOAA Global Monitoring Laboratory',
        'https://gml.noaa.gov/webdata/spo/webcam/medium.jpg',
        category='weather',
        attribution='Public domain polar research webcam (NOAA GML)',
        tags='antarctica south pole 90s ice polar',
    ),
    _entry(
        'pub-polar-palmer',
        'Palmer Station — Antarctic Peninsula',
        'Palmer Station',
        'Antarctica',
        'Antarctica & Arctic',
        'US Antarctic Program (NSF / USAP)',
        'https://www.usap.gov/videoclipsandmaps/images/palgould-pan.jpg',
        category='weather',
        attribution='Public domain polar research webcam (NSF USAP)',
        tags='antarctica palmer peninsula glacier polar',
    ),
    _entry(
        'pub-polar-neumayer3',
        'Neumayer Station III — Ekström Ice Shelf, Antarctica',
        'Atka Bay',
        'Antarctica',
        'Antarctica & Arctic',
        'Alfred Wegener Institute (AWI)',
        'https://www.awi.de/NM_WebCam/neumayer.jpg',
        category='weather',
        attribution='Public polar research webcam (AWI Germany)',
        tags='antarctica neumayer ice shelf polar',
    ),
    _entry(
        'pub-polar-polarstern',
        'RV Polarstern — Polar Research Icebreaker 180°',
        'Southern Ocean',
        'Antarctica',
        'Antarctica & Arctic',
        'AWI / Panomax',
        'https://live-image.panomax.com/cams/12129/recent_reduced.jpg',
        category='scenic',
        attribution='Public research vessel webcam (AWI / Panomax)',
        tags='antarctica polarstern ship icebreaker ocean',
    ),
    _entry(
        'pub-polar-svalbard-kho',
        'Longyearbyen, Svalbard — Kjell Henriksen Arctic Observatory',
        'Longyearbyen',
        'Norway',
        'Antarctica & Arctic',
        'UNIS Svalbard',
        'https://kho.unis.no/Quicklooks/kho_sony.jpg',
        category='weather',
        attribution='Public Arctic aurora & weather skycam (UNIS)',
        tags='arctic svalbard spitsbergen norway aurora polar',
    ),
    _entry(
        'pub-polar-nordkapp',
        'North Cape (Nordkapp) — 71°N Arctic Ocean Cliff',
        'Nordkapp',
        'Norway',
        'Antarctica & Arctic',
        'Panomax Norway',
        'https://live-image.panomax.com/cams/5067/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° Arctic panorama (Panomax)',
        tags='arctic north cape nordkapp norway barents sea',
    ),
    _entry(
        'pub-polar-tromso-cablecar',
        'Tromsø — Fjellheisen Arctic Fjord Panorama',
        'Tromsø',
        'Norway',
        'Antarctica & Arctic',
        'Panomax Norway',
        'https://live-image.panomax.com/cams/10964/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° Arctic city panorama (Panomax)',
        tags='arctic tromso norway aurora northern lights',
    ),
    _entry(
        'pub-polar-tromso-aurora',
        'Tromsø — University Arctic Aurora All-Sky Cam',
        'Tromsø',
        'Norway',
        'Antarctica & Arctic',
        'UiT Arctic University of Norway',
        'https://fox.phys.uit.no/ASC/Latest_ASC01.png',
        category='weather',
        attribution='Public Arctic aurora all-sky camera (UiT)',
        tags='arctic tromso norway aurora northern lights sky',
    ),
    _entry(
        'pub-polar-sodankyla-aurora',
        'Sodankylä — Finnish Lapland Aurora Skycam',
        'Sodankylä',
        'Finland',
        'Antarctica & Arctic',
        'Sodankylä Geophysical Observatory',
        'https://www.sgo.fi/Data/RealTime/Kuvat/UCL.jpg',
        category='weather',
        attribution='Public Arctic aurora all-sky camera (SGO)',
        tags='arctic lapland finland aurora northern lights',
    ),
    _entry(
        'pub-polar-enontekio',
        'Enontekiö — Arctic Lapland Kaamoskamera',
        'Enontekiö',
        'Finland',
        'Antarctica & Arctic',
        'Panomax Finland',
        'https://live-image.panomax.com/cams/1995/recent_reduced.jpg',
        category='scenic',
        attribution='Public 360° Arctic Lapland panorama (Panomax)',
        tags='arctic lapland finland snow polar',
    ),
    _entry(
        'pub-sp-goes19-earth',
        'Earth Full Disk — NOAA GOES-East (Americas & Atlantic)',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NOAA NESDIS / GOES-19',
        'https://cdn.star.nesdis.noaa.gov/GOES19/ABI/FD/GEOCOLOR/678x678.jpg',
        category='space',
        attribution='Public domain live geostationary Earth imagery (NOAA)',
        tags='space earth satellite planet globe weather atlantic americas',
    ),
    _entry(
        'pub-sp-goes18-earth',
        'Earth Full Disk — NOAA GOES-West (Pacific & Americas)',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NOAA NESDIS / GOES-18',
        'https://cdn.star.nesdis.noaa.gov/GOES18/ABI/FD/GEOCOLOR/678x678.jpg',
        category='space',
        attribution='Public domain live geostationary Earth imagery (NOAA)',
        tags='space earth satellite planet globe weather pacific',
    ),
    _entry(
        'pub-sp-goes19-conus',
        'North America Live — NOAA GOES-East GeoColor',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NOAA NESDIS / GOES-19',
        'https://cdn.star.nesdis.noaa.gov/GOES19/ABI/CONUS/GEOCOLOR/1250x750.jpg',
        category='space',
        attribution='Public domain live geostationary Earth imagery (NOAA)',
        tags='space earth satellite usa north america weather',
    ),
    _entry(
        'pub-sp-goes19-sa',
        'South America Live — NOAA GOES-East GeoColor',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NOAA NESDIS / GOES-19',
        'https://cdn.star.nesdis.noaa.gov/GOES19/ABI/SECTOR/ssa/GEOCOLOR/900x540.jpg',
        category='space',
        attribution='Public domain live geostationary Earth imagery (NOAA)',
        tags='space earth satellite south america brazil weather',
    ),
    _entry(
        'pub-sp-aurora-north',
        'Aurora Borealis Live Oval — NOAA Space Weather',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NOAA SWPC',
        'https://services.swpc.noaa.gov/images/animations/ovation/north/latest.jpg',
        category='space',
        attribution='Public domain live aurora oval forecast (NOAA SWPC)',
        tags='space aurora northern lights arctic geomagnetic',
    ),
    _entry(
        'pub-sp-nasa-sdo-171',
        'The Sun — NASA Solar Dynamics Observatory (171Å EUV)',
        'Solar Orbit',
        'Space',
        'Space / Earth',
        'NASA GSFC / SDO',
        'https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_0171.jpg',
        category='space',
        attribution='Public domain live solar observatory imagery (NASA SDO)',
        tags='space sun solar corona nasa astronomy',
    ),
    _entry(
        'pub-sp-nasa-sdo-304',
        'The Sun — NASA Solar Dynamics Observatory (304Å Chromosphere)',
        'Solar Orbit',
        'Space',
        'Space / Earth',
        'NASA GSFC / SDO',
        'https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_0304.jpg',
        category='space',
        attribution='Public domain live solar observatory imagery (NASA SDO)',
        tags='space sun solar flare chromosphere nasa',
    ),
    _entry(
        'pub-sp-nasa-sdo-193',
        'The Sun — NASA Solar Dynamics Observatory (193Å Corona)',
        'Solar Orbit',
        'Space',
        'Space / Earth',
        'NASA GSFC / SDO',
        'https://sdo.gsfc.nasa.gov/assets/img/latest/latest_1024_0193.jpg',
        category='space',
        attribution='Public domain live solar observatory imagery (NASA SDO)',
        tags='space sun solar corona nasa',
    ),
    _entry(
        'pub-sp-soho-lasco-c3',
        'Solar Coronagraph — NASA/ESA SOHO LASCO C3',
        'Solar Orbit',
        'Space',
        'Space / Earth',
        'NASA / ESA SOHO',
        'https://soho.nascom.nasa.gov/data/realtime/c3/1024/latest.jpg',
        category='space',
        attribution='Public domain solar coronagraph imagery (NASA/ESA)',
        tags='space sun cme solar wind soho nasa',
    ),
    _entry(
        'pub-sp-maunakea-cfht',
        'Mauna Kea Summit — CFHT Observatory Dome Skycam',
        'Mauna Kea',
        'United States',
        'Space / Earth',
        'Canada-France-Hawaii Telescope',
        'https://www.cfht.hawaii.edu/images/cfhtdomecam.jpg',
        category='space',
        attribution='Public astronomical observatory dome camera (CFHT)',
        tags='hawaii space astronomy telescope stars summit',
    ),
    _entry(
        'pub-traffic-eu-pt-lisbon-a5-miraflores',
        'Lisbon — A5 Miraflores Motorway Traffic',
        'Lisbon',
        'Portugal',
        'Portugal & Azores',
        'Brisa Autoestradas de Portugal',
        'https://s3.eu-west-1.amazonaws.com/brisa-vvservices-prod-images/CAM_9.png',
        category='traffic',
        attribution='Official public traffic camera — Brisa Concessão Rodoviária',
        tags='traffic highway road Lisbon Portugal',
    ),
    _entry(
        'pub-traffic-eu-pt-lisbon-a5-estadio',
        'Lisbon — A5 Estádio Nacional Traffic',
        'Lisbon',
        'Portugal',
        'Portugal & Azores',
        'Brisa Autoestradas de Portugal',
        'https://s3.eu-west-1.amazonaws.com/brisa-vvservices-prod-images/CAM_10.png',
        category='traffic',
        attribution='Official public traffic camera — Brisa Concessão Rodoviária',
        tags='traffic highway road Lisbon Portugal',
    ),
    _entry(
        'pub-traffic-eu-pt-cascais-a5-carcavelos',
        'Cascais — A5 Carcavelos Toll Plaza Traffic',
        'Cascais',
        'Portugal',
        'Portugal & Azores',
        'Brisa Autoestradas de Portugal',
        'https://s3.eu-west-1.amazonaws.com/brisa-vvservices-prod-images/CAM_12.png',
        category='traffic',
        attribution='Official public traffic camera — Brisa Concessão Rodoviária',
        tags='traffic highway road Cascais Portugal',
    ),
    _entry(
        'pub-traffic-eu-pt-coimbra-a1-norte',
        'Coimbra — A1 Coimbra Norte Motorway Traffic',
        'Coimbra',
        'Portugal',
        'Portugal & Azores',
        'Brisa Autoestradas de Portugal',
        'https://s3.eu-west-1.amazonaws.com/brisa-vvservices-prod-images/CAM_20.png',
        category='traffic',
        attribution='Official public traffic camera — Brisa Concessão Rodoviária',
        tags='traffic highway road Coimbra Portugal',
    ),
    _entry(
        'pub-traffic-eu-pt-braga-a3-oeste',
        'Braga — A3 Braga Oeste (Porto Corridor) Traffic',
        'Braga',
        'Portugal',
        'Portugal & Azores',
        'Brisa Autoestradas de Portugal',
        'https://s3.eu-west-1.amazonaws.com/brisa-vvservices-prod-images/CAM_40.png',
        category='traffic',
        attribution='Official public traffic camera — Brisa Concessão Rodoviária',
        tags='traffic highway road Braga Portugal',
    ),
    _entry(
        'pub-traffic-eu-uk-london-piccadilly',
        'London — Piccadilly Circus Live Traffic Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07450.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='traffic highway road live video mp4 jamcam London United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-london-oxford-st',
        'London — Oxford Street & Orchard Street Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08858.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08858.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='traffic highway road live video mp4 jamcam London United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-london-hyde-park',
        'London — Hyde Park Corner & Park Lane Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08750.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08750.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='traffic highway road live video mp4 jamcam London United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-london-victoria-embankment',
        'London — Victoria Embankment Traffic',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.02500.jpg',
        category='traffic',
        attribution='Official public traffic camera — Transport for London Open Data',
        tags='traffic highway road London United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-london-euston-rd',
        'London — Euston Road & Conway Street Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07387.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.07387.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='traffic highway road live video mp4 jamcam London United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-wales-m4-severn',
        'Newport — M4 Prince of Wales Bridge Traffic',
        'Newport',
        'United Kingdom',
        'Europe',
        'Traffic Wales (Welsh Government)',
        'https://members.traffic.wales/cctvimages/camera58.jpg',
        category='traffic',
        attribution='Official public traffic camera — Traffic Wales',
        tags='traffic highway road Newport United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-uk-wales-cardiff-a470',
        'Cardiff — A470 Coryton Interchange Traffic',
        'Cardiff',
        'United Kingdom',
        'Europe',
        'Traffic Wales (Welsh Government)',
        'https://members.traffic.wales/cctvimages/camera8014.jpg',
        category='traffic',
        attribution='Official public traffic camera — Traffic Wales',
        tags='traffic highway road Cardiff United Kingdom',
    ),
    _entry(
        'pub-traffic-eu-fi-helsinki-pakila',
        'Helsinki — Ring I (Kehä I) Pakila Traffic',
        'Helsinki',
        'Finland',
        'Europe',
        'Fintraffic Digitraffic',
        'https://weathercam.digitraffic.fi/C0151301.jpg',
        category='traffic',
        attribution='Official public traffic camera — Fintraffic Digitraffic CC BY 4.0',
        tags='traffic highway road Helsinki Finland',
    ),
    _entry(
        'pub-traffic-eu-fi-espoo-keha3',
        'Espoo — Highway 1 & Ring III Traffic',
        'Espoo',
        'Finland',
        'Europe',
        'Fintraffic Digitraffic',
        'https://weathercam.digitraffic.fi/C0152600.jpg',
        category='traffic',
        attribution='Official public traffic camera — Fintraffic Digitraffic CC BY 4.0',
        tags='traffic highway road Espoo Finland',
    ),
    _entry(
        'pub-traffic-eu-fi-tampere-vt3',
        'Tampere — Highway 3 Lakalaiva Traffic',
        'Tampere',
        'Finland',
        'Europe',
        'Fintraffic Digitraffic',
        'https://weathercam.digitraffic.fi/C0450701.jpg',
        category='traffic',
        attribution='Official public traffic camera — Fintraffic Digitraffic CC BY 4.0',
        tags='traffic highway road Tampere Finland',
    ),
    _entry(
        'pub-traffic-eu-fi-turku-kt40',
        'Turku — Ring Road 40 Kärsämäki Traffic',
        'Turku',
        'Finland',
        'Europe',
        'Fintraffic Digitraffic',
        'https://weathercam.digitraffic.fi/C0252001.jpg',
        category='traffic',
        attribution='Official public traffic camera — Fintraffic Digitraffic CC BY 4.0',
        tags='traffic highway road Turku Finland',
    ),
    _entry(
        'pub-traffic-eu-is-reykjavik-kambar',
        'Reykjavík — Ring Road 1 Kambar Approach Traffic',
        'Reykjavík',
        'Iceland',
        'Europe',
        'Vegagerðin (Icelandic Road Administration)',
        'https://www.vegagerdin.is/vgdata/vefmyndavelar/kambar_3.jpg',
        category='traffic',
        attribution='Official public traffic camera — Vegagerðin',
        tags='traffic highway road Reykjavík Iceland',
    ),
    _entry(
        'pub-traffic-eu-is-keflavik-reykjanesbraut',
        'Keflavík — Route 41 Reykjanesbraut Highway Traffic',
        'Keflavík',
        'Iceland',
        'Europe',
        'Vegagerðin (Icelandic Road Administration)',
        'https://www.vegagerdin.is/vgdata/vefmyndavelar/strandarheidi_1.jpg',
        category='traffic',
        attribution='Official public traffic camera — Vegagerðin',
        tags='traffic highway road Keflavík Iceland',
    ),
    _entry(
        'pub-traffic-eu-is-hellisheidi-ring1',
        'Hveragerði — Ring Road 1 Hellisheiði Pass Traffic',
        'Hveragerði',
        'Iceland',
        'Europe',
        'Vegagerðin (Icelandic Road Administration)',
        'https://www.vegagerdin.is/vgdata/vefmyndavelar/hellisheidi_1.jpg',
        category='traffic',
        attribution='Official public traffic camera — Vegagerðin',
        tags='traffic highway road Hveragerði Iceland',
    ),
    _entry(
        'pub-traffic-eu-is-akureyri-oxnadalsheidi',
        'Akureyri — Ring Road 1 Öxnadalsheiði Pass Traffic',
        'Akureyri',
        'Iceland',
        'Europe',
        'Vegagerðin (Icelandic Road Administration)',
        'https://www.vegagerdin.is/vgdata/vefmyndavelar/oxnadalsheidi_1.jpg',
        category='traffic',
        attribution='Official public traffic camera — Vegagerðin',
        tags='traffic highway road Akureyri Iceland',
    ),
    _entry(
        'pub-traffic-eu-it-brenner-a22',
        'Brennero — A22 Brenner Pass Border Traffic',
        'Brennero',
        'Italy',
        'Europe',
        'Autostrada del Brennero (A22) / Open Data Hub',
        'https://www.autobrennero.it/WebCamImg/km1.jpg',
        category='traffic',
        attribution='Official public traffic camera — Autostrada del Brennero A22',
        tags='traffic highway road Brennero Italy',
    ),
    _entry(
        'pub-traffic-eu-it-bolzano-a22',
        'Bolzano — A22 Bolzano Nord Motorway Traffic',
        'Bolzano',
        'Italy',
        'Europe',
        'Autostrada del Brennero (A22) / Open Data Hub',
        'https://www.autobrennero.it/WebCamImg/km77.jpg',
        category='traffic',
        attribution='Official public traffic camera — Autostrada del Brennero A22',
        tags='traffic highway road Bolzano Italy',
    ),
    _entry(
        'pub-traffic-eu-it-trento-a22',
        'Trento — A22 Piedicastello Motorway Traffic',
        'Trento',
        'Italy',
        'Europe',
        'Autostrada del Brennero (A22) / Open Data Hub',
        'https://www.autobrennero.it/WebCamImg/km138.jpg',
        category='traffic',
        attribution='Official public traffic camera — Autostrada del Brennero A22',
        tags='traffic highway road Trento Italy',
    ),
    _entry(
        'pub-traffic-eu-it-verona-a22',
        'Verona — A22 Verona Nord Motorway Traffic',
        'Verona',
        'Italy',
        'Europe',
        'Autostrada del Brennero (A22) / Open Data Hub',
        'https://www.autobrennero.it/WebCamImg/km228.jpg',
        category='traffic',
        attribution='Official public traffic camera — Autostrada del Brennero A22',
        tags='traffic highway road Verona Italy',
    ),
    _entry(
        'pub-traffic-eu-es-bilbao-bi637-kukularra',
        'Bilbao — BI-637 Kukularra Interchange Traffic',
        'Bilbao',
        'Spain',
        'Europe',
        'Open Data Euskadi / Bizkaimove',
        'https://www.bizkaimove.com/camaras/cam1.jpg',
        category='traffic',
        attribution='Official public traffic camera — Open Data Euskadi / Diputación Foral de Bizkaia',
        tags='traffic highway road Bilbao Spain',
    ),
    _entry(
        'pub-traffic-eu-es-bilbao-bi637-avanzada',
        'Bilbao — BI-637 La Avanzada Expressway Traffic',
        'Bilbao',
        'Spain',
        'Europe',
        'Open Data Euskadi / Bizkaimove',
        'https://www.bizkaimove.com/camaras/cam3.jpg',
        category='traffic',
        attribution='Official public traffic camera — Open Data Euskadi / Diputación Foral de Bizkaia',
        tags='traffic highway road Bilbao Spain',
    ),
    _entry(
        'pub-traffic-eu-es-getxo-bi637-leioa',
        'Getxo — BI-637 Leioa Tunnel Approach Traffic',
        'Getxo',
        'Spain',
        'Europe',
        'Open Data Euskadi / Bizkaimove',
        'https://www.bizkaimove.com/camaras/cam13.jpg',
        category='traffic',
        attribution='Official public traffic camera — Open Data Euskadi / Diputación Foral de Bizkaia',
        tags='traffic highway road Getxo Spain',
    ),
    _entry(
        'pub-traffic-eu-be-waterloo-r0',
        'Waterloo — Brussels Ring R0 Motorway Traffic',
        'Waterloo',
        'Belgium',
        'Europe',
        'SPW Mobilité Wallonie (Trafiroutes)',
        'https://trafiroutes.wallonie.be/images_uploaded/cameras/560.jpg',
        category='traffic',
        attribution='Official public traffic camera — SPW Wallonie Trafiroutes',
        tags='traffic highway road Waterloo Belgium',
    ),
    _entry(
        'pub-traffic-eu-be-charleroi-r9',
        'Charleroi — R9 Urban Ring Traffic',
        'Charleroi',
        'Belgium',
        'Europe',
        'SPW Mobilité Wallonie (Trafiroutes)',
        'https://trafiroutes.wallonie.be/images_uploaded/cameras/565.jpg',
        category='traffic',
        attribution='Official public traffic camera — SPW Wallonie Trafiroutes',
        tags='traffic highway road Charleroi Belgium',
    ),
    _entry(
        'pub-traffic-eu-be-liege-a3',
        'Liège — A3 / E40 Berloz Motorway Traffic',
        'Liège',
        'Belgium',
        'Europe',
        'SPW Mobilité Wallonie (Trafiroutes)',
        'https://trafiroutes.wallonie.be/images_uploaded/cameras/472.jpg',
        category='traffic',
        attribution='Official public traffic camera — SPW Wallonie Trafiroutes',
        tags='traffic highway road Liège Belgium',
    ),
    _entry(
        'pub-traffic-eu-be-bastogne-a26',
        'Bastogne — A26 / E25 Ardennes Motorway Traffic',
        'Bastogne',
        'Belgium',
        'Europe',
        'SPW Mobilité Wallonie (Trafiroutes)',
        'https://trafiroutes.wallonie.be/images_uploaded/cameras/439.jpg',
        category='traffic',
        attribution='Official public traffic camera — SPW Wallonie Trafiroutes',
        tags='traffic highway road Bastogne Belgium',
    ),
    _entry(
        'pub-traffic-eu-fr-lyon-a7-ternay',
        'Lyon — A7 Ternay South Motorway Traffic',
        'Lyon',
        'France',
        'Europe',
        'DIR Centre-Est (Ministère de la Transition écologique)',
        'https://www.webcams-dir.centre-est.developpement-durable.gouv.fr/streams/last/nce.19.thumbnail.jpg',
        category='traffic',
        attribution='Official public traffic camera — DIR Centre-Est',
        tags='traffic highway road Lyon France',
    ),
    _entry(
        'pub-traffic-eu-fr-valence-n7',
        'Valence — N7 Rhône Valley Traffic',
        'Valence',
        'France',
        'Europe',
        'DIR Centre-Est (Ministère de la Transition écologique)',
        'https://www.webcams-dir.centre-est.developpement-durable.gouv.fr/streams/last/nce.17.thumbnail.jpg',
        category='traffic',
        attribution='Official public traffic camera — DIR Centre-Est',
        tags='traffic highway road Valence France',
    ),
    _entry(
        'pub-traffic-eu-fr-chambery-n201',
        'Chambéry — N201 & A41/A43 Alps Corridor Traffic',
        'Chambéry',
        'France',
        'Europe',
        'DIR Centre-Est (Ministère de la Transition écologique)',
        'https://www.webcams-dir.centre-est.developpement-durable.gouv.fr/streams/last/nce.55.thumbnail.jpg',
        category='traffic',
        attribution='Official public traffic camera — DIR Centre-Est',
        tags='traffic highway road Chambéry France',
    ),
    _entry(
        'pub-traffic-eu-lt-vilnius-a1',
        'Vilnius — A1 Motorway Approach Traffic',
        'Vilnius',
        'Lithuania',
        'Europe',
        'Via Lietuva (Eismoinfo)',
        'https://eismoinfo.lt/eismoinfo-backend/image-provider/camera/last?id=72',
        category='traffic',
        attribution='Official public traffic camera — Via Lietuva Eismoinfo',
        tags='traffic highway road Vilnius Lithuania',
    ),
    _entry(
        'pub-traffic-eu-lt-kaunas-a1',
        'Kaunas — A1 Ninth Fort Interchange Traffic',
        'Kaunas',
        'Lithuania',
        'Europe',
        'Via Lietuva (Eismoinfo)',
        'https://eismoinfo.lt/eismoinfo-backend/image-provider/camera/last?id=154',
        category='traffic',
        attribution='Official public traffic camera — Via Lietuva Eismoinfo',
        tags='traffic highway road Kaunas Lithuania',
    ),
    _entry(
        'pub-traffic-eu-lt-klaipeda-a1',
        'Klaipėda — A1 Baltic Coast Approach Traffic',
        'Klaipėda',
        'Lithuania',
        'Europe',
        'Via Lietuva (Eismoinfo)',
        'https://eismoinfo.lt/eismoinfo-backend/image-provider/camera/last?id=17',
        category='traffic',
        attribution='Official public traffic camera — Via Lietuva Eismoinfo',
        tags='traffic highway road Klaipėda Lithuania',
    ),
    _entry(
        'pub-traffic-eu-lu-luxembourg-a1',
        'Luxembourg City — A1 Motorway Traffic',
        'Luxembourg',
        'Luxembourg',
        'Europe',
        'CITA (Administration des ponts et chaussées)',
        'https://www.cita.lu/info_trafic/cameras/images/cccam_46.jpg',
        category='traffic',
        attribution='Official public traffic camera — CITA Luxembourg',
        tags='traffic highway road Luxembourg Luxembourg',
    ),
    _entry(
        'pub-traffic-eu-lu-luxembourg-a6',
        'Luxembourg — A6 Belgium Corridor Traffic',
        'Luxembourg',
        'Luxembourg',
        'Europe',
        'CITA (Administration des ponts et chaussées)',
        'https://www.cita.lu/info_trafic/cameras/images/cccam_3.jpg',
        category='traffic',
        attribution='Official public traffic camera — CITA Luxembourg',
        tags='traffic highway road Luxembourg Luxembourg',
    ),
    _entry(
        'pub-traffic-eu-no-hammerfest-rv94',
        'Hammerfest — Rv94 Leirvik Arctic Road Traffic',
        'Hammerfest',
        'Norway',
        'Europe',
        'Statens vegvesen',
        'https://kamera.atlas.vegvesen.no/api/images/3001032_1',
        category='traffic',
        attribution='Official public traffic camera — Statens vegvesen',
        tags='traffic highway road Hammerfest Norway',
    ),
    _entry(
        'pub-traffic-am-ca-d4-13',
        'San Francisco — TV322 -- I-280 : US-101',
        'San Francisco',
        'United States',
        'North America',
        'Caltrans District 4',
        'https://wzmedia.dot.ca.gov/D4/N280_at_JCT_101.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d4/cctv/image/tv322i280us101/tv322i280us101.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road San Francisco United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ca-d7-101',
        'Santa Monica — I-10 : (101) Mcclure West',
        'Santa Monica',
        'United States',
        'North America',
        'Caltrans District 7',
        'https://wzmedia.dot.ca.gov/D7/CCTV-101.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d7/cctv/image/i10101mcclurewest/i10101mcclurewest.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road Santa Monica United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ca-d7-97',
        'North Hollywood — SR-170 : (97) Oxnard St',
        'North Hollywood',
        'United States',
        'North America',
        'Caltrans District 7',
        'https://wzmedia.dot.ca.gov/D7/CCTV-097.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d7/cctv/image/sr17097oxnardst/sr17097oxnardst.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road North Hollywood United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ca-d11-8',
        'San Diego — (C008) I-5 : Just South Of I-8',
        'San Diego',
        'United States',
        'North America',
        'Caltrans District 11',
        'https://wzmedia.dot.ca.gov/D11/C008_NB_5_JSO_Rte_8.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d11/cctv/image/c008i5justsouthofi8/c008i5justsouthofi8.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road San Diego United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ca-d11-2',
        'San Diego — (C002) SR-163 : Just South Of I-8',
        'San Diego',
        'United States',
        'North America',
        'Caltrans District 11',
        'https://wzmedia.dot.ca.gov/D11/C002_SB_163_JSO_Rte_8.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d11/cctv/image/c002sr163justsouthofi8/c002sr163justsouthofi8.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road San Diego United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ca-d3-5',
        'Sacramento — Hwy 5 at Seamas',
        'Sacramento',
        'United States',
        'North America',
        'Caltrans District 3',
        'https://wzmedia.dot.ca.gov/D3/5_Seamas_Ave_JNO_SAC5_SB.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d3/cctv/image/hwy5atseamas/hwy5atseamas.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Caltrans)',
        tags='traffic highway road Sacramento United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ia-59675748',
        'Sioux City — SC - I-29 @ MM 145.7 (S of RR Bridge)',
        'Sioux City',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/siouxcity/sctv28lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/sctv28hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Iowa DOT)',
        tags='traffic highway road Sioux City United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-ia-59675191',
        'Iowa City — IC - I-80 @ MM 227.6 (Y Ave)',
        'Iowa City',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/cedarrapids/ictv26lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/ictv26hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Iowa DOT)',
        tags='traffic highway road Iowa City United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-de-ncam154',
        'Wilmington — MD AVE @ I-95 NB EXIT',
        'Wilmington',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/NCAM154.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (DelDOT)',
        tags='traffic highway road Wilmington United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-atx-229',
        'Austin — Ben White Blvd Svrd / Lamar Blvd Svrd',
        'Austin',
        'United States',
        'North America',
        'City of Austin Transportation',
        'https://cctv.austinmobility.io/image/229.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Austin Open Data)',
        tags='traffic highway road Austin United States',
    ),
    _entry(
        'pub-traffic-am-atx-245',
        'Austin — Lamar Blvd / Lamar Square Dr',
        'Austin',
        'United States',
        'North America',
        'City of Austin Transportation',
        'https://cctv.austinmobility.io/image/245.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Austin Open Data)',
        tags='traffic highway road Austin United States',
    ),
    _entry(
        'pub-traffic-am-sea-cmr-0322',
        'Seattle — 24th Ave NW & NW Market St',
        'Seattle',
        'United States',
        'North America',
        'Seattle DOT (SDOT)',
        'https://www.seattle.gov/trafficcams/images/24_NW_Market_EW.jpg',
        category='traffic',
        attribution='Official public traffic camera (Seattle DOT)',
        tags='traffic highway road Seattle United States',
    ),
    _entry(
        'pub-traffic-am-sea-cmr-0325',
        'Seattle — 35th Ave SW & SW Barton St',
        'Seattle',
        'United States',
        'North America',
        'Seattle DOT (SDOT)',
        'https://www.seattle.gov/trafficcams/images/35_SW_Barton_EW.jpg',
        category='traffic',
        attribution='Official public traffic camera (Seattle DOT)',
        tags='traffic highway road Seattle United States',
    ),
    _entry(
        'pub-traffic-am-fl511-4852',
        'Sarasota — US-41 & Bee Ridge Rd',
        'Sarasota',
        'United States',
        'North America',
        'Florida DOT (FL511)',
        'https://fl511.com/map/Cctv/4852',
        category='traffic',
        attribution='Official public traffic camera (Florida DOT / FL511)',
        tags='traffic highway road Sarasota United States',
    ),
    _entry(
        'pub-traffic-am-fl511-4917',
        'Sarasota — US-41 Business & Miami Ave W',
        'Sarasota',
        'United States',
        'North America',
        'Florida DOT (FL511)',
        'https://fl511.com/map/Cctv/4917',
        category='traffic',
        attribution='Official public traffic camera (Florida DOT / FL511)',
        tags='traffic highway road Sarasota United States',
    ),
    _entry(
        'pub-traffic-am-511ga-11148',
        'Atlanta — ATL-0602: SR 13 at Lenox Rd / Cheshire Bridge Rd (Atlanta)',
        'Atlanta',
        'United States',
        'North America',
        'Georgia DOT (511GA)',
        'https://511ga.org/map/Cctv/18558',
        category='traffic',
        attribution='Official public traffic camera (Georgia DOT / 511GA)',
        tags='traffic highway road Atlanta United States',
    ),
    _entry(
        'pub-traffic-am-511ga-11226',
        'Atlanta — ATL-0608: SR 10/Freedom Pkwy at Boulevard (Atlanta)',
        'Atlanta',
        'United States',
        'North America',
        'Georgia DOT (511GA)',
        'https://511ga.org/map/Cctv/18636',
        category='traffic',
        attribution='Official public traffic camera (Georgia DOT / 511GA)',
        tags='traffic highway road Atlanta United States',
    ),
    _entry(
        'pub-traffic-am-nvroads-7297',
        'Las Vegas — I-11 SB & I-15',
        'Las Vegas',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d1wse5.its.nv.gov:443/vegasxcd05/64b1b051-7239-4fff-ae04-57949ef9f13f_lvflirxcd05_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/7297',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Nevada DOT / NVroads)',
        tags='traffic highway road Las Vegas United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-nvroads-7319',
        'Las Vegas — I-15 SB & Symphony Low',
        'Las Vegas',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d1wse5.its.nv.gov:443/vegasxcd05/cebd77fb-f006-4fdd-916b-b6c09d37e2e9_lvflirxcd05_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/7319',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Nevada DOT / NVroads)',
        tags='traffic highway road Las Vegas United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-511la-173',
        'New Orleans — US-90B Eastbank HOV Ramp (Magnolia)',
        'New Orleans',
        'United States',
        'North America',
        'Louisiana DOTD (511LA)',
        'https://ITSStreamingNO.dotd.la.gov/public/nor-cam-072.streams/playlist.m3u8',
        snapshot_url='https://www.511la.org/map/Cctv/196',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Louisiana DOTD / 511LA)',
        tags='traffic highway road New Orleans United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-511la-220',
        'New Orleans — US-90B at Terry Parkway',
        'New Orleans',
        'United States',
        'North America',
        'Louisiana DOTD (511LA)',
        'https://ITSStreamingNO.dotd.la.gov/public/nor-cam-082.streams/playlist.m3u8',
        snapshot_url='https://www.511la.org/map/Cctv/277',
        stream_type='hls',
        category='traffic',
        attribution='Official public traffic camera (Louisiana DOTD / 511LA)',
        tags='traffic highway road New Orleans United States hls live video stream',
    ),
    _entry(
        'pub-traffic-am-511pa-2940',
        'Philadelphia — I-476 & I-76 Valley Forge',
        'Philadelphia',
        'United States',
        'North America',
        'PennDOT (511PA)',
        'https://www.511pa.com/map/Cctv/4989',
        category='traffic',
        attribution='Official public traffic camera (PennDOT / 511PA)',
        tags='traffic highway road Philadelphia United States',
    ),
    _entry(
        'pub-traffic-am-az511-711',
        'Safford — I-10 @Dragoon',
        'Safford',
        'United States',
        'North America',
        'Arizona DOT (AZ511)',
        'https://az511.com/map/Cctv/769',
        category='traffic',
        attribution='Official public traffic camera (Arizona DOT / AZ511)',
        tags='traffic highway road Safford United States',
    ),
    _entry(
        'pub-traffic-am-511on-142',
        'Essex — Highway 401 near Concession Road 10',
        'Essex',
        'Canada',
        'North America',
        'Ontario 511 (MTO)',
        'https://511on.ca/map/Cctv/409',
        category='traffic',
        attribution='Official public traffic camera (Ontario 511 / MTO)',
        tags='traffic highway road Essex Canada',
    ),
    _entry(
        'pub-traffic-am-511on-143',
        'Chatham-Kent — Highway 401 at Tilbury ONRoute',
        'Chatham-Kent',
        'Canada',
        'North America',
        'Ontario 511 (MTO)',
        'https://511on.ca/map/Cctv/412',
        category='traffic',
        attribution='Official public traffic camera (Ontario 511 / MTO)',
        tags='traffic highway road Chatham-Kent Canada',
    ),
    _entry(
        'pub-traffic-am-511ab-203',
        'Calgary — Memorial Drive / Edmonton Trail NE',
        'Calgary',
        'Canada',
        'North America',
        'Alberta 511',
        'https://511.alberta.ca/map/Cctv/428',
        category='traffic',
        attribution='Official public traffic camera (Alberta 511)',
        tags='traffic highway road Calgary Canada',
    ),
    _entry(
        'pub-traffic-am-bc-275',
        'Vancouver — Port Mann Bridge - E',
        'Vancouver',
        'Canada',
        'North America',
        'DriveBC (BC Ministry of Transportation)',
        'https://www.drivebc.ca/images/275.jpg',
        category='traffic',
        attribution='Official public traffic camera (DriveBC)',
        tags='traffic highway road Vancouver Canada',
    ),
    _entry(
        'pub-traffic-am-bc-251',
        'Southern Interior — Pennask Summit - W',
        'Southern Interior',
        'Canada',
        'North America',
        'DriveBC (BC Ministry of Transportation)',
        'https://www.drivebc.ca/images/251.jpg',
        category='traffic',
        attribution='Official public traffic camera (DriveBC)',
        tags='traffic highway road Southern Interior Canada',
    ),
    _entry(
        'pub-traffic-am-bc-149',
        'Southern Interior — WR Bennett Bridge 07',
        'Southern Interior',
        'Canada',
        'North America',
        'DriveBC (BC Ministry of Transportation)',
        'https://www.drivebc.ca/images/149.jpg',
        category='traffic',
        attribution='Official public traffic camera (DriveBC)',
        tags='traffic highway road Southern Interior Canada',
    ),
    _entry(
        'pub-traffic-am-yyc-loc0',
        'Calgary — Glenmore Trail / Macleod Trail S',
        'Calgary',
        'Canada',
        'North America',
        'City of Calgary Open Data',
        'https://trafficcam.calgary.ca/loc0.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Calgary Open Data)',
        tags='traffic highway road Calgary Canada',
    ),
    _entry(
        'pub-traffic-am-yyc-loc101',
        'Calgary — Macleod Trail S / 162 Avenue SE (West intersection)',
        'Calgary',
        'Canada',
        'North America',
        'City of Calgary Open Data',
        'https://trafficcam.calgary.ca/loc101.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Calgary Open Data)',
        tags='traffic highway road Calgary Canada',
    ),
    _entry(
        'pub-traffic-am-yyz-8001',
        'Toronto — York St & Bremner Blvd / Raptors Way',
        'Toronto',
        'Canada',
        'North America',
        'City of Toronto Open Data',
        'https://opendata.toronto.ca/transportation/tmc/rescucameraimages/CameraImages/loc8001.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Toronto Open Data)',
        tags='traffic highway road Toronto Canada',
    ),
    _entry(
        'pub-traffic-am-yyz-8004',
        'Toronto — University Ave & Front St W / York St',
        'Toronto',
        'Canada',
        'North America',
        'City of Toronto Open Data',
        'https://opendata.toronto.ca/transportation/tmc/rescucameraimages/CameraImages/loc8004.jpg',
        category='traffic',
        attribution='Official public traffic camera (City of Toronto Open Data)',
        tags='traffic highway road Toronto Canada',
    ),
    _entry(
        'pub-traffic-am-br-sp-dutra-230',
        'São Paulo — Via Dutra BR-116 KM 230',
        'São Paulo',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://dlziwpy8wmigq.cloudfront.net/out/v1/e664a9b9ae1d4de38ac33c70857a1371/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km230sp.png',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road São Paulo Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-am-br-gru-dutra-210',
        'Guarulhos — Via Dutra BR-116 KM 210',
        'Guarulhos',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://dlziwpy8wmigq.cloudfront.net/out/v1/3cda6b49f31b4e129cb917f78bf36c26/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km210sp.png',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road Guarulhos Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-am-br-sjc-dutra-156',
        'São José dos Campos — Via Dutra BR-116 KM 156',
        'São José dos Campos',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://dlziwpy8wmigq.cloudfront.net/out/v1/0fc685c0aa5c468687bbd6c0f751edd6/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km156sp.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road São José dos Campos Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-am-br-rj-dutra-224',
        'Paracambi (Rio Metro) — Via Dutra BR-116 KM 224',
        'Rio de Janeiro',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://dlziwpy8wmigq.cloudfront.net/out/v1/4e01de7aff184385a6a4cff8524c742f/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km224rj.png',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road Rio de Janeiro Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-am-br-rj-dutra-315',
        'Itatiaia — Via Dutra BR-116 KM 315',
        'Itatiaia',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://d3b8201cy0qzzb.cloudfront.net/out/v1/12d7e2e551894165a5e2d08fc2b58b20/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km315rj.png',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road Itatiaia Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-am-br-tau-dutra-100',
        'Taubaté — Via Dutra BR-116 KM 100',
        'Taubaté',
        'Brazil',
        'South America',
        'Motiva Rodovias (CCR RioSP)',
        'https://dlziwpy8wmigq.cloudfront.net/out/v1/e324b6a41320417c9e63b06835fd3a5f/CMAF_HLS/index.m3u8',
        snapshot_url='https://rodovias.motiva.com.br/content/dam/conteudo-multicanal/rodovias/conteudo/pt/cameras/riosp/images/br116km100sp.png',
        stream_type='hls',
        category='traffic',
        attribution='Official public highway traffic camera (Motiva Rodovias / CCR RioSP)',
        tags='traffic highway road Taubaté Brazil hls live video stream',
    ),
    _entry(
        'pub-traffic-apac-hk-cross-harbour-tunnel',
        'Hong Kong — Cross-Harbour Tunnel (Wan Chai)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H207F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-hk-connaught-central',
        'Hong Kong — Connaught Road Central (Exchange Square)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H106F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-hk-shun-tak-central',
        'Hong Kong — Connaught Road Central (Shun Tak Centre)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H110F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-hk-gloucester-wanchai',
        'Hong Kong — Gloucester Road (Wan Chai Interchange)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H215F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-hk-causeway-bay',
        'Hong Kong — Causeway Road (Victoria Park)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H305F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-hk-island-eastern-corridor',
        'Hong Kong — Island Eastern Corridor (Quarry Bay)',
        'Hong Kong',
        'Hong Kong',
        'Asia',
        'Hong Kong Transport Department',
        'https://tdcctv.data.one.gov.hk/H803F.JPG',
        category='traffic',
        attribution='Official public traffic camera — Transport Department, HKSAR Government',
        tags='traffic highway road Hong Kong Hong Kong',
    ),
    _entry(
        'pub-traffic-apac-jp-niigata-nishi-ic',
        'Niigata — National Route 116 Niigata-Nishi IC',
        'Niigata',
        'Japan',
        'Asia',
        'MLIT Niigata National Highway Office / Niigata Prefecture',
        'https://www.live-cam.pref.niigata.jp/camera/pc/721401.jpg',
        category='traffic',
        attribution='Official public traffic camera — MLIT Hokuriku / Niigata Prefecture',
        tags='traffic highway road Niigata Japan',
    ),
    _entry(
        'pub-traffic-apac-jp-yuzawa-route17-ic',
        'Yuzawa — National Route 17 Yuzawa IC Entrance',
        'Yuzawa',
        'Japan',
        'Asia',
        'MLIT Nagaoka National Highway Office / Niigata Prefecture',
        'https://www.live-cam.pref.niigata.jp/camera/pc/932008.jpg',
        category='traffic',
        attribution='Official public traffic camera — MLIT Hokuriku / Niigata Prefecture',
        tags='traffic highway road Yuzawa Japan',
    ),
    _entry(
        'pub-traffic-apac-jp-kanetsu-yuzawa',
        'Yuzawa — Kan-Etsu Expressway Traffic',
        'Yuzawa',
        'Japan',
        'Asia',
        'Niigata Prefecture / NEXCO East',
        'https://www.live-cam.pref.niigata.jp/camera/pc/cam_kanetu_yuzawabashi.jpg',
        category='traffic',
        attribution='Official public traffic camera — Niigata Prefectural Government',
        tags='traffic highway road Yuzawa Japan',
    ),
    _entry(
        'pub-traffic-apac-jp-joetsu-route253',
        'Joetsu — National Route 253 Hondo Traffic',
        'Joetsu',
        'Japan',
        'Asia',
        'Niigata Prefecture Civil Engineering Department',
        'https://www.live-cam.pref.niigata.jp/camera/pc/hondou.jpg',
        category='traffic',
        attribution='Official public traffic camera — Niigata Prefectural Government',
        tags='traffic highway road Joetsu Japan',
    ),
    _entry(
        'pub-traffic-apac-jp-nagaoka-route351',
        'Nagaoka — National Route 351 Kitanigoro Traffic',
        'Nagaoka',
        'Japan',
        'Asia',
        'Niigata Prefecture Civil Engineering Department',
        'https://www.live-cam.pref.niigata.jp/camera/pc/kitanigoro.jpg',
        category='traffic',
        attribution='Official public traffic camera — Niigata Prefectural Government',
        tags='traffic highway road Nagaoka Japan',
    ),
    _entry(
        'pub-traffic-apac-au-sydney-harbour-bridge',
        'Sydney — Sydney Harbour Bridge (South)',
        'Sydney',
        'Australia',
        'Oceania',
        'Transport for NSW (Live Traffic NSW)',
        'https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/sydney_harbour_bridge_south.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Transport for NSW',
        tags='traffic highway road Sydney Australia',
    ),
    _entry(
        'pub-traffic-apac-au-sydney-cahill-expy',
        'Sydney — Cahill Expressway Traffic',
        'Sydney',
        'Australia',
        'Oceania',
        'Transport for NSW (Live Traffic NSW)',
        'https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/cahill_expressway_sydney_.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Transport for NSW',
        tags='traffic highway road Sydney Australia',
    ),
    _entry(
        'pub-traffic-apac-au-sydney-anzac-bridge',
        'Sydney — Anzac Bridge (Eastbound)',
        'Sydney',
        'Australia',
        'Oceania',
        'Transport for NSW (Live Traffic NSW)',
        'https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/anzac_bridge_eastbound.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Transport for NSW',
        tags='traffic highway road Sydney Australia',
    ),
    _entry(
        'pub-traffic-apac-au-sydney-warringah-fwy',
        'Sydney — Warringah Freeway (North Sydney)',
        'Sydney',
        'Australia',
        'Oceania',
        'Transport for NSW (Live Traffic NSW)',
        'https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/warringah_freeway_north_sydney.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Transport for NSW',
        tags='traffic highway road Sydney Australia',
    ),
    _entry(
        'pub-traffic-apac-au-wollongong-princes-hwy',
        'Wollongong — Princes Highway Traffic',
        'Wollongong',
        'Australia',
        'Oceania',
        'Transport for NSW (Live Traffic NSW)',
        'https://webcams.transport.nsw.gov.au/livetraffic-webcams/cameras/princes_highway_wollongong.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Transport for NSW',
        tags='traffic highway road Wollongong Australia',
    ),
    _entry(
        'pub-traffic-apac-au-brisbane-centenary-bridge',
        'Brisbane — Centenary Highway Bridge (Brisbane River)',
        'Brisbane',
        'Australia',
        'Oceania',
        'Queensland TMR (QLDTraffic)',
        'https://cameras.qldtraffic.qld.gov.au/Metropolitan/MRMETRO-1226.jpg',
        category='traffic',
        attribution='Official public traffic camera — Queensland Department of Transport and Main Roads',
        tags='traffic highway road Brisbane Australia',
    ),
    _entry(
        'pub-traffic-apac-au-gold-coast-m1-robina',
        'Gold Coast — Pacific Motorway M1 (Robina)',
        'Gold Coast',
        'Australia',
        'Oceania',
        'Queensland TMR (QLDTraffic)',
        'https://cameras.qldtraffic.qld.gov.au/Gold_Coast/Robina_Parkway_EXIT_82_Pacific_Motorway_NORTH.jpg',
        category='traffic',
        attribution='Official public traffic camera — Queensland Department of Transport and Main Roads',
        tags='traffic highway road Gold Coast Australia',
    ),
    _entry(
        'pub-traffic-apac-au-brisbane-houghton-bridge',
        'Brisbane — Houghton Highway Bridge (Brighton)',
        'Brisbane',
        'Australia',
        'Oceania',
        'Queensland TMR (QLDTraffic)',
        'https://cameras.qldtraffic.qld.gov.au/Metropolitan/TSD-42738-Brighton_Houghton_Hwy_Sth.jpg',
        category='traffic',
        attribution='Official public traffic camera — Queensland Department of Transport and Main Roads',
        tags='traffic highway road Brisbane Australia',
    ),
    _entry(
        'pub-traffic-apac-au-hobart-tasman-bridge',
        'Hobart — Tasman Bridge Traffic',
        'Hobart',
        'Australia',
        'Oceania',
        'Transport Tasmania (Department of State Growth)',
        'https://www.transport.tas.gov.au/__traffic_updates/204_Tasman_Bridge.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Tasmanian Government',
        tags='traffic highway road Hobart Australia',
    ),
    _entry(
        'pub-traffic-apac-au-hobart-railway-roundabout',
        'Hobart — Railway Roundabout Traffic',
        'Hobart',
        'Australia',
        'Oceania',
        'Transport Tasmania (Department of State Growth)',
        'https://www.transport.tas.gov.au/__traffic_updates/122_ABC_Roundabout.jpeg',
        category='traffic',
        attribution='Official public traffic camera — Tasmanian Government',
        tags='traffic highway road Hobart Australia',
    ),
    _entry(
        'pub-traffic-apac-nz-auckland-sh1-onewa',
        'Auckland — SH1 Northern Motorway (Onewa Rd)',
        'Auckland',
        'New Zealand',
        'Oceania',
        'Waka Kotahi NZ Transport Agency',
        'https://www.trafficnz.info/camera/50.jpg',
        category='traffic',
        attribution='Official public traffic camera — Waka Kotahi NZTA',
        tags='traffic highway road Auckland New Zealand',
    ),
    _entry(
        'pub-traffic-apac-nz-wellington-sh1-ngauranga',
        'Wellington — SH1 Ngauranga Gorge Traffic',
        'Wellington',
        'New Zealand',
        'Oceania',
        'Waka Kotahi NZ Transport Agency',
        'https://www.trafficnz.info/camera/228.jpg',
        category='traffic',
        attribution='Official public traffic camera — Waka Kotahi NZTA',
        tags='traffic highway road Wellington New Zealand',
    ),
    _entry(
        'pub-traffic-apac-nz-christchurch-sh1-russley',
        'Christchurch — SH1 Memorial Ave Overbridge',
        'Christchurch',
        'New Zealand',
        'Oceania',
        'Waka Kotahi NZ Transport Agency',
        'https://www.trafficnz.info/camera/709.jpg',
        category='traffic',
        attribution='Official public traffic camera — Waka Kotahi NZTA',
        tags='traffic highway road Christchurch New Zealand',
    ),
    _entry(
        'pub-traffic-apac-nz-queenstown-sh6a',
        'Queenstown — SH6A Stanley Street Traffic',
        'Queenstown',
        'New Zealand',
        'Oceania',
        'Waka Kotahi NZ Transport Agency',
        'https://www.trafficnz.info/camera/621.jpg',
        category='traffic',
        attribution='Official public traffic camera — Waka Kotahi NZTA',
        tags='traffic highway road Queenstown New Zealand',
    ),
    _entry(
        'pub-traffic-apac-za-capetown-n2',
        'Cape Town — N2 Highway Traffic (201B)',
        'Cape Town',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Western Cape',
        'https://www.i-traffic.co.za/map/Cctv/1--4',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Cape Town South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-capetown-m5',
        'Cape Town — M5 Highway Traffic (504)',
        'Cape Town',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Western Cape',
        'https://www.i-traffic.co.za/map/Cctv/100--4',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Cape Town South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-capetown-r300',
        'Cape Town — R300 Ring Road Traffic (306E)',
        'Cape Town',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Western Cape',
        'https://www.i-traffic.co.za/map/Cctv/10--4',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Cape Town South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-johannesburg-n1',
        'Johannesburg — N1 Highway Traffic (042)',
        'Johannesburg',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Gauteng',
        'https://www.i-traffic.co.za/map/Cctv/119--2',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Johannesburg South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-johannesburg-n12',
        'Johannesburg — N12 Highway Traffic (711)',
        'Johannesburg',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Gauteng',
        'https://www.i-traffic.co.za/map/Cctv/1010--2',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Johannesburg South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-pretoria-n1',
        'Pretoria — N1 Highway Traffic (212)',
        'Pretoria',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Gauteng',
        'https://www.i-traffic.co.za/map/Cctv/102--2',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Pretoria South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-durban-n2-401',
        'Durban — N2 Highway Traffic (401)',
        'Durban',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC KwaZulu-Natal',
        'https://www.i-traffic.co.za/map/Cctv/1--3',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Durban South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-durban-n2-036',
        'Durban — N2 North Highway Traffic (036)',
        'Durban',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC KwaZulu-Natal',
        'https://www.i-traffic.co.za/map/Cctv/100--3',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Durban South Africa',
    ),
    _entry(
        'pub-traffic-apac-za-gqeberha-n2',
        'Gqeberha — N2 Eastbound Traffic (1101A)',
        'Gqeberha',
        'South Africa',
        'Africa & Middle East',
        'SANRAL i-TRAFFIC Eastern Cape',
        'https://www.i-traffic.co.za/map/Cctv/1--14',
        category='traffic',
        attribution='Official public traffic camera — SANRAL i-TRAFFIC',
        tags='traffic highway road Gqeberha South Africa',
    ),
    _entry(
        'pub-na-la-i5-hls',
        'Los Angeles — I-5 Zoo Drive Live Stream',
        'Los Angeles',
        'United States',
        'North America',
        'Caltrans District 7',
        'https://wzmedia.dot.ca.gov/D7/CCTV-31.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d7/cctv/image/i531zoodrive/i531zoodrive.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Public live HLS traffic stream (Caltrans D7 Open Data)',
        tags='california la griffith park hls live video traffic',
    ),
    _entry(
        'pub-na-seattle-i90',
        'Seattle — I-90 & Downtown Approach',
        'Seattle',
        'United States',
        'North America',
        'WSDOT (Washington State DOT)',
        'https://images.wsdot.wa.gov/nw/090vc00202.jpg',
        category='traffic',
        attribution='Public open-data traffic camera (WSDOT)',
        tags='washington state pacific northwest traffic',
    ),
    _entry(
        'pub-na-seattle-ferry',
        'Bainbridge Island — Puget Sound Ferry Terminal',
        'Bainbridge Island',
        'United States',
        'North America',
        'WSDOT Ferries',
        'https://images.wsdot.wa.gov/wsf/Bainbridge/Bainbridge.jpg',
        category='traffic',
        attribution='Public ferry terminal camera (WSDOT)',
        tags='seattle washington puget sound ferry traffic',
    ),
    _entry(
        'pub-eu-rovaniemi-arctic',
        'Rovaniemi — Lapland Arctic Highway Traffic',
        'Rovaniemi',
        'Finland',
        'Antarctica & Arctic',
        'Fintraffic Digitraffic',
        'https://weathercam.digitraffic.fi/C1450201.jpg',
        category='traffic',
        attribution='Public open-data weathercam (Fintraffic CC BY 4.0)',
        tags='finland lapland arctic circle nordic traffic',
    ),
    # --- Verified Curated Live Video Streams (HLS & Live MP4) ---
    # --- Portugal 1080p Coastal HLS Live Streams (MEO Beachcam — 24 live-verified feeds) ---
    _entry(
        'pub-live-pt-beachcam-carcavelos',
        'Carcavelos / Lisbon — Beachcam Live (HLS)',
        'Carcavelos',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/carcavelos/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa cascais carcavelos beach praia surf atlantic hls live video',
        latitude=38.6786,
        longitude=-9.3358,
    ),
    _entry(
        'pub-live-pt-beachcam-tamariz',
        'Estoril / Cascais — Praia do Tamariz Live (HLS)',
        'Estoril',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/tamariz/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa cascais estoril tamariz beach praia surf atlantic hls live video',
        latitude=38.7031,
        longitude=-9.4027,
    ),
    _entry(
        'pub-live-pt-beachcam-parede',
        'Parede / Cascais — Beachcam Live (HLS)',
        'Parede',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/parede/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa cascais parede beach praia atlantic hls live video',
        latitude=38.6870,
        longitude=-9.3547,
    ),
    _entry(
        'pub-live-pt-beachcam-praiagrande',
        'Praia Grande / Sintra — Beachcam Live (HLS)',
        'Sintra',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/praiagrande/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa sintra praia grande beach surf atlantic hls live video',
        latitude=38.8139,
        longitude=-9.4765,
    ),
    _entry(
        'pub-live-pt-beachcam-santacruz',
        'Santa Cruz / Torres Vedras — Beachcam Live (HLS)',
        'Torres Vedras',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/santacruz/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa oeste torres vedras santa cruz beach praia surf atlantic hls live video',
        latitude=39.1337,
        longitude=-9.3834,
    ),
    _entry(
        'pub-live-pt-beachcam-fontedatelha',
        'Fonte da Telha / Almada — Beachcam Live (HLS)',
        'Almada',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/fontedatelha/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa almada caparica fonte da telha beach praia surf atlantic hls live video',
        latitude=38.5714,
        longitude=-9.1967,
    ),
    _entry(
        'pub-live-pt-beachcam-sesimbra',
        'Sesimbra — Bay & Beach Live (HLS)',
        'Sesimbra',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/sesimbra/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal lisbon lisboa setubal sesimbra arrabida beach praia atlantic hls live video',
        latitude=38.4437,
        longitude=-9.1014,
    ),
    _entry(
        'pub-live-pt-beachcam-carvalhal',
        'Carvalhal / Comporta — Beachcam Live (HLS)',
        'Comporta',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/carvalhal/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal alentejo comporta carvalhal beach praia surf atlantic hls live video',
        latitude=38.3106,
        longitude=-8.7988,
    ),
    _entry(
        'pub-live-pt-beachcam-saotorpes',
        'São Torpes / Sines — Beachcam Live (HLS)',
        'Sines',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/saotorpes/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal alentejo sines sao torpes beach praia surf atlantic hls live video',
        latitude=37.9182,
        longitude=-8.7988,
    ),
    _entry(
        'pub-live-pt-beachcam-arrifana',
        'Arrifana / Aljezur — Costa Vicentina Live (HLS)',
        'Aljezur',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/arrifana/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve aljezur arrifana costa vicentina beach praia surf atlantic hls live video',
        latitude=37.2932,
        longitude=-8.8666,
    ),
    _entry(
        'pub-live-pt-beachcam-cordoama',
        'Cordoama / Vila do Bispo — Algarve Live (HLS)',
        'Vila do Bispo',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/cordoama/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve sagres vila do bispo cordoama costa vicentina beach praia surf atlantic hls live video',
        latitude=37.1120,
        longitude=-8.9380,
    ),
    _entry(
        'pub-live-pt-beachcam-meiapraia',
        'Meia Praia / Lagos — Algarve Live (HLS)',
        'Lagos',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/meiapraia/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve lagos meia praia beach surf atlantic hls live video',
        latitude=37.1103,
        longitude=-8.6540,
    ),
    _entry(
        'pub-live-pt-beachcam-alvor',
        'Alvor / Portimão — Algarve Live (HLS)',
        'Portimão',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/alvor/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve portimao alvor beach praia atlantic hls live video',
        latitude=37.1228,
        longitude=-8.5947,
    ),
    _entry(
        'pub-live-pt-beachcam-praiadarocha',
        'Praia da Rocha / Portimão — Algarve Live (HLS)',
        'Portimão',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/praiadarocha/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve portimao praia da rocha beach surf atlantic hls live video',
        latitude=37.1168,
        longitude=-8.5364,
    ),
    _entry(
        'pub-live-pt-beachcam-ferragudo',
        'Ferragudo / Lagoa — Algarve Live (HLS)',
        'Lagoa',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/ferragudo/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve lagoa portimao ferragudo beach praia atlantic hls live video',
        latitude=37.1190,
        longitude=-8.5230,
    ),
    _entry(
        'pub-live-pt-beachcam-carvoeiro',
        'Carvoeiro / Lagoa — Algarve Cliffs Live (HLS)',
        'Lagoa',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/carvoeiro/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve lagoa carvoeiro beach praia cliffs atlantic hls live video',
        latitude=37.0970,
        longitude=-8.4713,
    ),
    _entry(
        'pub-live-pt-beachcam-armacaodepera',
        'Armação de Pêra — Algarve Live (HLS)',
        'Armação de Pêra',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/armacaodepera/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve silves armacao de pera beach praia atlantic hls live video',
        latitude=37.1011,
        longitude=-8.3607,
    ),
    _entry(
        'pub-live-pt-beachcam-vilamoura',
        'Vilamoura / Algarve — Beach & Marina Live (HLS)',
        'Vilamoura',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/vilamoura/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal algarve loule quarteira vilamoura marina beach praia atlantic hls live video',
        latitude=37.0748,
        longitude=-8.1225,
    ),
    _entry(
        'pub-live-pt-beachcam-figueiradafoz',
        'Figueira da Foz — Beachcam Live (HLS)',
        'Figueira da Foz',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/figueiradafoz/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal centro coimbra figueira da foz cabedelo beach praia surf atlantic hls live video',
        latitude=40.1489,
        longitude=-8.8678,
    ),
    _entry(
        'pub-live-pt-beachcam-torreira',
        'Torreira / Aveiro — Beachcam Live (HLS)',
        'Aveiro',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/torreira/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal aveiro torreira ria beach praia surf atlantic hls live video',
        latitude=40.7610,
        longitude=-8.7131,
    ),
    _entry(
        'pub-live-pt-beachcam-furadouro',
        'Furadouro / Ovar — Beachcam Live (HLS)',
        'Ovar',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/furadouro/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal aveiro ovar furadouro porto beach praia surf atlantic hls live video',
        latitude=40.8744,
        longitude=-8.6754,
    ),
    _entry(
        'pub-live-pt-beachcam-esmoriz',
        'Esmoriz / Aveiro — Beachcam Live (HLS)',
        'Aveiro',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/esmoriz/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal aveiro ovar esmoriz porto beach praia surf atlantic hls live video',
        latitude=40.9557,
        longitude=-8.6537,
    ),
    _entry(
        'pub-live-pt-beachcam-espinho',
        'Espinho / Porto — Beachcam Live (HLS)',
        'Espinho',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/espinho/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal porto oporto aveiro espinho beach praia surf atlantic hls live video',
        latitude=41.0079,
        longitude=-8.6462,
    ),
    _entry(
        'pub-live-pt-beachcam-matosinhos',
        'Matosinhos / Porto — Beachcam Live (HLS)',
        'Matosinhos',
        'Portugal',
        'Portugal & Azores',
        'MEO Beachcam',
        'https://video-auth1.iol.pt/beachcam/matosinhos/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live 1080p coastal HLS stream (MEO Beachcam)',
        tags='portugal porto oporto matosinhos beach praia surf atlantic hls live video',
        latitude=41.1740,
        longitude=-8.6914,
    ),
    # --- Global Non-UK/US Live HLS Streams (Spain, Austria, Italy, Japan, Space) ---
    _entry(
        'pub-live-eu-es-catalonia-3cat',
        '3Cat Càmeres del Temps — Catalonia Live',
        'Barcelona',
        'Spain',
        'Europe',
        '3Cat / TV3 Catalonia',
        'https://directes-tv-int.3catdirectes.cat/live-content/beauties-hls/master.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live weather & scenic HLS stream (3Cat Catalonia)',
        tags='spain espana espanha catalonia catalunya barcelona weather sky hls live video',
        latitude=41.3851,
        longitude=2.1734,
    ),
    _entry(
        'pub-live-eu-at-schladming-dachstein',
        'Schladming-Dachstein — Austrian Alps Live',
        'Schladming',
        'Austria',
        'Europe',
        'Schladming-Dachstein',
        'https://m317.video-stream-hosting.de/gzSoftware-live/_definst_/smil:livestream.smil/playlist.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live alpine HLS stream (Schladming-Dachstein)',
        tags='austria osterreich styria schladming dachstein alps mountain ski hls live video',
        latitude=47.3926,
        longitude=13.6869,
    ),
    _entry(
        'pub-live-eu-it-south-tyrol-dolomites',
        'South Tyrol / Alto Adige — Dolomites Live',
        'Bolzano',
        'Italy',
        'Europe',
        'Peer.tv South Tyrol',
        'https://iptv.peer.biz/live/peertv-en.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live Dolomites & South Tyrol HLS stream (Peer.tv)',
        tags='italy italia bolzano bozen south tyrol alto adige dolomites alps hls live video',
        latitude=46.4983,
        longitude=11.3548,
    ),
    _entry(
        'pub-live-as-jp-weathernews-live',
        'Japan — Weathernews Live Weather & Sky Cams',
        'Tokyo',
        'Japan',
        'Asia',
        'Weathernews Japan',
        'https://rch01e-alive-hls.akamaized.net/38fb45b25cdb05a1/out/v1/4e907bfabc684a1dae10df8431a84d21/index.m3u8',
        stream_type='hls',
        category='scenic',
        attribution='Official public live weather & sky camera HLS stream (Weathernews Japan)',
        tags='japan japao nippon tokyo weather sky asia hls live video',
        latitude=35.6762,
        longitude=139.6503,
    ),
    _entry(
        'pub-live-space-iss-earth-live',
        'Earth from ISS — Space Live (4K/1080p HLS)',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'ISS Space Live',
        'https://linear-1224.frequency.stream/dist/lg-uk/1224/hls/master/playlist.m3u8',
        snapshot_url='https://cdn.star.nesdis.noaa.gov/GOES16/ABI/FD/GEOCOLOR/678x678.jpg',
        stream_type='hls',
        category='space',
        attribution='Official public live Earth from ISS space HLS stream',
        tags='space earth iss orbit planet nasa 4k 1080p hls live video',
        latitude=None,
        longitude=None,
    ),
    _entry(
        'pub-live-space-nasa-tv-public',
        'NASA TV Public — Live Space & Mission Control (HLS)',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NASA Public Media',
        'https://ntv1.akamaized.net/hls/live/2014075/NASA-NTV1-HLS/master.m3u8',
        snapshot_url='https://cdn.star.nesdis.noaa.gov/GOES16/ABI/FD/GEOCOLOR/678x678.jpg',
        stream_type='hls',
        category='space',
        attribution='Official public live space broadcast (NASA TV HLS)',
        tags='space earth orbit nasa iss mission control hls live video',
    ),
    _entry(
        'pub-live-space-nasa-tv-media',
        'NASA TV Media — Live Launches & Earth Views (HLS)',
        'Earth Orbit',
        'Space',
        'Space / Earth',
        'NASA Public Media',
        'https://ntv2.akamaized.net/hls/live/2013923/NASA-NTV2-HLS/master.m3u8',
        snapshot_url='https://cdn.star.nesdis.noaa.gov/GOES18/ABI/FD/GEOCOLOR/678x678.jpg',
        stream_type='hls',
        category='space',
        attribution='Official public live space broadcast (NASA TV Media HLS)',
        tags='space earth orbit nasa iss launch hls live video',
    ),
    _entry(
        'pub-live-eu-uk-london-tower-bridge',
        'London — Tower Bridge Approach Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.03500.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.03500.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england tower bridge thames jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-westminster-bridge',
        'London — Westminster Bridge Rd & Baylis Rd Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.06510.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.06510.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england westminster bridge jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-waterloo',
        'London — Waterloo Rd & Westminster Bridge Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.04244.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.04244.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england waterloo westminster jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-trafalgar-greenwich',
        'London — Trafalgar Rd & Greenwich Park Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.03105.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.03105.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england greenwich trafalgar jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-victoria',
        'London — Victoria Street & Wilton Rd Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.06511.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.06511.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england victoria westminster jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-marble-arch',
        'London — Marble Arch Live Traffic Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08850.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.08850.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england marble arch hyde park jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-camden',
        'London — Camden High Street Live Traffic Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.09551.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.09551.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england camden high street jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-eu-uk-london-blackfriars',
        'London — Blackfriars Road & St George Live Video',
        'London',
        'United Kingdom',
        'Europe',
        'Transport for London (TfL)',
        'https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.04245.mp4',
        snapshot_url='https://s3-eu-west-1.amazonaws.com/jamcams.tfl.gov.uk/00001.04245.jpg',
        stream_type='video',
        category='traffic',
        attribution='Official public live traffic video — Transport for London Open Data',
        tags='london uk england blackfriars southwark jamcam live video mp4 traffic',
    ),
    _entry(
        'pub-live-na-ca-d1-52',
        'Eureka — US-101 5th & R Street (Live HLS)',
        'Eureka',
        'United States',
        'North America',
        'Caltrans (D1)',
        'https://wzmedia.dot.ca.gov/D1/eureka_5th_r_320x240.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d1/cctv/image/us101eureka5thrstreetlookingnorthc034/us101eureka5thrstreetlookingnorthc034.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D1)',
        tags='california usa eureka humboldt us101 d1 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d1-88',
        'Eureka — US-101 14th Street Northbound (Live HLS)',
        'Eureka',
        'United States',
        'North America',
        'Caltrans (D1)',
        'https://wzmedia.dot.ca.gov/D1/eureka_14th_320x240.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d1/cctv/image/us101eureka14thlookingnorthc039/us101eureka14thlookingnorthc039.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D1)',
        tags='california usa eureka humboldt us101 d1 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d3-1',
        'Sacramento — I-5 at Pocket Road (Live HLS)',
        'Sacramento',
        'United States',
        'North America',
        'Caltrans (D3)',
        'https://wzmedia.dot.ca.gov/D3/5_Pocket_Rd_OC_SAC5_SB.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d3/cctv/image/hwy5atpocket/hwy5atpocket.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D3)',
        tags='california usa sacramento i5 d3 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d3-2',
        'Sacramento — I-5 at Florin Road (Live HLS)',
        'Sacramento',
        'United States',
        'North America',
        'Caltrans (D3)',
        'https://wzmedia.dot.ca.gov/D3/5_Florin_Rd_SAC5_MD.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d3/cctv/image/hwy5atflorin/hwy5atflorin.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D3)',
        tags='california usa sacramento i5 d3 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d4-3',
        'Antioch — SR-4 at Lone Tree Way (Live HLS)',
        'Antioch',
        'United States',
        'North America',
        'Caltrans (D4)',
        'https://wzmedia.dot.ca.gov/D4/W4_at_Lone_Tree_Way.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d4/cctv/image/tv224sr4lonetreeway/tv224sr4lonetreeway.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D4)',
        tags='california usa san francisco bay area contra costa sr4 d4 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d4-5',
        'Walnut Creek — I-680 at North Main St (Live HLS)',
        'Walnut Creek',
        'United States',
        'North America',
        'Caltrans (D4)',
        'https://wzmedia.dot.ca.gov/D4/S680_at_N_Main_St.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d4/cctv/image/tv216i680northmainstreet/tv216i680northmainstreet.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D4)',
        tags='california usa san francisco bay area i680 d4 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d4-8',
        'Emeryville — I-80 East Bay Approach (Live HLS)',
        'Emeryville',
        'United States',
        'North America',
        'Caltrans (D4)',
        'https://wzmedia.dot.ca.gov/D4/E80_JWO_ASHBY_Av.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d4/cctv/image/tv516i80westofashbyavenue/tv516i80westofashbyavenue.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D4)',
        tags='california usa san francisco oakland bay bridge i80 d4 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d5-1',
        'Salinas — US-101 at North Main Street (Live HLS)',
        'Salinas',
        'United States',
        'North America',
        'Caltrans (D5)',
        'https://wzmedia.dot.ca.gov/D5/101atMainSt-Route183.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d5/cctv/image/us101northmainstreet/us101northmainstreet.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D5)',
        tags='california usa monterey salinas central coast us101 d5 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d5-2',
        'San Luis Obispo — US-101 at Broad Street (Live HLS)',
        'San Luis Obispo',
        'United States',
        'North America',
        'Caltrans (D5)',
        'https://wzmedia.dot.ca.gov/D5/101atBroadSt.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d5/cctv/image/us101broadstreet/us101broadstreet.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D5)',
        tags='california usa san luis obispo central coast us101 d5 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d5-3',
        'San Luis Obispo — US-101 Los Osos Valley Rd (Live HLS)',
        'San Luis Obispo',
        'United States',
        'North America',
        'Caltrans (D5)',
        'https://wzmedia.dot.ca.gov/D5/101atLosOsosValleyRd.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d5/cctv/image/us101losososvalleyroad/us101losososvalleyroad.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D5)',
        tags='california usa san luis obispo central coast us101 d5 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d6-1',
        'Lebec — I-5 Grapevine Pass Shoulder (Live HLS)',
        'Lebec',
        'United States',
        'North America',
        'Caltrans (D6)',
        'https://wzmedia.dot.ca.gov/D6/5_Truck_Esc_Ramp_Shoulder.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d6/cctv/image/ker5attruckescaperampshoulder/ker5attruckescaperampshoulder.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D6)',
        tags='california usa kern bakersfield fresno grapevine i5 d6 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d6-2',
        'Lebec — I-5 Grapevine Pass Median (Live HLS)',
        'Lebec',
        'United States',
        'North America',
        'Caltrans (D6)',
        'https://wzmedia.dot.ca.gov/D6/5_Truck_Esc_Ramp_Median.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d6/cctv/image/ker5attruckescaperampmedian/ker5attruckescaperampmedian.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D6)',
        tags='california usa kern bakersfield fresno grapevine i5 d6 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d7-196',
        'Los Angeles — I-110 Cypress Park / Ave 26 (Live HLS)',
        'Los Angeles',
        'United States',
        'North America',
        'Caltrans (D7)',
        'https://wzmedia.dot.ca.gov/D7/CCTV-196.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d7/cctv/image/i110196avenue26offramp/i110196avenue26offramp.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D7)',
        tags='california usa los angeles la i110 d7 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d7-25',
        'Los Angeles — I-5 Elysian Park / Meadowdale (Live HLS)',
        'Los Angeles',
        'United States',
        'North America',
        'Caltrans (D7)',
        'https://wzmedia.dot.ca.gov/D7/CCTV-25.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d7/cctv/image/i525meadowdale/i525meadowdale.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D7)',
        tags='california usa los angeles la i5 d7 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d8-1',
        'Montclair — I-10 at LA County Line (Live HLS)',
        'Montclair',
        'United States',
        'North America',
        'Caltrans (D8)',
        'https://wzmedia.dot.ca.gov/D8/LB-8_10_1.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d8/cctv/image/i1001lacountyline/i1001lacountyline.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D8)',
        tags='california usa san bernardino inland empire i10 d8 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d8-4',
        'Montclair — I-10 at Benson Avenue (Live HLS)',
        'Montclair',
        'United States',
        'North America',
        'Caltrans (D8)',
        'https://wzmedia.dot.ca.gov/D8/LB-8_10_4.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d8/cctv/image/i1004bensonavenue/i1004bensonavenue.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D8)',
        tags='california usa san bernardino inland empire i10 d8 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d10-2',
        'Lathrop — I-5 Southbound Stockton Corridor (Live HLS)',
        'Lathrop',
        'United States',
        'North America',
        'Caltrans (D10)',
        'https://wzmedia.dot.ca.gov/D10/SJ_SB5_NO_LathropRd.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d10/cctv/image/137sbi5nolathroprd/137sbi5nolathroprd.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D10)',
        tags='california usa stockton san joaquin central valley i5 d10 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d10-3',
        'Lathrop — I-5 at SR-120 Junction (Live HLS)',
        'Lathrop',
        'United States',
        'North America',
        'Caltrans (D10)',
        'https://wzmedia.dot.ca.gov/D10/SJ_SB5_JctSr120.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d10/cctv/image/3sbi5junctionsr120/3sbi5junctionsr120.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D10)',
        tags='california usa stockton san joaquin sr120 i5 d10 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d11-3',
        'San Diego — SR-163 at I-8 Interchange (Live HLS)',
        'San Diego',
        'United States',
        'North America',
        'Caltrans (D11)',
        'https://wzmedia.dot.ca.gov/D11/C003_NB_163_at_Rte_8.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d11/cctv/image/c003sr163i8/c003sr163i8.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D11)',
        tags='california usa san diego mission valley sr163 i8 d11 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d12-2',
        'Buena Park — SR-91 at Beach Blvd (Live HLS)',
        'Buena Park',
        'United States',
        'North America',
        'Caltrans (D12)',
        'https://wzmedia.dot.ca.gov/D12/WB91BEACH.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr912beachboulevard/sr912beachboulevard.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D12)',
        tags='california usa orange county anaheim sr91 d12 hls live video traffic',
    ),
    _entry(
        'pub-live-na-ca-d12-3',
        'Orange — SR-57 at SR-22 Interchange (Live HLS)',
        'Orange',
        'United States',
        'North America',
        'Caltrans (D12)',
        'https://wzmedia.dot.ca.gov/D12/NB57NO_RTE22.stream/playlist.m3u8',
        snapshot_url='https://cwwp2.dot.ca.gov/data/d12/cctv/image/sr5712sr22/sr5712sr22.jpg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Caltrans D12)',
        tags='california usa orange county anaheim sr57 sr22 d12 hls live video traffic',
    ),
    _entry(
        'pub-live-na-nv-2',
        'Reno — McCarran Blvd & Caughlin Pkwy (Live HLS)',
        'Reno',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d2wse2.its.nv.gov:443/renoxcd02/fb89196b-15dc-48fb-992e-030b7a325d34_hspflirxcd02_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/2',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Nevada DOT)',
        tags='nevada nv reno tahoe usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-nv-623',
        'Reno — McCarran Blvd & Lakeside Dr (Live HLS)',
        'Reno',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d2wse1.its.nv.gov:443/renoxcd01/468fec45-7a0a-46be-b3d2-380ce76d2e3f_hspflirxcd01_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/623',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Nevada DOT)',
        tags='nevada nv reno tahoe usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-nv-7296',
        'Winnemucca — I-80 Milepost 180 (Live HLS)',
        'Winnemucca',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d3wse1.its.nv.gov:443/elkoxcd01/f6a67248-bbac-499f-9a95-460795774476_hspflirxcd04_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/7296',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Nevada DOT)',
        tags='nevada nv winnemucca elko i80 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-nv-7299',
        'Winnemucca — US-95 Paradise Valley (Live HLS)',
        'Winnemucca',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d3wse1.its.nv.gov:443/elkoxcd01/62484dc6-523f-433f-bf53-7506f4d36880_hspflirxcd04_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/7299',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Nevada DOT)',
        tags='nevada nv winnemucca us95 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-nv-7300',
        'Winnemucca — US-95 Milepost 1 (Live HLS)',
        'Winnemucca',
        'United States',
        'North America',
        'Nevada DOT (NVroads)',
        'https://d3wse1.its.nv.gov:443/elkoxcd01/bb8695c0-67d4-43c1-9eaa-31e5e060c4a2_hspflirxcd04_public.stream/playlist.m3u8',
        snapshot_url='https://www.nvroads.com/map/Cctv/7300',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Nevada DOT)',
        tags='nevada nv winnemucca us95 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-la-1',
        'Shreveport — I-20 at I-220 Off Ramp (Live HLS)',
        'Shreveport',
        'United States',
        'North America',
        'Louisiana DOTD (511LA)',
        'https://ITSStreamingBR2.dotd.la.gov/public/shr-cam-030.streams/playlist.m3u8',
        snapshot_url='https://www.511la.org/map/Cctv/1',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Louisiana DOTD 511LA)',
        tags='louisiana la shreveport i20 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-la-2',
        'Shreveport — I-20 at Monkhouse Drive (Live HLS)',
        'Shreveport',
        'United States',
        'North America',
        'Louisiana DOTD (511LA)',
        'https://ITSStreamingBR2.dotd.la.gov/public/shr-cam-002.streams/playlist.m3u8',
        snapshot_url='https://www.511la.org/map/Cctv/2',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Louisiana DOTD 511LA)',
        tags='louisiana la shreveport i20 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-ia-59675338',
        'Sioux City — Gordon Dr at Court St (Live HLS)',
        'Sioux City',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/siouxcity/sctv42lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/sctv42hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Iowa DOT 511)',
        tags='iowa ia sioux city usa midwest hls live video traffic',
    ),
    _entry(
        'pub-live-na-ia-59675321',
        'Council Bluffs — I-29 at I-480 Flyover (Live HLS)',
        'Council Bluffs',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/councilbluffs/cbtv71lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/cbtv71hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Iowa DOT 511)',
        tags='iowa ia council bluffs omaha i29 usa midwest hls live video traffic',
    ),
    _entry(
        'pub-live-na-ia-59675346',
        'Des Moines — I-35 Corporate Woods (Live HLS)',
        'Des Moines',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/ankeny/dmtv037lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/dmtv037hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Iowa DOT 511)',
        tags='iowa ia des moines i35 usa midwest hls live video traffic',
    ),
    _entry(
        'pub-live-na-ia-59675272',
        'Cedar Rapids — I-380 Tower Terrace (Live HLS)',
        'Cedar Rapids',
        'United States',
        'North America',
        'Iowa DOT 511',
        'https://video.iowadot.gov/hls/cedarrapids/crtv20lb/playlist.m3u8',
        snapshot_url='https://atmsqf.iowadot.gov/SNAPSHOTS/PUBLIC/Metro/crtv20hd.jpeg',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (Iowa DOT 511)',
        tags='iowa ia cedar rapids i380 usa midwest hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-kcam001',
        'Dover — DE-1 at Milford Neck Rd (Live HLS)',
        'Dover',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/KCAM001.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/KCAM001.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de dover kent de1 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-kcam002',
        'Dover — West Dover Connector (Live HLS)',
        'Dover',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/KCAM002.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/KCAM002.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de dover kent usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-ncam001',
        'Wilmington — I-95 at DE-141 On Ramp (Live HLS)',
        'Wilmington',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/NCAM001.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/NCAM001.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de wilmington new castle i95 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-ncam002',
        'Wilmington — DE-1 at Fashion Blvd (Live HLS)',
        'Wilmington',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/NCAM002.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/NCAM002.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de wilmington new castle christiana de1 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-scam001',
        'Fenwick Island — DE-1 at DE-54 Coast (Live HLS)',
        'Fenwick Island',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/SCAM001.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/SCAM001.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de sussex fenwick beach coast de1 usa hls live video traffic',
    ),
    _entry(
        'pub-live-na-de-scam002',
        'Bethany Beach — DE-1 at DE-26 Coast (Live HLS)',
        'Bethany Beach',
        'United States',
        'North America',
        'DelDOT (Delaware DOT)',
        'https://video.deldot.gov:443/live/SCAM002.stream/playlist.m3u8',
        snapshot_url='https://video.deldot.gov:443/live/SCAM002.stream/playlist.m3u8',
        stream_type='hls',
        category='traffic',
        attribution='Official public live HLS traffic stream (DelDOT)',
        tags='delaware de sussex bethany beach coast de1 usa hls live video traffic',
    ),
]


_HEALTH_OVERLAY_FIELDS: tuple[str, ...] = (
    "transmitting",
    "disabled",
    "last_checked_at",
    "last_seen_ok",
    "first_failed_at",
    "consecutive_failures",
    "recent_checks",
    "latency_ms",
    "intermittent",
)


def _ensure_health_fields(cam: dict[str, Any]) -> dict[str, Any]:
    """Return a shallow copy of `cam` populated with canonical health fields & `feed_category`."""
    rec = dict(cam)
    disabled_raw = rec.get("disabled")
    transmitting_raw = rec.get("transmitting")
    if disabled_raw is True or transmitting_raw is False:
        rec["disabled"] = True
        rec["transmitting"] = False
    else:
        rec["disabled"] = False
        rec["transmitting"] = True

    rec.setdefault("last_checked_at", None)
    rec.setdefault("last_seen_ok", None)
    rec.setdefault("first_failed_at", None)
    try:
        rec["consecutive_failures"] = max(0, int(rec.get("consecutive_failures") or 0))
    except (TypeError, ValueError):
        rec["consecutive_failures"] = 0
    rec.setdefault("latency_ms", None)
    rec["feed_category"] = classify_feed_category(rec)
    return rec


def _merge_health_overlay(base_cam: dict[str, Any], overlay: dict[str, Any] | None) -> dict[str, Any]:
    """Overlay persisted health/classification state onto a catalog or live-API camera."""
    merged = dict(base_cam)
    if isinstance(overlay, dict):
        for key in _HEALTH_OVERLAY_FIELDS:
            if key in overlay:
                merged[key] = overlay[key]
        if overlay.get("_tags") and not merged.get("_tags"):
            merged["_tags"] = overlay["_tags"]
        if overlay.get("location") and not merged.get("location"):
            merged["location"] = overlay["location"]
        if merged.get("latitude") is None and overlay.get("latitude") is not None:
            merged["latitude"] = overlay["latitude"]
        if merged.get("longitude") is None and overlay.get("longitude") is not None:
            merged["longitude"] = overlay["longitude"]
    return _ensure_health_fields(merged)


def _public_record(cam: dict[str, Any]) -> dict[str, Any]:
    """Return a clean public-facing camera dictionary without internal keys."""
    enriched = _ensure_health_fields(cam)
    city = str(enriched.get("city", "") or "")
    country = str(enriched.get("country", "") or "")
    region = str(enriched.get("region", "Europe") or "Europe")
    location_str = str(enriched.get("location") or "").strip() or _format_location(city, country, region)
    lat, lon = _parse_gps(enriched.get("latitude"), enriched.get("longitude"))
    return {
        "id": enriched["id"],
        "name": enriched["name"],
        "city": city,
        "country": country,
        "region": region,
        "location": location_str,
        "latitude": lat,
        "longitude": lon,
        "category": enriched.get("category", "scenic"),
        "provider": enriched.get("provider", "Public Webcam"),
        "stream_url": enriched["stream_url"],
        "snapshot_url": enriched.get("snapshot_url") or enriched["stream_url"],
        "stream_type": enriched.get("stream_type", "snapshot"),
        "attribution": enriched.get("attribution", "Official public webcam"),
        "is_public": True,
        "feed_category": enriched["feed_category"],
        "transmitting": bool(enriched["transmitting"]),
        "disabled": bool(enriched["disabled"]),
        "last_checked_at": enriched.get("last_checked_at"),
        "last_seen_ok": enriched.get("last_seen_ok"),
        "first_failed_at": enriched.get("first_failed_at"),
        "consecutive_failures": int(enriched.get("consecutive_failures") or 0),
        "latency_ms": enriched.get("latency_ms"),
    }


def _search_fields(cam: dict[str, Any]) -> dict[str, Any]:
    """Compute normalized searchable fields and alias sets for weighted relevance matching."""
    city_norm = _normalize_text(cam.get("city", ""))
    country_norm = _normalize_text(cam.get("country", ""))
    region_norm = _normalize_text(cam.get("region", ""))
    name_norm = _normalize_text(cam.get("name", ""))
    provider_norm = _normalize_text(cam.get("provider", ""))
    category_norm = _normalize_text(cam.get("category", ""))
    stream_type_norm = _normalize_text(cam.get("stream_type", "snapshot"))
    feed_cat_norm = _normalize_text(cam.get("feed_category") or classify_feed_category(cam))
    tags_norm = _normalize_text(cam.get("_tags", ""))

    city_syn = _normalize_text(_SEARCH_SYNONYMS.get(city_norm, ""))
    country_syn = _normalize_text(_COUNTRY_ALIASES.get(country_norm, ""))
    region_syn = _normalize_text(_REGION_ALIASES.get(region_norm, ""))
    category_syn = _normalize_text(_CATEGORY_ALIASES.get(category_norm, ""))
    feed_syn = _normalize_text(_FEED_CATEGORY_ALIASES.get(feed_cat_norm, ""))
    stream_syn = _normalize_text(_STREAM_TYPE_ALIASES.get(stream_type_norm, ""))

    # Bidirectional beach/praia synonym enrichment for coastal cams
    extra_syn = ""
    if "praia" in name_norm or "praia" in tags_norm or "beach" in name_norm or "beach" in tags_norm:
        extra_syn = "beach praia playa plage spiaggia coast"

    # For offline_disabled cameras, avoid matching generic "live" from stream_type aliases
    if feed_cat_norm == "offline_disabled":
        stream_syn = stream_type_norm

    haystack = _normalize_text(
        " ".join(
            p
            for p in (
                name_norm,
                city_norm,
                country_norm,
                region_norm,
                category_norm,
                provider_norm,
                feed_cat_norm,
                stream_type_norm,
                tags_norm,
                city_syn,
                country_syn,
                region_syn,
                category_syn,
                feed_syn,
                stream_syn,
                extra_syn,
            )
            if p
        )
    )
    haystack_words = set(re.split(r"[\s,/+-_()—–-]+", haystack)) - {""}
    city_words = set(re.split(r"[\s,/+-]+", f"{city_norm} {city_syn}".strip())) - {""}
    country_words = set(re.split(r"[\s,/+-]+", f"{country_norm} {country_syn}".strip())) - {""}
    name_words = set(re.split(r"[\s,/+-_()—–-]+", name_norm)) - {""}
    provider_words = set(re.split(r"[\s,/+-_()—–-]+", f"{provider_norm} {region_norm} {category_norm}")) - {""}

    return {
        "city": city_norm,
        "country": country_norm,
        "region": region_norm,
        "name": name_norm,
        "provider": provider_norm,
        "category": category_norm,
        "feed_category": feed_cat_norm,
        "stream_type": stream_type_norm,
        "city_syn": city_syn,
        "country_syn": country_syn,
        "haystack": haystack,
        "haystack_words": haystack_words,
        "city_words": city_words,
        "country_words": country_words,
        "name_words": name_words,
        "provider_words": provider_words,
    }


def _search_haystack(cam: dict[str, Any]) -> str:
    return str(_search_fields(cam)["haystack"])


# ---------------------------------------------------------------------------
# HTTP Helpers & Thread-Safe TTL Cache
# ---------------------------------------------------------------------------

def _http_get_bytes(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = _API_TIMEOUT_SECONDS,
    max_bytes: int = 4_500_000,
) -> bytes:
    req_headers = {
        "User-Agent": _USER_AGENT,
        "Accept": "*/*",
    }
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)
    with urllib.request.urlopen(req, timeout=timeout, context=_SSL_CONTEXT) as resp:
        raw = resp.read(max_bytes)
        if resp.headers.get("Content-Encoding", "").lower() == "gzip" or raw[:2] == b"\x1f\x8b":
            raw = gzip.decompress(raw)
        return raw


def _http_get_json(
    url: str,
    *,
    headers: dict[str, str] | None = None,
    timeout: float = _API_TIMEOUT_SECONDS,
    max_bytes: int = 4_500_000,
) -> Any:
    hdrs = {"Accept": "application/json"}
    if headers:
        hdrs.update(headers)
    raw = _http_get_bytes(url, headers=hdrs, timeout=timeout, max_bytes=max_bytes)
    return json.loads(raw.decode("utf-8", errors="replace"))


def _cached_fetch(
    cache_key: str,
    fetcher: Any,
    *,
    ttl: float = _CACHE_TTL_SECONDS,
) -> tuple[list[dict[str, Any]], bool]:
    """Return (cameras, source_succeeded) using thread-safe in-memory TTL cache."""
    now = time.monotonic()
    with _cache_lock:
        entry = _api_cache.get(cache_key)
        if entry is not None:
            expires_at, cached_items = entry
            if now < expires_at:
                return cached_items, bool(cached_items)

    try:
        items = fetcher()
        if not isinstance(items, list):
            items = []
        with _cache_lock:
            _api_cache[cache_key] = (
                now + (ttl if items else _ERROR_CACHE_TTL_SECONDS),
                items,
            )
        return items, bool(items)
    except Exception:
        with _cache_lock:
            _api_cache[cache_key] = (now + _ERROR_CACHE_TTL_SECONDS, [])
        return [], False


def clear_cache() -> None:
    """Clear in-memory open-data API caches (useful for tests or forced refresh)."""
    with _cache_lock:
        _api_cache.clear()


# ---------------------------------------------------------------------------
# Live Free Keyless Open-Data Government API Fetchers
# ---------------------------------------------------------------------------

# --- EUROPE ---

def _fetch_digitraffic_fi() -> list[dict[str, Any]]:
    """Fintraffic / Digitraffic Finland open weathercam & traffic API (~811 stations)."""
    data = _http_get_json(
        "https://tie.digitraffic.fi/api/weathercam/v1/stations",
        headers={
            "Accept-Encoding": "gzip",
            "Digitraffic-User": _USER_AGENT,
        },
        timeout=_API_TIMEOUT_SECONDS,
    )
    features = data.get("features", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for feat in features:
        props = feat.get("properties") or {}
        if props.get("collectionStatus") != "GATHERING":
            continue
        presets = [p for p in (props.get("presets") or []) if p.get("inCollection")]
        if not presets:
            continue
        preset_id = str(presets[0].get("id") or "").strip()
        if not preset_id:
            continue
        raw_name = str(props.get("name") or preset_id)
        tokens = [t for t in raw_name.split("_") if t]
        if len(tokens) >= 2 and re.match(r"^(vt|kt|st|mt|eh)\d+$", tokens[0], re.I):
            road = tokens[0].upper()
            city = tokens[1]
            detail = " ".join(tokens[2:]) if len(tokens) > 2 else road
            display_name = f"{city} — {detail}"
        else:
            city = tokens[0] if tokens else "Finland"
            display_name = raw_name.replace("_", " ")
        img_url = f"https://weathercam.digitraffic.fi/{preset_id}.jpg"
        lat, lon = _extract_geojson_coords(feat.get("geometry"))
        results.append(
            _entry(
                f"pub-fi-{preset_id.lower()}",
                display_name,
                city,
                "Finland",
                "Europe",
                "Fintraffic Digitraffic",
                img_url,
                category="traffic",
                attribution="Public open-data road weathercam (Fintraffic CC BY 4.0)",
                tags=f"finland suomi traffic highway {raw_name.replace('_', ' ')}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_tfl_london() -> list[dict[str, Any]]:
    """Transport for London (TfL) JamCams open API (~805 live MP4 video + JPEG London cams)."""
    data = _http_get_json(
        "https://api.tfl.gov.uk/Place/Type/JamCam",
        timeout=_API_TIMEOUT_SECONDS,
        max_bytes=4_000_000,
    )
    if not isinstance(data, list):
        return []
    video_results: list[dict[str, Any]] = []
    snap_results: list[dict[str, Any]] = []
    for place in data:
        props = {
            p.get("key"): p.get("value")
            for p in (place.get("additionalProperties") or [])
            if isinstance(p, dict)
        }
        if props.get("available") != "true":
            continue
        video_url = str(props.get("videoUrl") or "").strip()
        img_url = str(props.get("imageUrl") or "").strip()
        has_video = video_url.startswith("https://")
        has_img = img_url.startswith("https://")
        if not has_video and not has_img:
            continue
        cam_id = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(place.get("id") or "")).strip("-").lower()
        common_name = str(place.get("commonName") or "London Traffic Cam").strip()
        lat, lon = _parse_gps(place.get("lat"), place.get("lon"))
        entry = _entry(
            f"pub-tfl-{cam_id}",
            f"London — {common_name}",
            "London",
            "United Kingdom",
            "Europe",
            "Transport for London (TfL)",
            video_url if has_video else img_url,
            snapshot_url=img_url if has_img else video_url,
            stream_type="video" if has_video else "snapshot",
            category="traffic",
            attribution=(
                "Public live traffic video JamCam (TfL Open Data)"
                if has_video
                else "Public open-data JamCam (TfL Open Data)"
            ),
            tags=(
                f"uk england london jamcam live video mp4 traffic {common_name}"
                if has_video
                else f"uk england london jamcam traffic {common_name}"
            ),
            curated=False,
            latitude=lat,
            longitude=lon,
        )
        if has_video:
            video_results.append(entry)
        else:
            snap_results.append(entry)
    return video_results + snap_results


def _fetch_iceland_vegagerdin() -> list[dict[str, Any]]:
    """Icelandic Road and Coastal Administration (Vegagerðin) open camera API (~499 cams)."""
    data = _http_get_json(
        "https://gagnaveita.vegagerdin.is/api/vefmyndavelar2014_1",
        timeout=_API_TIMEOUT_SECONDS,
    )
    if not isinstance(data, list):
        return []
    results: list[dict[str, Any]] = []
    seen_urls: set[str] = set()
    for row in data:
        if not isinstance(row, dict):
            continue
        img_url = str(row.get("Slod") or "").strip()
        if not img_url.startswith("https://") or img_url in seen_urls:
            continue
        seen_urls.add(img_url)
        place = str(row.get("Myndavel") or "Iceland").strip()
        desc = str(row.get("Skyring") or "").strip()
        road = str(row.get("Vegheiti") or "").strip()
        cam_slug = re.sub(r"[^a-z0-9]+", "-", _normalize_text(f"{place}-{row.get('Maelist_nr', '')}")).strip("-")
        title = f"{place} — {desc}" if desc and desc.lower() != place.lower() else place
        lat, lon = _parse_gps(
            row.get("Breidd") if row.get("Breidd") is not None else (row.get("lat") if row.get("lat") is not None else row.get("latitude")),
            row.get("Lengd") if row.get("Lengd") is not None else (row.get("lon") if row.get("lon") is not None else row.get("longitude")),
        )
        results.append(
            _entry(
                f"pub-is-{cam_slug}",
                title,
                place,
                "Iceland",
                "Europe",
                "Vegagerðin (Iceland Road Admin)",
                img_url,
                category="traffic",
                attribution="Public open-data road weathercam (Vegagerðin)",
                tags=f"iceland island nordic traffic {road} {desc}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_euskadi_es() -> list[dict[str, Any]]:
    """Spain Basque Country Open Data Euskadi traffic cameras API (~489 total, 200 fetched)."""
    data = _http_get_json(
        "https://api.euskadi.eus/traffic/v1.0/cameras?page=1&_elements=200",
        timeout=_API_TIMEOUT_SECONDS,
    )
    cams = data.get("cameras", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for item in cams:
        if not isinstance(item, dict):
            continue
        img_url = str(item.get("urlImage") or "").strip()
        if img_url.startswith("http://www.bizkaimove.com/"):
            img_url = "https://" + img_url[len("http://"):]
        if not img_url.startswith("https://"):
            continue
        cid = str(item.get("cameraId") or len(results)).strip()
        name = str(item.get("cameraName") or "Basque Traffic Cam").strip()
        road = str(item.get("road") or "").strip()
        area = str(item.get("address") or "Bilbao").strip()
        title = f"{area} — {road} {name}".strip() if road else f"{area} — {name}"
        lat, lon = _parse_gps(item.get("latitude"), item.get("longitude"))
        results.append(
            _entry(
                f"pub-es-euskadi-{cid}",
                title,
                area,
                "Spain",
                "Europe",
                "Open Data Euskadi",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (Open Data Euskadi)",
                tags=f"spain espana basque country bilbao san sebastian traffic {road} {name}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_eismoinfo_lt() -> list[dict[str, Any]]:
    """Lithuania Via Lietuva (Eismoinfo) highway cameras API (~314 cams)."""
    data = _http_get_json(
        "https://eismoinfo.lt/eismoinfo-backend/camera-info-table",
        timeout=_API_TIMEOUT_SECONDS,
    )
    if not isinstance(data, list):
        return []
    results: list[dict[str, Any]] = []
    for item in data:
        if not isinstance(item, dict):
            continue
        cid = str(item.get("id") or "").strip()
        img_url = str(item.get("image") or "").strip()
        if not cid:
            continue
        if not img_url.startswith("https://"):
            img_url = f"https://eismoinfo.lt/eismoinfo-backend/image-provider/camera/last?id={cid}"
        name = str(item.get("name") or f"Highway Cam #{cid}").strip()
        road = str(item.get("roadNr") or item.get("roadName") or "").strip()
        city = name.split(",")[0].split("(")[0].strip() or "Lithuania"
        title = f"{city} — {road} {name}".strip() if road and road not in name else name
        lat, lon = _parse_gps(
            item.get("lat") if item.get("lat") is not None else item.get("latitude"),
            item.get("lng") if item.get("lng") is not None else (item.get("lon") if item.get("lon") is not None else item.get("longitude")),
        )
        results.append(
            _entry(
                f"pub-lt-eismo-{cid}",
                title,
                city,
                "Lithuania",
                "Europe",
                "Via Lietuva (Eismoinfo)",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (Via Lietuva Eismoinfo)",
                tags=f"lithuania lietuva baltic highway traffic {road} {item.get('roadName', '')}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_cita_lu() -> list[dict[str, Any]]:
    """Luxembourg CITA motorway cameras KML API (~96 cams)."""
    raw = _http_get_bytes("https://www.cita.lu/kml/cameras.kml", timeout=_API_TIMEOUT_SECONDS)
    txt = raw.decode("utf-8", errors="replace")
    results: list[dict[str, Any]] = []
    for m in re.finditer(r'<Placemark[^>]*id="camera_(\d+)"[^>]*>(.*?)</Placemark>', txt, re.S):
        cid, block = m.group(1), m.group(2)
        nm = re.search(r"<name>([^<]+)</name>", block)
        label = nm.group(1).strip() if nm else f"Motorway Camera {cid}"
        cm = re.search(r"<coordinates>\s*([^<]+?)\s*</coordinates>", block)
        lat, lon = (None, None)
        if cm:
            parts = [p.strip() for p in cm.group(1).split(",")]
            if len(parts) >= 2:
                lat, lon = _parse_gps(parts[1], parts[0])
        img_url = f"https://www.cita.lu/info_trafic/cameras/images/cccam_{cid}.jpg"
        results.append(
            _entry(
                f"pub-lu-cita-{cid}",
                f"Luxembourg — {label}",
                "Luxembourg",
                "Luxembourg",
                "Europe",
                "CITA Luxembourg",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (CITA Luxembourg)",
                tags=f"luxembourg luxemburg motorway highway traffic {label}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _parse_italian_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        return float(val)
    s = str(val).strip().replace(",", ".")
    if not s:
        return None
    try:
        return float(s)
    except ValueError:
        return None


_ITALY_AUTOSTRADE_CITY_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("napoli", "naples", "tangenziale di napoli", "pompei", "vesuvio", "capodichino", "casoria", "pozzuoli"), "Naples"),
    (("milano", "milan", "lainate", "sesto san giovanni", "fiorenza", "melegnano", "cormano", "terrazzano"), "Milan"),
    (("roma", "rome", "fiumicino", "settebagni", "san cesareo", "torrenova", "diramazione roma"), "Rome"),
    (("firenze", "florence", "calenzano", "impruneta", "scandicci", "barberino", "prato"), "Florence"),
    (("bologna", "casalecchio", "sasso marconi", "san lazzaro", "borgo panigale"), "Bologna"),
    (("genova", "genoa", "voltri", "bolzaneto", "nervi", "pra", "sampierdarena"), "Genoa"),
    (("torino", "turin", "santhia", "ivrea", "chivasso"), "Turin"),
    (("venezia", "venice", "mestre", "marghera", "quarto d'altino"), "Venice"),
    (("bari", "bitonto", "molfetta", "trani", "andria"), "Bari"),
    (("verona", "peschiera", "soave"), "Verona"),
    (("padova", "padua"), "Padua"),
    (("bergamo", "dalmine", "seriate"), "Bergamo"),
    (("brescia", "rovato", "palazzolo"), "Brescia"),
    (("udine", "tarvisio", "carnia"), "Udine"),
    (("trieste", "sistiana"), "Trieste"),
    (("ancona", "senigallia", "loreto"), "Ancona"),
    (("pescara", "chieti", "ortona"), "Pescara"),
    (("salerno", "nocera", "castellammare"), "Salerno"),
    (("caserta", "capua", "caianello"), "Caserta"),
    (("como", "chiasso", "lomazzo"), "Como"),
    (("varese", "gallarate", "busto arsizio"), "Varese"),
    (("modena", "carpi", "sassuolo"), "Modena"),
    (("parma", "fidenza"), "Parma"),
    (("piacenza", "fiorenzuola"), "Piacenza"),
    (("rimini", "riccione", "cattolica", "cesena"), "Rimini"),
    (("pisa", "livorno", "viareggio", "lucca", "pistoia", "montecatini"), "Florence"),
    (("savona", "ventimiglia", "imperia", "sanremo", "rapallo", "chiavari"), "Genoa"),
    (("la spezia", "sarzana", "carrara"), "Genoa"),
    (("foggia", "cerignola", "canosa"), "Bari"),
    (("taranto", "gioia del colle"), "Bari"),
    (("aosta", "courmayeur", "monte bianco"), "Turin"),
)


def _infer_italy_autostrade_city(
    road_desc: str,
    pub_desc: str,
    lat: float | None,
    lon: float | None,
) -> str:
    probe = _normalize_text(f"{road_desc} {pub_desc}")
    for keywords, city_name in _ITALY_AUTOSTRADE_CITY_KEYWORDS:
        if any(kw in probe for kw in keywords):
            return city_name
    if re.search(r"\ba56\b", probe):
        return "Naples"
    if re.search(r"\b(a51|a52|a8|a9)\b", probe):
        return "Milan"
    if re.search(r"\b(a90|a91|a12)\b", probe):
        return "Rome"
    if re.search(r"\ba11\b", probe):
        return "Florence"
    if re.search(r"\b(a10|a7|a26)\b", probe):
        return "Genoa"
    if re.search(r"\ba57\b", probe):
        return "Venice"
    if lat is not None and lon is not None:
        if 40.65 <= lat <= 41.05 and 13.95 <= lon <= 14.55:
            return "Naples"
        if 45.30 <= lat <= 45.65 and 8.95 <= lon <= 9.45:
            return "Milan"
        if 41.70 <= lat <= 42.10 and 12.20 <= lon <= 12.80:
            return "Rome"
        if 43.65 <= lat <= 43.95 and 11.00 <= lon <= 11.50:
            return "Florence"
        if 44.35 <= lat <= 44.65 and 11.10 <= lon <= 11.60:
            return "Bologna"
        if 44.30 <= lat <= 44.55 and 8.70 <= lon <= 9.15:
            return "Genoa"
        if 44.95 <= lat <= 45.20 and 7.50 <= lon <= 7.85:
            return "Turin"
        if 45.35 <= lat <= 45.60 and 12.10 <= lon <= 12.50:
            return "Venice"
        if 40.95 <= lat <= 41.25 and 16.65 <= lon <= 17.05:
            return "Bari"
    return "Italy"


def _fetch_autostrade_it() -> list[dict[str, Any]]:
    """Italy Autostrade per l'Italia live MP4 motorway video cameras (~977 cams with real GPS)."""
    data = _http_get_json(
        "https://viabilita.autostrade.it/json/webcams.json",
        timeout=4.5,
        max_bytes=8_000_000,
    )
    webcams = data.get("webcams", []) if isinstance(data, dict) else (data if isinstance(data, list) else [])
    base_media_url = "https://video.autostrade.it/video-mp4_hq/"
    results: list[dict[str, Any]] = []
    for idx, wc in enumerate(webcams):
        if not isinstance(wc, dict):
            continue
        frames = wc.get("frames")
        if not isinstance(frames, dict):
            continue
        v_obj = frames.get("V")
        v_url = str(v_obj.get("t_url") if isinstance(v_obj, dict) else "").strip()
        if not v_url:
            continue
        stream_url = v_url if v_url.startswith("https://") else f"{base_media_url}{v_url.lstrip('/')}"

        snap_obj = frames.get("T") if isinstance(frames.get("T"), dict) else None
        if not (snap_obj and str(snap_obj.get("t_url") or "").strip()):
            snap_obj = frames.get("F_0") if isinstance(frames.get("F_0"), dict) else None
        t_url = str(snap_obj.get("t_url") if isinstance(snap_obj, dict) else "").strip()
        snapshot_url = (
            (t_url if t_url.startswith("https://") else f"{base_media_url}{t_url.lstrip('/')}")
            if t_url
            else stream_url
        )

        lat, lon = _parse_gps(
            _parse_italian_float(wc.get("n_crd_lat")),
            _parse_italian_float(wc.get("n_crd_lon")),
        )
        road_desc = re.sub(r"\s+", " ", str(wc.get("t_des_str") or "").strip())
        pub_desc = re.sub(r"\s+", " ", str(wc.get("t_des_pub") or "").strip())
        city = _infer_italy_autostrade_city(road_desc, pub_desc, lat, lon)

        if road_desc and pub_desc and _normalize_text(pub_desc) not in _normalize_text(road_desc):
            detail = f"{road_desc} — {pub_desc}"
        else:
            detail = road_desc or pub_desc or f"Autostrade Cam {idx + 1}"

        # Include km marker cleanly if available separately and not already in detail
        km_val = str(wc.get("c_km") or wc.get("t_km") or wc.get("n_km") or "").strip()
        if km_val and "km" not in detail.lower():
            detail = f"{detail} (km {km_val})"

        title = f"{city} — {detail}" if city != "Italy" and city.lower() not in detail.lower() else f"Italy — {detail}"
        raw_id = str(
            wc.get("c_cam")
            or wc.get("id")
            or wc.get("n_id")
            or wc.get("t_cod_cam")
            or v_url.rsplit("/", 1)[-1].split(".", 1)[0]
            or idx
        ).strip()
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", raw_id).strip("-").lower() or str(idx)

        results.append(
            _entry(
                f"pub-it-autostrade-{slug}",
                title,
                city,
                "Italy",
                "Europe",
                "Autostrade per l'Italia",
                stream_url,
                snapshot_url=snapshot_url,
                stream_type="video",
                category="traffic",
                attribution="Official public live motorway MP4 video camera (Autostrade per l'Italia)",
                tags=f"italy italia autostrade autostrada motorway highway autoestrada live video mp4 traffic {city} {road_desc} {pub_desc}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_opendatahub_a22_it() -> list[dict[str, Any]]:
    """Italy South Tyrol Open Data Hub — Autostrada del Brennero (A22) cameras."""
    data = _http_get_json(
        "https://tourism.api.opendatahub.com/v1/WebcamInfo?source=a22&pagesize=50",
        timeout=_API_TIMEOUT_SECONDS,
    )
    items = data.get("Items", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for item in items:
        if not isinstance(item, dict) or not item.get("Active", True):
            continue
        img_url = str(item.get("Webcamurl") or "").strip()
        if not img_url.startswith("https://"):
            continue
        cid = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(item.get("Id") or len(results))).strip("-").lower()
        name = str(item.get("Shortname") or "A22 Brenner Motorway").strip()
        lat, lon = _parse_gps(item.get("Latitude"), item.get("Longitude"))
        if lat is None and isinstance(item.get("GpsInfo"), list) and item["GpsInfo"]:
            g0 = item["GpsInfo"][0] if isinstance(item["GpsInfo"][0], dict) else {}
            lat, lon = _parse_gps(g0.get("Latitude"), g0.get("Longitude"))
        results.append(
            _entry(
                f"pub-it-a22-{cid}",
                f"A22 Brenner — {name}",
                "Bolzano",
                "Italy",
                "Europe",
                "Autostrada del Brennero (A22)",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (Autostrada del Brennero A22)",
                tags=f"italy italia brenner brennero south tyrol motorway traffic {name}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


# --- NORTH AMERICA ---

def _fetch_caltrans_district(dist: str, url: str) -> list[dict[str, Any]]:
    data = _http_get_json(url, timeout=3.5, max_bytes=5_500_000)
    rows = data.get("data", []) if isinstance(data, dict) else []
    default_city = {
        "D1": "Eureka",
        "D3": "Sacramento",
        "D4": "San Francisco",
        "D5": "San Luis Obispo",
        "D6": "Fresno",
        "D7": "Los Angeles",
        "D8": "San Bernardino",
        "D10": "Stockton",
        "D11": "San Diego",
        "D12": "Santa Ana",
    }.get(dist, "California")
    hls_out: list[dict[str, Any]] = []
    snap_out: list[dict[str, Any]] = []
    for row in rows:
        cctv = row.get("cctv") or {}
        if cctv.get("inService") != "true":
            continue
        loc = cctv.get("location") or {}
        img_data = cctv.get("imageData") or {}
        hls_url = str(img_data.get("streamingVideoURL") or "").strip()
        jpg_url = str((img_data.get("static") or {}).get("currentImageURL") or "").strip()
        use_hls = hls_url.startswith("https://") and ".m3u8" in hls_url.lower()
        has_jpg = jpg_url.startswith("https://")
        if not use_hls and not has_jpg:
            continue
        city = str(loc.get("nearbyPlace") or default_city).strip()
        loc_name = str(loc.get("locationName") or "Highway Cam").strip()
        lat, lon = _parse_gps(loc.get("latitude"), loc.get("longitude"))
        idx = str(cctv.get("index") or (len(hls_out) + len(snap_out)))
        entry = _entry(
            f"pub-ca-{dist.lower()}-{idx}",
            f"{city} — {loc_name}",
            city,
            "United States",
            "North America",
            f"Caltrans ({dist})",
            hls_url if use_hls else jpg_url,
            snapshot_url=jpg_url if has_jpg else hls_url,
            stream_type="hls" if use_hls else "snapshot",
            category="traffic",
            attribution=(
                f"Public live HLS traffic stream (Caltrans {dist} Open Data)"
                if use_hls
                else f"Public open-data traffic camera (Caltrans {dist})"
            ),
            tags=(
                f"california usa hls live video traffic highway {dist} {loc.get('county', '')} {loc.get('route', '')}"
                if use_hls
                else f"california usa traffic highway {dist} {loc.get('county', '')} {loc.get('route', '')}"
            ),
            curated=False,
            latitude=lat,
            longitude=lon,
        )
        if use_hls:
            if len(hls_out) < 220:
                hls_out.append(entry)
        elif len(snap_out) < 40:
            snap_out.append(entry)
    return hls_out + snap_out


def _fetch_caltrans_ca() -> list[dict[str, Any]]:
    """California DOT (Caltrans) CWWP2 open JSON feeds across all 10 live HLS districts in parallel."""
    endpoints = [
        ("D1", "https://cwwp2.dot.ca.gov/data/d1/cctv/cctvStatusD01.json"),
        ("D3", "https://cwwp2.dot.ca.gov/data/d3/cctv/cctvStatusD03.json"),
        ("D4", "https://cwwp2.dot.ca.gov/data/d4/cctv/cctvStatusD04.json"),
        ("D5", "https://cwwp2.dot.ca.gov/data/d5/cctv/cctvStatusD05.json"),
        ("D6", "https://cwwp2.dot.ca.gov/data/d6/cctv/cctvStatusD06.json"),
        ("D7", "https://cwwp2.dot.ca.gov/data/d7/cctv/cctvStatusD07.json"),
        ("D8", "https://cwwp2.dot.ca.gov/data/d8/cctv/cctvStatusD08.json"),
        ("D10", "https://cwwp2.dot.ca.gov/data/d10/cctv/cctvStatusD10.json"),
        ("D11", "https://cwwp2.dot.ca.gov/data/d11/cctv/cctvStatusD11.json"),
        ("D12", "https://cwwp2.dot.ca.gov/data/d12/cctv/cctvStatusD12.json"),
    ]
    hls_results: list[dict[str, Any]] = []
    snap_results: list[dict[str, Any]] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
        futs = [pool.submit(_fetch_caltrans_district, dist, url) for dist, url in endpoints]
        for fut in concurrent.futures.as_completed(futs):
            try:
                for cam in fut.result():
                    if _is_live_video(cam):
                        hls_results.append(cam)
                    else:
                        snap_results.append(cam)
            except Exception:
                continue
    return hls_results + snap_results


def _fetch_austin_tx() -> list[dict[str, Any]]:
    """City of Austin, Texas Open Data traffic cameras API (~1,010 cams)."""
    data = _http_get_json(
        "https://data.austintexas.gov/resource/b4k4-adkb.json?$limit=600&camera_status=TURNED_ON",
        timeout=_API_TIMEOUT_SECONDS,
    )
    if not isinstance(data, list):
        return []
    results: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        cid = str(row.get("camera_id") or "").strip()
        img_url = str(row.get("screenshot_address") or "").strip()
        if not cid or not img_url.startswith("https://"):
            continue
        loc_name = re.sub(r"\s+", " ", str(row.get("location_name") or f"Austin Cam #{cid}")).strip().title()
        lat, lon = _extract_geojson_coords(row.get("location"))
        if lat is None:
            lat, lon = _parse_gps(row.get("latitude"), row.get("longitude"))
        results.append(
            _entry(
                f"pub-us-atx-{cid}",
                f"Austin — {loc_name}",
                "Austin",
                "United States",
                "North America",
                "City of Austin Transportation",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (City of Austin Open Data)",
                tags=f"texas tx austin usa traffic roadway {loc_name}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_seattle_sdot() -> list[dict[str, Any]]:
    """Seattle DOT (SDOT) Travelers traffic cameras API (~314 locations)."""
    data = _http_get_json(
        "https://web.seattle.gov/Travelers/api/Map/Data?zoomId=13&type=2",
        timeout=_API_TIMEOUT_SECONDS,
    )
    features = data.get("Features", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for feat in features:
        pt = feat.get("PointCoordinate")
        feat_lat, feat_lon = (
            _parse_gps(pt[0], pt[1]) if isinstance(pt, (list, tuple)) and len(pt) >= 2 else (None, None)
        )
        for cam in (feat.get("Cameras") or []):
            if not isinstance(cam, dict):
                continue
            if str(cam.get("Type") or "").lower() != "sdot":
                continue
            img_name = str(cam.get("ImageUrl") or "").strip()
            cid = str(cam.get("Id") or "").strip()
            if not img_name or not cid:
                continue
            img_url = (
                img_name
                if img_name.startswith("https://")
                else f"https://www.seattle.gov/trafficcams/images/{img_name.lstrip('/')}"
            )
            desc = str(cam.get("Description") or f"Seattle Cam {cid}").strip()
            results.append(
                _entry(
                    f"pub-us-sdot-{cid.lower()}",
                    f"Seattle — {desc}",
                    "Seattle",
                    "United States",
                    "North America",
                    "Seattle DOT (SDOT)",
                    img_url,
                    category="traffic",
                    attribution="Official public traffic camera (Seattle DOT)",
                    tags=f"washington wa seattle usa traffic {desc}",
                    curated=False,
                    latitude=feat_lat,
                    longitude=feat_lon,
                )
            )
    return results


def _fetch_wsdot_wa() -> list[dict[str, Any]]:
    """Washington State DOT (WSDOT) statewide highway cameras JSON (~1,710 cams)."""
    data = _http_get_json(
        "https://data.wsdot.wa.gov/travelcenter/Cameras.json",
        timeout=_API_TIMEOUT_SECONDS,
    )
    features = data.get("features", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for feat in features[:400]:
        attrs = feat.get("attributes") or {}
        img_url = str(attrs.get("ImageURL") or "").strip()
        cid = str(attrs.get("CameraID") or "").strip()
        if not cid or not img_url.startswith("https://"):
            continue
        title = str(attrs.get("CameraTitle") or f"WSDOT Cam {cid}").strip()
        city = "Seattle" if any(k in title.lower() for k in ("seattle", "i-5", "i-90", "sr 520", "bellevue", "tacoma")) else "Washington"
        lat, lon = _parse_gps(attrs.get("Latitude"), attrs.get("Longitude"))
        if lat is None:
            geom = feat.get("geometry") or {}
            if isinstance(geom, dict):
                lat, lon = _parse_gps(geom.get("y"), geom.get("x"))
        results.append(
            _entry(
                f"pub-us-wsdot-{cid}",
                f"{city} — {title}",
                city,
                "United States",
                "North America",
                "WSDOT (Washington State DOT)",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (WSDOT)",
                tags=f"washington wa seattle pacific northwest highway traffic {title}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_iowa_dot() -> list[dict[str, Any]]:
    """Iowa DOT 511 ArcGIS live HLS + JPEG traffic cameras (~1,242 cams, 400 fetched)."""
    url = (
        "https://services.arcgis.com/8lRhdTsQyJpO52F1/arcgis/rest/services/"
        "Traffic_Cameras_View/FeatureServer/0/query"
        "?where=1%3D1&outFields=device_id,Desc_,REGION,Route,ImageURL,VideoURL"
        "&outSR=4326&resultRecordCount=400&f=json"
    )
    data = _http_get_json(url, timeout=_API_TIMEOUT_SECONDS)
    feats = data.get("features", []) if isinstance(data, dict) else []
    hls_results: list[dict[str, Any]] = []
    snap_results: list[dict[str, Any]] = []
    for feat in feats:
        a = feat.get("attributes") or {}
        cid = str(a.get("device_id") or "").strip()
        img_url = str(a.get("ImageURL") or "").strip()
        vid_url = str(a.get("VideoURL") or "").strip()
        use_hls = vid_url.startswith("https://") and ".m3u8" in vid_url.lower()
        has_img = img_url.startswith("https://")
        if not cid or (not use_hls and not has_img):
            continue
        city = str(a.get("REGION") or "Iowa").strip()
        desc = str(a.get("Desc_") or a.get("Route") or f"Iowa Cam {cid}").strip()
        geom = feat.get("geometry") or {}
        lat, lon = _parse_gps(geom.get("y") if isinstance(geom, dict) else None, geom.get("x") if isinstance(geom, dict) else None)
        if lat is None:
            lat, lon = _parse_gps(a.get("latitude") or a.get("Latitude"), a.get("longitude") or a.get("Longitude"))
        entry = _entry(
            f"pub-us-ia-{cid.lower()}",
            f"{city} — {desc}",
            city,
            "United States",
            "North America",
            "Iowa DOT 511",
            vid_url if use_hls else img_url,
            snapshot_url=img_url if has_img else vid_url,
            stream_type="hls" if use_hls else "snapshot",
            category="traffic",
            attribution=(
                "Official public live HLS traffic camera (Iowa DOT 511)"
                if use_hls
                else "Official public traffic camera (Iowa DOT 511)"
            ),
            tags=(
                f"iowa ia usa midwest highway hls live video traffic {a.get('Route', '')} {desc}"
                if use_hls
                else f"iowa ia usa midwest highway traffic {a.get('Route', '')} {desc}"
            ),
            curated=False,
            latitude=lat,
            longitude=lon,
        )
        if use_hls:
            hls_results.append(entry)
        else:
            snap_results.append(entry)
    return hls_results + snap_results


def _fetch_deldot_de() -> list[dict[str, Any]]:
    """Delaware DOT (DelDOT) live HLS traffic video cameras (~377 cams)."""
    data = _http_get_json(
        "https://tmc.deldot.gov/json/videocamera.json",
        timeout=_API_TIMEOUT_SECONDS,
    )
    cams = data.get("videoCameras", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for cam in cams:
        if not isinstance(cam, dict) or not cam.get("enabled", True):
            continue
        urls = cam.get("urls") or {}
        hls_url = str(urls.get("m3u8s") or "").strip()
        if not hls_url.startswith("https://"):
            continue
        cid = str(cam.get("id") or len(results)).strip()
        title = str(cam.get("title") or f"DelDOT Cam {cid}").strip()
        county = str(cam.get("county") or "Wilmington").strip()
        city = "Wilmington" if county.lower() in ("new castle", "ncc", "") else county
        lat, lon = _parse_gps(
            cam.get("lat") if cam.get("lat") is not None else cam.get("latitude"),
            cam.get("lon") if cam.get("lon") is not None else cam.get("longitude"),
        )
        results.append(
            _entry(
                f"pub-us-de-{cid.lower()}",
                f"{city} — {title}",
                city,
                "United States",
                "North America",
                "DelDOT (Delaware DOT)",
                hls_url,
                snapshot_url=hls_url,
                stream_type="hls",
                category="traffic",
                attribution="Official public live HLS traffic camera (DelDOT)",
                tags=f"delaware de wilmington i95 usa hls live video traffic {county} {title}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _infer_ibi_city(prefix: str, row: dict[str, Any], vid_url: str, default_city: str) -> str:
    raw = str(row.get("city") or row.get("area") or row.get("county") or "").strip()
    if raw and raw.lower() not in ("n/a", "none", "unknown"):
        return raw
    probe = f"{vid_url} {row.get('roadway', '')} {row.get('location', '')}".lower()
    if prefix == "pub-us-nvroads":
        if "reno" in probe or "mccarran" in probe:
            return "Reno"
        if "winnemucca" in probe:
            return "Winnemucca"
        if "elko" in probe:
            return "Elko"
        return "Las Vegas"
    if prefix == "pub-us-511la":
        if "nor-cam" in probe or "new orleans" in probe:
            return "New Orleans"
        if "shr-cam" in probe or "shreveport" in probe:
            return "Shreveport"
        if "br-cam" in probe or "baton rouge" in probe:
            return "Baton Rouge"
        if "laf-cam" in probe or "lafayette" in probe:
            return "Lafayette"
        if "lc-cam" in probe or "lake charles" in probe:
            return "Lake Charles"
        return "Louisiana"
    return default_city


def _fetch_ibi_511(
    *,
    prefix: str,
    base_url: str,
    provider: str,
    country: str,
    default_city: str,
    state_tags: str,
    length: int = 250,
    allow_hls: bool = False,
) -> list[dict[str, Any]]:
    """Shared fetcher for official IBI 511 government portals (FL511, 511GA, NVroads, 511LA, Ontario 511)."""
    query_obj = {
        "columns": [{"data": None, "name": ""}],
        "order": [],
        "start": 0,
        "length": length,
        "search": {"value": ""},
    }
    qs = urllib.parse.urlencode({"query": json.dumps(query_obj), "lang": "en"})
    url = f"{base_url}/List/GetData/Cameras?{qs}"
    data = _http_get_json(
        url,
        headers={"X-Requested-With": "XMLHttpRequest"},
        timeout=_API_TIMEOUT_SECONDS,
    )
    rows = data.get("data", []) if isinstance(data, dict) else []
    hls_results: list[dict[str, Any]] = []
    snap_results: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        images = [im for im in (row.get("images") or []) if isinstance(im, dict) and not im.get("disabled") and not im.get("blocked")]
        if not images:
            continue
        # Prefer an image entry that exposes an open (non-auth) HLS .m3u8 stream when allow_hls=True
        img_obj = images[0]
        if allow_hls:
            for cand in images:
                cand_vid = str(cand.get("videoUrl") or "").strip()
                if not cand.get("isVideoAuthRequired") and cand_vid.startswith("https://") and ".m3u8" in cand_vid.lower():
                    img_obj = cand
                    break
        img_path = str(img_obj.get("imageUrl") or "").strip()
        vid_url = str(img_obj.get("videoUrl") or "").strip()
        use_hls = (
            allow_hls
            and not img_obj.get("isVideoAuthRequired")
            and vid_url.startswith("https://")
            and ".m3u8" in vid_url.lower()
        )
        if not img_path and not use_hls:
            continue
        img_url = (
            img_path
            if img_path.startswith("https://")
            else (f"{base_url}/{img_path.lstrip('/')}" if img_path else vid_url)
        )
        cid = str(row.get("id") or (len(hls_results) + len(snap_results))).strip()
        city = _infer_ibi_city(prefix, row, vid_url, default_city)
        roadway = str(row.get("roadway") or "").strip()
        location = str(row.get("location") or "").strip()
        if location.lower() in ("n/a", "none"):
            location = ""
        desc = location or roadway or f"Traffic Cam {cid}"
        title = f"{city} — {roadway} {desc}" if roadway and roadway.lower() not in desc.lower() else f"{city} — {desc}"
        lat, lon = _parse_gps(
            row.get("latitude") if row.get("latitude") is not None else row.get("lat"),
            row.get("longitude") if row.get("longitude") is not None else (row.get("lon") if row.get("lon") is not None else row.get("lng")),
        )
        if lat is None and isinstance(row.get("latLng"), dict):
            geog = row["latLng"].get("geography")
            if isinstance(geog, dict):
                lat, lon = _extract_wkt_point(geog.get("wellKnownText"))
        entry = _entry(
            f"{prefix}-{cid}",
            title,
            city,
            country,
            "North America",
            provider,
            vid_url if use_hls else img_url,
            snapshot_url=img_url,
            stream_type="hls" if use_hls else "snapshot",
            category="traffic",
            attribution=(
                f"Official public live HLS traffic camera ({provider})"
                if use_hls
                else f"Official public traffic camera ({provider})"
            ),
            tags=(
                f"{state_tags} hls live video traffic highway {roadway} {row.get('county', '')} {row.get('area', '')}"
                if use_hls
                else f"{state_tags} traffic highway {roadway} {row.get('county', '')} {row.get('area', '')}"
            ),
            curated=False,
            latitude=lat,
            longitude=lon,
        )
        if use_hls:
            hls_results.append(entry)
        else:
            snap_results.append(entry)
    return hls_results + snap_results


def _fetch_fl511_us() -> list[dict[str, Any]]:
    return _fetch_ibi_511(
        prefix="pub-us-fl511",
        base_url="https://fl511.com",
        provider="Florida DOT (FL511)",
        country="United States",
        default_city="Florida",
        state_tags="florida fl miami orlando tampa jacksonville usa",
        length=250,
    )


def _fetch_georgia_511_us() -> list[dict[str, Any]]:
    return _fetch_ibi_511(
        prefix="pub-us-511ga",
        base_url="https://511ga.org",
        provider="Georgia DOT (511GA)",
        country="United States",
        default_city="Atlanta",
        state_tags="georgia ga atlanta savannah usa",
        length=250,
    )


def _fetch_nevada_roads_us() -> list[dict[str, Any]]:
    return _fetch_ibi_511(
        prefix="pub-us-nvroads",
        base_url="https://www.nvroads.com",
        provider="Nevada DOT (NVroads)",
        country="United States",
        default_city="Las Vegas",
        state_tags="nevada nv las vegas reno usa hls",
        length=250,
        allow_hls=True,
    )


def _fetch_louisiana_511_us() -> list[dict[str, Any]]:
    """Louisiana DOTD 511LA keyless live HLS traffic cameras (~336 cams)."""
    return _fetch_ibi_511(
        prefix="pub-us-511la",
        base_url="https://www.511la.org",
        provider="Louisiana DOTD (511LA)",
        country="United States",
        default_city="New Orleans",
        state_tags="louisiana la new orleans baton rouge shreveport lafayette usa hls",
        length=300,
        allow_hls=True,
    )


def _fetch_ontario_511_ca() -> list[dict[str, Any]]:
    return _fetch_ibi_511(
        prefix="pub-ca-511on",
        base_url="https://511on.ca",
        provider="Ontario 511 (MTO)",
        country="Canada",
        default_city="Toronto",
        state_tags="canada ontario toronto ottawa gta highway 401",
        length=300,
    )


def _fetch_drivebc_ca() -> list[dict[str, Any]]:
    """DriveBC (British Columbia) highway webcams JSON API (~1,073 cams)."""
    data = _http_get_json(
        "https://www.drivebc.ca/api/webcams/",
        timeout=_API_TIMEOUT_SECONDS,
        max_bytes=4_500_000,
    )
    if not isinstance(data, list):
        return []
    results: list[dict[str, Any]] = []
    for item in data[:400]:
        if not isinstance(item, dict):
            continue
        if item.get("is_on") is False:
            continue
        cid = str(item.get("id") or "").strip()
        if not cid:
            continue
        links = item.get("links") or {}
        img_path = str(links.get("imageDisplay") or f"/images/{cid}.jpg").strip()
        img_url = img_path if img_path.startswith("https://") else f"https://www.drivebc.ca/{img_path.lstrip('/')}"
        region_name = str(item.get("region_name") or "Vancouver").strip()
        city = "Vancouver" if "lower mainland" in region_name.lower() else region_name
        name = str(item.get("name") or f"BC Highway Cam {cid}").strip()
        hwy = str(item.get("highway_display") or "").strip()
        lat, lon = _extract_geojson_coords(item.get("location"))
        if lat is None:
            lat, lon = _parse_gps(item.get("latitude"), item.get("longitude"))
        results.append(
            _entry(
                f"pub-ca-bc-{cid}",
                f"{city} — {name}",
                city,
                "Canada",
                "North America",
                "DriveBC (BC Ministry of Transportation)",
                img_url,
                category="traffic",
                attribution="Official public highway camera (DriveBC)",
                tags=f"canada british columbia bc vancouver highway traffic {region_name} {hwy}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_calgary_open_ca() -> list[dict[str, Any]]:
    """City of Calgary Open Data traffic cameras JSON API (~219 cams)."""
    data = _http_get_json(
        "https://data.calgary.ca/resource/k7p9-kppz.json?$limit=300",
        timeout=_API_TIMEOUT_SECONDS,
    )
    if not isinstance(data, list):
        return []
    results: list[dict[str, Any]] = []
    for idx, row in enumerate(data):
        if not isinstance(row, dict):
            continue
        cam_url = row.get("camera_url")
        img_url = str(cam_url.get("url") if isinstance(cam_url, dict) else (cam_url or "")).strip()
        if not img_url.startswith("https://"):
            continue
        loc = str(row.get("camera_location") or f"Calgary Cam {idx}").strip()
        quad = str(row.get("quadrant") or "").strip()
        slug = re.sub(r"[^a-z0-9]+", "-", img_url.rsplit("/", 1)[-1].lower()).strip("-") or str(idx)
        lat, lon = _extract_geojson_coords(row.get("point"))
        if lat is None:
            lat, lon = _parse_gps(row.get("latitude"), row.get("longitude"))
        results.append(
            _entry(
                f"pub-ca-yyc-{slug}",
                f"Calgary — {loc}",
                "Calgary",
                "Canada",
                "North America",
                "City of Calgary Open Data",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (City of Calgary Open Data)",
                tags=f"canada alberta calgary traffic {quad} {loc}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


# --- ASIA, OCEANIA, AFRICA ---

def _fetch_hk_td() -> list[dict[str, Any]]:
    """Hong Kong Transport Department open XML feed (~1,015 live Hong Kong traffic cams)."""
    raw = _http_get_bytes(
        "https://static.data.gov.hk/td/traffic-snapshot-images/code/Traffic_Camera_Locations_En.xml",
        timeout=_API_TIMEOUT_SECONDS,
    )
    root = ET.fromstring(raw)
    results: list[dict[str, Any]] = []
    for img_el in root.findall(".//image"):
        key = (img_el.findtext("key") or "").strip()
        url = (img_el.findtext("url") or "").strip()
        if not key or not url.startswith("https://"):
            continue
        desc = (img_el.findtext("description") or f"Traffic Camera {key}").strip()
        district = (img_el.findtext("district") or "").strip()
        hk_region = (img_el.findtext("region") or "").strip()
        lat, lon = _parse_gps(
            img_el.findtext("latitude") or img_el.findtext("wgs84_lat"),
            img_el.findtext("longitude") or img_el.findtext("wgs84_lng"),
        )
        results.append(
            _entry(
                f"pub-hk-td-{key.lower()}",
                f"Hong Kong — {desc}",
                "Hong Kong",
                "Hong Kong",
                "Asia",
                "Hong Kong Transport Department",
                url,
                category="traffic",
                attribution="Official public traffic camera (HKSAR Transport Dept)",
                tags=f"hong kong hk china asia traffic {hk_region} {district} {key}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_singapore_lta() -> list[dict[str, Any]]:
    """Singapore LTA / data.gov.sg open Traffic Images API (no key required)."""
    data = _http_get_json(
        "https://api.data.gov.sg/v1/transport/traffic-images",
        timeout=_API_TIMEOUT_SECONDS,
    )
    items = data.get("items", []) if isinstance(data, dict) else []
    if not items or not isinstance(items[0], dict):
        return []
    cams = items[0].get("cameras") or []
    results: list[dict[str, Any]] = []
    for cam in cams:
        img_url = str(cam.get("image") or "").strip()
        cam_id = str(cam.get("camera_id") or "").strip()
        if not img_url.startswith("https://") or not cam_id:
            continue
        sg_loc = cam.get("location") if isinstance(cam.get("location"), dict) else {}
        lat, lon = _parse_gps(sg_loc.get("latitude"), sg_loc.get("longitude"))
        results.append(
            _entry(
                f"pub-sg-{cam_id}",
                f"Singapore — LTA Traffic Cam #{cam_id}",
                "Singapore",
                "Singapore",
                "Asia",
                "LTA / data.gov.sg",
                img_url,
                category="traffic",
                attribution="Public open-data traffic camera (Singapore LTA)",
                tags=f"singapore asia expressway traffic lta {cam_id}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_au_nsw_livetraffic() -> list[dict[str, Any]]:
    """Transport for NSW Live Traffic GeoJSON API (~253 Sydney & NSW cams)."""
    data = _http_get_json(
        "https://data.livetraffic.com/cameras/traffic-cam.json",
        timeout=_API_TIMEOUT_SECONDS,
    )
    feats = data.get("features", []) if isinstance(data, dict) else []
    results: list[dict[str, Any]] = []
    for feat in feats:
        props = feat.get("properties") or {}
        img_url = str(props.get("href") or "").strip()
        if not img_url.startswith("https://"):
            continue
        cid = re.sub(r"[^a-zA-Z0-9_-]+", "-", str(feat.get("id") or len(results))).strip("-").lower()
        title = str(props.get("title") or "NSW Traffic Cam").strip()
        nsw_reg = str(props.get("region") or "Sydney").strip()
        city = "Sydney" if "syd" in nsw_reg.lower() else nsw_reg
        view = str(props.get("view") or "").strip()
        lat, lon = _extract_geojson_coords(feat.get("geometry"))
        results.append(
            _entry(
                f"pub-au-nsw-{cid}",
                f"{city} — {title}",
                city,
                "Australia",
                "Oceania",
                "Transport for NSW",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (Transport for NSW)",
                tags=f"australia nsw sydney oceania traffic {nsw_reg} {view}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _fetch_nz_nzta() -> list[dict[str, Any]]:
    """Waka Kotahi New Zealand Transport Agency (NZTA) REST XML API (~313 cams)."""
    raw = _http_get_bytes(
        "https://trafficnz.info/service/traffic/rest/4/cameras/all",
        timeout=5.5,
    )
    root = ET.fromstring(raw)
    results: list[dict[str, Any]] = []
    for cam_el in root.findall(".//camera"):
        if (cam_el.findtext("offline") or "").strip().lower() == "true":
            continue
        if (cam_el.findtext("underMaintenance") or "").strip().lower() == "true":
            continue
        cid = (cam_el.findtext("id") or "").strip()
        img_path = (cam_el.findtext("imageUrl") or "").strip()
        if not cid or not img_path:
            continue
        img_url = (
            img_path
            if img_path.startswith("https://")
            else f"https://www.trafficnz.info/{img_path.lstrip('/')}"
        )
        name = (cam_el.findtext("name") or f"NZTA Cam {cid}").strip()
        hwy = (cam_el.findtext("highway") or "").strip()
        desc = (cam_el.findtext("description") or "").strip()
        region_hint = (cam_el.findtext("region") or "").strip()
        city = region_hint or ("Auckland" if "auckland" in desc.lower() else ("Wellington" if "wellington" in desc.lower() else "New Zealand"))
        lat, lon = _parse_gps(
            cam_el.findtext("lat") or cam_el.findtext("latitude"),
            cam_el.findtext("lon") or cam_el.findtext("longitude"),
        )
        results.append(
            _entry(
                f"pub-nz-nzta-{cid}",
                f"{city} — {hwy} {name}".strip() if hwy else f"{city} — {name}",
                city,
                "New Zealand",
                "Oceania",
                "Waka Kotahi NZTA",
                img_url,
                category="traffic",
                attribution="Official public traffic camera (Waka Kotahi NZTA)",
                tags=f"new zealand nz oceania highway traffic {hwy} {desc}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


def _za_city_from_coords(lat: float, lon: float) -> str:
    if lat < -32.0 and lon < 21.0:
        return "Cape Town"
    if -26.8 <= lat <= -25.9 and 27.5 <= lon <= 28.6:
        return "Johannesburg"
    if -25.9 < lat <= -25.4 and 27.8 <= lon <= 28.6:
        return "Pretoria"
    if -30.5 <= lat <= -29.3 and 30.2 <= lon <= 31.4:
        return "Durban"
    if -34.2 <= lat <= -33.6 and 25.2 <= lon <= 26.0:
        return "Gqeberha"
    return "South Africa"


def _fetch_za_sanral_itraffic() -> list[dict[str, Any]]:
    """South Africa SANRAL i-TRAFFIC highway cameras JSON API (~1,242 cams, 250 indexed)."""
    data = _http_get_json(
        "https://www.i-traffic.co.za/map/mapIcons/Cameras",
        timeout=_API_TIMEOUT_SECONDS,
    )
    items = data.get("item2", data) if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    results: list[dict[str, Any]] = []
    # Sample evenly across provinces (Western Cape, Gauteng, KwaZulu-Natal, Eastern Cape)
    step = max(1, len(items) // 250)
    for row in items[::step][:250]:
        if not isinstance(row, dict):
            continue
        item_id = str(row.get("itemId") or "").strip()
        if not item_id:
            continue
        loc = row.get("location")
        lat, lon = 0.0, 0.0
        if isinstance(loc, list) and len(loc) >= 2:
            try:
                lat, lon = float(loc[0]), float(loc[1])
            except (TypeError, ValueError):
                pass
        city = _za_city_from_coords(lat, lon)
        parsed_lat, parsed_lon = _parse_gps(lat, lon)
        img_url = f"https://www.i-traffic.co.za/map/Cctv/{item_id}"
        slug = re.sub(r"[^a-zA-Z0-9_-]+", "-", item_id).strip("-").lower()
        results.append(
            _entry(
                f"pub-za-sanral-{slug}",
                f"{city} — SANRAL Highway Cam {item_id}",
                city,
                "South Africa",
                "Africa & Middle East",
                "SANRAL i-TRAFFIC",
                img_url,
                category="traffic",
                attribution="Official public highway camera (SANRAL i-TRAFFIC)",
                tags=f"south africa africa highway traffic sanral {city}",
                curated=False,
                latitude=parsed_lat,
                longitude=parsed_lon,
            )
        )
    return results


# ---------------------------------------------------------------------------
# Optional Windy Webcams API v3 (only active when WINDY_API_KEY env is set)
# ---------------------------------------------------------------------------

def _is_windy_configured() -> bool:
    return bool(os.environ.get("WINDY_API_KEY", "").strip())


def _map_continent_to_region(country_code: str, continent: str) -> str:
    cc = (country_code or "").upper()
    if cc == "PT":
        return "Portugal & Azores"
    cont = (continent or "").upper()
    mapping = {
        "EU": "Europe",
        "NA": "North America",
        "SA": "South America",
        "AS": "Asia",
        "OC": "Oceania",
        "AF": "Africa & Middle East",
        "AN": "Antarctica & Arctic",
    }
    return mapping.get(cont, "Europe")


def _fetch_windy_v3(query: str = "") -> list[dict[str, Any]]:
    """Query Windy Webcams API v3 when user configures WINDY_API_KEY."""
    api_key = os.environ.get("WINDY_API_KEY", "").strip()
    if not api_key:
        return []
    params: dict[str, str] = {
        "include": "images,location",
        "limit": "30",
    }
    url = "https://api.windy.com/webcams/api/v3/webcams?" + urllib.parse.urlencode(params)
    data = _http_get_json(
        url,
        headers={"x-windy-api-key": api_key},
        timeout=_API_TIMEOUT_SECONDS,
    )
    webcams = data.get("webcams")
    if webcams is None and isinstance(data.get("result"), dict):
        webcams = data["result"].get("webcams")
    if not isinstance(webcams, list):
        return []

    results: list[dict[str, Any]] = []
    for wc in webcams:
        if not isinstance(wc, dict):
            continue
        wid = str(wc.get("webcamId") or wc.get("id") or "").strip()
        if not wid:
            continue
        images = wc.get("images") or {}
        current = images.get("current") or {}
        img_url = str(current.get("preview") or current.get("thumbnail") or "").strip()
        if not img_url.startswith("https://"):
            continue
        loc = wc.get("location") or {}
        city = str(loc.get("city") or loc.get("region") or "Unknown").strip()
        country = str(loc.get("country") or "").strip()
        cc = str(loc.get("country_code") or loc.get("countryCode") or "").strip()
        continent = str(loc.get("continent_code") or loc.get("continentCode") or "").strip()
        title = str(wc.get("title") or f"{city} Webcam").strip()
        lat, lon = _parse_gps(loc.get("latitude"), loc.get("longitude"))
        results.append(
            _entry(
                f"pub-windy-{wid}",
                title,
                city,
                country,
                _map_continent_to_region(cc, continent),
                "Windy Webcams",
                img_url,
                category="scenic",
                attribution="Public webcam via Windy Webcams API v3",
                tags=f"{loc.get('region', '')} {cc}",
                curated=False,
                latitude=lat,
                longitude=lon,
            )
        )
    return results


# ---------------------------------------------------------------------------
# Public API & Smart Source Selection / Ranking
# ---------------------------------------------------------------------------

def list_regions() -> list[str]:
    """Return the ordered list of supported worldwide camera regions."""
    return list(REGIONS)


def get_curated_cameras() -> list[dict[str, Any]]:
    """Return copies of the curated verified camera entries with canonical health/category fields."""
    return [_ensure_health_fields(c) for c in _CURATED_RAW]


def discover_all_public_cameras(
    include_live_apis: bool = True,
    max_workers: int = 12,
    timeout_budget: float | None = None,
) -> list[dict[str, Any]]:
    """Discover public cameras across curated entries and all 25 keyless open-data APIs.

    Deduplicates strictly by `id` and normalized `stream_url`.
    """
    discovered: list[dict[str, Any]] = []
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()

    def _add(cam: dict[str, Any]) -> None:
        cid = str(cam.get("id") or "").strip()
        url_key = str(cam.get("stream_url") or "").strip().lower()
        if not cid or not url_key or cid in seen_ids or url_key in seen_urls:
            return
        seen_ids.add(cid)
        seen_urls.add(url_key)
        discovered.append(_ensure_health_fields(cam))

    for c in _CURATED_RAW:
        _add(c)

    if include_live_apis:
        plan: list[tuple[str, Any, float]] = [
            (key, fn, ttl) for key, (fn, ttl) in _ALL_LIVE_REGISTRY.items()
        ]
        if _is_windy_configured():
            plan.append(("windy_v3", lambda: _fetch_windy_v3(""), _CACHE_TTL_SECONDS))

        if plan:
            workers = max(1, min(int(max_workers), len(plan)))
            pool = concurrent.futures.ThreadPoolExecutor(max_workers=workers)
            timed_out = False
            try:
                fut_map = {
                    pool.submit(_cached_fetch, src_name, fn, ttl=ttl): src_name
                    for src_name, fn, ttl in plan
                }
                by_source: dict[str, list[dict[str, Any]]] = {}
                try:
                    for fut in concurrent.futures.as_completed(fut_map, timeout=timeout_budget):
                        src_name = fut_map[fut]
                        try:
                            cams, ok = fut.result()
                            if ok:
                                by_source[src_name] = cams
                        except Exception:
                            pass
                except concurrent.futures.TimeoutError:
                    timed_out = True
                    for fut in fut_map:
                        fut.cancel()

                for src_name, _, _ in plan:
                    for cam in by_source.get(src_name, ()):
                        _add(cam)
            finally:
                pool.shutdown(wait=not timed_out, cancel_futures=True)

    return discovered


_LIVE_VIDEO_API_KEYS: tuple[str, ...] = (
    "autostrade_it",
    "tfl_london",
    "caltrans_ca",
    "nevada_roads_us",
    "louisiana_511_us",
    "iowa_dot",
    "deldot_de",
)

_ALL_LIVE_REGISTRY: dict[str, tuple[Any, float]] = {
    "autostrade_it": (_fetch_autostrade_it, _AUTOSTRADE_CACHE_TTL_SECONDS),
    "tfl_london": (_fetch_tfl_london, _CACHE_TTL_SECONDS),
    "digitraffic_fi": (_fetch_digitraffic_fi, _CACHE_TTL_SECONDS),
    "iceland_vegagerdin": (_fetch_iceland_vegagerdin, _CACHE_TTL_SECONDS),
    "euskadi_es": (_fetch_euskadi_es, _CACHE_TTL_SECONDS),
    "eismoinfo_lt": (_fetch_eismoinfo_lt, _CACHE_TTL_SECONDS),
    "cita_lu": (_fetch_cita_lu, _CACHE_TTL_SECONDS),
    "opendatahub_a22_it": (_fetch_opendatahub_a22_it, _CACHE_TTL_SECONDS),
    "caltrans_ca": (_fetch_caltrans_ca, _CALTRANS_CACHE_TTL_SECONDS),
    "austin_tx": (_fetch_austin_tx, _CACHE_TTL_SECONDS),
    "seattle_sdot": (_fetch_seattle_sdot, _CACHE_TTL_SECONDS),
    "wsdot_wa": (_fetch_wsdot_wa, _CACHE_TTL_SECONDS),
    "iowa_dot": (_fetch_iowa_dot, _CACHE_TTL_SECONDS),
    "deldot_de": (_fetch_deldot_de, _CACHE_TTL_SECONDS),
    "fl511_us": (_fetch_fl511_us, _CACHE_TTL_SECONDS),
    "georgia_511_us": (_fetch_georgia_511_us, _CACHE_TTL_SECONDS),
    "nevada_roads_us": (_fetch_nevada_roads_us, _CACHE_TTL_SECONDS),
    "louisiana_511_us": (_fetch_louisiana_511_us, _CACHE_TTL_SECONDS),
    "ontario_511_ca": (_fetch_ontario_511_ca, _CACHE_TTL_SECONDS),
    "drivebc_ca": (_fetch_drivebc_ca, _CACHE_TTL_SECONDS),
    "calgary_open_ca": (_fetch_calgary_open_ca, _CACHE_TTL_SECONDS),
    "hk_td": (_fetch_hk_td, _CACHE_TTL_SECONDS),
    "singapore_lta": (_fetch_singapore_lta, _CACHE_TTL_SECONDS),
    "au_nsw_livetraffic": (_fetch_au_nsw_livetraffic, _CACHE_TTL_SECONDS),
    "nz_nzta": (_fetch_nz_nzta, _CACHE_TTL_SECONDS),
    "za_sanral_itraffic": (_fetch_za_sanral_itraffic, _CACHE_TTL_SECONDS),
}


def _normalize_feed_category_filter(feed_category: str) -> str:
    fc = _normalize_text(feed_category).replace(" ", "_").replace("-", "_")
    if fc in ("", "all", "all_active", "active"):
        return ""
    if fc in ("live_on", "live_feed_on", "live_online", "online"):
        return "live_on"
    if fc in ("live_intermittent", "intermittent", "live_feed_intermittent"):
        return "live_intermittent"
    if fc in ("static_refresh", "static", "static_refreshing", "snapshot"):
        return "static_refresh"
    if fc in ("offline_disabled", "offline", "disabled"):
        return "offline_disabled"
    return fc


def _select_live_sources(
    region_norm: str,
    query_norm: str,
    *,
    live_only: bool = False,
    feed_category: str = "",
    country_norm: str = "",
) -> list[tuple[str, Any, float]]:
    """Pick relevant live open-data APIs based on region, query, country, live_only, and feed_category."""
    chosen_keys: list[str] = []

    def add(key: str) -> None:
        if key in _ALL_LIVE_REGISTRY and key not in chosen_keys:
            chosen_keys.append(key)

    if feed_category == "offline_disabled":
        # Disabled cameras live in persisted catalog / extra_cameras; skip live API fanout
        return []

    want_live_only = bool(live_only) or region_norm == "live video" or feed_category in ("live_on", "live_intermittent")
    eff_region = "" if region_norm in ("all", "live video") else region_norm
    want_all = not eff_region
    want_traffic = eff_region == "traffic"

    if want_live_only:
        if eff_region == "europe":
            add("autostrade_it")
            add("tfl_london")
        elif eff_region == "north america":
            for k in ("caltrans_ca", "nevada_roads_us", "louisiana_511_us", "iowa_dot", "deldot_de"):
                add(k)
        elif want_all or want_traffic:
            if feed_category == "live_intermittent":
                add("autostrade_it")
                add("tfl_london")
            for k in _LIVE_VIDEO_API_KEYS:
                add(k)
    elif want_all and not query_norm:
        for k in (
            "autostrade_it",
            "tfl_london",
            "caltrans_ca",
            "nevada_roads_us",
            "louisiana_511_us",
            "iowa_dot",
            "deldot_de",
            "digitraffic_fi",
            "iceland_vegagerdin",
            "hk_td",
            "singapore_lta",
            "au_nsw_livetraffic",
            "ontario_511_ca",
            "drivebc_ca",
            "za_sanral_itraffic",
        ):
            add(k)
    elif want_traffic:
        for k in (
            "autostrade_it",
            "tfl_london",
            "caltrans_ca",
            "nevada_roads_us",
            "louisiana_511_us",
            "iowa_dot",
            "deldot_de",
            "digitraffic_fi",
            "euskadi_es",
            "eismoinfo_lt",
            "cita_lu",
            "opendatahub_a22_it",
            "austin_tx",
            "seattle_sdot",
            "ontario_511_ca",
            "drivebc_ca",
            "hk_td",
            "singapore_lta",
            "au_nsw_livetraffic",
            "za_sanral_itraffic",
        ):
            add(k)
    elif eff_region == "europe":
        for k in (
            "autostrade_it",
            "tfl_london",
            "digitraffic_fi",
            "iceland_vegagerdin",
            "euskadi_es",
            "eismoinfo_lt",
            "cita_lu",
            "opendatahub_a22_it",
        ):
            add(k)
    elif eff_region == "north america":
        for k in (
            "caltrans_ca",
            "nevada_roads_us",
            "louisiana_511_us",
            "iowa_dot",
            "deldot_de",
            "seattle_sdot",
            "austin_tx",
            "ontario_511_ca",
            "drivebc_ca",
            "fl511_us",
            "georgia_511_us",
            "calgary_open_ca",
        ):
            add(k)
    elif eff_region == "asia":
        add("hk_td")
        add("singapore_lta")
    elif eff_region == "oceania":
        add("au_nsw_livetraffic")
        add("nz_nzta")
    elif eff_region == "africa & middle east":
        add("za_sanral_itraffic")

    routing_probe = " ".join(p for p in (query_norm, country_norm) if p).strip()
    if routing_probe:
        query_routing: list[tuple[tuple[str, ...], tuple[str, ...]]] = [
            (("london", "londres", "uk", "united kingdom", "england", "britain", "tfl"), ("tfl_london",)),
            (("finland", "helsinki", "espoo", "tampere", "turku", "lapland", "suomi"), ("digitraffic_fi",)),
            (("iceland", "reykjavik", "keflavik", "akureyri"), ("iceland_vegagerdin",)),
            (("spain", "espana", "espanha", "bilbao", "basque", "euskadi", "san sebastian", "vitoria"), ("euskadi_es",)),
            (("lithuania", "vilnius", "kaunas", "klaipeda", "lietuva"), ("eismoinfo_lt",)),
            (("luxembourg", "luxemburg", "cita"), ("cita_lu",)),
            (("italy", "italia", "autostrade", "autostrada", "milan", "milano", "rome", "roma", "naples", "napoli", "florence", "firenze", "bologna", "genoa", "genova", "turin", "torino", "venice", "venezia", "bari", "padua", "padova", "bergamo", "brescia", "brenner", "bolzano", "trento", "verona", "a22", "a56", "a1", "a4", "a14"), ("autostrade_it", "opendatahub_a22_it")),
            (("usa", "us", "united states", "america", "eua"), ("caltrans_ca", "nevada_roads_us", "louisiana_511_us", "iowa_dot", "deldot_de", "seattle_sdot", "austin_tx")),
            (("california", "san francisco", "los angeles", "san diego", "sacramento", "oakland", "caltrans", "bay area", "hollywood", "orange county", "eureka", "fresno", "san luis obispo", "salinas", "stockton", "san bernardino", "sf", "la"), ("caltrans_ca",)),
            (("austin", "texas", "tx"), ("austin_tx",)),
            (("seattle", "washington", "wa", "tacoma", "bellevue", "spokane"), ("seattle_sdot",)),
            (("wsdot",), ("seattle_sdot", "wsdot_wa")),
            (("iowa", "des moines", "sioux city", "cedar rapids", "council bluffs"), ("iowa_dot",)),
            (("delaware", "wilmington", "dover", "deldot", "bethany beach"), ("deldot_de",)),
            (("florida", "miami", "orlando", "tampa", "jacksonville", "sarasota", "fl511"), ("fl511_us",)),
            (("georgia", "atlanta", "savannah", "511ga"), ("georgia_511_us",)),
            (("nevada", "las vegas", "vegas", "reno", "winnemucca", "nvroads"), ("nevada_roads_us",)),
            (("louisiana", "new orleans", "baton rouge", "shreveport", "lafayette", "511la"), ("louisiana_511_us",)),
            (("ontario", "toronto", "ottawa", "hamilton", "mississauga", "401", "canada"), ("ontario_511_ca",)),
            (("vancouver", "british columbia", "bc", "kelowna", "victoria", "drivebc", "canada"), ("drivebc_ca",)),
            (("calgary", "alberta", "yyc", "canada"), ("calgary_open_ca",)),
            (("hong kong", "hk", "kowloon", "wan chai", "central"), ("hk_td",)),
            (("singapore", "sg", "lta"), ("singapore_lta",)),
            (("sydney", "australia", "nsw", "wollongong", "newcastle"), ("au_nsw_livetraffic",)),
            (("new zealand", "nz", "auckland", "wellington", "christchurch", "queenstown", "nzta"), ("nz_nzta",)),
            (("south africa", "cape town", "johannesburg", "pretoria", "durban", "gqeberha", "sanral", "africa"), ("za_sanral_itraffic",)),
            (("hls", "live", "video", "mp4", "stream", "livestream", "intermittent"), _LIVE_VIDEO_API_KEYS),
            (("traffic", "highway", "motorway", "autoestrada", "trafego", "transito"), ("autostrade_it", "tfl_london", "caltrans_ca", "nevada_roads_us", "louisiana_511_us", "iowa_dot", "deldot_de", "digitraffic_fi", "austin_tx", "seattle_sdot", "ontario_511_ca", "hk_td", "au_nsw_livetraffic", "nz_nzta")),
        ]
        probe_token_set = set(re.split(r"[\s,/+-]+", routing_probe))
        matched_hint = False
        for hints, api_keys in query_routing:
            if any((h in routing_probe if " " in h else h in probe_token_set) for h in hints):
                matched_hint = True
                for k in api_keys:
                    if not want_live_only or k in _LIVE_VIDEO_API_KEYS:
                        add(k)
        if want_all and query_norm and not matched_hint:
            fallback_keys = (
                _LIVE_VIDEO_API_KEYS
                if want_live_only
                else ("autostrade_it", "tfl_london", "caltrans_ca", "nevada_roads_us", "louisiana_511_us", "deldot_de", "digitraffic_fi", "iceland_vegagerdin", "hk_td", "singapore_lta", "au_nsw_livetraffic", "seattle_sdot", "ontario_511_ca", "drivebc_ca")
            )
            for k in fallback_keys:
                add(k)

    selected: list[tuple[str, Any, float]] = [
        (k, _ALL_LIVE_REGISTRY[k][0], _ALL_LIVE_REGISTRY[k][1])
        for k in chosen_keys
    ]
    if _is_windy_configured() and not want_live_only:
        selected.append(("windy_v3", lambda: _fetch_windy_v3(query_norm), _CACHE_TTL_SECONDS))
    return selected


def _matches_region_and_live(
    cam: dict[str, Any],
    region_norm: str,
    *,
    live_only: bool = False,
) -> bool:
    if live_only and not _is_live_video(cam):
        return False
    if region_norm and region_norm not in ("all", "live video"):
        if region_norm == "traffic":
            if _normalize_text(cam.get("category", "")) != "traffic":
                return False
        elif _normalize_text(cam.get("region", "")) != region_norm:
            return False
    return True


def _token_matches_fields(tok: str, fields: dict[str, Any]) -> bool:
    """Return True if `tok` matches as a word, prefix, or substring in `fields`."""
    if not tok:
        return False
    if tok in fields["haystack_words"]:
        return True
    # Avoid spurious 1-2 char substring matches inside unrelated words (e.g. "uk" in "fukuoka")
    if len(tok) <= 2:
        return any(w == tok for w in fields["haystack_words"])
    return tok in fields["haystack"]


def _score_query_match(
    cam: dict[str, Any],
    query_norm: str,
    query_tokens: list[str],
) -> tuple[int, int, tuple[int, int, int, int, int]]:
    """Evaluate tokenized multi-word relevance score.

    Ranking hierarchy:
      exact city/country > prefix > all-tokens match > partial token match.

    Returns:
      `(matched_count, matched_non_mod_count, sort_key_tuple)`
    """
    fields = _search_fields(cam)
    city = fields["city"]
    country = fields["country"]
    name = fields["name"]
    city_words = fields["city_words"]
    country_words = fields["country_words"]
    name_words = fields["name_words"]
    provider_words = fields["provider_words"]
    haystack_words = fields["haystack_words"]

    matched_count = 0
    matched_non_mod_count = 0
    score = 0

    # Exact full-query city or country match (including bilingual aliases)
    if query_norm:
        if city == query_norm or query_norm in city_words:
            score += 300
        elif country == query_norm or query_norm in country_words:
            score += 220

    for tok in query_tokens:
        if not _token_matches_fields(tok, fields):
            continue
        matched_count += 1
        if tok not in _MODIFIER_TOKENS:
            matched_non_mod_count += 1

        # Weighted per-field scoring: exact city/country > prefix > word > substring
        if tok == city or tok in city_words:
            score += 130
        elif city.startswith(tok) or any(w.startswith(tok) for w in city_words):
            score += 80
        elif len(tok) >= 3 and tok in city:
            score += 45

        if tok == country or tok in country_words:
            score += 105
        elif country.startswith(tok) or any(w.startswith(tok) for w in country_words):
            score += 65

        if tok in name_words:
            score += 55
        elif name.startswith(tok) or any(w.startswith(tok) for w in name_words):
            score += 40
        elif len(tok) >= 3 and tok in name:
            score += 25

        if tok in provider_words or any(w.startswith(tok) for w in provider_words):
            score += 35

        if tok == fields["feed_category"] or tok == fields["stream_type"]:
            score += 50
        elif tok in haystack_words:
            score += 20
        else:
            score += 10

    all_matched = 1 if (query_tokens and matched_count == len(query_tokens)) else 0
    if all_matched:
        score += 500
    else:
        score += matched_non_mod_count * 90 + matched_count * 25

    feed_cat = fields["feed_category"]
    feed_priority = {
        "live_on": 3,
        "live_intermittent": 2,
        "static_refresh": 1,
        "offline_disabled": 0,
    }.get(feed_cat, 1)

    if feed_cat == "live_on":
        score += 35
    elif feed_cat == "live_intermittent":
        score += 20
    elif feed_cat == "static_refresh":
        score += 5
    else:
        score -= 50

    is_curated = 1 if cam.get("_curated") else 0
    if is_curated:
        score += 25

    sort_key = (all_matched, matched_non_mod_count, score, feed_priority, is_curated)
    return matched_count, matched_non_mod_count, sort_key


def _matches_filter(
    cam: dict[str, Any],
    query_tokens: list[str],
    region_norm: str,
    *,
    live_only: bool = False,
) -> bool:
    """Backwards-compatible filter helper."""
    if not _matches_region_and_live(cam, region_norm, live_only=live_only):
        return False
    if not query_tokens:
        return True
    fields = _search_fields(cam)
    return all(_token_matches_fields(tok, fields) for tok in query_tokens)


def _relevance_score(cam: dict[str, Any], query_norm: str, query_tokens: list[str]) -> tuple[int, int, int, int, int]:
    """Higher tuple = better search match (exact city/country > prefix > all-tokens > partial)."""
    _, _, sort_key = _score_query_match(cam, query_norm, query_tokens)
    return sort_key


def _interleave_diverse(
    cameras: list[dict[str, Any]],
    *,
    key_fn: Any,
    ordered_keys: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Round-robin interleave cameras across buckets so no single region/country dominates."""
    buckets: dict[str, list[dict[str, Any]]] = {}
    for cam in cameras:
        k = key_fn(cam)
        buckets.setdefault(k, []).append(cam)
    keys = list(ordered_keys) if ordered_keys else list(buckets.keys())
    for k in buckets:
        if k not in keys:
            keys.append(k)
    out: list[dict[str, Any]] = []
    while any(buckets.values()):
        for k in keys:
            if buckets.get(k):
                out.append(buckets[k].pop(0))
    return out


def _interleave_by_country(
    cameras: list[dict[str, Any]],
    *,
    ordered_countries: list[str] | None = None,
) -> list[dict[str, Any]]:
    """Country-diversified round-robin ranking: balances countries first, and providers/cities within each country."""
    if len(cameras) <= 1:
        return list(cameras)
    by_country: dict[str, list[dict[str, Any]]] = {}
    for cam in cameras:
        ckey = _normalize_text(cam.get("country") or cam.get("region") or "world")
        by_country.setdefault(ckey, []).append(cam)

    # Inside each country, keep curated entries ahead of API entries and rotate across provider+city
    balanced_buckets: dict[str, list[dict[str, Any]]] = {}
    for ckey, items in by_country.items():
        cur = [c for c in items if c.get("_curated")]
        api = [c for c in items if not c.get("_curated")]
        cur_div = _interleave_diverse(
            cur,
            key_fn=lambda c: (_normalize_text(c.get("provider", "")), _normalize_text(c.get("city", ""))),
        )
        api_div = _interleave_diverse(
            api,
            key_fn=lambda c: (_normalize_text(c.get("provider", "")), _normalize_text(c.get("city", ""))),
        )
        balanced_buckets[ckey] = cur_div + api_div

    keys = [k for k in (ordered_countries or _DIVERSE_COUNTRY_ORDER) if k in balanced_buckets]
    for k in balanced_buckets:
        if k not in keys:
            keys.append(k)

    out: list[dict[str, Any]] = []
    while any(balanced_buckets.values()):
        for k in keys:
            bucket = balanced_buckets.get(k)
            if bucket:
                out.append(bucket.pop(0))
    return out


def _compute_country_facets(cameras: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Return sorted [{'name': country, 'count': n}, ...] descending by count."""
    counts: dict[str, int] = {}
    display_names: dict[str, str] = {}
    for cam in cameras:
        raw_country = str(cam.get("country") or "").strip()
        if not raw_country:
            continue
        norm = _normalize_text(raw_country)
        if not norm:
            continue
        counts[norm] = counts.get(norm, 0) + 1
        display_names.setdefault(norm, raw_country)
    ranked = sorted(counts.items(), key=lambda kv: (-kv[1], display_names[kv[0]].lower()))
    return [{"name": display_names[k], "count": cnt} for k, cnt in ranked]


def _is_camera_visible(
    cam: dict[str, Any],
    *,
    feed_cat_filter: str,
    include_disabled: bool,
) -> bool:
    fc = cam.get("feed_category") or classify_feed_category(cam)
    is_off = bool(cam.get("disabled")) or (cam.get("transmitting") is False) or fc == "offline_disabled"
    if feed_cat_filter == "offline_disabled":
        return is_off
    if feed_cat_filter in ("live_on", "live_intermittent", "static_refresh"):
        return (not is_off) and (fc == feed_cat_filter)
    if feed_cat_filter:
        return fc == feed_cat_filter
    if not include_disabled and is_off:
        return False
    return True


def search_public_cameras(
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
    """Search curated verified public cameras + live free open-data APIs + persisted catalog.

    Args:
        query: Tokenized, accent-insensitive, bilingual alias-aware search across name,
            city, country, region, provider, category, feed_category, and stream_type.
        region: Optional region name from `list_regions()` ("" or "All" for all,
            "Live Video" for continuous HLS/MJPEG/MP4 livestreams only,
            "Traffic" for official traffic cameras worldwide).
        limit: Maximum number of cameras returned (default 60, clamped to 1..200).
        live_apis: Whether to also query live open-data government APIs.
        live_only: When True (or when region is "Live Video"), restrict results
            strictly to continuous live video streams (hls/mjpeg/video).
        feed_category: Optional feed category filter:
            `"live_on" | "live_intermittent" | "static_refresh" | "offline_disabled" | ""`.
        include_disabled: When False (default) and `feed_category != "offline_disabled"`,
            hides disabled/non-transmitting cameras so users only see working feeds.
        extra_cameras: Optional list of cameras (e.g. from `PublicCatalogEngine.get_merged_cameras()`)
            whose health status overlays matching curated/API entries and whose newly discovered
            cameras are included in search results.
        country: Optional country filter (e.g. `"Portugal"`, `"Italy"`, `"Japan"`).

    Returns:
        Dictionary with `cameras`, `regions`, `countries`, `total`, `live_video_count`,
        `feed_category_counts`, `sources`, and `windy_configured`.
    """
    try:
        clamped_limit = max(1, min(200, int(limit)))
    except (TypeError, ValueError):
        clamped_limit = 60

    raw_query_norm = _normalize_text(query)
    query_norm = _expand_query_aliases(raw_query_norm)
    query_tokens = [tok for tok in re.split(r"[\s,/+-]+", query_norm) if tok]
    region_norm = _normalize_text(region)
    country_norm = _normalize_country_filter(country)
    feed_cat_filter = _normalize_feed_category_filter(feed_category)
    effective_live_only = bool(live_only) or region_norm == "live video"
    effective_region = "" if region_norm in ("all", "live video") else region_norm

    active_sources: list[str] = ["curated_verified"]
    live_cameras: list[dict[str, Any]] = []

    if live_apis:
        plan = _select_live_sources(
            region_norm,
            query_norm,
            live_only=effective_live_only,
            feed_category=feed_cat_filter,
            country_norm=country_norm,
        )
        if plan:
            with concurrent.futures.ThreadPoolExecutor(max_workers=min(14, len(plan))) as pool:
                fut_map = {
                    pool.submit(_cached_fetch, src_name, fn, ttl=ttl): src_name
                    for src_name, fn, ttl in plan
                }
                by_source: dict[str, tuple[list[dict[str, Any]], bool]] = {}
                for fut in concurrent.futures.as_completed(fut_map):
                    src_name = fut_map[fut]
                    try:
                        by_source[src_name] = fut.result()
                    except Exception:
                        by_source[src_name] = ([], False)

                for src_name, _, _ in plan:
                    cams, ok = by_source.get(src_name, ([], False))
                    if ok:
                        active_sources.append(src_name)
                        live_cameras.extend(cams)

    # Index extra_cameras for fast health-state overlay AND additional discovered cameras
    extra_by_id: dict[str, dict[str, Any]] = {}
    extra_by_url: dict[str, dict[str, Any]] = {}
    extra_list: list[dict[str, Any]] = []
    if extra_cameras:
        active_sources.append("persisted_catalog")
        for item in extra_cameras:
            if not isinstance(item, dict):
                continue
            cid = str(item.get("id") or "").strip()
            surl = str(item.get("stream_url") or "").strip()
            if not cid or not surl:
                continue
            norm_item = _ensure_health_fields(item)
            extra_by_id[cid] = norm_item
            extra_by_url[surl.lower()] = norm_item
            extra_list.append(norm_item)

    def _apply_overlay(cam: dict[str, Any]) -> dict[str, Any]:
        cid = str(cam.get("id") or "").strip()
        url_key = str(cam.get("stream_url") or "").strip().lower()
        overlay = extra_by_id.get(cid) or extra_by_url.get(url_key)
        return _merge_health_overlay(cam, overlay)

    curated_enriched = [_apply_overlay(c) for c in _CURATED_RAW]
    live_enriched = [_apply_overlay(c) for c in live_cameras]

    # Separate extra_list into newly discovered cameras not already in curated/live
    known_ids = {c["id"] for c in curated_enriched} | {c["id"] for c in live_enriched}
    known_urls = {c["stream_url"].strip().lower() for c in curated_enriched} | {
        c["stream_url"].strip().lower() for c in live_enriched
    }
    extra_only = [
        c
        for c in extra_list
        if c["id"] not in known_ids and c["stream_url"].strip().lower() not in known_urls
    ]

    api_plus_extra = live_enriched + extra_only

    curated_live = [c for c in curated_enriched if _is_live_video(c)]
    curated_snap = [c for c in curated_enriched if not _is_live_video(c)]
    api_live = [c for c in api_plus_extra if _is_live_video(c)]
    api_snap = [c for c in api_plus_extra if not _is_live_video(c)]

    if not query_tokens and not country_norm and not effective_region:
        live_diverse = _interleave_by_country(
            curated_live + api_live,
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        snap_non_traffic = _interleave_by_country(
            [c for c in curated_snap if c.get("category") != "traffic"],
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        snap_traffic = _interleave_by_country(
            [c for c in curated_snap if c.get("category") == "traffic"] + api_snap,
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        snap_blended: list[dict[str, Any]] = []
        i_nt = i_tr = 0
        while i_nt < len(snap_non_traffic) or i_tr < len(snap_traffic):
            for _ in range(2):
                if i_nt < len(snap_non_traffic):
                    snap_blended.append(snap_non_traffic[i_nt])
                    i_nt += 1
            if i_tr < len(snap_traffic):
                snap_blended.append(snap_traffic[i_tr])
                i_tr += 1
        candidates = live_diverse + snap_blended
    elif not query_tokens and effective_region == "traffic":
        live_tr = _interleave_by_country(
            [c for c in (curated_live + api_live) if c.get("category") == "traffic"],
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        snap_tr = _interleave_by_country(
            [c for c in (curated_snap + api_snap) if c.get("category") == "traffic"],
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        candidates = live_tr + snap_tr
    elif not query_tokens:
        live_reg = _interleave_by_country(
            curated_live + api_live,
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        snap_reg = _interleave_by_country(
            curated_snap + api_snap,
            ordered_countries=_DIVERSE_COUNTRY_ORDER,
        )
        candidates = live_reg + snap_reg
    else:
        candidates = curated_enriched + api_plus_extra

    # Deduplicate across curated + live APIs + persisted catalog by ID and normalized stream_url
    seen_ids: set[str] = set()
    seen_urls: set[str] = set()
    scoped: list[dict[str, Any]] = []

    for cam in candidates:
        if not _matches_region_and_live(cam, effective_region, live_only=effective_live_only):
            continue
        cid = cam["id"]
        url_key = cam["stream_url"].strip().lower()
        if cid in seen_ids or url_key in seen_urls:
            continue
        seen_ids.add(cid)
        seen_urls.add(url_key)
        scoped.append(cam)

    # Apply tokenized multi-word accent-insensitive query matching with weighted relevance
    if query_tokens:
        scored_items: list[tuple[dict[str, Any], int, int, tuple[int, int, int, int, int]]] = []
        for cam in scoped:
            m_cnt, m_non_mod, sk = _score_query_match(cam, query_norm, query_tokens)
            if m_cnt > 0:
                scored_items.append((cam, m_cnt, m_non_mod, sk))

        total_tokens = len(query_tokens)
        non_mod_tokens = [t for t in query_tokens if t not in _MODIFIER_TOKENS]

        tier1 = [item for item in scored_items if item[1] == total_tokens]
        tier1_has_visible = any(
            _is_camera_visible(item[0], feed_cat_filter=feed_cat_filter, include_disabled=include_disabled)
            for item in tier1
        )

        if tier1 and tier1_has_visible:
            selected_scored = tier1
        elif total_tokens >= 2:
            if non_mod_tokens:
                # Tier 2a: cameras matching all non-modifier tokens (e.g. "lisboa live" -> Lisbon cams)
                tier2a = [item for item in scored_items if item[2] == len(non_mod_tokens)]
                if tier2a:
                    selected_scored = tier2a
                elif len(non_mod_tokens) >= 2:
                    # Tier 2b: partial match on at least one non-modifier token
                    selected_scored = [item for item in scored_items if item[2] >= 1]
                else:
                    selected_scored = tier1
            else:
                # All tokens were modifiers (e.g. "static intermittent")
                selected_scored = [item for item in scored_items if item[1] >= 1]
        else:
            selected_scored = tier1

        selected_scored.sort(key=lambda item: item[3], reverse=True)
        query_matched = [item[0] for item in selected_scored]
    else:
        # In browse mode, keep active feeds ahead of offline_disabled while preserving diversity
        active_order = [c for c in scoped if c["feed_category"] != "offline_disabled"]
        offline_order = [c for c in scoped if c["feed_category"] == "offline_disabled"]
        query_matched = active_order + offline_order

    # Compute available countries across current query + region + feed_category slice BEFORE country filter
    visible_before_country = [
        cam
        for cam in query_matched
        if _is_camera_visible(
            cam,
            feed_cat_filter=feed_cat_filter,
            include_disabled=include_disabled,
        )
    ]
    countries_facet = _compute_country_facets(visible_before_country)

    # Apply optional country filter
    if country_norm:
        country_matched = [
            cam
            for cam in query_matched
            if _normalize_text(cam.get("country", "")) == country_norm
        ]
    else:
        country_matched = query_matched

    # Compute feed_category_counts across query + region + country matched set BEFORE category/disabled hiding
    feed_category_counts: dict[str, int] = {
        "live_on": 0,
        "live_intermittent": 0,
        "static_refresh": 0,
        "offline_disabled": 0,
    }
    for cam in country_matched:
        fc = cam.get("feed_category") or classify_feed_category(cam)
        if fc in feed_category_counts:
            feed_category_counts[fc] += 1

    matched_raw = [
        cam
        for cam in country_matched
        if _is_camera_visible(
            cam,
            feed_cat_filter=feed_cat_filter,
            include_disabled=include_disabled,
        )
    ]

    live_video_count = sum(1 for c in matched_raw if _is_live_video(c))
    matched_public = [_public_record(c) for c in matched_raw[:clamped_limit]]
    return {
        "cameras": matched_public,
        "regions": list_regions(),
        "countries": countries_facet,
        "total": len(matched_raw),
        "live_video_count": live_video_count,
        "feed_category_counts": feed_category_counts,
        "sources": active_sources,
        "windy_configured": _is_windy_configured(),
    }


def get_public_camera(
    camera_id: str,
    *,
    extra_cameras: list[dict[str, Any]] | None = None,
) -> dict[str, Any] | None:
    """Look up a single public camera by ID from persisted catalog, curated catalog, or cached live feeds."""
    target = str(camera_id or "").strip()
    if not target:
        return None

    extra_hit: dict[str, Any] | None = None
    if extra_cameras:
        for cam in extra_cameras:
            if isinstance(cam, dict) and str(cam.get("id") or "").strip() == target:
                extra_hit = cam
                break

    for cam in _CURATED_RAW:
        if cam["id"] == target:
            return _public_record(_merge_health_overlay(cam, extra_hit))

    with _cache_lock:
        for _, items in _api_cache.values():
            for cam in items:
                if cam["id"] == target:
                    return _public_record(_merge_health_overlay(cam, extra_hit))

    if extra_hit is not None:
        return _public_record(extra_hit)
    return None
