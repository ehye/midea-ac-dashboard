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
