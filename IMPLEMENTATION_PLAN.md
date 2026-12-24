# Offline Midea AC dashboard

Single AC 212305757751568 (0xAC), 192.168.2.126 TCP 6444 v3. Proxmox Docker LXC 192.168.2.240, Asia/Shanghai (UTC+8). One FastAPI process, local TCP only, no discovery or cloud. Unknown model uses empty model and subtype 0.

Inventory joins one credential record by device_id. Accepted secret formats include a list, devices wrapper, ID map or single record with token (128 hex) and key (64 hex). No credentials in image. Use only on trusted LAN. Anyone with network access can control the AC. Restrict port 8080 at the Proxmox firewall, disable public forwarding and block container WAN access after build.

## Deploy from Windows PowerShell

Assumes root SSH access to LXC, Docker Compose v2, curl, and standard rootful Docker without user namespace remapping. Verify SSH fingerprint first. This copies credentials over SSH into a private directory. Existing deployment files at this path will be updated.

```powershell
Set-Location "D:\meijv"
ssh root@192.168.2.240 'install -d -m 700 /opt/meijv /opt/meijv/app /opt/meijv/app/static'
scp .dockerignore Dockerfile requirements.txt compose.yaml devices.json midea-devices.json root@192.168.2.240:/opt/meijv/
scp app/__init__.py app/config.py app/devices.py app/main.py app/store.py root@192.168.2.240:/opt/meijv/app/
scp app/static/index.html app/static/app.js app/static/style.css root@192.168.2.240:/opt/meijv/app/static/
ssh root@192.168.2.240 'cd /opt/meijv && chown root:10001 midea-devices.json && chmod 640 midea-devices.json && chmod 644 devices.json app/*.py app/static/* && docker compose config --quiet && docker compose up -d --build && curl --retry 10 --retry-connrefused --retry-delay 2 -fsS http://192.168.2.240:8080/health'
```

Open http://192.168.2.240:8080/ and compare readings with AC. Health checks process and SQLite only. Verify one reversible change and restore it. Mode changes power on the AC. For additional hostnames set ALLOWED_HOSTS to comma-separated host:port entries. POST requires matching Origin.

## Behavior

- Poll every 30 seconds. Disable controls after failed refresh or 90 seconds without fresh data. Retry connection with backoff. Confirm each write against incoming AC status within 10 seconds of dispatch. Never retry a write.
- Send one JSON field. Power is boolean, target_temperature 17–30 °C in 0.5 °C increments, mode 1–5 (auto, cool, dry, heat, fan only), fan_speed 1–100 or 102 for auto.
- SQLite samples in /data/history.sqlite use UTC epoch seconds. Save changes and five-minute snapshots for 90 days. Null state marks offline. Estimate powered time and time-weighted indoor temperature, skipping gaps over six minutes. Split daily at Shanghai midnight. History and stats accept days=1..90 or from/to epoch seconds.
- Run tests with Python 3.12+ using `python -m pip install -r requirements.txt` then `python -m pytest -q`. Tests use synthetic credentials and no appliance connection.

## Files

- .gitignore, .dockerignore protect local data.
- requirements.txt, Dockerfile, compose.yaml package service.
- devices.json, app/config.py define AC and load credentials.
- app/__init__.py, app/main.py, app/devices.py, app/store.py implement service.
- app/static/index.html, app/static/style.css, app/static/app.js serve UI.
- tests/test_app.py verifies mocked API and persistence.
