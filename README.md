<div align="center">

# 📹 CamGuard NVR

### Watch live cameras from around the world, and count the vehicles and people in them with AI.

[![Live demo](https://img.shields.io/badge/▶_Live_demo-open_now-0ea5e9?style=for-the-badge)](https://cam-dashboard-omega.vercel.app)
[![Buy me a coffee](https://img.shields.io/badge/Buy_me_a_coffee-filmfer-FFDD00?style=for-the-badge&logo=buymeacoffee&logoColor=black)](https://buymeacoffee.com/filmfer)

![Python 3.9+](https://img.shields.io/badge/Python-3.9+-3776AB?logo=python&logoColor=white)
![Core dependencies: none](https://img.shields.io/badge/core_dependencies-none-22c55e)
![YOLOv8n](https://img.shields.io/badge/AI-YOLOv8n-a855f7)
![Vercel](https://img.shields.io/badge/Vercel-ready-000000?logo=vercel)
[![License: AGPL-3.0](https://img.shields.io/badge/license-AGPL--3.0-blue)](LICENSE)

<img src="docs/images/dashboard.jpg" alt="CamGuard dashboard: a 3 by 3 wall of live traffic, city and space cameras" width="100%">

[What it does](#-what-it-does) · [Counting](#-count-vehicles-and-people) · [Get started](#-get-started) · [Tour](#-dashboard-tour) · [API](#-rest-api) · [Security](#-security-and-privacy) · [Author](#-author)

</div>

---

## ✨ What it does

| | Feature | In short |
|:-:|---|---|
| 🌍 | **Public cameras** | Browse thousands of free, officially published feeds: traffic, cities, beaches, nature and space |
| 🚗 | **Vehicle counter** | Counts cars, buses, trucks and motorbikes crossing a line you draw |
| 🚶 | **People counter** | Counts pedestrians the same way, in both directions |
| 📡 | **Network scan** | Finds the IP cameras and mobile devices on your own network |
| 🎛️ | **Video wall** | 1×1 to 4×4 grids, fullscreen view and JPEG snapshots |
| 📊 | **Reports** | Saves counts with location and GPS, and exports them to CSV |

There are two ways to run it, from the same code:

- **☁️ Cloud Mode** runs in your browser, with nothing to install. [Open the demo](https://cam-dashboard-omega.vercel.app).
- **🏠 Local Mode** runs on your computer and adds your own cameras, network scanning and round-the-clock counting.

---

## 🎯 Count vehicles and people

Draw a line across the video. Each time something crosses it, CamGuard adds one to **IN** or **OUT**.

### 🚗 Vehicles

<img src="docs/images/vehicle-counting.gif" alt="Animated demo: cars and trucks on the A8 motorway near Milan are detected and counted as they cross a line" width="100%">

### 🚶 People

<img src="docs/images/people-counting.gif" alt="Animated demo: pedestrians on Camden High Street in London are detected and counted as they cross a line" width="100%">

<sub>Real recordings of the counter on public cameras. The video was slowed down while recording and the GIFs play it back at normal speed, so they look smoother than a typical laptop running the AI live.</sub>

### How to use it

1. Click **Count / AI** on any camera.
2. Drag points **A** and **B** to place the line where traffic or people pass.
3. Choose **Count Vehicles**, **Count People**, or both.
4. Click **Start Counting**.
5. Click **Save Count Data** to keep a report, or **Export** to download a CSV.

**Flip IN / OUT** swaps the directions. The **Sensitivity / Confidence** slider sets how sure the AI must be before it accepts a detection.

### What you see

- **In frame now:** what is visible at this moment, by type
- **Totals:** IN and OUT for the last 1, 15, 30 and 60 minutes
- **Type breakdown:** person, car, bus, truck and motorbike
- **Recent crossings:** each crossing, with its time

### Choose where the AI runs

| | Browser AI | Local backend AI |
|---|---|---|
| **Works in** | Cloud and Local Mode | Local Mode |
| **Setup** | None (downloads a 12 MB model the first time) | `./setup_ai.sh` |
| **Keeps counting with the page closed** | No | Yes |
| **Counts are stored in** | Your browser | `data/analytics.db` (SQLite) |

> [!TIP]
> **For better counts,** use a live video feed rather than a still image, and place the line where objects are large and clearly separated.

> [!NOTE]
> Counts are estimates. Small, distant or overlapping objects can be missed or mislabelled; a van may be counted as a truck, for example. Some public feeds are short clips that repeat, so the same vehicle can be counted again on each loop.

---

## 🚀 Get started

### ☁️ Option 1: use it online

Open **[cam-dashboard-omega.vercel.app](https://cam-dashboard-omega.vercel.app)**. Four cameras load on your first visit, and your camera wall is saved in your browser.

### 🏠 Option 2: run it on your computer

You need **Python 3.9 or newer**. No Python packages are required.

```bash
git clone https://github.com/filmfer/cam-dashboard.git
cd cam-dashboard
./start.sh              # macOS and Linux
python server.py        # Windows
```

Then open **http://127.0.0.1:8787**.

**Recommended: install FFmpeg.** RTSP cameras, HLS streams and local webcams need it.

| System | Command |
|---|---|
| macOS | `brew install ffmpeg` |
| Ubuntu / Debian | `sudo apt install ffmpeg` |
| Windows | `winget install Gyan.FFmpeg` |

**Optional: count around the clock.** On macOS or Linux, install the local AI packages and restart:

```bash
./setup_ai.sh
./start.sh
```

<details>
<summary><b>Change the address or port</b></summary>

```bash
HOST=127.0.0.1 PORT=9000 ./start.sh
python3 server.py --host 127.0.0.1 --port 9000
```

By default only your own computer can open the dashboard. Setting `HOST=0.0.0.0` exposes it to your whole network.

</details>

<details>
<summary><b>Scan your network from the terminal</b></summary>

```bash
python3 run_scan.py                            # detect the subnet automatically
python3 run_scan.py --subnet 192.168.1.0/24    # choose the subnet
python3 run_scan.py --json                     # machine-readable output
```

</details>

### ▲ Option 3: deploy your own copy

Import the repository in [Vercel](https://vercel.com/new) with the **Other** preset and no build command, or run:

```bash
vercel --prod
```

---

## 🧭 Dashboard tour

### Find a public camera

Click **Public Cams**, then search or filter by country, region and feed type. **Add to Dashboard** puts a camera on your wall.

<img src="docs/images/public-cameras.jpg" alt="Public camera catalogue filtered to the United Kingdom" width="100%">

The catalogue listed **7,862 cameras, 4,338 of them live video**, on 21 December 2026. The number changes as providers add and remove feeds. **Discover & Verify Cams** looks for new ones and checks which are working.

### Look closer

Open any camera in the large view to turn it on or off, take a snapshot or start counting.

<img src="docs/images/focus-view.jpg" alt="Large view of a motorway camera near Milan" width="100%">

### Add your own camera, or use your phone

<table>
<tr>
<td width="64%" valign="top"><img src="docs/images/add-camera.jpg" alt="Add Security Camera form"></td>
<td width="36%" valign="top"><img src="docs/images/mobile.jpg" alt="Dashboard on a phone screen"></td>
</tr>
<tr>
<td valign="top"><b>Add Camera</b> accepts RTSP, HLS, MJPEG, MP4 and snapshot addresses. No camera? In Local Mode, enter <code>test://demo</code> for a test picture.</td>
<td valign="top">The layout adapts to phones and tablets.</td>
</tr>
</table>

---

## ⚖️ Cloud or Local?

| | ☁️ Cloud | 🏠 Local |
|---|:-:|:-:|
| Public cameras | ✅ | ✅ |
| Vehicle and people counting | ✅ | ✅ |
| CSV export | ✅ | ✅ |
| Counting with the browser closed | ❌ | ✅ |
| Network scan for cameras and mobile devices | ❌ | ✅ |
| RTSP and password-protected cameras | ❌ | ✅ |
| Webcams on macOS and Linux | ❌ | ✅ |
| **Your camera wall is saved in** | Your browser | `data/cameras.json` |

---

## 🧠 How it works

```mermaid
flowchart LR
    A[📹 Camera feed] --> B[🧠 YOLOv8n<br>finds objects]
    B --> C[🔗 Tracker<br>follows each one]
    C --> D{Crosses<br>the line?}
    D -->|one way| E[⬆️ IN]
    D -->|other way| F[⬇️ OUT]
    E --> G[📊 Totals and CSV]
    F --> G
```

If the AI model is unavailable, CamGuard falls back to simple motion detection, which only sees moving objects.

<details>
<summary><b>Project files</b></summary>

| File | Purpose |
|---|---|
| `server.py` | Local Mode server and API |
| `api/index.py` | Cloud Mode API for Vercel |
| `static/` | Dashboard and in-browser counter |
| `traffic_analytics.py` | Detection, tracking and line crossing (Local Mode) |
| `analytics_storage.py` | Saved counts and CSV export |
| `camera_manager.py` | Camera streams |
| `scanner.py`, `run_scan.py` | Network discovery |
| `public_cameras.py`, `public_catalog_engine.py` | Public camera catalogue and health checks |
| `public/models/` | YOLOv8n model and ONNX Runtime Web |
| `tests/` | Automated tests |

On macOS or Linux, run the tests with `python3 -m unittest discover tests`.

</details>

---

## 🔌 REST API

<details>
<summary><b>Local Mode: cameras and discovery</b></summary>

| Method and path | What it does |
|---|---|
| `GET /api/health` | Server status |
| `GET /api/cameras` | List cameras and scan status |
| `POST /api/cameras` | Add a camera |
| `DELETE /api/cameras/{id}` | Remove a camera |
| `POST /api/cameras/{id}/toggle` | Turn on or off: `{"enabled": true}` |
| `POST /api/cameras/{id}/credentials` | Save the username and password |
| `POST /api/cameras/{id}/permission` | Grant or revoke connection permission |
| `POST /api/cameras/{id}/location` | Save location and GPS |
| `GET /api/cameras/{id}/stream` | Live MJPEG video |
| `GET /api/cameras/{id}/snapshot` | JPEG image (`?download=1` to download) |
| `POST /api/scan` | Scan the network |
| `GET /api/mobile-devices` | List detected mobile devices |
| `GET /api/public-cameras` | Search the catalogue (`q`, `region`, `country`, `live_only`, `limit`) |
| `POST /api/public-cameras/add` | Add a public camera |
| `POST /api/public-cameras/refresh` | Discover and check cameras |

</details>

<details>
<summary><b>Local Mode: counting</b></summary>

| Method and path | What it does |
|---|---|
| `GET /api/analytics/status` | Available AI engines and active counters |
| `GET /api/cameras/{id}/analytics` | Current counts |
| `POST /api/cameras/{id}/analytics/start` | Start counting |
| `POST /api/cameras/{id}/analytics/stop` | Stop counting |
| `POST /api/cameras/{id}/analytics/reset` | Clear the counts |
| `POST /api/cameras/{id}/analytics/line` | Move the counting line |
| `POST /api/cameras/{id}/analytics/save` | Save a report |
| `GET /api/analytics/reports` | List saved reports |
| `DELETE /api/analytics/reports/{id}` | Delete a report |
| `GET /api/analytics/export.csv` | Download the data as CSV |

</details>

<details>
<summary><b>Cloud Mode</b></summary>

| Method and path | What it does |
|---|---|
| `GET /api/health` | Status, with `"mode": "cloud"` |
| `GET /api/public-cameras` | Search the catalogue (`featured=1` for the starter cameras) |
| `GET /api/proxy-image?url=...` | Protected proxy for public images and video |

Network scanning returns `501`, because it only works in Local Mode.

</details>

---

## 🔒 Security and privacy

- **No password guessing.** CamGuard never tries default passwords or bypasses a login. You enter the credentials for cameras you manage.
- **Passwords stay on your computer.** They are saved in `data/cameras.json`, which Git ignores, and are never returned by the API. The file is not encrypted; on macOS and Linux only your user account can read it.
- **Private by default.** The local server accepts connections only from your own computer.
- **Counting without an AI service.** Detection runs in your browser or on your computer.
- **Protected cloud proxy.** It blocks private and internal addresses, limits file size and accepts only image and video content.

> [!IMPORTANT]
> Only scan networks and connect to cameras that you own or have permission to use, and follow your local privacy rules when counting people.

---

## 📄 License

Copyright © 2026 J. Filipe Fernandes. CamGuard NVR is free software under the [GNU Affero General Public License v3.0](LICENSE) (AGPL-3.0).

You can use, change and share it. If you distribute it, or let people use a modified version over a network, you must offer them its source code under the same license.

| Included component | License |
|---|---|
| [YOLOv8n model](https://github.com/ultralytics/ultralytics) by Ultralytics | AGPL-3.0 |
| [ONNX Runtime Web](https://github.com/microsoft/onnxruntime) by Microsoft | MIT |
| [hls.js](https://github.com/video-dev/hls.js) | Apache-2.0 |

Their license texts are in [THIRD_PARTY_NOTICES.txt](THIRD_PARTY_NOTICES.txt).

> [!NOTE]
> **Publishing your own modified version?** Change the **Source code** and license links in the footer of `static/index.html` so they point to your code.

---

## 👤 Author

**J. Filipe Fernandes** · Azores, Portugal 🇵🇹

- 🌐 Website: [jfilipefernandes.com](https://jfilipefernandes.com)
- 🐙 GitHub: [@filmfer](https://github.com/filmfer)
- 📧 Email: [filmfer@gmail.com](mailto:filmfer@gmail.com)

<div align="center">

### ☕ Enjoying CamGuard?

A coffee helps me keep improving it. A ⭐ on the repository helps too.

<a href="https://buymeacoffee.com/filmfer"><img src="https://cdn.buymeacoffee.com/buttons/v2/default-yellow.png" alt="Buy me a coffee" height="70"></a>

**[buymeacoffee.com/filmfer](https://buymeacoffee.com/filmfer)**

</div>

---

<sub>

**Credits:** the images show public feeds from Transport for London (powered by TfL Open Data), Autostrade per l'Italia and NOAA/NASA. Object detection uses [YOLOv8n by Ultralytics](https://github.com/ultralytics/ultralytics) (AGPL-3.0) with [ONNX Runtime](https://onnxruntime.ai). Video playback uses [hls.js](https://github.com/video-dev/hls.js). Each camera feed belongs to its provider.

</sub>
