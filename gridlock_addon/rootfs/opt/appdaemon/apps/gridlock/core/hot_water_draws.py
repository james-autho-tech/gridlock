"""Hot water draws (showers, baths) from the tank's own temperature sensor.

The tank sensor sits low enough that it reads 15-25°C after normal use while
the showers stay hot, so it can't say how much hot water is left -- but it
falls fast when someone runs hot water: a shower takes it down about 10-16°C
in 10 minutes, where standing loss is about 1°C an hour. So a fast fall,
outside a heat-up, is a draw; a draw about twice one shower's usual size is
two people back to back. GridWarm's tab lists them, so a long one stands out.

Pure functions; gridlock.py feeds the tank reading each tick.
"""


DRAW_DROP_C = 5.0          # a fall this big...
DRAW_WINDOW_MIN = 20.0     # ...within this long is someone running hot water
DRAW_GAP_MIN = 30.0        # draws closer than this count once


KEEP_DRAW_DAYS = 14
DEFAULT_SHOWER_DROP_C = 12.0   # one shower's fall on the tank reading, until learnt
MIN_DRAWS_TO_LEARN = 5


def shower_drop(events):
    """One shower's typical fall: the median draw, kept to 8-16°C so a run
    of back-to-back pairs can't make "one shower" look like two."""
    drops = sorted(e["from"] - e["to"] for e in events or [])
    if len(drops) < MIN_DRAWS_TO_LEARN:
        return DEFAULT_SHOWER_DROP_C
    return min(16.0, max(8.0, drops[len(drops) // 2]))


def showers_in(event, single):
    """How many showers one draw probably was: two people back to back show
    as one draw about twice the size."""
    return max(1, int(round((event["from"] - event["to"]) / single)))


def update_draws(draws, now_ts, temp, tank_heating):
    """Count hot water draws (showers, baths) from the tank sensor: a fall of
    DRAW_DROP_C within DRAW_WINDOW_MIN, while the unit isn't heating the tank
    (a heat-up's start stirs the tank and reads as a dip). Standing loss is
    about 1°C an hour, so it never looks like one. Each draw is logged (when,
    how far the reading fell, over how long; kept KEEP_DRAW_DAYS) and
    "count" is the showers since the tank was last heated, a draw twice the
    usual size counting as two. now_ts: seconds."""
    old = draws or {}
    events = [dict(e) for e in (old.get("events") or [])
              if now_ts - e.get("end", 0) <= KEEP_DRAW_DAYS * 86400]
    if tank_heating:
        return {"samples": [], "count": 0, "last_event": None, "events": events, "heated_at": now_ts}
    d = {"samples": list(old.get("samples") or []), "last_event": old.get("last_event"),
         "events": events, "heated_at": old.get("heated_at")}
    if temp is not None:
        d["samples"] = [s for s in d["samples"] if now_ts - s[0] <= DRAW_WINDOW_MIN * 60] + [[now_ts, temp]]
        peak_ts, peak = max(d["samples"], key=lambda s: (s[1], -s[0]))
        recent = d["last_event"] is not None and now_ts - d["last_event"] < DRAW_GAP_MIN * 60
        if peak - temp >= DRAW_DROP_C and not recent:
            d["last_event"] = now_ts
            d["samples"] = [[now_ts, temp]]
            d["events"].append({"start": peak_ts, "end": now_ts, "from": peak, "to": temp})
        elif recent and d["events"] and temp < d["events"][-1]["to"]:
            # Still falling inside the same draw: one draw, grown.
            d["last_event"] = now_ts
            d["samples"] = [[now_ts, temp]]
            d["events"][-1]["end"], d["events"][-1]["to"] = now_ts, temp
    single = shower_drop(d["events"])
    since = d["heated_at"] if d["heated_at"] is not None else float("-inf")
    d["count"] = sum(showers_in(e, single) for e in d["events"] if e["start"] >= since)
    return d


def draws_summary(draws, now_ts, days=2):
    """For the dashboard: the last `days` of draws, newest first, each as
    how far the tank reading fell, over how many minutes, and how many
    showers that probably was, against one shower's typical fall."""
    events = (draws or {}).get("events") or []
    single = shower_drop(events)
    recent = [e for e in events if now_ts - e["end"] <= days * 86400]
    out = []
    for e in reversed(recent):
        drop = e["from"] - e["to"]
        out.append({"start": e["start"], "drop_c": round(drop, 1), "minutes": round((e["end"] - e["start"]) / 60.0),
                    "from_c": e["from"], "to_c": e["to"], "showers": showers_in(e, single),
                    "vs_typical": round(drop / single, 1)})
    return {"draws": out, "typical_drop_c": round(single, 1), "learnt": len(events) >= MIN_DRAWS_TO_LEARN,
            "count_since_heated": int((draws or {}).get("count") or 0), "kept_days": KEEP_DRAW_DAYS,
            "kept": len(events)}
