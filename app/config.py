import json
import logging
import re
from pathlib import Path


def load(inventory="/config/devices.json", secrets="/run/secrets/midea-devices.json"):
    try:
        ac, = json.loads(Path(inventory).read_text("utf-8-sig"))
        if (not isinstance(ac, dict)
                or set(ac) != {"device_id", "type", "name", "ip", "port", "protocol"}
                or not isinstance(ac["device_id"], str) or not re.fullmatch(r"\d+", ac["device_id"])
                or ac["type"] != 172
                or not isinstance(ac["name"], str) or not ac["name"].strip()
                or not isinstance(ac["ip"], str) or not ac["ip"].strip()
                or not isinstance(ac["port"], int) or isinstance(ac["port"], bool)
                or not 1 <= ac["port"] <= 65535
                or ac["protocol"] != 3):
            raise ValueError
        rows = json.loads(Path(secrets).read_text("utf-8-sig"))
        if isinstance(rows, dict):
            rows = rows.get("devices", rows)
        if isinstance(rows, dict):
            rows = [rows] if "device_id" in rows else [
                {"device_id": k, **v} for k, v in rows.items() if isinstance(v, dict)
            ]
        match, = [r for r in rows if str(r.get("device_id")) == ac["device_id"]]
        for field, length in (("token", 128), ("key", 64)):
            if not re.fullmatch("[0-9a-fA-F]{%d}" % length, match[field]):
                raise ValueError
            ac[field] = match[field]
        return ac
    except Exception:
        raise RuntimeError("Check AC inventory, secret mount and credentials format") from None


def create_device(ac):
    # Suppress library diagnostics including packets and authentication errors.
    logger = logging.getLogger("midealocal")
    logger.propagate = False
    logger.addHandler(logging.NullHandler())
    from midealocal.const import ProtocolVersion
    from midealocal.devices import device_selector

    return device_selector(ac["name"], int(ac["device_id"]), ac["type"], ac["ip"],
                           ac["port"], ac["token"], ac["key"], ProtocolVersion.V3,
                           model="", subtype=0)

