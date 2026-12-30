import json
import os
import sqlite3
import time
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

        self.db.execute("""CREATE TABLE IF NOT EXISTS daily_usage(
            device_id TEXT, date TEXT, runtime_s INTEGER, energy_kwh REAL,
            PRIMARY KEY(device_id, date))""")
        self.meter_day = {}
        with self.db:
            columns = {row[1] for row in self.db.execute("PRAGMA table_info(daily_usage)")}
            for field in ("min_indoor_c", "max_indoor_c"):
                if field not in columns:
                    self.db.execute(f"ALTER TABLE daily_usage ADD COLUMN {field} REAL")
            for uid, in self.db.execute("SELECT DISTINCT device_id FROM samples").fetchall():
                self.archive(uid, int(time.time()))

    def archive(self, uid, now, since=None):
        # Reconcile delayed meter deltas before pruning. Never replace an
        # archived first day with just its remaining tail.
        first, last = self.db.execute(
            "SELECT MIN(ts), MAX(ts) FROM samples WHERE device_id=?", (uid,)).fetchone()
        if first is None or first >= midnight(now):
            return
        start = midnight(max(first, since or first))
        end = min(now, last + 1)
        today = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
        for d in self.stats(uid, start, end, last)["daily"]:
            if d["date"] >= today:
                continue
            partial = d["date"] == datetime.fromtimestamp(first, SHANGHAI).date().isoformat()
            if partial and first > start and first < midnight(now)-89*DAY and self.db.execute(
                    "SELECT 1 FROM daily_usage WHERE device_id=? AND date=?",
                    (uid, d["date"])).fetchone():
                continue
            self.db.execute("""INSERT OR REPLACE INTO daily_usage
                (device_id,date,runtime_s,energy_kwh,min_indoor_c,max_indoor_c)
                VALUES(?,?,?,?,?,?)""", (uid, d["date"], d["runtime_s"], d["energy_kwh"],
                                         d["min_indoor_c"], d["max_indoor_c"]))

    def monthly(self, uid, month, now, seen):
        today = datetime.fromtimestamp(now, SHANGHAI).date().isoformat()
        month = month or today[:7]
        first = self.db.execute("SELECT MIN(date) FROM daily_usage WHERE device_id=?",
                                (uid,)).fetchone()[0]
        daily = [dict(date=date, runtime_s=runtime, energy_kwh=kwh,
                      min_indoor_c=low, max_indoor_c=high)
                 for date, runtime, kwh, low, high in self.db.execute(
                     "SELECT date,runtime_s,energy_kwh,min_indoor_c,max_indoor_c FROM daily_usage "
                     "WHERE device_id=? AND date BETWEEN ? AND ? ORDER BY date",
                     (uid, month+"-01", month+"-31"))]
        if month == today[:7]:
            daily.extend(self.stats(uid, midnight(now), now, seen)["daily"])
        return dict(month=month, today=today, earliest=(first or today)[:7], daily=daily)

    def record(self, uid, ts, state):
        # Null state marks loss of contact. End powered intervals at last observation.
        data = json.dumps(state, sort_keys=True, allow_nan=False)
        with self.db:
            prev = self.db.execute(
                "SELECT ts,state FROM samples WHERE device_id=? ORDER BY ts DESC LIMIT 1",
                (uid,)).fetchone()
            new_day = prev and midnight(prev[0]) < midnight(ts)
            if not prev or new_day or prev[1] != data or ts - prev[0] >= 300:
                self.db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?)", (uid, ts, data))

            # Revisit yesterday when the first fresh counter arrives after midnight.
            meter = (state or {}).get("total_energy_kwh")
            fresh = meter is not None and ((state or {}).get("meter_seen") or ts) >= midnight(ts)
            if new_day:
                self.archive(uid, ts, prev[0])
            elif fresh and self.meter_day.get(uid) != midnight(ts):
                self.archive(uid, ts, midnight(ts) - DAY)
            if fresh:
                self.meter_day[uid] = midnight(ts)
            self.db.execute("DELETE FROM samples WHERE device_id=? AND ts < ?", (uid, ts - 90 * DAY))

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

    def stats(self, uid, start, end, seen, hourly=False):
        # Include a preceding counter for partial first hours on sparse devices.
        rows = self.history(uid, max(0, start - DAY), end)
        days = {}
        hours = [dict(start=start + i * 3600, runtime_s=0, observed_s=0,
                      energy_kwh=None, energy_observed_s=0) for i in range(24)] if hourly else []
        intervals = []
        meter_spans = []

        def segments(left, right):
            t = max(start, left)
            while t < min(right, end):
                date = datetime.fromtimestamp(t, SHANGHAI).date().isoformat()
                day = days.setdefault(date, dict(date=date, runtime_s=0, observed_s=0,
                                                 min_indoor_c=None, max_indoor_c=None,
                                                 degree_s=0, temperature_s=0,
                                                 energy_kwh=None, energy_observed_s=0))
                stop = min(right, end, midnight(t) + DAY)
                targets = [day]
                if hourly:
                    hour = hours[(t - start) // 3600]
                    targets.append(hour)
                    stop = min(stop, hour["start"] + 3600)
                yield targets, stop - t
                t = stop

        previous = None
        for i, row in enumerate(rows):
            state = row["state"] or {}
            ts = row["ts"]
            value = state.get("total_energy_kwh")
            stamp = state.get("meter_seen") or ts
            if value is not None and (previous is None or stamp > previous[0]):
                if previous and value >= previous[1]:
                    before, counter = previous
                    if hourly:
                        meter_spans.append((before, stamp, (value - counter) / (stamp - before)))
                    for targets, seconds in segments(before, stamp):
                        delta = (value - counter) * seconds / (stamp - before)
                        for item in targets:
                            item["energy_kwh"] = (item["energy_kwh"] or 0) + delta
                            item["energy_observed_s"] += seconds
                previous = stamp, value

            until = rows[i+1]["ts"] if i+1 < len(rows) else min(end, seen or ts)
            power = state.get("power")
            if power is None or until - ts > MAX_GAP or until <= max(start, ts):
                continue
            if hourly:
                left = max(start, ts)
                if intervals and intervals[-1]["end"] == left and intervals[-1]["power"] == power:
                    intervals[-1]["end"] = until
                else:
                    intervals.append(dict(start=left, end=until, power=power))
            for targets, seconds in segments(ts, until):
                for item in targets:
                    item["observed_s"] += seconds
                    if power:
                        item["runtime_s"] += seconds
                temp = state.get("indoor_temperature")
                if temp is not None:
                    if power:
                        day = targets[0]
                        if day["min_indoor_c"] is None or temp < day["min_indoor_c"]:
                            day["min_indoor_c"] = temp
                        if day["max_indoor_c"] is None or temp > day["max_indoor_c"]:
                            day["max_indoor_c"] = temp
                    targets[0]["degree_s"] += temp * seconds
                    targets[0]["temperature_s"] += seconds

        daily = [days[key] for key in sorted(days)]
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
        for item in daily + hours:
            if item["energy_kwh"] is not None:
                item["energy_kwh"] = round(item["energy_kwh"], 5 if "start" in item else 2)
        if hourly:
            result.update(start=start, end=end, hourly=hours, intervals=intervals,
                          usage_bars=usage_bars(intervals, meter_spans))
        return dict(result, daily=daily, gap_s=end-start-result["observed_s"])


def usage_bars(intervals, meter_spans):
    """Split observed runs at UTC+8 clock hours, retaining the meter interpolation rate."""
    bars = []
    index = 0
    for interval in intervals:
        if not interval["power"]:
            continue
        left = interval["start"]
        while left < interval["end"]:
            right = min(interval["end"], left - left % 3600 + 3600)
            covered = 0
            energy = 0
            while index < len(meter_spans):
                start, end, rate = meter_spans[index]
                if start >= right:
                    break
                seconds = max(0, min(end, right) - max(start, left))
                covered += seconds
                energy += seconds * rate
                if end > right:
                    break
                index += 1
            bars.append(dict(start=left, end=right, energy_observed_s=covered,
                             energy_kwh=round(energy, 5) if covered else None))
            left = right
    return bars
