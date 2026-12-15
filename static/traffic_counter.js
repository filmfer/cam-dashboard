(() => {
  "use strict";

  const EVENTS_STORAGE_KEY = "camguard_analytics_events_v1";
  const CONFIGS_STORAGE_KEY = "camguard_analytics_configs_v1";
  const MAX_EVENT_AGE_SEC = 7200; // keep 2h locally so 1h rolling window is always exact
  const WINDOW_DEFS = [
    { key: "1m", sec: 60 },
    { key: "15m", sec: 900 },
    { key: "30m", sec: 1800 },
    { key: "1h", sec: 3600 }
  ];

  const ALL_CLASSES = [
    "person",
    "car",
    "suv",
    "pickup",
    "truck",
    "bus",
    "motorbike",
    "bicycle"
  ];

  const CLASS_META = {
    person: { label: "Person", group: "people", color: "#f472b6" },
    car: { label: "Car", group: "vehicles", color: "#38bdf8" },
    suv: { label: "SUV", group: "vehicles", color: "#818cf8" },
    pickup: { label: "Pickup", group: "vehicles", color: "#fb923c" },
    truck: { label: "Truck", group: "vehicles", color: "#f59e0b" },
    bus: { label: "Bus", group: "vehicles", color: "#a855f7" },
    motorbike: { label: "Motorbike", group: "vehicles", color: "#2dd4bf" },
    bicycle: { label: "Bicycle", group: "vehicles", color: "#4ade80" }
  };

  const DEFAULT_CONFIG = {
    line: { x1: 0.15, y1: 0.55, x2: 0.85, y2: 0.55 },
    invert_direction: false,
    count_people: true,
    count_vehicles: true,
    confidence: 0.35,
    estimate_subtypes: true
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
      estimate_subtypes: src.estimate_subtypes !== undefined ? Boolean(src.estimate_subtypes) : true
    };
  }

  function normalizeClass(raw) {
    const low = String(raw || "").trim().toLowerCase();
    if (low === "motorcycle" || low === "scooter" || low === "moped") return "motorbike";
    if (low === "bike" || low === "cyclist") return "bicycle";
    if (low === "pedestrian" || low === "human") return "person";
    if (low === "van" || low === "crossover") return "suv";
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

  function refineVehicleClass(label, bbox, estimateSubtypes = true) {
    const norm = normalizeClass(label);
    if (!estimateSubtypes || norm !== "car") return norm;
    const w = Math.max(0.001, (bbox[2] || 0) - (bbox[0] || 0));
    const h = Math.max(0.001, (bbox[3] || 0) - (bbox[1] || 0));
    const area = w * h;
    const aspect = w / h;
    if (area >= 0.042 && aspect >= 1.68) return "pickup";
    if (area >= 0.036 && aspect >= 1.05 && aspect < 1.68) return "suv";
    return "car";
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

  function classifyMotionGeometry(bbox, density, speed) {
    const w = Math.max(0.001, bbox[2] - bbox[0]);
    const h = Math.max(0.001, bbox[3] - bbox[1]);
    const area = w * h;
    const ar = w / h;

    // People: narrow upright silhouettes or small slow upright shapes
    if ((ar < 0.72 && area < 0.068) || (ar < 0.88 && area < 0.013 && speed < 0.3)) {
      return { objClass: "person", confidence: clamp(0.62 + (0.72 - Math.min(ar, 0.72)) * 0.4, 0.55, 0.88) };
    }
    // Bus: very large elongated body
    if ((area >= 0.14 && ar >= 1.45) || (w >= 0.34 && h >= 0.16 && area >= 0.095)) {
      return { objClass: "bus", confidence: 0.72 };
    }
    // Truck: large heavy vehicle silhouette
    if (area >= 0.085 || (area >= 0.062 && ar >= 1.75)) {
      return { objClass: "truck", confidence: 0.7 };
    }
    // Bicycle: compact moderate-speed narrow-to-square
    if (area < 0.024 && ar >= 0.52 && ar <= 1.25 && speed < 0.42 && density < 0.72) {
      return { objClass: "bicycle", confidence: 0.6 };
    }
    // Motorbike: compact fast mover
    if (area < 0.032 && ar >= 0.62 && ar <= 1.5 && speed >= 0.42) {
      return { objClass: "motorbike", confidence: 0.65 };
    }
    // Pickup: medium-large elongated
    if (area >= 0.042 && area < 0.09 && ar >= 1.65) {
      return { objClass: "pickup", confidence: 0.66 };
    }
    // SUV: medium-large taller/boxier
    if (area >= 0.036 && area < 0.09 && ar >= 1.02 && ar < 1.65) {
      return { objClass: "suv", confidence: 0.68 };
    }
    // Standard Car
    return { objClass: "car", confidence: 0.74 };
  }

  class LineCrossingTracker {
    constructor(config) {
      this.config = cloneConfig(config);
      this.nextId = 1;
      this.tracks = new Map();
      this.maxMissed = 7;
    }

    updateConfig(nextConfig) {
      this.config = cloneConfig(nextConfig);
    }

    reset() {
      this.tracks.clear();
      this.nextId = 1;
    }

    update(detections, nowSec, isMotionShape = true) {
      const line = this.config.line;
      const events = [];
      const detList = Array.isArray(detections) ? detections : [];
      const trackIds = Array.from(this.tracks.keys());

      // Build candidate assignment pairs sorted by combined IoU & centroid proximity
      const pairs = [];
      for (let ti = 0; ti < trackIds.length; ti += 1) {
        const tid = trackIds[ti];
        const tr = this.tracks.get(tid);
        for (let di = 0; di < detList.length; di += 1) {
          const det = detList[di];
          const cx = (det.bbox[0] + det.bbox[2]) * 0.5;
          const cy = (det.bbox[1] + det.bbox[3]) * 0.5;
          const dist = Math.hypot(cx - tr.cx, cy - tr.cy);
          const iou = computeIoU(tr.bbox, det.bbox);
          if (iou >= 0.08 || dist <= 0.16) {
            const score = iou * 2.2 + Math.max(0, 0.22 - dist) * 3.0;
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
        const instSpeed = Math.hypot(cx - prevCx, cy - prevCy) / dt;
        tr.speed = tr.speed * 0.65 + instSpeed * 0.35;

        let cls = det.obj_class;
        let conf = det.confidence || 0.7;
        if (isMotionShape && !det.fromModel) {
          const refined = classifyMotionGeometry(det.bbox, det.density || 0.6, tr.speed);
          cls = refined.objClass;
          conf = refined.confidence;
        } else {
          cls = refineVehicleClass(cls, det.bbox, this.config.estimate_subtypes);
        }

        // Smooth class votes so label stabilizes cleanly
        tr.votes[cls] = (tr.votes[cls] || 0) + 1;
        let bestCls = cls;
        let bestVotes = -1;
        for (const k in tr.votes) {
          if (tr.votes[k] > bestVotes) {
            bestVotes = tr.votes[k];
            bestCls = k;
          }
        }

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

        // Check line crossing once track is stable (hits >= 2) and hasn't crossed yet
        const prevSide = signedSide(line, prevCx, prevCy);
        const currSide = signedSide(line, cx, cy);
        if (
          !tr.crossed &&
          tr.hits >= 2 &&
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
          cls = refineVehicleClass(cls, det.bbox, this.config.estimate_subtypes);
        }
        const id = this.nextId;
        this.nextId += 1;
        this.tracks.set(id, {
          id,
          bbox: det.bbox.slice(),
          cx,
          cy,
          prevCx: cx,
          prevCy: cy,
          obj_class: cls,
          confidence: conf,
          votes: { [cls]: 1 },
          speed: 0.25,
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
        if (tr.missed > 2) continue;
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

      return { events, activeTracks };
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

      return { ok: true, tainted: false, detections: merged };
    }
  }

  /* -------- Optional Local Same-Origin ONNX YOLO Detector (Zero CDN!) -------- */

  const COCO_TO_CANONICAL = {
    0: "person",
    1: "bicycle",
    2: "car",
    3: "motorbike",
    5: "bus",
    7: "truck"
  };

  const LocalOnnxRuntime = {
    checked: false,
    available: false,
    loading: false,
    session: null,
    inputName: null,
    classNames: null,
    canvas: null,
    ctx: null,

    async probeAndInit() {
      if (this.checked) return this.available;
      if (this.loading) return false;
      this.loading = true;
      try {
        // Strictly relative same-origin check (never touches external CDNs)
        const modelHead = await fetch("/models/yolov8n.onnx", { method: "HEAD" });
        if (!modelHead.ok) {
          this.checked = true;
          this.available = false;
          return false;
        }

        if (!window.ort) {
          const ortHead = await fetch("/models/ort.min.js", { method: "HEAD" });
          if (!ortHead.ok) {
            this.checked = true;
            this.available = false;
            return false;
          }
          await new Promise((resolve, reject) => {
            const s = document.createElement("script");
            s.src = "/models/ort.min.js";
            s.onload = resolve;
            s.onerror = reject;
            document.head.appendChild(s);
          });
        }

        if (!window.ort || !window.ort.InferenceSession) {
          this.checked = true;
          this.available = false;
          return false;
        }

        // Optional custom classes.json for specialized vehicle subtype models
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

        this.session = await window.ort.InferenceSession.create("/models/yolov8n.onnx", {
          executionProviders: ["wasm"]
        });
        this.inputName = this.session.inputNames[0];
        this.canvas = document.createElement("canvas");
        this.canvas.width = 640;
        this.canvas.height = 640;
        this.ctx = this.canvas.getContext("2d", { willReadFrequently: true });
        this.checked = true;
        this.available = true;
        return true;
      } catch {
        this.checked = true;
        this.available = false;
        return false;
      } finally {
        this.loading = false;
      }
    },

    async detect(mediaEl, confidence = 0.35, estimateSubtypes = true) {
      if (!this.available || !this.session || !this.ctx || !mediaEl) {
        return { ok: false, tainted: false, detections: [] };
      }
      const natW = mediaEl.videoWidth || mediaEl.naturalWidth || 0;
      const natH = mediaEl.videoHeight || mediaEl.naturalHeight || 0;
      if (natW < 8 || natH < 8) return { ok: false, tainted: false, detections: [] };

      let imgData;
      try {
        this.ctx.drawImage(mediaEl, 0, 0, 640, 640);
        imgData = this.ctx.getImageData(0, 0, 640, 640).data;
      } catch (err) {
        const isTaint = err && err.name === "SecurityError";
        return { ok: false, tainted: Boolean(isTaint), detections: [] };
      }

      const size = 640 * 640;
      const input = new Float32Array(3 * size);
      for (let i = 0, p = 0; i < size; i += 1, p += 4) {
        input[i] = imgData[p] / 255;
        input[size + i] = imgData[p + 1] / 255;
        input[size * 2 + i] = imgData[p + 2] / 255;
      }

      try {
        const tensor = new window.ort.Tensor("float32", input, [1, 3, 640, 640]);
        const outputs = await this.session.run({ [this.inputName]: tensor });
        const firstOut = outputs[this.session.outputNames[0]];
        const dims = firstOut.dims;
        const data = firstOut.data;

        const candidates = [];
        if (dims.length === 3) {
          // YOLOv8 shape: [1, 4 + C, N]
          const channels = dims[1];
          const numBoxes = dims[2];
          const numClasses = channels - 4;
          for (let i = 0; i < numBoxes; i += 1) {
            let bestClsIdx = -1;
            let bestScore = confidence;
            for (let c = 0; c < numClasses; c += 1) {
              const score = data[(4 + c) * numBoxes + i];
              if (score > bestScore) {
                bestScore = score;
                bestClsIdx = c;
              }
            }
            if (bestClsIdx < 0) continue;

            let mapped = null;
            if (this.classNames) {
              const rawName = Array.isArray(this.classNames)
                ? this.classNames[bestClsIdx]
                : this.classNames[String(bestClsIdx)];
              if (rawName) mapped = normalizeClass(rawName);
            } else if (COCO_TO_CANONICAL[bestClsIdx]) {
              mapped = COCO_TO_CANONICAL[bestClsIdx];
            }
            if (!mapped) continue;

            const cx = data[i] / 640;
            const cy = data[numBoxes + i] / 640;
            const bw = data[2 * numBoxes + i] / 640;
            const bh = data[3 * numBoxes + i] / 640;
            const bbox = [
              clamp(cx - bw * 0.5, 0, 1),
              clamp(cy - bh * 0.5, 0, 1),
              clamp(cx + bw * 0.5, 0, 1),
              clamp(cy + bh * 0.5, 0, 1)
            ];
            candidates.push({
              bbox,
              obj_class: refineVehicleClass(mapped, bbox, estimateSubtypes),
              confidence: bestScore,
              fromModel: true
            });
          }
        }

        // Greedy NMS
        candidates.sort((a, b) => b.confidence - a.confidence);
        const kept = [];
        for (let i = 0; i < candidates.length; i += 1) {
          const cur = candidates[i];
          let drop = false;
          for (let j = 0; j < kept.length; j += 1) {
            if (computeIoU(cur.bbox, kept[j].bbox) > 0.45) {
              drop = true;
              break;
            }
          }
          if (!drop) kept.push(cur);
        }

        return { ok: true, tainted: false, detections: kept };
      } catch {
        return { ok: false, tainted: false, detections: [] };
      }
    }
  };

  /* --------------------------- Studio Controller ----------------------------- */

  const dom = {};

  const studio = {
    initialized: false,
    openCamId: null,
    engineMode: "browser", // "browser" | "backend"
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
    lastCloudSnapPoll: 0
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
    dom.btnFlip = qs("btn-analytics-flip");
    dom.btnReset = qs("btn-analytics-reset");
    dom.btnExport = qs("btn-analytics-export");
    dom.countVehicles = qs("analytics-count-vehicles");
    dom.countPeople = qs("analytics-count-people");
    dom.confidence = qs("analytics-confidence");
    dom.confidenceVal = qs("analytics-confidence-val");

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
        config: cfg,
        detector: new MotionBlobDetector(),
        tracker: new LineCrossingTracker(cfg),
        activeTracks: [],
        fps: 0,
        lastTickAt: 0,
        frameTimer: null,
        busy: false,
        tainted: false,
        proxyImg: null,
        proxyLastFetch: 0,
        engineLabel: "Browser Motion/Shape"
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
        result = await LocalOnnxRuntime.detect(mediaEl, sess.config.confidence, sess.config.estimate_subtypes);
        usedOnnx = result.ok;
      }
      if (!usedOnnx) {
        result = sess.detector.detectFromElement(mediaEl, sess.config.confidence);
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

      sess.engineLabel = usedOnnx ? "Browser YOLO ONNX" : "Browser Motion/Shape";
      if (studio.openCamId === camId && dom.feedNotice && !sess.tainted) {
        dom.feedNotice.hidden = true;
      }

      const tracked = sess.tracker.update(result.detections, nowSec, !usedOnnx);
      sess.activeTracks = tracked.activeTracks;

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
        if (studio.openCamId === camId && studio.engineMode === "browser") {
          renderAnalyticsDashboard();
        }
        updateCameraCardPills();
      }
    } finally {
      sess.busy = false;
    }
  }

  function startBrowserSession(camId) {
    const sess = getOrCreateBrowserSession(camId);
    if (sess.running) return;
    sess.running = true;
    sess.tainted = false;
    sess.fps = 0;
    sess.lastTickAt = 0;
    sess.detector.reset();
    sess.tracker.updateConfig(sess.config);
    sess.tracker.reset();

    // Probe optional local same-origin ONNX model silently in background
    LocalOnnxRuntime.probeAndInit().then((ok) => {
      if (ok && studio.openCamId === camId) {
        syncEngineSelectorUI();
      }
    });

    const intervalMs = LocalOnnxRuntime.available ? 180 : 120;
    sess.frameTimer = window.setInterval(() => {
      if (!document.hidden) {
        stepBrowserSession(camId);
      }
    }, intervalMs);

    updateCameraCardPills();
    if (studio.openCamId === camId) {
      renderAnalyticsDashboard();
    }
  }

  function stopBrowserSession(camId) {
    const sess = studio.browserSessions.get(camId);
    if (!sess) return;
    sess.running = false;
    sess.fps = 0;
    sess.activeTracks = [];
    if (sess.frameTimer !== null) {
      window.clearInterval(sess.frameTimer);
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
    studio.feedStreamKey = null;
    if (dom.feedVideo) {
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
    if (dom.feedImg) {
      dom.feedImg.removeAttribute("src");
      dom.feedImg.hidden = true;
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
        if (dom.feedImg.getAttribute("src")) dom.feedImg.removeAttribute("src");
        dom.feedImg.hidden = true;
        const nextKey = `an-cloud-vid|${cam.id}|${playback.url}|${token}`;
        if (studio.feedStreamKey !== nextKey) {
          studio.feedStreamKey = nextKey;
          dom.feedVideo.crossOrigin = "anonymous";
          dom.feedVideo.loop = Boolean(playback.isMp4);
          dom.feedVideo.muted = true;
          dom.feedVideo.playsInline = true;
          dom.feedVideo.src = playback.isMp4 ? app.appendCacheBuster(playback.url, token) : playback.url;
          dom.feedVideo.play().catch(() => {});
        }
        dom.feedVideo.hidden = false;
      } else if (playback.url) {
        if (dom.feedVideo.getAttribute("src")) {
          dom.feedVideo.pause();
          dom.feedVideo.removeAttribute("src");
          dom.feedVideo.hidden = true;
        }
        // Always route Cloud Mode images through /api/proxy-image so canvas is never CORS-tainted!
        const nextKey = `an-cloud-img|${cam.id}|${playback.url}|${token}`;
        if (studio.feedStreamKey !== nextKey) {
          studio.feedStreamKey = nextKey;
          dom.feedImg.src = app.buildProxyImageUrl(playback.url, Date.now());
          studio.lastCloudSnapPoll = Date.now();
        }
        dom.feedImg.hidden = false;
      }
    } else {
      // Local mode: same-origin MJPEG stream
      if (dom.feedVideo.getAttribute("src")) {
        dom.feedVideo.pause();
        dom.feedVideo.removeAttribute("src");
        dom.feedVideo.hidden = true;
      }
      const nextKey = `an-local|${cam.id}|${cam.stream_url || ""}|${token}`;
      if (studio.feedStreamKey !== nextKey) {
        studio.feedStreamKey = nextKey;
        dom.feedImg.src = `/api/cameras/${encodeURIComponent(cam.id)}/stream?t=${encodeURIComponent(token)}`;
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
    if (playback.mode !== "video" && playback.url && dom.feedImg && !dom.feedImg.hidden) {
      const now = Date.now();
      if (now - studio.lastCloudSnapPoll >= 1500) {
        studio.lastCloudSnapPoll = now;
        const proxied = app.buildProxyImageUrl(playback.url, now);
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
        const eng = (b && b.engine) || (studio.backendStatus.engines && studio.backendStatus.engines.active) || "local_backend";
        dom.engineInfo.textContent = `Local 24/7 Backend active (${eng}) — counts persist in local SQLite even when you close this tab.`;
      } else if (LocalOnnxRuntime.available) {
        dom.engineInfo.textContent = "Browser YOLO ONNX active (loaded locally from /models/yolov8n.onnx) — neural-network vehicle & people detection.";
      } else {
        dom.engineInfo.textContent = "Browser Motion/Shape tracker active — drop local /models/ort.min.js + /models/yolov8n.onnx (or run ./setup_ai.sh locally) for neural-network vehicle-type accuracy.";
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
        engineLabel: "Browser AI",
        fps: 0,
        windows: makeEmptyWindows(),
        activeTracks: []
      };
    }

    if (studio.engineMode === "backend") {
      const b = studio.backendData.get(camId);
      const eng = b && b.engine ? b.engine : "24/7 Backend";
      return {
        running: Boolean(b && b.running),
        engineLabel: `Local 24/7 (${eng})`,
        fps: b && typeof b.fps === "number" ? b.fps : 0,
        windows: (b && b.windows) || makeEmptyWindows(),
        activeTracks: (b && Array.isArray(b.active_tracks) ? b.active_tracks : [])
      };
    }

    const sess = getOrCreateBrowserSession(camId);
    const engLabel = LocalOnnxRuntime.available ? "Browser YOLO ONNX" : "Browser Motion/Shape";
    return {
      running: sess.running,
      engineLabel: engLabel,
      fps: sess.fps || 0,
      windows: LocalStore.computeWindows(camId),
      activeTracks: sess.activeTracks || []
    };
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
      dom.engineBadge.classList.toggle("is-yolo", studio.engineMode === "browser" && LocalOnnxRuntime.available);
    }
    if (dom.fpsBadge) {
      dom.fpsBadge.classList.toggle("is-running", snap.running);
      dom.fpsBadge.textContent = snap.running
        ? (snap.fps > 0 ? `${snap.fps.toFixed(1)} FPS` : "Running")
        : "Idle";
    }

    // Start / Stop button
    if (dom.btnToggle) {
      dom.btnToggle.textContent = snap.running ? "Stop Counting" : "Start Counting";
      dom.btnToggle.className = snap.running ? "btn btn-danger btn-sm" : "btn btn-live btn-sm";
    }

    // KPI Pulse Strip
    const w1m = snap.windows["1m"] || makeEmptyWindow();
    const w1h = snap.windows["1h"] || makeEmptyWindow();
    if (dom.kpi1m) dom.kpi1m.textContent = String(w1m.total || 0);
    if (dom.kpiIn) dom.kpiIn.textContent = String(w1h.in || 0);
    if (dom.kpiOut) dom.kpiOut.textContent = String(w1h.out || 0);
    if (dom.kpiTracks) dom.kpiTracks.textContent = String(snap.activeTracks.length);
    if (dom.lastUpdated) {
      dom.lastUpdated.textContent = snap.running ? `Live ${formatTimeShort(Date.now() / 1000)}` : "Standby";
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

    // 8-Type Breakdown Card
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

  function renderCanvasFrame() {
    if (!studio.openCamId || !dom.modal || dom.modal.hidden) {
      studio.renderRafId = null;
      return;
    }

    const dims = syncCanvasResolution();
    if (dims && dom.canvas) {
      const ctx = dom.canvas.getContext("2d");
      const { w, h, dpr } = dims;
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
            const px = tr.trail[t][0] * w;
            const py = tr.trail[t][1] * h;
            if (t === 0) ctx.moveTo(px, py);
            else ctx.lineTo(px, py);
          }
          ctx.stroke();
          ctx.restore();
        }

        const bx = tr.bbox[0] * w;
        const by = tr.bbox[1] * h;
        const bw = Math.max(4, (tr.bbox[2] - tr.bbox[0]) * w);
        const bh = Math.max(4, (tr.bbox[3] - tr.bbox[1]) * h);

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
      const x1 = line.x1 * w;
      const y1 = line.y1 * h;
      const x2 = line.x2 * w;
      const y2 = line.y2 * h;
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
        const fx = f.cx * w;
        const fy = f.cy * h;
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
    const x = clamp((event.clientX - rect.left) / Math.max(1, rect.width), 0.02, 0.98);
    const y = clamp((event.clientY - rect.top) / Math.max(1, rect.height), 0.02, 0.98);
    return { x, y, rect };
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
    const { x, y, rect } = getCanvasNormPoint(event);
    const cfg = getActiveConfig(studio.openCamId);
    const px = x * rect.width;
    const py = y * rect.height;
    const ax = cfg.line.x1 * rect.width;
    const ay = cfg.line.y1 * rect.height;
    const bx = cfg.line.x2 * rect.width;
    const by = cfg.line.y2 * rect.height;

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
      startBrowserSession(camId);
      app.showToast("Browser AI counter started — drag handles A / B to align line.", "success", 3200);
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
    cfg.confidence = clamp(Number(dom.confidence ? dom.confidence.value : 0.35) || 0.35, 0.15, 0.85);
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

  function handleExportCsv() {
    const camId = studio.openCamId;
    const app = appBridge();
    if (!camId || !app) return;
    const cam = getCamera(camId);
    const camLabel = (cam && (cam.name || cam.ip)) || camId;
    const snap = getCurrentAnalyticsSnapshot();

    const csvEscape = (v) => {
      const s = String(v === undefined || v === null ? "" : v);
      return /[",\n]/.test(s) ? `"${s.replace(/"/g, '""')}"` : s;
    };

    const lines = [];
    lines.push(["Section", "Window / Timestamp", "Category / Direction", "Class", "IN", "OUT", "Total", "Track / Confidence"].map(csvEscape).join(","));

    ["1m", "15m", "30m", "1h"].forEach((wk) => {
      const w = snap.windows[wk] || makeEmptyWindow();
      lines.push(["Summary", wk, "All", "all", w.in, w.out, w.total, ""].map(csvEscape).join(","));
      lines.push(["Summary", wk, "Vehicles", "vehicles", w.vehicles.in, w.vehicles.out, w.vehicles.total, ""].map(csvEscape).join(","));
      lines.push(["Summary", wk, "People", "people", w.people.in, w.people.out, w.people.total, ""].map(csvEscape).join(","));
      ALL_CLASSES.forEach((cls) => {
        const t = w.by_type[cls] || { in: 0, out: 0, total: 0 };
        if (t.total > 0) {
          lines.push(["ByType", wk, CLASS_META[cls].group, cls, t.in, t.out, t.total, ""].map(csvEscape).join(","));
        }
      });
    });

    if (studio.engineMode === "browser") {
      const events = LocalStore.getEvents(camId);
      events.forEach((e) => {
        const iso = new Date(e.ts * 1000).toISOString();
        lines.push(["Event", iso, e.direction, e.obj_class, e.direction === "in" ? 1 : 0, e.direction === "out" ? 1 : 0, 1, `#${e.track_id || 0} (${e.confidence})`].map(csvEscape).join(","));
      });
    }

    const blob = new Blob([lines.join("\n")], { type: "text/csv;charset=utf-8" });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
    const safeName = String(camLabel).toLowerCase().replace(/[^a-z0-9_-]+/g, "-").replace(/^-+|-+$/g, "") || "camera";
    a.href = url;
    a.download = `camguard-analytics-${safeName}-${stamp}.csv`;
    document.body.appendChild(a);
    a.click();
    a.remove();
    window.setTimeout(() => URL.revokeObjectURL(url), 1500);
    app.showToast(`Exported CSV counts for ${camLabel}.`, "success", 2600);
  }

  async function selectEngineMode(nextMode) {
    const mode = nextMode === "backend" && isBackendSupported() ? "backend" : "browser";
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
    }
    renderAnalyticsDashboard();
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
    dom.camMeta.textContent = [cam.ip, cam.vendor, cam.model].filter(Boolean).join(" \u2022 ") || "Drag A / B handles to align the counting line";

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

    // Default engine: if backend is already actively running this camera, switch to backend automatically
    const activeBackendSet = new Set(studio.backendStatus.active_cameras || []);
    if (isBackendSupported() && activeBackendSet.has(camId)) {
      studio.engineMode = "backend";
    } else if (!isBackendSupported()) {
      studio.engineMode = "browser";
    }

    syncEngineSelectorUI();
    syncControlsFromConfig(getActiveConfig(camId));
    updateModalFeedMedia(cam);

    app.openModal("analytics-modal");
    startCanvasLoop();

    if (studio.engineMode === "backend" && isBackendSupported()) {
      startBackendModalPolling();
    } else {
      stopBackendModalPolling();
    }

    renderAnalyticsDashboard();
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
    if (dom.btnFlip) {
      dom.btnFlip.addEventListener("click", handleFlipDirection);
    }
    if (dom.btnReset) {
      dom.btnReset.addEventListener("click", handleResetCounts);
    }
    if (dom.btnExport) {
      dom.btnExport.addEventListener("click", handleExportCsv);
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

    // Fallback when direct video fails in modal on Cloud Mode -> proxy snapshot
    if (dom.feedVideo) {
      dom.feedVideo.addEventListener("error", () => {
        if (!studio.openCamId || !isCloudMode()) return;
        const cam = getCamera(studio.openCamId);
        const app = appBridge();
        if (cam && app && cam.snapshot_url) {
          dom.feedVideo.hidden = true;
          dom.feedImg.src = app.buildProxyImageUrl(cam.snapshot_url, Date.now());
          dom.feedImg.hidden = false;
          studio.lastCloudSnapPoll = Date.now();
        }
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
    startBackgroundTimers();
  }

  window.CamGuardAnalytics = {
    open: openStudio,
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
