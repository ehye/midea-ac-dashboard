# Midea AC Dashboard

Minimal, offline, self-hosted Docker web dashboard for monitoring and controlling a Midea air conditioner (`0xAC`) over local LAN TCP `6444` (protocol v3) using [`midea-local`](https://pypi.org/project/midea-local/).

- **Zero cloud at runtime:** No Midea account login, no Home Assistant, no MQTT broker.
- **Local stats & power metering:** Logs state changes and 5-minute snapshots to SQLite (`/data/history.sqlite`), tracking daily / 7-day / 30-day runtime, indoor temperature, and (when supported by AC hardware) real-time wattage (`W`) and energy consumption (`kWh`) in `Asia/Shanghai` (UTC+8).
- **Safe controls:** Power toggle, target temperature (`17–30 °C` in `0.5 °C` steps), mode, and fan speed with readback confirmation and same-origin protection.

## Quick Deploy on Proxmox Docker LXC

1. Prepare `/opt/meijv` on the LXC (`192.168.2.240`) with `compose.yaml`, `devices.json`, and your local `midea-devices.json`:
   ```json
   {
     "devices": [
       {
         "device_id": "212305757751568",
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
   chmod 644 devices.json
   docker compose pull
   docker compose up -d
   curl -fsS http://192.168.2.240:8080/health
   ```
3. Open `http://192.168.2.240:8080/` from a trusted LAN client.

> **Security:** This dashboard has no built-in login. Bind port `8080` to your private LAN/Tailscale IP only and restrict access via firewall. Never commit `midea-devices.json`.

## API Endpoints

- `GET /health` — Process and SQLite health check
- `GET /api/devices` — Cached AC status, meter readings, capabilities, and stale/online flags
- `POST /api/devices/{id}/control` — Single-field AC control with readback confirmation
- `GET /api/devices/{id}/history?days=7` — Recorded samples (`days=1..90` or `from`/`to` UTC epoch seconds)
- `GET /api/devices/{id}/stats?days=7` — Daily and period runtime, temperature, and energy totals (`UTC+8`)

## Local Development & Tests

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/pytest -q
node --check app/static/app.js
```

## CI/CD & Semantic Versioning

GitHub Actions (`.github/workflows/ci-release.yml`) automatically:
- **On Pull Requests to `main`:** Runs `pytest`, JS syntax check, and verifies the Docker image builds (without pushing).
- **On Merge/Push to `main`:** Runs tests, bumps Semantic Versioning (`vX.Y.Z`) from Conventional Commits (`feat:` -> minor, `BREAKING CHANGE` / `!:` -> major, otherwise patch), creates a GitHub Release, and publishes `ghcr.io/ehye/midea-ac-dashboard` (`latest`, `X.Y.Z`, `X.Y`).

## License

[MIT](LICENSE)
