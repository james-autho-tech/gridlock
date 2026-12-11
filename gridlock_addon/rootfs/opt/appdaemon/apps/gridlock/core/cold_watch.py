"""Cold Watch: freeze and cold-house alerts. Alerts only -- nothing here
(or in the engine code that feeds it) ever changes heating, the heat pump
or the battery.

Four watches, each a small state machine over plain readings:

- pipes: one sensor in the coldest spot (a garage, a loft) below
  pipe_alert_c for pipe_alert_minutes, again below pipe_severe_c, cleared
  back above pipe_clear_c.
- house: any room below room_alert_c for room_alert_minutes (at
  outage_room_alert_c, worded as a power cut alert, while the grid is
  down), with the cooling rate over the last few hours and the hours left
  until rate_target_c at that rate.
- antifreeze: the heat pump's own frost protection logged to the logbook
  when it starts and stops; an alert only once it has run for
  antifreeze_alert_minutes.
- hp_offline: the heat pump controller unreadable for
  hp_offline_minutes while it's below hp_offline_outdoor_c outside.

Every alert can end without the sensor that raised it: if that sensor
stops reporting, the alert is replaced by one saying so ("can't tell if
it has warmed up") and ends, rather than going quiet with a stale
reading. A watch that can't see anything at all says that too.

step() is pure: state is a JSON-friendly dict the caller persists, and
it returns events for the caller to send. Each alert has a tag, so a
later message about the same thing replaces it on the phone.
"""

from datetime import datetime, timedelta

DEFAULTS = {
    "pipe_alert_c": 3.0,
    "pipe_alert_minutes": 20,
    "pipe_severe_c": 1.0,
    "pipe_clear_c": 5.0,
    "frost_forecast_c": -2.0,
    "frost_warn_time": "18:00",
    "room_alert_c": 12.0,
    "outage_room_alert_c": 14.0,
    "room_alert_minutes": 30,
    "room_clear_margin_c": 1.0,
    "rate_window_hours": 3.0,
    "rate_target_c": 10.0,
    "antifreeze_alert_minutes": 30,
    "hp_offline_minutes": 15,
    "hp_offline_outdoor_c": 2.0,
    "stale_minutes": 15,
    "blind_minutes": 60,
}

SAMPLE_EVERY_MIN = 5
MIN_RATE_SPAN_H = 1.0

TAGS = {"pipe": "gridlock_cold_pipes", "house": "gridlock_cold_house",
        "antifreeze": "gridlock_cold_antifreeze", "hp_offline": "gridlock_cold_hp_offline",
        "frost": "gridlock_cold_frost"}


def settings(raw):
    """apps.yaml's cold_watch: block over DEFAULTS; unknown keys ignored,
    bad numbers fall back to the default."""
    out = dict(DEFAULTS)
    for k, v in (raw or {}).items():
        if k not in DEFAULTS:
            continue
        if k == "frost_warn_time":
            out[k] = str(v)
            continue
        try:
            out[k] = float(v)
        except (TypeError, ValueError):
            pass
    return out


def is_outage(grid_status):
    """The Sigen enum reads on_grid / off_grid_auto / off_grid_manual; older
    versions said "On Grid" / "Off Grid (Auto)". Unreadable is not an
    outage (it's no information)."""
    if grid_status in (None, "", "unknown", "unavailable"):
        return False
    s = str(grid_status).lower().replace(" ", "_")
    return s != "on_grid"


def _t(iso):
    return datetime.fromisoformat(iso) if iso else None


def _mins(now, iso):
    return (now - _t(iso)).total_seconds() / 60.0 if iso else 0.0


def _hhmm(iso):
    return _t(iso).strftime("%H:%M")


def _c(v):
    return f"{v:.1f} C"


def _since(st, key, cond, now):
    """state[key] holds when cond became true; cleared when it isn't."""
    if cond:
        st.setdefault(key, now.isoformat())
    else:
        st.pop(key, None)
    return st.get(key)


def add_sample(samples, now, temp, window_h):
    """At most one sample per SAMPLE_EVERY_MIN, kept for window_h."""
    if temp is None:
        return samples
    if samples and _mins(now, samples[-1][0]) < SAMPLE_EVERY_MIN:
        return samples
    cutoff = now - timedelta(hours=window_h)
    kept = [s for s in samples if _t(s[0]) >= cutoff]
    kept.append([now.isoformat(), round(float(temp), 2)])
    return kept


def cooling_rate(samples):
    """Least-squares slope in C per hour (negative = cooling), or None
    with under MIN_RATE_SPAN_H of readings."""
    if len(samples) < 3:
        return None
    t0 = _t(samples[0][0])
    xs = [(_t(s[0]) - t0).total_seconds() / 3600.0 for s in samples]
    ys = [s[1] for s in samples]
    if xs[-1] - xs[0] < MIN_RATE_SPAN_H:
        return None
    mx, my = sum(xs) / len(xs), sum(ys) / len(ys)
    den = sum((x - mx) ** 2 for x in xs)
    if den <= 0:
        return None
    return sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / den


def hours_until(temp, rate, target):
    """Hours until target at rate, None if not cooling or already there."""
    if rate is None or rate >= -0.05 or temp <= target:
        return None
    return (temp - target) / -rate


def _rate_text(temp, rate, cfg):
    if rate is None:
        return "cooling rate not known yet"
    if rate >= -0.05:
        return "not falling" if rate < 0.05 else f"rising {rate:.1f} C/h"
    h = hours_until(temp, rate, cfg["rate_target_c"])
    tgt = f"{cfg['rate_target_c']:.0f} C"
    eta = (f"{tgt} in about {h:.0f} h" if h is not None and h >= 1.5
           else f"{tgt} within the hour or two" if h is not None
           else f"already below {tgt}")
    return f"falling {-rate:.1f} C/h over {cfg['rate_window_hours']:.0f} h, {eta}"


def _ev(kind, key, title, message, urgent=False):
    return {"kind": kind, "tag": TAGS.get(key, key), "title": title,
            "message": message, "urgent": urgent}


def _alert(st, key, title, message, urgent, now, **extra):
    st.setdefault("active", {})[key] = {"since": now.isoformat(), **extra}
    return [_ev("notify", key, title, message, urgent), _ev("log", key, title, message)]


def _end(st, key, title, message):
    st.get("active", {}).pop(key, None)
    return [_ev("notify", key, title, message), _ev("log", key, title, message)]


def step(state, now, r, cfg):
    """One minute's look. r: {"pipe": temp|None, "pipe_name": str,
    "rooms": {name: temp|None}, "outdoor": temp|None, "grid_status": raw
    state, "soc": pct|None, "antifreeze": {name: True/False/None},
    "hp_online": bool|None (None = no heat pump configured)}.
    Returns (state, events)."""
    st = dict(state or {})
    st.setdefault("active", {})
    st.setdefault("samples", {})
    events = []
    if r.get("pipe_name"):
        events += _pipes(st, now, r, cfg)
    if r.get("rooms"):
        events += _house(st, now, r, cfg)
    events += _antifreeze(st, now, r, cfg)
    if r.get("hp_online") is not None:
        events += _hp_offline(st, now, r, cfg)
    return st, events


def _pipes(st, now, r, cfg):
    ev = []
    name, t, out = r["pipe_name"], r.get("pipe"), r.get("outdoor")
    act = st["active"]
    missing = _since(st, "pipe_missing", t is None, now)
    if t is None:
        if "pipe" in act and _mins(now, missing) >= cfg["stale_minutes"]:
            last = act["pipe"].get("last")
            ev += _end(st, "pipe", f"{name} sensor offline",
                       f"The {name.lower()} sensor stopped reporting at {_hhmm(missing)}"
                       + (f" on {_c(last)}" if last is not None else "")
                       + ": this alert can't tell if it has warmed up. Check the "
                       f"{name.lower()} yourself.")
        elif ("pipe" not in act and "pipe_blind" not in act
              and _mins(now, missing) >= cfg["blind_minutes"]
              and (out is None or out < cfg["pipe_alert_c"])):
            st["active"]["pipe_blind"] = {"since": now.isoformat()}
            msg = (f"No reading from the {name.lower()} sensor since {_hhmm(missing)}, "
                   + (f"{_c(out)} outside" if out is not None else "outside temperature unknown")
                   + ": the pipe freeze watch is blind until it's back.")
            ev += [_ev("notify", "pipe", f"{name} sensor offline", msg),
                   _ev("log", "pipe", f"{name} sensor offline", msg)]
        return ev
    if act.pop("pipe_blind", None) is not None:
        ev.append(_ev("clear", "pipe", "", ""))
    below = _since(st, "pipe_below", t < cfg["pipe_alert_c"], now)
    outside = f" Outside {_c(out)}." if out is not None else ""
    level = act.get("pipe", {}).get("level", 0)
    if t < cfg["pipe_severe_c"] and level < 2:
        ev += _alert(st, "pipe", f"{name} at {_c(t)}: pipes could freeze",
                     f"Below {cfg['pipe_severe_c']:.0f} C.{outside} Check the {name.lower()} and "
                     "outside taps now.", True, now, level=2, last=t)
    elif below and level < 1 and _mins(now, below) >= cfg["pipe_alert_minutes"]:
        ev += _alert(st, "pipe", f"{name} at {_c(t)}: pipes at risk",
                     f"Below {cfg['pipe_alert_c']:.0f} C since {_hhmm(below)}.{outside} Check the "
                     f"{name.lower()} and outside taps.", True, now, level=1, last=t)
    elif "pipe" in act and t >= cfg["pipe_clear_c"]:
        ev += _end(st, "pipe", f"{name} back to {_c(t)}",
                   f"Above {cfg['pipe_clear_c']:.0f} C again; pipe alert over.")
    elif "pipe" in act:
        act["pipe"]["last"] = t
    return ev


def _house(st, now, r, cfg):
    ev = []
    rooms, act = r["rooms"], st["active"]
    outage = is_outage(r.get("grid_status"))
    thr = cfg["outage_room_alert_c"] if outage else cfg["room_alert_c"]
    for name, t in rooms.items():
        st["samples"][name] = add_sample(st["samples"].get(name, []), now, t, cfg["rate_window_hours"])
    for name in list(st["samples"]):
        if name not in rooms:
            st["samples"].pop(name)
    live = {n: t for n, t in rooms.items() if t is not None}
    below = st.setdefault("room_below", {})
    for n in rooms:
        if n in live and live[n] < thr:
            below.setdefault(n, now.isoformat())
        else:
            below.pop(n, None)

    blind = _since(st, "rooms_missing", not live, now)
    if not live:
        if "house" in act and _mins(now, blind) >= cfg["stale_minutes"]:
            ev += _end(st, "house", "Room sensors offline",
                       f"No room has reported since {_hhmm(blind)}: this alert can't tell if the house "
                       "has warmed up. Check it yourself.")
        elif ("house" not in act and "house_blind" not in act
              and _mins(now, blind) >= cfg["blind_minutes"]):
            act["house_blind"] = {"since": now.isoformat()}
            msg = (f"No room temperature since {_hhmm(blind)}: the cold house watch is blind "
                   "until a sensor is back.")
            ev += [_ev("notify", "house", "Room sensors offline", msg, outage),
                   _ev("log", "house", "Room sensors offline", msg)]
        return ev
    if act.pop("house_blind", None) is not None:
        ev.append(_ev("clear", "house", "", ""))

    def describe(n):
        t = live[n]
        rate = cooling_rate(st["samples"].get(n, []))
        return f"{n} {_c(t)}, {_rate_text(t, rate, cfg)}"

    cold = sorted((n for n, s in below.items() if _mins(now, s) >= cfg["room_alert_minutes"]),
                  key=lambda n: live[n])
    cur = act.get("house")
    offline = [n for n, t in rooms.items() if t is None]
    off_text = f" No reading from {', '.join(offline)}." if offline else ""
    if cold and (cur is None or (outage and not cur.get("outage"))):
        coldest = live[cold[0]]
        rooms_text = "; ".join(describe(n) for n in cold)
        if outage:
            soc = r.get("soc")
            batt = f"battery {soc:.0f}%" if soc is not None else "battery unknown"
            title = f"Power cut: house at {_c(coldest)}"
            msg = (f"Off grid ({r.get('grid_status')}), {batt}. {rooms_text}.{off_text}")
        else:
            title = f"Cold house: {cold[0]} at {_c(coldest)}"
            msg = f"Below {thr:.0f} C for {cfg['room_alert_minutes']:.0f} min. {rooms_text}.{off_text}"
        ev += _alert(st, "house", title, msg, True, now, outage=outage, rooms=cold)
        return ev
    if cur is None:
        return ev
    clear_at = thr + cfg["room_clear_margin_c"]
    watched = [n for n in cur.get("rooms", []) if n in rooms]
    lost = _since(cur, "lost", bool(watched) and all(rooms[n] is None for n in watched), now)
    if lost and _mins(now, lost) < cfg["stale_minutes"]:
        return ev
    if lost:
        ev += _end(st, "house", "Cold room sensor offline",
                   f"{', '.join(watched)} stopped reporting at {_hhmm(lost)}, so this alert can't tell if "
                   f"{'it has' if len(watched) == 1 else 'they have'} warmed up. Other rooms: "
                   + ", ".join(f"{n} {_c(t)}" for n, t in sorted(live.items(), key=lambda x: x[1]))
                   + ".")
    elif min(live.values()) >= clear_at:
        coldest_n = min(live, key=live.get)
        ev += _end(st, "house", "House warming up",
                   f"Coldest room now {coldest_n} {_c(live[coldest_n])}"
                   + (" and the grid is back" if cur.get("outage") and not outage else "") + ".")
    return ev


def _antifreeze(st, now, r, cfg):
    ev = []
    act = st["active"]
    on_since = st.setdefault("af_on", {})
    lost = st.setdefault("af_lost", {})
    out = r.get("outdoor")
    outside = f", {_c(out)} outside" if out is not None else ""
    for name, on in (r.get("antifreeze") or {}).items():
        key = f"antifreeze:{name}"
        was = on_since.get(name)
        if on is None:
            if not was:
                continue
            gone = lost.setdefault(name, now.isoformat())
            if _mins(now, gone) < cfg["stale_minutes"]:
                continue
            on_since.pop(name)
            lost.pop(name)
            if key in act:
                ev += _end(st, key, f"Heat pump {name} unknown",
                           f"On since {_hhmm(was)}, but the controller stopped reporting it at "
                           f"{_hhmm(gone)}: this alert can't tell if it has ended. Check the heat pump.")
            continue
        lost.pop(name, None)
        if on and not was:
            on_since[name] = was = now.isoformat()
            ev.append(_ev("log", "antifreeze", f"Heat pump {name} on", f"Started{outside}."))
        elif not on and was:
            on_since.pop(name)
            dur = _mins(now, was)
            ev.append(_ev("log", "antifreeze", f"Heat pump {name} off", f"Ran {dur:.0f} min."))
            if key in act:
                ev += _end(st, key, f"Heat pump {name} ended",
                           f"Ran {dur:.0f} min, from {_hhmm(was)}{outside}.")
            continue
        if on and key not in act and _mins(now, was) >= cfg["antifreeze_alert_minutes"]:
            ev += _alert(st, key, f"Heat pump {name} on for {_mins(now, was):.0f} min",
                         f"Running since {_hhmm(was)}{outside}: the water is near freezing. Check "
                         "the heat pump is running and has power.", True, now)
    return ev


def _hp_offline(st, now, r, cfg):
    ev = []
    act = st["active"]
    out = r.get("outdoor")
    went = st.get("hp_missing")
    since = _since(st, "hp_missing", r["hp_online"] is False, now)
    if r["hp_online"]:
        if "hp_offline" in act:
            ev += _end(st, "hp_offline", "Heat pump controller back",
                       f"Reporting again after {_mins(now, went):.0f} min offline.")
        return ev
    if "hp_offline" in act:
        if out is not None and out >= cfg["hp_offline_outdoor_c"] + 2:
            ev += _end(st, "hp_offline", f"Warmer outside ({_c(out)})",
                       "The heat pump controller is still not reporting, but the frost risk has passed.")
        return ev
    if _mins(now, since) >= cfg["hp_offline_minutes"] and (out is None or out < cfg["hp_offline_outdoor_c"]):
        outside = f"{_c(out)} outside" if out is not None else "outside temperature unknown"
        ev += _alert(st, "hp_offline", "Heat pump controller offline",
                     f"No reading since {_hhmm(since)}, {outside}. The unit's own frost protection "
                     "doesn't need it, but nothing can see whether it's running. Check the heat "
                     "pump and its controller.", True, now)
    return ev


def frost_warning(points, now, cfg, until_hour=9):
    """Tonight's forecast low, from now to until_hour tomorrow:
    (low, local time it's reached) if below frost_forecast_c, else None.
    points: [(aware datetime, temp)], already in local time."""
    end = (now + timedelta(days=1)).replace(hour=until_hour, minute=0, second=0, microsecond=0)
    night = [(t, v) for t, v in points if now <= t <= end]
    if not night:
        return None
    at, low = min(night, key=lambda p: p[1])
    return (low, at) if low < cfg["frost_forecast_c"] else None


def frost_message(low, at, pipe_name):
    spot = f"the {pipe_name.lower()}" if pipe_name else "anywhere unheated"
    return ("Frost tonight", f"Forecast low {_c(low)} around {at.strftime('%H:%M')}. "
            f"Check {spot} and outside taps.")
