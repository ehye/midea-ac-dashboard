# Midea AC Dashboard

Minimal, offline, self-hosted Docker web dashboard for monitoring and controlling a Midea air conditioner (`0xAC`) over local LAN TCP `6444` (protocol v3) using [`midea-local`](https://pypi.org/project/midea-local/).

- **Zero cloud at runtime:** No Midea account login, no Home Assistant, no MQTT broker.
- **Local stats & power metering:** Logs state changes and 5-minute snapshots to SQLite (`/data/history.sqlite`), tracking rolling 24-hour / 7-day / 30-day runtime, indoor temperature, and (when supported by AC hardware) real-time wattage (`W`) and energy consumption (`kWh`) in `Asia/Shanghai` (UTC+8).
- **Safe controls:** Power toggle, target temperature (`17–30 °C` in `0.5 °C` steps), mode, and fan speed with readback confirmation and same-origin protection.

## Quick Deploy on Proxmox Docker LXC

1. Prepare `/opt/meijv` on the LXC (`<your-host-ip>`) with:
   - `compose.yaml`
   - `.env` (copied from `.env.example`, setting `BIND_HOST` and `ALLOWED_HOSTS`)
   - `devices.json` (copied from `devices.example.json`, with your AC's `device_id` and LAN `ip`)
   - `midea-devices.json` (your local V3 credentials):
   ```json
   {
     "devices": [
       {
         "device_id": "<your-device-id>",
         "token": "<128-hex-char-v3-token>",
         "key": "<64-hex-char-v3-key>"
       }
     ]
   }
   ```
2. Set permissions and start using the prebuilt GHCR image:
   ```bash
   cd /opt/meijv
   chown root:10001 midea-devices.json
   chmod 640 midea-devices.json
   chmod 644 devices.json .env compose.yaml
   docker compose pull
   docker compose up -d
   curl -fsS http://<your-host-ip>:8080/health
   ```
3. Open `http://<your-host-ip>:8080/` from a trusted LAN client.

> **Security:** This dashboard has no built-in login. Bind port `8080` to your private LAN/Tailscale IP only and restrict access via firewall. Never commit `midea-devices.json`, `devices.json`, or `.env`.

## API Endpoints

- `GET /health` — Process and SQLite health check
- `GET /api/devices` — Cached AC status, meter readings, capabilities, and stale/online flags
- `POST /api/devices/{id}/control` — Single-field AC control with readback confirmation. Mode changes require power on (409 if off). While off, the dashboard keeps a mode selection until reload or power-on. Pressing Power sends `power_on_mode` (1?5) to start in that mode.
- `GET /api/devices/{id}/history?days=7` — Recorded samples (`days=1..90` or `from`/`to` UTC epoch seconds)
- `GET /api/devices/{id}/stats?days=7` — Daily and period runtime, temperature, and energy totals (`UTC+8`)

- `GET /api/devices/{id}/stats?hours=24` — Rolling 24 hours with hourly buckets and observed power intervals (Unix seconds). Use this parameter alone.

- `GET /api/devices/{id}/monthly?month=YYYY-MM` ? Daily runtime and kWh for a UTC+8 month. Defaults to this month.

### Monthly usage

Select a date to see runtime and the lowest and highest room temperatures recorded while the AC was on. Select it again to collapse. Missing temperatures appear as dashes. Older summaries gain temperature ranges only where raw readings remain.

Use the arrows or month picker to browse Sunday-first calendars. Active days show estimated kWh, or a dash when meter readings are missing. Inactive dates show only the day number. The dashboard keeps daily summaries indefinitely and raw readings for 90 days. Existing readings are imported automatically. Previously deleted history cannot be recovered.

### Reading the usage chart

The dashboard requests meter data separately every minute. Live watts expire after three minutes. The chart refreshes every minute and keeps overnight runs together. Select an hour for details. A blank timeline segment means unknown status. A × means no energy reading.

Energy comes from differences between cumulative readings, including across disconnects. Each difference is spread uniformly across elapsed time to estimate hourly and daily shares. Counter decreases start a new baseline. The first hour can use a preceding reading up to 24 hours before the window. Time after the latest meter reading stays uncovered. Runtime counts only observed powered intervals up to six minutes apart. Existing SQLite history works without migration.

## Local Development & Tests

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m pytest -q
node --check app/static/app.js
```

## License

[MIT](LICENSE)
