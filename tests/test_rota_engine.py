"""Rota Watch through the engine with a fake AppDaemon: the pre-heat before
a known block, the heat pump idling through it and resuming after, and the
status sensor and phone messages."""
import json
import types
from datetime import timedelta

from test_engine_smoke import engine, _seed_house, _seed_tank, _set_room  # noqa: F401 -- shared fixture

from core import rota as core_rota

ZONE_SW = "switch.loft_heatpump_controller_water_flow_temperature_control_zone_1"
DHW_SW = "switch.loft_heatpump_controller_power_dhw_t5s"
FLOW = "number.loft_heatpump_controller_set_water_temperature_t1s_zone_1"
TANK_SP = "number.loft_heatpump_controller_set_dhw_tank_temperature_t5s"
ON = ("switch/turn_on", {"target": {"entity_id": ZONE_SW}})
DHW_ON = ("switch/turn_on", {"target": {"entity_id": DHW_SW}})


def _rota(g, state="fail", block_at=None, preheat=True):
    """Rota Watch configured as on the live install, the readiness signal in
    `state`, and the next block (if any) typed into the helper."""
    g.rota_sources = core_rota.clean_triggers(None)
    g.rota_block_hours = 3.5
    g.rota_preheat = preheat
    g.rota_preheat_boost_c = 0.5
    g.rota_target_soc = 100.0
    g._rota_cache = None
    g.states["sensor.readiness_uk_power"] = {
        "state": state, "attributes": {"friendly_name": "Readiness UK power", "rota_block": "G",
                                       "detail": "Rota disconnections announced"}}
    g.states["sensor.readiness_national_grid"] = {"state": "ok", "attributes": {}}
    g.states["input_text.readiness_rota_block"] = {"state": "G", "attributes": {}}
    if block_at is not None:
        g.states["input_datetime.gridlock_rota_next_block"] = {
            "state": block_at.astimezone().strftime("%Y-%m-%d %H:%M:%S"),
            "attributes": {"has_date": True, "has_time": True, "timestamp": block_at.timestamp()}}


def _live_limits(g, **hot_water):
    """The live house: target 19, flow_max 38, gentle-recovery cap 32, tank to 48."""
    hw = {"night_only": False, "night_target": 48.0, "legionella_enabled": False}
    hw.update(hot_water)
    with open(g._dashboard_path("gridwarm_settings.json"), "w") as f:
        json.dump({"target_temp": 19.0, "target_temp_entity": "", "flow_max": 38.0,
                   "recovery_flow_cap": 32.0, "comfort_below": 0.5, "hot_water": hw}, f)


def _flow_writes(g):
    return [kw["value"] for svc, kw in g.calls
            if svc == "number/set_value" and kw["target"]["entity_id"] == FLOW]


def _device_writes(g):
    return sorted(repr(c) for c in g.calls if c[0].split("/")[0] in ("switch", "number", "climate"))


def _zone(g, name):
    return {z["name"]: z for z in g.published["sensor.gridlock_gridwarm"]["attributes"]["zones"]}[name]


# --- pre-heat ---------------------------------------------------------------

def test_preheat_boosts_the_house_in_the_window_within_the_flow_limits(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")                 # at target: the normal plan wants little or nothing
    _live_limits(g)
    now = g.get_now()
    block = now + timedelta(hours=3)
    _rota(g, block_at=block)
    g._publish_thermal_forecast(now)                 # waiting: nothing extra
    assert g._rota_state(now)["phase"] == "waiting"
    g.calls.clear()
    t = block - timedelta(minutes=55)
    g._publish_thermal_forecast(t)
    assert g._rota_state(t)["phase"] == "preheat"
    assert ON in g.calls
    writes = _flow_writes(g)
    assert writes and max(writes) <= 32.0           # the gentle cap, inside flow_max 38
    assert _zone(g, "House")["control"]["rota"] == "preheat"
    # Warm enough (19.7 > 19.5 boost): no more boost needed.
    _set_room(g, "19.7")
    assert g._rota_preheating["House"] is True
    g._publish_thermal_forecast(t + timedelta(minutes=40))
    assert g._rota_preheating["House"] is False


def test_preheat_flow_never_passes_a_lower_flow_max(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")
    with open(g._dashboard_path("gridwarm_settings.json"), "w") as f:
        json.dump({"target_temp": 19.0, "target_temp_entity": "", "flow_max": 30.0,
                   "recovery_flow_cap": 32.0, "hot_water": {"night_only": False}}, f)
    now = g.get_now()
    _rota(g, block_at=now + timedelta(minutes=55))
    g._publish_thermal_forecast(now)
    assert ON in g.calls
    assert max(_flow_writes(g)) <= 30.0


def test_no_block_time_means_no_preheat(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")
    _live_limits(g)
    _rota(g)                                          # active, no block typed in
    now = g.get_now()
    g._publish_thermal_forecast(now)
    assert g._rota_state(now)["reason"] and g._rota_state(now)["phase"] == "none"
    assert not g._rota_preheating.get("House")


def test_preheat_switched_off_changes_no_heating(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")
    _seed_tank(g)
    _live_limits(g)
    g.states["sensor.loft_heatpump_controller_water_tank_temperature_t5"]["state"] = "46.0"
    now = g.get_now()
    # The same house with Rota Watch clear, for comparison...
    g._publish_thermal_forecast(now)
    baseline = _device_writes(g)
    hw_baseline = _zone(g, "Hot water")["dhw"]["committed"]
    # ...and with Rota Watch on, a block in 55 min, rota_preheat off.
    g.calls.clear()
    g._thermal_control_state = {}
    _rota(g, block_at=now + timedelta(minutes=55), preheat=False)
    g._publish_thermal_forecast(now)
    assert _device_writes(g) == baseline
    assert _zone(g, "Hot water")["dhw"]["committed"] == hw_baseline
    assert _zone(g, "Hot water")["dhw"]["rota_preheat"] == "no"


def test_a_readiness_warn_does_nothing_to_the_heating(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")
    _live_limits(g)
    now = g.get_now()
    _rota(g, state="warn", block_at=now + timedelta(minutes=55))
    g._publish_thermal_forecast(now)
    st = g._rota_state(now)
    assert st["reason"] is None and st["phase"] == "none" and not st["preheat"]
    assert not g._rota_preheating.get("House")


def test_hot_water_preheat_heats_to_the_normal_target_and_ends_at_the_block(engine):
    g, _ = engine
    _seed_house(g, room_temp="19.2")
    _seed_tank(g)
    _live_limits(g)
    g.states["sensor.loft_heatpump_controller_water_tank_temperature_t5"]["state"] = "44.0"
    g.states[TANK_SP]["state"] = "45.0"
    g.states["number.loft_heatpump_controller_dt5_on"]["state"] = "2.0"
    now = g.get_now()
    block = now + timedelta(minutes=55)
    _rota(g, block_at=block)
    g._publish_thermal_forecast(now)
    d = _zone(g, "Hot water")["dhw"]
    assert d["committed"] is True and d["rota_preheat"] == "yes" and d["reason"] == "rota_preheat"
    assert g._iso(d["window_end"]) == block           # time-bound: stops when the block starts
    sp = [kw["value"] for svc, kw in g.calls
          if svc == "number/set_value" and kw["target"]["entity_id"] == TANK_SP]
    assert sp == [48.0]                               # to 48, just past the unit's start point
    assert DHW_ON in g.calls


# --- the block itself ---------------------------------------------------------

def _grid_sensor(g, state):
    g.ent_grid_connection_status = "sensor.sigen_grid_status"
    g.states["sensor.sigen_grid_status"] = {"state": state, "attributes": {}}
    g.grid_connection_off = (lambda: state if "off grid" in state.lower() else None)


def test_heat_pump_idles_in_the_block_and_resumes_after_it_with_the_grid_sensor_unavailable(engine):
    g, _ = engine
    _seed_house(g, room_temp="13.4")                 # cold: the normal plan wants heat
    _seed_tank(g)
    _live_limits(g)
    _grid_sensor(g, "unavailable")
    now = g.get_now()
    block = now - timedelta(minutes=30)
    _rota(g, block_at=block)
    g._publish_thermal_forecast(now)
    assert g._rota_state(now)["phase"] == "block"
    assert ON not in g.calls and DHW_ON not in g.calls
    assert _zone(g, "House")["control"]["commanded"] is False
    # Frost protection still works in the block.
    _set_room(g, "9.5")
    g.calls.clear()
    g._publish_thermal_forecast(now + timedelta(minutes=5))
    assert ON in g.calls and _flow_writes(g) == [25.0]
    # Block over by the clock (3.5 h), sensor still unavailable: normal heating again.
    _set_room(g, "13.4")
    g.calls.clear()
    after = block + timedelta(hours=3, minutes=35)
    g._publish_thermal_forecast(after)
    assert g._rota_state(after)["phase"] == "none"
    assert ON in g.calls or _zone(g, "House")["control"]["commanded"] is True


def test_heating_resumes_as_soon_as_the_grid_comes_back(engine):
    g, _ = engine
    _seed_house(g, room_temp="13.4")
    _live_limits(g)
    now = g.get_now()
    block = now - timedelta(minutes=30)
    _rota(g, block_at=block)
    _grid_sensor(g, "Off Grid (Auto)")
    g._publish_thermal_forecast(now)
    assert _zone(g, "House")["control"]["commanded"] is False
    _grid_sensor(g, "On Grid")
    g.calls.clear()
    back = now + timedelta(minutes=40)
    g._publish_thermal_forecast(back)
    assert g._rota_state(back)["phase"] == "after"
    assert ON in g.calls


# --- status and messages --------------------------------------------------------

def _battery(g, soc):
    g.ent_soc = "sensor.sigen_soc"
    g.states["sensor.sigen_soc"] = {"state": str(soc), "attributes": {}}
    g.floor_soc = 0.0
    g.cfg = types.SimpleNamespace(efficiency=0.9, battery_kwh=34.2, reserve_margin_pct=0.15)
    g.load_provider.load_kwh = lambda dt: 1.6            # 3.2 kW
    g.notify_service = "notify.mobile_app_test"


def _notes(g):
    return [kw["title"] for svc, kw in g.calls if svc == "notify/mobile_app_test"]


def test_status_sensor_reads_clear_with_no_warning(engine):
    g, _ = engine
    _battery(g, 16)
    _rota(g, state="ok")
    g._rota_tick(g.get_now())
    s = g.published["sensor.gridlock_rota_status"]
    assert s["state"] == "Clear" and s["attributes"]["preheat_state"] == "no block time"
    assert _notes(g) == []


def test_status_and_messages_through_a_block(engine):
    g, _ = engine
    _battery(g, 16)
    now = g.get_now()
    block = now + timedelta(hours=2)
    _rota(g, block_at=block)
    g._rota_tick(now)
    a = g.published["sensor.gridlock_rota_status"]["attributes"]
    assert g.published["sensor.gridlock_rota_status"]["state"] == "Active"
    assert a["block"] == "G" and a["phase"] == "waiting" and a["preheat_state"] == "waiting"
    assert 1.5 <= a["battery_hours"] <= 1.8 and a["covers_block"] == "no"
    assert a["blocks_covered"] < 1 and a["target_soc"] == 100.0
    assert a["summary"].startswith("Block G off ") and " to " in a["summary"]
    assert _notes(g) == ["GridLock: Rota Watch active"]
    # Into the pre-heat window, then 30 min out: one message each.
    g.calls.clear()
    t = block - timedelta(minutes=55)
    g._rota_tick(t)
    g._rota_tick(t + timedelta(minutes=5))
    assert _notes(g) == ["GridLock: pre-heating for block G"]
    g.calls.clear()
    g._rota_tick(block - timedelta(minutes=25))
    g._rota_tick(block - timedelta(minutes=20))
    assert _notes(g) == ["GridLock: block G off in 25 min"]
    # Warning lifted.
    g.calls.clear()
    _rota(g, state="ok", block_at=block)
    g._rota_tick(block + timedelta(hours=4))
    assert g.published["sensor.gridlock_rota_status"]["state"] == "Clear"
    assert _notes(g) == ["GridLock: Rota Watch cleared"]
    for svc, kw in g.calls:
        if svc == "notify/mobile_app_test":
            assert not any(c in kw["message"] + kw["title"] for c in "–—…")
