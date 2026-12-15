# CamGuard NVR — Security Camera Discovery & Worldwide Live Dashboard

A self-hosted local network (LAN) IP security camera discovery tool, mobile device detector, and live NVR web dashboard — **with built-in Vercel Cloud Mode** for streaming 3,300+ worldwide free & officially public webcams directly in your browser.

- **Zero Python dependencies:** Runs directly on the Python 3.9+ standard library (`http.server.ThreadingHTTPServer`, `urllib`, `socket`) — builds on Vercel in seconds with an empty `requirements.txt`.
- **Two seamless modes from one codebase:**
  - **Local Mode (`./start.sh`):** Full LAN camera discovery (ONVIF, SSDP/UPnP, mDNS/Bonjour, OUI/port fingerprinting), Connected Mobile Devices (LAN) panel, local Mac/Linux webcams with explicit opt-in permission, per-camera admin credentials (`0600`), and FFmpeg RTSP/HLS/MP4-to-MJPEG transcoding.
  - **Cloud Mode (Vercel):** Serverless public webcam catalog + SSRF-hardened media proxy (`/api/proxy-image`), instant browser playback (native HTML5 `<video>` for MP4 & Safari HLS + automatic proxied snapshot refresh), and persistent browser `localStorage` camera walls.
- **Authorized discovery & access only:** Never guesses passwords, sprays default credentials, or bypasses authentication.

---

## Local Mode vs. Cloud Mode (Vercel)

| Feature | Local Mode (`./start.sh`) | Cloud Mode (Vercel) |
|---|---|---|
| Worldwide Public Cams (3,300+ curated & open-data feeds) | Yes (FFmpeg transcoded MJPEG + snapshots) | Yes (Direct browser `<video>` + SSRF-hardened proxy) |
| Camera wall persistence | Local `data/cameras.json` (`0600`) | Browser `localStorage` (`camguard_cloud_cameras_v1`) |
| LAN Camera Discovery (ONVIF / SSDP / mDNS / RTSP) | Yes | Local only (requires `./start.sh`) |
| Connected Mobile Devices (LAN) Panel | Yes | Local only (requires `./start.sh`) |
| Local Mac / Linux Webcams (opt-in permission) | Yes | Local only (requires `./start.sh`) |
| RTSP Streams & Per-Camera Admin Credentials | Yes (with FFmpeg) | Local only (requires `./start.sh`) |

---

## Deploy to Vercel (Cloud Mode)

This repository includes `vercel.json` and `api/index.py` ready for zero-config deployment on Vercel:

1. Push the repository to GitHub (or deploy directly with the Vercel CLI).
2. Import the repository in the Vercel dashboard (Framework Preset: **Other**, no build command required) or run:
   ```bash
   vercel --prod
   ```
3. Open your Vercel URL:
   - The frontend inspects `GET /api/health`, detects `"mode": "cloud"`, shows the **Cloud Mode (Public Feeds)** badge, and pre-seeds 4 curated live streams on your first visit (London Piccadilly Circus, Tower Bridge, NASA TV Public, and Santa Monica Caltrans).
   - Click **Public Cams** to search and add any of 3,300+ official public webcams worldwide. Your camera wall, power states, and grid layout persist in `localStorage`.

---

## Requirements (Local Mode)

- **Python 3.9+** (`python3`)
- **FFmpeg** *(recommended, required for RTSP, HLS, and local Mac/Linux camera transcoding)*:
  - macOS: `brew install ffmpeg`
  - Ubuntu / Debian: `sudo apt install ffmpeg`
  - HTTP MJPEG streams, HTTP JPEG snapshot polling, and the built-in `test://demo` test feed work even without FFmpeg.

---

## Quick Start (Local Mode)

### 1. Start the Web Dashboard

```bash
./start.sh
```

Then open **http://127.0.0.1:8787** in your browser.

To change the bind host or port:

```bash
HOST=127.0.0.1 PORT=9000 ./start.sh
# or directly:
python3 server.py --host 127.0.0.1 --port 9000
```

> **Note:** By default the server binds to `127.0.0.1` (loopback only) so it is not exposed to the rest of your LAN unless you explicitly set `HOST=0.0.0.0`.

### 2. CLI Network Camera Scan

You can scan your active LAN subnet directly from the terminal without starting the web server:

```bash
python3 run_scan.py
```

Options:

```bash
# Override the auto-detected /24 subnet
python3 run_scan.py --subnet 192.168.1.0/24

# Output machine-readable JSON
python3 run_scan.py --json
```

---

## Dashboard Usage

1. **Scan Network (Local Mode):** Click **Scan Network** in the top bar to discover cameras and connected mobile devices on your local subnet. Existing saved credentials and camera settings are preserved across scans.
2. **Worldwide Public Cams (Local & Cloud):** Click **Public Cams** to browse and filter 3,300+ free, officially published live traffic, city, nature, and space feeds (toggle **Live Video Only** for continuous HLS/MP4/MJPEG streams).
3. **Unlock & Turn On (Per-Camera Credentials):**
   - Cameras that require authentication start **OFF / Auth Required**.
   - Click **Unlock & Turn On** (or the key icon) on a camera tile to supply that camera's individual admin username, admin password, and stream URL.
   - If the camera returns `401 Unauthorized`, the worker stops immediately (preventing account lockouts) and returns the tile to **Auth Required**.
4. **Turn Individual Cameras ON / OFF:** Use the power toggle on any tile to start or stop its stream cleanly.
5. **Verify Local UI Without a Physical Camera (`test://demo`):**
   - Click **Add Camera** and enter `test://demo` as the Stream URL (no password required) to stream a live synthetic test pattern through the full MJPEG & snapshot pipeline.
6. **Layouts & Snapshots:** Switch between `1×1`, `2×2`, `3×3`, and `4×4` NVR grid views, download live JPEG snapshots, or open any camera in fullscreen focus mode.

---

## REST API Reference

### Local Mode (`server.py`)

| Method & Path | Description |
|---|---|
| `GET /` & `GET /static/*` | Serves the offline NVR web UI |
| `GET /api/health` | Returns `{"status": "ok", "ffmpeg": <bool>, "camera_count": <int>, "mobile_device_count": <int>}` |
| `GET /api/cameras` | Returns `{"cameras": [...], "mobile_devices": [...], "scanning": <bool>, "last_scan": <iso\|null>}` |
| `GET /api/mobile-devices` | Returns detected LAN mobile devices (Name, Brand, Model, IP, MAC, discovery sources) |
| `POST /api/scan` | Runs LAN discovery (optional `{subnet, timeout}`), merges cameras without wiping credentials |
| `GET /api/public-cameras` | Searches 3,300+ curated & open-data public cameras (`?q=&region=&live_only=&limit=`) |
| `POST /api/public-cameras/add` | Adds a public camera to local storage and turns it ON |
| `POST /api/cameras` | Manually adds a camera `{name, ip, stream_url, snapshot_url?, username?, password?, enabled?}` |
| `POST /api/cameras/{id}/credentials` | Saves per-camera admin credentials `{username, password, stream_url?, snapshot_url?, turn_on?: true}` |
| `POST /api/cameras/{id}/permission` | Grants or revokes explicit opt-in connection permission `{granted: bool, turn_on?: bool}` |
| `POST /api/cameras/{id}/toggle` | Turns camera ON/OFF `{enabled: true\|false}` (returns `401` or `403` if auth/permission is needed) |
| `DELETE /api/cameras/{id}` | Stops background worker and removes the camera |
| `GET /api/cameras/{id}/stream` | Live `multipart/x-mixed-replace; boundary=frame` MJPEG video stream |
| `GET /api/cameras/{id}/snapshot` | Current `image/jpeg` snapshot (add `?download=1` for file download) |

### Cloud Mode Serverless API (`api/index.py` on Vercel)

| Method & Path | Description |
|---|---|
| `GET /api/health` | Returns `{"status": "ok", "mode": "cloud", "ffmpeg": false, "camera_count": 0, "mobile_device_count": 0}` |
| `GET /api/public-cameras` | Searches the worldwide public webcam catalog (`?q=&region=&live_only=&limit=&featured=1`) |
| `GET /api/proxy-image?url=...` | SSRF-hardened proxy for public webcam snapshots & HLS/MP4 media (global public IPs only, 5 MB cap, strict content-type allowlist) |
| `GET /api/cameras` & `GET /api/mobile-devices` | Returns Cloud Mode empty collections cleanly without 404 errors |
| `POST /api/scan` | Returns HTTP `501` `{"error": "cloud_mode", ...}` explaining local `./start.sh` requirement |

---

## Security & Privacy Notes

- **No credential guessing or bypass:** This tool never tries default passwords, wordlists, or exploits. You explicitly supply credentials for cameras you own and administer.
- **Restrictive local storage:** Per-camera credentials are stored in `data/cameras.json` using atomic writes with directory mode `0700` and file mode `0600` (owner read/write only). `data/`, `.vercel/`, and `.env*` are excluded in `.gitignore`.
- **SSRF-hardened Cloud Proxy:** `/api/proxy-image` restricts targets to `http://` and `https://`, validates DNS resolution via `socket.getaddrinfo()`, blocks all private, loopback, link-local, CGNAT, multicast, reserved, and cloud metadata IPs (including IPv4-mapped IPv6 and unsafe redirects), pins outbound sockets to the validated IP, caps responses at 5 MB, and enforces a strict image/HLS/MP4 `Content-Type` allowlist.
- **Zero password leakage:** Plaintext passwords are never returned in any API response or logged.
- **Clean process management:** Turning a camera OFF or shutting down the local server (`Ctrl+C` / `SIGTERM`) immediately terminates its `ffmpeg` subprocess and reader thread.
