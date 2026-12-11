from datetime import date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from core import bills

L = ZoneInfo("Europe/London")
T0 = datetime(2026, 12, 10, 12, 0, tzinfo=timezone.utc)

# Shapes as the EDF integration's edf_energy/transactions answers them.
TX = [
    {"type": "Credit", "title": "Smart charging saving", "amount": 5.0, "posted_date": "2026-12-06", "is_reversed": False},
    {"type": "Credit", "title": "Free Electricity Hours", "amount": 12.41, "posted_date": "2026-12-02", "is_reversed": False},
    {"type": "Charge", "title": "Electricity", "amount": 146.57, "posted_date": "2026-11-27", "is_reversed": False, "document_id": "123907301"},
    {"type": "Refund", "title": "Full credit refund", "amount": 459.63, "posted_date": "2026-11-19", "is_reversed": False},
    {"type": "Payment", "title": "Direct debit", "amount": 249.58, "posted_date": "2026-11-02", "is_reversed": False},
    {"type": "Charge", "title": "Electricity", "amount": 97.41, "posted_date": "2026-10-28", "is_reversed": False},
    {"type": "Credit", "title": "Referred account referral reward", "amount": 75.0, "posted_date": "2026-10-08", "is_reversed": False},
    {"type": "Charge", "title": "Electricity", "amount": 27.39, "posted_date": "2026-09-30", "is_reversed": False},
    {"type": "Charge", "title": "Electricity", "amount": 10.0, "posted_date": "2026-10-15", "is_reversed": True},
]
BILLS = [{"from_date": "2026-11-13", "to_date": "2026-11-28"}, {"from_date": "2026-09-20", "to_date": "2026-11-12"}]


def test_charge_periods_run_between_posting_dates():
    p = bills.charge_periods(TX, BILLS)
    assert [(x["from"], x["to"], x["amount"]) for x in p] == [
        ("2026-09-20", "2026-09-30", 27.39),
        ("2026-10-01", "2026-10-28", 97.41),
        ("2026-10-29", "2026-11-27", 146.57),
    ]


def test_charge_periods_without_statements_start_a_month_back():
    p = bills.charge_periods(TX[:3])
    assert p[0]["from"] == "2026-10-28" and p[0]["to"] == "2026-11-27"


def test_credits_since_the_last_charge():
    total, rows = bills.credits_between(TX, "2026-11-27")
    assert total == 17.41 and [r["date"] for r in rows] == ["2026-12-02", "2026-12-06"]


def test_lifetime_counter_counts_the_difference():
    kwh, base = bills.counter_delta((T0, 20600.0), (T0 + timedelta(minutes=5), 20601.25), True)
    assert abs(kwh - 1.25) < 1e-9 and base[1] == 20601.25


def test_lifetime_counter_drop_counts_nothing_and_keeps_baseline():
    prev = (T0, 20600.0)
    kwh, base = bills.counter_delta(prev, (T0 + timedelta(minutes=5), 20590.0), True)
    assert kwh == 0.0 and base == prev


def test_daily_counter_reset_counts_the_new_days_reading():
    kwh, _ = bills.counter_delta((T0, 75.3), (T0 + timedelta(minutes=5), 0.4), False)
    assert abs(kwh - 0.4) < 1e-9


def test_gap_or_spike_starts_afresh():
    assert bills.counter_delta((T0, 1.0), (T0 + timedelta(hours=7), 30.0), True)[0] is None
    assert bills.counter_delta((T0, 1.0), (T0 + timedelta(minutes=5), 100.0), True)[0] is None
    assert bills.counter_delta(None, (T0, 1.0), True)[0] is None


def test_counter_reading_prefers_lifetime_and_converts_wh():
    assert bills.counter_reading("49.57", {"current_lifetime": "20652.98"}) == (20652.98, True)
    assert bills.counter_reading("4957", {"unit_of_measurement": "Wh"}) == (4.957, False)
    assert bills.counter_reading("unavailable", {}) == (None, False)


def test_meter_day_uses_the_day_the_half_hours_belong_to():
    cost_attrs = {"last_reset": "2026-10-14T23:00:00+00:00", "total_without_standing_charge": 5.09,
                  "standing_charge": 0.53,
                  "charges": [{"rate": 0.0666, "consumption": 70.0}, {"rate": 0.34465, "consumption": 5.761}]}
    d = bills.meter_day("5.62", cost_attrs, "75.761", {"total": 75.761}, L)
    assert d["date"] == "2026-10-15"
    assert d["cost"] == 5.09 and d["standing"] == 0.53 and d["kwh"] == 75.761
    assert d["offpeak_kwh"] == 70.0 and abs(d["peak_kwh"] - 5.761) < 1e-6
    assert bills.meter_day("5", {}, "1", {}, L) is None


def _history(start, n, est, meter=None, standing=0.53, kwh=40.0):
    h = {}
    for i in range(n):
        d = (date.fromisoformat(start) + timedelta(days=i)).isoformat()
        h[d] = {"estimate_import": est, "import_kwh": kwh, "grid_meter_kwh": kwh * 0.9, "count_method": "meter"}
        if meter is not None:
            h[d].update({"meter_import_cost": meter, "meter_import_kwh": kwh * 0.9, "meter_standing": standing})
    return h


def test_compare_period_adds_standing_and_flags_the_gap():
    h = _history("2026-10-01", 28, 3.0)
    row = bills.compare_period({"from": "2026-10-01", "to": "2026-10-28", "amount": 97.41}, h, 0.52965)
    assert row["days"] == 28 and row["gridlock_days"] == 28
    assert row["gridlock_estimate"] == round(28 * 3.0 + 28 * 0.52965, 2)
    assert row["gridlock_diff"] == round(row["gridlock_estimate"] - 97.41, 2)
    assert row["meter_cost"] is None and row["meter_days"] == 0
    assert row["kwh_diff_pct"] == 11.1  # 40 vs 36 a day


def test_calibration_needs_enough_days_and_is_clamped():
    h = _history("2026-11-20", 10, 4.0, meter=3.0)
    cal, n = bills.calibration(h, "2026-12-01")
    assert n == 10 and abs(cal - 0.75) < 1e-9
    assert bills.calibration(_history("2026-11-28", 3, 4.0, meter=3.0), "2026-12-01")[0] is None
    assert bills.calibration(_history("2026-11-20", 10, 4.0, meter=40.0), "2026-12-01")[0] == 1.5


def test_forecast_uses_meter_then_scaled_estimate_then_average():
    periods = [{"from": "2026-10-29", "to": "2026-11-27", "amount": 146.57}]
    h = _history("2026-11-28", 10, 6.0, meter=5.0)          # 28 Nov to 7 Dec from the meter
    h.update(_history("2026-12-08", 2, 6.0))                # 8, 9 Dec only GridLock's estimate
    f = bills.forecast_next(periods, h, "2026-12-10", 0.52965, credits_since=17.41, balance=-129.16)
    assert f["period_from"] == "2026-11-28" and f["period_to"] == "2026-12-27" and f["days"] == 30
    assert f["meter_days"] == 10 and f["estimated_days"] == 2 and f["projected_days"] == 18
    # calibration 5/6, so 8-9 Dec count 5.0 each; everything averages 5.0
    assert f["usage_so_far"] == 60.0 and f["average_daily_usage"] == 5.0
    assert abs(f["projected_charge"] - (30 * 5.0 + 10 * 0.53 + 20 * 0.52965)) < 0.011
    assert f["projected_net"] == round(f["projected_charge"] - 17.41, 2)
    assert f["projected_balance"] == round(-129.16 - f["projected_charge"], 2)


def test_forecast_end_of_month_clamps_and_none_without_a_charge():
    f = bills.forecast_next([{"from": "2027-01-01", "to": "2027-01-31", "amount": 1}], {}, "2027-02-05", 0.5)
    assert f["period_to"] == "2027-02-28"
    assert bills.forecast_next([], {}, "2026-12-10", 0.5) is None


def test_bill_factor_from_the_newest_fully_covered_period():
    rows = [{"to": "2026-10-28", "amount": 97.41, "standing": 14.83, "meter_usage": 123.52},
            {"to": "2026-11-27", "amount": 146.57, "standing": 15.89, "meter_usage": 133.85},
            {"to": "2026-12-27", "amount": None, "standing": 1.0, "meter_usage": None}]
    f, to = bills.bill_factor(rows)
    assert to == "2026-11-27" and f == round(130.68 / 133.85, 3)
    assert bills.bill_factor([{"to": "x", "amount": 10, "standing": 1, "meter_usage": None}]) == (None, None)
    assert bills.bill_factor([{"to": "x", "amount": 1000, "standing": 0, "meter_usage": 10}])[0] == 1.3


def test_forecast_scales_usage_by_the_bill_factor():
    periods = [{"from": "2026-10-29", "to": "2026-11-27", "amount": 146.57}]
    h = _history("2026-11-28", 12, 5.0, meter=5.0)
    base = bills.forecast_next(periods, h, "2026-12-10", 0.5)
    scaled = bills.forecast_next(periods, h, "2026-12-10", 0.5, factor=0.9)
    usage = base["projected_charge"] - base["standing_total"]
    assert abs(scaled["projected_charge"] - (usage * 0.9 + base["standing_total"])) < 0.011
    assert scaled["bill_factor"] == 0.9


def test_expected_smart_saving_comes_off_the_net_and_balance():
    periods = [{"from": "2026-10-29", "to": "2026-11-27", "amount": 146.57}]
    h = _history("2026-11-28", 12, 5.0, meter=5.0)
    f = bills.forecast_next(periods, h, "2026-12-10", 0.5, credits_since=17.41, balance=-129.16,
                            expected_credits=[{"title": "Smart charging saving", "amount": 5.0}])
    assert f["projected_net"] == round(f["projected_charge"] - 17.41 - 5.0, 2)
    assert f["projected_balance"] == round(-129.16 - f["projected_charge"] + 5.0, 2)


KRAKEN_NODES = [
    {"__typename": "Charge", "id": "1", "title": "Electricity", "amount": 14657, "postedDate": "2026-11-27",
     "isReversed": False, "billingDocumentIdentifier": "123907301", "isExport": False,
     "consumption": {"startDate": "2026-10-29", "endDate": "2026-11-27", "quantity": "1811.9700",
                     "unit": "kWh", "usageCost": 13068, "supplyCharge": 1589}},
    {"__typename": "Credit", "id": "2", "title": "Smart charging saving", "note": "SMART_CHARGING_SAVINGSNOVEMBER26",
     "reasonCode": "SMART_CHARGING_SAVING", "amount": 500, "postedDate": "2026-11-09", "isReversed": False},
    {"__typename": "Credit", "id": "3", "title": "Smart charging saving", "note": "SMART_CHARGING_SAVINGSDECEMBER26",
     "reasonCode": "SMART_CHARGING_SAVING", "amount": 500, "postedDate": "2026-12-06", "isReversed": False},
    {"__typename": "Credit", "id": "4", "title": "Free Electricity Hours", "reasonCode": "FREE_ELECTRICITY_HOURS",
     "amount": 1241, "postedDate": "2026-12-02", "isReversed": False},
]


def test_kraken_transactions_carry_what_was_billed():
    tx = bills.parse_kraken_transactions(KRAKEN_NODES)
    c = tx[0]["consumption"]
    assert tx[0]["amount"] == 146.57 and c == {"from": "2026-10-29", "to": "2026-11-27", "kwh": 1811.97,
                                               "unit": "kWh", "usage": 130.68, "standing": 15.89}
    assert tx[1]["reason_code"] == "SMART_CHARGING_SAVING" and tx[1]["amount"] == 5.0


def test_charge_periods_prefer_the_billed_dates():
    tx = bills.parse_kraken_transactions(KRAKEN_NODES)
    tx[0]["consumption"]["from"] = "2026-10-30"
    p = bills.charge_periods(tx)
    assert p[0]["from"] == "2026-10-30" and p[0]["billed_kwh"] == 1811.97


def test_smart_charging_saving_is_paid_the_month_after():
    tx = bills.parse_kraken_transactions(KRAKEN_NODES)
    a = bills.credit_audit([], tx, "2026-12-11", tariff_start="2026-10-01")
    # October's is paid in November, November's in December, December's due in January
    assert [(m["month"], m["status"], m["date"]) for m in a["smart_charging"]] == [
        ("2026-10", "ok", "2026-11-09"), ("2026-11", "ok", "2026-12-06"), ("2026-12", "pending", None)]
    late = bills.credit_audit([], tx[:2], "2027-01-20", tariff_start="2026-10-01")
    assert [m["status"] for m in late["smart_charging"]] == ["ok", "missing", "missing", "pending"]


def test_free_hours_owed_against_credited():
    hourly = {"2026-10-24T13": {"kwh": 11.3, "cost": 3.89}, "2026-10-25T14": {"kwh": 2.73, "cost": 0.94},
              "2026-10-31T14": {"kwh": 9.67, "cost": 3.33}, "2026-11-01T14": {"kwh": 12.32, "cost": 4.25}}
    sessions = [{"code": c, "source": "flextras_hours", "start": f"{d}:00:00+00:00", "end": f"{d[:11]}{int(d[11:])+1:02d}:00:00+00:00"}
                for c, d in (("a", "2026-10-24T13"), ("b", "2026-10-25T14"), ("c", "2026-10-31T14"), ("d", "2026-11-01T14"))]
    sessions.append({"code": "x", "source": "power_perks", "start": "2026-09-19T03:00:00+00:00",
                     "end": "2026-09-19T05:00:00+00:00"})
    rows = bills.session_usage(sessions, hourly)
    assert rows[0]["kwh"] is None  # before supply: no meter hours
    tx = bills.parse_kraken_transactions(KRAKEN_NODES)
    a = bills.credit_audit(rows, tx, "2026-12-11")
    k = {x["source"]: x for x in a["free_sessions"]}
    assert k["flextras_hours"]["owed"] == 12.41 and k["flextras_hours"]["credited"] == 12.41
    assert k["flextras_hours"]["status"] == "ok"
    a2 = bills.credit_audit(rows, tx[:1], "2026-12-20")
    assert {x["source"]: x["status"] for x in a2["free_sessions"]}["flextras_hours"] == "short"
    a3 = bills.credit_audit(rows, tx[:1], "2026-11-20")
    assert {x["source"]: x["status"] for x in a3["free_sessions"]}["flextras_hours"] == "pending"


def test_audit_period_raises_only_overcharges_with_amounts():
    charge = bills.parse_kraken_transactions(KRAKEN_NODES)[0]
    days = [{"date": f"d{i}", "meter_kwh": 1780.0 / 30, "meter_cost": 120.0 / 30, "grid_kwh": 60.0} for i in range(30)]
    a = bills.audit_period(charge, days, standing_p=52.965)
    kinds = {f["kind"]: f for f in a["findings"]}
    assert a["days"] == 30 and a["expected_standing"] == 15.89 and "standing" not in kinds
    assert kinds["kwh"]["amount"] == round(31.97 * 130.68 / 1811.97, 2)
    assert kinds["usage"]["amount"] == 10.68
    ok = bills.audit_period(charge, [dict(d, meter_kwh=1811.97 / 30, meter_cost=131.0 / 30) for d in days], 52.965)
    assert ok["findings"] == []
    part = bills.audit_period(charge, days[:10], 52.965)
    assert not [f for f in part["findings"] if f["kind"] in ("kwh", "usage")]


def test_half_hours_are_priced_from_the_hour_and_tagged_with_sessions():
    hh = bills.parse_measurements([
        {"value": "2.000", "startAt": "2026-10-24T14:00:00+01:00"},
        {"value": "1.000", "startAt": "2026-10-24T14:30:00+01:00"},
        {"value": "4.000", "startAt": "2026-10-25T00:00:00+01:00"},
        {"value": "x", "startAt": "2026-10-25T00:30:00+01:00"}])
    assert hh == {"2026-10-24T13:00": 2.0, "2026-10-24T13:30": 1.0, "2026-10-24T23:00": 4.0}
    hourly = {"2026-10-24T13": {"kwh": 3.0, "cost": 1.034}, "2026-10-24T23": {"kwh": 4.0, "cost": 0.2664}}
    sessions = [{"code": "flextras_hours_202610241400", "source": "flextras_hours",
                 "start": "2026-10-24T13:00:00+00:00", "end": "2026-10-24T14:00:00+00:00"}]
    rows = bills.half_hour_rows(hh, hourly, sessions, "2026-10-24", "2026-10-24", L)
    assert [r["start"] for r in rows] == ["2026-10-24T14:00+01:00", "2026-10-24T14:30+01:00"]
    assert rows[0]["rate_p"] == 34.467 and rows[0]["free_session"] == "flextras_hours_202610241400"
    nxt = bills.half_hour_rows(hh, hourly, sessions, "2026-10-25", "2026-10-25", L)
    assert nxt[0]["rate_p"] == 6.66 and nxt[0]["free_session"] is None
    rates = bills.parse_rates([
        {"value": "34.46500", "validFrom": "2026-10-24T05:00:00+00:00", "validTo": "2026-10-24T22:00:00+00:00"},
        {"value": "6.66000", "validFrom": "2026-10-24T22:00:00+00:00", "validTo": "2026-10-25T05:00:00+00:00"},
        {"value": "6.66000", "validFrom": "2026-10-24T22:00:00+00:00", "validTo": "2026-10-25T05:00:00+00:00"}])
    assert len(rates) == 2
    priced = bills.half_hour_rows(hh, hourly, sessions, "2026-10-24", "2026-10-25", L, rates)
    assert [(r["tariff_rate_p"], r["rate_p"], r["smart_charge_slot"]) for r in priced] == [
        (34.465, 34.465, False), (34.465, 34.465, False), (6.66, 6.66, False)]
    slots = bills.merge_slots([], [{"start": "2026-10-24T14:30:00+01:00", "end": "2026-10-24T15:00:00+01:00",
                                    "charge_in_kwh": -3}],
                              [{"start": "2026-10-24T13:30:00+00:00", "end": "2026-10-24T14:00:00+00:00"}])
    assert slots == [{"start": "2026-10-24T13:30:00+00:00", "end": "2026-10-24T14:00:00+00:00"}]
    slot = bills.half_hour_rows(hh, hourly, sessions, "2026-10-24", "2026-10-24", L, rates, slots)
    # 14:00 local isn't in the slot, 14:30 is; the day has a slot on record
    assert [(r["rate_p"], r["smart_charge_slot"], r["slots_known"]) for r in slot] == [
        (34.465, False, True), (6.66, True, True)]
    other = bills.half_hour_rows(hh, hourly, sessions, "2026-10-25", "2026-10-25", L, rates, slots)
    assert [r["slots_known"] for r in other] == [False]


def test_usage_is_only_judged_when_every_day_is_costed():
    charge = bills.parse_kraken_transactions(KRAKEN_NODES)[0]
    days = [{"date": f"d{i}", "meter_kwh": 1811.97 / 30, "meter_cost": (60.0 if i == 0 else None)} for i in range(30)]
    a = bills.audit_period(charge, days, 52.965)
    assert a["meter_cost"] is None and not [f for f in a["findings"] if f["kind"] == "usage"]


def test_old_counts_are_never_compared_or_mixed_into_calibration():
    h = _history("2026-10-01", 28, 3.0)
    for d in list(h)[:5]:
        h[d]["count_method"] = "power"
    row = bills.compare_period({"from": "2026-10-01", "to": "2026-10-28", "amount": 97.41}, h, 0.5)
    assert row["gridlock_estimate"] is None and row["gridlock_old_count"] and "gridlock_diff" not in row
    old = _history("2026-11-20", 10, 4.0, meter=3.0)
    for v in old.values():
        v["count_method"] = "power"
    assert bills.calibration(old, "2026-12-01")[0] is None
    assert abs(bills.calibration(old, "2026-12-01", from_meter=False)[0] - 0.75) < 1e-9
