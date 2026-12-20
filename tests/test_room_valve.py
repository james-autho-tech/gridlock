"""A room held at its own temperature by its radiator valve (core/room_valve.py)
and the engine step that runs it."""

from datetime import timedelta

from core import room_valve as rv
from core import space_heating as sh
from test_engine_smoke import engine  # noqa: F401 - the fixture

VALVE, THERMO = "climate.bed_valve", "climate.bed_thermo"
SENSOR = "sensor.bed_temp"


def test_the_setting_is_shifted_by_what_the_valve_reads_wrong():
    assert rv.valve_setting(16, room=15.0, near=18.0) == 19.0     # hot radiator beside it
    assert rv.valve_setting(16, room=17.0, near=16.7) == 15.7
    assert rv.valve_setting(16, room=10.0, near=30.0) == 21.0     # stuck room sensor: limited
    assert rv.valve_setting(16, room=20.0, near=10.0) == 14.0
    assert rv.valve_setting(16, room=None, near=20.0) == 16.0     # no room reading: the target itself


def test_the_valve_is_not_rewritten_for_a_wobble():
    assert rv.new_setting(15.7, 16.0) is None
    assert rv.new_setting(15.6, 16.0) == 15.5
    assert rv.new_setting(15.8, 15.5) is None
    assert rv.new_setting(16.0, None) == 16.0


def test_what_it_says():
    d = lambda **k: rv.describe(**{**dict(target=16, room=16, near=16, setting=16, heating=False,  # noqa: E731
                                          valve_state="heat", has_sensor=True), **k})
    assert d(room=17) == "Radiator shut, room is warmer than target"
    assert d() == "At target"
    assert d(room=15, near=15, heating=True) == "Radiator open, warming the room"
    assert "next heat pump run" in d(room=15, near=15)
    assert "own sensor" in d(room=None)
    assert d(valve_state="unavailable") == "Valve not answering"
    assert d(valve_state="off") == "Valve is switched off"


def test_saved_rooms_are_cleaned_and_survive_the_diff():
    rooms = [{"name": " Bed ", "valve": VALVE, "sensor": SENSOR, "target_entity": VALVE, "target": "99"},
             {"name": "again", "valve": VALVE}, {"valve": "switch.x"}, "junk"]
    out = sh.merge_settings({"room_valves": rooms})["room_valves"]
    assert out == [{"name": "Bed", "valve": VALVE, "sensor": SENSOR, "target_entity": None, "target": 30.0}]
    assert sh.diff_from_defaults({"room_valves": out})["room_valves"] == out
    assert "room_valves" not in sh.diff_from_defaults({})


def _seed(g, mode="active", room="17.0", near=16.7, setting=16.0, age_h=0):
    now = g.get_now()
    with open(g._dashboard_path("gridwarm_settings.json"), "w") as f:
        import json
        json.dump({"room_valves": [{"name": "Bed", "valve": VALVE, "sensor": SENSOR,
                                    "target_entity": THERMO, "target": 18}]}, f)
    g.states.update({
        "input_select.gridlock_gridwarm_mode": {"state": mode, "attributes": {}},
        VALVE: {"state": "heat", "attributes": {"temperature": setting, "current_temperature": near}},
        THERMO: {"state": "heat", "attributes": {"temperature": 16.0, "current_temperature": 17.0}},
        SENSOR: {"state": room, "attributes": {},
                 "last_updated": (now - timedelta(hours=age_h)).isoformat()}})
    return now


def _writes(g):
    return [kw["temperature"] for s, kw in g.calls if s == "climate/set_temperature"]


def _row(g):
    return g.published["sensor.gridlock_room_valves"]["attributes"]["rooms"][0]


def test_the_engine_sets_the_valve_and_only_the_valve(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(_seed(g, room="17.3"))
    assert _writes(g) == [15.5]
    assert {kw["target"]["entity_id"] for _, kw in g.calls} == {VALVE}
    assert _row(g)["doing"] == "Radiator shut, room is warmer than target" and _row(g)["target"] == 16.0


def test_read_only_never_writes(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(_seed(g, mode="read_only", room="10.0"))
    assert not g.calls and _row(g)["doing"].startswith("Read only")


def test_a_quiet_or_dead_room_sensor_leaves_the_valve_at_the_target(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(_seed(g, room="10.0", setting=21.0, age_h=3))
    assert _writes(g) == [16.0]
    g.calls.clear()
    g._room_valves_tick(_seed(g, room="unavailable", setting=21.0))
    assert _writes(g) == [16.0] and "own sensor" in _row(g)["doing"]


def test_the_last_target_is_kept_while_the_thermostat_is_away(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(_seed(g))
    g.states[THERMO] = {"state": "unavailable", "attributes": {}}
    del g._room_valve_targets                                    # a restart in between
    g._room_valves_tick(g.get_now())
    assert _row(g)["target"] == 16.0


def test_a_valve_switched_off_or_offline_is_left_alone(engine):  # noqa: F811
    g, _ = engine
    for state in ("off", "unavailable"):
        now = _seed(g, room="10.0")
        g.states[VALVE]["state"] = state
        g._room_valves_tick(now)
    assert not g.calls


def test_turning_the_thermostat_is_followed_at_the_next_check(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(_seed(g, room="16.0", near=16.0))
    g._watch_room_valves()
    assert not g.calls
    g.states[THERMO]["attributes"]["temperature"] = 18.0
    g._watch_room_valves()
    assert _writes(g) == [18.0]


def test_no_rooms_publishes_nothing(engine):  # noqa: F811
    g, _ = engine
    g._room_valves_tick(g.get_now())
    assert "sensor.gridlock_room_valves" not in g.published
