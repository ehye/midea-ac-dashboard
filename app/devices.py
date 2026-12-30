import asyncio
import logging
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
    if name in ("mode", "power_on_mode"):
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
        self.meter = {}
        self.meter_seen = None
        self.meter_reply = asyncio.Event()
        device.register_update(self.update)

    def update(self, data):
        for key in FIELDS:
            value = data.get(key)
            if key in data and (value is None or
                                isinstance(value, (int, float)) and math.isfinite(value)):
                self.received[key] = value
        reading = {}
        for source, field in METER.items():
            if source in data:
                value = data[source]
                valid_meter = type(value) in (int, float) and math.isfinite(value) and value >= 0
                reading[field] = value if valid_meter else None
        if reading:
            self.meter = reading
            if any(v is not None for v in reading.values()):
                self.meter_seen = int(time.time())
                self.meter_reply.set()
                # A separate C1 reply may arrive after the status exchange.
                if self.online and not self.lock.locked() and self.meter_seen - self.seen < 60:
                    self.store.record(self.uid, self.meter_seen, self.with_meter())
        if self.received.get("power") is not None:
            self.reply.set()

    def with_meter(self):
        result = dict(self.values, meter_seen=self.meter_seen)
        if self.meter_seen and time.time() - self.meter_seen < 180:
            result.update(self.meter)
        return result

    async def poll_meter(self):
        from midealocal.devices.ac.message import MessagePowerQuery

        await asyncio.sleep(1)
        while True:
            deadline = time.monotonic() + 60
            if self.online:
                # Only send queries supported by the selected AC protocol.
                try:
                    async with self.lock:
                        query = next((q for q in self.device.build_query()
                                      if isinstance(q, MessagePowerQuery)), None)
                        if query and self.online:
                            self.meter_reply.clear()
                            self.device.build_send(query)
                    if query:
                        await asyncio.wait_for(self.meter_reply.wait(), 5)
                except TimeoutError:
                    pass
                except Exception:
                    # A meter transport failure must not stop future polls or controls.
                    logging.getLogger(__name__).warning("AC meter query failed")
            await asyncio.sleep(max(0, deadline - time.monotonic()))

    def snapshot(self):
        stale = not self.online or time.time() - self.seen >= 90
        return dict(self.with_meter(), device_id=self.uid, name="AC", online=self.online,
                    stale=stale, last_seen=self.seen)

    async def read_status(self):
        # Ignore optimistic writes. Require a new status response.
        self.reply.clear()
        self.received.clear()
        await self.device.refresh_status()
        await self.reply.wait()
        await asyncio.sleep(0.2)  # collect separate sensor replies
        self.values = {k: self.received.get(k) for k in FIELDS}
        self.seen = int(time.time())
        self.store.record(self.uid, self.seen, self.with_meter())
        self.online = True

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
                        name, value = command
                        # The AC driver powers on with every mode write.
                        if name == "mode":
                            await self.read_status()
                            if self.values["power"] is not True:
                                return "off"
                        self.device.set_attribute("mode" if name == "power_on_mode" else name, value)
                        await asyncio.sleep(0.3)
                    await self.read_status()
                    if command and command[0] in ("mode", "power_on_mode"):
                        if self.values["power"] is not True or self.values["mode"] != command[1]:
                            return "unconfirmed"
                        return "ok"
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
                        self.store.record(self.uid, max(self.seen, self.meter_seen or 0) + 1, None)
                    else:
                        self.store.record(self.uid, int(time.time()), None)
                return "unconfirmed"

    async def run(self):
        delay = 5
        meter_task = None
        try:
            while True:
                await self.exchange()
                if self.online and meter_task is None and hasattr(self.device, "build_query"):
                    meter_task = asyncio.create_task(self.poll_meter())
                await asyncio.sleep(30 if self.online else delay)
                delay = 5 if self.online else min(delay * 2, 60)
        finally:
            if meter_task:
                meter_task.cancel()
                with suppress(asyncio.CancelledError):
                    await meter_task
            await self.device.close()



