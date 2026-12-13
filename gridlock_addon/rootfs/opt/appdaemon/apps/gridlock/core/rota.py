"""Rota Watch: getting the house ready for UK rolling power cuts.

In a national shortage the grid can be ordered to cut lettered blocks
(A to U) in turns, usually about 3 hours at a time. Unlike a storm the
grid comes back between blocks, so Rota Watch never stands down because
the battery "already covers it": it tops back up to full every time the
grid is on, so the battery is full before every block.

Everything here is pure (no Home Assistant access) so it can be tested
on its own; gridlock.py reads the entities and applies the result.
"""
from datetime import datetime, timedelta, timezone

# What turns Rota Watch on by default: the home-security Readiness package's
# national signals. "fail" only: readiness_uk_power reads "warn" for plain
# supply warnings (gas deficit, tight margins), which must not trigger.
DEFAULT_TRIGGERS = (
    {"entity": "sensor.readiness_uk_power", "states": ["fail"]},
    {"entity": "sensor.readiness_national_grid", "states": ["fail"]},
)
MANUAL_ENTITY = "input_boolean.gridlock_rota_watch"
NEXT_BLOCK_ENTITY = "input_datetime.gridlock_rota_next_block"
BLOCK_LETTER_ENTITY = "input_text.readiness_rota_block"

DEFAULT_BLOCK_HOURS = 3.5
# Pre-heat runs in the 60 to 90 minutes before a block: long enough for
# the tank and a short house boost, short enough that the heat is still
# there when the block starts.
PREHEAT_MIN_LEAD_MIN = 60.0
PREHEAT_MAX_LEAD_MIN = 90.0
# The house boost's share of the lead time, after the tank's estimate.
SPACE_BOOST_MIN = 30.0
# Phone heads-up this long before a known block.
NOTICE_MIN = 30.0
# A block whose start has passed with the grid still on (cancelled, or
# the published time was wrong): heating resumes after this long rather
# than idling the whole block on a live grid.
NO_CUT_GRACE_MIN = 15.0

LABEL_CHARGING = "Rota Watch - Charging"
LABEL_HOLDING = "Rota Watch - Holding"
LABEL_OFF_GRID = "Rota Watch - Holding (Off-Grid)"

# Pre-heat states published on sensor.gridlock_rota_status.
PREHEAT_OFF = "off"                 # rota_preheat switched off
PREHEAT_NO_BLOCK = "no block time"  # Rota Watch on, no block start known
PREHEAT_WAITING = "waiting"
PREHEAT_HEATING = "heating"
PREHEAT_DONE = "done"
PREHEAT_IDLING = "idling for block"


def clean_triggers(raw):
    """apps.yaml's rota_watch_entity: one entity, a list of entities, or a
    list of {entity, states} dicts. Missing or empty means the defaults.
    Returns [(entity_id, [lowercased trigger states])]."""
    if raw is None or raw == "" or raw == []:
        raw = list(DEFAULT_TRIGGERS)
    items = raw if isinstance(raw, (list, tuple)) else [raw]
    out = []
    for item in items:
        if isinstance(item, dict):
            ent = item.get("entity")
            states = item.get("states") or ["fail"]
        else:
            ent, states = item, ["fail"]
        if not ent:
            continue
        if isinstance(states, str):
            states = [states]
        out.append((str(ent), [str(s).lower() for s in states]))
    return out


def trigger_reason(sources, read, manual_on=False):
    """Why Rota Watch is active, or None.

    read(entity_id) returns (state, attributes) or None when the entity
    doesn't exist; a missing entity is skipped, never an error."""
    if manual_on:
        return "manual switch"
    for ent, states in sources:
        got = read(ent)
        if not got:
            continue
        state, attrs = got
        if str(state).lower() not in states:
            continue
        attrs = attrs or {}
        what = attrs.get("friendly_name") or ent
        detail = attrs.get("detail")
        return f"{what}: {detail}" if detail else f"{what} is {state}"
    return None


def parse_block_start(state, attrs, local_tz):
    """An input_datetime's value as an aware datetime, or None.

    The timestamp attribute is preferred (an absolute time); otherwise the
    "YYYY-MM-DD HH:MM:SS" state is read as local time."""
    attrs = attrs or {}
    if not attrs.get("has_date", True):
        return None      # a time-only helper can't say which day
    ts = attrs.get("timestamp")
    if ts not in (None, "", "unknown", "unavailable"):
        try:
            return datetime.fromtimestamp(float(ts), tz=timezone.utc)
        except (TypeError, ValueError, OverflowError, OSError):
            pass
    if state in (None, "", "unknown", "unavailable"):
        return None
    try:
        dt = datetime.fromisoformat(str(state).strip())
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=local_tz)
    return dt


def current_block(start, now, block_hours):
    """The block start still worth acting on: in the future, or in
    progress. A block that has ended is ignored."""
    if start is None:
        return None
    if now >= start + timedelta(hours=block_hours):
        return None
    return start


def preheat_lead_minutes(dhw_minutes):
    """How long before the block pre-heating starts: the tank's estimated
    heat-up plus a short house boost, kept within 60 to 90 minutes."""
    want = max(0.0, float(dhw_minutes or 0.0)) + SPACE_BOOST_MIN
    return max(PREHEAT_MIN_LEAD_MIN, min(PREHEAT_MAX_LEAD_MIN, want))


def block_phase(now, start, block_hours, lead_minutes, *, grid_off, grid_known, seen_off):
    """Where we are relative to the known block:

    none      no block start known (or it has ended)
    waiting   before the pre-heat window
    preheat   in the window before the block
    block     the block itself: heat pump idles
    after     the block is over early: grid back after it went off, or the
              grid never went off at all by NO_CUT_GRACE_MIN in

    The block always ends after block_hours whatever the grid sensor says,
    so an unavailable sensor can't keep the heating idle past it."""
    if start is None:
        return "none"
    end = start + timedelta(hours=block_hours)
    if now >= end:
        return "none"
    if now < start - timedelta(minutes=lead_minutes):
        return "waiting"
    if now < start:
        return "preheat"
    if grid_known and not grid_off:
        if seen_off:
            return "after"          # it went off and has come back
        if now >= start + timedelta(minutes=NO_CUT_GRACE_MIN):
            return "after"          # never went off: no cut this time
    return "block"


def rota_decision(soc0_pct, *, target_soc, discharge_kw, charge_kw,
                  ev_concurrent_charge_kw, ev_active, grid_confirmed_on, in_block):
    """The live battery command while Rota Watch is active (grid on).

    Charges toward target_soc at any price, and never stands down because
    the reserve covers one block: the grid comes back between blocks, so
    the battery is kept full for the next one. At the target it holds
    with no exports. While the grid is confirmed on and no block is due,
    the hold also stops the battery discharging, so the grid covers the
    house and the battery stays full instead of cycling 99 to 100%.
    Inside a known block, or whenever the grid state is unknown, discharge
    stays allowed: a zero discharge limit on an islanded inverter would
    leave the house without power."""
    disch = 0.0 if ev_active else discharge_kw
    if soc0_pct < target_soc - 1:
        chg = ev_concurrent_charge_kw if ev_active else charge_kw
        return {"state": LABEL_CHARGING, "disch_kw": disch, "charge_kw": chg,
                "charging": True, "override": True}
    if grid_confirmed_on and not in_block:
        disch = 0.0
    return {"state": LABEL_HOLDING, "disch_kw": disch, "charge_kw": 0.0,
            "charging": False, "override": True}


def winning_override(*, fuse_throttle=False, off_grid=False, rota=False, storm=False):
    """Which live override drives the battery, highest first:

    fuse          main-fuse load management (safety, beats everything)
    off_grid_hold off-grid during Rota Watch or Storm Watch: hold, no export
    off_grid      off-grid on its own: self-consumption
    rota          Rota Watch: charge to full at any price, hold
    storm         Storm Watch
    None          the normal plan"""
    if fuse_throttle:
        return "fuse"
    if off_grid and (rota or storm):
        return "off_grid_hold"
    if off_grid:
        return "off_grid"
    if rota:
        return "rota"
    if storm:
        return "storm"
    return None


def block_kwh(expected_load_kwh, margin_pct):
    """Energy one block needs: its forecast load plus the usual margin."""
    return max(0.0, float(expected_load_kwh or 0.0)) * (1.0 + max(0.0, float(margin_pct or 0.0)))


def blocks_covered(usable_kwh, one_block_kwh):
    if not one_block_kwh or one_block_kwh <= 0:
        return None
    return max(0.0, float(usable_kwh or 0.0)) / one_block_kwh


def preheat_state(enabled, active, start, phase, heating_now):
    """The published pre-heat word."""
    if not active:
        return PREHEAT_OFF if not enabled else PREHEAT_NO_BLOCK if start is None else PREHEAT_WAITING
    if phase == "block":
        return PREHEAT_IDLING
    if not enabled:
        return PREHEAT_OFF
    if phase in ("none", "after") or start is None:
        return PREHEAT_NO_BLOCK
    if phase == "waiting":
        return PREHEAT_WAITING
    return PREHEAT_HEATING if heating_now else PREHEAT_DONE


def hhmm(dt, local_tz):
    return dt.astimezone(local_tz).strftime("%H:%M")


def when_text(dt, now, local_tz):
    """17:00 today, otherwise 14-12-2026 17:00 (UK date, 24 h)."""
    loc = dt.astimezone(local_tz)
    if loc.date() == now.astimezone(local_tz).date():
        return loc.strftime("%H:%M")
    return loc.strftime("%d-%m-%Y %H:%M")


def summary(letter, start, block_hours, now, local_tz, soc_pct, target_soc, hours):
    """'Block G off 17:00 to 20:30, battery full, covers ~10 h'."""
    name = f"Block {letter}" if letter else "Our block"
    if start is not None:
        end = start + timedelta(hours=block_hours)
        head = f"{name} off {when_text(start, now, local_tz)} to {hhmm(end, local_tz)}"
    else:
        head = f"{name} time not set"
    batt = "battery full" if soc_pct >= target_soc - 1 else f"battery {soc_pct:.0f}%"
    cover = f"covers ~{hours:.0f} h" if hours is not None else "cover unknown"
    return f"{head}, {batt}, {cover}"
