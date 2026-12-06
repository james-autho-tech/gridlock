"""GridWarm learning by trial: try one setting a little lower, measure, keep
whatever was cheaper while the house and the tank stayed comfortable.

Why trials and not a model: the heat pump's own counters read high or low by
some fixed-ish proportion (they say COP 6-7, which no air-source unit does),
so an absolute figure can't be trusted -- but the same meter against itself,
old setting vs new setting, can. That comparison needs:

- Alternating blocks (baseline, candidate, baseline, candidate...), so a
  mild week or a busy hot-water week doesn't land on one side only.
- A weather adjustment: each block's figure is divided by what a heat pump
  would do at that block's outdoor temperature, so a cold block isn't
  scored worse for being cold.
- Long enough blocks: the counters step in whole kWh and a day is only 5-8 kWh
  of electricity. Blocks switch at noon and only the whole days in between
  are measured, so a hot water run is never split across two settings.

A trial ends early, back to the old setting, if the house or the tank gets
too cold while the candidate is on, if the setting is changed by hand, or if
trials are switched off. Every finished trial becomes a lesson: what was
tried, what it measured, what was decided.

Pure functions over plain dicts; gridlock.py feeds the ledger days (from
core/cop_report.py), applies the overlay and writes a kept setting.
"""
from datetime import datetime, timedelta

from core import cop_report as core_cop
from core import flow_control as core_flow

# Settings a trial may move: one step down at a time, never past the floor.
KNOBS = (
    {"key": "recovery_flow_cap", "label": "Recovery flow cap", "unit": "°C", "step": -2.0,
     "floor": 28.0, "metric": "heating_cop"},
    {"key": "hot_water.night_target", "label": "Hot water night target", "unit": "°C", "step": -2.0,
     "floor": 45.0, "metric": "dhw_elec"},
)
SWITCH_HOUR = 12               # blocks change at noon: between the night's tank run and the evening
MIN_HEATING_ELEC_KWH = 8.0     # a block with less heating than this says nothing about heating
MIN_DHW_ELEC_KWH = 3.0
MAX_INVALID_BLOCKS = 4         # this many unusable blocks in a row: inconclusive
RETRY_AFTER_REJECT_DAYS = 60
RETRY_AFTER_INCONCLUSIVE_DAYS = 21
RETRY_AFTER_STOP_DAYS = 60
KEEP_LESSONS = 100
REF_HEATING_FLOW = 35.0
REF_DHW_FLOW = 50.0
REF_OUTDOOR = 10.0


def knob(key):
    return next((k for k in KNOBS if k["key"] == key), None)


def get_value(settings, key):
    cur = settings
    for part in key.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    try:
        return float(cur)
    except (TypeError, ValueError):
        return None


def set_value(settings, key, value):
    """A copy of settings with the dotted key set (nested dicts copied)."""
    out = dict(settings)
    parts = key.split(".")
    cur = out
    for part in parts[:-1]:
        cur[part] = dict(cur.get(part) or {})
        cur = cur[part]
    cur[parts[-1]] = value
    return out


def empty_state():
    return {"trial": None, "lessons": [], "knobs": {}, "next_index": 0}


def clean_state(raw):
    out = empty_state()
    if isinstance(raw, dict):
        if isinstance(raw.get("trial"), dict):
            out["trial"] = raw["trial"]
        if isinstance(raw.get("lessons"), list):
            out["lessons"] = [x for x in raw["lessons"] if isinstance(x, dict)][-KEEP_LESSONS:]
        if isinstance(raw.get("knobs"), dict):
            out["knobs"] = raw["knobs"]
        if isinstance(raw.get("draws"), dict):
            out["draws"] = raw["draws"]
        try:
            out["next_index"] = int(raw.get("next_index") or 0)
        except (TypeError, ValueError):
            pass
    return out


def next_switch(after, block_days):
    """Noon, block_days calendar days after `after`'s date (aware datetime)."""
    d = after.date() + timedelta(days=max(1, int(round(block_days))))
    return after.replace(year=d.year, month=d.month, day=d.day, hour=SWITCH_HOUR,
                         minute=0, second=0, microsecond=0)


def measured_days(block_start, block_end):
    """The whole calendar days strictly between the two switch times."""
    d = block_start.date() + timedelta(days=1)
    out = []
    while d < block_end.date():
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def block_score(days, metric, cop_settings=None):
    """One block's figure, higher = better, weather adjusted.
    days: the ledger's day dicts. -> (score, valid, detail text)."""
    cfg = core_cop.clean_settings(cop_settings)
    if not days:
        return None, False, "no days measured"
    if metric == "heating_cop":
        heat = sum(d["heat"]["heating"] for d in days)
        elec = sum(core_cop._elec(d, "heating", cfg) for d in days)
        run_h = sum(d["run_h"]["heating"] for d in days)
        out = sum(d["out_h"]["heating"] for d in days) / run_h if run_h else None
        if elec < MIN_HEATING_ELEC_KWH or not heat or out is None:
            return None, False, f"too little heating to judge ({elec:.0f} kWh)"
        cop = heat / elec
        ref = core_flow.cop_estimate(REF_HEATING_FLOW, out, 0.5)
        return cop / ref, True, f"heating COP {cop:.2f} at {out:.1f}°C outside"
    if metric == "dhw_elec":
        elec = sum(core_cop._elec(d, "dhw", cfg) for d in days)
        hours = sum(d["hours"] for d in days)
        out = sum(d["out_all"] for d in days) / hours if hours else REF_OUTDOOR
        if elec < MIN_DHW_ELEC_KWH:
            return None, False, f"too little hot water heating to judge ({elec:.1f} kWh)"
        per_day = elec / len(days)
        # A cold day costs more per litre; scale to what it'd be at 10°C out.
        adj = per_day * (core_flow.cop_estimate(REF_DHW_FLOW, out, 0.5)
                         / core_flow.cop_estimate(REF_DHW_FLOW, REF_OUTDOOR, 0.5))
        return -adj, True, f"hot water {per_day:.2f} kWh/day at {out:.1f}°C outside"
    return None, False, "unknown measure"


def pairs_of(blocks):
    """(baseline score, candidate score) for each valid candidate block,
    against the latest valid baseline block before it."""
    out, base = [], None
    for b in blocks:
        if not b.get("valid"):
            continue
        if b["arm"] == "baseline":
            base = b["score"]
        elif base is not None:
            out.append((base, b["score"]))
            base = None
    return out


def gains(pairs):
    return [(c - b) / abs(b) for b, c in pairs if b]


def decide(pairs, min_gain):
    """'keep', 'reject' or 'more' after the latest pair."""
    g = gains(pairs)
    if len(g) < 2:
        return "more"
    mean = sum(g) / len(g)
    if len(g) == 2:
        if all(x > 0 for x in g) and mean >= min_gain:
            return "keep"
        if mean <= 0:
            return "reject"
        return "more"
    return "keep" if mean >= min_gain and sum(1 for x in g if x > 0) >= 2 else "reject"


DRAW_DROP_C = 5.0          # a fall this big...
DRAW_WINDOW_MIN = 20.0     # ...within this long is someone running hot water
DRAW_GAP_MIN = 30.0        # draws closer than this count once (errs towards stopping)
ENOUGH_DRAWS = 3           # after this many since the tank was heated, a low tank is fine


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


def overlay(state):
    """Settings the engine should run with on top of the user's: the
    candidate value while the candidate block is on, else nothing."""
    t = (state or {}).get("trial")
    if t and t.get("arm") == "candidate":
        return {t["key"]: t["candidate"]}
    return {}


def _fmt(v, unit):
    return f"{v:g}{unit}"


def _lesson(state, now, t, result, text, gain=None):
    entry = {"ts": now.isoformat(), "key": t["key"], "label": t["label"], "from": t["baseline"],
             "to": t["candidate"], "result": result, "text": text,
             "gain_pct": round(gain * 100.0, 1) if gain is not None else None,
             "blocks": len([b for b in t.get("blocks", []) if b.get("valid")])}
    state["lessons"] = (state["lessons"] + [entry])[-KEEP_LESSONS:]
    return entry


def _retry(state, key, today, days):
    state["knobs"].setdefault(key, {})["retry_after"] = (today + timedelta(days=days)).isoformat()


def _end(state, now, result, text, gain=None, retry_days=0):
    t = state["trial"]
    lesson = _lesson(state, now, t, result, text, gain)
    if retry_days:
        _retry(state, t["key"], now.date(), retry_days)
    state["trial"] = None
    return lesson


def _season_ok(k, recent_days):
    """A heating trial needs the heating to be doing something."""
    if k["metric"] != "heating_cop":
        return True
    return sum(d["elec"]["heating"] for d in recent_days) >= 6.0


def tick(state, now, settings, days_by_date, *, enabled, block_days=4, min_gain_pct=2.0,
         guard=None, cop_settings=None):
    """One step. now: aware local datetime. settings: the user's merged
    GridWarm settings (no overlay). days_by_date: the COP ledger's days.
    guard: None, or a reason the candidate is making the house or tank too
    cold. Returns (state, events): events are dicts {"kind", "text", ...}
    for the engine to log/notify, and "write" events carry a setting to save."""
    state = clean_state(state)
    events = []
    today = now.date()
    t = state["trial"]
    min_gain = min_gain_pct / 100.0

    if t:
        k = knob(t["key"])
        user_value = get_value(settings, t["key"])
        if not enabled:
            lesson = _end(state, now, "cancelled",
                          f"{t['label']} {_fmt(t['candidate'], t['unit'])}: trial stopped because trials were "
                          f"switched off. Staying on {_fmt(t['baseline'], t['unit'])}.")
            events.append({"kind": "cancelled", "text": lesson["text"]})
            return state, events
        if k is None or user_value is None or abs(user_value - t["baseline"]) > 0.01:
            lesson = _end(state, now, "cancelled",
                          f"{t['label']}: trial cancelled because the setting was changed by hand "
                          f"to {_fmt(user_value, t['unit']) if user_value is not None else 'blank'}. "
                          f"Your value stays.", retry_days=RETRY_AFTER_INCONCLUSIVE_DAYS)
            events.append({"kind": "cancelled", "text": lesson["text"]})
            return state, events
        if guard and t["arm"] == "candidate":
            lesson = _end(state, now, "stopped",
                          f"{t['label']} {_fmt(t['candidate'], t['unit'])}: stopped early, {guard}. "
                          f"Back to {_fmt(t['baseline'], t['unit'])}; not trying lower for "
                          f"{RETRY_AFTER_STOP_DAYS} days.", retry_days=RETRY_AFTER_STOP_DAYS)
            events.append({"kind": "stopped", "text": lesson["text"], "notify": True})
            return state, events
        try:
            block_end = datetime.fromisoformat(t["block_end"])
            block_start = datetime.fromisoformat(t["block_start"])
        except (TypeError, ValueError, KeyError):
            state["trial"] = None
            return state, events
        if now < block_end:
            return state, events
        keys = measured_days(block_start, block_end)
        days = [days_by_date[d] for d in keys if d in days_by_date]
        score, valid, detail = block_score(days, t["metric"], cop_settings)
        t.setdefault("blocks", []).append({"arm": t["arm"], "start": keys[0] if keys else None,
                                           "end": keys[-1] if keys else None, "score": score,
                                           "valid": valid, "detail": detail})
        if not valid:
            t["invalid_run"] = t.get("invalid_run", 0) + 1
            if t["invalid_run"] >= MAX_INVALID_BLOCKS:
                lesson = _end(state, now, "inconclusive",
                              f"{t['label']} {_fmt(t['baseline'], t['unit'])} vs {_fmt(t['candidate'], t['unit'])}: "
                              f"no answer, {detail}. Trying again in {RETRY_AFTER_INCONCLUSIVE_DAYS} days.",
                              retry_days=RETRY_AFTER_INCONCLUSIVE_DAYS)
                events.append({"kind": "inconclusive", "text": lesson["text"]})
                return state, events
        else:
            t["invalid_run"] = 0
        if valid and t["arm"] == "candidate":
            pairs = pairs_of(t["blocks"])
            verdict = decide(pairs, min_gain)
            g = gains(pairs)
            mean = sum(g) / len(g) if g else None
            if verdict in ("keep", "reject"):
                per_block = "; ".join(f"{b['arm']} {b['detail']}" for b in t["blocks"] if b.get("valid"))
                if verdict == "keep":
                    text = (f"{t['label']} {_fmt(t['baseline'], t['unit'])} -> {_fmt(t['candidate'], t['unit'])}: "
                            f"{abs(mean) * 100:.1f}% more efficient over {len(g)} pairs of blocks, house and tank "
                            f"stayed comfortable. Kept {_fmt(t['candidate'], t['unit'])}. ({per_block})")
                    lesson = _end(state, now, "kept", text, mean)
                    events.append({"kind": "kept", "text": text, "notify": True, "write": lesson["key"],
                                   "value": lesson["to"]})
                else:
                    how = (f"{abs(mean) * 100:.1f}% worse" if mean is not None and mean < 0
                           else f"only {mean * 100:.1f}% better, not clearly enough" if mean is not None
                           else "no clear difference")
                    text = (f"{t['label']} {_fmt(t['candidate'], t['unit'])} vs {_fmt(t['baseline'], t['unit'])}: "
                            f"{how} over {len(g)} pairs of blocks. Staying on {_fmt(t['baseline'], t['unit'])}. "
                            f"({per_block})")
                    lesson = _end(state, now, "rejected", text, mean, retry_days=RETRY_AFTER_REJECT_DAYS)
                    events.append({"kind": "rejected", "text": text, "notify": True})
                return state, events
        # Next block: an unusable block is run again on the same setting.
        if valid:
            t["arm"] = "baseline" if t["arm"] == "candidate" else "candidate"
        t["block_start"] = now.isoformat()
        t["block_end"] = next_switch(now, block_days).isoformat()
        if valid and t["arm"] == "candidate":
            events.append({"kind": "block", "text": f"{t['label']}: trying {_fmt(t['candidate'], t['unit'])} "
                                                    f"until {next_switch(now, block_days):%a %d %b} noon"})
        elif valid:
            events.append({"kind": "block", "text": f"{t['label']}: back on {_fmt(t['baseline'], t['unit'])} "
                                                    f"until {next_switch(now, block_days):%a %d %b} noon to compare"})
        return state, events

    if not enabled:
        return state, events
    recent = [days_by_date[(today - timedelta(days=i)).isoformat()] for i in range(1, 4)
              if (today - timedelta(days=i)).isoformat() in days_by_date]
    n = len(KNOBS)
    for i in range(n):
        idx = (state["next_index"] + i) % n
        k = KNOBS[idx]
        value = get_value(settings, k["key"])
        if value is None:
            continue
        candidate = round(value + k["step"], 1)
        if candidate < k["floor"]:
            continue
        retry = state["knobs"].get(k["key"], {}).get("retry_after")
        if retry and retry > today.isoformat():
            continue
        if not _season_ok(k, recent):
            continue
        state["next_index"] = (idx + 1) % n
        end = next_switch(now, block_days)
        state["trial"] = {"key": k["key"], "label": k["label"], "unit": k["unit"], "metric": k["metric"],
                          "baseline": value, "candidate": candidate, "started": now.isoformat(),
                          "arm": "baseline", "block_start": now.isoformat(), "block_end": end.isoformat(),
                          "blocks": [], "invalid_run": 0}
        events.append({"kind": "started", "notify": True,
                       "text": f"Trial: {k['label']} {_fmt(value, k['unit'])} vs {_fmt(candidate, k['unit'])}. "
                               f"Measuring {_fmt(value, k['unit'])} until {end:%a %d %b} noon, then "
                               f"{_fmt(candidate, k['unit'])}, alternating every {int(round(block_days))} days "
                               f"for 2 to 3 weeks."})
        break
    return state, events


def summary(state, now=None):
    """For the dashboard: the running trial and the lessons, newest first."""
    state = clean_state(state)
    t = state["trial"]
    trial = None
    if t:
        g = gains(pairs_of(t.get("blocks", [])))
        trial = {"label": t["label"], "unit": t["unit"], "baseline": t["baseline"], "candidate": t["candidate"],
                 "arm": t["arm"], "on": t["candidate"] if t["arm"] == "candidate" else t["baseline"],
                 "block_end": t["block_end"], "started": t["started"],
                 "blocks": [{k: b.get(k) for k in ("arm", "start", "end", "valid", "detail")}
                            for b in t.get("blocks", [])],
                 "pairs_gain_pct": [round(x * 100.0, 1) for x in g]}
    out = {"trial": trial, "lessons": list(reversed(state["lessons"]))[:30]}
    if now is not None:
        out["hot_water_draws"] = draws_summary(state.get("draws"), now.timestamp())
    return out
