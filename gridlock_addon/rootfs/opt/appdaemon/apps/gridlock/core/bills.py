"""The supplier's bills against GridLock's own figures, and the next bill.

Three sources, best first:

1. What the supplier charged. Kraken posts one "Electricity" charge per billing
   period, dated the last day of the period it covers, so the periods fall out of
   the posting dates: each one runs from the day after the previous charge to its
   own posting date.
2. What the meter recorded. The supplier integration publishes the previous day's
   smart meter half-hours priced at the supplier's own rates (smart-charge slots
   included), which is the bill a day at a time. Kept per day in savings history
   as meter_import_kwh / meter_import_cost / meter_standing.
3. GridLock's own live estimate (estimate_import), counted every tick.

Everything here is pure: dates in, numbers out. gridlock.py does the reading.
"""
from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

MAX_GAP = timedelta(hours=6)   # a counter reading further apart than this starts afresh
SPIKE_KWH = 50.0               # more than this between two ticks is a glitch, not a 600 kW import
CALIBRATION_DAYS = 30
CALIBRATION_MIN_DAYS = 5
AVERAGE_DAYS = 14


def _d(v):
    if isinstance(v, date) and not isinstance(v, datetime):
        return v
    if isinstance(v, datetime):
        return v.date()
    return date.fromisoformat(str(v)[:10])


def _f(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


# -- counting import from the meter ---------------------------------------

def counter_reading(state, attrs):
    """(kWh, is_lifetime) from an energy counter: the lifetime figure when the
    counter carries one (Sigen's daily counters do, as current_lifetime), so a
    daily reset can't lose the minutes either side of midnight; else the
    daily state itself. (None, False) when there's no number."""
    attrs = attrs or {}
    scale = 0.001 if str(attrs.get("unit_of_measurement", "kWh")).strip().lower() == "wh" else 1.0
    life = _f(attrs.get("current_lifetime"))
    if life is not None and life >= 0:
        return life * scale, True
    v = _f(state)
    if v is None or v < 0:
        return None, False
    return v * scale, False


def counter_delta(prev, cur, lifetime):
    """kWh between two readings, and the reading to compare the next one with.

    prev and cur are (when, kWh). A lifetime counter only goes up; a drop is a
    glitch and counts nothing. A daily counter drops at its reset, and what it
    reads after that is the new day's import so far. Readings too far apart
    (a restart) or a jump too big to be real start afresh."""
    if prev is None or cur is None:
        return None, cur
    (t0, v0), (t1, v1) = prev, cur
    if not (timedelta(0) < t1 - t0 <= MAX_GAP):
        return None, cur
    if v1 >= v0 - 0.005:
        kwh = max(0.0, v1 - v0)
    elif lifetime:
        return 0.0, prev
    else:
        kwh = max(0.0, v1)
    if kwh > SPIKE_KWH:
        return None, cur
    return kwh, cur


# -- the supplier's day-by-day meter figures ------------------------------

def meter_day(cost_state, cost_attrs, cons_state, cons_attrs, tz):
    """One day of the supplier's own meter data from its previous-day sensors:
    {"date", "kwh", "cost" (no standing charge), "standing", "offpeak_kwh",
    "peak_kwh"}, or None when the sensors aren't readable.

    The day is the one the half-hours belong to (last_reset, in local time),
    not the day the figure was published."""
    cost_attrs = cost_attrs or {}
    cons_attrs = cons_attrs or {}
    when = cost_attrs.get("last_reset") or cons_attrs.get("last_reset")
    if not when:
        return None
    try:
        day = datetime.fromisoformat(str(when)).astimezone(tz).date()
    except (TypeError, ValueError):
        return None
    total = _f(cost_state)
    cost = _f(cost_attrs.get("total_without_standing_charge"))
    standing = _f(cost_attrs.get("standing_charge"))
    if cost is None and total is not None and standing is not None:
        cost = total - standing
    kwh = _f(cons_attrs.get("total"))
    if kwh is None:
        kwh = _f(cons_state)
    if cost is None or kwh is None:
        return None
    out = {"date": day.isoformat(), "kwh": round(kwh, 3), "cost": round(cost, 4),
           "standing": round(standing, 4) if standing is not None else None}
    charges = cost_attrs.get("charges")
    if isinstance(charges, list) and charges:
        rates = [_f(c.get("rate")) for c in charges if isinstance(c, dict)]
        rates = [r for r in rates if r is not None]
        if rates:
            cheap = min(rates) + 0.0001
            off = sum(_f(c.get("consumption")) or 0.0 for c in charges
                      if isinstance(c, dict) and (_f(c.get("rate")) or 0.0) <= cheap)
            out["offpeak_kwh"] = round(off, 3)
            out["peak_kwh"] = round(kwh - off, 3)
    return out


# -- the supplier's charges ---------------------------------------------

def charge_periods(transactions, bills=None):
    """The supplier's electricity charges as billing periods, oldest first:
    [{"from", "to", "posted", "amount", "document_id"}, plus billed_kwh /
    billed_usage / billed_standing when the charge carries its consumption].
    Dates are the billed ones when given; otherwise each runs from the day
    after the previous charge to its own posting date, the first from the
    earliest statement (or 30 days back without one). Reversed
    charges, and any later charge that reverses one, are left out."""
    charges = []
    for t in transactions or []:
        if not isinstance(t, dict) or t.get("type") != "Charge" or t.get("is_reversed") or t.get("is_export"):
            continue
        title = str(t.get("title") or "").lower()
        if "electric" not in title:
            continue
        amount = _f(t.get("amount"))
        if amount is None or not t.get("posted_date"):
            continue
        charges.append({"posted": _d(t["posted_date"]), "amount": round(amount, 2),
                        "document_id": t.get("document_id"), "consumption": t.get("consumption")})
    charges.sort(key=lambda c: c["posted"])
    first_from = None
    starts = [_d(b["from_date"]) for b in bills or [] if isinstance(b, dict) and b.get("from_date")]
    if starts:
        first_from = min(starts)
    out = []
    prev_to = None
    for c in charges:
        cons = c.get("consumption") or {}
        if cons.get("from") and cons.get("to"):
            start, end = _d(cons["from"]), _d(cons["to"])
        else:
            start = prev_to + timedelta(days=1) if prev_to else (first_from or c["posted"] - timedelta(days=30))
            end = c["posted"]
            start = min(start, end)
        row = {"from": start.isoformat(), "to": end.isoformat(),
               "posted": c["posted"].isoformat(), "amount": c["amount"],
               "document_id": c["document_id"]}
        if cons:
            row.update({"billed_kwh": cons.get("kwh"), "billed_usage": cons.get("usage"),
                        "billed_standing": cons.get("standing")})
        out.append(row)
        prev_to = end
    return out


def credits_between(transactions, after, until=None):
    """Credits posted after `after` (and up to `until`): (total, [{date, title, amount}])."""
    after = _d(after) if after else None
    until = _d(until) if until else None
    rows = []
    for t in transactions or []:
        if not isinstance(t, dict) or t.get("type") != "Credit" or t.get("is_reversed"):
            continue
        amount = _f(t.get("amount"))
        if amount is None or not t.get("posted_date"):
            continue
        d = _d(t["posted_date"])
        if (after and d <= after) or (until and d > until):
            continue
        rows.append({"date": d.isoformat(), "title": t.get("title") or "Credit", "amount": round(amount, 2)})
    rows.sort(key=lambda r: r["date"])
    return round(sum(r["amount"] for r in rows), 2), rows


# -- comparing ---------------------------------------------------------------

def _days(a, b):
    a, b = _d(a), _d(b)
    while a <= b:
        yield a.isoformat()
        a += timedelta(days=1)


def counted_from_meter(v):
    """Whether GridLock counted that day's import from the grid meter's kWh
    counter (from 3.91.5; earlier days were sampled grid power and ran about
    20% high, so they're never compared with anything)."""
    return (v or {}).get("count_method") == "meter"


def _gl_kwh(v):
    if "import_kwh" in v:
        return _f(v.get("import_kwh"))
    if "offpeak_import_kwh" in v or "onpeak_import_kwh" in v:
        return (_f(v.get("offpeak_import_kwh")) or 0.0) + (_f(v.get("onpeak_import_kwh")) or 0.0)
    return None


def compare_period(period, history, standing_gbp):
    """One charge period against GridLock's figures for the same days.

    GridLock's side is its usage estimate plus the standing charge for each
    day (the meter's own when it has one). Meter figures are summed only over
    the days that have them, with the count, so a part-covered period is
    plain rather than silently low."""
    days = list(_days(period["from"], period["to"]))
    est = est_days = 0
    gl_kwh = 0.0
    m_cost = m_kwh = 0.0
    m_days = 0
    grid_kwh = 0.0
    grid_days = 0
    standing = 0.0
    for d in days:
        v = history.get(d) or {}
        day_standing = _f(v.get("meter_standing"))
        standing += day_standing if day_standing is not None else (standing_gbp or 0.0)
        if v.get("estimate_import") is not None and counted_from_meter(v):
            est += v["estimate_import"]
            est_days += 1
            gl_kwh += _gl_kwh(v) or 0.0
        if v.get("meter_import_cost") is not None:
            m_cost += v["meter_import_cost"]
            m_kwh += v.get("meter_import_kwh") or 0.0
            m_days += 1
        if v.get("grid_meter_kwh") is not None:
            grid_kwh += v["grid_meter_kwh"]
            grid_days += 1
    row = {**period, "days": len(days),
           "gridlock_days": est_days,
           # Only a period GridLock counted from the meter throughout: a part
           # count would read as a gap that isn't there.
           "gridlock_estimate": round(est + standing, 2) if est_days == len(days) else None,
           "gridlock_kwh": round(gl_kwh, 1) if est_days == len(days) else None,
           "gridlock_old_count": est_days < len(days),
           "standing": round(standing, 2),
           "meter_days": m_days,
           "meter_usage": round(m_cost, 2) if m_days == len(days) else None,
           "meter_cost": round(m_cost + standing, 2) if m_days == len(days) else None,
           "meter_kwh": round(m_kwh, 1) if m_days else None,
           "grid_meter_days": grid_days,
           "grid_meter_kwh": round(grid_kwh, 1) if grid_days else None}
    if row["gridlock_estimate"] is not None and period.get("amount"):
        row["gridlock_diff"] = round(row["gridlock_estimate"] - period["amount"], 2)
        row["gridlock_diff_pct"] = round(row["gridlock_diff"] / period["amount"] * 100, 1)
    if row["gridlock_kwh"] and row["grid_meter_kwh"] and grid_days == est_days:
        row["kwh_diff_pct"] = round((row["gridlock_kwh"] - row["grid_meter_kwh"]) / row["grid_meter_kwh"] * 100, 1)
    return row


def bill_factor(rows):
    """What the supplier actually billed for usage over what its own meter
    figures priced it at, from the newest period the meter covers in full
    (standing charge taken off both). The supplier's half-hour prices miss
    things the bill gets right (smart-charge slots before the integration
    saw them, for one), so the forecast is scaled by this. (None, None)
    without a covered period."""
    for r in reversed(rows or []):
        usage = r.get("meter_usage")
        if usage and usage > 0 and r.get("amount") is not None:
            billed = r["amount"] - (r.get("standing") or 0.0)
            if billed > 0:
                return round(max(0.7, min(1.3, billed / usage)), 3), r["to"]
    return None, None


def calibration(history, today, from_meter=True):
    """How far GridLock's usage estimate runs from the meter's cost over recent
    days that have both and were counted the same way (from_meter):
    meter / estimate (1.0 = agrees), and the day count. (None, n) when too
    few days to say."""
    today = _d(today)
    est = met = 0.0
    n = 0
    for i in range(1, CALIBRATION_DAYS + 1):
        v = history.get((today - timedelta(days=i)).isoformat()) or {}
        if v.get("meter_import_cost") is None or not v.get("estimate_import"):
            continue
        if counted_from_meter(v) != from_meter:
            continue
        est += v["estimate_import"]
        met += v["meter_import_cost"]
        n += 1
    if n < CALIBRATION_MIN_DAYS or est <= 0:
        return None, n
    return max(0.5, min(1.5, met / est)), n


def _add_month(d):
    y, m = (d.year + 1, 1) if d.month == 12 else (d.year, d.month + 1)
    return date(y, m, min(d.day, monthrange(y, m)[1]))


def forecast_next(periods, history, today, standing_gbp, today_estimate=None,
                  credits_since=0.0, balance=None, factor=None, expected_credits=None):
    """The charge the supplier will post at the end of the current period.

    Days already past use the meter's cost when the supplier has published
    it, else GridLock's estimate scaled by calibration(). Today and the days
    still to come use the average of the last AVERAGE_DAYS known days. All
    of it is scaled by bill_factor() when given. The standing charge goes on
    every day. None until there's a previous charge
    to count from."""
    if not periods:
        return None
    today = _d(today)
    last_to = _d(periods[-1]["to"])
    start = last_to + timedelta(days=1)
    end = _add_month(last_to)
    if end < today:
        end = today
    cal, cal_days = calibration(history, today, True)
    cal_old, _ = calibration(history, today, False)

    def known(d):
        v = history.get(d) or {}
        if v.get("meter_import_cost") is not None:
            return v["meter_import_cost"], "meter"
        if v.get("estimate_import") is not None:
            # Scaled by how GridLock's estimates counted the same way have run.
            return v["estimate_import"] * ((cal if counted_from_meter(v) else cal_old) or 1.0), "estimate"
        return None, None

    recent = []
    for i in range(1, 60):
        c, _ = known((today - timedelta(days=i)).isoformat())
        if c is not None:
            recent.append(c)
        if len(recent) >= AVERAGE_DAYS:
            break
    avg = sum(recent) / len(recent) if recent else 0.0

    so_far = 0.0
    meter_days = est_days = proj_days = 0
    standing = 0.0
    for d in _days(start, end):
        v = history.get(d) or {}
        s = _f(v.get("meter_standing"))
        standing += s if s is not None else (standing_gbp or 0.0)
        if _d(d) < today:
            c, src = known(d)
            if c is None:
                c, src = avg, "average"
                proj_days += 1
            elif src == "meter":
                meter_days += 1
            else:
                est_days += 1
            so_far += c
        else:
            proj_days += 1
    elapsed = (today - start).days
    projected_usage = (so_far + avg * proj_days) * (factor or 1.0)
    total = round(projected_usage + standing, 2)
    out = {"period_from": start.isoformat(), "period_to": end.isoformat(),
           "days": (end - start).days + 1, "days_elapsed": max(0, elapsed),
           "meter_days": meter_days, "estimated_days": est_days, "projected_days": proj_days,
           "usage_so_far": round(so_far, 2),
           "standing_so_far": round((standing_gbp or 0.0) * max(0, elapsed), 2),
           "average_daily_usage": round(avg, 2),
           "standing_total": round(standing, 2),
           "projected_charge": total,
           "credits_since_last_charge": round(credits_since or 0.0, 2),
           "projected_net": round(total - (credits_since or 0.0), 2),
           "calibration": round(cal, 3) if cal is not None else None, "calibration_days": cal_days,
           "bill_factor": factor,
           "today_estimate": round(today_estimate, 2) if today_estimate is not None else None}
    # Credits the account is due but hasn't posted yet (the smart-charging
    # tariff's monthly saving): off the net, flagged as expected.
    expected = [c for c in expected_credits or [] if c.get("amount")]
    exp_total = round(sum(c["amount"] for c in expected), 2)
    out["expected_credits"] = expected
    out["projected_net"] = round(total - (credits_since or 0.0) - exp_total, 2)
    if balance is not None:
        out["balance"] = round(balance, 2)
        out["projected_balance"] = round(balance - total + exp_total, 2)
    return out


# -- the supplier's own ledger, straight from Kraken -----------------------
# Read with the integration's API key, borrowed for the call and never kept.
# The integration's own transactions list has no consumption on its charges,
# and the kWh and standing charge the supplier billed are the receipts.

KRAKEN_TOKEN = "mutation($k: String!) { obtainKrakenToken(input: {APIKey: $k}) { token } }"
KRAKEN_TRANSACTIONS = """query($a: String!, $c: String) { account(accountNumber: $a) {
  transactions(first: 50, after: $c) { pageInfo { endCursor hasNextPage } edges { node {
    __typename id title note reasonCode amount postedDate isReversed billingDocumentIdentifier
    ... on Charge { isExport consumption { startDate endDate quantity unit usageCost supplyCharge } }
  } } } } }"""
KRAKEN_STATEMENTS = """query($a: String!, $c: String) { account(accountNumber: $a) {
  bills(first: 24, after: $c) { pageInfo { endCursor hasNextPage } edges { node {
    id billType fromDate toDate issuedDate
    ... on StatementType { openingBalance closingBalance paymentDueDate
      totalCharges { grossTotal } totalCredits { grossTotal } }
  } } } } }"""
KRAKEN_AGREEMENTS = """query($a: String!) { account(accountNumber: $a) {
  electricityAgreements { validFrom validTo tariff { __typename
    ... on TariffType { displayName fullName tariffCode standingCharge } } }
  properties { electricityMeterPoints { mpan meters { serialNumber } } } } }"""


def _p(minor):
    v = _f(minor)
    return None if v is None else round(v / 100.0, 2)


def parse_kraken_transactions(nodes):
    """Kraken transaction nodes in the integration's shape (pounds, snake
    case), each charge carrying what it billed: {"consumption": {"from",
    "to", "kwh", "usage", "standing"}}."""
    out = []
    for n in nodes or []:
        if not isinstance(n, dict):
            continue
        row = {"id": n.get("id"), "type": n.get("__typename"), "title": n.get("title"),
               "note": n.get("note"), "reason_code": n.get("reasonCode"),
               "amount": _p(n.get("amount")), "posted_date": n.get("postedDate"),
               "is_reversed": n.get("isReversed"), "document_id": n.get("billingDocumentIdentifier"),
               "is_export": n.get("isExport")}
        c = n.get("consumption")
        if isinstance(c, dict) and c.get("startDate"):
            row["consumption"] = {"from": c.get("startDate"), "to": c.get("endDate"),
                                  "kwh": _f(c.get("quantity")), "unit": c.get("unit"),
                                  "usage": _p(c.get("usageCost")), "standing": _p(c.get("supplyCharge"))}
        out.append(row)
    return out


def parse_kraken_statements(nodes):
    return [{"id": n.get("id"), "bill_type": n.get("billType"), "from_date": n.get("fromDate"),
             "to_date": n.get("toDate"), "issued_date": n.get("issuedDate"),
             "due_date": n.get("paymentDueDate"),
             "opening_balance": _p(n.get("openingBalance")), "closing_balance": _p(n.get("closingBalance")),
             "charges": _p((n.get("totalCharges") or {}).get("grossTotal")),
             "credits": _p((n.get("totalCredits") or {}).get("grossTotal"))}
            for n in nodes or [] if isinstance(n, dict)]


def parse_kraken_agreements(data):
    acct = ((data or {}).get("data") or {}).get("account") or {}
    agreements = [{"from": a.get("validFrom"), "to": a.get("validTo"),
                   "tariff": (a.get("tariff") or {}).get("displayName") or (a.get("tariff") or {}).get("fullName"),
                   "tariff_code": (a.get("tariff") or {}).get("tariffCode"),
                   "standing_p": _f((a.get("tariff") or {}).get("standingCharge"))}
                  for a in acct.get("electricityAgreements") or [] if isinstance(a, dict)]
    meters = []
    for prop in acct.get("properties") or []:
        for mp in (prop or {}).get("electricityMeterPoints") or []:
            for m in mp.get("meters") or []:
                meters.append({"mpan": mp.get("mpan"), "serial": m.get("serialNumber")})
    return {"agreements": agreements, "meters": meters}


# -- the audit: receipts per bill -------------------------------------------

KWH_TOLERANCE = (0.01, 5.0)       # 1% and 5 kWh, both, before it's raised
COST_TOLERANCE = (0.02, 2.0)      # 2% and £2
STANDING_TOLERANCE = 0.10         # £
SMART_SAVING_DUE_DAY = 15         # paid "around the first week of the following month"
CREDIT_PENDING_DAYS = 45          # free-hour credits have taken five weeks
CREDIT_REASONS = {
    "flextras_hours": ("FREE_ELECTRICITY_HOURS",),
    "power_perks": ("POWER_PERKS_FREE_ELECTRICITY",),
    "free_energy_event": ("FREE_ELECTRICITY", "FREE_ENERGY_EVENT", "FREE_ELECTRICITY_EVENT"),
}
SOURCE_NAMES = {"flextras_hours": "Flextras free hours", "power_perks": "Power Perks",
                "free_energy_event": "Free electricity events"}
MONTHS = ("JANUARY", "FEBRUARY", "MARCH", "APRIL", "MAY", "JUNE", "JULY", "AUGUST",
          "SEPTEMBER", "OCTOBER", "NOVEMBER", "DECEMBER")


def _hour_keys(start, end):
    """UTC hour starts ("YYYY-MM-DDTHH") a [start, end) window covers."""
    a = datetime.fromisoformat(str(start)).astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0)
    b = datetime.fromisoformat(str(end)).astimezone(timezone.utc)
    while a < b:
        yield a.strftime("%Y-%m-%dT%H")
        a += timedelta(hours=1)


def session_usage(sessions, hourly):
    """Each free session with the meter's kWh in it and what those hours were
    billed at (the supplier's own hourly figures): what the credit should be.
    hourly: {"YYYY-MM-DDTHH" (UTC): {"kwh", "cost"}}. Sessions with no meter
    hours (before supply, or not yet published) carry kwh None."""
    out = []
    for s in sessions or []:
        if not isinstance(s, dict) or not s.get("start") or not s.get("end"):
            continue
        keys = list(_hour_keys(s["start"], s["end"]))
        have = [hourly[k] for k in keys if k in hourly]
        row = {"code": s.get("code"), "source": s.get("source"), "start": s["start"], "end": s["end"],
               "hours": len(keys), "kwh": None, "value": None}
        if have and len(have) == len(keys):
            row["kwh"] = round(sum(h.get("kwh") or 0.0 for h in have), 2)
            row["value"] = round(sum(h.get("cost") or 0.0 for h in have), 2)
        out.append(row)
    out.sort(key=lambda r: r["start"])
    return out


def credit_audit(session_rows, transactions, today, tariff_start=None):
    """Credits owed against credits paid.

    Free sessions: per kind, the value of the meter's kWh in every session
    against every credit posted under that kind's reason codes. A shortfall
    only counts once the newest session is CREDIT_PENDING_DAYS old.
    Smart charging: one saving for each month on the EV tariff, paid in the
    first week of the next month and noted SMART_CHARGING_SAVINGS<MONTH><YY>
    for the month it's paid in."""
    today = _d(today)
    credits = [t for t in transactions or [] if isinstance(t, dict) and t.get("type") == "Credit"
               and not t.get("is_reversed")]
    kinds = []
    for source, reasons in CREDIT_REASONS.items():
        rows = [r for r in session_rows if r.get("source") == source and r.get("kwh") is not None
                and _d(r["start"]) < today]
        paid = [c for c in credits if (c.get("reason_code") or "") in reasons]
        if not rows and not paid:
            continue
        owed = round(sum(r["value"] or 0.0 for r in rows), 2)
        got = round(sum(c.get("amount") or 0.0 for c in paid), 2)
        newest = max((_d(r["end"]) for r in rows), default=None)
        short = round(owed - got, 2)
        if short <= 0.05:
            status = "ok"
        elif newest and (today - newest).days < CREDIT_PENDING_DAYS:
            status = "pending"
        else:
            status = "short"
        kinds.append({"source": source, "name": SOURCE_NAMES.get(source, source),
                      "sessions": rows, "credits": [{"date": c.get("posted_date"), "title": c.get("title"),
                                                     "amount": c.get("amount")} for c in paid],
                      "owed": owed, "credited": got, "short": round(max(0.0, short), 2), "status": status})
    smart = []
    notes = {str(c.get("note") or "").upper(): c for c in credits
             if (c.get("reason_code") or "") == "SMART_CHARGING_SAVING"}
    if tariff_start:
        # EDF pays each month's saving in the first week of the next month,
        # under the month it's paid in: October's is SMART_CHARGING_SAVINGS
        # NOVEMBER26. Owed from the tariff's first month; overdue from the
        # SMART_SAVING_DUE_DAY of the month after.
        start = _d(tariff_start)
        y, m = start.year, start.month
        while (y, m) <= (today.year, today.month):
            py, pm = (y + 1, 1) if m == 12 else (y, m + 1)
            c = notes.get(f"SMART_CHARGING_SAVINGS{MONTHS[pm - 1]}{py % 100:02d}")
            if c:
                status = "ok"
            elif today < date(py, pm, SMART_SAVING_DUE_DAY):
                status = "pending"
            else:
                status = "missing"
            smart.append({"month": f"{y}-{m:02d}", "paid_in": f"{py}-{pm:02d}",
                          "credited": c.get("amount") if c else None,
                          "date": c.get("posted_date") if c else None, "status": status})
            y, m = py, pm
    return {"free_sessions": kinds, "smart_charging": smart}


def audit_period(charge, days, standing_p=None):
    """One charge's receipts. charge: a parse_kraken_transactions charge row.
    days: [{"date", "meter_kwh", "meter_cost", "grid_kwh"}] for its dates
    (meter_* from the supplier's own hourly figures, grid_kwh from the
    inverter's counter). standing_p: the tariff's standing charge in pence a
    day. Returns the sums and a list of findings, each with a £ amount where
    one can be put on it."""
    c = charge.get("consumption") or {}
    n_days = (_d(c["to"]) - _d(c["from"])).days + 1 if c.get("from") else None
    have_meter = [d for d in days if d.get("meter_kwh") is not None]
    have_grid = [d for d in days if d.get("grid_kwh") is not None]
    meter_kwh = round(sum(d["meter_kwh"] for d in have_meter), 2) if have_meter else None
    costed = [d for d in days if d.get("meter_cost") is not None]
    meter_cost = (round(sum(d["meter_cost"] for d in costed), 2)
                  if costed and n_days is not None and len(costed) == n_days else None)
    grid_kwh = round(sum(d["grid_kwh"] for d in have_grid), 2) if have_grid else None
    full_meter = n_days is not None and len(have_meter) == n_days
    out = {"from": c.get("from"), "to": c.get("to"), "posted": charge.get("posted_date"),
           "days": n_days, "charged": charge.get("amount"), "document_id": charge.get("document_id"),
           "billed_kwh": c.get("kwh"), "billed_usage": c.get("usage"), "billed_standing": c.get("standing"),
           "meter_days": len(have_meter), "meter_kwh": meter_kwh, "meter_cost": meter_cost,
           "grid_days": len(have_grid), "grid_kwh": grid_kwh,
           "expected_standing": round(standing_p * n_days / 100.0, 2) if standing_p and n_days else None,
           "findings": []}
    f = out["findings"]
    if c.get("kwh") is not None and full_meter and meter_kwh:
        diff = round(c["kwh"] - meter_kwh, 2)
        out["kwh_diff"] = diff
        if diff > KWH_TOLERANCE[1] and diff / meter_kwh > KWH_TOLERANCE[0]:
            rate = (c["usage"] / c["kwh"]) if c.get("usage") and c["kwh"] else None
            f.append({"kind": "kwh", "amount": round(diff * rate, 2) if rate else None,
                      "detail": f"Billed {c['kwh']:.2f} kWh; your smart meter's half-hours for the same "
                                f"days add up to {meter_kwh:.2f} kWh ({diff:+.2f} kWh)."})
    full_cost = n_days is not None and sum(1 for d in days if d.get("meter_cost") is not None) == n_days
    if c.get("usage") is not None and full_cost and meter_cost:
        diff = round(c["usage"] - meter_cost, 2)
        out["usage_diff"] = diff
        if diff > COST_TOLERANCE[1] and diff / meter_cost > COST_TOLERANCE[0]:
            f.append({"kind": "usage", "amount": diff,
                      "detail": f"Charged £{c['usage']:.2f} for usage; your meter's half-hours at your "
                                f"tariff's rates (smart-charge slots at the off-peak rate) come to "
                                f"£{meter_cost:.2f} (£{diff:+.2f})."})
    if c.get("standing") is not None and out["expected_standing"] is not None:
        diff = round(c["standing"] - out["expected_standing"], 2)
        out["standing_diff"] = diff
        if diff > STANDING_TOLERANCE:
            f.append({"kind": "standing", "amount": diff,
                      "detail": f"Standing charge £{c['standing']:.2f}; {n_days} days at "
                                f"{standing_p:.3f}p is £{out['expected_standing']:.2f} (£{diff:+.2f})."})
    return out


KRAKEN_MEASUREMENTS = """query($a: String!, $s: DateTime!, $e: DateTime!, $c: String, $m: String!) {
  account(accountNumber: $a) { properties { measurements(first: 1000, after: $c, startAt: $s, endAt: $e,
    timezone: "Europe/London", utilityFilters: [{ electricityFilters: {
      readingFrequencyType: THIRTY_MIN_INTERVAL, readingDirection: CONSUMPTION, marketSupplyPointId: $m } }]) {
    pageInfo { hasNextPage endCursor }
    edges { node { value unit ... on IntervalMeasurementType { startAt endAt } } } } } } }"""


def parse_measurements(nodes):
    """{UTC start ISO: kWh} from Kraken half-hourly measurement nodes."""
    out = {}
    for n in nodes or []:
        if not isinstance(n, dict) or not n.get("startAt"):
            continue
        v = _f(n.get("value"))
        if v is None:
            continue
        t = datetime.fromisoformat(str(n["startAt"])).astimezone(timezone.utc)
        out[t.strftime("%Y-%m-%dT%H:%M")] = round(v, 4)
    return out


def merge_slots(held, *lists):
    """Smart-charge slots (the supplier's dispatches) as one sorted list of
    {"start", "end"} in UTC, from any number of lists in any of the shapes
    the integration and Kraken give them (offsets, extra keys)."""
    seen = {}
    for lst in (held,) + lists:
        for w in lst or []:
            if not isinstance(w, dict) or not w.get("start") or not w.get("end"):
                continue
            try:
                a = datetime.fromisoformat(str(w["start"])).astimezone(timezone.utc)
                b = datetime.fromisoformat(str(w["end"])).astimezone(timezone.utc)
            except ValueError:
                continue
            if b > a:
                seen[(a, b)] = {"start": a.isoformat(), "end": b.isoformat()}
    return [seen[k] for k in sorted(seen)]


def half_hour_rows(halfhours, hourly, sessions, day_from, day_to, tz, rates=None, slots=None):
    """Every half-hour of the meter between two local dates, priced: the
    meter's kWh; the tariff's published rate for it; the rate it should be
    billed at; and the free session it fell in. Sorted, local times.

    The billed rate is the published one, except a peak half-hour inside a
    smart-charge slot (slots: merge_slots() output), which the supplier
    bills at the off-peak rate. slots_known says whether any slot is on
    record for that day: on a day with none, a peak half-hour may have been
    a slot nobody recorded. Free sessions are
    billed at the normal rate and credited later, so they're only tagged.
    Without published rates, the rate the supplier's hourly figures imply."""
    rates = rates or []
    cheapest = min((r["p"] for r in rates), default=None)
    windows = [(datetime.fromisoformat(s["start"]).astimezone(timezone.utc),
                datetime.fromisoformat(s["end"]).astimezone(timezone.utc), s)
               for s in sessions or [] if s.get("start") and s.get("end")]
    slot_w = [(datetime.fromisoformat(w["start"]), datetime.fromisoformat(w["end"])) for w in slots or []]
    # Days with any slot on record. The records have gaps (the integration
    # wasn't keeping them yet), so coverage is judged a day at a time.
    covered = set()
    for s0, s1 in slot_w:
        x = s0
        while x < s1:
            covered.add(x.astimezone(tz).date())
            x += timedelta(minutes=30)
    a, b = _d(day_from), _d(day_to)
    rows = []
    for key in sorted(halfhours):
        t = datetime.strptime(key, "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
        local = t.astimezone(tz)
        if not (a <= local.date() <= b):
            continue
        kwh = halfhours[key]
        tariff = _band(rates, t)
        slot = False
        if tariff is not None:
            rate = tariff
            if (cheapest is not None and tariff > cheapest * 1.5
                    and any(s0 <= t < s1 for s0, s1 in slot_w)):
                rate, slot = cheapest, True
        else:
            h = hourly.get(t.strftime("%Y-%m-%dT%H")) or {}
            rate = (h["cost"] / h["kwh"] * 100) if h.get("kwh") and h.get("cost") is not None and h["kwh"] > 0.05 else None
        free = next((s for s0, s1, s in windows if s0 <= t < s1), None)
        rows.append({"start": local.isoformat(timespec="minutes"),
                     "end": (t + timedelta(minutes=30)).astimezone(tz).isoformat(timespec="minutes"),
                     "date": local.date().isoformat(), "kwh": kwh,
                     "tariff_rate_p": tariff,
                     "rate_p": round(rate, 3) if rate is not None else None,
                     "smart_charge_slot": slot,
                     "slots_known": local.date() in covered,
                     "cost": round(kwh * rate / 100, 4) if rate is not None else None,
                     "free_session": (free or {}).get("code"), "free_source": (free or {}).get("source")})
    return rows


KRAKEN_RATES = """query($a: String!, $m: String!, $s: DateTime!, $e: DateTime!) {
  applicableRates(accountNumber: $a, mpxn: $m, startAt: $s, endAt: $e, first: 100) {
    edges { node { value validFrom validTo } } } }"""


def parse_rates(nodes):
    """Published unit-rate bands [{"from", "to", "p"}] (pence a kWh, as
    given), oldest first, duplicates dropped."""
    seen, out = set(), []
    for n in nodes or []:
        if not isinstance(n, dict) or not n.get("validFrom"):
            continue
        key = (n["validFrom"], n.get("validTo"))
        v = _f(n.get("value"))
        if key in seen or v is None:
            continue
        seen.add(key)
        out.append({"from": n["validFrom"], "to": n.get("validTo"), "p": round(v, 4)})
    out.sort(key=lambda r: r["from"])
    return out


def _band(rates, t):
    for r in rates:
        a = datetime.fromisoformat(r["from"])
        b = datetime.fromisoformat(r["to"]) if r.get("to") else None
        if a <= t and (b is None or t < b):
            return r["p"]
    return None
