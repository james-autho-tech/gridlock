"""Rota Watch's pure decisions (core/rota.py): triggers, block phases,
the battery command and the override order."""
from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import rota

UK = ZoneInfo("Europe/London")
NOW = datetime(2026, 12, 14, 15, 0, tzinfo=timezone.utc)


def _reader(states):
    return lambda ent: states.get(ent)


# --- triggers -------------------------------------------------------------

def test_a_fail_on_either_readiness_signal_triggers():
    src = rota.clean_triggers(None)
    assert [e for e, _ in src] == ["sensor.readiness_uk_power", "sensor.readiness_national_grid"]
    why = rota.trigger_reason(src, _reader({
        "sensor.readiness_uk_power": ("fail", {"friendly_name": "Readiness UK power",
                                               "detail": "Rota disconnections announced"}),
        "sensor.readiness_national_grid": ("ok", {})}))
    assert why == "Readiness UK power: Rota disconnections announced"
    why = rota.trigger_reason(src, _reader({"sensor.readiness_national_grid": ("fail", {})}))
    assert why == "sensor.readiness_national_grid is fail"


def test_a_readiness_warn_does_nothing():
    src = rota.clean_triggers(None)
    assert rota.trigger_reason(src, _reader({
        "sensor.readiness_uk_power": ("warn", {"detail": "Gas deficit warning"}),
        "sensor.readiness_national_grid": ("warn", {})})) is None


def test_missing_trigger_entities_are_skipped_not_an_error():
    src = rota.clean_triggers(None)
    assert rota.trigger_reason(src, _reader({})) is None
    assert rota.trigger_reason(src, _reader({}), manual_on=True) == "manual switch"


def test_trigger_entities_are_configurable():
    src = rota.clean_triggers(["sensor.a", {"entity": "sensor.b", "states": ["Fail", "rota"]}])
    assert src == [("sensor.a", ["fail"]), ("sensor.b", ["fail", "rota"])]
    assert rota.trigger_reason(src, _reader({"sensor.b": ("ROTA", {})})) == "sensor.b is ROTA"


# --- block time -----------------------------------------------------------

def test_block_start_reads_the_timestamp_or_the_local_state():
    ts = datetime(2026, 12, 14, 17, 0, tzinfo=UK).timestamp()
    assert rota.parse_block_start("2026-12-14 17:00:00", {"timestamp": ts, "has_date": True}, UK) \
        == datetime(2026, 12, 14, 17, 0, tzinfo=UK)
    assert rota.parse_block_start("2026-12-14 17:00:00", {}, UK) == datetime(2026, 12, 14, 17, 0, tzinfo=UK)
    assert rota.parse_block_start("unknown", {}, UK) is None
    assert rota.parse_block_start("17:00:00", {"has_date": False}, UK) is None


def test_a_past_block_is_ignored_once_it_has_ended():
    start = NOW - timedelta(hours=1)
    assert rota.current_block(start, NOW, 3.5) == start             # in progress
    assert rota.current_block(NOW - timedelta(hours=4), NOW, 3.5) is None


def test_preheat_lead_stays_within_60_to_90_minutes():
    assert rota.preheat_lead_minutes(0) == 60.0
    assert rota.preheat_lead_minutes(45) == 75.0
    assert rota.preheat_lead_minutes(200) == 90.0


def _phase(now, start, **kw):
    kw.setdefault("grid_off", False)
    kw.setdefault("grid_known", True)
    kw.setdefault("seen_off", False)
    return rota.block_phase(now, start, 3.5, 75.0, **kw)


def test_block_phases():
    start = NOW + timedelta(hours=2)
    assert _phase(NOW, None) == "none"
    assert _phase(NOW, start) == "waiting"
    assert _phase(start - timedelta(minutes=70), start) == "preheat"
    assert _phase(start + timedelta(minutes=5), start) == "block"          # grid still on, inside grace
    assert _phase(start + timedelta(minutes=30), start, grid_off=True) == "block"
    assert _phase(start + timedelta(minutes=90), start, seen_off=True) == "after"   # grid came back
    assert _phase(start + timedelta(minutes=20), start) == "after"         # it never went off
    assert _phase(start + timedelta(hours=4), start) == "none"


def test_the_block_ends_after_its_hours_even_with_the_grid_sensor_unavailable():
    start = NOW
    unknown = dict(grid_off=False, grid_known=False, seen_off=False)
    assert _phase(start + timedelta(hours=1), start, **unknown) == "block"
    assert _phase(start + timedelta(hours=3, minutes=25), start, **unknown) == "block"
    assert _phase(start + timedelta(hours=3, minutes=31), start, **unknown) == "none"


# --- battery --------------------------------------------------------------

def _dec(soc, grid_on=True, in_block=False, ev=False):
    return rota.rota_decision(soc, target_soc=100.0, discharge_kw=10.0, charge_kw=10.0,
                              ev_concurrent_charge_kw=5.0, ev_active=ev,
                              grid_confirmed_on=grid_on, in_block=in_block)


def test_rota_active_with_a_low_battery_charges_at_any_price():
    d = _dec(16.0)
    assert d["charging"] is True and d["charge_kw"] == 10.0 and d["state"] == rota.LABEL_CHARGING


def test_rota_active_and_full_holds_with_no_exports():
    d = _dec(100.0)
    assert d["charging"] is False and d["override"] is True
    assert d["charge_kw"] == 0.0 and d["disch_kw"] == 0.0          # grid on: the grid runs the house
    assert d["state"] == rota.LABEL_HOLDING


def test_between_blocks_with_the_grid_on_it_tops_back_up():
    # One block (3.5 h at 3.2 kW) is well covered at 80%, but Rota Watch
    # never stands down: the next block comes after this one.
    assert _dec(80.0)["charging"] is True


def test_holding_never_zeroes_discharge_in_a_block_or_with_the_grid_unknown():
    assert _dec(100.0, in_block=True)["disch_kw"] == 10.0
    assert _dec(100.0, grid_on=False)["disch_kw"] == 10.0


def test_override_order():
    assert rota.winning_override(fuse_throttle=True, off_grid=True, rota=True, storm=True) == "fuse"
    assert rota.winning_override(off_grid=True, rota=True, storm=True) == "off_grid_hold"
    assert rota.winning_override(off_grid=True) == "off_grid"
    assert rota.winning_override(rota=True, storm=True) == "rota"
    assert rota.winning_override(storm=True) == "storm"
    assert rota.winning_override() is None


def test_blocks_covered_uses_one_block_plus_the_margin():
    one = rota.block_kwh(11.2, 0.15)                   # 3.5 h at 3.2 kW
    assert abs(one - 12.88) < 1e-6
    assert abs(rota.blocks_covered(32.5, one) - 2.523) < 0.01
    assert rota.blocks_covered(5.0, 0) is None


# --- words ----------------------------------------------------------------

def test_preheat_state_words():
    s = NOW + timedelta(hours=1)
    assert rota.preheat_state(True, False, None, "none", False) == rota.PREHEAT_NO_BLOCK
    assert rota.preheat_state(False, False, None, "none", False) == rota.PREHEAT_OFF
    assert rota.preheat_state(True, True, None, "none", False) == rota.PREHEAT_NO_BLOCK
    assert rota.preheat_state(True, True, s, "waiting", False) == rota.PREHEAT_WAITING
    assert rota.preheat_state(True, True, s, "preheat", True) == rota.PREHEAT_HEATING
    assert rota.preheat_state(True, True, s, "preheat", False) == rota.PREHEAT_DONE
    assert rota.preheat_state(True, True, s, "block", False) == rota.PREHEAT_IDLING
    assert rota.preheat_state(False, True, s, "preheat", False) == rota.PREHEAT_OFF


def test_summary_uses_24h_times_and_uk_dates_and_no_dashes():
    start = datetime(2026, 12, 14, 17, 0, tzinfo=UK)
    now = datetime(2026, 12, 14, 12, 0, tzinfo=UK)
    assert rota.summary("G", start, 3.0, now, UK, 100.0, 100.0, 10.4) == \
        "Block G off 17:00 to 20:00, battery full, covers ~10 h"
    later = rota.summary("G", start + timedelta(days=1), 3.5, now, UK, 62.0, 100.0, 6.0)
    assert later == "Block G off 15-12-2026 17:00 to 20:30, battery 62%, covers ~6 h"
    assert rota.summary(None, None, 3.5, now, UK, 16.0, 100.0, 1.7) == \
        "Our block time not set, battery 16%, covers ~2 h"
    for text in (later,):
        assert not any(c in text for c in "–—…")
