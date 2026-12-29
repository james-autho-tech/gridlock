#!/usr/bin/env python3
"""Minimal Ingress web UI for GridLock, a live status page served
straight out of HA state."""

import glob
import http.server
import json
import os
import re
import socketserver
import sys
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

# Same container as GridLock's own AppDaemon app -- reuse its date
# parser directly instead of duplicating the UK/ISO parsing logic here,
# so the two can never quietly drift apart.
sys.path.insert(0, "/opt/appdaemon/apps/gridlock")
from core.warranty import parse_install_date  # noqa: E402, needs the path insert above first
from core.space_heating import merge_settings as merge_space_heating_settings  # noqa: E402
from core.space_heating import diff_from_defaults as space_heating_diff  # noqa: E402
from core import flex_loads as core_flex  # noqa: E402
from core import flextras as core_flextras  # noqa: E402
from core import cop_report as core_cop  # noqa: E402
from core import daily_summary as core_summary  # noqa: E402
import bill_report  # noqa: E402 - beside this file

SUPERVISOR_TOKEN = os.environ["SUPERVISOR_TOKEN"]
PORT = 8099
# GridWarm zone display-name overrides -- purely cosmetic (what's SHOWN
# on the dashboard), stored locally by this web server itself rather
# than round-tripping through apps.yaml + an add-on restart for a
# rename. Deliberately not gridlock.py's concern: the zone's real name
# (used as the stable key for its learned-thermal-parameters state, its
# pause helper's entity_id, etc.) never changes, only what's displayed.
ZONE_NAMES_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "zone_display_names.json")


def load_zone_names():
    try:
        with open(ZONE_NAMES_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_zone_name(zone_key, display_name):
    names = load_zone_names()
    if display_name:
        names[zone_key] = display_name
    else:
        names.pop(zone_key, None)  # empty input resets back to the real name
    with open(ZONE_NAMES_PATH, "w") as f:
        json.dump(names, f)


# Component warranties added straight from the dashboard's own "Add
# component" form -- no apps.yaml edit or add-on restart needed. This
# file (not ZONE_NAMES_PATH's own directory, since it's read by
# gridlock.py itself, not just this web server) lives next to
# gridlock.py in its own state directory, the same place every other
# piece of GridLock's persisted state already lives -- an absolute
# path since this script runs from a different directory.
# The engine runs from the add-on's config dir (the start script copies
# gridlock.py to /config/apps/gridlock and AppDaemon loads it there), so
# that's where it reads dashboard-written files -- NOT the image copy
# under /opt, which is where these used to be written: every dashboard
# save silently went to a directory the engine never looks at.
ENGINE_DIR = next((d for d in ("/config/apps/gridlock", "/opt/appdaemon/apps/gridlock")
                   if os.path.isfile(os.path.join(d, "gridlock.py"))), "/config/apps/gridlock")
WARRANTY_ENTRIES_PATH = os.path.join(ENGINE_DIR, "warranty_entries.json")


def load_warranty_entries():
    try:
        with open(WARRANTY_ENTRIES_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return []


def save_warranty_entries(entries):
    with open(WARRANTY_ENTRIES_PATH, "w") as f:
        json.dump(entries, f)


# EV Agile smart-charging settings, same "no apps.yaml edit or add-on
# restart needed" pattern as warranties above.
# The dashboard-configured GridWarm space heating zone -- same
# "written here, re-read by the engine on change" arrangement as the EV
# schedule settings below; the shape and defaults live in
# core/space_heating.py so the engine and this UI can't drift apart.
GRIDWARM_SETTINGS_PATH = os.path.join(ENGINE_DIR, "gridwarm_settings.json")


def load_gridwarm_settings():
    try:
        with open(GRIDWARM_SETTINGS_PATH) as f:
            raw = json.load(f)
        return raw if isinstance(raw, dict) else {}
    except (OSError, ValueError):
        return {}


def save_gridwarm_settings(settings):
    with open(GRIDWARM_SETTINGS_PATH, "w") as f:
        json.dump(settings, f)


EV_SCHEDULE_SETTINGS_PATH = os.path.join(ENGINE_DIR, "ev_schedule_settings.json")


def load_ev_schedule_settings():
    try:
        with open(EV_SCHEDULE_SETTINGS_PATH) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def save_ev_schedule_settings(settings):
    with open(EV_SCHEDULE_SETTINGS_PATH, "w") as f:
        json.dump(settings, f)


AXLE_SETTINGS_PATH = os.path.join(ENGINE_DIR, "axle_settings.json")


def load_axle_settings():
    try:
        with open(AXLE_SETTINGS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_axle_settings(settings):
    with open(AXLE_SETTINGS_PATH, "w") as f:
        json.dump(settings, f)
    try:
        os.chmod(AXLE_SETTINGS_PATH, 0o600)  # holds an API key
    except OSError:
        pass


def axle_status(sensor):
    """The Axle card's data: the engine's sensor.gridlock_axle, plus
    whether a key is saved (read here, so the key itself never leaves
    this file)."""
    attrs = sensor.get("attributes", {}) or {}
    saved = load_axle_settings()
    return {"has_key": bool(str(saved.get("api_key") or "").strip()),
            "rate_gbp": saved.get("rate_gbp", attrs.get("rate_gbp", 1.0)),
            "state": sensor.get("state"), "events": attrs.get("events") or [],
            "error": attrs.get("error"), "last_poll": attrs.get("last_poll")}


AUTHO_SOLAR_SETTINGS_PATH = os.path.join(ENGINE_DIR, "autho_solar_settings.json")


def load_autho_solar_settings():
    try:
        with open(AUTHO_SOLAR_SETTINGS_PATH) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def save_autho_solar_settings(settings):
    with open(AUTHO_SOLAR_SETTINGS_PATH, "w") as f:
        json.dump(settings, f)
    try:
        os.chmod(AUTHO_SOLAR_SETTINGS_PATH, 0o600)  # holds an API key
    except OSError:
        pass


def autho_solar_status(sensor):
    """The Solar tab's data: the engine's sensor.gridlock_autho_solar, plus
    the saved settings (never the key itself, only whether one is saved)."""
    attrs = sensor.get("attributes", {}) or {}
    saved = load_autho_solar_settings()
    has_key = bool(str(saved.get("api_key") or "").strip())
    return {"has_key": has_key, "state": sensor.get("state") or ("Comparing" if has_key else "Off"),
            "mode": saved.get("mode") or ("compare" if has_key else "off"),
            "plan_case": saved.get("plan_case") or "p50", "site_id": saved.get("site_id"),
            "site": attrs.get("site") or None, "sites": attrs.get("sites") or [], "error": attrs.get("error"),
            "plan_source": attrs.get("plan_source"), "last_fetch": attrs.get("last_fetch"),
            "queued": attrs.get("queued"), "upcoming": attrs.get("upcoming") or {},
            "history": attrs.get("history") or [], "summary": attrs.get("summary") or {},
            "chart_days": autho_solar_day_list() if has_key else []}


FLEX_SETTINGS_PATH = os.path.join(ENGINE_DIR, "flex_loads_settings.json")
FLEXTRAS_SETTINGS_PATH = os.path.join(ENGINE_DIR, "edf_flextras_settings.json")
COP_SETTINGS_PATH = os.path.join(ENGINE_DIR, "cop_settings.json")
NOTIFY_SETTINGS_PATH = os.path.join(ENGINE_DIR, "notify_settings.json")


def load_notify_settings():
    try:
        with open(NOTIFY_SETTINGS_PATH) as f:
            return core_summary.clean_settings(json.load(f))
    except (OSError, ValueError):
        return core_summary.clean_settings({})


def save_notify_settings(settings):
    cleaned = core_summary.clean_settings(settings)
    tmp = NOTIFY_SETTINGS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cleaned, f)
    os.replace(tmp, NOTIFY_SETTINGS_PATH)
    return cleaned


def ha_notify_services():
    """Every notify.* action HA offers (phones first)."""
    req = urllib.request.Request("http://supervisor/core/api/services",
                                 headers={"Authorization": f"Bearer {SUPERVISOR_TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            domains = json.load(resp)
    except (urllib.error.URLError, TimeoutError, ValueError):
        return []
    names = [f"notify.{k}" for d in domains if d.get("domain") == "notify" for k in (d.get("services") or {})]
    return sorted(names, key=lambda n: (not n.startswith("notify.mobile_app_"), n))


def ha_service(domain_service, **data):
    """POST an action with plain data (no entity_id) -- notify actions take none."""
    req = urllib.request.Request(
        f"http://supervisor/core/api/services/{domain_service}",
        data=json.dumps(data).encode(), method="POST",
        headers={"Authorization": f"Bearer {SUPERVISOR_TOKEN}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=15) as resp:
        return resp.status


def load_cop_settings():
    try:
        with open(COP_SETTINGS_PATH) as f:
            return core_cop.clean_settings(json.load(f))
    except (OSError, ValueError):
        return core_cop.clean_settings({})


def save_cop_settings(settings):
    cleaned = core_cop.clean_settings(settings)
    tmp = COP_SETTINGS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cleaned, f)
    os.replace(tmp, COP_SETTINGS_PATH)
    return cleaned


def heatpump_diagnostics_data(diag_state):
    """The Heat pump diagnostics card. The engine keeps the bulk in
    <site>__heatpump_diagnostics.json (3.91.8+); an older engine still
    has it in the sensor's attributes. None when never configured, so
    the dashboard hides the card rather than showing an empty one."""
    if not diag_state:
        return None
    data = diag_state.get("attributes") or {}
    paths = glob.glob(os.path.join(ENGINE_DIR, "*__heatpump_diagnostics.json"))
    if paths:
        try:
            with open(max(paths, key=os.path.getmtime)) as f:
                data = json.load(f)
        except (OSError, ValueError):
            pass
    return {
        "watched_entities": data.get("watched_entities") or [],
        "live_status": data.get("live_status") or {},
        "sessions": data.get("sessions") or {},
        "cycling": data.get("cycling"),
        "temperature_series": data.get("temperature_series") or {},
        "external_events": data.get("external_events") or (diag_state.get("attributes") or {}).get("external_events") or [],
    }


def cop_status():
    """The COP tab: the engine's day-by-day ledger (core/cop_report.py)
    summarised, or what's missing to make one."""
    paths = glob.glob(os.path.join(ENGINE_DIR, "*__cop_ledger.json"))
    ledger = {"last": None, "days": {}}
    if paths:
        try:
            with open(max(paths, key=os.path.getmtime)) as f:
                ledger = core_cop.clean_ledger(json.load(f))
        except (OSError, ValueError):
            pass
    try:
        sh = merge_space_heating_settings(load_gridwarm_settings())
    except Exception:  # noqa: BLE001
        sh = {}
    counters = bool(sh.get("configured") and sh.get("heat_counter_entity") and sh.get("elec_counter_entity"))
    if not ledger["days"]:
        return {"available": counters, "configured": counters, "empty": True,
                "settings": load_cop_settings()}
    # "Today" is the heat pump's own local day: the last reading's date.
    try:
        today = datetime.fromisoformat(ledger["last"]["t"]).date()
    except (TypeError, ValueError, KeyError):
        today = datetime.now().date()
    summ = core_cop.summarise(ledger, today, load_cop_settings(), show_days=60)
    return {"available": True, "configured": counters, "empty": False, **summ}


def load_flextras_settings():
    try:
        with open(FLEXTRAS_SETTINGS_PATH) as f:
            return core_flextras.clean_settings(json.load(f))
    except (OSError, ValueError):
        return core_flextras.clean_settings({})


def save_flextras_settings(settings):
    cleaned = core_flextras.clean_settings(settings)
    tmp = FLEXTRAS_SETTINGS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cleaned, f)
    os.replace(tmp, FLEXTRAS_SETTINGS_PATH)
    return cleaned


def load_flex_settings():
    try:
        with open(FLEX_SETTINGS_PATH) as f:
            return core_flex.clean_settings(json.load(f))
    except (OSError, ValueError):
        return core_flex.clean_settings({})


def save_flex_settings(settings):
    cleaned = core_flex.clean_settings(settings)
    tmp = FLEX_SETTINGS_PATH + ".tmp"
    with open(tmp, "w") as f:
        json.dump(cleaned, f, indent=2)
    os.replace(tmp, FLEX_SETTINGS_PATH)
    return cleaned


def flex_status(sensor):
    """The Flex loads tab: saved settings plus the engine's live view."""
    attrs = sensor.get("attributes", {}) or {}
    return {"settings": load_flex_settings(), "loads": attrs.get("loads") or []}


def load_autho_solar_state():
    """The engine's saved Autho Solar state (readings, evening snapshots,
    scored days), or {} if it isn't there yet."""
    paths = glob.glob(os.path.join(ENGINE_DIR, "*__autho_solar_state.json"))
    if not paths:
        return {}
    try:
        with open(max(paths, key=os.path.getmtime)) as f:
            data = json.load(f)
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def autho_solar_day(date):
    """One day half-hour by half-hour for the Solar tab's chart: a scored
    day from the engine's kept detail, or today so far (last night's
    snapshot against the readings in up to now)."""
    state = load_autho_solar_state()
    detail = (state.get("detail") or {}).get(date)
    partial = False
    if not isinstance(detail, dict):
        snap = (state.get("snapshots") or {}).get(date)
        acts = (state.get("actuals") or {}).get(date) or {}
        if not isinstance(snap, dict):
            return None
        partial = True
        keep = sorted(k for k in set(acts) | {k for fc in snap.values() for k in fc}
                      if acts.get(k, 0) > 0.005 or any(fc.get(k, 0) > 0.005 for fc in snap.values()))
        detail = {"actual": {k: acts[k] for k in keep if k in acts}}
        for source, fc in snap.items():
            detail[source] = {k: fc[k] for k in keep if k in fc}
    slots = sorted({k for series in detail.values() if isinstance(series, dict) for k in series})
    rows = [{"t": k, **{name: series[k] for name, series in detail.items() if isinstance(series, dict) and k in series}}
            for k in slots]
    return {"date": date, "partial": partial, "slots": rows}


def autho_solar_day_list():
    """Days the chart can show, newest first: today (if last night's
    forecasts were recorded) and every day kept half-hour by half-hour."""
    state = load_autho_solar_state()
    days = set((state.get("detail") or {}).keys())
    today = datetime.now(timezone.utc).date().isoformat()
    if today in (state.get("snapshots") or {}):
        days.add(today)
    return sorted(days, reverse=True)


def ha_get_all_states():
    """One bulk call instead of one HTTP round-trip per entity -
    build_status() looks up 20+ entities per request; fetching them
    individually risked the whole page hanging on "Loading..." if any
    single one was slow, since each call carries its own timeout and
    they ran one after another."""
    req = urllib.request.Request(
        "http://supervisor/core/api/states",
        headers={"Authorization": f"Bearer {SUPERVISOR_TOKEN}"})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            states = json.load(resp)
        return {s["entity_id"]: s for s in states}
    except (urllib.error.URLError, TimeoutError, ValueError, KeyError):
        return {}


def as_float(state_obj, default=0.0):
    try:
        return float(state_obj["state"])
    except (TypeError, ValueError, KeyError):
        return default


def as_kw(state_obj, default=0.0):
    """abs value, normalised to kW if the sensor reports W."""
    v = abs(as_float(state_obj, default))
    unit = (state_obj or {}).get("attributes", {}).get("unit_of_measurement", "kW")
    return v / 1000 if str(unit).lower() == "w" else v


def is_on(state_obj):
    return bool(state_obj) and state_obj.get("state") == "on"


def denudge(value, default=0):
    """GridLock's own set_state() override nudges every literal 0 in an
    attributes dict to 1e-9 before publishing (a separate workaround for
    HA silently dropping true zero attribute values), round that back
    to a clean 0 for display so a genuinely-zero count doesn't render as
    the literal string "1e-9"."""
    try:
        v = float(value)
    except (TypeError, ValueError):
        return default
    return 0 if abs(v) < 1e-6 else v


# Standard HA weather-integration condition strings -> emoji, so the
# header widget doesn't depend on any particular weather integration's
# own icon set (Met Office, OpenWeatherMap, etc. all report from this
# same fixed vocabulary).
WEATHER_ICONS = {
    "clear-night": "Clear", "cloudy": "Cloudy", "fog": "Fog", "hail": "Hail",
    "lightning": "Thunder", "lightning-rainy": "Thunder", "partlycloudy": "Some cloud",
    "pouring": "Heavy rain", "rainy": "Rain", "snowy": "Snow", "snowy-rainy": "Sleet",
    "sunny": "Sunny", "windy": "Windy", "windy-variant": "Windy", "exceptional": "Warning",
}


def find_weather_entity(states):
    """Best-effort discovery of a weather.* entity for the header widget
   , no gridlock.py/HASensorRegistry involvement needed, webui.py
    already pulls the full state dump for its own purposes."""
    candidates = [eid for eid in states if eid.startswith("weather.")]
    live = [e for e in candidates
            if states[e].get("state") not in (None, "unknown", "unavailable")]
    pool = live or candidates
    if not pool:
        return None
    eid = pool[0]
    obj = states[eid]
    attrs = obj.get("attributes", {})
    condition = obj.get("state")
    return {
        "entity_id": eid,
        "name": attrs.get("friendly_name") or eid,
        "temp": attrs.get("temperature"),
        "unit": attrs.get("temperature_unit", "°C"),
        "condition": condition,
        "icon": WEATHER_ICONS.get(condition, ""),
    }


VALID_MODES = ("auto", "eco", "balanced", "max_profit")


def ha_call_service(domain_service, entity_id, **data):
    """POST to HA's services API, same auth/base URL as
    ha_get_all_states, just a write instead of a read. Used only for the
    mode-override segmented control; nothing else in this file writes
    to HA."""
    payload = json.dumps({"entity_id": entity_id, **data}).encode()
    req = urllib.request.Request(
        f"http://supervisor/core/api/services/{domain_service}",
        data=payload, method="POST",
        headers={"Authorization": f"Bearer {SUPERVISOR_TOKEN}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def ha_set_state(entity_id, state, attributes):
    """POST a state straight onto an entity -- the only way to change
    one of GridLock's own virtual (set_state-created, non-helper)
    entities from here, since no input_number service exists for them.
    Used only as the fallback when input_number/set_value is refused."""
    payload = json.dumps({"state": state, "attributes": attributes}).encode()
    req = urllib.request.Request(
        f"http://supervisor/core/api/states/{entity_id}",
        data=payload, method="POST",
        headers={"Authorization": f"Bearer {SUPERVISOR_TOKEN}",
                 "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status


def room_valves_status(get):
    """The engine's room valve rows, with each target read live from its
    thermostat so a press of - or + shows straight away."""
    rows = {r.get("valve"): r for r in
            ((get("sensor.gridlock_room_valves") or {}).get("attributes") or {}).get("rooms") or []}
    out = []
    for room in merge_space_heating_settings(load_gridwarm_settings())["room_valves"]:
        row = {"target": room["target"], "doing": "Starting", **rows.get(room["valve"], {}),
               "name": room["name"], "valve": room["valve"]}
        if room["target_entity"]:
            live = ((get(room["target_entity"]) or {}).get("attributes") or {}).get("temperature")
            if isinstance(live, (int, float)):
                row["target"] = live
        else:
            row["target"] = room["target"]
        out.append(row)
    return out


def build_status():
    states = ha_get_all_states()

    def get(entity_id):
        return states.get(entity_id) if entity_id else None

    status = get("sensor.gridlock_status") or {}
    status_attrs = status.get("attributes", {})
    soc = get(status_attrs.get("soc_entity"))
    imp = get(status_attrs.get("import_rate_entity"))
    exp = get(status_attrs.get("export_rate_entity"))
    forecast = get("sensor.gridlock_soc_forecast") or {}
    target = get("sensor.gridlock_target_soc")
    compare = get("sensor.gridlock_tariff_compare") or {}
    net = get("sensor.gridlock_calculated_net_cost_today") or {}
    savings = get("sensor.gridlock_savings") or {}
    supplier_bill = get("sensor.gridlock_bill")
    ev_dispatch = get("sensor.gridlock_ev_dispatch_kwh") or {}
    decision_log = get("sensor.gridlock_decision_log") or {}
    solar = get("sensor.gridlock_solar_forecast") or {}
    storm = get("sensor.gridlock_storm_status") or {}
    rota = get("sensor.gridlock_rota_status") or {}
    grid_conn = get("sensor.gridlock_grid_connection")
    load_mgmt_raw = get("sensor.gridlock_load_management")
    carbon = get("sensor.gridlock_carbon_intensity") or {}
    ssen = get("sensor.gridlock_ssen_local_outages") or {}
    circuits = get("sensor.gridlock_circuits") or {}
    thermal = get("sensor.gridlock_gridwarm") or {}
    zone_names = load_zone_names()
    thermal_zones = thermal.get("attributes", {}).get("zones") or []
    # real_name is gridlock.py's own stable zone identity (used as the
    # key for its learned-thermal-parameters state, its pause helper's
    # entity_id) -- kept alongside "name" so a rename can always POST
    # back the right key, even after "name" itself has been overridden.
    thermal_zones = [dict(z, real_name=z["name"],
                          name=zone_names.get(z["name"], z["name"]))
                     for z in thermal_zones]
    heatpump_diag = get("sensor.gridlock_heatpump_diagnostics")
    warranties = get("sensor.gridlock_warranties")
    saving_raw = get(status_attrs.get("saving_events_entity")) or {}
    saving_attrs = saving_raw.get("attributes", {})
    edf_perks = _edf_perks(status_attrs, get, forecast.get("attributes", {}))

    pv_kw = sum(as_kw(get(e))
                for e in (status_attrs.get("pv_power_entities") or []))
    battery_kw = as_kw(get(status_attrs.get("battery_power_entity")))
    grid_kw = as_kw(get(status_attrs.get("grid_power_entity")))
    home_kw = as_kw(get(status_attrs.get("load_power_entity")))
    ev_kw = as_kw(get(status_attrs.get("ev_power_entity")))
    # The inverter's "total load" includes the car charger and the heat
    # pump -- each has its own node, so Home is everything else (the same
    # subtractions the engine's load learning makes).
    hp_kw = as_kw(get("sensor.gridlock_heatpump_power"))
    if ev_kw > 0.05:
        home_kw = max(0.0, home_kw - ev_kw)
    if hp_kw > 0.05:
        home_kw = max(0.0, home_kw - hp_kw)
    flow = {
        "pv_kw": round(pv_kw, 2),
        "soc_pct": round(as_float(soc), 1),
        "battery_kw": round(battery_kw, 2),
        "grid_kw": round(grid_kw, 2),
        "home_kw": round(home_kw, 2),
        "ev_kw": round(ev_kw, 2),
        "heatpump_kw": round(hp_kw, 2),
        "has_heatpump": get("sensor.gridlock_heatpump_power") is not None,
        "pv_generating": is_on(get(status_attrs.get("pv_generating_entity"))),
        "importing": is_on(get(status_attrs.get("importing_entity"))),
        "exporting": is_on(get(status_attrs.get("exporting_entity"))),
        "battery_charging": is_on(get(status_attrs.get("battery_charging_entity"))),
        "battery_discharging": is_on(get(status_attrs.get("battery_discharging_entity"))),
        "ev_charging": is_on(get(status_attrs.get("ev_entity"))),
        "ev_protected": status.get("state") in ("EV/PV Bypass", "EV Protection"),
    }

    return {
        "flow": flow,
        "house": HOUSE,
        "web_version": WEB_VERSION,
        "soc": as_float(soc),
        "target": as_float(target),
        "import_p": as_float(imp) * 100,
        "export_p": as_float(exp) * 100,
        "state": status.get("state", "unknown"),
        "reason": status_attrs.get("reason") or "-",
        "plan_summary": forecast.get("attributes", {}).get("plan_summary") or "",
        "plan_cost_24h": forecast.get("attributes", {}).get("plan_cost_24h", 0),
        "plan_table": forecast.get("attributes", {}).get("plan_table") or {"columns": [], "rows": []},
        "net_today": net.get("state", "0.00"),
        "net_today_calc_import": net.get("attributes", {}).get("import_cost_calculated_today"),
        "net_today_calc_export": net.get("attributes", {}).get("export_value_calculated_today"),
        "savings_today": savings.get("attributes", {}).get("today"),
        "savings_week": savings.get("attributes", {}).get("week"),
        "savings_month": savings.get("attributes", {}).get("month"),
        "daily_cost_history": savings.get("attributes", {}).get("daily_cost_history") or [],
        "daily_savings_history": savings.get("attributes", {}).get("daily_savings_history") or [],
        "plan_accuracy": savings.get("attributes", {}).get("plan_accuracy"),
        "profile_comparison_history": savings.get("attributes", {}).get("profile_comparison_history") or [],
        "profile_comparison_totals": savings.get("attributes", {}).get("profile_comparison_totals") or {},
        "profile_comparison_days": savings.get("attributes", {}).get("profile_comparison_days"),
        "tariff_backtest_totals": savings.get("attributes", {}).get("tariff_backtest_totals") or {},
        "tariff_backtest_days": savings.get("attributes", {}).get("tariff_backtest_days") or {},
        "carbon_now": as_float(carbon, None),
        "carbon_index": carbon.get("attributes", {}).get("index"),
        "carbon_forecast_data": carbon.get("attributes", {}).get("forecast_data") or [],
        "best_tariff": compare.get("state", "-"),
        "compare_html": compare.get("attributes", {}).get("compare_html") or "",
        "compare_results": compare.get("attributes", {}).get("results") or [],
        "ev_schedule": compare.get("attributes", {}).get("ev_schedule") or {},
        "axle": axle_status(get("sensor.gridlock_axle") or {}),
        "autho_solar": autho_solar_status(get("sensor.gridlock_autho_solar") or {}),
        "flex_loads": flex_status(get("sensor.gridlock_flex_loads") or {}),
        "cop": cop_status(),
        "notify": load_notify_settings(),
        "weather": find_weather_entity(states),
        "mode_active": status_attrs.get("battery_risk_profile") or "balanced",
        "mode_override": (get("input_select.gridlock_mode_override") or {}).get("state", "auto"),
        "cheap_rate_p": (status_attrs.get("cheap_rate_threshold") or 0.10) * 100,
        "ev_planned_kwh": ev_dispatch.get("state", "0.00"),
        "evs": list(((get("sensor.gridlock_ev_charge_assist") or {}).get("attributes", {})
                     .get("vehicles") or {}).values()),
        "ev_charge_assist": bool(load_ev_schedule_settings().get("charge_assist")),
        "log_entries": list(reversed(decision_log.get("attributes", {}).get("entries") or [])),
        "solar_today_kwh": solar.get("attributes", {}).get("today_kwh", 0),
        "solar_tomorrow_kwh": solar.get("attributes", {}).get("tomorrow_kwh", 0),
        "inverter_temp": as_float(get(status_attrs.get("inverter_temp_entity")), None),
        "battery_temp": as_float(get(status_attrs.get("battery_temp_entity")), None),
        "battery_soh": as_float(get(status_attrs.get("battery_soh_entity")), None),
        "battery_risk_profile": status_attrs.get("battery_risk_profile") or "balanced",
        "battery_degradation_cost": status_attrs.get("battery_degradation_cost"),
        "export_degradation_cost": status_attrs.get("export_degradation_cost"),
        "thermal_derate": status_attrs.get("thermal_derate"),
        "solar_forecast_data": solar.get("attributes", {}).get("forecast_data") or [],
        "soc_forecast_data": forecast.get("attributes", {}).get("forecast_data") or [],
        "learned_load_profile": forecast.get("attributes", {}).get("learned_load_profile") or [],
        "circuits": circuits.get("attributes", {}).get("circuits") or [],
        "circuit_history": circuits.get("attributes", {}).get("history") or [],
        "thermal_zones": thermal_zones,
        "thermal_plan_summary": thermal.get("attributes", {}).get("plan_summary") or "",
        "hot_water_draws": thermal.get("attributes", {}).get("hot_water_draws"),
        # The engine publishes its merged view once it has ticked; before
        # that (or on an engine that hasn't got this far) fall back to
        # merging the file here so the form is never empty.
        # The saved file is the truth -- the engine's copy lags until its
        # next run, which made a just-changed target look like it hadn't
        # taken.
        "space_heating_settings": merge_space_heating_settings(load_gridwarm_settings()),
        "room_valves": room_valves_status(get),
        "engine_version": status_attrs.get("engine_version"),
        "hot_water_settings": (thermal.get("attributes", {}).get("hot_water_settings")
                               or merge_space_heating_settings(load_gridwarm_settings())["hot_water"]),
        # None (not empty lists) when never configured, so the dashboard
        # knows to hide the card entirely rather than show an empty one.
        "heatpump_diagnostics": heatpump_diagnostics_data(heatpump_diag),
        "warranties": (warranties or {}).get("attributes", {}).get("items") or [],
        # Live and direct, same as mode_override above -- not sourced
        # from sensor.gridlock_gridwarm's own attributes, which only
        # get republished once per 5-min tick (and not at all if no
        # zones are configured) and would make a click here look like
        # it did nothing for up to 5 minutes.
        "gridwarm_control_mode": (get("input_select.gridlock_gridwarm_mode") or {}).get("state", "read_only"),
        "thermal_cost_total": thermal.get("attributes", {}).get("predicted_cost_today_total"),
        "thermal_cost_baseline_total": thermal.get("attributes", {}).get("predicted_cost_today_baseline_total"),
        "bill_reconciliation_history": savings.get("attributes", {}).get("bill_reconciliation_history") or [],
        "bill_breakdown": savings.get("attributes", {}).get("bill_breakdown"),
        "bill_month_to_date": savings.get("attributes", {}).get("bill_month_to_date"),
        # None until the engine has read the supplier's ledger, so the card
        # stays hidden on installs without one.
        "supplier_bill": (supplier_bill or {}).get("attributes") if supplier_bill else None,
        "load_mgmt": ({
            # Live, from the grid sensor right now -- the engine's own
            # figure only updates every 5-minute tick, so the fuse bar and
            # the live power flow could disagree by a whole battery charge.
            "site_import_a": ((grid_kw if is_on(get(status_attrs.get("importing_entity"))) else 0.0) * 1000.0
                              / float(load_mgmt_raw.get("attributes", {}).get("mains_voltage") or 240.0)),
            "fuse_amps": load_mgmt_raw.get("attributes", {}).get("main_fuse_amps"),
            "warn_amps": load_mgmt_raw.get("attributes", {}).get("warn_amps"),
            "critical_amps": load_mgmt_raw.get("attributes", {}).get("critical_amps"),
            "safe_charge_kw": load_mgmt_raw.get("attributes", {}).get("safe_charge_kw"),
            "max_charge_kw": load_mgmt_raw.get("attributes", {}).get("max_charge_kw"),
            "state": load_mgmt_raw.get("attributes", {}).get("load_state", "normal"),
        } if load_mgmt_raw else None),
        "storm_state": storm.get("state", "Clear"),
        "storm_reason": storm.get("attributes", {}).get("reason") or "No active alerts",
        "rota_state": rota.get("state", "Clear"),
        "rota_reason": rota.get("attributes", {}).get("reason") or "No rota power cut warnings",
        "rota": rota.get("attributes", {}) or {},
        # None (not "On Grid") when the sensor was never discovered at
        # all - that's how the header pill knows to hide itself rather
        # than claim "On Grid" for an install with no way to actually know.
        "grid_state": grid_conn.get("state") if grid_conn else None,
        "grid_reason": (grid_conn or {}).get("attributes", {}).get("raw_state") or "",
        "ssen_count": ssen.get("state", "0"),
        "ssen_planned": denudge(ssen.get("attributes", {}).get("planned", 0)),
        "ssen_severe": bool(ssen.get("attributes", {}).get("network_severe_weather")),
        "ssen_postcode": status_attrs.get("ssen_postcode"),
        "saving_joined": saving_attrs.get("joined_events") or [],
        "saving_available": saving_attrs.get("available_events") or [],
        "supplier": status_attrs.get("supplier_domain"),
        "edf_perks": edf_perks,
        "entities": _entities_panel(status_attrs),
    }


def _edf_perks(status_attrs, get, forecast_attrs):
    """EDF's own loyalty perks for the Alerts tab, read straight from
    the entities gridlock.py discovered, None when not on EDF, so the
    page falls back to the Octopus sessions panel."""
    if status_attrs.get("supplier_domain") != "edf_energy":
        return None

    def state(key):
        return (get(status_attrs.get(key)) or {}) if status_attrs.get(key) else {}

    def live(value):
        return value if value not in (None, "", "unknown", "unavailable") else None

    events = state("edf_power_perks_events_entity").get("attributes", {})
    bonus = state("edf_flextras_bonus_hours_entity")
    hours = state("edf_flextras_hours_entity")
    hours_attrs = hours.get("attributes", {})
    sunday = state("edf_sunday_saver_start_entity")
    return {
        "flextras_registered": state("edf_flextras_registered_entity").get("state") == "on",
        "power_perks_registered":
            state("edf_power_perks_registered_entity").get("state") == "on",
        "bonus_hours": live(bonus.get("state")),
        "bonus_hours_claimed": bool(bonus.get("attributes", {}).get("claimed")),
        "free_windows": [w for w in (events.get("free_electricity_windows") or [])
                         if isinstance(w, dict) and w.get("start") and w.get("end")],
        "sunday_saver_enrolled": bool(sunday.get("attributes", {}).get("is_enrolled")),
        "sunday_saver_start": live(sunday.get("state")),
        "sunday_saver_end": live(state("edf_sunday_saver_end_entity").get("state")),
        "free_hours_left": live(hours.get("state")),
        "free_hours_booked": hours_attrs.get("booked_hours") or [],
        "free_hours_days": hours_attrs.get("bookable_days") or [],
        "free_hours_expiry": hours_attrs.get("next_expiry"),
        "free_hours_found": bool(status_attrs.get("edf_flextras_hours_entity")),
        "flextras_settings": load_flextras_settings(),
        "free_hours_preview": status_attrs.get("edf_flextras_preview") or [],
        "planned_free_slots": forecast_attrs.get("free_electricity_slots") or [],
        "plan_horizon_end": forecast_attrs.get("plan_horizon_end"),
    }


SUPPLIER_NAMES = {"octopus_energy": "Octopus", "edf_energy": "EDF"}


def _entities_panel(status_attrs):
    """Label -> entity_id for the Entities tab. Supplier-specific rows
    only appear for the supplier actually in use (or where one of its
    entities was discovered anyway), so a missing perk entity reads as
    "not found" only when it's genuinely expected to exist."""
    supplier = status_attrs.get("supplier_domain")
    entities = _base_entities(status_attrs)
    entities["Supplier"] = SUPPLIER_NAMES.get(supplier, supplier)
    edf = {
        "EDF Power Perks events": status_attrs.get("edf_power_perks_events_entity"),
        "EDF Power Perks registered": status_attrs.get("edf_power_perks_registered_entity"),
        "EDF Flextras registered": status_attrs.get("edf_flextras_registered_entity"),
        "EDF Sunday Saver": status_attrs.get("edf_sunday_saver_start_entity"),
    }
    if supplier == "edf_energy" or any(edf.values()):
        entities.update(edf)
    if supplier == "edf_energy":
        # Octopus-only programmes -- only worth a row if one's still there.
        for label in ("IOG dispatch", "Saving sessions"):
            if not entities.get(label):
                entities.pop(label, None)
    for stem in status_attrs.get("ev_vehicle_stems") or []:
        entities[f"Vehicle: {stem}"] = f"switch.{stem}_charge"
    return entities


def _base_entities(status_attrs):
    return {
            "Battery SoC": status_attrs.get("soc_entity"),
            "Import rate": status_attrs.get("import_rate_entity"),
            "Export rate": status_attrs.get("export_rate_entity"),
            "EV charging": status_attrs.get("ev_entity"),
            "IOG dispatch": status_attrs.get("dispatch_entity"),
            "Saving sessions": status_attrs.get("saving_events_entity"),
            "Daily import cost": status_attrs.get("daily_import_cost_entity"),
            "Daily export value": status_attrs.get("daily_export_value_entity"),
            "Daily standing charge": status_attrs.get("daily_standing_charge_entity"),
            "PV power": ", ".join(status_attrs.get("pv_power_entities") or []) or None,
            "PV energy today": status_attrs.get("pv_energy_entity"),
            "Grid power": status_attrs.get("grid_power_entity"),
            "Battery power": status_attrs.get("battery_power_entity"),
            "Load power": status_attrs.get("load_power_entity"),
            "EV power": status_attrs.get("ev_power_entity"),
            "Inverter temp": status_attrs.get("inverter_temp_entity"),
            "Battery temp": status_attrs.get("battery_temp_entity"),
            "Battery SoH": status_attrs.get("battery_soh_entity"),
            "Discharge cutoff (hardware)": status_attrs.get("discharge_cutoff_entity"),
            "Storm Watch": ", ".join(status_attrs.get("storm_watch_entities") or []) or None,
            "Rota Watch": ", ".join(status_attrs.get("rota_watch_entities") or []) or None,
            "SSEN postcode": status_attrs.get("ssen_postcode"),
    }


PAGE = r"""<!doctype html>
<html><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<title>GridLock</title>
<style>
  /* Graphite and signal orange. Orange is the accent and means "peak / costs
     money"; blue is cheap and export; sage is good news (saved, charged);
     sand is load. Kept to these so a colour always means the same thing. */
  @font-face { font-family:'IBM Plex Sans'; font-weight:400 600; font-display:swap;
               src:url('assets/fonts/IBMPlexSans.woff2') format('woff2'); }
  @font-face { font-family:'IBM Plex Mono'; font-weight:400; font-display:swap;
               src:url('assets/fonts/IBMPlexMono-400.woff2') format('woff2'); }
  @font-face { font-family:'IBM Plex Mono'; font-weight:500; font-display:swap;
               src:url('assets/fonts/IBMPlexMono-500.woff2') format('woff2'); }
  :root { --bg:#141311; --panel:#1A1916; --line:#2B2824; --ink:#EEEAE3;
          --dim:#A39D93; --cyan:#8FB8DE; --green:#A5C48F; --amber:#F08A3C;
          --violet:#D9CBB4; --red:#E5675A; --crimson:#D9473A;
          --sans:'IBM Plex Sans',system-ui,sans-serif;
          --mono:'IBM Plex Mono',ui-monospace,SFMono-Regular,Menlo,monospace; }
  * { box-sizing:border-box; }
  body { margin:0; background:var(--bg); color:var(--ink);
         font-family:var(--sans); }
  /* ---- layout: section menu on the left, page on the right ---- */
  .gl-shell { display:flex; min-height:100vh; }
  .gl-side { width:196px; flex:0 0 196px; background:var(--panel); border-right:1px solid var(--line);
             position:sticky; top:0; height:100vh; overflow-y:auto; padding:14px 10px 24px;
             display:flex; flex-direction:column; gap:2px; z-index:30; }
  .gl-brand { font-weight:800; letter-spacing:.5px; font-size:15px; color:var(--ink); padding:4px 12px 12px; }
  .gl-side-h { font-size:12px; font-weight:700; letter-spacing:1.6px; text-transform:uppercase;
               color:var(--dim); opacity:.75; padding:14px 12px 4px; }
  .gl-main { flex:1; min-width:0; }
  .gl-nav { display:flex; gap:4px; padding:10px 20px; background:var(--panel);
            border-bottom:1px solid var(--line); position:sticky; top:0; z-index:10; }
  .gl-menu-btn { display:none; align-items:center; gap:8px; background:none; border:1px solid var(--line);
                 color:var(--ink); border-radius:8px; padding:6px 10px; font:inherit; font-size:13px;
                 font-weight:600; cursor:pointer; }
  .gl-scrim { display:none; }
  .gl-nav-btn { background:none; border:none; color:var(--dim); font-size:13px; text-align:left; width:100%;
                font-weight:600; letter-spacing:.3px; padding:8px 12px; border-radius:8px;
                cursor:pointer; transition:color .15s, background .15s; font-family:inherit; }
  @media (max-width:900px) {
    .gl-side { position:fixed; left:0; top:0; bottom:0; transform:translateX(-100%);
               transition:transform .2s ease; box-shadow:0 0 40px rgba(0,0,0,.5); }
    .gl-shell.side-open .gl-side { transform:none; }
    .gl-shell.side-open .gl-scrim { display:block; position:fixed; inset:0; background:rgba(0,0,0,.45); z-index:25; }
    .gl-menu-btn { display:inline-flex; }
  }
  .gl-nav-btn:hover { color:var(--ink); background:rgba(255,255,255,.05); }
  .gl-nav-btn.active { color:var(--cyan); background:rgba(143,184,222,.12); }
  .tab-page { padding:20px; }
  .num { font-family:var(--mono);
         font-variant-numeric:tabular-nums; }
  .gl, .gl-wrap { background:var(--panel); border:1px solid var(--line);
       border-radius:14px; padding:20px 22px; margin-bottom:16px; }
  .gl-eyebrow { display:flex; align-items:center; gap:6px; color:var(--cyan);
                font-size:12px; font-weight:600; letter-spacing:2.5px;
                text-transform:uppercase; margin-bottom:10px; }
  .gl-top { display:flex; align-items:baseline; gap:14px; flex-wrap:wrap; }
  .gl-state { font-size:26px; font-weight:700; letter-spacing:.5px; }
  .gl-dot { width:10px; height:10px; border-radius:50%; display:inline-block;
            margin-right:8px; background:var(--green);
            box-shadow:0 0 8px var(--green); animation:glpulse 2s infinite; }
  @keyframes glpulse { 50% { opacity:.45 } }
  .gl-reason { color:var(--dim); font-size:14px; }
  .gl-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(150px,1fr));
             gap:12px; margin-top:18px; }
  .gl-tile { background:#141311; border:1px solid var(--line);
             border-radius:10px; padding:12px 14px; }
  .gl-tile .lbl { font-size:12px; text-transform:uppercase; letter-spacing:1.2px;
                  color:var(--dim); margin-bottom:6px; }
  .gl-tile .val { font-size:22px; font-weight:600; }
  .gl-bar { margin-top:16px; }
  .gl-bar .lbl { font-size:12px; text-transform:uppercase; letter-spacing:1.2px;
                 color:var(--dim); display:flex; justify-content:space-between; }
  .gl-track { height:10px; border-radius:6px; background:#141311;
              border:1px solid var(--line); margin-top:6px; position:relative;
              overflow:hidden; }
  .gl-fill { height:100%; border-radius:6px;
             background:var(--ink); }
  .gl-target { position:absolute; top:-2px; bottom:-2px; width:2px;
               background:var(--amber); }
  .gl-h { font-size:12px; letter-spacing:1.6px; text-transform:uppercase;
          color:var(--dim); margin-bottom:10px; }
  .gl-scroll { max-height:520px; overflow-y:auto; overflow-x:auto; }
  .gl-scroll-mini { max-height:290px; overflow-y:hidden; overflow-x:auto; }
  .gl-more-btn { display:block; width:100%; margin-top:12px; padding:9px;
                 background:none; border:1px solid var(--line); border-radius:8px;
                 color:var(--cyan); font-size:12px; font-weight:600; letter-spacing:.3px;
                 cursor:pointer; font-family:inherit; transition:background .15s; }
  .gl-more-btn:hover { background:rgba(143,184,222,.08); }
  .gl-bars { display:flex; align-items:flex-end; gap:2px; height:150px;
             margin-top:6px; border-bottom:1px solid var(--line); }
  .gl-bar-col { flex:1; height:100%; display:flex; align-items:flex-end; min-width:2px; }
  .gl-bar-fill { width:100%; min-height:2px; border-radius:2px 2px 0 0;
                 background:var(--amber); }
  .gl-bar-fill-soc { background:var(--cyan); }
  .gl-bar-fill-load { background:var(--violet); }
  /* Same flex/gap shape as .gl-bars/.gl-bar-col above so each labelled
     column lines up exactly under its own bar, empty columns in
     between just render blank, letting a label's text overflow into
     that free space either side rather than every column needing its
     own (unreadable, 4px-wide) label. */
  .gl-bar-axis { display:flex; gap:2px; margin-top:4px; }
  .gl-bar-axis-col { flex:1; min-width:2px; font-size:12px; color:var(--dim);
                      text-align:center; white-space:nowrap; overflow:visible; }
  .gl-sub { color:var(--dim); font-size:12px; margin:-4px 0 10px; }
  .gl-combo-svg { width:100%; height:220px; display:block; margin-top:6px; }
  .gl-combo-legend { display:flex; gap:18px; font-size:12px; color:var(--dim); margin-top:6px; }
  .gl-legend-dot { display:inline-block; width:9px; height:9px; border-radius:50%;
                    margin-right:6px; vertical-align:middle; }
  .gl-status-row { display:flex; align-items:center; gap:10px; }
  .gl-status-dot { width:10px; height:10px; border-radius:50%; flex:0 0 auto; }
  .gl-sess-row { display:flex; justify-content:space-between; gap:12px; font-size:13px;
                 padding:7px 0; border-bottom:1px solid #22201C; }
  .gl-sess-row .code { color:var(--dim); font-size:12px; }
  .flow-wrap { display:flex; justify-content:center; padding:12px 0; }
  .flow-box { position:relative; width:100%; max-width:1100px; overflow:hidden; }
  .flow-box .flow-svg { display:block; width:100%; max-width:none; height:auto; }
  .flow-svg { width:100%; max-width:920px; height:auto; }
  .flow-line { fill:none; stroke:#2B2824; stroke-width:2; }
  .flow-line.active { stroke-width:3; filter:drop-shadow(0 0 3px currentColor); }
  .flow-dot { filter:drop-shadow(0 0 6px currentColor); }
  .flow-cable { fill:none; stroke-width:1.5; opacity:.35; }
  .flow-cable.active { opacity:.9; }
  .flow-cable.bypass { stroke:#E5675A !important; animation:flowwarn 1.3s ease-in-out infinite; }
  .flow-pulse { filter:drop-shadow(0 0 4px currentColor); }
  .flow-hub { fill:var(--line); }
  .flow-hub.active { fill:var(--ink); filter:drop-shadow(0 0 5px var(--ink)); }
  .flow-node circle.ring { fill:var(--panel); stroke:var(--line); stroke-width:1.5; }
  .flow-node.active circle.ring { stroke-width:2.5; animation:ringpulse 2.2s ease-in-out infinite; }
  @keyframes ringpulse {
    0%, 100% { filter:drop-shadow(0 0 2px currentColor); }
    50% { filter:drop-shadow(0 0 12px currentColor); }
  }
  .flow-node text.icon { font-size:24px; text-anchor:middle; dominant-baseline:central; }
  .flow-node text.label { font-size:12px; letter-spacing:1.5px; text-transform:uppercase;
                           fill:var(--dim); text-anchor:middle; }
  .flow-node text.val { font-size:14px; font-weight:600; text-anchor:middle; font-variant-numeric:tabular-nums; }
  .gl-ent-list { display:flex; flex-direction:column; gap:6px; }
  .gl-ent-row { display:flex; align-items:baseline; gap:8px; font-size:13px;
                padding:4px 0; border-bottom:1px solid #22201C; }
  .gl-ent-dot { width:7px; height:7px; border-radius:50%; flex:0 0 auto; }
  .gl-ent-label { color:var(--dim); flex:0 0 150px; }
  .gl-ent-id { color:#D6D0C6; font-size:12px; word-break:break-all; }
  .gl-log-list { display:flex; flex-direction:column; gap:2px; }
  .gl-log-row { display:flex; align-items:baseline; gap:12px; font-size:13px;
                padding:8px 0; border-bottom:1px solid #22201C; }
  .gl-log-dot { width:8px; height:8px; border-radius:50%; flex:0 0 auto;
                margin-top:5px; }
  .gl-log-ts { color:var(--dim); flex:0 0 148px; font-size:12px; }
  .gl-log-state { flex:0 0 200px; font-weight:600; }
  .gl-log-reason { color:#D6D0C6; }
  table.gridlock-plan { width:100%; border-collapse:collapse; font-size:13px;
          font-family:var(--mono); }
  table.gridlock-plan th { position:sticky; top:0; background:var(--panel);
          color:var(--dim); font-size:12px; letter-spacing:1.2px;
          text-transform:uppercase; text-align:left; padding:8px 10px;
          border-bottom:1px solid #3A3630; }
  table.gridlock-plan td { padding:7px 10px; border-bottom:1px solid #22201C;
          color:#D6D0C6; }
  table.gridlock-plan tr:first-child td { color:var(--green); font-weight:700; }

  /* ---- header: mode segmented control + weather widget ---- */
  .gl-nav { flex-wrap:wrap; justify-content:space-between; row-gap:8px; }
  .gl-nav-right { display:flex; align-items:center; gap:14px; flex-wrap:wrap; }
  .gl-segmented { display:flex; background:#141311; border:1px solid var(--line);
                  border-radius:6px; padding:3px; gap:2px; }
  .gl-seg-btn { background:none; border:none; color:var(--dim); font-size:12px;
                font-weight:700; letter-spacing:.6px; padding:7px 12px; border-radius:4px;
                cursor:pointer; font-family:inherit; transition:background .15s,color .15s; }
  .gl-seg-btn:hover { color:var(--ink); }
  .gl-seg-btn.active[data-mode="eco"] { background:rgba(165,196,143,.18); color:var(--green); }
  .gl-seg-btn.active[data-mode="balanced"] { background:rgba(143,184,222,.18); color:var(--cyan); }
  .gl-seg-btn.active[data-mode="max_profit"] { background:rgba(217,203,180,.18); color:var(--violet); }
  .gl-seg-btn.active[data-mode="read_only"] { background:rgba(163,157,147,.18); color:var(--dim); }
  .gl-seg-btn.active[data-mode="active"] { background:rgba(229,103,90,.18); color:var(--red); }
  .gl-seg-btn:disabled { opacity:.5; cursor:wait; }
  .gl-btn-sm { background:rgba(255,255,255,.06); border:1px solid var(--line); color:var(--ink);
               font-size:12px; padding:3px 9px; border-radius:6px; cursor:pointer;
               font-family:inherit; margin-left:6px; }
  .gl-btn-sm:hover { background:rgba(255,255,255,.12); }
  .gl-inp { background:#141311; border:1px solid var(--line); color:var(--ink); border-radius:6px;
            padding:6px 8px; font-family:inherit; font-size:12px; }
  .gl-sh-grid { display:grid; grid-template-columns:repeat(auto-fill, minmax(280px, 1fr)); gap:10px 16px; }
  .gl-sh-grid .lbl { font-size:12px; margin-bottom:3px; }
  .gl-sh-grid input, .gl-sh-grid select { width:100%; box-sizing:border-box; }
  .gl-sh-grid input[type=number] { max-width:140px; }
  .gl-sh-section { margin-top:14px; padding-top:12px; border-top:1px solid var(--line); }
  .gl-sh-section > .gl-sh-title { color:var(--ink); font-weight:600; font-size:13px; margin-bottom:2px; }
  .gl-hero { display:grid; grid-template-columns:repeat(auto-fit, minmax(190px, 1fr)); gap:10px; margin-top:12px; }
  .gl-chart { display:grid; grid-template-columns:38px 1fr 44px; align-items:stretch; }
  .gl-chart-axis { position:relative; font-size:12px; color:var(--dim); }
  .gl-chart-axis span { position:absolute; transform:translateY(-50%); white-space:nowrap; }
  .gl-chart-axis.left span { right:6px; }
  .gl-chart-axis.right span { left:6px; }
  .gl-chart-x { display:grid; grid-template-columns:38px 1fr 44px; }
  .gl-chart-x .gl-bar-axis { margin-top:2px; }
  .gl-chart-sub { font-size:12px; color:var(--amber); opacity:.85; }
  .gl-hero .gl-tile .val { font-size:22px; }
  .gl-hero .sub { color:var(--dim); font-size:12px; margin-top:3px; }
  .gl-stepper { display:inline-flex; gap:4px; margin-left:8px; vertical-align:middle; }
  .gl-stepper button { width:26px; height:26px; border-radius:6px; border:1px solid var(--line); background:rgba(255,255,255,.06); color:var(--ink); cursor:pointer; font-size:15px; line-height:1; }
  .gl-stepper button:hover { background:rgba(255,255,255,.12); }
  .gl-weather { display:flex; align-items:center; gap:12px; font-size:12px; color:var(--dim); }
  .gl-weather .temp { font-size:15px; font-weight:700; color:var(--ink); }
  .gl-weather-icon { font-size:13px; color:var(--ink); }
  .gl-solar-pill, .gl-storm-pill { display:inline-flex; align-items:center; gap:5px;
                 padding:4px 10px; border-radius:4px; font-size:12px; font-weight:700;
                 letter-spacing:.3px; background:rgba(255,255,255,.05);
                 border:1px solid var(--line); }
  .gl-storm-pill.clear { color:var(--green); }
  .gl-storm-pill.active { color:var(--red); background:rgba(229,103,90,.15); animation:glpulse 1.6s infinite; }

  /* ---- action tag badges (flat rectangular, not capsule -- matches the
     yArr dashboard's tag style: small radius, solid left accent, no pill
     shape) ---- */
  .gl-pill { display:inline-flex; align-items:center; gap:4px; padding:3px 10px 3px 8px;
             border-radius:4px; font-size:12px; font-weight:700; letter-spacing:.4px;
             white-space:nowrap; border-left:3px solid currentColor; }
  .gl-pill-charge { background:rgba(165,196,143,.18); color:var(--green); }
  .gl-pill-export { background:rgba(143,184,222,.18); color:var(--cyan); }
  .gl-pill-eco    { background:rgba(240,138,60,.14); color:#F08A3C; }
  .gl-pill-storm  { background:rgba(217,71,58,.20); color:var(--crimson); }
  .gl-pill-bypass { background:rgba(229,103,90,.22); color:#E5675A;
                     animation:pillglow 1.8s ease-in-out infinite; }
  /* Deliberate, cost-optimal off-peak passthrough (battery held back on
     purpose because importing is cheaper than cycling it), kept visually
     distinct from .gl-pill-bypass above, which means the battery genuinely
     had nothing left to give. Same word, deliberately different colour and
     no glow animation, so a routine cheap-import night never reads as a
     problem. */
  .gl-pill-bypass-planned { background:rgba(143,184,222,.18); color:#8FB8DE; }
  @keyframes pillglow {
    0%, 100% { box-shadow:0 0 2px rgba(229,103,90,.4); }
    50% { box-shadow:0 0 10px rgba(229,103,90,.85); }
  }

  /* ---- plan table (client-rendered from plan_table data) ---- */
  table.gl-plan { width:100%; border-collapse:collapse; font-size:13px;
          font-family:var(--mono); white-space:nowrap; }
  table.gl-plan th { position:sticky; top:0; background:var(--panel); z-index:1;
          color:var(--dim); font-size:12px; letter-spacing:1.2px;
          text-transform:uppercase; text-align:left; padding:8px 10px;
          border-bottom:1px solid #3A3630; }
  table.gl-plan td { padding:7px 10px; border-bottom:1px solid #22201C; color:#D6D0C6; }
  table.gl-plan tr.is-now td { color:var(--green); font-weight:700; }
  table.gl-plan tr.is-bypass { background:rgba(229,103,90,.10); }
  table.gl-plan tr:hover { background:rgba(255,255,255,.03); }
  .gl-soc-mini { display:flex; align-items:center; gap:6px; }
  .gl-soc-mini-track { width:56px; height:7px; border-radius:4px; background:#141311;
                        border:1px solid var(--line); overflow:hidden; flex:0 0 auto; }
  .gl-soc-mini-fill { height:100%; border-radius:0; background:var(--ink); }

  /* ---- static Action legend (plain reference table, not a hover) ---- */
  table.gl-legend-table { width:100%; border-collapse:collapse; font-size:12px; margin:10px 0 16px; }
  table.gl-legend-table td { padding:6px 10px; border-bottom:1px solid #22201C; color:var(--dim); vertical-align:top; }
  table.gl-legend-table td:first-child { white-space:nowrap; width:1%; }

  /* ---- power circuits (Forecast tab) - horizontal bars, not vertical:
     circuit names are arbitrary-length (whatever the user renamed the
     entity to, or the raw entity_id if they haven't), which cramped and
     truncated badly as x-axis labels under vertical bars the way the
     other .gl-bars charts do it. A label-beside-its-own-bar layout has
     nowhere to run out of room the same way. ---- */
  .gl-circuits { display:flex; flex-direction:column; gap:8px; margin-top:10px; }
  .gl-circuit-row { display:grid; grid-template-columns:minmax(90px,180px) 1fr 60px 72px;
          align-items:center; gap:10px; font-size:13px; }
  .gl-circuit-row.gl-circuit-head { color:var(--dim); font-size:12px; letter-spacing:.6px;
          text-transform:uppercase; padding-bottom:2px; border-bottom:1px solid #3A3630; }
  .gl-circuit-name { color:#D6D0C6; overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
  .gl-circuit-bar-track { height:10px; background:#141311; border:1px solid var(--line);
          border-radius:5px; overflow:hidden; }
  .gl-circuit-bar-fill { height:100%; background:var(--cyan);
          border-radius:5px; }
  .gl-circuit-val { text-align:right; font-variant-numeric:tabular-nums; color:#D6D0C6; }
  /* Bill breakdown row - same name/bar/value sub-styles as .gl-circuit-row
     above, but its own 5-column grid (adds a Cost column) rather than
     widening the shared class, which would also affect the live Power
     Circuits table that reuses it. */
  .gl-breakdown-row { display:grid; grid-template-columns:minmax(90px,180px) 1fr 64px 60px 52px;
          align-items:center; gap:10px; font-size:13px; }
  .gl-breakdown-row.gl-circuit-head { color:var(--dim); font-size:12px; letter-spacing:.6px;
          text-transform:uppercase; padding-bottom:2px; border-bottom:1px solid #3A3630; }

  /* ---- overview bypass banner + flow glow ---- */
  .gl-bypass-banner { display:flex; align-items:center; gap:8px; padding:10px 14px;
                       border-radius:10px; background:rgba(229,103,90,.14);
                       border:1px solid rgba(229,103,90,.4); color:#E5675A;
                       font-weight:700; font-size:13px; margin-bottom:14px;
                       animation:pillglow 1.8s ease-in-out infinite; }
  .flow-line.bypass { stroke:#E5675A !important; animation:flowwarn 1.3s ease-in-out infinite; }
  @keyframes flowwarn { 0%, 100% { opacity:1 } 50% { opacity:.35 } }

  /* ---- KPI sparklines + price coloring ---- */
  .gl-tile { position:relative; overflow:hidden; }
  .gl-spark { display:block; margin-top:6px; width:100%; height:22px; }
  .gl-tile .val.price-cheap { color:var(--green); }
  .gl-tile .val.price-mid { color:var(--amber); }
  .gl-tile .val.price-peak { color:var(--red); }

  /* ---- forecast: 3 stacked synced charts ---- */
  .gl-triad { position:relative; }
  .gl-triad-chart { display:block; width:100%; height:120px; margin-bottom:2px; cursor:crosshair; }
  .gl-timeline-chart { display:block; width:100%; height:20px; background:#141311;
                        border:1px solid var(--line); border-radius:4px; }
  .gl-triad-guide { stroke:var(--ink); stroke-width:1; opacity:0; pointer-events:none; }
  .gl-triad-label { position:absolute; left:0; top:0; font-size:12px; letter-spacing:1px;
                     text-transform:uppercase; color:var(--dim); pointer-events:none; }
  .gl-triad-tooltip { position:absolute; top:4px; transform:translateX(-50%);
                       background:#141311; border:1px solid var(--line); border-radius:8px;
                       padding:8px 10px; font-size:12px; color:#D6D0C6; white-space:nowrap;
                       pointer-events:none; display:none; z-index:5; box-shadow:0 4px 16px rgba(0,0,0,.4); }
  .gl-triad-tooltip b { color:var(--ink); }

  /* ---- tariff bar visualizer ---- */
  .gl-tariff-list { max-width:480px; }
  .gl-tariff-row { display:grid; grid-template-columns:150px minmax(0,140px) 90px;
                    align-items:center; gap:8px; padding:5px 0; font-size:12px; }
  .gl-name-col { display:flex; flex-direction:column; gap:1px; min-width:0; }
  .gl-tariff-rates { color:var(--dim); font-size:12px; font-weight:400; line-height:1.35;
                      white-space:normal; }
  .gl-tariff-value-col { display:flex; flex-direction:column; align-items:flex-end; gap:0; }
  .gl-tariff-per-day { color:var(--dim); font-size:12px; }
  .gl-tariff-track { height:8px; border-radius:0; background:#141311;
                      border:1px solid var(--line); overflow:hidden; }
  .gl-tariff-fill { height:100%; border-radius:0; }
  .gl-tariff-row.is-best .gl-tariff-fill { background:var(--green); }
  .gl-tariff-row:not(.is-best) .gl-tariff-fill { background:var(--amber); }
  .gl-tariff-row.is-active .gl-name { color:var(--cyan); font-weight:700; }

  /* ---- entity discovery cards ---- */
  /* Capped max width (not the usual 1fr) - with only a handful of
     categories, "auto-fit" on a wide window stretches each card to fill
     one very wide, sparse-looking row instead of wrapping. Capping how
     wide a card can grow forces it onto multiple, more tightly-packed
     rows once there isn't room for another card at a sensible width. */
  .gl-ent-cards { display:grid; grid-template-columns:repeat(auto-fit,minmax(260px,340px)); gap:14px; }
  .gl-ent-card { background:#141311; border:1px solid var(--line); border-radius:12px; padding:14px 16px; }
  .gl-ent-card-h { display:flex; align-items:center; gap:8px; font-size:12px; font-weight:700;
                   letter-spacing:1px; text-transform:uppercase; color:var(--ink); margin-bottom:10px; }
  .gl-ent-card .gl-ent-row { border-bottom:1px solid #22201C; }
  .gl-ent-card .gl-ent-row:last-child { border-bottom:none; }

  /* ---- log severity ---- */
  .gl-log-row.is-warn { background:rgba(229,103,90,.08); border-radius:8px;
                         padding-left:8px; margin:0 -8px; }

  @media (max-width:640px) {
    .gl-nav-right { width:100%; justify-content:space-between; }
    .gl-log-ts { flex-basis:100px; }
    .gl-log-state { flex-basis:140px; }
    .gl-tariff-row { grid-template-columns:120px minmax(0,1fr) 80px; font-size:12px; }
  }

  /* ---- graphite theme: plain labels, hairlines, no glow ---- */
  body { font-size:14px; -webkit-font-smoothing:antialiased; }
  .gl-side-h, .gl-eyebrow, .gl-tile .lbl, .gl-bar .lbl, .gl-h, .gl-triad-label,
  table.gridlock-plan th, table.gl-plan th, .gl-circuit-row.gl-circuit-head,
  .gl-breakdown-row.gl-circuit-head, .gl-ent-card-h, .flow-node text.label {
    text-transform:none !important; letter-spacing:0 !important; }
  .gl-side { background:var(--bg); padding:24px 12px; }
  .gl-brand { font-weight:600; letter-spacing:-.01em; font-size:16px; padding:0 12px 20px; }
  .gl-side-h { font-size:12px; font-weight:500; opacity:1; padding:18px 12px 4px; }
  .gl-nav-btn { font-weight:400; font-size:14px; letter-spacing:0; border-radius:4px; color:#B3ADA3; min-height:36px; }
  .gl-nav-btn.active { color:var(--ink); background:#22201C; box-shadow:inset 2px 0 0 var(--amber); }
  .gl-nav { background:var(--bg); padding:12px 32px; }
  .tab-page { padding:28px 32px 48px; }
  .gl-grid { margin-top:18px; }
  .gl-grid + .gl-grid { margin-top:0; }
  /* Overview figures: one compact strip, each tile only as wide as it needs. */
  .gl-strip { display:flex; flex-wrap:wrap; margin-top:18px; border-top:1px solid var(--line);
              border-bottom:1px solid var(--line); }
  .gl-strip .gl-tile { flex:1 1 auto; min-width:120px; padding:10px 22px 10px 16px; border-left:0;
                       border-right:1px solid var(--line); }
  .gl-strip .gl-tile:last-child { border-right:0; }
  .gl-strip .gl-tile .lbl { font-size:12px; margin-bottom:2px; }
  .gl-strip .gl-tile .val { font-size:18px; }
  .gl-strip .gl-tile .val[style*="font-size:16px"] { font-size:14px !important; padding-top:3px; }
  .gl-strip .gl-spark { width:96px; height:16px; margin-top:4px; }
  .gl-strip .gl-tile-car { flex:2 1 260px; }
  .gl-strip .gl-tile-car > div:not(.lbl):not(.val), .gl-strip .gl-tile-car label { font-size:12px !important; }
  .flow-svg { max-width:1100px; }
  .gl, .gl-wrap { background:none; border:0; border-top:1px solid var(--line); border-radius:0;
                  padding:24px 0 8px; margin-bottom:24px; }
  .tab-page > .gl:first-child, .tab-page > .gl-wrap:first-child { border-top:0; padding-top:0; }
  .gl-h { font-size:16px; font-weight:600; color:var(--ink); margin-bottom:12px; }
  .gl-sub { font-size:13px; }
  .gl-state { font-size:30px; font-weight:500; letter-spacing:-.02em; }
  .gl-reason { font-size:15px; color:var(--dim); }
  .gl-dot { display:none; }
  .gl-grid, .gl-hero { gap:0; border-top:1px solid var(--line); }
  .gl-tile { background:none; border:0; border-radius:0; border-left:1px solid var(--line);
             padding:16px 20px 14px; overflow:visible; }
  .gl-tile .lbl { font-size:13px; margin-bottom:6px; }
  .gl-tile .val { font-weight:500; }
  .gl-bar .lbl { font-size:13px; }
  .gl-track, .gl-soc-mini-track, .gl-circuit-bar-track, .gl-tariff-track { border:0; border-radius:0; background:var(--line); }
  .gl-track { height:4px; overflow:visible; }
  .gl-fill, .gl-circuit-bar-fill { border-radius:0; }
  .gl-target { top:-4px; bottom:-4px; }
  .gl-bar-fill { border-radius:0; }
  .gl-more-btn { border-radius:4px; color:var(--amber); font-size:14px; font-weight:500; min-height:40px; }
  .gl-more-btn:hover { background:#22201C; }
  .gl-segmented { border-radius:4px; background:var(--bg); }
  .gl-seg-btn { font-size:13px; font-weight:500; letter-spacing:0; border-radius:3px; min-height:32px; }
  .gl-seg-btn.active[data-mode] { background:#2B2824; color:var(--ink); box-shadow:inset 0 -2px 0 var(--amber); }
  .gl-btn-sm { border-radius:4px; font-size:12px; }
  .gl-inp { border-radius:4px; font-size:13px; }
  .gl-weather { font-size:13px; }
  .gl-solar-pill, .gl-storm-pill { background:none; border:0; padding:4px 0; font-size:13px; font-weight:400;
                                   letter-spacing:0; color:var(--dim) !important; animation:none; }
  .gl-storm-pill.clear::before, .gl-storm-pill.active::before { content:''; width:8px; height:8px; display:inline-block; }
  .gl-storm-pill.clear::before { background:var(--green); }
  .gl-storm-pill.active { color:var(--ink) !important; }
  .gl-storm-pill.active::before { background:var(--red); }
  .gl-pill { border-left:0; border-radius:0; background:none !important; padding:2px 0; font-size:13px;
             font-weight:500; letter-spacing:0; gap:7px; animation:none !important; box-shadow:none !important; }
  .gl-pill::before { content:''; width:8px; height:8px; background:currentColor; flex:0 0 auto; }
  .gl-pill-eco { color:#B3ADA3; }
  .gl-bypass-banner { border-radius:0; background:rgba(229,103,90,.08); border:0; border-left:2px solid var(--red);
                      color:var(--ink); font-weight:500; animation:none; }
  .flow-line.active, .flow-dot, .flow-pulse, .flow-hub.active { filter:none; }
  .flow-node.active circle.ring { animation:none; }
  table.gridlock-plan th, table.gl-plan th { font-size:12px; font-weight:400; font-family:var(--sans); border-bottom-color:var(--line); }
  table.gl-plan tr.is-now td, table.gridlock-plan tr:first-child td { color:var(--ink); font-weight:500; }
  table.gl-plan tr.is-now td:first-child { box-shadow:inset 2px 0 0 var(--amber); }
  .gl-ent-card { border-radius:0; background:none; border:0; border-top:1px solid var(--line); padding:14px 0; }
  .gl-ent-card-h { font-size:14px; font-weight:600; }
  .gl-triad-tooltip { border-radius:4px; box-shadow:none; }
  .gl-log-row.is-warn { border-radius:0; }
  .gl-legend-dot { border-radius:0; }
  details > summary { min-height:32px; }
  /* GridWarm: what it's doing and why */
  .gw-why { margin-top:18px; }
  .gw-why > p { margin:8px 0 0; max-width:120ch; font-size:15px; line-height:1.5; }
  .gw-bal { display:flex; height:54px; margin-top:6px; color:var(--bg); font-size:13px; }
  .gw-bal > div { padding:6px 10px; min-width:0; overflow:hidden; white-space:nowrap; text-overflow:ellipsis; }
  .gw-bal .num { font-size:15px; font-weight:500; }
  .gw-why .lbl { font-size:13px; color:var(--dim); margin-top:16px; }
  .gw-why details { margin-top:14px; }
  .gw-why summary { cursor:pointer; color:var(--dim); font-size:14px; }
  .gw-why dl { display:grid; grid-template-columns:minmax(0,14em) minmax(0,1fr); margin:10px 0 0; border-top:1px solid var(--line); font-size:14px; }
  .gw-why dt, .gw-why dd { margin:0; padding:9px 0; border-bottom:1px solid var(--line); }
  .gw-why dt { color:var(--dim); }
  .gw-next { font-size:15px; color:var(--dim); }
  /* Rooms with their own radiator valve: one line each */
  .gw-rooms { margin-top:26px; }
  .gw-room { display:grid; grid-template-columns:1.2fr .7fr 1.4fr 2.4fr; gap:8px 16px; align-items:center;
             border-top:1px solid var(--line); padding:14px 0; font-size:15px; }
  .gw-room:last-child { border-bottom:1px solid var(--line); }
  .gw-room-name { font-weight:600; }
  .gw-room-temp { font-size:22px; }
  .gw-room-doing { color:var(--dim); }
  @media (max-width:640px) { .gw-room { grid-template-columns:1fr 1fr; } .gw-room > :nth-child(n+3) { grid-column:1 / -1; } }
  @media (max-width:640px) { .gw-why dl { grid-template-columns:1fr; } .gw-why dt { border:0; padding-bottom:0; } .gw-why dd { padding-top:2px; } }
  /* GridWarm schedule + trust panel */
  .gw-sched { margin-top:20px; display:flex; flex-direction:column; gap:18px; }
  .gw-head { font-size:22px; font-weight:500; letter-spacing:-.01em; }
  .gw-figs { display:flex; flex-wrap:wrap; border-top:1px solid var(--line); border-bottom:1px solid var(--line); }
  .gw-fig { flex:1 1 auto; padding:10px 26px 10px 16px; border-right:1px solid var(--line); }
  .gw-fig:last-child { border-right:0; }
  .gw-fig .lbl { font-size:12px; color:var(--dim); }
  .gw-fig .val { font-size:19px; margin-top:2px; }
  .gw-grid { display:grid; grid-template-columns:120px minmax(0,1fr); column-gap:16px; row-gap:10px; align-items:center; }
  .gw-grid .lbl { font-size:12px; color:var(--dim); }
  .gw-row-l { font-size:14px; }
  .gw-track { position:relative; height:54px; background:var(--panel); }
  .gw-track-price { height:26px; }
  .gw-price { position:absolute; top:0; bottom:0; overflow:hidden; }
  .gw-price span { position:absolute; left:8px; top:5px; font-size:12px; color:var(--bg); white-space:nowrap; }
  .gw-block { position:absolute; top:0; bottom:0; padding:6px 8px; box-sizing:border-box; overflow:hidden; color:var(--bg); font-size:12px; }
  .gw-block > div { white-space:nowrap; overflow:hidden; text-overflow:ellipsis; }
  .gw-block > .num { font-weight:500; }
  .gw-run { position:absolute; bottom:0; height:10px; background:var(--bg); opacity:.55; pointer-events:none; }
  .gw-legend i.gw-run-key { background:linear-gradient(to top, color-mix(in srgb, var(--bg) 55%, var(--green)) 50%, var(--green) 50%); }
  .gw-marks { position:relative; height:22px; }
  .gw-mark { position:absolute; top:2px; transform:translateX(-50%); font-size:13px; white-space:nowrap; }
  .gw-ticks { display:flex; justify-content:space-between; font-size:12px; color:var(--dim); border-top:1px solid var(--line); padding-top:6px; }
  .gw-hdr-gap { width:22px; }
  .fc-chart { height:70px; }
  .fc-svg { position:absolute; inset:0; width:100%; height:100%; display:block; }
  .fc-day { position:absolute; top:0; bottom:0; border-left:1px dashed #3A3631; }
  .fc-watch .gw-fig .lbl span { font-family:inherit; }
  .gw-rest { position:absolute; top:0; bottom:0; display:flex; align-items:center; justify-content:center; color:var(--dim); font-size:12px; }
  .gw-tbh { position:absolute; bottom:0; height:8px; background:var(--red); z-index:1; }
  .gw-legend { display:flex; flex-wrap:wrap; gap:16px; font-size:12px; color:var(--dim); align-items:center; }
  .gw-legend i { display:inline-block; width:10px; height:10px; margin-right:6px; vertical-align:-1px; }
  .gw-legend-end { margin-left:auto; }
  .gw-built { margin-top:14px; }
  .gw-built summary { cursor:pointer; color:var(--dim); font-size:13px; }
  .gw-built table { margin-top:8px; }
  .gw-past { opacity:.5; }
  .gw-now { position:absolute; top:-4px; bottom:-4px; width:2px; background:var(--ink); z-index:2; }
  .gw-split { position:relative; height:16px; }
  .gw-split span { position:absolute; top:0; white-space:nowrap; }
  .gw-track-thin { height:18px; }
  .gw-ticks-abs { position:relative; height:24px; display:block; }
  .gw-ticks-abs span { position:absolute; top:0; }
  .gw-track-note { position:absolute; right:8px; top:50%; transform:translateY(-50%); }
  .gw-hp { margin-top:24px; display:flex; flex-direction:column; gap:10px; }
  .gw-lane { position:relative; height:18px; background:var(--panel); }
  .gw-grid-24 { row-gap:8px; }
  .gw-alert { border-top:1px solid var(--line); border-bottom:1px solid var(--line); padding:12px 0; margin-top:6px; }
  .gw-alert summary { cursor:pointer; display:flex; gap:12px; align-items:baseline; list-style:none; }
  .gw-alert summary::-webkit-details-marker { display:none; }
  .gw-alert summary > span:last-child { display:flex; flex-direction:column; gap:2px; }
  .gw-alert-dot { width:8px; height:8px; background:var(--amber); flex:none; }
  .gw-alert table { margin-top:10px; }
  .gw-folds { margin-top:20px; }
  .flow-grid { display:grid; grid-template-columns:repeat(3, minmax(0,1fr)); border-top:1px solid var(--line); margin-top:8px; }
  .flow-cell { padding:10px 8px; border-bottom:1px solid var(--line); border-right:1px solid var(--line); }
  .flow-cell:nth-child(3n) { border-right:0; }
  .flow-cell .lbl { font-size:12px; color:var(--dim); }
  .flow-cell .lbl i { display:inline-block; width:8px; height:8px; margin-right:6px; vertical-align:0; }
  .flow-cell .val { font-size:18px; margin-top:2px; }
  .cop-top { display:flex; justify-content:space-between; align-items:baseline; gap:12px; }
  .cop-headline { font-size:19px; line-height:1.45; margin:10px 0 16px; color:var(--ink); }
  .cop-headline b { font-weight:600; }
  .gw-fig .lbl + .val + .lbl { margin-top:2px; }
  .cop-charts { display:grid; grid-template-columns:minmax(0,2fr) minmax(0,1fr); gap:0 28px; margin-top:22px; }
  .cop-charts > div { display:flex; flex-direction:column; gap:8px; }
  .cop-side { border-left:1px solid var(--line); padding-left:28px; }
  .cop-h { font-size:15px; color:var(--ink); }
  .cop-sec { margin-top:26px; display:flex; flex-direction:column; gap:8px; }
  .cop-bar-cell { width:28%; }
  .cop-bar { height:10px; background:#C46A28; }
  table.gl-plan tr.cop-total td { border-top:2px solid var(--line); color:var(--ink); font-weight:500; }
  .cop-settings { display:flex; flex-wrap:wrap; gap:14px; margin-top:10px; align-items:flex-end; }
  .cop-settings .field { display:flex; flex-direction:column; gap:4px; }
  .cop-inp { background:#141311; border:1px solid var(--line); color:var(--ink); border-radius:6px; padding:5px 8px; font-family:inherit; width:130px; }
  @media (max-width:900px) { .cop-charts { grid-template-columns:minmax(0,1fr); gap:22px; } .cop-side { border-left:0; padding-left:0; } }
  .gw-folds details { border-bottom:1px solid var(--line); padding-bottom:12px; }
  .gw-trust { display:flex; flex-wrap:wrap; gap:40px; margin-top:24px; padding-top:20px; border-top:1px solid var(--line); }
  .gw-trust > div { flex:1 1 380px; min-width:0; }
  .gw-verdict { border-left:2px solid var(--dim); padding:4px 0 4px 14px; display:flex; flex-direction:column; gap:4px; font-size:15px; }
  .gw-verdict .lbl { font-size:13px; line-height:1.5; color:var(--dim); }
  .gw-verdict.bad { border-left-color:var(--red); }
  .gw-verdict.warn { border-left-color:var(--amber); }
  .gw-verdict.good { border-left-color:var(--green); }
  table.gw-model { width:100%; border-collapse:collapse; font-size:14px; }
  table.gw-model th { font-weight:400; font-size:12px; color:var(--dim); text-align:left; padding:6px 12px 6px 0; border-bottom:1px solid var(--line); }
  table.gw-model td { padding:10px 12px 10px 0; border-bottom:1px solid #22201C; }

  /* ---- phone (under 700px, same limit as isPhone()): bottom tabs, a
     one-line header, everything in one column. Last, so it wins. ---- */
  .ph-tabs, .ph-back, .ph-sub { display:none; }
  @media (max-width:699px) {
    .gl-side, .gl-scrim, .gl-menu-btn { display:none; }
    .gl-shell { display:block; }
    .gl-nav { flex-wrap:nowrap; align-items:center; gap:8px; height:52px; padding:0 16px; }
    .ph-back { display:inline-flex; align-items:center; gap:6px; background:none; border:0; padding:0; color:var(--ink);
               font:600 17px var(--sans); min-height:44px; white-space:nowrap; }
    .ph-back svg { display:none; margin-left:-6px; }
    .ph-back.can-go { cursor:pointer; }
    .ph-back.can-go svg { display:block; }
    .gl-nav-right { width:auto; flex:1; justify-content:flex-end; flex-wrap:nowrap; gap:14px; font-size:13px; color:var(--dim); }
    .ph-status { display:inline-flex; align-items:center; gap:6px; background:none; border:0; padding:0; min-height:44px;
                 color:var(--dim); font:400 13px var(--sans); cursor:pointer; white-space:nowrap; }
    .ph-status i, .ph-key i { width:8px; height:8px; flex:none; display:inline-block; }
    .ph-status.on { color:var(--ink); font-weight:500; }
    .ph-tabs { display:flex; position:fixed; left:0; right:0; bottom:0; z-index:20; background:var(--panel);
               border-top:1px solid var(--line); padding-bottom:env(safe-area-inset-bottom, 0px); }
    .ph-tab { flex:1; min-width:0; height:60px; display:flex; flex-direction:column; align-items:center; justify-content:center;
              gap:3px; background:none; border:0; border-top:2px solid transparent; padding:0; color:var(--dim);
              font:500 12px var(--sans); cursor:pointer; -webkit-tap-highlight-color:transparent; }
    .ph-tab svg { stroke:currentColor; }
    .ph-tab.active { color:var(--ink); border-top-color:var(--amber); }
    .ph-tab.active svg { stroke:var(--amber); }
    .tab-page { padding:16px 16px calc(84px + env(safe-area-inset-bottom, 0px)); }
    .gl, .gl-wrap { padding:18px 0 4px; margin-bottom:18px; }

    /* Two pages under one tab */
    .ph-sub { display:flex; margin:-16px -16px 14px; border-bottom:1px solid var(--line); }
    .ph-sub button { flex:1; height:44px; background:none; border:0; border-bottom:2px solid transparent; color:var(--dim);
                     font:500 14px var(--sans); cursor:pointer; }
    .ph-sub button.active { color:var(--ink); border-bottom-color:var(--amber); }

    .ph-sub + .gl, .ph-sub + .gl-wrap { border-top:0; padding-top:0; }
    #app { overflow-x:clip; }
    #app b, #app code { overflow-wrap:anywhere; }

    /* Blocks of the phone pages */
    .ph-head { margin:0; font-size:23px; font-weight:500; line-height:1.2; letter-spacing:-.01em; }
    .ph-dim { color:var(--dim); margin-top:5px; line-height:1.45; }
    .ph-bleed { margin-left:-16px; margin-right:-16px; }
    .ph-sec { border-top:1px solid var(--line); padding:12px 0 14px; }
    .ph-row { display:flex; justify-content:space-between; align-items:baseline; gap:12px; }
    .ph-row > b { font-weight:600; }
    .ph-row > span { color:var(--dim); font-size:13px; }
    .ph-figs { display:grid; grid-template-columns:repeat(6, minmax(0,1fr)); margin:0 -16px; }
    .ph-fig { grid-column:span 2; border-top:1px solid var(--line); border-right:1px solid var(--line); padding:9px 6px 9px 16px; }
    .ph-fig:nth-child(3n), .ph-fig:last-child { border-right:0; }
    .ph-fig:last-child:nth-child(3n+1) { grid-column:span 6; }
    .ph-fig:last-child:nth-child(3n+2), .ph-fig:nth-last-child(2):nth-child(3n+1) { grid-column:span 3; }
    .ph-fig .lbl { font-size:12px; color:var(--dim); }
    .ph-fig .val { font-size:18px; line-height:1.3; overflow-wrap:anywhere; }
    .ph-chart { position:relative; background:var(--panel); margin-top:8px; overflow:hidden; }
    .ph-chart svg { position:absolute; inset:0; width:100%; height:100%; display:block; }
    .ph-band { position:absolute; top:0; bottom:0; background:var(--cyan); opacity:.2; }
    .ph-bandl { position:absolute; top:1px; padding-left:3px; font-size:12px; color:var(--cyan); white-space:nowrap; }
    .ph-ticks { position:relative; height:18px; margin-top:3px; font-size:12px; color:var(--dim); white-space:nowrap; }
    .ph-ticks span { position:absolute; top:0; }
    .ph-run { position:absolute; top:0; bottom:0; }
    .ph-key { display:flex; flex-wrap:wrap; gap:4px 14px; font-size:13px; color:var(--dim); }
    .ph-key span { display:inline-flex; align-items:center; gap:6px; }
    .ph-link { display:flex; align-items:center; justify-content:space-between; gap:12px; width:100%; min-height:52px; padding:8px 0;
               background:none; border:0; border-top:1px solid var(--line); color:var(--ink); font:500 15px var(--sans);
               text-align:left; cursor:pointer; }
    .ph-link small { display:block; color:var(--dim); font-size:13px; font-weight:400; }
    .ph-link svg { flex:none; }
    .ph-group { font-size:13px; color:var(--dim); padding:18px 0 6px; }

    /* The car lines on Now */
    .ph-car { border-top:1px solid var(--line); padding:12px 0; }
    .ph-car .gl-tile { padding:0; border:0; }
    .ph-car label { min-height:44px; font-size:14px !important; gap:10px !important; margin-top:0 !important; }

    /* The plan as steps */
    .ph-day { padding:14px 0 7px; font-weight:600; }
    .ph-step { margin:0 -16px; border-top:1px solid var(--line); }
    .ph-step > summary { display:flex; align-items:center; gap:12px; padding:9px 16px; min-height:56px; cursor:pointer; list-style:none; }
    .ph-step > summary::-webkit-details-marker { display:none; }
    .ph-step[open] { background:var(--panel); }
    .ph-step .bar { flex:none; width:4px; height:36px; }
    .ph-step .when { flex:none; width:46px; }
    .ph-step .what { flex:1; min-width:0; font-weight:500; font-size:15px; }
    .ph-step .what small { display:block; font-weight:400; font-size:13px; color:var(--dim); }
    .ph-step > summary > svg { flex:none; }
    .ph-step[open] > summary > svg { transform:rotate(180deg); }
    /* Any wide table: one line a row, tap for the rest (phoneTables) */
    .pt { font-family:var(--mono); font-size:13px; }
    .pt-line { display:grid; grid-template-columns:minmax(0,1.35fr) repeat(var(--n), minmax(0,1fr)) 12px; gap:0 8px; align-items:center; }
    .pt-line > * { text-align:right; overflow-wrap:anywhere; }
    .pt-line > :first-child { text-align:left; }
    .pt-line > :first-child small { display:block; font:400 12px var(--sans); color:var(--green); }
    .pt-line > svg { justify-self:end; }
    .pt-line div:not(.gl-soc-mini), .pt-line .lbl { display:none; }
    .pt-line .gl-soc-mini { justify-content:flex-end; }
    .pt-line .gl-soc-mini span { font-size:13px !important; }
    .pt-one .pt-line { grid-template-columns:minmax(0,1fr) auto 12px; }
    .pt-one .pt-line > :first-child { font-family:var(--sans); }
    .pt-head { font:400 12px var(--sans); color:var(--dim); padding:6px 0; }
    .pt-row { border-top:1px solid var(--line); }
    .pt > .pt-row:last-child { border-bottom:1px solid var(--line); }
    #app .pt-row > .pt-line { min-height:44px; cursor:pointer; list-style:none; align-content:center; }
    #app div.pt-row > .pt-line { cursor:default; }
    .pt-row > .pt-line::-webkit-details-marker { display:none; }
    .pt-row[open] > .pt-line svg { transform:rotate(180deg); }
    .pt-row.is-total { font-weight:500; }
    .pt-more { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); gap:10px 16px; padding:4px 0 14px; }
    .pt-more > div { overflow-wrap:anywhere; }
    .pt-more > .wide { grid-column:1 / -1; }
    .pt-more > div > small { display:block; font:400 12px var(--sans); color:var(--dim); }
    .pt-more a { display:inline-flex; align-items:center; min-height:44px; }
    .ph-step .pt { padding:0 16px 8px 32px; }
    .ph-step .pt > .pt-row:last-child { border-bottom:0; }
    .ph-fold > summary { min-height:52px; display:flex; align-items:center; border-top:1px solid var(--line); font-weight:500; font-size:15px; cursor:pointer; }

    /* Heat */
    .ph-temp { display:flex; justify-content:space-between; align-items:flex-end; gap:12px; border-top:1px solid var(--line); padding:14px 0; margin-top:14px; }
    .ph-temp .big { font-size:46px; line-height:1.15; }
    .ph-temp .tgt { font-size:26px; line-height:1.3; }
    .ph-temp .lbl { font-size:13px; color:var(--dim); }
    .ph-temp > div:last-child { text-align:right; }
    .ph-lane { position:relative; height:44px; background:var(--panel); margin-top:8px; overflow:hidden; }
    .ph-lane + .ph-lane { height:8px; margin-top:0; }

    /* Shared pieces, resized for a thumb */
    .gl-stepper { gap:8px; margin-left:0; }
    .gl-stepper button { width:52px; height:48px; font-size:24px; border-color:#4A453E; }
    .gl-btn-sm, a.gl-btn-sm { min-height:44px; padding:0 14px !important; margin-left:0; font-size:14px; display:inline-flex;
                              align-items:center; justify-content:center; text-decoration:none; }
    .gl-more-btn { min-height:44px; }
    .gl-segmented { display:flex !important; width:100%; padding:0; }
    .gl-seg-btn { flex:1; min-height:44px; padding:0 4px; font-size:14px; }
    #app input:not([type=checkbox]):not([type=radio]), #app select { font-size:16px !important; min-height:44px; max-width:100%; }
    #app input[type=checkbox] { width:22px; height:22px; flex:none; accent-color:var(--amber); }
    #app details > summary { min-height:44px; align-content:center; }
    .gl-sub { margin-top:0; line-height:1.45; }

    /* Tiles: always two to a row, a lone last one the full width */
    .gl-grid, .gl-hero { grid-template-columns:repeat(2, minmax(0,1fr)); margin-left:-16px !important; margin-right:-16px !important; }
    .gl-grid .gl-tile, .gl-hero .gl-tile { border-left:0; border-bottom:1px solid var(--line); padding:12px 10px 12px 16px; overflow-wrap:anywhere; }
    .gl-grid .gl-tile:nth-child(odd), .gl-hero .gl-tile:nth-child(odd) { border-right:1px solid var(--line); }
    .gl-grid .gl-tile:last-child:nth-child(odd), .gl-hero .gl-tile:last-child:nth-child(odd) { grid-column:1 / -1; border-right:0; }
    .gw-figs { display:grid; grid-template-columns:repeat(2, minmax(0,1fr)); margin:0 -16px; }
    .gw-fig { padding:10px 10px 10px 16px; border-bottom:1px solid var(--line); }
    .gw-fig:nth-child(even) { border-right:0; }
    .gw-fig:last-child:nth-child(odd) { grid-column:1 / -1; }
    .flow-grid { margin:0 -16px; }
    .flow-wrap { margin:14px -16px 0; padding:0; }
    .flow-cell { padding:9px 6px 9px 16px; }

    /* Timelines: the name above the lane, not squeezing it from the left */
    .gw-grid { grid-template-columns:minmax(0,1fr); row-gap:6px; }
    .gw-grid > div:empty { display:none; }
    .gw-ticks-abs span:nth-child(even) { display:none; }

    .gl-scroll { max-height:none; overflow:visible; }

    /* Log, tariffs, circuits, entities: stacked instead of columns */
    .gl-log-row { display:grid; grid-template-columns:8px minmax(0,1fr) auto; gap:2px 10px; padding:11px 0; }
    .gl-log-state { grid-column:2; grid-row:1; }
    .gl-log-ts { grid-column:3; grid-row:1; }
    .gl-log-reason { grid-column:2 / -1; overflow-wrap:anywhere; }
    .gl-tariff-list { max-width:none; }
    .gl-tariff-row { grid-template-columns:minmax(0,1fr) auto; gap:6px 12px; padding:12px 0; border-bottom:1px solid var(--line); font-size:14px; }
    .gl-tariff-value-col { grid-column:2; grid-row:1; }
    .gl-tariff-track { grid-column:1 / -1; }
    .gl-circuit-row { grid-template-columns:minmax(0,1fr) 56px 72px; }
    .gl-circuit-row > :nth-child(2) { display:none; }
    .gl-breakdown-row { grid-template-columns:minmax(0,1fr) 58px 76px 38px; }
    .gl-breakdown-row > :nth-child(2) { display:none; }
    .gl-ent-cards { grid-template-columns:minmax(0,1fr); }
    .gl-ent-label { flex-basis:120px; }
    .gw-trust { gap:20px; }
    .gw-trust > div { flex-basis:100%; }
    table.gw-model td, table.gw-model th { padding-right:8px; }
    .gw-room { grid-template-columns:minmax(0,1fr) auto; }
    .gw-room > :nth-child(3) { grid-column:1 / -1; display:flex; align-items:center; gap:8px; }
    .gw-room .gl-stepper { margin-left:auto; }
    .cop-top { flex-wrap:wrap; }
  }
</style>
</head>
<body>
<div class="gl-shell">
<aside class="gl-side" id="gl-side" aria-label="Sections">
  <div class="gl-brand">GridLock</div>
  <button class="gl-nav-btn" data-tab="overview">Overview</button>
  <div class="gl-side-h">Energy</div>
  <button class="gl-nav-btn" data-tab="plan">Plan</button>
  <button class="gl-nav-btn" data-tab="forecast">Forecast</button>
  <button class="gl-nav-btn" data-tab="solar">Solar</button>
  <div class="gl-side-h">Home</div>
  <button class="gl-nav-btn" data-tab="gridwarm" id="gl-nav-gridwarm" style="display:none">GridWarm</button>
  <button class="gl-nav-btn" data-tab="cop" id="gl-nav-cop" style="display:none">Heat pump COP</button>
  <button class="gl-nav-btn" data-tab="flex">Flex loads</button>
  <button class="gl-nav-btn" data-tab="circuits" id="gl-nav-circuits" style="display:none">Circuits</button>
  <div class="gl-side-h">Money</div>
  <button class="gl-nav-btn" data-tab="billing">Billing</button>
  <button class="gl-nav-btn" data-tab="tariffs">Tariffs</button>
  <div class="gl-side-h">System</div>
  <button class="gl-nav-btn" data-tab="warranty">Warranty</button>
  <button class="gl-nav-btn" data-tab="notify">Notifications</button>
  <button class="gl-nav-btn" data-tab="entities">Entities</button>
  <button class="gl-nav-btn" data-tab="log">Log</button>
</aside>
<div class="gl-scrim" onclick="toggleSide(false)"></div>
<div class="gl-main">
<nav class="gl-nav">
  <button class="gl-menu-btn" onclick="toggleSide()" aria-label="Menu" aria-controls="gl-side">
    <svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 6h16M4 12h16M4 18h16"/></svg>
    <span id="gl-nav-title">Overview</span>
  </button>
  <button class="ph-back" id="ph-back" onclick="phoneBack()"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg><span id="ph-title">Now</span></button>
  <div class="gl-nav-right" id="gl-nav-right"></div>
</nav>
<div id="app">Loading...</div>
</div>
</div>
<nav class="ph-tabs" aria-label="Pages">
  <button class="ph-tab" data-go="overview" onclick="selectTab('overview')"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 11l8-7 8 7v9H4z"/></svg>Now</button>
  <button class="ph-tab" data-go="plan" onclick="selectTab('plan')"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19V9M10 19V5M16 19v-7M21 19H3"/></svg>Plan</button>
  <button class="ph-tab" data-go="gridwarm" onclick="selectTab('gridwarm')" id="ph-tab-heat" style="display:none"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M12 3c4 5 6 7 6 11a6 6 0 0 1-12 0c0-4 2-6 6-11z"/></svg>Heat</button>
  <button class="ph-tab" data-go="billing" onclick="selectTab('billing')"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M17 7a4 4 0 0 0-8 1v11M6 13h8M6 19h12"/></svg>Money</button>
  <button class="ph-tab" data-go="more" onclick="selectTab('more')"><svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 6h16M4 12h16M4 18h16"/></svg>More</button>
</nav>
<script>
let currentTab = 'overview';
let latestPlanTable = { columns: [], rows: [] };
let latestStatus = null;
function csvCell(v) {
  if (v === null || v === undefined) return '';
  const s = String(v);
  return /[",\n]/.test(s) ? '"' + s.replace(/"/g, '""') + '"' : s;
}
// Field name -> friendly CSV header, in the exact order gridlock.py's
// plan_table.columns lists them - driven by that list rather than a
// separately hand-maintained one, so the two can't drift apart.
const PLAN_CSV_HEADERS = {
  slot: 'Slot', import_p: 'Import (p)', export_p: 'Export (p)', pv_kwh: 'PV (kWh)',
  load_kwh: 'Load (kWh)', grid_kwh: 'Grid (kWh)', charge_kwh: 'Charge (kWh)',
  battery_kwh: 'Battery (kWh)',
  action: 'Action', ev_kwh: 'EV (kWh)', dispatch: 'EV dispatch slot',
  saving_session: 'Saving session', power_up_session: 'Power Up session',
  free_electricity: 'Free electricity',
  session_reward_p: 'Session reward (p)', session_baseline_kwh: 'Session baseline (kWh)',
  session_export_baseline_kwh: 'Session export baseline (kWh)',
  soc_pct: 'SoC (%)',
  cost_delta_p: 'Grid cost delta (p)', total_gbp: 'Grid total (£)',
  import_rank: 'Import rank', export_rank: 'Export rank',
  heatpump_kwh: 'Heat pump kWh (planned, part of Load)',
};
function downloadPlanCsv() {
  const cols = latestPlanTable.columns || [];
  const rows = latestPlanTable.rows || [];
  if (!rows.length) return;
  const header = cols.map(c => PLAN_CSV_HEADERS[c] || c);
  const lines = [header.map(csvCell).join(',')];
  rows.forEach(row => lines.push(row.map(csvCell).join(',')));
  const blob = new Blob([lines.join('\n')], { type: 'text/csv' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `gridlock-plan-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '-')}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);
}
function toggleSide(open) {
  const shell = document.querySelector('.gl-shell');
  if (shell) shell.classList.toggle('side-open', open === undefined ? !shell.classList.contains('side-open') : open);
}
document.addEventListener('keydown', (e) => { if (e.key === 'Escape') toggleSide(false); });
// ---- Phone layout ----
// Same limit as the phone block in the stylesheet and renderFlow's own.
const PHONE_MQ = window.matchMedia('(max-width:699px)');
const isPhone = () => PHONE_MQ.matches;
// Which bottom tab each page belongs to; anything not listed is under More.
const PHONE_TAB = { overview: 'overview', plan: 'plan', gridwarm: 'gridwarm', cop: 'gridwarm', billing: 'billing', tariffs: 'billing' };
const PHONE_TITLE = { overview: 'Now', gridwarm: 'Heat', cop: 'Heat', billing: 'Money', tariffs: 'Money', more: 'More' };
function phoneNav(tab) {
  const group = PHONE_TAB[tab] || 'more', btn = document.querySelector(`.gl-nav-btn[data-tab="${tab}"]`);
  document.querySelectorAll('.ph-tab').forEach(b => {
    b.classList.toggle('active', b.dataset.go === group);
    if (b.dataset.go === group) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current');
  });
  document.getElementById('ph-title').textContent = PHONE_TITLE[tab] || (btn ? btn.textContent : 'GridLock');
  document.getElementById('ph-back').classList.toggle('can-go', group === 'more' && tab !== 'more');
}
function phoneBack() { if (!PHONE_TAB[currentTab] && currentTab !== 'more') selectTab('more'); }
function selectTab(tab) {
  if (tab === 'more' && !isPhone()) tab = 'overview';
  const moved = tab !== currentTab;
  currentTab = tab;
  phoneNav(tab);
  if (moved && isPhone()) window.scrollTo(0, 0);
  const btn = document.querySelector(`.gl-nav-btn[data-tab="${tab}"]`);
  const title = document.getElementById('gl-nav-title');
  if (btn && title) title.textContent = btn.textContent;
  toggleSide(false);
  document.querySelectorAll('.gl-nav-btn').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
  document.querySelectorAll('.ph-sub button').forEach(b => b.classList.toggle('active', b.dataset.sub === tab));
  document.querySelectorAll('.tab-page').forEach(p => p.style.display = (p.dataset.tab === tab) ? '' : 'none');
  if (tab === 'gridwarm') loadGridwarmEntities();
  if (tab === 'flex') loadFlexEntities();
  if (tab === 'notify') loadNotifyServices();
}
document.querySelectorAll('.gl-nav-btn').forEach(b => b.addEventListener('click', () => selectTab(b.dataset.tab)));
function dotColor(state) {
  if (state.includes('Storm') || state.includes('Rota')) return 'var(--red)';
  if (state.includes('Bypass')) return 'var(--amber)';
  if (state.includes('Charg')) return 'var(--green)';
  if (state.includes('Export') || state.includes('Session')) return 'var(--cyan)';
  if (['Disabled','unavailable','unknown'].includes(state)) return 'var(--red)';
  return 'var(--violet)';
}
// The engine's messages still use long dashes ("Storm Watch \u2014 Charging");
// shown here as a colon in a short label and a comma in a sentence.
function tidyText(v) {
  if (typeof v === 'string') {
    if (!/[\u2013\u2014\u2026]/.test(v)) return v;
    const mid = v.length <= 40 ? ': ' : ', ';
    return v.replace(/\s+[\u2014\u2013]\s+/g, mid).replace(/[\u2014\u2013]/g, '-').replace(/\u2026/g, '...');
  }
  if (Array.isArray(v)) return v.map(tidyText);
  if (v && typeof v === 'object') { for (const k in v) v[k] = tidyText(v[k]); }
  return v;
}
function esc(s) {
  return String(s).replace(/[&<>]/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;'}[c]));
}
// "Forced Bypass" only - the battery genuinely had nothing left to give
// and grid had to step in. Deliberately narrower than a bare "Bypass"
// substring match: gridlock.py also uses the plain label "Bypass" for the
// opposite, cost-optimal case (battery held back on purpose because
// importing is cheaper than cycling it), which must NOT trigger this
// warning treatment.
function isBypass(state) {
  return String(state || '').includes('Forced Bypass');
}
function isPlannedBypass(state) {
  return String(state || '').trim() === 'Bypass';
}
function isEvBypass(state) {
  return String(state || '').includes('EV/PV');
}
function isAxle(state) {
  return String(state || '').includes('Axle');
}
function renderRota(d) {
  const r = d.rota || {};
  const active = d.rota_state === 'Active';
  const tile = (lbl, val, sub, color) => `<div class="gl-tile"><div class="lbl">${lbl}</div><div class="val" style="font-size:16px${color ? ';color:' + color : ''}">${esc(val)}</div>${sub ? `<div style="color:var(--dim);font-size:12px;margin-top:4px">${esc(sub)}</div>` : ''}</div>`;
  const next = r.next_block_text ? `${r.next_block_text} to ${r.block_end_text}` : 'Not set';
  const mins = Number(r.minutes_to_block);
  const nextSub = r.next_block_text && mins > 0 ? `in ${mins >= 90 ? (mins / 60).toFixed(1) + ' h' : Math.round(mins) + ' min'}` : r.next_block_text ? 'in progress' : '';
  const hrs = r.battery_hours === null || r.battery_hours === undefined ? '-' : `~${Math.round(Number(r.battery_hours))} h`;
  const blocks = r.blocks_covered === null || r.blocks_covered === undefined ? '' : `${Number(r.blocks_covered).toFixed(1)} blocks of ${r.block_hours} h`;
  return `<div class="gl-grid">
    <div class="gl-tile" style="grid-column:1/-1">
      <div class="lbl">Status</div>
      <div class="val" style="font-size:18px;color:${active ? 'var(--red)' : 'var(--green)'}">${esc(d.rota_state)}</div>
      <div style="color:var(--dim);font-size:12px;margin-top:4px">${esc(active ? (r.summary || d.rota_reason) : d.rota_reason)}</div>
      ${active ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${esc(d.rota_reason)}</div>` : ''}
    </div>
    ${tile('Next block', next, nextSub)}
    ${tile('Battery covers', hrs, blocks, r.covers_block === 'yes' ? 'var(--green)' : active ? 'var(--amber)' : '')}
    ${tile('Target', r.target_soc === undefined ? '-' : `${Math.round(Number(r.target_soc))}%`, r.battery_soc === undefined ? '' : `now ${Math.round(Number(r.battery_soc))}%`)}
    ${tile('Pre-heat', r.preheat_state || (r.preheat_enabled === 'off' ? 'off' : '-'), r.preheat_enabled === 'off' ? 'switched off (rota_preheat)' : '')}
  </div>`;
}
function isStormHold(state) {
  return String(state || '').includes('Storm');
}
// Action string (from plan_table, or the live row-0 label) -> pill badge.
function actionPill(action) {
  const a = String(action || '');
  if (isBypass(a)) return `<span class="gl-pill gl-pill-bypass">Bypass</span>`;
  if (isAxle(a)) return a.includes('Charg')
    ? `<span class="gl-pill gl-pill-charge">Axle charge</span>`
    : `<span class="gl-pill gl-pill-export">Axle export</span>`;
  if (isEvBypass(a)) return `<span class="gl-pill gl-pill-bypass-planned">EV/PV bypass</span>`;
  if (isPlannedBypass(a)) return `<span class="gl-pill gl-pill-bypass-planned">Bypass</span>`;
  if (isStormHold(a)) return `<span class="gl-pill gl-pill-storm">Storm hold</span>`;
  if (a.includes('Rota')) return `<span class="gl-pill gl-pill-storm">Rota Watch</span>`;
  if (a.includes('CHARGE') || a.includes('Charg')) return `<span class="gl-pill gl-pill-charge">Charge</span>`;
  if (a.includes('EXPORT') || a.includes('Export') || a.includes('Session')) return `<span class="gl-pill gl-pill-export">Export</span>`;
  const plain = a ? (a === a.toUpperCase() ? a.charAt(0) + a.slice(1).toLowerCase() : a) : 'Eco';
  return `<span class="gl-pill gl-pill-eco">${esc(plain)}</span>`;
}
// Static reference table for the Action column - a plain always-visible
// key instead of relying on hover, so the meaning of each pill (especially
// the two Bypass variants, easy to conflate) doesn't depend on finding it.
function actionLegendHtml() {
  const rows = [
    ['CHARGE', 'Grid charges the battery, a genuinely cheap/off-peak or dispatch slot.'],
    ['EXPORT', 'Battery discharges to sell, the export price clears the degradation cost.'],
    ['ECO', 'Self-consumption, load is covered by solar and/or the battery.'],
    ['Bypass', "Grid covers load directly and the battery is left alone on purpose, importing fresh at this cheap/off-peak rate is cheaper than cycling stored charge to avoid it. No extra wear, no loss."],
    ['EV/PV Bypass', 'The EV is charging: the battery is locked so it never feeds the car, and solar plus grid cover the house and car.'],
    ['Axle Event Export', 'An Axle grid event: the battery exports at full rate for the event payment. GridLock charges it beforehand on cheap rates.'],
    ['Forced Bypass', 'Grid had to cover load directly because the battery was already at its floor SoC with no solar to help, a genuine shortfall, not a planning choice.'],
    ['Storm Watch, Holding', 'A weather alert is active, Storm Watch overrides the normal plan entirely, charging to its target SoC and holding regardless of price.'],
    ['Rota Watch - Holding', 'UK rolling power cuts are announced: the battery is charged to full at any price and kept full between blocks, with no exports.'],
  ];
  return `<table class="gl-legend-table">${rows.map(([action, desc]) =>
    `<tr><td>${actionPill(action)}</td><td>${esc(desc)}</td></tr>`).join('')}</table>`;
}
let modeSwitchBusy = false;
async function setMode(mode) {
  if (modeSwitchBusy) return;
  modeSwitchBusy = true;
  document.querySelectorAll('.gl-seg-btn').forEach(b => b.disabled = true);
  try {
    await fetch('api/mode', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    });
  } catch (e) { /* surfaced on next refresh() if the engine never picks it up */ }
  setTimeout(() => { modeSwitchBusy = false; refresh(); }, 1500);
}
let gridwarmPauseBusy = false;
async function setGridwarmPause(pauseHelper, paused) {
  if (gridwarmPauseBusy) return;
  gridwarmPauseBusy = true;
  try {
    await fetch('api/gridwarm-pause', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ pause_helper: pauseHelper, paused }),
    });
  } catch (e) { /* surfaced on next refresh() if the engine never picks it up */ }
  setTimeout(() => { gridwarmPauseBusy = false; refresh(); }, 1500);
}
let gridwarmModeBusy = false;
async function setGridwarmMode(mode) {
  if (gridwarmModeBusy) return;
  gridwarmModeBusy = true;
  document.querySelectorAll('.gl-gridwarm-mode-btn').forEach(b => b.disabled = true);
  try {
    await fetch('api/gridwarm-mode', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode }),
    });
  } catch (e) { /* surfaced on next refresh() if the engine never picks it up */ }
  setTimeout(() => { gridwarmModeBusy = false; refresh(); }, 1500);
}
let zoneTargetBusy = false;
async function setZoneTarget(current) {
  if (zoneTargetBusy) return;
  const next = window.prompt('Target temperature for the house (°C):', Number(current).toFixed(1));
  if (next === null) return;  // cancelled
  const value = parseFloat(next);
  if (!isFinite(value)) { window.alert('Enter a number.'); return; }
  zoneTargetBusy = true;
  try {
    const r = await fetch('api/gridwarm-target', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ value }),
    });
    if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not set target'); }
  } catch (e) { /* surfaced on next refresh() */ }
  setTimeout(() => { zoneTargetBusy = false; refresh(); }, 1500);
}
let fixRequirementBusy = false;
async function fixRequirement(entity, state) {
  if (fixRequirementBusy) return;
  if (!window.confirm(`Set ${entity} to "${state}" on the heat pump now?\n\nThis changes a setting on the unit itself (an installer-level one, possibly). GridWarm re-checks on its next tick, within 5 minutes.`)) return;
  fixRequirementBusy = true;
  try {
    const r = await fetch('api/gridwarm-fix-requirement', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ entity, state }),
    });
    if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not change it'); }
  } catch (e) { /* surfaced on next refresh() */ }
  setTimeout(() => { fixRequirementBusy = false; refresh(); }, 2000);
}
// ---- Space heating settings form (GridWarm tab) ----
// refresh() rebuilds the whole page every 30s, so unsaved edits live in
// shDraft and are re-applied on every render until Save/Reset clears
// them -- otherwise half-typed entity ids would vanish mid-edit.
let shDraft = null;
let shOpen = false;
let gridwarmEntities = null;
function shVal(s, key) {
  return (shDraft && Object.prototype.hasOwnProperty.call(shDraft, key)) ? shDraft[key] : s[key];
}
function shEdit(el) {
  shDraft = shDraft || {};
  const key = el.dataset.key;
  if (el.type === 'checkbox') shDraft[key] = el.checked;
  else shDraft[key] = el.value;
}
function shReqs(s) {
  const reqs = (shDraft && shDraft.control_requires) ? shDraft.control_requires : (s.control_requires || []);
  return reqs.map(r => ({ entity: r.entity || '', state: r.state || '' }));
}
function shEditReq(idx, field, value, s) {
  shDraft = shDraft || {};
  const reqs = shReqs(s);
  reqs[idx] = { ...reqs[idx], [field]: value };
  shDraft.control_requires = reqs;
}
function shAddReq() {
  shDraft = shDraft || {};
  const s = (latestStatus && latestStatus.space_heating_settings) || {};
  shDraft.control_requires = shReqs(s).concat([{ entity: '', state: '' }]);
  rerenderSpaceHeating();
}
function shRemoveReq(idx) {
  shDraft = shDraft || {};
  const s = (latestStatus && latestStatus.space_heating_settings) || {};
  const reqs = shReqs(s); reqs.splice(idx, 1);
  shDraft.control_requires = reqs;
  rerenderSpaceHeating();
}
function rerenderSpaceHeating() {
  const host = document.getElementById('gl-sh-host');
  const s = (latestStatus && latestStatus.space_heating_settings) || null;
  if (host && s) { host.innerHTML = renderSpaceHeatingSettings(s); fillGridwarmDatalists(); }
  const hwHost = document.getElementById('gl-hw-host');
  if (hwHost && latestStatus) hwHost.innerHTML = renderHotWaterSettings(latestStatus.hot_water_settings);
}
let shSaveBusy = false;
async function saveSpaceHeating(reset) {
  if (shSaveBusy) return;
  if (reset && !window.confirm('Reset every space heating setting back to the defaults?')) return;
  const s = (latestStatus && latestStatus.space_heating_settings) || {};
  let body;
  if (reset) body = { reset: true };
  else {
    body = { ...s, ...(shDraft || {}) };
    body.control_requires = shReqs(s).filter(r => r.entity.trim() && r.state.trim());
  }
  shSaveBusy = true;
  try {
    const r = await fetch('api/gridwarm-settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not save'); }
    else shDraft = null;
  } catch (e) { window.alert('Could not reach GridLock to save.'); }
  shSaveBusy = false;
  refresh();
}
let pendingTarget = null;
async function setZoneTargetTo(value) {
  value = Math.round(Number(value) * 2) / 2;
  if (!Number.isFinite(value) || value < 5 || value > 30) return;
  pendingTarget = value;
  // Show it straight away; the save and refresh follow.
  document.querySelectorAll('.gl-target-val').forEach(el => { el.textContent = `${value.toFixed(1)}°C`; });
  if (zoneTargetBusy) return;
  zoneTargetBusy = true;
  try {
    // Several quick presses: keep saving until the latest value is stored.
    let sent = null;
    while (sent !== pendingTarget) {
      sent = pendingTarget;
      const r = await fetch('api/gridwarm-target', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value: sent }),
      });
      if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not set target'); break; }
    }
  } catch (e) { /* surfaced on next refresh() */ }
  zoneTargetBusy = false;
  refresh();
}
// Rooms held at their own temperature by a radiator valve.
let pendingRooms = {};
const roomBusy = {};
function renderRoomValves(rooms) {
  if (!rooms || !rooms.length) return '';
  const deg = (v) => v === null || v === undefined || Number.isNaN(Number(v)) ? '-' : `${Number(v).toFixed(1)}°C`;
  return `<div class="gw-rooms"><div class="gl-h">Rooms with their own valve</div>${rooms.map((r, i) => {
    const t = pendingRooms[r.valve] ?? Number(r.target);
    return `<div class="gw-room"><div class="gw-room-name">${esc(r.name)}</div><div class="gw-room-temp num">${deg(r.temp)}</div>
      <div class="num">target <span id="gw-room-t${i}">${deg(t)}</span><span class="gl-stepper"><button title="−0.5 °C" aria-label="${esc(r.name)} 0.5 °C cooler" onclick="stepRoomTarget(${i}, -0.5)">−</button><button title="+0.5 °C" aria-label="${esc(r.name)} 0.5 °C warmer" onclick="stepRoomTarget(${i}, 0.5)">+</button></span></div>
      <div class="gw-room-doing">${esc(r.doing || '')}</div></div>`;
  }).join('')}</div>`;
}
async function stepRoomTarget(i, by) {
  const r = ((latestStatus && latestStatus.room_valves) || [])[i];
  if (!r) return;
  const value = Math.round(((pendingRooms[r.valve] ?? Number(r.target)) + by) * 2) / 2;
  if (!Number.isFinite(value) || value < 5 || value > 30) return;
  pendingRooms[r.valve] = value;
  const el = document.getElementById(`gw-room-t${i}`);
  if (el) el.textContent = `${value.toFixed(1)}°C`;
  if (roomBusy[r.valve]) return;
  roomBusy[r.valve] = true;
  try {
    // Several quick presses: keep saving until the latest value is stored.
    let sent = null;
    while (sent !== pendingRooms[r.valve]) {
      sent = pendingRooms[r.valve];
      const res = await fetch('api/gridwarm-room-target', {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ valve: r.valve, value: sent }),
      });
      if (!res.ok) { const j = await res.json().catch(() => ({})); window.alert(j.error || 'Could not set target'); break; }
    }
  } catch (e) { /* surfaced on next refresh() */ }
  // The thermostat takes a moment to report its new setpoint.
  setTimeout(() => { roomBusy[r.valve] = false; delete pendingRooms[r.valve]; refresh(); }, 2500);
}
function shRooms() {
  const s = (latestStatus && latestStatus.space_heating_settings) || {};
  return ((shDraft && shDraft.room_valves) || s.room_valves || []).map(r => ({ ...r }));
}
function shEditRoom(i, field, value) {
  const rooms = shRooms();
  rooms[i] = { ...rooms[i], [field]: value };
  shDraft = { ...(shDraft || {}), room_valves: rooms };
}
function shAddRoom() {
  shDraft = { ...(shDraft || {}), room_valves: shRooms().concat([{ name: '', valve: '', sensor: '', target_entity: '', target: 16 }]) };
  rerenderSpaceHeating();
}
function shRemoveRoom(i) {
  shDraft = { ...(shDraft || {}), room_valves: shRooms().filter((_, n) => n !== i) };
  rerenderSpaceHeating();
}
function renderRoomValveSettings() {
  const pick = (i, r, field, label, group, blank) => {
    const cur = r[field] || '';
    const ids = ((gridwarmEntities && gridwarmEntities[group]) || []).slice().sort((a, b) => entityLabel(a).localeCompare(entityLabel(b)));
    if (cur && !ids.includes(cur)) ids.unshift(cur);
    return `<div><div class="lbl">${label}</div><select class="gl-inp" onchange="shEditRoom(${i}, '${field}', this.value); rerenderSpaceHeating();"><option value="">${blank}</option>${ids.map(e => `<option value="${esc(e)}" ${e === cur ? 'selected' : ''}>${esc(entityLabel(e))}</option>`).join('')}</select></div>`;
  };
  return `<div class="gl-sh-section"><div class="gl-sh-title">Rooms with their own valve</div>
    <div class="gl-sub" style="margin:0 0 8px">GridWarm moves the valve so the room, not the radiator, is held at its target. It never starts the heat pump for one of these rooms.</div>
    ${shRooms().map((r, i) => `<div class="gl-sh-grid" style="margin-bottom:14px">
      <div><div class="lbl">Room</div><input class="gl-inp" value="${esc(r.name || '')}" oninput="shEditRoom(${i}, 'name', this.value)" onchange="rerenderSpaceHeating()"></div>
      ${pick(i, r, 'valve', 'Radiator valve', 'climate', 'Pick a valve')}
      ${pick(i, r, 'sensor', 'Room sensor', 'temperature', "The valve's own")}
      ${pick(i, r, 'target_entity', 'Take the target from', 'climate', 'The − and + here')}
      <div style="align-self:end"><button class="gl-btn-sm" onclick="shRemoveRoom(${i})">Remove</button></div></div>`).join('')}
    <button class="gl-btn-sm" onclick="shAddRoom()">+ Add a room</button></div>`;
}
async function loadGridwarmEntities() {
  if (gridwarmEntities) return;
  try {
    const r = await fetch('api/gridwarm-entities');
    gridwarmEntities = await r.json();
    rerenderSpaceHeating();
  } catch (e) { gridwarmEntities = null; }
}
function fillGridwarmDatalists() { /* selects are rendered from gridwarmEntities directly */ }
function entityLabel(id) {
  const n = gridwarmEntities && gridwarmEntities.names && gridwarmEntities.names[id];
  return n && n !== id ? `${n}  (${id})` : id;
}
// A dropdown of real entities for one settings field -- grouped by the
// domains that make sense for it, friendly names shown, the saved value
// always present even if it's not in the live list (an unavailable
// sensor still has to be visible as "what's configured").
function entitySelect(s, key, label, groups, opts = {}) {
  const current = String(shVal(s, key) ?? '');
  const seen = new Set();
  let options = '';
  if (opts.allowBlank !== false) options += `<option value="" ${current === '' ? 'selected' : ''}>None</option>`;
  if (gridwarmEntities) {
    for (const g of groups) {
      const ids = (gridwarmEntities[g] || []).slice().sort((a, b) => entityLabel(a).localeCompare(entityLabel(b)));
      for (const id of ids) {
        if (seen.has(id)) continue;
        seen.add(id);
        options += `<option value="${esc(id)}" ${id === current ? 'selected' : ''}>${esc(entityLabel(id))}</option>`;
      }
    }
  } else if (current) {
    options += `<option disabled>loading entity list...</option>`;
  }
  if (current && !seen.has(current)) options += `<option value="${esc(current)}" selected>${esc(current)}${gridwarmEntities ? ' (not found in HA)' : ''}</option>`;
  return `<div><div class="lbl">${label}</div><select class="gl-inp" data-key="${key}" onchange="shEdit(this)">${options}</select>${opts.hint ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${opts.hint}</div>` : ''}</div>`;
}
function renderSpaceHeatingSettings(s) {
  const inp = (key, label, extra = '', hint = '') =>
    `<div><div class="lbl">${label}</div><input class="gl-inp" data-key="${key}" value="${esc(String(shVal(s, key) ?? ''))}" oninput="shEdit(this)" ${extra}>${hint ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${hint}</div>` : ''}</div>`;
  const num = (key, label, step, hint = '') => inp(key, label, `type="number" step="${step}"`, hint);
  const chk = (key, label, text) =>
    `<div><div class="lbl">${label}</div><label style="font-size:12px;color:var(--ink)"><input type="checkbox" data-key="${key}" ${shVal(s, key) ? 'checked' : ''} onchange="shEdit(this)"> ${text}</label></div>`;
  const section = (title, sub, body) =>
    `<div class="gl-sh-section"><div class="gl-sh-title">${title}</div>${sub ? `<div class="gl-sub" style="margin:0 0 8px">${sub}</div>` : ''}<div class="gl-sh-grid">${body}</div></div>`;
  const reqs = shReqs(s);
  const reqRows = reqs.map((r, i) => {
    const dom = (r.entity || '').split('.')[0];
    const stateField = (dom === 'switch' || dom === 'input_boolean')
      ? `<select class="gl-inp" style="width:90px" onchange="shEditReq(${i}, 'state', this.value, latestStatus.space_heating_settings)">
           <option value="off" ${r.state === 'off' ? 'selected' : ''}>off</option><option value="on" ${r.state === 'on' ? 'selected' : ''}>on</option></select>`
      : `<input class="gl-inp" style="width:120px" placeholder="state" value="${esc(r.state)}" oninput="shEditReq(${i}, 'state', this.value, latestStatus.space_heating_settings)">`;
    let entOpts = `<option value="">- pick an entity -</option>`;
    const seen = new Set();
    for (const g of ['switch', 'select']) {
      for (const id of ((gridwarmEntities && gridwarmEntities[g]) || []).slice().sort((a, b) => entityLabel(a).localeCompare(entityLabel(b)))) {
        if (seen.has(id)) continue; seen.add(id);
        entOpts += `<option value="${esc(id)}" ${id === r.entity ? 'selected' : ''}>${esc(entityLabel(id))}</option>`;
      }
    }
    if (r.entity && !seen.has(r.entity)) entOpts += `<option value="${esc(r.entity)}" selected>${esc(r.entity)}</option>`;
    return `
    <div style="display:flex;gap:8px;align-items:center;margin-top:6px;flex-wrap:wrap">
      <select class="gl-inp" style="flex:1;min-width:260px" onchange="shEditReq(${i}, 'entity', this.value, latestStatus.space_heating_settings); rerenderSpaceHeating();">${entOpts}</select>
      <span style="color:var(--dim);font-size:12px">must be</span>
      ${stateField}
      <button class="gl-btn-sm" title="Remove" aria-label="Remove" onclick="shRemoveReq(${i})">✕</button>
    </div>`;
  }).join('');
  const dirty = !!shDraft;
  return `
    <details ${shOpen ? 'open' : ''} ontoggle="shOpen = this.open; if (this.open) loadGridwarmEntities();">
      <summary style="cursor:pointer;color:var(--ink);font-weight:600;margin-top:14px">Space heating settings${dirty ? ' <span style="color:var(--amber);font-weight:400;font-size:12px">(unsaved changes)</span>' : ''}</summary>
      <div class="gl-sub" style="margin-top:6px">Everything GridWarm needs to run the house heating, picked from your Home Assistant entities. Saved changes reach the engine on its next tick (within 5 minutes), no apps.yaml, no restart.</div>
      ${section('Room & weather', 'The one thermometer that counts as "the house", and what the outside is doing.',
        `<div><div class="lbl">Rooms averaged into the house temperature</div><select class="gl-inp" multiple size="5" onchange="shDraft = shDraft || {}; shDraft.internal_temp_entities = Array.from(this.selectedOptions).map(o => o.value);">${(() => {
            const cur = (shDraft && shDraft.internal_temp_entities) || s.internal_temp_entities || [];
            const ids = ((gridwarmEntities && gridwarmEntities.temperature) || []).slice();
            cur.forEach(e => { if (!ids.includes(e)) ids.push(e); });
            return ids.sort((a, b) => entityLabel(a).localeCompare(entityLabel(b))).map(e => `<option value="${esc(e)}" ${cur.includes(e) ? 'selected' : ''}>${esc(entityLabel(e))}</option>`).join('');
          })()}</select><div style="color:var(--dim);font-size:12px;margin-top:2px">Ctrl/Cmd-click to pick several. Every one that's reporting is averaged.</div></div>`
        + entitySelect(s, 'internal_temp_entity', 'Room temperature if none of those report', ['temperature'], { hint: 'Blank = weather compensation (low flow, from the outdoor temperature) until a room reads again. A climate entity\'s current temperature is read automatically.' })
        + entitySelect(s, 'internal_temp_fallback_entity', 'Fallback room temperature', ['temperature', 'sensor'], { hint: 'Used whenever the one above is unavailable. The heat pump\'s own controller has a thermometer (its "Ta" sensor, once enabled on the unit), coarse, but better than nothing.' })
        + entitySelect(s, 'external_temp_entity', 'Outdoor temperature', ['temperature', 'sensor'], { hint: 'Blank = auto: the weather entity\'s own reading.' })
        + entitySelect(s, 'weather_entity', 'Weather forecast', ['weather'], { hint: 'Blank = auto: whichever weather entity actually serves hourly forecasts (not all do).' }))}
      ${section('What GridWarm commands', 'The heat pump\'s own space-heating controls. Nothing is written until the mode is Active and the zone isn\'t paused.',
        entitySelect(s, 'control_entity', 'Space heating on/off switch', ['switch'], { hint: 'Blank = predict only, never command.' })
        + entitySelect(s, 'flow_entity', 'Flow temperature setpoint', ['number'], { hint: 'With this set, GridWarm modulates the flow temperature every tick to the lowest that meets the plan, that\'s where the COP comes from. Blank = on/off only.' })
        + entitySelect(s, 'target_temp_entity', 'Take the target from', ['climate'], { hint: 'A room thermostat whose setpoint GridWarm follows, turn its dial or use its app and GridWarm follows; −/+ here writes back to it. Blank = the target below only.' })
        + num('target_temp', 'Target °C (or the fallback if that thermostat is off/unavailable)', 0.5)
        + chk('night_setback_enabled', 'Night setback', 'drop the target overnight, warm again by the end of the window (on the cheap rate)')
        + num('night_setback_temp', 'Night target °C', 0.5, 'The house rarely cools far in one night, this mostly means no heating overnight.')
        + inp('night_setback_window', 'Night window (HH:MM-HH:MM)', '', 'At the day target again by the end of it.')
        + chk('warmup_enabled', 'Warm-up instead of flat out', 'a thermostat turned up past the limit below warms the house gently, then is set back')
        + num('warmup_max_temp', 'Warm-up limit °C', 0.5, 'Thermostat settings above this warm the house to this, not further. Turning it down is always followed.')
        + num('warmup_flow_cap', 'Warm-up flow cap °C', 1, 'Highest flow temperature during a warm-up; lower = better COP, slower. Lifted if the house is well below the limit.')
        + num('warmup_release_c', 'Lift the cap when the house is this far below °C', 0.5)
        + num('warmup_reset_hours', 'Set the thermostat back after (hours)', 0.5, 'Or at the night setback, whichever is first.')
        + inp('warmup_notify', 'Tell this phone (notify service)', 'placeholder="notify.mobile_app_..."', 'Blank = GridLock\'s own notification. Sent when a warm-up starts and when the thermostat is set back.')
        + chk('recovery_enabled', 'Gentle recovery', 'below the comfort band, warm back up at a low flow, however long it takes (lifted only below the safety floor)')
        + num('recovery_flow_cap', 'Recovery flow cap °C', 1, 'Highest flow temperature while catching up; lower = better COP, slower.')
        + num('control_safety_min_temp', 'Safety floor °C', 0.5, 'Heat regardless of plan below this.')
        + inp('name', 'Zone name')
        + chk('configured', 'Show this zone', 'predicted and shown on this tab')
        + num('min_on_minutes', 'Minimum run, minutes', 5, 'Once on, stays on at least this long, no short cycling.')
        + num('min_off_minutes', 'Minimum rest, minutes', 5)
        + num('emergency_temp', 'Power cut: heat only below °C', 0.5, 'With the grid down, heating stays off to save the battery unless the house falls this low.')
        + num('emergency_flow', 'Power cut: flow °C', 1, 'The unit won\'t go below 25.')
        + chk('notify_external_commands', 'Notify on external heat pump commands', 'push a notification when something other than GridLock commands a watched entity (always listed on this tab anyway)'))}
      ${section('Flow temperature & comfort', 'How far the flow temperature may go, and how much the room may drift to chase cheaper half-hours.',
        num('flow_min', 'Lowest flow °C', 1, 'The unit\'s own heating-mode minimum is 35 °C unless its T1S low-temperature setting is enabled.')
        + num('flow_max', 'Highest flow °C', 1)
        + num('flow_max_step', 'Max change per tick °C', 0.5)
        + num('flow_fallback', 'Flow °C while there\'s no room reading', 1)
        + num('water_dt', 'Flow/return split °C', 0.5)
        + num('emitter_rated_w_at_dt50', 'Radiator output at ΔT50, W', 100, 'Total for the loop, as datasheets quote it. Self-refines from the heat pump\'s measured output.')
        + num('cop_eta', 'COP factor (fraction of Carnot)', 0.01, 'Self-refines from the live COP sensor.')
        + `<div><div class="lbl">Priority inside the comfort band</div><select class="gl-inp" data-key="comfort_priority" onchange="shEdit(this)">
            <option value="cop" ${shVal(s, 'comfort_priority') === 'cop' ? 'selected' : ''}>COP, drift anywhere in the band for the warmest hours and lowest flow</option>
            <option value="balanced" ${shVal(s, 'comfort_priority') === 'balanced' ? 'selected' : ''}>balanced</option>
            <option value="comfort" ${shVal(s, 'comfort_priority') === 'comfort' ? 'selected' : ''}>comfort, hug the target</option>
          </select><div style="color:var(--dim);font-size:12px;margin-top:2px">The band edges (drift below / pre-heat above) are always enforced, that is what keeps the house heated.</div></div>`
        + `<div><div class="lbl">Price a kWh of heating electricity by</div><select class="gl-inp" data-key="heat_pricing" onchange="shEdit(this)">
            <option value="battery" ${shVal(s, 'heat_pricing') === 'battery' ? 'selected' : ''}>the battery plan, COP first while the battery covers it</option>
            <option value="cop" ${shVal(s, 'heat_pricing') === 'cop' ? 'selected' : ''}>nothing, just maximise COP</option>
            <option value="tariff" ${shVal(s, 'heat_pricing') === 'tariff' ? 'selected' : ''}>the import tariff, as if there were no battery</option>
          </select><div style="color:var(--dim);font-size:12px;margin-top:2px">Applies to hot water too. With the battery plan, a slot only costs the peak rate where GridLock expects the battery to be empty or exporting.</div></div>`
        + num('comfort_below', 'May drift below target by °C', 0.1)
        + num('comfort_above', 'May pre-heat above target by °C', 0.1)
        + num('battery_wear_p_per_kwh', 'Battery wear, p per kWh through it', 0.5, 'A real cost for the battery-plan pricing, a £6k 36 kWh pack good for 6000 cycles is under 3p.')
        + num('end_buffer_pct', 'Battery: keep in hand at the end of each day, %', 1, 'The plan aims to reach each cheap window with this much left. A margin, not a floor, on a heavier evening the battery still spends it rather than importing at peak.'))}
      ${section('Heat pump readings', 'What the unit reports about itself, used to learn the radiator curve, COP factor and thermal mass, and shown on the panel above.',
        entitySelect(s, 'heating_entity', '"Heating now" sensor', ['sensor', 'switch'])
        + inp('heating_entity_state', '...and the value that means heating', '', 'e.g. on, or Heating for a text sensor.')
        + entitySelect(s, 'thermal_power_entity', 'Thermal output, kW', ['sensor'])
        + entitySelect(s, 'flow_temp_entity', 'Flow (outlet) temperature', ['temperature', 'sensor'])
        + entitySelect(s, 'return_temp_entity', 'Return (inlet) temperature', ['temperature', 'sensor'])
        + entitySelect(s, 'compressor_entity', 'Compressor frequency', ['sensor'])
        + entitySelect(s, 'cop_entity', 'Live COP', ['sensor']))}
      ${renderRoomValveSettings()}
      <div class="gl-sh-section"><div class="gl-sh-title">Heat pump preconditions</div>
        <div class="gl-sub" style="margin:0">Settings on the unit that silently override its heating switch. Checked before every write; while any is unmet the zone shows Blocked with a one-click Fix instead of commanding a switch the unit will revert. The defaults are the two found on a Midea unit: its room-thermostat-present flag (reverts the switch within seconds) and weather compensation (its curve asked for a flow temperature under the unit's own minimum, so it idled for ever).</div>
        ${reqRows}
        <button class="gl-btn-sm" style="margin-top:8px" onclick="shAddReq()">+ Add precondition</button>
      </div>
      <details class="gl-sh-section"><summary style="cursor:pointer;color:var(--dim);font-size:12px">Thermal model numbers (advanced, the loss and mass figures self-refine over time)</summary>
        <div class="gl-sh-grid" style="margin-top:8px">
          ${num('heat_loss_degrees', 'Heat loss °C/h per °C inside-outside', 0.001)}
          ${num('heat_loss_watts', 'Fixed background loss, W', 10)}
          ${num('heat_gain_static', 'Passive gain (people, electronics), W', 10)}
          ${num('solar_gain_w_per_kw_pv', 'Sunshine gain, W per kW of forecast PV', 10, 'Sun through the windows, taken from the solar forecast. 250 means a 4 kW array in full sun warms the rooms by about 1 kW.')}
          ${num('thermal_mass_wh_per_c', 'Thermal mass, Wh per °C', 100, 'A typical house is several thousand.')}
          ${num('heat_max_power', 'Heat pump max thermal output, W', 100)}
          ${num('heat_min_power', 'Minimum modulated output, W', 100, 'Below half of this the plan switches heating off rather than cycle the compressor.')}
          ${num('heating_cop', 'Assumed COP (when no live sensor)', 0.05)}
          ${num('hysteresis', 'Start heating this far below target, °C', 0.1)}
          ${num('hysteresis_off', 'Stop heating this far above target, °C', 0.1)}
          ${num('control_max_off_hours', 'Max continuous hours off (0 = no cap)', 1)}
        </div>
      </details>
      <div style="display:flex;gap:8px;margin-top:14px;align-items:center">
        <button class="gl-btn-sm" onclick="saveSpaceHeating(false)" ${dirty ? '' : 'disabled'}>Save</button>
        <button class="gl-btn-sm" onclick="shDraft = null; rerenderSpaceHeating();" ${dirty ? '' : 'disabled'}>Discard changes</button>
        <button class="gl-btn-sm" onclick="saveSpaceHeating(true)">Reset to defaults</button>
      </div>
    </details>`;
}
// ---- The house heating panel: what matters at a glance ----
// What the heat pump itself is doing right now, from its own compressor and
// activity readings -- GridWarm allowing heating isn't the same as the unit
// running (it rests once the water is at its setpoint, or does hot water).
function hpDoing(z) {
  const hp = z.hp || {};
  const hz = Number(hp.compressor_hz);
  const act = String(hp.activity || '').toLowerCase();
  const known = Number.isFinite(hz) || act;
  const running = Number.isFinite(hz) ? hz > 5 : (act.includes('heat') || act.includes('dhw'));
  if (!known) return null;
  if (running && hp.defrost === 'yes') return { running, label: 'Defrosting', what: 'defrost' };
  if (running && act.includes('dhw')) return { running, label: 'Heating the tank', what: 'dhw' };
  if (running) return { running, label: 'Heating the house', what: 'heating' };
  return { running: false, label: 'Resting', what: 'idle' };
}
function houseStatusPill(z, d, compact) {
  const c = z.control;
  if (!c) return '<span class="gl-pill gl-pill-eco">Predict only</span>';
  if (d.gridwarm_control_mode !== 'active') return '<span class="gl-pill gl-pill-eco">Read only, not commanding</span>';
  const st = c.status || (c.paused ? 'paused' : (c.blocked && c.blocked.length) ? 'blocked' : c.rejected ? 'rejected' : c.commanded ? 'heating' : 'pending');
  if (st === 'paused') return '<span class="gl-pill gl-pill-eco">Paused</span>';
  if (st === 'blocked') return '<span class="gl-pill gl-pill-bypass">Blocked</span>';
  if (st === 'rejected') return '<span class="gl-pill gl-pill-storm">Reverted by the unit</span>';
  if (st === 'heating') {
    // GridWarm has it switched on; say what the unit is really doing.
    const doing = hpDoing(z);
    const mine = doing && (z.dhw ? doing.what === 'dhw' : doing.what === 'heating');
    if (compact) return '<span class="gl-pill gl-pill-charge">On</span>';
    if (!doing || mine) return `<span class="gl-pill gl-pill-charge">${z.dhw ? 'Heating the tank' : 'Heating'}</span>`;
    if (doing.what === 'defrost') return '<span class="gl-pill gl-pill-charge">On · unit defrosting</span>';
    if (doing.running) return `<span class="gl-pill gl-pill-eco">On · unit busy with ${z.dhw ? 'the house' : 'hot water'}</span>`;
    return `<span class="gl-pill gl-pill-eco">On · ${z.dhw ? 'unit not heating the tank yet' : 'compressor resting'}</span>`;
  }
  if (st === 'off') {
    if (z.dhw) {
      const w = z.dhw;
      const hhmm0 = iso => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '-';
      if (w.status === 'waiting') return `<span class="gl-pill gl-pill-eco">Off, next run ${hhmm0(w.window_start)}</span>`;
      if (w.status === 'skipped') return '<span class="gl-pill gl-pill-eco">Off, tank covers today\'s use</span>';
      return '<span class="gl-pill gl-pill-eco">Off, tank warm enough</span>';
    }
    return '<span class="gl-pill gl-pill-eco">Off, warm enough</span>';
  }
  return '<span class="gl-pill gl-pill-eco">Waiting for first tick</span>';
}
let tankSpBusy = false;
async function setTankSetpoint(value) {
  if (tankSpBusy) return;
  tankSpBusy = true;
  try {
    const r = await fetch('api/gridwarm-tank-setpoint', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ value }),
    });
    if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not set the tank temperature'); }
  } catch (e) { window.alert('Could not reach GridLock.'); }
  setTimeout(() => { tankSpBusy = false; refresh(); }, 2500);
}
let hwBusy = false;
function copLine(b, lifetime) {
  // This run / last run / week / month / lifetime COP, whichever are known.
  b = b || {};
  const parts = [];
  if (b.week) parts.push(`week ${Number(b.week).toFixed(1)}`);
  if (b.month) parts.push(`month ${Number(b.month).toFixed(1)}`);
  const life = b.lifetime || lifetime;
  if (life) parts.push(`lifetime ${Number(life).toFixed(2)}`);
  // Week and month come from the unit's own meters (the Heat pump COP tab
  // has the detail); a single run can't be measured on its current sensor.
  return parts.length ? `<div class="sub">COP: ${parts.join(' · ')}</div>` : '';
}
async function hwSet(key, el) {
  if (hwBusy) return;
  const value = el.type === 'checkbox' ? el.checked : el.value;
  hwBusy = true;
  try {
    const r = await fetch('api/gridwarm-hot-water', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ [key]: value }),
    });
    if (!r.ok) { const j = await r.json().catch(() => ({})); window.alert(j.error || 'Could not save'); }
  } catch (e) { window.alert('Could not reach GridLock to save.'); }
  hwBusy = false;
  refresh();
}
async function hwReset() {
  if (!window.confirm('Reset every hot water setting back to the defaults?')) return;
  try { await fetch('api/gridwarm-hot-water', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ reset: true }) }); } catch (e) { /* refresh shows it */ }
  refresh();
}
let hwOpen = false;
function hwEntitySelect(hw, key, label, groups, hint = '') {
  // Same dropdown as the space heating form, but saving on change.
  const current = String(hw[key] ?? '');
  const seen = new Set();
  let options = `<option value="" ${current === '' ? 'selected' : ''}>None</option>`;
  if (gridwarmEntities) {
    for (const g of groups) {
      for (const id of (gridwarmEntities[g] || []).slice().sort((a, b) => entityLabel(a).localeCompare(entityLabel(b)))) {
        if (seen.has(id)) continue; seen.add(id);
        options += `<option value="${esc(id)}" ${id === current ? 'selected' : ''}>${esc(entityLabel(id))}</option>`;
      }
    }
  } else if (current) options += `<option disabled>loading entity list...</option>`;
  if (current && !seen.has(current)) options += `<option value="${esc(current)}" selected>${esc(current)}${gridwarmEntities ? ' (not found in HA)' : ''}</option>`;
  return `<div><div class="lbl">${label}</div><select class="gl-inp" onchange="hwSet('${key}', this)">${options}</select>${hint ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${hint}</div>` : ''}</div>`;
}
function renderHotWaterSettings(hw) {
  if (!hw) return '';
  const num = (key, label, step, hint = '') =>
    `<div><div class="lbl">${label}</div><input class="gl-inp" type="number" step="${step}" value="${esc(String(hw[key] ?? ''))}" onchange="hwSet('${key}', this)">${hint ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${hint}</div>` : ''}</div>`;
  const txt = (key, label, hint = '') =>
    `<div><div class="lbl">${label}</div><input class="gl-inp" value="${esc(String(hw[key] ?? ''))}" onchange="hwSet('${key}', this)">${hint ? `<div style="color:var(--dim);font-size:12px;margin-top:2px">${hint}</div>` : ''}</div>`;
  return `
    <details ${hwOpen ? 'open' : ''} ontoggle="hwOpen = this.open; if (this.open) loadGridwarmEntities();">
      <summary style="cursor:pointer;color:var(--ink);font-weight:600;margin-top:14px">Hot water settings</summary>
      <div class="gl-sub" style="margin-top:6px">Each field saves as you change it; the engine picks it up on its next tick. The unit's own hot water logic is untouched, GridWarm only decides when the DHW circuit gets power. Turn the unit's own DHW timer off on its panel if you can; if not, GridWarm switches the circuit straight back off within seconds whenever the timer turns it on outside the planned window.</div>
      <div class="gl-sh-grid" style="margin-top:10px">
        <div><div class="lbl">Show this zone</div><label style="font-size:12px;color:var(--ink)"><input type="checkbox" ${hw.configured ? 'checked' : ''} onchange="hwSet('configured', this)"> predicted, planned and shown</label></div>
        ${txt('name', 'Zone name')}
        ${hwEntitySelect(hw, 'tank_temp_entity', 'Tank temperature', ['temperature', 'sensor'])}
        ${hwEntitySelect(hw, 'target_temp_entity', 'Tank setpoint (the "standard")', ['number'], 'Read from the unit, so change it there.')}
        ${hwEntitySelect(hw, 'start_hysteresis_entity', 'Unit top-up margin (dT5_ON)', ['number'], 'The unit only heats once the tank is this far below its setpoint. Keep it small (2°C) on the unit, GridWarm decides when.')}
        ${hwEntitySelect(hw, 'control_entity', 'DHW circuit power switch', ['switch'], 'The switch the unit\'s own timer drives, never a "forced tank heating" switch (immersion heater).')}
        ${hwEntitySelect(hw, 'heating_entity', '"Heating hot water now" sensor', ['sensor', 'switch'])}
        ${txt('heating_entity_state', '...and the value that means heating', 'e.g. DHW')}
        ${num('control_safety_min_temp', 'Floor °C, force a run below this', 1, '20 = effectively off; the ready-by times and the daily guarantee do the work.')}
        ${txt('ready_by_times', 'Ready by (time@°C, comma-separated)', 'e.g. 19:30@45, at least 45°C by 19:30. GridWarm predicts the tank then and heats in the cheapest window before it, just hot enough. A time on its own means the unit\'s setpoint. Night only: the night run is sized for it, and a day the tank has been drawn down (10°C or more below the night fill) gets a top-up before it.')}
        <div><div class="lbl">Tank loses heat to</div><select class="gl-inp" onchange="hwSet('tank_ambient', this)">
          <option value="house" ${hw.tank_ambient === 'house' ? 'selected' : ''}>the house (indoors, airing cupboard)</option>
          <option value="outdoor" ${hw.tank_ambient === 'outdoor' ? 'selected' : ''}>the outdoors (loft, garage, outhouse)</option></select>
          <div style="color:var(--dim);font-size:12px;margin-top:2px">Sets how much hotter the nightly run goes in winter so the tank lasts the day.</div></div>
        <div><div class="lbl">Low and slow</div><label style="font-size:12px;color:var(--ink)"><input type="checkbox" ${hw.quiet_runs ? 'checked' : ''} onchange="hwSet('quiet_runs', this)"> silent mode during each run, slower compressor, better COP, quieter at night</label></div>
        ${num('max_daily_setpoint', 'Nightly run: never above °C', 1, '55 keeps it on the heat pump alone, above that the unit uses the immersion.')}
        <div><div class="lbl">Once a night</div><label style="font-size:12px;color:var(--ink)"><input type="checkbox" ${hw.night_only ? 'checked' : ''} onchange="hwSet('night_only', this)"> one run a night to the temperature below, never at peak unless the tank drops below the top-up figure. Ready-by times become a prediction only.</label></div>
        ${txt('night_window', 'Night window (HH:MM-HH:MM)', 'The cheap overnight hours the nightly run must fall in.')}
        ${num('night_target', 'Nightly run heats to °C', 1, 'One fill a day, enough to last until the next night.')}
        ${num('top_up_below', 'Otherwise only top up below °C', 1, 'Outside the nightly run, heat only if the tank drops below this, to the normal setpoint, and a low tank in the evening waits for the night.')}
        ${num('run_minutes', 'Window length, minutes', 5, 'How long the circuit is powered for per run.')}
        ${num('max_interval_hours', 'Run at least every ... hours', 1, '0 = no guarantee, only the floor and learned usage.')}
        ${num('flow_margin', 'DHW flow above setpoint, °C', 1, 'For the COP estimate per slot.')}
        <div><div class="lbl">Legionella cycle</div><label style="font-size:12px;color:var(--ink)"><input type="checkbox" ${hw.legionella_enabled ? 'checked' : ''} onchange="hwSet('legionella_enabled', this)"> heat to the temperature below and hold it, regularly</label></div>
        ${num('legionella_temp', 'Legionella temperature °C', 1)}
        ${num('legionella_hold_minutes', 'Hold for, minutes', 5)}
        ${num('legionella_interval_days', 'Every ... days', 1)}
        ${num('cop_eta', 'COP factor (fraction of Carnot)', 0.01)}
        ${hwEntitySelect(hw, 'cop_entity', 'Live COP', ['sensor'])}
        ${hwEntitySelect(hw, 'external_temp_entity', 'Outdoor temperature', ['temperature', 'sensor'], 'Blank = auto, from the weather entity.')}
        ${hwEntitySelect(hw, 'weather_entity', 'Weather forecast', ['weather'], 'Blank = auto: any weather entity that serves forecasts.')}
        <div><div class="lbl">Tank size</div><select class="gl-inp" onchange="hwSet('tank_litres', this)">
          ${[90, 120, 150, 170, 180, 200, 210, 250, 300, 400].concat([Number(hw.tank_litres)]).filter((v, i, a) => a.indexOf(v) === i).sort((a, b) => a - b)
            .map(v => `<option value="${v}" ${Number(hw.tank_litres) === v ? 'selected' : ''}>${v} litres</option>`).join('')}
        </select><div style="color:var(--dim);font-size:12px;margin-top:2px">Sets run lengths, how long the tank lasts, and the shower estimate.</div></div>
        ${num('heat_loss_watts', 'Standing loss, W', 5)}
        ${num('heat_max_power', 'Heat pump DHW output, W', 100)}
        ${num('heating_cop', 'Assumed DHW COP (no live sensor)', 0.05)}
      </div>
      <div style="margin-top:12px"><button class="gl-btn-sm" onclick="hwReset()">Reset to defaults</button></div>
    </details>`;
}
// Hot water's status, fixes and pause, for the line under the GridWarm
// title: the run itself is a row on the heating schedule, so the tank no
// longer gets its own section when there's a schedule to put it on.
function renderHotWaterInline(d) {
  const z = (d.thermal_zones || []).find(x => x.dhw);
  if (!z) return '';
  const c = z.control || {};
  const pauseBtn = c.pause_helper
    ? (c.paused && d.gridwarm_control_mode === 'active'
        ? `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', false)">Resume</button>`
        : `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', true)">Pause</button>`)
    : '';
  const fixes = (c.blocked_items || []).map(b =>
    `<button class="gl-btn-sm" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} → ${esc(b.state)}</button>`).join(' ');
  return `<span class="gw-hdr-gap"></span><span style="color:var(--ink);font-weight:600">${esc(z.name)}</span>${houseStatusPill(z, d, true)}${fixes}${pauseBtn}`;
}
function renderHotWaterHero(d) {
  const z = (d.thermal_zones || []).find(x => x.dhw);
  if (!z) return '';
  const w = z.dhw;
  const c = z.control || {};
  const n1 = (v, dp = 1, unit = '') => (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) ? '-' : `${Number(v).toFixed(dp)}${unit}`;
  const t = iso => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '-';
  const day = iso => iso ? (new Date(iso).toDateString() === new Date().toDateString() ? 'today' : 'tomorrow') : '';
  const winter = (w.daily_target && Number(w.daily_target) > Number(w.setpoint) + 0.5)
    ? ` · tonight to ${n1(w.daily_target, 0, '°C')} to last the day (loses ~${n1(w.daily_loss_c, 0)}°C/day to ${n1(w.tank_ambient_temp, 0, '°C')} surroundings)`
    : (w.daily_loss_c ? ` · loses ~${n1(w.daily_loss_c, 0)}°C/day` : '');
  const spNow = Number(w.setpoint);
  const spCtl = Number.isFinite(spNow) ? `<span class="gl-stepper" title="Everyday tank temperature (written to the unit)"><button onclick="setTankSetpoint(${spNow - 1})">−</button><button onclick="setTankSetpoint(${spNow + 1})">+</button></span>` : '';
  const readyLine = (w.ready_by_times || []).length ? ` · ready ${(w.ready_by_times || []).map(r => { const [tm, tv] = String(r).split('@'); return tv ? `${tv}°C by ${tm}` : `by ${tm}`; }).join(', ')}` : '';
  const tankTile = `<div class="gl-tile"><div class="lbl">Tank</div><div class="val num">${n1(z.current_temp, 1, '°C')}</div><div class="sub"><b style="color:var(--ink)">heats to ${n1(w.setpoint, 0, '°C')}</b>${spCtl} · topped up when below ${n1(Number(w.setpoint) - Number(w.start_hysteresis), 0, '°C')}${z.showers_available != null ? (Number(z.showers_available) < 0.5 ? ' · below shower temperature' : ` · about ${Math.round(Number(z.showers_available))} showers in it`) : ''}${winter}${readyLine}</div></div>`;
  const startPoint = n1(Number(w.setpoint) - Number(w.start_hysteresis), 0, '°C');
  const status = w.status || (w.committed ? 'running' : w.skipped_covered ? 'skipped' : (w.needed ? 'waiting' : 'not_needed'));
  const windowText = `${t(w.window_start)}-${t(w.window_end)} ${day(w.window_start)} at ${n1(w.window_price, 1, 'p')} / COP ${n1(w.window_cop, 2)}`;
  const runTile = status === 'running'
    ? `<div class="gl-tile"><div class="lbl">Run</div><div class="val" style="font-size:16px;color:var(--green)">Running now</div><div class="sub">until ${t(w.window_end)} · ${w.will_heat ? 'tank below the start point, so it is heating' : 'tank already above the unit’s start point, nothing to do'}</div></div>`
    : status === 'skipped'
      ? `<div class="gl-tile"><div class="lbl">Run</div><div class="val" style="font-size:16px">Skipped</div><div class="sub">tank already covers the usage expected before the next chance</div></div>`
      : status === 'not_needed'
        ? `<div class="gl-tile"><div class="lbl">Run</div><div class="val" style="font-size:16px">Not needed</div><div class="sub">tank ${n1(z.current_temp, 0, '°C')}, within 2°C or so of the setpoint, nothing to top up (below ${startPoint} it will). Once it drops, the cheapest window as of now would be ${windowText}${Number(w.deadline_hours) < 48 ? `; forced within ${n1(w.deadline_hours, 1, ' h')} regardless` : ''}</div></div>`
        : `<div class="gl-tile"><div class="lbl">Next run</div><div class="val num" style="font-size:18px">${t(w.window_start)} to ${t(w.window_end)} <span style="font-size:12px;color:var(--dim)">${day(w.window_start)}</span></div><div class="sub">${w.reason === 'rota_preheat' ? `Rota Watch pre-heat: heating to ${n1(w.daily_target, 0, '°C')} before the rota block starts.` : w.reason === 'legionella' ? `Weekly legionella cycle is due (heat to ${n1((w.legionella || {}).temp, 0, '°C')}, hold ${n1((w.legionella || {}).hold_minutes, 0)} min).` : w.reason === 'ready_by' && w.ready_target ? `Needs ${n1(w.ready_target.temp, 0, '°C')} by ${w.ready_target.label || t(w.ready_target.by)} and would be ~${n1(w.ready_target.predicted, 0, '°C')} by then, so it heats to ${n1(w.daily_target, 0, '°C')}.` : w.reason === 'low' ? 'Tank is low, so a top-up is due.' : w.reason === 'guarantee' ? 'Daily run guarantee is up.' : `Tank is below ${startPoint}, so a top-up is due.`} Cheapest slot ${Number(w.deadline_hours) < 48 ? `before the deadline (${n1(w.deadline_hours, 1, ' h')} from now${w.ready_by ? `, the ${t(w.ready_by)} usage` : ''})` : 'in the next 24 h'}: ${n1(w.window_price, 1, 'p')} electricity at COP ${n1(w.window_cop, 2)} = <b>${n1(w.window_score, 1, 'p')}</b> per kWh of hot water. Right now it would be ${n1(w.price_now, 1, 'p')} at COP ${n1(w.cop_now, 2)} = ${n1((Number(w.price_now) / Math.max(Number(w.cop_now) || 1, 0.1)), 1, 'p')}.</div></div>`;
  const days = Math.round(Number(w.usage_days_learned) || 0);
  const lgx = w.legionella || {};
  const lgTile = lgx.enabled ? (() => {
    const ago = lgx.last_done ? Math.floor((Date.now() - new Date(lgx.last_done).getTime()) / 86400000) : null;
    let val, sub;
    if (lgx.phase === 'heating') { val = `Heating to ${n1(lgx.temp, 0, '°C')}`; sub = `then held ${n1(lgx.hold_minutes, 0)} min`; }
    else if (lgx.phase === 'holding') { const m = lgx.hold_start ? Math.floor((Date.now() - new Date(lgx.hold_start).getTime()) / 60000) : 0; val = `Holding ${n1(lgx.temp, 0, '°C')}`; sub = `${m} of ${n1(lgx.hold_minutes, 0)} min${lgx.immersion_used === 'yes' ? ' · immersion helped' : ''}`; }
    else if (lgx.phase === 'due') { val = 'Due'; sub = `next run (${t(w.window_start)}) heats to ${n1(lgx.temp, 0, '°C')} and holds ${n1(lgx.hold_minutes, 0)} min${lgx.last_failed ? ' · last attempt didn’t finish' : ''}`; }
    else { val = ago === 0 ? 'Done today' : `Done ${ago} day${ago === 1 ? '' : 's'} ago`; sub = `next due ${lgx.next_due ? new Date(lgx.next_due).toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' }) : '-'}${lgx.immersion_used === 'yes' ? ' · last one used the immersion' : ''}`; }
    return `<div class="gl-tile"><div class="lbl">Legionella</div><div class="val" style="font-size:16px">${val}</div><div class="sub">${sub}</div></div>`;
  })() : '';
  const usageTile = `<div class="gl-tile"><div class="lbl">Usage learned</div><div class="val num">${n1(w.expected_24h_kwh, 1, ' kWh')}</div><div class="sub">${days === 0 ? 'nothing learned yet, it starts logging tonight and builds a picture over the first few days' : `expected next 24 h, from ${days} day${days === 1 ? '' : 's'} of watching the tank${days < 3 ? ', still learning' : ''}`}</div></div>`;
  const pauseBtn = c.pause_helper
    ? (c.paused && d.gridwarm_control_mode === 'active'
        ? `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', false)">Resume</button>`
        : `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', true)">Pause</button>`)
    : '';
  const fixes = (c.blocked_items || []).map(b =>
    `<button class="gl-btn-sm" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} → ${esc(b.state)}</button>`).join(' ');
  return `
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:18px">
      <span style="color:var(--ink);font-weight:600">${esc(z.name)}</span>
      ${houseStatusPill(z, d)}
      ${fixes}
      ${pauseBtn}
    </div>
    <div class="gl-hero">${tankTile}${runTile}${lgTile}${usageTile}</div>
    ${w.slots && w.slots.length ? `<div style="margin-top:12px"><div class="lbl" style="margin-bottom:6px">Next 24 hours, cost of a kWh of hot water per half-hour (price ÷ COP)${w.status === 'running' || w.status === 'waiting' ? ', planned run in green' : ', no run needed'}; learned usage below</div>${renderDhwChart(w)}</div>` : ''}`;
}
// A chart with axes: gridlines inside the SVG, tick labels as HTML on
// either side (an SVG scaled with preserveAspectRatio=none stretches
// its text, which is why the old charts looked smeared), and an x-axis
// row aligned to the same columns as the bars.
function chartFrame(svgInner, H, leftTicks, rightTicks, xRow) {
  const PAD_T = 8, PAD_B = 6;
  const yPct = frac => `${(PAD_T + (1 - frac) * (H - PAD_T - PAD_B)) / H * 100}%`;
  const axis = (ticks, side) => `<div class="gl-chart-axis ${side}">${(ticks || []).map(t => `<span style="top:${yPct(t.frac)}">${esc(t.label)}</span>`).join('')}</div>`;
  const grid = (leftTicks || []).map(t => {
    const y = PAD_T + (1 - t.frac) * (H - PAD_T - PAD_B);
    return `<line x1="0" x2="${VB_W}" y1="${y.toFixed(1)}" y2="${y.toFixed(1)}" stroke="var(--line)" stroke-width="1" />`;
  }).join('');
  return `<div class="gl-chart">${axis(leftTicks, 'left')}<svg class="gl-triad-chart" viewBox="0 0 ${VB_W} ${H}" preserveAspectRatio="none" style="height:${H}px">${grid}${svgInner}</svg>${axis(rightTicks, 'right')}</div>
    ${xRow ? `<div class="gl-chart-x"><div></div><div>${xRow}</div><div></div></div>` : ''}`;
}
function yScale(lo, hi, H, padT = 8, padB = 6) {
  return v => padT + (1 - ((v - lo) / ((hi - lo) || 1))) * (H - padT - padB);
}
function niceTicks(lo, hi, count = 3) {
  const out = [];
  for (let i = 0; i < count; i++) {
    const v = lo + (hi - lo) * i / (count - 1);
    out.push({ frac: i / (count - 1), label: v.toFixed(Math.abs(hi - lo) < 5 ? 1 : 0) });
  }
  return out;
}
const hhmm = iso => new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' });
function renderDhwChart(w) {
  const slots = w.slots;
  const n = slots.length;
  const H = 120;
  const colW = VB_W / n;
  const scores = slots.map(s => s.score);
  const lo = 0, hi = Math.max(...scores, 0.1) * 1.1;
  const y = yScale(lo, hi, H);
  const ws = w.window_start ? new Date(w.window_start).getTime() : null;
  const we = w.window_end ? new Date(w.window_end).getTime() : null;
  // Green only for a run that's actually due or happening; otherwise the
  // window is just "where it would go if needed" -- an outline, not a run.
  const booked = w.status === 'running' || w.status === 'waiting';
  const bars = slots.map((s, i) => {
    const tms = new Date(s.x).getTime();
    const inWin = ws !== null && tms >= ws - 1000 && tms < we;
    const top = y(s.score), base = y(0);
    const fill = inWin && booked ? 'var(--green)' : 'var(--cyan)';
    const op = inWin && booked ? 0.9 : 0.35;
    const outline = inWin && !booked ? ' stroke="var(--green)" stroke-width="1.5" stroke-dasharray="3,2"' : '';
    return `<rect x="${(i * colW + 1).toFixed(1)}" y="${top.toFixed(1)}" width="${Math.max(1, colW - 2).toFixed(1)}" height="${(base - top).toFixed(1)}" fill="${fill}" opacity="${op}"${outline}><title>${esc(hhmm(s.x))}: ${s.price.toFixed(1)}p${s.grid_price !== undefined && Math.abs(s.grid_price - s.price) > 0.05 ? ` (tariff ${s.grid_price.toFixed(1)}p)` : ''} ÷ COP ${s.cop.toFixed(2)} = ${s.score.toFixed(1)}p per kWh of hot water</title></rect>`;
  }).join('');
  const xRow = barAxisLabels(n, 4, i => hhmm(slots[i].x));
  // Predicted tank temperature over the same timeline, right-hand axis.
  const tanks = slots.map(s => s.tank).filter(v => v !== null && v !== undefined);
  let tankLine = '', rightTicks = null;
  if (tanks.length) {
    const tlo = Math.floor(Math.min(...tanks, 30) / 5) * 5, thi = Math.ceil(Math.max(...tanks, 55) / 5) * 5;
    const yt = yScale(tlo, thi, H);
    const pts = slots.map((s, i) => (s.tank === null || s.tank === undefined) ? null : `${((i + 0.5) * colW).toFixed(1)},${yt(Number(s.tank)).toFixed(1)}`).filter(Boolean).join(' ');
    tankLine = `<polyline points="${pts}" fill="none" stroke="var(--amber)" stroke-width="2" />`
      + slots.map((s, i) => (s.tank === null || s.tank === undefined) ? '' : `<circle cx="${((i + 0.5) * colW).toFixed(1)}" cy="${yt(Number(s.tank)).toFixed(1)}" r="5" fill="transparent"><title>${esc(hhmm(s.x))}: tank ~${Number(s.tank).toFixed(0)}°C</title></circle>`).join('');
    rightTicks = niceTicks(tlo, thi, 3).map(t => ({ ...t, label: `${Number(t.label).toFixed(0)}°` }));
  }
  const legend = `<div class="gl-combo-legend" style="margin-bottom:4px">
      <span><span class="gl-legend-dot" style="background:var(--cyan);opacity:.5"></span>Cost of a kWh of hot water (p, left)</span>
      ${booked ? '<span><span class="gl-legend-dot" style="background:var(--green)"></span>Planned run</span>' : '<span><span class="gl-legend-dot" style="background:transparent;border:1px dashed var(--green)"></span>Cheapest slot if a run were needed (none is)</span>'}
      ${tankLine ? '<span><span class="gl-legend-dot" style="background:var(--amber)"></span>Tank temperature, predicted (°C, right)</span>' : ''}
    </div>`;
  const main = legend + chartFrame(bars + tankLine, H, niceTicks(lo, hi).map(t => ({ ...t, label: `${t.label}p` })), rightTicks, xRow);
  const prof = w.usage_profile_wh || [];
  let usage = '';
  if (prof.length) {
    const maxP = Math.max(...prof, 50);
    const d0 = new Date(slots[0].x);
    const startBucket = Math.floor((d0.getHours() * 60 + d0.getMinutes()) / 30);
    const UH = 44;
    const uy = yScale(0, maxP, UH, 4, 4);
    const ubars = prof.map((_, i) => {
      const v = prof[(startBucket + i) % 48];
      const top = uy(v), base = uy(0);
      return `<rect x="${(i * (VB_W / 48) + 1).toFixed(1)}" y="${top.toFixed(1)}" width="${(VB_W / 48 - 2).toFixed(1)}" height="${(base - top).toFixed(1)}" fill="var(--amber)" opacity="0.6"><title>${(v / 1000).toFixed(2)} kWh typically drawn in this half-hour</title></rect>`;
    }).join('');
    usage = `<div class="lbl" style="margin:8px 0 2px">Learned hot water use by half-hour (same timeline)</div>${chartFrame(ubars, UH, [{ frac: 1, label: `${(maxP / 1000).toFixed(1)} kWh` }, { frac: 0, label: '0' }], null, null)}`;
  }
  return main + usage;
}
// What GridWarm is doing with the heat pump and why, in plain words, from the
// engine's own figures (flow.why). null when it isn't running steadily: the
// older tiles stand in then.
let gwWhyOpen = false;
function gwWhen(t) {
  const x = new Date(t), days = Math.round((new Date(x).setHours(0, 0, 0, 0) - new Date().setHours(0, 0, 0, 0)) / 86400000);
  return `${gwHhmm(x)}${days === 1 ? ' tomorrow' : days > 1 ? ` on ${x.toLocaleDateString('en-GB', { weekday: 'long' })}` : ''}`;
}
function gwWhy(z, d) {
  const f = z.flow, w = f && f.why, c = z.control || {}, hp = z.hp || {};
  if (!w || !f.plan || !f.plan.length) return null;
  // No room reading: there's nothing true to say about the house (it read as 0 °C).
  if (z.current_temp === null || z.current_temp === undefined) return null;
  const k = (v) => `${Number(v).toFixed(1)} kW`, deg = (v, dp = 1) => `${Number(v).toFixed(dp)} °C`;
  const plan = f.plan, slotMs = plan.length > 1 ? new Date(plan[1].x) - new Date(plan[0].x) : 1800000;
  const endOf = (i) => new Date(plan[i].x).getTime() + slotMs;
  const hot = (p) => Number(p.heat_kwh) > 0.001;
  const room = Number(z.current_temp), mass = Number(z.learned_thermal_mass) || 0;
  // Rounded first, so the figures shown add up.
  const r1 = (v) => Math.round(Number(v) * 10) / 10;
  const loss = r1(w.loss_kw), make = r1(w.run_kw), spare = r1(make - loss);
  const water = Math.round(Number(f.steady_water_c));
  const doing = hpDoing(z) || {};
  const atI = plan.findIndex(p => Number(p.temp) >= Number(w.target));
  const offI = plan.findIndex(p => !hot(p)), onI = plan.findIndex(hot);
  const r = { water, perHour: 0, reach: room < Number(w.target) ? (atI >= 0 ? `about ${gwWhen(endOf(atI))}` : 'more than a day away') : 'at target now' };
  const paused = d.gridwarm_control_mode !== 'active' || c.status === 'paused';
  const running = doing.what === 'heating';
  if (paused) {
    r.head = 'GridWarm is not controlling the heating';
    r.why = `${d.gridwarm_control_mode !== 'active' ? 'It is set to read only' : 'It is paused'}, so the heat pump follows its own settings. The plan below is what GridWarm would do.`;
    return r;
  }
  if (c.status === 'blocked' || c.status === 'rejected') {
    r.head = 'GridWarm cannot control the heat pump';
    r.why = c.status === 'blocked' ? 'A setting on the heat pump is overriding it. Use the fix above.' : 'The heat pump undid the last command. GridWarm is sending it again every few minutes.';
    return r;
  }
  if (c.off_grid === 'yes' || c.rota === 'block') {
    const why = c.off_grid === 'yes' ? 'The power is off' : 'A planned power cut is under way';
    r.head = c.commanded === true || c.commanded === 'true' ? 'Emergency heat on battery' : 'Heating off to save the battery';
    r.why = `${why}. The heating only comes on if the house gets dangerously cold.`;
    return r;
  }
  if (c.held_off) {
    r.head = 'The heat pump is holding itself off';
    r.why = 'It was asked to run but kept its compressor off for 20 minutes. GridWarm tries again within the hour.';
    return r;
  }
  if (doing.what === 'dhw' || w.phase === 'tank') {
    r.head = doing.what === 'dhw' ? 'Heating the hot water' : 'Waiting for the hot water run';
    r.why = `The heat pump heats the tank or the house, not both, and the tank goes first. ${onI >= 0 ? `House heating is planned from about ${gwWhen(plan[onI].x)}.` : 'The house needs no heating in the next 24 hours.'}`;
    r.perHour = mass ? -loss * 1000 / mass : 0;
    return r;
  }
  const cyc = w.rest_h && w.run_h ? `After that, about ${Math.round(w.rest_h)} hours off, then ${Math.round(w.run_h)} hours on, at ${deg(w.outdoor_day, 0)} outside.` : '';
  if (w.phase === 'rest') {
    r.perHour = mass ? -loss * 1000 / mass : 0;
    r.head = onI >= 0 ? `Resting until about ${gwWhen(plan[onI].x)}` : 'Resting: no heating needed in the next 24 hours';
    r.why = `The house is ${deg(room)} and the target is ${deg(w.target)}. It is losing ${k(loss)}, less than the ${k(w.lowest_kw)} the pump makes at its lowest speed, so it rests while the house drifts down, then does another long run.`;
    r.qa = [['When does it start again?', `When the house drops below ${deg(w.target)}.${cyc ? ` ${cyc}` : ''}`],
      ['Why rest at all?', 'The pump cannot go any slower. Running on would overheat the house.'],
      ['Why not short bursts?', 'Starting up wastes electricity and wears the compressor. A few long runs do neither.']];
    return r;
  }
  r.perHour = running && mass ? spare * 1000 / mass : 0;
  const until = offI < 0 ? 'for at least the next 24 hours'
    : plan[offI].hot_water === 'yes' ? `until the hot water run at ${gwWhen(plan[offI].x)}` : `until about ${gwWhen(plan[offI].x)}`;
  const cold = w.cold === 'yes';
  r.head = doing.what === 'defrost' ? 'Defrosting, then back to heating'
    : running ? `Running slow and steady at about ${water} °C water ${until}` : `Starting a long, slow run at about ${water} °C water`;
  const balance = spare >= 0.1 ? `so the other ${k(spare)} is slowly warming it` : spare > -0.1 ? 'so it is holding steady' : `so it is ${k(-spare)} short`;
  const dearer = `cooler water uses less electricity: ${w.hotter_c} °C would use about ${w.hotter_pct}% more for the same heat`;
  r.why = cold
    ? `It is too cold for the pump's lowest speed (${k(w.lowest_kw)}) to hold the house, so it runs at one steady ${k(make)} instead. Your house is losing ${k(loss)} right now, ${balance}. ${water} °C is the coolest water that covers it, and ${dearer}.`
    : `The pump's lowest speed makes ${k(make)}. Your house is losing ${k(loss)}, ${balance}. ${water} °C is the coolest water that lets your radiators give off all ${k(make)}, and ${dearer}.`;
  if (running) r.bal = { loss, make, spare };
  const gap = Number(w.target) - room;
  r.qa = [['Why is it on?', gap > 0.05 ? `The house is ${deg(room)}, ${deg(gap)} below target.` : `A run carries on to ${deg(w.stop_at)}, so the next rest is a long one.`],
    [`Why ${water} °C water?`, `It is the coolest that lets your radiators give off the ${k(make)} ${cold ? 'the house needs' : 'the pump makes at its lowest speed'}.`],
    ['Why not cooler?', cold ? 'The house would slowly get colder.' : 'The pump cannot go slower. With cooler water it would shut off and restart.'],
    ['Why not hotter?', `It would warm up faster, but ${w.hotter_c} °C water uses about ${w.hotter_pct}% more electricity for the same heat.`],
    ['When does it stop?', `At ${deg(w.stop_at)}.${cyc ? ` ${cyc}` : ''}`],
    ['What would change this?', `A hot water run, a power cut, or a day colder than about ${w.copes_down_to ?? '-'} °C, when the lowest speed is not enough.`]];
  return r;
}
function renderWhy(w) {
  const bal = w.bal ? (() => {
    const { loss, make, spare } = w.bal, n = (v) => Number(v).toFixed(1);
    const part = (v, bg, t) => v > 0.05 ? `<div style="flex:${v} 1 0;background:${bg}" title="${t}, ${n(v)} kW">${t}<div class="num">${n(v)} kW</div></div>` : '';
    return `<div class="lbl">${spare >= 0 ? `Where the ${n(make)} kW is going` : `What the house is losing, ${n(loss)} kW`}</div><div class="gw-bal">${part(Math.min(loss, make), 'var(--cyan)', spare >= 0 ? 'Replacing what the house loses' : 'Covered by the heat pump')}${spare >= 0 ? part(spare, 'var(--green)', 'Warming the house') : part(-spare, 'var(--amber)', 'Short')}</div>`;
  })() : '';
  const qa = w.qa ? `<details ${gwWhyOpen ? 'open' : ''} ontoggle="gwWhyOpen = this.open"><summary>Why?</summary><dl>${w.qa.map(([q, a]) => `<dt>${esc(q)}</dt><dd>${esc(a)}</dd>`).join('')}</dl></details>` : '';
  return `<div class="gw-why"><div class="gw-head">${esc(w.head)}</div><p>${esc(w.why)}</p>${bal}${qa}</div>`;
}
function renderHouseHero(d) {
  const z = (d.thermal_zones || []).find(x => x.target_editable && !x.dhw);
  if (!z) return '';
  const f = z.flow || null;
  const hp = z.hp || {};
  const c = z.control || {};
  const n1 = (v, dp = 1, unit = '') => (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) ? '-' : `${Number(v).toFixed(dp)}${unit}`;
  const why = gwWhy(z, d);
  const roomTile = z.current_temp === null || z.current_temp === undefined
    ? `<div class="gl-tile"><div class="lbl">Room</div><div class="val" style="color:var(--amber);font-size:16px">no reading</div><div class="sub">room sensor unavailable, heating held on at ${n1(c.flow_setpoint, 0, '°C')} flow until it returns</div></div>`
    : `<div class="gl-tile"><div class="lbl">${z.rooms_averaged ? `House (${Math.round(Number(z.rooms_averaged))} rooms)` : 'Room'}</div><div class="val num">${n1(z.current_temp, 1, '°C')}</div>${why && Math.abs(why.perHour) >= 0.005 ? `<div class="sub">${why.perHour > 0 ? 'warming' : 'cooling'} about ${n1(Math.abs(why.perHour), 2)}°C an hour</div>` : ''}<div class="sub">outside ${n1(z.external_temp, 1, '°C')}${z.reading_from_fallback ? ` · <span style="color:var(--amber)">from fallback sensor (${esc(String(z.reading_from_fallback).split('.').pop())}), primary unavailable</span>` : ''}</div></div>`;
  // Following a room thermostat: show what GridWarm is actually using (that
  // thermostat's setpoint), not the saved fallback.
  const shs = d.space_heating_settings || {};
  const followEnt = shs.target_temp_entity || '';
  const liveTarget = Number(z.target_temp);
  const savedTarget = followEnt ? (pendingTarget ?? liveTarget) : Number(shs.target_temp ?? z.target_temp);
  const applying = followEnt ? (pendingTarget !== null && Math.abs(pendingTarget - liveTarget) > 0.05)
                             : Math.abs(savedTarget - liveTarget) > 0.05;
  const nightLine = shs.night_setback_enabled ? `<div class="sub">nights ${n1(shs.night_setback_temp, 1, '°C')} ${esc(shs.night_setback_window || '')}, warm again by the end</div>` : '';
  const followLine = followEnt ? `<div class="sub">set on ${esc(followEnt.split('.').pop().replace(/_/g, ' '))}, its dial or app changes it too</div>` : '';
  const targetTile = `<div class="gl-tile"><div class="lbl">Target</div><div class="val num"><span class="gl-target-val">${n1(savedTarget, 1, '°C')}</span><span class="gl-stepper"><button title="−0.5 °C" onclick="setZoneTargetTo((pendingTarget ?? ${savedTarget}) - 0.5)">−</button><button title="+0.5 °C" onclick="setZoneTargetTo((pendingTarget ?? ${savedTarget}) + 0.5)">+</button></span></div>${applying ? '<div class="sub" style="color:var(--amber)">applying, GridWarm re-plans within 30 seconds</div>' : ''}${why ? `<div class="sub">${why.reach}</div><div class="sub">stops at ${n1(f.why.stop_at, 1, '°C')}, restarts below ${n1(f.why.target, 1, '°C')}</div>${followLine}</div>` : `${followLine}${nightLine}<div class="sub">may drift ${n1(d.space_heating_settings && d.space_heating_settings.comfort_below, 1)}° below / ${n1(d.space_heating_settings && d.space_heating_settings.comfort_above, 1)}° above for cheaper slots</div></div>`}`;
  const sched = !!(f && f.plan && f.plan.length);
  const flowTile = c.flow_entity
    ? `<div class="gl-tile"><div class="lbl">Flow setpoint</div><div class="val num">${c.commanded === false ? '<span style="font-size:16px;color:var(--dim)">off</span>' : n1(c.flow_setpoint, 0, '°C')}</div><div class="sub">unit set to ${n1(hp.flow_setpoint_live, 0, '°C')}${sched ? '' : ` · water out ${n1(hp.flow_temp, 0, '°C')} / back ${n1(hp.return_temp, 0, '°C')}`}${f && c.commanded !== false && Math.abs(Number(f.flow_setpoint_wanted) - Number(c.flow_setpoint)) >= 0.5 ? ` · plan wants ${n1(f.flow_setpoint_wanted, 0, '°C')}` : ''}</div></div>`
    : '';
  const doing = hpDoing(z);
  const hpLabel = doing ? doing.label : (z.heating_on ? 'Heating' : 'Not heating');
  const hpOn = doing ? doing.running : z.heating_on;
  const hpTile = `<div class="gl-tile"><div class="lbl">Heat pump</div><div class="val" style="font-size:16px"><span class="gl-legend-dot" style="background:${hpOn ? 'var(--green)' : 'var(--dim)'}"></span>${esc(hpLabel)}</div><div class="sub">${hp.compressor_hz !== undefined && hp.compressor_hz !== null ? `compressor ${n1(hp.compressor_hz, 0, ' Hz')} · ` : ''}${n1(hp.thermal_kw, 1, ' kW')} out</div>${copLine(z.cop_breakdown, hp.live_cop)}</div>`;
  const fault = hpFault(d);
  const wk = (z.cop_breakdown || {}).week;
  const hzNow = Number(hp.compressor_hz);
  const hpTileSched = `<div class="gl-tile"><div class="lbl">Compressor</div><div class="val num">${Number.isFinite(hzNow) ? (hzNow > 5 ? n1(hzNow, 0, ' Hz') : 'Off') : n1(hp.thermal_kw, 1, ' kW')}</div><div class="sub">water out ${n1(hp.flow_temp, 0, '°C')} / back ${n1(hp.return_temp, 0, '°C')}${wk ? ` · COP ${n1(wk, 1)} last week` : ''}</div>${fault ? `<div class="sub" style="color:var(--red)">fault ${esc(fault.code)}: ${esc(fault.text)}</div>` : ''}</div>`;
  const heatingNow = doing && doing.what === 'heating';
  const waterTile = why ? `<div class="gl-tile"><div class="lbl">Water</div><div class="val num">${n1(hp.flow_temp, 0, '°C')}${heatingNow && Math.abs(Number(hp.flow_temp) - why.water) >= 1.5 ? ` <span style="font-size:14px;color:var(--dim)">heading for ${why.water}°C</span>` : ''}</div><div class="sub">back from the radiators at ${n1(hp.return_temp, 0, '°C')}</div><div class="sub">pump setting ${n1(hp.flow_setpoint_live ?? c.flow_setpoint, 0, '°C')}${heatingNow ? ', follows just under the water' : ''}</div></div>` : '';
  const lowest = why && hzNow > 5 && f.why.min_hz && hzNow <= Number(f.why.min_hz) + 3;
  const pumpTile = why ? `<div class="gl-tile"><div class="lbl">Heat pump</div><div class="val num">${lowest ? 'Lowest speed' : hzNow > 5 ? n1(hzNow, 0, ' Hz') : 'Off'}</div>${hzNow > 5 ? `<div class="sub">${lowest ? `${n1(hzNow, 0, ' Hz')}, ` : ''}making ${n1(hp.thermal_kw, 1, ' kW')} of heat now</div>` : ''}${wk ? `<div class="sub">COP ${n1(wk, 1)} last week</div>` : ''}${fault ? `<div class="sub" style="color:var(--red)">fault ${esc(fault.code)}: ${esc(fault.text)}</div>` : ''}</div>` : '';
  const planTile = f
    ? (Number(f.required_kw) < 0.05
        ? (() => {
            const nxt = (f.plan || []).find(p => Number(p.heat_kwh) > 0.001);
            const when = nxt ? new Date(nxt.x) : null;
            const label = when ? `${when.toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' })}${when.toDateString() === new Date().toDateString() ? '' : ' tomorrow'}` : null;
            return `<div class="gl-tile"><div class="lbl">Plan</div><div class="val" style="font-size:16px">${label ? `Off now · heats from ${label}` : 'No heat in the next 24 h'}</div><div class="sub">${label ? `at ${nxt.flow || '-'}°C flow, COP ${n1(nxt.cop, 1)}` : 'the house stays in its band on its own'} · next 24 h ${n1(f.plan_elec_kwh_today, 1, ' kWh')} ≈ £${n1(f.plan_cost_today, 2)}</div></div>`;
          })()
        : `<div class="gl-tile"><div class="lbl">Plan</div><div class="val num">${n1(f.required_kw, 1, ' kW')}</div><div class="sub">needed now · predicted COP ${n1(f.predicted_cop, 2)} · today ${n1(f.plan_elec_kwh_today, 1, ' kWh')} ≈ £${n1(f.plan_cost_today, 2)}${f.plan_status === 'fallback' ? ' · <span style="color:var(--amber)">solver unavailable, steady-state plan</span>' : ''}</div></div>`)
    : '';
  const fixes = (c.blocked_items || []).map(b =>
    `<button class="gl-btn-sm" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} → ${esc(b.state)}</button>`).join(' ');
  const pauseBtn = c.pause_helper
    ? (c.paused && d.gridwarm_control_mode === 'active'
        ? `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', false)">Resume</button>`
        : `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', true)">Pause</button>`)
    : '';
  const pricingNote = f && f.pricing_mode
    ? `<div class="gl-sub" style="margin-top:6px">${f.pricing_mode === 'battery' ? 'Electricity priced via the battery plan: cheap-rate energy from the battery where it covers the heating, the tariff only where GridLock expects it to run flat or export, so most of the day the plan is simply chasing COP.' : f.pricing_mode === 'cop' ? 'Prices ignored: the plan minimises electricity, i.e. maximises COP.' : 'Priced at the import tariff, as if there were no battery.'}</div>`
    : '';
  const learned = `${pricingNote}<div class="gl-sub" style="margin-top:8px">Learned so far: radiators ${n1(z.learned_emitter_w_at_dt50, 0, ' W')} at ΔT50 (started ${n1(z.config_emitter_w_at_dt50, 0)}), COP factor ${n1(z.learned_cop_eta, 2)} (started ${n1(z.config_cop_eta, 2)}${(z.cop_breakdown || {}).week ? `, set daily from the heat pump's own meters: COP ${n1(z.cop_breakdown.week, 1)} over the last week` : (z.measured_runs || []).length ? `, from ${(z.measured_runs || []).length} measured run${(z.measured_runs || []).length === 1 ? '' : 's'}` : ', no measurements yet'}), thermal mass ${n1(z.learned_thermal_mass, 0, ' Wh/°C')} (started ${n1(z.config_thermal_mass, 0)}), compressor minimum ${n1(z.learned_min_output_w, 0, ' W')} (${z.min_output_learned === 'yes' ? 'learned from your unit' : 'default, learns once it has run steadily'}), heat loss ${n1(z.learned_heat_loss_degrees, 4)} °C/h/°C from ${Math.round(Number(z.thermal_learning_observations) || 0)} cooling observations.</div>`;
  return `
    <div style="display:flex;gap:10px;align-items:center;flex-wrap:wrap;margin-top:10px">
      ${sched ? `<span style="color:var(--ink);font-weight:600">Heat pump</span><span class="gl-pill ${hpOn ? 'gl-pill-charge' : 'gl-pill-eco'}">${esc(doing && doing.what === 'dhw' ? 'Heating hot water' : hpLabel)}</span><span class="gw-hdr-gap"></span>` : ''}
      <span style="color:var(--ink);font-weight:600">${esc(z.name)}</span>
      ${houseStatusPill(z, d, sched)}
      ${fixes}
      ${pauseBtn}
      ${sched ? renderHotWaterInline(d) : ''}
    </div>
    ${c.blocked && c.blocked.length ? `<div class="gl-sub" style="color:var(--amber);margin-top:4px">${esc(c.blocked.join(' · '))}</div>` : ''}
    ${why ? renderWhy(why) : ''}
    <div class="gl-hero">${roomTile}${targetTile}${why ? waterTile + pumpTile : flowTile + (sched ? hpTileSched : hpTile + planTile)}</div>
    ${f && f.plan && f.plan.length ? renderHeatSchedule(z, d) + renderPlanTrust(z, d) : learned}`;
}
// GridWarm's next 24 hours as a schedule: one line on what it will do, the
// totals, then labelled blocks on a timeline (price, heating runs, hot water
// runs, expected room temperature). Replaced a single chart that mixed kWh
// bars, a °C axis and five overlays.
function gwRuns(plan, test) {
  const runs = [];
  plan.forEach((p, i) => {
    if (!test(p)) return;
    const last = runs[runs.length - 1];
    if (last && last.end === i) last.end = i + 1;
    else runs.push({ start: i, end: i + 1 });
  });
  return runs;
}
function gwHhmm(x) {
  return new Date(x).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', hour12: false });
}
// What the unit actually did, from the diagnostics' on/off sessions:
// [{s, e}] in ms. House heating is compressor time minus hot water time.
function gwPastRuns(d, from, to) {
  const sessions = ((d.heatpump_diagnostics || {}).sessions) || {};
  const pick = (re) => {
    const e = Object.keys(sessions).find(k => re.test(k));
    if (!e) return [];
    return sessions[e].filter(sg => /^on$/i.test(String(sg.state))).map(sg => ({
      s: Math.max(new Date(sg.start).getTime(), from),
      e: Math.min(sg.end ? new Date(sg.end).getTime() : to, to),
    })).filter(r => r.e > r.s);
  };
  const comp = pick(/compressor_running$/);
  const dhw = pick(/power_dhw_t5s$/);
  const tbh = pick(/electric_heater_tbh$/);
  const heat = [];
  comp.forEach(c => {
    let parts = [c];
    dhw.forEach(h => {
      parts = parts.flatMap(p => (h.e <= p.s || h.s >= p.e) ? [p]
        : [{ s: p.s, e: h.s }, { s: h.e, e: p.e }].filter(q => q.e - q.s > 60000));
    });
    heat.push(...parts);
  });
  return { heat, dhw, tbh, known: Object.keys(sessions).length > 0 };
}
function renderHeatSchedule(z, d) {
  const f = z.flow, plan = f.plan, n = plan.length;
  const slotMs = n > 1 ? (new Date(plan[1].x) - new Date(plan[0].x)) : 1800000;
  const t0 = new Date(plan[0].x).getTime();
  const tEnd = t0 + n * slotMs;
  const now = Math.min(Math.max(Date.now(), t0), tEnd);
  const from = now - 24 * 3600 * 1000;
  const span = tEnd - from;
  const at = (t) => `${((t - from) / span * 100).toFixed(3)}%`;
  const wid = (a, b) => `${(Math.max(b - a, 0) / span * 100).toFixed(3)}%`;
  const slotT = (i) => t0 + i * slotMs;
  const endTime = (i) => gwHhmm(new Date(slotT(i)).toISOString());
  const cheapP = Number(d.cheap_rate_p) || 10;
  const isCheap = (p) => Number(p.price) <= cheapP;
  const n1 = (v, dp = 1) => Number(v).toFixed(dp);
  const heatRuns = gwRuns(plan, p => Number(p.heat_kwh) > 0.001).map(r => {
    const slots = plan.slice(r.start, r.end);
    const kwh = slots.reduce((a, p) => a + Number(p.heat_kwh), 0);
    const cheapKwh = slots.filter(isCheap).reduce((a, p) => a + Number(p.heat_kwh), 0);
    const flows = slots.map(p => p.flow).filter(v => v !== null && v !== undefined);
    const fl = flows.length ? (flows[0] === flows[flows.length - 1] ? `${flows[0]} °C flow` : `${flows[0]} to ${flows[flows.length - 1]} °C flow`) : '';
    return { ...r, kwh, cheap: cheapKwh >= kwh / 2, label: `${endTime(r.start)} to ${endTime(r.end)}`, what: `${n1(kwh)} kWh${fl ? ', ' + fl : ''}` };
  });
  const hwRuns = gwRuns(plan, p => p.hot_water === 'yes');
  const priceRuns = [];
  plan.forEach((p, i) => {
    const c = isCheap(p), last = priceRuns[priceRuns.length - 1];
    if (last && last.cheap === c) last.end = i + 1;
    else priceRuns.push({ start: i, end: i + 1, cheap: c, price: Number(p.price) });
  });
  const totalHeat = heatRuns.reduce((a, r) => a + r.kwh, 0);
  const cheapHeat = heatRuns.filter(r => r.cheap).reduce((a, r) => a + r.kwh, 0);
  const temps = plan.map(p => Number(p.temp));
  const plural = (k, w) => `${k === 1 ? 'One' : k === 2 ? 'Two' : k === 3 ? 'Three' : k} ${w}${k === 1 ? '' : 's'}`;
  let headline;
  if (!heatRuns.length) headline = 'No heating planned in the next 24 hours: the house holds its band on its own.';
  else {
    const parts = [plural(heatRuns.length, 'heating run').replace(/^./, c => c.toUpperCase())];
    if (hwRuns.length) parts.push(plural(hwRuns.length, 'hot water run').toLowerCase());
    const heatHours = plan.filter(p => Number(p.heat_kwh) > 0.001).length * slotMs / 3600000;
    const cheapShare = totalHeat > 0 ? plan.filter(isCheap).reduce((a, p) => a + Number(p.heat_kwh), 0) / totalHeat : 0;
    const cy = f.cycle;
    headline = `Next 24 hours: heating for ${cy ? `about ${Math.round(cy.run_hours)} hours in ${cy.runs} run${cy.runs === 1 ? '' : 's'}` : `${heatHours % 1 ? n1(heatHours) : heatHours} hours`}${hwRuns.length ? `, ${plural(hwRuns.length, 'hot water run').toLowerCase()}` : ''}, ${Math.round(cheapShare * 100)}% of the heat on the night rate.`;
  }
  const saved = Number(z.predicted_cost_today_baseline) - Number(z.predicted_cost_today);
  const fig = (lbl, val, color) => `<div class="gw-fig"><div class="lbl">${lbl}</div><div class="val num"${color ? ` style="color:${color}"` : ''}>${val}</div></div>`;
  const figures = `<div class="gw-figs">
    ${fig('Heat', `${n1(f.plan_heat_kwh_today)} kWh`)}
    ${fig('Electricity', `${n1(f.plan_elec_kwh_today)} kWh`)}
    ${fig('Cost', `£${n1(f.plan_cost_today, 2)}`, 'var(--amber)')}
    ${Number.isFinite(saved) && saved > 0.005 ? fig('Saved vs holding the target', `£${n1(saved, 2)}`, 'var(--green)') : ''}
    ${fig('Room', `${n1(Math.min(...temps))} to ${n1(Math.max(...temps))} °C`)}
  </div>`;
  // Labels only where the block is wide enough to hold them.
  const block = (a, b, bg, title, sub, past, hover) => {
    const w = (b - a) / span;
    const showTitle = w > (past ? 0.055 : 0.035);
    const showSub = !past && w > 0.09;
    return `<div class="gw-block${past ? ' gw-past' : ''}" style="left:${at(a)};width:${wid(a, b)};background:${bg}" title="${esc(hover || title + (sub ? ', ' + sub : ''))}">${showTitle ? `<div>${esc(title)}</div>` : ''}${showSub && sub ? `<div class="num">${esc(sub)}</div>` : ''}</div>`;
  };
  const hws = d.hot_water_settings || {};
  const hwSub = hws.night_target ? `Tank to ${n1(hws.night_target, 0)} °C` : 'Hot water';
  const tz = (d.thermal_zones || []).find(x => x.dhw);
  const tankNow = tz && tz.current_temp !== null && tz.current_temp !== undefined ? `<div class="lbl">tank ${n1(tz.current_temp)} °C now</div>` : '';
  const lgx = (tz && tz.dhw && tz.dhw.legionella) || {};
  let lgNote = '';
  if (lgx.enabled) {
    if (lgx.phase === 'heating' || lgx.phase === 'holding') lgNote = `legionella cycle running, ${n1(lgx.temp, 0)} °C`;
    else if (lgx.phase === 'due') lgNote = `legionella cycle due, next run heats to ${n1(lgx.temp, 0)} °C`;
    else if (lgx.last_done) {
      const ago = Math.floor((Date.now() - new Date(lgx.last_done).getTime()) / 86400000);
      const due = lgx.next_due ? new Date(lgx.next_due).toLocaleDateString('en-GB', { weekday: 'short', day: '2-digit', month: '2-digit' }).replace('/', '-') : '';
      lgNote = `legionella done ${ago === 0 ? 'today' : ago === 1 ? 'yesterday' : `${ago} days ago`}${due ? `, next ${due}` : ''}`;
    }
  }
  // Past 24 h price: a fixed time-of-use tariff repeats daily, so yesterday's
  // price is the plan's price at the same clock time; a tariff with more
  // than a handful of different prices (Agile) isn't guessed at.
  const distinct = new Set(plan.map(p => Number(p.price).toFixed(2))).size;
  const DAY = 24 * 3600 * 1000;
  const priceAt = (t) => {
    if (n * slotMs < DAY) return null;
    const i = Math.floor(((((t - t0) % DAY) + DAY) % DAY) / slotMs);
    return i >= 0 && i < n ? plan[i] : null;
  };
  const pastPrice = [];
  if (distinct <= 4) {
    for (let t = Math.floor(from / slotMs) * slotMs; t < now; t += slotMs) {
      const p = priceAt(t);
      if (!p) continue;
      const c = isCheap(p), last = pastPrice[pastPrice.length - 1];
      if (last && last.cheap === c && last.e >= t) last.e = Math.min(t + slotMs, now);
      else pastPrice.push({ s: Math.max(t, from), e: Math.min(t + slotMs, now), cheap: c });
    }
  }
  const cheapAt = (t) => { const p = priceAt(t); return p ? isCheap(p) : null; };
  const priceRow = pastPrice.map(r => `<div class="gw-price gw-past" style="left:${at(r.s)};width:${wid(r.s, r.e)};background:${r.cheap ? 'var(--cyan)' : 'var(--amber)'}"></div>`).join('')
    + priceRuns.map(r => `<div class="gw-price" style="left:${at(Math.max(slotT(r.start), now))};width:${wid(Math.max(slotT(r.start), now), slotT(r.end))};background:${r.cheap ? 'var(--cyan)' : 'var(--amber)'}">${(slotT(r.end) - slotT(r.start)) / span > 0.05 ? `<span class="num">${n1(r.price, 1)}p${r.cheap ? `, ${endTime(r.start)} to ${endTime(r.end)}` : ''}</span>` : ''}</div>`).join('');
  const past = gwPastRuns(d, from, now);
  const pastColor = (r) => { const c = cheapAt((r.s + r.e) / 2); return c === null ? 'var(--dim)' : c ? 'var(--cyan)' : 'var(--amber)'; };
  const hm = (t) => gwHhmm(new Date(t).toISOString());
  const pastHeat = past.heat.map(r => block(r.s, r.e, 'var(--green)', 'Heating', '', true, `Heating ${hm(r.s)} to ${hm(r.e)}${pastColor(r) === 'var(--amber)' ? ', peak rate' : pastColor(r) === 'var(--cyan)' ? ', night rate' : ''}`)).join('');
  const pastHw = past.dhw.map(r => block(r.s, r.e, 'var(--violet)', 'Hot water', '', true, `Hot water ${hm(r.s)} to ${hm(r.e)}`)).join('');
  const pastTbh = past.tbh.map(r => `<div class="gw-tbh" style="left:${at(r.s)};width:max(4px, ${wid(r.s, r.e)})" title="Immersion ${esc(hm(r.s))} to ${esc(hm(r.e))}"></div>`).join('');
  // The plan: heating and hot water blocks, and whatever's left is resting.
  // The unit can't turn down to the plan's average: it runs at its minimum,
  // rests, and runs again. A strip along the block shows about how often.
  const runStrip = (r) => {
    const cy = f.cycle;
    if (!cy || !(totalHeat > 0)) return '';
    const a = Math.max(slotT(r.start), now), b = slotT(r.end);
    const runMs = cy.run_hours * 3600000 * (r.kwh / totalHeat);
    const k = Math.max(1, Math.round(runMs / (cy.run_min * 60000)));
    const period = (b - a) / k, on = Math.min(period, runMs / k);
    return Array.from({ length: k }, (_, i) => `<div class="gw-run" style="left:${at(a + i * period + (period - on) / 2)};width:${wid(0, on)}" title="Expected run, about ${cy.run_min} minutes"></div>`).join('');
  };
  const futHeat = heatRuns.map(r => block(Math.max(slotT(r.start), now), slotT(r.end), 'var(--green)', 'Heating', `${endTime(Math.max(r.start, Math.floor((now - t0) / slotMs)))} to ${endTime(r.end)}, ${r.what}`) + runStrip(r)).join('');
  const tankFrom = tz && tz.current_temp !== null && tz.current_temp !== undefined ? `tank ${n1(tz.current_temp, 0)} to ` : 'tank to ';
  const futHw = hwRuns.map(r => block(Math.max(slotT(r.start), now), slotT(r.end), 'var(--violet)', 'Hot water', `${endTime(r.start)} to ${endTime(r.end)}${hws.night_target ? `, ${tankFrom}${n1(hws.night_target, 0)} °C` : ''}`)).join('');
  const busy = [...past.heat, ...past.dhw,
    ...heatRuns.map(r => ({ s: Math.max(slotT(r.start), now), e: slotT(r.end) })),
    ...hwRuns.map(r => ({ s: Math.max(slotT(r.start), now), e: slotT(r.end) }))].sort((a, b) => a.s - b.s);
  const rests = [];
  let cursor = from;
  busy.forEach(r => { if (r.s - cursor > slotMs) rests.push({ s: cursor, e: r.s }); cursor = Math.max(cursor, r.e); });
  if (tEnd - cursor > slotMs) rests.push({ s: cursor, e: tEnd });
  const restHtml = rests.filter(r => (r.e - r.s) / span > 0.05)
    .map(r => `<div class="gw-rest" style="left:${at(r.s)};width:${wid(r.s, r.e)}" title="Resting ${esc(hm(r.s))} to ${esc(hm(r.e))}">Resting</div>`).join('');
  const iMax = temps.indexOf(Math.max(...temps));
  const keep = [];
  for (const i of [...new Set([0, iMax, Math.round((iMax + n - 1) / 2), n - 1])].sort((a, b) => a - b)) {
    if (!keep.length || i - keep[keep.length - 1] >= Math.max(3, n / 10)) keep.push(i);
  }
  const marks = keep.map((i, k) => `<div class="num gw-mark" style="left:${at(slotT(i) + slotMs / 2)}${k === keep.length - 1 && keep.length > 1 ? ';transform:translateX(-100%)' : ''}">${n1(temps[i])}°</div>`).join('');
  const H = 3600 * 1000;
  const ticks = [];
  for (let t = Math.ceil(from / H) * H; t <= tEnd; t += H) {
    const dt = new Date(t);
    if (dt.getHours() % 6) continue;
    const x = (t - from) / span * 100;
    const lbl = dt.getHours() === 0 ? dt.toLocaleDateString('en-GB', { weekday: 'short' }) : hm(t);
    ticks.push(`<span style="left:${x.toFixed(2)}%;${x > 96 ? 'transform:translateX(-100%)' : x > 2 ? 'transform:translateX(-50%)' : ''}">${lbl}</span>`);
  }
  const nowLine = `<div class="gw-now" style="left:${at(now)}"></div>`;
  return `
    <div class="gw-sched">
      <div class="${f.why ? 'gw-next' : 'gw-head'}">${esc(headline)}</div>
      ${figures}
      <div class="gw-grid">
        <div></div><div class="gw-split"><span class="lbl" style="left:0">Last 24 hours, what it did</span><span class="lbl" style="left:${at(now)};padding-left:8px">Now, then the plan</span></div>
        <div class="lbl">Price</div><div class="gw-track gw-track-price">${priceRow}${nowLine}</div>
        <div class="gw-row-l">Heat pump${tankNow}</div><div class="gw-track">${restHtml}${pastHeat}${pastHw}${pastTbh}${futHeat}${futHw}${nowLine}</div>
        <div></div><div class="gw-legend"><span><i style="background:var(--green)"></i>Heating</span><span><i style="background:var(--violet)"></i>Hot water</span>${past.tbh.length ? '<span><i style="background:var(--red)"></i>Immersion</span>' : ''}<span><i style="background:var(--green);opacity:.5"></i>faded: what it did</span>${f.cycle ? '<span><i class="gw-run-key"></i>expected runs, times approximate</span>' : ''}${lgNote ? `<span class="gw-legend-end">${esc(lgNote)}</span>` : ''}</div>
        <div class="lbl">Room, expected</div><div class="gw-marks">${marks}</div>
        <div></div><div class="num gw-ticks gw-ticks-abs">${ticks.join('')}</div>
      </div>
    </div>`;
}
// Can the plan be trusted? Heat it plans for the next 24 h against the heat
// the unit's own meters say went into heating, per day, over the last week,
// plus which model values are learned and which are still starting values.
function renderPlanTrust(z, d) {
  const f = z.flow;
  const days = ((d.cop || {}).days || []).filter(x => x.ok && x.heating && Number(x.heating.heat_kwh) > 0);
  const todayIso = new Date().toISOString().slice(0, 10);
  const full = days.filter(x => x.date < todayIso).slice(-7);
  const n1 = (v, dp = 1) => Number(v).toFixed(dp);
  let verdict = '';
  let compare = '';
  const planned = Number(f.plan_heat_kwh_today);
  const outsidePlan = f.plan.reduce((a, p) => a + Number(p.external), 0) / f.plan.length;
  if (full.length >= 3 && planned >= 0) {
    const used = full.reduce((a, x) => a + Number(x.heating.heat_kwh), 0) / full.length;
    const outsideUsed = full.reduce((a, x) => a + Number(x.heating.outdoor ?? x.outdoor), 0) / full.length;
    const warmer = outsidePlan - outsideUsed;
    // Last week's heat moved to tomorrow's weather by the house's heat loss
    // per degree (learned: heat loss x thermal mass, W per °C).
    const ua = Number(z.learned_heat_loss_degrees) * Number(z.learned_thermal_mass);
    const scaled = ua > 0 ? Math.max(0, used - ua * warmer * 24 / 1000) : used;
    // Heat the plan takes out of (or puts into) the house by letting it
    // cool or warm over the day: that's planned, not missing.
    const tEndC = Number(f.plan[f.plan.length - 1].temp), drift = tEndC - Number(z.current_temp);
    const stored = Number(z.learned_thermal_mass) > 0 ? drift * Number(z.learned_thermal_mass) / 1000 : 0;
    const expected = Math.max(0, scaled + stored);
    const ratio = expected > 0 ? planned / expected : 1;
    const note = `Planned for the next 24 h: ${n1(planned)} kWh of heat, outside about ${n1(outsidePlan)} °C. The last ${full.length} days the heating put out ${n1(used, 0)} kWh a day, outside about ${n1(outsideUsed)} °C${ua > 0 && Math.abs(warmer) > 0.5 ? `, which is about ${n1(scaled, 0)} kWh at tomorrow's temperature` : ''}.${Math.abs(drift) >= 0.2 ? ` The plan lets the house ${drift < 0 ? 'cool' : 'warm'} by ${n1(Math.abs(drift))} °C, which ${drift < 0 ? 'saves' : 'takes'} about ${n1(Math.abs(stored), 0)} kWh.` : ''}`;
    if (ratio < 0.6) verdict = `<div class="gw-verdict bad"><div>Probably not yet: it plans about ${ratio < 0.15 ? 'a tenth' : ratio < 0.4 ? `a ${ratio < 0.28 ? 'fifth' : 'third'}` : 'half'} of the heat the house should need.</div><div class="lbl">${esc(note)}</div></div>`;
    else if (ratio > 1.6) verdict = `<div class="gw-verdict warn"><div>It plans more heat than the house has been using.</div><div class="lbl">${esc(note)}</div></div>`;
    else verdict = `<div class="gw-verdict good"><div>Yes: in line with what the house has been using.</div><div class="lbl">${esc(note)}</div></div>`;

  } else {
    verdict = `<div class="gw-verdict"><div>Not enough metered days yet to check the plan against.</div></div>`;
  }
  const same = (a, b) => Math.abs(Number(a) - Number(b)) < 0.5;
  const row = (name, val, src, ok) => `<tr><td>${name}</td><td class="num" style="text-align:right">${val}</td><td style="color:${ok ? 'var(--green)' : 'var(--red)'}">${src}</td></tr>`;
  const obs = Number(z.thermal_learning_observations) || 0;
  const weekCop = (z.cop_breakdown || {}).week;
  const table = `<table class="gw-model"><thead><tr><th>Value</th><th style="text-align:right">Now</th><th>Source</th></tr></thead><tbody>
    ${row('Thermal mass', `${Number(z.learned_thermal_mass).toLocaleString()} Wh/°C`, same(z.learned_thermal_mass, z.config_thermal_mass) ? 'Starting value, not learned yet' : 'Learned from the metered heat', !same(z.learned_thermal_mass, z.config_thermal_mass))}
    ${z.learned_gain_w != null ? row('Free heat (people, appliances, cooking)', `${Number(z.learned_gain_w).toLocaleString()} W`, z.gain_from_meters ? 'Learned from a month of metered heat' : 'Starting value: needs about 10 days with different weather', !!z.gain_from_meters) : ''}
    ${row('Heat loss', `${z.learned_heat_loss_degrees} °C/h/°C`, obs ? `Learned, ${obs} cool-downs` : 'Starting value, not learned yet', obs > 0)}
    ${row('Radiators', `${Number(z.learned_emitter_w_at_dt50).toLocaleString()} W`, same(z.learned_emitter_w_at_dt50, z.config_emitter_w_at_dt50) ? 'Starting value, not learned yet' : 'Learned', !same(z.learned_emitter_w_at_dt50, z.config_emitter_w_at_dt50))}
    ${row('Pump minimum output', `${Number(z.learned_min_output_w).toLocaleString()} W`, z.min_output_learned === 'yes' ? 'Learned: below this it runs and rests' : 'Starting value, not learned yet', z.min_output_learned === 'yes')}
    ${row('Water above its setting, on average', z.learned_water_offset != null ? `${n1(z.learned_water_offset)} °C` : '-', z.learned_water_offset != null ? 'Learned from the metered heat' : 'Not learned yet: needs a day of heating', z.learned_water_offset != null)}
    ${f.measured_cop ? row('Heating COP', n1(f.measured_cop), "From the unit's meters, last 7 days", true) : row('COP factor', n1(z.learned_cop_eta, 2), !same(z.learned_cop_eta * 100, z.config_cop_eta * 100) ? "From the unit's meters" : weekCop ? `Starting value: the meters' COP ${n1(weekCop, 1)} is beyond what the model allows` : 'Starting value', !same(z.learned_cop_eta * 100, z.config_cop_eta * 100))}
  </tbody></table>`;
  const cyc = (d.heatpump_diagnostics || {}).cycling;
  const cycBad = cyc && cyc.verdict === 'short_cycling';
  const cycling = cyc ? `<div class="gl-h" style="font-size:15px;margin-top:16px">Is it short cycling?</div><div class="gw-verdict ${cycBad ? 'bad' : 'good'}"><div>${cycBad ? 'Yes: the compressor is starting too often or stopping too soon.' : 'No.'}</div><div class="lbl">Last 24 hours: ${Number(cyc.starts) || 0} starts${cyc.median_min != null ? `, typical run ${cyc.median_min} minutes, shortest ${cyc.shortest_min}` : ''}${Number(cyc.short_runs) ? `, ${cyc.short_runs} under 10 minutes` : ''}. Most starts in an hour: ${Number(cyc.max_starts_per_hour) || 0}.</div></div>` : '';
  const allLearned = !same(z.learned_thermal_mass, z.config_thermal_mass) && obs > 0;
  return `<div class="gw-trust">
    <div><div class="gl-h" style="font-size:15px">Can you trust this plan?</div>${verdict}${compare}
    <details class="gw-built" ${allLearned ? '' : 'open'}><summary>What the plan is built on</summary>${table}</details>${cycling}</div>
  </div>`;
}
let zoneRenameBusy = false;
async function renameZone(realName, currentDisplayName) {
  if (zoneRenameBusy) return;
  const next = window.prompt('Rename this zone (leave blank to reset):', currentDisplayName);
  if (next === null) return;  // cancelled
  zoneRenameBusy = true;
  try {
    await fetch('api/gridwarm-rename-zone', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ zone: realName, display_name: next.trim() }),
    });
  } catch (e) { /* surfaced on next refresh() if the engine never picks it up */ }
  zoneRenameBusy = false;
  refresh();
}
let warrantyBusy = false;
async function addWarranty() {
  if (warrantyBusy) return;
  const field = id => document.getElementById(id);
  const name = field('gl-warranty-name').value.trim();
  if (!name) { window.alert('Name is required.'); return; }
  warrantyBusy = true;
  try {
    const resp = await fetch('api/warranty-add', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        name,
        install_date: field('gl-warranty-install-date').value.trim(),
        warranty_years: field('gl-warranty-years').value.trim() || 10,
        throughput_cap_mwh: field('gl-warranty-cap').value.trim() || null,
        capacity_retention_pct: field('gl-warranty-retention').value.trim() || null,
      }),
    });
    const result = await resp.json();
    if (!resp.ok) {
      window.alert(result.error || 'Failed to add.');
      warrantyBusy = false;
      return;
    }
    ['gl-warranty-name', 'gl-warranty-install-date', 'gl-warranty-years',
     'gl-warranty-cap', 'gl-warranty-retention'].forEach(id => { field(id).value = ''; });
  } catch (e) { window.alert('Failed to add, network error.'); }
  warrantyBusy = false;
  refresh();
}
async function deleteWarrantyFromEl(el) {
  if (warrantyBusy) return;
  const name = decodeURIComponent(el.dataset.name);
  if (!window.confirm(`Remove "${name}" from tracked warranties?`)) return;
  warrantyBusy = true;
  try {
    await fetch('api/warranty-delete', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
  } catch (e) { /* surfaced on next refresh() if the engine never picks it up */ }
  warrantyBusy = false;
  refresh();
}
let evScheduleBusy = false;
async function saveEvSchedule() {
  if (evScheduleBusy) return;
  const field = id => document.getElementById(id);
  const hours = field('gl-ev-hours').value.trim();
  // 0 is a valid explicit "off"; anything else below half an hour is
  // almost certainly a typo (e.g. scientific notation like "1e-9") -
  // confirmed a stray value like that passed a bare 0-24 range check
  // and got saved for real, then displayed back as "1e-9" with no way
  // to tell it apart from a genuine, if oddly small, setting.
  if (hours === '' || Number(hours) < 0 || Number(hours) > 24
      || (Number(hours) > 0 && Number(hours) < 0.5)) {
    window.alert('Daily charge hours must be 0 (off) or between 0.5 and 24.'); return;
  }
  evScheduleBusy = true;
  try {
    const resp = await fetch('api/ev-schedule', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        daily_charge_hours: hours,
        high_price_notify_p: field('gl-ev-notify-p').value.trim() || 15.0,
      }),
    });
    const result = await resp.json();
    if (!resp.ok) { window.alert(result.error || 'Failed to save.'); evScheduleBusy = false; return; }
  } catch (e) { window.alert('Failed to save, network error.'); }
  evScheduleBusy = false;
  refresh();
}
// Reads the real/display name back out via data attributes (encodeURIComponent'd
// in the template) rather than inlining them into the onclick string directly --
// a zone name containing a quote character would otherwise break the attribute.
function renameZoneFromEl(el) {
  renameZone(decodeURIComponent(el.dataset.realName), decodeURIComponent(el.dataset.displayName));
}
function renderGridwarmModeToggle(mode) {
  const opts = [['read_only', 'Read only'], ['active', 'Active']];
  const seg = opts.map(([val, label]) =>
    `<button class="gl-seg-btn gl-gridwarm-mode-btn${val === mode ? ' active' : ''}" data-mode="${val}" onclick="setGridwarmMode('${val}')">${label}</button>`
  ).join('');
  return `<div class="gl-segmented" style="display:inline-flex">${seg}</div>`;
}
function renderHeaderRight(d) {
  const modes = [['eco', 'Eco'], ['balanced', 'Balanced'], ['max_profit', 'Max profit']];
  const active = d.mode_override && d.mode_override !== 'auto' ? d.mode_override : d.mode_active;
  const seg = modes.map(([val, label]) =>
    `<button class="gl-seg-btn${val === active ? ' active' : ''}" data-mode="${val}" onclick="setMode('${val}')">${label}</button>`
  ).join('');
  const w = d.weather;
  const weatherHtml = w
    ? `<span class="gl-weather-icon">${esc(w.icon)}</span><span class="temp">${w.temp === null || w.temp === undefined ? '-' : Math.round(w.temp) + (w.unit || '°C')}</span><span>${esc(w.name)}</span>`
    : `<span style="color:var(--dim)">No weather entity found</span>`;
  const solarBand = Number(d.solar_today_kwh) >= 20 ? 'High' : Number(d.solar_today_kwh) >= 8 ? 'Medium' : 'Low';
  const stormActive = d.storm_state === 'Active';
  const rotaActive = d.rota_state === 'Active';
  const offGrid = d.grid_state === 'Off Grid';
  if (isPhone()) {
    const on = [offGrid ? 'Off grid' : '', stormActive ? 'Storm Watch' : '', rotaActive ? 'Rota Watch' : ''].filter(Boolean);
    document.getElementById('gl-nav-right').innerHTML = `${w && w.temp !== null && w.temp !== undefined ? `<span>${Math.round(w.temp)}${esc(w.unit || '°C')}</span>` : ''}
      <button class="ph-status${on.length ? ' on' : ''}" onclick="selectTab('forecast')"><i style="background:${on.length ? 'var(--red)' : 'var(--green)'}"></i>${on.length ? esc(on.join(', ')) : 'All clear'}</button>`;
    return;
  }
  const gridPill = d.grid_state
    ? `<span class="gl-storm-pill ${offGrid ? 'active' : 'clear'}" title="${esc(d.grid_reason)}">${offGrid ? 'Off grid' : 'On grid'}</span>`
    : '';
  document.getElementById('gl-nav-right').innerHTML = `
    <div class="gl-segmented">${seg}</div>
    <div class="gl-weather">${weatherHtml}</div>
    <span class="gl-solar-pill">Solar today ${Number(d.solar_today_kwh).toFixed(1)} kWh (${solarBand})</span>
    <span class="gl-storm-pill ${stormActive ? 'active' : 'clear'}" title="${esc(d.storm_reason)}">${stormActive ? 'Storm Watch on' : 'Storm Watch clear'}</span>
    <span class="gl-storm-pill ${rotaActive ? 'active' : 'clear'}" title="${esc(rotaActive ? (d.rota.summary || d.rota_reason) : d.rota_reason)}">${rotaActive ? 'Rota Watch on' : 'Rota Watch clear'}</span>
    ${gridPill}
  `;
}
function priceClass(pence, cheapP) {
  if (pence <= cheapP) return 'price-cheap';
  if (pence >= cheapP * 2.5) return 'price-peak';
  return 'price-mid';
}
// plan_table is columns+rows (array-of-arrays, not array-of-objects -
// see gridlock.py's publish_plan for why) - this reads one named
// column out as a plain array, everywhere the JS needs plan data.
function planCol(table, name) {
  if (!table || !table.columns || !table.rows) return [];
  const idx = table.columns.indexOf(name);
  if (idx < 0) return [];
  return table.rows.map(r => r[idx]);
}
function sparkline(values, color) {
  const vals = (values || []).map(Number).filter(v => !isNaN(v));
  if (vals.length < 2) return '';
  const min = Math.min(...vals), max = Math.max(...vals);
  const range = (max - min) || 1;
  const W = 100, H = 22;
  const pts = vals.map((v, i) => `${(i / (vals.length - 1) * W).toFixed(1)},${(H - ((v - min) / range) * (H - 3) - 1.5).toFixed(1)}`).join(' ');
  return `<svg class="gl-spark" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none">
    <polyline points="${pts}" fill="none" stroke="${color}" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" />
  </svg>`;
}
function renderTempTile(label, value, amberAt, redAt) {
  if (value === null || value === undefined) {
    return `<div class="gl-tile"><div class="lbl">${esc(label)}</div><div class="val" style="color:var(--dim);font-size:14px">not found</div></div>`;
  }
  const color = value >= redAt ? 'var(--red)' : value >= amberAt ? 'var(--amber)' : 'var(--green)';
  return `<div class="gl-tile"><div class="lbl">${esc(label)}</div><div class="val num" style="color:${color}">${Number(value).toFixed(1)}°C</div></div>`;
}
function renderSohTile(value) {
  if (value === null || value === undefined) {
    return '<div class="gl-tile"><div class="lbl">State of health</div><div class="val" style="color:var(--dim);font-size:14px">not found</div></div>';
  }
  const color = value >= 90 ? 'var(--green)' : value >= 80 ? 'var(--amber)' : 'var(--red)';
  return `<div class="gl-tile"><div class="lbl">State of health</div><div class="val num" style="color:${color}">${Number(value).toFixed(1)}%</div></div>`;
}
function renderFlow(f, bypassActive, house, d) {
  if (!f || !house) return '';
  // The rendered house (tools/house/render_house.py) with the live layer
  // over it: each wire runs where the render says it is on the walls,
  // breathes while it carries power, and a soft glowing pulse glides along
  // it the way the power goes, quicker the more power. Figures along the
  // top with thin leader lines down to their thing.
  const IW = house.width, IH = house.height, TOPBAND = 0, VW = IW, VH = IH + TOPBAND;
  const at = ([x, y]) => [x, y + TOPBAND];
  const num = (v) => Math.abs(Number(v) || 0);
  const kw = (v) => `${num(v).toFixed(1)} kW`;
  const socPct = typeof f.soc_pct === 'number' ? Math.round(f.soc_pct) : null;
  const on = {
    solar: f.pv_generating || num(f.pv_kw) > 0.05,
    grid: f.importing || f.exporting || bypassActive,
    home: num(f.home_kw) > 0.05,
    car: f.ev_charging || num(f.ev_kw) > 0.05,
    heatpump: f.has_heatpump && num(f.heatpump_kw) > 0.05,
    battery: f.battery_charging || f.battery_discharging,
  };
  const col = {
    solar: '#F0A35C', grid: bypassActive ? '#E5675A' : (f.exporting ? '#8FB8DE' : '#F08A3C'),
    home: '#E6DCCB', car: '#8FB8DE', heatpump: '#E5675A', battery: '#A5C48F',
  };
  const kwOf = { solar: f.pv_kw, grid: f.grid_kw, home: f.home_kw, car: f.ev_kw, heatpump: f.heatpump_kw };
  // Towards the battery (true) or away from it.
  // Which way the power runs along each wire as drawn (house.json): solar
  // from the panels and grid from the pole run towards the battery; home,
  // car and heat pump are drawn from the battery out to them. Grid reverses
  // when exporting.
  const alongPath = { solar: true, grid: !!(f.importing || bypassActive || !f.exporting), home: true, car: true, heatpump: true };
  const wires = Object.entries(house.wires || {}).filter(([k]) => k !== 'heatpump' || f.has_heatpump);
  const maxKw = Math.max(0.3, ...wires.map(([k]) => num(kwOf[k])));
  const wireEls = wires.map(([k, pts]) => {
    const d = 'M' + pts.map((p) => at(p).map((v) => v.toFixed(1)).join(',')).join(' L');
    const live = on[k];
    const base = `<path d="${d}" fill="none" stroke="${live ? col[k] : '#3A3630'}" stroke-width="3" stroke-linejoin="round" stroke-linecap="round" opacity="${live ? 0.6 : 0.55}">${live ? '<animate attributeName="opacity" values=".35;.75;.35" dur="2.6s" repeatCount="indefinite"/>' : ''}</path>`;
    if (!live) return base;
    const sh = Math.min(1, num(kwOf[k]) / maxKw), dur = (3.4 - 1.9 * sh).toFixed(2);
    const pulse = (delay) => `<path d="${d}" pathLength="100" fill="none" stroke="${col[k]}" stroke-width="6" stroke-linecap="round" stroke-linejoin="round"
        stroke-dasharray="7 93" filter="url(#flowGlow)"><animate attributeName="stroke-dashoffset" values="${alongPath[k] ? '100;0' : '0;100'}" dur="${dur}s" begin="${delay}s" repeatCount="indefinite"/></path>`;
    return base + pulse(0) + (sh > 0.4 ? pulse(-(Number(dur) / 2).toFixed(2)) : '');
  }).join('');
  const A = house.anchors || {}, L = house.labels || {};
  const items = [
    { k: 'grid', val: kw(f.grid_kw), cap: 'Grid', sub: f.exporting ? 'exporting' : f.importing ? 'importing' : '' },
    ...(f.has_heatpump ? [{ k: 'heatpump', val: kw(f.heatpump_kw), cap: 'Heat pump', sub: on.heatpump ? 'running' : 'off' }] : []),
    { k: 'solar', val: kw(f.pv_kw), cap: 'Solar', sub: '' },
    { k: 'home', val: kw(f.home_kw), cap: 'Home', sub: '' },
    { k: 'battery', val: socPct === null ? kw(f.battery_kw) : `${socPct}%`, cap: 'Battery',
      sub: f.battery_charging ? `charging ${kw(f.battery_kw)}` : f.battery_discharging ? `using ${kw(f.battery_kw)}` : 'idle' },
    { k: 'car', val: kw(f.ev_kw), cap: 'Car', sub: on.car ? (f.ev_protected ? 'charging, protected' : 'charging') : '' },
  ].filter((it) => A[it.k] && L[it.k]);
  // Each figure sits at its own spot beside its thing (from the render), a
  // short straight line from the side of the text facing it.
  const boxes = [];
  const labels = items.map((it) => {
    const [ax, ay] = at(A[it.k]), [lx, ly] = at(L[it.k]), live = on[it.k];
    const above = ly < ay - 80, below = ly > ay + 80;
    const anchor = above || below ? 'middle' : (lx < ax ? 'end' : 'start');
    const top = ly - 36, bottom = ly + (it.sub ? 66 : 40);
    const sx = above || below ? lx : lx + (lx < ax ? 16 : -16);
    const sy = above ? bottom + 10 : below ? top - 12 : ly - 12;
    const half = 130;
    boxes.push([anchor === 'end' ? lx - 2 * half : anchor === 'start' ? lx : lx - half, top, anchor === 'end' ? lx : anchor === 'start' ? lx + 2 * half : lx + half, bottom]);
    // One colour per thing: line, dot and name in it, bright when busy.
    const c = col[it.k];
    return `<path d="M${sx.toFixed(1)},${sy.toFixed(1)} L${ax.toFixed(1)},${ay.toFixed(1)}" fill="none" stroke="${c}" stroke-width="1.5" opacity="${live ? 0.7 : 0.3}"/>
      <circle cx="${ax.toFixed(1)}" cy="${ay.toFixed(1)}" r="${live ? 6 : 5}" fill="${c}" opacity="${live ? 1 : 0.45}"/>
      <text x="${lx.toFixed(1)}" y="${ly.toFixed(1)}" text-anchor="${anchor}" font-size="40" font-weight="600" fill="${live ? '#F5F2EC' : '#B3ADA3'}" style="font-variant-numeric:tabular-nums">${it.val}</text>
      <text x="${lx.toFixed(1)}" y="${(ly + 32).toFixed(1)}" text-anchor="${anchor}" font-size="22" fill="${c}" opacity="${live ? 0.95 : 0.55}">${esc(it.cap.charAt(0).toUpperCase() + it.cap.slice(1).toLowerCase())}</text>
      ${it.sub ? `<text x="${lx.toFixed(1)}" y="${(ly + 60).toFixed(1)}" text-anchor="${anchor}" font-size="21" fill="${live ? c : '#8A847A'}">${esc(it.sub)}</text>` : ''}`;
  }).join('');
  // The forecourt's price sign and the pump's screen, live: plain SVG
  // text, each line fitted to its own strip of the face (corners from
  // house.json, clockwise from top-left), so it follows the perspective.
  const rowsP = d ? planRowObjects(d.plan_table) : [];
  const pr = rowsP.map((r) => Number(r.import_p)).filter((v) => Number.isFinite(v));
  const cheapP = pr.length ? Math.min(...pr) : null;
  const cheapI = cheapP === null ? -1 : rowsP.findIndex((r) => Number(r.import_p) === cheapP);
  const cheapAt = cheapI <= 0 ? 'now' : `from ${String(rowsP[cheapI].slot).split(' ').pop()}`;
  const pence = (v) => v === null || v === undefined || !Number.isFinite(Number(v)) ? '-' : `${Number(v).toFixed(1)}p`;
  const nowP = d ? Number(d.import_p) : null;
  const faces = house.faces || {};
  // One line of text in the face's own units (W x H), between heights y0 and y1.
  const faceLine = (k, W, H, y0, y1, x, anchor, size, fill, txt, extra = '') => {
    const q = faces[k];
    if (!q || q.length !== 4) return '';
    const [p0, p1, p2, p3] = q.map(at);
    const pt = (u, v) => { const t = u / W, s_ = v / H;
      return [0, 1].map((i) => (1 - s_) * ((1 - t) * p0[i] + t * p1[i]) + s_ * ((1 - t) * p3[i] + t * p2[i])); };
    const tl = pt(0, y0), tr = pt(W, y0), bl = pt(0, y1), h = y1 - y0;
    const m = [(tr[0] - tl[0]) / W, (tr[1] - tl[1]) / W, (bl[0] - tl[0]) / h, (bl[1] - tl[1]) / h, tl[0], tl[1]].map((v) => v.toFixed(4)).join(' ');
    return `<text transform="matrix(${m})" x="${x}" y="${h * 0.86}" text-anchor="${anchor}" font-size="${size}" fill="${fill}" style="font-family:'IBM Plex Mono',ui-monospace,monospace;font-variant-numeric:tabular-nums"${extra}>${esc(txt)}</text>`;
  };
  const sRow = (y, lbl, val, c, sub) => faceLine('sign', 236, 510, y, y + 32, 16, 'start', 26, '#D9D3C9', lbl, ' letter-spacing="3"')
    + faceLine('sign', 236, 510, y + 34, y + 108, 222, 'end', Math.min(68, 68 * 5 / String(val).length), c, val, ' font-weight="500"')
    + (sub ? faceLine('sign', 236, 510, y + 110, y + 136, 222, 'end', 22, '#A39D93', sub) : '');
  const sign = d ? sRow(14, 'NOW', pence(nowP), '#F08A3C', '') + sRow(178, 'CHEAP', pence(cheapP), '#A5C48F', cheapAt) + sRow(352, 'EXPORT', pence(d.export_p), '#EEEAE3', '') : '';
  const evKw = num(f.ev_kw), perHour = Number.isFinite(nowP) ? evKw * nowP / 100 : null;
  const pump = on.car
    ? faceLine('pump', 80, 108, 22, 52, 40, 'middle', 22, '#8FB8DE', `${evKw.toFixed(1)} kW`) + faceLine('pump', 80, 108, 58, 84, 40, 'middle', 16, '#D9D3C9', perHour === null ? '' : `£${perHour.toFixed(2)}/h`)
    : faceLine('pump', 80, 108, 26, 52, 40, 'middle', 16, '#D9D3C9', 'READY', ' letter-spacing="1"') + faceLine('pump', 80, 108, 58, 82, 40, 'middle', 15, '#A5C48F', cheapAt === 'now' ? 'cheap now' : cheapAt.replace('from ', ''));
  // On a phone the floating figures would shrink to nothing: the picture is
  // full width and the figures go in a grid below it.
  const phone = isPhone();
  const bb = house.bbox || [0, 0, IW, IH];
  if (phone) {
    const dots = items.map((it) => { const [ax, ay] = at(A[it.k]); return `<circle cx="${ax.toFixed(1)}" cy="${ay.toFixed(1)}" r="${on[it.k] ? 11 : 9}" fill="${col[it.k]}" stroke="#141311" stroke-width="3" opacity="${on[it.k] ? 1 : 0.6}"/>`; }).join('');
    // The whole picture, edge to edge, trimmed a little top and bottom.
    const trim = (bb[3] - bb[1]) * 0.06;
    const vbP = [bb[0], bb[1] + trim, bb[2] - bb[0], bb[3] - bb[1] - 2 * trim].map((v) => v.toFixed(0)).join(' ');
    const cells = items.map((it) => `<div class="flow-cell"><div class="lbl"><i style="background:${col[it.k]}"></i>${esc(it.cap)}</div><div class="val num" style="color:${on[it.k] ? 'var(--ink)' : 'var(--dim)'}">${it.val}</div>${it.sub ? `<div class="lbl" style="color:${on[it.k] ? col[it.k] : 'var(--dim)'}">${esc(it.sub)}</div>` : ''}</div>`).join('');
    return `<div class="flow-wrap"><div class="flow-box"><svg class="flow-svg" viewBox="${vbP}" role="img" aria-label="Where the power is coming from and going to right now, drawn as a forecourt">
      <defs><filter id="flowGlow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter></defs>
      <image href="assets/house.webp?v=${house.v}" x="0" y="${TOPBAND}" width="${IW}" height="${IH}"/>
      ${sign}${pump}${wireEls}${dots}</svg></div></div>
      <div class="flow-grid">${cells}</div>${f.ev_protected ? '<div style="text-align:center;color:var(--violet);font-size:13px;margin-top:8px">EV/PV Bypass: battery locked while the car charges</div>' : ''}`;
  }
  const ext = [bb[0], bb[1] + TOPBAND, bb[2], bb[3] + TOPBAND];
  for (const b of boxes) { ext[0] = Math.min(ext[0], b[0]); ext[1] = Math.min(ext[1], b[1]); ext[2] = Math.max(ext[2], b[2]); ext[3] = Math.max(ext[3], b[3]); }
  const PAD = 24, vb = [ext[0] - PAD, ext[1] - PAD, ext[2] - ext[0] + 2 * PAD, ext[3] - ext[1] + 2 * PAD].map((v) => v.toFixed(0)).join(' ');
  void VW; void VH;
  return `<div class="flow-wrap"><div class="flow-box"><svg class="flow-svg" viewBox="${vb}" role="img" aria-label="Where the power is coming from and going to right now, drawn as a forecourt">
    <defs><filter id="flowGlow" x="-50%" y="-50%" width="200%" height="200%"><feGaussianBlur stdDeviation="4" result="b"/><feMerge><feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>
      <linearGradient id="houseFade" x1="0" y1="0" x2="0" y2="1"><stop offset="0.72" stop-color="#fff"/><stop offset="1" stop-color="#fff" stop-opacity="0"/></linearGradient>
      <mask id="houseMask" maskUnits="userSpaceOnUse" x="0" y="${TOPBAND}" width="${IW}" height="${IH}"><rect x="0" y="${TOPBAND}" width="${IW}" height="${IH}" fill="url(#houseFade)"/></mask></defs>
    <image href="assets/house.webp?v=${house.v}" x="0" y="${TOPBAND}" width="${IW}" height="${IH}" mask="url(#houseMask)"/>
    ${sign}${pump}${wireEls}${labels}
  </svg></div></div>${f.ev_protected ? '<div style="text-align:center;color:var(--violet);font-size:13px;margin-top:8px">EV/PV Bypass: battery locked while the car charges</div>' : ''}`;
}
// Column order is gridlock.py's publish_plan()'s plan_table.columns -
// read positionally rather than assuming it, so this can't silently
// drift if that list's order ever changes.
function planRowObjects(table) {
  if (!table || !table.columns || !table.rows) return [];
  const cols = table.columns;
  // Defensive: a row with the wrong length would otherwise silently
  // misassign every value after the gap to the wrong column name (seen
  // in practice from a stray NaN upstream shortening a row) - skip a
  // malformed row rather than render misleading numbers from it.
  const bad = table.rows.filter(r => r.length !== cols.length).length;
  if (bad) {
    console.warn(`plan_table: ${bad} row(s) don't match the ${cols.length}-column shape, skipping them.`);
  }
  return table.rows
    .filter(row => row.length === cols.length)
    .map(row => Object.fromEntries(cols.map((c, i) => [c, row[i]])));
}
// Value-relative heat for the plan table's PV/Load/Charge/Battery kWh
// columns - unlike price (heatColor above), there's no absolute
// reference point for a kWh figure that means anything across different
// sites/battery sizes, so this scales against the max value actually
// present in the currently-displayed rows instead. higherIsBetter=true
// for PV (more solar is always better); false for Load/Charge/Battery
// (less drawn from those is better - a quiet, cheap slot).
function magnitudeColor(value, maxValue, higherIsBetter) {
  if (!(maxValue > 0)) return 'transparent';
  const frac = Math.min(1, Math.max(0, Number(value) / maxValue));
  // How big, not good or bad: one neutral tint (the price columns carry the colour).
  return frac > 0.001 ? `rgba(238,234,227,${(frac * 0.10).toFixed(3)})` : 'transparent';
}
function renderLoadManagement(lm) {
  if (!lm || !lm.fuse_amps) return '';
  const a = Number(lm.site_import_a) || 0;
  const fuse = Number(lm.fuse_amps);
  const warn = Number(lm.warn_amps);
  const critical = Number(lm.critical_amps);
  const safeChargeKw = Number(lm.safe_charge_kw);
  const pct = Math.min(100, (a / fuse) * 100);
  const throttled = lm.state === 'throttle';
  const color = throttled ? 'var(--amber)' : 'var(--green)';
  const banner = throttled
    ? `<div class="gl-bypass-banner">Load management on: battery charging limited to ${safeChargeKw.toFixed(1)}kW (from ${Number(lm.max_charge_kw || 0).toFixed(1)}kW) to stay clear of your ${fuse.toFixed(0)}A main fuse (never discharges to help, just charges slower)</div>`
    : '';
  return `${banner}<div class="gl-wrap">
    <div class="gl-h">Main fuse load management</div>
    <div class="gl-sub">Site import against your ${fuse.toFixed(0)}A main fuse, starts throttling the battery's own charge rate above ${warn.toFixed(0)}A, down to 0 only if other loads alone leave no headroom at all above ${critical.toFixed(0)}A. Never discharges to help, GridLock can't control the EV charger, hot tub, or heat pump directly, so charging slower is the only lever it has.</div>
    <div class="gl-bar">
      <div class="lbl"><span>${a.toFixed(1)}A</span><span>${fuse.toFixed(0)}A fuse</span></div>
      <div class="gl-track">
        <div class="gl-fill" style="width:${pct}%;background:${color}"></div>
        <div class="gl-target" style="left:${Math.min(100, (warn / fuse) * 100)}%"></div>
        <div class="gl-target" style="left:${Math.min(100, (critical / fuse) * 100)}%"></div>
      </div>
    </div>
  </div>`;
}
function fmtUkDate(dateStr) {
  // Bare "YYYY-MM-DD" (no time component) -- built from local y/m/d
  // components rather than `new Date(dateStr)` (which parses a
  // date-only ISO string as UTC midnight and can silently shift a day
  // backward for some viewer timezones), same technique fmtShortDate
  // already uses. Locale forced to en-GB (day-month-year, not the
  // viewer's own browser locale) since this project's own dates are
  // always UK format.
  try {
    const [y, m, d] = dateStr.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString('en-GB', { day: 'numeric', month: 'short', year: 'numeric' });
  } catch (e) { return dateStr; }
}
function renderWarranties(items) {
  const rows = (items || []).map(w => {
    const pct = w.throughput_pct_used;
    const hasCap = pct !== null && pct !== undefined;
    const color = hasCap && pct >= 90 ? 'var(--red)' : hasCap && pct >= 75 ? 'var(--amber)' : 'var(--green)';
    const yearsLeft = w.years_remaining;
    const yearsText = yearsLeft === null || yearsLeft === undefined
      ? 'no install date set'
      : yearsLeft > 0 ? `${yearsLeft.toFixed(1)} years left` : 'past the calendar limit';
    const endDateText = w.warranty_end_date ? ` (ends ${fmtUkDate(w.warranty_end_date)})` : '';
    // Only a dashboard-added entry can be deleted here -- an apps.yaml
    // one lives in a file this web server doesn't own, so removing it
    // has to happen there instead (deleting it here would just get
    // silently re-added on the very next tick anyway).
    const deleteBtn = w.source === 'dashboard'
      ? `<span style="color:var(--dim);cursor:pointer" title="Remove" onclick="deleteWarrantyFromEl(this)" data-name="${encodeURIComponent(w.name)}">Remove</span>`
      : `<span style="color:var(--dim);font-size:12px" title="Defined in apps.yaml -- edit/remove it there">from apps.yaml</span>`;
    return `<div style="margin-bottom:18px">
      <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px">
        <span><b>${esc(w.name)}</b> ${deleteBtn}</span>
        <span style="color:var(--dim);font-size:12px">${esc(yearsText)}${endDateText}</span>
      </div>
      ${hasCap ? `<div class="gl-bar" style="margin-top:6px">
        <div class="lbl"><span>${pct.toFixed(1)}% of throughput used</span><span>${Number(w.throughput_cap_mwh).toFixed(2)} MWh cap</span></div>
        <div class="gl-track"><div class="gl-fill" style="width:${pct}%;background:${color}"></div></div>
      </div>
      <div class="gl-grid" style="margin-top:8px">
        <div class="gl-tile"><div class="lbl">Lifetime discharge</div><div class="val num" style="font-size:16px">${Number(w.lifetime_discharge_kwh).toFixed(0)} kWh</div></div>
        <div class="gl-tile"><div class="lbl">Lifetime charge</div><div class="val num" style="font-size:16px">${Number(w.lifetime_charge_kwh).toFixed(0)} kWh</div></div>
        <div class="gl-tile"><div class="lbl">Equivalent full cycles</div><div class="val num" style="font-size:16px">${w.equivalent_full_cycles != null ? Number(w.equivalent_full_cycles).toFixed(1) : '-'}</div></div>
      </div>` : ''}
    </div>`;
  }).join('');
  return `<div class="gl-wrap">
    <div class="gl-h">Component warranties</div>
    <div class="gl-sub">Sigenergy's SigenStor battery warranty is throughput-based, not a cycle count, covered for its own warranty period or until a fixed total energy throughput is reached, whichever comes first (figures from published EU documentation, not confirmed UK-specific, see DOCS.md). Everything else here is a plain calendar countdown. Discharge energy is what's tracked against a throughput cap; charge is shown alongside for reference.</div>
    ${rows || '<div style="color:var(--dim);font-size:12px;margin-bottom:14px">Nothing tracked yet, add one below.</div>'}
    <div class="lbl" style="margin:6px 0 8px">Add a component</div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:end">
      <div><div class="lbl" style="font-size:12px">Name</div><input id="gl-warranty-name" type="text" placeholder="e.g. Battery" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:140px"></div>
      <div><div class="lbl" style="font-size:12px">Install date (DD-MM-YYYY)</div><input id="gl-warranty-install-date" type="text" placeholder="22-07-2026" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:130px"></div>
      <div><div class="lbl" style="font-size:12px">Years</div><input id="gl-warranty-years" type="number" placeholder="10" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:70px"></div>
      <div><div class="lbl" style="font-size:12px">Throughput cap (MWh, battery only)</div><input id="gl-warranty-cap" type="number" step="0.01" placeholder="optional" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:110px"></div>
      <div><div class="lbl" style="font-size:12px">Capacity retention %</div><input id="gl-warranty-retention" type="number" placeholder="optional" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:100px"></div>
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="addWarranty()">Add</button>
    </div>
  </div>`;
}
function renderEvSchedule(ev) {
  const hours = ev.daily_charge_hours != null ? ev.daily_charge_hours : '';
  // Only shown once Agile import is actually selected - a "safe to set
  // up ahead of time, stays dormant" card for a tariff you're not on
  // just reads as clutter, not a helpful head start. Exception: a
  // previously-saved value that wouldn't pass today's validation (e.g.
  // a stray "1e-9" saved before a sanity floor existed) still needs a
  // way to be fixed - hiding the card unconditionally would strand
  // that value with no path to ever correct it via the UI.
  const savedHoursInvalid = hours !== '' && Number(hours) > 0 && Number(hours) < 0.5;
  if (!ev.on_agile && !savedHoursInvalid) return '';
  const notifyP = ev.high_price_notify_p != null ? ev.high_price_notify_p : 15.0;
  const statusLine = ev.on_agile
    ? '<span style="color:var(--green)">On Agile import</span>, active once daily charge hours is set below.'
    : '<span style="color:var(--warn, #F08A3C)">Not on Agile import</span>, but the saved value below needs fixing (won\'t take effect until you are).';
  return `<div class="gl-wrap">
    <div class="gl-h">EV charging on Agile</div>
    <div class="gl-sub">Octopus's own Intelligent dispatch already schedules EV charging for Intelligent Octopus Go; Agile has no equivalent. GridLock finds the cheapest contiguous window of the length below in the real published Agile rates each hour and writes it onto your Hypervolt's own schedule directly. Always charges in the cheapest window it can find even on an expensive day, the notify threshold below just flags those days instead of skipping them.</div>
    <div class="gl-sub" style="margin-bottom:10px">${statusLine}</div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:end">
      <div><div class="lbl" style="font-size:12px">Daily charge hours</div><input id="gl-ev-hours" type="number" min="0" max="24" step="0.5" value="${esc(String(hours))}" placeholder="e.g. 6" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:90px"></div>
      <div><div class="lbl" style="font-size:12px">Notify above (p/kWh)</div><input id="gl-ev-notify-p" type="number" min="0" step="0.5" value="${esc(String(notifyP))}" style="background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit;width:90px"></div>
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="saveEvSchedule()">Save</button>
    </div>
  </div>`;
}
// One tile per car: charge level against its limit, state and range.
function renderEvTiles(evs, assistOn) {
  return (evs || []).map(v => {
    const pct = typeof v.battery_pct === 'number' ? v.battery_pct : null;
    const limit = typeof v.charge_limit_pct === 'number' ? v.charge_limit_pct : null;
    const kw = typeof v.charger_kw === 'number' && v.charger_kw > 0.05 ? ` · ${v.charger_kw.toFixed(1)} kW` : '';
    const range = typeof v.range_km === 'number' ? ` · ${Math.round(v.range_km)} km` : '';
    const bar = pct === null ? '' : `<div class="gl-soc-mini-track" style="margin-top:4px;position:relative;width:100%"><div class="gl-soc-mini-fill" style="width:${Math.max(0, Math.min(100, pct))}%"></div>${limit === null ? '' : `<div style="position:absolute;top:-2px;bottom:-2px;left:${limit}%;width:2px;background:var(--ink);opacity:.6"></div>`}</div>`;
    return `<div class="gl-tile gl-tile-car"><div class="lbl">${esc(v.name || 'EV')}</div>
      <div class="val num" style="color:var(--cyan)">${pct === null ? '-' : Math.round(pct) + '%'}</div>${bar}
      <div style="color:var(--dim);font-size:12px;margin-top:4px">${limit === null ? '' : `limit ${Math.round(limit)}% · `}${esc(String(v.charging_state || '').toLowerCase())}${kw}${range}</div>
      ${evNeedLine(v)}${evCostLine(v)}
      <label style="color:var(--dim);font-size:12px;display:flex;gap:4px;align-items:center;margin-top:4px" title="Off: the car's charging is left to your supplier's smart charging. On: GridLock starts and stops it itself in cheap windows."><input type="checkbox" ${assistOn ? 'checked' : ''} onchange="setEvAssist(this.checked)">GridLock controls charging</label></div>`;
  }).join('');
}
function evNeedLine(v) {
  if (typeof v.need_kwh !== 'number') return '';
  if (v.need_kwh < 0.1) return '<div style="color:var(--dim);font-size:12px">at its limit</div>';
  const cap = `${v.capacity_learned === true || v.capacity_learned === 'true' ? '' : '~'}${Math.round(v.capacity_kwh)} kWh battery`;
  return `<div style="color:var(--ink);font-size:12px" title="${esc(cap)}, charging at ${Number(v.rate_kw).toFixed(1)} kW">needs ${v.need_kwh.toFixed(1)} kWh${v.finish ? ` · done ~${esc(new Date(v.finish).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))}` : ''}${typeof v.need_cost_gbp === 'number' ? ` · ~£${v.need_cost_gbp.toFixed(2)}` : ''}</div>`;
}
function evCostLine(v) {
  const parts = [];
  if (typeof v.session_kwh === 'number') parts.push(`this charge ${v.session_kwh.toFixed(1)} kWh £${(v.session_cost_gbp || 0).toFixed(2)}`);
  else if (typeof v.last_kwh === 'number') parts.push(`last ${v.last_kwh.toFixed(1)} kWh £${(v.last_cost_gbp || 0).toFixed(2)}${typeof v.last_p_per_mile === 'number' ? ` (${v.last_p_per_mile.toFixed(1)}p/mi)` : ''}`);
  if (typeof v.month_cost_gbp === 'number') parts.push(`month £${v.month_cost_gbp.toFixed(2)}`);
  return parts.length ? `<div style="color:var(--dim);font-size:12px">${esc(parts.join(' · '))}</div>` : '';
}
function renderEvHistory(evs) {
  const cars = (evs || []).filter((v) => v.history && (v.history.months || []).length);
  if (!cars.length) return '';
  const gbp = (v, est) => v == null ? '-' : `${est ? '~' : ''}£${Number(v).toFixed(2)}`;
  const n = (v, d = 1) => v == null ? '-' : Number(v).toFixed(d);
  const monthName = (m) => new Date(m + '-15T12:00:00').toLocaleDateString([], { month: 'short', year: 'numeric' });
  return cars.map((v) => {
    const h = v.history;
    const rows = [...h.months].reverse().map((r) => `<tr><td>${esc(monthName(r.month))}</td>
      <td class="num">${gbp(r.cost_gbp, r.estimated)}</td><td class="num">${n(r.kwh)}</td><td class="num">${n(r.p_per_kwh)}${r.p_per_kwh == null ? '' : 'p'}</td>
      <td class="num">${r.miles == null ? '-' : r.miles + (r.miles_partial ? ' (part)' : '')}</td><td class="num">${r.p_per_mile == null ? '-' : n(r.p_per_mile) + 'p'}</td>
      <td class="num">${r.sessions == null ? '-' : r.sessions}</td><td class="num">${n(r.added_kwh)}</td></tr>`).join('');
    const years = h.years.map((y) => `<div class="gl-tile"><div class="lbl">${esc(y.year)}${y.months < 12 ? ` (${y.months} mo)` : ''}</div>
      <div class="val num">${gbp(y.cost_gbp, y.estimated)}</div>
      <div class="sub">${n(y.kwh, 0)} kWh${y.miles ? ` · ${y.miles} miles` : ''}${y.p_per_mile != null ? ` · ${n(y.p_per_mile)}p/mile` : ''}</div></div>`).join('');
    return `<div class="gl-wrap"><div class="gl-h">${esc(v.name || 'Car')}: charging by month</div>
      <div class="gl-grid" style="margin-top:8px">${years}</div>
      <div style="overflow-x:auto;margin-top:10px"><table class="gl-plan" data-ph="0,1,2,5">
        <tr><th>Month</th><th>Home charging</th><th>kWh</th><th>Per kWh</th><th>Miles</th><th>Per mile</th><th>Charges</th><th>Car says added</th></tr>${rows}</table></div>
      <div class="gl-sub" style="margin-top:6px">Home charging is what GridLock recorded at the charger, priced at the rate each half-hour was charged at.
        ~ marks a month before that started: the car's own energy-added figure at its average ${h.avg_p_per_kwh == null ? '' : `${n(h.avg_p_per_kwh)}p/kWh `}here.
        Miles are from the odometer; per mile counts home charging only, so if "car says added" is well above the home kWh, it also charged elsewhere.</div></div>`;
  }).join('');
}
async function setEvAssist(on) {
  try {
    const resp = await fetch('api/ev-assist', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ enabled: on }),
    });
    if (!resp.ok) window.alert('Failed to save.');
  } catch (e) { window.alert('Failed to save, network error.'); }
  refresh();
}
let authoBusy = false;
const AUTHO_SOURCES = [['solcast_raw', 'Solcast'], ['solcast_corrected', 'Solcast, corrected'], ['autho_p50', 'Autho Solar']];
function renderAuthoSolar(a) {
  a = a || {};
  const inp = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit';
  const t = (iso) => iso ? new Date(iso).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }) : '';
  let status;
  if (!a.has_key) status = '<span style="color:var(--dim)">Off.</span> Add an Autho Solar API key to start comparing.';
  else if (a.error) status = `<span style="color:var(--amber)">${esc(a.error)}</span>. GridLock carries on with Solcast.`;
  else if (a.plan_source && a.plan_source !== 'solcast') status = `<span style="color:var(--green)">Planning with Autho Solar</span> (${a.plan_source === 'autho_p10' ? 'pessimistic' : 'median'} forecast)${a.site ? ` for <b>${esc(a.site.name)}</b>` : ''}. Solcast takes over if it goes stale.`;
  else if (a.mode === 'plan') status = '<span style="color:var(--amber)">Set to plan with Autho Solar, but its forecast is missing or stale</span>, so the plan is using Solcast.';
  else status = `<span style="color:var(--green)">Comparing</span>${a.site ? ` for <b>${esc(a.site.name)}</b>` : ''}. The battery plan uses Solcast.`;
  const queued = Math.round(Number(a.queued) || 0);
  if (a.has_key && a.last_fetch) status += ` <span style="color:var(--dim)">Last update ${esc(t(a.last_fetch))}${queued ? `, ${queued} readings waiting to send` : ''}.</span>`;
  const siteSel = (a.sites || []).length > 1
    ? `<div><div class="lbl" style="font-size:12px">Site</div><select id="gl-autho-site" style="${inp}">${a.sites.map((s) => `<option value="${esc(s.id)}" ${a.site && a.site.id === s.id ? 'selected' : ''}>${esc(s.name)}</option>`).join('')}</select></div>` : '';
  const settings = `<div class="gl-wrap">
    <div class="gl-h">Autho Solar</div>
    <div class="gl-sub">A second solar forecast that learns your roof from your real generation. GridLock sends it each half-hour of PV output, fetches its forecast, and every evening records tomorrow's forecast from each source so they can be scored against what your panels actually made. Create the key in Autho Solar under your account menu, API keys (read and write).</div>
    <div class="gl-sub" style="margin-bottom:10px">${status}</div>
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:end">
      <div><div class="lbl" style="font-size:12px">API key</div><input id="gl-autho-key" type="password" autocomplete="off" placeholder="${a.has_key ? 'saved, paste a new one to replace' : 'paste your Autho Solar key'}" style="${inp};width:260px"></div>
      <div><div class="lbl" style="font-size:12px">Mode</div><select id="gl-autho-mode" style="${inp}">
        <option value="compare" ${a.mode !== 'plan' ? 'selected' : ''}>Compare only</option>
        <option value="plan" ${a.mode === 'plan' ? 'selected' : ''}>Use for planning</option></select></div>
      <div><div class="lbl" style="font-size:12px">Plan with</div><select id="gl-autho-case" style="${inp}">
        <option value="p50" ${a.plan_case !== 'p10' ? 'selected' : ''}>Median forecast</option>
        <option value="p10" ${a.plan_case === 'p10' ? 'selected' : ''}>Pessimistic forecast</option></select></div>
      ${siteSel}
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="saveAuthoSolar(false)">Save</button>
      ${a.has_key ? '<button class="gl-btn-sm" style="padding:7px 14px" onclick="saveAuthoSolar(true)">Remove key</button>' : ''}
    </div>
  </div>`;
  if (!a.has_key) return settings;

  // Upcoming days, every source side by side.
  const up = a.upcoming || {};
  const days = [...new Set(Object.values(up).flatMap((v) => Object.keys(v || {})))].sort().slice(0, 3);
  const n = (v) => v == null ? '<span style="color:var(--dim)">-</span>' : Number(v).toFixed(1);
  const dayName = (d) => new Date(d + 'T12:00:00Z').toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
  const upcoming = days.length ? `<div style="overflow-x:auto"><table class="gl-plan"><tr><th>Day</th>${AUTHO_SOURCES.map(([, l]) => `<th>${l}</th>`).join('')}<th>Autho Solar range</th></tr>
    ${days.map((d) => `<tr><td>${esc(dayName(d))}</td>${AUTHO_SOURCES.map(([k]) => `<td>${n((up[k] || {})[d])} kWh</td>`).join('')}
      <td>${n((up.autho_p10 || {})[d])} to ${n((up.autho_p90 || {})[d])} kWh</td></tr>`).join('')}</table></div>` : '<div class="gl-sub">No forecasts yet.</div>';

  // Scoreboard.
  const sm = a.summary || {};
  const tiles = AUTHO_SOURCES.map(([k, l]) => {
    const r = sm[k];
    const slotPct = r && r.median_slot_error_pct != null ? `${r.median_slot_error_pct.toFixed(0)}%` : '-';
    return `<div class="gl-tile"><div class="lbl">${l}</div>
      <div class="val num">${r && r.median_abs_error_pct != null ? r.median_abs_error_pct.toFixed(0) + '%' : '-'} <span style="font-size:13px;color:var(--dim);font-weight:500">day</span>
        <span style="font-size:20px">${slotPct}</span> <span style="font-size:13px;color:var(--dim);font-weight:500">half-hours</span></div>
      <div class="gl-sub" style="margin:2px 0 0">typical miss on the day total and half-hour by half-hour${r ? `; closest on ${Math.round(r.closest_days || 0)} of ${Math.round(r.days)} days` : ''}${r && r.mean_slot_mae_kwh != null ? `; about ${r.mean_slot_mae_kwh.toFixed(2)} kWh per daylight half-hour` : ''}</div></div>`;
  }).join('');
  const rs = sm.autho_range_slots;
  const range = sm.autho_range ? `<div class="gl-sub">Actual inside Autho Solar's range on ${Math.round(sm.autho_range.inside)} of ${Math.round(sm.autho_range.days)} days${rs && rs.of ? `, and in ${Math.round(rs.inside)} of ${Math.round(rs.of)} daylight half-hours (${(rs.inside / rs.of * 100).toFixed(0)}%)` : ''}.</div>` : '';
  const hist = (a.history || []).slice().reverse();
  const cell = (r, k) => {
    const x = r[k];
    if (!x) return '<td><span style="color:var(--dim)">-</span></td>';
    const errs = AUTHO_SOURCES.map(([s]) => r[s] && r[s].error_pct != null ? Math.abs(r[s].error_pct) : Infinity);
    const best = x.error_pct != null && Math.abs(x.error_pct) === Math.min(...errs);
    return `<td style="${best ? 'color:var(--green);font-weight:700' : ''}">${x.kwh.toFixed(1)} <span style="color:var(--dim)">(${x.error_pct == null ? '-' : (x.error_pct > 0 ? '+' : '') + x.error_pct.toFixed(0) + '%'})</span>${x.slot_error_pct != null ? `<div style="font-size:12px;color:var(--dim);font-weight:400">half-hours ${x.slot_error_pct.toFixed(0)}% out</div>` : ''}</td>`;
  };
  const table = hist.length ? `<div style="overflow-x:auto"><table class="gl-plan" data-ph="0,1,3,4"><tr><th>Day</th><th>Actual</th>${AUTHO_SOURCES.map(([, l]) => `<th>${l}</th>`).join('')}</tr>
    ${hist.map((r) => `<tr><td>${esc(dayName(r.date))}</td><td><b>${r.actual_kwh.toFixed(1)}</b></td>${AUTHO_SOURCES.map(([k]) => cell(r, k)).join('')}</tr>`).join('')}</table></div>`
    : '<div class="gl-sub">The first scored day appears the morning after tomorrow: tonight at 21:00 GridLock records tomorrow\'s forecasts, and they are scored once tomorrow has happened. Today\'s chart below fills in as the day goes.</div>';
  return `${settings}
  <div class="gl-wrap"><div class="gl-h">Next few days</div>
    <div class="gl-sub">Solar generation forecast by each source.</div>${upcoming}</div>
  <div class="gl-wrap"><div class="gl-h">Scoreboard</div>
    <div class="gl-sub">Each forecast as it stood the evening before, against what the panels actually made. Green is the closest that day.</div>
    <div class="gl-grid" style="margin-bottom:10px">${tiles}</div>${range}${table}</div>
  ${authoDayBlock(a, inp, dayName)}`;
}
// ---- Solar tab: one day, half-hour by half-hour ----
const authoDayCache = {};   // date -> { data, at }
let authoDaySel = null, authoDayLoading = null;
const AUTHO_LINES = [['solcast_raw', 'Solcast', 'var(--dim)', '5,4'], ['solcast_corrected', 'Solcast, corrected', 'var(--cyan)', ''], ['autho_p50', 'Autho Solar', 'var(--green)', '']];
function authoDayBlock(a, inp, dayName) {
  const days = a.chart_days || [];
  const head = '<div class="gl-h">Half-hour by half-hour</div>';
  if (!days.length) return `<div class="gl-wrap">${head}<div class="gl-sub">Starts tomorrow: tonight at 21:00 GridLock records tomorrow's forecasts, and from then on each half-hour is drawn against what the panels made.</div></div>`;
  const today = new Date().toISOString().slice(0, 10);
  if (!authoDaySel || !days.includes(authoDaySel)) authoDaySel = days[0];
  const c = authoDayCache[authoDaySel];
  if (!c || (authoDaySel === today && Date.now() - c.at > 5 * 60e3)) loadAuthoDay(authoDaySel);
  const sel = `<select id="gl-autho-day-sel" onchange="pickAuthoDay(this.value)" style="${inp}">${days.map((d) => `<option value="${esc(d)}" ${d === authoDaySel ? 'selected' : ''}>${d === today ? 'Today so far' : esc(dayName(d))}</option>`).join('')}</select>`;
  return `<div class="gl-wrap">
    <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">${head}${sel}</div>
    <div class="gl-sub">Each forecast as it stood the evening before, against what the panels made in every half-hour. A forecast can get the day total right and still put the sun in the wrong hours, which is what decides when to charge.</div>
    <div id="gl-autho-day-body">${c ? authoDayChart(c.data) : '<div class="gl-sub">Loading</div>'}</div></div>`;
}
async function loadAuthoDay(date) {
  if (authoDayLoading === date) return;
  authoDayLoading = date;
  try {
    const r = await fetch(`api/autho-solar/day?date=${encodeURIComponent(date)}`);
    authoDayCache[date] = { data: r.ok ? await r.json() : null, at: Date.now() };
  } catch (e) { /* keep whatever was there */ }
  authoDayLoading = null;
  const el = document.getElementById('gl-autho-day-body');
  if (el && authoDaySel === date && authoDayCache[date]) el.innerHTML = authoDayChart(authoDayCache[date].data);
}
function pickAuthoDay(date) {
  authoDaySel = date;
  document.querySelectorAll('#gl-autho-day-sel').forEach((el) => { el.value = date; });
  const el = document.getElementById('gl-autho-day-body');
  const c = authoDayCache[date];
  if (el) el.innerHTML = c ? authoDayChart(c.data) : '<div class="gl-sub">Loading</div>';
  if (!c) loadAuthoDay(date);
}
function authoDayChart(day) {
  const S = (day && day.slots) || [];
  if (!S.length) return '<div class="gl-sub">No half-hours recorded for this day.</div>';
  const n = S.length, H = 170, colW = VB_W / n;
  const vals = S.flatMap((s) => ['actual', 'solcast_raw', 'solcast_corrected', 'autho_p50', 'autho_p90'].map((k) => s[k]).filter((v) => v != null));
  const hi = Math.max(0.1, ...vals) * 1.1;
  const y = yScale(0, hi, H);
  const cx = (i) => ((i + 0.5) * colW).toFixed(1);
  const bars = S.map((s, i) => s.actual == null ? '' : `<rect x="${(i * colW + 1).toFixed(1)}" y="${y(s.actual).toFixed(1)}" width="${Math.max(1, colW - 2).toFixed(1)}" height="${(y(0) - y(s.actual)).toFixed(1)}" fill="var(--amber)" opacity="0.45"/>`).join('');
  const banded = S.map((s, i) => [s, i]).filter(([s]) => s.autho_p10 != null && s.autho_p90 != null);
  const band = banded.length > 1 ? `<polygon points="${banded.map(([s, i]) => `${cx(i)},${y(s.autho_p90).toFixed(1)}`).concat(banded.slice().reverse().map(([s, i]) => `${cx(i)},${y(s.autho_p10).toFixed(1)}`)).join(' ')}" fill="var(--green)" opacity="0.13"/>` : '';
  const line = ([k, , colour, dash]) => {
    let d = '', pen = false;
    S.forEach((s, i) => { if (s[k] == null) { pen = false; return; } d += `${pen ? 'L' : 'M'}${cx(i)},${y(s[k]).toFixed(1)}`; pen = true; });
    return d ? `<path d="${d}" fill="none" stroke="${colour}" stroke-width="2" ${dash ? `stroke-dasharray="${dash}"` : ''} vector-effect="non-scaling-stroke" stroke-linejoin="round"/>` : '';
  };
  const f2 = (v) => v == null ? '-' : Number(v).toFixed(2);
  const hits = S.map((s, i) => `<rect x="${(i * colW).toFixed(1)}" y="0" width="${colW.toFixed(1)}" height="${H}" fill="transparent"><title>${esc(hhmm(s.t))}: actual ${f2(s.actual)} kWh${AUTHO_LINES.map(([k, l]) => s[k] != null ? `\n${l} ${f2(s[k])}` : '').join('')}${s.autho_p10 != null ? `\nAutho Solar range ${f2(s.autho_p10)} to ${f2(s.autho_p90)}` : ''}</title></rect>`).join('');
  // The day so far: only half-hours that have a reading count.
  const done = S.filter((s) => s.actual != null);
  const act = done.reduce((t, s) => t + s.actual, 0);
  const score = ([k, l, colour]) => {
    const have = done.filter((s) => s[k] != null);
    if (!have.length || act <= 0.2) return '';
    const fc = have.reduce((t, s) => t + s[k], 0);
    const miss = have.reduce((t, s) => t + Math.abs(s[k] - s.actual), 0);
    const dayErr = (fc - act) / act * 100;
    return `<span style="white-space:nowrap"><span class="gl-legend-dot" style="background:${colour}"></span>${l} ${fc.toFixed(1)} kWh (day ${dayErr > 0 ? '+' : ''}${dayErr.toFixed(0)}%, half-hours ${(miss / act * 100).toFixed(0)}% out)</span>`;
  };
  const inRange = done.filter((s) => s.autho_p10 != null && s.autho_p90 != null && (s.actual > 0.005 || s.autho_p90 > 0.005));
  const inside = inRange.filter((s) => s.actual >= s.autho_p10 - 0.01 && s.actual <= s.autho_p90 + 0.01).length;
  const legend = `<div class="gl-combo-legend" style="margin:8px 0 4px">
      <span style="white-space:nowrap"><span class="gl-legend-dot" style="background:var(--amber);opacity:.6"></span>Actual${day.partial ? ' so far' : ''} ${act.toFixed(1)} kWh</span>
      ${AUTHO_LINES.map(score).join('')}
      ${band ? `<span style="white-space:nowrap"><span class="gl-legend-dot" style="background:var(--green);opacity:.3"></span>Autho Solar range${inRange.length ? ` (${inside} of ${inRange.length} half-hours inside)` : ''}</span>` : ''}
    </div>`;
  const xRow = barAxisLabels(n, Math.max(1, Math.round(n / 6)), (i) => hhmm(S[i].t));
  return legend + chartFrame(bars + band + AUTHO_LINES.map(line).join('') + hits, H, niceTicks(0, hi).map((t) => ({ ...t, label: `${t.label}` })), null, xRow)
    + '<div class="gl-sub" style="margin-top:4px">kWh per half-hour. Hover a half-hour for every figure.</div>';
}
async function saveAuthoSolar(clear) {
  if (authoBusy) return;
  if (clear && !window.confirm('Remove the Autho Solar key? GridLock stops comparing and plans with Solcast only.')) return;
  const site = document.getElementById('gl-autho-site');
  authoBusy = true;
  try {
    const resp = await fetch('api/autho-solar', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(clear ? { clear_key: true } : {
        api_key: document.getElementById('gl-autho-key').value,
        mode: document.getElementById('gl-autho-mode').value,
        plan_case: document.getElementById('gl-autho-case').value,
        ...(site ? { site_id: site.value } : {}),
      }),
    });
    const result = await resp.json();
    if (!resp.ok) window.alert(result.error || 'Failed to save.');
    else refresh();
  } catch (e) { window.alert('Failed to save: network error.'); }
  authoBusy = false;
}
// ---- Notifications: the phone, alerts, the evening summary ----
let notifyServices = null, notifyLast = null;
async function loadNotifyServices() {
  if (notifyServices) return;
  try {
    notifyServices = (await (await fetch('api/notify-services')).json()).services || [];
    const page = document.querySelector('.tab-page[data-tab="notify"]');
    if (page && notifyLast) page.innerHTML = renderNotify(notifyLast);
  } catch (e) { notifyServices = []; }
}
function renderNotify(n) {
  notifyLast = n = n || { service: '', alerts: true, summary: true, summary_time: '21:00' };
  const inp = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit';
  const opts = [''].concat(notifyServices || []);
  if (n.service && !opts.includes(n.service)) opts.push(n.service);
  const label = (s) => !s ? 'None (HA notifications panel only)' : s.replace(/^notify\.mobile_app_/, 'Phone: ').replace(/^notify\./, '');
  return `<div class="gl-wrap"><div class="gl-h">Notifications</div>
    <div class="gl-sub">Where GridLock tells you what's happening. Everything also goes to Home Assistant's notifications panel.</div>
    <div style="display:grid;gap:14px;margin-top:12px;max-width:560px">
      <label class="gl-sub">Send to<br><select id="nt-service" style="${inp};width:100%">${opts.map((s) => `<option value="${esc(s)}"${s === n.service ? ' selected' : ''}>${esc(label(s))}</option>`).join('')}</select>
        ${notifyServices === null ? '<span style="color:var(--dim)">loading phones...</span>' : ''}</label>
      <label class="gl-sub"><input type="checkbox" id="nt-alerts"${n.alerts ? ' checked' : ''}> Important alerts: Storm Watch, Rota Watch, power cuts, going off-grid, Axle and saving sessions, a load that won't run, heating commands overridden</label>
      <label class="gl-sub"><input type="checkbox" id="nt-summary"${n.summary ? ' checked' : ''}> Evening summary at <input id="nt-time" type="time" value="${esc(n.summary_time)}" style="${inp}">: today's cost, saving, solar and heat pump COP, and tonight's battery, hot water and heating plan</label>
      <div class="gl-sub">Thermostat warm-up messages go here too, unless GridWarm has its own phone set.</div>
      <div style="display:flex;gap:8px"><button class="gl-btn-sm" onclick="saveNotify()">Save</button><button class="gl-btn-sm" onclick="testNotify()">Send a test</button></div>
    </div></div>`;
}
async function saveNotify() {
  const body = { service: document.getElementById('nt-service').value, alerts: document.getElementById('nt-alerts').checked,
    summary: document.getElementById('nt-summary').checked, summary_time: document.getElementById('nt-time').value };
  try {
    const r = await fetch('api/notify-settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) window.alert(((await r.json()) || {}).error || 'Failed to save.'); else refresh();
  } catch (e) { window.alert('Failed to save: network error.'); }
}
async function testNotify() {
  try {
    const r = await fetch('api/notify-test', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ service: document.getElementById('nt-service').value }) });
    const out = await r.json();
    window.alert(r.ok ? 'Sent. Check the phone.' : (out.error || 'Failed.'));
  } catch (e) { window.alert('Failed: network error.'); }
}
// ---- Heat pump COP tab: the unit's own kWh counters, day by day ----
// Heating and hot water colours: validated together (dataviz validator,
// dark surface #1A1916): lightness band, CVD and normal-vision separation.
const COP_HEAT = '#C46A28', COP_DHW = '#6E9CC6';
let copLast = null, copBusy = false;
const copN = (v, d = 1) => (v === null || v === undefined || !Number.isFinite(Number(v))) ? '-' : Number(v).toFixed(d);
const copDay = (iso) => new Date(iso + 'T12:00:00').toLocaleDateString([], { weekday: 'short', day: 'numeric', month: 'short' });
// Low-flow days (the 28 °C trial and anything like it) stand out on the
// weather chart, so the effect of the flow temperature can be seen.
const COP_LOWFLOW = '#A5C48F', COP_LOWFLOW_MAX = 30.5;
function copDayChart(days) {
  const narrow = window.innerWidth < 700;
  const D = days.slice(narrow ? -21 : -60);
  if (D.length < 2) return '<div class="gl-sub">Not enough days yet.</div>';
  const W = narrow ? 380 : 760, H = 210, L = 26, R = 34, T = 8, B = 22;
  const vals = D.flatMap((d) => [d.heating.cop, d.dhw.cop]).filter((v) => v != null);
  const hi = Math.max(8, 2 * Math.ceil((Math.max(...vals, 1) + 0.3) / 2));
  const outs = D.map((d) => d.outdoor).filter((v) => v != null);
  const oLo = Math.min(0, Math.floor(Math.min(...outs, 0))), oHi = Math.max(20, Math.ceil(Math.max(...outs, 0) / 5) * 5);
  const col = (W - L - R) / D.length, bw = Math.max(2, col - 2);
  const Y = (v) => T + (1 - Math.min(v, hi) / hi) * (H - T - B), YO = (v) => T + (1 - (v - oLo) / (oHi - oLo)) * (H - T - B);
  let g = '';
  [0, hi / 2, hi].forEach((v) => { g += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="var(--line)"/><text x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end" fill="var(--dim)" font-size="11">${v}</text>`; });
  [oLo, oHi].forEach((v) => { g += `<text x="${W - R + 6}" y="${(YO(v) + 4).toFixed(1)}" fill="var(--dim)" font-size="11">${v}°</text>`; });
  const pts = [];
  let lastLab = -99;
  D.forEach((d, i) => {
    const x = L + i * col + 1, op = d.ok ? 1 : 0.45;
    const tip = `${esc(copDay(d.date))}: COP ${copN(d.cop, 1)}, heating ${copN(d.heating.cop, 1)}${d.heating.flow != null ? ` at ${copN(d.heating.flow, 0)}°C flow` : ''}, hot water ${copN(d.dhw.cop, 1)}; ${copN(d.heat_kwh, 0)} kWh heat from ${copN(d.elec_kwh, 1)} kWh${d.outdoor != null ? `, ${copN(d.outdoor, 1)}°C outside` : ''}${d.ok ? '' : ', small day'}`;
    if (d.heating.cop != null) g += `<rect x="${x.toFixed(1)}" y="${Y(d.heating.cop).toFixed(1)}" width="${bw.toFixed(1)}" height="${(Y(0) - Y(d.heating.cop)).toFixed(1)}" fill="${COP_HEAT}" opacity="${op}"><title>${tip}</title></rect>`;
    if (d.dhw.cop != null) g += `<rect x="${x.toFixed(1)}" y="${(Y(d.dhw.cop) - 1.5).toFixed(1)}" width="${bw.toFixed(1)}" height="3" fill="${COP_DHW}" opacity="${op}"><title>${tip}</title></rect>`;
    if (d.outdoor != null) pts.push(`${(x + bw / 2).toFixed(1)},${YO(d.outdoor).toFixed(1)}`);
    const dt = new Date(d.date + 'T12:00:00');
    if ((i === 0 || dt.getDate() === 1) && (i === 0 || i - lastLab >= (narrow ? 3 : 5))) lastLab = i, g += `<text x="${x.toFixed(1)}" y="${H - 6}" fill="var(--dim)" font-size="11">${dt.toLocaleDateString([], { day: 'numeric', month: 'short' })}</text>`;
  });
  if (pts.length > 1) g += `<path d="M${pts.join(' L')}" fill="none" stroke="var(--ink)" stroke-width="1.3" stroke-dasharray="4 3" opacity=".8"/>`;
  return `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block" role="img" aria-label="COP per day, heating and hot water, with the outside temperature">${g}</svg>`;
}
function copScatter(days) {
  const P = days.filter((d) => d.heating.cop != null && d.heating.elec_kwh >= 1 && d.heating.outdoor != null);
  if (P.length < 3) return { svg: '<div class="gl-sub">Needs a few more heating days.</div>', low: 0 };
  const W = 380, H = 250, L = 26, R = 10, T = 8, B = 22;
  const xs = P.map((d) => d.heating.outdoor), ys = P.map((d) => d.heating.cop);
  const x0 = Math.min(0, Math.floor(Math.min(...xs))), x1 = Math.max(12, Math.ceil(Math.max(...xs)));
  const y1 = Math.max(8, 2 * Math.ceil((Math.max(...ys) + 0.3) / 2));
  const X = (v) => L + (v - x0) / (x1 - x0) * (W - L - R), Y = (v) => T + (1 - Math.min(v, y1) / y1) * (H - T - B);
  let g = '';
  [0, y1 / 2, y1].forEach((v) => { g += `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="var(--line)"/><text x="${L - 6}" y="${(Y(v) + 4).toFixed(1)}" text-anchor="end" fill="var(--dim)" font-size="11">${v}</text>`; });
  const step = Math.max(2, 2 * Math.round((x1 - x0) / 8));
  for (let v = x0; v <= x1; v += step) g += `<text x="${X(v).toFixed(1)}" y="${H - 6}" text-anchor="middle" fill="var(--dim)" font-size="11">${v}°</text>`;
  let low = 0;
  // Ordinary days first, low-flow days on top.
  const isLow = (d) => d.heating.flow != null && d.heating.flow <= COP_LOWFLOW_MAX;
  [...P.filter((d) => !isLow(d)), ...P.filter(isLow)].forEach((d) => {
    const lf = isLow(d); if (lf) low += 1;
    g += `<circle cx="${X(d.heating.outdoor).toFixed(1)}" cy="${Y(d.heating.cop).toFixed(1)}" r="4.5" fill="${lf ? COP_LOWFLOW : COP_HEAT}" stroke="var(--bg)" stroke-width="1" opacity="${d.ok ? 0.95 : 0.45}"><title>${esc(copDay(d.date))}: COP ${copN(d.heating.cop, 1)} at ${copN(d.heating.outdoor, 1)}°C outside, ${copN(d.heating.flow, 0)}°C flow</title></circle>`;
  });
  return { svg: `<svg viewBox="0 0 ${W} ${H}" style="width:100%;height:auto;display:block" role="img" aria-label="Heating COP against outdoor temperature, one dot per day">${g}</svg>`, low };
}
const copMonthName = (m) => new Date(m + '-15T12:00:00').toLocaleDateString([], { month: 'short', year: 'numeric' });
const copPounds = (p) => p == null ? '-' : `£${(p / 100).toFixed(2)}`;
function copMonths(c) {
  const M = c.months || [], Yr = c.years || [];
  if (!M.length) return '';
  const hasLast = M.some((r) => r.last_year && r.last_year.cop != null);
  const vsLast = (r) => {
    if (!r.last_year || r.last_year.cop == null || r.cop == null) return '-';
    const d = r.cop - r.last_year.cop;
    return `${copN(r.last_year.cop, 1)} <span style="color:${d >= 0 ? 'var(--green)' : 'var(--amber)'}">(${d >= 0 ? '+' : ''}${copN(d, 1)})</span>`;
  };
  const hi = Math.max(6, ...M.map((r) => r.cop || 0));
  const bar = (v, faded) => v == null ? '' : `<div class="cop-bar" style="width:${(v / hi * 100).toFixed(0)}%;opacity:${faded ? 0.55 : 1}"></div>`;
  const anyMeters = M.some((r) => r.source === 'meters');
  const rows = [...M].reverse().map((r) => `<tr><td>${esc(copMonthName(r.month))}${r.source === 'meters' ? ' *' : ''}</td>
    <td class="num">${copN(r.cop, 1)}</td><td class="cop-bar-cell">${bar(r.cop, r.source === 'meters')}</td><td class="num">${copN(r.heating_cop, 1)}</td><td class="num">${copN(r.dhw_cop, 1)}</td>
    <td class="num">${copN(r.heat_kwh, 0)}</td><td class="num">${copN(r.elec_kwh, 0)}</td><td class="num">${r.outdoor == null ? '-' : copN(r.outdoor, 1) + '°'}</td>
    <td class="num">${copPounds(r.cost_p)}</td>${hasLast ? `<td class="num">${vsLast(r)}</td>` : ''}</tr>`).join('');
  const totals = [...Yr].reverse().map((y) => `<tr class="cop-total"><td>${esc(y.year)}${y.months < 12 ? ' so far' : ''}</td><td class="num">${copN(y.cop, 1)}</td><td></td><td></td><td></td>
    <td class="num">${copN(y.heat_kwh, 0)}</td><td class="num">${copN(y.elec_kwh, 0)}</td><td></td>
    <td class="num">${copPounds(y.cost_p)}${y.cost_p != null && y.priced_months < y.months ? `<span class="lbl"> (${y.priced_months} month${y.priced_months === 1 ? '' : 's'} priced)</span>` : ''}</td>${hasLast ? '<td></td>' : ''}</tr>`).join('');
  return `<div class="cop-sec"><div class="cop-h">Month by month</div>
    <div style="overflow-x:auto"><table class="gl-plan" data-ph="0,1,5,8">
      <tr><th>Month</th><th>COP</th><th></th><th>Heating</th><th>Hot water</th><th>Heat kWh</th><th>Elec kWh</th><th>Outside</th><th>Cost</th>${hasLast ? '<th>Same month last year</th>' : ''}</tr>${rows}${totals}</table></div>
    ${anyMeters ? `<div class="gl-sub" style="margin-top:6px">* from the heat pump meters' history before GridLock kept its own: no heating and hot water split, no prices.</div>` : ''}</div>`;
}
let copDaysOpen = false, copSettingsOpen = false;
function renderCop(c) {
  copLast = c;
  if (!c || !c.available) {
    return `<div class="gl-wrap"><div class="gl-h">Heat pump COP</div><div class="gl-sub">To work out your heat pump's COP, GridWarm needs two of its meters: heat produced (kWh) and electricity used (kWh), both as running totals. Set them under GridWarm, space heating, "heat counter" and "electricity counter".</div></div>`;
  }
  if (c.empty) {
    return `<div class="gl-wrap"><div class="gl-h">Heat pump COP</div><div class="gl-sub">Collecting the first day's readings from your heat pump's meters. Figures appear here once a day has gone through.</div></div>`;
  }
  const P = c.periods, cfg = c.settings || {}, wk = P.week, season = P.season;
  const ukDate = (iso) => iso ? `${iso.slice(8, 10)}-${iso.slice(5, 7)}` : '';
  const headline = `This week every kWh of electricity made <b class="num">${copN(wk.cop, 1)} kWh</b> of heat: <span style="color:${COP_HEAT}">${copN(wk.heating_cop, 1)}</span> heating the house, <span style="color:${COP_DHW}">${copN(wk.dhw_cop, 1)}</span> heating water.${wk.p_per_kwh_heat != null ? ` Heat cost <span class="num">${copN(wk.p_per_kwh_heat, 1)}p</span> a kWh; gas would have been <span class="num">${copN(wk.gas_p_per_kwh_heat, 1)}p</span>.` : ''}`;
  const fig = (lbl, val, sub, color) => `<div class="gw-fig"><div class="lbl">${lbl}</div><div class="val num"${color ? ` style="color:${color}"` : ''}>${val}</div><div class="lbl">${sub}</div></div>`;
  const kwh = (per) => `${copN(per.heat_kwh, 0)} kWh heat from ${copN(per.elec_kwh, 0)}`;
  const yr = (c.years || []).slice(-1)[0];
  const saved = season.p_per_kwh_heat != null && season.gas_p_per_kwh_heat != null ? season.heat_kwh * (season.gas_p_per_kwh_heat - season.p_per_kwh_heat) / 100 : null;
  const figures = `<div class="gw-figs">
    ${fig('Last 7 days', copN(wk.cop, 1), kwh(wk))}
    ${fig('Last 30 days', copN(P.month.cop, 1), kwh(P.month))}
    ${fig(`Season, since ${ukDate(c.season_start)}`, copN(season.cop, 1), kwh(season))}
    ${yr ? fig(`${esc(yr.year)}${yr.months < 12 ? `, since ${esc(new Date(yr.first + '-15T12:00:00').toLocaleDateString([], { month: 'long' }))}` : ''}`, copN(yr.cop, 1), `${copN(yr.heat_kwh, 0)} kWh heat from ${copN(yr.elec_kwh, 0)}`) : ''}
    ${saved != null ? fig('Saved against gas, this season', `£${saved.toFixed(0)}`, `heat at ${copN(season.p_per_kwh_heat, 1)}p a kWh, gas ${copN(season.gas_p_per_kwh_heat, 1)}p`, 'var(--green)') : ''}
  </div>`;
  const sc = copScatter(c.days);
  const nDays = Math.min(window.innerWidth < 700 ? 21 : 60, c.days.length);
  const charts = `<div class="cop-charts">
    <div><div class="cop-h">Day by day, last ${nDays} days</div>
      <div class="gw-legend"><span><i style="background:${COP_HEAT}"></i>Heating COP</span><span><i style="background:${COP_DHW};height:3px;vertical-align:3px"></i>Hot water COP</span><span><i style="background:none;border-top:1.5px dashed var(--ink);height:0;vertical-align:3px"></i>Outside, right axis</span><span>faded: a small day</span></div>
      ${copDayChart(c.days)}</div>
    <div class="cop-side"><div class="cop-h">Heating COP against the weather</div>
      <div class="gw-legend"><span>one dot per day, outside temperature along the bottom</span>${sc.low ? `<span><i style="background:${COP_LOWFLOW};border-radius:50%"></i>flow 30 °C or lower</span>` : ''}</div>
      ${sc.svg}</div>
  </div>`;
  const rows = [...c.days].reverse().map((d) => `<tr style="${d.ok ? '' : 'opacity:.55'}"><td>${esc(copDay(d.date))}</td><td class="num">${copN(d.cop, 1)}</td><td class="num">${copN(d.heating.cop, 1)}</td><td class="num">${copN(d.dhw.cop, 1)}</td><td class="num">${copN(d.heat_kwh, 0)}</td><td class="num">${copN(d.elec_kwh, 1)}</td><td class="num">${copN(d.outdoor, 1)}°</td><td class="num">${copN(d.heating.flow, 0)}°</td><td class="num">${copN(d.heating.hours + d.dhw.hours, 1)} h</td></tr>`).join('');
  const months = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const field = (lbl, ctl) => `<div class="field"><div class="lbl">${lbl}</div>${ctl}</div>`;
  const num = (id, step, val) => `<input id="${id}" type="number" step="${step}" value="${val}" class="cop-inp">`;
  return `<div class="gl-wrap">
      <div class="cop-top"><div class="gl-h">Heat pump COP</div>
        <div style="display:flex;gap:8px"><button class="gl-btn-sm" onclick="copShareImage()">Share image</button><button class="gl-btn-sm" onclick="copShareHtml()">Web page</button></div></div>
      <div class="cop-headline">${headline}</div>
      ${figures}
      ${charts}
      ${copMonths(c)}
      <div class="gw-folds">
        <details ${copDaysOpen ? 'open' : ''} ontoggle="copDaysOpen = this.open">
          <summary style="cursor:pointer;color:var(--ink);font-weight:600;margin-top:14px">All ${c.days.length} days <span class="lbl" style="font-weight:400;margin-left:8px">heat, electricity, outside, flow and hours run for each day</span></summary>
          <div style="overflow-x:auto;margin-top:10px"><table class="gl-plan" data-ph="0,1,4,5">
            <tr><th>Day</th><th>COP</th><th>Heating</th><th>Hot water</th><th>Heat kWh</th><th>Elec kWh</th><th>Outside</th><th>Flow</th><th>Ran</th></tr>${rows}</table></div>
          <div class="gl-sub" style="margin-top:6px">The meters count whole kWh, so a single day's heating and hot water split is rough; weeks and months are solid. Faded days used under 3 kWh. Electricity includes an allowance for what the unit's meter misses: the indoor pump (${copN(cfg.pump_w, 0)} W while running) and standby (${copN(cfg.standby_w, 0)} W).</div>
        </details>
        <details ${copSettingsOpen ? 'open' : ''} ontoggle="copSettingsOpen = this.open">
          <summary style="cursor:pointer;color:var(--ink);font-weight:600;margin-top:14px">Settings <span class="lbl" style="font-weight:400;margin-left:8px">gas ${copN(cfg.gas_p, 1)}p, boiler ${copN((cfg.boiler_eff || 0.9) * 100, 0)}%, pump ${copN(cfg.pump_w, 0)} W, standby ${copN(cfg.standby_w, 0)} W, season from ${months[(cfg.season_start_month || 9) - 1]}</span></summary>
          <div class="cop-settings">
            ${field('Gas price, p per kWh', num('cop-gas', '0.1', copN(cfg.gas_p, 1)))}
            ${field('Boiler efficiency, %', num('cop-eff', '1', copN((cfg.boiler_eff || 0.9) * 100, 0)))}
            ${field('Indoor pump, W', num('cop-pump', '5', copN(cfg.pump_w, 0)))}
            ${field('Standby, W', num('cop-standby', '5', copN(cfg.standby_w, 0)))}
            ${field('Season starts', `<select id="cop-season" class="cop-inp">${months.map((m, i) => `<option value="${i + 1}"${cfg.season_start_month === i + 1 ? ' selected' : ''}>${m}</option>`).join('')}</select>`)}
            ${field('Name on share card', `<input id="cop-name" type="text" maxlength="40" value="${esc(cfg.share_name || '')}" placeholder="optional" class="cop-inp">`)}
            <div class="field"><div class="lbl">&nbsp;</div><button class="gl-btn-sm" onclick="saveCop()">Save</button></div>
          </div>
        </details>
      </div>
    </div>`;
}
async function showAppPairing() {
  const el = document.getElementById('app-pairing');
  try {
    const r = await fetch('api/app-pairing');
    const p = await r.json();
    const addr = `http://${location.hostname}:${p.port}`;
    el.innerHTML = `<div class="field"><div class="lbl">Address</div><code style="color:var(--ink);user-select:all">${esc(addr)}</code></div>
      <div class="field" style="margin-top:8px"><div class="lbl">App key</div><code style="color:var(--ink);user-select:all;word-break:break-all">${esc(p.key)}</code></div>`;
  } catch (e) { el.textContent = 'Could not load the pairing details.'; }
}
async function saveCop() {
  if (copBusy) return;
  copBusy = true;
  const v = (id) => document.getElementById(id).value;
  try {
    const r = await fetch('api/cop-settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({
      gas_p: Number(v('cop-gas')), boiler_eff: Number(v('cop-eff')) / 100, pump_w: Number(v('cop-pump')),
      standby_w: Number(v('cop-standby')), season_start_month: Number(v('cop-season')), share_name: v('cop-name') }) });
    if (!r.ok) window.alert(((await r.json()) || {}).error || 'Failed to save.');
    else refresh();
  } catch (e) { window.alert('Failed to save: network error.'); }
  copBusy = false;
}
// Share card: everything worth showing off, nothing that identifies the house
// beyond an optional name. Drawn on a canvas so it downloads as a PNG.
function copShareFacts() {
  const c = copLast || {}, P = c.periods || {}, s = P.season || {}, cfg = c.settings || {};
  const days = (c.days || []).filter((d) => d.date >= c.season_start);
  return { c, P, s, cfg, days, name: (cfg.share_name || '').trim(),
    range: days.length ? `${copDay(days[0].date)} to ${copDay(days[days.length - 1].date)}` : '' };
}
function copShareImage() {
  const { s, P, cfg, days, name, range } = copShareFacts();
  const W = 1200, H = 630, cv = document.createElement('canvas');
  cv.width = W; cv.height = H;
  const g = cv.getContext('2d');
  g.fillStyle = '#141311'; g.fillRect(0, 0, W, H);
  g.fillStyle = '#1A1916'; g.fillRect(40, 40, W - 80, H - 80);
  const font = (w, px) => `${w} ${px}px system-ui, -apple-system, Segoe UI, sans-serif`;
  g.fillStyle = '#B3ADA3'; g.font = font(600, 26); g.fillText((name ? name + "'s " : '') + 'heat pump', 80, 100);
  g.fillStyle = '#A39D93'; g.font = font(400, 22); g.fillText(range, 80, 134);
  g.fillStyle = '#EEEAE3'; g.font = font(800, 150); g.fillText(copN(s.cop, 1), 76, 300);
  g.fillStyle = '#B3ADA3'; g.font = font(600, 26); g.fillText('seasonal COP (SCOP)', 84, 345);
  const line = (y, colour, label, val) => { g.fillStyle = colour; g.fillRect(84, y - 16, 18, 18); g.fillStyle = '#EEEAE3'; g.font = font(600, 28); g.fillText(`${label} ${val}`, 114, y); };
  line(410, COP_HEAT, 'Heating', copN(s.heating_cop, 1));
  line(456, COP_DHW, 'Hot water', copN(s.dhw_cop, 1));
  g.fillStyle = '#B3ADA3'; g.font = font(400, 24);
  g.fillText(`${copN(s.heat_kwh, 0)} kWh of heat from ${copN(s.elec_kwh, 0)} kWh of electricity`, 84, 520);
  if (s.p_per_kwh_heat != null) g.fillText(`Heat at ${copN(s.p_per_kwh_heat, 1)}p/kWh vs ${copN(s.gas_p_per_kwh_heat, 1)}p from a gas boiler`, 84, 556);
  // daily COP bars, right half
  const D = days.slice(-30), x0 = 640, y0 = 520, ch = 330, cw = 480;
  const hi = Math.max(4, 2 * Math.ceil(Math.max(...D.flatMap((d) => [d.heating.cop || 0, d.dhw.cop || 0]), 1) / 2));
  g.strokeStyle = '#2B2824'; g.lineWidth = 2;
  [0, hi / 2, hi].forEach((v) => { const y = y0 - v / hi * ch; g.beginPath(); g.moveTo(x0, y); g.lineTo(x0 + cw, y); g.stroke(); g.fillStyle = '#A39D93'; g.font = font(400, 18); g.fillText(copN(v, 0), x0 - 30, y + 6); });
  const col = cw / Math.max(1, D.length), bw = Math.max(2, (col - 4) / 2);
  D.forEach((d, i) => [[d.heating.cop, COP_HEAT, 0], [d.dhw.cop, COP_DHW, 1]].forEach(([v, colour, k]) => {
    if (v == null) return;
    const h = Math.min(hi, v) / hi * ch; g.globalAlpha = d.ok ? 1 : 0.4; g.fillStyle = colour;
    g.fillRect(x0 + i * col + 1 + k * (bw + 1), y0 - h, bw, h); g.globalAlpha = 1;
  }));
  g.fillStyle = '#A39D93'; g.font = font(400, 18); g.fillText('COP per day', x0, y0 - ch - 16);
  g.fillText('Made with GridLock', W - 260, H - 60);
  cv.toBlob((b) => { const a = document.createElement('a'); a.href = URL.createObjectURL(b); a.download = 'heat-pump-cop.png'; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000); }, 'image/png');
}
function copShareHtml() {
  const { s, cfg, days, name, range } = copShareFacts();
  const e = (x) => String(x).replace(/[&<>"]/g, (ch) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[ch]));
  const rows = days.slice().reverse().map((d) => `<tr${d.ok ? '' : ' class="small"'}><td>${e(copDay(d.date))}</td><td>${copN(d.cop, 1)}</td><td>${copN(d.heating.cop, 1)}</td><td>${copN(d.dhw.cop, 1)}</td><td>${copN(d.heat_kwh, 0)}</td><td>${copN(d.elec_kwh, 1)}</td><td>${copN(d.outdoor, 1)}&deg;C</td></tr>`).join('');
  const D = days.slice(-30), hi = Math.max(4, 2 * Math.ceil(Math.max(...D.flatMap((d) => [d.heating.cop || 0, d.dhw.cop || 0]), 1) / 2)), col = 600 / Math.max(1, D.length), bw = Math.max(2, (col - 4) / 2);
  const bars = D.map((d, i) => [[d.heating.cop, COP_HEAT, 0, 'heating'], [d.dhw.cop, COP_DHW, 1, 'hot water']].map(([v, c, k, l]) => v == null ? '' : `<rect x="${(i * col + 1 + k * (bw + 1)).toFixed(1)}" y="${(200 - Math.min(hi, v) / hi * 190).toFixed(1)}" width="${bw.toFixed(1)}" height="${(Math.min(hi, v) / hi * 190).toFixed(1)}" rx="2" fill="${c}" opacity="${d.ok ? 1 : 0.4}"><title>${e(copDay(d.date))}: ${l} COP ${copN(v, 1)}</title></rect>`).join('')).join('');
  const html = `<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>${e(name ? name + "'s heat pump" : 'Heat pump COP')}</title>
<style>body{margin:0;background:#141311;color:#EEEAE3;font-family:system-ui,-apple-system,Segoe UI,sans-serif}main{max-width:760px;margin:0 auto;padding:32px 16px}.big{font-size:88px;font-weight:800;line-height:1}.dim{color:#B3ADA3}.k{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:6px}table{width:100%;border-collapse:collapse;font-size:14px;margin-top:16px}td,th{padding:6px 4px;border-bottom:1px solid #2B2824;text-align:right}td:first-child,th:first-child{text-align:left}.small{opacity:.55}svg{width:100%;height:auto;margin-top:16px}</style></head>
<body><main><div class="dim">${e(name ? name + "'s heat pump" : 'Heat pump')} &middot; ${e(range)}</div><div class="big">${copN(s.cop, 1)}</div><div class="dim">seasonal COP (SCOP): ${copN(s.heat_kwh, 0)} kWh of heat from ${copN(s.elec_kwh, 0)} kWh of electricity</div>
<p><span class="k" style="background:${COP_HEAT}"></span>Heating ${copN(s.heating_cop, 1)} &nbsp; <span class="k" style="background:${COP_DHW}"></span>Hot water ${copN(s.dhw_cop, 1)}</p>
${s.p_per_kwh_heat != null ? `<p class="dim">Heat at ${copN(s.p_per_kwh_heat, 1)}p per kWh, against ${copN(s.gas_p_per_kwh_heat, 1)}p from a ${copN((cfg.boiler_eff || 0.9) * 100, 0)}% gas boiler.</p>` : ''}
<svg viewBox="0 0 600 210" role="img" aria-label="COP per day, heating and hot water">${bars}</svg>
<table><tr><th>Day</th><th>COP</th><th>Heating</th><th>Hot water</th><th>Heat kWh</th><th>Elec kWh</th><th>Outside</th></tr>${rows}</table>
<p class="dim" style="font-size:13px">COP from the heat pump's own meters, with an allowance for the indoor pump and standby. Made with GridLock.</p></main></body></html>`;
  const a = document.createElement('a'); a.href = URL.createObjectURL(new Blob([html], { type: 'text/html' })); a.download = 'heat-pump-cop.html'; a.click(); setTimeout(() => URL.revokeObjectURL(a.href), 4000);
}
// ---- Flex loads tab: plugs run in the cheapest half-hours ----
// refresh() rebuilds the page every 30 s; unsaved edits live in flexDraft.
let flexDraft = null, flexEnts = null, flexBusy = false, flexLast = null;
const FLEX_BLOCKS = [30, 60, 90, 120, 180, 240];
async function loadFlexEntities() {
  if (flexEnts) return;
  try {
    const r = await fetch('api/flex-entities');
    if (r.ok) { flexEnts = await r.json(); if (currentTab === 'flex') rerenderFlex(); }
  } catch (e) { /* the form still works with typed ids */ }
}
function rerenderFlex() {
  const page = document.querySelector('.tab-page[data-tab="flex"]');
  if (page && flexLast) page.innerHTML = renderFlexLoads(flexLast);
}
function flexEdit(i, key, el) {
  if (!flexDraft || !flexDraft[i]) return;
  flexDraft[i][key] = el.type === 'checkbox' ? el.checked : el.value;
}
function flexWindowEdit(i, part, el) {
  const d = flexDraft[i];
  const [a, b] = (d.window || '').split('-');
  const start = part === 'start' ? el.value : (a || '');
  const end = part === 'end' ? el.value : (b || '');
  d.window = start && end ? `${start}-${end}` : '';
  if (!start && !end) d.window = '';
  d._ws = start; d._we = end;
}
function flexAdd() {
  flexDraft = flexDraft || [];
  flexDraft.push({ id: '', name: flexDraft.length ? 'New load' : 'Dehumidifier', enabled: true, switch: '', power: '', hours_per_day: 6, min_block_min: 60, window: '', rated_w: 300 });
  rerenderFlex();
}
function flexRemove(i) {
  if (!window.confirm(`Remove ${flexDraft[i].name || 'this load'}? GridLock stops switching its plug (it's switched off if GridLock had it on).`)) return;
  flexDraft.splice(i, 1);
  rerenderFlex();
}
function flexDiscard() { flexDraft = null; rerenderFlex(); }
async function flexSave() {
  if (flexBusy || !flexDraft) return;
  for (const d of flexDraft) {
    if ((d._ws && !d._we) || (!d._ws && d._we)) { window.alert(`${d.name}: give both a start and an end for the allowed hours, or neither.`); return; }
  }
  flexBusy = true;
  try {
    const loads = flexDraft.map(({ _ws, _we, ...d }) => ({ ...d, hours_per_day: Number(d.hours_per_day), min_block_min: Number(d.min_block_min), rated_w: Number(d.rated_w) }));
    const r = await fetch('api/flex-loads', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ loads }) });
    const out = await r.json();
    if (!r.ok) window.alert(out.error || 'Failed to save.');
    else { flexDraft = null; refresh(); }
  } catch (e) { window.alert('Failed to save: network error.'); }
  flexBusy = false;
}
async function flexResume(id) {
  try {
    await fetch('api/flex-loads/resume', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id }) });
    setTimeout(refresh, 1500);
  } catch (e) { window.alert('Failed: network error.'); }
}
function flexPicker(i, key, group, value, placeholder) {
  const inp = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit';
  const ids = (flexEnts && flexEnts[group]) || [];
  const names = (flexEnts && flexEnts.names) || {};
  if (!ids.length) return `<input value="${esc(value || '')}" placeholder="${esc(placeholder)}" oninput="flexEdit(${i}, '${key}', this)" style="${inp};width:260px">`;
  const opts = (value && !ids.includes(value) ? [value] : []).concat(ids);
  return `<select onchange="flexEdit(${i}, '${key}', this)" style="${inp};max-width:300px"><option value="">Pick one</option>${opts.map((e) => `<option value="${esc(e)}" ${e === value ? 'selected' : ''}>${esc(names[e] && names[e] !== e ? `${names[e]} (${e})` : e)}</option>`).join('')}</select>`;
}
function flexChart(row) {
  const S = (row.chart || []).filter((c) => c.p != null);
  if (!S.length) return '';
  const n = S.length, H = 110, colW = VB_W / n;
  const vals = S.map((c) => Number(c.p));
  const lo = Math.min(0, ...vals), hi = Math.max(1, ...vals) * 1.1;
  const y = yScale(lo, hi, H);
  const bars = S.map((c, i) => {
    const on = c.on === 'yes';
    const top = y(Math.max(0, c.p)), base = y(Math.min(0, c.p));
    return `<rect x="${(i * colW + 1).toFixed(1)}" y="${Math.min(top, base).toFixed(1)}" width="${Math.max(1, colW - 2).toFixed(1)}" height="${Math.max(1, Math.abs(base - top)).toFixed(1)}" fill="${on ? 'var(--green)' : 'var(--cyan)'}" opacity="${on ? 0.9 : 0.3}"><title>${esc(hhmm(c.t))}: ${Number(c.p).toFixed(1)}p per extra kWh${on ? ', planned to run' : ''}</title></rect>`;
  }).join('');
  const xRow = barAxisLabels(n, Math.max(1, Math.round(n / 6)), (i) => hhmm(S[i].t));
  return `<div class="gl-combo-legend" style="margin:8px 0 4px">
      <span><span class="gl-legend-dot" style="background:var(--green)"></span>Planned to run</span>
      <span><span class="gl-legend-dot" style="background:var(--cyan);opacity:.5"></span>Cost of an extra kWh, until noon (p)</span></div>
    ${chartFrame(bars, H, niceTicks(lo, hi).map((t) => ({ ...t, label: `${t.label}p` })), null, xRow)}`;
}
function renderFlexLoads(f) {
  f = f || { settings: { loads: [] }, loads: [] };
  flexLast = f;
  const saved = (f.settings && f.settings.loads) || [];
  if (!flexDraft) flexDraft = saved.map((l) => ({ ...l }));
  const inp = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit';
  const views = {};
  (f.loads || []).forEach((r) => { views[r.id] = r; });
  const hrs = (h) => { const v = Number(h) || 0; const hh = Math.floor(v + 1e-6), mm = Math.round((v - hh) * 60); return mm ? `${hh}h ${mm}m` : `${hh}h`; };
  const colour = { 'Running': 'var(--green)', 'Waiting': 'var(--cyan)', 'Done for today': 'var(--dim)', 'Paused (manual)': 'var(--amber)' };

  const cards = saved.map((l) => {
    const r = views[l.id];
    if (!r) return `<div class="gl-wrap"><div class="gl-h">${esc(l.name)}</div><div class="gl-sub">Saved. GridLock picks it up within 30 seconds.</div></div>`;
    const st = r.status || '-';
    const next = r.next_run ? ` Next run ${esc(hhmm(r.next_run))}.` : '';
    const idle = r.idle === 'yes' ? `<div class="gl-sub" style="color:var(--amber)">The plug is on but it's drawing next to nothing: the tank may be full, or the room is already dry.</div>` : '';
    const short = r.short_h ? `<div class="gl-sub" style="color:var(--amber)">Only room for ${esc(hrs(Number(l.hours_per_day) - Number(r.done_h) - Number(r.short_h)))} more before noon inside the allowed hours.</div>` : '';
    return `<div class="gl-wrap">
      <div style="display:flex;justify-content:space-between;align-items:center;gap:10px;flex-wrap:wrap">
        <div class="gl-h">${esc(r.name)}</div>
        <div style="display:flex;gap:8px;align-items:center">
          <span style="color:${colour[st] || 'var(--amber)'};font-weight:700">${esc(st)}</span>
          ${st === 'Paused (manual)' ? `<button class="gl-btn-sm" onclick="flexResume('${esc(l.id)}')">Resume</button>` : ''}
        </div>
      </div>
      ${st === 'Paused (manual)' ? '<div class="gl-sub">You switched the plug yourself, so GridLock is leaving it alone until midnight.</div>' : ''}
      <div class="gl-grid" style="margin:8px 0">
        <div class="gl-tile"><div class="lbl">Run since noon</div><div class="val num">${hrs(r.done_h)}</div><div class="gl-sub" style="margin:2px 0 0">of ${hrs(l.hours_per_day)}${Number(r.left_h) > 0 ? `, ${hrs(r.left_h)} to go` : ''}</div></div>
        <div class="gl-tile"><div class="lbl">Used since noon</div><div class="val num">${Number(r.kwh_today || 0).toFixed(2)} kWh</div><div class="gl-sub" style="margin:2px 0 0">${r.avg_w ? `typically ${Math.round(r.avg_w)} W when running` : 'learning its running power'}</div></div>
        <div class="gl-tile"><div class="lbl">Now</div><div class="val num">${r.power_w != null ? Math.round(r.power_w) + ' W' : '-'}</div><div class="gl-sub" style="margin:2px 0 0">plug ${esc(r.switch_state || '-')}${r.now_price_p != null ? `, ${Number(r.now_price_p).toFixed(1)}p/kWh` : ''}.${next}</div></div>
      </div>
      ${idle}${short}${flexChart(r)}
    </div>`;
  }).join('');

  const blocks = (v) => FLEX_BLOCKS.map((b) => `<option value="${b}" ${Number(v) === b ? 'selected' : ''}>${b < 60 ? b + ' min' : (b / 60) + (b === 60 ? ' hour' : ' hours')}</option>`).join('');
  const form = flexDraft.map((d, i) => {
    const [ws, we] = d._ws !== undefined || d._we !== undefined ? [d._ws || '', d._we || ''] : (d.window ? d.window.split('-') : ['', '']);
    return `<div style="border:1px solid var(--line);border-radius:10px;padding:12px;margin-bottom:10px">
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end">
        <div><div class="lbl" style="font-size:12px">Name</div><input value="${esc(d.name || '')}" maxlength="40" oninput="flexEdit(${i}, 'name', this)" style="${inp};width:160px"></div>
        <div><div class="lbl" style="font-size:12px">Plug (switch)</div>${flexPicker(i, 'switch', 'switch', d.switch, 'switch.dehumidifier')}</div>
        <div><div class="lbl" style="font-size:12px">Power sensor</div>${flexPicker(i, 'power', 'power', d.power, 'sensor.dehumidifier_power')}</div>
      </div>
      <div style="display:flex;flex-wrap:wrap;gap:10px;align-items:end;margin-top:10px">
        <div><div class="lbl" style="font-size:12px">Hours a day (noon to noon)</div><input type="number" min="0.5" max="24" step="0.5" value="${esc(String(d.hours_per_day))}" oninput="flexEdit(${i}, 'hours_per_day', this)" style="${inp};width:80px"></div>
        <div><div class="lbl" style="font-size:12px">Shortest run</div><select onchange="flexEdit(${i}, 'min_block_min', this)" style="${inp}">${blocks(d.min_block_min)}</select></div>
        <div><div class="lbl" style="font-size:12px">Only between (optional)</div><input type="time" value="${esc(ws || '')}" onchange="flexWindowEdit(${i}, 'start', this)" style="${inp}"> and <input type="time" value="${esc(we || '')}" onchange="flexWindowEdit(${i}, 'end', this)" style="${inp}"></div>
        <div><div class="lbl" style="font-size:12px">Power when running (W)</div><input type="number" min="10" max="3500" step="10" value="${esc(String(d.rated_w))}" oninput="flexEdit(${i}, 'rated_w', this)" style="${inp};width:90px"></div>
        <label style="display:flex;gap:6px;align-items:center;font-size:13px"><input type="checkbox" ${d.enabled ? 'checked' : ''} onchange="flexEdit(${i}, 'enabled', this)"> GridLock controls it</label>
        <button class="gl-btn-sm" onclick="flexRemove(${i})">Remove</button>
      </div>
    </div>`;
  }).join('');

  return `<div class="gl-wrap">
    <div class="gl-h">Flex loads</div>
    <div class="gl-sub">Appliances on a smart plug that need so many hours a day but don't mind when, like a dehumidifier or a heated airer. GridLock runs each one in the half-hours where an extra kWh costs least: overnight cheap rate, battery energy it already has, or spare solar it would otherwise export. Runs are kept at least the shortest-run length so a compressor isn't cycled, and nothing runs during Storm Watch, a power cut or an Axle event. Switch a plug by hand and GridLock leaves it alone until midnight. The hours a day count from noon to noon, so a whole cheap night is one day's choice.</div>
  </div>
  ${cards}
  <div class="gl-wrap">
    <div class="gl-h">Settings</div>
    ${form || '<div class="gl-sub">No loads yet. Add one once its plug is paired with Home Assistant.</div>'}
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:6px">
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="flexAdd()">Add load</button>
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="flexSave()">Save</button>
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="flexDiscard()">Discard changes</button>
    </div>
    <div class="gl-sub" style="margin-top:8px">"Power when running" is only a starting guess for the battery plan; GridLock learns the real figure from the power sensor.</div>
  </div>`;
}
let axleBusy = false;
function renderAxle(ax) {
  ax = ax || {};
  const rate = ax.rate_gbp != null ? ax.rate_gbp : 1.0;
  const fmt = iso => new Date(iso).toLocaleString([], { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  const events = (ax.events || []).map(e =>
    `<li>${esc(fmt(e.start_time))}-${esc(new Date(e.end_time).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))} · ${esc(e.import_export)}</li>`).join('');
  let status;
  if (!ax.has_key) status = '<span style="color:var(--dim)">Off</span>, add your Axle API key to turn it on.';
  else if (ax.error) status = `<span style="color:var(--warn, #F08A3C)">${esc(ax.error)}</span>`;
  else if (ax.state === 'Event now') status = '<span style="color:var(--green)">Event running now</span>, exporting at full rate.';
  else if (events) status = '<span style="color:var(--green)">On</span>, events below.';
  else status = `<span style="color:var(--green)">On</span>, no events scheduled${ax.last_poll ? ` (checked ${esc(new Date(ax.last_poll).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit' }))})` : ''}.`;
  const inpStyle = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:6px 8px;font-family:inherit';
  return `<div class="gl-wrap">
    <div class="gl-h">Axle grid events</div>
    <div class="gl-sub">Optional. Axle pays for exporting during short grid events, and commands the battery itself while one runs. With your Axle API key here, GridLock reads the event schedule, charges the battery beforehand on cheap rates, keeps enough for the evening, and follows each event instead of fighting it. Storm Watch still comes first. Get the key from the Axle app in <b>Events Only</b> mode (Home Assistant token). No key = off.</div>
    <div class="gl-sub" style="margin-bottom:10px">${status}</div>
    ${events ? `<ul style="margin:0 0 10px 18px;padding:0;font-size:13px">${events}</ul>` : ''}
    <div style="display:flex;flex-wrap:wrap;gap:8px;align-items:end">
      <div><div class="lbl" style="font-size:12px">API key</div><input id="gl-axle-key" type="password" autocomplete="off" placeholder="${ax.has_key ? 'saved, paste a new one to replace' : 'paste your Axle key'}" style="${inpStyle};width:260px"></div>
      <div><div class="lbl" style="font-size:12px">Event payment (£/kWh)</div><input id="gl-axle-rate" type="number" min="0" max="5" step="0.05" value="${esc(String(rate))}" style="${inpStyle};width:90px"></div>
      <button class="gl-btn-sm" style="padding:7px 14px" onclick="saveAxle(false)">Save</button>
      ${ax.has_key ? '<button class="gl-btn-sm" style="padding:7px 14px" onclick="saveAxle(true)">Remove key</button>' : ''}
    </div>
  </div>`;
}
async function saveAxle(clear) {
  if (axleBusy) return;
  if (clear && !window.confirm('Remove the Axle key? GridLock stops following Axle events.')) return;
  const rate = document.getElementById('gl-axle-rate').value.trim();
  if (!clear && (rate === '' || Number(rate) < 0 || Number(rate) > 5)) {
    window.alert('Event payment must be between £0 and £5 per kWh.'); return;
  }
  axleBusy = true;
  try {
    const resp = await fetch('api/axle', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(clear ? { clear_key: true }
        : { api_key: document.getElementById('gl-axle-key').value, rate_gbp: rate }),
    });
    const result = await resp.json();
    if (!resp.ok) window.alert(result.error || 'Failed to save.');
    else refresh();
  } catch (e) { window.alert('Failed to save, network error.'); }
  axleBusy = false;
}
function heatColor(pence, cheapP) {
  // Relative to the site's own configured cheap-rate threshold (blue),
  // scaling up to a deep red by ~2.5x that - adaptive to whatever
  // tariff's actually in use rather than a fixed absolute pence figure
  // that could be meaningless on a different tariff.
  const peakP = Math.max(cheapP * 2.5, cheapP + 15);
  if (pence <= cheapP) return 'rgba(143,184,222,.14)';
  const frac = Math.min(1, (pence - cheapP) / (peakP - cheapP));
  return `rgba(240,138,60,${(0.04 + frac * 0.16).toFixed(3)})`;
}
function socMiniBar(pct) {
  const p = Math.max(0, Math.min(100, Number(pct) || 0));
  return `<div class="gl-soc-mini"><div class="gl-soc-mini-track"><div class="gl-soc-mini-fill" style="width:${p}%"></div></div><span class="num" style="font-size:12px">${Math.round(p)}%</span></div>`;
}
function savingSessionTitle(r) {
  // Power Down's import-side baseline is always present when this cell
  // shows - the export-side baseline (a separate sensor, confirmed real
  // via a user's own HA entity data) only sometimes is, so that part of
  // the tooltip is conditional rather than always claiming an export
  // reward that may not apply this slot.
  const exportBaseline = Number(r.session_export_baseline_kwh) || 0;
  const exportPart = exportBaseline > 0
    ? ` This window also has its own export baseline (~${exportBaseline.toFixed(2)}kWh), exporting MORE than that earns the same points, on top of any import-side credit above.`
    : ' Exporting is a separate decision here, governed by the export price threshold.';
  return `Joined Octopus Saving Session (Power Down), rewards importing LESS than a predicted baseline this window (based on YOUR OWN historic usage for this half-hour, not a guess). Baseline ~${Number(r.session_baseline_kwh).toFixed(2)}kWh vs ${Number(r.grid_kwh).toFixed(2)}kWh actually imported, credit is proportional to that gap, so a small baseline means a small reward even at 0 import; it isn't being left on the table.${exportPart}`;
}
function renderPlanTable(table, opts) {
  opts = opts || {};
  const rows = planRowObjects(table);
  if (!rows.length) {
    return '<div style="color:var(--dim)">Waiting for first plan, computes every 5 minutes.</div>';
  }
  const shown = opts.limit ? rows.slice(0, opts.limit) : rows;
  const cheapP = Number(opts.cheapP || 10);
  const maxPv = Math.max(...shown.map(r => Number(r.pv_kwh) || 0), 0.01);
  const maxLoad = Math.max(...shown.map(r => Number(r.load_kwh) || 0), 0.01);
  const maxGrid = Math.max(...shown.map(r => Number(r.grid_kwh) || 0), 0.01);
  const maxCharge = Math.max(...shown.map(r => Number(r.charge_kwh) || 0), 0.01);
  const maxBattery = Math.max(...shown.map(r => Number(r.battery_kwh) || 0), 0.01);
  const trs = shown.map((r, i) => {
    const bypass = isBypass(r.action);
    const cls = [i === 0 ? 'is-now' : '', bypass ? 'is-bypass' : ''].filter(Boolean).join(' ');
    return `<tr class="${cls}">
      <td>${opts.slotCell ? opts.slotCell(r) : esc(r.slot)}</td>
      <td style="background:${heatColor(r.import_p, cheapP)}">${Number(r.import_p).toFixed(1)}p</td>
      <td style="background:${heatColor(r.export_p, cheapP)}">${Number(r.export_p).toFixed(1)}p</td>
      <td style="background:${magnitudeColor(r.pv_kwh, maxPv, true)}">${Number(r.pv_kwh).toFixed(2)}</td>
      <td style="background:${magnitudeColor(r.load_kwh, maxLoad, false)}">${Number(r.load_kwh).toFixed(2)}</td>
      <td class="num" title="GridWarm's planned heat pump electricity this slot (space heating + hot water), already included in Load">${Number(r.heatpump_kwh) > 0.0005 ? Number(r.heatpump_kwh).toFixed(2) : '-'}</td>
      <td style="background:${magnitudeColor(r.grid_kwh, maxGrid, false)}">${Number(r.grid_kwh).toFixed(2)}</td>
      <td style="background:${magnitudeColor(r.charge_kwh, maxCharge, false)}">${Number(r.charge_kwh).toFixed(2)}</td>
      <td class="num" style="background:${magnitudeColor(r.battery_kwh, maxBattery, false)}" title="Battery-side kWh discharged this slot (self-consumption + export combined), read directly off this row, not a SoC difference against the row above">${Number(r.battery_kwh).toFixed(2)}</td>
      <td>${actionPill(r.action)}</td>
      <td>${Number(r.dispatch) > 0.5 ? `<span style="color:var(--cyan)">${Number(r.ev_kwh).toFixed(2)}</span>` : '-'}</td>
      <td>${Number(r.saving_session) > 0.5 ? `<span title="${savingSessionTitle(r)}" style="color:#F08A3C">Session${Number(r.session_reward_p).toFixed(1) !== '0.0' ? `<br><span class="num" style="font-size:12px">+${Number(r.session_reward_p).toFixed(1)}p</span>` : ''}</span>` : '-'}</td>
      <td>${Number(r.free_electricity) > 0.5 ? `<span title="Free electricity window, every kWh imported this slot costs nothing, so the plan prices import at 0p here." style="color:#A5C48F">Free</span>` : Number(r.power_up_session) > 0.5 ? `<span title="Octopus Power Up (Free Electricity), credits consuming MORE than a predicted baseline this window (based on YOUR OWN historic usage for this half-hour), at your own unit rate. Baseline ~${Number(r.session_baseline_kwh).toFixed(2)}kWh vs ${Number(r.grid_kwh).toFixed(2)}kWh actually imported, credit is proportional to the excess above that. Separate from export: this rewards using extra power (e.g. charging harder), not selling it." style="color:#A5C48F">Power Up${Number(r.session_reward_p).toFixed(1) !== '0.0' ? `<br><span class="num" style="font-size:12px">+${Number(r.session_reward_p).toFixed(1)}p</span>` : ''}</span>` : '-'}</td>
      <td>${socMiniBar(r.soc_pct)}</td>
      <td style="color:${Number(r.cost_delta_p) <= 0 ? 'var(--green)' : 'var(--amber)'}">${Number(r.cost_delta_p) > 0 ? '+' : ''}${Number(r.cost_delta_p).toFixed(1)}p</td>
      <td>£${Number(r.total_gbp).toFixed(2)}</td>
    </tr>`;
  }).join('');
  return `<table class="gl-plan" data-ph="0,1,13,14">
    <tr><th>Slot</th><th>Import</th><th>Export</th><th>PV kWh</th><th>Load kWh</th><th title="Planned heat pump electricity, part of Load">of which HP</th>
        <th>Grid kWh</th><th>Charge kWh</th><th title="Battery kWh discharged this slot, self-consumption + export combined">Battery kWh</th>
        <th>Action</th>
        <th>EV kWh</th>
        <th title="Rewards importing LESS than a predicted baseline, not exporting more. These are separate decisions; ECO with 0 grid import is already earning the full credit available.">Saving</th>
        <th title="Free: a genuinely free import window (0p for the whole slot). Power Up: Octopus Power Up, credits consuming MORE than a predicted baseline, at your own unit rate; not exporting more, and separate from the export decision.">Free</th>
        <th>SoC</th>
        <th>Grid £</th><th>Total £</th></tr>
    ${trs}
  </table>`;
}
// Groups the flat entities dict (label -> entity_id, from gridlock.py's
// discovered-entity attributes) into the categories the spec asked for
// - plus one catch-all so a discovered entity never silently
// disappears just because it doesn't fit Battery/Inverter/Grid/EV/Weather.
const ENTITY_CATEGORIES = [
  { name: 'Battery', icon: '', labels: ['Battery SoC', 'Battery power', 'Battery temp', 'Battery SoH', 'Discharge cutoff (hardware)'] },
  { name: 'Inverter', icon: '', labels: ['Inverter temp', 'PV power', 'PV energy today'] },
  { name: 'Grid', icon: '', labels: ['Grid power', 'Import rate', 'Export rate', 'Daily import cost', 'Daily export value', 'Daily standing charge'] },
  { name: 'EV', icon: '', labels: ['EV charging', 'EV power'], prefix: 'Vehicle: ' },
  { name: 'Weather and alerts', icon: '', labels: ['Storm Watch', 'Rota Watch', 'SSEN postcode'] },
  { name: 'Tariff and home', icon: '', labels: ['Supplier', 'IOG dispatch', 'Saving sessions', 'EDF Power Perks events', 'EDF Power Perks registered', 'EDF Flextras registered', 'EDF Sunday Saver', 'Load power'] },
];
function renderEntityCards(entities, weather) {
  entities = entities || {};
  const cards = ENTITY_CATEGORIES.map(cat => {
    const rows = cat.labels
      .filter(l => l in entities)
      .concat(cat.prefix ? Object.keys(entities).filter(l => l.startsWith(cat.prefix)) : [])
      .map(l => {
        const eid = entities[l];
        return `<div class="gl-ent-row">
          <span class="gl-ent-dot" style="background:${eid ? 'var(--green)' : 'var(--red)'}"></span>
          <span class="gl-ent-label">${esc(l)}</span>
          <span class="gl-ent-id num">${eid ? esc(eid) : 'not found'}</span>
        </div>`;
      }).join('');
    const weatherRow = (cat.name === 'Weather & Alerts')
      ? `<div class="gl-ent-row">
          <span class="gl-ent-dot" style="background:${weather ? 'var(--green)' : 'var(--red)'}"></span>
          <span class="gl-ent-label">Weather</span>
          <span class="gl-ent-id num">${weather ? esc(weather.entity_id) : 'not found, no weather.* entity in HA'}</span>
        </div>` : '';
    return `<div class="gl-ent-card">
      <div class="gl-ent-card-h">${esc(cat.name)}</div>
      ${rows}${weatherRow}
    </div>`;
  });
  return `<div class="gl-ent-cards">${cards.join('')}</div>`;
}
// Substring-matched, case-insensitive -- these are generic UK tariff
// *types* (not Octopus-specific), shown as a hover tooltip next to a
// row's name so "what is E7" doesn't need a web search. Falls back to
// no tooltip for a name that matches nothing here rather than guessing.
const TARIFF_TYPE_INFO = [
  ['intelligent octopus go', 'Smart EV tariff: cheap overnight rate, but the actual dispatch window shifts night to night based on grid conditions. Approximated here as a fixed 23:30-05:30 window, so a small gap from "Current (live rates)" is expected, not a bug.'],
  ['octopus go', 'EV tariff: a fixed cheap overnight window every night (no smart shifting).'],
  ['agile', 'Real half-hourly wholesale-linked rates, no fixed daily pattern, so this row uses actually-published live rates rather than an approximation.'],
  ['cosy', 'Cheap rates timed around typical heat-pump usage (morning/afternoon/evening), not just overnight.'],
  ['flexible', "Octopus's standard single-rate tariff, no time-of-use discount at all."],
  ['goelectric', "EDF's EV tariff: a fixed cheap overnight window."],
  ['next drive', "E.ON's EV tariff: a fixed cheap overnight window."],
  ['e7', 'Economy 7, a legacy tariff *type* offered by many suppliers (not Octopus-specific): a fixed ~7-hour cheap overnight window on a special two-rate meter, standard rate the rest of the day.'],
  ['economy 7', 'A legacy tariff type offered by many suppliers: a fixed ~7-hour cheap overnight window on a special two-rate meter, standard rate the rest of the day.'],
];
function tariffTypeInfo(name) {
  const key = String(name).toLowerCase();
  const hit = TARIFF_TYPE_INFO.find(([k]) => key.includes(k));
  return hit ? hit[1] : null;
}
function renderTariffCompare(results, activeTariffName) {
  if (!results || !results.length) {
    return '<div style="color:var(--dim)">Waiting for first comparison run.</div>';
  }
  // Ranked by £/day, not the raw total shown per row -- some rows (e.g.
  // Octopus Agile) only cover whatever prefix of the horizon has
  // published rates so far, often far short of the other rows' full
  // horizon. Sorting on the raw total would let a row "win" purely for
  // covering fewer hours, independent of whether its rate is actually
  // any cheaper -- ranking on a common £/day basis is the only fair
  // comparison across rows with different covered windows.
  const perDay = r => Number(r.cost_per_day != null ? r.cost_per_day : r.cost);
  const sorted = [...results].sort((a, b) => perDay(a) - perDay(b));
  const bestPerDay = perDay(sorted[0]);
  // Bar length = how much MORE this would cost you than your best/
  // current option per day -- not the raw cost's own magnitude, which
  // made a big negative (great, a credit) draw the same size bar as a
  // big positive (bad, a real cost) and put barely-worse options right
  // next to the winner at wildly different bar lengths. This way length
  // and the number always move together.
  const maxExtra = Math.max(...sorted.map(r => perDay(r) - bestPerDay), 0.01);
  const rows = sorted.map(r => {
    const cost = Number(r.cost);
    const extra = perDay(r) - bestPerDay;
    const pct = Math.max(2, (extra / maxExtra) * 100);
    const isBest = Math.abs(extra) < 0.005;
    const isActive = r.name === activeTariffName;
    const info = tariffTypeInfo(r.name);
    const perDayLine = r.cost_per_day != null
      ? `<span class="gl-tariff-per-day">£${Number(r.cost_per_day).toFixed(2)}/day</span>` : '';
    const valueLabel = cost < 0
      ? `<span style="color:var(--green)">£${Math.abs(cost).toFixed(2)} credit</span>`
      : `<span style="color:var(--amber)">£${cost.toFixed(2)} cost</span>`;
    const rateParts = [];
    if (r.import_desc) rateParts.push(r.import_desc);
    if (r.export_p != null) rateParts.push(`${r.export_p}p export`);
    rateParts.push(r.standing_p != null ? `${r.standing_p}p/day standing${r.standing_assumed ? ' (assumed same as yours)' : ''}` : 'standing not configured');
    return `<div class="gl-tariff-row${isBest ? ' is-best' : ''}${isActive ? ' is-active' : ''}">
      <div class="gl-name-col">
        <span class="gl-name">${esc(r.name)}${r.is_live === false ? ' <span style="color:var(--dim);font-weight:400;font-size:12px">(est.)</span>' : ''}${isBest ? ' <span style="color:var(--green);font-weight:400">(best)</span>' : ''}${info ? ` <span style="color:var(--dim);cursor:help" title="${esc(info)}">ⓘ</span>` : ''}</span>
        <span class="gl-tariff-rates">${esc(rateParts.join(' · '))}</span>
      </div>
      <div class="gl-tariff-track"><div class="gl-tariff-fill" style="width:${pct.toFixed(0)}%"></div></div>
      <div class="gl-tariff-value-col num">${valueLabel}${perDayLine}</div>
    </div>`;
  }).join('');
  return `
    <div style="color:var(--dim);font-size:12px;margin-bottom:10px">Lower is better. <span style="color:var(--green)">Credit</span> means you'd end the period in profit; <span style="color:var(--amber)">cost</span> means it's a net expense. Bar length shows how much extra each option would cost you compared with your best one, not its own raw size.</div>
    <div class="gl-tariff-list">${rows}</div>`;
}
function renderTariffBacktest(totals, dayCounts) {
  const names = Object.keys(totals || {});
  if (!names.length) {
    return '<div style="color:var(--dim)">No real usage data yet, this builds up one real day at a time.</div>';
  }
  const rows = names.map(name => ({ name, cost: Number(totals[name]), days: Number(dayCounts[name]) || 1 }));
  rows.sort((a, b) => (a.cost / a.days) - (b.cost / b.days));
  const bestPerDay = rows[0].cost / rows[0].days;
  const maxExtra = Math.max(...rows.map(r => (r.cost / r.days) - bestPerDay), 0.01);
  const html = rows.map(r => {
    const perDay = r.cost / r.days;
    const extra = perDay - bestPerDay;
    const pct = Math.max(2, (extra / maxExtra) * 100);
    const isBest = Math.abs(extra) < 0.005;
    const valueLabel = r.cost < 0
      ? `<span style="color:var(--green)">£${Math.abs(r.cost).toFixed(2)} credit</span>`
      : `<span style="color:var(--amber)">£${r.cost.toFixed(2)} cost</span>`;
    return `<div class="gl-tariff-row${isBest ? ' is-best' : ''}">
      <div class="gl-name-col">
        <span class="gl-name">${esc(r.name)}${isBest ? ' <span style="color:var(--green);font-weight:400">(best)</span>' : ''}</span>
        <span class="gl-tariff-rates">${r.days} real day${r.days === 1 ? '' : 's'}</span>
      </div>
      <div class="gl-tariff-track"><div class="gl-tariff-fill" style="width:${pct.toFixed(0)}%"></div></div>
      <div class="gl-tariff-value-col num">${valueLabel}<span class="gl-tariff-per-day">£${perDay.toFixed(2)}/day</span></div>
    </div>`;
  }).join('');
  return `<div class="gl-tariff-list">${html}</div>`;
}
function fmtTs(iso) {
  try {
    return new Date(iso).toLocaleString(undefined, {
      weekday: 'short', hour: '2-digit', minute: '2-digit' });
  } catch (e) { return iso; }
}
function fmtDate(iso) {
  try {
    return new Date(iso).toLocaleString(undefined, {
      day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' });
  } catch (e) { return iso; }
}
function fmtTime(iso) {
  try {
    return new Date(iso).toLocaleString(undefined, { hour: '2-digit', minute: '2-digit' });
  } catch (e) { return iso; }
}
function fmtShortDate(dateStr) {
  // dateStr: "YYYY-MM-DD" (daily_cost_history's own date key) -> "4 Aug".
  // Parsed as local, not UTC-shifted-then-relocalized like fmtDate does
  // for full ISO timestamps - a bare date has no time/zone component to
  // shift in the first place.
  try {
    const [y, m, d] = dateStr.split('-').map(Number);
    return new Date(y, m - 1, d).toLocaleDateString(undefined, { day: 'numeric', month: 'short' });
  } catch (e) { return dateStr; }
}
function renderLog(entries) {
  if (!entries || !entries.length) {
    return '<div style="color:var(--dim)">No decisions logged yet, entries appear here as the plan changes.</div>';
  }
  // The reason text itself already carries the guardrail's own words
  // (e.g. "(battery at floor - bypass mode)", "Engine error, running
  // self-consumption: ...") - the icon/prefix here just makes a bypass or
  // fault entry impossible to scroll past without noticing, it isn't
  // inventing new explanatory text gridlock.py didn't already log.
  const rows = entries.map(e => {
    const warn = isBypass(e.state) || isBypass(e.reason) || /fault|error/i.test(e.state);
    return `
    <div class="gl-log-row${warn ? ' is-warn' : ''}">
      <span class="gl-log-dot" style="background:${dotColor(e.state)}"></span>
      <span class="gl-log-ts num">${fmtTs(e.ts)}</span>
      <span class="gl-log-state" style="color:${dotColor(e.state)}">${esc(e.state)}</span>
      <span class="gl-log-reason">${esc(e.reason)}</span>
    </div>`;
  }).join('');
  return `<div class="gl-log-list">${rows}</div>`;
}
// The 3 stacked forecast charts (PV vs load, SoC curve, rate step-bars)
// are all built from plan_table's own rows - one source of truth, so
// they're perfectly aligned by construction rather than merged from
// separately-timestamped sensors (which is what this used to do, and
// could drift out of step if the two curves' horizons ever differed).
let triadRows = [];
const VB_W = 900;
function triadX(i, n) { return n > 1 ? (i / (n - 1)) * VB_W : VB_W / 2; }
// Forecast as lanes on one timeline (price, what the battery does, battery
// %, solar against house use), one sentence and the totals above, and the
// power cut watches plus battery health in a single row below.
function fcAction(a) {
  a = String(a || '');
  if (a.includes('Storm')) return { key: 'storm', label: 'Storm hold', bg: 'var(--red)', fg: 'var(--bg)' };
  if (a.includes('Rota')) return { key: 'rota', label: 'Rota hold', bg: 'var(--red)', fg: 'var(--bg)' };
  if (a.includes('Axle')) return { key: 'axle', label: a.includes('Charg') ? 'Axle charge' : 'Axle export', bg: 'var(--green)', fg: 'var(--bg)' };
  if (a.includes('EV')) return { key: 'ev', label: 'Car charging, battery locked', bg: 'var(--line)', fg: 'var(--ink)' };
  if (a.includes('Forced')) return { key: 'forced', label: 'Battery empty, grid', bg: 'var(--red)', fg: 'var(--bg)' };
  if (/bypass/i.test(a)) return { key: 'hold', label: 'Hold, house on grid', bg: 'var(--line)', fg: 'var(--ink)' };
  if (a.includes('CHARGE') || a.includes('Charg')) return { key: 'charge', label: 'Charge', bg: 'var(--cyan)', fg: 'var(--bg)' };
  if (a.includes('EXPORT') || a.includes('Export') || a.includes('Session')) return { key: 'export', label: 'Sell', bg: 'var(--green)', fg: 'var(--bg)' };
  return { key: 'eco', label: 'Use battery', bg: 'var(--amber)', fg: 'var(--bg)' };
}
function renderForecastLanes(d) {
  const rows = planRowObjects(d.plan_table);
  const n = rows.length;
  if (!n) return '<div style="color:var(--dim)">No forecast yet.</div>';
  const num = v => Number(v) || 0;
  const cheapP = Number(d.cheap_rate_p) || 10;
  const hhmm = s => String(s).split(' ').pop();
  const day = s => String(s).split(' ')[0];
  const endOf = i => { const [h, m] = hhmm(rows[i].slot).split(':').map(Number); const t = h * 60 + m + 30; return `${String(Math.floor(t / 60) % 24).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`; };
  const pct = i => `${(i / n * 100).toFixed(3)}%`;
  const n1 = (v, dp = 1) => Number(v).toFixed(dp);
  // Runs of the same thing.
  const runsBy = (keyOf) => {
    const out = [];
    rows.forEach((r, i) => {
      const k = keyOf(r), last = out[out.length - 1];
      if (last && last.k === k) last.e = i; else out.push({ k, s: i, e: i, r });
    });
    return out;
  };
  const actRuns = runsBy(r => fcAction(r.action).label);
  const priceRuns = runsBy(r => num(r.import_p).toFixed(2));
  // Totals.
  const imp = rows.reduce((a, r) => a + Math.max(num(r.grid_kwh), 0), 0);
  const impCheap = rows.filter(r => num(r.import_p) <= cheapP).reduce((a, r) => a + Math.max(num(r.grid_kwh), 0), 0);
  const exp = rows.reduce((a, r) => a + Math.max(-num(r.grid_kwh), 0), 0);
  const pv = rows.reduce((a, r) => a + num(r.pv_kwh), 0);
  const load = rows.reduce((a, r) => a + num(r.load_kwh), 0);
  const cost = num(rows[n - 1].total_gbp);
  const hours = Math.round(n / 2);
  const charges = actRuns.filter(r => r.k === 'Charge');
  const nextCharge = charges[0];
  const cheapPrice = Math.min(...rows.map(r => num(r.import_p)));
  // One sentence.
  const parts = [];
  if (imp > 0.5) parts.push(impCheap >= imp - 0.05 ? `Every kWh bought at ${n1(cheapPrice)}p` : `${Math.round(impCheap / imp * 100)}% of the grid energy at the cheap rate`);
  if (charges.length) parts.push(`charges ${charges.length === 1 ? 'once' : charges.length === 2 ? 'twice' : charges.length + ' times'}${charges.every(c => num(c.r.import_p) <= cheapP) ? ' on the night rate' : ''}`);
  const ecoH = rows.filter(r => fcAction(r.action).key === 'eco').length / 2;
  if (ecoH >= 4) parts.push(`the battery runs the house for ${n1(ecoH, 0)} hours`);
  if (exp > 0.5) parts.push(`sells ${n1(exp)} kWh`);
  parts.push(pv < 5 ? 'little sun' : `${n1(pv)} kWh of sun`);
  const headline = parts.length ? parts[0].replace(/^./, c => c.toUpperCase()) + (parts.length > 1 ? ': ' + parts.slice(1).join(', ') : '') + '.' : '';
  const fig = (lbl, val, color) => `<div class="gw-fig"><div class="lbl">${lbl}</div><div class="val num"${color ? ` style="color:${color}"` : ''}>${val}</div></div>`;
  const figures = `<div class="gw-figs">
    ${fig(`Cost, ${hours} h`, `£${n1(cost, 2)}`, 'var(--amber)')}
    ${fig('Bought from the grid', `${n1(imp)} kWh`)}
    ${imp > 0.5 ? fig('Of that at the cheap rate', `${Math.round(impCheap / imp * 100)}%`, 'var(--cyan)') : ''}
    ${exp > 0.5 ? fig('Sold', `${n1(exp)} kWh`, 'var(--green)') : ''}
    ${fig('Solar', `${n1(pv)} kWh`, 'var(--amber)')}
    ${fig('House use', `${n1(load)} kWh`)}
    ${fig('Next charge', nextCharge ? `${hhmm(nextCharge.r.slot)}, ${n1(nextCharge.r.import_p)}p` : 'none planned', 'var(--cyan)')}
  </div>`;
  // Lanes.
  const dayLines = rows.map((r, i) => i && hhmm(r.slot) === '00:00' ? `<div class="fc-day" style="left:${pct(i)}"></div>` : '').join('');
  const priceRow = priceRuns.map(r => {
    const cheap = num(r.r.import_p) <= cheapP;
    const wide = (r.e - r.s + 1) / n > 0.04;
    return `<div class="gw-price" style="left:${pct(r.s)};width:${pct(r.e - r.s + 1)};background:${cheap ? 'var(--cyan)' : 'var(--amber)'}" title="${esc(n1(r.r.import_p))}p, ${esc(hhmm(r.r.slot))} to ${esc(endOf(r.e))}">${wide ? `<span class="num">${n1(r.r.import_p)}p</span>` : ''}</div>`;
  }).join('');
  const actRow = actRuns.map(r => {
    const a = fcAction(r.r.action);
    const w = (r.e - r.s + 1) / n;
    const when = `${hhmm(r.r.slot)} to ${endOf(r.e)}`;
    return `<div class="gw-block" style="left:${pct(r.s)};width:calc(${pct(r.e - r.s + 1)} - 2px);background:${a.bg};color:${a.fg}" title="${esc(a.label)}, ${esc(day(r.r.slot))} ${esc(when)}">${w > 0.045 ? `<div>${esc(a.label)}</div>` : ''}${w > 0.09 ? `<div class="num">${esc(when)}</div>` : ''}</div>`;
  }).join('');
  const W = 1000, H = 70;
  const path = (vals, vmax) => vals.map((v, i) => `${i ? 'L' : 'M'}${(i / (n - 1) * W).toFixed(1)},${(H - v / vmax * (H - 4)).toFixed(1)}`).join(' ');
  const socVals = rows.map(r => Math.max(0, Math.min(100, num(r.soc_pct))));
  const socP = path(socVals, 100);
  const socSvg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="fc-svg"><path d="${socP} L${W},${H} L0,${H} Z" fill="var(--violet)" fill-opacity="0.22"/><path d="${socP}" fill="none" stroke="var(--violet)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
  const vmax = Math.max(0.5, ...rows.map(r => num(r.load_kwh)), ...rows.map(r => num(r.pv_kwh)));
  const pvP = path(rows.map(r => num(r.pv_kwh)), vmax), ldP = path(rows.map(r => num(r.load_kwh)), vmax);
  const energySvg = `<svg viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" class="fc-svg"><path d="${ldP}" fill="none" stroke="var(--dim)" stroke-width="1.2" stroke-dasharray="3 3" vector-effect="non-scaling-stroke"/><path d="${pvP} L${W},${H} L0,${H} Z" fill="var(--amber)" fill-opacity="0.22"/><path d="${pvP}" fill="none" stroke="var(--amber)" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
  const ticks = rows.map((r, i) => {
    const t = hhmm(r.slot);
    if (!/^(00|04|08|12|16|20):00$/.test(t) || i < 2) return '';
    const x = i / n * 100;
    return `<span style="left:${x.toFixed(2)}%;${x > 96 ? 'transform:translateX(-100%)' : 'transform:translateX(-50%)'}">${esc(t === '00:00' ? day(r.slot) : t)}</span>`;
  }).join('');
  const socNow = Math.round(socVals[0]);
  return `
    <div class="gw-sched">
      <div class="gw-head">${esc(headline)}</div>
      ${figures}
      <div class="gw-grid">
        <div class="lbl">Price</div><div class="gw-track gw-track-price">${priceRow}</div>
        <div class="gw-row-l">Battery plan</div><div class="gw-track">${actRow}</div>
        <div><div class="gw-row-l">Battery</div><div class="lbl">${socNow}% now</div></div><div class="gw-track fc-chart">${dayLines}${socSvg}</div>
        <div><div class="gw-row-l">Solar and house</div><div class="lbl">solar filled, house dashed</div></div><div class="gw-track fc-chart">${dayLines}${energySvg}</div>
        <div></div><div class="num gw-ticks gw-ticks-abs">${ticks}</div>
      </div>
    </div>`;
}
function renderForecastWatch(d) {
  const cell = (lbl, val, color, sub) => `<div class="gw-fig"><div class="lbl">${lbl}</div><div class="val" style="font-size:16px${color ? ';color:' + color : ''}">${val}</div>${sub ? `<div class="lbl">${sub}</div>` : ''}</div>`;
  const stormOn = d.storm_state === 'Active';
  const rotaOn = d.rota_state === 'Active';
  const r = d.rota || {};
  const ssen = d.ssen_postcode
    ? cell('SSEN, nearby', `${esc(String(d.ssen_count))} fault${Number(d.ssen_count) === 1 ? '' : 's'}, ${esc(String(d.ssen_planned))} planned`, Number(d.ssen_count) || Number(d.ssen_planned) ? 'var(--amber)' : '', d.ssen_severe ? 'severe weather flagged' : '')
    : cell('SSEN', 'No postcode set', 'var(--dim)', 'set ssen_postcode in apps.yaml');
  const tcol = (v, a, b) => v === null || v === undefined ? 'var(--dim)' : v >= b ? 'var(--red)' : v >= a ? 'var(--amber)' : '';
  const soh = d.battery_soh;
  const health = cell('Battery health', soh === null || soh === undefined ? 'not found' : `<span class="num">${n1h(soh)}%</span>`,
    soh === null || soh === undefined ? 'var(--dim)' : soh >= 90 ? 'var(--green)' : soh >= 80 ? 'var(--amber)' : 'var(--red)',
    `cells <span style="color:${tcol(d.battery_temp, 40, 55)}">${d.battery_temp == null ? '-' : n1h(d.battery_temp)} °C</span>, inverter <span style="color:${tcol(d.inverter_temp, 60, 75)}">${d.inverter_temp == null ? '-' : n1h(d.inverter_temp)} °C</span>${d.thermal_derate != null && Number(d.thermal_derate) < 1 ? `, <span style="color:var(--amber)">rate cut to ${Math.round(Number(d.thermal_derate) * 100)}% for heat</span>` : ''}`);
  return `
    <div class="gw-figs fc-watch">
      ${cell('Storm Watch', stormOn ? 'Active' : 'Clear', stormOn ? 'var(--red)' : 'var(--green)', esc(stormOn ? d.storm_reason : (d.ssen_postcode ? `no planned work at ${d.ssen_postcode}` : d.storm_reason || '')))}
      ${cell(`Rota Watch${r.block ? `, block ${esc(r.block)}` : ''}`, rotaOn ? 'Active' : 'Clear', rotaOn ? 'var(--red)' : 'var(--green)', r.battery_hours != null ? `battery would cover about ${Math.round(Number(r.battery_hours))} h` : '')}
      ${ssen}
      ${cell('Grid carbon now', d.carbon_now == null ? '-' : `<span class="num">${Math.round(d.carbon_now)} g</span>, ${esc(d.carbon_index || '')}`, '')}
      ${health}
    </div>
    ${rotaOn ? `<div style="margin-top:14px">${renderRota(d)}</div>` : ''}`;
}
function n1h(v) { return Number(v).toFixed(1); }
function renderForecastTriad(table) {
  triadRows = planRowObjects(table);
  const n = triadRows.length;
  if (!n) return '<div style="color:var(--dim)">No forecast data yet.</div>';
  const H = 150;

  // PV/load (kWh, left scale) and battery SoC (%, right scale) merged
  // into one chart -- they're the same "what's my energy actually
  // doing right now" story, and a shared time axis makes the
  // relationship between them (SoC climbing exactly as PV outstrips
  // load, say) visible at a glance instead of split across two
  // separately-scaled panels. Real min/max shown as a plain HTML
  // caption, not <text> inside the SVG -- this SVG uses
  // preserveAspectRatio="none" (deliberately non-uniform stretch to
  // fill the container), which would squash or stretch actual text
  // glyphs unevenly.
  const maxE = Math.max(...triadRows.map(r => Math.max(Number(r.pv_kwh), Number(r.load_kwh))), 0.1);
  const yE = v => H - 6 - (Math.min(v, maxE) / maxE) * (H - 16);
  const yS = pct => H - 6 - (Math.min(100, Math.max(0, pct)) / 100) * (H - 16);
  const pvPts = triadRows.map((r, i) => `${triadX(i, n).toFixed(1)},${yE(Number(r.pv_kwh)).toFixed(1)}`).join(' ');
  const loadPts = triadRows.map((r, i) => `${triadX(i, n).toFixed(1)},${yE(Number(r.load_kwh)).toFixed(1)}`).join(' ');
  const hasHp = triadRows.some(r => Number(r.heatpump_kwh) > 0.0005);
  const hpPts = triadRows.map((r, i) => `${triadX(i, n).toFixed(1)},${yE(Number(r.heatpump_kwh) || 0).toFixed(1)}`).join(' ');
  const hpArea = `M0,${H} L${hpPts} L${VB_W},${H} Z`;
  const socPts = triadRows.map((r, i) => `${triadX(i, n).toFixed(1)},${yS(Number(r.soc_pct)).toFixed(1)}`).join(' ');
  const pvArea = `M0,${H} L${pvPts} L${VB_W},${H} Z`;
  const chart1 = `
    <svg class="gl-triad-chart" viewBox="0 0 ${VB_W} ${H}" preserveAspectRatio="none"
         onmousemove="triadHover(event,this)" onmouseleave="triadLeave()">
      <path d="${pvArea}" fill="var(--amber)" opacity="0.25" />
      ${hasHp ? `<path d="${hpArea}" fill="var(--green)" opacity="0.28" /><polyline points="${hpPts}" fill="none" stroke="var(--green)" stroke-width="1.5" />` : ''}
      <polyline points="${pvPts}" fill="none" stroke="var(--amber)" stroke-width="2" />
      <polyline points="${loadPts}" fill="none" stroke="var(--violet)" stroke-width="2" stroke-dasharray="4,3" />
      <polyline points="${socPts}" fill="none" stroke="var(--cyan)" stroke-width="2.5" />
      <line class="gl-triad-guide" data-g="1" x1="0" y1="0" x2="0" y2="${H}" />
    </svg>`;

  // Import/export rate, step-bars either side of a shared midline
  const maxP = Math.max(...triadRows.map(r => Math.max(Number(r.import_p), Number(r.export_p))), 1);
  const bw = VB_W / n;
  const rateH = 90;
  const rateBars = triadRows.map((r, i) => {
    const impH = (Number(r.import_p) / maxP) * (rateH / 2 - 4);
    const expH = (Number(r.export_p) / maxP) * (rateH / 2 - 4);
    const x = i * bw;
    return `<rect x="${x.toFixed(1)}" y="${(rateH / 2 - impH).toFixed(1)}" width="${Math.max(0.5, bw - 1).toFixed(1)}" height="${impH.toFixed(1)}" fill="var(--amber)" opacity="0.7" />`
      + `<rect x="${x.toFixed(1)}" y="${(rateH / 2).toFixed(1)}" width="${Math.max(0.5, bw - 1).toFixed(1)}" height="${expH.toFixed(1)}" fill="var(--cyan)" opacity="0.7" />`;
  }).join('');
  const chart3 = `
    <svg class="gl-triad-chart" viewBox="0 0 ${VB_W} ${rateH}" preserveAspectRatio="none"
         onmousemove="triadHover(event,this)" onmouseleave="triadLeave()">
      <line x1="0" y1="${rateH / 2}" x2="${VB_W}" y2="${rateH / 2}" stroke="var(--line)" stroke-width="1" />
      ${rateBars}
      <line class="gl-triad-guide" data-g="1" x1="0" y1="0" x2="0" y2="${rateH}" />
    </svg>`;

  // triadRows[i].slot is already formatted ("Mon 14:30", plan_table's
  // own first column) -- not a raw ISO timestamp, so used directly
  // rather than run through a date parser that would silently produce
  // "Invalid Date" on it.
  const everyN = Math.max(1, Math.ceil(n / 12));
  const timeAxis = barAxisLabels(n, everyN, i => triadRows[i].slot);

  return `<div class="gl-triad">
    <div class="gl-triad-tooltip" id="gl-triad-tooltip"></div>
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px">
      <div class="gl-combo-legend" style="margin-bottom:4px">
        <span><span class="gl-legend-dot" style="background:var(--amber)"></span>Solar PV (kWh)</span>
        <span><span class="gl-legend-dot" style="background:var(--violet)"></span>Home load (kWh)</span>
        ${hasHp ? '<span><span class="gl-legend-dot" style="background:var(--green)"></span>of which heat pump, as GridWarm plans it (kWh)</span>' : ''}
        <span><span class="gl-legend-dot" style="background:var(--cyan)"></span>Battery SoC (%)</span>
      </div>
      <span style="color:var(--dim);font-size:12px">kWh: 0-${maxE.toFixed(1)} · SoC: 0-100%</span>
    </div>
    ${chart1}
    <div style="display:flex;justify-content:space-between;align-items:baseline;flex-wrap:wrap;gap:8px;margin-top:8px">
      <div class="gl-combo-legend">
        <span><span class="gl-legend-dot" style="background:var(--amber)"></span>Import rate (p)</span>
        <span><span class="gl-legend-dot" style="background:var(--cyan)"></span>Export rate (p)</span>
      </div>
      <span style="color:var(--dim);font-size:12px">±${maxP.toFixed(1)}p from a £0 midline</span>
    </div>
    ${chart3}
    ${timeAxis}
  </div>`;
}
function triadHover(evt, svgEl) {
  const n = triadRows.length;
  if (!n) return;
  const rect = svgEl.getBoundingClientRect();
  const frac = Math.min(1, Math.max(0, (evt.clientX - rect.left) / rect.width));
  const idx = Math.min(n - 1, Math.floor(frac * n));
  const row = triadRows[idx];
  if (!row) return;
  const vbX = triadX(idx, n);
  document.querySelectorAll('.gl-triad-guide').forEach(g => {
    g.setAttribute('x1', vbX.toFixed(1));
    g.setAttribute('x2', vbX.toFixed(1));
    g.style.opacity = 1;
  });
  const tt = document.getElementById('gl-triad-tooltip');
  if (!tt) return;
  tt.style.display = 'block';
  tt.style.left = `${(frac * 100).toFixed(1)}%`;
  tt.innerHTML = `<b>${esc(row.slot)}</b><br>
    PV ${Number(row.pv_kwh).toFixed(2)}kWh · Load ${Number(row.load_kwh).toFixed(2)}kWh${Number(row.heatpump_kwh) > 0.0005 ? ` (heat pump ${Number(row.heatpump_kwh).toFixed(2)})` : ''}<br>
    SoC ${Number(row.soc_pct).toFixed(0)}%<br>
    Import ${Number(row.import_p).toFixed(1)}p · Export ${Number(row.export_p).toFixed(1)}p<br>
    ${actionPill(row.action)}`;
}
function triadLeave() {
  document.querySelectorAll('.gl-triad-guide').forEach(g => { g.style.opacity = 0; });
  const tt = document.getElementById('gl-triad-tooltip');
  if (tt) tt.style.display = 'none';
}
const GRIDWARM_COLORS = ['var(--cyan)', 'var(--amber)', 'var(--violet)', 'var(--green)', 'var(--red)'];
function renderGridwarmControlCell(control) {
  if (!control) return '<span style="color:var(--dim)">-</span>';
  if (control.paused) {
    return `<span class="gl-pill gl-pill-eco">⏸️ Paused</span>
      <button class="gl-btn-sm" onclick="setGridwarmPause('${control.pause_helper}', false)">Resume</button>`;
  }
  const pauseBtn = `<button class="gl-btn-sm" onclick="setGridwarmPause('${control.pause_helper}', true)">Pause</button>`;
  if (control.blocked && control.blocked.length) {
    // A precondition on the device itself isn't met -- nothing is being
    // written, because the device would ignore it anyway (see
    // control_requires in DOCS.md).
    const fixes = (control.blocked_items || []).map(b =>
      `<button class="gl-btn-sm" title="${esc(b.entity)} is ${esc(String(b.actual))}, set it to ${esc(b.state)}" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} → ${esc(b.state)}</button>`).join(' ');
    return `<span class="gl-pill gl-pill-bypass" style="cursor:help" title="Not commanding, the device would ignore it until this is fixed:&#10;${esc(control.blocked.join('\n'))}">Blocked</span> ${fixes} ${pauseBtn}`;
  }
  const statePill = control.commanded === null || control.commanded === undefined
    ? '<span style="color:var(--dim)">-</span>'
    : control.commanded
      ? '<span class="gl-pill gl-pill-charge">Heating</span>'
      : '<span class="gl-pill gl-pill-eco">Off</span>';
  const rejected = control.rejected
    ? ` <span class="gl-pill gl-pill-storm" style="cursor:help" title="The device reverted GridWarm's last command (${control.commanded ? 'on' : 'off'}), it is being re-sent each tick, but something on the unit itself is overriding its switch. On a Midea-style controller check the room-thermostat and weather-compensation settings (see DOCS.md).">Reverted</span>`
    : '';
  const flow = control.flow_entity && control.flow_setpoint !== null && control.flow_setpoint !== undefined
    ? ` <span style="color:var(--dim);font-size:12px">flow ${Number(control.flow_setpoint).toFixed(0)}°C</span>` : '';
  return `${statePill}${rejected}${flow} ${pauseBtn}`;
}
function renderThermalZoneTable(zones) {
  const anyControlled = zones.some(z => z.control);
  const anyShowers = zones.some(z => z.showers_available != null);
  const rows = zones.map(z => `
    <tr>
      <td><span class="gl-legend-dot" style="background:${z._color}"></span>${esc(z.name)}${z.heating_on ? ' (heating)' : ''}${z.learned_heat_loss_degrees != null ? ` <span style="color:var(--dim);cursor:help" title="Learned from ${z.thermal_learning_observations || 0} real cooling-period observation${z.thermal_learning_observations === 1 ? '' : 's'}:&#10;heat_loss_degrees ${Number(z.learned_heat_loss_degrees).toFixed(4)} (started ${Number(z.config_heat_loss_degrees).toFixed(4)})&#10;heat_loss_watts ${Number(z.learned_heat_loss_watts).toFixed(1)} (started ${Number(z.config_heat_loss_watts).toFixed(1)})&#10;Refines gradually, a single observation can't swing it. Needs 8+ observations spanning a real spread of conditions before both figures are fitted independently; below that, only heat_loss_degrees refines.">(learned)</span>` : ''} <span style="color:var(--dim);cursor:pointer" title="Rename zone" onclick="renameZoneFromEl(this)" data-real-name="${encodeURIComponent(z.real_name)}" data-display-name="${encodeURIComponent(z.name)}">Edit</span></td>
      <td class="num">${z.current_temp === null || z.current_temp === undefined ? '<span style="color:var(--amber)" title="No usable reading from the room temperature entity, a controlled zone is held ON until one comes back">no reading</span>' : `${Number(z.current_temp).toFixed(1)}°C`}</td>
      <td class="num">${z.target_temp === null || z.target_temp === undefined ? '-' : `${Number(z.target_temp).toFixed(1)}°C`}${z.target_editable ? ` <span style="color:var(--dim);cursor:pointer" title="Set target temperature" onclick="setZoneTarget(${Number(z.target_temp)})">Edit</span>` : ''}</td>
      <td class="num">${Number((z.cop_breakdown || {}).week || z.cop).toFixed(2)}${(z.cop_breakdown || {}).week ? ' <span style="color:var(--dim);font-size:12px">week</span>' : ' <span style="color:var(--dim);font-size:12px">lifetime</span>'}</td>
      <td class="num">£${Number(z.predicted_cost_today).toFixed(2)}</td>
      <td class="num" style="color:var(--dim)">£${Number(z.predicted_cost_today_baseline).toFixed(2)} fixed</td>
      ${anyShowers ? `<td class="num">${z.showers_available != null ? `<span title="${Number(z.usable_hot_water_litres).toFixed(0)}L usable at your configured shower temperature">${Number(z.showers_available).toFixed(1)} showers</span>` : '-'}</td>` : ''}
      ${anyControlled ? `<td>${renderGridwarmControlCell(z.control)}</td>` : ''}
    </tr>`).join('');
  return `<div style="overflow-x:auto"><table class="gridlock-plan">
    <tr><th>Zone</th><th>Now</th><th>Target</th><th>COP</th><th>Plan cost today</th><th>Fixed-target cost</th>${anyShowers ? '<th>Hot water</th>' : ''}${anyControlled ? '<th>Control</th>' : ''}</tr>
    ${rows}
  </table></div>`;
}
function renderThermalCombinedChart(zones) {
  if (!zones.length) return '';
  const n = zones[0].forecast_data.length;
  const H = 140;
  const allTemps = zones.flatMap(z => z.forecast_data.map(p => p.internal_temp))
    .concat(zones[0].forecast_data.map(p => p.external_temp));
  const lo = Math.min(...allTemps) - 1, hi = Math.max(...allTemps) + 1;
  const y = v => H - 6 - ((v - lo) / ((hi - lo) || 1)) * (H - 16);
  // Anticipation shading -- all zones share roughly the same weather
  // forecast, so any one zone's own action sequence marks the bands for
  // all of them. Two directions, two colors: easing off ahead of a
  // forecast warm-up vs adding a little heat ahead of a forecast cold
  // snap.
  const bandsFor = (matchAction, color) => {
    const bands = [];
    let start = null;
    zones[0].forecast_data.forEach((p, i) => {
      const match = p.action === matchAction;
      if (match && start === null) start = i;
      if (!match && start !== null) { bands.push([start, i]); start = null; }
    });
    if (start !== null) bands.push([start, n]);
    return bands.map(([s, e]) =>
      `<rect x="${triadX(s, n).toFixed(1)}" y="0" width="${(triadX(e, n) - triadX(s, n)).toFixed(1)}" height="${H}" fill="${color}" opacity="0.08" />`
    ).join('');
  };
  const bandRects = bandsFor('Easing (warm-up)', 'var(--cyan)') + bandsFor('Ahead of cold', 'var(--amber)');
  const extLine = zones[0].forecast_data.map((p, i) => `${triadX(i, n).toFixed(1)},${y(p.external_temp).toFixed(1)}`).join(' ');
  const zoneLines = zones.map(z => {
    const pts = z.forecast_data.map((p, j) => `${triadX(j, n).toFixed(1)},${y(p.internal_temp).toFixed(1)}`).join(' ');
    return `<polyline points="${pts}" fill="none" stroke="${z._color}" stroke-width="2" />`;
  }).join('');
  const legend = zones.map(z =>
    `<span><span class="gl-legend-dot" style="background:${z._color}"></span>${esc(z.name)}</span>`).join('');
  return `
    <div class="gl-combo-legend" style="margin-bottom:4px">
      ${legend}
      <span><span class="gl-legend-dot" style="background:var(--dim)"></span>External</span>
      <span><span class="gl-legend-dot" style="background:var(--cyan);opacity:.4"></span>Easing (warm-up ahead)</span>
      <span><span class="gl-legend-dot" style="background:var(--amber);opacity:.4"></span>Ahead of cold snap</span>
    </div>
    <svg class="gl-triad-chart" viewBox="0 0 ${VB_W} ${H}" preserveAspectRatio="none">
      ${bandRects}
      <polyline points="${extLine}" fill="none" stroke="var(--dim)" stroke-width="1.5" stroke-dasharray="4,3" />
      ${zoneLines}
    </svg>`;
}
function renderHotWaterDraws(h) {
  // Each hot water draw (shower, bath) the tank sensor saw: how far the
  // reading fell and over how long, against the household's typical draw.
  if (!h || !h.kept) return '';
  const typical = h.typical_drop_c;
  const rows = (h.draws || []).map(r => {
    const big = r.showers >= 2;
    const when = new Date(r.start * 1000).toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' });
    return `<tr><td style="padding:3px 10px 3px 0">${esc(when)}</td>
      <td style="padding:3px 10px 3px 0;${big ? 'color:var(--amber);font-weight:600' : ''}">${r.drop_c}°C</td>
      <td style="padding:3px 10px 3px 0">${r.minutes} min</td>
      <td style="padding:3px 10px 3px 0">${r.showers >= 2 ? `probably ${r.showers} showers` : '1 shower'}</td>
      <td style="padding:3px 10px 3px 0;color:var(--dim)">${r.from_c} to ${r.to_c}°C</td></tr>`;
  }).join('');
  return `<div class="gl-sh-section">
    <div class="gl-sh-title">Hot water draws</div>
    <div class="gl-sub" style="margin:0 0 8px">Showers and baths, from how fast the tank reading falls. A bigger, longer drop is more hot water; one about twice the usual size is probably two showers back to back. One shower here: about ${typical}°C${h.learnt ? ` (from the last ${h.kept_days} days, ${h.kept} draws)` : ' (a starting guess until 5 draws are seen)'}. ${h.count_since_heated} shower${h.count_since_heated === 1 ? '' : 's'} since the tank was last heated.</div>
    ${rows ? `<table style="width:100%;font-size:12px;border-collapse:collapse"><tr style="color:var(--dim)"><td>Started</td><td>Drop</td><td>Took</td><td>Was</td><td>Reading</td></tr>${rows}</table>` : '<div class="gl-sub">None in the last 2 days.</div>'}
  </div>`;
}

function renderThermalZones(zones) {
  if (!zones || !zones.length) {
    return '<div style="color:var(--dim)">No zones shown, tick "Show this zone" in the space heating settings below, or add a <code>gridwarm</code> block to apps.yaml for extra zones (a hot water tank, say, see DOCS.md).</div>';
  }
  // Group by temperature range, not an explicit "kind" config -- a hot
  // water tank (40-65C) plotted on the same axis as rooms (15-25C) would
  // flatten the room lines to an unreadable sliver, so it gets its own
  // chart instead. No real room reaches 35C, so that's a safe split point.
  const colored = zones.map((z, i) => ({ ...z, _color: GRIDWARM_COLORS[i % GRIDWARM_COLORS.length] }));
  const isHighTemp = z => Math.max(z.current_temp, ...z.forecast_data.map(p => p.internal_temp)) > 35;
  // A zone with its own plan chart above (flow-controlled house, scheduled
  // hot water) doesn't need the plain simulation plotted again; a "no
  // reading" zone has nothing to plot.
  const charted = colored.filter(z => (z.forecast_data || []).length && !z.flow && !z.dhw);
  const rooms = charted.filter(z => !isHighTemp(z));
  const tanks = charted.filter(isHighTemp);
  return `
    ${renderThermalZoneTable(colored)}
    ${rooms.length ? `<div style="margin-top:14px"><div class="lbl" style="margin-bottom:6px">Rooms</div>${renderThermalCombinedChart(rooms)}</div>` : ''}
    ${tanks.length ? `<div style="margin-top:14px"><div class="lbl" style="margin-bottom:6px">Hot water</div>${renderThermalCombinedChart(tanks)}</div>` : ''}
    <div style="color:var(--dim);font-size:12px;margin-top:10px">${zones.some(z => z.control)
      ? 'Zones with a Control column are commanded by GridWarm while the mode above is Active (and not paused); every other zone is a recommended schedule only.'
      : 'Recommended schedule only, not applied automatically. Never controls your heating.'}</div>`;
}
function heatpumpStateColor(state) {
  const s = String(state).toLowerCase();
  if (['on', 'heating', 'running', 'true', 'active'].includes(s)) return 'var(--green)';
  if (['off', 'idle', 'standby', 'false'].includes(s)) return 'var(--dim)';
  return 'var(--cyan)';
}
function renderHeatpumpSessionTimeline(name, segs, windowStart, windowEnd) {
  // windowStart/windowEnd shared across every timeline (and the
  // temperature chart above them, if there is one) so they read as one
  // aligned time axis, not each on its own independent window -- the
  // whole point of pairing them is to see "temp dropped, then this
  // turned on" at a glance.
  const parseTs = t => new Date(t).getTime();
  const start = windowStart, now = windowEnd;
  const span = Math.max(now - start, 60000);
  const x = t => ((t - start) / span) * VB_W;
  const rects = segs.map(s => {
    const segStart = parseTs(s.start);
    const segEnd = s.end ? parseTs(s.end) : now;
    const x0 = x(segStart), x1 = Math.max(x(segEnd), x0 + 1);
    return `<rect x="${x0.toFixed(1)}" y="2" width="${(x1 - x0).toFixed(1)}" height="16" fill="${heatpumpStateColor(s.state)}" opacity="0.85"><title>${esc(String(s.state))}: ${esc(fmtDate(s.start))}, ${s.end ? esc(fmtDate(s.end)) : 'now'}</title></rect>`;
  }).join('');
  return `
    <div style="margin-bottom:12px">
      <div style="color:var(--dim);font-size:12px;margin-bottom:4px">${esc(name)}</div>
      <svg class="gl-timeline-chart" viewBox="0 0 ${VB_W} 20" preserveAspectRatio="none">${rects}</svg>
    </div>`;
}
function renderHeatpumpTemperatureChart(temperatureSeries, live, windowStart, windowEnd) {
  const entries = Object.entries(temperatureSeries || {});
  if (!entries.length) return '';
  const parseTs = t => new Date(t).getTime();
  const allVals = entries.flatMap(([, pts]) => pts.map(p => p.value));
  const span = Math.max(windowEnd - windowStart, 60000);
  const vLo = Math.min(...allVals) - 1, vHi = Math.max(...allVals) + 1;
  const H = 130;
  const x = t => ((t - windowStart) / span) * VB_W;
  const y = v => H - 6 - ((v - vLo) / ((vHi - vLo) || 1)) * (H - 16);
  const colored = entries.map(([eid, pts], i) => ({ eid, pts, color: GRIDWARM_COLORS[i % GRIDWARM_COLORS.length] }));
  const lines = colored.map(({ pts, color }) => {
    const points = pts.map(p => `${x(parseTs(p.ts)).toFixed(1)},${y(p.value).toFixed(1)}`).join(' ');
    return `<polyline points="${points}" fill="none" stroke="${color}" stroke-width="2" />`;
  }).join('');
  const legend = colored.map(({ eid, color }) =>
    `<span><span class="gl-legend-dot" style="background:${color}"></span>${esc((live[eid] || {}).name || eid)}</span>`).join('');
  return `
    <div class="gl-combo-legend" style="margin-bottom:4px">${legend}</div>
    <svg class="gl-triad-chart" viewBox="0 0 ${VB_W} ${H}" preserveAspectRatio="none">${lines}</svg>`;
}
let diagShowAll = false;
const DIAG_NOISE = /reserved|slave unit|factory reset|request (serial|software|operation)|parameter setting|function setting|online status|load output (sv|heat 4|solar|mixed|water return)/i;
function renderHeatpumpDiagnostics(diagRaw) {
  if (!diagRaw) return '';
  // A raw Modbus register dump is mostly capability flags and reserved
  // bits -- hide those by default so the card shows what the heat pump
  // actually did, with a toggle for the lot.
  const diag = { ...diagRaw };
  const allLive = diagRaw.live_status || {};
  const noisy = eid => DIAG_NOISE.test((allLive[eid] || {}).name || eid);
  let hiddenCount = 0;
  if (!diagShowAll) {
    diag.live_status = Object.fromEntries(Object.entries(allLive).filter(([eid]) => { const n = noisy(eid); if (n) hiddenCount++; return !n; }));
    diag.sessions = Object.fromEntries(Object.entries(diagRaw.sessions || {}).filter(([eid]) => !noisy(eid)));
  }
  const toggle = `<button class="gl-btn-sm" style="margin-left:8px" onclick="diagShowAll = !diagShowAll; refresh();">${diagShowAll ? 'Hide register noise' : `Show all (${hiddenCount} hidden)`}</button>`;
  const live = diag.live_status || {};
  const liveHtml = Object.values(live).length
    ? `<div class="gl-grid">${Object.values(live).map(v => `
        <div class="gl-tile">
          <div class="lbl">${esc(v.name)}</div>
          <div class="val" style="font-size:16px"><span class="gl-legend-dot" style="background:${heatpumpStateColor(v.state)}"></span>${esc(String(v.state))}${v.unit ? ' ' + esc(v.unit) : ''}</div>
        </div>`).join('')}</div>`
    : '<div style="color:var(--dim)">No data yet, builds up after the first poll.</div>';
  // One shared time window across the temperature chart and every
  // activity timeline below it, so they read as a single aligned axis
  // ("temp dropped, then this turned on") rather than each independently
  // scaled to its own first data point.
  const temperatureSeries = diag.temperature_series || {};
  const sessions = diag.sessions || {};
  const parseTs = t => new Date(t).getTime();
  const windowEnd = Date.now();
  const starts = [
    ...Object.values(temperatureSeries).flatMap(pts => pts.map(p => parseTs(p.ts))),
    ...Object.values(sessions).map(segs => parseTs(segs[0].start)),
  ];
  const windowStart = starts.length ? Math.min(...starts) : windowEnd - 24 * 3600 * 1000;
  const tempChart = renderHeatpumpTemperatureChart(temperatureSeries, live, windowStart, windowEnd);
  const sessionsHtml = Object.keys(sessions).length
    ? Object.entries(sessions).map(([eid, segs]) =>
        renderHeatpumpSessionTimeline((live[eid] || {}).name || eid, segs, windowStart, windowEnd)).join('')
    : '<div style="color:var(--dim)">Nothing changed state in the last 24h.</div>';
  const events = diag.external_events || [];
  const eventsHtml = events.length
    ? events.slice().reverse().map(e => `
        <div class="gl-log-row is-warn">
          <span class="gl-log-dot" style="background:var(--amber)"></span>
          <span class="gl-log-ts num">${esc(fmtTs(e.ts))}</span>
          <span><b style="color:var(--ink)">${esc(e.entity_id)}</b>, ${esc(e.domain)}.${esc(e.service)}${e.value !== null && e.value !== undefined ? ` (value: ${esc(String(e.value))})` : ''}</span>
        </div>`).join('')
    : '<div style="color:var(--dim)">None detected, every watched entity has only ever reported its own state, never been externally commanded.</div>';
  return `
    <details ${diagOpen ? 'open' : ''} ontoggle="diagOpen = this.open">
      <summary style="cursor:pointer;color:var(--ink);font-weight:600;margin-top:14px">All heat pump readings <span class="lbl" style="font-weight:400;margin-left:8px">${Object.keys(allLive).length} values from the controller, for when something looks wrong</span></summary>
      <div style="margin:10px 0">${toggle}</div>
      <div class="gl-sub">Watching ${diag.watched_entities.length} entit${diag.watched_entities.length === 1 ? 'y' : 'ies'}, temperature vs what it was doing, live status, and any external command (a service call from something other than GridLock), so "why did my heat pump just do that" doesn't need a manually-exported log.</div>
      ${tempChart ? `<div class="lbl" style="margin:12px 0 6px">Temperature vs activity (last 24h)</div>${tempChart}` : ''}
      <div class="lbl" style="margin:16px 0 6px">${tempChart ? 'Activity' : "Today's activity (when it turned on/off)"}</div>
      ${sessionsHtml}
      <div class="lbl" style="margin:16px 0 6px">Live status</div>
      ${liveHtml}
      <div class="lbl" style="margin:16px 0 6px">External commands detected</div>
      ${eventsHtml}
    </details>`;
}
let diagOpen = false;
let gwAlertOpen = false;
function gwHasSchedule(d) {
  const z = (d.thermal_zones || []).find(x => x.target_editable && !x.dhw);
  return !!(z && z.flow && z.flow.plan && z.flow.plan.length);
}
// The heat pump in one row of figures, its last 24 hours as three bars
// (compressor, hot water, immersion), and one line when something other
// than GridLock has been changing it. The raw register dump is folded
// away under "All heat pump readings".
function hpFault(d) {
  const live = ((d.heatpump_diagnostics || {}).live_status) || {};
  const v = (re) => { const e = Object.keys(live).find(k => re.test(k)); return e ? String(live[e].state) : null; };
  const code = v(/current_fault_error_code$/);
  if (!code || /^(ok|none|0|unknown|unavailable)$/i.test(code)) return null;
  return { code, text: v(/current_fault_error_code_description$/) || '' };
}
function renderHeatpumpSummary(d) {
  const z = (d.thermal_zones || []).find(x => x.target_editable && !x.dhw);
  if (!z) return '';
  const hp = z.hp || {};
  const diag = d.heatpump_diagnostics || {};
  const live = diag.live_status || {};
  const sessions = diag.sessions || {};
  const find = (re) => Object.keys(live).find(e => re.test(e));
  const val = (re) => { const e = find(re); return e ? String(live[e].state) : null; };
  const n1 = (v, dp = 1) => (v === null || v === undefined || Number.isNaN(Number(v))) ? '-' : Number(v).toFixed(dp);
  // Changes something other than GridLock made, last 7 days.
  const week = Date.now() - 7 * 86400000;
  const ev = (diag.external_events || []).filter(e => new Date(e.ts).getTime() >= week);
  let alert = '';
  if (ev.length) {
    const byEnt = {};
    ev.forEach(e => { (byEnt[e.entity_id] = byEnt[e.entity_id] || []).push(e); });
    const name = eid => /dhw_tank_temperature/.test(eid) ? 'the tank target'
      : /set_water_temperature_t1s/.test(eid) ? 'the flow temperature'
      : /disinfect/.test(eid) ? 'the disinfect setting'
      : 'the ' + ((live[eid] || {}).name || eid.split('.').pop()).replace(/^Heatpump Controller /i, '').replace(/_/g, ' ').toLowerCase();
    const top = Object.entries(byEnt).sort((a, b2) => b2[1].length - a[1].length)[0];
    const last = ev[ev.length - 1];
    const vals = [...new Set(top[1].map(e => e.value).filter(v => v !== null && v !== undefined))].sort((a, b2) => a - b2);
    const when = t => new Date(t).toLocaleString('en-GB', { weekday: 'short', hour: '2-digit', minute: '2-digit' }).replace(',', '');
    const rows = ev.slice().reverse().map(e => `<tr><td class="num">${esc(when(e.ts))}</td><td>${esc(name(e.entity_id))}</td><td>${esc(e.domain)}.${esc(e.service)}${e.value !== null && e.value !== undefined ? ` to ${esc(String(e.value))}` : ''}</td></tr>`).join('');
    alert = `<details class="gw-alert" ${gwAlertOpen ? 'open' : ''} ontoggle="gwAlertOpen = this.open"><summary><span class="gw-alert-dot"></span><span><span>Something other than GridLock changed ${esc(name(top[0]))} ${top[1].length} time${top[1].length === 1 ? '' : 's'} this week${Object.keys(byEnt).length > 1 ? `, and ${Object.keys(byEnt).length - 1} other setting${Object.keys(byEnt).length > 2 ? 's' : ''}` : ''}</span>
      <span class="lbl">last ${esc(when(last.ts))}${last.value !== null && last.value !== undefined ? `, to ${esc(String(last.value))}` : ''}${vals.length > 1 ? ` (${vals.map(String).join(', ')} seen)` : ''}. Show the list</span></span></summary>
      <table class="gw-model"><tbody>${rows}</tbody></table></details>`;
  }
  return alert ? `<div class="gw-hp">${alert}</div>` : '';
}
// Shared tick-label row for the flex `.gl-bars` charts - one column per
// bar so labels line up with renderLoadProfileChart/renderCarbonChart's
// own `.gl-bar-col` grid exactly, but only every Nth column gets text so
// 48 half-hour bars don't turn into 48 crowded, unreadable labels.
function barAxisLabels(count, everyN, labelFor) {
  let cols = '';
  for (let i = 0; i < count; i++) {
    // On a phone a label this near the right edge would be cut off.
    const show = i % everyN === 0 && !(isPhone() && i && count - i < everyN);
    cols += `<div class="gl-bar-axis-col">${show ? esc(labelFor(i)) : ''}</div>`;
  }
  return `<div class="gl-bar-axis">${cols}</div>`;
}
function renderLoadProfileChart(data) {
  if (!data || !data.length) {
    return '<div style="color:var(--dim)">Still learning your usage pattern, builds up over the first few days and gets more accurate over time.</div>';
  }
  const max = Math.max(...data.map(p => Number(p.y)), 0.01);
  const bars = data.map(p => {
    const h = Math.max(2, Math.round((Number(p.y) / max) * 100));
    return `<div class="gl-bar-col" title="${esc(p.x)}: ${Number(p.y).toFixed(2)} kWh">
      <div class="gl-bar-fill gl-bar-fill-load" style="height:${h}%"></div>
    </div>`;
  }).join('');
  // Every 4th half-hour slot -> a label every 2 hours (00:00, 02:00, ...).
  const axis = barAxisLabels(data.length, 4, i => data[i].x);
  return `<div style="text-align:right;color:var(--dim);font-size:12px;margin-bottom:4px">tallest bar: ${max.toFixed(2)} kWh/slot</div><div class="gl-bars">${bars}</div>${axis}`;
}
function renderDailyCostChart(data) {
  if (!data || !data.length) {
    return '<div style="color:var(--dim)">No history yet, builds up a day at a time.</div>';
  }
  const W = 900, H = 160, mid = H / 2;
  const maxAbs = Math.max(...data.map(p => Math.abs(Number(p.cost))), 0.5);
  const scale = (mid - 10) / maxAbs;
  const bw = W / data.length;
  const bars = data.map((p, i) => {
    const v = Number(p.cost);
    const h = Math.max(1, Math.abs(v) * scale);
    const x = i * bw;
    const y = v >= 0 ? mid : mid - h;
    const color = v >= 0 ? 'var(--amber)' : 'var(--green)';
    return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(0.5, bw - 2).toFixed(1)}" height="${h.toFixed(1)}" fill="${color}" opacity="0.75"><title>${esc(p.date)}: £${v.toFixed(2)}</title></rect>`;
  }).join('');
  // A plain HTML row below the SVG, not <text> inside it - this SVG
  // uses preserveAspectRatio="none" (deliberately non-uniform stretch
  // to fill the container), which would squash or stretch actual text
  // glyphs unevenly; flex columns underneath aren't affected by that at
  // all and reuse the exact same alignment helper as the other two
  // bar charts. ~7 labels regardless of how many days of history exist
  // yet, rather than one per day (unreadable at 28+).
  const everyN = Math.max(1, Math.ceil(data.length / 7));
  const axis = barAxisLabels(data.length, everyN, i => fmtShortDate(data[i].date));
  return `<div style="text-align:right;color:var(--dim);font-size:12px;margin-bottom:4px">tallest bar: £${maxAbs.toFixed(2)} · midline: £0</div>
    <svg viewBox="0 0 ${W} ${H}" class="gl-combo-svg" preserveAspectRatio="none" style="height:170px">
      <line x1="0" y1="${mid}" x2="${W}" y2="${mid}" stroke="var(--line)" stroke-width="1" />
      ${bars}
    </svg>
    ${axis}
    <div class="gl-combo-legend">
      <span><span class="gl-legend-dot" style="background:var(--green)"></span>Credit day</span>
      <span><span class="gl-legend-dot" style="background:var(--amber)"></span>Cost day</span>
    </div>`;
}
// Same signed-bar-from-midline shape as renderDailyCostChart just above,
// but plotting the GAP between GridLock's own live-tracked estimate and
// the real bill entity (BottlecapDave's Octopus integration) rather than
// a cost/credit day - near-zero bars mean the estimate agrees with the
// bill, consistently large bars in one direction mean it doesn't.
function renderBillReconciliationChart(data) {
  if (!data || !data.length) {
    return '<div style="color:var(--dim)">No history yet, builds up a day at a time.</div>';
  }
  const W = 900, H = 160, mid = H / 2;
  const diffs = data.map(p => Number(p.estimate_total) - Number(p.bill_total));
  const maxAbs = Math.max(...diffs.map(Math.abs), 0.1);
  const scale = (mid - 10) / maxAbs;
  const bw = W / data.length;
  const bars = data.map((p, i) => {
    const v = diffs[i];
    const h = Math.max(1, Math.abs(v) * scale);
    const x = i * bw;
    const y = v >= 0 ? mid : mid - h;
    const color = v >= 0 ? 'var(--amber)' : 'var(--cyan)';
    return `<rect x="${x.toFixed(1)}" y="${y.toFixed(1)}" width="${Math.max(0.5, bw - 2).toFixed(1)}" height="${h.toFixed(1)}" fill="${color}" opacity="0.75"><title>${esc(fmtShortDate(p.date))}: estimate £${Number(p.estimate_total).toFixed(2)} vs bill £${Number(p.bill_total).toFixed(2)} (${v >= 0 ? '+' : ''}${v.toFixed(2)})</title></rect>`;
  }).join('');
  const everyN = Math.max(1, Math.ceil(data.length / 7));
  const axis = barAxisLabels(data.length, everyN, i => fmtShortDate(data[i].date));
  return `<div style="text-align:right;color:var(--dim);font-size:12px;margin-bottom:4px">tallest bar: £${maxAbs.toFixed(2)} gap · midline: agrees exactly</div>
    <svg viewBox="0 0 ${W} ${H}" class="gl-combo-svg" preserveAspectRatio="none" style="height:170px">
      <line x1="0" y1="${mid}" x2="${W}" y2="${mid}" stroke="var(--line)" stroke-width="1" />
      ${bars}
    </svg>
    ${axis}
    <div class="gl-combo-legend">
      <span><span class="gl-legend-dot" style="background:var(--amber)"></span>Estimate over the bill</span>
      <span><span class="gl-legend-dot" style="background:var(--cyan)"></span>Estimate under the bill</span>
    </div>`;
}
// Reuses the .gl-circuits/.gl-circuit-row bar-list styling (renderCircuits)
// for the most recent day's cost breakdown - by tagged circuit when any
// existed that day, else the plain off-peak/on-peak split every day has.
function renderBillAudit(b) {
  const audit = b.audit || [];
  if (!audit.length) return '';
  const gbp = v => (v === null || v === undefined) ? '' : `£${Number(v).toFixed(2)}`;
  const items = [];
  audit.forEach(a => (a.findings || []).forEach(f => items.push(
    `<li><b>${esc(fmtShortDate(a.from))} to ${esc(fmtShortDate(a.to))}:</b> ${esc(f.detail)} <a href="bill-report?to=${encodeURIComponent(a.to)}" target="_blank" style="color:var(--cyan)">Report</a></li>`)));
  (b.account_findings || []).forEach(f => items.push(`<li>${esc(f.detail)}</li>`));
  const total = audit.reduce((s, a) => s + (a.findings || []).reduce((t, f) => t + (Number(f.amount) || 0), 0), 0)
    + (b.account_findings || []).reduce((t, f) => t + (Number(f.amount) || 0), 0);
  const pending = (b.free_session_credits || []).filter(k => k.status === 'pending')
    .map(k => `${esc(k.name)}: ${gbp(k.short)} not credited yet`);
  return `<div class="gl-h" style="margin-top:16px">Billing audit</div>
    <div class="gl-sub">Every charge checked against the smart meter's half-hours, the tariff's standing charge, and the credits you're owed (free hours, Power Perks, the monthly smart charging saving).</div>
    ${items.length ? `<div style="margin:8px 0;color:var(--amber)"><b>${items.length} discrepanc${items.length === 1 ? 'y' : 'ies'}, ${gbp(total)} in your favour</b><ul style="margin:6px 0 0 18px;padding:0;color:var(--ink)">${items.join('')}</ul></div>`
      : '<div style="margin:8px 0;color:var(--green)"><b>No discrepancies found.</b></div>'}
    ${pending.length ? `<div class="gl-sub">${pending.join('; ')}.</div>` : ''}
    <div style="display:flex;gap:8px;flex-wrap:wrap;margin-top:8px">
      <a class="gl-btn-sm" href="bill-report" target="_blank">Billing report (save as PDF)</a>
      <a class="gl-btn-sm" href="bill-report.csv?kind=bills" download>Bills CSV</a>
      <a class="gl-btn-sm" href="bill-report.csv?kind=halfhours" download>Half-hourly CSV</a>
      <a class="gl-btn-sm" href="bill-report.csv?kind=credits" download>Credits CSV</a>
    </div>`;
}
function renderSupplierBill(b) {
  if (!b || !b.forecast) return '';
  const f = b.forecast;
  const gbp = v => (v === null || v === undefined) ? '-' : `£${Number(v).toFixed(2)}`;
  const signed = v => (v === null || v === undefined) ? '-' : `${v > 0 ? '+' : ''}£${Number(v).toFixed(2)}`;
  const pct = v => (v === null || v === undefined) ? '' : ` (${v > 0 ? '+' : ''}${Number(v).toFixed(0)}%)`;
  const kwh = v => (v === null || v === undefined) ? '-' : `${Number(v).toFixed(0)}`;
  const diffColor = v => (v === null || v === undefined) ? 'var(--dim)' : (Math.abs(v) <= 5 ? 'var(--green)' : 'var(--amber)');
  const basis = [Number(f.meter_days) >= 0.5 ? `${f.meter_days} day${f.meter_days === 1 ? '' : 's'} from the smart meter` : '',
                 f.estimated_days ? `${f.estimated_days} from GridLock's own count (the supplier publishes a day or two behind)` : '',
                 f.projected_days ? `${f.projected_days} still to come at the recent £${Number(f.average_daily_usage).toFixed(2)} a day` : '']
                .filter(Boolean).join(', ');
  const factor = f.bill_factor ? ` Scaled by ${Number(f.bill_factor).toFixed(3)}: what the bill to ${esc(fmtShortDate(f.bill_factor_from))} charged for usage against the meter's own pricing.` : '';
  const onNext = c => b.last_statement_to && c.date > String(b.last_statement_to).slice(0, 10);
  const credits = (b.credits_since_last_charge || []).map(c =>
    `<tr><td>${esc(fmtShortDate(c.date))}</td><td>${esc(c.title)}</td><td style="color:var(--dim)">${onNext(c) ? 'In your balance; on your next statement' : 'On your last statement'}</td><td style="text-align:right">${gbp(c.amount)}</td></tr>`).join('')
    + (f.expected_credits || []).map(c =>
    `<tr><td style="color:var(--dim)">Expected</td><td>${esc(c.title)}</td><td style="color:var(--dim)">Not posted yet; counted in the net</td><td style="text-align:right">${gbp(c.amount)}</td></tr>`).join('');
  const periods = (b.periods || []).map(p => `<tr>
      <td>${esc(fmtShortDate(p.from))} to ${esc(fmtShortDate(p.to))}<div style="color:var(--dim);font-size:12px">${p.days} days</div></td>
      <td style="text-align:right">${gbp(p.amount)}</td>
      <td style="text-align:right">${gbp(p.meter_cost)}${p.meter_cost === null && p.meter_days ? `<div style="color:var(--dim);font-size:12px">${p.meter_days} of ${p.days} days</div>` : ''}${p.meter_note ? `<div style="color:var(--dim);font-size:12px;max-width:260px;margin-left:auto;white-space:normal">${esc(p.meter_note)}</div>` : ''}</td>
      ${p.gridlock_old_count
        ? `<td colspan="2" style="text-align:right;color:var(--dim);font-size:12px">Old count, not compared</td>`
        : `<td style="text-align:right">${gbp(p.gridlock_estimate)}</td>
      <td style="text-align:right;color:${diffColor(p.gridlock_diff)}">${signed(p.gridlock_diff)}${pct(p.gridlock_diff_pct)}</td>`}
      <td style="text-align:right">${kwh(p.grid_meter_kwh)}</td>
      <td style="text-align:right">${p.gridlock_old_count ? '<span style="color:var(--dim)">-</span>' : `${kwh(p.gridlock_kwh)}${p.kwh_diff_pct !== undefined ? `<div style="color:${diffColor(p.kwh_diff_pct)};font-size:12px">${p.kwh_diff_pct > 0 ? '+' : ''}${Number(p.kwh_diff_pct).toFixed(0)}%</div>` : ''}`}</td>
      <td style="text-align:right">${gbp((p.credits || []).reduce((a, c) => a + (Number(c.amount) || 0), 0) || null)}</td>
      <td><a href="bill-report?to=${encodeURIComponent(p.to)}" target="_blank" style="color:var(--cyan)">Report</a></td>
    </tr>`).join('');
  return `<div class="gl-wrap">
    <div class="gl-h">Next bill</div>
    <div class="gl-sub">The electricity charge your supplier should post for ${esc(fmtShortDate(f.period_from))} to ${esc(fmtShortDate(f.period_to))}, standing charge included. ${esc(basis)}.${factor}</div>
    <div class="gl-grid" style="margin:10px 0 12px">
      <div class="gl-tile"><div class="lbl">Projected charge</div><div class="val num">${gbp(f.projected_charge)}</div></div>
      <div class="gl-tile"><div class="lbl">Usage so far (${f.days_elapsed} of ${f.days} days)</div><div class="val num">${gbp(f.usage_so_far)}</div></div>
      <div class="gl-tile"><div class="lbl">Credits since last charge${(f.expected_credits || []).length ? ' (+ expected)' : ''}</div><div class="val num">${gbp(f.credits_since_last_charge)}${(f.expected_credits || []).length ? ` + ${gbp(f.expected_credits.reduce((a, c) => a + Number(c.amount), 0))}` : ''}</div></div>
      <div class="gl-tile"><div class="lbl">Net after credits</div><div class="val num">${gbp(f.projected_net)}</div></div>
      ${f.balance !== undefined ? `<div class="gl-tile"><div class="lbl">Balance now / after the charge</div><div class="val num">${gbp(f.balance)} / ${gbp(f.projected_balance)}</div></div>` : ''}
    </div>
    ${b.next_payment_date ? `<div class="gl-sub">Next direct debit: ${esc(fmtShortDate(String(b.next_payment_date).slice(0, 10)))}.</div>` : ''}
    ${credits ? `<div style="overflow-x:auto;margin-top:8px"><table class="gl-plan" data-ph="1,3"><tr><th>Credited</th><th>For</th><th>Where it shows</th><th style="text-align:right">Amount</th></tr>${credits}</table></div>` : ''}
    ${renderBillAudit(b)}
    <div class="gl-h" style="margin-top:16px">Past bills against GridLock</div>
    <div class="gl-sub">Each electricity charge your supplier posted, against the smart meter's half-hours priced at your tariff (smart-charge slots at off-peak) and GridLock's own estimate. GridLock counts import from the grid meter from 11 Dec 2026; before that it sampled grid power, which ran about 20% high, so those bills show "old count" rather than a false gap. kWh are the grid meter's against GridLock's count. Credits are what was posted during the period.</div>
    <div style="overflow-x:auto;margin-top:8px"><table class="gl-plan" data-ph="0,1,2">
      <tr><th>Period</th><th style="text-align:right">Charged</th><th style="text-align:right">Meter</th><th style="text-align:right">GridLock</th><th style="text-align:right">GridLock vs bill</th><th style="text-align:right">Meter kWh</th><th style="text-align:right">GridLock kWh</th><th style="text-align:right">Credits</th><th></th></tr>
      ${periods}
    </table></div>
    ${b.fetched_at ? `<div class="gl-sub" style="margin-top:6px;opacity:.7">Ledger read ${esc(fmtDate(b.fetched_at))}.</div>` : ''}
  </div>`;
}
function renderBillBreakdown(breakdown) {
  if (!breakdown) {
    return '<div style="color:var(--dim)">No history yet, builds up a day at a time.</div>';
  }
  const costPrefix = breakdown.cost_is_estimated ? '~£' : '£';
  let rows;
  if (breakdown.by_circuit) {
    const maxPct = Math.max(...breakdown.by_circuit.map(c => Number(c.pct) || 0), 1);
    rows = breakdown.by_circuit.map(c => `<div class="gl-breakdown-row">
      <div class="gl-circuit-name">${esc(c.name || c.entity_id || 'Other')}</div>
      <div class="gl-circuit-bar-track"><div class="gl-circuit-bar-fill" style="width:${Math.max(2, Number(c.pct) / maxPct * 100)}%"></div></div>
      <div class="gl-circuit-val">${costPrefix}${Number(c.cost).toFixed(2)}</div>
      <div class="gl-circuit-val">${Number(c.kwh).toFixed(2)} kWh</div>
      <div class="gl-circuit-val" style="color:var(--dim)">${Number(c.pct).toFixed(0)}%</div>
    </div>`).join('');
  } else {
    const off = Number(breakdown.offpeak_kwh) || 0;
    const on = Number(breakdown.onpeak_kwh) || 0;
    const offCost = Number(breakdown.offpeak_cost) || 0;
    const onCost = Number(breakdown.onpeak_cost) || 0;
    const total = Math.max(off + on, 0.001);
    rows = [['Off-peak', off, offCost], ['On-peak', on, onCost]].map(([name, kwh, cost]) => `<div class="gl-breakdown-row">
      <div class="gl-circuit-name">${name}</div>
      <div class="gl-circuit-bar-track"><div class="gl-circuit-bar-fill" style="width:${Math.max(2, kwh / total * 100)}%"></div></div>
      <div class="gl-circuit-val">£${cost.toFixed(2)}</div>
      <div class="gl-circuit-val">${kwh.toFixed(2)} kWh</div>
      <div class="gl-circuit-val" style="color:var(--dim)">${(kwh / total * 100).toFixed(0)}%</div>
    </div>`).join('');
  }
  return `<div class="gl-sub" style="margin-bottom:6px">${esc(fmtShortDate(breakdown.date))}${breakdown.by_circuit ? `, by tagged circuit (cost is ${costPrefix.startsWith('~') ? 'a blended-rate estimate, no per-circuit time-of-use data exists' : 'exact'})` : ', no circuits tagged yet, off-peak/on-peak split shown instead'}</div>
    <div class="gl-circuits">
      <div class="gl-breakdown-row gl-circuit-head"><div>${breakdown.by_circuit ? 'Circuit' : 'Period'}</div><div></div><div style="text-align:right">Cost</div><div style="text-align:right">kWh</div><div style="text-align:right">Share</div></div>
      ${rows}
    </div>`;
}
function carbonColor(index) {
  if (index === 'very low' || index === 'low') return 'var(--green)';
  if (index === 'moderate') return 'var(--amber)';
  return 'var(--red)'; // high, very high
}
function renderCarbonChart(data) {
  if (!data || !data.length) {
    return '<div style="color:var(--dim)">No forecast yet.</div>';
  }
  const max = Math.max(...data.map(p => Number(p.y)), 1);
  const bars = data.map(p => {
    const h = Math.max(2, Math.round((Number(p.y) / max) * 100));
    return `<div class="gl-bar-col" title="${esc(fmtDate(p.x))}: ${p.y} gCO2/kWh (${esc(p.index || '')})">
      <div class="gl-bar-fill" style="height:${h}%;background:${carbonColor(p.index)}"></div>
    </div>`;
  }).join('');
  // Every 4th half-hour slot -> a label every 2 hours, same spacing as
  // the load-profile chart's own axis.
  const axis = barAxisLabels(data.length, 4, i => fmtTime(data[i].x));
  return `<div style="text-align:right;color:var(--dim);font-size:12px;margin-bottom:4px">tallest bar: ${max} gCO2/kWh</div><div class="gl-bars">${bars}</div>${axis}`;
}
function renderCircuits(circuits) {
  if (!circuits || !circuits.length) {
    return '<div style="color:var(--dim)">No circuits tagged yet, apply the "GridLock Power" label (Settings → Areas, labels &amp; zones → Labels) to any power sensor you want tracked here. Renaming one is just that entity’s own name (Settings → Devices &amp; services → Entities).</div>';
  }
  const maxW = Math.max(...circuits.map(c => Number(c.power_w) || 0), 1);
  const rows = circuits.map(c => {
    const w = c.power_w === null || c.power_w === undefined ? null : Number(c.power_w);
    const kwh = c.energy_kwh === null || c.energy_kwh === undefined ? null : Number(c.energy_kwh);
    const pct = w === null ? 0 : Math.max(w > 0 ? 2 : 0, Math.min(100, (w / maxW) * 100));
    return `<div class="gl-circuit-row" title="${esc(c.entity_id)}">
      <div class="gl-circuit-name">${esc(c.name || c.entity_id)}</div>
      <div class="gl-circuit-bar-track"><div class="gl-circuit-bar-fill" style="width:${pct}%"></div></div>
      <div class="gl-circuit-val">${w === null ? '-' : `${w.toFixed(0)} W`}</div>
      <div class="gl-circuit-val" style="color:var(--dim)">${kwh === null ? '-' : `${kwh.toFixed(2)} kWh`}</div>
    </div>`;
  }).join('');
  return `<div class="gl-circuits">
    <div class="gl-circuit-row gl-circuit-head"><div>Circuit</div><div></div><div style="text-align:right">Power</div><div style="text-align:right">Today</div></div>
    ${rows}
  </div>`;
}
// One small chart per circuit rather than a single combined/stacked
// chart - the existing .gl-bars charts (renderLoadProfileChart etc.)
// are all single-series, and circuit names are arbitrary/unbounded in
// number, so a shared multi-series chart would need a legend and a
// colour-per-series scheme that don't exist yet. Small multiples reuse
// exactly what's already there instead.
function renderCircuitDailyChart(history, entityId, everyN) {
  const series = (history || []).map(h => ({ date: h.date, kwh: Number((h.values || {})[entityId]) || 0 }));
  if (!series.length) {
    return '<div style="color:var(--dim);font-size:12px">No history yet, builds up a day at a time.</div>';
  }
  const max = Math.max(...series.map(p => p.kwh), 0.01);
  const bars = series.map(p => {
    const h = Math.max(2, Math.round((p.kwh / max) * 100));
    return `<div class="gl-bar-col" title="${esc(fmtShortDate(p.date))}: ${p.kwh.toFixed(2)} kWh">
      <div class="gl-bar-fill gl-bar-fill-load" style="height:${h}%"></div>
    </div>`;
  }).join('');
  const axis = barAxisLabels(series.length, everyN, i => fmtShortDate(series[i].date));
  return `<div style="text-align:right;color:var(--dim);font-size:12px;margin-bottom:2px">tallest bar: ${max.toFixed(2)} kWh/day</div><div class="gl-bars" style="height:70px">${bars}</div>${axis}`;
}
function renderCircuitHistoryCharts(circuits, history) {
  if (!circuits || !circuits.length) {
    return '<div style="color:var(--dim)">No circuits tagged yet.</div>';
  }
  if (!history || !history.length) {
    return '<div style="color:var(--dim)">No history yet, builds up a day at a time.</div>';
  }
  // ~7 date labels regardless of how many days of history exist yet,
  // same reasoning as renderDailyCostChart's own axis (28+ daily labels
  // packed under a narrow chart is unreadable).
  const everyN = Math.max(1, Math.ceil(history.length / 7));
  return circuits.map(c => `
    <div style="margin-bottom:16px">
      <div style="font-size:12px;color:var(--dim);margin-bottom:4px">${esc(c.name || c.entity_id)}</div>
      ${renderCircuitDailyChart(history, c.entity_id, everyN)}
    </div>`).join('');
}
function renderProfileComparison(totals, activeMode) {
  // Highlights whichever mode you're actually RUNNING, not whichever
  // number happens to be lowest -- max_profit's own numbers winning
  // this comparison is a foregone conclusion (it's built to minimise
  // exactly this figure, at the cost of battery wear the others price
  // in), so a trophy on it never told you anything. Seeing your actual
  // mode against the alternatives does.
  totals = totals || {};
  const names = ['eco', 'balanced', 'max_profit'];
  const labels = { eco: 'Eco', balanced: 'Balanced', max_profit: 'Max profit' };
  const vals = names.map(n => totals[n]).filter(v => v !== undefined && v !== null);
  if (!vals.length) {
    return '<div style="color:var(--dim)">Building up history, one comparison point gets added each day, check back after a few days.</div>';
  }
  const tiles = names.map(n => {
    const v = totals[n];
    const isActive = n === activeMode;
    if (v === undefined || v === null) {
      return `<div class="gl-tile"${isActive ? ' style="outline:1px solid var(--cyan)"' : ''}><div class="lbl">${labels[n]}${isActive ? ' (current)' : ''}</div><div class="val" style="color:var(--dim);font-size:14px">-</div></div>`;
    }
    return `<div class="gl-tile"${isActive ? ' style="outline:1px solid var(--cyan)"' : ''}>
      <div class="lbl">${labels[n]}${isActive ? ' (current)' : ''}</div>
      <div class="val num" style="color:${v <= 0 ? 'var(--green)' : 'var(--amber)'}">£${v.toFixed(2)}</div>
    </div>`;
  }).join('');
  return `<div class="gl-grid">${tiles}</div>`;
}
function renderEdfPerks(p) {
  const yesNo = (on, yes, no) => `<span style="color:${on ? 'var(--green)' : 'var(--dim)'}">${on ? yes : no}</span>`;
  const tiles = `<div class="gl-grid">
    <div class="gl-tile"><div class="lbl">Flextras</div><div class="val" style="font-size:16px">${yesNo(p.flextras_registered, 'Joined', 'Not joined')}</div></div>
    <div class="gl-tile"><div class="lbl">Power Perks</div><div class="val" style="font-size:16px">${yesNo(p.power_perks_registered, 'Registered', 'Not registered')}</div></div>
    <div class="gl-tile" title="Flextras free hours not booked yet. They only count once booked on a weekend day EDF offers; GridLock books them for you if auto-booking is on."><div class="lbl">Free hours to book</div><div class="val num">${p.free_hours_left === null || p.free_hours_left === undefined ? '-' : esc(String(Math.floor(Number(p.free_hours_left))))}${(p.free_hours_booked || []).length ? ` <span style="color:var(--dim);font-size:12px">${p.free_hours_booked.length} booked</span>` : ''}</div></div>
    <div class="gl-tile"><div class="lbl">Sunday Saver</div><div class="val" style="font-size:16px">${yesNo(p.sunday_saver_enrolled, 'Enrolled', 'Not enrolled')}</div></div>
  </div>`;
  const now = Date.now();
  const ms = iso => new Date(iso).getTime();
  // free_windows is the integration's rolling history as well as what's
  // still to come - only the latter belongs in this list.
  const windows = (p.free_windows || []).filter(w => ms(w.end) > now)
    .map(w => ({ ...w, label: w.source === 'sunday_saver' ? 'Sunday Saver' : w.source === 'flextras_hours' ? 'Flextras hours' : 'Power Perks' }));
  if (p.sunday_saver_enrolled && p.sunday_saver_start && p.sunday_saver_end
      && !windows.some(w => ms(w.start) === ms(p.sunday_saver_start))) {
    windows.push({ start: p.sunday_saver_start, end: p.sunday_saver_end, label: 'Sunday Saver' });
  }
  windows.sort((a, b) => ms(a.start) - ms(b.start));
  const plannedSlots = (p.planned_free_slots || []).map(ms);
  const horizonEnd = p.plan_horizon_end ? ms(p.plan_horizon_end) : null;
  // Whether the plan is actually pricing this window as free yet - an
  // announced window isn't the same thing as a planned-around one.
  const planStatus = w => {
    if (plannedSlots.some(s => s >= ms(w.start) && s < ms(w.end))) {
      return '<span style="color:var(--green)">in plan</span>';
    }
    if (horizonEnd !== null && ms(w.start) >= horizonEnd) {
      return '<span style="color:var(--dim)">beyond the plan horizon, joins it nearer the time</span>';
    }
    return '<span style="color:var(--amber)">not in plan</span>';
  };
  const rows = windows.length
    ? windows.map(w => `
      <div class="gl-sess-row">
        <span>${esc(fmtDate(w.start))} - ${esc(fmtTime(w.end))}</span>
        <span class="code"><span style="color:var(--green);font-weight:700">free electricity</span> <span style="color:var(--dim)">(${esc(w.label)})</span> · ${planStatus(w)}</span>
      </div>`).join('')
    : '<div style="color:var(--dim)">No upcoming free-electricity windows announced, nothing for the plan to use yet.</div>';
  const note = p.power_perks_registered ? ''
    : '<div class="gl-sub">Windows are only planned around once Power Perks registration is confirmed.</div>';
  return `${tiles}${renderFlextrasBooking(p)}<div style="margin-top:10px">${rows}</div>${note}`;
}
function renderFlextrasBooking(p) {
  if (!p.flextras_registered || !p.free_hours_found) return '';
  const cfg = p.flextras_settings || { auto_book: true, mode: 'best', start: '14:00' };
  const best = cfg.mode !== 'fixed';
  const left = Math.floor(Number(p.free_hours_left) || 0);
  const when = h => new Date(h.replace(' ', 'T') + ':00').toLocaleString([], { weekday: 'short', day: 'numeric', month: 'short', hour: '2-digit', minute: '2-digit' });
  const preview = (p.free_hours_preview || []).map(x => `${esc(when(x.hour))}${x.saving_p != null ? ` <span style="color:var(--dim)">(about ${Math.round(x.saving_p)}p)</span>` : ''}`);
  const opts = Array.from({ length: 24 }, (_, h) => `${String(h).padStart(2, '0')}:00`)
    .map(t => `<option value="${t}"${t === cfg.start ? ' selected' : ''}>${t}</option>`).join('');
  const inp = 'background:#141311;border:1px solid var(--line);color:var(--ink);border-radius:6px;padding:4px 6px;font-family:inherit';
  const how = best ? 'in the hours they save most (your usual use then, heat pump included, times the rate)' : `at ${esc(cfg.start)}, one a day`;
  let status;
  if (!cfg.auto_book) status = 'Auto-booking is off: book free hours in the EDF app.';
  else if (left > 0) status = `Booking ${left} free hour${left === 1 ? '' : 's'} now, ${how}, soonest days first.`;
  else status = `No free hours to book right now. When EDF gives you some, GridLock books them ${how}, soonest days first.`;
  const previewLine = cfg.auto_book && preview.length
    ? `<div class="gl-sub">${left > 0 ? 'Choosing' : 'It would choose'}: ${preview.join(', ')}</div>` : '';
  return `<div class="gl-sub" style="margin-top:10px;display:flex;flex-wrap:wrap;gap:10px;align-items:center">
    <label style="display:flex;gap:6px;align-items:center"><input type="checkbox" id="flx-auto"${cfg.auto_book ? ' checked' : ''} onchange="saveFlextras()"> Book free hours automatically</label>
    <select id="flx-mode" style="${inp}" onchange="saveFlextras()">
      <option value="best"${best ? ' selected' : ''}>when they save most</option>
      <option value="fixed"${best ? '' : ' selected'}>at a fixed time</option>
    </select>
    <select id="flx-start" style="${inp}${best ? ';display:none' : ''}" onchange="saveFlextras()">${opts}</select>
  </div><div class="gl-sub">${status}${p.free_hours_expiry ? ` Next hours expire ${esc(fmtDate(p.free_hours_expiry))}.` : ''}</div>${previewLine}`;
}
async function saveFlextras() {
  const body = { auto_book: document.getElementById('flx-auto').checked, mode: document.getElementById('flx-mode').value, start: document.getElementById('flx-start').value };
  try {
    const r = await fetch('api/edf-flextras', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (!r.ok) window.alert(((await r.json()) || {}).error || 'Failed to save.');
    else refresh();
  } catch (e) { window.alert('Failed to save: network error.'); }
}
function renderSavingSessions(joined, available) {
  const parts = [];
  if (available && available.length) {
    parts.push(`<div style="color:var(--green);font-size:12px;margin-bottom:8px">${available.length} session(s) available to join, GridLock auto-joins these.</div>`);
  }
  if (!joined || !joined.length) {
    parts.push('<div style="color:var(--dim)">No upcoming saving sessions.</div>');
  } else {
    // rewarded_octopoints is null until Octopus has settled the session
    // (usually the day or two after it ends) - sum only what's actually
    // been awarded so far, across every joined session, not just the
    // ones shown below.
    const settled = joined.filter(s => s.rewarded_octopoints !== null && s.rewarded_octopoints !== undefined);
    const totalPoints = settled.reduce((sum, s) => sum + Number(s.rewarded_octopoints), 0);
    parts.push(`<div style="color:var(--amber);font-weight:700;font-size:14px;margin-bottom:10px">${totalPoints.toLocaleString()} Octopoints earned across ${settled.length} session(s)</div>`);
    const rows = joined.slice(-8).reverse().map(s => {
      const pts = (s.rewarded_octopoints === null || s.rewarded_octopoints === undefined)
        ? '<span style="color:var(--dim)">pending</span>'
        : `<span style="color:var(--amber);font-weight:700">${Number(s.rewarded_octopoints).toLocaleString()} pts</span>`;
      return `
      <div class="gl-sess-row">
        <span>${esc(fmtDate(s.start))} - ${esc(fmtTime(s.end))}</span>
        <span class="code">${pts} <span style="color:var(--dim)">(${s.octopoints_per_kwh || 0} pts/kWh)</span></span>
      </div>`;
    }).join('');
    parts.push(`<div>${rows}</div>`);
  }
  return parts.join('');
}
// ---- Phone pages: Now, Plan, Heat and More ----
const PH_CHEV = '<svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="var(--dim)" stroke-width="1.6" aria-hidden="true"><path d="M2 4l4 4 4-4"/></svg>';
const PH_NEXT = '<svg width="12" height="12" viewBox="0 0 12 12" fill="none" stroke="var(--dim)" stroke-width="1.6" aria-hidden="true"><path d="M4 2l4 4-4 4"/></svg>';
const phOpen = new Set();   // open steps and folds, kept across refreshes
const phFig = (lbl, val, color, sub) => `<div class="ph-fig"><div class="lbl">${lbl}</div><div class="val num"${color ? ` style="color:${color}"` : ''}>${val}</div>${sub ? `<div class="lbl">${sub}</div>` : ''}</div>`;
const phGbp = (v) => { const x = Number(v) || 0; return `${x <= -0.005 ? '-' : ''}£${Math.abs(x).toFixed(2)}`; };
const phFold = (key, title, body) => `<details class="ph-fold" ${phOpen.has(key) ? 'open' : ''} ontoggle="phToggle('${key}', this.open)"><summary>${title}</summary>${body}</details>`;
const phSub = (pages) => `<div class="ph-sub">${pages.map(([t, l]) => `<button class="${t === currentTab ? 'active' : ''}" data-sub="${t}" onclick="selectTab('${t}')">${l}</button>`).join('')}</div>`;
function phToggle(key, open) { if (open) phOpen.add(key); else phOpen.delete(key); }
// The plan's half-hours as steps: runs of the same action, with where the
// battery starts and ends (a row's soc_pct is the end of its half-hour).
function phoneSteps(d) {
  const rows = planRowObjects(d.plan_table), cheapP = Number(d.cheap_rate_p) || 10, out = [];
  rows.forEach((r, i) => {
    const a = fcAction(r.action), last = out[out.length - 1];
    if (last && last.a.label === a.label) last.rows.push(r);
    else out.push({ a, i, rows: [r], from: i ? Number(rows[i - 1].soc_pct) : Number(d.soc) });
  });
  return out.map((s, k) => {
    const n = s.rows.length, prices = s.rows.map(r => Number(r.import_p));
    const from = Math.round(s.from), to = Math.round(Number(s.rows[n - 1].soc_pct));
    const lo = Math.min(...prices), hi = Math.max(...prices), cheap = hi <= cheapP;
    const at = hi - lo < 0.05 ? `${lo.toFixed(1)}p` : `${lo.toFixed(1)}p to ${hi.toFixed(1)}p`;
    const key = s.a.key, filling = key === 'eco' && to > from + 1;
    const title = key === 'eco' ? (filling ? 'Solar runs the house' : 'Use the battery') : key === 'charge' ? 'Charge from the grid'
      : key === 'hold' ? (cheap ? 'House on the cheap rate' : 'House on the grid') : key === 'export' ? 'Sell to the grid' : s.a.label;
    const soc = Math.abs(to - from) < 1 ? `battery held at ${to}%` : `${from}% ${to > from ? 'up' : 'down'} to ${to}%`;
    const grid = s.rows.some(r => Number(r.grid_kwh) > 0.005);
    const color = key === 'eco' ? 'var(--violet)' : ['forced', 'storm', 'rota'].includes(key) ? 'var(--red)' : ['export', 'axle'].includes(key) ? 'var(--green)' : 'var(--cyan)';
    return { ...s, k, title, soc, color, filling, sub: `${soc}${grid ? `, at ${at}` : ''}`, at, start: String(s.rows[0].slot), end: s.i + n < rows.length ? String(rows[s.i + n].slot) : null,
      cost: s.rows.reduce((t, r) => t + (Number(r.cost_delta_p) || 0), 0) / 100 };
  });
}
const phTime = (slot) => String(slot).split(' ').pop(), phDay = (slot) => String(slot).split(' ')[0];
// When a half-hour ends, "Thu 12:30" to "Thu 13:00" (midnight is the next day).
function phSlotEnd(slot) {
  const days = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'], [h, m] = phTime(slot).split(':').map(Number), t = h * 60 + m + 30;
  const day = t >= 1440 ? days[(days.indexOf(phDay(slot)) + 1) % 7] : phDay(slot);
  return `${day} ${String(Math.floor(t / 60) % 24).padStart(2, '0')}:${String(t % 60).padStart(2, '0')}`;
}
// Battery over the plan, the cheap hours shaded.
function phoneSocChart(d, height) {
  const rows = planRowObjects(d.plan_table), n = rows.length, cheapP = Number(d.cheap_rate_p) || 10;
  if (n < 2) return '<div class="ph-dim">Waiting for the first plan.</div>';
  // One point per half-hour edge: now, then the end of each half-hour.
  const soc = [Number(d.soc), ...rows.map(r => Number(r.soc_pct))].map(v => Math.max(0, Math.min(100, v || 0)));
  const x = (i) => i / n * 100, path = soc.map((v, i) => `${i ? 'L' : 'M'}${x(i).toFixed(2)},${(96 - v * 0.8).toFixed(1)}`).join(' ');
  const bands = [];
  rows.forEach((r, i) => {
    if (Number(r.import_p) > cheapP) return;
    const last = bands[bands.length - 1];
    if (last && last.e === i) { last.e = i + 1; last.p = Math.min(last.p, Number(r.import_p)); } else bands.push({ s: i, e: i + 1, p: Number(r.import_p) });
  });
  // Times where the cheap hours start and end, dropped where they'd touch.
  const marks = [[0, 'Now']];
  bands.forEach(b => [b.s, b.e].forEach(i => { if (i > 0 && i < n) marks.push([i, phTime(rows[i].slot)]); }));
  const keep = marks.filter(([i], k) => (!k || i - marks[k - 1][0] >= n * 0.13) && i <= n * 0.8);
  const ticks = keep.map(([i, l]) => `<span style="left:${x(i).toFixed(2)}%${i ? ';transform:translateX(-50%)' : ''}">${esc(l)}</span>`).join('')
    + `<span style="right:0">${esc(phSlotEnd(rows[n - 1].slot))}</span>`;
  return `<div class="ph-row"><b>Battery, next ${Math.round(n / 2)} hours</b>${bands.length ? '<span>blue is the cheap rate</span>' : ''}</div>
    <div class="ph-chart" style="height:${height}px" role="img" aria-label="Planned battery level over the next ${Math.round(n / 2)} hours">
      ${bands.map(b => `<div class="ph-band" style="left:${x(b.s)}%;width:${x(b.e - b.s)}%"></div>`).join('')}
      <svg viewBox="0 0 100 100" preserveAspectRatio="none" aria-hidden="true"><path d="${path} L100,100 L0,100 Z" fill="var(--violet)" fill-opacity=".2"/><path d="${path}" fill="none" stroke="var(--violet)" stroke-width="2" vector-effect="non-scaling-stroke"/></svg>
      ${bands.filter(b => b.e - b.s >= n * 0.09).map(b => `<div class="ph-bandl num" style="left:${x(b.s)}%">${b.p.toFixed(1)}p</div>`).join('')}
    </div><div class="ph-ticks num">${ticks}</div>`;
}
function phoneNow(d) {
  const steps = phoneSteps(d), cur = steps[0], next = steps[1], state = String(d.state || ''), f = d.flow || {};
  // Plain words only when the engine is doing what the plan's first step
  // says; anything else (storm, off grid, an error) keeps its own words.
  const until = cur ? (cur.end ? `until ${phTime(cur.end)}${phDay(cur.end) !== phDay(cur.start) ? ` ${esc(phDay(cur.end))}` : ''}` : 'for the whole plan') : '';
  const known = cur && ((state === 'Self Consumption' && cur.a.key === 'eco') || (state === 'Bypass' && cur.a.key === 'hold') || (state === 'Charging' && cur.a.key === 'charge'));
  const head = !known ? esc(state) : cur.a.key === 'eco' ? `${f.battery_charging ? 'Running on solar' : 'On the battery'} ${until}`
    : cur.a.key === 'charge' ? `Charging ${until}` : `On the grid ${until}, saving the battery`;
  const sub = !known ? esc(d.reason || '') : next ? `Then: ${next.title.charAt(0).toLowerCase() + next.title.slice(1)}, ${next.sub}.` : esc(d.reason || '');
  const week = d.savings_week, hours = Math.round(planCol(d.plan_table, 'slot').length / 2);
  return `<h1 class="ph-head">${head}</h1><div class="ph-dim">${sub}</div>
    ${isBypass(state) ? `<div class="gl-bypass-banner" style="margin:12px 0 0">Bypass on: ${esc(d.reason)}</div>` : ''}
    ${renderFlow(d.flow, isBypass(state), d.house, d)}
    <div style="padding:12px 0 8px">${phoneSocChart(d, 90)}<div class="ph-dim" style="font-size:13px;margin-top:2px">${Math.round(d.soc)}% now, target ${Math.round(d.target)}%</div></div>
    <div class="ph-figs">
      ${phFig('Import', `${Number(d.import_p).toFixed(1)}p`, Number(d.import_p) <= Number(d.cheap_rate_p) ? 'var(--cyan)' : 'var(--amber)')}
      ${phFig('Export', `${Number(d.export_p).toFixed(1)}p`)}
      ${phFig('Today net', phGbp(d.net_today), Number(d.net_today) <= 0 ? 'var(--green)' : '')}
      ${phFig('Saved, 7 days', week === null || week === undefined ? 'learning' : phGbp(week), 'var(--green)')}
      ${phFig(`Plan, ${hours} h`, phGbp(d.plan_cost_24h))}
      ${phFig('Solar today', `${Number(d.solar_today_kwh || 0).toFixed(1)} kWh`)}
      ${phFig('Best tariff', `<span style="font:500 14px var(--sans)">${esc(d.best_tariff || '-')}</span>`)}
      ${phFig('Car charging planned', `${(Number(d.ev_planned_kwh) || 0).toFixed(1)} kWh`)}
    </div>
    ${(d.evs || []).map(v => `<div class="ph-car">${renderEvTiles([v], d.ev_charge_assist)}</div>`).join('')}
    ${renderLoadManagement(d.load_mgmt)}
    ${renderEvHistory(d.evs)}`;
}
// A step's half-hours: the full plan table, which phoneTables() turns into
// lines. Anything out of the ordinary is named under the time.
function phoneSlots(rows, d) {
  if (!rows.length) return '';
  const cols = d.plan_table.columns;
  const slotCell = (r) => {
    const tags = [Number(r.dispatch) > 0.5 ? 'car charging' : '', Number(r.saving_session) > 0.5 ? 'saving session' : '',
      Number(r.free_electricity) > 0.5 ? 'free electricity' : Number(r.power_up_session) > 0.5 ? 'Power Up' : ''].filter(Boolean);
    return `${esc(phTime(r.slot))}${tags.length ? `<small>${tags.join(', ')}</small>` : ''}`;
  };
  return renderPlanTable({ columns: cols, rows: rows.map(r => cols.map(c => r[c])) }, { cheapP: d.cheap_rate_p, slotCell });
}
// No sideways scrolling on a phone: every wide table becomes one line a row
// with its main figures (data-ph lists those columns, the row's name first)
// and the other columns unfold under it when tapped.
function phoneTables(root) {
  if (!isPhone()) return;
  root.querySelectorAll('table.gl-plan, table.gridlock-plan').forEach((table, t) => {
    const trs = [...table.rows], heads = [...trs[0].cells].map(c => c.textContent.trim());
    const show = (table.dataset.ph || heads.map((_, i) => i).slice(0, 4).join()).split(',').map(Number);
    const box = document.createElement('div'), page = (table.closest('.tab-page') || {}).dataset || {};
    box.className = `pt${show.length === 2 ? ' pt-one' : ''}`;
    box.style.setProperty('--n', show.length - 1);
    const fill = (el, cell) => { el.append(...[...cell.childNodes].map(x => x.cloneNode(true))); if (cell.style.color) el.style.color = cell.style.color; return el; };
    const line = (tag) => { const l = document.createElement(tag); l.className = 'pt-line'; return l; };
    const head = line('div');
    head.classList.add('pt-head');
    show.forEach(i => { const c = document.createElement('span'); c.textContent = heads[i]; head.append(c); });
    box.append(head);
    trs.slice(1).forEach(tr => {
      // By column, so a cell spanning two still lands under the right name.
      const at = {}; let col = 0;
      [...tr.cells].forEach(c => { at[col] = c; col += c.colSpan; });
      const more = document.createElement('div');
      more.className = 'pt-more';
      heads.forEach((h, i) => {
        const c = at[i];
        // Already on the line, unless it has small print the line leaves out.
        if (!c || (show.includes(i) && !c.querySelector('div:not([class])')) || c.classList.contains('cop-bar-cell')) return;
        const txt = c.textContent.trim();
        if (!txt || txt === '-') return;
        const cell = document.createElement('div');
        if (h) { const l = document.createElement('small'); l.textContent = h; cell.append(l); }
        if (txt.length > 24) cell.className = 'wide';
        const v = fill(document.createElement('div'), c);
        cell.append(v); more.append(cell);
      });
      const folds = more.childElementCount > 0, row = document.createElement(folds ? 'details' : 'div'), l = line(folds ? 'summary' : 'div');
      row.className = `pt-row${tr.classList.contains('cop-total') ? ' is-total' : ''}`;
      if (tr.style.opacity) row.style.opacity = tr.style.opacity;
      show.forEach(i => l.append(at[i] ? fill(document.createElement('span'), at[i]) : document.createElement('span')));
      if (folds) {
        l.insertAdjacentHTML('beforeend', PH_CHEV);
        const step = tr.closest('.ph-step'), key = `row ${page.tab} ${step ? step.dataset.key : t} ${tr.cells[0].textContent.trim()} ${show[0] ? at[show[0]].textContent.trim() : ''}`;
        row.open = phOpen.has(key);
        row.addEventListener('toggle', (e) => { e.stopPropagation(); phToggle(key, row.open); });
      }
      row.append(l);
      if (folds) row.append(more);
      box.append(row);
    });
    const wrap = table.parentElement;
    table.replaceWith(box);
    if (wrap.style.overflowX) wrap.style.overflowX = 'visible';
  });
}
function phonePlan(d) {
  const steps = phoneSteps(d), n = planCol(d.plan_table, 'slot').length;
  if (!steps.length) return '<h1 class="ph-head">Waiting for the first plan</h1><div class="ph-dim">It is worked out every 5 minutes.</div>';
  const modes = [['eco', 'Eco'], ['balanced', 'Balanced'], ['max_profit', 'Max profit']];
  const active = d.mode_override && d.mode_override !== 'auto' ? d.mode_override : d.mode_active;
  let day = null;
  const list = steps.map(s => {
    const dn = phDay(s.start), head = dn !== day ? `<div class="ph-day">${esc(dn)}${phDateOf(dn)}</div>` : '';
    day = dn;
    const key = s.k ? `step ${s.start}` : 'step now';
    return `${head}<details class="ph-step" data-key="${esc(key)}" ${phOpen.has(key) ? 'open' : ''} ontoggle="phToggle('${esc(key)}', this.open)"><summary><span class="bar" style="background:${s.color}"></span><span class="when num">${s.k ? esc(phTime(s.start)) : 'Now'}</span><span class="what">${esc(s.title)}<small>${esc(s.sub)}</small></span><span class="num" style="color:${s.cost < -0.005 ? 'var(--green)' : s.cost < 0.005 ? 'var(--dim)' : 'var(--ink)'}">${phGbp(s.cost)}</span>${PH_CHEV}</summary>${phoneSlots(s.rows, d)}</details>`;
  }).join('');
  return `<h1 class="ph-head">${phGbp(d.plan_cost_24h)} for the next ${Math.round(n / 2)} hours</h1>
    <div class="ph-dim">${phoneBought(d)}</div>
    <div class="gl-segmented" style="margin:14px 0">${modes.map(([v, l]) => `<button class="gl-seg-btn${v === active ? ' active' : ''}" data-mode="${v}" onclick="setMode('${v}')">${l}</button>`).join('')}</div>
    <div class="ph-sec" style="padding-bottom:0">${phoneSocChart(d, 100)}</div>
    ${list}
    <div style="margin-top:20px">${phFold('legend', 'What the actions mean', actionLegendHtml())}
    ${phFold('risk', 'Compare Eco, Balanced and Max profit', renderRisk(d))}
    <button class="ph-link" style="border-bottom:1px solid var(--line)" onclick="downloadPlanCsv()">Download CSV</button></div>`;
}
// The risk profiles against each other (both layouts).
function renderRisk(d) {
  return `<div class="gl-sub">What each risk profile's own morning plan predicted the day would cost, added up over the last ${d.profile_comparison_days ? Math.round(d.profile_comparison_days) + ' days' : '28 days'}. These are the plans' own forecasts, not what actually happened: only the profile you run gets a real outcome. Days before 21 October 2026 are left out (their plans used a load forecast about 3 times too high).</div>
        ${renderProfileComparison(d.profile_comparison_totals, d.mode_active)}
        <div class="gl-sub" style="margin-top:12px">Cycling protection: <b style="color:var(--ink)">${esc(d.battery_risk_profile)}</b>${d.battery_degradation_cost === null || d.battery_degradation_cost === undefined ? '' : `, needs at least ${(Number(d.battery_degradation_cost) * 100).toFixed(1)}p/kWh spread to self-consume from the battery`}${d.export_degradation_cost === null || d.export_degradation_cost === undefined ? '' : `, ${(Number(d.export_degradation_cost) * 100).toFixed(1)}p/kWh to export it`}. Set <code>battery_risk_profile</code> (eco / balanced / max_profit) in apps.yaml.</div>`;
}
// What the plan buys and what the sun brings, in one line.
function phoneBought(d) {
  const rows = planRowObjects(d.plan_table), sum = (f) => rows.reduce((a, r) => a + Math.max(0, f(r) || 0), 0);
  const kwh = sum(r => Number(r.grid_kwh)), sold = sum(r => -Number(r.grid_kwh)), pv = sum(r => Number(r.pv_kwh)), cheap = sum(r => Number(r.import_p) <= (Number(d.cheap_rate_p) || 10) ? Number(r.grid_kwh) : 0);
  return [kwh > 0.5 ? `Buys ${kwh.toFixed(0)} kWh, ${cheap >= kwh - 0.05 ? 'all' : `${Math.round(cheap / kwh * 100)}%`} at the cheap rate` : 'Buys almost nothing',
    sold > 0.5 ? `sells ${sold.toFixed(0)} kWh` : '', `${pv.toFixed(0)} kWh of sun`].filter(Boolean).join(', ') + '.';
}
// The plan's day names as dates, DD-MM-YYYY: it never reaches a week ahead.
function phDateOf(dayName) {
  for (let i = 0; i < 7; i++) {
    const t = new Date(); t.setDate(t.getDate() + i);
    if (t.toLocaleDateString('en-GB', { weekday: 'short' }) === dayName) return ` ${ukDate(t)}`;
  }
  return '';
}
function ukDate(x) {
  const t = typeof x === 'string' ? new Date(`${x.slice(0, 10)}T12:00:00`) : x;
  return Number.isNaN(t.getTime()) ? String(x) : `${String(t.getDate()).padStart(2, '0')}-${String(t.getMonth() + 1).padStart(2, '0')}-${t.getFullYear()}`;
}
// Heat on a phone needs the 24 hour plan and its reasons; without them the
// full page is shown instead (null).
function phoneHeat(d) {
  const z = (d.thermal_zones || []).find(x => x.target_editable && !x.dhw);
  const why = z && gwHasSchedule(d) ? gwWhy(z, d) : null;
  if (!why) return null;
  const f = z.flow, hp = z.hp || {}, c = z.control || {}, tank = (d.thermal_zones || []).find(x => x.dhw), plan = f.plan;
  const deg = (v, dp = 1) => (v === null || v === undefined || v === '' || Number.isNaN(Number(v))) ? '-' : `${Number(v).toFixed(dp)}°`;
  const shs = d.space_heating_settings || {}, follow = shs.target_temp_entity || '', live = Number(z.target_temp);
  const target = follow ? (pendingTarget ?? live) : Number(shs.target_temp ?? z.target_temp);
  const applying = Math.abs(target - live) > 0.05;
  const doing = hpDoing(z), hz = Number(hp.compressor_hz), fault = hpFault(d);
  const fixes = (c.blocked_items || []).map(b => `<button class="gl-btn-sm" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} to ${esc(b.state)}</button>`).join('');
  const pause = c.pause_helper ? (c.paused && d.gridwarm_control_mode === 'active'
    ? `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', false)">Resume</button>`
    : `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', true)">Pause</button>`) : '';
  // One bar for what it did and one for what it will do, 24 hours each.
  const slot = plan.length > 1 ? new Date(plan[1].x) - new Date(plan[0].x) : 1800000, t0 = new Date(plan[0].x).getTime();
  const now = Date.now(), DAY = 86400000, cheapP = Number(d.cheap_rate_p) || 10;
  const lane = (runs, from) => runs.map(r => ({ ...r, s: Math.max(r.s, from), e: Math.min(r.e, from + DAY) })).filter(r => r.e > r.s)
    .map(r => `<div class="ph-run" title="${esc(r.t)}, ${gwHhmm(r.s)} to ${gwHhmm(r.e)}" style="left:${((r.s - from) / DAY * 100).toFixed(2)}%;width:max(2px, ${((r.e - r.s) / DAY * 100).toFixed(2)}%);background:${r.c}"></div>`).join('');
  const ticks = (from) => { let o = ''; for (let t = Math.ceil(from / 3600000) * 3600000; t < from + DAY; t += 3600000) { const x = (t - from) / DAY * 100; if (new Date(t).getHours() % 6 === 0) o += `<span style="left:${x.toFixed(2)}%;${x > 93 ? 'transform:translateX(-100%)' : x > 5 ? 'transform:translateX(-50%)' : ''}">${gwHhmm(t)}</span>`; } return `<div class="ph-ticks num">${o}</div>`; };
  const runs = (test, t, col) => gwRuns(plan, test).map(r => ({ s: t0 + r.start * slot, e: t0 + r.end * slot, t, c: col }));
  const past = gwPastRuns(d, now - DAY, now), mark = (rs, t, col) => rs.map(r => ({ ...r, t, c: col }));
  const key = `<div class="ph-key"><span><i style="background:var(--green)"></i>Heating</span><span><i style="background:var(--violet)"></i>Hot water</span>${past.tbh.length ? '<span><i style="background:var(--red)"></i>Immersion</span>' : ''}<span><i style="background:var(--cyan)"></i>Cheap rate</span></div>`;
  const temps = plan.map(p => Number(p.temp)), saved = Number(z.predicted_cost_today_baseline) - Number(z.predicted_cost_today);
  const w = (tank && tank.dhw) || {}, lg = w.legionella || {};
  const tankSub = w.status === 'waiting' && w.window_start ? `next run ${gwHhmm(w.window_start)}` : w.status === 'skipped' ? 'covers today' : '';
  const rooms = (d.room_valves || []).length;
  return `<div style="margin-top:-10px">${renderWhy(why)}</div>
    ${c.blocked && c.blocked.length ? `<div class="ph-dim" style="color:var(--amber)">${esc(c.blocked.join(', '))}</div>` : ''}
    ${fault ? `<div class="ph-dim" style="color:var(--red)">Heat pump fault ${esc(fault.code)}: ${esc(fault.text)}</div>` : ''}
    ${fixes ? `<div style="display:flex;flex-wrap:wrap;gap:8px;margin-top:10px">${fixes}</div>` : ''}
    <div class="ph-temp"><div><div class="lbl">${z.rooms_averaged ? `House, ${Math.round(Number(z.rooms_averaged))} rooms` : 'House'} now</div>
        ${z.current_temp === null || z.current_temp === undefined ? '<div class="tgt" style="color:var(--amber)">no reading</div>' : `<div class="big num">${deg(z.current_temp)}</div>`}
        <div class="lbl">${z.reading_from_fallback ? '<span style="color:var(--amber)">from the backup sensor</span>' : Math.abs(why.perHour) >= 0.005 ? `${why.perHour > 0 ? 'warming' : 'cooling'} ${Math.abs(why.perHour).toFixed(2)}° an hour` : '&nbsp;'}</div></div>
      <div><div class="lbl">Target</div><div class="tgt num gl-target-val">${Number(target).toFixed(1)}°C</div>
        <span class="gl-stepper"><button aria-label="0.5 °C cooler" onclick="setZoneTargetTo((pendingTarget ?? ${target}) - 0.5)">−</button><button aria-label="0.5 °C warmer" onclick="setZoneTargetTo((pendingTarget ?? ${target}) + 0.5)">+</button></span></div></div>
    <div class="ph-dim" style="font-size:13px;margin:0 0 12px">${applying ? '<span style="color:var(--amber)">Applying, GridWarm plans again within 30 seconds.</span> ' : ''}Stops at ${deg(f.why.stop_at)}, restarts below ${deg(f.why.target)}.${follow ? ` Set on ${esc(follow.split('.').pop().replace(/_/g, ' '))}, its dial or app changes it too.` : ''}</div>
    <div class="ph-figs">
      ${phFig('Outside', deg(z.external_temp))}
      ${tank ? phFig('Hot water', deg(tank.current_temp, 0), '', tankSub) : ''}
      ${phFig('Heat pump', hz > 5 ? `${Math.round(hz)} Hz` : 'Off', hz > 5 ? '' : 'var(--dim)', hz > 5 ? `${doing ? esc(doing.label.toLowerCase()) : ''}, ${Number(hp.thermal_kw || 0).toFixed(1)} kW` : '')}
      ${phFig('Water out', deg(hp.flow_temp, 0), '', `back at ${deg(hp.return_temp, 0)}`)}
      ${phFig('Pump setting', deg(hp.flow_setpoint_live ?? c.flow_setpoint, 0))}
      ${phFig('COP, 7 days', (z.cop_breakdown || {}).week ? Number(z.cop_breakdown.week).toFixed(1) : '-')}
    </div>
    <div class="ph-sec"><div class="ph-row" style="margin-bottom:6px"><b>Next 24 hours</b></div>${key}
      <div class="ph-lane">${lane([...runs(p => Number(p.heat_kwh) > 0.001, 'Heating', 'var(--green)'), ...runs(p => p.hot_water === 'yes', 'Hot water', 'var(--violet)')], now)}</div>
      <div class="ph-lane">${lane(runs(p => Number(p.price) <= cheapP, 'Cheap rate', 'var(--cyan)'), now)}</div>${ticks(now)}
      ${past.known ? `<div class="ph-row" style="margin-top:10px"><b>Last 24 hours</b></div>
      <div class="ph-lane" style="opacity:.75">${lane([...mark(past.heat, 'Heating', 'var(--green)'), ...mark(past.dhw, 'Hot water', 'var(--violet)'), ...mark(past.tbh, 'Immersion', 'var(--red)')], now - DAY)}</div>${ticks(now - DAY)}` : ''}
      ${lg.next_due ? `<div class="ph-dim" style="font-size:13px">Legionella run next due ${ukDate(new Date(lg.next_due))}.</div>` : ''}</div>
    <div class="ph-figs">
      ${phFig('Heat, 24 h', `${Number(f.plan_heat_kwh_today).toFixed(1)} kWh`)}
      ${phFig('Electricity', `${Number(f.plan_elec_kwh_today).toFixed(1)} kWh`)}
      ${phFig('Cost', phGbp(f.plan_cost_today))}
      ${phFig('House will be', `${deg(Math.min(...temps))} to ${deg(Math.max(...temps))}`)}
      ${Number.isFinite(saved) && saved > 0.005 ? phFig('Saved', phGbp(saved), 'var(--green)', 'against holding the target') : ''}
    </div>
    ${rooms ? renderRoomValves(d.room_valves) : '<div style="border-top:1px solid var(--line)"></div>'}
    ${renderHeatpumpSummary(d)}
    ${renderPlanTrust(z, d)}
    <div class="gl-h" style="margin-top:20px">Control</div>
    ${renderGridwarmModeToggle(d.gridwarm_control_mode)}
    <div class="ph-dim" style="font-size:13px;margin-bottom:10px">Read only just predicts; Active sends the commands.</div>
    ${pause ? `<div class="ph-row" style="align-items:center;padding:4px 0"><span style="color:var(--ink)">House heating</span>${pause}</div>` : ''}
    ${tank ? `<div class="ph-row" style="align-items:center;padding:4px 0"><span style="color:var(--ink)">Hot water</span>${phoneTankButtons(tank, d)}</div>` : ''}`;
}
function phoneTankButtons(tank, d) {
  const c = tank.control || {};
  const fixes = (c.blocked_items || []).map(b => `<button class="gl-btn-sm" onclick="fixRequirement('${esc(b.entity)}', '${esc(b.state)}')">Fix: ${esc(b.entity.split('.').pop().replace(/^loft_heatpump_controller_/, '').replace(/_/g, ' '))} to ${esc(b.state)}</button>`).join('');
  const paused = c.paused && d.gridwarm_control_mode === 'active';
  return `<div style="display:flex;flex-wrap:wrap;gap:8px;justify-content:flex-end">${fixes}${c.pause_helper ? `<button class="gl-btn-sm" onclick="setGridwarmPause('${c.pause_helper}', ${!paused})">${paused ? 'Resume' : 'Pause'}</button>` : ''}</div>`;
}
function phoneMore(d) {
  const link = (tab, title, sub) => `<button class="ph-link" onclick="selectTab('${tab}')"><span>${title}<small>${sub}</small></span>${PH_NEXT}</button>`;
  const log = (d.log_entries || [])[0];
  return `<div class="ph-group" style="padding-top:0">Energy</div>
    ${link('forecast', 'Forecast', 'prices, battery, solar and power cut watches')}
    ${link('solar', 'Solar', `${Number(d.solar_today_kwh || 0).toFixed(1)} kWh today, ${Number(d.solar_tomorrow_kwh || 0).toFixed(1)} kWh tomorrow`)}
    <div class="ph-group">Home</div>
    ${link('flex', 'Flex loads', 'appliances that run when power is cheap')}
    ${(d.circuits || []).length ? link('circuits', 'Circuits', `${d.circuits.length} measured`) : ''}
    <div class="ph-group">System</div>
    ${link('log', 'Log', log ? `last: ${esc(log.state)}, ${esc(fmtTs(log.ts))}` : 'what changed, and why')}
    ${link('notify', 'Notifications', 'alerts, evening summary, phone app')}
    ${link('warranty', 'Warranty', 'battery and component cover')}
    ${link('entities', 'Entities', 'what GridLock found in Home Assistant')}
    <div class="ph-dim num" style="font-size:12px;border-top:1px solid var(--line);padding-top:12px;margin-top:0">GridLock ${esc(String(d.engine_version || ''))}</div>`;
}
const PAGE_VERSION = '__WEB_VERSION__';
async function refresh() {
  let d;
  try {
    const ctrl = new AbortController();
    const t = setTimeout(() => ctrl.abort(), 15000);
    const resp = await fetch('api/status', { signal: ctrl.signal });
    clearTimeout(t);
    d = tidyText(await resp.json());
    // A page left open keeps its old code while the data moves on: after an
    // update, load the new page rather than draw new data with old code.
    if (d.web_version && d.web_version !== PAGE_VERSION) { location.reload(); return; }
    latestPlanTable = d.plan_table || { columns: [], rows: [] };
    latestStatus = d;
    if (pendingTarget !== null && !zoneTargetBusy) {
      // Done once GridWarm itself is using it (following a thermostat, the
      // saved value is only the fallback and lands first).
      const hz = (d.thermal_zones || []).find(x => x.target_editable && !x.dhw);
      const using = (d.space_heating_settings || {}).target_temp_entity && hz ? Number(hz.target_temp)
                                                                            : Number((d.space_heating_settings || {}).target_temp);
      if (Math.abs(using - pendingTarget) < 0.05) pendingTarget = null;
    }
  } catch (e) {
    document.getElementById('app').innerHTML =
      `<div class="gl">Could not reach GridLock (${esc(e.message || e)}), check the add-on log, or it may still be starting up.</div>`;
    return;
  }
  renderHeaderRight(d);
  const phone = isPhone(), heatPage = phone ? phoneHeat(d) : null;
  const heatSub = phone && d.cop && d.cop.available ? [['gridwarm', 'Heating'], ['cop', 'Efficiency']] : null;
  document.getElementById('app').innerHTML = `
    ${phone ? `<div class="tab-page" data-tab="more">${phoneMore(d)}</div>` : ''}
    <div class="tab-page" data-tab="overview">${phone ? phoneNow(d) : `
      <div class="gl">
        <div class="gl-top">
          <span class="gl-state"><span class="gl-dot" style="background:${dotColor(d.state)}"></span>${d.state}</span>
          <span class="gl-reason">${d.reason}</span>
        </div>
        ${renderFlow(d.flow, isBypass(d.state), d.house, d)}
        <div class="gl-strip">
          <div class="gl-tile"><div class="lbl">Import</div><div class="val num ${priceClass(d.import_p, d.cheap_rate_p)}">${d.import_p.toFixed(1)}p</div>${sparkline(planCol(d.plan_table, 'import_p').slice(0, 24), 'var(--amber)')}</div>
          <div class="gl-tile"><div class="lbl">Export</div><div class="val num" style="color:var(--cyan)">${d.export_p.toFixed(1)}p</div>${sparkline(planCol(d.plan_table, 'export_p').slice(0, 24), 'var(--cyan)')}</div>
          <div class="gl-tile" title="${d.net_today_calc_import === null || d.net_today_calc_import === undefined ? '' : `GridLock's own estimate (calculated, not billing data): import £${Number(d.net_today_calc_import).toFixed(2)} · export £${Number(d.net_today_calc_export).toFixed(2)}`}"><div class="lbl">Today net</div><div class="val num" style="color:${Number(d.net_today) <= 0 ? 'var(--green)' : 'var(--amber)'}">£${d.net_today}</div>${sparkline((d.daily_cost_history || []).slice(-14).map(p => p.cost), 'var(--amber)')}</div>
          <div class="gl-tile" title="${d.savings_today === null || d.savings_today === undefined ? '' : `Today: £${Number(d.savings_today).toFixed(2)} · Month: £${Number(d.savings_month).toFixed(2)}`}"><div class="lbl">Saved (7d)</div>${d.savings_week === null || d.savings_week === undefined
            ? '<div class="val" style="color:var(--dim);font-size:14px">learning...</div>'
            : `<div class="val num" style="color:${Number(d.savings_week) >= 0 ? 'var(--green)' : 'var(--amber)'}">£${Number(d.savings_week).toFixed(2)}</div>`}${sparkline((d.daily_savings_history || []).slice(-14).map(p => p.saved), 'var(--green)')}</div>
          <div class="gl-tile"><div class="lbl">Plan cost ${Math.round(planCol(d.plan_table, 'slot').length / 2)}h</div><div class="val num" style="color:${Number(d.plan_cost_24h) <= 0 ? 'var(--green)' : 'var(--amber)'}">£${Number(d.plan_cost_24h).toFixed(2)}</div>${sparkline(planCol(d.plan_table, 'total_gbp'), 'var(--cyan)')}</div>
          <div class="gl-tile"><div class="lbl">Best tariff</div><div class="val" style="font-size:16px">${d.best_tariff}</div></div>
          <div class="gl-tile"><div class="lbl">EV planned</div><div class="val num" style="color:var(--cyan)">${d.ev_planned_kwh} kWh</div></div>
          ${renderEvTiles(d.evs, d.ev_charge_assist)}
        </div>
        <div class="gl-bar">
          <div class="lbl"><span>Battery ${Math.round(d.soc)}%</span><span>target ${Math.round(d.target)}%</span></div>
          <div class="gl-track">
            <div class="gl-fill" style="width:${d.soc}%"></div>
            <div class="gl-target" style="left:${d.target}%"></div>
          </div>
        </div>
      </div>
      ${isBypass(d.state) ? `<div class="gl-bypass-banner">Bypass on: ${esc(d.reason)}</div>` : ''}
      ${renderLoadManagement(d.load_mgmt)}
      ${renderEvHistory(d.evs)}
      <div class="gl-wrap">
        <div style="display:flex;justify-content:space-between;align-items:center">
          <div class="gl-h" style="margin:0">Next up</div>
          ${d.state ? actionPill(d.state) : ''}
        </div>
        ${d.plan_summary ? `<div class="gl-sub">${esc(d.plan_summary)}</div>` : ''}
        <div class="gl-scroll gl-scroll-mini">${renderPlanTable(d.plan_table, { limit: 8, cheapP: d.cheap_rate_p })}</div>
        <button class="gl-more-btn" onclick="selectTab('plan')">Full 48 h plan</button>
      </div>`}
    </div>
    <div class="tab-page" data-tab="plan">${phone ? phonePlan(d) : `
      <div class="gl-wrap">
        <div style="display:flex;justify-content:space-between;align-items:center;flex-wrap:wrap;gap:8px">
          <div class="gl-h" style="margin:0">30-minute action tape, full 48h plan</div>
          <button class="gl-more-btn" style="width:auto;padding:8px 16px;margin:0" onclick="downloadPlanCsv()" ${(d.plan_table && d.plan_table.rows || []).length ? '' : 'disabled'}>Download CSV</button>
        </div>
        ${d.plan_summary ? `<div class="gl-sub">${esc(d.plan_summary)}</div>` : ''}
        ${actionLegendHtml()}
        <div class="gl-scroll">${renderPlanTable(d.plan_table, { cheapP: d.cheap_rate_p })}</div>
      </div>
      <div class="gl-wrap">
        <div class="gl-h">Risk profile comparison</div>
        ${renderRisk(d)}
      </div>`}
    </div>
    <div class="tab-page" data-tab="forecast">
      <div class="gl-wrap">
        <div class="gl-h">Forecast</div>
        ${renderForecastLanes(d)}
        <div class="gl-h" style="font-size:15px;margin-top:26px">Power cuts and the battery itself</div>
        ${renderForecastWatch(d)}
      </div>
    </div>
    <div class="tab-page" data-tab="solar">
      ${renderAuthoSolar(d.autho_solar)}
    </div>
    <div class="tab-page" data-tab="flex">
      ${renderFlexLoads(d.flex_loads)}
    </div>
    <div class="tab-page" data-tab="cop">${heatSub ? phSub(heatSub) : ''}
      ${renderCop(d.cop)}
    </div>
    <div class="tab-page" data-tab="notify">
      ${renderNotify(d.notify)}
      <div class="gl-wrap"><div class="gl-h">Phone app</div>
        <div class="gl-sub">The GridLock app talks to GridLock directly, not through Home Assistant. Pair it with this address and key. Anyone with the key can see and control GridLock from your network, so keep it to yourself.</div>
        <div id="app-pairing" class="gl-sub" style="margin-top:8px"><button class="gl-btn-sm" onclick="showAppPairing()">Show address and key</button></div></div>
    </div>
    <div class="tab-page" data-tab="billing">${phone ? phSub([['billing', 'Billing'], ['tariffs', 'Tariffs']]) : ''}
      <div class="gl-wrap">
        <div class="gl-h">Daily cost history</div>
        <div class="gl-sub">Real grid spend per day (last 28), green bars are days you netted a credit, amber are days you paid, companion to the Saved (7d) tile on Overview.</div>
        ${renderDailyCostChart(d.daily_cost_history)}
        ${d.plan_accuracy ? `<div class="gl-sub" style="margin-top:10px">Plan accuracy (${esc(ukDate(String(d.plan_accuracy.date)))}): predicted <b style="color:var(--ink)">£${Number(d.plan_accuracy.forecast).toFixed(2)}</b>, actual <b style="color:var(--ink)">£${Number(d.plan_accuracy.actual).toFixed(2)}</b>, the plan's own morning forecast against what actually happened, no invented score.</div>` : ''}
      </div>
      ${renderSupplierBill(d.supplier_bill)}
      <div class="gl-wrap">
        <div class="gl-h">Bill reconciliation</div>
        <div class="gl-sub">GridLock's own estimate (the grid meter's kWh × the rate in force at the time) against your supplier's own figures for the same day: its running cost today on Octopus, or the smart meter's half-hours at its own rates the day after on EDF. Near-zero bars mean the two agree.</div>
        ${d.bill_month_to_date ? `<div class="gl-grid" style="margin-bottom:12px">
          <div class="gl-tile"><div class="lbl">This month, bill</div><div class="val num">£${Number(d.bill_month_to_date.bill_total).toFixed(2)}</div></div>
          <div class="gl-tile"><div class="lbl">This month, estimate</div><div class="val num">£${Number(d.bill_month_to_date.estimate_total).toFixed(2)}</div></div>
        </div>` : ''}
        ${renderBillReconciliationChart(d.bill_reconciliation_history)}
        <div style="margin-top:14px">${renderBillBreakdown(d.bill_breakdown)}</div>
      </div>
    </div>
    <div class="tab-page" data-tab="circuits">
      <div class="gl-wrap">
        <div class="gl-h">Power circuits</div>
        <div class="gl-sub">Live draw for the EV charger plus anything tagged with the "GridLock Power" label in Home Assistant, each one is also subtracted from the whole-house learning above and forecast in its own right, so a labelled circuit's own pattern doesn't get smeared into the general baseline. This tab only shows up once at least one circuit is detected.</div>
        ${renderCircuits(d.circuits)}
      </div>
      <div class="gl-wrap">
        <div class="gl-h">Daily energy, last 28 days</div>
        <div class="gl-sub">One chart per circuit, so a spike or a day off is easy to spot.</div>
        ${renderCircuitHistoryCharts(d.circuits, d.circuit_history)}
      </div>
    </div>
    <div class="tab-page" data-tab="gridwarm">${heatSub ? phSub(heatSub) : ''}
      <div class="gl-wrap">${heatPage || `
        <div style="display:flex;justify-content:space-between;align-items:flex-start;gap:12px;flex-wrap:wrap">
          <div class="gl-h">GridWarm</div>
          ${renderGridwarmModeToggle(d.gridwarm_control_mode)}
        </div>
        <div class="gl-sub">Runs the heat pump slowly for hours at the coolest water that keeps the house at target, checked every 5 minutes against the room and the weather forecast. Read only just predicts; Active sends the commands.${d.engine_version ? ` <span style="opacity:.6">engine v${esc(String(d.engine_version))}</span>` : ''}</div>
        ${renderHouseHero(d)}
        ${renderRoomValves(d.room_valves)}
        ${gwHasSchedule(d) ? renderHeatpumpSummary(d) : `${renderHotWaterHero(d)}
        <div class="gl-h" style="margin-top:18px;font-size:13px">All zones</div>
        ${d.thermal_plan_summary ? `<div class="gl-sub" style="color:var(--ink)">${esc(d.thermal_plan_summary)}</div>` : ''}
        ${renderThermalZones(d.thermal_zones)}
        ${renderHotWaterDraws(d.hot_water_draws)}`}`}
        <div class="gw-folds"><div id="gl-sh-host">${d.space_heating_settings ? renderSpaceHeatingSettings(d.space_heating_settings) : ''}</div>
        <div id="gl-hw-host">${renderHotWaterSettings(d.hot_water_settings)}</div>
        ${renderHeatpumpDiagnostics(d.heatpump_diagnostics)}</div>
      </div>
    </div>
    <div class="tab-page" data-tab="warranty">
      ${renderWarranties(d.warranties)}
    </div>
    <div class="tab-page" data-tab="tariffs">${phone ? phSub([['billing', 'Billing'], ['tariffs', 'Tariffs']]) : ''}
      <div class="gl-wrap">
        <div class="gl-h">Tariff comparison</div>
        <div class="gl-sub">Estimated cost over the same plan horizon, each tariff re-optimised under your active strategy (<b style="color:var(--ink)">${esc(d.mode_active)}</b>), not just today's rates re-applied to today's plan.</div>
        ${renderTariffCompare(d.compare_results, d.best_tariff)}
      </div>
      <div class="gl-wrap">
        <div class="gl-h">Real 30-day tariff backtest</div>
        <div class="gl-sub">What each tariff's own real rate structure would actually have cost, applied to what you genuinely used and exported each day, not a re-optimised plan. Builds up one real day at a time; a tariff with fewer real days behind it (shown per row) is a thinner sample than one that's been tracked the whole month.</div>
        ${renderTariffBacktest(d.tariff_backtest_totals, d.tariff_backtest_days)}
      </div>
      ${renderEvSchedule(d.ev_schedule)}
      ${renderAxle(d.axle)}
      ${d.edf_perks ? `<div class="gl-wrap">
        <div class="gl-h">EDF perks</div>
        ${renderEdfPerks(d.edf_perks)}
      </div>` : `<div class="gl-wrap">
        <div class="gl-h">Saving sessions</div>
        ${renderSavingSessions(d.saving_joined, d.saving_available)}
      </div>`}
    </div>
    <div class="tab-page" data-tab="entities">
      <div class="gl-wrap">
        <div class="gl-h">Discovered entities</div>
        ${renderEntityCards(d.entities, d.weather)}
      </div>
    </div>
    <div class="tab-page" data-tab="log">
      <div class="gl-wrap">
        <div class="gl-h">Decision log, what changed, and why</div>
        <div class="gl-scroll">${renderLog(d.log_entries)}</div>
      </div>
    </div>
  `;
  phoneTables(document.getElementById('app'));
  // The Circuits tab only makes sense once something's actually
  // detected - the nav button lives outside this template (it's part
  // of the static page shell, not re-rendered every refresh), so its
  // visibility has to be toggled here instead of just conditionally
  // included above. If it disappears (last label removed) while it was
  // the active tab, fall back to Overview rather than leaving the user
  // stuck on a tab with no way back to it.
  const hasCircuits = !!(d.circuits && d.circuits.length);
  document.getElementById('gl-nav-circuits').style.display = hasCircuits ? '' : 'none';
  if (!hasCircuits && currentTab === 'circuits') {
    currentTab = 'overview';
  }
  // GridWarm tab only makes sense once a heat pump zone is actually
  // configured - same on-demand nav visibility pattern as Circuits above.
  const hasGridwarm = !!(d.thermal_zones && d.thermal_zones.length) || !!d.space_heating_settings;
  fillGridwarmDatalists();
  document.getElementById('gl-nav-gridwarm').style.display = hasGridwarm ? '' : 'none';
  document.getElementById('ph-tab-heat').style.display = hasGridwarm ? '' : 'none';
  document.getElementById('gl-nav-cop').style.display = (d.cop && d.cop.available) ? '' : 'none';
  if (!hasGridwarm && currentTab === 'gridwarm') {
    currentTab = 'overview';
  }
  selectTab(currentTab);
}
refresh();
// No polling while the tab is hidden; catch up as soon as it's shown.
setInterval(() => { if (!document.hidden) refresh(); }, 30000);
PHONE_MQ.addEventListener('change', refresh);
document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
</script>
</body></html>
"""


# The house picture on the Overview (rendered by tools/house/render_house.py)
# and where its wires and labels go, in the picture's own pixels.
ASSETS_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "assets")


def load_house():
    try:
        with open(os.path.join(ASSETS_DIR, "house.json")) as f:
            data = json.load(f)
        data["v"] = int(os.path.getmtime(os.path.join(ASSETS_DIR, "house.webp")))
        return data
    except (OSError, ValueError):
        return None


HOUSE = load_house()

# This file's own version: the page carries it, and reloads itself when the
# status reports a newer one (after an add-on update).
WEB_VERSION = str(int(os.path.getmtime(os.path.abspath(__file__))))
PAGE = PAGE.replace("__WEB_VERSION__", WEB_VERSION)


class Handler(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("", "/"):
            self._send(200, PAGE.encode(), "text/html; charset=utf-8")
        elif path.endswith("/assets/house.webp"):
            try:
                with open(os.path.join(ASSETS_DIR, "house.webp"), "rb") as f:
                    body = f.read()
            except OSError:
                self._send(404, b"not found", "text/plain")
                return
            # Versioned by the page (?v=mtime), so it can be cached for good.
            self.send_response(200)
            self.send_header("Content-Type", "image/webp")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(body)
        elif "/assets/fonts/" in path and path.endswith(".woff2"):
            name = os.path.basename(path)
            if not re.fullmatch(r"IBMPlex[A-Za-z]+(-\d+)?\.woff2", name):
                self._send(404, b"not found", "text/plain")
                return
            try:
                with open(os.path.join(ASSETS_DIR, "fonts", name), "rb") as f:
                    body = f.read()
            except OSError:
                self._send(404, b"not found", "text/plain")
                return
            self.send_response(200)
            self.send_header("Content-Type", "font/woff2")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "public, max-age=31536000, immutable")
            self.end_headers()
            self.wfile.write(body)
        elif path.endswith("/bill-report") or path.endswith("/bill-report.csv"):
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            to = (query.get("to") or [""])[0]
            to = to if re.fullmatch(r"\d{4}-\d{2}-\d{2}", to) else None
            data = bill_report.load(ENGINE_DIR)
            if path.endswith(".csv"):
                kind = (query.get("kind") or ["bills"])[0]
                body = bill_report.csv_text(data, kind, to)
                if body is None:
                    self._send(404, b"unknown kind", "text/plain")
                    return
                name = f"electricity-{kind}{'-' + to if to else ''}.csv"
                self.send_response(200)
                self.send_header("Content-Type", "text/csv; charset=utf-8")
                self.send_header("Content-Disposition", f'attachment; filename="{name}"')
                self.send_header("Content-Length", str(len(body.encode())))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body.encode())
            else:
                self._send(200, bill_report.report_html(data, to).encode(), "text/html; charset=utf-8")
        elif path.endswith("/api/status"):
            self._send(200, json.dumps(build_status()).encode(), "application/json")
        elif path.endswith("/api/gridwarm-entities"):
            self._handle_gridwarm_entities()
        elif path.endswith("/api/flex-entities"):
            self._handle_flex_entities()
        elif path.endswith("/api/app-pairing"):
            self._send(200, json.dumps({"port": APP_PORT, "key": app_key()}).encode(), "application/json")
        elif path.endswith("/api/notify-services"):
            self._send(200, json.dumps({"services": ha_notify_services()}).encode(), "application/json")
        elif path.endswith("/api/autho-solar/day"):
            query = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
            date = (query.get("date") or [""])[0]
            day = autho_solar_day(date) if re.fullmatch(r"\d{4}-\d{2}-\d{2}", date) else None
            if day is None:
                self._send(404, json.dumps({"error": "no data for that day"}).encode(), "application/json")
            else:
                self._send(200, json.dumps(day).encode(), "application/json")
        else:
            self._send(404, b"not found", "text/plain")

    def do_POST(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path.endswith("/api/mode"):
            self._handle_mode()
        elif path.endswith("/api/gridwarm-pause"):
            self._handle_gridwarm_pause()
        elif path.endswith("/api/gridwarm-mode"):
            self._handle_gridwarm_mode()
        elif path.endswith("/api/gridwarm-rename-zone"):
            self._handle_gridwarm_rename_zone()
        elif path.endswith("/api/gridwarm-target"):
            self._handle_gridwarm_target()
        elif path.endswith("/api/gridwarm-room-target"):
            self._handle_gridwarm_room_target()
        elif path.endswith("/api/gridwarm-settings"):
            self._handle_gridwarm_settings()
        elif path.endswith("/api/gridwarm-hot-water"):
            self._handle_gridwarm_hot_water()
        elif path.endswith("/api/gridwarm-tank-setpoint"):
            self._handle_gridwarm_tank_setpoint()
        elif path.endswith("/api/gridwarm-fix-requirement"):
            self._handle_gridwarm_fix_requirement()
        elif path.endswith("/api/warranty-add"):
            self._handle_warranty_add()
        elif path.endswith("/api/warranty-delete"):
            self._handle_warranty_delete()
        elif path.endswith("/api/ev-schedule"):
            self._handle_ev_schedule()
        elif path.endswith("/api/ev-assist"):
            self._handle_ev_assist()
        elif path.endswith("/api/axle"):
            self._handle_axle()
        elif path.endswith("/api/flex-loads/resume"):
            self._handle_flex_loads(resume=True)
        elif path.endswith("/api/flex-loads"):
            self._handle_flex_loads()
        elif path.endswith("/api/autho-solar"):
            self._handle_autho_solar()
        elif path.endswith("/api/edf-flextras"):
            self._handle_edf_flextras()
        elif path.endswith("/api/cop-settings"):
            self._handle_cop_settings()
        elif path.endswith("/api/notify-settings"):
            self._handle_notify_settings()
        elif path.endswith("/api/notify-test"):
            self._handle_notify_test()
        else:
            self._send(404, b"not found", "text/plain")

    def _handle_mode(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            mode = str(body.get("mode", "")).lower()
            if mode not in VALID_MODES:
                self._send(400, json.dumps(
                    {"error": f"mode must be one of {VALID_MODES}"}).encode(),
                    "application/json")
                return
            ha_call_service("input_select/select_option",
                            "input_select.gridlock_mode_override", option=mode)
            self._send(200, json.dumps({"ok": True, "mode": mode}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_pause(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            entity = str(body.get("pause_helper", ""))
            paused = bool(body.get("paused"))
            # Only ever GridWarm's own auto-created pause helpers - this
            # endpoint must not become a general "flip any input_boolean"
            # proxy just because the payload shape would allow it.
            if not entity.startswith("input_boolean.gridlock_gridwarm_control_"):
                self._send(400, json.dumps({"error": "not a GridWarm pause helper"}).encode(),
                           "application/json")
                return
            try:
                ha_call_service(f"input_boolean/turn_{'off' if paused else 'on'}", entity)
            except urllib.error.HTTPError:
                # Not a real helper -- the engine's set_state fallback for
                # a zone whose helper was never created in HA. Write the
                # state directly so Pause still works out of the box.
                current = (ha_get_all_states().get(entity) or {}).get("attributes") or {}
                ha_set_state(entity, "off" if paused else "on", current)
            self._send(200, json.dumps({"ok": True}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_mode(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            mode = str(body.get("mode", "")).lower()
            if mode not in ("read_only", "active"):
                self._send(400, json.dumps({"error": "mode must be read_only or active"}).encode(),
                           "application/json")
                return
            try:
                ha_call_service("input_select/select_option",
                                "input_select.gridlock_gridwarm_mode", option=mode)
            except urllib.error.HTTPError:
                # The engine's virtual stand-in (packages/gridlock.yaml not
                # loaded yet) -- no select service exists for it, so write
                # the state directly. This is why ACTIVE "did nothing".
                current = (ha_get_all_states().get("input_select.gridlock_gridwarm_mode") or {}).get("attributes") or {}
                ha_set_state("input_select.gridlock_gridwarm_mode", mode, current)
            self._send(200, json.dumps({"ok": True, "mode": mode}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_target(self):
        """The dashboard zone's target lives in gridwarm_settings.json --
        GridLock owns it, no HA helper involved."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                value = float(body.get("value"))
            except (TypeError, ValueError):
                self._send(400, json.dumps({"error": "value must be a number"}).encode(),
                           "application/json")
                return
            # Sanity bounds for a room setpoint -- a typo like 200 must
            # not reach a heating device, and anything below a frost
            # floor is a mistake, not a preference.
            if not 5.0 <= value <= 30.0:
                self._send(400, json.dumps({"error": "target must be between 5 and 30 °C"}).encode(),
                           "application/json")
                return
            saved = load_gridwarm_settings()
            saved["target_temp"] = value
            save_gridwarm_settings(space_heating_diff(saved))
            # Following a room thermostat: the −/+ writes back to it, so
            # the two never disagree (the saved value is the fallback).
            ent = merge_space_heating_settings(saved).get("target_temp_entity")
            if ent and str(ent).startswith("climate."):
                ha_call_service("climate/set_temperature", ent, temperature=value)
            self._send(200, json.dumps({"ok": True, "value": value}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_room_target(self):
        """One room valve's target: saved with the room, and written to the
        thermostat it follows. Only for a valve that's in the settings."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                value = float(body.get("value"))
            except (TypeError, ValueError):
                value = float("nan")
            if not 5.0 <= value <= 30.0:
                self._send(400, json.dumps({"error": "target must be between 5 and 30 °C"}).encode(),
                           "application/json")
                return
            merged = merge_space_heating_settings(load_gridwarm_settings())
            room = next((r for r in merged["room_valves"] if r["valve"] == body.get("valve")), None)
            if room is None:
                self._send(400, json.dumps({"error": "that room isn't in the settings"}).encode(),
                           "application/json")
                return
            room["target"] = value
            save_gridwarm_settings(space_heating_diff(merged))
            if room["target_entity"]:
                ha_call_service("climate/set_temperature", room["target_entity"], temperature=value)
            self._send(200, json.dumps({"ok": True, "value": value}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_settings(self):
        """Save the whole space heating form. {"reset": true} wipes back
        to the defaults. Validation/clamping is core.space_heating's --
        the same merge the engine applies when it reads the file, so what
        the UI shows after a save is exactly what the engine will run."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                self._send(400, json.dumps({"error": "expected an object"}).encode(), "application/json")
                return
            if body.get("reset"):
                merged = merge_space_heating_settings({})
            else:
                merged = merge_space_heating_settings(body)
            save_gridwarm_settings(space_heating_diff(merged))
            self._send(200, json.dumps({"ok": True, "settings": merged}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_tank_setpoint(self):
        """The hot water tank's everyday temperature, written straight to
        the unit's own DHW setpoint (the entity configured as the tank's
        target). Bounded: below 40 °C a tank can't give a shower worth
        having, above 60 °C is the legionella cycle's job, not daily use."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                value = float(body.get("value"))
            except (TypeError, ValueError):
                self._send(400, json.dumps({"error": "value must be a number"}).encode(), "application/json")
                return
            if not 40.0 <= value <= 60.0:
                self._send(400, json.dumps({"error": "tank temperature must be between 40 and 60 °C"}).encode(),
                           "application/json")
                return
            entity = merge_space_heating_settings(load_gridwarm_settings())["hot_water"].get("target_temp_entity")
            if not entity:
                self._send(400, json.dumps({"error": "no tank setpoint entity configured"}).encode(),
                           "application/json")
                return
            ha_call_service("number/set_value", entity, value=round(value))
            self._send(200, json.dumps({"ok": True, "value": round(value)}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_hot_water(self):
        """Partial update of the hot water zone's settings -- each field
        saves as it's changed. {"reset": true} restores the defaults."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                self._send(400, json.dumps({"error": "expected an object"}).encode(), "application/json")
                return
            saved = load_gridwarm_settings()
            if body.get("reset"):
                saved["hot_water"] = {}
            else:
                hw = saved.get("hot_water") if isinstance(saved.get("hot_water"), dict) else {}
                hw.update(body)
                saved["hot_water"] = hw
            merged = merge_space_heating_settings(saved)
            save_gridwarm_settings(space_heating_diff(merged))
            self._send(200, json.dumps({"ok": True, "hot_water": merged["hot_water"]}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_flex_entities(self):
        """Switches, and power sensors, for the Flex loads pickers."""
        try:
            states = ha_get_all_states()
            ids = sorted(states)

            def is_power(st):
                a = st.get("attributes") or {}
                return a.get("device_class") == "power" or a.get("unit_of_measurement") in ("W", "kW")
            out = {"switch": [e for e in ids if e.split(".")[0] in ("switch", "input_boolean")],
                   "power": [e for e in ids if e.startswith("sensor.") and is_power(states[e])],
                   "names": {e: ((states[e].get("attributes") or {}).get("friendly_name") or e) for e in ids
                             if e.split(".")[0] in ("switch", "input_boolean", "sensor")}}
            self._send(200, json.dumps(out).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001 - surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_notify_settings(self):
        """Notifications page: the phone, important alerts on/off, the evening summary and its time."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                self._send(400, json.dumps({"error": "expected an object"}).encode(), "application/json")
                return
            saved = save_notify_settings({**load_notify_settings(), **body})
            self._send(200, json.dumps({"ok": True, "settings": saved}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_notify_test(self):
        """A test message to the chosen phone."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            svc = core_summary.clean_settings({"service": (body or {}).get("service")})["service"]
            if not svc:
                self._send(400, json.dumps({"error": "pick a phone first"}).encode(), "application/json")
                return
            ha_service(svc.replace(".", "/", 1), title="GridLock",
                       message="Test message: GridLock can reach this phone.")
            self._send(200, json.dumps({"ok": True}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_cop_settings(self):
        """COP tab settings: gas price, boiler efficiency, the meter allowance,
        season start month and the name on the share card."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                self._send(400, json.dumps({"error": "expected an object"}).encode(), "application/json")
                return
            saved = save_cop_settings({**load_cop_settings(), **body})
            self._send(200, json.dumps({"ok": True, "settings": saved}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_edf_flextras(self):
        """Flextras free-hour auto-booking: {"auto_book": bool, "start": "HH:00"}."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            if not isinstance(body, dict):
                self._send(400, json.dumps({"error": "expected an object"}).encode(), "application/json")
                return
            saved = save_flextras_settings({**load_flextras_settings(), **body})
            self._send(200, json.dumps({"ok": True, "settings": saved}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_flex_loads(self, resume=False):
        """Save the Flex loads tab (the full list of loads), or lift a
        manual pause (resume)."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            settings = load_flex_settings()
            if resume:
                lid = str(body.get("id") or "")
                if lid not in {l["id"] for l in settings["loads"]}:
                    self._send(400, json.dumps({"error": "unknown load"}).encode(), "application/json")
                    return
                settings["resume"][lid] = datetime.now(timezone.utc).isoformat()
            else:
                loads = body.get("loads")
                if not isinstance(loads, list) or len(loads) > core_flex.MAX_LOADS:
                    self._send(400, json.dumps({"error": f"up to {core_flex.MAX_LOADS} loads"}).encode(), "application/json")
                    return
                used = set()
                for item in loads:
                    if isinstance(item, dict):
                        if not item.get("id"):
                            item["id"] = os.urandom(4).hex()
                        sw = str(item.get("switch") or "")
                        if sw and sw in used:
                            self._send(400, json.dumps({"error": f"{sw} is picked for two loads"}).encode(), "application/json")
                            return
                        used.add(sw)
                settings["loads"] = loads
            saved = save_flex_settings(settings)
            self._send(200, json.dumps({"ok": True, "settings": saved}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001 - surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_entities(self):
        """Entity ids grouped for the form's datalists -- fetched once
        when the form is opened, not on every status poll (a controller's
        raw register dump alone can be a few hundred entities)."""
        try:
            states = ha_get_all_states()
            ids = sorted(states)
            temperature = sorted(e for e, st in states.items()
                                 if e.startswith("climate.")
                                 or (st.get("attributes") or {}).get("device_class") == "temperature")
            out = {"any": ids,
                   "temperature": temperature,
                   "switch": [e for e in ids if e.split(".")[0] in ("switch", "input_boolean")],
                   "select": [e for e in ids if e.split(".")[0] in ("select", "input_select")],
                   "number": [e for e in ids if e.split(".")[0] in ("number", "input_number")],
                   "sensor": [e for e in ids if e.startswith("sensor.")],
                   "weather": [e for e in ids if e.startswith("weather.")],
                   "climate": [e for e in ids if e.startswith("climate.")],
                   "names": {e: ((st.get("attributes") or {}).get("friendly_name") or e)
                             for e, st in states.items()}}
            self._send(200, json.dumps(out).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_fix_requirement(self):
        """Put one of the zone's own preconditions right -- the exact
        write the user would otherwise do by hand in HA. Restricted to
        entities actually listed in the saved preconditions (never an
        arbitrary entity from the payload), and to the domains whose
        "set to this state" is unambiguous."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            entity = str(body.get("entity", ""))
            wanted = str(body.get("state", "")).strip()
            allowed = {r["entity"]: r["state"]
                       for r in merge_space_heating_settings(load_gridwarm_settings())["control_requires"]}
            if entity not in allowed or allowed[entity].strip().lower() != wanted.lower():
                self._send(400, json.dumps({"error": "not one of this zone's preconditions"}).encode(),
                           "application/json")
                return
            domain = entity.split(".")[0]
            if domain in ("switch", "input_boolean") and wanted.lower() in ("on", "off"):
                ha_call_service(f"{domain}/turn_{wanted.lower()}", entity)
            elif domain in ("select", "input_select"):
                ha_call_service(f"{domain}/select_option", entity, option=wanted)
            else:
                self._send(400, json.dumps(
                    {"error": f"can't set a {domain} entity to '{wanted}' from here, do it in HA"}).encode(),
                    "application/json")
                return
            self._send(200, json.dumps({"ok": True}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_gridwarm_rename_zone(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            zone_key = str(body.get("zone", ""))
            display_name = str(body.get("display_name", "")).strip()[:60]
            # zone_key must be one of gridlock.py's OWN real zone names --
            # this only ever stores a cosmetic override, never an
            # arbitrary key, so a garbage/stale name can't linger forever
            # pointing at nothing.
            states = ha_get_all_states()
            thermal = states.get("sensor.gridlock_gridwarm") or {}
            real_names = {z["name"] for z in thermal.get("attributes", {}).get("zones") or []}
            if zone_key not in real_names:
                self._send(400, json.dumps({"error": "unknown zone"}).encode(), "application/json")
                return
            save_zone_name(zone_key, display_name)
            self._send(200, json.dumps({"ok": True, "zone": zone_key,
                                        "display_name": display_name}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_warranty_add(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            name = str(body.get("name", "")).strip()[:60]
            install_date = str(body.get("install_date", "")).strip()
            if not name:
                self._send(400, json.dumps({"error": "name is required"}).encode(), "application/json")
                return
            if install_date and parse_install_date(install_date) is None:
                self._send(400, json.dumps(
                    {"error": "install_date must be DD-MM-YYYY or YYYY-MM-DD"}).encode(),
                    "application/json")
                return
            try:
                warranty_years = float(body.get("warranty_years", 10))
            except (TypeError, ValueError):
                self._send(400, json.dumps({"error": "warranty_years must be a number"}).encode(),
                           "application/json")
                return
            entry = {"name": name, "install_date": install_date or None,
                     "warranty_years": warranty_years}
            # Both optional -- only a genuine battery entry sets a
            # throughput cap; leaving either blank keeps this component
            # a plain calendar countdown.
            if body.get("throughput_cap_mwh") not in (None, ""):
                try:
                    entry["throughput_cap_mwh"] = float(body["throughput_cap_mwh"])
                except (TypeError, ValueError):
                    self._send(400, json.dumps(
                        {"error": "throughput_cap_mwh must be a number"}).encode(), "application/json")
                    return
            if body.get("capacity_retention_pct") not in (None, ""):
                try:
                    entry["capacity_retention_pct"] = float(body["capacity_retention_pct"])
                except (TypeError, ValueError):
                    self._send(400, json.dumps(
                        {"error": "capacity_retention_pct must be a number"}).encode(), "application/json")
                    return
            entries = [e for e in load_warranty_entries() if e.get("name") != name]
            entries.append(entry)
            save_warranty_entries(entries)
            self._send(200, json.dumps({"ok": True, "entry": entry}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_warranty_delete(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            name = str(body.get("name", ""))
            entries = [e for e in load_warranty_entries() if e.get("name") != name]
            save_warranty_entries(entries)
            self._send(200, json.dumps({"ok": True}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_ev_schedule(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            try:
                hours = float(body.get("daily_charge_hours", 0) or 0)
            except (TypeError, ValueError):
                self._send(400, json.dumps(
                    {"error": "daily_charge_hours must be a number"}).encode(), "application/json")
                return
            # 0 is a valid explicit "off"; anything else below half an
            # hour is almost certainly a typo (e.g. scientific notation
            # like "1e-9") rather than a genuine setting - a bare 0-24
            # range check let exactly that through and get saved for
            # real. Server-side mirror of the same check in
            # saveEvSchedule() above, since this endpoint isn't only
            # ever reached through that form.
            if hours < 0 or hours > 24 or (0 < hours < 0.5):
                self._send(400, json.dumps(
                    {"error": "daily_charge_hours must be 0 (off) or between 0.5 and 24"}).encode(),
                    "application/json")
                return
            try:
                notify_p = float(body.get("high_price_notify_p", 15.0))
            except (TypeError, ValueError):
                self._send(400, json.dumps(
                    {"error": "high_price_notify_p must be a number"}).encode(), "application/json")
                return
            settings = {**load_ev_schedule_settings(),
                        "daily_charge_hours": hours, "high_price_notify_p": notify_p}
            save_ev_schedule_settings(settings)
            self._send(200, json.dumps({"ok": True, **settings}).encode(), "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_ev_assist(self):
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            settings = {**load_ev_schedule_settings(), "charge_assist": bool(body.get("enabled"))}
            save_ev_schedule_settings(settings)
            self._send(200, json.dumps({"ok": True, "charge_assist": settings["charge_assist"]}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_axle(self):
        """Save the Axle card: a new key replaces the old one, a blank key
        keeps it, clear_key removes it (which turns Axle off)."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            settings = load_axle_settings()
            key = body.get("api_key")
            if body.get("clear_key"):
                settings.pop("api_key", None)
            elif isinstance(key, str) and key.strip():
                key = key.strip()
                if key.lower().startswith("bearer "):
                    key = key[7:].strip()
                settings["api_key"] = key
            if "rate_gbp" in body:
                try:
                    rate = float(body["rate_gbp"])
                except (TypeError, ValueError):
                    rate = -1
                if not 0 <= rate <= 5:
                    self._send(400, json.dumps(
                        {"error": "Event rate must be between £0 and £5 per kWh"}).encode(), "application/json")
                    return
                settings["rate_gbp"] = rate
            save_axle_settings(settings)
            self._send(200, json.dumps({"ok": True, "has_key": bool(settings.get("api_key"))}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001, surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _handle_autho_solar(self):
        """Save the Solar tab's settings: a new key replaces the old one, a
        blank key keeps it, clear_key removes it (which turns it off)."""
        try:
            length = int(self.headers.get("Content-Length", 0) or 0)
            body = json.loads(self.rfile.read(length) or b"{}")
            settings = load_autho_solar_settings()
            key = body.get("api_key")
            if body.get("clear_key"):
                settings.pop("api_key", None)
            elif isinstance(key, str) and key.strip():
                key = key.strip()
                if key.lower().startswith("bearer "):
                    key = key[7:].strip()
                settings["api_key"] = key
            if body.get("mode") in ("compare", "plan"):
                settings["mode"] = body["mode"]
            if body.get("plan_case") in ("p50", "p10"):
                settings["plan_case"] = body["plan_case"]
            if isinstance(body.get("site_id"), str):
                settings["site_id"] = body["site_id"].strip() or None
            save_autho_solar_settings(settings)
            self._send(200, json.dumps({"ok": True, "has_key": bool(settings.get("api_key"))}).encode(),
                       "application/json")
        except Exception as exc:  # noqa: BLE001 - surface it to the caller, don't crash the server
            self._send(500, json.dumps({"error": str(exc)}).encode(), "application/json")

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        # The page's JS is embedded in this HTML (no separate .js file),
        # so any browser caching of it silently serves stale code after
        # an update - no visible sign anything's wrong, just old bugs
        # that look like they were never fixed.
        self.send_header("Cache-Control", "no-store, no-cache, must-revalidate")
        self.send_header("Pragma", "no-cache")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


# ---- the phone app's API -------------------------------------------------------
# The same data and controls as the dashboard, on their own port (the add-on
# maps it to the host), for the GridLock phone app to talk to directly rather
# than through Home Assistant. Every request needs the app key: made once,
# kept in the engine folder (not world-readable), shown on the Notifications
# page (behind HA's own login) for pairing.
APP_PORT = 8098
APP_KEY_PATH = os.path.join(ENGINE_DIR, "app_key.txt")


def app_key():
    try:
        with open(APP_KEY_PATH) as f:
            key = f.read().strip()
        if len(key) >= 24:
            return key
    except OSError:
        pass
    import secrets
    key = secrets.token_urlsafe(32)
    fd = os.open(APP_KEY_PATH, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write(key)
    return key


class AppHandler(Handler):
    """Handler, behind the app key; no dashboard page, no pairing details."""

    def _authorised(self):
        import hmac
        got = self.headers.get("Authorization", "")
        ok = got.startswith("Bearer ") and hmac.compare_digest(got[7:].strip().encode(), app_key().encode())
        if not ok:
            self._send(401, json.dumps({"error": "app key needed"}).encode(), "application/json")
        return ok

    def _blocked(self):
        path = self.path.split("?", 1)[0].rstrip("/")
        if path in ("", "/") or path.endswith("/api/app-pairing"):
            self._send(404, b"not found", "text/plain")
            return True
        return False

    def do_GET(self):
        if self._authorised() and not self._blocked():
            super().do_GET()

    def do_POST(self):
        if self._authorised() and not self._blocked():
            super().do_POST()

    def log_message(self, fmt, *args):   # no per-request noise in the add-on log
        pass


def _serve_app():
    try:
        app_key()
        with socketserver.ThreadingTCPServer(("0.0.0.0", APP_PORT), AppHandler) as httpd:
            httpd.daemon_threads = True
            httpd.serve_forever()
    except OSError as exc:
        print(f"GridLock app API not started on {APP_PORT}: {exc!r}", file=sys.stderr)


if __name__ == "__main__":
    import threading
    threading.Thread(target=_serve_app, daemon=True).start()
    with socketserver.TCPServer(("0.0.0.0", PORT), Handler) as httpd:
        httpd.serve_forever()
