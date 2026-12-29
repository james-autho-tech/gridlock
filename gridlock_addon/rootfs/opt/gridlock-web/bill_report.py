"""The billing audit as documents to send the supplier: a printable report
(save it as a PDF from the browser) and CSVs of every figure behind it.

Reads what the engine writes next to gridlock.py: bill_audit.json (each
charge's receipts and the credit checks), meter_halfhours.json (the smart
meter's half-hours as the supplier holds them), meter_hourly.json (the
supplier's own hourly kWh and cost) and free_sessions.json.
"""
import csv
import glob
import html
import io
import json
import os
from datetime import date, datetime
from zoneinfo import ZoneInfo

from core import bills as core_bills

TZ = ZoneInfo("Europe/London")
CSV_KINDS = ("bills", "daily", "halfhours", "credits", "sessions", "smart")


def _load(engine_dir, name, default):
    paths = sorted(glob.glob(os.path.join(engine_dir, f"*__{name}")))
    for p in paths:
        try:
            with open(p) as f:
                return json.load(f)
        except (OSError, ValueError):
            continue
    return default


def load(engine_dir):
    return {"audit": _load(engine_dir, "bill_audit.json", {}),
            "halfhours": _load(engine_dir, "meter_halfhours.json", {}),
            "hourly": _load(engine_dir, "meter_hourly.json", {}),
            "sessions": _load(engine_dir, "free_sessions.json", []),
            "rates": _load(engine_dir, "tariff_rates.json", []),
            "slots": _load(engine_dir, "dispatch_history.json", [])}


def _periods(audit, to=None):
    ps = audit.get("periods") or []
    return [p for p in ps if p.get("to") == to] if to else ps


def _gbp(v):
    return "" if v is None else f"£{v:,.2f}"


def _num(v, dp=2):
    return "" if v is None else f"{v:,.{dp}f}"


def _signed(v, unit="£"):
    if v is None:
        return ""
    return f"{'+' if v > 0 else '-' if v < 0 else ''}{unit}{abs(v):,.2f}" if unit == "£" else f"{v:+,.2f}"


def _date(s):
    try:
        return date.fromisoformat(str(s)[:10]).strftime("%-d %b %Y")
    except ValueError:
        return str(s or "")


def _when(s):
    try:
        return datetime.fromisoformat(str(s)).astimezone(TZ).strftime("%a %-d %b %Y %H:%M")
    except ValueError:
        return str(s or "")


# -- CSV ---------------------------------------------------------------------

def csv_text(data, kind, to=None):
    """One of CSV_KINDS as CSV text, or None for an unknown kind."""
    audit = data["audit"]
    buf = io.StringIO()
    w = csv.writer(buf)
    if kind == "bills":
        w.writerow(["period_from", "period_to", "posted", "bill_id", "days", "charged_gbp",
                    "billed_kwh", "smart_meter_kwh", "kwh_difference", "inverter_meter_kwh",
                    "billed_usage_gbp", "meter_priced_usage_gbp", "usage_difference_gbp",
                    "billed_standing_gbp", "expected_standing_gbp", "standing_difference_gbp",
                    "smart_meter_days", "peak_kwh_before_slot_records", "could_explain_gbp", "findings"])
        for p in _periods(audit, to):
            w.writerow([p.get("from"), p.get("to"), p.get("posted"), p.get("document_id"), p.get("days"),
                        p.get("charged"), p.get("billed_kwh"), p.get("meter_kwh"), p.get("kwh_diff"),
                        p.get("grid_kwh"), p.get("billed_usage"), p.get("meter_cost"), p.get("usage_diff"),
                        p.get("billed_standing"), p.get("expected_standing"), p.get("standing_diff"),
                        p.get("meter_days"), p.get("unrecorded_slot_kwh"), p.get("unrecorded_slot_gbp"),
                        " | ".join(f["detail"] for f in p.get("findings") or [])])
    elif kind == "daily":
        w.writerow(["bill_period_to", "date", "smart_meter_half_hours", "smart_meter_kwh", "inverter_meter_kwh",
                    "meter_priced_usage_gbp", "gridlock_kwh", "gridlock_estimate_gbp"])
        for p in _periods(audit, to):
            for d in p.get("daily") or []:
                w.writerow([p.get("to"), d.get("date"), d.get("half_hours"), d.get("meter_kwh"), d.get("grid_kwh"),
                            d.get("meter_cost"), d.get("gridlock_kwh"), d.get("gridlock_cost")])
    elif kind == "halfhours":
        w.writerow(["bill_period_to", "start_local", "end_local", "kwh", "tariff_rate_p_per_kwh",
                    "billed_rate_p_per_kwh", "smart_charge_slot", "slot_records_held", "cost_gbp",
                    "free_session", "free_session_type"])
        for p in _periods(audit, to):
            for r in core_bills.half_hour_rows(data["halfhours"], data["hourly"], data["sessions"],
                                               p["from"], p["to"], TZ, data.get("rates"), data.get("slots")):
                w.writerow([p.get("to"), r["start"], r["end"], r["kwh"], r["tariff_rate_p"], r["rate_p"],
                            "yes" if r["smart_charge_slot"] else "", "yes" if r["slots_known"] else "no",
                            r["cost"], r["free_session"] or "", r["free_source"] or ""])
    elif kind == "sessions":
        w.writerow(["type", "session", "start_local", "end_local", "hours", "meter_kwh", "value_gbp"])
        for k in (audit.get("credits") or {}).get("free_sessions") or []:
            for s in k.get("sessions") or []:
                w.writerow([k["name"], s.get("code"), _when(s.get("start")), _when(s.get("end")),
                            s.get("hours"), s.get("kwh"), s.get("value")])
    elif kind == "credits":
        w.writerow(["type", "owed_gbp", "credited_gbp", "short_gbp", "status", "credit_date", "credit", "amount_gbp"])
        for k in (audit.get("credits") or {}).get("free_sessions") or []:
            rows = k.get("credits") or [{}]
            for c in rows:
                w.writerow([k["name"], k["owed"], k["credited"], k["short"], k["status"],
                            c.get("date", ""), c.get("title", ""), c.get("amount", "")])
    elif kind == "smart":
        w.writerow(["month", "status", "credited_gbp", "posted"])
        for m in (audit.get("credits") or {}).get("smart_charging") or []:
            w.writerow([m["month"], m["status"], m.get("credited"), m.get("date")])
    else:
        return None
    return buf.getvalue()


# -- the printable report ----------------------------------------------------

CSS = """
*{box-sizing:border-box} body{font:13px/1.45 -apple-system,Segoe UI,Roboto,Helvetica,Arial,sans-serif;
color:#111;background:#fff;margin:0;padding:28px 34px;max-width:1100px}
h1{font-size:22px;margin:0 0 2px} h2{font-size:16px;margin:26px 0 8px;border-bottom:2px solid #111;padding-bottom:3px}
h3{font-size:14px;margin:18px 0 6px} .sub{color:#555} .meta{display:grid;grid-template-columns:repeat(3,1fr);
gap:6px 18px;margin:14px 0;padding:10px 12px;border:1px solid #ccc;border-radius:6px}
.meta b{display:block;font-size:11px;color:#666;font-weight:600;text-transform:uppercase;letter-spacing:.03em}
table{width:100%;border-collapse:collapse;margin:6px 0 10px;font-size:12px}
th,td{border:1px solid #ccc;padding:4px 6px;text-align:left;vertical-align:top}
th{background:#f2f2f2;font-weight:600} td.n,th.n{text-align:right;font-variant-numeric:tabular-nums}
.bad{color:#b00020;font-weight:600} .ok{color:#0a7a3d} .pend{color:#8a6100}
.claim{border:2px solid #b00020;border-radius:6px;padding:10px 14px;margin:10px 0}
.claim.none{border-color:#0a7a3d} .claim ul{margin:6px 0 0 18px;padding:0}
.bar{display:flex;gap:8px;flex-wrap:wrap;margin:10px 0 0} .bar a,.bar button{font:inherit;font-size:12px;
padding:5px 10px;border:1px solid #333;border-radius:6px;background:#fff;color:#111;text-decoration:none;cursor:pointer}
.bar button{background:#111;color:#fff} .note{font-size:11px;color:#555}
@media print{.noprint{display:none} body{padding:0} h2{break-after:avoid} tr{break-inside:avoid}
.period{break-before:page}}
@media screen and (max-width:699px){body{padding:18px 16px;font-size:15px;overflow-wrap:anywhere}
.meta{grid-template-columns:repeat(2,minmax(0,1fr))} table{font-size:13px} th,td{padding:7px 5px;overflow-wrap:break-word}
.bar a,.bar button{font-size:14px;min-height:44px;padding:0 14px;display:inline-flex;align-items:center}
.note{font-size:13px} .meta b{font-size:12px}
table.wide tr:first-child{display:none} table.wide tr{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));
border:1px solid #ccc;border-radius:6px;padding:10px 12px;margin-bottom:10px;gap:8px 14px}
table.wide td{border:0;padding:0;text-align:left} table.wide td:first-child{grid-column:1/-1;font-weight:600;font-size:15px}
table.wide td[data-l]::before{content:attr(data-l);display:block;font-size:12px;color:#555;font-weight:400}}
"""


def _e(v):
    return html.escape("" if v is None else str(v))


def report_html(data, to=None):
    audit = data["audit"]
    if not audit.get("periods"):
        return ("<!doctype html><meta charset=utf-8><title>Billing audit</title><body style='font-family:sans-serif'>"
                "<p>No bills read yet. GridLock reads the supplier's ledger every 6 hours.</p>")
    periods = _periods(audit, to) or audit["periods"]
    meters = audit.get("meters") or []
    agreements = audit.get("agreements") or []
    tariff = agreements[0] if agreements else {}
    credits = audit.get("credits") or {}
    q = f"&to={_e(to)}" if to else ""
    out = ["<!doctype html><html lang=en><head><meta charset=utf-8>"
           "<meta name=viewport content='width=device-width,initial-scale=1'><title>Electricity billing audit "
           f"{_e(audit.get('account_id'))}</title><style>{CSS}</style></head><body>"]
    title = (f"{_date(periods[0]['from'])} to {_date(periods[0]['to'])}" if to and len(periods) == 1
             else f"{len(periods)} bill{'s' if len(periods) != 1 else ''}, {_date(periods[-1]['from'])} to "
                  f"{_date(periods[0]['to'])}")
    out.append(f"<h1>Electricity billing audit</h1><div class=sub>{_e(title)}</div>")
    out.append("<div class=meta>"
               f"<div><b>Account</b>{_e(audit.get('account_id'))}</div>"
               f"<div><b>MPAN</b>{_e(', '.join(sorted({m['mpan'] for m in meters if m.get('mpan')})))}</div>"
               f"<div><b>Meter serial</b>{_e(', '.join(sorted({m['serial'] for m in meters if m.get('serial')})))}</div>"
               f"<div><b>Tariff</b>{_e(tariff.get('tariff'))}<br><span class=note>{_e(tariff.get('tariff_code'))}</span></div>"
               f"<div><b>Standing charge</b>{_num(tariff.get('standing_p'), 3)}p a day</div>"
               f"<div><b>Prepared</b>{_when(audit.get('generated_at'))}</div></div>")
    out.append("<div class='bar noprint'><button onclick='window.print()'>Save as PDF / print</button>"
               + "".join(f"<a href='bill-report.csv?kind={k}{q}' download>{label} CSV</a>"
                         for k, label in (("bills", "Bills"), ("daily", "Daily"), ("halfhours", "Half-hourly"),
                                          ("sessions", "Free sessions"), ("credits", "Credits"),
                                          ("smart", "Smart charging")))
               + (f"<a href='bill-report'>All bills</a>" if to else "") + "</div>")

    # What's wrong, with amounts.
    claims = [(p, f) for p in periods for f in p.get("findings") or []]
    acct = audit.get("account_findings") or []
    total = sum((f.get("amount") or 0.0) for _, f in claims) + sum((f.get("amount") or 0.0) for f in acct)
    if claims or acct:
        out.append(f"<div class=claim><b>Discrepancies found: {_gbp(total)} in your favour</b><ul>")
        for p, f in claims:
            out.append(f"<li><b>Bill {_e(p.get('document_id'))} ({_date(p['from'])} to {_date(p['to'])}):</b> "
                       f"{_e(f['detail'])}{' Amount: ' + _gbp(f['amount']) if f.get('amount') else ''}</li>")
        for f in acct:
            out.append(f"<li>{_e(f['detail'])}{' Amount: ' + _gbp(f['amount']) if f.get('amount') else ''}</li>")
        out.append("</ul></div>")
    else:
        out.append("<div class='claim none'><b>No discrepancies found</b> in the bills, credits and "
                   "standing charges checked below.</div>")

    out.append("<h2>1. Charges against the meter</h2><table class=wide><tr><th>Period</th><th>Bill</th>"
               "<th class=n>Billed kWh</th><th class=n>Smart meter kWh</th><th class=n>Difference</th>"
               "<th class=n>Billed usage</th><th class=n>Meter at tariff</th><th class=n>Usage difference</th><th class=n>Billed standing</th>"
               "<th class=n>Expected standing</th><th class=n>Total charged</th></tr>")
    for p in periods:
        full = p.get("meter_days") == p.get("days")
        cover = "" if full else f"<br><span class=note>{p.get('meter_days')} of {p.get('days')} days</span>"
        kd = p.get("kwh_diff")
        out.append(
            f"<tr><td>{_date(p['from'])} to {_date(p['to'])}<br><span class=note>{p.get('days')} days, posted "
            f"{_date(p.get('posted'))}</span></td><td data-l='Bill'>{_e(p.get('document_id'))}</td>"
            f"<td data-l='Billed kWh' class=n>{_num(p.get('billed_kwh'))}</td>"
            f"<td data-l='Smart meter kWh' class=n>{_num(p.get('meter_kwh'))}{cover}</td>"
            f"<td data-l='Difference, kWh' class='n{' bad' if kd and kd > 1 else ''}'>{_signed(kd, '') if kd is not None else ''}</td>"
            f"<td data-l='Billed usage' class=n>{_gbp(p.get('billed_usage'))}</td><td data-l='Meter at tariff' class=n>{_gbp(p.get('meter_cost'))}</td>"
            f"<td data-l='Usage difference' class='n{' bad' if (p.get('usage_diff') or 0) > 1 else ''}'>{_signed(p.get('usage_diff'))}</td>"
            f"<td data-l='Billed standing' class=n>{_gbp(p.get('billed_standing'))}</td><td data-l='Expected standing' class=n>{_gbp(p.get('expected_standing'))}</td>"
            f"<td data-l='Total charged' class=n><b>{_gbp(p.get('charged'))}</b></td></tr>")
    out.append("</table>")
    notes = []
    for p in periods:
        diff = p.get("usage_diff")
        if diff is None:
            continue
        line = (f"{_date(p['from'])} to {_date(p['to'])}: billed usage {_gbp(p.get('billed_usage'))}, the meter's "
                f"half-hours at your tariff {_gbp(p.get('meter_cost'))} ({_signed(diff)}).")
        gap = p.get("unrecorded_slot_gbp")
        if diff < -1 and gap and -diff <= gap + 1:
            line += (f" Explained: {p.get('unrecorded_slot_kwh'):.1f} kWh fell in peak hours on days with no "
                     f"smart-charge slots on record ({', '.join(_date(x) for x in p.get('unrecorded_slot_days') or [])}); "
                     f"EDF bills slots at off-peak, so those could be worth up to {_gbp(gap)}.")
        elif abs(diff) <= 1:
            line += " Reconciles."
        notes.append(f"<li>{_e(line)}</li>")
    if notes:
        out.append("<h3>Reconciliation</h3><ul>" + "".join(notes) + "</ul>")
    out.append("<p class=note>Smart meter kWh: the meter's own half-hourly readings as the supplier "
               "holds them, summed over the billed dates. Meter at tariff: each half-hour at the tariff's published "
               "rate, or the off-peak rate when it fell in one of EDF's smart-charge slots (its dispatch records). "
               "Free hours are billed at the normal rate and credited separately (section 2). Expected standing: "
               "days in the period times the tariff's daily standing charge.</p>")

    out.append("<h2>2. Credits owed and paid</h2>")
    smart = credits.get("smart_charging") or []
    if smart:
        out.append("<h3>Smart charging saving (£5 a month, paid the following month)</h3><table><tr><th>For</th><th>Status</th>"
                   "<th class=n>Credited</th><th>Posted</th></tr>")
        for m in smart:
            cls = {"ok": "ok", "missing": "bad", "pending": "pend"}.get(m["status"], "")
            due = datetime.strptime(m.get("paid_in") or m["month"], "%Y-%m").strftime("%B %Y")
            label = {"ok": "Credited", "missing": f"Not credited (due first week of {due})",
                     "pending": f"Due first week of {due}"}.get(m["status"], m["status"])
            out.append(f"<tr><td>{datetime.strptime(m['month'], '%Y-%m').strftime('%B %Y')}</td>"
                       f"<td class={cls}>{label}</td><td class=n>{_gbp(m.get('credited'))}</td>"
                       f"<td>{_date(m.get('date')) if m.get('date') else ''}</td></tr>")
        out.append("</table>")
    for k in credits.get("free_sessions") or []:
        cls = {"ok": "ok", "short": "bad", "pending": "pend"}[k["status"]]
        label = {"ok": "Paid in full", "short": f"Short by {_gbp(k['short'])}",
                 "pending": f"{_gbp(k['short'])} not credited yet (recent)"}[k["status"]]
        out.append(f"<h3>{_e(k['name'])}: <span class={cls}>{label}</span></h3>"
                   "<table><tr><th>Session</th><th class=n>Hours</th><th class=n>Meter kWh</th>"
                   "<th class=n>Value at your rates</th></tr>")
        for s in k.get("sessions") or []:
            out.append(f"<tr><td>{_when(s['start'])} to {_when(s['end'])[-5:]}</td><td class=n>{s.get('hours')}</td>"
                       f"<td class=n>{_num(s.get('kwh'))}</td><td class=n>{_gbp(s.get('value'))}</td></tr>")
        out.append(f"<tr><th colspan=3>Owed</th><th class=n>{_gbp(k['owed'])}</th></tr>")
        for c in k.get("credits") or []:
            out.append(f"<tr><td colspan=3>Credited {_date(c.get('date'))}: {_e(c.get('title'))}</td>"
                       f"<td class=n>{_gbp(c.get('amount'))}</td></tr>")
        out.append(f"<tr><th colspan=3>Credited in total</th><th class=n>{_gbp(k['credited'])}</th></tr></table>")

    for p in periods:
        out.append(f"<div class=period><h2>Bill {_e(p.get('document_id'))}: {_date(p['from'])} to "
                   f"{_date(p['to'])}, day by day</h2>")
        out.append("<table><tr><th>Date</th><th class=n>Half-hours</th><th class=n>Smart meter kWh</th>"
                   "<th class=n>Inverter meter kWh</th><th class=n>Meter at tariff</th></tr>")
        for d in p.get("daily") or []:
            out.append(f"<tr><td>{_date(d['date'])}</td><td class=n>{d.get('half_hours') or ''}</td>"
                       f"<td class=n>{_num(d.get('meter_kwh'))}</td><td class=n>{_num(d.get('grid_kwh'))}</td>"
                       f"<td class=n>{_gbp(d.get('meter_cost'))}</td></tr>")
        out.append(f"<tr><th>Total</th><th></th><th class=n>{_num(p.get('meter_kwh'))}</th>"
                   f"<th class=n>{_num(p.get('grid_kwh'))}</th><th class=n>{_gbp(p.get('meter_cost'))}</th></tr>"
                   "</table><p class=note>Every half-hour behind these figures is in the half-hourly CSV.</p></div>")
    out.append("<p class=note>Inverter meter: the battery inverter's own grid import counter, a second, independent "
               "meter on the same supply. Prepared by GridLock from the supplier's own data: the account ledger, "
               "statements and half-hourly readings from its API, and its published hourly costs.</p></body></html>")
    return "".join(out)
