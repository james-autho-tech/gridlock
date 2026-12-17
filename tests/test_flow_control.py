from core.thermal import ThermalParams
import core.flow_control as core_flow
from core.flow_control import (heat_segments, emitter_output_w, mean_water_temp_for, implied_emitter_rating,
                               flow_setpoint_for_power, cop_estimate, implied_eta,
                               implied_thermal_mass, steady_state_loss_w, plan_heating,
                               decide_flow_command, recovery_cap)


def _params(**o):
    d = dict(heat_loss_degrees=0.03, heat_loss_watts=100, heat_gain_static=200,
             heat_max_power=7000, heat_min_power=2000, heating_cop=3.5,
             thermal_mass_wh_per_c=8000)
    d.update(o)
    return ThermalParams(**d)


def test_emitter_curve_is_rated_at_dt50_and_zero_below_room_temp():
    assert emitter_output_w(70.0, 20.0, 10000) == 10000
    assert emitter_output_w(20.0, 20.0, 10000) == 0.0
    assert emitter_output_w(15.0, 20.0, 10000) == 0.0
    # (25/50)^1.3 ~ 0.406 -- radiators give up far less than half at half the dT
    assert 4000 < emitter_output_w(45.0, 20.0, 10000) < 4200


def test_mean_water_temp_inverts_the_emitter_curve():
    for p in (500, 2000, 6000):
        mean = mean_water_temp_for(p, 20.0, 10000)
        assert abs(emitter_output_w(mean, 20.0, 10000) - p) < 1e-6
    assert mean_water_temp_for(0, 20.0, 10000) == 20.0


def test_implied_emitter_rating_recovers_the_rating_from_a_live_reading():
    p = emitter_output_w(42.5, 20.0, 9000)
    assert abs(implied_emitter_rating(p, 42.5, 20.0) - 9000) < 1e-6
    assert implied_emitter_rating(3000, 23.0, 20.0) is None  # too flat to say


def test_flow_setpoint_adds_half_the_water_dt_clamps_and_rounds_up():
    mean = mean_water_temp_for(3000, 20.0, 10000)
    sp = flow_setpoint_for_power(3000, 20.0, 10000, water_dt=5.0, min_flow=30, max_flow=55, step=1.0)
    assert sp >= mean + 2.5
    assert sp - (mean + 2.5) < 1.0
    assert flow_setpoint_for_power(0, 20.0, 10000, min_flow=35, max_flow=55) == 35
    assert flow_setpoint_for_power(50000, 20.0, 10000, min_flow=35, max_flow=55) == 55


def test_cop_falls_with_flow_temperature_and_rises_with_outdoor_temperature():
    assert cop_estimate(35.0, 7.0) > cop_estimate(45.0, 7.0) > cop_estimate(55.0, 7.0)
    assert cop_estimate(40.0, 12.0) > cop_estimate(40.0, 0.0)
    assert 1.5 <= cop_estimate(60.0, -15.0) <= 3.0
    assert cop_estimate(21.0, 20.0) < 15.0  # tiny lift can't blow up
    # The gradient that makes low-and-slow pay: every 5 C of flow matters,
    # even on a mild day, instead of a hard ceiling flattening it.
    c25, c30, c35, c45 = (cop_estimate(f, 10.0) for f in (25.0, 30.0, 35.0, 45.0))
    assert c25 > c30 > c35 > c45
    assert 5.0 < c25 < 6.5 and 4.2 < c30 < 5.2 and 3.5 < c35 < 4.5 and 2.5 < c45 < 3.3


def test_implied_eta_round_trips_through_cop_estimate():
    cop = cop_estimate(42.0, 5.0, eta=0.47)
    assert abs(implied_eta(cop, 42.0, 5.0) - 0.47) < 1e-9
    assert implied_eta(None, 42.0, 5.0) is None
    assert implied_eta(3.0, 22.0, 20.0) is None
    assert implied_eta(20.0, 42.0, 5.0) is None   # above the parasitic limit


def test_implied_thermal_mass_from_a_heating_interval():
    # 4 kW in, 1 kW lost, half an hour -> 1.5 kWh net into the fabric; room rose 0.25C
    assert abs(implied_thermal_mass(4000, 1000, 0.25, 0.5) - 6000) < 1e-6
    assert implied_thermal_mass(4000, 1000, 0.0, 0.5) is None
    assert implied_thermal_mass(500, 1000, 0.3, 0.5) is None


def test_steady_state_loss_matches_the_thermal_model():
    p = _params()
    # 0.03 C/h/C * 15C * 8000 Wh/C = 3600 W, + 100 W fixed, - 200 W gains
    assert abs(steady_state_loss_w(20.0, 5.0, p) - 3500.0) < 1e-6


def test_plan_holds_the_room_in_the_band_on_a_flat_tariff():
    p = _params()
    n = 48
    plan, status = plan_heating(20.0, [5.0] * n, [20.0] * n, [20.0] * n, p,
                                comfort_below=1.0, comfort_above=1.0)
    assert status in ("optimal", "fallback")
    assert len(plan) == n
    # Tracks the target, not the bottom of the band -- a flat tariff
    # gives nothing to exploit by letting the room drift.
    for s in plan:
        assert 19.7 <= s["temp"] <= 20.3
    # Roughly the steady-state loss each half hour (3.5 kW * 0.5 h)
    total = sum(s["heat_kwh"] for s in plan)
    assert 0.8 * 3.5 * 0.5 * n <= total <= 1.2 * 3.5 * 0.5 * n


def test_plan_shifts_heat_into_cheap_slots_when_mass_allows():
    # Big thermal mass, modest loss (UA = 0.0125 * 20000 = 250 W/K -> 3.75 kW at 15 K)
    p = _params(thermal_mass_wh_per_c=20000, heat_loss_degrees=0.0125)
    n = 48
    rates = [10.0] * n
    for i in range(16, 24):   # an expensive 4h block
        rates[i] = 40.0
    plan, status = plan_heating(20.0, [5.0] * n, rates, [20.0] * n, p,
                                comfort_below=1.0, comfort_above=1.0)
    if status != "optimal":
        return  # no solver on this machine -- the fallback is a hold, not a shift
    cheap_before = sum(s["heat_kwh"] for s in plan[8:16])
    expensive = sum(s["heat_kwh"] for s in plan[16:24])
    assert cheap_before > expensive
    # Pre-heats above target before the peak, coasts down through it, and
    # never leaves the comfort band.
    assert max(s["temp"] for s in plan[8:16]) > 20.1
    assert min(s["temp"] for s in plan[16:24]) < 19.9
    assert min(s["temp"] for s in plan[16:24]) >= 18.9


def test_plan_prefers_low_flow_heat_and_only_pushes_harder_when_the_price_gap_pays():
    p = _params()
    n = 8
    plan, status = plan_heating(20.0, [5.0] * n, [20.0] * n, [20.0] * n, p,
                                low_flow_power_w=3000, cop_low_curve=[4.0] * n,
                                cop_high_curve=[2.5] * n)
    if status != "optimal":
        return
    # Steady state needs 3.5 kW; low-flow covers 3 kW, so some high-flow heat
    # is unavoidable -- but the blended COP stays well above the high-flow one.
    assert all(s["cop"] > 3.0 for s in plan)


def test_plan_falls_back_gracefully_on_empty_input():
    assert plan_heating(20.0, [], [], [], _params()) == ([], "empty")


def test_decide_flow_command_hysteresis_and_rate_limit():
    # Off, small demand: stays off. Off, demand >= half of min output: on.
    assert decide_flow_command(500, False, 2000, None, 38)[0] is False
    assert decide_flow_command(1000, False, 2000, None, 38)[0] is True
    # On, demand drops below 20% of min output: off; between 20% and 50%: stays on.
    assert decide_flow_command(300, True, 2000, 38, 36)[0] is False
    assert decide_flow_command(700, True, 2000, 38, 36)[0] is True
    # Setpoint moves at most max_step per tick.
    assert decide_flow_command(5000, True, 2000, 38, 50, max_step=3)[1] == 41
    assert decide_flow_command(1000, True, 2000, 45, 35, max_step=3)[1] == 42
    assert decide_flow_command(1000, True, 2000, None, 35, max_step=3)[1] == 35


def test_plan_recovers_from_a_setback_by_ramping_not_bursting():
    # Room half a degree below target (about 4 kWh short): without
    # smoothing the cheapest plan slams a full-power slot to catch up;
    # with it, output ramps and the first slot is well under full power.
    p = _params(thermal_mass_wh_per_c=8000, heat_loss_degrees=0.03)
    n = 24
    burst, s1 = plan_heating(19.5, [5.0] * n, [20.0] * n, [20.0] * n, p,
                             smoothing_cost_per_kwh_change=0.0, heat_kwh_prev=0.0)
    smooth, s2 = plan_heating(19.5, [5.0] * n, [20.0] * n, [20.0] * n, p,
                              smoothing_cost_per_kwh_change=0.02, heat_kwh_prev=0.0)
    if s1 != "optimal" or s2 != "optimal":
        return
    max_slot_kwh = 7000 * 0.5 / 1000
    assert burst[0]["heat_kwh"] > 0.8 * max_slot_kwh
    assert smooth[0]["heat_kwh"] < 0.7 * max_slot_kwh
    # ...and the largest step between consecutive slots is smaller.
    step = lambda plan: max(abs(plan[i]["heat_kwh"] - plan[i - 1]["heat_kwh"]) for i in range(1, n))
    assert step(smooth) < step(burst)
    # Still gets the room back near target within the horizon.
    assert smooth[-1]["temp"] > 19.6


def test_solar_gain_curve_reduces_the_heat_the_plan_delivers():
    p = _params()
    n = 24
    base, s1 = plan_heating(20.0, [8.0] * n, [20.0] * n, [20.0] * n, p)
    sunny, s2 = plan_heating(20.0, [8.0] * n, [20.0] * n, [20.0] * n, p,
                             gain_curve_w=[1500.0] * n)
    assert sum(x["heat_kwh"] for x in sunny) < 0.6 * sum(x["heat_kwh"] for x in base)
    assert all(19.7 <= x["temp"] <= 20.3 for x in sunny)   # still on target, just needing less


def test_heat_segments_marginal_cop_falls_with_each_flow_step():
    segs = heat_segments(15.0, 10.0, 10000, 0.45, 25.0, 50.0)
    assert len(segs) == 6
    cops = [c for _, c in segs]
    assert all(a > b for a, b in zip(cops, cops[1:]))
    assert all(w > 0 for w, _ in segs)


def test_staircase_plan_runs_flat_instead_of_bursting():
    # A day's heat at 10 C outside: with the staircase the cheapest plan is
    # a steady trickle -- most slots in a narrow band, no block at high flow.
    p = _params(heat_loss_degrees=0.0125, thermal_mass_wh_per_c=8000, heat_gain_static=0.0, heat_loss_watts=0.0)
    n = 24
    segs = [heat_segments(15.0, 10.0, 10000, 0.45, 25.0, 50.0)] * n
    plan, status = plan_heating(15.0, [10.0] * n, [10.0] * n, [15.0] * n, p, segment_curve=segs,
                                heat_kwh_prev=0.25)
    if status != "optimal":
        return
    heats = [x["heat_kwh"] for x in plan]
    # 0.0125 * 8000 * 5 K = 500 W loss -> 0.25 kWh per slot, delivered evenly
    assert max(heats) - min(heats) < 0.1, heats
    assert all(14.5 <= x["temp"] <= 15.5 for x in plan)


def test_minimum_output_means_no_trickle_slots():
    p = _params(heat_loss_degrees=0.003, thermal_mass_wh_per_c=8000, heat_gain_static=0.0, heat_loss_watts=0.0)
    n = 24
    segs = [heat_segments(15.0, 10.0, 10000, 0.45, 25.0, 50.0)] * n
    plan, status = plan_heating(15.0, [10.0] * n, [10.0] * n, [15.0] * n, p, segment_curve=segs,
                                min_power_w=1500.0)
    if status != "optimal":
        return
    for x in plan:
        # 120 W loss: never a trickle -- off, or at least the radiators' full
        # output at 25 C flow (below the 1.5 kW minimum, so that's the floor).
        assert x["heat_kwh"] < 1e-6 or x["heat_kwh"] >= 0.35, x["heat_kwh"]


def test_integer_plan_falls_back_to_the_continuous_one_if_the_solver_gives_up():
    import pulp
    p = _params()
    n = 24
    segs = [heat_segments(15.0, 5.0, 10000, 0.45, 25.0, 50.0)] * n
    class GivesUp(pulp.PULP_CBC_CMD):
        def actualSolve(self, lp, **kw):
            if any(v.cat == pulp.LpInteger for v in lp.variables()):
                lp.status = pulp.LpStatusNotSolved
                return lp.status
            return super().actualSolve(lp, **kw)
    plan, status = plan_heating(15.0, [5.0] * n, [10.0] * n, [15.0] * n, p, segment_curve=segs,
                                min_power_w=2000.0, solver=GivesUp(msg=False))
    assert status == "optimal"
    assert sum(x["heat_kwh"] for x in plan) > 5.0     # still heats the house


def test_measured_thermal_and_electric_power_and_run_cop():
    from core.flow_control import measured_thermal_w, measured_electric_w, run_cop
    assert abs(measured_thermal_w(1.3, 26.0, 23.0) - 4535) < 5      # matches the unit's own ~4.5 kW
    assert measured_thermal_w(0.0, 30.0, 25.0) is None
    assert measured_electric_w(240.0, 4.0) == 1030.0
    assert abs(run_cop(4000.0, 1000.0) - 4.0) < 1e-9
    assert run_cop(4000.0, 100.0) is None      # too small to trust
    assert run_cop(10000.0, 1000.0) is None    # implausible


def test_blocked_slots_get_no_space_heat_and_the_plan_works_around_them():
    p = _params()
    n = 12
    segs = [heat_segments(18.0, 5.0, 10000, 0.45, 25.0, 50.0)] * n
    plan, status = plan_heating(18.0, [5.0] * n, [10.0] * n, [18.0] * n, p, segment_curve=segs,
                                blocked_slots=[0, 1, 2, 3])
    assert all(plan[i]["heat_kwh"] < 1e-6 for i in range(4))
    assert sum(x["heat_kwh"] for x in plan[4:]) > 1.0   # catches up once the tank's done


def _rec(state, temp, cap=32.0):
    return recovery_cap(state, temp, 19.5, flow_max=50.0, cap=cap, safety_min_temp=16.0)


def test_recovery_caps_at_the_setting_until_back_in_the_band():
    cap, st, ev = _rec(None, 19.0)
    assert (cap, ev) == (32.0, "start")
    # A big room warming slowly: the cap never climbs, however long it takes.
    for temp in (19.0, 19.02, 19.05, 19.1):
        cap, st, ev = _rec(st, temp)
        assert (cap, ev) == (32.0, None)
    # Back at the floor isn't enough: it ends 0.2 above, so it can't flicker.
    assert _rec(st, 19.5)[2] is None
    assert _rec(st, 19.7) == (None, None, "end")


def test_recovery_follows_a_changed_setting_straight_away():
    cap, st, _ = _rec(None, 19.0, cap=35.0)
    cap, st, ev = _rec(st, 19.1, cap=32.0)
    assert (cap, ev) == (32.0, None)


def test_recovery_lifts_the_cap_below_the_safety_floor():
    _, st, _ = _rec(None, 19.0)
    assert _rec(st, 15.9) == (None, None, "safety")


def test_mass_from_daily_heat_matches_the_metered_week():
    # 67 kWh a day of heat into a house 12 °C above outside, losing
    # 0.0078 °C/h per °C: about 28,000 Wh/°C, not the 8,000 starting value.
    days = [{"heat_kwh": 67.0, "indoor": 19.4, "outdoor": 7.4}] * 7
    mass = core_flow.mass_from_daily_heat(days, 0.0078, 170.0, 0.0)
    assert 27000 < mass < 29000


def test_mass_from_daily_heat_needs_enough_days_and_a_real_difference():
    two = [{"heat_kwh": 60.0, "indoor": 20.0, "outdoor": 5.0}] * 2
    assert core_flow.mass_from_daily_heat(two, 0.0078, 170.0) is None
    mild = [{"heat_kwh": 5.0, "indoor": 20.0, "outdoor": 18.5}] * 5
    assert core_flow.mass_from_daily_heat(mild, 0.0078, 170.0) is None
    missing = [{"heat_kwh": 60.0, "indoor": None, "outdoor": 5.0}] * 5
    assert core_flow.mass_from_daily_heat(missing, 0.0078, 170.0) is None


def test_fit_daily_balance_finds_the_free_heat():
    # A house losing 270 W/°C with 800 W of free heat and 170 W fixed loss.
    days = []
    for i in range(20):
        out = 4.0 + i * 0.5
        diff = 19.5 - out
        heat_w = 270.0 * diff + 170.0 - 800.0
        days.append({"heat_kwh": heat_w * 24 / 1000.0, "indoor": 19.5, "outdoor": out})
    mass, gains = core_flow.fit_daily_balance(days, 0.0078, 170.0)
    assert 34000 <= mass <= 35300
    assert 780 <= gains <= 820


def test_fit_daily_balance_refuses_flat_weather_and_few_days():
    flat = [{"heat_kwh": 60.0, "indoor": 19.5, "outdoor": 8.0 + (i % 2) * 0.5} for i in range(20)]
    assert core_flow.fit_daily_balance(flat, 0.0078, 170.0) is None
    few = [{"heat_kwh": 40.0 + i * 5, "indoor": 19.5, "outdoor": 12.0 - i} for i in range(5)]
    assert core_flow.fit_daily_balance(few, 0.0078, 170.0) is None


def test_water_offset_is_learned_from_metered_days_and_predicts_the_next():
    from core import flow_control as f
    rated = 27156.0
    # Real days (16-12-2026 replay): hours switched on, setting, room, metered heat.
    days = [dict(heat_kwh=h, hours=o, setpoint=s, room=r) for h, o, s, r in
            [(61, 21.8, 28.8, 19.41), (53, 20.4, 28.1, 19.58), (49, 21.6, 27.3, 19.63), (53, 22.0, 27.4, 19.63),
             (93, 21.8, 31.1, 18.91), (90, 22.4, 30.1, 19.41), (61, 21.8, 28.6, 19.59), (55, 22.2, 28.3, 19.62)]]
    off = f.learn_water_offset(days, rated)
    assert 1.9 < off < 2.6
    predicted = f.emitter_output_w(28.0 - 2.5 + off, 20.33, rated) * 22.3 / 1000
    assert abs(predicted - 50) < 5
    assert f.emitter_output_w(28.0 - 2.5, 20.33, rated) * 22.3 / 1000 < 35   # what it planned before


def test_water_offset_needs_a_real_day_and_stays_in_range():
    from core import flow_control as f
    assert f.learn_water_offset([], 20000) is None
    assert f.learn_water_offset([dict(heat_kwh=5, hours=2, setpoint=28, room=20)], 20000) is None
    assert f.learn_water_offset([dict(heat_kwh=200, hours=24, setpoint=25, room=20)], 5000) == f.MAX_WATER_OFFSET
    assert f.learn_water_offset([dict(heat_kwh=1, hours=24, setpoint=45, room=20)], 20000) == 0.0


def _sessions(start, runs):
    """runs: [(minutes on, minutes off after)], behind a clipped first session."""
    from datetime import timedelta
    out, t = [{"state": "off", "start": start.isoformat(), "end": start.isoformat()}], start
    for on, off in runs:
        out.append({"state": "on", "start": t.isoformat(), "end": (t + timedelta(minutes=on)).isoformat()})
        t += timedelta(minutes=on + off)
    return out


def test_cycling_verdict():
    from datetime import datetime, timezone
    from core import flow_control as f
    t = datetime(2026, 12, 15, 0, 0, tzinfo=timezone.utc)
    ok = f.cycling_stats(_sessions(t, [(70, 100)] * 8), t)
    assert (ok["verdict"], ok["starts"], ok["median_min"], ok["max_starts_per_hour"]) == ("ok", 8, 70, 1)
    assert f.cycling_stats(_sessions(t, [(70, 100), (4, 60), (70, 100)]), t)["verdict"] == "ok"   # one odd run
    assert f.cycling_stats(_sessions(t, [(5, 60)] * 3), t)["verdict"] == "short_cycling"
    assert f.cycling_stats(_sessions(t, [(11, 3)] * 5), t)["verdict"] == "short_cycling"
    assert f.cycling_stats([], t) is None


def test_steady_runs_for_hours_then_rests():
    from core import flow_control as f
    assert 36 < f.steady_water_temp(5959, 20.0, 26699) < 40
    assert [f.steady_phase(p, r, 20.0) for p, r in
            [(None, 19.9), ("run", 20.4), ("run", 20.5), ("rest", 20.1), ("rest", 19.9)]] == \
        ["run", "run", "rest", "rest", "run"]


def test_the_setpoint_follows_under_the_water():
    from core import flow_control as f
    assert f.ride_setpoint(27, 25) == 27      # starting: the plan's, the lowest
    assert f.ride_setpoint(27, 37) == 32      # where 27 would have stopped it
    assert f.ride_setpoint(27, 60) == 41      # water never past 50
    for water in range(31, 51):               # always below the water, never 9 below it
        assert 0 < water - f.ride_setpoint(27, water) < f.STOP_ABOVE_SETPOINT_C + 0.1


def test_the_steady_plan_runs_at_the_lowest_output_then_rests():
    from core import flow_control as f
    from core.thermal import ThermalParams
    p = ThermalParams(heat_loss_degrees=0.0078, heat_loss_watts=170.0, heat_gain_static=637.0,
                      thermal_mass_wh_per_c=35561.0)
    plan = f.steady_plan(19.9, None, 20.0, [8.0] * 96, [20.0] * 96, p, 5526.0, [6.0] * 96, blocked_slots=[2, 3])
    on = [r["heat_kwh"] > 0 for r in plan]
    assert on[:5] == [True, True, False, False, True]                   # the tank's slots stay the tank's
    assert {round(r["heat_kwh"], 3) for r in plan} == {0.0, 2.763}      # only ever the lowest speed
    runs = "".join("x" if v else "." for v in on[4:]).replace(".", " ").split()
    assert max(map(len, runs)) >= 8 and len(runs) <= 4                  # hours each, a few over two days
    assert all(19.8 < r["temp"] < 20.7 for r in plan)
    assert abs(plan[0]["cost"] - 2.763 / 6.0 * 0.20) < 1e-3


def test_the_why_figures_add_up():
    from core import flow_control as f
    from core.thermal import ThermalParams
    p = ThermalParams(heat_loss_degrees=0.0078, heat_loss_watts=170.0, heat_gain_static=637.0,
                      thermal_mass_wh_per_c=35561.0)
    w = f.steady_facts(18.6, 20.0, 8.0, 9.0, p, 5500.0, 5500.0, 36.0, 0.45)
    assert (w["loss_kw"], w["run_kw"], w["cold"], w["stop_at"]) == (2.47, 5.5, "no", 20.5)
    assert w["copes_down_to"] == -2 and 15 < w["hotter_pct"] < 30
    assert 5 < w["run_h"] < 8 and 5 < w["rest_h"] < 8
    w = f.steady_facts(20.0, 20.0, -8.0, -8.0, p, 5500.0, 7000.0, 41.0, 0.45)
    assert w["cold"] == "yes" and "run_h" not in w          # no spare heat: it never gets to rest


def test_a_burst_does_not_drag_the_setpoint_up():
    from core import flow_control as f
    assert f.ride_setpoint(25, 39) == 34
    assert f.ride_setpoint(25, 42, fast=True) == 35          # the burst: 3 °C hotter, the setpoint hardly moves
    assert f.ride_setpoint(25, 39, fast=True) == 32          # after it: well back, so the unit slows down
