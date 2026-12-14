from core.config import SiteConfig, Mode
from core import optimizer

from helpers import make_slots


class _FakeVar:
    """Minimal stand-in for an LpVariable/LpAffineExpression — pulp.value()
    just calls x.value(), so this is all _val needs to be exercised
    without a full LP solve."""
    def __init__(self, v):
        self._v = v

    def value(self):
        return self._v


def test_val_replaces_nan_and_inf_not_just_none():
    """`pulp.value(x) or 0.0` looks like a safe fallback but isn't: NaN is
    truthy in Python, so that pattern lets a stray NaN through unchanged.
    This is exactly the bug that shipped a corrupted plan_table to a real
    deployment — a NaN slot value produced a shortened, misaligned row
    once published. _val must catch NaN/inf explicitly, not just None."""
    assert optimizer._val(_FakeVar(None)) == 0.0
    assert optimizer._val(_FakeVar(float("nan"))) == 0.0
    assert optimizer._val(_FakeVar(float("inf"))) == 0.0
    assert optimizer._val(_FakeVar(float("-inf"))) == 0.0
    assert optimizer._val(_FakeVar(3.5)) == 3.5
    assert optimizer._val(_FakeVar(0.0)) == 0.0

CHEAP = 0.10
EPS_COST = 1e-6


def base_cfg(**overrides):
    defaults = dict(battery_kwh=10.0, efficiency=0.9, floor_soc=0.0,
                     charge_kw=20.0, discharge_kw=20.0, export_rate_kw=20.0,
                     cheap_rate=CHEAP, min_export_pct=0.0)
    defaults.update(overrides)
    return SiteConfig(**defaults)


def test_on_peak_import_zero_when_reserve_feasible():
    """One cheap slot followed by an on-peak stretch the fully-charged
    battery can cover in full — no grid import should occur on any
    on-peak slot (spec: GridImport = 0 for on-peak slots when normal /
    not storm)."""
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 1.0}] + \
        [{"imp": 0.30, "exp": 0.05, "load": 1.0} for _ in range(4)]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    for i, s in enumerate(result.slots):
        if s["imp"] > CHEAP:
            assert result.cost_trace[i]["grid_in"] - s["charge"] < 1e-6, \
                f"slot {i} imported from the grid to serve load on an on-peak slot"


def test_eco_only_exports_on_a_genuinely_exceptional_margin():
    """eco used to hard-block battery export at any price (export_ub
    forced to 0 regardless of cfg) — replaced by a soft, much higher
    export-specific degradation cost (EXPORT_DEGRADATION_OVERRIDES),
    so a normal good export slot still doesn't sell (same as before in
    practice), but a genuinely exceptional one now can, rather than
    being hard-blocked no matter how good the price gets."""
    eff = 0.9
    export_degradation = 0.25
    # profit = 0.30*0.9 - 0.10/0.9 - 0.25 = 0.27 - 0.111 - 0.25 = -0.091
    ordinary = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.30, "load": 0.0} for _ in range(2)]
    # profit = 0.60*0.9 - 0.10/0.9 - 0.25 = 0.54 - 0.111 - 0.25 = +0.179
    exceptional = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.60, "load": 0.0} for _ in range(2)]

    cfg = base_cfg(mode=Mode.ECO, degradation=0.09,
                    export_degradation=export_degradation, efficiency=eff)

    slots_ordinary = make_slots(ordinary, CHEAP)
    result_ordinary = optimizer.solve(slots_ordinary, soc0_pct=0.0, cfg=cfg)
    assert all(s["export"] == 0 for s in result_ordinary.slots), \
        "eco should still hold at an ordinary good export price"

    slots_exceptional = make_slots(exceptional, CHEAP)
    result_exceptional = optimizer.solve(slots_exceptional, soc0_pct=0.0, cfg=cfg)
    assert any(s["export"] > 0 for s in result_exceptional.slots), \
        "eco should sell when the margin genuinely clears its (high) export bar"


def test_balanced_exports_only_when_profitable():
    """soc0=0 (nothing pre-charged to sell "for free") isolates a genuine
    buy-low-sell-high cycle: the battery must grid-charge at the cheap
    rate before it has anything to export, so the true cost basis per
    battery-kWh cycled is imp/eff (efficiency lost once going in),
    revenue is exp*eff (efficiency lost once coming out), and profit is
    exp*eff - imp/eff - degradation — the round-trip version of the
    spec's "only export if the margin beats the degradation cost" rule."""
    degradation = 0.05
    eff = 0.9
    # profit = 0.30*0.9 - 0.10/0.9 - 0.05 = 0.27 - 0.111 - 0.05 = +0.109
    profitable = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.30, "load": 0.0} for _ in range(2)]
    # profit = 0.15*0.9 - 0.10/0.9 - 0.05 = 0.135 - 0.111 - 0.05 = -0.026
    unprofitable = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.15, "load": 0.0} for _ in range(2)]

    cfg = base_cfg(mode=Mode.BALANCED, degradation=degradation, efficiency=eff)

    slots_p = make_slots(profitable, CHEAP)
    result_p = optimizer.solve(slots_p, soc0_pct=0.0, cfg=cfg)
    assert any(s["export"] > 0 for s in result_p.slots), \
        "balanced mode should export in a genuinely profitable slot"

    slots_u = make_slots(unprofitable, CHEAP)
    result_u = optimizer.solve(slots_u, soc0_pct=0.0, cfg=cfg)
    assert all(s["export"] == 0 for s in result_u.slots), \
        "balanced mode should not export when the margin is below the degradation cost"


def test_max_profit_exports_fully_where_balanced_would_not():
    """max_profit's export cost used to be hard-forced to 0 regardless
    of what was configured (sold at literally any positive margin) —
    replaced by a small real floor (EXPORT_DEGRADATION_OVERRIDES,
    0.03) instead, still much lower than balanced's, but a genuine
    number rather than a special-cased override."""
    degradation_balanced = 0.05
    export_degradation_max_profit = 0.03
    eff = 0.9
    # profit (balanced) = 0.17*0.9 - 0.10/0.9 - 0.05 = -0.008 (unprofitable)
    # profit (max_profit) = 0.17*0.9 - 0.10/0.9 - 0.03 = +0.012 (profitable)
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.17, "load": 0.0} for _ in range(2)]

    slots_bal = make_slots(rows, CHEAP)
    cfg_bal = base_cfg(mode=Mode.BALANCED, degradation=degradation_balanced, efficiency=eff)
    result_bal = optimizer.solve(slots_bal, soc0_pct=0.0, cfg=cfg_bal)
    assert all(s["export"] == 0 for s in result_bal.slots)

    slots_mp = make_slots(rows, CHEAP)
    cfg_mp = base_cfg(mode=Mode.MAX_PROFIT, export_degradation=export_degradation_max_profit,
                       efficiency=eff)
    result_mp = optimizer.solve(slots_mp, soc0_pct=0.0, cfg=cfg_mp)
    assert any(s["export"] > 0 for s in result_mp.slots), \
        "max_profit's small export floor should still find this margin worth selling"


def test_flat_rate_shortfall_prefers_using_battery_now_over_later():
    """Real-world report: with SoC at 100% and a dead-flat on-peak rate
    for many hours, the LP is otherwise economically indifferent about
    WHICH slots get battery vs grid, since £ saved = kWh discharged x
    price regardless of timing — and previously just landed on whichever
    allocation it reached first, which could mean a fully-charged
    battery sitting completely unused for hours (reading as "ECO is
    still costing me money" even though total plan cost was identical),
    then dumping its entire remaining capacity into the last few slots.
    Same price either way, but self-consuming NOW is a genuinely better
    habit than gambling everything on a later window a re-solve can't
    claw back from if that forecast turns out wrong.

    Deliberately shaped like the real report (several smaller early
    loads, then bigger ones later) with total demand (12kWh) exceeding
    usable battery capacity (10kWh) so a real shortfall is unavoidable
    SOMEWHERE — confirmed this fixture actually discriminates (fails
    without TIEBREAK_EPSILON doing anything, e.g. at a too-small value
    swamped by the solver's own numerical tolerance) before trusting it,
    rather than assuming a plausible-looking fixture would catch a
    regression here."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 1.0} for _ in range(4)] + \
        [{"imp": 0.30, "exp": 0.05, "load": 4.0} for _ in range(2)]
    slots = make_slots(rows, CHEAP)  # none of these qualify as cheap (0.30 > CHEAP)
    cfg = base_cfg(battery_kwh=10.0, mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    grid_in = [round(c["grid_in"], 3) for c in result.cost_trace]
    assert all(g < EPS_COST for g in grid_in[:-1]), (
        f"every slot except the last should be fully covered by the battery, not deferred: {grid_in}"
    )
    assert grid_in[-1] > EPS_COST, (
        "the unavoidable shortfall should land entirely on the last slot, not be spread earlier"
    )


def test_on_peak_self_consumption_not_deferred_for_a_real_future_cheap_window():
    """Real-world report, still broken after the tiebreak fix above: with
    a GENUINE future off-peak window inside the horizon (unlike the
    flat-rate-forever fixture above, which never triggers the reserve
    constraint at all), the on-peak reserve mechanism and the immediate
    on-peak self-consumption requirement shared the same RESERVE_PENALTY
    weight and modelled soc as one shared pool — so using the battery to
    cover an early on-peak slot's own unavoidable load looked, to the
    reserve constraint, exactly like "eating into" reserve meant for
    later, even though that same load had to be paid for from *somewhere*
    regardless of source. The solver reliably chose to import now and
    hold SoC at 100% instead, only touching the battery once close enough
    to the cheap window that holding back stopped helping — reproduced
    end-to-end against the exact real reported plan. Confirmed this
    wasn't just an under-weighted penalty: even scaling the immediate
    penalty to an absurd 1e12 per kWh had zero effect (a real solver
    conditioning failure at that scale, not an economics problem) —
    the actual fix credits battery already spent on a slot's own
    mandatory self-consumption back against the reserve requirement,
    since that spend was never a discretionary choice.

    Total on-peak demand (6kWh across 6 slots) exceeds usable battery
    capacity (4kWh) so a real shortfall is unavoidable somewhere, with a
    genuine cheap window right after — confirmed this fixture reproduces
    the exact broken pattern (SoC pinned at 100%, grid covering the early
    slots in full) before trusting it."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 1.0} for _ in range(6)] + \
        [{"imp": 0.05, "exp": 0.02, "load": 1.0} for _ in range(2)]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=4.0, floor_soc=0.0, mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    grid_in = [round(c["grid_in"], 3) for c in result.cost_trace]
    on_peak = grid_in[:6]
    assert all(g < EPS_COST for g in on_peak[:2]), (
        f"the fully-charged battery should cover the earliest on-peak slots first, not defer to grid: {on_peak}"
    )
    assert on_peak[-1] > EPS_COST, (
        f"the unavoidable shortfall should land closest to the cheap window, not at the start: {on_peak}"
    )


def test_pv_always_serves_load_before_battery_even_under_terminal_shortfall():
    """Real-world report (screenshot + live plan table): grid was importing
    to cover load in slots where PV was simultaneously being generated
    and available, and the plan showed grid cost during hours the user
    confirmed never actually pull from the grid. Root cause: once a
    later slot's on-peak/reserve shortfall becomes genuinely unavoidable
    (total demand across the whole stretch exceeds what PV+battery can
    supply), RESERVE_PENALTY's flat per-kWh weight gave the solver an
    incentive to shave that terminal shortfall by any fraction, however
    tiny — including routing current PV into the battery instead of
    straight to load, and importing grid to cover that same load
    instead, even though that trade loses real money at far worse than
    1000:1 odds against the reserve penalty it marginally reduces.

    Fixture mirrors the real report: substantial PV available in the
    early slots, load that grows enough later that total demand
    genuinely exceeds capacity (an unavoidable shortfall must land
    somewhere) — before the fix, this reproduced grid import in an
    early, PV-rich slot with PV simultaneously diverted into the
    battery instead of load."""
    rows = [
        {"imp": 0.30, "exp": 0.24, "pv": 2.0, "load": 3.0},
        {"imp": 0.30, "exp": 0.24, "pv": 1.0, "load": 2.5},
        {"imp": 0.30, "exp": 0.20, "pv": 0.0, "load": 5.0},
        {"imp": 0.30, "exp": 0.20, "pv": 0.0, "load": 5.0},
        {"imp": 0.30, "exp": 0.20, "pv": 0.0, "load": 5.0},
    ]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=10.0, floor_soc=10.0, mode=Mode.ECO, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    # Slot 0 has 2.0 pv against 3.0 load: PV must be used for load first,
    # so grid should only ever cover the genuine post-PV/battery gap,
    # never a gap that exists only because PV was diverted elsewhere.
    assert result.cost_trace[0]["grid_in"] < 1.0 + EPS_COST, (
        f"slot 0 imported more than the real PV-and-battery-adjusted deficit: {result.cost_trace[0]['grid_in']}"
    )


def test_charging_blocked_outside_cheap_slots():
    rows = [{"imp": 0.30, "exp": 0.05, "load": 1.0} for _ in range(3)]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(mode=Mode.BALANCED)
    result = optimizer.solve(slots, soc0_pct=50.0, cfg=cfg)
    assert all(s["charge"] == 0.0 for s in result.slots)


def test_battery_never_drains_for_load_during_a_cheap_slot():
    """Real-world report: with a fully-charged battery and nothing better
    to do with the charge, the optimiser still drained it to serve load
    during genuinely cheap slots, because battery self-consumption only
    costs the degradation rate in the objective — and degradation
    (typically ~5p/kWh) is very often *less* than a cheap import rate
    (e.g. 10p), making the LP "prefer" cycling stored charge over
    importing fresh at that same cheap rate. That's a real net loss, not
    a saving: the charge came from the grid at this same cheap rate a
    slot or two ago (or will be topped up at it again shortly), so the
    round trip only adds efficiency loss and wear for nothing. Off-peak
    load must come straight from grid (or PV) whenever the battery isn't
    also being charged that slot, matching the old heuristic's own
    explicit "leave the battery alone and import instead" rule."""
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 1.0} for _ in range(3)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=20.0, mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    assert all(t == 100.0 for t in result.trace[:3]), (
        "the battery should stay untouched — load should come straight "
        "from the grid at the same cheap rate, not cycle stored charge"
    )
    assert all(c["battery_kwh"] == 0.0 for c in result.cost_trace[:3])


def test_power_down_reward_reports_correctly_once_self_consumption_already_wins():
    """Octoplus Power Down (formerly Saving Sessions) pays octopoints for
    importing LESS than a predicted per-slot baseline. This used to be
    tested by contrasting a high-degradation slot with and without the
    reward (without it, importing was cheaper than the net degradation
    cost, so the LP imported; with it, the reward tipped the balance).
    That contrast no longer exists: the on-peak hard self-consumption
    rule (see test_on_peak_self_consumption_always_wins_over_import_*)
    now forces the battery to cover on-peak load regardless of
    degradation or any reward, so grid_in is already near its practical
    minimum either way. What's still worth checking is that the reward
    figure itself is reported accurately — and still never leaks into
    the real £ delta — once that (now baseline-driven) self-consumption
    happens to clear the baseline."""
    baseline = 1.0
    points_per_kwh = 500  # 500/800 = 0.625 £/kWh reward
    rows_with = [{"imp": 0.30, "exp": 0.05, "load": 1.0,
                  "power_down_baseline_kwh": baseline,
                  "power_down_points_per_kwh": points_per_kwh}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=20.0,
                    mode=Mode.BALANCED, degradation=0.40)  # > the 0.30 import rate

    result_with = optimizer.solve(make_slots(rows_with, CHEAP), soc0_pct=100.0, cfg=cfg)
    assert not result_with.infeasible

    assert result_with.cost_trace[0]["grid_in"] < 0.5, \
        "the hard self-consumption rule should already clear the baseline on its own"
    assert result_with.cost_trace[0]["session_reward_gbp"] > 0.5, \
        "should report real, non-trivial reward credit for beating the baseline"
    # The reward must NEVER leak into the real £ figures — those track
    # actual grid_in/grid_out at the real tariff rates only.
    real_delta = 0.30 * result_with.cost_trace[0]["grid_in"] - 0.05 * 0.0
    assert abs(result_with.cost_trace[0]["delta"] - real_delta) < 1e-3, \
        "delta must reflect only the real import/export cost, not the session reward"


def test_on_peak_self_consumption_always_wins_over_import_even_at_high_degradation():
    """Explicit user policy: on-peak import should never be a choice when
    the battery has charge to give instead — self-consumption from the
    battery must win over importing, full stop, even when degradation
    alone would have made importing the "cheaper" choice under the old
    pure economic trade-off (degradation here is deliberately set above
    the import rate — previously that alone was enough to make the LP
    import instead, see the now-updated power-down reward test above)."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 1.0}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=20.0,
                    mode=Mode.BALANCED, degradation=0.40)

    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    assert result.cost_trace[0]["grid_in"] < 0.05, (
        "the battery has charge above the floor — it must fully cover this "
        "slot's load instead of importing, even though degradation alone "
        "costs more than the avoided import"
    )


def test_on_peak_self_consumption_preference_falls_back_to_import_when_battery_empty():
    """The hard self-consumption preference is soft-enforced (a heavily
    penalised slack), not a hard >= bound on batt_to_load, specifically
    so a genuinely depleted battery can't make the whole 48h LP
    infeasible — grid import must still be able to step in as a last
    resort, exactly the same infeasibility risk already ruled out for
    the on-peak reserve constraint."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 1.0}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=20.0,
                    mode=Mode.BALANCED, degradation=0.40)

    result = optimizer.solve(slots, soc0_pct=0.0, cfg=cfg)
    assert not result.infeasible, (
        "an empty battery must never make the whole plan infeasible — "
        "grid import has to be allowed to cover this slot's load"
    )
    assert result.cost_trace[0]["grid_in"] > 0.95


def test_power_down_reward_stays_feasible_when_forced_above_baseline():
    """A predicted baseline is just a historical average — a genuinely
    higher-than-usual load can legitimately force grid_in above it with
    no way around it (no battery/PV available at all here). This must
    stay solvable (not infeasible) and report zero reward, never a
    negative one, for that slot."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 5.0,
             "power_down_baseline_kwh": 1.0, "power_down_points_per_kwh": 500}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=0.0,
                    mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=cfg)
    assert not result.infeasible
    assert abs(result.cost_trace[0]["grid_in"] - 5.0) < 1e-3, \
        "with no battery/PV available, all 5kWh of load must come from grid regardless of baseline"
    assert result.cost_trace[0]["session_reward_gbp"] == 0.0, \
        "genuinely forced above baseline should report zero reward, not a negative one"


def test_power_up_reward_credits_import_above_baseline():
    """Power Up (formerly Free Electricity Sessions) credits back the
    unit rate for consumption above a predicted baseline — literally
    "equal to the value of your current unit rate... multiplied by the
    increase in kWh consumed" per Octopus's own T&Cs. That makes it a
    break-even credit for the excess portion, not a flat profit margin
    the LP would necessarily choose to chase — so this verifies the
    *calculation* directly (grid_in forced to an exact known value via
    zero battery/PV availability) rather than an incentive the solver
    might be indifferent about, and checks the reward is isolated from
    the real £ figures exactly like the Power Down case."""
    rows = [{"imp": 0.20, "exp": 0.05, "load": 2.0, "power_up_baseline_kwh": 0.5}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=0.0,
                    mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=cfg)
    assert not result.infeasible
    assert abs(result.cost_trace[0]["grid_in"] - 2.0) < 1e-3, \
        "no battery/PV available -- all 2kWh of load must come from grid regardless of baseline"
    expected_reward = (2.0 - 0.5) * 0.20  # excess above baseline, credited at this slot's own rate
    assert abs(result.cost_trace[0]["session_reward_gbp"] - expected_reward) < 1e-3
    real_delta = 0.20 * 2.0 - 0.05 * 0.0
    assert abs(result.cost_trace[0]["delta"] - real_delta) < 1e-3, \
        "delta must reflect only the real import cost, not the Power Up credit"


def test_power_up_reward_stays_feasible_when_naturally_below_baseline():
    """Sitting below a Power Up baseline is the routine case (most
    slots, most days) — this must solve cleanly and report zero reward,
    never a negative one and never able to be gamed into claiming
    credit that wasn't earned."""
    rows = [{"imp": 0.20, "exp": 0.05, "load": 0.2, "power_up_baseline_kwh": 5.0}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=0.0,
                    mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=cfg)
    assert not result.infeasible
    assert result.cost_trace[0]["session_reward_gbp"] == 0.0


def test_power_up_reward_big_m_covers_baseline_exceeding_slot_capacity():
    """The Big-M gating pu_excess must cover the gap in BOTH directions:
    a plain "how far above baseline could grid_in go" bound (max_c+load)
    is NOT enough on its own if the baseline forecast itself is larger
    than that — a real possibility, since the baseline is an independent
    historical prediction, not derived from this slot's own charge/load
    capacity. Deliberately construct exactly that (baseline far exceeds
    what this slot could possibly import) to prove the fix covers this
    direction too, not just the one the first failing test caught."""
    rows = [{"imp": 0.20, "exp": 0.05, "load": 0.2, "power_up_baseline_kwh": 50.0}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, charge_kw=4.0, discharge_kw=0.0,
                    mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=cfg)
    assert not result.infeasible
    assert result.cost_trace[0]["session_reward_gbp"] == 0.0


def test_power_down_export_reward_incentivizes_exporting_above_baseline():
    """Power Down's export-side baseline (confirmed real via a user's
    own HA entity data — a genuine, separately-forecast per-half-hour
    export curve alongside the import baseline, for the same joined
    session) is modelled as a reward for exporting MORE than that
    prediction, on the reasoning that "reduce your net demand on the
    grid" extends naturally to "push more back onto it" — it reuses the
    same session's points_per_kwh rather than a separate rate. Set up a
    slot where, without the reward, discharging to export is a net loss
    (export_degradation costs more than the export rate earns) — so the
    LP should keep the battery charged. With a large enough reward, it
    should discharge specifically to beat the export baseline."""
    export_degradation = 0.40  # deliberately more than the 0.05 export rate
    baseline = 1.0
    points_per_kwh = 500  # 500/800 = 0.625 £/kWh reward
    rows_with = [{"imp": 0.30, "exp": 0.05, "load": 0.0,
                  "power_down_export_baseline_kwh": baseline,
                  "power_down_points_per_kwh": points_per_kwh}]
    rows_without = [{"imp": 0.30, "exp": 0.05, "load": 0.0}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=20.0,
                    mode=Mode.BALANCED, export_degradation=export_degradation)

    result_without = optimizer.solve(make_slots(rows_without, CHEAP), soc0_pct=100.0, cfg=cfg)
    result_with = optimizer.solve(make_slots(rows_with, CHEAP), soc0_pct=100.0, cfg=cfg)
    assert not result_without.infeasible and not result_with.infeasible

    assert result_without.slots[0]["export"] < 1e-3, \
        "without the reward, export_degradation exceeds the export rate — should not discharge to export"
    assert result_with.slots[0]["export"] > 1.0, \
        "with a reward that clears the net cost of discharging, should export above the baseline"
    assert result_with.cost_trace[0]["session_reward_gbp"] > 0.5, \
        "should report real, non-trivial reward credit for beating the export baseline"
    real_delta = -0.05 * (cfg.efficiency * result_with.slots[0]["export"])
    assert abs(result_with.cost_trace[0]["delta"] - real_delta) < 1e-3, \
        "delta must reflect only the real export revenue, not the session reward"


def test_power_down_export_reward_stays_feasible_when_naturally_below_baseline():
    """A predicted export baseline is just a historical average — with
    no PV and no discharge capability at all, grid_out can never reach
    it. This must stay solvable and report zero reward, never negative,
    for that slot."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 0.0, "pv": 0.0,
             "power_down_export_baseline_kwh": 5.0, "power_down_points_per_kwh": 500}]
    cfg = base_cfg(battery_kwh=10.0, floor_soc=0.0, discharge_kw=0.0,
                    mode=Mode.BALANCED)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=50.0, cfg=cfg)
    assert not result.infeasible
    assert result.slots[0]["export"] < 1e-3, \
        "no discharge capability — export must stay at 0 regardless of baseline"
    assert result.cost_trace[0]["session_reward_gbp"] == 0.0, \
        "genuinely unable to reach baseline should report zero reward, not a negative one"


def test_power_down_export_reward_big_m_covers_pv_exceeding_import_range():
    """The export-side Big-M must be scoped to grid_out's own natural
    range (pv + eff*max_export_kw), not reused from the import-side
    session_big_m (max_c + load) — a small max_c/load combined with a
    large PV means the true achievable grid_out can comfortably exceed
    the import-side range, and an undersized M silently caps the earned
    reward below what was actually earned (same class of bug as the
    original Power Down/Up Big-M fix, just the other variable). With no
    load and a battery that's already full, all 20kWh of PV is forced
    onto pv_to_grid (nowhere else for it to go), so the true reward is
    ~0.625 * (20 - 0.5) ≈ 12.19 — an undersized M reusing session_big_m
    (max_c + load = 1.0 here) would instead cap it at ~0.625 * 1.0."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 0.0, "pv": 20.0,
             "power_down_export_baseline_kwh": 0.5, "power_down_points_per_kwh": 500}]
    cfg = base_cfg(battery_kwh=1.0, floor_soc=0.0, charge_kw=2.0, discharge_kw=0.0,
                    export_rate_kw=20.0, mode=Mode.BALANCED)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    assert result.cost_trace[0]["session_reward_gbp"] > 10.0, \
        "reward must reflect the true ~19.5kWh excess over baseline, not be capped by an undersized Big-M"


def test_ev_dispatch_slot_caps_charge_rate_and_blocks_export():
    """The 48h plan used to have zero EV-awareness at all — only the
    live, right-now slot (gridlock.py's "EV Protection" override)
    clamped battery discharge to 0 and capped grid-charging to
    ev_concurrent_charge_kw. A future dispatch slot in the plan could
    show the battery charging at the full rate, or even exporting,
    neither of which would actually happen once that slot arrived live
    — confirmed against a real plan showing exactly that (ev_kwh and a
    full-rate charge_kwh together in the same row). _solve_lp must
    mirror the same live constraint for every dispatch slot, not just
    the current one."""
    ev_kw = 4.0
    rows = [{"imp": CHEAP, "exp": 0.60, "load": 0.0, "dispatch": True, "ev_kwh": 3.7}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=20.0, charge_kw=20.0, discharge_kw=20.0,
                    export_rate_kw=20.0, mode=Mode.MAX_PROFIT,
                    export_degradation=0.01, ev_concurrent_charge_kw=ev_kw)

    result = optimizer.solve(slots, soc0_pct=50.0, cfg=cfg)
    assert not result.infeasible
    assert result.slots[0]["charge"] <= ev_kw / 2.0 + 1e-6, (
        "charge rate should be capped to the shared EV-concurrent rate, "
        "not the full charge_kw, during a dispatch slot"
    )
    assert result.slots[0]["export"] == 0.0, (
        "battery export should be blocked during a dispatch slot, matching "
        "the live 'EV Protection' override's discharge-clamped-to-0 rule, "
        "even though this export price is otherwise very profitable"
    )


def test_ev_slot_solar_feeds_the_car_not_the_battery():
    """Live "EV Protection" locks the battery at 0 while the car charges, so
    surplus PV goes to the car. The plan used to bank that PV in the battery
    instead (SoC 33% -> 70% across a dispatch) while live it never moved."""
    rows = [{"imp": CHEAP, "exp": 0.04, "load": 0.5, "pv": 2.5,
             "dispatch": True, "ev_kwh": 3.7}]
    cfg = base_cfg(battery_kwh=20.0, charge_kw=0.0, ev_concurrent_charge_kw=0.0)

    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=30.0, cfg=cfg)
    assert not result.infeasible
    assert abs(result.trace[0] - 30.0) < 1e-3, "battery must not take PV while the EV charges"
    # 2.0 kWh of surplus PV offsets the car: only 1.7 kWh is imported for it.
    assert abs(result.cost_trace[0]["delta"] - CHEAP * 1.7) < 1e-3


def test_ev_charging_cost_is_folded_into_cost_trace_delta():
    """A real Plan table row showed grid_kwh 0.27, EV 3.70kWh, import 3.5p
    and a cost_delta of only +0.9p — 0.27 x 3.5p, with the 3.7kWh of EV
    charging silently excluded. The user's own read on it: EV charging is
    real grid draw at the same rate, so it belongs in the same £ figure,
    not a separate tracked column. With battery charging disabled here,
    grid_in is 0, so delta must equal imp * ev_kwh exactly."""
    rows = [{"imp": CHEAP, "exp": 0.0, "load": 0.0, "dispatch": True, "ev_kwh": 3.7}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=20.0, charge_kw=0.0, discharge_kw=0.0,
                    export_rate_kw=0.0, ev_concurrent_charge_kw=0.0)

    result = optimizer.solve(slots, soc0_pct=50.0, cfg=cfg)
    assert not result.infeasible
    expected_delta = CHEAP * 3.7
    assert abs(result.cost_trace[0]["delta"] - expected_delta) < 1e-3, (
        "delta must include EV charging cost (imp * ev_kwh), not just "
        "battery/load grid draw"
    )


def test_daily_target_cutoff_halts_further_export():
    from datetime import timezone
    degradation = 0.05
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.50, "load": 0.0} for _ in range(4)]
    slots = make_slots(rows, CHEAP)
    today = slots[0]["start"].date()
    cfg = base_cfg(mode=Mode.BALANCED, degradation=degradation,
                     target_daily_net_cost=-0.5)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg, today_date=today)
    # once cumulative cost drops to/below the target, later slots that day
    # should stop exporting even though they'd otherwise be profitable
    hit_target = False
    for i, s in enumerate(result.slots):
        if hit_target:
            assert s["export"] == 0.0
        if result.cost_trace[i]["total"] <= cfg.target_daily_net_cost:
            hit_target = True
    assert hit_target, "fixture should have reached the target at some point"


def test_reserve_shortfall_degrades_gracefully_instead_of_infeasible():
    """A battery already too depleted to bridge a long on-peak stretch
    before the next cheap slot used to make the whole LP infeasible
    (soc[0]'s reserve requirement is fixed by the constant soc0, not a
    free variable) — PuLP then returns numeric garbage rather than
    erroring (observed: SoC trace jumping to 100% out of nowhere for a
    battery that was never charged). The reserve is a soft constraint
    (see RESERVE_PENALTY in optimizer.py) specifically so this stays
    solvable and the resulting plan stays physically sane."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 3.0} for _ in range(4)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=5.0, floor_soc=20.0, mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=25.0, cfg=cfg)
    assert not result.infeasible
    assert all(0.0 <= t <= 100.0 for t in result.trace)
    # SoC must be monotonically explainable — never jump upward without
    # a corresponding charge/PV-to-battery decision that slot.
    prev = 25.0
    for i, s in enumerate(result.slots):
        cap_kwh = cfg.battery_kwh
        max_gain_pct = (s["charge"] * cfg.efficiency) / cap_kwh * 100.0 + 1.0  # +1 rounding slack
        assert result.trace[i] <= prev + max_gain_pct, \
            f"slot {i} SoC rose more than its own charge decision can explain"
        prev = result.trace[i]
    # The genuinely-unreachable reserve must be visible in cost_trace too
    # (not just "the LP didn't crash") — this is what a "will tomorrow's
    # solar be enough" check reads to tell a real shortfall from a
    # perfectly normal low SoC.
    assert result.cost_trace[0]["reserve_shortfall_kwh"] > 0, (
        "a battery this depleted, this far from the next cheap slot, "
        "should show a real reported shortfall, not a silently-absorbed one"
    )
    # And it should shrink slot to slot as the reserve requirement eases
    # closer to the cheap slot, never grow.
    shortfalls = [c["reserve_shortfall_kwh"] for c in result.cost_trace]
    assert all(a >= b for a, b in zip(shortfalls, shortfalls[1:])), (
        "reserve shortfall should ease monotonically toward the cheap slot, not grow"
    )


def test_low_starting_soc_shows_zero_shortfall_when_solar_will_refill_it():
    """The whole point of reading the LP's own reserve_shortfall (rather
    than a naive "does tomorrow's forecast cover load" comparison) as a
    solar-deficit signal is that it must NOT false-positive on a battery
    that's deliberately low because abundant solar is coming and will
    refill it before it's actually needed — the normal, correct pattern
    on a good solar day (a real concern raised about this feature: a
    naive comparison would trigger constantly in summer, since the
    battery is routinely sold down low overnight trusting next-day sun
    to refill it). Confirmed against exactly that shape: battery starts
    at 5%, rate-limited overnight charging can't fill it, heavy midday
    PV, then a genuine evening reserve need — shortfall must come out
    genuinely zero throughout, not just "small"."""
    rows = ([{"imp": CHEAP, "exp": 0.05, "pv": 0.0, "load": 0.4} for _ in range(4)]
            + [{"imp": 0.28, "exp": 0.15, "pv": 0.0, "load": 0.4} for _ in range(3)]
            + [{"imp": 0.28, "exp": 0.15, "pv": 3.0, "load": 0.4} for _ in range(20)]
            + [{"imp": 0.28, "exp": 0.15, "pv": 0.0, "load": 1.0} for _ in range(10)])
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=20.0, floor_soc=5.0, charge_kw=6.0, discharge_kw=20.0,
                    export_rate_kw=20.0, mode=Mode.BALANCED, reserve_margin_pct=0.15)
    result = optimizer.solve(slots, soc0_pct=5.0, cfg=cfg)
    assert not result.infeasible
    assert all(c["reserve_shortfall_kwh"] == 0.0 for c in result.cost_trace), (
        "abundant solar later in the horizon should fully satisfy the "
        "reserve with zero shortfall, even starting from a nearly-empty battery"
    )


def test_glpk_solver_error_on_timeout_is_treated_as_infeasible_not_raised():
    """Confirmed directly against a real glpsol binary: GLPK's own PuLP
    wrapper doesn't always fail gracefully on a timeout the way CBC
    does. When --tmlim cuts the search off *before* it ever reaches a
    first feasible/optimal solution (as opposed to finding one and then
    running out of time), glpsol exits non-zero and PuLP raises
    PulpSolverError instead of just reporting a non-optimal status —
    which, uncaught, escaped _solve_lp entirely and hit gridlock.py's
    much broader "Engine error" handler instead of the safe,
    reserve-infeasible fallback this is actually meant to take (seen
    live in production immediately after the solver time limit was
    first added). _solve_lp must catch this and report infeasible=True,
    the same as any other non-optimal status — not raise."""
    class _RaisingSolver:
        def actualSolve(self, lp):
            raise optimizer.pulp.PulpSolverError("simulated glpsol timeout failure")

    rows = [{"imp": CHEAP, "exp": 0.05, "load": 1.0} for _ in range(4)]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=10.0, mode=Mode.BALANCED)

    original_solver = optimizer._solver
    optimizer._solver = lambda: _RaisingSolver()
    try:
        result = optimizer.solve(slots, soc0_pct=50.0, cfg=cfg)
    finally:
        optimizer._solver = original_solver

    assert result.infeasible


def test_battery_kwh_is_anchored_to_its_own_slot_not_a_soc_delta():
    """Real-world confusion: reconstructing "how much battery did this
    slot use" from (this row's SoC - previous row's SoC) requires
    knowing which row a delta "belongs to", and it's easy to misattribute
    it to the wrong slot's price by one row when reading a table by eye
    (a 22.6p export slot that actually sold the most looked, read that
    way, like it barely sold anything, and an ECO slot right after it —
    which wasn't selling anything at all, just serving a small load —
    looked like a huge sale at a cheap price). cost_trace["battery_kwh"]
    must equal each slot's own real discharge, taken directly from that
    slot's own LP variables, with no dependence on any other row."""
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.50, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.05, "load": 0.5}] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(mode=Mode.BALANCED, degradation=0.05)
    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)

    export_slot_battery_kwh = result.cost_trace[1]["battery_kwh"]
    eco_slot_battery_kwh = result.cost_trace[2]["battery_kwh"]
    assert export_slot_battery_kwh > eco_slot_battery_kwh, (
        "the profitable export slot should show as the large battery user on "
        "its own row, and the small self-consumption-only slot as the small "
        "one on its own row — independent of how any other row reads")
    # And it should match the slot's own decision variables directly:
    # export slot's battery_kwh is (at minimum) its own export amount.
    assert export_slot_battery_kwh >= result.slots[1]["export"] - 1e-3


def test_reserve_margin_holds_back_more_than_the_bare_forecast():
    """The plan re-solves every 5 minutes and can't claw back energy an
    earlier slot already sold — a reserve built against the bare
    point-estimate load forecast cuts exactly to the wire against that
    forecast being right, which real house load rarely is slot to slot.
    reserve_margin_pct should make the optimiser hold back more than a
    zero-margin reserve would, i.e. export less now to leave slack for
    the forecast being wrong later. Needs a closing cheap slot so
    next_cheap_idx (and therefore the reserve constraint) is actually
    defined for the on-peak stretch in between — without one there's
    nothing to reserve *toward*, by design (see annotate_reserve)."""
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.60, "load": 0.0}] + \
        [{"imp": 0.30, "exp": 0.05, "load": 2.0} for _ in range(4)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    slots_a = make_slots(rows, CHEAP)
    slots_b = make_slots(rows, CHEAP)

    cfg_no_margin = base_cfg(battery_kwh=15.0, charge_kw=40.0, discharge_kw=40.0,
                              export_rate_kw=40.0, mode=Mode.BALANCED, degradation=0.05,
                              reserve_margin_pct=0.0)
    cfg_with_margin = base_cfg(battery_kwh=15.0, charge_kw=40.0, discharge_kw=40.0,
                                export_rate_kw=40.0, mode=Mode.BALANCED, degradation=0.05,
                                reserve_margin_pct=0.30)

    result_a = optimizer.solve(slots_a, soc0_pct=100.0, cfg=cfg_no_margin)
    result_b = optimizer.solve(slots_b, soc0_pct=100.0, cfg=cfg_with_margin)

    export_a = result_a.slots[1]["export"]
    export_b = result_b.slots[1]["export"]
    assert export_b < export_a, (
        "a larger reserve margin should export less from the same profitable "
        "slot, leaving more slack for the load forecast to be wrong")
    assert not result_a.infeasible and not result_b.infeasible
    # And concretely: the margin case should still have real charge left
    # right before the closing cheap slot, not have ground down to 0%.
    assert result_b.trace[-2] > result_a.trace[-2]


def test_reserve_credits_a_midday_pv_surplus_against_a_later_deficit():
    """Real bug, confirmed against a live plan: a stretch with a big
    midday PV surplus followed by an evening deficit pinned SoC at 100%
    for the whole afternoon, refusing an obviously cheaper self-
    consumption trade — annotate_reserve() was flooring each slot's
    (load - pv) at zero *before* summing, so a surplus slot contributed
    exactly zero instead of a negative number that should offset a
    deficit slot later in the same stretch. Fixed by summing the net
    figure and only flooring the final total. Degradation forced to 0
    here specifically to isolate the reserve mechanism from the separate,
    legitimate "is cycling the battery worth it" trade-off degradation
    introduces (covered by other tests) -- this one is purely checking
    the reserve requirement itself isn't inflated by a modelling bug."""
    rows = [
        {"imp": CHEAP, "exp": 0.05, "pv": 0.0, "load": 0.0},
        {"imp": 0.30, "exp": 0.05, "pv": 0.0, "load": 1.0},
        {"imp": 0.30, "exp": 0.05, "pv": 10.0, "load": 1.0},
        {"imp": 0.30, "exp": 0.05, "pv": 0.0, "load": 5.0},
        {"imp": CHEAP, "exp": 0.05, "pv": 0.0, "load": 0.0},
    ]
    slots = make_slots(rows, CHEAP)
    cfg = base_cfg(battery_kwh=5.0, floor_soc=0.0, efficiency=1.0,
                    charge_kw=40.0, discharge_kw=40.0, export_rate_kw=40.0,
                    mode=Mode.BALANCED, degradation=0.0, reserve_margin_pct=0.0)

    result = optimizer.solve(slots, soc0_pct=100.0, cfg=cfg)
    assert not result.infeasible
    assert result.cost_trace[1]["reserve_shortfall_kwh"] == 0.0, (
        "the midday surplus at slot 2 should fully offset the evening "
        "deficit at slot 3, leaving no real shortfall to report at slot 1"
    )
    assert result.cost_trace[1]["battery_kwh"] > 0.5, (
        "with the reserve correctly satisfied and zero degradation cost, "
        "the battery should cover slot 1's own load instead of sitting "
        "at 100% for no reason"
    )


def test_pv_fills_battery_to_full_before_any_direct_export():
    """Real hardware fact, not an economic choice: in self-consumption
    mode the inverter's own firmware always routes surplus PV into the
    battery until it's full before any of it can export — the LP has no
    authority to sell PV directly while there's still headroom, no
    matter how good the export price looks. Reproduces a real production
    report: rate-limited overnight charging (3.5p import) leaves the
    battery below full when a heavy solar day (50+kWh) starts at a
    modest 15p export rate; if PV were treated as freely exportable
    regardless of SoC, the battery would sit at whatever level overnight
    charging left it at while every kWh of surplus PV exported straight
    through, never climbing further — exactly the bug reported live: a
    battery pegged at ~75% SoC all day while high solar exported around
    it instead of finishing the top-up to 100% first."""
    rows = ([{"imp": 0.035, "exp": 0.05, "pv": 0.0, "load": 0.3} for _ in range(4)]
            + [{"imp": 0.28, "exp": 0.15, "pv": 0.0, "load": 0.3} for _ in range(3)]
            + [{"imp": 0.28, "exp": 0.15, "pv": 2.5, "load": 0.3} for _ in range(20)]
            # Evening reserve need after the sun goes down — without this
            # the LP has nothing left to hold charge *for* by the end of
            # the horizon and profitably drains the battery on the last
            # few slots regardless of this test's concern, which isn't a
            # bug, just a horizon-edge artefact that would otherwise
            # contaminate the "stays full" assertions below.
            + [{"imp": 0.28, "exp": 0.15, "pv": 0.0, "load": 1.5} for _ in range(10)])
    slots = make_slots(rows, cheap_rate=0.035)
    cfg = base_cfg(battery_kwh=20.0, floor_soc=5.0, cheap_rate=0.035,
                    charge_kw=6.0, discharge_kw=20.0, export_rate_kw=20.0,
                    mode=Mode.BALANCED, degradation=0.05)

    result = optimizer.solve(slots, soc0_pct=5.0, cfg=cfg)
    assert not result.infeasible

    sunny = range(7, 27)  # the 20 heavy-PV slots, before the evening load kicks back in
    still_filling = [i for i in sunny if result.trace[i] < 99.0]
    already_full = [i for i in sunny if result.trace[i] >= 99.0]

    # The rate-limited overnight charge can't have filled a 20kWh battery
    # from 5% in 4 slots at 3kWh/slot — there must be real headroom left
    # when the sun comes up, or this test isn't exercising the fill path.
    assert still_filling, "fixture didn't leave any headroom for solar to fill — test is vacuous"
    assert already_full, "battery never reached full — solar isn't topping it up"

    # While there's still headroom, surplus PV must go into the battery,
    # not straight to export — no export revenue should show up yet.
    for i in still_filling:
        assert result.cost_trace[i]["delta"] <= EPS_COST, (
            f"slot {i}: exported PV revenue while battery still had headroom "
            f"(soc={result.trace[i]}%) — PV bypassed the mandatory battery fill")

    # SoC must actually climb slot over slot while filling, not sit flat
    # (the exact bug reported: pegged SoC with solar draining straight
    # past the battery all day instead of finishing the top-up).
    for a, b in zip(still_filling, still_filling[1:]):
        assert result.trace[b] > result.trace[a], (
            "SoC should rise every slot while there's still headroom and "
            "surplus PV available, not stay pegged")

    # Once genuinely full, further surplus PV must export for real revenue.
    for i in already_full:
        assert result.cost_trace[i]["delta"] < -EPS_COST, (
            f"slot {i}: battery is full (soc={result.trace[i]}%) but no "
            "export revenue was recorded for the surplus PV")


def test_storm_override_charges_on_a_cheap_rate():
    decision = optimizer.storm_decision(
        soc0_pct=40.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=False, charge_ok=True)
    assert decision["charging"] is True
    assert decision["state"] == "Storm Watch — Charging"
    assert decision["charge_kw"] == 10.0
    assert decision["disch_kw"] == 10.0


def test_storm_override_holds_once_target_reached():
    # A real install hit this live: SoC 100%, state already "Storm Watch —
    # Holding", but the inverter kept pulling ~1.7kW of grid import
    # straight into an already-full battery, because holding still left a
    # nonzero charge-rate allowance in place from the charging phase.
    # Holding must mean genuinely holding: no further charging allowed.
    decision = optimizer.storm_decision(
        soc0_pct=100.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=False)
    assert decision["charging"] is False
    assert decision["state"] == "Storm Watch — Holding"
    assert decision["charge_kw"] == 0.0


def test_storm_override_holds_charge_kw_zero_even_with_ev_active():
    # Holding means "nothing left to charge toward" regardless of EV —
    # the ev_active branch only matters while still actively charging
    # UP to the target (a shared-circuit rate makes sense there), not
    # once already at/above it.
    decision = optimizer.storm_decision(
        soc0_pct=100.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=True)
    assert decision["charge_kw"] == 0.0
    assert decision["disch_kw"] == 0.0


def test_storm_override_ev_active_clamps_discharge_zero():
    decision = optimizer.storm_decision(
        soc0_pct=40.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=True, charge_ok=True)
    assert decision["disch_kw"] == 0.0
    assert decision["charge_kw"] == 5.0


def test_storm_override_stands_down_when_reserve_already_covers_the_outage():
    # The user's own example: Storm Watch active, but already enough
    # battery banked to get through the estimated outage — carry on with
    # the normal plan (including export, if that's what it wants) instead
    # of forcing charge/hold against a risk that's already covered.
    decision = optimizer.storm_decision(
        soc0_pct=40.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=False,
        usable_kwh=6.0, expected_load_kwh=5.0)
    assert decision["override"] is False
    assert decision["charging"] is False
    assert decision["state"] == "Storm Watch — Reserve Sufficient"


def test_storm_override_still_charges_when_reserve_falls_short_of_the_outage():
    decision = optimizer.storm_decision(
        soc0_pct=40.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=False,
        usable_kwh=4.0, expected_load_kwh=5.0, charge_ok=True)
    assert decision["override"] is True
    assert decision["charging"] is True
    assert decision["state"] == "Storm Watch — Charging"


def test_storm_override_reserve_check_requires_no_safety_margin():
    # Explicit choice, not an oversight: exactly enough is enough, no
    # buffer added on top of the estimate itself.
    decision = optimizer.storm_decision(
        soc0_pct=40.0, storm_target_soc=100.0, discharge_kw=10.0,
        charge_kw=10.0, ev_concurrent_charge_kw=5.0, ev_active=False,
        usable_kwh=5.0, expected_load_kwh=5.0)
    assert decision["override"] is False


def test_session_export_worth_it_when_reward_exceeds_degradation_cost():
    # 100 points/kWh at the standard 800pts=£1 rate = £0.125/kWh
    # reward, comfortably above a typical degradation cost -- worth it.
    assert optimizer.session_export_worth_it(
        octopoints_per_kwh=100, octopoint_value_gbp=1 / 800, export_degradation_gbp_per_kwh=0.03) is True


def test_session_export_not_worth_it_when_degradation_cost_exceeds_reward():
    # 8 points/kWh (£0.01/kWh) against a higher degradation cost — not
    # worth cycling the battery for that little.
    assert optimizer.session_export_worth_it(
        octopoints_per_kwh=8, octopoint_value_gbp=1 / 800, export_degradation_gbp_per_kwh=0.25) is False


def test_session_export_not_worth_it_with_no_points_field():
    # A raw event with no points data at all is treated as worth
    # nothing, not "unknown, assume it's fine".
    assert optimizer.session_export_worth_it(
        octopoints_per_kwh="?", octopoint_value_gbp=1 / 800, export_degradation_gbp_per_kwh=0.03) is False


def test_end_buffer_is_kept_when_cheap_charging_can_cover_it():
    """Cheap night, peak evening, cheap again: with a 10% end-of-day margin
    the plan charges a little more so the evening ends with 1 kWh (10% of
    10 kWh) still in hand, instead of landing exactly on the floor."""
    rows = [{"imp": CHEAP, "exp": 0.05, "load": 0.0} for _ in range(2)] + \
        [{"imp": 0.34, "exp": 0.05, "load": 1.0} for _ in range(4)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    without = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=base_cfg(degradation=0.05))
    with_buf = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0,
                               cfg=base_cfg(degradation=0.05, end_buffer_pct=10.0))
    assert without.trace[5] < 1.0                      # lands on the floor
    assert with_buf.trace[5] >= 10.0 - 0.1             # keeps the 10%


def test_end_buffer_is_spent_rather_than_importing_at_peak():
    """Already in the evening with less than the margin's worth to spare:
    the plan spends the battery to cover load rather than importing at the
    peak rate to protect the margin -- a margin, not a floor."""
    rows = [{"imp": 0.34, "exp": 0.05, "load": 1.0} for _ in range(4)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.0}]
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=45.0,
                             cfg=base_cfg(degradation=0.05, end_buffer_pct=10.0))
    for i in range(4):
        assert result.cost_trace[i]["grid_in"] < 1e-6, f"slot {i} imported at peak to protect the margin"


def test_free_electricity_near_the_horizon_end_is_stored_in_full():
    """A free hour a few slots before the plan ends: without a value on
    what's left in the battery at the end, the plan stored only enough
    for those last few slots. It should fill as fast as it can."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 0.5} for _ in range(2)] + \
        [{"imp": 1e-9, "exp": 0.05, "load": 0.5} for _ in range(2)] + \
        [{"imp": 0.30, "exp": 0.05, "load": 0.5} for _ in range(4)]
    cfg = base_cfg(degradation=0.05, charge_kw=4.0)          # 2 kWh per slot
    # Low going in, like the real case: the old plan stored 2.47 kWh, just
    # what the last four slots needed.
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=11.0, cfg=cfg)
    assert result.slots[2]["charge"] >= 2.0 - 1e-6 and result.slots[3]["charge"] >= 2.0 - 1e-6


def test_cheap_rate_at_the_horizon_end_is_not_charged_just_to_hold():
    """The end-of-plan value is set below what cheap-rate charging costs
    after losses, so a cheap night at the very end isn't filled for its own
    sake."""
    rows = [{"imp": 0.30, "exp": 0.05, "load": 0.5} for _ in range(2)] + \
        [{"imp": CHEAP, "exp": 0.05, "load": 0.5} for _ in range(4)]
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=50.0, cfg=base_cfg(degradation=0.05))
    assert sum(s["charge"] for s in result.slots) < 1e-6


def test_a_cheap_night_isnt_used_to_fill_up_ahead_of_a_free_hour():
    """The real overnight rate sits below the 'cheap' threshold (6.66p vs
    10p): valuing end-of-plan energy at the threshold made overnight
    charging look profitable, so the battery arrived at the free hour
    nearly full and the free hour was wasted."""
    rows = [{"imp": 0.0666, "exp": 0.04, "load": 0.5} for _ in range(4)] + \
        [{"imp": 0.34, "exp": 0.04, "load": 0.5} for _ in range(2)] + \
        [{"imp": 1e-9, "exp": 0.04, "load": 0.5} for _ in range(2)] + \
        [{"imp": 0.34, "exp": 0.04, "load": 0.5} for _ in range(2)]
    cfg = base_cfg(degradation=0.05, charge_kw=4.0)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=10.0, cfg=cfg)
    night = sum(result.slots[i]["charge"] for i in range(4))
    free = sum(result.slots[i]["charge"] for i in (6, 7))
    assert free >= 4.0 - 1e-6
    assert night <= 1.2, night        # only what the peak slots before the free hour need


def test_equally_cheap_slots_are_charged_early():
    """A long cheap stretch (an EV dispatch running into the overnight
    rate): the battery is topped up at the start of it, not left to the
    last slot -- the stretch can end early."""
    rows = [{"imp": 0.0666, "exp": 0.04, "load": 0.3} for _ in range(8)] + \
        [{"imp": 0.34, "exp": 0.04, "load": 1.0} for _ in range(4)]
    cfg = base_cfg(degradation=0.05, charge_kw=4.0)
    result = optimizer.solve(make_slots(rows, CHEAP), soc0_pct=0.0, cfg=cfg)
    charged = [result.slots[i]["charge"] for i in range(8)]
    assert sum(charged[:3]) >= sum(charged) - 1e-6, charged     # all of it in the first slots


def _storm(soc, usable, expected, charge_ok):
    return optimizer.storm_decision(soc, storm_target_soc=100.0, discharge_kw=10.0, charge_kw=10.0,
                                    ev_concurrent_charge_kw=5.0, ev_active=False,
                                    usable_kwh=usable, expected_load_kwh=expected,
                                    charge_ok=charge_ok)


def test_storm_watch_doesnt_buy_at_peak_with_a_decent_reserve():
    d = _storm(66.0, 22.0, 30.0, charge_ok=False)
    assert d["state"] == "Storm Watch — Holding" and d["charge_kw"] == 0.0


def test_storm_watch_tops_up_at_a_cheap_rate():
    d = _storm(66.0, 22.0, 30.0, charge_ok=True)
    assert d["charging"] is True


def test_storm_watch_never_buys_at_peak_even_nearly_empty():
    # 14-12-2026: 10 kW at 34.5p because the reserve was a hair under 10 h.
    d = _storm(20.0, 6.5, 30.0, charge_ok=False)
    assert d["charging"] is False and d["charge_kw"] == 0.0
    assert d["state"] == "Storm Watch — Holding" and d["disch_kw"] == 10.0   # still runs the house


def test_storm_watch_without_price_info_doesnt_charge():
    d = optimizer.storm_decision(40.0, storm_target_soc=100.0, discharge_kw=10.0, charge_kw=10.0,
                                 ev_concurrent_charge_kw=5.0, ev_active=False)
    assert d["charging"] is False


def test_storm_watch_tops_up_on_the_cheap_rate_even_with_enough_banked():
    d = _storm(60.0, 20.0, 8.0, charge_ok=True)
    assert d["charging"] is True


def test_storm_watch_stands_down_at_peak_with_enough_banked():
    d = _storm(60.0, 20.0, 8.0, charge_ok=False)
    assert d["state"] == "Storm Watch — Reserve Sufficient" and d["override"] is False


def test_axle_export_event_discharges_flat_out_and_precharges_on_cheap():
    """Axle commands the battery through the event regardless, so the plan
    must show it exporting at full rate even into a peak evening — and fill
    the battery from the cheap slot beforehand rather than import at peak."""
    rows = ([{"imp": CHEAP / 2, "exp": 0.04, "load": 0.5}]
            + [{"imp": 0.34, "exp": 0.04, "load": 0.5}]
            + [{"imp": 0.34, "exp": 1.0, "load": 0.5, "axle": "export"}] * 2
            + [{"imp": 0.34, "exp": 0.04, "load": 1.0}] * 6)
    slots = make_slots(rows, CHEAP)
    for s, r in zip(slots, rows):
        s["axle"] = r.get("axle")
    cfg = base_cfg(battery_kwh=20.0, charge_kw=20.0, discharge_kw=10.0, export_rate_kw=10.0,
                   mode=Mode.ECO, export_degradation=0.25)

    result = optimizer.solve(slots, soc0_pct=30.0, cfg=cfg)
    assert not result.infeasible
    for i in (2, 3):
        assert result.slots[i]["export"] + result.cost_trace[i]["battery_kwh"] >= 5.0 - 1e-3
        assert result.slots[i]["export"] > 4.0, "event slots export near the full 5 kWh/slot"
    assert result.slots[0]["charge"] > 5.0, "the cheap slot before the event fills the battery"
