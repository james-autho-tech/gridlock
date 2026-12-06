from core import hot_water_draws as hw


def _feed(draws, readings, heating=()):
    """readings: [(minute, temp)]; heating: minutes the tank was being heated."""
    for m, temp in readings:
        draws = hw.update_draws(draws, m * 60, temp, m in heating)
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


def test_each_draw_is_logged_with_its_size_and_a_long_one_stands_out():
    d = None
    # Three ordinary showers (about 10°C over 10 min) and one long one.
    for start in (0, 300, 600):
        d = _feed(d, [(start, 45), (start + 5, 40), (start + 10, 35), (start + 15, 35)])
    d = _feed(d, [(900, 45), (905, 40), (910, 35), (915, 30), (920, 25), (925, 21), (930, 21)])
    assert len(d["events"]) == 4
    out = hw.draws_summary(d, 930 * 60)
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
    out = hw.draws_summary(d, 2225 * 60)
    assert out["draws"][0]["showers"] == 2 and out["typical_drop_c"] == 12.0 and out["learnt"]
