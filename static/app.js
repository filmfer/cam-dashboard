(() => {
  "use strict";

  const POLL_INTERVAL_MS = 5000;
  const HEALTH_INTERVAL_MS = 30000;
  const STORAGE_GRID_KEY = "camguard_grid_layout";
  const STORAGE_CLOUD_CAMERAS_KEY = "camguard_cloud_cameras_v1";
  const STORAGE_CLOUD_BANNER_KEY = "camguard_cloud_banner_dismissed";
  const CLOUD_MP4_REFRESH_MS = 60000;
  const BLANK_GIF_DATA_URI = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
  const hlsInstances = new WeakMap();

  const ICONS = {
    power: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round"><path d="M10 3.2v6.2"/><path d="M6.3 5.7a6 6 0 1 0 7.4 0"/></svg>`,
    key: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="7.2" cy="10" r="3.4"/><path d="M10.6 10h6.2M14.3 10v2.5M16.8 10v2"/></svg>`,
    lock: `<svg viewBox="0 0 20 20" width="20" height="20" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><rect x="4" y="9" width="12" height="8" rx="2"/><path d="M7 9V6.5a3 3 0 0 1 6 0V9"/><circle cx="10" cy="13" r="1" fill="currentColor"/></svg>`,
    shieldCam: `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3L5 6v5.5c0 4.6 3 8.1 7 9.5 4-1.4 7-4.9 7-9.5V6l-7-3z"/><circle cx="12" cy="11.5" r="2.6"/></svg>`,
    shieldOff: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M10 2.5L4 5v4.8c0 3.8 2.6 6.6 6 7.7 3.4-1.1 6-3.9 6-7.7V5l-6-2.5z"/><path d="M7.5 7.5l5 5M12.5 7.5l-5 5"/></svg>`,
    globe: `<svg viewBox="0 0 20 20" width="18" height="18" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"><circle cx="10" cy="10" r="7.5"/><path d="M2.5 10h15"/><path d="M10 2.5a11 11 0 0 1 0 15"/><path d="M10 2.5a11 11 0 0 0 0 15"/></svg>`,
    snapshot: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3.5 6.8A1.8 1.8 0 0 1 5.3 5h1.5l1-1.5h4.4l1 1.5h1.5a1.8 1.8 0 0 1 1.8 1.8v7.4a1.8 1.8 0 0 1-1.8 1.8H5.3a1.8 1.8 0 0 1-1.8-1.8V6.8z"/><circle cx="10" cy="10.5" r="2.7"/></svg>`,
    expand: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4 8V4h4M16 8V4h-4M4 12v4h4M16 12v4h-4"/></svg>`,
    trash: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M4.5 6h11M8 6V4.5h4V6M6.5 6l.6 9.5a1 1 0 0 0 1 .9h3.8a1 1 0 0 0 1-.9L13.5 6"/></svg>`,
    camOff: `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="7" width="13" height="10" rx="2"/><path d="M16 10.5l5-2.5v8l-5-2.5"/><path d="M3 3l18 18" opacity="0.65"/></svg>`,
    signalOff: `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="2.2"/><path d="M8.5 8.5a5 5 0 0 0 0 7M15.5 8.5a5 5 0 0 1 0 7M5.5 5.5a9 9 0 0 0 0 13M18.5 5.5a9 9 0 0 1 0 13" opacity="0.45"/><path d="M3 3l18 18"/></svg>`,
    refresh: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round"><path d="M16.5 10a6.5 6.5 0 1 1-1.9-4.6"/><path d="M16.5 3.8v3.7h-3.7"/></svg>`,
    error: `<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M12 3.5L21 19.5H3L12 3.5z"/><path d="M12 9.5v4.5"/><circle cx="12" cy="16.8" r="0.9" fill="currentColor"/></svg>`,
    spinner: `<svg class="is-spinning" viewBox="0 0 20 20" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="10" cy="10" r="7" opacity="0.25"/><path d="M10 3a7 7 0 0 1 7 7"/></svg>`,
    radar: `<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="10" cy="10" r="7.5" opacity="0.35"/><circle cx="10" cy="10" r="4" opacity="0.7"/><path d="M10 10L15.3 4.7"/><circle cx="10" cy="10" r="1.2" fill="currentColor"/></svg>`,
    spinnerSm: `<svg class="is-spinning" viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><circle cx="10" cy="10" r="7" opacity="0.25"/><path d="M10 3a7 7 0 0 1 7 7"/></svg>`,
    eyeOpen: `<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M2.2 10s3-5.2 7.8-5.2S17.8 10 17.8 10s-3 5.2-7.8 5.2S2.2 10 2.2 10z"/><circle cx="10" cy="10" r="2.3"/></svg>`,
    eyeClosed: `<svg viewBox="0 0 20 20" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M3 3l14 14"/><path d="M8.5 8.5a2.3 2.3 0 0 0 3 3"/><path d="M6.2 6.3C4 7.5 2.5 10 2.5 10s2.8 4.8 7.5 4.8c1.4 0 2.7-.4 3.8-1"/><path d="M9.9 5.2h.1c4.7 0 7.5 4.8 7.5 4.8a13.6 13.6 0 0 1-2.1 2.7"/></svg>`,
    analytics: `<svg viewBox="0 0 20 20" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M3 15.5h14"/><path d="M5.5 13V9.2"/><path d="M10 13V5.5"/><path d="M14.5 13V7.6"/><circle cx="10" cy="4.2" r="1.2" fill="currentColor" stroke="none"/></svg>`
  };

  const state = {
    cameras: [],
    cameraMap: new Map(),
    mobileDevices: [],
    mobileSectionExpanded: false,
    mobileUserToggled: false,
    tileMap: new Map(),
    streamTokens: new Map(),
    busyIds: new Set(),
    scanning: false,
    lastScan: null,
    serverOnline: true,
    health: null,
    cloudMode: false,
    cloudFallbackIds: new Set(),
    cloudLastMp4Refresh: new Map(),
    cloudSeedInFlight: false,
    gridStreamsPaused: false,
    filterStatus: "all",
    searchQuery: "",
    gridLayout: "2",
    focusCamId: null,
    focusStreamKey: null,
    pendingDeleteId: null,
    pendingPermId: null,
    publicRegion: "All",
    publicCountry: "",
    publicCountries: [],
    publicQuery: "",
    publicLiveOnly: false,
    publicFeedCategory: "",
    publicCategoryCounts: {
      live_on: 0,
      live_intermittent: 0,
      static_refresh: 0,
      offline_disabled: 0
    },
    publicRefreshRunning: false,
    publicRefreshPollTimer: null,
    publicRefreshStatus: null,
    publicLoadedOnce: false,
    publicSearchTimer: null,
    pollInFlight: false,
    lastHealthCheck: 0
  };

  const dom = {};

  function qs(id) {
    return document.getElementById(id);
  }

  function cacheDom() {
    dom.brandSubtitle = qs("brand-subtitle");
    dom.countTotal = qs("count-total");
    dom.countLive = qs("count-live");
    dom.countAuth = qs("count-auth");
    dom.countPermission = qs("count-permission");
    dom.countOff = qs("count-off");
    dom.countDisabled = qs("count-disabled");
    dom.statDisabled = qs("stat-disabled");
    dom.statMobile = qs("stat-mobile");
    dom.countMobile = qs("count-mobile");
    dom.statPills = Array.from(document.querySelectorAll(".stat-pill[data-stat-filter]"));
    dom.ffmpegBadge = qs("ffmpeg-badge");
    dom.ffmpegLabel = qs("ffmpeg-label");
    dom.cloudModeBadge = qs("cloud-mode-badge");
    dom.cloudInfoBanner = qs("cloud-info-banner");
    dom.btnCloudBrowse = qs("btn-cloud-browse");
    dom.btnCloudBannerDismiss = qs("btn-cloud-banner-dismiss");
    dom.lastScanTime = qs("last-scan-time");
    dom.btnScan = qs("btn-scan");
    dom.scanIcon = qs("scan-icon");
    dom.scanBtnText = qs("scan-btn-text");
    dom.btnPublicCams = qs("btn-public-cams");
    dom.btnTopbarExportCsv = qs("btn-topbar-export-csv");
    dom.btnAddCamera = qs("btn-add-camera");

    dom.searchInput = qs("search-input");
    dom.btnClearSearch = qs("btn-clear-search");
    dom.statusFilterBtns = Array.from(document.querySelectorAll("#status-filters .seg-btn"));
    dom.filterDisabledBtn = qs("filter-disabled-btn");
    dom.filterErrorBtn = qs("filter-error-btn");
    dom.gridButtons = Array.from(document.querySelectorAll("#grid-switcher .seg-btn"));
    dom.btnRefresh = qs("btn-refresh");
    dom.syncBadge = qs("sync-badge");
    dom.syncClock = qs("sync-clock");

    dom.cameraGrid = qs("camera-grid");
    dom.emptyState = qs("empty-state");
    dom.emptyTitle = qs("empty-title");
    dom.emptyDesc = qs("empty-desc");
    dom.noResultsState = qs("no-results-state");
    dom.noResultsText = qs("no-results-text");
    dom.btnEmptyScan = qs("btn-empty-scan");
    dom.btnEmptyPublic = qs("btn-empty-public");
    dom.btnEmptySeed = qs("btn-empty-seed");
    dom.btnEmptyAdd = qs("btn-empty-add");
    dom.btnEmptyDemo = qs("btn-empty-demo");
    dom.btnResetFilters = qs("btn-reset-filters");

    // Connected Mobile Devices (LAN) section
    dom.mobileDevicesSection = qs("mobile-devices-section");
    dom.mobileSectionToggle = qs("mobile-section-toggle");
    dom.mobileSectionCount = qs("mobile-section-count");
    dom.mobileToggleLabel = qs("mobile-toggle-label");
    dom.mobileSectionBody = qs("mobile-section-body");
    dom.mobileEmptyState = qs("mobile-empty-state");
    dom.mobileEmptyText = qs("mobile-empty-text");
    dom.mobileNoMatch = qs("mobile-no-match");
    dom.mobileTableWrap = qs("mobile-table-wrap");
    dom.mobileDevicesTbody = qs("mobile-devices-tbody");

    // Credentials modal
    dom.credsModal = qs("creds-modal");
    dom.credsForm = qs("creds-form");
    dom.credsCamId = qs("creds-cam-id");
    dom.credsCamName = qs("creds-cam-name");
    dom.credsCamIp = qs("creds-cam-ip");
    dom.credsCamVendor = qs("creds-cam-vendor");
    dom.credsSavedBadge = qs("creds-saved-badge");
    dom.credsCamChips = qs("creds-cam-chips");
    dom.credsErrorBanner = qs("creds-error-banner");
    dom.credsPresetGroup = qs("creds-preset-group");
    dom.credsUrlPreset = qs("creds-url-preset");
    dom.credsStreamUrl = qs("creds-stream-url");
    dom.credsSnapshotUrl = qs("creds-snapshot-url");
    dom.credsSnapshotList = qs("creds-snapshot-list");
    dom.credsUsername = qs("creds-username");
    dom.credsPassword = qs("creds-password");
    dom.credsPwHint = qs("creds-pw-hint");
    dom.btnCredsSubmit = qs("btn-creds-submit");

    // Add camera modal
    dom.addModal = qs("add-modal");
    dom.addForm = qs("add-form");
    dom.addName = qs("add-name");
    dom.addIp = qs("add-ip");
    dom.addStreamUrl = qs("add-stream-url");
    dom.addSnapshotUrl = qs("add-snapshot-url");
    dom.addUsername = qs("add-username");
    dom.addPassword = qs("add-password");
    dom.addEnabled = qs("add-enabled");
    dom.addErrorBanner = qs("add-error-banner");
    dom.btnAddSubmit = qs("btn-add-submit");

    // Focus modal
    dom.focusModal = qs("focus-modal");
    dom.focusTitle = qs("focus-title");
    dom.focusIp = qs("focus-ip");
    dom.focusVendor = qs("focus-vendor");
    dom.focusStreamType = qs("focus-stream-type");
    dom.focusFeedCategory = qs("focus-feed-category");
    dom.focusStatusPill = qs("focus-status-pill");
    dom.btnFocusPower = qs("btn-focus-power");
    dom.btnFocusRevoke = qs("btn-focus-revoke");
    dom.btnFocusCreds = qs("btn-focus-creds");
    dom.btnFocusAnalytics = qs("btn-focus-analytics");
    dom.btnFocusSnapshot = qs("btn-focus-snapshot");
    dom.btnFocusNativeFs = qs("btn-focus-native-fs");
    dom.focusViewport = qs("focus-viewport");
    dom.focusImg = qs("focus-img");
    dom.focusVideo = qs("focus-video");
    dom.focusClock = qs("focus-clock");
    dom.focusOverlay = qs("focus-overlay");
    dom.focusMetaChips = qs("focus-meta-chips");
    dom.focusStreamUrl = qs("focus-stream-url");

    // Permission modal
    dom.permissionModal = qs("permission-modal");
    dom.permModalSubtitle = qs("perm-modal-subtitle");
    dom.permCamName = qs("perm-cam-name");
    dom.permCamIp = qs("perm-cam-ip");
    dom.permCamVendor = qs("perm-cam-vendor");
    dom.permCamChips = qs("perm-cam-chips");
    dom.permExplanation = qs("perm-explanation");
    dom.permErrorBanner = qs("perm-error-banner");
    dom.btnPermGrant = qs("btn-perm-grant");

    // Public cameras modal
    dom.publicCamsModal = qs("public-cams-modal");
    dom.publicSearchInput = qs("public-search-input");
    dom.publicCountryFilter = qs("public-country-filter");
    dom.publicLiveOnly = qs("public-live-only");
    dom.publicLiveOnlyWrap = qs("public-live-only-wrap");
    dom.btnPublicSearch = qs("btn-public-search");
    dom.btnRefreshPublicCatalog = qs("btn-refresh-public-catalog");
    dom.publicRefreshIcon = qs("public-refresh-icon");
    dom.publicRefreshBtnText = qs("public-refresh-btn-text");
    dom.publicRefreshBanner = qs("public-refresh-banner");
    dom.publicRefreshSpinner = qs("public-refresh-spinner");
    dom.publicRefreshText = qs("public-refresh-text");
    dom.publicRefreshProgressTrack = qs("public-refresh-progress-track");
    dom.publicRefreshProgressBar = qs("public-refresh-progress-bar");
    dom.publicCategoryTabs = qs("public-category-tabs");
    dom.catTabBtns = Array.from(document.querySelectorAll("#public-category-tabs .cat-tab"));
    dom.catCountAll = qs("cat-count-all");
    dom.catCountLiveOn = qs("cat-count-live-on");
    dom.catCountIntermittent = qs("cat-count-intermittent");
    dom.catCountStatic = qs("cat-count-static");
    dom.catCountOffline = qs("cat-count-offline");
    dom.publicOfflineNote = qs("public-offline-note");
    dom.publicRegionPills = qs("public-region-pills");
    dom.publicResultsMeta = qs("public-results-meta");
    dom.publicError = qs("public-error");
    dom.publicLoading = qs("public-loading");
    dom.publicEmpty = qs("public-empty");
    dom.publicCamsGrid = qs("public-cams-grid");

    // Delete modal
    dom.deleteModal = qs("delete-modal");
    dom.deleteCamName = qs("delete-cam-name");
    dom.deleteCamIp = qs("delete-cam-ip");
    dom.btnConfirmDelete = qs("btn-confirm-delete");

    dom.toastContainer = qs("toast-container");
  }

  /* -------------------------------- Utilities -------------------------------- */

  async function apiRequest(url, options = {}) {
    const fetchOpts = {
      headers: { Accept: "application/json", ...(options.headers || {}) },
      ...options
    };
    if (options.body !== undefined && typeof options.body !== "string") {
      fetchOpts.headers["Content-Type"] = "application/json";
      fetchOpts.body = JSON.stringify(options.body);
    }

    try {
      const response = await fetch(url, fetchOpts);
      const contentType = response.headers.get("content-type") || "";
      let data = null;
      if (contentType.includes("application/json")) {
        data = await response.json().catch(() => null);
      } else {
        const text = await response.text().catch(() => "");
        try {
          data = text ? JSON.parse(text) : null;
        } catch {
          data = text ? { message: text } : null;
        }
      }
      return { ok: response.ok, status: response.status, data, networkError: false };
    } catch (err) {
      return {
        ok: false,
        status: 0,
        data: { error: "network_error", message: err && err.message ? err.message : "Unable to reach dashboard server" },
        networkError: true
      };
    }
  }

  function showToast(message, type = "info", durationMs = 4500) {
    const toast = document.createElement("div");
    toast.className = `toast toast--${type}`;

    const msgEl = document.createElement("span");
    msgEl.className = "toast-msg";
    msgEl.textContent = message;

    const closeBtn = document.createElement("button");
    closeBtn.type = "button";
    closeBtn.className = "toast-close";
    closeBtn.setAttribute("aria-label", "Dismiss notification");
    closeBtn.textContent = "\u00d7";
    closeBtn.addEventListener("click", () => toast.remove());

    toast.append(msgEl, closeBtn);
    dom.toastContainer.appendChild(toast);

    while (dom.toastContainer.children.length > 5) {
      dom.toastContainer.firstElementChild.remove();
    }

    if (durationMs > 0) {
      window.setTimeout(() => {
        if (toast.isConnected) toast.remove();
      }, durationMs);
    }
  }

  function formatClock(date = new Date()) {
    const hh = String(date.getHours()).padStart(2, "0");
    const mm = String(date.getMinutes()).padStart(2, "0");
    const ss = String(date.getSeconds()).padStart(2, "0");
    return `${hh}:${mm}:${ss}`;
  }

  function formatRelativeTime(isoString) {
    if (!isoString) return "Never";
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return "Unknown";
    const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
    if (diffSec < 10) return "Just now";
    if (diffSec < 60) return `${diffSec}s ago`;
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m ago`;
    const diffHr = Math.floor(diffMin / 60);
    if (diffHr < 24) return `${diffHr}h ago`;
    return parsed.toLocaleDateString();
  }

  function getStreamToken(camId) {
    if (!state.streamTokens.has(camId)) {
      state.streamTokens.set(camId, Date.now());
    }
    return state.streamTokens.get(camId);
  }

  function bumpStreamToken(camId) {
    const next = Date.now() + Math.floor(Math.random() * 1000);
    state.streamTokens.set(camId, next);
    return next;
  }

  function isLocalCamera(cam) {
    if (!cam) return false;
    const url = String(cam.stream_url || "").toLowerCase();
    const protos = Array.isArray(cam.protocols) ? cam.protocols.map((p) => String(p).toLowerCase()) : [];
    const sources = Array.isArray(cam.discovery_sources)
      ? cam.discovery_sources.map((s) => String(s).toLowerCase())
      : [];
    return (
      url.startsWith("avfoundation://") ||
      url.startsWith("v4l2://") ||
      protos.includes("local") ||
      protos.includes("avfoundation") ||
      protos.includes("v4l2") ||
      sources.includes("local_avfoundation") ||
      sources.includes("local_v4l2")
    );
  }

  function normalizeState(cam) {
    const raw = (cam.state || "").toLowerCase();
    if (raw === "permission_required") return "permission_required";
    if (cam.requires_permission && !cam.permission_granted) return "permission_required";
    if (raw === "disabled" || raw === "not_transmitting") return "disabled";
    if (!cam.enabled && (cam.disabled_reason || cam.transmitting === false)) return "disabled";
    if (raw === "live" && cam.enabled) return "live";
    if (raw === "connecting" && cam.enabled) return "connecting";
    if (raw === "auth_required") return "auth_required";
    if (raw === "error") return "error";
    if (raw === "off") return "off";
    if (!cam.enabled) return "off";
    return raw || "off";
  }

  function getStatusLabel(normState) {
    switch (normState) {
      case "live":
        return "LIVE";
      case "connecting":
        return "CONNECTING";
      case "permission_required":
        return "PERMISSION";
      case "auth_required":
        return "LOCKED";
      case "disabled":
        return "DISABLED";
      case "error":
        return "ERROR";
      default:
        return "OFF";
    }
  }

  function normalizeFeedCategory(cam) {
    if (!cam || typeof cam !== "object") return "static_refresh";
    const explicit = String(cam.feed_category || "").trim().toLowerCase();
    if (
      cam.disabled === true ||
      cam.transmitting === false ||
      normalizeState(cam) === "disabled" ||
      explicit === "offline_disabled"
    ) {
      return "offline_disabled";
    }
    if (explicit === "live_on" || explicit === "live_intermittent" || explicit === "static_refresh") {
      return explicit;
    }
    const st = detectCameraStreamType(cam);
    if (st === "snapshot") return "static_refresh";
    if (st === "video" || cam.intermittent) return "live_intermittent";
    return "live_on";
  }

  function getFeedCategoryMeta(feedCategory) {
    switch (String(feedCategory || "").toLowerCase()) {
      case "live_on":
        return {
          key: "live_on",
          tileLabel: "Live On",
          cardBadge: "LIVE FEED ON",
          badgeClass: "public-type-badge--live",
          cardClass: "public-card--live",
          dotClass: "public-live-dot",
          isLive: true,
          isOffline: false,
          title: "Live Feed (Online) — continuous transmitting live stream"
        };
      case "live_intermittent":
        return {
          key: "live_intermittent",
          tileLabel: "Intermittent",
          cardBadge: "INTERMITTENT",
          badgeClass: "public-type-badge--intermittent",
          cardClass: "public-card--intermittent",
          dotClass: "public-intermittent-dot",
          isLive: true,
          isOffline: false,
          title: "Live Feed (Intermittent) — rolling live clip or intermittent stream"
        };
      case "offline_disabled":
        return {
          key: "offline_disabled",
          tileLabel: "Offline",
          cardBadge: "DISABLED / OFFLINE",
          badgeClass: "public-type-badge--offline",
          cardClass: "public-card--offline",
          dotClass: "public-offline-dot",
          isLive: false,
          isOffline: true,
          title: "Offline (Disabled) — not transmitting; auto-removed after 3 days offline"
        };
      default:
        return {
          key: "static_refresh",
          tileLabel: "Static Refresh",
          cardBadge: "STATIC REFRESH",
          badgeClass: "public-type-badge--snapshot",
          cardClass: "",
          dotClass: "",
          isLive: false,
          isOffline: false,
          title: "Static / Refreshing — periodic snapshot image feed"
        };
    }
  }

  function formatDowntimeDuration(isoString) {
    if (!isoString) return "";
    const parsed = new Date(isoString);
    if (Number.isNaN(parsed.getTime())) return "";
    const diffSec = Math.max(0, Math.floor((Date.now() - parsed.getTime()) / 1000));
    if (diffSec < 60) return "<1m";
    const diffMin = Math.floor(diffSec / 60);
    if (diffMin < 60) return `${diffMin}m`;
    const diffHr = Math.floor(diffMin / 60);
    const remMin = diffMin % 60;
    if (diffHr < 24) return remMin > 0 ? `${diffHr}h ${remMin}m` : `${diffHr}h`;
    const diffDays = Math.floor(diffHr / 24);
    const remHr = diffHr % 24;
    return remHr > 0 ? `${diffDays}d ${remHr}h` : `${diffDays}d`;
  }

  function detectCameraStreamType(cam) {
    if (!cam) return "snapshot";
    const explicit = String(cam.stream_type || "").trim().toLowerCase();
    const valid = new Set(["hls", "mjpeg", "video", "rtsp", "local", "demo", "snapshot"]);
    const url = String(cam.stream_url || "").trim().toLowerCase();
    const pathPart = url.split("?", 1)[0].split("#", 1)[0];
    const protos = Array.isArray(cam.protocols)
      ? cam.protocols.map((p) => String(p).trim().toLowerCase())
      : [];

    if (url.startsWith("test://") || url.startsWith("demo://")) return "demo";
    if (url.startsWith("avfoundation://") || url.startsWith("v4l2://")) return "local";
    if (url.startsWith("rtsp://") || url.startsWith("rtsps://")) return "rtsp";
    if (url.startsWith("http://") || url.startsWith("https://")) {
      if (pathPart.endsWith(".m3u8") || pathPart.includes(".m3u8/")) return "hls";
      if (/\.(mp4|webm|m4v|mov|mkv|ogv|flv)$/.test(pathPart)) return "video";
    }
    if (valid.has(explicit)) return explicit;
    if (protos.includes("hls")) return "hls";
    if (protos.includes("video") || protos.includes("mp4")) return "video";
    if (protos.includes("mjpeg")) return "mjpeg";
    if (protos.includes("rtsp")) return "rtsp";
    if (protos.includes("local") || protos.includes("avfoundation") || protos.includes("v4l2")) return "local";
    if (protos.includes("demo")) return "demo";
    if (protos.includes("snapshot") || protos.includes("http-snapshot")) return "snapshot";
    if (/\.(mjpg|mjpeg)$/.test(pathPart) || pathPart.includes("/mjpg") || pathPart.includes("/mjpeg")) return "mjpeg";
    if (/\.(jpg|jpeg|png|webp|bmp|gif)$/.test(pathPart)) return "snapshot";
    return url ? "mjpeg" : "snapshot";
  }

  function getStreamTypeMeta(streamType) {
    switch (String(streamType || "").toLowerCase()) {
      case "hls":
        return {
          label: "HLS VIDEO",
          subLabel: "HLS",
          kind: "live-video",
          isLiveVideo: true,
          title: "Continuous HLS (.m3u8) live video stream"
        };
      case "mjpeg":
        return {
          label: "MJPEG LIVE",
          subLabel: "MJPEG",
          kind: "live-video",
          isLiveVideo: true,
          title: "Continuous HTTP MJPEG live video stream"
        };
      case "video":
        return {
          label: "MP4 LIVE",
          subLabel: "MP4",
          kind: "live-video",
          isLiveVideo: true,
          title: "Continuous rolling live MP4 video stream"
        };
      case "rtsp":
        return {
          label: "RTSP LIVE",
          subLabel: "RTSP",
          kind: "live-video",
          isLiveVideo: true,
          title: "Continuous RTSP live video stream"
        };
      case "local":
        return {
          label: "LOCAL CAM",
          subLabel: "LOCAL",
          kind: "local",
          isLiveVideo: true,
          title: "Direct local camera video feed"
        };
      case "demo":
        return {
          label: "DEMO LIVE",
          subLabel: "DEMO",
          kind: "demo",
          isLiveVideo: true,
          title: "Synthetic live video test feed"
        };
      default:
        return {
          label: "SNAPSHOT",
          subLabel: "PHOTO",
          kind: "snapshot",
          isLiveVideo: false,
          title: "Periodic static photo snapshot feed"
        };
    }
  }

  function safeFilenamePart(str) {
    return String(str || "camera")
      .toLowerCase()
      .replace(/[^a-z0-9_-]+/g, "-")
      .replace(/^-+|-+$/g, "") || "camera";
  }

  function extractHostFromUrl(urlStr) {
    if (!urlStr) return "";
    try {
      const normalized = urlStr.replace(/^rtsp:/i, "http:").replace(/^test:/i, "http:");
      const u = new URL(normalized);
      return u.hostname || "";
    } catch {
      return "";
    }
  }

  function getErrorMessage(res, fallback) {
    if (res && res.data) {
      if (typeof res.data.message === "string" && res.data.message.trim()) return res.data.message;
      if (typeof res.data.detail === "string" && res.data.detail.trim()) return res.data.detail;
      if (typeof res.data.error === "string" && res.data.error.trim()) return res.data.error;
    }
    return fallback;
  }

  /* ---------------------------- Cloud Mode Helpers ---------------------------- */

  let _cachedNativeHls = null;

  function browserSupportsNativeHls() {
    if (_cachedNativeHls !== null) return _cachedNativeHls;
    try {
      const probe = document.createElement("video");
      const canVnd = typeof probe.canPlayType === "function" ? probe.canPlayType("application/vnd.apple.mpegurl") : "";
      const canX = typeof probe.canPlayType === "function" ? probe.canPlayType("application/x-mpegURL") : "";
      _cachedNativeHls = Boolean((canVnd && canVnd !== "no") || (canX && canX !== "no"));
    } catch {
      _cachedNativeHls = false;
    }
    return _cachedNativeHls;
  }

  function browserSupportsHlsJs() {
    return Boolean(window.Hls && typeof window.Hls.isSupported === "function" && window.Hls.isSupported());
  }

  function destroyHlsForVideo(videoEl) {
    if (!videoEl) return;
    const hls = hlsInstances.get(videoEl);
    if (hls) {
      try {
        hls.destroy();
      } catch {
        // ignore
      }
      hlsInstances.delete(videoEl);
    }
  }

  function buildProxyImageUrl(rawUrl, cacheBust) {
    const base = `/api/proxy-image?url=${encodeURIComponent(String(rawUrl || "").trim())}`;
    return cacheBust !== undefined && cacheBust !== null ? `${base}&t=${encodeURIComponent(cacheBust)}` : base;
  }

  function appendCacheBuster(rawUrl, token) {
    const str = String(rawUrl || "").trim();
    if (!str) return "";
    const sep = str.includes("?") ? "&" : "?";
    return `${str}${sep}_cb=${encodeURIComponent(token)}`;
  }

  function stopImageStream(imgEl) {
    if (!imgEl) return;
    if (imgEl.getAttribute("src")) {
      imgEl.src = BLANK_GIF_DATA_URI;
      imgEl.removeAttribute("src");
    }
    imgEl.hidden = true;
  }

  function stopVideoElement(videoEl) {
    if (!videoEl) return;
    destroyHlsForVideo(videoEl);
    try {
      videoEl.pause();
    } catch {
      // ignore
    }
    if (videoEl.getAttribute("src") || videoEl.srcObject) {
      videoEl.removeAttribute("src");
      try {
        videoEl.srcObject = null;
      } catch {
        // ignore
      }
      try {
        videoEl.load();
      } catch {
        // ignore
      }
    }
    videoEl.hidden = true;
  }

  function attachCloudVideo(videoEl, playback, token, onFatalError) {
    if (!videoEl || !playback || !playback.url) return;
    destroyHlsForVideo(videoEl);
    // Never set crossOrigin on proxied/raw streams; same-origin /api/proxy-image avoids CORS blocks & canvas taint
    videoEl.removeAttribute("crossorigin");
    videoEl.muted = true;
    videoEl.playsInline = true;
    videoEl.autoplay = true;

    if (playback.isHls) {
      videoEl.loop = false;
      const proxiedManifestUrl = buildProxyImageUrl(playback.url);
      if (browserSupportsHlsJs()) {
        const hls = new window.Hls({
          enableWorker: true,
          lowLatencyMode: false,
          backBufferLength: 10,
          maxBufferLength: 15,
          liveSyncDurationCount: 2,
          manifestLoadingMaxRetry: 2,
          levelLoadingMaxRetry: 2,
          fragLoadingMaxRetry: 2
        });
        hlsInstances.set(videoEl, hls);
        let mediaRecoveries = 0;
        hls.on(window.Hls.Events.MANIFEST_PARSED, () => {
          videoEl.play().catch(() => {});
        });
        hls.on(window.Hls.Events.ERROR, (_event, data) => {
          if (!data || !data.fatal) return;
          if (data.type === window.Hls.ErrorTypes.MEDIA_ERROR && mediaRecoveries < 2) {
            mediaRecoveries += 1;
            hls.recoverMediaError();
            return;
          }
          destroyHlsForVideo(videoEl);
          if (typeof onFatalError === "function") {
            onFatalError(data);
          }
        });
        hls.loadSource(proxiedManifestUrl);
        hls.attachMedia(videoEl);
      } else {
        videoEl.src = proxiedManifestUrl;
        videoEl.play().catch(() => {});
      }
    } else {
      videoEl.loop = Boolean(playback.isMp4);
      videoEl.src = buildProxyImageUrl(playback.url, token);
      videoEl.play().catch(() => {});
    }
  }

  function loadPreloadedImage(imgEl, url, onErrorCb) {
    if (!imgEl || !url) return;
    if (!imgEl.getAttribute("src")) {
      imgEl.src = url;
      return;
    }
    const loader = new Image();
    loader.decoding = "async";
    loader.onload = () => {
      if (imgEl.isConnected && !imgEl.hidden) {
        imgEl.src = url;
      }
    };
    loader.onerror = () => {
      if (typeof onErrorCb === "function") onErrorCb();
    };
    loader.src = url;
  }

  function parseOptionalCoord(val, min, max) {
    if (val === undefined || val === null || val === "") return null;
    const num = Number(val);
    if (!Number.isFinite(num) || num < min || num > max) return null;
    return Math.round(num * 1000000) / 1000000;
  }

  function buildLocationLabel(src) {
    if (!src || typeof src !== "object") return "";
    const direct = String(src.location || "").trim();
    if (direct) return direct;
    return [src.city, src.country].map((s) => String(s || "").trim()).filter(Boolean).join(", ");
  }

  function normalizeCloudCamera(raw) {
    const src = raw && typeof raw === "object" ? raw : {};
    const streamUrl = String(src.stream_url || "").trim();
    const snapshotUrl = String(src.snapshot_url || "").trim();
    const detectedType = detectCameraStreamType({ ...src, stream_url: streamUrl, snapshot_url: snapshotUrl });
    const rawId = String(src.id || "").trim();
    const id = rawId
      ? (rawId.startsWith("cam-") ? rawId : `cam-${rawId}`)
      : `cam-cloud-${Date.now()}-${Math.floor(Math.random() * 10000)}`;
    const enabled = src.enabled !== undefined ? Boolean(src.enabled) : true;
    const cityCountry = [src.city, src.country].filter(Boolean).join(", ");
    const locationStr = buildLocationLabel(src);
    const latitude = parseOptionalCoord(
      src.latitude !== undefined ? src.latitude : src.lat,
      -90,
      90
    );
    const longitude = parseOptionalCoord(
      src.longitude !== undefined ? src.longitude : (src.lon !== undefined ? src.lon : src.lng),
      -180,
      180
    );
    const protos = Array.isArray(src.protocols) && src.protocols.length
      ? src.protocols.map((p) => String(p))
      : [detectedType.toUpperCase(), "PUBLIC"];

    return {
      id,
      name: String(src.name || src.city || extractHostFromUrl(streamUrl || snapshotUrl) || "Public Camera").trim(),
      ip: String(src.ip || src.city || extractHostFromUrl(streamUrl || snapshotUrl) || "Public Feed").trim(),
      mac: "",
      vendor: String(src.vendor || src.provider || "Public Feed").trim(),
      model: String(src.model || cityCountry || src.region || "").trim(),
      location: locationStr,
      latitude,
      longitude,
      stream_url: streamUrl || snapshotUrl,
      snapshot_url: snapshotUrl,
      stream_type: detectedType,
      feed_category: src.feed_category || (detectedType === "snapshot" ? "static_refresh" : (detectedType === "video" ? "live_intermittent" : "live_on")),
      transmitting: src.transmitting !== undefined ? Boolean(src.transmitting) : true,
      disabled_reason: src.disabled_reason || null,
      consecutive_failures: Number(src.consecutive_failures || 0) || 0,
      protocols: protos,
      discovery_sources: ["public_catalog"],
      open_ports: [],
      is_public: true,
      enabled,
      state: enabled ? "live" : "off",
      requires_auth: false,
      has_credentials: false,
      requires_permission: false,
      permission_granted: true,
      error: null,
      city: String(src.city || "").trim(),
      country: String(src.country || "").trim(),
      region: String(src.region || "").trim(),
      provider: String(src.provider || "").trim(),
      attribution: String(src.attribution || "").trim()
    };
  }

  async function updateCameraLocation(camId, updates = {}) {
    const cam = state.cameraMap.get(camId);
    if (!cam) {
      return { ok: false, message: "Camera not found." };
    }
    const cleanLoc = updates.location !== undefined ? String(updates.location || "").trim().slice(0, 160) : (cam.location || "");
    const rawLat = updates.latitude;
    const rawLon = updates.longitude;
    const lat = rawLat === "" || rawLat === null || rawLat === undefined
      ? null
      : parseOptionalCoord(rawLat, -90, 90);
    const lon = rawLon === "" || rawLon === null || rawLon === undefined
      ? null
      : parseOptionalCoord(rawLon, -180, 180);

    if (rawLat !== "" && rawLat !== null && rawLat !== undefined && lat === null) {
      return { ok: false, message: "Latitude must be between -90 and 90." };
    }
    if (rawLon !== "" && rawLon !== null && rawLon !== undefined && lon === null) {
      return { ok: false, message: "Longitude must be between -180 and 180." };
    }

    if (state.cloudMode) {
      cam.location = cleanLoc;
      cam.latitude = lat;
      cam.longitude = lon;
      if (typeof updates.name === "string" && updates.name.trim()) {
        cam.name = updates.name.trim();
      }
      saveCloudCameras();
      syncCloudCamerasToUI();
      return { ok: true, camera: cam };
    }

    const body = { location: cleanLoc, latitude: lat, longitude: lon };
    if (typeof updates.name === "string" && updates.name.trim()) {
      body.name = updates.name.trim();
    }
    const res = await apiRequest(`/api/cameras/${encodeURIComponent(camId)}/location`, {
      method: "PUT",
      body
    });
    if (!res.ok) {
      return { ok: false, message: getErrorMessage(res, "Failed to update camera location.") };
    }
    const updated = (res.data && (res.data.camera || (res.data.id ? res.data : null))) || null;
    if (updated) {
      Object.assign(cam, {
        location: updated.location !== undefined ? updated.location : cleanLoc,
        latitude: updated.latitude !== undefined ? updated.latitude : lat,
        longitude: updated.longitude !== undefined ? updated.longitude : lon
      });
    } else {
      cam.location = cleanLoc;
      cam.latitude = lat;
      cam.longitude = lon;
    }
    await fetchCameras(true);
    return { ok: true, camera: state.cameraMap.get(camId) || cam };
  }

  function loadCloudCamerasFromStorage() {
    try {
      const raw = window.localStorage.getItem(STORAGE_CLOUD_CAMERAS_KEY);
      if (raw === null) return null;
      const parsed = JSON.parse(raw);
      if (!Array.isArray(parsed)) return [];
      return parsed
        .filter((item) => item && typeof item === "object" && (item.stream_url || item.snapshot_url))
        .map((item) => normalizeCloudCamera(item));
    } catch {
      return [];
    }
  }

  function saveCloudCameras() {
    try {
      window.localStorage.setItem(STORAGE_CLOUD_CAMERAS_KEY, JSON.stringify(state.cameras));
    } catch {
      // ignore storage quota/privacy errors
    }
  }

  function syncCloudCamerasToUI() {
    state.cameraMap = new Map(state.cameras.map((c) => [c.id, c]));
    reconcileCameraGrid();
  }

  function resolveCloudPlaybackMode(cam) {
    const st = detectCameraStreamType(cam);
    const streamUrl = String(cam.stream_url || "").trim();
    const snapUrl = String(cam.snapshot_url || "").trim();

    if (state.cloudFallbackIds.has(cam.id) && snapUrl) {
      return { mode: "snapshot", url: snapUrl, isMp4: false, isHls: false };
    }
    if (st === "video" && streamUrl) {
      return { mode: "video", url: streamUrl, isMp4: true, isHls: false };
    }
    if (st === "hls" && streamUrl) {
      if (browserSupportsHlsJs() || browserSupportsNativeHls()) {
        return { mode: "video", url: streamUrl, isMp4: false, isHls: true };
      }
      if (snapUrl) {
        return { mode: "snapshot", url: snapUrl, isMp4: false, isHls: false };
      }
      return { mode: "video", url: streamUrl, isMp4: false, isHls: true };
    }
    if (st === "mjpeg" && streamUrl) {
      return { mode: "mjpeg", url: streamUrl, isMp4: false, isHls: false };
    }
    return { mode: "snapshot", url: snapUrl || streamUrl, isMp4: false, isHls: false };
  }

  function activateCloudMode() {
    if (state.cloudMode) return;
    state.cloudMode = true;

    if (dom.ffmpegBadge) dom.ffmpegBadge.hidden = true;
    if (dom.cloudModeBadge) dom.cloudModeBadge.hidden = false;
    if (dom.brandSubtitle) {
      dom.brandSubtitle.textContent = "Worldwide Live Public Feeds (Cloud Mode)";
    }

    let bannerDismissed = false;
    try {
      bannerDismissed = window.localStorage.getItem(STORAGE_CLOUD_BANNER_KEY) === "1";
    } catch {
      bannerDismissed = false;
    }
    if (dom.cloudInfoBanner) {
      dom.cloudInfoBanner.hidden = bannerDismissed;
    }

    const localScanTip = "LAN camera & mobile scanning and local Mac webcams require running CamGuard locally (./start.sh). Use Public Cams to watch 3,300+ live worldwide feeds on Vercel.";
    if (dom.btnScan) {
      dom.btnScan.classList.add("is-cloud-local-only");
      dom.btnScan.title = localScanTip;
    }
    if (dom.btnEmptyScan) {
      dom.btnEmptyScan.classList.remove("btn-primary");
      dom.btnEmptyScan.classList.add("btn-secondary", "is-cloud-local-only");
      dom.btnEmptyScan.title = localScanTip;
    }
    if (dom.btnEmptyPublic) {
      dom.btnEmptyPublic.classList.remove("btn-secondary");
      dom.btnEmptyPublic.classList.add("btn-primary");
    }
    if (dom.btnEmptySeed) {
      dom.btnEmptySeed.hidden = false;
    }
    if (dom.btnEmptyDemo) {
      dom.btnEmptyDemo.hidden = true;
    }
    if (dom.emptyTitle) {
      dom.emptyTitle.textContent = "No Public Cameras on Your Wall";
    }
    if (dom.emptyDesc) {
      dom.emptyDesc.textContent =
        "You are running CamGuard in Cloud Mode on Vercel. Browse 3,300+ live worldwide public webcams or load our 4 curated live feeds. LAN camera scanning & local Mac webcams are available when running ./start.sh locally.";
    }
    if (dom.syncBadge) {
      dom.syncBadge.title = "Cloud Mode — cameras saved in browser localStorage; snapshot feeds refresh every 5 seconds";
    }
    if (dom.lastScanTime) {
      dom.lastScanTime.textContent = "Local only";
    }
  }

  async function seedFeaturedCloudCameras(showSuccessToast = false) {
    if (state.cloudSeedInFlight) return;
    state.cloudSeedInFlight = true;
    if (dom.btnEmptySeed) dom.btnEmptySeed.disabled = true;
    try {
      const res = await apiRequest("/api/public-cameras?featured=1");
      if (res.ok && res.data && Array.isArray(res.data.cameras) && res.data.cameras.length > 0) {
        const existingIds = new Set(state.cameras.map((c) => c.id));
        const seeded = res.data.cameras.map((c) => normalizeCloudCamera(c));
        seeded.forEach((cam) => {
          if (!existingIds.has(cam.id)) {
            state.cameras.push(cam);
            existingIds.add(cam.id);
          }
        });
        saveCloudCameras();
        syncCloudCamerasToUI();
        if (showSuccessToast) {
          showToast(`Loaded ${seeded.length} curated live public streams.`, "success");
        }
      } else {
        saveCloudCameras();
        syncCloudCamerasToUI();
        if (showSuccessToast) {
          showToast("Unable to load curated live feeds right now.", "error");
        }
      }
    } finally {
      state.cloudSeedInFlight = false;
      if (dom.btnEmptySeed) dom.btnEmptySeed.disabled = false;
    }
  }

  async function initCloudCameras() {
    const stored = loadCloudCamerasFromStorage();
    if (stored === null) {
      await seedFeaturedCloudCameras(false);
    } else {
      state.cameras = stored;
      syncCloudCamerasToUI();
    }
  }

  function tickCloudStreams() {
    if (!state.cloudMode || document.hidden) return;
    const now = Date.now();
    const analyticsOpen = isModalOpen("analytics-modal");

    state.cameras.forEach((cam) => {
      if (!cam.enabled || normalizeState(cam) !== "live") return;
      const tile = state.tileMap.get(cam.id);
      if (!tile) return;
      const playback = resolveCloudPlaybackMode(cam);

      if (playback.mode === "snapshot" && playback.url) {
        const proxied = buildProxyImageUrl(playback.url, now);
        if (!state.gridStreamsPaused && tile.els.img && !tile.els.img.hidden) {
          loadPreloadedImage(tile.els.img, proxied);
        }
        if (!analyticsOpen && state.focusCamId === cam.id && dom.focusImg && !dom.focusImg.hidden) {
          loadPreloadedImage(dom.focusImg, proxied);
        }
      } else if (playback.mode === "video" && playback.isMp4 && playback.url) {
        const lastRef = state.cloudLastMp4Refresh.get(cam.id) || 0;
        if (now - lastRef >= CLOUD_MP4_REFRESH_MS) {
          state.cloudLastMp4Refresh.set(cam.id, now);
          const freshUrl = buildProxyImageUrl(playback.url, now);
          if (!state.gridStreamsPaused && tile.els.video && !tile.els.video.hidden) {
            tile.els.video.src = freshUrl;
            tile.els.video.play().catch(() => {});
          }
          if (!analyticsOpen && state.focusCamId === cam.id && dom.focusVideo && !dom.focusVideo.hidden) {
            dom.focusVideo.src = freshUrl;
            dom.focusVideo.play().catch(() => {});
          }
        }
      }
    });
  }

  /* ------------------------------ Grid & Filters ------------------------------ */

  function loadPersistedGrid() {
    let saved = "2";
    try {
      const val = window.localStorage.getItem(STORAGE_GRID_KEY);
      if (val && ["1", "2", "3", "4"].includes(val)) saved = val;
    } catch {
      // ignore storage errors
    }
    setGridLayout(saved, false);
  }

  function setGridLayout(gridVal, persist = true) {
    const valid = ["1", "2", "3", "4"].includes(String(gridVal)) ? String(gridVal) : "2";
    state.gridLayout = valid;
    dom.cameraGrid.setAttribute("data-grid", valid);
    dom.gridButtons.forEach((btn) => {
      const active = btn.dataset.grid === valid;
      btn.classList.toggle("is-active", active);
      btn.setAttribute("aria-pressed", String(active));
    });
    if (persist) {
      try {
        window.localStorage.setItem(STORAGE_GRID_KEY, valid);
      } catch {
        // ignore storage errors
      }
    }
  }

  function setStatusFilter(filterVal) {
    state.filterStatus = filterVal || "all";
    dom.statusFilterBtns.forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.filter === state.filterStatus);
    });
    dom.statPills.forEach((pill) => {
      pill.classList.toggle("is-active", pill.dataset.statFilter === state.filterStatus && state.filterStatus !== "all");
    });
    applyVisibilityFilters();
  }

  function matchesFilters(cam) {
    const norm = normalizeState(cam);

    if (state.filterStatus !== "all") {
      if (state.filterStatus === "live") {
        if (norm !== "live" && norm !== "connecting") return false;
      } else if (state.filterStatus === "permission_required") {
        if (norm !== "permission_required") return false;
      } else if (state.filterStatus === "auth_required") {
        if (norm !== "auth_required" && !(cam.requires_auth && !cam.has_credentials)) return false;
      } else if (state.filterStatus === "off") {
        if (norm !== "off") return false;
      } else if (state.filterStatus === "disabled") {
        if (norm !== "disabled") return false;
      } else if (state.filterStatus === "error") {
        if (norm !== "error") return false;
      }
    }

    const q = state.searchQuery.trim().toLowerCase();
    if (q) {
      const feedCat = normalizeFeedCategory(cam);
      const haystack = [
        cam.name,
        cam.ip,
        cam.mac,
        cam.vendor,
        cam.model,
        cam.stream_url,
        cam.stream_type,
        feedCat,
        getFeedCategoryMeta(feedCat).tileLabel,
        getStreamTypeMeta(detectCameraStreamType(cam)).label,
        ...(Array.isArray(cam.protocols) ? cam.protocols : []),
        ...(Array.isArray(cam.discovery_sources) ? cam.discovery_sources : [])
      ]
        .filter(Boolean)
        .join(" ")
        .toLowerCase();
      if (!haystack.includes(q)) return false;
    }

    return true;
  }

  function applyVisibilityFilters() {
    const total = state.cameras.length;
    let visibleCount = 0;

    state.cameras.forEach((cam) => {
      const tile = state.tileMap.get(cam.id);
      if (!tile) return;
      const show = matchesFilters(cam);
      tile.card.hidden = !show;
      if (show) visibleCount += 1;
    });

    dom.emptyState.hidden = total > 0;
    dom.noResultsState.hidden = total === 0 || visibleCount > 0;

    if (total > 0 && visibleCount === 0) {
      const parts = [];
      if (state.searchQuery.trim()) parts.push(`search "${state.searchQuery.trim()}"`);
      if (state.filterStatus !== "all") parts.push(`status "${state.filterStatus.replace("_", " ")}"`);
      dom.noResultsText.textContent = parts.length
        ? `No cameras match ${parts.join(" and ")}.`
        : "No cameras match the active filters.";
    }

    renderMobileDevices();
  }

  /* ------------------------------ Header & Health ----------------------------- */

  function renderHealth() {
    if (!state.serverOnline) {
      if (dom.cloudModeBadge) dom.cloudModeBadge.hidden = true;
      if (dom.ffmpegBadge) dom.ffmpegBadge.hidden = false;
      dom.ffmpegBadge.className = "health-pill is-down";
      dom.ffmpegLabel.textContent = "Server Offline";
      dom.ffmpegBadge.title = "Unable to reach backend API";
      dom.syncBadge.classList.add("is-offline");
      return;
    }

    dom.syncBadge.classList.remove("is-offline");
    if (!state.health) return;

    if (state.health.mode === "cloud") {
      activateCloudMode();
      if (dom.ffmpegBadge) dom.ffmpegBadge.hidden = true;
      if (dom.cloudModeBadge) dom.cloudModeBadge.hidden = false;
      return;
    }

    if (dom.cloudModeBadge) dom.cloudModeBadge.hidden = true;
    if (dom.ffmpegBadge) dom.ffmpegBadge.hidden = false;
    if (state.health.ffmpeg) {
      dom.ffmpegBadge.className = "health-pill is-ok";
      dom.ffmpegLabel.textContent = "FFmpeg: Ready";
      dom.ffmpegBadge.title = "FFmpeg is available for RTSP live transcoding";
    } else {
      dom.ffmpegBadge.className = "health-pill is-warn";
      dom.ffmpegLabel.textContent = "FFmpeg: Missing";
      dom.ffmpegBadge.title = "FFmpeg not detected on server — HTTP MJPEG, JPEG snapshots, and demo feeds still work";
    }
  }

  function renderSummary() {
    let live = 0;
    let auth = 0;
    let permission = 0;
    let off = 0;
    let disabled = 0;
    let errors = 0;

    state.cameras.forEach((cam) => {
      const norm = normalizeState(cam);
      if (norm === "live" || norm === "connecting") live += 1;
      else if (norm === "permission_required") permission += 1;
      else if (norm === "auth_required") auth += 1;
      else if (norm === "disabled") disabled += 1;
      else if (norm === "error") errors += 1;
      else off += 1;
    });

    dom.countTotal.textContent = String(state.cameras.length);
    dom.countLive.textContent = String(live);
    dom.countAuth.textContent = String(auth);
    if (dom.countPermission) dom.countPermission.textContent = String(permission);
    dom.countOff.textContent = String(off);
    if (dom.countDisabled) dom.countDisabled.textContent = String(disabled);
    if (dom.countMobile) {
      dom.countMobile.textContent = String(state.mobileDevices.length);
    }
    if (dom.statMobile) {
      dom.statMobile.classList.toggle("has-devices", state.mobileDevices.length > 0);
      dom.statMobile.classList.toggle("is-expanded", state.mobileSectionExpanded);
    }

    dom.filterErrorBtn.hidden = errors === 0 && state.filterStatus !== "error";
    dom.lastScanTime.textContent = state.cloudMode ? "Local only" : formatRelativeTime(state.lastScan);
    renderScanButton();
  }

  function renderScanButton() {
    const busy = Boolean(state.scanning);
    dom.btnScan.disabled = busy;
    dom.btnEmptyScan.disabled = busy;
    dom.scanBtnText.textContent = busy ? "Scanning..." : "Scan Network";
    dom.scanIcon.innerHTML = busy ? ICONS.spinnerSm : ICONS.radar;
  }

  /* ---------------------------- Camera Tile Rendering ------------------------- */

  function createCameraTile(cam) {
    const card = document.createElement("article");
    card.className = "cam-card";
    card.dataset.camId = cam.id;

    // 16:9 Viewport
    const viewport = document.createElement("div");
    viewport.className = "cam-viewport";

    const img = document.createElement("img");
    img.className = "cam-stream-img";
    img.alt = `${cam.name || cam.ip || "Camera"} live feed`;
    img.decoding = "async";
    img.hidden = true;
    img.addEventListener("error", () => {
      if (!img.getAttribute("src")) return;
      const latestCam = state.cameraMap.get(cam.id);
      const tile = state.tileMap.get(cam.id);
      if (state.cloudMode) {
        if (latestCam && latestCam.snapshot_url && !state.cloudFallbackIds.has(cam.id)) {
          state.cloudFallbackIds.add(cam.id);
          if (tile) {
            tile.streamKey = null;
            updateCameraTile(tile, latestCam);
          }
        }
        return;
      }
      if (!tile || tile.lastErrorPollKey === tile.streamKey) return;
      tile.lastErrorPollKey = tile.streamKey;
      window.setTimeout(() => fetchCameras(true), 1200);
    });

    const video = document.createElement("video");
    video.className = "cam-stream-video";
    video.muted = true;
    video.playsInline = true;
    video.autoplay = true;
    video.loop = true;
    video.hidden = true;
    const handleTileVideoFailure = () => {
      if (!state.cloudMode) return;
      const latestCam = state.cameraMap.get(cam.id);
      const tile = state.tileMap.get(cam.id);
      if (!latestCam || !latestCam.enabled) return;
      stopVideoElement(video);
      if (latestCam.snapshot_url && !state.cloudFallbackIds.has(cam.id)) {
        state.cloudFallbackIds.add(cam.id);
        if (tile) {
          tile.streamKey = null;
          updateCameraTile(tile, latestCam);
        }
        if (state.focusCamId === cam.id) {
          state.focusStreamKey = null;
          updateFocusModal(latestCam);
        }
      } else {
        latestCam.state = "error";
        latestCam.error = "Unable to play this stream in Cloud Mode. Try another camera or run ./start.sh locally with FFmpeg.";
        if (tile) {
          tile.streamKey = null;
          updateCameraTile(tile, latestCam);
        }
        renderSummary();
      }
    };

    video.addEventListener("error", () => {
      if (!state.cloudMode || (!video.getAttribute("src") && !hlsInstances.has(video))) return;
      handleTileVideoFailure();
    });
    video.addEventListener("ended", () => {
      if (!state.cloudMode || video.loop) return;
      const latestCam = state.cameraMap.get(cam.id);
      if (!latestCam || !latestCam.enabled) return;
      const playback = resolveCloudPlaybackMode(latestCam);
      if (playback.mode === "video" && playback.isMp4 && playback.url) {
        const now = Date.now();
        state.cloudLastMp4Refresh.set(cam.id, now);
        video.src = buildProxyImageUrl(playback.url, now);
        video.play().catch(() => {});
      }
    });

    // Double-click viewport to focus
    viewport.addEventListener("dblclick", (e) => {
      if (e.target.closest("button")) return;
      openFocusModal(cam.id);
    });

    // Top HUD overlay
    const hudTop = document.createElement("div");
    hudTop.className = "cam-hud-top";

    const hudLeft = document.createElement("div");
    hudLeft.className = "cam-hud-left";

    const titleRow = document.createElement("div");
    titleRow.className = "cam-title-row";

    const nameEl = document.createElement("span");
    nameEl.className = "cam-name";

    const vendorBadge = document.createElement("span");
    vendorBadge.className = "vendor-badge";
    vendorBadge.hidden = true;

    titleRow.append(nameEl, vendorBadge);

    const ipEl = document.createElement("span");
    ipEl.className = "cam-ip mono";

    hudLeft.append(titleRow, ipEl);

    const hudRight = document.createElement("div");
    hudRight.className = "cam-hud-right";

    const hudBadges = document.createElement("div");
    hudBadges.className = "cam-hud-badges";

    const streamTypePill = document.createElement("span");
    streamTypePill.className = "stream-type-pill";

    const feedCatPill = document.createElement("span");
    feedCatPill.className = "feed-cat-pill";

    const statusPill = document.createElement("span");
    statusPill.className = "status-pill";

    hudBadges.append(streamTypePill, feedCatPill, statusPill);

    const clockEl = document.createElement("span");
    clockEl.className = "cam-hud-clock mono";
    clockEl.hidden = true;

    const analyticsPill = document.createElement("button");
    analyticsPill.type = "button";
    analyticsPill.className = "analytics-card-pill mono";
    analyticsPill.title = "Active AI Traffic & People Counter — click to open Studio";
    analyticsPill.hidden = true;
    analyticsPill.addEventListener("click", (e) => {
      e.stopPropagation();
      if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.open === "function") {
        window.CamGuardAnalytics.open(cam.id);
      }
    });

    hudRight.append(hudBadges, clockEl, analyticsPill);
    hudTop.append(hudLeft, hudRight);

    // Center state overlay (OFF / LOCKED / CONNECTING / ERROR)
    const overlay = document.createElement("div");
    overlay.className = "cam-state-overlay";

    const overlayIcon = document.createElement("div");
    overlayIcon.className = "overlay-icon";

    const overlayTitle = document.createElement("p");
    overlayTitle.className = "overlay-title";

    const overlayDesc = document.createElement("p");
    overlayDesc.className = "overlay-desc";

    const overlayActions = document.createElement("div");
    overlayActions.className = "overlay-actions";

    overlay.append(overlayIcon, overlayTitle, overlayDesc, overlayActions);
    viewport.append(img, video, hudTop, overlay);

    // Card Footer Toolbar
    const footer = document.createElement("div");
    footer.className = "cam-footer";

    const footerMeta = document.createElement("div");
    footerMeta.className = "cam-footer-meta";

    const footerActions = document.createElement("div");
    footerActions.className = "cam-footer-actions";

    const btnPower = document.createElement("button");
    btnPower.type = "button";
    btnPower.className = "tool-btn";
    btnPower.innerHTML = `${ICONS.power}<span class="tool-btn-label">On</span>`;
    btnPower.addEventListener("click", () => {
      const latest = state.cameraMap.get(cam.id);
      if (latest) toggleCamera(latest, !latest.enabled);
    });

    const btnRevoke = document.createElement("button");
    btnRevoke.type = "button";
    btnRevoke.className = "tool-btn tool-btn--revoke";
    btnRevoke.title = "Revoke Permission & Disconnect";
    btnRevoke.setAttribute("aria-label", "Revoke permission");
    btnRevoke.innerHTML = `${ICONS.shieldOff}<span class="tool-btn-label">Revoke</span>`;
    btnRevoke.hidden = true;
    btnRevoke.addEventListener("click", () => {
      const latest = state.cameraMap.get(cam.id);
      if (latest) revokeCameraPermission(latest);
    });

    const btnAnalytics = document.createElement("button");
    btnAnalytics.type = "button";
    btnAnalytics.className = "tool-btn tool-btn--analytics";
    btnAnalytics.title = "Traffic & People AI Counter Studio";
    btnAnalytics.setAttribute("aria-label", `Count / AI for ${cam.name || cam.ip || "camera"}`);
    btnAnalytics.innerHTML = `${ICONS.analytics}<span class="tool-btn-label">Count / AI</span>`;
    btnAnalytics.addEventListener("click", () => {
      if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.open === "function") {
        window.CamGuardAnalytics.open(cam.id);
      }
    });

    const btnCreds = document.createElement("button");
    btnCreds.type = "button";
    btnCreds.className = "tool-btn tool-btn--icon";
    btnCreds.title = "Admin Password & Stream Credentials";
    btnCreds.setAttribute("aria-label", "Admin credentials");
    btnCreds.innerHTML = ICONS.key;
    btnCreds.addEventListener("click", () => openCredsModal(cam.id));

    const btnSnap = document.createElement("button");
    btnSnap.type = "button";
    btnSnap.className = "tool-btn tool-btn--icon";
    btnSnap.title = "Download JPEG Snapshot";
    btnSnap.setAttribute("aria-label", "Download snapshot");
    btnSnap.innerHTML = ICONS.snapshot;
    btnSnap.addEventListener("click", () => downloadSnapshot(cam.id));

    const btnFocus = document.createElement("button");
    btnFocus.type = "button";
    btnFocus.className = "tool-btn tool-btn--icon";
    btnFocus.title = "Fullscreen / Focus View";
    btnFocus.setAttribute("aria-label", "Fullscreen focus view");
    btnFocus.innerHTML = ICONS.expand;
    btnFocus.addEventListener("click", () => openFocusModal(cam.id));

    const btnDelete = document.createElement("button");
    btnDelete.type = "button";
    btnDelete.className = "tool-btn tool-btn--icon tool-btn--danger";
    btnDelete.title = "Remove Camera";
    btnDelete.setAttribute("aria-label", "Remove camera");
    btnDelete.innerHTML = ICONS.trash;
    btnDelete.addEventListener("click", () => openDeleteModal(cam.id));

    footerActions.append(btnPower, btnRevoke, btnAnalytics, btnCreds, btnSnap, btnFocus, btnDelete);
    footer.append(footerMeta, footerActions);
    card.append(viewport, footer);

    return {
      card,
      streamKey: null,
      lastErrorPollKey: null,
      lastOverlaySignature: null,
      onVideoFailure: handleTileVideoFailure,
      els: {
        img,
        video,
        nameEl,
        vendorBadge,
        ipEl,
        streamTypePill,
        feedCatPill,
        statusPill,
        clockEl,
        analyticsPill,
        overlay,
        overlayIcon,
        overlayTitle,
        overlayDesc,
        overlayActions,
        footerMeta,
        btnPower,
        btnRevoke,
        btnAnalytics,
        btnCreds,
        btnSnap,
        btnFocus,
        btnDelete
      }
    };
  }

  function updateCameraTile(tile, cam) {
    const { els } = tile;
    const normState = normalizeState(cam);
    const isBusy = state.busyIds.has(cam.id);
    const isStreaming = Boolean(cam.enabled && (normState === "live" || normState === "connecting"));

    tile.card.dataset.state = normState;

    // Header HUD
    const displayName = cam.name || cam.ip || cam.id;
    els.nameEl.textContent = displayName;
    els.ipEl.textContent = cam.ip || extractHostFromUrl(cam.stream_url) || "Local stream";

    if (cam.vendor && cam.vendor.toLowerCase() !== "unknown") {
      els.vendorBadge.textContent = cam.vendor;
      els.vendorBadge.hidden = false;
    } else {
      els.vendorBadge.hidden = true;
    }

    const streamMeta = getStreamTypeMeta(detectCameraStreamType(cam));
    els.streamTypePill.className = `stream-type-pill stream-type-pill--${streamMeta.kind}`;
    els.streamTypePill.textContent = streamMeta.label;
    els.streamTypePill.title = streamMeta.title;

    const feedCat = normalizeFeedCategory(cam);
    const feedCatMeta = getFeedCategoryMeta(feedCat);
    els.feedCatPill.className = `feed-cat-pill feed-cat-pill--${feedCatMeta.key}`;
    els.feedCatPill.textContent = feedCatMeta.tileLabel;
    els.feedCatPill.title = feedCatMeta.title;

    els.statusPill.className = `status-pill status-pill--${normState}`;
    els.statusPill.textContent = getStatusLabel(normState);

    // Live clock only on live feed
    if (normState === "live") {
      els.clockEl.hidden = false;
      if (!els.clockEl.textContent) {
        els.clockEl.textContent = formatClock();
      }
    } else {
      els.clockEl.hidden = true;
    }

    // Stream media management WITHOUT flickering or resetting live streams
    // When #analytics-modal or #focus-modal is open, keep background dashboard grid streams paused
    // to prevent HTTP/1.1 6-connection MJPEG starvation (Local Mode) and HLS/MP4 contention (Cloud Mode).
    if (state.gridStreamsPaused) {
      stopVideoElement(els.video);
      if (tile.streamKey !== null || els.img.getAttribute("src")) {
        tile.streamKey = null;
        stopImageStream(els.img);
      }
      els.img.hidden = true;
    } else if (state.cloudMode) {
      if (isStreaming) {
        const token = getStreamToken(cam.id);
        const playback = resolveCloudPlaybackMode(cam);
        if (playback.mode === "video" && playback.url) {
          stopImageStream(els.img);
          const nextKey = `cloud-video|${cam.id}|${playback.isHls ? "hls" : "mp4"}|${playback.url}|${token}`;
          if (tile.streamKey !== nextKey) {
            tile.streamKey = nextKey;
            attachCloudVideo(els.video, playback, token, tile.onVideoFailure);
            if (playback.isMp4) {
              state.cloudLastMp4Refresh.set(cam.id, Date.now());
            }
          }
          els.video.hidden = false;
        } else if (playback.mode === "mjpeg" && playback.url) {
          stopVideoElement(els.video);
          const nextKey = `cloud-mjpeg|${cam.id}|${playback.url}|${token}`;
          if (tile.streamKey !== nextKey) {
            tile.streamKey = nextKey;
            els.img.src = playback.url;
          }
          els.img.hidden = false;
        } else if (playback.url) {
          stopVideoElement(els.video);
          const nextKey = `cloud-snap|${cam.id}|${playback.url}|${token}`;
          if (tile.streamKey !== nextKey) {
            tile.streamKey = nextKey;
            loadPreloadedImage(els.img, buildProxyImageUrl(playback.url, token));
          }
          els.img.hidden = false;
        }
      } else {
        stopVideoElement(els.video);
        if (tile.streamKey !== null) {
          tile.streamKey = null;
          stopImageStream(els.img);
        }
        els.img.hidden = true;
      }
    } else if (isStreaming) {
      stopVideoElement(els.video);
      const token = getStreamToken(cam.id);
      const nextKey = `${cam.id}|${cam.stream_url || ""}|${token}`;
      if (tile.streamKey !== nextKey) {
        tile.streamKey = nextKey;
        els.img.src = `/api/cameras/${encodeURIComponent(cam.id)}/stream?t=${encodeURIComponent(token)}`;
      }
      els.img.hidden = false;
    } else {
      stopVideoElement(els.video);
      if (tile.streamKey !== null) {
        tile.streamKey = null;
        stopImageStream(els.img);
      }
      els.img.hidden = true;
    }

    // Center state overlay (rebuild buttons only when signature changes)
    const overlaySig = `${normState}|${cam.error || ""}|${cam.disabled_reason || ""}|${cam.feed_category || ""}|${cam.requires_auth ? 1 : 0}|${cam.has_credentials ? 1 : 0}|${cam.requires_permission ? 1 : 0}|${cam.permission_granted ? 1 : 0}|${isBusy ? 1 : 0}|${cam.model || ""}|${cam.ip || ""}`;
    if (tile.lastOverlaySignature !== overlaySig) {
      tile.lastOverlaySignature = overlaySig;
      renderTileOverlay(els, cam, normState, isBusy);
    }

    // Footer metadata chips
    renderFooterMeta(els.footerMeta, cam, normState);

    // Footer toolbar buttons
    const powerLabel = els.btnPower.querySelector(".tool-btn-label");
    els.btnPower.disabled = isBusy;
    if (cam.enabled && (normState === "live" || normState === "connecting")) {
      els.btnPower.className = "tool-btn tool-btn--power-on";
      els.btnPower.title = "Turn Camera OFF";
      els.btnPower.setAttribute("aria-label", `Turn off ${displayName}`);
      if (powerLabel) powerLabel.textContent = "On";
    } else {
      els.btnPower.className = "tool-btn";
      els.btnPower.title = normState === "permission_required"
        ? "Ask Permission & Connect"
        : (normState === "disabled" ? "Retry Connection" : "Turn Camera ON");
      els.btnPower.setAttribute("aria-label", `Turn on ${displayName}`);
      if (powerLabel) powerLabel.textContent = normState === "disabled" ? "Retry" : "Off";
    }

    const canRevoke = Boolean(cam.requires_permission && cam.permission_granted);
    els.btnRevoke.hidden = !canRevoke;
    els.btnRevoke.disabled = isBusy;

    els.btnCreds.hidden = Boolean(state.cloudMode);
    const needsAuthHighlight = normState === "auth_required" || (cam.requires_auth && !cam.has_credentials);
    els.btnCreds.className = needsAuthHighlight
      ? "tool-btn tool-btn--icon tool-btn--auth-highlight"
      : "tool-btn tool-btn--icon";
    els.btnCreds.title = cam.has_credentials
      ? `Edit Admin Credentials (${cam.username || "saved"})`
      : "Set Admin Password & Stream URL";

    els.btnSnap.disabled = normState === "auth_required" || normState === "permission_required" || normState === "disabled";
  }

  function renderTileOverlay(els, cam, normState, isBusy) {
    if (normState === "live") {
      els.overlay.hidden = true;
      return;
    }

    els.overlay.hidden = false;
    els.overlayActions.innerHTML = "";

    if (normState === "permission_required") {
      els.overlay.className = "cam-state-overlay cam-state-overlay--permission";
      els.overlayIcon.className = "overlay-icon overlay-icon--permission";
      els.overlayIcon.innerHTML = ICONS.shieldCam;
      els.overlayTitle.textContent = "Permission Required to Connect";
      els.overlayDesc.textContent =
        cam.error ||
        (isLocalCamera(cam)
          ? "Explicit opt-in permission is required before connecting to this Mac's camera."
          : "Explicit permission is required before connecting to this camera.");

      const askBtn = document.createElement("button");
      askBtn.type = "button";
      askBtn.className = "btn btn-permission btn-sm";
      askBtn.disabled = isBusy;
      askBtn.textContent = "Ask Permission & Connect";
      askBtn.addEventListener("click", () => openPermissionModal(cam.id));
      els.overlayActions.appendChild(askBtn);
      return;
    }

    if (normState === "auth_required") {
      els.overlay.className = "cam-state-overlay cam-state-overlay--auth";
      els.overlayIcon.className = "overlay-icon overlay-icon--auth";
      els.overlayIcon.innerHTML = ICONS.lock;
      els.overlayTitle.textContent = "Admin Password Required";
      els.overlayDesc.textContent = cam.error || "Enter this camera's admin username and password to unlock and start streaming.";

      const unlockBtn = document.createElement("button");
      unlockBtn.type = "button";
      unlockBtn.className = "btn btn-amber btn-sm";
      unlockBtn.textContent = "Unlock & Turn On";
      unlockBtn.addEventListener("click", () => openCredsModal(cam.id));
      els.overlayActions.appendChild(unlockBtn);
      return;
    }

    if (normState === "connecting") {
      els.overlay.className = "cam-state-overlay";
      els.overlayIcon.className = "overlay-icon overlay-icon--connecting";
      els.overlayIcon.innerHTML = ICONS.spinner;
      els.overlayTitle.textContent = "Connecting to Stream...";
      els.overlayDesc.textContent = cam.stream_url || cam.ip || "Establishing live video connection";
      return;
    }

    if (normState === "disabled") {
      els.overlay.className = "cam-state-overlay cam-state-overlay--disabled";
      els.overlayIcon.className = "overlay-icon overlay-icon--disabled";
      els.overlayIcon.innerHTML = ICONS.signalOff;
      els.overlayTitle.textContent = "Not Transmitting \u2014 Auto-Disabled";
      els.overlayDesc.textContent =
        cam.error || "Auto-disabled: camera is not transmitting. Stream worker stopped to save resources.";

      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn btn-primary btn-sm";
      retryBtn.disabled = isBusy;
      retryBtn.textContent = isBusy ? "Retrying..." : "Retry Connection";
      retryBtn.addEventListener("click", () => toggleCamera(cam, true, true));

      if (state.cloudMode) {
        els.overlayActions.append(retryBtn);
      } else {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "btn btn-secondary btn-sm";
        editBtn.textContent = "Edit Stream";
        editBtn.addEventListener("click", () => openCredsModal(cam.id));
        els.overlayActions.append(retryBtn, editBtn);
      }
      return;
    }

    if (normState === "error") {
      els.overlay.className = "cam-state-overlay cam-state-overlay--error";
      els.overlayIcon.className = "overlay-icon overlay-icon--error";
      els.overlayIcon.innerHTML = ICONS.error;
      els.overlayTitle.textContent = "Stream Error";
      els.overlayDesc.textContent = cam.error || "Unable to connect to camera stream. Check URL or credentials.";

      const retryBtn = document.createElement("button");
      retryBtn.type = "button";
      retryBtn.className = "btn btn-secondary btn-sm";
      retryBtn.disabled = isBusy;
      retryBtn.textContent = isBusy ? "Retrying..." : "Retry";
      retryBtn.addEventListener("click", () => toggleCamera(cam, true, true));

      if (state.cloudMode) {
        els.overlayActions.append(retryBtn);
      } else {
        const editBtn = document.createElement("button");
        editBtn.type = "button";
        editBtn.className = "btn btn-amber btn-sm";
        editBtn.textContent = "Edit Credentials";
        editBtn.addEventListener("click", () => openCredsModal(cam.id));
        els.overlayActions.append(retryBtn, editBtn);
      }
      return;
    }

    // Default: OFF standby state
    els.overlay.className = "cam-state-overlay";
    els.overlayIcon.className = "overlay-icon";
    els.overlayIcon.innerHTML = ICONS.camOff;
    els.overlayTitle.textContent = "Camera Standby";

    const infoParts = [];
    if (cam.model) infoParts.push(cam.model);
    if (cam.ip) infoParts.push(cam.ip);
    if (cam.requires_auth && !cam.has_credentials) infoParts.push("Admin login required");
    els.overlayDesc.textContent = infoParts.length ? infoParts.join(" \u2022 ") : "Feed is currently turned off.";

    const turnOnBtn = document.createElement("button");
    turnOnBtn.type = "button";
    turnOnBtn.className = cam.requires_auth && !cam.has_credentials ? "btn btn-amber btn-sm" : "btn btn-live btn-sm";
    turnOnBtn.disabled = isBusy;
    turnOnBtn.textContent = isBusy ? "Starting..." : "Turn On";
    turnOnBtn.addEventListener("click", () => toggleCamera(cam, true));
    els.overlayActions.appendChild(turnOnBtn);
  }

  function renderFooterMeta(container, cam, normState) {
    container.innerHTML = "";

    const protocols = Array.isArray(cam.protocols) ? cam.protocols.slice(0, 3) : [];
    protocols.forEach((proto) => {
      const tag = document.createElement("span");
      tag.className = "proto-tag";
      tag.textContent = String(proto);
      container.appendChild(tag);
    });

    if (cam.requires_permission) {
      const permTag = document.createElement("span");
      if (cam.permission_granted) {
        permTag.className = "perm-tag perm-tag--granted";
        permTag.textContent = "Permitted";
      } else {
        permTag.className = "perm-tag perm-tag--needed";
        permTag.textContent = "Permission req.";
      }
      container.appendChild(permTag);
    }

    if (cam.has_credentials) {
      const credTag = document.createElement("span");
      credTag.className = "cred-tag cred-tag--saved";
      credTag.textContent = cam.username ? `Creds: ${cam.username}` : "Creds saved";
      container.appendChild(credTag);
    } else if (cam.requires_auth || normState === "auth_required") {
      const credTag = document.createElement("span");
      credTag.className = "cred-tag cred-tag--needed";
      credTag.textContent = "Auth required";
      container.appendChild(credTag);
    }
  }

  function reconcileCameraGrid() {
    const incomingIds = new Set(state.cameras.map((c) => c.id));

    // Remove stale tiles
    for (const [id, tile] of state.tileMap.entries()) {
      if (!incomingIds.has(id)) {
        stopVideoElement(tile.els.video);
        stopImageStream(tile.els.img);
        tile.card.remove();
        state.tileMap.delete(id);
        state.streamTokens.delete(id);
        if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.onCameraRemoved === "function") {
          window.CamGuardAnalytics.onCameraRemoved(id);
        }
      }
    }

    // Create or update tiles in place without recreating existing nodes
    state.cameras.forEach((cam) => {
      let tile = state.tileMap.get(cam.id);
      if (!tile) {
        tile = createCameraTile(cam);
        state.tileMap.set(cam.id, tile);
        dom.cameraGrid.appendChild(tile.card);
      }
      updateCameraTile(tile, cam);
    });

    renderSummary();
    applyVisibilityFilters();

    if (state.focusCamId) {
      const focused = state.cameraMap.get(state.focusCamId);
      if (focused) {
        updateFocusModal(focused);
      } else {
        closeModal("focus-modal");
      }
    }

    if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.onCamerasUpdated === "function") {
      window.CamGuardAnalytics.onCamerasUpdated();
    }
  }

  /* ----------------------- Connected Mobile Devices (LAN) --------------------- */

  function createMobileTypeIcon(deviceType) {
    const svgNS = "http://www.w3.org/2000/svg";
    const svg = document.createElementNS(svgNS, "svg");
    svg.setAttribute("viewBox", "0 0 20 20");
    svg.setAttribute("width", "15");
    svg.setAttribute("height", "15");
    svg.setAttribute("fill", "none");
    svg.setAttribute("stroke", "currentColor");
    svg.setAttribute("stroke-width", "1.8");
    svg.setAttribute("stroke-linecap", "round");
    svg.setAttribute("stroke-linejoin", "round");
    svg.setAttribute("aria-hidden", "true");

    const rect = document.createElementNS(svgNS, "rect");
    const line = document.createElementNS(svgNS, "path");

    if (deviceType === "tablet") {
      rect.setAttribute("x", "3.2");
      rect.setAttribute("y", "2.4");
      rect.setAttribute("width", "13.6");
      rect.setAttribute("height", "15.2");
      rect.setAttribute("rx", "2");
      line.setAttribute("d", "M8.8 14.8h2.4");
    } else {
      rect.setAttribute("x", "5.5");
      rect.setAttribute("y", "2.2");
      rect.setAttribute("width", "9");
      rect.setAttribute("height", "15.6");
      rect.setAttribute("rx", "1.8");
      line.setAttribute("d", "M9 14.8h2");
    }

    svg.append(rect, line);
    return svg;
  }

  function formatDiscoverySource(source) {
    const raw = String(source || "").trim();
    const low = raw.toLowerCase();
    if (low === "mdns" || low === "bonjour" || low.startsWith("mdns_") || low.startsWith("mdns-")) {
      return "mDNS";
    }
    const map = {
      arp: "ARP",
      dhcp: "DHCP",
      ssdp: "SSDP",
      upnp: "UPnP",
      hostname: "Hostname",
      oui: "OUI",
      ping: "Ping",
      port_scan: "Port Scan",
      randomized_mac: "Private MAC"
    };
    return map[low] || raw || "LAN";
  }

  function setMobileSectionExpanded(expanded, isUserAction = false) {
    const next = Boolean(expanded);
    state.mobileSectionExpanded = next;
    if (isUserAction) {
      state.mobileUserToggled = true;
    }
    if (dom.mobileSectionBody) {
      dom.mobileSectionBody.hidden = !next;
    }
    if (dom.mobileSectionToggle) {
      dom.mobileSectionToggle.setAttribute("aria-expanded", String(next));
    }
    if (dom.mobileDevicesSection) {
      dom.mobileDevicesSection.classList.toggle("is-expanded", next);
    }
    if (dom.mobileToggleLabel) {
      dom.mobileToggleLabel.textContent = next ? "Hide" : "Expand";
    }
    if (dom.statMobile) {
      dom.statMobile.classList.toggle("is-expanded", next);
    }
  }

  function matchesMobileSearch(dev) {
    const q = state.searchQuery.trim().toLowerCase();
    if (!q) return true;
    const haystack = [
      dev.name,
      dev.brand,
      dev.model,
      dev.device_type,
      dev.ip,
      dev.mac,
      dev.randomized_mac ? "private mac randomized" : "",
      ...(Array.isArray(dev.discovery_sources) ? dev.discovery_sources : [])
    ]
      .filter(Boolean)
      .join(" ")
      .toLowerCase();
    return haystack.includes(q);
  }

  function renderMobileDevices() {
    if (!dom.mobileDevicesTbody) return;

    const allDevices = Array.isArray(state.mobileDevices) ? state.mobileDevices : [];
    const total = allDevices.length;

    if (dom.countMobile) {
      dom.countMobile.textContent = String(total);
    }
    if (dom.statMobile) {
      dom.statMobile.classList.toggle("has-devices", total > 0);
    }
    if (dom.mobileSectionCount) {
      dom.mobileSectionCount.textContent = String(total);
      dom.mobileSectionCount.classList.toggle("has-devices", total > 0);
    }

    dom.mobileDevicesTbody.replaceChildren();

    if (total === 0) {
      if (dom.mobileEmptyText) {
        dom.mobileEmptyText.textContent = state.cloudMode
          ? "LAN mobile device discovery requires running CamGuard locally (./start.sh)."
          : "Run Scan Network to detect phones and tablets on your LAN";
      }
      if (dom.mobileEmptyState) dom.mobileEmptyState.hidden = false;
      if (dom.mobileNoMatch) dom.mobileNoMatch.hidden = true;
      if (dom.mobileTableWrap) dom.mobileTableWrap.hidden = true;
      return;
    }

    const filtered = allDevices.filter(matchesMobileSearch);
    if (filtered.length === 0) {
      if (dom.mobileEmptyState) dom.mobileEmptyState.hidden = true;
      if (dom.mobileNoMatch) dom.mobileNoMatch.hidden = false;
      if (dom.mobileTableWrap) dom.mobileTableWrap.hidden = true;
      return;
    }

    if (dom.mobileEmptyState) dom.mobileEmptyState.hidden = true;
    if (dom.mobileNoMatch) dom.mobileNoMatch.hidden = true;
    if (dom.mobileTableWrap) dom.mobileTableWrap.hidden = false;

    const fragment = document.createDocumentFragment();

    filtered.forEach((dev) => {
      const tr = document.createElement("tr");
      const devType = String(dev.device_type || "mobile").toLowerCase();
      const normType = devType === "tablet" ? "tablet" : devType === "phone" ? "phone" : "mobile";

      // 1. Name (with phone/tablet icon)
      const tdName = document.createElement("td");
      tdName.setAttribute("data-label", "Name");
      const nameCell = document.createElement("div");
      nameCell.className = "mobile-name-cell";

      const iconWrap = document.createElement("span");
      iconWrap.className = normType === "tablet"
        ? "mobile-type-icon mobile-type-icon--tablet"
        : "mobile-type-icon";
      iconWrap.title = normType === "tablet" ? "Tablet" : normType === "phone" ? "Phone" : "Mobile Device";
      iconWrap.appendChild(createMobileTypeIcon(normType));

      const nameGroup = document.createElement("div");
      nameGroup.className = "mobile-name-group";

      const nameText = document.createElement("span");
      nameText.className = "mobile-device-name";
      nameText.textContent = dev.name || dev.ip || "Mobile Device";

      const typeSub = document.createElement("span");
      typeSub.className = "mobile-device-sub";
      typeSub.textContent = normType === "tablet" ? "Tablet" : normType === "phone" ? "Phone" : "Mobile";

      nameGroup.append(nameText, typeSub);
      nameCell.append(iconWrap, nameGroup);
      tdName.appendChild(nameCell);

      // 2. Brand
      const tdBrand = document.createElement("td");
      tdBrand.setAttribute("data-label", "Brand");
      const brandStr = String(dev.brand || "").trim() || (dev.randomized_mac ? "Private MAC" : "Unknown");
      const brandSpan = document.createElement("span");
      brandSpan.className = brandStr.toLowerCase().includes("private mac")
        ? "mobile-brand-text mobile-brand-text--private"
        : "mobile-brand-text";
      brandSpan.textContent = brandStr;
      tdBrand.appendChild(brandSpan);

      // 3. Model
      const tdModel = document.createElement("td");
      tdModel.setAttribute("data-label", "Model");
      const modelStr = String(dev.model || "").trim() || "Unknown";
      const modelSpan = document.createElement("span");
      modelSpan.className = !modelStr.toLowerCase().startsWith("unknown")
        ? "mobile-model-text mobile-model-text--known"
        : "mobile-model-text";
      modelSpan.textContent = modelStr;
      tdModel.appendChild(modelSpan);

      // 4. IP Address
      const tdIp = document.createElement("td");
      tdIp.setAttribute("data-label", "IP Address");
      const ipSpan = document.createElement("span");
      ipSpan.className = "mobile-ip-cell mono";
      ipSpan.textContent = dev.ip || "\u2014";
      tdIp.appendChild(ipSpan);

      // 5. MAC Address (+ Private MAC badge when randomized_mac is true)
      const tdMac = document.createElement("td");
      tdMac.setAttribute("data-label", "MAC Address");
      const macWrap = document.createElement("div");
      macWrap.className = "mobile-mac-cell";

      const macSpan = document.createElement("span");
      macSpan.className = "mobile-mac-text mono";
      macSpan.textContent = dev.mac || "\u2014";
      macWrap.appendChild(macSpan);

      if (dev.randomized_mac) {
        const privBadge = document.createElement("span");
        privBadge.className = "mobile-private-badge";
        privBadge.title = "Locally administered / randomized Wi-Fi MAC address";
        privBadge.textContent = "Private MAC";
        macWrap.appendChild(privBadge);
      }
      tdMac.appendChild(macWrap);

      // 6. Discovery Source
      const tdSources = document.createElement("td");
      tdSources.setAttribute("data-label", "Discovery Source");
      const srcWrap = document.createElement("div");
      srcWrap.className = "mobile-sources-cell";
      const sources = Array.isArray(dev.discovery_sources) && dev.discovery_sources.length
        ? dev.discovery_sources
        : ["arp"];
      const seenLabels = new Set();
      sources.forEach((src) => {
        const formatted = formatDiscoverySource(src);
        if (seenLabels.has(formatted)) return;
        seenLabels.add(formatted);
        const chip = document.createElement("span");
        chip.className = formatted === "mDNS"
          ? "mobile-source-chip mobile-source-chip--mdns"
          : "mobile-source-chip";
        chip.title = String(src || "");
        chip.textContent = formatted;
        srcWrap.appendChild(chip);
      });
      tdSources.appendChild(srcWrap);

      tr.append(tdName, tdBrand, tdModel, tdIp, tdMac, tdSources);
      fragment.appendChild(tr);
    });

    dom.mobileDevicesTbody.appendChild(fragment);
  }

  /* ------------------------------ Data Fetching ------------------------------- */

  function ingestCameraPayload(data, options = {}) {
    if (!data || typeof data !== "object") return;
    if (Array.isArray(data.cameras)) {
      state.cameras = data.cameras;
      state.cameraMap = new Map(data.cameras.map((c) => [c.id, c]));
    }
    if (Array.isArray(data.mobile_devices)) {
      state.mobileDevices = data.mobile_devices;
      if (options.fromScan && state.mobileDevices.length > 0) {
        setMobileSectionExpanded(true, false);
      } else if (!state.mobileUserToggled && state.mobileDevices.length > 0) {
        setMobileSectionExpanded(true, false);
      }
    }
    if (typeof data.scanning === "boolean") {
      state.scanning = data.scanning;
    }
    if ("last_scan" in data) {
      state.lastScan = data.last_scan;
    }
    reconcileCameraGrid();
  }

  async function fetchHealth() {
    const res = await apiRequest("/api/health");
    if (res.networkError) {
      state.serverOnline = false;
      renderHealth();
      return;
    }
    state.serverOnline = true;
    state.lastHealthCheck = Date.now();
    if (res.ok && res.data) {
      state.health = res.data;
    }
    renderHealth();
  }

  async function fetchCameras(silent = false) {
    if (state.cloudMode) {
      tickCloudStreams();
      if (!silent) reconcileCameraGrid();
      return;
    }
    if (state.pollInFlight && silent) return;
    state.pollInFlight = true;
    try {
      const res = await apiRequest("/api/cameras");
      if (res.networkError) {
        state.serverOnline = false;
        renderHealth();
        if (!silent) showToast("Cannot reach CamGuard server.", "error");
        return;
      }
      state.serverOnline = true;
      renderHealth();

      if (res.ok && res.data) {
        ingestCameraPayload(res.data);
      } else if (!silent) {
        showToast(getErrorMessage(res, "Failed to load cameras."), "error");
      }
    } finally {
      state.pollInFlight = false;
    }
  }

  async function runNetworkScan() {
    if (state.cloudMode) {
      showToast(
        "LAN camera & mobile scanning is only available when running CamGuard locally (./start.sh). Use Public Cams to watch live worldwide feeds on Vercel.",
        "info",
        6000
      );
      return;
    }
    if (state.scanning) return;
    state.scanning = true;
    renderScanButton();
    showToast("Scanning local LAN for cameras and mobile devices...", "info", 3200);

    const res = await apiRequest("/api/scan", { method: "POST" });
    if (!res.ok) {
      state.scanning = false;
      renderScanButton();
      showToast(getErrorMessage(res, "Network scan failed."), "error");
      return;
    }

    if (res.data) {
      ingestCameraPayload(res.data, { fromScan: true });
    }

    const mobileCount = state.mobileDevices.length;
    const mobileSuffix = mobileCount > 0
      ? ` and ${mobileCount} mobile device${mobileCount === 1 ? "" : "s"}`
      : "";

    if (state.scanning) {
      // Backend kicked off an async scan; poll until finished
      const waitScan = async () => {
        for (let i = 0; i < 20; i += 1) {
          await new Promise((r) => window.setTimeout(r, 1500));
          await fetchCameras(true);
          if (!state.scanning) break;
        }
        const count = state.cameras.length;
        const mCount = state.mobileDevices.length;
        if (mCount > 0) setMobileSectionExpanded(true, false);
        const mSuffix = mCount > 0 ? ` and ${mCount} mobile device${mCount === 1 ? "" : "s"}` : "";
        showToast(
          count > 0 || mCount > 0
            ? `Network scan finished — ${count} camera${count === 1 ? "" : "s"}${mSuffix} detected.`
            : "Scan finished — no LAN cameras or mobile devices detected.",
          count > 0 || mCount > 0 ? "success" : "info"
        );
      };
      waitScan();
    } else {
      const count = state.cameras.length;
      const discovered = typeof (res.data && res.data.discovered_count) === "number"
        ? res.data.discovered_count
        : null;
      if (discovered !== null) {
        showToast(
          discovered > 0 || mobileCount > 0
            ? `Network scan finished — detected ${discovered} camera${discovered === 1 ? "" : "s"}${mobileSuffix} (${count} total camera${count === 1 ? "" : "s"}).`
            : count > 0
              ? `Network scan finished — no new cameras or mobile devices detected (${count} saved).`
              : "Scan finished — no LAN cameras detected. You can add one manually or try test://demo.",
          discovered > 0 || mobileCount > 0 ? "success" : "info"
        );
      } else {
        showToast(
          count > 0 || mobileCount > 0
            ? `Network scan finished — ${count} camera${count === 1 ? "" : "s"}${mobileSuffix} ready.`
            : "Scan finished — no LAN cameras detected. You can add one manually or try test://demo.",
          count > 0 || mobileCount > 0 ? "success" : "info"
        );
      }
    }
  }

  /* ------------------------------ Camera Actions ------------------------------ */

  async function toggleCamera(cam, enabled, forceBump = false) {
    if (!cam || state.busyIds.has(cam.id)) return;

    if (state.cloudMode) {
      const target = state.cameraMap.get(cam.id) || cam;
      const nextEnabled = Boolean(enabled);
      target.enabled = nextEnabled;
      target.state = nextEnabled ? "live" : "off";
      target.error = null;
      const tile = state.tileMap.get(target.id);
      if (nextEnabled || forceBump) {
        state.cloudFallbackIds.delete(target.id);
        bumpStreamToken(target.id);
      } else if (tile) {
        tile.streamKey = null;
        stopVideoElement(tile.els.video);
        tile.els.img.removeAttribute("src");
      }
      saveCloudCameras();
      if (tile) updateCameraTile(tile, target);
      renderSummary();
      applyVisibilityFilters();
      if (state.focusCamId === target.id) updateFocusModal(target);
      showToast(
        `${target.name || target.ip} turned ${nextEnabled ? "ON" : "OFF"}.`,
        nextEnabled ? "success" : "info",
        2600
      );
      return;
    }

    state.busyIds.add(cam.id);

    const tile = state.tileMap.get(cam.id);
    if (tile) updateCameraTile(tile, cam);

    try {
      const res = await apiRequest(`/api/cameras/${encodeURIComponent(cam.id)}/toggle`, {
        method: "POST",
        body: { enabled: Boolean(enabled) }
      });

      if (res.status === 403 || (res.data && res.data.error === "permission_required")) {
        showToast(`Permission required before connecting to ${cam.name || cam.ip}.`, "info");
        await fetchCameras(true);
        openPermissionModal(cam.id);
        return;
      }

      if (res.status === 401 || (res.data && res.data.error === "auth_required")) {
        showToast(`Admin password required for ${cam.name || cam.ip}.`, "warning");
        await fetchCameras(true);
        openCredsModal(cam.id);
        return;
      }

      if (!res.ok) {
        showToast(getErrorMessage(res, `Failed to turn ${enabled ? "on" : "off"} camera.`), "error");
        await fetchCameras(true);
        return;
      }

      if (enabled || forceBump) {
        bumpStreamToken(cam.id);
      } else if (tile) {
        tile.streamKey = null;
        tile.els.img.removeAttribute("src");
      }

      if (res.data && Array.isArray(res.data.cameras)) {
        ingestCameraPayload(res.data);
      } else {
        await fetchCameras(true);
      }

      const updated = state.cameraMap.get(cam.id) || cam;
      if (enabled && normalizeState(updated) === "auth_required") {
        openCredsModal(cam.id);
      } else {
        showToast(
          `${updated.name || updated.ip} turned ${enabled ? "ON" : "OFF"}.`,
          enabled ? "success" : "info",
          2800
        );
      }
    } finally {
      state.busyIds.delete(cam.id);
      const latest = state.cameraMap.get(cam.id);
      const latestTile = state.tileMap.get(cam.id);
      if (latest && latestTile) updateCameraTile(latestTile, latest);
      if (state.focusCamId === cam.id && latest) updateFocusModal(latest);
    }
  }

  async function downloadSnapshot(camId) {
    const cam = state.cameraMap.get(camId);
    if (!cam) return;

    if (state.cloudMode) {
      const snapTarget = cam.snapshot_url || (detectCameraStreamType(cam) === "snapshot" ? cam.stream_url : "");
      if (!snapTarget) {
        showToast("No static JPEG snapshot URL is available for this live stream.", "info");
        return;
      }
      try {
        const response = await fetch(buildProxyImageUrl(snapTarget, Date.now()));
        if (!response.ok) {
          showToast(`Snapshot unavailable (HTTP ${response.status}).`, "error");
          return;
        }
        const blob = await response.blob();
        const url = URL.createObjectURL(blob);
        const link = document.createElement("a");
        const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
        link.href = url;
        link.download = `camguard-${safeFilenamePart(cam.name || cam.ip)}-${stamp}.jpg`;
        document.body.appendChild(link);
        link.click();
        link.remove();
        window.setTimeout(() => URL.revokeObjectURL(url), 1500);
        showToast(`Snapshot saved for ${cam.name || cam.ip}.`, "success", 2800);
      } catch {
        showToast("Failed to download snapshot.", "error");
      }
      return;
    }

    try {
      const response = await fetch(`/api/cameras/${encodeURIComponent(camId)}/snapshot?download=1&t=${Date.now()}`);
      if (response.status === 403) {
        showToast(`Permission required to capture snapshot from ${cam.name || cam.ip}.`, "info");
        openPermissionModal(camId);
        return;
      }
      if (response.status === 401) {
        showToast(`Admin credentials required to capture snapshot from ${cam.name || cam.ip}.`, "warning");
        openCredsModal(camId);
        return;
      }
      if (!response.ok) {
        let errMsg = `Snapshot unavailable (HTTP ${response.status}).`;
        try {
          const errJson = await response.json();
          if (errJson && (errJson.message || errJson.error)) {
            errMsg = errJson.message || errJson.error;
          }
        } catch {
          // ignore
        }
        showToast(errMsg, "error");
        return;
      }

      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      const stamp = new Date().toISOString().replace(/[:.]/g, "-").slice(0, 19);
      link.href = url;
      link.download = `camguard-${safeFilenamePart(cam.name || cam.ip)}-${stamp}.jpg`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      window.setTimeout(() => URL.revokeObjectURL(url), 1500);
      showToast(`Snapshot saved for ${cam.name || cam.ip}.`, "success", 2800);
    } catch {
      showToast("Failed to download snapshot.", "error");
    }
  }

  async function addDemoCameraQuick() {
    dom.btnEmptyDemo.disabled = true;
    try {
      const res = await apiRequest("/api/cameras", {
        method: "POST",
        body: {
          name: "Demo Security Cam",
          ip: "127.0.0.1",
          stream_url: "test://demo",
          snapshot_url: "",
          username: "",
          password: "",
          enabled: true
        }
      });
      if (!res.ok) {
        showToast(getErrorMessage(res, "Failed to add demo camera."), "error");
        return;
      }
      await fetchCameras(true);
      showToast("Demo camera added and turned ON.", "success");
    } finally {
      dom.btnEmptyDemo.disabled = false;
    }
  }

  /* ---------------------------------- Modals ---------------------------------- */

  function isModalOpen(modalId) {
    const el = qs(modalId);
    return Boolean(el && !el.hidden);
  }

  function syncBackgroundGridPause() {
    const analyticsOpen = isModalOpen("analytics-modal");
    const focusOpen = isModalOpen("focus-modal");
    const shouldPauseGrid = analyticsOpen || focusOpen;

    if (shouldPauseGrid) {
      if (!state.gridStreamsPaused) {
        state.gridStreamsPaused = true;
        for (const tile of state.tileMap.values()) {
          stopVideoElement(tile.els.video);
          stopImageStream(tile.els.img);
          tile.streamKey = null;
        }
      }
      if (analyticsOpen && focusOpen) {
        stopVideoElement(dom.focusVideo);
        stopImageStream(dom.focusImg);
        state.focusStreamKey = null;
      }
    } else if (state.gridStreamsPaused) {
      state.gridStreamsPaused = false;
      state.cameras.forEach((cam) => {
        const tile = state.tileMap.get(cam.id);
        if (!tile) return;
        const norm = normalizeState(cam);
        if (cam.enabled && (norm === "live" || norm === "connecting")) {
          bumpStreamToken(cam.id);
        }
        tile.streamKey = null;
        updateCameraTile(tile, cam);
      });
    }

    if (!analyticsOpen && focusOpen && state.focusCamId && state.focusStreamKey === null) {
      const focused = state.cameraMap.get(state.focusCamId);
      if (focused) {
        bumpStreamToken(focused.id);
        updateFocusModal(focused);
      }
    }
  }

  function openModal(modalId) {
    const el = qs(modalId);
    if (!el) return;
    el.hidden = false;
    document.body.style.overflow = "hidden";
    syncBackgroundGridPause();
  }

  function closeModal(modalId) {
    const el = qs(modalId);
    if (!el) return;
    el.hidden = true;

    if (modalId === "focus-modal") {
      state.focusCamId = null;
      state.focusStreamKey = null;
      stopVideoElement(dom.focusVideo);
      stopImageStream(dom.focusImg);
      if (document.fullscreenElement) {
        document.exitFullscreen().catch(() => {});
      }
    } else if (modalId === "delete-modal") {
      state.pendingDeleteId = null;
    } else if (modalId === "permission-modal") {
      state.pendingPermId = null;
    } else if (modalId === "creds-modal") {
      dom.credsPassword.value = "";
      resetPasswordInput(dom.credsPassword);
    } else if (modalId === "add-modal") {
      dom.addPassword.value = "";
      resetPasswordInput(dom.addPassword);
    } else if (modalId === "public-cams-modal") {
      stopPublicRefreshPolling();
    } else if (modalId === "analytics-modal") {
      if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.onModalClosed === "function") {
        window.CamGuardAnalytics.onModalClosed();
      }
    }

    syncBackgroundGridPause();

    const anyOpen = Array.from(document.querySelectorAll(".modal-backdrop")).some((m) => !m.hidden);
    if (!anyOpen) {
      document.body.style.overflow = "";
    }
  }

  function closeTopModal() {
    const order = ["delete-modal", "permission-modal", "creds-modal", "add-modal", "analytics-modal", "public-cams-modal", "focus-modal"];
    for (const id of order) {
      const el = qs(id);
      if (el && !el.hidden) {
        closeModal(id);
        return;
      }
    }
  }

  function resetPasswordInput(input) {
    input.type = "password";
    const toggleBtn = document.querySelector(`[data-toggle-pw="${input.id}"]`);
    if (toggleBtn) {
      toggleBtn.classList.remove("is-visible");
      toggleBtn.setAttribute("aria-label", "Show password");
      toggleBtn.innerHTML = ICONS.eyeOpen;
    }
  }

  /* --- Credentials Modal --- */

  function openCredsModal(camId) {
    const cam = state.cameraMap.get(camId);
    if (!cam) return;

    dom.credsCamId.value = cam.id;
    dom.credsCamName.textContent = cam.name || cam.ip || cam.id;
    dom.credsCamIp.textContent = cam.ip || extractHostFromUrl(cam.stream_url) || "Manual";
    dom.credsCamVendor.textContent = [cam.vendor, cam.model].filter(Boolean).join(" ") || "Generic IP Camera";
    dom.credsSavedBadge.hidden = !cam.has_credentials;

    // Protocols & open ports chips
    dom.credsCamChips.innerHTML = "";
    const addChip = (text) => {
      const chip = document.createElement("span");
      chip.className = "meta-chip";
      chip.textContent = text;
      dom.credsCamChips.appendChild(chip);
    };
    if (Array.isArray(cam.protocols)) {
      cam.protocols.forEach((p) => addChip(String(p).toUpperCase()));
    }
    if (Array.isArray(cam.open_ports) && cam.open_ports.length) {
      addChip(`Ports: ${cam.open_ports.join(", ")}`);
    }
    if (cam.mac) {
      addChip(`MAC ${cam.mac}`);
    }

    // Build candidate URLs dropdown from stream_url, rtsp_urls, snapshot_urls
    const candidates = [];
    const seen = new Set();
    const pushCandidate = (url, labelPrefix) => {
      if (!url || typeof url !== "string") return;
      const trimmed = url.trim();
      if (!trimmed || seen.has(trimmed)) return;
      seen.add(trimmed);
      candidates.push({ url: trimmed, label: labelPrefix ? `${labelPrefix} ${trimmed}` : trimmed });
    };

    if (cam.stream_url) pushCandidate(cam.stream_url, "[Current]");
    if (Array.isArray(cam.rtsp_urls)) {
      cam.rtsp_urls.forEach((u) => pushCandidate(u, "[RTSP]"));
    }
    if (Array.isArray(cam.snapshot_urls)) {
      cam.snapshot_urls.forEach((u) => pushCandidate(u, "[Snapshot]"));
    }

    dom.credsUrlPreset.innerHTML = "";
    if (candidates.length > 0) {
      dom.credsPresetGroup.hidden = false;
      candidates.forEach((c) => {
        const opt = document.createElement("option");
        opt.value = c.url;
        opt.textContent = c.label;
        dom.credsUrlPreset.appendChild(opt);
      });
      const customOpt = document.createElement("option");
      customOpt.value = "__custom__";
      customOpt.textContent = "Custom stream URL...";
      dom.credsUrlPreset.appendChild(customOpt);
    } else {
      dom.credsPresetGroup.hidden = true;
    }

    const defaultStream = cam.stream_url || (candidates[0] ? candidates[0].url : "");
    dom.credsStreamUrl.value = defaultStream;
    if (candidates.some((c) => c.url === defaultStream)) {
      dom.credsUrlPreset.value = defaultStream;
    } else if (candidates.length > 0) {
      dom.credsUrlPreset.value = "__custom__";
    }

    // Snapshot URL datalist
    dom.credsSnapshotList.innerHTML = "";
    const snapUrls = Array.isArray(cam.snapshot_urls) ? cam.snapshot_urls : [];
    snapUrls.forEach((u) => {
      const opt = document.createElement("option");
      opt.value = u;
      dom.credsSnapshotList.appendChild(opt);
    });
    dom.credsSnapshotUrl.value = cam.snapshot_url || (snapUrls[0] || "");

    // Username pre-filled; Password NEVER pre-filled from API
    dom.credsUsername.value = cam.username || "";
    dom.credsPassword.value = "";
    resetPasswordInput(dom.credsPassword);
    dom.credsPassword.placeholder = cam.has_credentials
      ? "Leave blank to keep saved password, or enter new"
      : "Enter camera admin password";
    dom.credsPwHint.textContent = cam.has_credentials
      ? "Credentials are already stored on the server (never sent back to browser)."
      : "Never pre-filled from server. Stored locally with 0600 permissions.";

    dom.credsErrorBanner.hidden = true;
    dom.credsErrorBanner.textContent = "";
    dom.btnCredsSubmit.disabled = false;
    dom.btnCredsSubmit.textContent = "Save & Turn On";

    openModal("creds-modal");
    window.setTimeout(() => {
      if (dom.credsUsername.value) dom.credsPassword.focus();
      else dom.credsUsername.focus();
    }, 30);
  }

  async function handleCredsSubmit(event) {
    event.preventDefault();
    const camId = dom.credsCamId.value;
    if (!camId) return;

    const payload = {
      username: dom.credsUsername.value.trim(),
      password: dom.credsPassword.value,
      stream_url: dom.credsStreamUrl.value.trim(),
      snapshot_url: dom.credsSnapshotUrl.value.trim(),
      turn_on: true
    };

    dom.credsErrorBanner.hidden = true;
    dom.btnCredsSubmit.disabled = true;
    dom.btnCredsSubmit.textContent = "Saving & Connecting...";

    try {
      const res = await apiRequest(`/api/cameras/${encodeURIComponent(camId)}/credentials`, {
        method: "POST",
        body: payload
      });

      if (!res.ok) {
        dom.credsErrorBanner.textContent = getErrorMessage(res, "Failed to save credentials.");
        dom.credsErrorBanner.hidden = false;
        return;
      }

      bumpStreamToken(camId);
      closeModal("creds-modal");
      await fetchCameras(true);
      const updated = state.cameraMap.get(camId);
      showToast(
        `Credentials saved for ${updated ? updated.name || updated.ip : "camera"} — starting stream.`,
        "success"
      );
    } finally {
      dom.btnCredsSubmit.disabled = false;
      dom.btnCredsSubmit.textContent = "Save & Turn On";
    }
  }

  /* --- Add Camera Modal --- */

  function openAddModal() {
    dom.addForm.reset();
    dom.addEnabled.checked = true;
    resetPasswordInput(dom.addPassword);
    dom.addErrorBanner.hidden = true;
    dom.addErrorBanner.textContent = "";
    dom.btnAddSubmit.disabled = false;
    dom.btnAddSubmit.textContent = "Add Camera";
    openModal("add-modal");
    window.setTimeout(() => dom.addName.focus(), 30);
  }

  function applyAddPreset(preset) {
    if (preset === "demo") {
      dom.addName.value = "Demo Security Cam";
      dom.addIp.value = "127.0.0.1";
      dom.addStreamUrl.value = "test://demo";
      dom.addSnapshotUrl.value = "";
      dom.addUsername.value = "";
      dom.addPassword.value = "";
      dom.addEnabled.checked = true;
    } else if (preset === "rtsp") {
      if (!dom.addName.value) dom.addName.value = "RTSP IP Camera";
      if (!dom.addIp.value) dom.addIp.value = "192.168.1.50";
      dom.addStreamUrl.value = `rtsp://${dom.addIp.value || "192.168.1.50"}:554/stream1`;
    } else if (preset === "hls") {
      if (!dom.addName.value) dom.addName.value = "HLS Live Stream";
      dom.addStreamUrl.value = "https://example.com/live/playlist.m3u8";
    } else if (preset === "mjpeg") {
      if (!dom.addName.value) dom.addName.value = "HTTP Camera";
      if (!dom.addIp.value) dom.addIp.value = "192.168.1.51";
      dom.addStreamUrl.value = `http://${dom.addIp.value || "192.168.1.51"}/video.mjpg`;
    }
    dom.addStreamUrl.focus();
  }

  async function handleAddSubmit(event) {
    event.preventDefault();
    const name = dom.addName.value.trim();
    const streamUrl = dom.addStreamUrl.value.trim();
    const ip = dom.addIp.value.trim() || extractHostFromUrl(streamUrl);

    if (!name || !streamUrl) {
      dom.addErrorBanner.textContent = "Camera Name and Stream URL are required.";
      dom.addErrorBanner.hidden = false;
      return;
    }

    if (state.cloudMode) {
      const lowerUrl = streamUrl.toLowerCase();
      if (!(lowerUrl.startsWith("http://") || lowerUrl.startsWith("https://"))) {
        dom.addErrorBanner.textContent =
          "RTSP, local Mac webcams, and test://demo require running CamGuard locally (./start.sh). In Cloud Mode, enter an HTTP/HTTPS MP4, HLS (.m3u8), MJPEG, or JPEG snapshot URL, or use Public Cams.";
        dom.addErrorBanner.hidden = false;
        return;
      }
      const newCam = normalizeCloudCamera({
        name,
        ip,
        stream_url: streamUrl,
        snapshot_url: dom.addSnapshotUrl.value.trim(),
        vendor: "Custom Public Feed",
        enabled: Boolean(dom.addEnabled.checked)
      });
      state.cameras.push(newCam);
      saveCloudCameras();
      closeModal("add-modal");
      syncCloudCamerasToUI();
      showToast(`Camera "${name}" saved to your browser wall.`, "success");
      return;
    }

    const payload = {
      name,
      ip,
      stream_url: streamUrl,
      snapshot_url: dom.addSnapshotUrl.value.trim(),
      username: dom.addUsername.value.trim(),
      password: dom.addPassword.value,
      enabled: Boolean(dom.addEnabled.checked)
    };

    dom.addErrorBanner.hidden = true;
    dom.btnAddSubmit.disabled = true;
    dom.btnAddSubmit.textContent = "Adding...";

    try {
      const res = await apiRequest("/api/cameras", {
        method: "POST",
        body: payload
      });

      if (!res.ok) {
        dom.addErrorBanner.textContent = getErrorMessage(res, "Failed to add camera.");
        dom.addErrorBanner.hidden = false;
        return;
      }

      closeModal("add-modal");
      await fetchCameras(true);
      showToast(`Camera "${name}" added.`, "success");
    } finally {
      dom.btnAddSubmit.disabled = false;
      dom.btnAddSubmit.textContent = "Add Camera";
    }
  }

  /* --- Focus / Fullscreen Modal --- */

  function handleFocusVideoFailure() {
    if (!state.cloudMode || !state.focusCamId) return;
    const focused = state.cameraMap.get(state.focusCamId);
    if (!focused || !focused.enabled) return;
    stopVideoElement(dom.focusVideo);
    if (focused.snapshot_url && !state.cloudFallbackIds.has(focused.id)) {
      state.cloudFallbackIds.add(focused.id);
      state.focusStreamKey = null;
      const tile = state.tileMap.get(focused.id);
      if (tile) {
        tile.streamKey = null;
        updateCameraTile(tile, focused);
      }
      updateFocusModal(focused);
    }
  }

  function openFocusModal(camId) {
    const cam = state.cameraMap.get(camId);
    if (!cam) return;
    state.focusCamId = camId;
    state.focusStreamKey = null;
    // Open modal first so background dashboard grid streams pause and free HTTP/1.1 slots
    openModal("focus-modal");
    updateFocusModal(cam);
  }

  function updateFocusModal(cam) {
    const normState = normalizeState(cam);
    const isStreaming = Boolean(cam.enabled && (normState === "live" || normState === "connecting"));

    dom.focusTitle.textContent = cam.name || cam.ip || cam.id;
    dom.focusIp.textContent = cam.ip || extractHostFromUrl(cam.stream_url) || "";

    if (cam.vendor && cam.vendor.toLowerCase() !== "unknown") {
      dom.focusVendor.textContent = cam.vendor;
      dom.focusVendor.hidden = false;
    } else {
      dom.focusVendor.hidden = true;
    }

    const focusStreamMeta = getStreamTypeMeta(detectCameraStreamType(cam));
    if (dom.focusStreamType) {
      dom.focusStreamType.className = `stream-type-pill stream-type-pill--${focusStreamMeta.kind}`;
      dom.focusStreamType.textContent = focusStreamMeta.label;
      dom.focusStreamType.title = focusStreamMeta.title;
      dom.focusStreamType.hidden = false;
    }

    if (dom.focusFeedCategory) {
      const focusFeedCat = normalizeFeedCategory(cam);
      const focusFeedMeta = getFeedCategoryMeta(focusFeedCat);
      dom.focusFeedCategory.className = `feed-cat-pill feed-cat-pill--${focusFeedMeta.key}`;
      dom.focusFeedCategory.textContent = focusFeedMeta.tileLabel;
      dom.focusFeedCategory.title = focusFeedMeta.title;
      dom.focusFeedCategory.hidden = false;
    }

    dom.focusStatusPill.className = `status-pill status-pill--${normState}`;
    dom.focusStatusPill.textContent = getStatusLabel(normState);

    dom.btnFocusPower.textContent = cam.enabled && (normState === "live" || normState === "connecting")
      ? "Turn Off"
      : (normState === "disabled" ? "Retry Connection" : "Turn On");
    dom.btnFocusPower.disabled = state.busyIds.has(cam.id);

    if (dom.btnFocusRevoke) {
      dom.btnFocusRevoke.hidden = !(cam.requires_permission && cam.permission_granted);
      dom.btnFocusRevoke.disabled = state.busyIds.has(cam.id);
    }

    if (dom.btnFocusCreds) {
      dom.btnFocusCreds.hidden = Boolean(state.cloudMode);
    }

    if (isModalOpen("analytics-modal")) {
      stopVideoElement(dom.focusVideo);
      stopImageStream(dom.focusImg);
      state.focusStreamKey = null;
    } else if (state.cloudMode) {
      if (isStreaming) {
        const token = getStreamToken(cam.id);
        const playback = resolveCloudPlaybackMode(cam);
        if (playback.mode === "video" && playback.url) {
          stopImageStream(dom.focusImg);
          const nextKey = `focus-video|${cam.id}|${playback.isHls ? "hls" : "mp4"}|${playback.url}|${token}`;
          if (state.focusStreamKey !== nextKey) {
            state.focusStreamKey = nextKey;
            attachCloudVideo(dom.focusVideo, playback, token, handleFocusVideoFailure);
          }
          dom.focusVideo.hidden = false;
        } else if (playback.mode === "mjpeg" && playback.url) {
          stopVideoElement(dom.focusVideo);
          const nextKey = `focus-mjpeg|${cam.id}|${playback.url}|${token}`;
          if (state.focusStreamKey !== nextKey) {
            state.focusStreamKey = nextKey;
            dom.focusImg.src = playback.url;
          }
          dom.focusImg.hidden = false;
        } else if (playback.url) {
          stopVideoElement(dom.focusVideo);
          const nextKey = `focus-snap|${cam.id}|${playback.url}|${token}`;
          if (state.focusStreamKey !== nextKey) {
            state.focusStreamKey = nextKey;
            loadPreloadedImage(dom.focusImg, buildProxyImageUrl(playback.url, token));
          }
          dom.focusImg.hidden = false;
        }
      } else {
        stopVideoElement(dom.focusVideo);
        if (state.focusStreamKey !== null) {
          state.focusStreamKey = null;
          stopImageStream(dom.focusImg);
        }
        dom.focusImg.hidden = true;
      }
    } else if (isStreaming) {
      stopVideoElement(dom.focusVideo);
      const token = getStreamToken(cam.id);
      const nextKey = `${cam.id}|${cam.stream_url || ""}|${token}`;
      if (state.focusStreamKey !== nextKey) {
        state.focusStreamKey = nextKey;
        dom.focusImg.src = `/api/cameras/${encodeURIComponent(cam.id)}/stream?t=${encodeURIComponent(token)}&view=focus&ts=${Date.now()}`;
      }
      dom.focusImg.hidden = false;
    } else {
      stopVideoElement(dom.focusVideo);
      if (state.focusStreamKey !== null) {
        state.focusStreamKey = null;
        stopImageStream(dom.focusImg);
      }
      dom.focusImg.hidden = true;
    }

    if (normState === "live") {
      dom.focusClock.hidden = false;
      dom.focusClock.textContent = formatClock();
      dom.focusOverlay.hidden = true;
    } else {
      dom.focusClock.hidden = true;
      dom.focusOverlay.hidden = false;
      dom.focusOverlay.innerHTML = "";

      const title = document.createElement("p");
      title.className = "overlay-title";
      const desc = document.createElement("p");
      desc.className = "overlay-desc";
      const actions = document.createElement("div");
      actions.className = "overlay-actions";

      if (normState === "permission_required") {
        title.textContent = "Permission Required to Connect";
        desc.textContent =
          cam.error ||
          (isLocalCamera(cam)
            ? "Grant explicit permission to access this Mac's camera."
            : "Grant explicit permission before connecting to this camera.");
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-permission";
        btn.textContent = "Ask Permission & Connect";
        btn.addEventListener("click", () => openPermissionModal(cam.id));
        actions.appendChild(btn);
      } else if (normState === "auth_required") {
        title.textContent = "Admin Password Required";
        desc.textContent = cam.error || "Unlock this camera with its admin credentials to view the live feed.";
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = "btn btn-amber";
        btn.textContent = "Unlock & Turn On";
        btn.addEventListener("click", () => openCredsModal(cam.id));
        actions.appendChild(btn);
      } else if (normState === "connecting") {
        title.textContent = "Connecting to Stream...";
        desc.textContent = cam.stream_url || "Waiting for video frames...";
      } else if (normState === "disabled") {
        title.textContent = "Not Transmitting \u2014 Auto-Disabled";
        desc.textContent = cam.error || "Auto-disabled: camera is not transmitting.";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "btn btn-primary";
        retry.textContent = "Retry Connection";
        retry.addEventListener("click", () => toggleCamera(cam, true, true));
        actions.append(retry);
      } else if (normState === "error") {
        title.textContent = "Stream Error";
        desc.textContent = cam.error || "Unable to connect to stream.";
        const retry = document.createElement("button");
        retry.type = "button";
        retry.className = "btn btn-secondary";
        retry.textContent = "Retry";
        retry.addEventListener("click", () => toggleCamera(cam, true, true));
        if (state.cloudMode) {
          actions.append(retry);
        } else {
          const creds = document.createElement("button");
          creds.type = "button";
          creds.className = "btn btn-amber";
          creds.textContent = "Edit Credentials";
          creds.addEventListener("click", () => openCredsModal(cam.id));
          actions.append(retry, creds);
        }
      } else {
        title.textContent = "Camera Standby";
        desc.textContent = "This camera is currently turned off.";
        const onBtn = document.createElement("button");
        onBtn.type = "button";
        onBtn.className = "btn btn-live";
        onBtn.textContent = "Turn On";
        onBtn.addEventListener("click", () => toggleCamera(cam, true));
        actions.appendChild(onBtn);
      }

      dom.focusOverlay.append(title, desc, actions);
    }

    // Footer metadata
    dom.focusMetaChips.innerHTML = "";
    const addMeta = (text) => {
      const chip = document.createElement("span");
      chip.className = "meta-chip";
      chip.textContent = text;
      dom.focusMetaChips.appendChild(chip);
    };
    if (cam.mac) addMeta(`MAC ${cam.mac}`);
    if (cam.model) addMeta(cam.model);
    if (Array.isArray(cam.protocols) && cam.protocols.length) {
      addMeta(cam.protocols.join(" / ").toUpperCase());
    }
    if (Array.isArray(cam.open_ports) && cam.open_ports.length) {
      addMeta(`Ports: ${cam.open_ports.join(", ")}`);
    }
    if (cam.confidence) addMeta(`Confidence: ${cam.confidence}`);
    dom.focusStreamUrl.textContent = cam.stream_url || "";
  }

  /* --- Camera Connection Permission Modal --- */

  function openPermissionModal(camId) {
    const cam = state.cameraMap.get(camId);
    if (!cam) return;
    state.pendingPermId = camId;

    const local = isLocalCamera(cam);
    dom.permCamName.textContent = cam.name || cam.ip || cam.id;
    dom.permCamIp.textContent = local ? (cam.stream_url || "Local Device") : (cam.ip || extractHostFromUrl(cam.stream_url) || "LAN Device");
    dom.permCamVendor.textContent = [cam.vendor, cam.model].filter(Boolean).join(" \u2022 ") || "Camera";
    dom.permModalSubtitle.textContent = local
      ? "This camera is attached to this Mac and requires explicit opt-in permission"
      : "Confirm explicit permission before CamGuard connects to this camera";

    dom.permCamChips.innerHTML = "";
    const addChip = (text) => {
      const chip = document.createElement("span");
      chip.className = "meta-chip";
      chip.textContent = text;
      dom.permCamChips.appendChild(chip);
    };
    if (Array.isArray(cam.protocols)) {
      cam.protocols.forEach((p) => addChip(String(p).toUpperCase()));
    }
    if (cam.stream_url) {
      addChip(cam.stream_url);
    }

    dom.permExplanation.innerHTML = "";
    if (local) {
      const p1 = document.createElement("p");
      p1.innerHTML = "<strong>Local Mac Camera Notice:</strong> Connecting will request camera access from macOS (macOS will display a native Camera permission prompt if not yet allowed) and activate your Mac's camera indicator LED.";
      const p2 = document.createElement("p");
      p2.textContent = "Video stays strictly local on this machine. You can turn off the feed or click Revoke at any time to immediately release the camera and turn off the indicator LED.";
      dom.permExplanation.append(p1, p2);
    } else {
      const p1 = document.createElement("p");
      p1.innerHTML = "<strong>Connection Confirmation:</strong> Confirm that you have explicit permission to view and connect to this camera on your local network.";
      const p2 = document.createElement("p");
      p2.textContent = "You can revoke this permission and disconnect the stream at any time.";
      dom.permExplanation.append(p1, p2);
    }

    if (cam.error) {
      dom.permErrorBanner.textContent = cam.error;
      dom.permErrorBanner.hidden = false;
    } else {
      dom.permErrorBanner.textContent = "";
      dom.permErrorBanner.hidden = true;
    }

    dom.btnPermGrant.disabled = false;
    dom.btnPermGrant.textContent = "Grant Permission & Turn On";
    openModal("permission-modal");
  }

  async function grantCameraPermission() {
    const camId = state.pendingPermId;
    if (!camId || state.busyIds.has(camId)) return;
    const cam = state.cameraMap.get(camId);

    state.busyIds.add(camId);
    dom.btnPermGrant.disabled = true;
    dom.btnPermGrant.textContent = "Granting & Connecting...";
    dom.permErrorBanner.hidden = true;

    try {
      const res = await apiRequest(`/api/cameras/${encodeURIComponent(camId)}/permission`, {
        method: "POST",
        body: { granted: true, turn_on: true }
      });

      if (!res.ok) {
        dom.permErrorBanner.textContent = getErrorMessage(res, "Failed to grant permission.");
        dom.permErrorBanner.hidden = false;
        return;
      }

      bumpStreamToken(camId);
      closeModal("permission-modal");
      await fetchCameras(true);
      showToast(
        `Permission granted for ${cam ? cam.name || cam.ip : "camera"} — connecting...`,
        "success"
      );
      window.setTimeout(() => fetchCameras(true), 1400);
    } finally {
      state.busyIds.delete(camId);
      dom.btnPermGrant.disabled = false;
      dom.btnPermGrant.textContent = "Grant Permission & Turn On";
    }
  }

  async function revokeCameraPermission(cam) {
    if (!cam || state.busyIds.has(cam.id)) return;
    state.busyIds.add(cam.id);

    const tile = state.tileMap.get(cam.id);
    if (tile) {
      tile.streamKey = null;
      tile.els.img.removeAttribute("src");
      updateCameraTile(tile, cam);
    }

    try {
      const res = await apiRequest(`/api/cameras/${encodeURIComponent(cam.id)}/permission`, {
        method: "POST",
        body: { granted: false, turn_on: false }
      });

      if (!res.ok) {
        showToast(getErrorMessage(res, "Failed to revoke permission."), "error");
        await fetchCameras(true);
        return;
      }

      await fetchCameras(true);
      showToast(`Permission revoked and ${cam.name || cam.ip} disconnected.`, "info");
    } finally {
      state.busyIds.delete(cam.id);
      const latest = state.cameraMap.get(cam.id);
      const latestTile = state.tileMap.get(cam.id);
      if (latest && latestTile) updateCameraTile(latestTile, latest);
      if (state.focusCamId === cam.id && latest) updateFocusModal(latest);
    }
  }

  /* --- Worldwide Free & Public Cameras Modal --- */

  function syncPublicLiveOnlyUI() {
    const active = Boolean(state.publicLiveOnly || state.publicRegion.toLowerCase() === "live video");
    if (dom.publicLiveOnly) {
      dom.publicLiveOnly.checked = active;
    }
    if (dom.publicLiveOnlyWrap) {
      dom.publicLiveOnlyWrap.classList.toggle("is-active", active);
    }
  }

  function syncPublicCategoryTabsUI(counts) {
    if (counts && typeof counts === "object") {
      state.publicCategoryCounts = {
        live_on: Number(counts.live_on || 0) || 0,
        live_intermittent: Number(counts.live_intermittent || 0) || 0,
        static_refresh: Number(counts.static_refresh || 0) || 0,
        offline_disabled: Number(counts.offline_disabled || 0) || 0
      };
    }
    const c = state.publicCategoryCounts;
    const activeTotal = c.live_on + c.live_intermittent + c.static_refresh;
    if (dom.catCountAll) dom.catCountAll.textContent = activeTotal.toLocaleString();
    if (dom.catCountLiveOn) dom.catCountLiveOn.textContent = c.live_on.toLocaleString();
    if (dom.catCountIntermittent) dom.catCountIntermittent.textContent = c.live_intermittent.toLocaleString();
    if (dom.catCountStatic) dom.catCountStatic.textContent = c.static_refresh.toLocaleString();
    if (dom.catCountOffline) dom.catCountOffline.textContent = c.offline_disabled.toLocaleString();

    if (Array.isArray(dom.catTabBtns)) {
      dom.catTabBtns.forEach((btn) => {
        const isAct = (btn.dataset.feedCategory || "") === state.publicFeedCategory;
        btn.classList.toggle("is-active", isAct);
        btn.setAttribute("aria-selected", String(isAct));
      });
    }
    if (dom.publicOfflineNote) {
      dom.publicOfflineNote.hidden = state.publicFeedCategory !== "offline_disabled";
    }
  }

  function stopPublicRefreshPolling() {
    if (state.publicRefreshPollTimer !== null) {
      window.clearTimeout(state.publicRefreshPollTimer);
      state.publicRefreshPollTimer = null;
    }
  }

  function renderPublicRefreshStatus(status) {
    state.publicRefreshStatus = status || null;
    const running = Boolean(status && status.running);
    state.publicRefreshRunning = running;

    if (dom.btnRefreshPublicCatalog) {
      dom.btnRefreshPublicCatalog.disabled = running;
    }
    if (dom.publicRefreshIcon) {
      dom.publicRefreshIcon.innerHTML = running ? ICONS.spinnerSm : ICONS.refresh;
    }
    if (dom.publicRefreshBtnText) {
      dom.publicRefreshBtnText.textContent = running ? "Discovering..." : "Discover & Verify Cams";
    }

    if (!dom.publicRefreshBanner || !status) return;

    const checked = Number(status.checked || 0) || 0;
    const totalToCheck = Number(status.total_to_check || 0) || 0;
    const added = Number(status.added || 0) || 0;
    const updated = Number(status.updated || 0) || 0;
    const disabled = Number(status.disabled || 0) || 0;
    const pruned3d = Number(status.pruned_3d || 0) || 0;
    const catalogTotal = Number(status.catalog_total || 0) || 0;
    const stage = String(status.stage || "").trim();
    const lastError = status.last_error ? String(status.last_error) : "";

    if (!running && !status.started_at && !status.finished_at && !lastError) {
      dom.publicRefreshBanner.hidden = true;
      return;
    }

    dom.publicRefreshBanner.hidden = false;
    dom.publicRefreshBanner.classList.toggle("is-done", !running && !lastError);
    dom.publicRefreshBanner.classList.toggle("is-error", !running && Boolean(lastError));

    if (running) {
      const stagePrefix = stage && stage !== "running" ? ` (${stage})` : "";
      const progressPart = totalToCheck > 0 ? `${checked}/${totalToCheck} checked` : `${checked} checked`;
      dom.publicRefreshText.textContent =
        `Discovering & verifying${stagePrefix}... ${progressPart} | +${added} added | ${disabled} disabled | ${pruned3d} pruned >3d`;
      if (dom.publicRefreshProgressTrack && dom.publicRefreshProgressBar) {
        dom.publicRefreshProgressTrack.hidden = false;
        const pct = totalToCheck > 0 ? Math.max(8, Math.min(100, Math.round((checked / totalToCheck) * 100))) : 18;
        dom.publicRefreshProgressBar.style.width = `${pct}%`;
      }
    } else if (lastError) {
      dom.publicRefreshText.textContent = `Discovery & verification error: ${lastError}`;
      if (dom.publicRefreshProgressTrack) dom.publicRefreshProgressTrack.hidden = true;
    } else {
      const totalSuffix = catalogTotal > 0 ? ` (${catalogTotal.toLocaleString()} catalog total)` : "";
      dom.publicRefreshText.textContent =
        `Discovery & verification complete \u2014 ${checked} checked | +${added} added | ${updated} updated | ${disabled} disabled | ${pruned3d} pruned >3d${totalSuffix}`;
      if (dom.publicRefreshProgressTrack && dom.publicRefreshProgressBar) {
        dom.publicRefreshProgressTrack.hidden = false;
        dom.publicRefreshProgressBar.style.width = "100%";
      }
    }
  }

  async function pollPublicRefreshStatus() {
    stopPublicRefreshPolling();
    if (!dom.publicCamsModal || dom.publicCamsModal.hidden) return;

    const res = await apiRequest("/api/public-cameras/refresh/status");
    if (!res.ok || !res.data) {
      state.publicRefreshRunning = false;
      if (dom.btnRefreshPublicCatalog) dom.btnRefreshPublicCatalog.disabled = false;
      if (dom.publicRefreshIcon) dom.publicRefreshIcon.innerHTML = ICONS.refresh;
      if (dom.publicRefreshBtnText) dom.publicRefreshBtnText.textContent = "Discover & Verify Cams";
      return;
    }

    renderPublicRefreshStatus(res.data);
    if (res.data.running) {
      state.publicRefreshPollTimer = window.setTimeout(pollPublicRefreshStatus, 1200);
    } else {
      await loadPublicCameras();
      if (res.data.last_error) {
        showToast(`Public camera refresh error: ${res.data.last_error}`, "error");
      } else {
        const added = Number(res.data.added || 0) || 0;
        const disabled = Number(res.data.disabled || 0) || 0;
        const pruned = Number(res.data.pruned_3d || 0) || 0;
        showToast(
          `Catalog refreshed: +${added} added, ${disabled} disabled, ${pruned} pruned (>3d offline).`,
          "success"
        );
      }
    }
  }

  async function triggerPublicCatalogRefresh() {
    if (state.publicRefreshRunning) return;
    if (dom.btnRefreshPublicCatalog) dom.btnRefreshPublicCatalog.disabled = true;
    if (dom.publicRefreshIcon) dom.publicRefreshIcon.innerHTML = ICONS.spinnerSm;
    if (dom.publicRefreshBtnText) dom.publicRefreshBtnText.textContent = "Discovering...";
    if (dom.publicRefreshBanner) {
      dom.publicRefreshBanner.hidden = false;
      dom.publicRefreshBanner.classList.remove("is-done", "is-error");
      dom.publicRefreshText.textContent = state.cloudMode
        ? "Running quick cloud discovery & verification..."
        : "Starting background discovery & verification...";
      if (dom.publicRefreshProgressTrack && dom.publicRefreshProgressBar) {
        dom.publicRefreshProgressTrack.hidden = false;
        dom.publicRefreshProgressBar.style.width = "15%";
      }
    }

    const res = await apiRequest("/api/public-cameras/refresh", {
      method: "POST",
      body: { discover_apis: true }
    });

    if (!res.ok || !res.data) {
      state.publicRefreshRunning = false;
      if (dom.btnRefreshPublicCatalog) dom.btnRefreshPublicCatalog.disabled = false;
      if (dom.publicRefreshIcon) dom.publicRefreshIcon.innerHTML = ICONS.refresh;
      if (dom.publicRefreshBtnText) dom.publicRefreshBtnText.textContent = "Discover & Verify Cams";
      const errMsg = getErrorMessage(res, "Unable to refresh public cameras.");
      if (dom.publicRefreshBanner) {
        dom.publicRefreshBanner.hidden = false;
        dom.publicRefreshBanner.classList.add("is-error");
        dom.publicRefreshText.textContent = errMsg;
      }
      showToast(errMsg, "error");
      return;
    }

    const statusPayload = res.data.refresh_status || res.data;
    if (res.data.feed_category_counts) {
      syncPublicCategoryTabsUI(res.data.feed_category_counts);
    }
    renderPublicRefreshStatus(statusPayload);

    if (statusPayload.running) {
      showToast("Background camera discovery & verification started.", "info", 3200);
      stopPublicRefreshPolling();
      state.publicRefreshPollTimer = window.setTimeout(pollPublicRefreshStatus, 1000);
    } else {
      await loadPublicCameras();
      const added = Number(statusPayload.added || 0) || 0;
      const disabled = Number(statusPayload.disabled || 0) || 0;
      const pruned = Number(statusPayload.pruned_3d || 0) || 0;
      showToast(
        `Catalog verified: +${added} added, ${disabled} disabled, ${pruned} pruned (>3d).`,
        "success"
      );
    }
  }

  function openPublicCamsModal() {
    syncPublicLiveOnlyUI();
    syncPublicCategoryTabsUI();
    openModal("public-cams-modal");
    loadPublicCameras();
    window.setTimeout(() => dom.publicSearchInput.focus(), 40);
  }

  function renderPublicCountryOptions(countries) {
    if (!dom.publicCountryFilter) return;
    const list = Array.isArray(countries) ? countries : [];
    state.publicCountries = list;
    const selected = String(state.publicCountry || "");

    dom.publicCountryFilter.textContent = "";
    const allOpt = document.createElement("option");
    allOpt.value = "";
    allOpt.textContent = "All Countries";
    dom.publicCountryFilter.appendChild(allOpt);

    let matchedSelected = !selected;
    list.forEach((item) => {
      if (!item || typeof item !== "object") return;
      const name = String(item.name || "").trim();
      if (!name) return;
      const count = Number(item.count || 0);
      const opt = document.createElement("option");
      opt.value = name;
      opt.textContent = `${name} (${count.toLocaleString()})`;
      if (selected && name.toLowerCase() === selected.toLowerCase()) {
        opt.selected = true;
        state.publicCountry = name;
        matchedSelected = true;
      }
      dom.publicCountryFilter.appendChild(opt);
    });

    if (selected && !matchedSelected) {
      const preservedOpt = document.createElement("option");
      preservedOpt.value = selected;
      preservedOpt.textContent = `${selected} (0)`;
      preservedOpt.selected = true;
      dom.publicCountryFilter.appendChild(preservedOpt);
    }

    dom.publicCountryFilter.value = state.publicCountry || "";
  }

  function renderPublicRegionPills(regions) {
    const list = Array.isArray(regions) && regions.length ? regions : ["All"];
    dom.publicRegionPills.innerHTML = "";
    list.forEach((region) => {
      const isLivePill = String(region).toLowerCase() === "live video";
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className =
        "region-pill" +
        (isLivePill ? " region-pill--live" : "") +
        (state.publicRegion === region ? " is-active" : "");
      btn.textContent = region;
      btn.addEventListener("click", () => {
        const prevWasLivePill = state.publicRegion.toLowerCase() === "live video";
        const regionChanged = state.publicRegion !== region;
        state.publicRegion = region;
        if (regionChanged && state.publicCountry) {
          state.publicCountry = "";
          if (dom.publicCountryFilter) {
            dom.publicCountryFilter.value = "";
          }
        }
        if (isLivePill) {
          state.publicLiveOnly = true;
          if (state.publicFeedCategory === "static_refresh" || state.publicFeedCategory === "offline_disabled") {
            state.publicFeedCategory = "";
          }
        } else if (prevWasLivePill && String(region).toLowerCase() === "all") {
          state.publicLiveOnly = false;
        }
        syncPublicLiveOnlyUI();
        syncPublicCategoryTabsUI();
        loadPublicCameras();
      });
      dom.publicRegionPills.appendChild(btn);
    });
  }

  function isPublicCamAlreadyAdded(pubCam) {
    const pubUrl = (pubCam.stream_url || pubCam.snapshot_url || "").trim();
    const pubId = String(pubCam.id || "");
    const normId = pubId.startsWith("cam-") ? pubId : `cam-${pubId}`;
    return state.cameras.some(
      (c) =>
        (pubId && (c.id === pubId || c.id === normId)) ||
        (c.is_public && pubUrl && (c.stream_url === pubUrl || c.snapshot_url === pubUrl))
    );
  }

  function renderPublicCamerasGrid(cameras) {
    dom.publicCamsGrid.innerHTML = "";
    if (!Array.isArray(cameras) || cameras.length === 0) {
      dom.publicEmpty.hidden = false;
      return;
    }
    dom.publicEmpty.hidden = true;

    cameras.forEach((cam) => {
      const card = document.createElement("article");
      card.className = "public-card";

      const thumbWrap = document.createElement("div");
      thumbWrap.className = "public-thumb-wrap";

      const pubStreamType = detectCameraStreamType(cam);
      const pubStreamMeta = getStreamTypeMeta(pubStreamType);
      const feedCat = normalizeFeedCategory(cam);
      const feedCatMeta = getFeedCategoryMeta(feedCat);

      if (feedCatMeta.cardClass) {
        card.classList.add(feedCatMeta.cardClass);
      }

      const fallback = document.createElement("div");
      fallback.className = "public-thumb-fallback";
      fallback.innerHTML = ICONS.globe;
      const fallbackLabel = document.createElement("span");
      fallbackLabel.textContent = feedCatMeta.isOffline
        ? "Offline / Not Transmitting"
        : (pubStreamMeta.isLiveVideo ? `${pubStreamMeta.subLabel} Live Video` : "Static / Refreshing");
      fallback.appendChild(fallbackLabel);

      if (cam.snapshot_url) {
        const img = document.createElement("img");
        img.className = "public-thumb";
        img.loading = "lazy";
        img.decoding = "async";
        img.alt = `${cam.name || "Public webcam"} preview`;
        img.src = cam.snapshot_url;
        img.addEventListener("error", () => {
          if (state.cloudMode && !img.dataset.proxied) {
            img.dataset.proxied = "1";
            img.src = buildProxyImageUrl(cam.snapshot_url);
            return;
          }
          img.remove();
          thumbWrap.appendChild(fallback);
        });
        thumbWrap.appendChild(img);
      } else {
        thumbWrap.appendChild(fallback);
      }

      const typeBadge = document.createElement("span");
      typeBadge.className = `public-type-badge ${feedCatMeta.badgeClass}`;
      typeBadge.title = feedCatMeta.title;
      if (feedCatMeta.dotClass) {
        const dot = document.createElement("span");
        dot.className = feedCatMeta.dotClass;
        dot.setAttribute("aria-hidden", "true");
        typeBadge.appendChild(dot);
      }
      const mainText = document.createElement("span");
      mainText.textContent = feedCatMeta.cardBadge;
      typeBadge.appendChild(mainText);
      if (feedCatMeta.isLive) {
        const subText = document.createElement("span");
        subText.className = "public-type-sub";
        subText.textContent = pubStreamMeta.subLabel;
        typeBadge.appendChild(subText);
      }
      thumbWrap.appendChild(typeBadge);

      const body = document.createElement("div");
      body.className = "public-card-body";

      const title = document.createElement("h3");
      title.className = "public-card-title";
      title.textContent = cam.name || "Public Webcam";

      const loc = document.createElement("div");
      loc.className = "public-card-loc";
      loc.textContent = [cam.city, cam.country, cam.region].filter(Boolean).join(" \u2022 ");

      const provider = document.createElement("div");
      provider.className = "public-card-provider";
      provider.textContent = [cam.provider, cam.attribution].filter(Boolean).join(" \u2014 ");

      body.append(title, loc, provider);

      if (feedCatMeta.isOffline) {
        const downEl = document.createElement("div");
        downEl.className = "public-card-downtime";
        const downDur = formatDowntimeDuration(cam.first_failed_at);
        downEl.textContent = downDur
          ? `Down ${downDur} \u2022 Auto-removes after 3 days offline`
          : "Not transmitting \u2022 Auto-removes after 3 days offline";
        body.appendChild(downEl);
      }

      const footer = document.createElement("div");
      footer.className = "public-card-footer";

      const chipsWrap = document.createElement("div");
      chipsWrap.className = "public-card-chips";

      if (cam.country) {
        const countryPill = document.createElement("span");
        countryPill.className = "meta-chip public-country-pill";
        countryPill.textContent = cam.country;
        chipsWrap.appendChild(countryPill);
      }

      const regionLabel = cam.region || "Worldwide";
      if (!cam.country || regionLabel.toLowerCase() !== String(cam.country).toLowerCase()) {
        const regionChip = document.createElement("span");
        regionChip.className = "meta-chip";
        regionChip.textContent = regionLabel;
        chipsWrap.appendChild(regionChip);
      }

      const already = isPublicCamAlreadyAdded(cam);
      const addBtn = document.createElement("button");
      addBtn.type = "button";
      if (feedCatMeta.isOffline) {
        const downDur = formatDowntimeDuration(cam.first_failed_at);
        addBtn.className = "btn btn-ghost btn-sm";
        addBtn.disabled = true;
        addBtn.textContent = downDur ? `Offline (${downDur})` : "Offline (Disabled)";
        addBtn.title = "Disabled because this camera is not transmitting";
      } else {
        addBtn.className = already ? "btn btn-secondary btn-sm" : "btn btn-primary btn-sm";
        addBtn.textContent = already ? "Added \u2713" : "Add to Dashboard";
        addBtn.addEventListener("click", () => addPublicCamera(cam, addBtn));
      }

      footer.append(chipsWrap, addBtn);
      card.append(thumbWrap, body, footer);
      dom.publicCamsGrid.appendChild(card);
    });
  }

  async function loadPublicCameras() {
    dom.publicError.hidden = true;
    dom.publicEmpty.hidden = true;
    dom.publicLoading.hidden = false;

    const params = new URLSearchParams();
    const q = (state.publicQuery || "").trim();
    const liveOnly = Boolean(state.publicLiveOnly || state.publicRegion.toLowerCase() === "live video");
    if (q) params.set("q", q);
    if (state.publicRegion && state.publicRegion !== "All") {
      params.set("region", state.publicRegion);
    }
    if (state.publicCountry) {
      params.set("country", state.publicCountry);
    }
    if (state.publicFeedCategory) {
      params.set("feed_category", state.publicFeedCategory);
      if (state.publicFeedCategory === "offline_disabled") {
        params.set("include_disabled", "1");
      }
    }
    if (liveOnly && state.publicFeedCategory !== "static_refresh" && state.publicFeedCategory !== "offline_disabled") {
      params.set("live_only", "1");
    }
    params.set("limit", "60");

    const res = await apiRequest(`/api/public-cameras?${params.toString()}`);
    dom.publicLoading.hidden = true;

    if (!res.ok || !res.data) {
      dom.publicError.textContent = getErrorMessage(res, "Unable to load public cameras catalog.");
      dom.publicError.hidden = false;
      dom.publicResultsMeta.textContent = "Public catalog unavailable";
      dom.publicCamsGrid.innerHTML = "";
      return;
    }

    state.publicLoadedOnce = true;
    const cameras = Array.isArray(res.data.cameras) ? res.data.cameras : [];
    const regions = Array.isArray(res.data.regions) ? res.data.regions : ["All"];
    const total = typeof res.data.total === "number" ? res.data.total : cameras.length;
    const liveCount = typeof res.data.live_video_count === "number"
      ? res.data.live_video_count
      : cameras.filter((c) => getStreamTypeMeta(detectCameraStreamType(c)).isLiveVideo).length;
    const sources = Array.isArray(res.data.sources) ? res.data.sources.join(", ") : "";

    if (res.data.feed_category_counts && typeof res.data.feed_category_counts === "object") {
      syncPublicCategoryTabsUI(res.data.feed_category_counts);
    } else {
      syncPublicCategoryTabsUI();
    }
    if (res.data.refresh_status && typeof res.data.refresh_status === "object") {
      renderPublicRefreshStatus(res.data.refresh_status);
      if (res.data.refresh_status.running && state.publicRefreshPollTimer === null) {
        state.publicRefreshPollTimer = window.setTimeout(pollPublicRefreshStatus, 1200);
      }
    }

    syncPublicLiveOnlyUI();
    renderPublicRegionPills(regions);
    if (Array.isArray(res.data.countries)) {
      renderPublicCountryOptions(res.data.countries);
    }
    const liveSummary = ` (${liveCount.toLocaleString()} live video)`;
    const countrySummary = state.publicCountry ? ` in ${state.publicCountry}` : "";
    dom.publicResultsMeta.textContent =
      `Showing ${cameras.length.toLocaleString()} of ${total.toLocaleString()} camera${total === 1 ? "" : "s"}${countrySummary}${liveSummary}` +
      (sources ? ` \u2022 Sources: ${sources}` : "");
    renderPublicCamerasGrid(cameras);
  }

  async function addPublicCamera(pubCam, btn) {
    if (!pubCam || !btn || btn.disabled) return;
    btn.disabled = true;
    btn.textContent = "Adding...";

    if (state.cloudMode) {
      const pubUrl = (pubCam.stream_url || pubCam.snapshot_url || "").trim();
      const pubId = String(pubCam.id || "").trim();
      const normId = pubId ? (pubId.startsWith("cam-") ? pubId : `cam-${pubId}`) : "";
      const existing = state.cameras.find(
        (c) =>
          (pubId && (c.id === pubId || c.id === normId)) ||
          (c.is_public && pubUrl && (c.stream_url === pubUrl || c.snapshot_url === pubUrl))
      );

      if (existing) {
        existing.enabled = true;
        existing.state = "live";
        existing.error = null;
        if (!existing.location) {
          existing.location = buildLocationLabel(pubCam);
        }
        if (existing.latitude === null || existing.latitude === undefined) {
          existing.latitude = parseOptionalCoord(
            pubCam.latitude !== undefined ? pubCam.latitude : pubCam.lat,
            -90,
            90
          );
        }
        if (existing.longitude === null || existing.longitude === undefined) {
          existing.longitude = parseOptionalCoord(
            pubCam.longitude !== undefined ? pubCam.longitude : (pubCam.lon !== undefined ? pubCam.lon : pubCam.lng),
            -180,
            180
          );
        }
        state.cloudFallbackIds.delete(existing.id);
        bumpStreamToken(existing.id);
        saveCloudCameras();
        syncCloudCamerasToUI();
        btn.className = "btn btn-secondary btn-sm";
        btn.textContent = "Added \u2713";
        btn.disabled = false;
        showToast(`${pubCam.name} is already on your dashboard — turned ON.`, "success");
        return;
      }

      const added = normalizeCloudCamera(pubCam);
      state.cameras.push(added);
      bumpStreamToken(added.id);
      saveCloudCameras();
      syncCloudCamerasToUI();
      btn.className = "btn btn-secondary btn-sm";
      btn.textContent = "Added \u2713";
      btn.disabled = false;
      showToast(`Added "${pubCam.name}" to your dashboard.`, "success");
      return;
    }

    try {
      const res = await apiRequest("/api/public-cameras/add", {
        method: "POST",
        body: pubCam
      });
      if (!res.ok) {
        showToast(getErrorMessage(res, "Failed to add public camera."), "error");
        btn.disabled = false;
        btn.textContent = "Add to Dashboard";
        return;
      }

      if (res.data && res.data.id) {
        bumpStreamToken(res.data.id);
      }
      await fetchCameras(true);
      btn.className = "btn btn-secondary btn-sm";
      btn.textContent = "Added \u2713";
      btn.disabled = false;
      showToast(
        res.data && res.data.already_added
          ? `${pubCam.name} is already on your dashboard — turned ON.`
          : `Added "${pubCam.name}" to your dashboard.`,
        "success"
      );
    } catch {
      btn.disabled = false;
      btn.textContent = "Add to Dashboard";
      showToast("Failed to add public camera.", "error");
    }
  }

  /* --- Delete Confirmation Modal --- */

  function openDeleteModal(camId) {
    const cam = state.cameraMap.get(camId);
    if (!cam) return;
    state.pendingDeleteId = camId;
    dom.deleteCamName.textContent = cam.name || cam.id;
    dom.deleteCamIp.textContent = cam.ip ? `(${cam.ip})` : "";
    dom.btnConfirmDelete.disabled = false;
    dom.btnConfirmDelete.textContent = "Remove Camera";
    openModal("delete-modal");
  }

  async function confirmDeleteCamera() {
    const camId = state.pendingDeleteId;
    if (!camId) return;
    const cam = state.cameraMap.get(camId);

    if (state.cloudMode) {
      state.cameras = state.cameras.filter((c) => c.id !== camId);
      state.cloudFallbackIds.delete(camId);
      state.cloudLastMp4Refresh.delete(camId);
      saveCloudCameras();
      closeModal("delete-modal");
      if (state.focusCamId === camId) closeModal("focus-modal");
      syncCloudCamerasToUI();
      showToast(`Removed ${cam ? cam.name || cam.ip : "camera"}.`, "info");
      return;
    }

    dom.btnConfirmDelete.disabled = true;
    dom.btnConfirmDelete.textContent = "Removing...";

    try {
      const res = await apiRequest(`/api/cameras/${encodeURIComponent(camId)}`, { method: "DELETE" });
      if (!res.ok) {
        showToast(getErrorMessage(res, "Failed to remove camera."), "error");
        return;
      }
      closeModal("delete-modal");
      if (state.focusCamId === camId) closeModal("focus-modal");
      await fetchCameras(true);
      showToast(`Removed ${cam ? cam.name || cam.ip : "camera"}.`, "info");
    } finally {
      dom.btnConfirmDelete.disabled = false;
      dom.btnConfirmDelete.textContent = "Remove Camera";
    }
  }

  /* ------------------------------ Event Wiring -------------------------------- */

  function bindEvents() {
    dom.btnScan.addEventListener("click", runNetworkScan);
    dom.btnEmptyScan.addEventListener("click", runNetworkScan);

    dom.btnPublicCams.addEventListener("click", openPublicCamsModal);
    dom.btnEmptyPublic.addEventListener("click", openPublicCamsModal);
    if (dom.btnTopbarExportCsv) {
      dom.btnTopbarExportCsv.addEventListener("click", () => {
        if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.exportAllCsv === "function") {
          window.CamGuardAnalytics.exportAllCsv();
        } else if (!state.cloudMode) {
          window.location.assign("/api/analytics/export.csv");
        } else {
          showToast("Traffic analytics module is still loading.", "info");
        }
      });
    }
    if (dom.btnCloudBrowse) {
      dom.btnCloudBrowse.addEventListener("click", openPublicCamsModal);
    }
    if (dom.btnCloudBannerDismiss) {
      dom.btnCloudBannerDismiss.addEventListener("click", () => {
        if (dom.cloudInfoBanner) dom.cloudInfoBanner.hidden = true;
        try {
          window.localStorage.setItem(STORAGE_CLOUD_BANNER_KEY, "1");
        } catch {
          // ignore
        }
      });
    }
    if (dom.btnEmptySeed) {
      dom.btnEmptySeed.addEventListener("click", () => seedFeaturedCloudCameras(true));
    }
    if (dom.focusVideo) {
      dom.focusVideo.addEventListener("error", () => {
        if (!state.cloudMode || !state.focusCamId || (!dom.focusVideo.getAttribute("src") && !hlsInstances.has(dom.focusVideo))) return;
        handleFocusVideoFailure();
      });
    }
    dom.btnAddCamera.addEventListener("click", openAddModal);
    dom.btnEmptyAdd.addEventListener("click", openAddModal);
    dom.btnEmptyDemo.addEventListener("click", addDemoCameraQuick);

    dom.btnRefresh.addEventListener("click", async () => {
      dom.btnRefresh.classList.add("is-spinning");
      await Promise.all([fetchHealth(), fetchCameras(false)]);
      window.setTimeout(() => dom.btnRefresh.classList.remove("is-spinning"), 300);
    });

    // Search
    dom.searchInput.addEventListener("input", () => {
      state.searchQuery = dom.searchInput.value;
      dom.btnClearSearch.hidden = !state.searchQuery;
      applyVisibilityFilters();
    });

    dom.btnClearSearch.addEventListener("click", () => {
      dom.searchInput.value = "";
      state.searchQuery = "";
      dom.btnClearSearch.hidden = true;
      applyVisibilityFilters();
      dom.searchInput.focus();
    });

    dom.btnResetFilters.addEventListener("click", () => {
      dom.searchInput.value = "";
      state.searchQuery = "";
      dom.btnClearSearch.hidden = true;
      setStatusFilter("all");
    });

    // Status filter segmented buttons & topbar stat pills
    dom.statusFilterBtns.forEach((btn) => {
      btn.addEventListener("click", () => setStatusFilter(btn.dataset.filter));
    });
    dom.statPills.forEach((pill) => {
      pill.addEventListener("click", () => {
        const target = pill.dataset.statFilter;
        setStatusFilter(state.filterStatus === target && target !== "all" ? "all" : target);
      });
    });

    // Mobile devices pill (jump/toggle) & section header toggle
    if (dom.statMobile) {
      dom.statMobile.addEventListener("click", () => {
        if (!state.mobileSectionExpanded) {
          setMobileSectionExpanded(true, true);
          if (dom.mobileDevicesSection) {
            dom.mobileDevicesSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
          }
          return;
        }
        if (dom.mobileDevicesSection) {
          const rect = dom.mobileDevicesSection.getBoundingClientRect();
          const inView = rect.top >= 0 && rect.top < window.innerHeight - 80;
          if (!inView) {
            dom.mobileDevicesSection.scrollIntoView({ behavior: "smooth", block: "nearest" });
            return;
          }
        }
        setMobileSectionExpanded(false, true);
      });
    }
    if (dom.mobileSectionToggle) {
      dom.mobileSectionToggle.addEventListener("click", () => {
        setMobileSectionExpanded(!state.mobileSectionExpanded, true);
      });
    }

    // Grid layout switcher
    dom.gridButtons.forEach((btn) => {
      btn.addEventListener("click", () => setGridLayout(btn.dataset.grid, true));
    });

    // Credentials modal URL preset sync
    dom.credsUrlPreset.addEventListener("change", () => {
      const val = dom.credsUrlPreset.value;
      if (val && val !== "__custom__") {
        dom.credsStreamUrl.value = val;
      } else {
        dom.credsStreamUrl.focus();
      }
    });

    dom.credsStreamUrl.addEventListener("input", () => {
      if (dom.credsPresetGroup.hidden) return;
      const typed = dom.credsStreamUrl.value.trim();
      const opts = Array.from(dom.credsUrlPreset.options).map((o) => o.value);
      dom.credsUrlPreset.value = opts.includes(typed) ? typed : "__custom__";
    });

    dom.credsForm.addEventListener("submit", handleCredsSubmit);
    dom.addForm.addEventListener("submit", handleAddSubmit);
    dom.btnConfirmDelete.addEventListener("click", confirmDeleteCamera);
    dom.btnPermGrant.addEventListener("click", grantCameraPermission);

    // Public cameras search, category tabs, discovery/verify button & Live Video Only toggle
    if (dom.btnRefreshPublicCatalog) {
      dom.btnRefreshPublicCatalog.addEventListener("click", triggerPublicCatalogRefresh);
    }
    if (Array.isArray(dom.catTabBtns)) {
      dom.catTabBtns.forEach((btn) => {
        btn.addEventListener("click", () => {
          const nextCat = btn.dataset.feedCategory || "";
          state.publicFeedCategory = nextCat;
          if (nextCat === "static_refresh" || nextCat === "offline_disabled") {
            state.publicLiveOnly = false;
            if (state.publicRegion.toLowerCase() === "live video") {
              state.publicRegion = "All";
            }
          }
          syncPublicLiveOnlyUI();
          syncPublicCategoryTabsUI();
          loadPublicCameras();
        });
      });
    }
    if (dom.publicLiveOnly) {
      dom.publicLiveOnly.addEventListener("change", () => {
        state.publicLiveOnly = Boolean(dom.publicLiveOnly.checked);
        if (state.publicLiveOnly && (state.publicFeedCategory === "static_refresh" || state.publicFeedCategory === "offline_disabled")) {
          state.publicFeedCategory = "";
        }
        if (!state.publicLiveOnly && state.publicRegion.toLowerCase() === "live video") {
          state.publicRegion = "All";
        }
        syncPublicLiveOnlyUI();
        syncPublicCategoryTabsUI();
        loadPublicCameras();
      });
    }
    if (dom.publicCountryFilter) {
      dom.publicCountryFilter.addEventListener("change", () => {
        state.publicCountry = dom.publicCountryFilter.value || "";
        loadPublicCameras();
      });
    }
    dom.btnPublicSearch.addEventListener("click", () => {
      state.publicQuery = dom.publicSearchInput.value;
      loadPublicCameras();
    });
    dom.publicSearchInput.addEventListener("input", () => {
      state.publicQuery = dom.publicSearchInput.value;
      window.clearTimeout(state.publicSearchTimer);
      state.publicSearchTimer = window.setTimeout(() => loadPublicCameras(), 250);
    });
    dom.publicSearchInput.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        window.clearTimeout(state.publicSearchTimer);
        state.publicQuery = dom.publicSearchInput.value;
        loadPublicCameras();
      }
    });

    // Add camera quick presets
    document.querySelectorAll("[data-add-preset]").forEach((btn) => {
      btn.addEventListener("click", () => applyAddPreset(btn.dataset.addPreset));
    });

    // Focus modal toolbar actions
    dom.btnFocusPower.addEventListener("click", () => {
      const cam = state.focusCamId ? state.cameraMap.get(state.focusCamId) : null;
      if (cam) toggleCamera(cam, !cam.enabled);
    });
    dom.btnFocusRevoke.addEventListener("click", () => {
      const cam = state.focusCamId ? state.cameraMap.get(state.focusCamId) : null;
      if (cam) revokeCameraPermission(cam);
    });
    dom.btnFocusCreds.addEventListener("click", () => {
      if (state.focusCamId) openCredsModal(state.focusCamId);
    });
    if (dom.btnFocusAnalytics) {
      dom.btnFocusAnalytics.addEventListener("click", () => {
        if (state.focusCamId && window.CamGuardAnalytics && typeof window.CamGuardAnalytics.open === "function") {
          window.CamGuardAnalytics.open(state.focusCamId);
        }
      });
    }
    dom.btnFocusSnapshot.addEventListener("click", () => {
      if (state.focusCamId) downloadSnapshot(state.focusCamId);
    });
    dom.btnFocusNativeFs.addEventListener("click", () => {
      if (!document.fullscreenElement) {
        if (dom.focusViewport.requestFullscreen) {
          dom.focusViewport.requestFullscreen().catch(() => {});
        }
      } else if (document.exitFullscreen) {
        document.exitFullscreen().catch(() => {});
      }
    });

    // Password show/hide toggles
    document.querySelectorAll("[data-toggle-pw]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const input = qs(btn.dataset.togglePw);
        if (!input) return;
        const showing = input.type === "text";
        input.type = showing ? "password" : "text";
        btn.classList.toggle("is-visible", !showing);
        btn.setAttribute("aria-label", showing ? "Show password" : "Hide password");
        btn.innerHTML = showing ? ICONS.eyeOpen : ICONS.eyeClosed;
      });
    });

    // Modal close buttons & backdrop clicks
    document.querySelectorAll("[data-close-modal]").forEach((btn) => {
      btn.addEventListener("click", () => closeModal(btn.dataset.closeModal));
    });
    document.querySelectorAll(".modal-backdrop").forEach((backdrop) => {
      backdrop.addEventListener("click", (e) => {
        if (e.target === backdrop) closeModal(backdrop.id);
      });
    });

    // Escape closes active modal
    document.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeTopModal();
    });

    // Resume polling promptly when tab returns to foreground
    document.addEventListener("visibilitychange", () => {
      if (!document.hidden) {
        fetchCameras(true);
      }
    });
  }

  /* ----------------------------- Timers & Boot -------------------------------- */

  function tickClocks() {
    const nowText = formatClock();
    dom.syncClock.textContent = nowText;

    for (const tile of state.tileMap.values()) {
      if (!tile.els.clockEl.hidden) {
        tile.els.clockEl.textContent = nowText;
      }
    }
    if (state.focusCamId && !dom.focusClock.hidden) {
      dom.focusClock.textContent = nowText;
    }
    if (state.lastScan) {
      dom.lastScanTime.textContent = formatRelativeTime(state.lastScan);
    }
  }

  function startTimers() {
    tickClocks();
    window.setInterval(tickClocks, 1000);
    window.setInterval(() => {
      if (document.hidden) return;
      if (state.cloudMode) {
        tickCloudStreams();
      } else {
        fetchCameras(true);
      }
      if (Date.now() - state.lastHealthCheck >= HEALTH_INTERVAL_MS) {
        fetchHealth();
      }
    }, POLL_INTERVAL_MS);
  }

  async function init() {
    cacheDom();
    loadPersistedGrid();
    bindEvents();
    startTimers();
    await fetchHealth();
    if (state.cloudMode) {
      await initCloudCameras();
    } else {
      await fetchCameras(false);
    }
    if (window.CamGuardAnalytics && typeof window.CamGuardAnalytics.onAppReady === "function") {
      window.CamGuardAnalytics.onAppReady();
    }
  }

  window.CamGuardApp = {
    getCamera: (camId) => state.cameraMap.get(camId) || null,
    getCameras: () => state.cameras.slice(),
    isCloudMode: () => Boolean(state.cloudMode),
    getTileElements: (camId) => {
      const tile = state.tileMap.get(camId);
      return tile ? tile.els : null;
    },
    detectCameraStreamType,
    getStreamTypeMeta,
    normalizeState,
    resolveCloudPlaybackMode,
    buildProxyImageUrl,
    appendCacheBuster,
    attachCloudVideo,
    stopVideoElement,
    stopImageStream,
    browserSupportsHlsJs,
    getStreamToken,
    bumpStreamToken,
    apiRequest,
    showToast,
    openModal,
    closeModal,
    toggleCamera,
    updateCameraLocation
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
