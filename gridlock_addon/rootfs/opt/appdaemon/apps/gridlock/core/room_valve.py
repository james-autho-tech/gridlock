"""One room held at its own temperature by its radiator valve.

The valve regulates by the sensor in its own head, which sits beside the
radiator and reads differently from the room. So its setting is shifted by
however much the two differ, and the valve then holds the ROOM at the target.

It only ever moves the valve: a cold room never starts the heat pump, it waits
for the next run. The shift is limited, so if the room sensor sticks the valve
still shuts by its own reading (the stop that doesn't need the room sensor).
"""

SHIFT_MIN_C = -2.0
SHIFT_MAX_C = 5.0
SENSOR_STALE_HOURS = 2.0
TARGET_MIN_C = 5.0
TARGET_MAX_C = 30.0
DEFAULT_TARGET_C = 16.0
# Valves take half degrees. Rewritten only once the wanted setting is clearly
# nearer another half, so a reading on the edge doesn't wear its battery.
REWRITE_C = 0.35
AT_TARGET_C = 0.2


def clean_rooms(raw):
    """Saved rows -> valid rooms: a name, a climate.* valve (each used once),
    and optionally the room's sensor and the thermostat that sets the target."""
    def entity(value, domains):
        value = value.strip() if isinstance(value, str) else ""
        return value if value.split(".")[0] in domains and "." in value else None

    out, seen = [], set()
    for item in raw if isinstance(raw, list) else []:
        if not isinstance(item, dict):
            continue
        valve = entity(item.get("valve"), ("climate",))
        if not valve or valve in seen:
            continue
        seen.add(valve)
        try:
            target = min(TARGET_MAX_C, max(TARGET_MIN_C, float(item.get("target"))))
        except (TypeError, ValueError):
            target = DEFAULT_TARGET_C
        if target != target:
            target = DEFAULT_TARGET_C
        target_entity = entity(item.get("target_entity"), ("climate",))
        out.append({"name": str(item.get("name") or "").strip()[:60] or "Room",
                    "valve": valve, "sensor": entity(item.get("sensor"), ("climate", "sensor")),
                    # The valve can't take its target from its own setting.
                    "target_entity": target_entity if target_entity != valve else None,
                    "target": target})
    return out


def valve_setting(target, room, near):
    """What to set the valve to, before rounding. room None (no sensor, or it
    went quiet): the target itself, held by the valve's own sensor."""
    shift = 0.0
    if room is not None and near is not None:
        shift = min(SHIFT_MAX_C, max(SHIFT_MIN_C, near - room))
    return min(TARGET_MAX_C, max(TARGET_MIN_C, target + shift))


def new_setting(want, current):
    """The half degree to write, or None to leave the valve alone."""
    if current is not None and abs(want - current) < REWRITE_C:
        return None
    rounded = round(want * 2) / 2
    return None if current is not None and abs(rounded - current) < 0.05 else rounded


def describe(target, room, near, setting, heating, valve_state, has_sensor):
    """What the radiator is doing, in a few words. The valve doesn't report how
    open it is, so this is what its setting tells it to do."""
    if valve_state in (None, "unavailable", "unknown"):
        return "Valve not answering"
    if valve_state == "off":
        return "Valve is switched off"
    if room is None and has_sensor:
        return "No room reading, the valve is using its own sensor"
    temp = room if room is not None else near
    if temp is None:
        return "No temperature reading"
    if temp > target + AT_TARGET_C:
        return "Radiator shut, room is warmer than target"
    if temp >= target - AT_TARGET_C:
        return "At target"
    if near is not None and setting is not None and near >= setting + 0.5:
        return "Radiator shut by the valve's own sensor, room is below target"
    return "Radiator open, warming the room" if heating else "Radiator open, waiting for the next heat pump run"
