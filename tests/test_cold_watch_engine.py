"""Cold Watch through the engine with a fake AppDaemon: the readings it
takes, the alerts it sends, and that it never calls anything but notify,
logbook and the weather forecast (alerts only, no control)."""
from datetime import datetime, timedelta, timezone

from test_engine_smoke import engine  # noqa: F401 -- the shared fake-AppDaemon fixture

START = datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc)
ALLOWED = {"notify/mobile_app_test", "logbook/log", "weather/get_forecasts",
           "persistent_notification/create"}


def _setup(engine, raw=None):  # noqa: F811
    g, _ = engine
    t = START.isoformat()
    def put(e, s, **attrs):
        g.states[e] = {"state": s, "attributes": attrs, "last_updated": t, "last_reported": t}
    put("sensor.garage_temp", "8.0", friendly_name="Garage Temperature")
    put("sensor.bed4_temp", "18.0")
    put("climate.hall", "heat", current_temperature=17.0, friendly_name="Hall")
    put("sensor.master_temp", "9.0")   # not listed: never watched
    put("sensor.outside", "0.5")
    put("sensor.grid", "on_grid")
    put("sensor.soc", "64")
    put("sensor.loft_heatpump_controller_outdoor_ambient_temperature", "1.0")
    put("binary_sensor.loft_heatpump_controller_status_bit_1_anti_freezing", "off")
    put("binary_sensor.loft_heatpump_controller_status_bit_1_anti_freezing_operation_for_water_tank", "off")
    put("weather.home", "clear-night", temperature=0.5)
    g.ent_grid_connection_status = "sensor.other_grid"
    g.ent_soc = "sensor.other_soc"
    g.gridwarm_diagnostic_prefix = "loft_heatpump_controller"
    g.run_every = lambda *a, **k: None
    g.get_timezone = lambda: "Europe/London"
    g._clock = START
    g.get_now = lambda: g._clock
    g._cold_watch_setup(raw or {
        "pipe_sensor": "sensor.garage_temp",
        "rooms": ["sensor.bed4_temp", {"name": "Downstairs", "entity": "climate.hall"}],
        "outdoor_entity": "sensor.outside", "weather_entity": "weather.home",
        "grid_status_entity": "sensor.grid", "soc_entity": "sensor.soc",
        "notify": "notify.mobile_app_test", "frost_warn_time": "23:59"})
    return g


def _run(g, minutes, change=None):
    for m in range(minutes):
        if change:
            change(g, m)
        for st in g.states.values():
            st["last_reported"] = g._clock.isoformat()
        g._cold_watch_check({})
        g._clock += timedelta(minutes=1)


def _notes(g):
    return [kw for svc, kw in g.calls if svc.startswith("notify/")]


def test_setup_reads_config(engine):  # noqa: F811
    g = _setup(engine)
    cw = g.cold_watch
    assert cw["pipe_name"] == "Garage"
    assert cw["rooms"] == [("bed4_temp", "sensor.bed4_temp"), ("Downstairs", "climate.hall")]
    assert set(cw["antifreeze"]) == {"frost protection", "tank frost protection"}
    assert cw["grid"] == "sensor.grid" and cw["soc"] == "sensor.soc"


def test_off_without_block(engine):  # noqa: F811
    g, _ = engine
    g._cold_watch_setup(None)
    assert g.cold_watch is None


def test_pipe_alert_is_time_sensitive_tagged_and_logged(engine):  # noqa: F811
    g = _setup(engine)
    _run(g, 25, lambda g, m: g.states["sensor.garage_temp"].update(state="2.4"))
    n = _notes(g)
    assert len(n) == 1
    assert n[0]["title"] == "Garage at 2.4 C: pipes at risk"
    assert n[0]["data"] == {"tag": "gridlock_cold_pipes", "push": {"interruption-level": "time-sensitive"}}
    assert any(svc == "logbook/log" and "pipes at risk" in kw["message"] for svc, kw in g.calls)
    assert {svc for svc, _ in g.calls} <= ALLOWED
    pub = g.published["sensor.gridlock_cold_watch"]
    assert pub["state"] == "alert"
    assert pub["attributes"]["antifreeze"] == {"frost protection": "off", "tank frost protection": "off"}
    assert pub["attributes"]["heatpump_controller"] == "online"


def test_power_cut_reads_raw_sigen_state_and_climate_rooms(engine):  # noqa: F811
    g = _setup(engine)
    def cold(g, m):
        g.states["sensor.grid"]["state"] = "off_grid_auto"
        g.states["climate.hall"]["attributes"]["current_temperature"] = 13.6
    _run(g, 32, cold)
    n = _notes(g)
    assert len(n) == 1 and n[0]["title"] == "Power cut: house at 13.6 C"
    assert "battery 64%" in n[0]["message"]
    assert {svc for svc, _ in g.calls} <= ALLOWED


def test_silent_sensor_counts_as_offline(engine):  # noqa: F811
    g = _setup(engine)
    old = (START - timedelta(hours=7)).isoformat()
    g.states["sensor.garage_temp"].update(state="2.0", last_reported=old, last_updated=old)
    assert g._cold_watch_temp("sensor.garage_temp", START) is None
    assert g._cold_watch_temp("climate.hall", START) == 17.0


def test_frost_warning_from_forecast_once(engine):  # noqa: F811
    g = _setup(engine)
    g.cold_watch["cfg"]["frost_warn_time"] = "18:00"
    g._clock = datetime(2026, 12, 11, 18, 30, tzinfo=timezone.utc)
    fc = [{"datetime": (g._clock + timedelta(hours=h)).isoformat(), "temperature": t}
          for h, t in [(1, 1.0), (9, -3.0), (20, -8.0)]]
    def call(service, **kw):
        g.calls.append((service, kw))
        if service == "weather/get_forecasts":
            return {"response": {kw["entity_id"]: {"forecast": fc}}}
    g.call_service = call
    _run(g, 3)
    frost = [n for n in _notes(g) if n["title"] == "Frost tonight"]
    assert len(frost) == 1 and "-3.0 C around 03:30" in frost[0]["message"]
    assert "garage" in frost[0]["message"] and "push" not in frost[0]["data"]
    assert sum(1 for s, _ in g.calls if s == "weather/get_forecasts") == 1
