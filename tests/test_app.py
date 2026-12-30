import json
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from app import main
from app.config import create_device, load
from app.store import DAY, Store

ROOT = Path(__file__).resolve().parents[1]
AC = json.loads((ROOT / "devices.example.json").read_text())[0]
UID = AC["device_id"]
BASE = "/api/devices/" + UID
HOST = "http://127.0.0.1:8080"
FAKE = dict(token="ab"*64, key="cd"*32)


class MockAC:
    def __init__(self):
        self.reads = 0
        self.writes = []
        self.ignore = False
        self.state = dict(power=True, mode=2, target_temperature=24, fan_speed=102,
                          indoor_temperature=25, outdoor_temperature=31, **FAKE)

    def register_update(self, callback):
        self.callback = callback

    async def connect(self):
        return True

    def set_refresh_interval(self, interval):
        pass

    async def open(self):
        self.running = True

    async def close(self):
        self.running = False

    async def refresh_status(self):
        assert self.running
        self.reads += 1
        self.callback(self.state)

    def set_attribute(self, name, value):
        self.writes.append((name, value))
        if not self.ignore:
            if name == "mode":
                self.state["power"] = True
            self.state[name] = value


@pytest.fixture
def client(tmp_path, monkeypatch):
    device = MockAC()
    monkeypatch.setenv("DB_PATH", str(tmp_path / "history.sqlite"))
    monkeypatch.setenv("ALLOWED_HOSTS", HOST[7:])
    monkeypatch.setattr(main, "load", lambda: dict(AC, **FAKE))
    monkeypatch.setattr(main, "create_device", lambda config: device)
    with TestClient(main.app, base_url=HOST, headers={"Origin": HOST}) as c:
        for _ in range(100):
            if c.get("/api/devices").json()[0]["online"]:
                break
            time.sleep(.01)
        assert main.app.state.worker.online
        yield c, device


def test_inventory(tmp_path):
    path = tmp_path / "fake.json"
    row = dict(device_id=int(UID), **FAKE)
    path.write_text(json.dumps([row]))
    assert create_device(load(ROOT / "devices.example.json", path)).device_id == int(UID)
    path.write_text(json.dumps([row, row]))
    with pytest.raises(RuntimeError):
        load(ROOT / "devices.example.json", path)


def test_cache_and_controls(client):
    c, d = client
    for url in ["/", "/health", "/api/devices", BASE+"/history", BASE+"/stats"]:
        r = c.get(url)
        assert r.status_code == 200
        assert all(secret not in r.text for secret in FAKE.values())
    assert d.reads == 1
    for k, v in dict(target_temperature=23.5, mode=3, fan_speed=50, power=False).items():
        r = c.post(BASE+"/control", json={k:v})
        assert r.status_code == 200 and r.json()[k] == v
        assert all(secret not in r.text for secret in FAKE.values())
    assert d.reads == 6
    d.ignore = True
    assert c.post(BASE+"/control", json={"power":True}).status_code == 502
    assert len(d.writes) == 5


def test_rejections(client):
    c, d = client
    url = BASE+"/control"
    for body in [{"power":1}, {"mode":6}, {"power_on_mode":True}, {"power_on_mode":6}, {"fan_speed":101}, {"target_temperature":16},
                 {"target_temperature":30.5}, {"power":True,"mode":1}, FAKE]:
        r = c.post(url, json=body)
        assert r.status_code == 422 and FAKE["token"] not in r.text
    for headers in [{"Origin":"http://bad"}, {"Host":"bad","Origin":"http://bad"}, {"Origin":""}]:
        assert c.post(url, headers=headers, json={"power":False}).status_code == 403
    main.app.state.worker.seen -= 100
    assert c.post(url, json={"power":False}).status_code == 503
    assert not d.writes


def test_stats(tmp_path):
    path = tmp_path / "test.sqlite"
    db = Store(path)
    midnight = 20000 * DAY - 28800
    state = dict(power=True, indoor_temperature=26)
    for offset in [-90*DAY-200, -150, -50, 150]:
        db.record(UID, midnight+offset, state)
    db.record(UID, midnight+200, dict(state, power=False))
    db.record(UID, midnight+900, state)
    db.db.close()
    db = Store(path)
    assert len(db.history(UID, 0, midnight+900)) == 4
    s = db.stats(UID, midnight-150, midnight+900, midnight+900)
    assert [d["runtime_s"] for d in s["daily"]] == [150, 200]
    assert s["avg_indoor_c"] == 26 and s["gap_s"] == 700
    db.db.close()


def test_transport_failure(client, caplog):
    c, d = client

    async def fail():
        raise OSError(FAKE["token"])

    d.refresh_status = fail
    result = c.post(BASE+"/control", json={"power":False})
    assert result.status_code == 502
    assert c.get("/api/devices").json()[0]["stale"]
    assert c.get("/health").status_code == 200
    assert FAKE["token"] not in result.text + caplog.text
    assert len(d.writes) == 1

def test_meter_api(client):
    c, device = client
    assert c.get("/api/devices").json()[0]["power_w"] is None
    device.state.update(realtime_power=420.5, current_energy_consumption=0.25,
                        total_energy_consumption=50.12)
    assert c.post(BASE+"/control", json={"power": True}).status_code == 200
    expected = dict(power_w=420.5, current_energy_kwh=0.25, total_energy_kwh=50.12)
    for reading in (c.get("/api/devices").json()[0],
                    c.get(BASE+"/history").json()[-1]["state"],
                    c.get(BASE+"/stats").json()):
        assert expected.items() <= reading.items()
    device.state.update(realtime_power=False, current_energy_consumption=-1,
                        total_energy_consumption=float("nan"))
    reading = c.post(BASE+"/control", json={"power": True}).json()
    assert all(reading[k] is None for k in expected)


def test_meter_intervals(tmp_path):
    db = Store(tmp_path / "meter.sqlite")
    start = 20000 * DAY - 28800
    db.record(UID, start-100, dict(power=True))
    assert db.history(UID, start-100, start)[0]["state"]["power_w"] is None
    for offset, value in [(-10, 3), (10, 4), (40, 4.12), (70, 0), (100, 0.03),
                          (130, None), (160, 2), (600, 5), (630, 5)]:
        db.record(UID, start+offset, dict(power=True, total_energy_kwh=value,
                                         current_energy_kwh=offset+100))
    def stats(a, b):
        return db.stats(UID, start+a, start+b, None)
    assert stats(-100, 10)["energy_kwh"] == 1
    assert stats(20, 40)["energy_kwh"] == 0.08
    assert stats(100, 600)["energy_kwh"] == 4.97
    assert stats(600, 630)["energy_kwh"] == 0
    result = stats(-100, 630)
    assert [d["energy_kwh"] for d in result["daily"]] == [0.5, 5.62]
    assert result["energy_observed_s"] == 610
    db.db.close()


def test_calendar_energy(tmp_path):
    db = Store(tmp_path / "days.sqlite")
    today = 20000 * DAY - 28800
    for age in (30, 29, 7, 6, 0):
        ts = today - age * DAY
        db.record(UID, ts, dict(power=True, total_energy_kwh=0))
        db.record(UID, ts+60, dict(power=True, total_energy_kwh=age+1))
    for days, expected in [(1, 1), (7, 8), (30, 46)]:
        result = db.stats(UID, today-(days-1)*DAY, today+120, None)
        assert result["energy_kwh"] == expected
    db.db.close()


def test_calendar_api(client):
    c, _ = client
    end = 20000 * DAY - 28800
    for days in (1, 7, 30):
        response = c.get(BASE+f"/stats?calendar=true&days={days}&to={end}")
        assert response.status_code == 200
        result = response.json()
        assert result["gap_s"] == (days-1)*DAY
        assert result["energy_kwh"] is None

def test_overnight_usage():
    db = Store(":memory:")
    midnight = DAY * 20000 - 28800
    start = midnight - 8 * 3600
    for minutes in range(-120, 361, 5):
        state = dict(power=minutes < 360)
        if minutes in (-120, 360):
            state["total_energy_kwh"] = 10 if minutes < 0 else 14
        db.record(UID, midnight + minutes * 60, state)
    result = db.stats(UID, start, start+DAY, midnight+21600, hourly=True)
    assert result["runtime_s"] == 28800
    assert result["energy_kwh"] == 4
    assert result["intervals"] == [dict(start=midnight-7200, end=midnight+21600, power=True)]
    assert [h["energy_kwh"] for h in result["hourly"]] == [None]*6 + [0.5]*8 + [None]*10
    db.db.close()


def test_meter_cache_and_gap():
    db = Store(":memory:")
    db.record(UID, 100, dict(power=True, total_energy_kwh=522.5, meter_seen=100))
    db.record(UID, 200, dict(power=True, total_energy_kwh=522.5, meter_seen=100))
    db.record(UID, 300, None)
    db.record(UID, 2200, dict(power=False, total_energy_kwh=527.63))
    result = db.stats(UID, 0, DAY, 2200, hourly=True)
    assert result["energy_kwh"] == 5.13
    assert result["energy_observed_s"] == 2100
    assert result["runtime_s"] == 200
    db.db.close()


def test_late_meter_and_expiry(tmp_path):
    worker = main.Worker(UID, MockAC(), Store(tmp_path / "late.sqlite"))
    worker.online = True
    worker.seen = int(time.time())
    worker.values["power"] = True
    worker.update(dict(total_energy_consumption=527.63, realtime_power=420))
    worker.update(dict(power=True))
    assert worker.snapshot()["power_w"] == 420
    assert worker.store.history(UID, 0, worker.meter_seen)[0]["state"]["total_energy_kwh"] == 527.63
    worker.meter_seen -= 180
    assert worker.snapshot()["power_w"] is None
    worker.store.db.close()


def test_rolling_api(client):
    c, _ = client
    result = c.get(BASE+"/stats?hours=24").json()
    assert result["end"] - result["start"] == DAY
    assert len(result["hourly"]) == 24
    assert result["energy_kwh"] is None
    for query in ["hours=23", "hours=24&calendar=true", "hours=24&days=7"]:
        assert c.get(BASE+"/stats?"+query).status_code == 422


def test_mode_after_external_shutdown(client):
    c, d = client
    url = BASE + "/control"
    d.state["power"] = False
    assert c.post(url, json={"mode": 3}).status_code == 409
    assert not d.writes
    d.ignore = True
    assert c.post(url, json={"power_on_mode": 2}).status_code == 502
    d.ignore = False
    response = c.post(url, json={"power_on_mode": 3})
    assert response.status_code == 200
    assert response.json()["power"] is True and response.json()["mode"] == 3
    assert d.writes == [("mode", 2), ("mode", 3)]


def test_clock_hour_usage_bars():
    db = Store(":memory:")
    midnight = DAY * 20000 - 28800
    start, stop = midnight - 317 * 60, midnight + 83 * 60
    for minute in range(0, 401, 5):
        db.record(UID, start + minute * 60,
                  dict(power=minute < 400, total_energy_kwh=minute / 60))
    end = midnight + 9 * 3600
    result = db.stats(UID, end-DAY, end, stop, hourly=True)
    bars = result["usage_bars"]
    assert bars[0]["start"] == start and bars[-1]["end"] == stop
    assert [b["end"] - b["start"] for b in bars] == [1020] + [3600]*6 + [1380]
    assert all(b["start"] % 3600 == 0 for b in bars[1:])
    assert sum(b["energy_kwh"] for b in bars) == pytest.approx(400/60, abs=1e-5)
    db.db.close()


def test_usage_bar_gaps_and_missing_meter():
    from app.store import usage_bars

    spans = [dict(start=100, end=200, power=True),
             dict(start=200, end=300, power=False),
             dict(start=300, end=400, power=True)]
    bars = usage_bars(spans, [(50, 350, 0.001)])
    assert [(b["start"], b["end"], b["energy_kwh"]) for b in bars] == [
        (100, 200, 0.1), (300, 400, 0.05)]
    assert bars[-1]["energy_observed_s"] == 50
    assert usage_bars(spans, [])[0]["energy_kwh"] is None
    assert usage_bars([], []) == []


def test_monthly_archive(tmp_path):
    from datetime import datetime
    from app.store import SHANGHAI

    path = tmp_path / "archive.sqlite"
    db = Store(path)
    boundary = int(datetime(2024, 3, 1, tzinfo=SHANGHAI).timestamp())
    db.record(UID, boundary-120, dict(power=True, total_energy_kwh=12, indoor_temperature=23.5))
    db.record(UID, boundary, dict(power=True))
    db.record(UID, boundary+120, dict(power=False, total_energy_kwh=13))
    feb = db.monthly(UID, "2024-02", boundary+120, boundary+120)
    assert feb["daily"] == [dict(date="2024-02-29", runtime_s=120, energy_kwh=0.5,
                                 min_indoor_c=23.5, max_indoor_c=23.5)]
    assert db.monthly(UID, None, boundary+120, boundary+120)["daily"][0]["energy_kwh"] == 0.5
    later = boundary + 100 * DAY
    db.record(UID, later, dict(power=False))
    assert db.history(UID, boundary-120, boundary+120) == []
    db.db.close()
    db = Store(path)
    assert db.monthly(UID, "2024-02", later, later)["daily"] == feb["daily"]
    db.db.close()


def test_monthly_backfill(tmp_path):
    path = tmp_path / "legacy.sqlite"
    db = Store(path)
    db.record(UID, DAY, dict(power=True))
    db.record(UID, DAY+60, dict(power=False))
    db.db.close()
    db = Store(path)
    result = db.monthly(UID, "1970-01", DAY*10, None)
    assert result["daily"] == [dict(date="1970-01-02", runtime_s=60, energy_kwh=None,
                                    min_indoor_c=None, max_indoor_c=None)]
    db.db.close()


def test_monthly_api(client):
    c, _ = client
    url = BASE + "/monthly"
    assert c.get(url).json()["month"] == c.get(url).json()["today"][:7]
    assert c.get(url+"?month=2024-02").json()["daily"] == []
    assert c.get(url+"?month=2024-13").status_code == 422


def test_daily_room_range():
    db = Store(":memory:")
    boundary = DAY * 20000 - 28800
    for offset, power, temp in [(-210, False, 35), (-150, True, 27), (-90, False, 16),
                                (-30, True, 23.5), (30, True, 24), (90, False, 30)]:
        db.record(UID, boundary+offset, dict(power=power, indoor_temperature=temp))
    days = db.stats(UID, boundary-240, boundary+120, boundary+120)["daily"]
    assert [(d["runtime_s"], d["min_indoor_c"], d["max_indoor_c"]) for d in days] == [
        (90, 23.5, 27), (90, 23.5, 24)]
    db.db.close()


def test_migrate_daily_room_range(tmp_path):
    import sqlite3

    path = tmp_path / "old.sqlite"
    db = sqlite3.connect(path)
    db.execute("""CREATE TABLE daily_usage(device_id TEXT, date TEXT, runtime_s INTEGER,
                energy_kwh REAL, PRIMARY KEY(device_id, date))""")
    db.execute("INSERT INTO daily_usage VALUES(?, '2020-01-01', 240, 0.3)", (UID,))
    db.execute("CREATE TABLE samples(device_id TEXT, ts INTEGER, state TEXT, PRIMARY KEY(device_id, ts))")
    for ts, power in [(DAY, True), (DAY+60, False)]:
        db.execute("INSERT INTO samples VALUES(?,?,?)",
                   (UID, ts, json.dumps(dict(power=power, indoor_temperature=22))))
    db.commit()
    db.close()
    for _ in range(2):
        store = Store(path)
        old = store.monthly(UID, "2020-01", int(time.time()), None)["daily"][0]
        assert old["runtime_s"] == 240 and old["energy_kwh"] == 0.3
        assert old["min_indoor_c"] is old["max_indoor_c"] is None
        day = store.monthly(UID, "1970-01", int(time.time()), None)["daily"][0]
        assert day["min_indoor_c"] == day["max_indoor_c"] == 22
        store.db.close()
