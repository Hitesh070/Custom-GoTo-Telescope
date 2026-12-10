# Custom GoTo Mobile Web App

Professional mobile & browser control companion for the **Custom GoTo Telescope Mount** (Next.js 16 + React 19 + Tailwind CSS).

Designed for field observation with pure-red rhodopsin-preserving dark sky aesthetics, touch-optimized manual motion D-pad, live polar sky radar, curated object catalog, and motorized focus control.

---

## Features

- **Dark-Sky Night Vision UI**: Pure-red `#FF3333` and OLED-black `#000000` theme compliant with dark-adaptation astronomy standards.
- **Live Mount Telemetry**: Real-time Alt/Az, RA/Dec (J2000), slew state (`IDLE`, `SLEWING`, `TRACKING`, `PARKED`), and data rates.
- **Celestial Sky Radar**: Interactive SVG polar projection rendering horizon, altitude rings, cardinal markers, mount reticle, and target reticle.
- **Eyepiece Motion D-Pad**: Variable-rate manual slewing with Fine (0.05 deg), Medium (0.50 deg), and Coarse (3.00 deg) steps.
- **Target Catalog & GoTo**: Instant 1-tap GoTo slewing for major planets, Moon, Messier & Caldwell deep-sky targets, plus manual coordinate entry.
- **Motorized Focus Control**: Step presets (+/- 5, +/- 50 steps), numeric nudge, and position zeroing.
- **Safety Interlocks**: Prominent Emergency `STOP` button and solar keep-out warnings.
- **Built-in Virtual Simulator**: Test and explore all controls in-browser without needing the physical mount connected.

---

## Local Development

```bash
cd web
npm install
npm run dev
```

Open [http://localhost:3000](http://localhost:3000) in your browser.

---

## Deploy to Vercel (1-Click)

1. Push your repository to GitHub.
2. In the [Vercel Dashboard](https://vercel.com/new), import your `Custom-GoTo-Telescope` repository.
3. In **Root Directory**, click **Edit** and select `web`.
4. Leave framework preset as **Next.js** and click **Deploy**.
5. Your web app is live at `https://your-project.vercel.app`.

---

## Connecting to Your Physical Telescope

1. Start the desktop app or Python bridge (`python telescope_ui_qt.py`). The local Web Bridge server binds to `127.0.0.1:8080` by default (`web_server_enabled: true`).
2. Configure authentication before exposing over Wi-Fi or the internet: in `telescope_config.json`, set `"web_server_token": "<your-strong-secret>"`.
   - For direct LAN Wi-Fi control from a phone/tablet, also set `"web_server_host": "0.0.0.0"`.
   - For Vercel HTTPS deployments (recommended), keep `"web_server_host": "127.0.0.1"` and expose port `8080` via an HTTPS tunnel such as Cloudflare Tunnel (`cloudflared tunnel --url http://localhost:8080`) so browsers do not block `http://` calls as Mixed Content.
3. In the mobile web app, tap the **Settings** icon (top right).
4. Disable **Virtual Mount Simulator**.
5. Set **Telescope Bridge URL**:
   - **Localhost (Desktop browser)**: `http://localhost:8080`
   - **Same Wi-Fi (when `web_server_host` is `"0.0.0.0"`)**: `http://<YOUR_LAPTOP_LOCAL_IP>:8080`
   - **Remote / HTTPS Vercel client**: Your Cloudflare Tunnel HTTPS URL (e.g. `https://telescope.yourdomain.com`)
6. Enter your `web_server_token` in **Secret Access PIN / Bearer Token**.
7. Tap **Save Settings**. Your web app will stream live telemetry and command the physical mount via `BridgeCore`.
