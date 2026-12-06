from datetime import datetime, timedelta, timezone

from core import cop_report
from core import tuning
from core.space_heating import merge_settings

TZ = timezone.utc


def _day(heat_h=40.0, elec_h=6.0, heat_d=8.0, elec_d=1.5, out=8.0, run_h=8.0, dhw_h=1.0):
    d = cop_report.empty_day()
    d["heat"]["heating"], d["elec"]["heating"] = heat_h, elec_h
    d["heat"]["dhw"], d["elec"]["dhw"] = heat_d, elec_d
    d["run_h"]["heating"], d["run_h"]["dhw"] = run_h, dhw_h
    d["out_h"]["heating"], d["out_h"]["dhw"] = out * run_h, out * dhw_h
    d["hours"], d["out_all"] = 24.0, out * 24.0
    return d


def _settings(**o):
    s = merge_settings({"tuning_enabled": True, "recovery_flow_cap": 32.0})
    s.update(o)
    return s


def _run(days_fn, settings=None, start=datetime(2026, 12, 7, 9, 0, tzinfo=TZ), until_days=40, guard_fn=None):
    """Tick hourly; days_fn(date_iso, arm) gives that day's ledger entry."""
    settings = settings or _settings()
    state, days, events = tuning.empty_state(), {}, []
    for d in range(1, 4):
        days[(start.date() - timedelta(days=d)).isoformat()] = _day()
    now = start
    while now < start + timedelta(days=until_days):
        t = state.get("trial")
        arm = t["arm"] if t else "baseline"
        key = now.date().isoformat()
        days[key] = days_fn(key, arm)
        state, ev = tuning.tick(state, now, settings, days, enabled=True,
                                guard=guard_fn(now, state) if guard_fn else None)
        events += ev
        if any(e["kind"] in ("kept", "rejected", "stopped", "inconclusive", "cancelled") for e in ev):
            break
        now += timedelta(hours=1)
    return state, events


def test_a_clearly_better_setting_is_kept_after_two_pairs():
    state, events = _run(lambda d, arm: _day(heat_h=44.0 if arm == "candidate" else 40.0))
    kinds = [e["kind"] for e in events]
    assert kinds[0] == "started" and kinds[-1] == "kept"
    kept = events[-1]
    assert (kept["write"], kept["value"]) == ("recovery_flow_cap", 30.0)
    lesson = state["lessons"][-1]
    assert lesson["result"] == "kept" and lesson["gain_pct"] > 2
    assert state["trial"] is None
    assert "32°C -> 30°C" in lesson["text"]


def test_a_worse_setting_is_rejected_and_not_retried_for_a_while():
    state, events = _run(lambda d, arm: _day(heat_h=37.0 if arm == "candidate" else 40.0))
    assert events[-1]["kind"] == "rejected"
    assert "write" not in events[-1]
    assert state["knobs"]["recovery_flow_cap"]["retry_after"] > "2027-01-01"


def test_the_candidate_only_runs_during_its_own_blocks():
    s = tuning.empty_state()
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    days = {(now.date() - timedelta(days=i)).isoformat(): _day() for i in range(1, 4)}
    s, ev = tuning.tick(s, now, _settings(), days, enabled=True)
    assert ev[0]["kind"] == "started"
    assert tuning.overlay(s) == {}                      # baseline first: nothing changes
    end = datetime.fromisoformat(s["trial"]["block_end"])
    assert end.hour == 12 and (end.date() - now.date()).days == 4
    for i in range(0, 5):
        days[(now.date() + timedelta(days=i)).isoformat()] = _day()
    s, ev = tuning.tick(s, end, _settings(), days, enabled=True)
    assert tuning.overlay(s) == {"recovery_flow_cap": 30.0}


def test_a_cold_house_stops_the_trial_and_goes_back():
    def guard(now, state):
        t = state.get("trial")
        return "the house stayed below 19.0°C for an hour" if t and t["arm"] == "candidate" else None
    state, events = _run(lambda d, arm: _day(), guard_fn=guard)
    assert events[-1]["kind"] == "stopped" and events[-1]["notify"]
    assert tuning.overlay(state) == {}
    assert "Back to 32°C" in state["lessons"][-1]["text"]


def test_changing_the_setting_by_hand_cancels_the_trial():
    s = tuning.empty_state()
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    days = {(now.date() - timedelta(days=i)).isoformat(): _day() for i in range(1, 4)}
    s, _ = tuning.tick(s, now, _settings(), days, enabled=True)
    s, ev = tuning.tick(s, now + timedelta(hours=1), _settings(recovery_flow_cap=34.0), days, enabled=True)
    assert ev[0]["kind"] == "cancelled" and s["trial"] is None
    assert "changed by hand to 34°C" in s["lessons"][-1]["text"]


def test_switching_trials_off_cancels_and_nothing_starts():
    s = tuning.empty_state()
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    days = {(now.date() - timedelta(days=i)).isoformat(): _day() for i in range(1, 4)}
    s, _ = tuning.tick(s, now, _settings(), days, enabled=True)
    s, ev = tuning.tick(s, now, _settings(), days, enabled=False)
    assert ev[0]["kind"] == "cancelled"
    s, ev = tuning.tick(s, now, _settings(), days, enabled=False)
    assert ev == [] and s["trial"] is None


def test_mild_weather_skips_heating_trials_and_tries_hot_water():
    s = tuning.empty_state()
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    days = {(now.date() - timedelta(days=i)).isoformat(): _day(elec_h=0.5) for i in range(1, 4)}
    s, ev = tuning.tick(s, now, _settings(), days, enabled=True)
    assert s["trial"]["key"] == "hot_water.night_target"
    assert s["trial"]["candidate"] == s["trial"]["baseline"] - 2


def test_never_below_the_floor():
    s = tuning.empty_state()
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    days = {(now.date() - timedelta(days=i)).isoformat(): _day() for i in range(1, 4)}
    settings = _settings(recovery_flow_cap=29.0)
    settings["hot_water"] = dict(settings["hot_water"], night_target=46.0)
    s, ev = tuning.tick(s, now, settings, days, enabled=True)
    assert s["trial"] is None and ev == []


def test_unusable_blocks_repeat_then_give_up():
    state, events = _run(lambda d, arm: _day(elec_h=1.0 if d >= "2026-12-08" else 6.0), until_days=60)
    assert events[-1]["kind"] == "inconclusive"


def test_weather_adjustment_doesnt_punish_a_cold_block():
    cold = tuning.block_score([_day(heat_h=36.0, out=2.0)] * 3, "heating_cop")[0]
    mild = tuning.block_score([_day(heat_h=40.0, out=10.0)] * 3, "heating_cop")[0]
    # Lower raw COP on a cold block is what the weather does, not the setting.
    assert abs(cold - mild) / mild < 0.15


def test_decide_needs_consistent_gains():
    assert tuning.decide([(1.0, 1.05), (1.0, 1.04)], 0.02) == "keep"
    assert tuning.decide([(1.0, 1.05), (1.0, 0.99)], 0.02) == "more"
    assert tuning.decide([(1.0, 0.98), (1.0, 0.99)], 0.02) == "reject"
    assert tuning.decide([(1.0, 1.05), (1.0, 0.99), (1.0, 1.04)], 0.02) == "keep"
    assert tuning.decide([(1.0, 1.01), (1.0, 0.99), (1.0, 1.01)], 0.02) == "reject"


def test_summary_lists_lessons_newest_first():
    state, _ = _run(lambda d, arm: _day(heat_h=44.0 if arm == "candidate" else 40.0))
    out = tuning.summary(state)
    assert out["trial"] is None and out["lessons"][0]["result"] == "kept"


def _feed(draws, readings, heating=()):
    """readings: [(minute, temp)]; heating: minutes the tank was being heated."""
    for m, temp in readings:
        draws = tuning.update_draws(draws, m * 60, temp, m in heating)
    return draws


def test_showers_count_as_draws_from_the_real_tank_curve():
    # Fri 5 Dec: 42 -> 31 in 10 min (19:50), then 31 -> 17 in 9 min (23:28).
    d = _feed(None, [(0, 42), (5, 41), (10, 36), (15, 31), (20, 31)])
    assert d["count"] == 1
    d = _feed(d, [(200, 31), (205, 26), (210, 20), (215, 17)])
    assert d["count"] == 2


def test_one_long_draw_counts_once_and_standing_loss_never_counts():
    d = _feed(None, [(m, 45 - m * 1.5) for m in range(0, 20, 5)])   # 45 -> 22.5 in 15 min
    assert len(d["events"]) == 1
    assert d["count"] == 2              # about twice a 12°C shower: two back to back
    d = _feed(None, [(m, 50 - m / 60) for m in range(0, 600, 5)])  # 1°C an hour for 10 h
    assert d["count"] == 0


def test_heating_the_tank_restarts_the_count():
    d = _feed(None, [(0, 42), (10, 31)])
    assert d["count"] == 1
    d = _feed(d, [(60, 33)], heating={60})
    assert d["count"] == 0


def test_draws_survive_the_trial_step():
    s = tuning.empty_state()
    s["draws"] = {"samples": [], "count": 2, "last_event": 0}
    now = datetime(2026, 12, 7, 9, tzinfo=TZ)
    s, _ = tuning.tick(s, now, _settings(), {}, enabled=False)
    assert s["draws"]["count"] == 2


def test_each_draw_is_logged_with_its_size_and_a_long_one_stands_out():
    d = None
    # Three ordinary showers (about 10°C over 10 min) and one long one.
    for start in (0, 300, 600):
        d = _feed(d, [(start, 45), (start + 5, 40), (start + 10, 35), (start + 15, 35)])
    d = _feed(d, [(900, 45), (905, 40), (910, 35), (915, 30), (920, 25), (925, 21), (930, 21)])
    assert len(d["events"]) == 4
    out = tuning.draws_summary(d, 930 * 60)
    assert out["typical_drop_c"] == 12.0                # starting guess: under 5 draws seen
    long = out["draws"][0]                              # newest first
    assert long["drop_c"] == 24 and long["minutes"] == 25 and long["showers"] == 2
    assert all(r["showers"] == 1 for r in out["draws"][1:])


def test_the_draw_log_outlives_a_tank_heat_up():
    d = _feed(None, [(0, 42), (10, 31)])
    d = _feed(d, [(60, 33)], heating={60})
    assert d["count"] == 0 and len(d["events"]) == 1


def test_two_back_to_back_showers_count_as_two():
    d = None
    for start in range(0, 2000, 300):                     # learn: ordinary 12°C showers
        d = _feed(d, [(start, 45), (start + 5, 39), (start + 10, 33), (start + 15, 33)])
    d = _feed(d, [(2100, 33)], heating={2100})            # tank heated: count restarts
    d = _feed(d, [(2200, 45), (2205, 39), (2210, 33), (2215, 27), (2220, 21), (2225, 21)])
    assert d["count"] == 2
    out = tuning.draws_summary(d, 2225 * 60)
    assert out["draws"][0]["showers"] == 2 and out["typical_drop_c"] == 12.0 and out["learnt"]
