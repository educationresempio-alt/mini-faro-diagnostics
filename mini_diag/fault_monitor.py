"""Time-ordered observations from standard emission fault services, per ECU and run."""
from datetime import datetime


SERVICES = {"03": "Memorizzati", "07": "Pendenti", "0A": "Permanenti"}
WATCH_KEYS = frozenset((*SERVICES, "0101"))
CONTEXT_KEYS = ("010C", "010D", "0104", "0105", "010B", "0110")
EVENT_LIMIT = 120


def new_history():
    return {"latest": {}, "events": [], "total_events": 0}


def observe(history, key, sample, readings=None, limit=EVENT_LIMIT):
    """Compare only valid observations of the same memory; retain gaps as evidence."""
    previous = history["latest"].get(key, {})
    valid = sample["quality"] == "valido"
    value = None
    if valid:
        if key == "0101":
            ready = sample["readiness"]
            value = {"mil": ready["MIL"], "stored_count": ready["DTC_memorizzati"]}
        else:
            value = sorted(set(sample["codes"]))
    last_value = previous.get("last_valid")
    current = {"utc": sample["utc"], "quality": sample["quality"], "value": value,
               "reason": sample.get("reason"), "payloads": sample.get("payloads"),
               "last_valid": value if valid else last_value,
               "last_valid_utc": sample["utc"] if valid else previous.get("last_valid_utc")}
    if valid and key == "0101":
        current["readiness"] = sample["readiness"]
    history["latest"][key] = current
    if not valid:
        if previous and previous["quality"] != "valido":
            return
        kind = "unavailable"
    elif last_value is None:
        kind = "baseline"
    elif previous["quality"] != "valido":
        kind = "recovered"
    elif value != last_value:
        kind = "change"
    else:
        return
    event = {"utc": current["utc"], "service": key, "kind": kind, "value": value,
             "previous": last_value, "previous_utc": previous.get("last_valid_utc"), "reason": current["reason"]}
    if valid and key in SERVICES and last_value is not None:
        event["added"] = sorted(set(value) - set(last_value))
        event["removed"] = sorted(set(last_value) - set(value))
    event["context"] = []
    for pid in CONTEXT_KEYS:
        reading = (readings or {}).get(pid, {})
        if reading.get("quality") != "valido" or not reading.get("signals"):
            continue
        age = (datetime.fromisoformat(sample["utc"]) - datetime.fromisoformat(reading["utc"])).total_seconds()
        if 0 <= age <= 5:
            event["context"].append({"pid": pid, "utc": reading["utc"], "age_s": round(age, 3),
                                     **reading["signals"][0]})
    history["total_events"] += 1
    history["events"].append(event)
    if limit is not None and len(history["events"]) > limit:
        del history["events"][0]
