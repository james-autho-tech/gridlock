from datetime import datetime, timedelta, timezone

from core import cold_watch as cw

T0 = datetime(2026, 12, 11, 22, 0, tzinfo=timezone.utc)
CFG = cw.settings({})


def run(readings_at, minutes, state=None, start=T0):
    """readings_at(minute) -> readings; steps once a minute, returns
    (state, [(minute, event)])."""
    st, out = state or {}, []
    for m in range(minutes + 1):
        st, evs = cw.step(st, start + timedelta(minutes=m), readings_at(m), CFG)
        out += [(m, e) for e in evs]
    return st, out


def notes(evs, kind="notify"):
    return [(m, e) for m, e in evs if e["kind"] == kind]


def pipe(t, out=0.0):
    return {"pipe_name": "Garage", "pipe": t, "outdoor": out}


def rooms(temps, grid="on_grid", soc=None):
    return {"rooms": temps, "grid_status": grid, "soc": soc}


def test_settings_override_and_ignore_junk():
    cfg = cw.settings({"room_alert_c": "11", "nope": 1, "pipe_alert_c": "x"})
    assert cfg["room_alert_c"] == 11.0 and cfg["pipe_alert_c"] == 3.0 and "nope" not in cfg


def test_outage_reading():
    assert not cw.is_outage("on_grid") and not cw.is_outage("On Grid")
    assert cw.is_outage("off_grid_auto") and cw.is_outage("Off Grid (Auto)")
    assert not cw.is_outage("unavailable") and not cw.is_outage(None)


def test_pipe_alert_after_20_min_then_severe_then_clear():
    temps = lambda m: 2.5 if m < 40 else 0.8 if m < 60 else 5.5  # noqa: E731
    st, evs = run(lambda m: pipe(temps(m)), 70)
    n = notes(evs)
    assert [m for m, _ in n] == [20, 40, 60]
    assert n[0][1]["urgent"] and "pipes at risk" in n[0][1]["title"]
    assert n[1][1]["urgent"] and "could freeze" in n[1][1]["title"]
    assert not n[2][1]["urgent"] and "back to 5.5" in n[2][1]["title"]
    assert len({e["tag"] for _, e in n}) == 1
    assert "pipe" not in st["active"]


def test_pipe_short_dip_no_alert_and_hysteresis_holds():
    _, evs = run(lambda m: pipe(2.5 if m < 10 else 4.0), 60)
    assert notes(evs) == []
    st, evs = run(lambda m: pipe(2.5 if m < 25 else 4.0), 60)
    assert len(notes(evs)) == 1 and "pipe" in st["active"]


def test_pipe_sensor_lost_mid_alert_says_so_and_ends():
    st, evs = run(lambda m: pipe(2.0 if m < 30 else None), 50)
    n = notes(evs)
    assert [m for m, _ in n] == [20, 45]
    assert "offline" in n[1][1]["title"] and "can't tell" in n[1][1]["message"]
    assert "pipe" not in st["active"]


def test_pipe_sensor_blind_when_cold_outside():
    st, evs = run(lambda m: pipe(None, out=1.0), 61)
    n = notes(evs)
    assert [m for m, _ in n] == [60] and "blind" in n[0][1]["message"]
    st, evs = run(lambda m: pipe(8.0), 1, state=st, start=T0 + timedelta(minutes=62))
    assert [e["kind"] for _, e in evs] == ["clear"]


def test_pipe_sensor_missing_on_mild_night_stays_quiet():
    _, evs = run(lambda m: pipe(None, out=9.0), 90)
    assert notes(evs) == []


def test_cold_house_rate_and_hours_to_10():
    # Bedroom cools 0.5 C/h from 13.5; below 12 from 3 h in.
    temp = lambda m: 13.5 - 0.5 * m / 60  # noqa: E731
    st, evs = run(lambda m: rooms({"Bedroom": temp(m), "Hall": 17.0, "TRV": None}), 220)
    n = notes(evs)
    assert len(n) == 1 and n[0][0] == 211
    msg = n[0][1]["message"]
    assert "Cold house: Bedroom at 11.7 C" == n[0][1]["title"]
    assert "falling 0.5 C/h" in msg and "10 C in about 3 h" in msg
    assert "No reading from TRV" in msg


def test_cold_house_clears_with_margin():
    t = lambda m: 11.5 if m < 40 else 12.5 if m < 60 else 13.2  # noqa: E731
    st, evs = run(lambda m: rooms({"Bedroom": t(m)}), 70)
    n = notes(evs)
    assert [m for m, _ in n] == [30, 60]
    assert n[1][1]["title"] == "House warming up"


def test_power_cut_alerts_at_14_with_soc():
    st, evs = run(lambda m: rooms({"Bedroom": 13.5}, grid="off_grid_auto", soc=64), 31)
    n = notes(evs)
    assert len(n) == 1 and n[0][1]["title"] == "Power cut: house at 13.5 C"
    assert "battery 64%" in n[0][1]["message"] and "off_grid_auto" in n[0][1]["message"]
    # Same temperature on grid: no alert at all.
    _, evs = run(lambda m: rooms({"Bedroom": 13.5}), 31)
    assert notes(evs) == []


def test_cold_alert_reworded_when_power_goes():
    grid = lambda m: "on_grid" if m < 40 else "off_grid_auto"  # noqa: E731
    st, evs = run(lambda m: rooms({"Bedroom": 11.0}, grid=grid(m), soc=50), 45)
    n = notes(evs)
    assert [m for m, _ in n] == [30, 40]
    assert n[1][1]["title"].startswith("Power cut")
    assert n[0][1]["tag"] == n[1][1]["tag"]


def test_cold_room_sensor_lost_ends_alert_after_15_min():
    t = lambda m: 11.0 if m < 35 else None  # noqa: E731
    st, evs = run(lambda m: rooms({"Bedroom": t(m), "Hall": 16.0}), 60)
    n = notes(evs)
    assert [m for m, _ in n] == [30, 50]
    assert "can't tell" in n[1][1]["message"] and "Hall 16.0 C" in n[1][1]["message"]
    assert "house" not in st["active"]


def test_all_rooms_blind():
    _, evs = run(lambda m: rooms({"Bedroom": None, "Hall": None}), 61)
    n = notes(evs)
    assert [m for m, _ in n] == [60] and "blind" in n[0][1]["message"]


def af(on, online=True, out=-1.0):
    return {"antifreeze": {"frost protection": on}, "hp_online": online, "outdoor": out}


def test_antifreeze_logged_then_alert_after_30_then_ended():
    on = lambda m: 5 <= m < 50  # noqa: E731
    st, evs = run(lambda m: af(on(m)), 55)
    logs = [(m, e["title"]) for m, e in notes(evs, "log")]
    assert (5, "Heat pump frost protection on") in logs
    assert (50, "Heat pump frost protection off") in logs
    n = notes(evs)
    assert [m for m, _ in n] == [35, 50]
    assert n[0][1]["urgent"] and not n[1][1]["urgent"]


def test_short_antifreeze_only_logged():
    _, evs = run(lambda m: af(5 <= m < 20), 30)
    assert notes(evs) == [] and len(notes(evs, "log")) == 2


def test_antifreeze_lost_mid_alert_ends_with_warning():
    on = lambda m: True if m < 40 else None  # noqa: E731
    st, evs = run(lambda m: af(on(m)), 60)
    n = notes(evs)
    assert [m for m, _ in n] == [30, 55] and "can't tell" in n[1][1]["message"]


def test_hp_offline_only_when_cold():
    _, evs = run(lambda m: af(None, online=False, out=5.0), 30)
    assert notes(evs) == []
    st, evs = run(lambda m: af(None, online=m < 5 or m > 40, out=1.0), 45)
    n = notes(evs)
    assert [m for m, _ in n] == [20, 41]
    assert n[0][1]["title"] == "Heat pump controller offline"
    assert "36 min offline" in n[1][1]["message"]


def test_hp_offline_ends_when_warmer_outside():
    out = lambda m: 1.0 if m < 30 else 4.5  # noqa: E731
    st, evs = run(lambda m: af(None, online=False, out=out(m)), 40)
    n = notes(evs)
    assert [m for m, _ in n] == [15, 30] and "frost risk has passed" in n[1][1]["message"]


def test_frost_warning_tonight_only():
    now = datetime(2026, 12, 11, 18, 0, tzinfo=timezone.utc)
    pts = [(now + timedelta(hours=h), t) for h, t in
           [(2, 1.0), (8, -3.4), (11, -1.0), (20, -6.0)]]
    low, at = cw.frost_warning(pts, now, CFG)
    assert low == -3.4 and at.hour == 2
    title, msg = cw.frost_message(low, at, "Garage")
    assert "-3.4 C around 02:00" in msg and "garage" in msg
    assert cw.frost_warning([(now + timedelta(hours=8), -1.5)], now, CFG) is None


def test_cooling_rate_needs_an_hour():
    s = []
    for m in range(0, 50, 5):
        s = cw.add_sample(s, T0 + timedelta(minutes=m), 15 - m / 60, 3)
    assert cw.cooling_rate(s) is None
    s = cw.add_sample(s, T0 + timedelta(minutes=65), 15 - 65 / 60, 3)
    assert abs(cw.cooling_rate(s) + 1.0) < 0.01


def test_state_round_trips_json():
    import json
    st, _ = run(lambda m: {**pipe(2.0), **rooms({"Bedroom": 11.0}), **af(True)}, 40)
    st2 = json.loads(json.dumps(st))
    st3, evs = cw.step(st2, T0 + timedelta(minutes=41), {**pipe(2.0), **rooms({"Bedroom": 11.0}), **af(True)}, CFG)
    assert notes([(0, e) for e in evs]) == []
