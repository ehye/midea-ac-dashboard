import asyncio
import math
import time
from contextlib import suppress

METER = {
    "realtime_power": "power_w",
    "current_energy_consumption": "current_energy_kwh",
    "total_energy_consumption": "total_energy_kwh",
}
FIELDS = ("power", "mode", "target_temperature", "indoor_temperature",
          "outdoor_temperature", "fan_speed", "eco_mode", "aux_heating", "error_code") + tuple(METER.values())


def valid(name, value):
    if name == "power":
        return type(value) is bool
    if name == "target_temperature":
        return type(value) in (int, float) and 17 <= value <= 30 and value * 2 % 1 == 0
    if name == "mode":
        return type(value) is int and 1 <= value <= 5
    return name == "fan_speed" and type(value) is int and (1 <= value <= 100 or value == 102)


class Worker:
    def __init__(self, uid, device, store):
        self.uid, self.device, self.store = uid, device, store
        self.lock = asyncio.Lock()
        self.reply = asyncio.Event()
        self.values = dict.fromkeys(FIELDS)
        self.seen = None
        self.online = False
        self.received = {}
        device.register_update(self.update)

    def update(self, data):
        for key in FIELDS:
            value = data.get(key)
            if key in data and (value is None or
                                isinstance(value, (int, float)) and math.isfinite(value)):
                self.received[key] = value
        # Standard AC refresh includes MessagePowerQuery (C1 group 0x44).
        for source, field in METER.items():
            if source in data:
                value = data[source]
                valid_meter = type(value) in (int, float) and math.isfinite(value) and value >= 0
                self.received[field] = value if valid_meter else None
        if self.received.get("power") is not None:
            self.reply.set()

    def snapshot(self):
        stale = not self.online or time.time() - self.seen >= 90
        return dict(self.values, device_id=self.uid, name="AC", online=self.online,
                    stale=stale, last_seen=self.seen)

    async def exchange(self, command=None):
        async with self.lock:
            if command and self.snapshot()["stale"]:
                return "stale"
            try:
                async with asyncio.timeout(10):
                    if not self.online:
                        if not await self.device.connect():
                            raise ConnectionError
                        # Start reader supervision and enable update callbacks.
                        self.device.set_refresh_interval(300)
                        await self.device.open()
                    if command:
                        self.device.set_attribute(*command)
                        await asyncio.sleep(0.3)
                    # Ignore optimistic writes. Require a new status response.
                    self.reply.clear()
                    self.received.clear()
                    await self.device.refresh_status()
                    await self.reply.wait()
                    await asyncio.sleep(0.2)  # collect separate sensor replies
                    self.values = {k: self.received.get(k) for k in FIELDS}
                    self.seen = int(time.time())
                    self.store.record(self.uid, self.seen, self.values)
                    self.online = True
                    if command and self.values[command[0]] != command[1]:
                        return "unconfirmed"
                    return "ok"
            except Exception:
                was_online = self.online
                self.online = False
                with suppress(Exception):
                    await self.device.close()
                with suppress(Exception):
                    if was_online:
                        self.store.record(self.uid, self.seen + 1, None)
                    else:
                        self.store.record(self.uid, int(time.time()), None)
                return "unconfirmed"

    async def run(self):
        delay = 5
        try:
            while True:
                await self.exchange()
                await asyncio.sleep(30 if self.online else delay)
                delay = 5 if self.online else min(delay * 2, 60)
        finally:
            await self.device.close()



