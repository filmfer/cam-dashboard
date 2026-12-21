(() => {
  "use strict";

  const EVENTS_STORAGE_KEY = "camguard_analytics_events_v1";
  const CONFIGS_STORAGE_KEY = "camguard_analytics_configs_v1";
  const SAVED_REPORTS_STORAGE_KEY = "camguard_saved_reports_v1";
  const MAX_EVENT_AGE_SEC = 7200; // keep 2h locally so 1h rolling window is always exact
  const CSV_HEADERS = [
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
    "note"
  ];
  const WINDOW_DEFS = [
    { key: "1m", sec: 60 },
    { key: "15m", sec: 900 },
    { key: "30m", sec: 1800 },
    { key: "1h", sec: 3600 }
  ];

  const ALL_CLASSES = [
    "person",
    "car",
    "bus",
    "truck",
    "motorbike"
  ];

  const CLASS_META = {
    person: { label: "Person", group: "people", color: "#f472b6" },
    car: { label: "Car", group: "vehicles", color: "#38bdf8" },
    bus: { label: "Bus", group: "vehicles", color: "#a855f7" },
    truck: { label: "Truck", group: "vehicles", color: "#f59e0b" },
    motorbike: { label: "Motorbike", group: "vehicles", color: "#2dd4bf" }
  };

  const IN_FRAME_CHIP_ORDER = ["car", "bus", "truck", "motorbike", "person"];

  const DEFAULT_CONFIG = {
    line: { x1: 0.15, y1: 0.55, x2: 0.85, y2: 0.55 },
    invert_direction: false,
    count_people: true,
    count_vehicles: true,
    confidence: 0.28,
    estimate_subtypes: false
  };

  const CLOUD_BACKEND_TOOLTIP = "Run ./start.sh locally for 24/7 headless counting";

  /* ------------------------------ Utilities ---------------------------------- */

  function qs(id) {
    return document.getElementById(id);
  }

  function clamp(val, min, max) {
    return Math.max(min, Math.min(max, val));
  }

  function cloneConfig(cfg) {
    const src = cfg && typeof cfg === "object" ? cfg : {};
    const l = src.line && typeof src.line === "object" ? src.line : DEFAULT_CONFIG.line;
    return {
      line: {
        x1: clamp(Number.isFinite(Number(l.x1)) ? Number(l.x1) : DEFAULT_CONFIG.line.x1, 0.02, 0.98),
        y1: clamp(Number.isFinite(Number(l.y1)) ? Number(l.y1) : DEFAULT_CONFIG.line.y1, 0.02, 0.98),
        x2: clamp(Number.isFinite(Number(l.x2)) ? Number(l.x2) : DEFAULT_CONFIG.line.x2, 0.02, 0.98),
        y2: clamp(Number.isFinite(Number(l.y2)) ? Number(l.y2) : DEFAULT_CONFIG.line.y2, 0.02, 0.98)
      },
      invert_direction: Boolean(src.invert_direction),
      count_people: src.count_people !== undefined ? Boolean(src.count_people) : true,
      count_vehicles: src.count_vehicles !== undefined ? Boolean(src.count_vehicles) : true,
      confidence: clamp(
        Number.isFinite(Number(src.confidence)) ? Number(src.confidence) : DEFAULT_CONFIG.confidence,
        0.15,
        0.85
      ),
      estimate_subtypes: false
    };
  }

  function normalizeClass(raw) {
    const low = String(raw || "").trim().toLowerCase();
    if (low === "motorcycle" || low === "scooter" || low === "moped") return "motorbike";
    if (low === "pedestrian" || low === "human") return "person";
    if (low === "suv" || low === "pickup" || low === "van" || low === "crossover" || low === "sedan") return "car";
    if (low === "lorry" || low === "semi" || low === "trailer") return "truck";
    if (CLASS_META[low]) return low;
    return "car";
  }

  function formatTimeShort(tsSec) {
    const d = new Date(tsSec * 1000);
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
  }

  function parseOptionalCoord(val, min, max) {
    if (val === undefined || val === null || val === "") return null;
    const num = Number(val);
    if (!Number.isFinite(num) || num < min || num > max) return null;
    return Math.round(num * 1000000) / 1000000;
  }

  function formatGpsShort(lat, lon) {
    const nLat = parseOptionalCoord(lat, -90, 90);
    const nLon = parseOptionalCoord(lon, -180, 180);
    if (nLat === null || nLon === null) return "";
    return `${nLat.toFixed(4)}, ${nLon.toFixed(4)}`;
  }

  function toEpochSec(rawTs) {
    if (typeof rawTs === "number" && Number.isFinite(rawTs)) {
      return rawTs > 1e12 ? rawTs / 1000 : rawTs;
    }
    if (typeof rawTs === "string" && rawTs.trim()) {
      const asNum = Number(rawTs);
      if (Number.isFinite(asNum)) return asNum > 1e12 ? asNum / 1000 : asNum;
      const ms = Date.parse(rawTs);
      if (!Number.isNaN(ms)) return ms / 1000;
    }
    return Date.now() / 1000;
  }

  function formatSavedTimestamp(rawTs) {
    const d = new Date(toEpochSec(rawTs) * 1000);
    if (Number.isNaN(d.getTime())) return "Just now";
    const mon = d.toLocaleString(undefined, { month: "short" });
    const day = String(d.getDate()).padStart(2, "0");
    const hh = String(d.getHours()).padStart(2, "0");
    const mm = String(d.getMinutes()).padStart(2, "0");
    const ss = String(d.getSeconds()).padStart(2, "0");
    return `${mon} ${day}, ${hh}:${mm}:${ss}`;
  }

  function parseMaybeJson(val, fallback) {
    if (val && typeof val === "object") return val;
    if (typeof val === "string" && val.trim()) {
      try {
        const parsed = JSON.parse(val);
        if (parsed && typeof parsed === "object") return parsed;
      } catch {
        // ignore
      }
    }
    return fallback;
  }

  function normalizeReportRecord(raw) {
    const src = raw && typeof raw === "object" ? raw : {};
    const windows = parseMaybeJson(src.windows !== undefined ? src.windows : src.windows_json, makeEmptyWindows());
    const inFrame = parseMaybeJson(src.in_frame !== undefined ? src.in_frame : src.in_frame_json, makeEmptyInFrame());
    return {
      id: src.id !== undefined && src.id !== null ? src.id : `local-${Date.now()}-${Math.floor(Math.random() * 10000)}`,
      saved_at: toEpochSec(src.saved_at),
      camera_id: String(src.camera_id || ""),
      camera_name: String(src.camera_name || src.camera_id || "Camera"),
      location: String(src.location || ""),
      latitude: parseOptionalCoord(src.latitude, -90, 90),
      longitude: parseOptionalCoord(src.longitude, -180, 180),
      engine: String(src.engine || ""),
      windows: windows || makeEmptyWindows(),
      in_frame: inFrame || makeEmptyInFrame(),
      note: String(src.note || "")
    };
  }

  function csvSafeCell(val, isNumeric = false) {
    if (val === undefined || val === null || val === "") return "";
    if (isNumeric) {
      const num = Number(val);
      return Number.isFinite(num) ? String(num) : "";
    }
    let s = String(val);
    if (/^[=+\-@\t\r]/.test(s)) {
      s = `'${s}`;
    }
    return /[",\r\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
  }

  function makeEmptyWindow() {
    const byType = {};
    ALL_CLASSES.forEach((cls) => {
      byType[cls] = { in: 0, out: 0, total: 0 };
    });
    return {
      in: 0,
      out: 0,
      total: 0,
      vehicles: { in: 0, out: 0, total: 0 },
      people: { in: 0, out: 0, total: 0 },
      by_type: byType
    };
  }

  function makeEmptyWindows() {
    return {
      "1m": makeEmptyWindow(),
      "15m": makeEmptyWindow(),
      "30m": makeEmptyWindow(),
      "1h": makeEmptyWindow()
    };
  }

  function refineVehicleClass(label, _bbox, _estimateSubtypes = false) {
    return normalizeClass(label);
  }

  function busDominatesTruck(scoreBus, scoreTruck, confidence = 0.28) {
    const busMin = Math.max(0.50, (Number(confidence) || 0.28) + 0.18);
    return Number(scoreBus || 0) >= busMin && Number(scoreBus || 0) >= Number(scoreTruck || 0) * 1.45;
  }

  function resolve_coco_vehicle_class(scores, confidence = 0.28) {
    const conf = Math.max(0, Number(confidence) || 0);
    let sPerson = 0;
    let sCar = 0;
    let sMoto = 0;
    let sBus = 0;
    let sTruck = 0;

    if (scores && typeof scores === "object") {
      if (Array.isArray(scores) || ArrayBuffer.isView(scores)) {
        sPerson = scores.length > 0 && Number.isFinite(Number(scores[0])) ? Math.max(0, Number(scores[0])) : 0;
        sCar = scores.length > 2 && Number.isFinite(Number(scores[2])) ? Math.max(0, Number(scores[2])) : 0;
        sMoto = scores.length > 3 && Number.isFinite(Number(scores[3])) ? Math.max(0, Number(scores[3])) : 0;
        sBus = scores.length > 5 && Number.isFinite(Number(scores[5])) ? Math.max(0, Number(scores[5])) : 0;
        sTruck = scores.length > 7 && Number.isFinite(Number(scores[7])) ? Math.max(0, Number(scores[7])) : 0;
      } else {
        const pick = (name, cid) => {
          const raw =
            scores[name] !== undefined
              ? scores[name]
              : scores[cid] !== undefined
                ? scores[cid]
                : scores[String(cid)];
          const num = Number(raw);
          return Number.isFinite(num) && num > 0 ? num : 0;
        };
        sPerson = pick("person", 0);
        sCar = pick("car", 2);
        sMoto = pick("motorbike", 3);
        sBus = pick("bus", 5);
        sTruck = pick("truck", 7);
      }
    }

    if (Math.max(sPerson, sCar, sMoto, sBus, sTruck) < conf) return null;

    const maxVeh4 = Math.max(sCar, sBus, sTruck);

    // 1. Person or motorbike is the clear winner (>= confidence and higher than car/bus/truck)
    if (sPerson >= conf && sPerson >= sMoto && sPerson > maxVeh4) {
      return { obj_class: "person", confidence: sPerson };
    }
    if (sMoto >= conf && sMoto > sPerson && sMoto > maxVeh4) {
      return { obj_class: "motorbike", confidence: sMoto };
    }

    // 2. Car clearly leads over both bus and truck
    if (sCar >= conf && sCar > sBus && sCar > sTruck) {
      return { obj_class: "car", confidence: sCar };
    }

    // 3. Heavy vehicles (bus vs truck) disambiguation on the same anchor box
    if (busDominatesTruck(sBus, sTruck, conf)) {
      return { obj_class: "bus", confidence: sBus };
    }

    if (sTruck >= conf || sBus >= conf) {
      // Avoid classifying large SUVs/vans as trucks/buses when car score is strong
      if (sCar >= conf && sCar >= sTruck * 0.90 && sTruck < 0.42) {
        return { obj_class: "car", confidence: sCar };
      }
      return { obj_class: "truck", confidence: Math.max(sTruck, sBus * 0.90) };
    }

    if (sCar >= conf) {
      return { obj_class: "car", confidence: sCar };
    }
    return null;
  }

  function resolveTrackConsensusClass(classVotes, fallbackClass = "car") {
    if (!classVotes || typeof classVotes !== "object") return fallbackClass;

    const vPerson = Math.max(0, Number(classVotes.person || 0) || 0);
    const vMoto = Math.max(0, Number(classVotes.motorbike || 0) || 0);
    const vCar = Math.max(0, Number(classVotes.car || 0) || 0);
    const vBus = Math.max(0, Number(classVotes.bus || 0) || 0);
    const vTruck = Math.max(0, Number(classVotes.truck || 0) || 0);

    const busQualified = vBus > vTruck * 1.35 && vBus >= 0.55;

    const effVotes = {};
    if (vPerson > 0) effVotes.person = vPerson;
    if (vMoto > 0) effVotes.motorbike = vMoto;
    if (vCar > 0) effVotes.car = vCar;

    if (busQualified) {
      effVotes.bus = vBus;
      if (vTruck > 0) effVotes.truck = vTruck;
    } else if (vTruck > 0 || vBus > 0) {
      effVotes.truck = vTruck + vBus;
    }

    const order = ["person", "motorbike", "car", "truck", "bus"];
    let bestCls = fallbackClass;
    let bestScore = -1;
    for (let i = 0; i < order.length; i += 1) {
      const cls = order[i];
      if (effVotes[cls] !== undefined && effVotes[cls] > bestScore) {
        bestScore = effVotes[cls];
        bestCls = cls;
      }
    }
    return bestCls;
  }

  function makeEmptyInFrame() {
    const byType = {};
    ALL_CLASSES.forEach((cls) => {
      byType[cls] = 0;
    });
    return {
      total: 0,
      vehicles: 0,
      people: 0,
      by_type: byType
    };
  }

  function computeInFrameSummary(activeTracks, backendInFrame) {
    const summary = makeEmptyInFrame();
    if (backendInFrame && typeof backendInFrame === "object") {
      const bType = backendInFrame.by_type && typeof backendInFrame.by_type === "object"
        ? backendInFrame.by_type
        : null;
      if (bType) {
        for (const rawKey of Object.keys(bType)) {
          const val = Math.max(0, Number(bType[rawKey] || 0) || 0);
          if (val <= 0) continue;
          const cls = normalizeClass(rawKey);
          summary.by_type[cls] = (summary.by_type[cls] || 0) + val;
        }
        let veh = 0;
        let ppl = 0;
        ALL_CLASSES.forEach((cls) => {
          const cnt = summary.by_type[cls] || 0;
          if (CLASS_META[cls].group === "people") ppl += cnt;
          else veh += cnt;
        });
        summary.vehicles = Number.isFinite(Number(backendInFrame.vehicles)) ? Number(backendInFrame.vehicles) : veh;
        summary.people = Number.isFinite(Number(backendInFrame.people)) ? Number(backendInFrame.people) : ppl;
        summary.total = Number.isFinite(Number(backendInFrame.total))
          ? Number(backendInFrame.total)
          : summary.vehicles + summary.people;
        return summary;
      }
      if (Number.isFinite(Number(backendInFrame.total))) {
        summary.vehicles = Math.max(0, Number(backendInFrame.vehicles || 0) || 0);
        summary.people = Math.max(0, Number(backendInFrame.people || 0) || 0);
        summary.total = Math.max(0, Number(backendInFrame.total || 0) || 0);
        return summary;
      }
    }

    const list = Array.isArray(activeTracks) ? activeTracks : [];
    for (let i = 0; i < list.length; i += 1) {
      const tr = list[i];
      if (!tr) continue;
      const cls = normalizeClass(tr.obj_class);
      summary.by_type[cls] = (summary.by_type[cls] || 0) + 1;
      summary.total += 1;
      if (CLASS_META[cls] && CLASS_META[cls].group === "people") {
        summary.people += 1;
      } else {
        summary.vehicles += 1;
      }
    }
    return summary;
  }

  /* ------------------------ Persistent Local Event Store --------------------- */

  const LocalStore = {
    _eventsCache: null,
    _configsCache: null,

    _loadEventsMap() {
      if (this._eventsCache) return this._eventsCache;
      try {
        const raw = window.localStorage.getItem(EVENTS_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : {};
        this._eventsCache = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
      } catch {
        this._eventsCache = {};
      }
      return this._eventsCache;
    },

    _saveEventsMap() {
      try {
        window.localStorage.setItem(EVENTS_STORAGE_KEY, JSON.stringify(this._eventsCache || {}));
      } catch {
        // ignore quota errors
      }
    },

    _loadConfigsMap() {
      if (this._configsCache) return this._configsCache;
      try {
        const raw = window.localStorage.getItem(CONFIGS_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : {};
        this._configsCache = parsed && typeof parsed === "object" && !Array.isArray(parsed) ? parsed : {};
      } catch {
        this._configsCache = {};
      }
      return this._configsCache;
    },

    _saveConfigsMap() {
      try {
        window.localStorage.setItem(CONFIGS_STORAGE_KEY, JSON.stringify(this._configsCache || {}));
      } catch {
        // ignore quota errors
      }
    },

    getConfig(camId) {
      const map = this._loadConfigsMap();
      return cloneConfig(map[camId]);
    },

    saveConfig(camId, config) {
      const map = this._loadConfigsMap();
      map[camId] = cloneConfig(config);
      this._saveConfigsMap();
    },

    getEvents(camId, nowSec = Date.now() / 1000) {
      const map = this._loadEventsMap();
      const list = Array.isArray(map[camId]) ? map[camId] : [];
      const cutoff = nowSec - MAX_EVENT_AGE_SEC;
      let needsPrune = false;
      for (let i = 0; i < list.length; i += 1) {
        if (!list[i] || typeof list[i].ts !== "number" || list[i].ts < cutoff) {
          needsPrune = true;
          break;
        }
      }
      if (needsPrune) {
        const fresh = list.filter((e) => e && typeof e.ts === "number" && e.ts >= cutoff);
        map[camId] = fresh;
        this._saveEventsMap();
        return fresh;
      }
      return list;
    },

    recordCrossing(camId, direction, objClass, confidence = 0.75, trackId = 0, tsSec = Date.now() / 1000) {
      const dir = direction === "out" ? "out" : "in";
      const cls = normalizeClass(objClass);
      const map = this._loadEventsMap();
      const list = this.getEvents(camId, tsSec);
      const evt = {
        ts: tsSec,
        direction: dir,
        obj_class: cls,
        confidence: Math.round(clamp(confidence, 0, 1) * 100) / 100,
        track_id: Number(trackId) || 0
      };
      list.push(evt);
      map[camId] = list;
      this._saveEventsMap();
      return evt;
    },

    resetCamera(camId) {
      const map = this._loadEventsMap();
      map[camId] = [];
      this._saveEventsMap();
    },

    getAllEventsMap(nowSec = Date.now() / 1000) {
      const map = this._loadEventsMap();
      const out = {};
      for (const cid of Object.keys(map)) {
        const list = this.getEvents(cid, nowSec);
        if (list.length > 0) out[cid] = list;
      }
      return out;
    },

    computeWindows(camId, nowSec = Date.now() / 1000) {
      const events = this.getEvents(camId, nowSec);
      const windows = makeEmptyWindows();
      for (let i = 0; i < events.length; i += 1) {
        const evt = events[i];
        const age = nowSec - evt.ts;
        if (age < -5 || age > 3600) continue;
        const dir = evt.direction === "out" ? "out" : "in";
        const cls = normalizeClass(evt.obj_class);
        const group = CLASS_META[cls] ? CLASS_META[cls].group : "vehicles";

        for (let wIdx = 0; wIdx < WINDOW_DEFS.length; wIdx += 1) {
          const def = WINDOW_DEFS[wIdx];
          if (age <= def.sec) {
            const bucket = windows[def.key];
            bucket[dir] += 1;
            bucket.total += 1;
            bucket[group][dir] += 1;
            bucket[group].total += 1;
            bucket.by_type[cls][dir] += 1;
            bucket.by_type[cls].total += 1;
          }
        }
      }
      return windows;
    }
  };

  /* --------------------- Persistent Saved Reports Store ---------------------- */

  const SavedReportsStore = {
    _cache: null,

    _load() {
      if (Array.isArray(this._cache)) return this._cache;
      try {
        const raw = window.localStorage.getItem(SAVED_REPORTS_STORAGE_KEY);
        const parsed = raw ? JSON.parse(raw) : [];
        this._cache = Array.isArray(parsed) ? parsed.map((r) => normalizeReportRecord(r)) : [];
      } catch {
        this._cache = [];
      }
      return this._cache;
    },

    _save() {
      try {
        window.localStorage.setItem(SAVED_REPORTS_STORAGE_KEY, JSON.stringify(this._cache || []));
      } catch {
        // ignore quota errors
      }
    },

    list(cameraId = null) {
      const all = this._load().slice().sort((a, b) => (b.saved_at || 0) - (a.saved_at || 0));
      if (!cameraId) return all;
      return all.filter((r) => r.camera_id === cameraId);
    },

    add(reportInput) {
      const list = this._load();
      const rec = normalizeReportRecord({
        ...reportInput,
        id: reportInput && reportInput.id !== undefined ? reportInput.id : Date.now() + Math.floor(Math.random() * 1000),
        saved_at: reportInput && reportInput.saved_at ? reportInput.saved_at : Date.now() / 1000
      });
      list.unshift(rec);
      if (list.length > 500) list.length = 500;
      this._cache = list;
      this._save();
      return rec;
    },

    remove(reportId) {
      const target = String(reportId);
      const list = this._load();
      const next = list.filter((r) => String(r.id) !== target);
      const removed = next.length !== list.length;
      this._cache = next;
      if (removed) this._save();
      return removed;
    }
  };

  /* -------------------- Pure-JS Line-Crossing Multi-Tracker ------------------ */

  function signedSide(line, cx, cy) {
    return (line.x2 - line.x1) * (cy - line.y1) - (line.y2 - line.y1) * (cx - line.x1);
  }

  function segmentsIntersect(ax, ay, bx, by, cx, cy, dx, dy) {
    const pad = 0.025;
    const vx = dx - cx;
    const vy = dy - cy;
    const len = Math.hypot(vx, vy) || 1;
    const ex1 = cx - (vx / len) * pad;
    const ey1 = cy - (vy / len) * pad;
    const ex2 = dx + (vx / len) * pad;
    const ey2 = dy + (vy / len) * pad;

    const ccw = (p1x, p1y, p2x, p2y, p3x, p3y) =>
      (p3y - p1y) * (p2x - p1x) > (p2y - p1y) * (p3x - p1x);

    const d1 = ccw(ax, ay, ex1, ey1, ex2, ey2) !== ccw(bx, by, ex1, ey1, ex2, ey2);
    const d2 = ccw(ax, ay, bx, by, ex1, ey1) !== ccw(ax, ay, bx, by, ex2, ey2);
    return d1 && d2;
  }

  function computeIoU(a, b) {
    const x1 = Math.max(a[0], b[0]);
    const y1 = Math.max(a[1], b[1]);
    const x2 = Math.min(a[2], b[2]);
    const y2 = Math.min(a[3], b[3]);
    const interW = Math.max(0, x2 - x1);
    const interH = Math.max(0, y2 - y1);
    const inter = interW * interH;
    if (inter <= 0) return 0;
    const areaA = Math.max(0.00001, (a[2] - a[0]) * (a[3] - a[1]));
    const areaB = Math.max(0.00001, (b[2] - b[0]) * (b[3] - b[1]));
    return inter / (areaA + areaB - inter);
  }

  function classifyMotionGeometry(bbox, _density, speed) {
    const w = Math.max(0.001, bbox[2] - bbox[0]);
    const h = Math.max(0.001, bbox[3] - bbox[1]);
    const area = w * h;
    const ar = w / h;

    // People: narrow upright silhouettes or small slow upright shapes
    if ((ar < 0.72 && area < 0.068) || (ar < 0.88 && area < 0.013 && speed < 0.3)) {
      return { objClass: "person", confidence: clamp(0.62 + (0.72 - Math.min(ar, 0.72)) * 0.4, 0.55, 0.88) };
    }
    // Heavy vehicle: large or elongated moving silhouette defaults to truck (not bus)
    if (
      area >= 0.085 ||
      (area >= 0.062 && ar >= 1.75) ||
      (w >= 0.34 && h >= 0.16 && area >= 0.095)
    ) {
      return { objClass: "truck", confidence: 0.72 };
    }
    // Motorbike: compact fast mover
    if (area < 0.03 && ar >= 0.62 && ar <= 1.5 && speed >= 0.38) {
      return { objClass: "motorbike", confidence: 0.65 };
    }
    // Standard Car
    return { objClass: "car", confidence: 0.74 };
  }

  class LineCrossingTracker {
    constructor(config) {
      this.config = cloneConfig(config);
      this.nextId = 1;
      this.tracks = new Map();
      this.maxMissed = 12;
      this.maxDist = 0.24;
    }

    updateConfig(nextConfig) {
      this.config = cloneConfig(nextConfig);
    }

    reset() {
      this.tracks.clear();
      this.nextId = 1;
    }

    update(detections, nowSec, isMotionShape = false) {
      const line = this.config.line;
      const events = [];
      const detList = Array.isArray(detections) ? detections : [];
      const trackIds = Array.from(this.tracks.keys());

      // Velocity-predicted centroid + IoU matching so fast highway vehicles AND stopped vehicles keep IDs cleanly
      const pairs = [];
      for (let ti = 0; ti < trackIds.length; ti += 1) {
        const tid = trackIds[ti];
        const tr = this.tracks.get(tid);
        const stepScale = Math.min(tr.missed + 1, 4);
        const predCx = clamp(tr.cx + tr.vx * stepScale, 0, 1);
        const predCy = clamp(tr.cy + tr.vy * stepScale, 0, 1);
        const predBbox = [
          tr.bbox[0] + tr.vx * stepScale,
          tr.bbox[1] + tr.vy * stepScale,
          tr.bbox[2] + tr.vx * stepScale,
          tr.bbox[3] + tr.vy * stepScale
        ];
        const trGroup = CLASS_META[tr.obj_class] ? CLASS_META[tr.obj_class].group : "vehicles";

        for (let di = 0; di < detList.length; di += 1) {
          const det = detList[di];
          const detCls = normalizeClass(det.obj_class);
          const detGroup = CLASS_META[detCls] ? CLASS_META[detCls].group : "vehicles";
          // A person track must never take over a vehicle detection, or the reverse. Motion shapes
          // are exempt: their class is only a guess from box geometry and speed.
          if (detGroup !== trGroup && !(isMotionShape && !det.fromModel)) continue;
          const cx = (det.bbox[0] + det.bbox[2]) * 0.5;
          const cy = (det.bbox[1] + det.bbox[3]) * 0.5;
          const predDist = Math.hypot(cx - predCx, cy - predCy);
          const rawDist = Math.hypot(cx - tr.cx, cy - tr.cy);
          const dist = Math.min(predDist, rawDist);
          const iou = Math.max(computeIoU(tr.bbox, det.bbox), computeIoU(predBbox, det.bbox));
          if (iou >= 0.05 || dist <= this.maxDist) {
            const classBonus = detGroup === trGroup ? (detCls === tr.obj_class ? 0.22 : 0.1) : -0.06;
            const score = iou * 2.4 + Math.max(0, this.maxDist - dist) * 3.2 + classBonus;
            pairs.push({ tid, di, score });
          }
        }
      }
      pairs.sort((a, b) => b.score - a.score);

      const matchedTracks = new Set();
      const matchedDets = new Set();

      for (let i = 0; i < pairs.length; i += 1) {
        const { tid, di } = pairs[i];
        if (matchedTracks.has(tid) || matchedDets.has(di)) continue;
        matchedTracks.add(tid);
        matchedDets.add(di);

        const tr = this.tracks.get(tid);
        const det = detList[di];
        const prevCx = tr.cx;
        const prevCy = tr.cy;
        const cx = (det.bbox[0] + det.bbox[2]) * 0.5;
        const cy = (det.bbox[1] + det.bbox[3]) * 0.5;
        const dt = Math.max(0.03, nowSec - tr.lastSeen);
        const moveDist = Math.hypot(cx - prevCx, cy - prevCy);
        const instSpeed = moveDist / dt;
        tr.speed = tr.speed * 0.65 + instSpeed * 0.35;

        // Update per-step velocity (dampen quickly when vehicle is stopped so boxes stay rock-steady)
        const stepCount = Math.max(1, tr.missed + 1);
        const instVx = (cx - prevCx) / stepCount;
        const instVy = (cy - prevCy) / stepCount;
        if (Math.hypot(instVx, instVy) < 0.004) {
          tr.vx *= 0.4;
          tr.vy *= 0.4;
        } else {
          tr.vx = tr.vx * 0.55 + instVx * 0.45;
          tr.vy = tr.vy * 0.55 + instVy * 0.45;
        }

        let cls = det.obj_class;
        let conf = det.confidence || 0.7;
        if (isMotionShape && !det.fromModel) {
          const refined = classifyMotionGeometry(det.bbox, det.density || 0.6, tr.speed);
          cls = refined.objClass;
          conf = refined.confidence;
        } else {
          cls = refineVehicleClass(cls, det.bbox, false);
        }

        // Confidence-weighted multi-frame consensus voting with heavy-vehicle sanity check
        if (!tr.class_votes || typeof tr.class_votes !== "object") {
          tr.class_votes = {};
        }
        const voteWeight = Math.max(0.05, Number(conf) || 0.05);
        tr.class_votes[cls] = (tr.class_votes[cls] || 0) + voteWeight;
        const bestCls = resolveTrackConsensusClass(tr.class_votes, tr.obj_class || cls);

        tr.prevCx = prevCx;
        tr.prevCy = prevCy;
        tr.cx = cx;
        tr.cy = cy;
        tr.bbox = det.bbox;
        tr.obj_class = bestCls;
        tr.confidence = conf;
        tr.missed = 0;
        tr.hits += 1;
        tr.lastSeen = nowSec;
        tr.trail.push([cx, cy]);
        if (tr.trail.length > 10) tr.trail.shift();

        // Check line crossing once track has at least 2 observations and genuine movement
        const prevSide = signedSide(line, prevCx, prevCy);
        const currSide = signedSide(line, cx, cy);
        if (
          !tr.crossed &&
          tr.hits >= 2 &&
          moveDist >= 0.003 &&
          prevSide !== 0 &&
          currSide !== 0 &&
          ((prevSide < 0 && currSide > 0) || (prevSide > 0 && currSide < 0)) &&
          segmentsIntersect(prevCx, prevCy, cx, cy, line.x1, line.y1, line.x2, line.y2)
        ) {
          let dir = prevSide < 0 && currSide > 0 ? "in" : "out";
          if (this.config.invert_direction) {
            dir = dir === "in" ? "out" : "in";
          }
          const group = CLASS_META[tr.obj_class] ? CLASS_META[tr.obj_class].group : "vehicles";
          const allowed =
            (group === "people" && this.config.count_people) ||
            (group === "vehicles" && this.config.count_vehicles);

          tr.crossed = true;
          tr.crossedDir = dir;
          if (allowed) {
            events.push({
              track_id: tr.id,
              direction: dir,
              obj_class: tr.obj_class,
              confidence: tr.confidence,
              bbox: tr.bbox.slice(),
              cx,
              cy
            });
          }
        }
      }

      // Create new tracks for unmatched detections
      for (let di = 0; di < detList.length; di += 1) {
        if (matchedDets.has(di)) continue;
        const det = detList[di];
        const cx = (det.bbox[0] + det.bbox[2]) * 0.5;
        const cy = (det.bbox[1] + det.bbox[3]) * 0.5;
        let cls = det.obj_class;
        let conf = det.confidence || 0.7;
        if (isMotionShape && !det.fromModel) {
          const initial = classifyMotionGeometry(det.bbox, det.density || 0.6, 0.25);
          cls = initial.objClass;
          conf = initial.confidence;
        } else {
          cls = refineVehicleClass(cls, det.bbox, false);
        }
        const id = this.nextId;
        this.nextId += 1;
        const initialVotes = { [cls]: Math.max(0.05, Number(conf) || 0.05) };
        const consensusCls = resolveTrackConsensusClass(initialVotes, cls);
        this.tracks.set(id, {
          id,
          bbox: det.bbox.slice(),
          cx,
          cy,
          prevCx: cx,
          prevCy: cy,
          vx: 0,
          vy: 0,
          obj_class: consensusCls,
          confidence: conf,
          class_votes: initialVotes,
          speed: 0,
          missed: 0,
          hits: 1,
          crossed: false,
          crossedDir: null,
          lastSeen: nowSec,
          trail: [[cx, cy]]
        });
      }

      // Age out unmatched tracks
      for (const tid of trackIds) {
        if (matchedTracks.has(tid)) continue;
        const tr = this.tracks.get(tid);
        if (!tr) continue;
        tr.missed += 1;
        if (tr.missed > this.maxMissed) {
          this.tracks.delete(tid);
        }
      }

      const activeTracks = [];
      for (const tr of this.tracks.values()) {
        if (tr.missed > 3) continue;
        const group = CLASS_META[tr.obj_class] ? CLASS_META[tr.obj_class].group : "vehicles";
        if (group === "people" && !this.config.count_people) continue;
        if (group === "vehicles" && !this.config.count_vehicles) continue;
        activeTracks.push({
          id: tr.id,
          obj_class: tr.obj_class,
          confidence: Math.round(tr.confidence * 100) / 100,
          bbox: tr.bbox.slice(),
          cx: tr.cx,
          cy: tr.cy,
          crossed: tr.crossed,
          trail: tr.trail.slice()
        });
      }

      return { events, activeTracks, inFrame: computeInFrameSummary(activeTracks, null) };
    }
  }

  /* ------------------ Pure-JS Motion Blob Detector (160x90) ------------------ */

  class MotionBlobDetector {
    constructor() {
      this.w = 160;
      this.h = 90;
      this.gw = 80;
      this.gh = 45;
      this.canvas = document.createElement("canvas");
      this.canvas.width = this.w;
      this.canvas.height = this.h;
      this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
      this.bg = null;
      this.gray = new Float32Array(this.w * this.h);
      this.grid = new Uint8Array(this.gw * this.gh);
      this.clean = new Uint8Array(this.gw * this.gh);
      this.dilated = new Uint8Array(this.gw * this.gh);
      this.visited = new Uint8Array(this.gw * this.gh);
      this.queue = new Int32Array(this.gw * this.gh);
      this.frameCount = 0;
    }

    reset() {
      this.bg = null;
      this.frameCount = 0;
    }

    detectFromElement(mediaEl, confidence = 0.35) {
      if (!mediaEl || !this.ctx) return { ok: false, tainted: false, detections: [] };
      const natW = mediaEl.videoWidth || mediaEl.naturalWidth || 0;
      const natH = mediaEl.videoHeight || mediaEl.naturalHeight || 0;
      if (natW < 8 || natH < 8) {
        return { ok: false, tainted: false, detections: [] };
      }

      let imageData;
      try {
        this.ctx.drawImage(mediaEl, 0, 0, this.w, this.h);
        imageData = this.ctx.getImageData(0, 0, this.w, this.h);
      } catch (err) {
        const isTaint = err && (err.name === "SecurityError" || String(err.message || "").toLowerCase().includes("tainted"));
        return { ok: false, tainted: Boolean(isTaint), detections: [] };
      }

      const data = imageData.data;
      const totalPx = this.w * this.h;
      for (let i = 0, p = 0; i < totalPx; i += 1, p += 4) {
        this.gray[i] = data[p] * 0.299 + data[p + 1] * 0.587 + data[p + 2] * 0.114;
      }

      if (!this.bg) {
        this.bg = new Float32Array(this.gray);
        this.frameCount = 1;
        return { ok: true, tainted: false, detections: [] };
      }

      this.frameCount += 1;
      // Lower confidence => more sensitive (lower diff threshold)
      const diffThresh = 14 + Math.round(clamp(confidence, 0.15, 0.85) * 40);
      let activePx = 0;

      // Downsample 160x90 foreground diff into 80x45 grid
      this.grid.fill(0);
      for (let gy = 0; gy < this.gh; gy += 1) {
        const y0 = gy * 2;
        const row0 = y0 * this.w;
        const row1 = (y0 + 1) * this.w;
        for (let gx = 0; gx < this.gw; gx += 1) {
          const x0 = gx * 2;
          let hits = 0;
          const idxs = [row0 + x0, row0 + x0 + 1, row1 + x0, row1 + x0 + 1];
          for (let k = 0; k < 4; k += 1) {
            const idx = idxs[k];
            const diff = Math.abs(this.gray[idx] - this.bg[idx]);
            if (diff >= diffThresh) {
              hits += 1;
              activePx += 1;
              this.bg[idx] = this.bg[idx] * 0.985 + this.gray[idx] * 0.015;
            } else {
              this.bg[idx] = this.bg[idx] * 0.935 + this.gray[idx] * 0.065;
            }
          }
          if (hits >= 2) {
            this.grid[gy * this.gw + gx] = 1;
          }
        }
      }

      // Guard against sudden global exposure/scene cuts
      if (activePx > totalPx * 0.55) {
        for (let i = 0; i < totalPx; i += 1) {
          this.bg[i] = this.bg[i] * 0.65 + this.gray[i] * 0.35;
        }
        return { ok: true, tainted: false, detections: [] };
      }

      // Warmup first 3 frames for stable background
      if (this.frameCount < 3) {
        return { ok: true, tainted: false, detections: [] };
      }

      // Denoise: keep cells with >= 2 active 8-neighbors
      this.clean.fill(0);
      for (let gy = 1; gy < this.gh - 1; gy += 1) {
        const row = gy * this.gw;
        for (let gx = 1; gx < this.gw - 1; gx += 1) {
          const idx = row + gx;
          if (!this.grid[idx]) continue;
          const n =
            this.grid[idx - this.gw - 1] +
            this.grid[idx - this.gw] +
            this.grid[idx - this.gw + 1] +
            this.grid[idx - 1] +
            this.grid[idx + 1] +
            this.grid[idx + this.gw - 1] +
            this.grid[idx + this.gw] +
            this.grid[idx + this.gw + 1];
          if (n >= 2) this.clean[idx] = 1;
        }
      }

      // 3x3 Dilation to connect vehicle windshields/wheels
      this.dilated.fill(0);
      for (let gy = 1; gy < this.gh - 1; gy += 1) {
        const row = gy * this.gw;
        for (let gx = 1; gx < this.gw - 1; gx += 1) {
          const idx = row + gx;
          if (!this.clean[idx]) continue;
          this.dilated[idx - this.gw - 1] = 1;
          this.dilated[idx - this.gw] = 1;
          this.dilated[idx - this.gw + 1] = 1;
          this.dilated[idx - 1] = 1;
          this.dilated[idx] = 1;
          this.dilated[idx + 1] = 1;
          this.dilated[idx + this.gw - 1] = 1;
          this.dilated[idx + this.gw] = 1;
          this.dilated[idx + this.gw + 1] = 1;
        }
      }

      // BFS 8-connected components
      this.visited.fill(0);
      const minCells = Math.max(4, Math.round(5 + confidence * 12));
      const rawBoxes = [];

      for (let gy = 0; gy < this.gh; gy += 1) {
        for (let gx = 0; gx < this.gw; gx += 1) {
          const start = gy * this.gw + gx;
          if (!this.dilated[start] || this.visited[start]) continue;

          let head = 0;
          let tail = 0;
          this.queue[tail] = start;
          tail += 1;
          this.visited[start] = 1;

          let minX = gx;
          let maxX = gx;
          let minY = gy;
          let maxY = gy;
          let cellCount = 0;

          while (head < tail) {
            const cur = this.queue[head];
            head += 1;
            const cy = Math.floor(cur / this.gw);
            const cx = cur - cy * this.gw;
            cellCount += 1;
            if (cx < minX) minX = cx;
            if (cx > maxX) maxX = cx;
            if (cy < minY) minY = cy;
            if (cy > maxY) maxY = cy;

            for (let dy = -1; dy <= 1; dy += 1) {
              const ny = cy + dy;
              if (ny < 0 || ny >= this.gh) continue;
              const nrow = ny * this.gw;
              for (let dx = -1; dx <= 1; dx += 1) {
                if (dx === 0 && dy === 0) continue;
                const nx = cx + dx;
                if (nx < 0 || nx >= this.gw) continue;
                const nidx = nrow + nx;
                if (this.dilated[nidx] && !this.visited[nidx]) {
                  this.visited[nidx] = 1;
                  this.queue[tail] = nidx;
                  tail += 1;
                }
              }
            }
          }

          if (cellCount < minCells) continue;
          const bw = maxX - minX + 1;
          const bh = maxY - minY + 1;
          const boxArea = bw * bh;
          if (boxArea > this.gw * this.gh * 0.55) continue;

          rawBoxes.push({
            bbox: [
              minX / this.gw,
              minY / this.gh,
              (maxX + 1) / this.gw,
              (maxY + 1) / this.gh
            ],
            density: clamp(cellCount / Math.max(1, boxArea), 0.1, 1.0),
            fromModel: false,
            obj_class: "car",
            confidence: 0.7
          });
        }
      }

      // Merge overlapping boxes
      const merged = [];
      for (let i = 0; i < rawBoxes.length; i += 1) {
        const cur = rawBoxes[i];
        let combined = false;
        for (let j = 0; j < merged.length; j += 1) {
          const prev = merged[j];
          if (computeIoU(prev.bbox, cur.bbox) > 0.22) {
            prev.bbox = [
              Math.min(prev.bbox[0], cur.bbox[0]),
              Math.min(prev.bbox[1], cur.bbox[1]),
              Math.max(prev.bbox[2], cur.bbox[2]),
              Math.max(prev.bbox[3], cur.bbox[3])
            ];
            prev.density = (prev.density + cur.density) * 0.5;
            combined = true;
            break;
          }
        }
        if (!combined) merged.push(cur);
      }

      for (let i = 0; i < merged.length; i += 1) {
        const initial = classifyMotionGeometry(merged[i].bbox, merged[i].density, 0.25);
        merged[i].obj_class = initial.objClass;
        merged[i].confidence = initial.confidence;
      }

      return { ok: true, tainted: false, detections: merged };
    }
  }

  /* -------- Same-Origin Neural-Network ONNX YOLOv8n Detector (Zero CDN!) ----- */

  const COCO_TO_CANONICAL = {
    0: "person",
    2: "car",
    3: "motorbike",
    5: "bus",
    7: "truck"
  };

  const TARGET_COCO_INDICES = [0, 2, 3, 5, 7];

  function nmsDetections(candidates, confidence = 0.28, iouThreshold = 0.45, crossVehicleIou = 0.65) {
    if (!Array.isArray(candidates) || candidates.length <= 1) {
      return Array.isArray(candidates) ? candidates.map((c) => ({ ...c })) : [];
    }
    const ordered = candidates.slice().sort((a, b) => (b.confidence || 0) - (a.confidence || 0));
    const kept = [];
    for (let i = 0; i < ordered.length; i += 1) {
      const cur = ordered[i];
      const cCls = normalizeClass(cur.obj_class);
      const cConf = Number(cur.confidence || 0);
      const cIsVeh = Boolean(CLASS_META[cCls] && CLASS_META[cCls].group === "vehicles");
      let drop = false;
      for (let j = 0; j < kept.length; j += 1) {
        const prev = kept[j];
        const pCls = normalizeClass(prev.obj_class);
        const pConf = Number(prev.confidence || 0);
        const pIsVeh = Boolean(CLASS_META[pCls] && CLASS_META[pCls].group === "vehicles");
        const iou = computeIoU(cur.bbox, prev.bbox);
        if (pCls === cCls && iou > iouThreshold) {
          drop = true;
          break;
        }
        if (cIsVeh && pIsVeh && iou > crossVehicleIou) {
          if (pCls === "bus" && cCls === "truck") {
            if (!busDominatesTruck(pConf, cConf, confidence)) {
              kept[j] = {
                ...prev,
                obj_class: "truck",
                confidence: Math.max(cConf, pConf * 0.90)
              };
            }
          } else if (pCls === "truck" && cCls === "bus") {
            if (busDominatesTruck(cConf, pConf, confidence)) {
              kept[j] = { ...cur };
            }
          }
          drop = true;
          break;
        }
      }
      if (!drop) kept.push({ ...cur });
      if (kept.length >= 80) break;
    }
    return kept;
  }

  const LocalOnnxRuntime = {
    checked: false,
    available: false,
    loading: false,
    initPromise: null,
    status: "idle", // "idle" | "loading" | "ready" | "error"
    statusMessage: "",
    errorReason: "",
    session: null,
    inputName: null,
    inputW: 640,
    inputH: 480,
    inputBuf: null,
    classNames: null,
    canvas: null,
    ctx: null,
    listeners: [],

    onStatusChange(fn) {
      if (typeof fn === "function") this.listeners.push(fn);
    },

    _setStatus(status, message) {
      this.status = status;
      this.statusMessage = message || "";
      for (let i = 0; i < this.listeners.length; i += 1) {
        try {
          this.listeners[i](status, this.statusMessage);
        } catch {
          // ignore listener errors
        }
      }
    },

    _resolveInputDims(session, inputName) {
      let inH = 480;
      let inW = 640;
      try {
        const meta = session && session.inputMetadata;
        let entry = null;
        if (Array.isArray(meta) && meta.length > 0) {
          entry = meta.find((m) => m && m.name === inputName) || meta[0];
        } else if (meta && typeof meta === "object") {
          entry = (inputName && meta[inputName]) || meta[Object.keys(meta)[0]];
        }
        const shape = entry && Array.isArray(entry.shape) ? entry.shape : null;
        if (shape && shape.length >= 4) {
          const h = Number(shape[2]);
          const w = Number(shape[3]);
          if (Number.isFinite(h) && h >= 64 && h <= 2048) inH = Math.round(h);
          if (Number.isFinite(w) && w >= 64 && w <= 2048) inW = Math.round(w);
        }
      } catch {
        inH = 480;
        inW = 640;
      }
      return { inH, inW };
    },

    async probeAndInit() {
      if (this.available && this.session) return true;
      if (this.initPromise) return this.initPromise;

      this.loading = true;
      this.errorReason = "";
      this._setStatus("loading", "Loading YOLOv8n AI model (12 MB)...");

      this.initPromise = (async () => {
        try {
          // Strictly relative same-origin check (zero external CDNs)
          const modelHead = await fetch("/models/yolov8n.onnx", { method: "HEAD" });
          if (!modelHead.ok) {
            throw new Error(`Model unavailable (HTTP ${modelHead.status})`);
          }

          if (!window.ort) {
            this._setStatus("loading", "Loading ONNX Runtime WASM engine...");
            const ortHead = await fetch("/models/ort.wasm.min.js", { method: "HEAD" });
            if (!ortHead.ok) {
              throw new Error(`ONNX Runtime unavailable (HTTP ${ortHead.status})`);
            }
            await new Promise((resolve, reject) => {
              const s = document.createElement("script");
              s.src = "/models/ort.wasm.min.js";
              s.onload = resolve;
              s.onerror = () => reject(new Error("Failed to load /models/ort.wasm.min.js"));
              document.head.appendChild(s);
            });
          }

          if (!window.ort || !window.ort.InferenceSession) {
            throw new Error("ONNX Runtime failed to initialize window.ort");
          }

          // Configure same-origin WASM binaries & single-threaded mode (works without COOP/COEP headers)
          if (window.ort.env && window.ort.env.wasm) {
            window.ort.env.wasm.wasmPaths = "/models/";
            window.ort.env.wasm.numThreads = 1;
          }

          // Optional custom classes.json
          try {
            const clsRes = await fetch("/models/classes.json");
            if (clsRes.ok) {
              const parsed = await clsRes.json();
              if (Array.isArray(parsed) || (parsed && typeof parsed === "object")) {
                this.classNames = parsed;
              }
            }
          } catch {
            // optional
          }

          this._setStatus("loading", "Loading YOLOv8n AI model (12 MB)...");
          this.session = await window.ort.InferenceSession.create("/models/yolov8n.onnx", {
            executionProviders: ["wasm"]
          });
          this.inputName = this.session.inputNames[0];

          const dims = this._resolveInputDims(this.session, this.inputName);
          this.inputH = dims.inH;
          this.inputW = dims.inW;
          this.canvas = document.createElement("canvas");
          this.canvas.width = this.inputW;
          this.canvas.height = this.inputH;
          this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
          this.inputBuf = new Float32Array(3 * this.inputW * this.inputH);

          this.checked = true;
          this.available = true;
          this._setStatus("ready", "Browser YOLOv8n AI Ready");
          return true;
        } catch (err) {
          this.checked = true;
          this.available = false;
          this.session = null;
          this.errorReason = err && err.message ? String(err.message) : "Unable to load YOLOv8n ONNX model";
          this._setStatus("error", `YOLOv8n unavailable (${this.errorReason})`);
          return false;
        } finally {
          this.loading = false;
          if (!this.available) {
            this.initPromise = null;
          }
        }
      })();

      return this.initPromise;
    },

    async detect(mediaEl, confidence = 0.28) {
      if (!this.available || !this.session || !this.ctx || !mediaEl) {
        return { ok: false, tainted: false, detections: [] };
      }
      const natW = mediaEl.videoWidth || mediaEl.naturalWidth || 0;
      const natH = mediaEl.videoHeight || mediaEl.naturalHeight || 0;
      if (natW < 8 || natH < 8) return { ok: false, tainted: false, detections: [] };

      const inW = this.inputW || 640;
      const inH = this.inputH || 480;

      // Exact aspect-preserving letterbox onto inW x inH canvas with standard YOLO pad color rgb(114,114,114)
      const scale = Math.min(inW / natW, inH / natH);
      const newW = Math.max(1, Math.round(natW * scale));
      const newH = Math.max(1, Math.round(natH * scale));
      const padX = Math.floor((inW - newW) * 0.5);
      const padY = Math.floor((inH - newH) * 0.5);

      let imgData;
      try {
        this.ctx.fillStyle = "rgb(114, 114, 114)";
        this.ctx.fillRect(0, 0, inW, inH);
        this.ctx.drawImage(mediaEl, 0, 0, natW, natH, padX, padY, newW, newH);
        imgData = this.ctx.getImageData(0, 0, inW, inH).data;
      } catch (err) {
        const isTaint = err && (err.name === "SecurityError" || String(err.message || "").toLowerCase().includes("tainted"));
        return { ok: false, tainted: Boolean(isTaint), detections: [] };
      }

      const size = inW * inH;
      if (!this.inputBuf || this.inputBuf.length !== 3 * size) {
        this.inputBuf = new Float32Array(3 * size);
      }
      const input = this.inputBuf;
      const inv255 = 1 / 255;
      for (let i = 0, p = 0; i < size; i += 1, p += 4) {
        input[i] = imgData[p] * inv255;
        input[size + i] = imgData[p + 1] * inv255;
        input[size * 2 + i] = imgData[p + 2] * inv255;
      }

      let tensor = null;
      let outputs = null;
      try {
        tensor = new window.ort.Tensor("float32", input, [1, 3, inH, inW]);
        outputs = await this.session.run({ [this.inputName]: tensor });
        const firstOut = outputs[this.session.outputNames[0]];
        const dims = firstOut.dims;
        const data = firstOut.data;

        const candidates = [];
        if (dims.length === 3) {
          // Standard YOLOv8 shape: [1, 4 + C, N] (e.g. [1, 84, 6300])
          const isChannelFirst = dims[1] <= dims[2];
          const channels = isChannelFirst ? dims[1] : dims[2];
          const numBoxes = isChannelFirst ? dims[2] : dims[1];
          const numClasses = channels - 4;
          const useCustom = Boolean(this.classNames);

          for (let i = 0; i < numBoxes; i += 1) {
            let mapped = null;
            let bestScore = 0;

            if (useCustom) {
              const clsScores = { person: 0, car: 0, motorbike: 0, bus: 0, truck: 0 };
              let anyAbove = false;
              for (let c = 0; c < numClasses; c += 1) {
                const score = isChannelFirst ? data[(4 + c) * numBoxes + i] : data[i * channels + (4 + c)];
                if (score <= 0.01) continue;
                const rawName = Array.isArray(this.classNames)
                  ? this.classNames[c]
                  : this.classNames[String(c)];
                if (!rawName) continue;
                const low = String(rawName).trim().toLowerCase();
                if (low === "bicycle" || low === "bike") continue;
                const canon = normalizeClass(rawName);
                if (clsScores[canon] !== undefined && score > clsScores[canon]) {
                  clsScores[canon] = score;
                  if (score >= confidence) anyAbove = true;
                }
              }
              if (!anyAbove) continue;
              const resolved = resolve_coco_vehicle_class(clsScores, confidence);
              if (!resolved) continue;
              mapped = resolved.obj_class;
              bestScore = resolved.confidence;
            } else {
              const sPerson = 0 < numClasses ? (isChannelFirst ? data[4 * numBoxes + i] : data[i * channels + 4]) : 0;
              const sCar = 2 < numClasses ? (isChannelFirst ? data[6 * numBoxes + i] : data[i * channels + 6]) : 0;
              const sMoto = 3 < numClasses ? (isChannelFirst ? data[7 * numBoxes + i] : data[i * channels + 7]) : 0;
              const sBus = 5 < numClasses ? (isChannelFirst ? data[9 * numBoxes + i] : data[i * channels + 9]) : 0;
              const sTruck = 7 < numClasses ? (isChannelFirst ? data[11 * numBoxes + i] : data[i * channels + 11]) : 0;
              if (
                sPerson < confidence &&
                sCar < confidence &&
                sMoto < confidence &&
                sBus < confidence &&
                sTruck < confidence
              ) {
                continue;
              }
              const resolved = resolve_coco_vehicle_class(
                { person: sPerson, car: sCar, motorbike: sMoto, bus: sBus, truck: sTruck },
                confidence
              );
              if (!resolved) continue;
              mapped = resolved.obj_class;
              bestScore = resolved.confidence;
            }

            let rawCx = isChannelFirst ? data[i] : data[i * channels];
            let rawCy = isChannelFirst ? data[numBoxes + i] : data[i * channels + 1];
            let rawBw = isChannelFirst ? data[2 * numBoxes + i] : data[i * channels + 2];
            let rawBh = isChannelFirst ? data[3 * numBoxes + i] : data[i * channels + 3];

            // Handle normalized-coord exports defensively if coordinates are in [0..1]
            if (rawCx <= 2 && rawCy <= 2 && rawBw <= 2 && rawBh <= 2) {
              rawCx *= inW;
              rawCy *= inH;
              rawBw *= inW;
              rawBh *= inH;
            }

            // Un-letterbox from inW x inH canvas back to [0..1] original video coordinates
            const lx1 = rawCx - rawBw * 0.5;
            const ly1 = rawCy - rawBh * 0.5;
            const lx2 = rawCx + rawBw * 0.5;
            const ly2 = rawCy + rawBh * 0.5;
            const x1 = clamp((lx1 - padX) / newW, 0, 1);
            const y1 = clamp((ly1 - padY) / newH, 0, 1);
            const x2 = clamp((lx2 - padX) / newW, 0, 1);
            const y2 = clamp((ly2 - padY) / newH, 0, 1);
            if (x2 - x1 < 0.005 || y2 - y1 < 0.005) continue;

            candidates.push({
              bbox: [x1, y1, x2, y2],
              obj_class: mapped,
              confidence: bestScore,
              fromModel: true
            });
          }
        }

        // Class-aware greedy NMS with cross-vehicle (IoU > 0.65) bus-vs-truck dominance
        const kept = nmsDetections(candidates, confidence, 0.45, 0.65);

        return { ok: true, tainted: false, detections: kept };
      } catch {
        return { ok: false, tainted: false, detections: [] };
      } finally {
        if (tensor && typeof tensor.dispose === "function") {
          try {
            tensor.dispose();
          } catch {
            // ignore
          }
        }
        if (outputs) {
          for (const k in outputs) {
            if (outputs[k] && typeof outputs[k].dispose === "function") {
              try {
                outputs[k].dispose();
              } catch {
                // ignore
              }
            }
          }
        }
      }
    }
  };

  /* --------------------------- Studio Controller ----------------------------- */

  const dom = {};

  const studio = {
    initialized: false,
    openCamId: null,
    engineMode: "browser", // "browser" | "backend"
    userSelectedEngine: false,
    breakdownWindow: "1h",
    backendStatus: {
      mode: "local",
      backend_supported: false,
      browser_ai_supported: true,
      engines: {},
      active_cameras: []
    },
    // Active browser sessions keyed by camId (can keep running when modal closes!)
    browserSessions: new Map(),
    // Cached latest backend snapshot per camId
    backendData: new Map(),
    // Recent crossing items shown in ticker per camId
    recentCrossings: new Map(),
    // Saved count report snapshots (from SQLite in Local Mode or localStorage in Cloud Mode)
    savedReports: [],
    // Canvas visual flash animations for open camera
    flashes: [],
    // Drag state on #analytics-canvas
    dragMode: null, // "a" | "b" | "line" | null
    dragStartNorm: null,
    dragStartLine: null,
    hoverHandle: null,
    // Feed media key for modal viewport
    feedStreamKey: null,
    // Timers & rAF handles
    backendPollTimer: null,
    bgStatusTimer: null,
    uiTickTimer: null,
    renderRafId: null,
    lineSyncTimer: null,
    lastCloudSnapPoll: 0,
    lastCloudMp4Refresh: 0
  };

  function cacheDom() {
    dom.modal = qs("analytics-modal");
    dom.camName = qs("analytics-cam-name");
    dom.camMeta = qs("analytics-cam-meta");
    dom.streamBadge = qs("analytics-stream-badge");
    dom.engineBadge = qs("analytics-engine-badge");
    dom.fpsBadge = qs("analytics-fps-badge");
    dom.snapshotBanner = qs("analytics-snapshot-banner");

    dom.btnEngineBrowser = qs("btn-engine-browser");
    dom.btnEngineBackend = qs("btn-engine-backend");
    dom.engineInfo = qs("analytics-engine-info");

    dom.viewport = qs("analytics-viewport");
    dom.feedImg = qs("analytics-feed-img");
    dom.feedVideo = qs("analytics-feed-video");
    dom.canvas = qs("analytics-canvas");
    dom.feedNotice = qs("analytics-feed-notice");
    dom.feedOverlay = qs("analytics-feed-overlay");
    dom.feedOverlayTitle = qs("analytics-feed-overlay-title");
    dom.feedOverlayDesc = qs("analytics-feed-overlay-desc");
    dom.btnTurnOn = qs("btn-analytics-turn-on");

    dom.btnToggle = qs("btn-analytics-toggle");
    dom.btnSaveData = qs("btn-analytics-save-data");
    dom.btnFlip = qs("btn-analytics-flip");
    dom.btnReset = qs("btn-analytics-reset");
    dom.btnExport = qs("btn-analytics-export");
    dom.btnExportAll = qs("btn-analytics-export-all");
    dom.countVehicles = qs("analytics-count-vehicles");
    dom.countPeople = qs("analytics-count-people");
    dom.confidence = qs("analytics-confidence");
    dom.confidenceVal = qs("analytics-confidence-val");

    dom.locationInput = qs("analytics-location-input");
    dom.latInput = qs("analytics-lat-input");
    dom.lonInput = qs("analytics-lon-input");
    dom.btnUseGps = qs("btn-analytics-use-gps");
    dom.btnSaveLocation = qs("btn-analytics-save-location");

    dom.inFrameCard = qs("analytics-inframe-card");
    dom.inFrameDot = qs("analytics-inframe-dot");
    dom.inFrameSummary = qs("analytics-inframe-summary");
    dom.inFrameChips = qs("analytics-inframe-chips");

    dom.kpi1m = qs("analytics-kpi-1m");
    dom.kpiIn = qs("analytics-kpi-in");
    dom.kpiOut = qs("analytics-kpi-out");
    dom.kpiTracks = qs("analytics-kpi-tracks");
    dom.lastUpdated = qs("analytics-last-updated");

    dom.statCells = {};
    ["1m", "15m", "30m", "1h"].forEach((wk) => {
      dom.statCells[wk] = {
        in: qs(`stat-in-${wk}`),
        out: qs(`stat-out-${wk}`),
        total: qs(`stat-total-${wk}`),
        veh: qs(`stat-veh-${wk}`),
        ppl: qs(`stat-ppl-${wk}`)
      };
    });

    dom.breakdownTabs = Array.from(document.querySelectorAll("#analytics-breakdown-tabs .seg-btn"));
    dom.typeList = qs("analytics-type-list");
    dom.recentEmpty = qs("analytics-recent-empty");
    dom.recentList = qs("analytics-recent-list");
    dom.savedCount = qs("analytics-saved-count");
    dom.savedEmpty = qs("analytics-saved-empty");
    dom.savedList = qs("analytics-saved-list");
  }

  function appBridge() {
    return window.CamGuardApp || null;
  }

  function getCamera(camId) {
    const app = appBridge();
    return app && typeof app.getCamera === "function" ? app.getCamera(camId) : null;
  }

  function isCloudMode() {
    const app = appBridge();
    if (app && typeof app.isCloudMode === "function" && app.isCloudMode()) return true;
    return studio.backendStatus.mode === "cloud";
  }

  function isBackendSupported() {
    if (isCloudMode()) return false;
    return Boolean(studio.backendStatus.backend_supported);
  }

  function getOrCreateBrowserSession(camId) {
    let sess = studio.browserSessions.get(camId);
    if (!sess) {
      const cfg = LocalStore.getConfig(camId);
      sess = {
        camId,
        running: false,
        loadingModel: false,
        usingFallback: false,
        runToken: 0,
        config: cfg,
        detector: new MotionBlobDetector(),
        tracker: new LineCrossingTracker(cfg),
        activeTracks: [],
        inFrame: makeEmptyInFrame(),
        fps: 0,
        lastTickAt: 0,
        frameTimer: null,
        busy: false,
        tainted: false,
        proxyImg: null,
        proxyLastFetch: 0,
        engineLabel: "Browser YOLOv8n AI"
      };
      studio.browserSessions.set(camId, sess);
    }
    return sess;
  }

  function getActiveConfig(camId) {
    if (studio.engineMode === "backend" && studio.backendData.has(camId)) {
      const b = studio.backendData.get(camId);
      if (b && b.config) return cloneConfig(b.config);
    }
    const sess = studio.browserSessions.get(camId);
    if (sess) return sess.config;
    return LocalStore.getConfig(camId);
  }

  function setActiveConfig(camId, nextCfg, syncBackend = false) {
    const clean = cloneConfig(nextCfg);
    LocalStore.saveConfig(camId, clean);
    const sess = getOrCreateBrowserSession(camId);
    sess.config = clean;
    sess.tracker.updateConfig(clean);

    const b = studio.backendData.get(camId);
    if (b) {
      b.config = clean;
    }

    if (syncBackend && studio.engineMode === "backend" && isBackendSupported()) {
      scheduleBackendLineSync(camId, clean);
    }
  }

  function scheduleBackendLineSync(camId, cfg) {
    window.clearTimeout(studio.lineSyncTimer);
    studio.lineSyncTimer = window.setTimeout(async () => {
      const app = appBridge();
      if (!app || !isBackendSupported()) return;
      await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/line`, {
        method: "PUT",
        body: {
          line: cfg.line,
          invert_direction: cfg.invert_direction
        }
      });
    }, 180);
  }

  /* ------------------------ Backend Status & Polling ------------------------- */

  async function fetchBackendStatus() {
    const app = appBridge();
    if (!app) return;
    const res = await app.apiRequest("/api/analytics/status");
    if (res.ok && res.data && typeof res.data === "object") {
      const mode = res.data.mode || (app.isCloudMode() ? "cloud" : "local");
      const supported =
        res.data.backend_supported !== undefined
          ? Boolean(res.data.backend_supported)
          : mode === "local";
      studio.backendStatus = {
        mode,
        backend_supported: supported && !app.isCloudMode(),
        browser_ai_supported: res.data.browser_ai_supported !== false,
        engines: res.data.engines || {},
        active_cameras: Array.isArray(res.data.active_cameras) ? res.data.active_cameras : []
      };
    } else {
      studio.backendStatus.mode = app.isCloudMode() ? "cloud" : "local";
      studio.backendStatus.backend_supported = false;
    }
    syncEngineSelectorUI();
    updateCameraCardPills();
  }

  async function pollBackendCamera(camId) {
    const app = appBridge();
    if (!app || !isBackendSupported() || !camId) return null;
    const res = await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics`);
    if (!res.ok || !res.data) return null;

    const prev = studio.backendData.get(camId);
    const data = res.data;
    studio.backendData.set(camId, data);

    // Detect newly crossed totals in backend mode to pulse recent ticker/flash
    if (prev && prev.windows && data.windows && prev.windows["1m"] && data.windows["1m"]) {
      const prevIn = Number(prev.windows["1m"].in || 0);
      const currIn = Number(data.windows["1m"].in || 0);
      const prevOut = Number(prev.windows["1m"].out || 0);
      const currOut = Number(data.windows["1m"].out || 0);
      if (currIn > prevIn || currOut > prevOut) {
        const cfg = cloneConfig(data.config || getActiveConfig(camId));
        const mx = (cfg.line.x1 + cfg.line.x2) * 0.5;
        const my = (cfg.line.y1 + cfg.line.y2) * 0.5;
        if (currIn > prevIn) {
          pushFlash(mx, my, "in", "object");
          pushRecentCrossing(camId, {
            ts: Date.now() / 1000,
            direction: "in",
            obj_class: inferChangedClass(prev.windows["1m"], data.windows["1m"], "in"),
            track_id: 0
          });
        }
        if (currOut > prevOut) {
          pushFlash(mx, my, "out", "object");
          pushRecentCrossing(camId, {
            ts: Date.now() / 1000,
            direction: "out",
            obj_class: inferChangedClass(prev.windows["1m"], data.windows["1m"], "out"),
            track_id: 0
          });
        }
      }
    }

    if (studio.openCamId === camId && studio.engineMode === "backend") {
      if (!studio.dragMode && data.config) {
        syncControlsFromConfig(cloneConfig(data.config));
      }
      renderAnalyticsDashboard();
    }
    updateCameraCardPills();
    return data;
  }

  function inferChangedClass(prevWin, currWin, dir) {
    const pBy = prevWin && prevWin.by_type ? prevWin.by_type : {};
    const cBy = currWin && currWin.by_type ? currWin.by_type : {};
    for (let i = 0; i < ALL_CLASSES.length; i += 1) {
      const cls = ALL_CLASSES[i];
      const pv = pBy[cls] ? Number(pBy[cls][dir] || 0) : 0;
      const cv = cBy[cls] ? Number(cBy[cls][dir] || 0) : 0;
      if (cv > pv) return cls;
    }
    return "car";
  }

  function startBackendModalPolling() {
    stopBackendModalPolling();
    if (!studio.openCamId || studio.engineMode !== "backend" || !isBackendSupported()) return;
    const camId = studio.openCamId;
    pollBackendCamera(camId);
    studio.backendPollTimer = window.setInterval(() => {
      if (studio.openCamId === camId && studio.engineMode === "backend" && !document.hidden) {
        pollBackendCamera(camId);
      }
    }, 1000);
  }

  function stopBackendModalPolling() {
    if (studio.backendPollTimer !== null) {
      window.clearInterval(studio.backendPollTimer);
      studio.backendPollTimer = null;
    }
  }

  /* ----------------------- Browser Real-Time Engine -------------------------- */

  function resolveSamplingElement(camId, sess) {
    const app = appBridge();
    const cam = getCamera(camId);
    if (!cam || !app) return null;

    // If modal is open on this camera, sample modal's live media
    if (studio.openCamId === camId && dom.modal && !dom.modal.hidden) {
      if (sess.tainted && sess.proxyImg && sess.proxyImg.naturalWidth > 0) {
        return sess.proxyImg;
      }
      if (dom.feedVideo && !dom.feedVideo.hidden && dom.feedVideo.readyState >= 2) {
        return dom.feedVideo;
      }
      if (dom.feedImg && !dom.feedImg.hidden && dom.feedImg.naturalWidth > 0) {
        return dom.feedImg;
      }
    }

    // Fallback: sample from the dashboard camera card's live video/img so counting continues in background
    const tileEls = app.getTileElements(camId);
    if (tileEls) {
      if (sess.tainted && sess.proxyImg && sess.proxyImg.naturalWidth > 0) {
        return sess.proxyImg;
      }
      if (tileEls.video && !tileEls.video.hidden && tileEls.video.readyState >= 2) {
        return tileEls.video;
      }
      if (tileEls.img && !tileEls.img.hidden && tileEls.img.naturalWidth > 0) {
        return tileEls.img;
      }
    }

    return sess.proxyImg && sess.proxyImg.naturalWidth > 0 ? sess.proxyImg : null;
  }

  function maybeRefreshProxyFrame(cam, sess, nowMs) {
    const app = appBridge();
    if (!app || !cam) return;
    const snapUrl = cam.snapshot_url || (app.detectCameraStreamType(cam) === "snapshot" ? cam.stream_url : "");
    if (!snapUrl) return;
    if (nowMs - sess.proxyLastFetch < 1100) return;
    sess.proxyLastFetch = nowMs;
    const loader = new Image();
    loader.decoding = "async";
    loader.onload = () => {
      sess.proxyImg = loader;
    };
    loader.src = app.buildProxyImageUrl(snapUrl, nowMs);
  }

  async function stepBrowserSession(camId) {
    const sess = studio.browserSessions.get(camId);
    if (!sess || !sess.running || sess.busy) return;
    const cam = getCamera(camId);
    const app = appBridge();
    if (!cam || !app) {
      stopBrowserSession(camId);
      return;
    }

    const normState = app.normalizeState(cam);
    if (!cam.enabled || (normState !== "live" && normState !== "connecting")) {
      sess.fps = 0;
      return;
    }

    sess.busy = true;
    try {
      const nowMs = performance.now();
      const nowSec = Date.now() / 1000;

      if (sess.tainted && isCloudMode()) {
        maybeRefreshProxyFrame(cam, sess, nowMs);
      }

      const mediaEl = resolveSamplingElement(camId, sess);
      if (!mediaEl) return;

      let result;
      let usedOnnx = false;
      if (LocalOnnxRuntime.available) {
        result = await LocalOnnxRuntime.detect(mediaEl, sess.config.confidence);
        usedOnnx = true;
      } else if (sess.usingFallback) {
        result = sess.detector.detectFromElement(mediaEl, sess.config.confidence);
      } else {
        return;
      }

      if (result.tainted) {
        sess.tainted = true;
        if (isCloudMode()) {
          maybeRefreshProxyFrame(cam, sess, nowMs);
        }
        if (studio.openCamId === camId) {
          const hasSnap = Boolean(cam.snapshot_url);
          showFeedNotice(
            hasSnap
              ? "Direct video stream is cross-origin without CORS headers — automatically sampling CORS-safe proxied frames via /api/proxy-image."
              : "Cross-origin video blocked canvas pixel reads (CORS). Run ./start.sh locally for unrestricted 24/7 AI counting, or pick a CORS-enabled / proxied public camera."
          );
        }
        return;
      }

      if (!result.ok) return;

      sess.engineLabel = usedOnnx ? "Browser YOLOv8n AI" : "Motion Fallback (Moving Only)";
      if (studio.openCamId === camId && dom.feedNotice && !sess.tainted && usedOnnx) {
        dom.feedNotice.hidden = true;
      }

      const tracked = sess.tracker.update(result.detections, nowSec, !usedOnnx);
      sess.activeTracks = tracked.activeTracks;
      sess.inFrame = tracked.inFrame || computeInFrameSummary(tracked.activeTracks, null);

      if (sess.lastTickAt > 0) {
        const dt = (nowMs - sess.lastTickAt) / 1000;
        if (dt > 0.01) {
          const instFps = 1 / dt;
          sess.fps = sess.fps > 0 ? sess.fps * 0.75 + instFps * 0.25 : instFps;
        }
      }
      sess.lastTickAt = nowMs;

      if (tracked.events.length > 0) {
        tracked.events.forEach((evt) => {
          const saved = LocalStore.recordCrossing(
            camId,
            evt.direction,
            evt.obj_class,
            evt.confidence,
            evt.track_id,
            nowSec
          );
          pushRecentCrossing(camId, saved);
          if (studio.openCamId === camId && studio.engineMode === "browser") {
            pushFlash(evt.cx, evt.cy, evt.direction, evt.obj_class);
          }
        });
        updateCameraCardPills();
      }

      if (studio.openCamId === camId && studio.engineMode === "browser") {
        renderAnalyticsDashboard();
      }
    } finally {
      sess.busy = false;
    }
  }

  function scheduleNextBrowserFrame(camId, token) {
    const sess = studio.browserSessions.get(camId);
    if (!sess || !sess.running || sess.runToken !== token) return;
    const delayMs = LocalOnnxRuntime.available ? 60 : 120;
    sess.frameTimer = window.setTimeout(async () => {
      sess.frameTimer = null;
      if (!sess.running || sess.runToken !== token) return;
      if (!document.hidden) {
        await stepBrowserSession(camId);
      }
      scheduleNextBrowserFrame(camId, token);
    }, delayMs);
  }

  async function startBrowserSession(camId) {
    const sess = getOrCreateBrowserSession(camId);
    if (sess.running) return;
    const app = appBridge();

    sess.runToken += 1;
    const myToken = sess.runToken;
    sess.running = true;
    sess.loadingModel = !LocalOnnxRuntime.available;
    sess.usingFallback = false;
    sess.tainted = false;
    sess.fps = 0;
    sess.lastTickAt = 0;
    sess.activeTracks = [];
    sess.inFrame = makeEmptyInFrame();
    sess.detector.reset();
    sess.tracker.updateConfig(sess.config);
    sess.tracker.reset();

    if (studio.openCamId === camId) {
      syncEngineSelectorUI();
      renderAnalyticsDashboard();
    }
    updateCameraCardPills();

    // Always await real YOLOv8n neural-network init before falling back to Motion/Shape!
    const yoloReady = await LocalOnnxRuntime.probeAndInit();

    // Check if user stopped or removed session while model was downloading
    if (!sess.running || sess.runToken !== myToken) {
      sess.loadingModel = false;
      return;
    }

    sess.loadingModel = false;
    if (yoloReady) {
      sess.usingFallback = false;
      sess.engineLabel = "Browser YOLOv8n AI";
      if (studio.openCamId === camId && dom.feedNotice && !sess.tainted) {
        dom.feedNotice.hidden = true;
      }
    } else {
      sess.usingFallback = true;
      sess.engineLabel = "Motion Fallback (Moving Only)";
      const warnMsg = `YOLOv8n neural-network model could not load (${LocalOnnxRuntime.errorReason || "unavailable"}) — Motion fallback active (detects moving objects only, not stopped vehicles).`;
      if (studio.openCamId === camId) {
        showFeedNotice(warnMsg);
      }
      if (app) {
        app.showToast("YOLOv8n model unavailable — running Motion fallback (moving objects only).", "warning", 5200);
      }
    }

    if (studio.openCamId === camId) {
      syncEngineSelectorUI();
      renderAnalyticsDashboard();
    }
    updateCameraCardPills();

    scheduleNextBrowserFrame(camId, myToken);
  }

  function stopBrowserSession(camId) {
    const sess = studio.browserSessions.get(camId);
    if (!sess) return;
    sess.runToken += 1;
    sess.running = false;
    sess.loadingModel = false;
    sess.fps = 0;
    sess.activeTracks = [];
    sess.inFrame = makeEmptyInFrame();
    if (sess.frameTimer !== null) {
      window.clearTimeout(sess.frameTimer);
      sess.frameTimer = null;
    }
    updateCameraCardPills();
    if (studio.openCamId === camId) {
      renderAnalyticsDashboard();
    }
  }

  function pushRecentCrossing(camId, evt) {
    let list = studio.recentCrossings.get(camId);
    if (!list) {
      list = [];
      studio.recentCrossings.set(camId, list);
    }
    list.unshift(evt);
    if (list.length > 6) list.length = 6;
  }

  function pushFlash(cx, cy, direction, objClass) {
    studio.flashes.push({
      cx: clamp(Number(cx) || 0.5, 0.05, 0.95),
      cy: clamp(Number(cy) || 0.5, 0.05, 0.95),
      direction: direction === "out" ? "out" : "in",
      objClass: normalizeClass(objClass),
      createdAt: performance.now()
    });
    if (studio.flashes.length > 16) {
      studio.flashes.shift();
    }
  }

  /* ----------------------- Modal Feed & State Rendering ---------------------- */

  function showFeedNotice(text) {
    if (!dom.feedNotice) return;
    dom.feedNotice.textContent = text;
    dom.feedNotice.hidden = false;
  }

  function stopModalFeedMedia() {
    const app = appBridge();
    studio.feedStreamKey = null;
    if (dom.feedVideo) {
      if (app && typeof app.stopVideoElement === "function") {
        app.stopVideoElement(dom.feedVideo);
      } else {
        try {
          dom.feedVideo.pause();
        } catch {
          // ignore
        }
        if (dom.feedVideo.getAttribute("src")) {
          dom.feedVideo.removeAttribute("src");
          try {
            dom.feedVideo.load();
          } catch {
            // ignore
          }
        }
        dom.feedVideo.hidden = true;
      }
    }
    if (dom.feedImg) {
      if (app && typeof app.stopImageStream === "function") {
        app.stopImageStream(dom.feedImg);
      } else {
        dom.feedImg.removeAttribute("src");
        dom.feedImg.hidden = true;
      }
    }
  }

  function handleModalVideoFallback() {
    if (!studio.openCamId || !isCloudMode()) return;
    const cam = getCamera(studio.openCamId);
    const app = appBridge();
    if (!cam || !app) return;
    if (app.stopVideoElement) app.stopVideoElement(dom.feedVideo);
    if (cam.snapshot_url) {
      studio.feedStreamKey = `an-cloud-fallback|${cam.id}|${cam.snapshot_url}`;
      dom.feedImg.src = app.buildProxyImageUrl(cam.snapshot_url, Date.now());
      dom.feedImg.hidden = false;
      studio.lastCloudSnapPoll = Date.now();
      showFeedNotice("Live video proxy failed for this camera — fell back to CORS-safe proxied snapshots.");
    } else {
      showFeedNotice("Unable to load this cloud stream right now. Try another live camera or run ./start.sh locally.");
    }
  }

  function updateModalFeedMedia(cam) {
    const app = appBridge();
    if (!cam || !app) return;

    const normState = app.normalizeState(cam);
    const isStreaming = Boolean(cam.enabled && (normState === "live" || normState === "connecting"));

    if (!isStreaming) {
      stopModalFeedMedia();
      if (dom.feedOverlay) {
        dom.feedOverlay.hidden = false;
        dom.feedOverlayTitle.textContent =
          normState === "auth_required"
            ? "Admin Password Required"
            : normState === "permission_required"
              ? "Permission Required"
              : normState === "disabled"
                ? "Camera Auto-Disabled"
                : "Camera is Turned Off";
        dom.feedOverlayDesc.textContent =
          cam.error || "Turn this camera ON to display the live feed and run real-time counting.";
        if (dom.btnTurnOn) {
          dom.btnTurnOn.hidden = normState === "auth_required" || normState === "permission_required";
        }
      }
      return;
    }

    if (dom.feedOverlay) dom.feedOverlay.hidden = true;

    const token = app.getStreamToken(cam.id);
    if (isCloudMode()) {
      const playback = app.resolveCloudPlaybackMode(cam);
      if (playback.mode === "video" && playback.url) {
        if (app.stopImageStream) app.stopImageStream(dom.feedImg);
        else {
          if (dom.feedImg.getAttribute("src")) dom.feedImg.removeAttribute("src");
          dom.feedImg.hidden = true;
        }
        const nextKey = `an-cloud-vid|${cam.id}|${playback.isHls ? "hls" : "mp4"}|${playback.url}|${token}`;
        if (studio.feedStreamKey !== nextKey) {
          studio.feedStreamKey = nextKey;
          // Load BOTH MP4 & HLS through same-origin /api/proxy-image (zero CORS block, zero canvas taint!)
          if (typeof app.attachCloudVideo === "function") {
            app.attachCloudVideo(dom.feedVideo, playback, token, handleModalVideoFallback);
          } else {
            dom.feedVideo.removeAttribute("crossorigin");
            dom.feedVideo.loop = Boolean(playback.isMp4);
            dom.feedVideo.muted = true;
            dom.feedVideo.playsInline = true;
            dom.feedVideo.src = app.buildProxyImageUrl(playback.url, playback.isMp4 ? token : null);
            dom.feedVideo.play().catch(() => {});
          }
          if (playback.isMp4) {
            studio.lastCloudMp4Refresh = Date.now();
          }
        }
        dom.feedVideo.hidden = false;
      } else if (playback.mode === "mjpeg" && playback.url) {
        if (app.stopVideoElement) app.stopVideoElement(dom.feedVideo);
        const nextKey = `an-cloud-mjpeg|${cam.id}|${playback.url}|${token}`;
        if (studio.feedStreamKey !== nextKey) {
          studio.feedStreamKey = nextKey;
          dom.feedImg.src = playback.url;
        }
        dom.feedImg.hidden = false;
      } else if (playback.url) {
        if (app.stopVideoElement) app.stopVideoElement(dom.feedVideo);
        // Always route Cloud Mode snapshots through /api/proxy-image so canvas is never CORS-tainted!
        const nextKey = `an-cloud-img|${cam.id}|${playback.url}|${token}`;
        if (studio.feedStreamKey !== nextKey) {
          studio.feedStreamKey = nextKey;
          dom.feedImg.src = app.buildProxyImageUrl(playback.url, Date.now());
          studio.lastCloudSnapPoll = Date.now();
        }
        dom.feedImg.hidden = false;
      }
    } else {
      // Local mode: same-origin MJPEG stream with fresh cache-buster (&view=analytics)
      if (app.stopVideoElement) app.stopVideoElement(dom.feedVideo);
      const nextKey = `an-local|${cam.id}|${cam.stream_url || ""}|${token}`;
      if (studio.feedStreamKey !== nextKey) {
        studio.feedStreamKey = nextKey;
        dom.feedImg.src = `/api/cameras/${encodeURIComponent(cam.id)}/stream?t=${encodeURIComponent(token)}&view=analytics&ts=${Date.now()}`;
      }
      dom.feedImg.hidden = false;
    }
  }

  function refreshCloudModalImageIfNeeded() {
    if (!studio.openCamId || !isCloudMode() || !dom.modal || dom.modal.hidden) return;
    const cam = getCamera(studio.openCamId);
    const app = appBridge();
    if (!cam || !app || !cam.enabled) return;
    const playback = app.resolveCloudPlaybackMode(cam);
    const now = Date.now();

    if (playback.mode === "video" && playback.isMp4 && playback.url && dom.feedVideo && !dom.feedVideo.hidden) {
      if (now - studio.lastCloudMp4Refresh >= 60000) {
        studio.lastCloudMp4Refresh = now;
        dom.feedVideo.src = app.buildProxyImageUrl(playback.url, now);
        dom.feedVideo.play().catch(() => {});
      }
      return;
    }

    const snapTarget = playback.mode === "snapshot"
      ? playback.url
      : (dom.feedImg && !dom.feedImg.hidden && cam.snapshot_url && String(dom.feedImg.getAttribute("src") || "").includes("/api/proxy-image") ? cam.snapshot_url : "");

    if (snapTarget && dom.feedImg && !dom.feedImg.hidden) {
      if (now - studio.lastCloudSnapPoll >= 1500) {
        studio.lastCloudSnapPoll = now;
        const proxied = app.buildProxyImageUrl(snapTarget, now);
        const loader = new Image();
        loader.decoding = "async";
        loader.onload = () => {
          if (studio.openCamId === cam.id && dom.feedImg && !dom.feedImg.hidden) {
            dom.feedImg.src = proxied;
          }
        };
        loader.src = proxied;
      }
    }
  }

  function syncEngineSelectorUI() {
    if (!dom.btnEngineBrowser || !dom.btnEngineBackend) return;
    const backendOk = isBackendSupported();
    if (!backendOk && studio.engineMode === "backend") {
      studio.engineMode = "browser";
    }

    dom.btnEngineBrowser.classList.toggle("is-active", studio.engineMode === "browser");
    dom.btnEngineBackend.classList.toggle("is-active", studio.engineMode === "backend");
    dom.btnEngineBackend.disabled = !backendOk;
    dom.btnEngineBackend.title = backendOk
      ? "Run 24/7 headless traffic & people counting on your local server with SQLite persistence"
      : CLOUD_BACKEND_TOOLTIP;

    if (dom.engineInfo) {
      if (studio.engineMode === "backend") {
        const b = studio.openCamId ? studio.backendData.get(studio.openCamId) : null;
        const engines = studio.backendStatus.engines || {};
        const eng = (b && b.engine) || engines.active_default || engines.active || "local_backend";
        dom.engineInfo.textContent = `Local 24/7 Backend active (${eng}) — counts persist in local SQLite even when you close this tab.`;
      } else if (LocalOnnxRuntime.loading || LocalOnnxRuntime.status === "loading") {
        dom.engineInfo.textContent = LocalOnnxRuntime.statusMessage || "Loading YOLOv8n AI model (12 MB)...";
      } else if (LocalOnnxRuntime.available) {
        dom.engineInfo.textContent = "Browser YOLOv8n AI Ready — detecting stopped & moving vehicles (Car, Bus, Truck, Motorbike) and People locally in your browser.";
      } else if (LocalOnnxRuntime.checked && !LocalOnnxRuntime.available) {
        dom.engineInfo.textContent = `Warning: YOLOv8n ONNX unavailable (${LocalOnnxRuntime.errorReason || "model missing"}) — Motion fallback only detects moving objects.`;
      } else {
        dom.engineInfo.textContent = "Browser YOLOv8n AI ready — neural-network detection for stopped & moving vehicles (Car, Bus, Truck, Motorbike) and People.";
      }
    }
  }

  function syncControlsFromConfig(cfg) {
    if (!cfg) return;
    if (dom.countVehicles) dom.countVehicles.checked = Boolean(cfg.count_vehicles);
    if (dom.countPeople) dom.countPeople.checked = Boolean(cfg.count_people);
    if (dom.confidence) dom.confidence.value = String(cfg.confidence.toFixed(2));
    if (dom.confidenceVal) dom.confidenceVal.textContent = cfg.confidence.toFixed(2);
  }

  function isCurrentCameraRunning() {
    if (!studio.openCamId) return false;
    if (studio.engineMode === "backend") {
      const b = studio.backendData.get(studio.openCamId);
      return Boolean(b && b.running);
    }
    const sess = studio.browserSessions.get(studio.openCamId);
    return Boolean(sess && sess.running);
  }

  function getCurrentAnalyticsSnapshot() {
    const camId = studio.openCamId;
    if (!camId) {
      return {
        running: false,
        loadingModel: false,
        usingFallback: false,
        engineLabel: "Browser YOLOv8n AI",
        fps: 0,
        windows: makeEmptyWindows(),
        activeTracks: [],
        inFrame: makeEmptyInFrame()
      };
    }

    if (studio.engineMode === "backend") {
      const b = studio.backendData.get(camId);
      const engines = studio.backendStatus.engines || {};
      const eng = (b && b.engine) || engines.active_default || "24/7 Backend";
      const activeTracks = b && Array.isArray(b.active_tracks) ? b.active_tracks : [];
      return {
        running: Boolean(b && b.running),
        loadingModel: false,
        usingFallback: eng === "motion_fallback",
        engineLabel: `Local 24/7 (${eng})`,
        fps: b && typeof b.fps === "number" ? b.fps : 0,
        windows: (b && b.windows) || makeEmptyWindows(),
        activeTracks,
        inFrame: computeInFrameSummary(activeTracks, b ? b.in_frame : null)
      };
    }

    const sess = getOrCreateBrowserSession(camId);
    const isLoadingModel = Boolean(sess.loadingModel || LocalOnnxRuntime.loading);
    const engLabel = isLoadingModel
      ? "Loading YOLOv8n..."
      : LocalOnnxRuntime.available
        ? "Browser YOLOv8n AI"
        : LocalOnnxRuntime.checked
          ? "Motion Fallback"
          : "Browser YOLOv8n AI";
    const activeTracks = sess.activeTracks || [];
    return {
      running: sess.running,
      loadingModel: isLoadingModel,
      usingFallback: Boolean(sess.usingFallback || (LocalOnnxRuntime.checked && !LocalOnnxRuntime.available)),
      engineLabel: engLabel,
      fps: sess.fps || 0,
      windows: LocalStore.computeWindows(camId),
      activeTracks,
      inFrame: sess.inFrame || computeInFrameSummary(activeTracks, null)
    };
  }

  function renderInFrameStrip(inFrame, isRunning) {
    if (!dom.inFrameSummary || !dom.inFrameChips) return;
    const data = inFrame || makeEmptyInFrame();
    const veh = Number(data.vehicles || 0);
    const ppl = Number(data.people || 0);
    const vehLabel = veh === 1 ? "Vehicle" : "Vehicles";
    const pplLabel = ppl === 1 ? "Person" : "People";

    if (dom.inFrameDot) {
      dom.inFrameDot.classList.toggle("is-active", Boolean(isRunning && data.total > 0));
    }
    dom.inFrameSummary.textContent = `${veh} ${vehLabel} \u00b7 ${ppl} ${pplLabel}`;

    dom.inFrameChips.replaceChildren();
    const frag = document.createDocumentFragment();
    const byType = data.by_type || {};

    for (let i = 0; i < IN_FRAME_CHIP_ORDER.length; i += 1) {
      const cls = IN_FRAME_CHIP_ORDER[i];
      const meta = CLASS_META[cls];
      if (!meta) continue;
      const count = Number(byType[cls] || 0);

      const chip = document.createElement("span");
      chip.className = count > 0 ? "inframe-chip has-count" : "inframe-chip";
      if (count > 0) {
        chip.style.borderColor = meta.color;
      }

      const dot = document.createElement("span");
      dot.className = "inframe-chip-dot";
      dot.style.backgroundColor = meta.color;

      const cntEl = document.createElement("span");
      cntEl.className = "inframe-chip-count mono";
      cntEl.textContent = String(count);

      const lblEl = document.createElement("span");
      lblEl.className = "inframe-chip-label";
      lblEl.textContent = meta.label;

      chip.append(dot, cntEl, lblEl);
      frag.appendChild(chip);
    }
    dom.inFrameChips.appendChild(frag);
  }

  function renderAnalyticsDashboard() {
    if (!studio.openCamId || !dom.modal || dom.modal.hidden) return;
    const cam = getCamera(studio.openCamId);
    const app = appBridge();
    if (!cam || !app) return;

    const snap = getCurrentAnalyticsSnapshot();

    // Header badges
    if (dom.engineBadge) {
      dom.engineBadge.textContent = snap.engineLabel;
      dom.engineBadge.classList.toggle("is-backend", studio.engineMode === "backend");
      dom.engineBadge.classList.toggle("is-yolo", studio.engineMode === "browser" && LocalOnnxRuntime.available && !snap.loadingModel);
      dom.engineBadge.classList.toggle("is-loading", studio.engineMode === "browser" && snap.loadingModel);
      dom.engineBadge.classList.toggle("is-fallback", snap.usingFallback && !snap.loadingModel);
    }
    if (dom.fpsBadge) {
      dom.fpsBadge.classList.toggle("is-running", snap.running);
      dom.fpsBadge.textContent = snap.loadingModel
        ? "Loading AI..."
        : snap.running
          ? (snap.fps > 0 ? `${snap.fps.toFixed(1)} FPS` : "Running")
          : "Idle";
    }

    // Start / Stop button
    if (dom.btnToggle) {
      if (studio.engineMode === "browser" && snap.running && snap.loadingModel) {
        dom.btnToggle.textContent = "Loading YOLOv8n... (Cancel)";
        dom.btnToggle.className = "btn btn-secondary btn-sm";
      } else {
        dom.btnToggle.textContent = snap.running ? "Stop Counting" : "Start Counting";
        dom.btnToggle.className = snap.running ? "btn btn-danger btn-sm" : "btn btn-live btn-sm";
      }
    }

    // Prominent "In Frame Now" Strip (counts stopped & moving objects!)
    renderInFrameStrip(snap.inFrame, snap.running);

    // KPI Pulse Strip
    const w1m = snap.windows["1m"] || makeEmptyWindow();
    const w1h = snap.windows["1h"] || makeEmptyWindow();
    if (dom.kpi1m) dom.kpi1m.textContent = String(w1m.total || 0);
    if (dom.kpiIn) dom.kpiIn.textContent = String(w1h.in || 0);
    if (dom.kpiOut) dom.kpiOut.textContent = String(w1h.out || 0);
    if (dom.kpiTracks) dom.kpiTracks.textContent = String(snap.activeTracks.length);
    if (dom.lastUpdated) {
      dom.lastUpdated.textContent = snap.loadingModel
        ? "Loading YOLOv8n"
        : snap.running
          ? `Live ${formatTimeShort(Date.now() / 1000)}`
          : "Standby";
    }

    // 4-Window Rolling Matrix Table
    ["1m", "15m", "30m", "1h"].forEach((wk) => {
      const w = snap.windows[wk] || makeEmptyWindow();
      const cells = dom.statCells[wk];
      if (!cells) return;
      if (cells.in) cells.in.textContent = String(w.in || 0);
      if (cells.out) cells.out.textContent = String(w.out || 0);
      if (cells.total) cells.total.textContent = String(w.total || 0);
      const veh = w.vehicles || { in: 0, out: 0 };
      const ppl = w.people || { in: 0, out: 0 };
      if (cells.veh) cells.veh.textContent = `${veh.in || 0} / ${veh.out || 0}`;
      if (cells.ppl) cells.ppl.textContent = `${ppl.in || 0} / ${ppl.out || 0}`;
    });

    // 5-Type Breakdown Card
    renderTypeBreakdown(snap.windows[studio.breakdownWindow] || makeEmptyWindow());

    // Recent Crossings Ticker
    renderRecentCrossings(studio.openCamId);
  }

  function renderTypeBreakdown(windowBucket) {
    if (!dom.typeList) return;
    const byType = windowBucket && windowBucket.by_type ? windowBucket.by_type : {};
    let maxTotal = 1;
    ALL_CLASSES.forEach((cls) => {
      const t = byType[cls] ? Number(byType[cls].total || 0) : 0;
      if (t > maxTotal) maxTotal = t;
    });

    dom.typeList.replaceChildren();
    const frag = document.createDocumentFragment();

    ALL_CLASSES.forEach((cls) => {
      const meta = CLASS_META[cls];
      const stats = byType[cls] || { in: 0, out: 0, total: 0 };
      const inVal = Number(stats.in || 0);
      const outVal = Number(stats.out || 0);
      const totVal = Number(stats.total || 0);

      const row = document.createElement("div");
      row.className = totVal > 0 ? "analytics-type-row has-count" : "analytics-type-row";

      const top = document.createElement("div");
      top.className = "analytics-type-top";

      const nameWrap = document.createElement("span");
      nameWrap.className = "analytics-type-name";

      const swatch = document.createElement("span");
      swatch.className = "analytics-type-swatch";
      swatch.style.backgroundColor = meta.color;

      const labelEl = document.createElement("span");
      labelEl.textContent = meta.label;

      nameWrap.append(swatch, labelEl);

      const totalEl = document.createElement("span");
      totalEl.className = "analytics-type-total mono";
      totalEl.textContent = String(totVal);

      top.append(nameWrap, totalEl);

      const metaRow = document.createElement("div");
      metaRow.className = "analytics-type-meta mono";

      const inEl = document.createElement("span");
      inEl.className = "analytics-type-in";
      inEl.textContent = `IN ${inVal}`;

      const outEl = document.createElement("span");
      outEl.className = "analytics-type-out";
      outEl.textContent = `OUT ${outVal}`;

      metaRow.append(inEl, outEl);

      const track = document.createElement("div");
      track.className = "analytics-bar-track";

      const barIn = document.createElement("div");
      barIn.className = "analytics-bar-in";
      barIn.style.width = `${Math.round((inVal / maxTotal) * 100)}%`;

      const barOut = document.createElement("div");
      barOut.className = "analytics-bar-out";
      barOut.style.width = `${Math.round((outVal / maxTotal) * 100)}%`;

      track.append(barIn, barOut);
      row.append(top, metaRow, track);
      frag.appendChild(row);
    });

    dom.typeList.appendChild(frag);
  }

  function renderRecentCrossings(camId) {
    if (!dom.recentList || !dom.recentEmpty) return;
    let items = studio.recentCrossings.get(camId) || [];
    if (items.length === 0 && studio.engineMode === "browser") {
      const stored = LocalStore.getEvents(camId);
      if (stored.length > 0) {
        items = stored.slice(-5).reverse();
      }
    }

    if (items.length === 0) {
      dom.recentEmpty.hidden = false;
      dom.recentList.hidden = true;
      dom.recentList.replaceChildren();
      return;
    }

    dom.recentEmpty.hidden = true;
    dom.recentList.hidden = false;
    dom.recentList.replaceChildren();

    const frag = document.createDocumentFragment();
    items.slice(0, 5).forEach((evt) => {
      const li = document.createElement("li");
      li.className = "analytics-recent-item";

      const left = document.createElement("div");
      left.className = "analytics-recent-left";

      const dirPill = document.createElement("span");
      const isOut = evt.direction === "out";
      dirPill.className = isOut
        ? "analytics-dir-pill analytics-dir-pill--out mono"
        : "analytics-dir-pill analytics-dir-pill--in mono";
      dirPill.textContent = isOut ? "OUT" : "IN";

      const clsKey = normalizeClass(evt.obj_class);
      const clsEl = document.createElement("span");
      clsEl.className = "analytics-recent-class";
      clsEl.textContent = CLASS_META[clsKey] ? CLASS_META[clsKey].label : clsKey;

      left.append(dirPill, clsEl);

      if (evt.track_id) {
        const trEl = document.createElement("span");
        trEl.className = "analytics-recent-track mono";
        trEl.textContent = `#${evt.track_id}`;
        left.appendChild(trEl);
      }

      const timeEl = document.createElement("span");
      timeEl.className = "analytics-recent-time mono";
      timeEl.textContent = formatTimeShort(evt.ts || Date.now() / 1000);

      li.append(left, timeEl);
      frag.appendChild(li);
    });
    dom.recentList.appendChild(frag);
  }

  /* ------------------ Interactive Counting Line Canvas ----------------------- */

  function syncCanvasResolution() {
    if (!dom.canvas || !dom.viewport) return null;
    const rect = dom.viewport.getBoundingClientRect();
    const w = Math.max(1, Math.round(rect.width));
    const h = Math.max(1, Math.round(rect.height));
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const targetW = Math.round(w * dpr);
    const targetH = Math.round(h * dpr);
    if (dom.canvas.width !== targetW || dom.canvas.height !== targetH) {
      dom.canvas.width = targetW;
      dom.canvas.height = targetH;
    }
    return { w, h, dpr };
  }

  function drawArrow(ctx, fromX, fromY, toX, toY, color, label) {
    const angle = Math.atan2(toY - fromY, toX - fromX);
    const headLen = 9;

    ctx.save();
    ctx.strokeStyle = color;
    ctx.fillStyle = color;
    ctx.lineWidth = 2.6;
    ctx.lineCap = "round";

    ctx.beginPath();
    ctx.moveTo(fromX, fromY);
    ctx.lineTo(toX, toY);
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(toX, toY);
    ctx.lineTo(toX - headLen * Math.cos(angle - Math.PI / 6), toY - headLen * Math.sin(angle - Math.PI / 6));
    ctx.lineTo(toX - headLen * Math.cos(angle + Math.PI / 6), toY - headLen * Math.sin(angle + Math.PI / 6));
    ctx.closePath();
    ctx.fill();

    // Label pill next to arrowhead
    ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
    const tw = ctx.measureText(label).width;
    const padX = 6;
    const pillW = tw + padX * 2;
    const pillH = 20;
    const lx = toX + Math.cos(angle) * 16 - pillW * 0.5;
    const ly = toY + Math.sin(angle) * 16 - pillH * 0.5;

    ctx.fillStyle = "rgba(6, 12, 20, 0.86)";
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.4;
    ctx.beginPath();
    if (typeof ctx.roundRect === "function") {
      ctx.roundRect(lx, ly, pillW, pillH, 5);
    } else {
      ctx.rect(lx, ly, pillW, pillH);
    }
    ctx.fill();
    ctx.stroke();

    ctx.fillStyle = color;
    ctx.textAlign = "center";
    ctx.textBaseline = "middle";
    ctx.fillText(label, lx + pillW * 0.5, ly + pillH * 0.5 + 0.5);
    ctx.restore();
  }

  function getMediaContentRect(w, h) {
    let natW = 0;
    let natH = 0;
    if (dom.feedVideo && !dom.feedVideo.hidden && dom.feedVideo.videoWidth > 0 && dom.feedVideo.videoHeight > 0) {
      natW = dom.feedVideo.videoWidth;
      natH = dom.feedVideo.videoHeight;
    } else if (dom.feedImg && !dom.feedImg.hidden && dom.feedImg.naturalWidth > 0 && dom.feedImg.naturalHeight > 0) {
      natW = dom.feedImg.naturalWidth;
      natH = dom.feedImg.naturalHeight;
    }
    if (natW <= 0 || natH <= 0 || w <= 0 || h <= 0) {
      return { x: 0, y: 0, w, h };
    }
    const scale = Math.min(w / natW, h / natH);
    const drawW = natW * scale;
    const drawH = natH * scale;
    return {
      x: (w - drawW) * 0.5,
      y: (h - drawH) * 0.5,
      w: drawW,
      h: drawH
    };
  }

  function renderCanvasFrame() {
    if (!studio.openCamId || !dom.modal || dom.modal.hidden) {
      studio.renderRafId = null;
      return;
    }

    const dims = syncCanvasResolution();
    if (dims && dom.canvas) {
      const ctx = dom.canvas.getContext("2d");
      const { w, h, dpr } = dims;
      const mr = getMediaContentRect(w, h);
      const toX = (nx) => mr.x + nx * mr.w;
      const toY = (ny) => mr.y + ny * mr.h;

      ctx.save();
      ctx.scale(dpr, dpr);
      ctx.clearRect(0, 0, w, h);

      const cfg = getActiveConfig(studio.openCamId);
      const snap = getCurrentAnalyticsSnapshot();
      const line = cfg.line;

      // 1. Draw live active tracks (motion trails + color-coded bounding boxes + labels)
      const tracks = snap.activeTracks || [];
      for (let i = 0; i < tracks.length; i += 1) {
        const tr = tracks[i];
        if (!tr || !Array.isArray(tr.bbox) || tr.bbox.length < 4) continue;
        const cls = normalizeClass(tr.obj_class);
        const meta = CLASS_META[cls] || CLASS_META.car;
        const color = meta.color;

        // Motion trail
        if (Array.isArray(tr.trail) && tr.trail.length > 1) {
          ctx.save();
          ctx.strokeStyle = color;
          ctx.globalAlpha = 0.55;
          ctx.lineWidth = 2;
          ctx.beginPath();
          for (let t = 0; t < tr.trail.length; t += 1) {
            const px = toX(tr.trail[t][0]);
            const py = toY(tr.trail[t][1]);
            if (t === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          }
          ctx.stroke();
          ctx.restore();
        }

        const bx = toX(tr.bbox[0]);
        const by = toY(tr.bbox[1]);
        const bw = Math.max(4, (tr.bbox[2] - tr.bbox[0]) * mr.w);
        const bh = Math.max(4, (tr.bbox[3] - tr.bbox[1]) * mr.h);

        ctx.save();
        ctx.strokeStyle = color;
        ctx.lineWidth = tr.crossed ? 2.6 : 2;
        ctx.strokeRect(bx, by, bw, bh);

        ctx.fillStyle = color;
        ctx.globalAlpha = tr.crossed ? 0.16 : 0.08;
        ctx.fillRect(bx, by, bw, bh);
        ctx.restore();

        // Label badge
        const confPct = typeof tr.confidence === "number" ? ` ${Math.round(tr.confidence * 100)}%` : "";
        const labelText = `${meta.label} #${tr.id}${confPct}`;
        ctx.save();
        ctx.font = "600 11px -apple-system, BlinkMacSystemFont, Inter, sans-serif";
        const tw = ctx.measureText(labelText).width;
        const lx = clamp(bx, 2, Math.max(2, w - tw - 12));
        const ly = Math.max(2, by - 19);
        ctx.fillStyle = "rgba(6, 10, 18, 0.86)";
        ctx.fillRect(lx, ly, tw + 10, 17);
        ctx.strokeStyle = color;
        ctx.lineWidth = 1;
        ctx.strokeRect(lx, ly, tw + 10, 17);
        ctx.fillStyle = "#f8fafc";
        ctx.textBaseline = "middle";
        ctx.fillText(labelText, lx + 5, ly + 9);
        ctx.restore();
      }

      // 2. Draw virtual counting line (glow + dashed core)
      const x1 = toX(line.x1);
      const y1 = toY(line.y1);
      const x2 = toX(line.x2);
      const y2 = toY(line.y2);
      const nowMs = performance.now();
      const recentFlash = studio.flashes.some((f) => nowMs - f.createdAt < 350);

      ctx.save();
      ctx.strokeStyle = recentFlash ? "rgba(52, 211, 153, 0.55)" : "rgba(56, 189, 248, 0.32)";
      ctx.lineWidth = recentFlash ? 11 : 8;
      ctx.lineCap = "round";
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();

      ctx.strokeStyle = recentFlash ? "#6ee7b7" : "#f8fafc";
      ctx.lineWidth = 2.6;
      ctx.setLineDash([8, 5]);
      ctx.beginPath();
      ctx.moveTo(x1, y1);
      ctx.lineTo(x2, y2);
      ctx.stroke();
      ctx.restore();

      // 3. Draw directional normal arrows (IN emerald / OUT cyan) matching exact cross-product math
      const dx = x2 - x1;
      const dy = y2 - y1;
      const segLen = Math.hypot(dx, dy) || 1;
      // Normal pointing toward positive signedSide: (-dy/len, +dx/len)
      let inNx = -dy / segLen;
      let inNy = dx / segLen;
      if (cfg.invert_direction) {
        inNx = -inNx;
        inNy = -inNy;
      }
      const midX = (x1 + x2) * 0.5;
      const midY = (y1 + y2) * 0.5;
      const offset = 12;
      const arrowLen = 28;

      drawArrow(
        ctx,
        midX + inNx * offset,
        midY + inNy * offset,
        midX + inNx * (offset + arrowLen),
        midY + inNy * (offset + arrowLen),
        "#34d399",
        "IN \u2191"
      );
      drawArrow(
        ctx,
        midX - inNx * offset,
        midY - inNy * offset,
        midX - inNx * (offset + arrowLen),
        midY - inNy * (offset + arrowLen),
        "#38bdf8",
        "OUT \u2193"
      );

      // 4. Draw draggable A / B endpoint handles
      const drawHandle = (hx, hy, tag, active) => {
        ctx.save();
        ctx.beginPath();
        ctx.arc(hx, hy, active ? 13 : 11, 0, Math.PI * 2);
        ctx.fillStyle = active ? "#38bdf8" : "#0f172a";
        ctx.fill();
        ctx.lineWidth = 2.5;
        ctx.strokeStyle = active ? "#f8fafc" : "#38bdf8";
        ctx.stroke();

        ctx.fillStyle = active ? "#03131d" : "#f8fafc";
        ctx.font = "700 11px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText(tag, hx, hy + 0.5);
        ctx.restore();
      };

      drawHandle(x1, y1, "A", studio.dragMode === "a" || studio.hoverHandle === "a");
      drawHandle(x2, y2, "B", studio.dragMode === "b" || studio.hoverHandle === "b");

      // 5. Draw crossing flash ripples & floating +1 labels
      const aliveFlashes = [];
      for (let i = 0; i < studio.flashes.length; i += 1) {
        const f = studio.flashes[i];
        const age = nowMs - f.createdAt;
        if (age > 1050) continue;
        aliveFlashes.push(f);
        const prog = age / 1050;
        const alpha = 1 - prog;
        const fx = toX(f.cx);
        const fy = toY(f.cy);
        const fColor = f.direction === "out" ? "#38bdf8" : "#34d399";
        const clsMeta = CLASS_META[f.objClass] || CLASS_META.car;

        ctx.save();
        ctx.globalAlpha = alpha;
        ctx.strokeStyle = fColor;
        ctx.lineWidth = 2.4;
        ctx.beginPath();
        ctx.arc(fx, fy, 10 + prog * 24, 0, Math.PI * 2);
        ctx.stroke();

        ctx.font = "700 12px ui-monospace, SFMono-Regular, Menlo, monospace";
        ctx.fillStyle = fColor;
        ctx.textAlign = "center";
        ctx.fillText(
          `+1 ${f.direction.toUpperCase()} ${clsMeta.label}`,
          fx,
          fy - 14 - prog * 20
        );
        ctx.restore();
      }
      studio.flashes = aliveFlashes;
      ctx.restore();
    }

    studio.renderRafId = window.requestAnimationFrame(renderCanvasFrame);
  }

  function startCanvasLoop() {
    if (studio.renderRafId === null) {
      studio.renderRafId = window.requestAnimationFrame(renderCanvasFrame);
    }
  }

  function stopCanvasLoop() {
    if (studio.renderRafId !== null) {
      window.cancelAnimationFrame(studio.renderRafId);
      studio.renderRafId = null;
    }
  }

  /* ------------------ Pointer Events for Draggable Line ---------------------- */

  function getCanvasNormPoint(event) {
    const rect = dom.canvas.getBoundingClientRect();
    const mr = getMediaContentRect(rect.width, rect.height);
    const localX = event.clientX - rect.left;
    const localY = event.clientY - rect.top;
    const x = clamp((localX - mr.x) / Math.max(1, mr.w), 0.02, 0.98);
    const y = clamp((localY - mr.y) / Math.max(1, mr.h), 0.02, 0.98);
    return { x, y, px: localX, py: localY, rect, mr };
  }

  function pointToSegmentDistPx(px, py, x1, y1, x2, y2) {
    const vx = x2 - x1;
    const vy = y2 - y1;
    const lenSq = vx * vx + vy * vy;
    let t = 0;
    if (lenSq > 0) {
      t = clamp(((px - x1) * vx + (py - y1) * vy) / lenSq, 0, 1);
    }
    return Math.hypot(px - (x1 + t * vx), py - (y1 + t * vy));
  }

  function hitTestLine(event) {
    if (!studio.openCamId) return null;
    const { px, py, mr } = getCanvasNormPoint(event);
    const cfg = getActiveConfig(studio.openCamId);
    const ax = mr.x + cfg.line.x1 * mr.w;
    const ay = mr.y + cfg.line.y1 * mr.h;
    const bx = mr.x + cfg.line.x2 * mr.w;
    const by = mr.y + cfg.line.y2 * mr.h;

    const handleRadius = event.pointerType === "touch" ? 26 : 18;
    if (Math.hypot(px - ax, py - ay) <= handleRadius) return "a";
    if (Math.hypot(px - bx, py - by) <= handleRadius) return "b";
    if (pointToSegmentDistPx(px, py, ax, ay, bx, by) <= 12) return "line";
    return null;
  }

  function handleCanvasPointerDown(event) {
    if (!studio.openCamId) return;
    const hit = hitTestLine(event);
    if (!hit) return;
    event.preventDefault();
    const pt = getCanvasNormPoint(event);
    const cfg = getActiveConfig(studio.openCamId);

    studio.dragMode = hit;
    studio.dragStartNorm = { x: pt.x, y: pt.y };
    studio.dragStartLine = { ...cfg.line };
    dom.canvas.classList.add("is-dragging");
    if (typeof dom.canvas.setPointerCapture === "function") {
      try {
        dom.canvas.setPointerCapture(event.pointerId);
      } catch {
        // ignore
      }
    }
  }

  function handleCanvasPointerMove(event) {
    if (!studio.openCamId) return;
    if (!studio.dragMode) {
      const hit = hitTestLine(event);
      studio.hoverHandle = hit;
      dom.canvas.classList.toggle("is-hover-handle", Boolean(hit));
      return;
    }

    event.preventDefault();
    const pt = getCanvasNormPoint(event);
    const cfg = getActiveConfig(studio.openCamId);
    const nextLine = { ...cfg.line };

    if (studio.dragMode === "a") {
      nextLine.x1 = pt.x;
      nextLine.y1 = pt.y;
    } else if (studio.dragMode === "b") {
      nextLine.x2 = pt.x;
      nextLine.y2 = pt.y;
    } else if (studio.dragMode === "line" && studio.dragStartNorm && studio.dragStartLine) {
      const dx = pt.x - studio.dragStartNorm.x;
      const dy = pt.y - studio.dragStartNorm.y;
      const minX = Math.min(studio.dragStartLine.x1, studio.dragStartLine.x2);
      const maxX = Math.max(studio.dragStartLine.x1, studio.dragStartLine.x2);
      const minY = Math.min(studio.dragStartLine.y1, studio.dragStartLine.y2);
      const maxY = Math.max(studio.dragStartLine.y1, studio.dragStartLine.y2);
      const clampedDx = clamp(dx, 0.02 - minX, 0.98 - maxX);
      const clampedDy = clamp(dy, 0.02 - minY, 0.98 - maxY);
      nextLine.x1 = studio.dragStartLine.x1 + clampedDx;
      nextLine.y1 = studio.dragStartLine.y1 + clampedDy;
      nextLine.x2 = studio.dragStartLine.x2 + clampedDx;
      nextLine.y2 = studio.dragStartLine.y2 + clampedDy;
    }

    setActiveConfig(studio.openCamId, { ...cfg, line: nextLine }, false);
  }

  function handleCanvasPointerUp(event) {
    if (!studio.dragMode) return;
    const camId = studio.openCamId;
    studio.dragMode = null;
    studio.dragStartNorm = null;
    studio.dragStartLine = null;
    dom.canvas.classList.remove("is-dragging");
    if (typeof dom.canvas.releasePointerCapture === "function") {
      try {
        dom.canvas.releasePointerCapture(event.pointerId);
      } catch {
        // ignore
      }
    }
    if (camId) {
      const cfg = getActiveConfig(camId);
      setActiveConfig(camId, cfg, true);
    }
  }

  /* ------------------------ User Control Actions ----------------------------- */

  async function handleToggleCounting() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;

    if (studio.engineMode === "backend") {
      if (!isBackendSupported()) {
        app.showToast(CLOUD_BACKEND_TOOLTIP, "info");
        return;
      }
      const running = isCurrentCameraRunning();
      dom.btnToggle.disabled = true;
      try {
        if (running) {
          const res = await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/stop`, {
            method: "POST"
          });
          if (!res.ok) {
            app.showToast((res.data && res.data.message) || "Failed to stop backend counter.", "error");
          } else {
            app.showToast("Local 24/7 AI counter stopped.", "info", 2600);
          }
        } else {
          const cfg = getActiveConfig(camId);
          const res = await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/start`, {
            method: "POST",
            body: cfg
          });
          if (!res.ok) {
            app.showToast((res.data && res.data.message) || "Failed to start backend counter.", "error");
          } else {
            app.showToast("Local 24/7 AI counter started.", "success", 2800);
          }
        }
        await Promise.all([fetchBackendStatus(), pollBackendCamera(camId)]);
      } finally {
        dom.btnToggle.disabled = false;
      }
      return;
    }

    // Browser Real-Time AI toggle
    const sess = getOrCreateBrowserSession(camId);
    if (sess.running) {
      stopBrowserSession(camId);
      app.showToast("Browser AI counter stopped.", "info", 2400);
    } else {
      const cam = getCamera(camId);
      if (cam && !cam.enabled && app.normalizeState(cam) === "off") {
        await app.toggleCamera(cam, true);
      }
      if (!LocalOnnxRuntime.available) {
        app.showToast("Loading YOLOv8n AI model (12 MB) — counting starts automatically when ready.", "info", 3500);
      } else {
        app.showToast("Browser YOLOv8n AI started — drag handles A / B to align line.", "success", 3000);
      }
      startBrowserSession(camId);
    }
  }

  async function handleFlipDirection() {
    const camId = studio.openCamId;
    if (!camId) return;
    const cfg = getActiveConfig(camId);
    cfg.invert_direction = !cfg.invert_direction;
    setActiveConfig(camId, cfg, true);
    const app = appBridge();
    if (app) app.showToast("Flipped IN / OUT crossing direction.", "info", 2000);
  }

  async function handleResetCounts() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;

    if (studio.engineMode === "backend" && isBackendSupported()) {
      const res = await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/reset`, {
        method: "POST"
      });
      if (!res.ok) {
        app.showToast("Failed to reset backend counts.", "error");
        return;
      }
      studio.recentCrossings.set(camId, []);
      await pollBackendCamera(camId);
      app.showToast("Backend SQLite counts reset to zero.", "info", 2400);
      return;
    }

    LocalStore.resetCamera(camId);
    const sess = studio.browserSessions.get(camId);
    if (sess) sess.tracker.reset();
    studio.recentCrossings.set(camId, []);
    renderAnalyticsDashboard();
    updateCameraCardPills();
    app.showToast("Counts reset to zero.", "info", 2400);
  }

  async function handleFilterSettingChange() {
    const camId = studio.openCamId;
    if (!camId) return;
    const cfg = getActiveConfig(camId);
    cfg.count_vehicles = Boolean(dom.countVehicles && dom.countVehicles.checked);
    cfg.count_people = Boolean(dom.countPeople && dom.countPeople.checked);
    cfg.confidence = clamp(Number(dom.confidence ? dom.confidence.value : 0.28) || 0.28, 0.15, 0.85);
    if (dom.confidenceVal) {
      dom.confidenceVal.textContent = cfg.confidence.toFixed(2);
    }
    setActiveConfig(camId, cfg, false);

    // If backend is actively running, push updated config cleanly
    if (studio.engineMode === "backend" && isBackendSupported() && isCurrentCameraRunning()) {
      const app = appBridge();
      if (app) {
        await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/start`, {
          method: "POST",
          body: cfg
        });
      }
    }
  }

  /* --------------- Camera Location, Saved Reports & CSV Export --------------- */

  function getCameraLocationMeta(cam) {
    if (!cam) return { location: "", latitude: null, longitude: null };
    const loc = String(cam.location || "").trim() ||
      [cam.city, cam.country].map((s) => String(s || "").trim()).filter(Boolean).join(", ");
    const lat = parseOptionalCoord(cam.latitude, -90, 90);
    const lon = parseOptionalCoord(cam.longitude, -180, 180);
    return { location: loc, latitude: lat, longitude: lon };
  }

  function updateCameraMetaSubtitle(cam) {
    if (!dom.camMeta || !cam) return;
    const locMeta = getCameraLocationMeta(cam);
    const gpsStr = formatGpsShort(locMeta.latitude, locMeta.longitude);
    const parts = [
      locMeta.location,
      gpsStr ? `GPS ${gpsStr}` : "",
      cam.ip,
      cam.vendor
    ].filter(Boolean);
    dom.camMeta.textContent = parts.join(" \u2022 ") || "Drag A / B handles to align the counting line";
  }

  function syncLocationInputs(cam) {
    const locMeta = getCameraLocationMeta(cam);
    if (dom.locationInput) dom.locationInput.value = locMeta.location;
    if (dom.latInput) dom.latInput.value = locMeta.latitude !== null ? String(locMeta.latitude) : "";
    if (dom.lonInput) dom.lonInput.value = locMeta.longitude !== null ? String(locMeta.longitude) : "";
    if (dom.btnUseGps) {
      dom.btnUseGps.hidden = !(navigator && navigator.geolocation);
    }
  }

  function readLocationInputs() {
    const location = dom.locationInput ? dom.locationInput.value.trim().slice(0, 160) : "";
    const rawLat = dom.latInput ? dom.latInput.value.trim() : "";
    const rawLon = dom.lonInput ? dom.lonInput.value.trim() : "";
    const latitude = rawLat === "" ? null : parseOptionalCoord(rawLat, -90, 90);
    const longitude = rawLon === "" ? null : parseOptionalCoord(rawLon, -180, 180);
    if (rawLat !== "" && latitude === null) {
      return { ok: false, message: "Latitude must be a number between -90 and 90." };
    }
    if (rawLon !== "" && longitude === null) {
      return { ok: false, message: "Longitude must be a number between -180 and 180." };
    }
    return { ok: true, location, latitude, longitude };
  }

  async function handleSaveLocation() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;
    const parsed = readLocationInputs();
    if (!parsed.ok) {
      app.showToast(parsed.message, "error");
      return;
    }
    if (dom.btnSaveLocation) {
      dom.btnSaveLocation.disabled = true;
      dom.btnSaveLocation.textContent = "Saving...";
    }
    try {
      const res = typeof app.updateCameraLocation === "function"
        ? await app.updateCameraLocation(camId, {
            location: parsed.location,
            latitude: parsed.latitude,
            longitude: parsed.longitude
          })
        : { ok: false, message: "Location update helper unavailable." };
      if (!res.ok) {
        app.showToast(res.message || "Failed to save location.", "error");
        return;
      }
      const updatedCam = res.camera || getCamera(camId);
      if (updatedCam) {
        syncLocationInputs(updatedCam);
        updateCameraMetaSubtitle(updatedCam);
      }
      app.showToast("Saved camera location & GPS coordinates.", "success", 2600);
    } finally {
      if (dom.btnSaveLocation) {
        dom.btnSaveLocation.disabled = false;
        dom.btnSaveLocation.textContent = "Save Location";
      }
    }
  }

  function handleUseMyGps() {
    const app = appBridge();
    if (!navigator || !navigator.geolocation) {
      if (app) app.showToast("Geolocation is not available in this browser.", "info");
      return;
    }
    if (dom.btnUseGps) {
      dom.btnUseGps.disabled = true;
      dom.btnUseGps.textContent = "Locating...";
    }
    navigator.geolocation.getCurrentPosition(
      (pos) => {
        if (dom.btnUseGps) {
          dom.btnUseGps.disabled = false;
          dom.btnUseGps.textContent = "Use My GPS";
        }
        const lat = Math.round(pos.coords.latitude * 1000000) / 1000000;
        const lon = Math.round(pos.coords.longitude * 1000000) / 1000000;
        if (dom.latInput) dom.latInput.value = String(lat);
        if (dom.lonInput) dom.lonInput.value = String(lon);
        if (app) app.showToast(`Filled GPS (${lat.toFixed(4)}, ${lon.toFixed(4)}). Click Save Location to store.`, "info", 3200);
      },
      (err) => {
        if (dom.btnUseGps) {
          dom.btnUseGps.disabled = false;
          dom.btnUseGps.textContent = "Use My GPS";
        }
        if (app) app.showToast((err && err.message) || "Unable to read device GPS.", "error");
      },
      { enableHighAccuracy: false, timeout: 8000, maximumAge: 60000 }
    );
  }

  async function loadSavedReports() {
    const app = appBridge();
    if (!app) return [];
    if (!isCloudMode()) {
      const res = await app.apiRequest("/api/analytics/reports");
      if (res.ok && res.data && Array.isArray(res.data.reports)) {
        studio.savedReports = res.data.reports.map((r) => normalizeReportRecord(r));
        renderSavedReports();
        return studio.savedReports;
      }
    }
    studio.savedReports = SavedReportsStore.list();
    renderSavedReports();
    return studio.savedReports;
  }

  function renderSavedReports() {
    if (!dom.savedList || !dom.savedEmpty) return;
    const reports = Array.isArray(studio.savedReports) ? studio.savedReports : [];
    if (dom.savedCount) {
      dom.savedCount.textContent = String(reports.length);
    }

    if (reports.length === 0) {
      dom.savedEmpty.hidden = false;
      dom.savedList.hidden = true;
      dom.savedList.replaceChildren();
      return;
    }

    dom.savedEmpty.hidden = true;
    dom.savedList.hidden = false;
    dom.savedList.replaceChildren();

    const frag = document.createDocumentFragment();
    reports.slice(0, 50).forEach((rep) => {
      const li = document.createElement("li");
      li.className = "analytics-saved-item";

      const main = document.createElement("div");
      main.className = "analytics-saved-main";

      const titleRow = document.createElement("div");
      titleRow.className = "analytics-saved-title-row";

      const camEl = document.createElement("span");
      camEl.className = "analytics-saved-cam";
      camEl.textContent = rep.camera_name || rep.camera_id || "Camera";

      const timeEl = document.createElement("span");
      timeEl.className = "analytics-saved-time mono";
      timeEl.textContent = formatSavedTimestamp(rep.saved_at);

      titleRow.append(camEl, timeEl);

      const gpsText = formatGpsShort(rep.latitude, rep.longitude);
      const subParts = [rep.location, gpsText ? `GPS ${gpsText}` : ""].filter(Boolean);
      const subEl = document.createElement("div");
      subEl.className = "analytics-saved-sub";
      subEl.textContent = subParts.length > 0 ? subParts.join(" \u2022 ") : "No location / GPS set";

      const w1h = (rep.windows && rep.windows["1h"]) || makeEmptyWindow();
      const countsEl = document.createElement("div");
      countsEl.className = "analytics-saved-counts mono";
      countsEl.textContent = `1h: IN ${Number(w1h.in || 0)} / OUT ${Number(w1h.out || 0)} (Total ${Number(w1h.total || 0)})`;

      main.append(titleRow, subEl, countsEl);

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "analytics-saved-del";
      delBtn.setAttribute("aria-label", `Delete saved report for ${rep.camera_name || rep.camera_id}`);
      delBtn.title = "Delete saved snapshot";
      delBtn.textContent = "\u00d7";
      delBtn.addEventListener("click", () => handleDeleteSavedReport(rep.id));

      li.append(main, delBtn);
      frag.appendChild(li);
    });

    dom.savedList.appendChild(frag);
  }

  async function handleSaveCountData() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;
    const cam = getCamera(camId);
    const camName = (cam && (cam.name || cam.ip)) || camId;
    const snap = getCurrentAnalyticsSnapshot();

    const locParsed = readLocationInputs();
    if (!locParsed.ok) {
      app.showToast(locParsed.message, "error");
      return;
    }

    // If user edited location/GPS in the modal inputs before saving counts, persist location too
    if (cam && typeof app.updateCameraLocation === "function") {
      const prev = getCameraLocationMeta(cam);
      if (
        locParsed.location !== prev.location ||
        locParsed.latitude !== prev.latitude ||
        locParsed.longitude !== prev.longitude
      ) {
        await app.updateCameraLocation(camId, {
          location: locParsed.location,
          latitude: locParsed.latitude,
          longitude: locParsed.longitude
        });
        updateCameraMetaSubtitle(getCamera(camId) || cam);
      }
    }

    const payload = {
      camera_name: camName,
      location: locParsed.location,
      latitude: locParsed.latitude,
      longitude: locParsed.longitude,
      engine: snap.engineLabel || (studio.engineMode === "backend" ? "local_backend" : "browser_ai"),
      windows: snap.windows || makeEmptyWindows(),
      in_frame: snap.inFrame || makeEmptyInFrame(),
      note: ""
    };

    if (dom.btnSaveData) {
      dom.btnSaveData.disabled = true;
      dom.btnSaveData.textContent = "Saving...";
    }

    try {
      const w1h = payload.windows["1h"] || makeEmptyWindow();
      if (!isCloudMode()) {
        const res = await app.apiRequest(`/api/cameras/${encodeURIComponent(camId)}/analytics/save`, {
          method: "POST",
          body: payload
        });
        if (res.ok && res.data && res.data.report) {
          await loadSavedReports();
          app.showToast(
            `Saved count snapshot for ${camName} (1h: ${w1h.in || 0} IN / ${w1h.out || 0} OUT).`,
            "success",
            3200
          );
          return;
        }
        if (!res.networkError && res.status >= 400 && res.status !== 404) {
          app.showToast((res.data && res.data.message) || "Failed to save count snapshot.", "error");
          return;
        }
      }

      // Cloud Mode (Vercel Free) or local fallback -> persist in localStorage
      SavedReportsStore.add({
        camera_id: camId,
        ...payload
      });
      studio.savedReports = SavedReportsStore.list();
      renderSavedReports();
      app.showToast(
        `Saved count snapshot for ${camName} (1h: ${w1h.in || 0} IN / ${w1h.out || 0} OUT).`,
        "success",
        3200
      );
    } finally {
      if (dom.btnSaveData) {
        dom.btnSaveData.disabled = false;
        dom.btnSaveData.textContent = "Save Count Data";
      }
    }
  }

  async function handleDeleteSavedReport(reportId) {
    const app = appBridge();
    if (!app || reportId === undefined || reportId === null) return;
    if (!isCloudMode()) {
      const res = await app.apiRequest(`/api/analytics/reports/${encodeURIComponent(String(reportId))}`, {
        method: "DELETE"
      });
      if (res.ok) {
        SavedReportsStore.remove(reportId);
        await loadSavedReports();
        app.showToast("Deleted saved count snapshot.", "info", 2200);
        return;
      }
    }
    SavedReportsStore.remove(reportId);
    studio.savedReports = SavedReportsStore.list();
    renderSavedReports();
    app.showToast("Deleted saved count snapshot.", "info", 2200);
  }

  function formatCsvRow(cells) {
    return cells.map(([val, isNum]) => csvSafeCell(val, Boolean(isNum))).join(",");
  }

  function appendWindowRowsToCsv(lines, recordType, isoTs, meta, engine, windows, note) {
    const winObj = windows || makeEmptyWindows();
    ["1m", "15m", "30m", "1h"].forEach((wk) => {
      const w = winObj[wk] || makeEmptyWindow();
      const veh = w.vehicles || { in: 0, out: 0 };
      const ppl = w.people || { in: 0, out: 0 };
      const by = w.by_type || {};
      const cCar = by.car || { in: 0, out: 0 };
      const cBus = by.bus || { in: 0, out: 0 };
      const cTruck = by.truck || { in: 0, out: 0 };
      const cMoto = by.motorbike || { in: 0, out: 0 };
      const cPerson = by.person || { in: 0, out: 0 };

      lines.push(formatCsvRow([
        [recordType, false],
        [isoTs, false],
        [meta.camera_id, false],
        [meta.camera_name, false],
        [meta.location, false],
        [meta.latitude, true],
        [meta.longitude, true],
        [engine, false],
        [wk, false],
        ["", false],
        ["all", false],
        [Number(w.in || 0), true],
        [Number(w.out || 0), true],
        [Number(w.total || 0), true],
        [Number(veh.in || 0), true],
        [Number(veh.out || 0), true],
        [Number(ppl.in || 0), true],
        [Number(ppl.out || 0), true],
        [Number(cCar.in || 0), true],
        [Number(cCar.out || 0), true],
        [Number(cBus.in || 0), true],
        [Number(cBus.out || 0), true],
        [Number(cTruck.in || 0), true],
        [Number(cTruck.out || 0), true],
        [Number(cMoto.in || 0), true],
        [Number(cMoto.out || 0), true],
        [Number(cPerson.in || 0), true],
        [Number(cPerson.out || 0), true],
        [note || "", false]
      ]));
    });
  }

  function buildClientExportCsv(filterCamId = null) {
    const app = appBridge();
    const camLookup = new Map();
    if (app && typeof app.getCameras === "function") {
      app.getCameras().forEach((c) => {
        if (c && c.id) camLookup.set(c.id, c);
      });
    }

    const resolveCamMeta = (cid, fallbackName = "", fallbackLoc = "", fallbackLat = null, fallbackLon = null) => {
      const cam = camLookup.get(cid) || null;
      const locMeta = getCameraLocationMeta(cam);
      const lat = parseOptionalCoord(fallbackLat !== null && fallbackLat !== undefined ? fallbackLat : locMeta.latitude, -90, 90);
      const lon = parseOptionalCoord(fallbackLon !== null && fallbackLon !== undefined ? fallbackLon : locMeta.longitude, -180, 180);
      return {
        camera_id: cid,
        camera_name: fallbackName || (cam && (cam.name || cam.ip)) || cid,
        location: fallbackLoc || locMeta.location || "",
        latitude: lat,
        longitude: lon
      };
    };

    const lines = [CSV_HEADERS.map((h) => csvSafeCell(h, false)).join(",")];

    // 1. Saved count reports (from active list or localStorage)
    const sourceReports = studio.savedReports.length > 0 && !isCloudMode()
      ? studio.savedReports
      : SavedReportsStore.list();
    const reports = filterCamId
      ? sourceReports.filter((r) => r.camera_id === filterCamId)
      : sourceReports;

    reports.forEach((rep) => {
      const iso = new Date(toEpochSec(rep.saved_at) * 1000).toISOString();
      const meta = resolveCamMeta(rep.camera_id, rep.camera_name, rep.location, rep.latitude, rep.longitude);
      appendWindowRowsToCsv(lines, "saved_report", iso, meta, rep.engine || "browser_ai", rep.windows, rep.note || "");
    });

    // 2. Include live current rolling snapshot when exporting a single camera (or if no saved reports yet)
    if (filterCamId && studio.openCamId === filterCamId) {
      const snap = getCurrentAnalyticsSnapshot();
      const locParsed = readLocationInputs();
      const meta = resolveCamMeta(
        filterCamId,
        "",
        locParsed.ok ? locParsed.location : "",
        locParsed.ok ? locParsed.latitude : null,
        locParsed.ok ? locParsed.longitude : null
      );
      appendWindowRowsToCsv(
        lines,
        "live_snapshot",
        new Date().toISOString(),
        meta,
        snap.engineLabel || "browser_ai",
        snap.windows,
        "Current live rolling window totals"
      );
    }

    // 3. Individual crossing events from LocalStore
    const eventsByCam = filterCamId
      ? { [filterCamId]: LocalStore.getEvents(filterCamId) }
      : LocalStore.getAllEventsMap();

    Object.keys(eventsByCam).forEach((cid) => {
      const events = eventsByCam[cid] || [];
      if (events.length === 0) return;
      const meta = resolveCamMeta(cid);
      events.forEach((evt) => {
        const cls = normalizeClass(evt.obj_class);
        const dir = evt.direction === "out" ? "out" : "in";
        const isIn = dir === "in" ? 1 : 0;
        const isOut = dir === "out" ? 1 : 0;
        const isPerson = cls === "person";
        const iso = new Date(toEpochSec(evt.ts) * 1000).toISOString();
        const note = evt.track_id ? `track #${evt.track_id} (conf ${evt.confidence || 0})` : "";

        lines.push(formatCsvRow([
          ["crossing_event", false],
          [iso, false],
          [meta.camera_id, false],
          [meta.camera_name, false],
          [meta.location, false],
          [meta.latitude, true],
          [meta.longitude, true],
          ["browser_ai", false],
          ["", false],
          [dir, false],
          [cls, false],
          [isIn, true],
          [isOut, true],
          [1, true],
          [!isPerson ? isIn : 0, true],
          [!isPerson ? isOut : 0, true],
          [isPerson ? isIn : 0, true],
          [isPerson ? isOut : 0, true],
          [cls === "car" ? isIn : 0, true],
          [cls === "car" ? isOut : 0, true],
          [cls === "bus" ? isIn : 0, true],
          [cls === "bus" ? isOut : 0, true],
          [cls === "truck" ? isIn : 0, true],
          [cls === "truck" ? isOut : 0, true],
          [cls === "motorbike" ? isIn : 0, true],
          [cls === "motorbike" ? isOut : 0, true],
          [cls === "person" ? isIn : 0, true],
          [cls === "person" ? isOut : 0, true],
          [note, false]
        ]));
      });
    });

    return lines.join("\n");
  }

  function triggerCsvDownload(csvText, filename) {
    const blob = new Blob([csvText], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1500);
  }

  async function downloadServerCsv(endpointUrl, defaultFilename) {
    try {
      const response = await fetch(endpointUrl, { headers: { Accept: "text/csv" } });
      if (!response.ok) return false;
      const text = await response.text();
      if (!text || !text.includes("record_type")) return false;
      const disp = response.headers.get("content-disposition") || "";
      const match = disp.match(/filename="?([^";]+)"?/i);
      const filename = (match && match[1]) || defaultFilename;
      triggerCsvDownload(text, filename);
      return true;
    } catch {
      return false;
    }
  }

  async function handleExportCsv() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;
    const cam = getCamera(camId);
    const camLabel = (cam && (cam.name || cam.ip)) || camId;
    const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    const safeName = String(camLabel).toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "camera";
    const filename = `camguard-counts-${safeName}-${stamp}.csv`;

    if (!isCloudMode() && studio.engineMode === "backend") {
      const ok = await downloadServerCsv(`/api/analytics/export.csv?camera_id=${encodeURIComponent(camId)}`, filename);
      if (ok) {
        app.showToast(`Exported CSV counts for ${camLabel}.`, "success", 2600);
        return;
      }
    }

    const csv = buildClientExportCsv(camId);
    triggerCsvDownload(csv, filename);
    app.showToast(`Exported CSV counts for ${camLabel}.`, "success", 2600);
  }

  async function handleExportAllCsv() {
    const app = appBridge();
    if (!app) return;
    const filename = "camguard_counts_all.csv";

    if (!isCloudMode()) {
      const ok = await downloadServerCsv("/api/analytics/export.csv", filename);
      if (ok) {
        app.showToast("Exported all saved count reports & events (camguard_counts_all.csv).", "success", 2800);
        return;
      }
    }

    const csv = buildClientExportCsv(null);
    triggerCsvDownload(csv, filename);
    app.showToast("Exported all cameras count data (camguard_counts_all.csv).", "success", 2800);
  }

  async function selectEngineMode(nextMode, isUserAction = true) {
    const mode = nextMode === "backend" && isBackendSupported() ? "backend" : "browser";
    if (isUserAction) {
      studio.userSelectedEngine = true;
    }
    if (studio.engineMode === mode) return;
    studio.engineMode = mode;
    syncEngineSelectorUI();

    if (mode === "backend") {
      startBackendModalPolling();
    } else {
      stopBackendModalPolling();
      if (studio.openCamId) {
        syncControlsFromConfig(getActiveConfig(studio.openCamId));
      }
      if (!LocalOnnxRuntime.available && !LocalOnnxRuntime.loading) {
        LocalOnnxRuntime.probeAndInit();
      }
    }
    renderAnalyticsDashboard();
    loadSavedReports();
  }

  /* ----------------------- Camera Card Active Pills -------------------------- */

  function updateCameraCardPills() {
    const app = appBridge();
    if (!app) return;
    const cameras = app.getCameras();
    const activeBackendSet = new Set(studio.backendStatus.active_cameras || []);

    for (let i = 0; i < cameras.length; i += 1) {
      const cam = cameras[i];
      const els = app.getTileElements(cam.id);
      if (!els || !els.analyticsPill || !els.btnAnalytics) continue;

      const sess = studio.browserSessions.get(cam.id);
      const browserRunning = Boolean(sess && sess.running);
      const bData = studio.backendData.get(cam.id);
      const backendRunning = Boolean((bData && bData.running) || activeBackendSet.has(cam.id));

      if (browserRunning || backendRunning) {
        let count1m = 0;
        let count1h = 0;
        if (backendRunning && bData && bData.windows && bData.windows["1m"]) {
          count1m = Number(bData.windows["1m"].total || 0);
          count1h = Number((bData.windows["1h"] && bData.windows["1h"].total) || 0);
        } else if (browserRunning) {
          const wins = LocalStore.computeWindows(cam.id);
          count1m = wins["1m"].total;
          count1h = wins["1h"].total;
        }
        els.analyticsPill.textContent = count1m > 0 ? `1m: ${count1m}` : "Counting";
        els.analyticsPill.title = backendRunning
          ? `Local 24/7 AI active — 1m: ${count1m}, 1h: ${count1h}. Click to open Studio.`
          : `Browser AI active — 1m: ${count1m}, 1h: ${count1h}. Click to open Studio.`;
        els.analyticsPill.hidden = false;
        els.btnAnalytics.classList.add("is-counting");
      } else {
        els.analyticsPill.hidden = true;
        els.btnAnalytics.classList.remove("is-counting");
      }
    }
  }

  /* ------------------------ Modal Lifecycle API ------------------------------ */

  async function openStudio(camId) {
    if (!studio.initialized) init();
    const app = appBridge();
    const cam = getCamera(camId);
    if (!app || !cam || !dom.modal) return;

    studio.openCamId = camId;
    studio.flashes = [];
    if (dom.feedNotice) dom.feedNotice.hidden = true;

    // Header info & stream badge
    dom.camName.textContent = cam.name || cam.ip || cam.id;
    updateCameraMetaSubtitle(cam);
    syncLocationInputs(cam);

    const streamType = app.detectCameraStreamType(cam);
    const streamMeta = app.getStreamTypeMeta(streamType);
    if (dom.streamBadge) {
      dom.streamBadge.className = `stream-type-pill stream-type-pill--${streamMeta.kind}`;
      dom.streamBadge.textContent = streamMeta.label;
      dom.streamBadge.title = streamMeta.title;
    }

    // Snapshot warning banner
    if (dom.snapshotBanner) {
      dom.snapshotBanner.hidden = streamType !== "snapshot";
    }

    await fetchBackendStatus();

    // Default engine:
    // 1. If backend is already actively counting this camera -> backend
    // 2. In Local Mode when backend yolo_onnx is available -> default to Local 24/7 Backend AI
    // 3. In Cloud Mode (or backend unsupported) -> Browser YOLOv8n AI
    const activeBackendSet = new Set(studio.backendStatus.active_cameras || []);
    const backendYoloReady = Boolean(
      studio.backendStatus.engines &&
      studio.backendStatus.engines.yolo_onnx &&
      studio.backendStatus.engines.yolo_onnx.available
    );
    if (!isBackendSupported()) {
      studio.engineMode = "browser";
    } else if (activeBackendSet.has(camId)) {
      studio.engineMode = "backend";
    } else if (!studio.userSelectedEngine && backendYoloReady) {
      studio.engineMode = "backend";
    }

    syncEngineSelectorUI();
    syncControlsFromConfig(getActiveConfig(camId));

    // Open modal FIRST so background dashboard grid streams pause and free all HTTP/1.1 MJPEG slots!
    app.openModal("analytics-modal");
    updateModalFeedMedia(cam);
    startCanvasLoop();

    if (studio.engineMode === "backend" && isBackendSupported()) {
      startBackendModalPolling();
    } else {
      stopBackendModalPolling();
      // Pre-warm same-origin YOLOv8n model as soon as Browser AI Studio opens
      if (!LocalOnnxRuntime.available && !LocalOnnxRuntime.loading) {
        LocalOnnxRuntime.probeAndInit();
      }
    }

    renderAnalyticsDashboard();
    loadSavedReports();
  }

  function onModalClosed() {
    studio.openCamId = null;
    studio.dragMode = null;
    studio.flashes = [];
    stopBackendModalPolling();
    stopCanvasLoop();
    stopModalFeedMedia();
  }

  function onCamerasUpdated() {
    if (studio.openCamId && dom.modal && !dom.modal.hidden) {
      const cam = getCamera(studio.openCamId);
      if (cam) {
        updateCameraMetaSubtitle(cam);
        updateModalFeedMedia(cam);
        renderAnalyticsDashboard();
      } else {
        const app = appBridge();
        if (app) app.closeModal("analytics-modal");
      }
    }
    updateCameraCardPills();
  }

  function onCameraRemoved(camId) {
    stopBrowserSession(camId);
    studio.browserSessions.delete(camId);
    studio.backendData.delete(camId);
    studio.recentCrossings.delete(camId);
    if (studio.openCamId === camId) {
      const app = appBridge();
      if (app) app.closeModal("analytics-modal");
    }
  }

  /* ------------------------------ Event Wiring ------------------------------- */

  function bindEvents() {
    if (dom.btnEngineBrowser) {
      dom.btnEngineBrowser.addEventListener("click", () => selectEngineMode("browser"));
    }
    if (dom.btnEngineBackend) {
      dom.btnEngineBackend.addEventListener("click", () => {
        if (!isBackendSupported()) {
          const app = appBridge();
          if (app) app.showToast(CLOUD_BACKEND_TOOLTIP, "info");
          return;
        }
        selectEngineMode("backend");
      });
    }
    if (dom.btnToggle) {
      dom.btnToggle.addEventListener("click", handleToggleCounting);
    }
    if (dom.btnSaveData) {
      dom.btnSaveData.addEventListener("click", handleSaveCountData);
    }
    if (dom.btnFlip) {
      dom.btnFlip.addEventListener("click", handleFlipDirection);
    }
    if (dom.btnReset) {
      dom.btnReset.addEventListener("click", handleResetCounts);
    }
    if (dom.btnExport) {
      dom.btnExport.addEventListener("click", handleExportCsv);
    }
    if (dom.btnExportAll) {
      dom.btnExportAll.addEventListener("click", handleExportAllCsv);
    }
    if (dom.btnSaveLocation) {
      dom.btnSaveLocation.addEventListener("click", handleSaveLocation);
    }
    if (dom.btnUseGps) {
      dom.btnUseGps.addEventListener("click", handleUseMyGps);
    }
    if (dom.countVehicles) {
      dom.countVehicles.addEventListener("change", handleFilterSettingChange);
    }
    if (dom.countPeople) {
      dom.countPeople.addEventListener("change", handleFilterSettingChange);
    }
    if (dom.confidence) {
      dom.confidence.addEventListener("input", () => {
        if (dom.confidenceVal) {
          dom.confidenceVal.textContent = Number(dom.confidence.value).toFixed(2);
        }
      });
      dom.confidence.addEventListener("change", handleFilterSettingChange);
    }
    if (dom.btnTurnOn) {
      dom.btnTurnOn.addEventListener("click", async () => {
        const app = appBridge();
        const cam = studio.openCamId ? getCamera(studio.openCamId) : null;
        if (app && cam) {
          await app.toggleCamera(cam, true);
          updateModalFeedMedia(cam);
        }
      });
    }

    dom.breakdownTabs.forEach((btn) => {
      btn.addEventListener("click", () => {
        const wk = btn.dataset.breakdownWindow || "1h";
        studio.breakdownWindow = wk;
        dom.breakdownTabs.forEach((b) => {
          const active = (b.dataset.breakdownWindow || "") === wk;
          b.classList.toggle("is-active", active);
          b.setAttribute("aria-selected", String(active));
        });
        renderAnalyticsDashboard();
      });
    });

    if (dom.canvas) {
      dom.canvas.addEventListener("pointerdown", handleCanvasPointerDown);
      dom.canvas.addEventListener("pointermove", handleCanvasPointerMove);
      dom.canvas.addEventListener("pointerup", handleCanvasPointerUp);
      dom.canvas.addEventListener("pointercancel", handleCanvasPointerUp);
    }

    // Fallback when proxied video fails in modal on Cloud Mode -> proxy snapshot
    if (dom.feedVideo) {
      dom.feedVideo.addEventListener("error", () => {
        if (!studio.openCamId || !isCloudMode()) return;
        if (!dom.feedVideo.getAttribute("src") && dom.feedVideo.hidden) return;
        handleModalVideoFallback();
      });
    }
  }

  function startBackgroundTimers() {
    // 1-second UI tick: refreshes rolling window decay + cloud modal proxy frames + card pills
    if (studio.uiTickTimer === null) {
      studio.uiTickTimer = window.setInterval(() => {
        if (document.hidden) return;
        refreshCloudModalImageIfNeeded();
        if (studio.openCamId && dom.modal && !dom.modal.hidden) {
          renderAnalyticsDashboard();
        }
        updateCameraCardPills();
      }, 1000);
    }

    // 4-second lightweight backend status poll (Local Mode only) so card pills reflect 24/7 active counters
    if (studio.bgStatusTimer === null) {
      studio.bgStatusTimer = window.setInterval(async () => {
        if (document.hidden || isCloudMode()) return;
        await fetchBackendStatus();
        if (isBackendSupported() && Array.isArray(studio.backendStatus.active_cameras)) {
          const active = studio.backendStatus.active_cameras;
          for (let i = 0; i < active.length; i += 1) {
            const cid = active[i];
            if (cid !== studio.openCamId || studio.engineMode !== "backend") {
              await pollBackendCamera(cid);
            }
          }
        }
      }, 4000);
    }
  }

  function init() {
    if (studio.initialized) return;
    studio.initialized = true;
    cacheDom();
    bindEvents();
    LocalOnnxRuntime.onStatusChange(() => {
      syncEngineSelectorUI();
      if (studio.openCamId && dom.modal && !dom.modal.hidden) {
        renderAnalyticsDashboard();
      }
    });
    startBackgroundTimers();
  }

  window.CamGuardAnalytics = {
    open: openStudio,
    exportAllCsv: handleExportAllCsv,
    onModalClosed,
    onCamerasUpdated,
    onCameraRemoved,
    onAppReady: () => {
      init();
      fetchBackendStatus();
    }
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
