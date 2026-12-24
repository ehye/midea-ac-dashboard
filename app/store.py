import json
import os
import sqlite3
from datetime import datetime, timedelta, timezone

from .devices import METER

DAY = 86400
MAX_GAP = 360


def midnight(ts):
    return ts - (ts + 28800) % DAY


SHANGHAI = timezone(timedelta(hours=8), "Asia/Shanghai")


class Store:
    def __init__(self, path=None):
        self.db = sqlite3.connect(path or os.getenv("DB_PATH", "/data/history.sqlite"))
        self.db.execute("""CREATE TABLE IF NOT EXISTS samples(
            device_id TEXT, ts INTEGER, state TEXT, PRIMARY KEY(device_id, ts))""")

    def record(self, uid, ts, state):
        # Null state marks loss of contact. End powered intervals at last observation.
        data = json.dumps(state, sort_keys=True, allow_nan=False)
        with self.db:
            self.db.execute("DELETE FROM samples WHERE ts < ?", (ts - 90 * DAY,))
            prev = self.db.execute(
                "SELECT ts,state FROM samples WHERE device_id=? ORDER BY ts DESC LIMIT 1",
                (uid,)).fetchone()
            if not prev or prev[1] != data or ts - prev[0] >= 300:
                self.db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?)", (uid, ts, data))

    def history(self, uid, start, end):
        rows = self.db.execute(
            "SELECT ts,state FROM samples WHERE device_id=? AND ts BETWEEN ? AND ? ORDER BY ts",
            (uid, start, end))
        # Existing SQLite JSON rows predate metering. Upgrade on read only.
        result = []
        for ts, data in rows:
            state = json.loads(data)
            if state is not None:
                for field in METER.values():
                    state.setdefault(field, None)
            result.append(dict(ts=ts, state=state))
        return result

    def stats(self, uid, start, end, seen):
        rows = self.history(uid, start - MAX_GAP, end)
        totals = {}
        for i, row in enumerate(rows):
            state = row["state"]
            if not state:
                continue
            ts = row["ts"]
            until = rows[i+1]["ts"] if i+1 < len(rows) else min(end, seen or ts)
            if until - ts > MAX_GAP:
                continue
            t = max(start, ts)
            while t < until:
                date = datetime.fromtimestamp(t, SHANGHAI).date().isoformat()
                day = totals.setdefault(date, dict(date=date, runtime_s=0, observed_s=0,
                                                    degree_s=0, temperature_s=0,
                                                    energy_kwh=None, energy_observed_s=0))
                stop = min(until, midnight(t) + DAY)
                # Never prorate a counter delta across a day or range boundary.
                if i+1 < len(rows) and t == ts and stop == until:
                    following = rows[i+1]["state"] or {}
                    before = state.get("total_energy_kwh")
                    after = following.get("total_energy_kwh")
                    if before is not None and after is not None and after >= before:
                        day["energy_kwh"] = round((day["energy_kwh"] or 0) + (after - before), 2)
                        day["energy_observed_s"] += until - ts
                if state.get("power") is None:
                    t = stop
                    continue
                seconds = stop - t
                day["observed_s"] += seconds
                if state["power"]:
                    day["runtime_s"] += seconds
                temp = state.get("indoor_temperature")
                if temp is not None:
                    day["degree_s"] += temp * seconds
                    day["temperature_s"] += seconds
                t = stop
        daily = list(totals.values())
        result = {k: sum(d[k] for d in daily) for k in
                  ("runtime_s", "observed_s", "degree_s", "temperature_s", "energy_observed_s")}
        readings = [d["energy_kwh"] for d in daily if d["energy_kwh"] is not None]
        result["energy_kwh"] = round(sum(readings), 2) if readings else None
        latest = rows[-1]["state"] if rows and rows[-1]["ts"] >= start else None
        result.update({key: (latest or {}).get(key) for key in METER.values()})
        for item in [result, *daily]:
            duration = item.pop("temperature_s")
            degrees = item.pop("degree_s")
            item["avg_indoor_c"] = round(degrees / duration, 1) if duration else None
        return dict(result, daily=daily, gap_s=end-start-result["observed_s"])

