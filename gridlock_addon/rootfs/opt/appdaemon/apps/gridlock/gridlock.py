import glob
import json
import math
import os
import re
import shutil
import urllib.error
import urllib.request
from dataclasses import replace

# The Supervisor add-on's config.yaml version is the single source of
# truth (set by `run` via GL_VERSION) — falls back to "dev" for the
# HACS/manual install path, which has no add-on manifest to read.
VERSION = os.environ.get("GL_VERSION") or "dev"

import appdaemon.plugins.hass.hassapi as hass
from datetime import datetime, timedelta, timezone, time as dtime
from zoneinfo import ZoneInfo

from core.config import (Mode as OptMode, SiteConfig, RISK_PROFILES,
                          EXPORT_DEGRADATION_OVERRIDES, SLOT_MIN, HORIZON_SLOTS)
from core import slots as core_slots
from core import optimizer as core_optimizer
from core import failsafe as core_failsafe
from core.registry import HASensorRegistry
from core.inverter import SigenergyAdapter
from core.tariff import KrakenTariffProvider
from core.forecast import SolcastForecastProvider, LearnedLoadForecastProvider
from core import thermal as core_thermal
from core import room_valve as core_room_valve
from core import space_heating as core_space_heating
from core import hot_water_draws as core_draws
from core import flow_control as core_flow
from core import dhw_plan as core_dhw
from core import effective_price as core_effective_price
from core import diagnostics as core_diagnostics
from core import warranty as core_warranty
from core.ev_schedule import find_cheapest_window
from core import ev_charge_assist as core_ev_charge_assist
from core import tariff_backtest as core_tariff_backtest
from core import axle as core_axle
from core import autho_solar as core_autho
from core import octopus_compare as core_octopus
from core import ev_model as core_ev_model
from core import flex_loads as core_flex
from core import flextras as core_flextras
from core import cop_report as core_cop
from core import ev_history as core_evh
from core import daily_summary as core_summary
from core import bills as core_bills
from core import cold_watch as core_cold
from core import rota as core_rota

# First day the risk-profile comparison is trusted (see _publish savings).
PROFILE_COMPARISON_VALID_FROM = "2026-10-21"

STATE_FILES = ("load_profile.json", "savings_state.json", "savings_history.json",
               "cost_tracking_state.json", "decision_log.json",
               "circuit_state.json", "circuit_history.json", "solar_accuracy.json",
               "autho_solar_state.json", "flex_loads_state.json", "cop_ledger.json",
               "notify_state.json")

# publish_plan()'s per-slot row shape — a single source of truth for both
# the row length it builds and the "columns" name list it publishes
# alongside sensor.gridlock_soc_forecast's plan_table attribute, so the
# two can never drift out of sync with each other.
PLAN_TABLE_COLS = ["slot", "import_p", "export_p", "pv_kwh", "load_kwh",
                   "grid_kwh", "charge_kwh", "battery_kwh", "action", "ev_kwh",
                   "dispatch", "saving_session", "power_up_session", "free_electricity",
                   "session_reward_p",
                   "session_baseline_kwh", "session_export_baseline_kwh",
                   "soc_pct", "cost_delta_p", "total_gbp",
                   "import_rank", "export_rank",
                   # GridWarm's planned heat pump electricity in this slot
                   # (space heating + hot water run), already inside
                   # load_kwh -- carried separately so the plan view can
                   # show what the battery is being asked to carry for it.
                   "heatpump_kwh"]

# Every HA integration whose entities this app auto-discovers by name
# that's actually a Kraken-platform fork sharing BottlecapDave's own
# entity suffix conventions (confirmed directly against source: EDF's
# integration is a literal fork of the Octopus one, same suffixes, only
# the domain prefix differs) — used as a tuple so registry.find()'s
# plain str.startswith() already matches whichever one is actually
# installed, with zero changes needed to registry.py itself. A supplier
# switch away from Octopus previously meant GridLock's own rate/dispatch
# discovery silently found nothing at all, not just "less reliable" —
# confirmed as a real gap, not a hypothetical one, before it shipped.
KRAKEN_FORK_DOMAINS = ("octopus_energy", "edf_energy")

# Free hours the dashboard previews a booking for (core/flextras.py).
PREVIEW_FLEXTRAS_HOURS = 4

# Bump to run the PV energy counter backfill (_pv_counter_backfill) again.
PV_COUNTER_BACKFILL = 1
PV_COUNTER_BACKFILL_DAYS = 11


def _kraken_prefixes(entity_domain, suffix_after_prefix=""):
    """e.g. _kraken_prefixes("sensor", "electricity_") ->
    ("sensor.octopus_energy_electricity_", "sensor.edf_energy_electricity_")"""
    return tuple(f"{entity_domain}.{d}_{suffix_after_prefix}" for d in KRAKEN_FORK_DOMAINS)

# The thermal model steps at a finer resolution than the battery plan's own
# 30-min slots (core/thermal.py's docstring/tests: a fast zone like a hot
# water tank can reach its target well within a single 30-min slot, and
# simulating at that coarse a resolution overshoots wildly since nothing
# gets a chance to react mid-slot). Simulated points are then downsampled
# to one per battery-plan slot for publishing, keeping payload size
# comparable to the SoC/solar forecasts rather than 576 raw points.
THERMAL_STEP_MIN = 5
THERMAL_HORIZON_STEPS = SLOT_MIN * HORIZON_SLOTS // THERMAL_STEP_MIN

# GridWarm's estimate of the heat pump's electrical draw, published as a
# power sensor so the whole-house load learning subtracts it (like any
# other circuit) and the battery plan's load forecast takes GridWarm's
# OWN plan for it slot by slot instead of a learned average -- the
# battery then charges for, and reserves for, the heating it knows is
# coming. The unit's lifetime kWh counters can't give a per-tick figure,
# so this is thermal output divided by the modelled COP.
HEATPUMP_POWER_ENTITY = "sensor.gridlock_heatpump_power"
# A tank run forced by the safety floor: how far above the floor it heats to
# (never less than a usable TANK_FLOOR_USABLE_C: 10 above a 20 °C floor was
# lukewarm, 19-12-2026), and the longest it may take.
TANK_FLOOR_RISE_C = 10.0
TANK_FLOOR_USABLE_C = 40.0
TANK_FLOOR_MAX_MIN = 60.0
# Longest the flow is held up for a cold house that isn't getting warmer.
STEADY_MAX_HOURS = 24.0

_FULL_POSTCODE = re.compile(r"^[A-Z]{1,2}[0-9][A-Z0-9]?[0-9][A-Z]{2}$")


def postcode_matches(configured, area):
    """A full postcode (GU7 2AB) matches only that postcode in SSEN's
    affectedAreas; a sector (GU7 2) matches every postcode starting with it,
    which covers whole neighbourhoods and fires for other streets' jobs."""
    want = "".join(str(configured or "").upper().split())
    got = "".join(str(area or "").upper().split())
    if not want or not got:
        return False
    if _FULL_POSTCODE.match(want):
        return got == want
    return str(area).upper().strip().startswith(str(configured).upper().strip())


# A compressor running at or below this speed is near the bottom of its
# range; only there does its output say anything about the minimum it can
# turn down to. Inverter heat pumps typically bottom out around 15-25 Hz.
MIN_OUTPUT_LEARN_MAX_HZ = 30.0

# Confirmed in production (2026-07-30): a value equal to exactly 0/0.0
# nested inside a set_state() attributes payload — a dict key or a list
# element — goes missing by the time it comes back out of Home
# Assistant, whether read via Developer Tools' own state view or via
# the plain /api/states REST endpoint webui.py uses. Every single
# "corrupted" plan_table cell and every missing Solcast forecast point
# at night was, without exception, a value that should have been
# exactly zero for that slot — confirmed by cross-referencing against
# the same slot's still-intact plan_html string, built from the same
# numbers a few lines earlier in the same function. This predates any
# of the 3.1.x changes (the very first bug report already showed it,
# before the LP rewrite's own separate NaN issue was ever found or
# fixed) — it's somewhere in the AppDaemon<->HA state pipeline, not in
# gridlock.py's own data. Rather than track down exactly which layer
# does it, nudge every zero by a display-invisible epsilon at the one
# choke point all of this app's published attributes pass through
# (GridLock.set_state below) — a value that is never exactly zero
# can't be silently dropped by whatever's doing this.
_ZERO_EPS = 1e-9


def _never_zero_deep(obj):
    if isinstance(obj, dict):
        return {k: _never_zero_deep(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_never_zero_deep(v) for v in obj]
    if isinstance(obj, bool):
        return obj  # bool is a subclass of int in Python -- never touch these
    if isinstance(obj, (int, float)) and obj == 0:
        return _ZERO_EPS
    return obj


ETA_PINNED = 0.79   # a learnt COP factor at the model's 0.8 cap: counters reading high, not used


class GridLock(hass.Hass):

    def set_state(self, entity_id, *args, **kwargs):
        """Every sensor this app publishes goes through here — see
        _never_zero_deep's docstring above for why. Intercepting the one
        shared call site catches this for every current and future
        attribute this app ever publishes, rather than needing every
        individual set_state() call site to remember to guard against it."""
        attrs = kwargs.get("attributes")
        if attrs is not None:
            kwargs["attributes"] = _never_zero_deep(attrs)
        return super().set_state(entity_id, *args, **kwargs)

    # ------------------------------------------------------------------
    # INIT
    # ------------------------------------------------------------------
    def initialize(self):
        self.log(f"=== GRIDLOCK {VERSION} PLANNING ENGINE STARTING ===")

        # Multi-site safety: every persisted file below is namespaced by
        # this AppDaemon app instance's own config key (e.g. "gridlock",
        # or "gridlock_cabin" for a second site block in the same
        # apps.yaml) — two site instances sharing this gridlock.py can no
        # longer stomp on each other's learned load profile / savings
        # history / decision log. An existing single-site install's
        # un-namespaced files get copied across once on first start under
        # this version, so upgrading doesn't reset anything already learned.
        self._site_slug = re.sub(r"[^A-Za-z0-9_.-]", "_", getattr(self, "name", None) or "default")
        self._migrate_legacy_state_files()

        self.registry = HASensorRegistry(self)

        a = self.args
        # Entity overrides from the Supervisor add-on's Configuration
        # tab (written by run to addon_overrides.json) — stays a single
        # flat file (the add-on's Configuration tab is a fixed HA UI
        # form, not something that can be dynamically re-keyed per
        # site), so this only ever applies to one "primary" site even
        # if apps.yaml defines more than one gridlock block.
        self.overrides = self._load_addon_overrides()

        # Hardware
        self.ent_mode = a["sigen_mode"]
        self.ent_disch_limit = a["sigen_discharge_limit"]
        self.ent_charge_limit = a["sigen_charge_limit"]
        self.ent_soc = a["sigen_soc"]
        # Same device as ent_mode (Sigenergy's own "grid connection
        # status" sensor — reads e.g. "Off Grid (Auto)" when the inverter
        # has islanded) — derived the same stem-matching way import/
        # export siblings are, rather than a second hardcoded device slug.
        # Optional: only used to force safe self-consumption during a
        # genuine outage, degrades to "never off-grid" if not found.
        self.ent_grid_connection_status = (
            a.get("grid_connection_status_entity")
            or self.overrides.get("grid_connection_status_entity_override")
            or self.registry.find_sibling(
                self.registry.mpan_stem(self.ent_mode, "_remote_ems_control_mode") or "",
                "sensor", ["_grid_connection_status"]))

        # Inputs
        self.ent_ev = (a.get("ev_charging") or self.overrides.get("ev_charging_override")
                       or self.registry.find_hypervolt_charging())

        # Octopus entities embed your account/MPAN in the entity_id
        # itself, so instead of requiring them in config, discover them
        # from the entity registry by naming pattern (BottlecapDave's
        # Octopus Energy integration convention). Explicit config (or a
        # secrets.yaml !secret ref) still wins if you set one.
        self.ent_dispatch = (a.get("octopus_dispatch")
                             or self.overrides.get("octopus_dispatch_override")
                             or self.registry.find(
            prefix=_kraken_prefixes("binary_sensor"), suffix="_intelligent_dispatching"))
        self.ent_import_rate = (a.get("import_rate")
                                or self.overrides.get("import_rate_override")
                                or self.registry.find(
            prefix=_kraken_prefixes("sensor", "electricity_"), suffix="_current_rate", avoid="export"))
        # Which Kraken-fork integration the import rate actually came
        # from — a supplier switch commonly leaves the previous
        # supplier's integration installed with its entities still
        # reporting, so anything else discovered below tries the import
        # rate's own integration first and only falls back to any
        # Kraken fork if that one has no match (e.g. export genuinely
        # staying with a different supplier than import).
        self.supplier_domain = next(
            (d for d in KRAKEN_FORK_DOMAINS if f".{d}_" in (self.ent_import_rate or "")), None)
        self.ent_export_rate = (a.get("export_rate")
                                or self.overrides.get("export_rate_override")
                                or (self.supplier_domain and self.registry.find(
            prefix=f"sensor.{self.supplier_domain}_electricity_",
            suffix="_export_current_rate"))
                                or self.registry.find(
            prefix=_kraken_prefixes("sensor", "electricity_"), suffix="_export_current_rate"))
        # Octopus renamed "Saving Sessions" to "Power Down" sessions
        # (HomeAssistant-OctopusEnergy ADR 0004) — old _saving_session_
        # events entities are kept until Jan 2027, then removed, so this
        # tries the new naming first (what a current install actually
        # exposes) and falls back to the old one for as long as it's
        # still there, rather than only recognising the name that's
        # already scheduled for removal.
        self.ent_saving_events = (a.get("octopus_saving_events")
                                  or self.overrides.get("octopus_saving_events_override")
                                  or self.registry.find(
            prefix="event.octopus_energy_", suffix="_octoplus_power_down_events")
                                  or self.registry.find(
            prefix="event.octopus_energy_", suffix="_octoplus_saving_session_events"))

        # Free Electricity Sessions, renamed "Power Up" (same ADR as
        # above) — a genuinely separate Octopus programme from Power
        # Down, not another name for the same thing: it rewards
        # importing MORE than a predicted baseline (credited at your
        # own unit rate for the excess), not less, and — confirmed
        # against the integration's services.yaml — has no join
        # service at all. You're automatically included in every
        # announced session once enrolled, so there's nothing to
        # auto-join here, only sessions to read and plan around.
        self.ent_power_up_events = (a.get("power_up_events")
                                    or self.overrides.get("power_up_events_override")
                                    or self.registry.find(
            prefix="event.octopus_energy_", suffix="_octoplus_power_up_events"))

        # Smart-charging dispatch and demand-flexibility sessions are all
        # part of the IMPORT supply, so an auto-discovered one from a
        # different integration than the import rate's is a leftover
        # from before a supplier switch — still planning around (or
        # auto-joining) it would chase rewards that can't be paid out.
        # An explicitly configured one is still trusted as-is.
        for attr, keys in (("ent_dispatch", ("octopus_dispatch",)),
                           ("ent_saving_events", ("octopus_saving_events",)),
                           ("ent_power_up_events", ("power_up_events",))):
            ent = getattr(self, attr)
            explicit = any(a.get(k) or self.overrides.get(f"{k}_override") for k in keys)
            if (self.supplier_domain and ent and not explicit
                    and f".{self.supplier_domain}_" not in ent):
                self.log(f"Ignoring {ent} — import is on {self.supplier_domain}, so "
                         "another integration's import-side programme no longer applies.")
                setattr(self, attr, None)

        # EDF's own "Power Perks" (part of its Flextras loyalty scheme) —
        # a genuinely separate mechanism from Octopus's Power Up: not a
        # baseline-vs-excess reward, just real announced free-electricity
        # windows straight from EDF's own API (confirmed live: real
        # `free_electricity_windows` data, not routed through the same
        # third-party feed Octopus's Free Electricity Sessions depends
        # on). Gated on the registration binary_sensor actually being
        # on — the windows show up in the event entity regardless of
        # whether you're enrolled to benefit from them, so reading them
        # unconditionally would plan around a discount that isn't really
        # yours. Auto-enrolled (see _auto_enroll_edf_flextras) — checked
        # directly against the integration's own button.py: these are
        # plain no-cost loyalty opt-ins (join Flextras, register for
        # Power Perks, claim the one-off joining bonus), same "no
        # downside, don't make the user do it by hand" reasoning as
        # Saving Sessions' own auto-join. Deliberately NOT extended to
        # Sunday Saver — the integration's own maintainer left that
        # join action out on purpose ("that endpoint is not known, and
        # guessing it risks unintended account changes"), so it still
        # needs enrolling by hand in EDF's own app.
        self.ent_edf_power_perks_events = (a.get("edf_power_perks_events")
                                           or self.overrides.get("edf_power_perks_events_override")
                                           or self.registry.find(
            prefix="event.edf_energy_", suffix="_free_electricity_session_events"))
        self.ent_edf_power_perks_registered = (a.get("edf_power_perks_registered_entity")
                                               or self.overrides.get(
            "edf_power_perks_registered_entity_override")
                                               or self.registry.find(
            prefix="binary_sensor.edf_energy_", suffix="_flextras_power_perks_registered"))
        self.ent_edf_flextras_registered = (a.get("edf_flextras_registered_entity")
                                            or self.overrides.get(
            "edf_flextras_registered_entity_override")
                                            or self.registry.find(
            prefix="binary_sensor.edf_energy_", suffix="_flextras_registered"))
        self.ent_edf_flextras_bonus_hours = (a.get("edf_flextras_bonus_hours_entity")
                                             or self.overrides.get(
            "edf_flextras_bonus_hours_entity_override")
                                             or self.registry.find(
            prefix="sensor.edf_energy_", suffix="_flextras_bonus_hours"))
        self.ent_edf_flextras_join_button = self.registry.find(
            prefix="button.edf_energy_", suffix="_flextras_join")
        # Every free session the integration knows about, any source --
        # booked Flextras hours above all (the real data shape, seen
        # populated: events: [{code, source, start, end, ...}]).
        self.ent_edf_free_sessions = (a.get("edf_free_sessions_entity") or self.registry.find(
            prefix="event.edf_energy_", suffix="_free_electricity_session_events"))
        self.ent_edf_power_perks_button = self.registry.find(
            prefix="button.edf_energy_", suffix="_flextras_register_power_perks")
        self.ent_edf_bonus_hours_button = self.registry.find(
            prefix="button.edf_energy_", suffix="_flextras_claim_bonus_hours")
        # Unbooked free hours, the weekend days EDF is offering and what's
        # booked already -- auto-booked (see _auto_book_edf_flextras).
        self.ent_edf_flextras_hours = (a.get("edf_flextras_hours_entity") or self.registry.find(
            prefix="sensor.edf_energy_", suffix="_flextras_hours_remaining"))
        self._flextras_last_try = None   # (time, hours tried), so a refused booking isn't hammered
        self._flextras_preview = []

        # EDF's separate "Sunday Saver" perk — checked directly against
        # the integration's own source rather than guessed from its
        # live attributes alone (they were empty/unenrolled when
        # checked, which isn't enough to trust a shape from). Its own
        # `sunday_saver_windows` attribute is a 60-day rolling HISTORY
        # for the EDF panel's own display, not a forward planning list
        # like Power Perks' event entity — the real forward-looking
        # data is this single start/end sensor pair (each sensor's own
        # state IS the next window's timestamp), gated on that same
        # sensor's own "is_enrolled" attribute rather than a separate
        # registration entity.
        self.ent_edf_sunday_saver_start = (a.get("edf_sunday_saver_start_entity")
                                           or self.overrides.get(
            "edf_sunday_saver_start_entity_override")
                                           or self.registry.find(
            prefix="sensor.edf_energy_", suffix="_sunday_saver_start"))
        self.ent_edf_sunday_saver_end = (a.get("edf_sunday_saver_end_entity")
                                         or self.overrides.get(
            "edf_sunday_saver_end_entity_override")
                                         or self.registry.find(
            prefix="sensor.edf_energy_", suffix="_sunday_saver_end"))

        import_stem = self.registry.mpan_stem(self.ent_import_rate, "_current_rate")
        export_stem = self.registry.mpan_stem(self.ent_export_rate, "_export_current_rate")

        # Both baseline sensors are disabled by default in HA (per the
        # integration's own docs) — the user needs to enable them for
        # session-reward modelling to have anything to read; discovery
        # degrades gracefully to "no reward modelling" if neither is
        # found or enabled, same as any other optional sensor.
        # Two separate baseline sensors exist depending on which programme
        # the account is actually on — confirmed via the integration's own
        # source (octoplus/power_down_baseline.py vs
        # octoplus/saving_session_baseline.py, same attribute shape, just a
        # different unique_id suffix) — mirrors the same two-programme
        # fallback already used for ent_saving_events above, just applied
        # to the baseline sensor too. Previously only the Power Down suffix
        # was tried, so a classic-Saving-Sessions account could never find
        # its baseline no matter what was enabled in HA.
        self.ent_power_down_baseline = (a.get("power_down_baseline_entity")
                                        or self.overrides.get("power_down_baseline_entity_override")
                                        or self.registry.find_sibling(
            import_stem, "sensor",
            ["_octoplus_power_down_baseline", "_octoplus_saving_session_baseline"]))
        self.ent_power_up_baseline = (a.get("power_up_baseline_entity")
                                      or self.overrides.get("power_up_baseline_entity_override")
                                      or self.registry.find_sibling(
            import_stem, "sensor", ["_octoplus_power_up_baseline"]))
        # Confirmed against a real account with export: the integration
        # instantiates a baseline sensor per METER Octopus reports, not
        # just the import one — if you export, there's a separate
        # baseline predicting your EXPORT for the same session, meaning
        # Power Down likely also rewards exporting MORE than this
        # baseline (on top of importing less), not just the import
        # side. Same graceful degrade if not found/enabled.
        self.ent_power_down_export_baseline = (
            a.get("power_down_export_baseline_entity")
            or self.overrides.get("power_down_export_baseline_entity_override")
            or self.registry.find_sibling(
                export_stem, "sensor",
                ["_export_octoplus_power_down_baseline",
                 "_export_octoplus_saving_session_baseline"]))
        self.ent_power_up_export_baseline = (
            a.get("power_up_export_baseline_entity")
            or self.overrides.get("power_up_export_baseline_entity_override")
            or self.registry.find_sibling(
                export_stem, "sensor", ["_export_octoplus_power_up_baseline"]))
        self.ent_rates = [e for e in [
            a.get("import_rates_previous") or self.registry.find_sibling(
                import_stem, "event", ["_previous_day_rates"]),
            a.get("import_rates_today") or self.registry.find_sibling(
                import_stem, "event", ["_current_day_rates"]),
            a.get("import_rates_tomorrow") or self.registry.find_sibling(
                import_stem, "event", ["_next_day_rates"]),
        ] if e]
        self.ent_export_rates = [e for e in [
            a.get("export_rates_today") or self.registry.find_sibling(
                export_stem, "event", ["_export_current_day_rates", "_current_day_rates"]),
            a.get("export_rates_tomorrow") or self.registry.find_sibling(
                export_stem, "event", ["_export_next_day_rates", "_next_day_rates"]),
        ] if e]

        # Solcast detailed curves
        self.ent_solcast = [e for e in [
            a.get("solcast_detail_today",
                  "sensor.solcast_pv_forecast_forecast_today"),
            a.get("solcast_detail_tomorrow",
                  "sensor.solcast_pv_forecast_forecast_tomorrow")] if e]

        self.ent_load_power = (a.get("load_power_entity")
                               or self.overrides.get("load_power_entity_override")
                               or self.registry.find_load_entity())
        self.decision_log = self._load_json("decision_log.json", [])
        # {code: end_iso} for every Saving Session code GridLock has ever
        # submitted a join for — the entity's own joined_events attribute
        # is NOT a reliable enough guard on its own (see
        # check_and_join_sessions' own comment), so this is GridLock's own
        # persisted memory, checked first.
        self.joined_session_codes = self._load_json("saving_session_state.json", {})

        self._last_actual_energy_cost = 0.0
        self.savings_day = None
        self.baseline_soc = None
        self.baseline_cost_today = 0.0
        self.savings_history = self._load_json("savings_history.json", {})
        self.plan_accuracy_day = None
        self.day_start_forecast = 0.0
        self.solar_deficit_day = None
        self._load_savings_state()

        self.circuit_day = None
        self.circuit_today_kwh = {}
        self.circuit_history = self._load_json("circuit_history.json", {})
        self._load_circuit_state()

        self.ent_pv_power_entities = a.get("pv_power_entities") or self.registry.find_pv_power()
        # PV energy today (kWh counter): measures generation properly in weak
        # light, where the live power reading often shows 0. Used for the
        # half-hours sent to Autho Solar and Solcast's learned correction;
        # the power reading stands in only when there's no counter.
        self.ent_pv_energy = (a.get("pv_energy_entity")
                              or self.overrides.get("pv_energy_entity_override")
                              or self.registry.find_pv_energy())
        self._pv_counter_last = None
        self.ent_grid_power = (a.get("grid_power_entity")
                               or self.overrides.get("grid_power_entity_override")
                               or self.registry.find_power("grid"))
        self.ent_battery_power = (a.get("battery_power_entity")
                                  or self.overrides.get("battery_power_entity_override")
                                  or self.registry.find_sibling(
            self.registry.mpan_stem(self.ent_soc, "_state_of_charge"), "sensor", ["_power"])
                                  or self.registry.find_power("battery"))
        self.ent_pv_generating = self.registry.find_binary("pv_generating")
        self.ent_importing = self.registry.find_binary("importing_from_grid")
        self.ent_exporting = self.registry.find_binary("exporting_to_grid")
        self.ent_battery_charging = self.registry.find_binary("battery_charging")
        self.ent_battery_discharging = self.registry.find_binary("battery_discharging")
        self.ent_ev_power = (a.get("ev_power_entity")
                             or self.overrides.get("ev_power_entity_override")
                             or self.registry.find(prefix="sensor.", contains="hypervolt_ev_power")
                             or self.registry.find_hypervolt_ev_power())
        self.ent_inverter_temp = (a.get("inverter_temp_entity")
                                  or self.overrides.get("inverter_temp_entity_override")
                                  or self.registry.find_temp("pcs", exclude=["cell", "battery"])
                                  or self.registry.find_temp("inverter", exclude=["cell", "battery"]))
        self.ent_battery_temp = (a.get("battery_temp_entity")
                                 or self.overrides.get("battery_temp_entity_override")
                                 or self.registry.find_temp("cell"))
        self.ent_battery_soh = (a.get("battery_soh_entity")
                                or self.overrides.get("battery_soh_entity_override")
                                or self.registry.find_soh())
        self.ent_discharge_cutoff = (a.get("discharge_cutoff_entity")
                                     or self.overrides.get("discharge_cutoff_entity_override")
                                     or self.registry.find_discharge_cutoff())

        # Parameters
        auto_capacity = self.registry.find_capacity_kwh()
        self.battery_kwh = float(a.get("battery_capacity_kwh") or auto_capacity or 10.0)
        self.daily_house_kwh = float(a.get("typical_daily_house_kwh", 12.0))
        self.load_weights = a.get("load_hourly_weights")  # optional list[24]
        self.efficiency = float(a.get("inverter_efficiency", 0.90))

        # ent_mode_override is GridLock's own helper (auto-created below,
        # same pattern as input_boolean.gridlock_enable) — lets the web
        # UI's mode segmented control switch strategy live, without an
        # AppDaemon restart, by re-resolving it every tick rather than
        # only once here at startup. "auto" (its default) defers entirely
        # to apps.yaml's battery_risk_profile, so an install that never
        # touches the web UI's control behaves exactly as before.
        self.ent_mode_override = "input_select.gridlock_mode_override"
        self._resolve_mode()
        self.floor_soc = float(a.get("floor_soc", 20.0))
        self.charge_kw = float(a.get("charge_rate_kw", 10.0))
        self.discharge_kw = float(a.get("discharge_rate_kw", 10.0))

        # Hardware-declared max, read straight off the number.* entity's
        # own min/max/step attributes — a misconfigured apps.yaml rate
        # can't be commanded above what the inverter itself says it
        # actually supports.
        for label, ent in (("charge_rate_kw", self.ent_charge_limit),
                           ("discharge_rate_kw", self.ent_disch_limit)):
            hw_max = self.registry.hardware_max_kw(ent)
            configured = self.charge_kw if label == "charge_rate_kw" else self.discharge_kw
            if hw_max and configured > hw_max:
                self.log(f"{label} ({configured}) exceeds {ent}'s own declared max "
                         f"({hw_max}) — clamping to it.", level="WARNING")
                if label == "charge_rate_kw":
                    self.charge_kw = hw_max
                else:
                    self.discharge_kw = hw_max

        self.ev_concurrent_charge_kw = float(a.get("ev_concurrent_charge_kw", 5.0))
        # EV Charge Assist: every Tesla Fleet vehicle discovered, keyed by
        # its device slug — see core/ev_charge_assist.py's own docstring
        # for why this exists (the supplier's own smart charging is
        # linked to the shared charger, not either specific car, and
        # can't read a Tesla's real battery % over its own protocol).
        # last_commanded per vehicle avoids re-sending the same switch
        # command every 5-minute tick, matching the DHW control pattern
        # (_apply_thermal_control) elsewhere in this file.
        self.ev_vehicle_stems = self.registry.find_tesla_vehicle_stems()
        self.ev_vehicle_last_commanded = {stem: None for stem in self.ev_vehicle_stems}
        # Per car: learned battery size / charge rate (core/ev_model.py),
        # and charging sessions for cost per charge and per mile.
        self._ev_learning = self._load_json("ev_learning.json", {}) or {}
        self._ev_sessions = self._load_json("ev_sessions.json", {}) or {}
        self._ev_session_tick = None
        self.cheap_rate = float(a.get("cheap_rate_threshold", 0.10))
        self.min_export_pct = float(a.get("min_export_pct", 5.0))
        # Superseded by the LP optimiser, which paces battery use
        # optimally across the whole horizon on its own (see
        # core/optimizer.py) — kept parseable so an existing apps.yaml
        # doesn't error, but it no longer changes behaviour.
        self.conserve_battery = bool(a.get("conserve_battery_for_peak", False))
        if "conserve_battery_for_peak" in a:
            self.log("conserve_battery_for_peak is no longer used — the LP optimiser "
                     "always paces battery use optimally across the whole horizon, "
                     "which supersedes this toggle.", level="INFO")
        self.export_rate_kw = float(a.get("export_rate_kw", self.discharge_kw))
        self.default_import = float(a.get("default_import_rate", 0.2839))
        self.default_export = float(a.get("default_export_rate", 0.15))
        self.export_margin = float(a.get("export_margin", 0.02))
        # Octopus's own published rate (800 points = £1) -- not
        # guaranteed to stay fixed, and redeeming via Shoptopus instead
        # of account credit is worth more, so configurable rather than
        # hardcoded. Used to decide whether a Saving/Power Down
        # session's reward is actually worth force-exporting the
        # battery for (see _tick_inner) -- joining a session is always
        # free (no downside, so every one gets joined unconditionally),
        # but forcing an export is real battery throughput, priced the
        # same as any other export-side cycling.
        self.octopoint_value_gbp = float(a.get("octopoint_value_gbp", 1 / 800))
        self.target_daily_net_cost = (float(a["target_daily_net_cost"])
                                      if a.get("target_daily_net_cost") is not None else None)

        self.cfg = SiteConfig(
            site_id=self._site_slug, battery_kwh=self.battery_kwh,
            daily_house_kwh=self.daily_house_kwh, load_hourly_weights=self.load_weights,
            efficiency=self.efficiency, floor_soc=self.floor_soc, charge_kw=self.charge_kw,
            discharge_kw=self.discharge_kw, export_rate_kw=self.export_rate_kw,
            ev_concurrent_charge_kw=self.ev_concurrent_charge_kw, cheap_rate=self.cheap_rate,
            min_export_pct=self.min_export_pct, conserve_battery=self.conserve_battery,
            default_import=self.default_import, default_export=self.default_export,
            export_margin=self.export_margin, mode=self.mode, degradation=self.degradation,
            export_degradation=self.export_degradation,
            target_daily_net_cost=self.target_daily_net_cost,
            storm_target_soc=float(a.get("storm_watch_target_soc", 100.0)),
            reserve_margin_pct=float(a.get("reserve_margin_pct", 0.15)),
            horizon_slots=HORIZON_SLOTS, slot_min=SLOT_MIN)

        # Mode strings (Sigenergy EMS) + the adapter that actually talks
        # to the inverter (dedup/write logic lives in core/dedup.py,
        # wrapped by SigenergyAdapter).
        self.mode_charge = a.get("mode_charge", SigenergyAdapter.MODE_CHARGE)
        self.mode_discharge = a.get("mode_discharge", SigenergyAdapter.MODE_DISCHARGE)
        self.mode_eco = a.get("mode_eco", SigenergyAdapter.MODE_ECO)
        self.inverter_adapter = SigenergyAdapter(
            self.ent_mode, self.ent_disch_limit, self.ent_charge_limit,
            self.ent_discharge_cutoff, mode_charge=self.mode_charge,
            mode_discharge=self.mode_discharge, mode_eco=self.mode_eco)

        self.tariff_provider = KrakenTariffProvider(
            self, self.ent_rates, self.ent_export_rates, self.ent_dispatch)
        self.forecast_provider = SolcastForecastProvider(
            self, self.ent_solcast, self._state_path("solar_accuracy.json"))
        self.load_provider = LearnedLoadForecastProvider(
            self, self._state_path("load_profile.json"),
            load_power_entity=self.ent_load_power, ev_entity=self.ent_ev,
            ev_power_entity=self.ent_ev_power, daily_house_kwh=self.daily_house_kwh,
            load_hourly_weights=self.load_weights)

        # Storm Watch — accepts a single entity, or a list of
        # {entity, severity: [...]} dicts for per-source severity filters
        default_sev = a.get("storm_watch_severity", ["Extreme"])
        raw = a.get("storm_watch_entity") or self.overrides.get("storm_watch_entity_override")
        self.storm_sources = []
        for item in (raw if isinstance(raw, list) else [raw] if raw else []):
            if isinstance(item, dict):
                self.storm_sources.append(
                    (item.get("entity"), item.get("severity", default_sev)))
            else:
                self.storm_sources.append((item, default_sev))
        self.storm_target_soc = self.cfg.storm_target_soc
        # Only used when the current storm trigger carries no estimated
        # restoration time of its own (a weather alert, or the manual
        # override) — an SSEN fault's own estimatedRestorationTimeUtc is
        # always preferred when one's available (see
        # _estimated_outage_hours), since it's real data rather than a guess.
        self.storm_fallback_hours = float(a.get("storm_fallback_hours", 10.0))

        # Rota Watch (core/rota.py): UK rolling power cuts. Triggered by the
        # Readiness package's national signals reading "fail" (a "warn" is
        # only a supply warning and does nothing), or the manual switch.
        self.rota_sources = core_rota.clean_triggers(a.get("rota_watch_entity"))
        self.rota_manual_entity = a.get("rota_watch_manual_entity", core_rota.MANUAL_ENTITY)
        self.rota_next_block_entity = a.get("rota_next_block_entity", core_rota.NEXT_BLOCK_ENTITY)
        self.rota_block_letter_entity = a.get("rota_block_letter_entity", core_rota.BLOCK_LETTER_ENTITY)
        self.rota_block_letter = a.get("rota_block")
        self.rota_block_hours = float(a.get("rota_block_hours", core_rota.DEFAULT_BLOCK_HOURS))
        self.rota_target_soc = float(a.get("rota_target_soc", 100.0))
        self.rota_preheat = bool(a.get("rota_preheat", True))
        self.rota_preheat_boost_c = float(a.get("rota_preheat_boost_c", 0.5))

        # Main fuse (Amps) load management — a pure live safety override,
        # not part of the LP optimiser at all: the optimizer has no
        # visibility into the EV/hot tub/heat pump loads that could
        # combine with battery charging to exceed the site's own main
        # fuse rating, so this reacts to the live combined site-import
        # reading instead (self.ent_grid_power — the CT clamp at the grid
        # connection point on a standard hybrid-inverter install, already
        # net of everything: house, EV, battery, etc). Defaults ON at
        # 100A — this add-on is specifically built for UK Octopus/
        # Sigenergy households, and single-phase UK domestic supplies are
        # standardised at 100A (the exception being 3-phase properties,
        # which should set their own real per-phase rating, or
        # main_fuse_amps: false to disable entirely).
        main_fuse_amps = a.get("main_fuse_amps", 100.0)
        self.load_mgmt_enabled = bool(main_fuse_amps)
        if self.load_mgmt_enabled:
            self.mains_voltage = float(a.get("mains_voltage", 240.0))
            self.main_fuse_amps = float(main_fuse_amps)
            max_import_kw = self.main_fuse_amps * self.mains_voltage / 1000.0
            self.load_mgmt_warn_kw = max_import_kw * float(a.get("load_mgmt_warn_pct", 0.80))
            self.load_mgmt_critical_kw = max_import_kw * float(a.get("load_mgmt_critical_pct", 0.90))
        self._prev_load_mgmt_state = None  # None / "warn" / "critical"

        # GridWarm — the heat pump thermal model + off-peak plan (see
        # core/thermal.py's docstring for the model itself). Prediction
        # is always advisory only; a zone only ever gets written to if
        # it explicitly sets control_entity (see _control_thermal_zone).
        # A named sub-block with its own "active" flag, not a bare
        # top-level list key — a stray indentation mistake under a bare
        # key silently produces an empty/wrong config with no error
        # (confirmed the hard way on a real install), whereas a wrong
        # "active" value at least fails loudly/visibly rather than just
        # doing nothing. Each zone entry is fully independent (a room,
        # or a hot water tank) — no brand-naming heuristic makes sense
        # for a specific named thermostat/heat-pump-controller, so these
        # are taken as direct config rather than auto-discovered.
        # Defaults to active whenever the block/zones exist, so just
        # listing zones is enough — "active: false" is purely an
        # explicit pause switch that doesn't require deleting the whole
        # block.
        gridwarm_cfg = a.get("gridwarm") or {}
        self.thermal_zones = ([self._build_thermal_zone(z) for z in gridwarm_cfg.get("zones", [])]
                              if gridwarm_cfg.get("active", True) else [])
        self._thermal_forecast_warned = {}   # weather entity -> when it last failed
        self._thermal_weather_ok = None      # the weather entity that last served a forecast
        self._thermal_control_state = {}
        # The dashboard-configured space heating zone (gridwarm_settings.json,
        # see core/space_heating.py) -- built lazily on the first tick and
        # rebuilt whenever the file changes, so a dashboard edit takes
        # effect on the next tick with no restart. (mtime, zone, settings).
        self._ui_zone_cache = (None, None, None)
        # control_entity -> zone name, for the "something else flipped my
        # switch" listener (the unit's own timer, a person in the UI).
        self._control_listeners = {}
        # The last solved battery plan (slots + cost trace), for pricing
        # heating electricity the way the battery actually makes it cost
        # (core/effective_price.py). None until the first solve.
        self._last_plan = None
        # heat_loss_degrees learning -- refines the config's own starting
        # figure against real cooling periods (heating off) over time,
        # same EMA-blend pattern as the load forecast's learned profile.
        # Restored from disk and re-applied to each zone's params
        # immediately, so a restart doesn't silently reset progress back
        # to the config default until the next learning tick happens to
        # fire.
        self.thermal_learning_state = self._load_json("thermal_learning_state.json", {})
        for zone in self.thermal_zones:
            self._apply_learned_thermal(zone)
        for zone in self.thermal_zones:
            if not zone["control_entity"]:
                continue
            self._watch_control_entity(zone)
            pause_helper = self._thermal_pause_helper(zone["name"])
            if not self.entity_exists(pause_helper):
                self.log(f"Create {pause_helper} as a real HA helper (Settings > Devices > "
                         f"Helpers) to be able to pause GridWarm's control of '{zone['name']}' "
                         "from the UI. Falling back to virtual entity (defaults on); the "
                         "toggle won't be controllable until you do.", level="WARNING")
                self.set_state(pause_helper, state="on")

        # GridWarm heat pump diagnostics — off unless configured. Two ways
        # to select entities: an explicit "entities:" list, or a simpler
        # "entity_prefix:" (e.g. "loft_heatpump_controller") that pulls in
        # every entity across every domain containing that substring —
        # most controller integrations (ESPHome, Modbus bridges, etc.)
        # give every entity on a device the same name prefix, so this
        # covers "give me everything for this device" without hand-typing
        # each entity_id (and re-editing apps.yaml every time the
        # controller's firmware exposes a new one). Both forms combine if
        # both are set. Re-resolved on every poll (not just at startup)
        # so a newly-appeared entity on the device shows up on its own.
        #
        # Two independent tracking mechanisms once resolved: a live
        # call_service event listener (catches an external command the
        # instant it happens, with full fidelity — domain, service, the
        # actual value set — since reconstructing that after the fact
        # from plain history loses exactly that detail), and a periodic
        # history pull for the plain state-change timeline (self-
        # reported values, not commands).
        diag_cfg = gridwarm_cfg.get("diagnostics", {}) or {}
        self.gridwarm_diagnostic_static_entities = list(dict.fromkeys(diag_cfg.get("entities", []) or []))
        self.gridwarm_diagnostic_prefix = diag_cfg.get("entity_prefix")
        self.heatpump_events = self._load_json("heatpump_events.json", [])
        self._refresh_diagnostic_entities()
        if self.gridwarm_diagnostic_static_entities or self.gridwarm_diagnostic_prefix:
            self.log(f"GridWarm diagnostics: watching {len(self.gridwarm_diagnostic_entities)} "
                     f"entities: {self.gridwarm_diagnostic_entities}")
            self.listen_event(self._on_heatpump_service_call, "call_service")

        self.notify_service = a.get("notify_service")
        self._prev_storm_active = False
        self._prev_rota_active = False
        self._rota_seen_off = set()
        self._rota_notified = set()
        self._prev_ev_protection = False
        self._prev_off_grid = False
        self._prev_storm_reserve_sufficient = False
        self._prev_session_not_worth_it = False

        # Failsafe / deadman switch — HA-link and Solcast-link liveness,
        # tracked every tick; see core/failsafe.py for the >15-minute
        # continuously-unavailable threshold this checks against.
        self._ha_last_live = None
        self._solcast_last_live = None

        # SSEN Power Track — engine polls the open API directly
        self.ssen_postcode = str(
            a.get("ssen_postcode") or self.overrides.get("ssen_postcode_override") or ""
        ).upper().strip()
        self.ssen_url = a.get(
            "ssen_api_url",
            "https://external.distribution.prd.ssen.co.uk"
            "/opendataportal-prd/v4/api/getallfaults")
        self.ssen_state = {"local": 0, "planned": 0, "severe": False, "faults": []}
        # Axle grid events: opt-in, polled only once an API key is saved on
        # the dashboard. Persisted so a restart mid-event still follows it.
        self._axle_events = core_axle.parse_events(self._load_json("axle_events.json", []))
        self._axle_rate = core_axle.DEFAULT_RATE_GBP
        self._axle_error = None
        self._axle_last_poll = None
        # Autho Solar: second solar forecast, compared with Solcast (and
        # optionally planned with). Off until a key is saved on the Solar tab.
        self._autho_state = core_autho.clean_state(self._load_json("autho_solar_state.json", {}))
        # Flexible loads (dashboard Flex loads tab): plugs run in the cheapest half-hours.
        self._flex_state = core_flex.clean_state(self._load_json("flex_loads_state.json", {}))
        # Heat pump COP from its own kWh counters, day by day (core/cop_report.py).
        self._cop_ledger = core_cop.clean_ledger(self._load_json("cop_ledger.json", {}))
        self._cop_tick_at = None
        self._cop_calibrated_day = None
        # Hot water draws (showers, baths) from the tank sensor (core/hot_water_draws.py).
        self._hw_draws = self._load_hw_draws()
        self._flex_settings_cache = (None, {"loads": [], "resume": {}})
        self._flex_listeners = {}
        self._flex_last_run = None
        self._flex_view = {}
        self._autho_cfg = core_autho.clean_settings(self._load_dashboard_json("autho_solar_settings.json", {}))
        self._autho_forecast = {}
        self._autho_issued = self._autho_fetched = self._autho_error = None
        self._autho_site = None
        self._autho_sites = []
        self._autho_last_sample = None

        self.compare_tariffs = a.get("compare_tariffs", [])

        # Octopus Agile comparison — engine polls the open API directly
        # (public, no auth needed), same "poll periodically, cache the
        # result" pattern as SSEN Power Track above. Falls back to your
        # own account's real tariff code (see _detect_dno_region) when
        # not set explicitly — Agile rates are region-specific (14 DNO
        # regions, letters A-P) and this add-on is shared across installs,
        # so an unconfigured, undetectable region still stays off rather
        # than silently defaulting to one, which would be actively wrong
        # for anyone outside it, not a harmless guess.
        self.agile_region = a.get("agile_region") or self._detect_dno_region()
        self.agile_rates = {}
        self.agile_standing_gbp = 0.0

        # EDF GoElectric — same DNO region letter as Agile above (it's
        # geographic, not supplier-specific), fetched live from EDF's own
        # public Kraken API rather than typed into compare_tariffs as a
        # static guess (see poll_edf_goelec_rates). Keyed by term length
        # (e.g. "18m") since more than one can be live with genuinely
        # different real rates at once.
        self.edf_goelec_products = {}
        # Live Octopus tariffs for the comparison: {display name: {windows, standing_gbp, code}}
        self.octopus_compare_products = {}
        # A real switch to EDF moves export to EDF's own rate too, not
        # Octopus Agile Outgoing's — unlike the Agile import-only
        # comparison above (same Octopus account, export untouched),
        # EDF is a different supplier entirely, so keeping s["exp"] (your
        # current live export) here would silently assume you keep
        # today's export deal after switching suppliers, which you can't.
        # No public EDF export-rate product found via the Kraken API
        # (checked) — real confirmed figure, override in apps.yaml if
        # yours differs.
        self.edf_export_rate = float(a.get("edf_export_rate", 0.13))

        # EV Agile smart-charging — off unless ev_daily_charge_hours ends
        # up set, from either source below. Only relevant once actually
        # ON Agile import: Octopus's own Intelligent dispatch (IOG)
        # already schedules EV charging for you; Agile has no
        # equivalent, so without this the car would just charge whenever
        # plugged in at whatever the live rate happens to be. GridLock
        # finds the cheapest contiguous window of this length in the
        # real published Agile rates itself and writes it straight onto
        # the Hypervolt's own schedule (session 1 — confirmed unused)
        # rather than depending on Octopus's "Target Rate" sensors,
        # which the integration removed entirely in late 2025 (the
        # mechanism Hypervolt's own "Set Schedule" service was built
        # around, now broken for current installs).
        #
        # apps.yaml is only the fallback default here — the dashboard's
        # own EV Charging card (ev_schedule_settings.json, no apps.yaml
        # edit or add-on restart needed) wins if present, same
        # config-vs-dashboard precedence as component warranties
        # (_all_warranties/_ev_schedule_settings re-read this fresh on
        # every poll, not just once at startup).
        self.ev_charge_hours_cfg = float(a.get("ev_daily_charge_hours", 0) or 0)
        self.ev_high_price_notify_p_cfg = float(a.get("ev_high_price_notify_p", 15.0))
        self.ent_ev_schedule_start = a.get(
            "ev_schedule_start_entity", "time.hypervolt_schedule_session_1_start_time")
        self.ent_ev_schedule_end = a.get(
            "ev_schedule_end_entity", "time.hypervolt_schedule_session_1_end_time")
        self.ent_ev_schedule_days = a.get(
            "ev_schedule_days_entity", "text.hypervolt_schedule_session_1_days_of_week")
        self.ent_ev_schedule_apply = a.get(
            "ev_schedule_apply_entity", "button.hypervolt_apply_schedule")
        self._ev_scheduled_window = None

        # Component warranty tracking — off unless configured. Each entry
        # in warranties: is independent; most (Energy Controller, Sigen
        # Gateway, a heat pump, ...) are a plain calendar countdown, but
        # Sigenergy's own SigenStor *battery* warranty (confirmed from
        # published EU documentation, not a UK-specific source — see
        # DOCS.md) is throughput-based, not a cycle count: covered for
        # warranty_years years OR until throughput_cap_mwh total energy
        # throughput is reached, whichever comes first -- set
        # throughput_cap_mwh on an entry to opt it into that tracking.
        # No native lifetime/"total"-class battery charge or discharge
        # sensor exists on this integration (confirmed against a real
        # entity dump — PV production and total load consumption both
        # have one, battery charge/discharge only has the daily-
        # resetting kind), so GridLock builds its own running lifetime
        # total the same way every other daily-to-lifetime rollover in
        # this app already works — see _update_warranty_tracking.
        self.warranties_cfg = a.get("warranties") or []
        # Only one physical battery/meter in practice, so any single
        # entry's override (if more than one sets throughput_cap_mwh,
        # which would be unusual) is enough — the first one found wins.
        throughput_entry = next((w for w in self.warranties_cfg if "throughput_cap_mwh" in w), {})
        self.ent_daily_battery_charge = (throughput_entry.get("daily_charge_entity")
                                         or self.registry.find(domain="sensor",
                                                                contains="daily_battery_charge_energy"))
        self.ent_daily_battery_discharge = (throughput_entry.get("daily_discharge_entity")
                                            or self.registry.find(domain="sensor",
                                                                   contains="daily_battery_discharge_energy"))
        self.warranty_state = self._load_json("warranty_state.json", {})
        self._warranty_date_warned = set()
        for w in self.warranties_cfg:
            if "throughput_cap_mwh" in w and not (self.ent_daily_battery_charge
                                                   and self.ent_daily_battery_discharge):
                self.log(f"warranties entry {w.get('name', '?')!r} has throughput_cap_mwh set "
                         "but the daily battery charge/discharge sensors couldn't be discovered "
                         "— set daily_charge_entity/daily_discharge_entity explicitly on it.",
                         level="WARNING")

        self.ent_daily_import_cost = a.get("daily_import_cost_entity") or self.registry.find_sibling(
            import_stem, "sensor", ["_current_accumulative_cost"])
        self.ent_daily_export_value = (a.get("daily_export_value_entity")
                                       or self.overrides.get("daily_export_value_entity_override")
                                       or self.registry.find_sibling(
            export_stem, "sensor", ["_current_accumulative_cost"]))
        self.ent_daily_standing_charge = a.get("daily_standing_charge_entity") or self.registry.find_sibling(
            import_stem, "sensor", ["_current_standing_charge"])
        # The inverter's own grid import/export kWh counters. Import is
        # counted from these, not from a power reading every 5 minutes:
        # sampling a car, a battery and a heat pump that way ran 15-20%
        # above the meter.
        self.ent_grid_import_energy = (a.get("grid_import_energy_entity")
                                       or self.overrides.get("grid_import_energy_entity_override")
                                       or self.registry.find(domain="sensor", suffix="_daily_grid_import_energy",
                                                             brand_only=True))
        self.ent_grid_export_energy = (a.get("grid_export_energy_entity")
                                       or self.overrides.get("grid_export_energy_entity_override")
                                       or self.registry.find(domain="sensor", suffix="_daily_grid_export_energy",
                                                             brand_only=True))
        self._grid_counter_last = {"import": None, "export": None}
        # The supplier's own figures for yesterday: smart meter half-hours at
        # its own rates (smart-charge slots included), i.e. the bill a day at
        # a time. The Octopus integration's running cost-today sensor
        # (ent_daily_import_cost) has no EDF equivalent.
        self.ent_meter_cost_yesterday = (a.get("meter_cost_yesterday_entity") or self.registry.find_sibling(
            import_stem, "sensor", ["_previous_accumulative_cost"]))
        self.ent_meter_kwh_yesterday = (a.get("meter_kwh_yesterday_entity") or self.registry.find_sibling(
            import_stem, "sensor", ["_previous_accumulative_consumption"]))
        self.ent_account_balance = (a.get("account_balance_entity") or self.registry.find(
            prefix=_kraken_prefixes("sensor", ""), suffix="_account_balance"))
        self.ent_next_payment = (a.get("next_payment_entity") or self.registry.find(
            prefix=_kraken_prefixes("sensor", ""), suffix="_next_payment_amount"))
        self.supplier_bills = self._load_json("supplier_bills.json", {})

        self.cost_tracking_day = None
        self.tracked_import_cost_today = 0.0
        self.tracked_export_value_today = 0.0
        self.tracked_import_kwh_today = 0.0
        self.tracked_offpeak_kwh_today = 0.0
        self.tracked_onpeak_kwh_today = 0.0
        self.tracked_offpeak_cost_today = 0.0
        self.tracked_onpeak_cost_today = 0.0
        # Real per-half-hour-of-day import/export kWh, today only —
        # rolled into savings_history as a daily tariff backtest (see
        # _compute_tariff_backtest) once the day ends. Kept separate from
        # the aggregate offpeak/onpeak split above since a backtest needs
        # to re-classify each slot against OTHER tariffs' own off-peak
        # windows too, not just this account's real one.
        self._backtest_import_kwh = [0.0] * 48
        self._backtest_export_kwh = [0.0] * 48
        self._load_cost_tracking_state()

        self.plan = []
        self.plan_built_at = None

        if not self.entity_exists("input_boolean.gridlock_enable"):
            self.log("Create input_boolean.gridlock_enable as a real HA helper "
                     "(Settings > Devices > Helpers). Falling back to virtual "
                     "entity; the UI toggle will NOT work until you do.",
                     level="WARNING")
            self.set_state("input_boolean.gridlock_enable", state="on")
        if not self.entity_exists(self.ent_mode_override):
            self.set_state(self.ent_mode_override, state="auto",
                           attributes={"friendly_name": "GridLock Mode Override",
                                       "options": ["auto", "eco", "balanced", "max_profit"]})
        # GridWarm's own master safety switch — a global gate above every
        # per-zone control_entity/pause helper, not a replacement for
        # them. Defaults to read_only regardless of what's configured in
        # apps.yaml, so active control never starts just because a zone
        # happens to have control_entity set — it has to be switched to
        # active here too, explicitly, from the UI.
        self.ent_gridwarm_mode = "input_select.gridlock_gridwarm_mode"
        if not self.entity_exists(self.ent_gridwarm_mode):
            self.set_state(self.ent_gridwarm_mode, state="read_only",
                           attributes={"friendly_name": "GridLock GridWarm Control Mode",
                                       "options": ["read_only", "active"]})

        # Triggers
        if self.ent_ev:
            self.listen_state(self.on_trigger, self.ent_ev)
        else:
            self.log("Could not discover a Hypervolt charging switch — set "
                      "ev_charging explicitly in apps.yaml if you have "
                      "an EV charger to protect.", level="WARNING")
        if self.ent_dispatch:
            self.listen_state(self.on_trigger, self.ent_dispatch)
        else:
            self.log("Could not discover an octopus_dispatch entity — set it "
                      "explicitly in apps.yaml if you use Intelligent "
                      "Octopus Go.", level="WARNING")
        self.listen_state(self.on_trigger, "input_boolean.gridlock_enable")
        # Real-time bypass guardrail: if the inverter's own mode entity
        # changes for any reason outside our own tick (manual override,
        # a fault reverting it to Unknown/bypass mid on-peak slot), re-plan
        # immediately instead of waiting up to 5 minutes for the next
        # scheduled tick — apply()'s existing write-dedup then re-asserts
        # the correct mode straight away if it's actually wrong.
        if self.entity_exists(self.ent_mode):
            self.listen_state(self._on_mode_entity, self.ent_mode)
        # Web UI's segmented mode control — re-plan immediately on change
        # rather than waiting for the next scheduled tick, so clicking
        # ECO/BALANCED/MAX PROFIT feels instant.
        self.listen_state(self.on_trigger, self.ent_mode_override)
        if self.entity_exists("input_boolean.gridlock_storm_watch"):
            self.listen_state(self.on_trigger, "input_boolean.gridlock_storm_watch")
        for ent, _ in self.storm_sources:
            if ent and self.entity_exists(ent):
                self.listen_state(self.on_trigger, ent)
            elif ent:
                self.log(f"Storm Watch entity '{ent}' not found", level="WARNING")
        for ent in [e for e, _ in self.rota_sources] + [self.rota_manual_entity, self.rota_next_block_entity]:
            if ent and self.entity_exists(ent):
                self.listen_state(self.on_trigger, ent)
            elif ent:
                self.log(f"Rota Watch entity '{ent}' not found", level="WARNING")
        if self.ent_saving_events and self.entity_exists(self.ent_saving_events):
            self.listen_state(self.on_saving_event, self.ent_saving_events)
            self.check_and_join_sessions()
        elif self.ent_saving_events:
            self.log(f"Saving Sessions entity '{self.ent_saving_events}' "
                     "not found", level="WARNING")

        if self.ssen_postcode:
            self.run_every(self.poll_ssen, "now+3", 300)

        if self.agile_region:
            self.run_every(self.poll_agile_rates, "now+5", 3600)
            self.run_every(self.poll_edf_goelec_rates, "now+8", 3600)
            self.run_every(self.poll_octopus_compare_rates, "now+30", 3600)

        if self.ent_edf_flextras_registered:
            self.run_every(self._auto_enroll_edf_flextras, "now+12", 3600)

        if self.gridwarm_diagnostic_static_entities or self.gridwarm_diagnostic_prefix:
            self.run_every(self.poll_heatpump_diagnostics, "now+20", 1800)

        self.run_every(self.poll_carbon_intensity, "now+2", 1800)
        # Every 10 min, as Axle's own HA sensor does; a no-op without a key.
        self.run_every(self.poll_axle, "now+15", 600)
        # The evening summary to the phone, at the dashboard's chosen time.
        self.run_every(self._evening_summary_check, "now+45", 60)
        # Cold Watch: freeze and cold-house alerts, opt-in (apps.yaml cold_watch:).
        self._cold_watch_setup(a.get("cold_watch"))
        self._axle_mtime_seen = None
        # Once, before the first Autho Solar poll sends them: half-hours rebuilt
        # from the PV energy counter's history (a no-op once done).
        self.run_in(self._pv_counter_backfill, 10)
        # Once: the COP ledger rebuilt from the heat pump counters' history.
        self.run_in(self._cop_backfill, 40)
        # Months before the ledger, and the cars' miles and charging by month,
        # from HA's long-term statistics: at start, then every 6 hours.
        self.run_every(self._import_month_history, "now+150", 6 * 3600)
        self.run_every(self._refresh_supplier_bills, "now+90", 6 * 3600)
        # Autho Solar forecast + sending readings: every 15 min, no-op without a key.
        self.run_every(self.poll_autho_solar, "now+20", 900)
        self._autho_mtime_seen = None
        # Explicit offsets, not "now": this AppDaemon fires a "now" start one
        # full interval later, which left the first plan 5 minutes out and
        # the hourly price polls an hour out after every restart. The first
        # plan waits for the price polls above.
        self.run_every(self.tick, "now+45", 300)
        # A setting changed on the dashboard (target, hot water...) re-plans
        # the heat pump within 30 s instead of waiting for the next tick.
        self._dash_mtime_seen = None
        self._dash_targets_seen = None
        self.run_every(self._watch_dashboard_settings, "now+30", 30)

    # ------------------------------------------------------------------
    # COLD WATCH (core/cold_watch.py): alerts only. It reads sensors and
    # sends notifications; it never writes to heating, the heat pump or
    # the battery.
    # ------------------------------------------------------------------
    COLD_STALE_HOURS = 6   # a reading not refreshed this long counts as offline

    def _cold_watch_setup(self, raw):
        self.cold_watch = None
        if not isinstance(raw, dict) or not raw.get("active", True):
            return
        rooms = []
        for r in raw.get("rooms") or [z["internal_temp_entity"] for z in self.thermal_zones
                                       if not z.get("is_tank") and z.get("internal_temp_entity")]:
            ent, name = (r.get("entity"), r.get("name")) if isinstance(r, dict) else (r, None)
            if ent:
                rooms.append((name or self._cold_watch_name(ent), ent))
        prefix = raw.get("heatpump_prefix", self.gridwarm_diagnostic_prefix)
        antifreeze, hp_probe = {}, []
        if prefix:
            for suffix, label in (("status_bit_1_anti_freezing", "frost protection"),
                                  ("status_bit_1_anti_freezing_operation_for_water_tank",
                                   "tank frost protection")):
                ent = f"binary_sensor.{prefix}_{suffix}"
                if self.entity_exists(ent):
                    antifreeze[label] = ent
            amb = f"sensor.{prefix}_outdoor_ambient_temperature"
            hp_probe = [e for e in [amb, *antifreeze.values()] if self.entity_exists(e)]
        outdoor = raw.get("outdoor_entity") or next(
            (z["external_temp_entity"] for z in self.thermal_zones if z.get("external_temp_entity")), None)
        pipe = raw.get("pipe_sensor")
        self.cold_watch = {
            "cfg": core_cold.settings(raw),
            "pipe": pipe, "pipe_name": raw.get("pipe_name") or (self._cold_watch_name(pipe) if pipe else None),
            "rooms": rooms, "outdoor": outdoor, "weather": raw.get("weather_entity"),
            "grid": raw.get("grid_status_entity") or self.ent_grid_connection_status,
            "soc": raw.get("soc_entity") or self.ent_soc,
            "antifreeze": antifreeze, "hp_probe": hp_probe, "notify": raw.get("notify"),
        }
        self._cold_state = self._load_json("cold_watch_state.json", {})
        self.log(f"Cold Watch: pipes {pipe or 'off'}, rooms {[n for n, _ in rooms]}, outdoor {outdoor}, "
                 f"heat pump {list(antifreeze) or 'off'}")
        self.run_every(self._cold_watch_check, "now+60", 60)

    def _cold_watch_name(self, ent):
        name = str(self.get_state(ent, attribute="friendly_name") or ent.split(".", 1)[-1])
        return re.sub(r"\s+Temperature$", "", name, flags=re.I)

    def _cold_watch_temp(self, ent, now):
        """A temperature, or None if unavailable or not refreshed for
        COLD_STALE_HOURS (a dead battery sensor can keep its last value)."""
        if not ent:
            return None
        full = self.get_state(ent, attribute="all")
        if not isinstance(full, dict) or full.get("state") in (None, "unknown", "unavailable"):
            return None
        attrs = full.get("attributes") or {}
        v = (attrs.get("current_temperature") if ent.startswith("climate.")
             else attrs.get("temperature") if ent.startswith("weather.") else full.get("state"))
        try:
            v = float(v)
        except (TypeError, ValueError):
            return None
        ts = full.get("last_reported") or full.get("last_updated")
        try:
            if ts and now - self._iso(ts) > timedelta(hours=self.COLD_STALE_HOURS):
                return None
        except (TypeError, ValueError):
            pass
        return v if math.isfinite(v) else None

    def _cold_watch_outdoor(self, now):
        v = self._cold_watch_temp(self.cold_watch["outdoor"], now)
        if v is None:
            for ent in self._weather_candidates(self.cold_watch["weather"]):
                v = self._cold_watch_temp(ent, now)
                if v is not None:
                    break
        return v

    def _cold_watch_check(self, kwargs):
        try:
            self._cold_watch_inner()
        except Exception as exc:  # noqa: BLE001 - an alert bug must never touch anything else
            self.log(f"Cold Watch check failed: {exc!r}", level="WARNING")

    def _cold_watch_inner(self):
        cw = self.cold_watch
        now = self.get_now()
        def onoff(ent):
            s = self.get_state(ent)
            return None if s in (None, "unknown", "unavailable") else s == "on"
        readings = {
            "pipe_name": cw["pipe_name"] if cw["pipe"] else None,
            "pipe": self._cold_watch_temp(cw["pipe"], now),
            "rooms": {n: self._cold_watch_temp(e, now) for n, e in cw["rooms"]},
            "outdoor": self._cold_watch_outdoor(now),
            "grid_status": self.get_state(cw["grid"]) if cw["grid"] else None,
            "soc": self.get_float_state(cw["soc"], None),
            "antifreeze": {n: onoff(e) for n, e in cw["antifreeze"].items()},
            "hp_online": (any(self.get_state(e) not in (None, "unknown", "unavailable")
                              for e in cw["hp_probe"]) if cw["hp_probe"] else None),
        }
        self._cold_state, events = core_cold.step(self._cold_state, now, readings, cw["cfg"])
        self._cold_watch_frost(now, events)
        for ev in events:
            self._cold_watch_send(ev)
        self._save_json("cold_watch_state.json", self._cold_state)
        self._cold_watch_publish(readings)

    def _cold_watch_frost(self, now, events):
        """Once an evening from frost_warn_time: tonight's forecast low."""
        cw, st = self.cold_watch, self._cold_state
        local = now.astimezone(self._local_tz())
        today = local.date().isoformat()
        if (local.strftime("%H:%M") < cw["cfg"]["frost_warn_time"] or local.hour >= 23
                or st.get("frost_day") == today):
            return
        if st.get("frost_tried") and (now - self._iso(st["frost_tried"])).total_seconds() < 1800:
            return
        st["frost_tried"] = now.isoformat()
        for ent in self._weather_candidates(cw["weather"]):
            try:
                resp = self.call_service("weather/get_forecasts", entity_id=ent,
                                         type="hourly", return_response=True) or {}
            except Exception:  # noqa: BLE001 - try the next weather entity
                continue
            pts = []
            for p in self._forecast_points(resp, ent):
                try:
                    pts.append((self._iso(p["datetime"]).astimezone(self._local_tz()), float(p["temperature"])))
                except (KeyError, TypeError, ValueError):
                    continue
            if not pts:
                continue
            st["frost_day"] = today
            hit = core_cold.frost_warning(pts, local, cw["cfg"])
            self.log(f"Cold Watch: frost check from {ent}: "
                     + (f"low {hit[0]:.1f} C at {hit[1]:%H:%M}" if hit else "no frost warning tonight"))
            if hit:
                title, msg = core_cold.frost_message(*hit, cw["pipe_name"] if cw["pipe"] else None)
                events += [{"kind": "notify", "tag": core_cold.TAGS["frost"], "title": title,
                            "message": msg, "urgent": False},
                           {"kind": "log", "tag": core_cold.TAGS["frost"], "title": title, "message": msg}]
            return

    def _cold_watch_send(self, ev):
        if ev["kind"] == "log":
            self.log(f"Cold Watch: {ev['title']}: {ev['message']}")
            self.call_service("logbook/log", name="GridLock Cold Watch",
                              message=f"{ev['title']}: {ev['message']}")
            return
        service = self.cold_watch["notify"] or self._phone_service()
        if not service:
            if ev["kind"] == "notify":
                self.call_service("persistent_notification/create", title=ev["title"],
                                  message=ev["message"], notification_id=ev["tag"])
            return
        svc = service.replace(".", "/", 1)
        try:
            if ev["kind"] == "clear":
                self.call_service(svc, message="clear_notification", data={"tag": ev["tag"]})
            else:
                data = {"tag": ev["tag"]}
                if ev["urgent"]:
                    data["push"] = {"interruption-level": "time-sensitive"}
                self.call_service(svc, title=ev["title"], message=ev["message"], data=data)
        except Exception as exc:  # noqa: BLE001 - fall back so the alert isn't lost
            self.log(f"Cold Watch notify failed ({exc!r}); persistent notification instead", level="WARNING")
            if ev["kind"] == "notify":
                self.call_service("persistent_notification/create", title=ev["title"],
                                  message=ev["message"], notification_id=ev["tag"])

    def _cold_watch_publish(self, r):
        act = self._cold_state.get("active", {})
        alerts = [k for k in act if not k.endswith("_blind")]
        rates = {n: core_cold.cooling_rate(self._cold_state.get("samples", {}).get(n, []))
                 for n in r["rooms"]}
        self.set_state("sensor.gridlock_cold_watch",
                       state="alert" if alerts else "blind" if act else "ok",
                       attributes={"friendly_name": "GridLock Cold Watch",
                                   "icon": "mdi:snowflake-thermometer",
                                   "alerts": alerts, "blind": [k for k in act if k.endswith("_blind")],
                                   "pipe": r["pipe"], "outdoor": r["outdoor"],
                                   "rooms": {n: {"temp": t if t is not None else "offline",
                                                 "rate_c_per_h": (round(rates[n], 2) if rates[n] is not None
                                                                  else "not known yet")}
                                             for n, t in r["rooms"].items()},
                                   "outage": core_cold.is_outage(r["grid_status"]),
                                   # Words, not booleans: a False nested in attributes
                                   # is dropped on the way into HA (see _never_zero_deep).
                                   "antifreeze": {n: {True: "on", False: "off"}.get(v, "unavailable")
                                                  for n, v in r["antifreeze"].items()},
                                   "heatpump_controller": {True: "online", False: "offline"}.get(
                                       r["hp_online"], "not watched")},
                       replace=True)

    # ------------------------------------------------------------------
    # PERSISTENCE (namespaced per site — see initialize()'s docstring note)
    # ------------------------------------------------------------------
    def _state_path(self, filename):
        d = os.path.dirname(os.path.abspath(__file__))
        return os.path.join(d, f"{self._site_slug}__{filename}")

    def _migrate_legacy_state_files(self):
        """An existing single-site install upgrading past this version has
        its state under the old un-namespaced filenames — copy each across
        once (never delete the original) so upgrading doesn't silently
        reset a learned load profile or savings history."""
        d = os.path.dirname(os.path.abspath(__file__))
        for fname in STATE_FILES:
            namespaced = os.path.join(d, f"{self._site_slug}__{fname}")
            legacy = os.path.join(d, fname)
            if not os.path.exists(namespaced) and os.path.exists(legacy):
                try:
                    shutil.copy(legacy, namespaced)
                except OSError:
                    pass

    def _load_json(self, filename, default):
        try:
            with open(self._state_path(filename)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def _dashboard_path(self, filename):
        """Files the web UI writes (warranty_entries.json,
        ev_schedule_settings.json, gridwarm_settings.json) are NOT
        per-site state and must not go through _state_path's site
        namespacing -- the web UI knows nothing about sites and writes
        the plain filename next to this file. Reading them through
        _state_path looked for "<site>__<file>" and silently never found
        a dashboard edit at all (fixed in 3.45.0)."""
        return os.path.join(os.path.dirname(os.path.abspath(__file__)), filename)

    def _load_dashboard_json(self, filename, default):
        try:
            with open(self._dashboard_path(filename)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return default

    def terminate(self):
        """The COP ledger is saved every 30 min; keep the rest on a restart."""
        if getattr(self, "_cop_ledger", None) is not None:
            self._save_json("cop_ledger.json", self._cop_ledger)

    def _save_json(self, filename, data):
        """Written to a temp file and swapped in, so a power cut mid-write
        leaves the old file rather than an empty one (which _load_json would
        quietly replace with defaults, losing what was learnt)."""
        path = self._state_path(filename)
        try:
            with open(path + ".tmp", "w") as f:
                json.dump(data, f)
            os.replace(path + ".tmp", path)
        except OSError:
            pass

    def _load_addon_overrides(self):
        """Entity overrides from the Supervisor add-on's Configuration
        tab — deliberately NOT namespaced (see initialize()'s note: the
        add-on's Configuration tab is a single fixed HA form, so this
        only ever covers one "primary" site). Empty for the HACS/manual
        install path, which has no such UI."""
        path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                             "addon_overrides.json")
        try:
            with open(path) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    # ------------------------------------------------------------------
    # HELPERS
    # ------------------------------------------------------------------
    def get_float_state(self, entity_id, default=0.0):
        if not entity_id:
            return default
        try:
            v = self.get_state(entity_id)
            if v in (None, "unknown", "unavailable"):
                return default
            f = float(v)
            # float() happily parses the literal strings "nan"/"inf" —
            # a state that's ever exactly that (a broken template
            # sensor, an upstream integration erroring) would otherwise
            # poison every downstream calculation that reads it (found
            # via GridWarm's cost figures coming back "£NaN" — the true
            # source was one of these, not GridWarm's own arithmetic).
            return f if math.isfinite(f) else default
        except (ValueError, TypeError):
            return default

    def _detect_dno_region(self):
        """DNO region letter (A-P) straight from your own account's real
        tariff code, e.g. "E-1R-IOG-SMB-FIX-12M-25-08-29-H" -> "H" — both
        Octopus's and EDF's integrations carry this on the import rate
        sensor (as "tariff" on *_current_rate, "tariff_code" elsewhere;
        EDF's is a literal fork, same convention), derived by your
        supplier from your actual address either way. More authoritative
        than asking you to go find and type in the same letter apps.yaml's
        own comments used to walk you through by hand, and correct even
        if you move house without touching config, or switch supplier."""
        if not self.ent_import_rate:
            return None
        for attr in ("tariff", "tariff_code"):
            code = self.get_state(self.ent_import_rate, attribute=attr)
            m = re.search(r"-([A-P])$", str(code or ""))
            if m:
                return m.group(1)
        return None

    @staticmethod
    def _json_safe(value):
        """Guards a plan_table cell against None/NaN/inf before it ever
        reaches HA's state attributes — a value that goes missing partway
        through serialisation (observed: a stray NaN correlating with a
        shortened, misaligned row reaching the web UI) is worse than a
        wrong-looking but present 0, since a missing element shifts every
        column after it rather than just being wrong in its own cell."""
        if isinstance(value, float) and not math.isfinite(value):
            return 0.0
        if value is None:
            return 0.0
        return value

    @staticmethod
    def _iso(dt_str):
        if isinstance(dt_str, datetime):
            return dt_str
        return datetime.fromisoformat(str(dt_str).replace("Z", "+00:00"))

    def _attr_list(self, entity, attr):
        if not entity or not self.entity_exists(entity):
            return []
        v = self.get_state(entity, attribute=attr)
        return v if isinstance(v, list) else []

    def _resolve_mode(self):
        """Live mode resolution: ent_mode_override (settable from the web
        UI's segmented control) wins whenever it's set to something other
        than "auto"; apps.yaml's battery_risk_profile is the fallback.
        Called once at startup and again on every tick — cheap, and it's
        what lets a GUI click change strategy without restarting
        AppDaemon. Only self.mode/self.degradation/self.cfg are affected;
        the LP itself (core/optimizer.py) has no idea where its mode
        argument came from."""
        a = self.args
        override = (self.get_state(self.ent_mode_override)
                    if self.entity_exists(self.ent_mode_override) else None)
        raw = str(override if override and override != "auto"
                  else a.get("battery_risk_profile", "balanced")).lower()
        try:
            mode = OptMode(raw)
        except ValueError:
            self.log(f"Unknown mode {raw!r} (from "
                     f"{'the web UI override' if override and override != 'auto' else 'battery_risk_profile'})"
                     " — falling back to 'balanced'.", level="WARNING")
            raw = "balanced"
            mode = OptMode.BALANCED
        self.battery_risk_profile = raw
        self.mode = mode
        self.degradation = float(a.get("battery_degradation_cost", RISK_PROFILES[mode]))
        self.export_degradation = float(a.get(
            "export_degradation_cost", EXPORT_DEGRADATION_OVERRIDES.get(mode, self.degradation)))
        if hasattr(self, "cfg"):
            self.cfg = replace(self.cfg, mode=mode, degradation=self.degradation,
                               export_degradation=self.export_degradation)

    def _read_live_kw(self, entities):
        if isinstance(entities, str):
            entities = [entities]
        total, got_any = 0.0, False
        for e in (entities or []):
            v = self.get_float_state(e, None)
            if v is not None:
                unit = str(self.get_state(e, attribute="unit_of_measurement") or "kW").strip().lower()
                v = v / 1000.0 if unit == "w" else v
                total += abs(v)
                got_any = True
        return total if got_any else None

    def _log_decision(self, state, reason):
        """Human-readable history of what GridLock actually did and why —
        only logged on genuine change (not every 5-min tick), with a
        "Still: X" check-in at most once an hour so a long quiet stretch
        doesn't look indistinguishable from the engine having stopped."""
        last = self.decision_log[-1] if self.decision_log else None
        now = self.get_now()
        if last:
            last_reason = (last["reason"][len("Still: "):]
                           if last["reason"].startswith("Still: ") else last["reason"])
            if last["state"] == state and last_reason == reason:
                if now - self._iso(last["ts"]) < timedelta(hours=1):
                    return
                reason = f"Still: {reason}"
        self.decision_log.append({"ts": now.isoformat(), "state": state, "reason": reason})
        self.decision_log = self.decision_log[-200:]
        self._save_json("decision_log.json", self.decision_log)
        self.set_state("sensor.gridlock_decision_log",
                       state=self.decision_log[-1]["ts"],
                       attributes={"friendly_name": "GridLock Decision Log",
                                   "icon": "mdi:script-text-outline",
                                   "entries": self.decision_log[-100:]})

    # ------------------------------------------------------------------
    # SAVINGS TRACKING
    # ------------------------------------------------------------------
    def _load_savings_state(self):
        state = self._load_json("savings_state.json", {})
        self.savings_day = state.get("day")
        self.baseline_soc = state.get("baseline_soc")
        self.baseline_cost_today = state.get("baseline_cost_today", 0.0)
        self.plan_accuracy_day = state.get("plan_accuracy_day")
        self.day_start_forecast = state.get("day_start_forecast", 0.0)
        self.solar_deficit_day = state.get("solar_deficit_day")

    def _save_savings_state(self):
        self._save_json("savings_state.json", {
            "day": self.savings_day, "baseline_soc": self.baseline_soc,
            "baseline_cost_today": self.baseline_cost_today,
            "plan_accuracy_day": self.plan_accuracy_day,
            "day_start_forecast": self.day_start_forecast,
            "solar_deficit_day": self.solar_deficit_day})

    def _roll_savings_day(self, now):
        today_iso = now.date().isoformat()
        if self.savings_day is None:
            self.savings_day = today_iso
            self.baseline_cost_today = 0.0
            self.baseline_soc = self.get_float_state(self.ent_soc, 50.0)
            return
        if today_iso == self.savings_day:
            return
        self.savings_history.setdefault(self.savings_day, {}).update({
            "actual": round(self._last_actual_energy_cost, 4),
            "baseline": round(self.baseline_cost_today, 4)})
        self.savings_history = dict(list(self.savings_history.items())[-400:])
        self._save_json("savings_history.json", self.savings_history)
        self.savings_day = today_iso
        self.baseline_cost_today = 0.0
        self.baseline_soc = self.get_float_state(self.ent_soc, 50.0)

    def _update_savings(self, now):
        """One tick of a shadow self-consumption-only battery, driven by
        the same real PV/load/rate readings as everything else — the gap
        between what that hypothetical would have cost and what was
        actually paid is what GridLock's active scheduling is worth today."""
        self._roll_savings_day(now)
        pv_kw = self._read_live_kw(self.ent_pv_power_entities)
        load_kw = self._read_live_kw(self.ent_load_power)
        if pv_kw is None or load_kw is None:
            return

        imp_rate = self.get_float_state(self.ent_import_rate, self.default_import)
        exp_rate = self.get_float_state(self.ent_export_rate, self.default_export)
        dt_h = 5 / 60
        eff, cap = self.efficiency, self.battery_kwh
        floor_kwh = self.floor_soc / 100.0 * cap
        max_c, max_d = self.charge_kw * dt_h, self.discharge_kw * dt_h

        batt = self.baseline_soc / 100.0 * cap
        pv, load = pv_kw * dt_h, load_kw * dt_h
        grid_in = grid_out = extra_cost = 0.0

        pv_to_load = min(pv, load)
        pv -= pv_to_load
        load -= pv_to_load

        room = max(0.0, min((cap - batt) / eff, max_c))
        pv_c = min(pv, room)
        batt += pv_c * eff
        grid_out += pv - pv_c
        if load > 0:
            avail = min(max_d, max(0.0, batt - floor_kwh))
            d = min(load / eff, avail)
            batt -= d
            load -= d * eff
            grid_in += load
            extra_cost += d * self.degradation

        self.baseline_soc = max(0.0, min(100.0, batt / cap * 100.0))
        self.baseline_cost_today += grid_in * imp_rate - grid_out * exp_rate + extra_cost
        self._save_savings_state()
        self._publish_savings(now)

    def _savings_totals(self, now):
        today = round(self.baseline_cost_today - self._last_actual_energy_cost, 2)
        week = month = all_time = today
        for date_str, d in self.savings_history.items():
            try:
                age_days = (now.date() - datetime.fromisoformat(date_str).date()).days
            except ValueError:
                continue
            net = d.get("baseline", 0.0) - d.get("actual", 0.0)
            all_time += net
            if age_days < 7:
                week += net
            if age_days < 30:
                month += net
        return today, round(week, 2), round(month, 2), round(all_time, 2)

    def _track_plan_accuracy(self, now, grid_cost, slots, soc0):
        today_iso = now.date().isoformat()
        if self.plan_accuracy_day == today_iso:
            return
        if self.plan_accuracy_day is not None and self.plan_accuracy_day in self.savings_history:
            self.savings_history[self.plan_accuracy_day]["forecast"] = round(self.day_start_forecast, 4)
            self._save_json("savings_history.json", self.savings_history)
        self.plan_accuracy_day = today_iso
        self.day_start_forecast = grid_cost
        self._track_profile_comparison(now, slots, soc0)
        self._save_savings_state()

    def _track_profile_comparison(self, now, slots, soc0):
        """Once daily: what each mode's own morning plan predicts for
        today, using the same real rates/PV/load slots already built for
        the live plan (mode/degradation don't affect slot construction,
        only the optimiser, so there's no need to rebuild them per
        profile). Not a real-outcome backtest — that would mean running
        the optimiser continuously for all three modes rather than just
        the active one — but a genuine same-morning comparison, cheap
        since it only runs once a day."""
        comparison = {}
        for opt_mode in OptMode:
            # export_degradation must be set explicitly here too, not
            # just degradation — replace() only overrides what's named,
            # so without this every comparison profile would silently
            # inherit whichever mode is *currently* live's export
            # threshold instead of its own (e.g. comparing "eco" while
            # actually running "balanced" would compare eco's self-
            # consumption cost against balanced's export bar, not
            # eco's own).
            temp_cfg = replace(self.cfg, mode=opt_mode, degradation=RISK_PROFILES[opt_mode],
                               export_degradation=EXPORT_DEGRADATION_OVERRIDES.get(
                                   opt_mode, RISK_PROFILES[opt_mode]))
            try:
                result = core_optimizer.solve(slots, soc0, temp_cfg, today_date=now.date())
                if result.infeasible:
                    raise ValueError("LP reported infeasible")
                # Settled to the starting battery level (same as the tariff
                # comparison), so a profile can't look cheaper just by
                # leaving the battery emptier at the end of the day.
                used_kwh = (soc0 - (result.trace[-1] if result.trace else soc0)) / 100.0 * self.cfg.battery_kwh
                paid = [sl["imp"] for sl in slots if sl["imp"] > 0.005]
                refill = (min(paid) if paid else self.default_import) / max(self.cfg.efficiency, 0.5)
                comparison[opt_mode.value] = round(result.grid_cost + used_kwh * refill, 2)
            except Exception as exc:  # noqa: BLE001 — one mode failing shouldn't break the tick
                self.log(f"Profile comparison failed for {opt_mode.value!r}: {exc!r}", level="WARNING")
        today_iso = now.date().isoformat()
        self.savings_history.setdefault(today_iso, {})["profile_comparison"] = comparison
        self._save_json("savings_history.json", self.savings_history)

    # Reserve shortfall (a genuine, unavoidable-even-with-optimal-play gap
    # — see optimizer.py's reserve constraint) below which a solar-deficit
    # notification isn't worth firing: guards against a floating-point
    # residual from the solver reading as a "real" shortfall.
    SOLAR_DEFICIT_MIN_KWH = 0.05

    def _check_solar_deficit(self, now, slots, cost_trace):
        """Once daily, in the evening (giving time to act that night):
        does tomorrow's plan show a genuine reserve shortfall — i.e.
        even with an optimal charge/discharge schedule against the real
        solar forecast, does the LP itself still fall short? That's the
        actual answer to "is tomorrow's solar not enough", not a
        hand-rolled comparison against a fixed daily load figure, which
        would false-positive on a battery that's deliberately low
        because abundant solar is coming to refill it (the normal,
        correct pattern on a good day, and a real concern raised about
        this feature — verified this can't happen against a scenario
        shaped exactly like that: test_low_starting_soc_shows_zero_
        shortfall_when_solar_will_refill_it). Advisory only — GridLock
        has no way to request or influence when Octopus actually grants
        smart-charging dispatch, only to flag that plugging in improves
        the odds of getting some."""
        if now.hour < 18:
            return
        today_iso = now.date().isoformat()
        if self.solar_deficit_day == today_iso:
            return
        self.solar_deficit_day = today_iso
        self._save_savings_state()

        # This is advisory only — a bug here must never be able to fall
        # back the whole tick to safe self-consumption (tick()'s own
        # top-level try/except would do exactly that for anything
        # raised this far up the call chain), same reasoning as
        # _saving_session_plan_note's own try/except.
        try:
            tomorrow = now.date() + timedelta(days=1)
            tomorrow_shortfalls = [
                c["reserve_shortfall_kwh"] for s, c in zip(slots, cost_trace)
                if s["start"].date() == tomorrow]
            if not tomorrow_shortfalls:
                return  # horizon doesn't reach tomorrow (shouldn't happen at 48h, but don't guess)
            max_shortfall = max(tomorrow_shortfalls)
            if max_shortfall <= self.SOLAR_DEFICIT_MIN_KWH:
                return
            self._notify(
                "GridLock: Possible solar shortfall tomorrow",
                f"Tomorrow's plan shows a reserve shortfall of up to {max_shortfall:.1f} kWh "
                "even with optimal charging — solar alone may not cover your battery's needs. "
                "Plugging in the EV improves your odds of extra smart-charging dispatch during "
                "the day, not just the overnight window.")
        except Exception as exc:  # noqa: BLE001 — advisory notification only
            self.log(f"Solar deficit check failed: {exc!r}", level="WARNING")

    def _publish_savings(self, now):
        today, week, month, all_time = self._savings_totals(now)
        history = sorted(
            ({"date": d, "cost": round(v.get("actual", 0.0), 2)}
             for d, v in self.savings_history.items()),
            key=lambda p: p["date"])[-28:]
        # baseline - actual, per day — the same subtraction _savings_totals
        # already does for the running total, just kept per-day instead of
        # summed, for a KPI sparkline showing the trend rather than one number.
        saved_history = sorted(
            ({"date": d, "saved": round(v["baseline"] - v["actual"], 2)}
             for d, v in self.savings_history.items()
             if "baseline" in v and "actual" in v),
            key=lambda p: p["date"])[-28:]
        accuracy = None
        for d in sorted(self.savings_history.keys(), reverse=True):
            v = self.savings_history[d]
            if "forecast" in v and "actual" in v:
                accuracy = {"date": d, "forecast": round(v["forecast"], 2),
                           "actual": round(v["actual"], 2)}
                break
        profile_days = sorted(
            ((d, v["profile_comparison"]) for d, v in self.savings_history.items()
             if "profile_comparison" in v),
            key=lambda p: p[0])
        # Plans from before 3.66.1 read W load sensors as kW (house load
        # forecast ~3x too high), so those days' plan costs are meaningless
        # and are left out. Totals cover the same last 28 days the
        # dashboard lists, not every day ever recorded.
        profile_days = [(d, pc) for d, pc in profile_days if d >= PROFILE_COMPARISON_VALID_FROM][-28:]
        profile_totals = {}
        for _, pc in profile_days:
            for name, val in pc.items():
                profile_totals[name] = profile_totals.get(name, 0.0) + val
        profile_totals = {k: round(v, 2) for k, v in profile_totals.items()}
        profile_history = [{"date": d, **pc} for d, pc in profile_days]
        profile_days_counted = len(profile_days)

        # Real 30-day tariff backtest — each tariff's own rate structure
        # applied to what you actually used/exported each day (see
        # _compute_tariff_backtest), not a forward-looking plan. A
        # tariff missing from an older day's record (e.g. added to
        # compare_tariffs after that day rolled, or EDF's poll failing
        # that day) just doesn't contribute to that tariff's total for
        # that day rather than being back-filled or guessed.
        backtest_days = sorted(
            ((d, v["tariff_backtest"]) for d, v in self.savings_history.items()
             if "tariff_backtest" in v),
            key=lambda p: p[0])[-30:]
        backtest_totals = {}
        backtest_day_counts = {}
        for _, tb in backtest_days:
            for name, cost in tb.items():
                backtest_totals[name] = backtest_totals.get(name, 0.0) + cost
                backtest_day_counts[name] = backtest_day_counts.get(name, 0) + 1
        backtest_totals = {k: round(v, 2) for k, v in backtest_totals.items()}
        backtest_history = [{"date": d, **tb} for d, tb in backtest_days]

        # Bill reconciliation: does GridLock's own live-tracked estimate
        # agree with the real bill entity? Only days where both are
        # present — bill_import is explicitly None (not skipped via a
        # missing key) whenever the entity itself was unavailable at
        # rollover, so this correctly excludes those rather than treating
        # a missing bill as "agrees perfectly".
        bill_recon_history = sorted(
            ({"date": d, "bill_total": round(v["bill_import"] - (v.get("bill_export") or 0.0), 2),
              "estimate_total": round(v["estimate_import"] - v.get("estimate_export", 0.0), 2)}
             for d, v in self.savings_history.items()
             if v.get("bill_import") is not None and "estimate_import" in v
             and core_bills.counted_from_meter(v)),
            key=lambda p: p["date"])[-28:]

        # Month-to-date total — every fully-rolled day this calendar month
        # plus today's still-in-progress figures (both sides read live,
        # not waiting for tonight's rollover), so "this month" doesn't lag
        # a day behind on the 1st tick of a new day.
        month_bill_total = month_estimate_total = 0.0
        have_month_data = False
        for d, v in self.savings_history.items():
            try:
                dt = datetime.fromisoformat(d).date()
            except ValueError:
                continue
            if (dt.year == now.year and dt.month == now.month
                    and v.get("bill_import") is not None and "estimate_import" in v
                    and core_bills.counted_from_meter(v)):
                month_bill_total += v["bill_import"] - (v.get("bill_export") or 0.0)
                month_estimate_total += v["estimate_import"] - v.get("estimate_export", 0.0)
                have_month_data = True
        today_bill = self.get_float_state(self.ent_daily_import_cost, None)
        if today_bill is not None:
            today_bill_export = self.get_float_state(self.ent_daily_export_value, 0.0)
            month_bill_total += today_bill - today_bill_export
            month_estimate_total += self.tracked_import_cost_today - self.tracked_export_value_today
            have_month_data = True
        bill_month_to_date = ({"bill_total": round(month_bill_total, 2),
                                "estimate_total": round(month_estimate_total, 2)}
                               if have_month_data else None)

        # Breakdown of the most recent day that has one — by tagged
        # circuit (core.forecast/circuit_history.json, cross-referenced by
        # date) when any existed that day, else the plain off-peak/on-peak
        # split every day already has. Circuit names are resolved against
        # CURRENT entity state (best-effort — a circuit renamed or removed
        # since that day just falls back to its entity_id).
        bill_breakdown = None
        for d in sorted(self.savings_history.keys(), reverse=True):
            v = self.savings_history[d]
            if "offpeak_import_kwh" not in v:
                continue
            total_kwh = v["offpeak_import_kwh"] + v["onpeak_import_kwh"]
            circuits_that_day = self.circuit_history.get(d, {})
            if circuits_that_day and total_kwh > 0:
                # No per-circuit time-of-use data exists (circuit_history
                # only has each circuit's daily kWh total, not when it was
                # drawn) — a single blended £/kWh rate for the whole day
                # (that day's real total cost / real total kWh, both
                # already tracked exactly) is the closest available
                # estimate, not an exact figure. Labelled "~" in the UI
                # rather than presented as precise.
                day_cost = v["estimate_import"]
                blended_rate = day_cost / total_kwh
                by_circuit = []
                for eid, kwh in circuits_that_day.items():
                    attrs = (self.get_state(eid, attribute="all") or {}).get("attributes", {}) \
                        if self.entity_exists(eid) else {}
                    by_circuit.append({"entity_id": eid, "name": attrs.get("friendly_name", eid),
                                        "kwh": round(kwh, 3), "pct": round(kwh / total_kwh * 100, 1),
                                        "cost": round(kwh * blended_rate, 3)})
                other_kwh = max(0.0, total_kwh - sum(c["kwh"] for c in by_circuit))
                by_circuit.append({"entity_id": None, "name": "Other", "kwh": round(other_kwh, 3),
                                    "pct": round(other_kwh / total_kwh * 100, 1),
                                    "cost": round(other_kwh * blended_rate, 3)})
                bill_breakdown = {"date": d, "by_circuit": by_circuit, "cost_is_estimated": True}
            else:
                bill_breakdown = {"date": d, "offpeak_kwh": round(v["offpeak_import_kwh"], 3),
                                   "onpeak_kwh": round(v["onpeak_import_kwh"], 3),
                                   "offpeak_cost": round(v.get("offpeak_import_cost", 0.0), 3),
                                   "onpeak_cost": round(v.get("onpeak_import_cost", 0.0), 3)}
            break

        self.set_state("sensor.gridlock_savings", state=f"{today:.2f}",
                       attributes={"friendly_name": "GridLock Savings",
                                   "unit_of_measurement": "£",
                                   "icon": "mdi:piggy-bank",
                                   "today": today, "week": week,
                                   "month": month, "all_time": all_time,
                                   "daily_cost_history": history,
                                   "daily_savings_history": saved_history,
                                   "plan_accuracy": accuracy,
                                   "profile_comparison_history": profile_history,
                                   "profile_comparison_totals": profile_totals,
                                   "profile_comparison_days": profile_days_counted,
                                   "bill_reconciliation_history": bill_recon_history,
                                   "bill_breakdown": bill_breakdown,
                                   "bill_month_to_date": bill_month_to_date,
                                   "tariff_backtest_totals": backtest_totals,
                                   "tariff_backtest_days": backtest_day_counts,
                                   "tariff_backtest_history": backtest_history})

    # ------------------------------------------------------------------
    # COST TRACKING
    # ------------------------------------------------------------------
    def _load_cost_tracking_state(self):
        state = self._load_json("cost_tracking_state.json", {})
        self.cost_tracking_day = state.get("day")
        self.tracked_import_cost_today = state.get("import_cost", 0.0)
        self.tracked_export_value_today = state.get("export_value", 0.0)
        self.tracked_import_kwh_today = state.get("import_kwh", 0.0)
        self.tracked_offpeak_kwh_today = state.get("offpeak_kwh", 0.0)
        self.tracked_onpeak_kwh_today = state.get("onpeak_kwh", 0.0)
        self.tracked_offpeak_cost_today = state.get("offpeak_cost", 0.0)
        self.tracked_onpeak_cost_today = state.get("onpeak_cost", 0.0)
        self._backtest_import_kwh = state.get("backtest_import_kwh") or [0.0] * 48
        self._backtest_export_kwh = state.get("backtest_export_kwh") or [0.0] * 48
        # A day already part-counted from sampled power stays that way. The
        # day this version first runs was, until it started.
        self._count_method_today = state.get("count_method", "power")
        # Where the grid counters stood at the last tick, so a restart picks
        # up the kWh that went through while it was down (within MAX_GAP).
        for which, last in (state.get("grid_counter_last") or {}).items():
            try:
                self._grid_counter_last[which] = (self._iso(last[0]), float(last[1]))
            except (TypeError, ValueError, IndexError):
                pass

    def _save_cost_tracking_state(self):
        self._save_json("cost_tracking_state.json", {
            "day": self.cost_tracking_day,
            "import_cost": self.tracked_import_cost_today,
            "export_value": self.tracked_export_value_today,
            "backtest_import_kwh": self._backtest_import_kwh,
            "backtest_export_kwh": self._backtest_export_kwh,
            "import_kwh": self.tracked_import_kwh_today,
            "offpeak_kwh": self.tracked_offpeak_kwh_today,
            "onpeak_kwh": self.tracked_onpeak_kwh_today,
            "offpeak_cost": self.tracked_offpeak_cost_today,
            "onpeak_cost": self.tracked_onpeak_cost_today,
            "count_method": self._count_method_today,
            "grid_counter_last": {k: [v[0].isoformat(), v[1]]
                                  for k, v in self._grid_counter_last.items() if v}})

    def _roll_cost_day(self, now):
        today_iso = now.date().isoformat()
        if self.cost_tracking_day is None:
            self.cost_tracking_day = today_iso
            return
        if today_iso == self.cost_tracking_day:
            return
        # Bill reconciliation: freeze GridLock's own estimate alongside the
        # real bill entity (BottlecapDave's Octopus integration — actual
        # billed cost, not a guess) for the day that just ended, onto the
        # same shared per-date dict savings_history.json already uses for
        # several other independently-tracked daily facts (baseline/
        # actual, forecast, profile_comparison) — same "many writers, one
        # per-day record" precedent, not a new parallel history file.
        # None (not 0.0) whenever the bill entity itself is unavailable,
        # so a later reconciliation view can tell "no data" apart from
        # "genuinely zero cost that day".
        bill_import = self.get_float_state(self.ent_daily_import_cost, None)
        bill_export = self.get_float_state(self.ent_daily_export_value, None)
        self.savings_history.setdefault(self.cost_tracking_day, {}).update({
            "bill_import": bill_import, "bill_export": bill_export,
            "estimate_import": round(self.tracked_import_cost_today, 4),
            "import_kwh": round(self.tracked_import_kwh_today, 3),
            "count_method": self._count_method_today,
            "estimate_export": round(self.tracked_export_value_today, 4),
            "offpeak_import_kwh": round(self.tracked_offpeak_kwh_today, 3),
            "onpeak_import_kwh": round(self.tracked_onpeak_kwh_today, 3),
            "offpeak_import_cost": round(self.tracked_offpeak_cost_today, 4),
            "onpeak_import_cost": round(self.tracked_onpeak_cost_today, 4),
            "tariff_backtest": self._compute_tariff_backtest()})
        self.savings_history = dict(list(self.savings_history.items())[-400:])
        self._save_json("savings_history.json", self.savings_history)
        self.cost_tracking_day = today_iso
        self._count_method_today = "meter"
        self.tracked_import_cost_today = 0.0
        self.tracked_export_value_today = 0.0
        self.tracked_import_kwh_today = 0.0
        self.tracked_offpeak_kwh_today = 0.0
        self.tracked_onpeak_kwh_today = 0.0
        self.tracked_offpeak_cost_today = 0.0
        self.tracked_onpeak_cost_today = 0.0
        self._backtest_import_kwh = [0.0] * 48
        self._backtest_export_kwh = [0.0] * 48

    def _compute_tariff_backtest(self):
        """What the day that just ended would REALLY have cost under each
        configured tariff, applying that tariff's own real rate
        structure to what you actually used and exported — not a
        forward-looking re-optimized plan. Exists because doing this by
        hand in chat (cross-referencing several separately-fetched real
        data sources over many turns) produced two different answers for
        the same real numbers before the mistake was caught — this is
        the tested, single-source-of-truth version of that calculation,
        computed automatically every day rather than on demand and by
        hand. Best-effort: any one tariff's price data being unavailable
        (e.g. EDF's live poll having failed that day) just skips that
        tariff for the day rather than losing the whole day's record."""
        results = {}
        live_standing = self.get_float_state(self.ent_daily_standing_charge, 0.0)
        results["Current (real)"] = round(
            self.tracked_import_cost_today - self.tracked_export_value_today + live_standing, 4)
        for t in self.compare_tariffs:
            name = t.get("name", "tariff")
            try:
                results[name] = core_tariff_backtest.backtest_day_cost(
                    self._backtest_import_kwh, self._backtest_export_kwh,
                    import_default=t.get("import_default", self.default_import),
                    import_windows=t.get("import", []),
                    export_rate=float(t.get("export", 0.0)),
                    standing_gbp=float(t.get("standing") or 0.0))
            except (KeyError, ValueError, TypeError) as exc:
                self.log(f"Tariff backtest skipped {name!r} for today: {exc!r}", level="DEBUG")
        for term, prod in self.edf_goelec_products.items():
            pattern = core_tariff_backtest.edf_windows_to_daily_pattern(prod.get("windows"))
            if not pattern:
                continue
            results[f"EDF GoElectric ({term})"] = core_tariff_backtest.backtest_day_cost(
                self._backtest_import_kwh, self._backtest_export_kwh,
                import_default=pattern["default"], import_windows=pattern["windows"],
                export_rate=self.edf_export_rate, standing_gbp=prod.get("standing_gbp", 0.0))
        return results

    def _grid_counter_step(self, which, now):
        """kWh the grid import/export counter moved since the last tick.
        (False when there's no counter to read, so the caller falls back to
        the power reading; None on the first reading or after a gap.)"""
        ent = self.ent_grid_import_energy if which == "import" else self.ent_grid_export_energy
        if not ent:
            return False
        try:
            attrs = (self.get_state(ent, attribute="all") or {}).get("attributes") or {}
        except Exception:  # noqa: BLE001 - a missing entity reads as no counter
            attrs = {}
        value, lifetime = core_bills.counter_reading(self.get_state(ent), attrs)
        if value is None:
            return False
        cur = (now, value)
        kwh, base = core_bills.counter_delta(self._grid_counter_last.get(which), cur, lifetime)
        self._grid_counter_last[which] = base
        return kwh

    def _add_import(self, kwh, slot_idx):
        imp_rate = self.get_float_state(self.ent_import_rate, self.default_import)
        self.tracked_import_cost_today += kwh * imp_rate
        self.tracked_import_kwh_today += kwh
        self._backtest_import_kwh[slot_idx] += kwh
        # Same cheap_rate threshold already used for the off-peak
        # Bypass classification in publish_plan, not a new concept.
        if imp_rate <= self.cheap_rate:
            self.tracked_offpeak_kwh_today += kwh
            self.tracked_offpeak_cost_today += kwh * imp_rate
        else:
            self.tracked_onpeak_kwh_today += kwh
            self.tracked_onpeak_cost_today += kwh * imp_rate

    def _add_export(self, kwh, slot_idx):
        exp_rate = self.get_float_state(self.ent_export_rate, self.default_export)
        self.tracked_export_value_today += kwh * exp_rate
        self._backtest_export_kwh[slot_idx] += kwh

    # ------------------------------------------------------------------
    # SUPPLIER BILLS (core/bills.py)
    # ------------------------------------------------------------------
    def _record_meter_day(self):
        """The supplier's figures for its latest published day onto that
        day's savings history record, once (it repeats them all day)."""
        if not self.ent_meter_cost_yesterday:
            return
        try:
            cost = self.get_state(self.ent_meter_cost_yesterday, attribute="all") or {}
            cons = (self.get_state(self.ent_meter_kwh_yesterday, attribute="all") or {}
                    if self.ent_meter_kwh_yesterday else {})
        except Exception:  # noqa: BLE001 - the supplier's sensors come and go
            return
        day = core_bills.meter_day(cost.get("state"), cost.get("attributes"),
                                   cons.get("state"), cons.get("attributes"), self._local_tz())
        if not day:
            return
        rec = self.savings_history.setdefault(day["date"], {})
        new = {"meter_standing": day["standing"]}
        if rec.get("meter_source") != "halfhours":
            # The exact half-hour pricing (_build_bill_audit) wins once it's in.
            new.update({"meter_import_kwh": day["kwh"], "meter_import_cost": day["cost"]})
        if "offpeak_kwh" in day:
            new.update({"meter_offpeak_kwh": day["offpeak_kwh"], "meter_peak_kwh": day["peak_kwh"]})
        if rec.get("bill_import") is None:
            # Lights up the existing daily reconciliation, which has had
            # nothing since the Octopus running-cost sensor went.
            new["bill_import"] = day["cost"]
        if all(rec.get(k) == v for k, v in new.items()):
            return
        rec.update(new)
        self._save_json("savings_history.json", self.savings_history)

    async def _ha_ws(self, calls):
        """Run websocket commands against HA (through the Supervisor) and
        return their results in order; an error result comes back as
        {"_error": ...}. Uses AppDaemon's own aiohttp."""
        import aiohttp
        token = os.environ.get("SUPERVISOR_TOKEN")
        if not token:
            raise RuntimeError("no SUPERVISOR_TOKEN")
        out = []
        timeout = aiohttp.ClientTimeout(total=120)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.ws_connect("http://supervisor/core/websocket") as ws:
                await ws.receive_json()
                await ws.send_json({"type": "auth", "access_token": token})
                if (await ws.receive_json()).get("type") != "auth_ok":
                    raise RuntimeError("websocket auth refused")
                for i, call in enumerate(calls, start=1):
                    await ws.send_json({"id": i, **call})
                    while True:
                        msg = await ws.receive_json()
                        if msg.get("id") == i and msg.get("type") == "result":
                            break
                    out.append(msg.get("result") if msg.get("success")
                               else {"_error": msg.get("error")})
        return out

    def _ws_pages(self, kind, account_id, key, max_pages=20):
        """Every page of edf_energy/<kind> (bills, transactions)."""
        import asyncio
        rows, cursor = [], None
        for _ in range(max_pages):
            call = {"type": f"edf_energy/{kind}", "account_id": account_id}
            if cursor:
                call["cursor"] = cursor
            res = asyncio.run(self._ha_ws([call]))[0] or {}
            if "_error" in res:
                raise RuntimeError(f"{kind}: {res['_error']}")
            rows += res.get(key) or []
            cursor = res.get("cursor")
            if not res.get("has_more") or not cursor:
                break
        return rows

    KRAKEN_URL = "https://api.edfgb-kraken.energy/v1/graphql/"

    def _kraken(self, query, variables, token=None):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = token
        req = urllib.request.Request(self.KRAKEN_URL, json.dumps({"query": query, "variables": variables}).encode(),
                                     headers)
        with urllib.request.urlopen(req, timeout=60) as r:
            data = json.load(r)
        if data.get("errors"):
            raise RuntimeError(str(data["errors"])[:300])
        return data

    def _kraken_pages(self, query, account_id, field, token, max_pages=40):
        nodes, cursor = [], None
        for _ in range(max_pages):
            conn = self._kraken(query, {"a": account_id, "c": cursor}, token)["data"]["account"][field]
            nodes += [e["node"] for e in conn.get("edges") or [] if e.get("node")]
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage") or not info.get("endCursor"):
                break
            cursor = info["endCursor"]
        return nodes

    def _read_ledger_direct(self, account_id):
        """The ledger with what each charge billed (kWh, usage, standing),
        statements, tariffs and meters, from Kraken with the integration's
        key: asked for at the moment of reading and never written down."""
        import asyncio
        res = asyncio.run(self._ha_ws([{"type": "edf_energy/get_api_key", "account_id": account_id}]))[0] or {}
        key = res.get("api_key")
        if not key:
            raise RuntimeError(f"no API key from the integration ({res.get('_error')})")
        token = self._kraken(core_bills.KRAKEN_TOKEN, {"k": key})["data"]["obtainKrakenToken"]["token"]
        key = None
        tx = core_bills.parse_kraken_transactions(
            self._kraken_pages(core_bills.KRAKEN_TRANSACTIONS, account_id, "transactions", token))
        statements = core_bills.parse_kraken_statements(
            self._kraken_pages(core_bills.KRAKEN_STATEMENTS, account_id, "bills", token, max_pages=5))
        acct = core_bills.parse_kraken_agreements(
            self._kraken(core_bills.KRAKEN_AGREEMENTS, {"a": account_id}, token))
        try:
            self._kraken_completed = (self._kraken(
                "query($a: String!) { completedDispatches(accountNumber: $a) { start end } }",
                {"a": account_id}, token)["data"].get("completedDispatches") or [])
        except Exception as exc:  # noqa: BLE001 - the integration's lists still count
            self.log(f"Bills: couldn't read completed dispatches ({exc!r})", level="WARNING")
        try:
            self._fetch_half_hours(account_id, token, acct, tx)
        except Exception as exc:  # noqa: BLE001 - the receipts fall back to hourly figures
            self.log(f"Bills: couldn't read the meter's half-hours ({exc!r})", level="WARNING")
        return tx, statements, acct

    def _fetch_half_hours(self, account_id, token, acct, tx):
        """The smart meter's half-hourly readings, as the supplier holds them,
        into meter_halfhours.json: everything since the first charge on the
        first run, then from three days before the newest one held."""
        mpan = next((m["mpan"] for m in acct.get("meters") or [] if m.get("mpan")), None)
        if not mpan:
            return
        stored = self._load_json("meter_halfhours.json", {})
        now = self.get_now().astimezone(timezone.utc)
        if stored:
            start = datetime.strptime(max(stored), "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc) - timedelta(days=3)
        else:
            firsts = [t["consumption"]["from"] for t in tx if t.get("consumption")]
            start = (datetime.fromisoformat(min(firsts)).replace(tzinfo=self._local_tz()) if firsts
                     else now - timedelta(days=400))
        nodes, cursor = [], None
        for _ in range(30):
            data = self._kraken(core_bills.KRAKEN_MEASUREMENTS,
                                {"a": account_id, "s": start.isoformat(), "e": now.isoformat(),
                                 "c": cursor, "m": mpan}, token)
            props = (data["data"]["account"].get("properties") or [{}])[0] or {}
            conn = props.get("measurements") or {}
            nodes += [e["node"] for e in conn.get("edges") or [] if e.get("node")]
            info = conn.get("pageInfo") or {}
            if not info.get("hasNextPage") or not info.get("endCursor"):
                break
            cursor = info["endCursor"]
        stored.update(core_bills.parse_measurements(nodes))
        cutoff = (now - timedelta(days=800)).strftime("%Y-%m-%dT%H:%M")
        self._save_json("meter_halfhours.json", {k: v for k, v in sorted(stored.items()) if k >= cutoff})
        # The tariff's published half-hour rates over the same days, four
        # days a call (Kraken answers at most 100 bands).
        rates = self._load_json("tariff_rates.json", [])
        first_hh = (datetime.strptime(min(stored), "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
                    if stored else start)
        held_from = min((datetime.fromisoformat(r["from"]) for r in rates), default=None)
        # From the oldest half-hour held until the rates cover it, then only
        # the last couple of days.
        rstart = (max(datetime.fromisoformat(r["from"]) for r in rates) - timedelta(days=2)
                  if held_from is not None and held_from <= first_hh else first_hh)
        nodes = []
        t = rstart
        while t < now:
            data = self._kraken(core_bills.KRAKEN_RATES, {"a": account_id, "m": mpan, "s": t.isoformat(),
                                                          "e": min(now, t + timedelta(days=4)).isoformat()}, token)
            nodes += [e["node"] for e in ((data["data"].get("applicableRates") or {}).get("edges") or [])
                      if e.get("node")]
            t += timedelta(days=4)
        merged = {(r["from"], r.get("to")): r for r in rates}
        for r in core_bills.parse_rates(nodes):
            merged[(r["from"], r.get("to"))] = r
        self._save_json("tariff_rates.json", sorted(merged.values(), key=lambda r: r["from"]))

    def _refresh_supplier_bills(self, kwargs):
        """The supplier's statements and ledger, the grid meter's and the
        supplier's meter figures per day, and the receipts for every bill."""
        self._backfill_grid_meter_days()
        self._backfill_meter_days()
        if self.supplier_domain != "edf_energy" or not self.ent_account_balance:
            return
        account_id = self.get_state(self.ent_account_balance, attribute="account_id")
        if not account_id:
            return
        acct = {}
        source = "kraken"
        try:
            transactions, statements, acct = self._read_ledger_direct(account_id)
        except Exception as exc:  # noqa: BLE001 - fall back to the integration's own lists
            self.log(f"Bills: couldn't read the ledger from EDF directly ({exc!r}); "
                     "using the integration's (no billed kWh)", level="WARNING")
            source = "integration"
            try:
                transactions = self._ws_pages("transactions", account_id, "transactions")
                statements = self._ws_pages("bills", account_id, "bills", max_pages=5)
            except Exception as exc2:  # noqa: BLE001 - kept from last time, retried in 6 h
                self.log(f"Bills: couldn't read the supplier's ledger ({exc2!r})", level="WARNING")
                return
        self.supplier_bills = {"fetched_at": self.get_now().isoformat(), "source": source,
                               "account_id": account_id, "transactions": transactions,
                               "bills": statements, **acct}
        self._save_json("supplier_bills.json", self.supplier_bills)
        try:
            self._build_bill_audit()
        except Exception as exc:  # noqa: BLE001
            self.log(f"Bills: audit failed ({exc!r})", level="WARNING")
        self._publish_bill(self.get_now())

    def _meter_hourly(self, days=150):
        """The supplier's own hourly kWh and cost (its external statistics),
        {"YYYY-MM-DDTHH" UTC: {"kwh", "cost"}}, kept in meter_hourly.json."""
        stored = self._load_json("meter_hourly.json", {})
        ent = self.ent_meter_cost_yesterday
        domain = self.supplier_domain or ""
        if not ent or not ent.startswith(f"sensor.{domain}_"):
            return stored
        cost_id = f"{domain}:" + ent[len(f"sensor.{domain}_"):]
        kwh_id = cost_id.replace("_previous_accumulative_cost", "_previous_accumulative_consumption")
        start = (self.get_now() - timedelta(days=days)).replace(microsecond=0).isoformat()
        try:
            resp = self.call_service("recorder/get_statistics", statistic_ids=[cost_id, kwh_id],
                                     start_time=start, period="hour", types=["change"],
                                     return_response=True) or {}
        except Exception as exc:  # noqa: BLE001
            self.log(f"Bills: hourly statistics unavailable ({exc!r})", level="WARNING")
            return stored
        stats = None
        for layer in (resp, resp.get("result"), resp.get("response"),
                      (resp.get("result") or {}).get("response") if isinstance(resp.get("result"), dict) else None):
            if isinstance(layer, dict) and isinstance(layer.get("statistics"), dict):
                stats = layer["statistics"]
                break
        for sid, field in ((kwh_id, "kwh"), (cost_id, "cost")):
            for r in (stats or {}).get(sid) or []:
                try:
                    k = self._iso(str(r["start"])).astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
                    v = float(r["change"])
                except (KeyError, TypeError, ValueError):
                    continue
                stored.setdefault(k, {})[field] = round(v, 4)
        cutoff = (self.get_now() - timedelta(days=400)).astimezone(timezone.utc).strftime("%Y-%m-%dT%H")
        stored = {k: v for k, v in sorted(stored.items()) if k >= cutoff}
        self._save_json("meter_hourly.json", stored)
        return stored

    def _free_sessions(self):
        """Every free-electricity window the supplier's integration has ever
        shown, kept in free_sessions.json: the integration's own list is a
        rolling one, and a session that drops off it is still owed."""
        stored = {w["code"]: w for w in self._load_json("free_sessions.json", []) if isinstance(w, dict)}
        ent = getattr(self, "ent_edf_free_sessions", None)
        before = len(stored)
        for attr in ("free_electricity_windows", "events"):
            for w in (self.get_state(ent, attribute=attr) if ent else None) or []:
                if isinstance(w, dict) and w.get("code") and w.get("start") and w.get("end"):
                    stored[w["code"]] = {k: w.get(k) for k in ("code", "source", "start", "end")}
        out = sorted(stored.values(), key=lambda w: w["start"])
        if len(stored) != before:
            self._save_json("free_sessions.json", out)
        return out

    def _tariff_start(self):
        """Local date the EV (smart-charging) tariff began, if one is on file."""
        tz = self._local_tz()
        evs = [a for a in (self.supplier_bills or {}).get("agreements") or []
               if a.get("from") and "_EV_" in str(a.get("tariff_code") or "").upper()]
        if not evs:
            return None
        return min(self._iso(a["from"]).astimezone(tz).date() for a in evs)

    def _standing_p_for(self, day):
        tz = self._local_tz()
        for a in (self.supplier_bills or {}).get("agreements") or []:
            try:
                start = self._iso(a["from"]).astimezone(tz).date()
                end = self._iso(a["to"]).astimezone(tz).date() if a.get("to") else None
            except (KeyError, TypeError, ValueError):
                continue
            if start <= core_bills._d(day) and (end is None or core_bills._d(day) < end):
                return a.get("standing_p")
        return None

    def _build_bill_audit(self):
        """Receipts for every charge, credits owed against paid, written to
        bill_audit.json for the dashboard's printable report."""
        sb = self.supplier_bills or {}
        tx = sb.get("transactions") or []
        tz = self._local_tz()
        today = self.get_now().astimezone(tz).date()
        hourly = self._meter_hourly()
        sessions = core_bills.session_usage(self._free_sessions(), hourly)
        credits = core_bills.credit_audit(sessions, tx, today, tariff_start=self._tariff_start())
        halfhours = self._load_json("meter_halfhours.json", {})
        rates = self._load_json("tariff_rates.json", [])
        slots = self._slot_history()
        cheapest = min((r["p"] for r in rates), default=None)
        dearest = max((r["p"] for r in rates), default=None)
        hh_days = {}   # date: [kWh, half-hours, cost or None, peak kWh with no slot records]
        if halfhours:
            first = datetime.strptime(min(halfhours), "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc).astimezone(tz).date()
            for r in core_bills.half_hour_rows(halfhours, hourly, [], first, today, tz, rates, slots):
                x = hh_days.setdefault(r["date"], [0.0, 0, 0.0, 0.0])
                x[0] += r["kwh"]
                x[1] += 1
                x[2] = None if (x[2] is None or r["cost"] is None or r.get("tariff_rate_p") is None) else x[2] + r["cost"]
                if (not r["slots_known"] and cheapest is not None and (r.get("tariff_rate_p") or 0) > cheapest * 1.5
                        and not r["free_session"]):
                    x[3] += r["kwh"]
        # Each whole day's exact cost becomes its meter figure everywhere
        # (forecast, comparison): the supplier integration's own daily cost
        # misses smart-charge slots it didn't see.
        changed = False
        for d, x in hh_days.items():
            rec = self.savings_history.get(d)
            if rec is None or x[1] < 46 or x[2] is None:
                continue
            if (rec.get("meter_import_cost"), rec.get("meter_source")) != (round(x[2], 4), "halfhours"):
                rec.update({"meter_import_cost": round(x[2], 4), "meter_import_kwh": round(x[0], 3),
                            "meter_source": "halfhours"})
                changed = True
        if changed:
            self._save_json("savings_history.json", self.savings_history)
        periods = []
        for t in tx:
            if t.get("type") != "Charge" or t.get("is_reversed") or t.get("is_export") or not t.get("consumption"):
                continue
            c = t["consumption"]
            days = []
            d = core_bills._d(c["from"])
            while d <= core_bills._d(c["to"]):
                v = self.savings_history.get(d.isoformat()) or {}
                hh = hh_days.get(d.isoformat())
                # The meter's own half-hours when the whole day is there (46 to 50
                # across a clock change); else the integration's daily figure.
                whole = bool(hh and hh[1] >= 46)
                meter_kwh = round(hh[0], 3) if whole else v.get("meter_import_kwh")
                # Priced half-hour by half-hour at the published rates when the
                # whole day is there; else the supplier's own daily figure.
                meter_cost = round(hh[2], 4) if whole and hh[2] is not None else v.get("meter_import_cost")
                days.append({"date": d.isoformat(), "meter_kwh": meter_kwh,
                             "half_hours": hh[1] if hh else 0,
                             "meter_cost": meter_cost, "grid_kwh": v.get("grid_meter_kwh"),
                             "gridlock_kwh": core_bills._gl_kwh(v), "gridlock_cost": v.get("estimate_import")})
                d += timedelta(days=1)
            audit = core_bills.audit_period(t, days, standing_p=self._standing_p_for(c["from"]))
            audit["daily"] = days
            # Peak half-hours before the first smart-charge slot GridLock holds
            # may have been slots: how much of any gap that could explain.
            unknown = sum((hh_days.get(x["date"]) or [0, 0, 0, 0.0])[3] for x in days)
            audit["unrecorded_slot_kwh"] = round(unknown, 2)
            if unknown > 0.5 and cheapest is not None and dearest is not None:
                audit["unrecorded_slot_gbp"] = round(unknown * (dearest - cheapest) / 100, 2)
            audit["unrecorded_slot_days"] = [x["date"] for x in days
                                             if (hh_days.get(x["date"]) or [0, 0, 0, 0.0])[3] > 0.5]
            periods.append(audit)
        periods.sort(key=lambda a: a["from"] or "", reverse=True)
        shortfalls = [{"kind": "credit", "amount": k["short"],
                       "detail": f"{k['name']}: £{k['owed']:.2f} owed for {len(k['sessions'])} session(s) "
                                 f"by the meter, £{k['credited']:.2f} credited."}
                      for k in credits["free_sessions"] if k["status"] == "short"]
        missing = [m for m in credits["smart_charging"] if m["status"] == "missing"]
        if missing:
            amt = float(self.args.get("smart_charging_saving_gbp", 5.0))
            shortfalls.append({"kind": "smart_charging", "amount": round(amt * len(missing), 2),
                               "detail": "No smart charging saving for " +
                                         ", ".join(datetime.strptime(m["month"], "%Y-%m").strftime("%B %Y")
                                                   for m in missing) + f" (£{amt:.2f} a month)."})
        self._bill_audit = {"generated_at": self.get_now().isoformat(), "account_id": sb.get("account_id"),
                            "source": sb.get("source"), "meters": sb.get("meters") or [],
                            "agreements": sb.get("agreements") or [], "statements": sb.get("bills") or [],
                            "periods": periods, "credits": credits, "account_findings": shortfalls}
        self._save_json("bill_audit.json", self._bill_audit)

    def _slot_history(self):
        """Every smart-charge slot (the supplier's dispatches) GridLock has
        seen, kept in dispatch_history.json: from the integration's own
        stored history (HA's config is mounted at /homeassistant), the
        dispatching sensor's started/completed lists, and Kraken's completed
        dispatches (which only reach back about 12 hours, hence keeping
        them). The supplier bills a peak half-hour inside one at off-peak."""
        held = self._load_json("dispatch_history.json", [])
        lists = []
        for path in glob.glob("/homeassistant/.storage/*intelligent_dispatches_history_*"):
            try:
                with open(path) as f:
                    hist = (json.load(f).get("data") or {}).get("history") or []
            except (OSError, ValueError):
                continue
            for e in hist:
                d = (e or {}).get("dispatches") or {}
                lists += [d.get("started") or [], d.get("completed") or []]
        if self.ent_dispatch:
            for attr in ("started_dispatches", "completed_dispatches"):
                lists.append(self.get_state(self.ent_dispatch, attribute=attr) or [])
        lists.append(getattr(self, "_kraken_completed", None) or [])
        merged = core_bills.merge_slots(held, *lists)
        if merged != held:
            self._save_json("dispatch_history.json", merged)
        return merged

    def _daily_stat_changes(self, ids, days):
        """{statistic_id: {local date: change}} from HA's long-term statistics."""
        start = (self.get_now() - timedelta(days=days)).replace(microsecond=0).isoformat()
        try:
            resp = self.call_service("recorder/get_statistics", statistic_ids=ids, start_time=start,
                                     period="day", types=["change"], return_response=True) or {}
        except Exception as exc:  # noqa: BLE001
            self.log(f"Bills: recorder statistics unavailable ({exc!r})", level="WARNING")
            return {}
        stats = None
        for layer in (resp, resp.get("result"), resp.get("response"),
                      (resp.get("result") or {}).get("response") if isinstance(resp.get("result"), dict) else None):
            if isinstance(layer, dict) and isinstance(layer.get("statistics"), dict):
                stats = layer["statistics"]
                break
        tz = self._local_tz()
        today = self.get_now().astimezone(tz).date().isoformat()
        out = {}
        for sid, rows in (stats or {}).items():
            for r in rows or []:
                try:
                    d = self._iso(str(r["start"])).astimezone(tz).date().isoformat()
                    v = float(r["change"])
                except (KeyError, TypeError, ValueError):
                    continue
                if d < today and v >= 0:
                    out.setdefault(sid, {})[d] = v
        return out

    def _backfill_meter_days(self, days=120):
        """Days before GridLock watched the supplier's previous-day sensors:
        the integration also keeps them as hourly external statistics
        (edf_energy:electricity_<serial>_<mpan>_previous_accumulative_*),
        so each missing day's meter kWh and cost come from there."""
        ent = self.ent_meter_cost_yesterday
        if not ent or not ent.startswith("sensor.") or not ent.endswith("_previous_accumulative_cost"):
            return
        domain = self.supplier_domain or ""
        if not ent.startswith(f"sensor.{domain}_"):
            return
        cost_id = f"{domain}:" + ent[len(f"sensor.{domain}_"):]
        kwh_id = cost_id.replace("_previous_accumulative_cost", "_previous_accumulative_consumption")
        st = self._daily_stat_changes([cost_id, kwh_id], days)
        costs, kwhs = st.get(cost_id) or {}, st.get(kwh_id) or {}
        changed = False
        for d, cost in costs.items():
            rec = self.savings_history.get(d)
            if rec is None or rec.get("meter_import_cost") is not None or d not in kwhs:
                continue
            rec.update({"meter_import_cost": round(cost, 4), "meter_import_kwh": round(kwhs[d], 3),
                        "meter_source": "statistics"})
            if rec.get("bill_import") is None:
                rec["bill_import"] = round(cost, 4)
            changed = True
        if changed:
            self._save_json("savings_history.json", self.savings_history)

    def _backfill_grid_meter_days(self, days=120):
        """The grid import counter's kWh per local day from HA's long-term
        statistics onto each savings history day, so past bills can be held
        against the meter and not only against GridLock's own count."""
        if not self.ent_grid_import_energy:
            return
        changed = False
        for d, kwh in (self._daily_stat_changes([self.ent_grid_import_energy], days)
                       .get(self.ent_grid_import_energy) or {}).items():
            rec = self.savings_history.get(d)
            if rec is not None and rec.get("grid_meter_kwh") != round(kwh, 3):
                rec["grid_meter_kwh"] = round(kwh, 3)
                changed = True
        if changed:
            self._save_json("savings_history.json", self.savings_history)

    def _publish_bill(self, now):
        """sensor.gridlock_bill: the next charge, and each past one against
        GridLock's estimate and the meter."""
        tx = (self.supplier_bills or {}).get("transactions")
        if not tx:
            return
        periods = core_bills.charge_periods(tx, self.supplier_bills.get("bills"))
        if not periods:
            return
        tz = self._local_tz()
        today = now.astimezone(tz).date()
        standing = self.get_float_state(self.ent_daily_standing_charge, 0.0)
        credits_total, credits = core_bills.credits_between(tx, periods[-1]["to"])
        balance = self.get_float_state(self.ent_account_balance, None) if self.ent_account_balance else None
        audit = getattr(self, "_bill_audit", None) or self._load_json("bill_audit.json", {})
        rows = [core_bills.compare_period(p, self.savings_history, standing) for p in periods]
        factor, factor_from = core_bills.bill_factor(rows)
        # The smart-charging tariff's monthly saving: expected until it's posted.
        expected = []
        this_month = today.strftime("%Y-%m")
        smart = {m["month"]: m for m in (audit.get("credits") or {}).get("smart_charging") or []}
        saving = float(self.args.get("smart_charging_saving_gbp", 5.0))
        if smart and saving > 0 and (smart.get(this_month) or {}).get("status") != "ok":
            # This month's saving, paid in the first week of next month.
            expected.append({"title": f"Smart charging saving for {today.strftime('%B')} "
                                      f"(due early {(today.replace(day=28) + timedelta(days=4)).strftime('%B')})",
                             "amount": saving})
        fc = core_bills.forecast_next(periods, self.savings_history, today, standing,
                                      today_estimate=self.tracked_import_cost_today,
                                      credits_since=credits_total, balance=balance, factor=factor,
                                      expected_credits=expected)
        if fc:
            fc["bill_factor_from"] = factor_from
        by_to = {a.get("to"): a for a in audit.get("periods") or []}
        for p in rows:
            _, p["credits"] = core_bills.credits_between(tx, p["from"], p["to"])
            a = by_to.get(p["to"]) or {}
            p["usage_diff"] = a.get("usage_diff")
            if a.get("unrecorded_slot_gbp") and (a.get("usage_diff") or 0) < -1 \
                    and -a["usage_diff"] <= a["unrecorded_slot_gbp"] + 1:
                p["meter_note"] = (f"Meter £{-a['usage_diff']:.2f} above the bill: no smart-charge slots on "
                                   f"record for {', '.join(a.get('unrecorded_slot_days') or [])}, which EDF "
                                   f"bills at off-peak")
        kwh_days = []
        for i in range(1, 15):
            d = (today - timedelta(days=i)).isoformat()
            v = self.savings_history.get(d) or {}
            if v.get("import_kwh") is not None and v.get("grid_meter_kwh"):
                kwh_days.append({"date": d, "gridlock_kwh": v["import_kwh"], "meter_kwh": v["grid_meter_kwh"],
                                 "supplier_kwh": v.get("meter_import_kwh")})
        attrs = {"friendly_name": "GridLock Next Bill", "unit_of_measurement": "£",
                 "device_class": "monetary", "icon": "mdi:receipt-text-outline",
                 "forecast": fc, "periods": list(reversed(rows))[:12],
                 "credits_since_last_charge": credits,
                 # Credits posted after this date aren't on a statement yet.
                 "last_statement_to": max((b.get("to_date") for b in self.supplier_bills.get("bills") or []
                                           if b.get("to_date")), default=None),
                 "next_payment_date": (self.get_state(self.ent_next_payment, attribute="next_payment_date")
                                       if self.ent_next_payment else None),
                 "kwh_check": list(reversed(kwh_days)),
                 "audit": [{"from": a["from"], "to": a["to"], "charged": a["charged"],
                            "billed_kwh": a["billed_kwh"], "meter_kwh": a["meter_kwh"],
                            "findings": a["findings"]} for a in (audit.get("periods") or [])][:12],
                 "account_findings": audit.get("account_findings") or [],
                 "smart_charging": (audit.get("credits") or {}).get("smart_charging") or [],
                 "free_session_credits": [{k: v for k, v in x.items() if k != "sessions"}
                                          for x in (audit.get("credits") or {}).get("free_sessions") or []],
                 "fetched_at": self.supplier_bills.get("fetched_at")}
        self.set_state("sensor.gridlock_bill",
                       state=f"{fc['projected_charge']:.2f}" if fc else "unknown", attributes=attrs)

    def _update_energy_cost_tracking(self, now):
        self._roll_cost_day(now)
        slot_idx = now.hour * 2 + (1 if now.minute >= 30 else 0)
        imp = self._grid_counter_step("import", now)
        exp = self._grid_counter_step("export", now)
        if imp is False:
            # A day with any sampled-power tick isn't a meter count.
            self._count_method_today = "power"
        if imp is not False:
            # Counted from the meter's own kWh, priced at the rate in force
            # now (the supplier's, smart-charge slots included).
            if imp:
                self._add_import(imp, slot_idx)
            if exp:
                self._add_export(exp, slot_idx)
            elif exp is False and self.ent_exporting and self.get_state(self.ent_exporting) == "on":
                grid_kw = self._read_live_kw(self.ent_grid_power)
                if grid_kw is not None:
                    self._add_export(grid_kw * (5 / 60), slot_idx)
            self._save_cost_tracking_state()
            return
        grid_kw = self._read_live_kw(self.ent_grid_power)
        if grid_kw is None:
            return
        kwh = grid_kw * (5 / 60)
        if self.ent_exporting and self.get_state(self.ent_exporting) == "on":
            self._add_export(kwh, slot_idx)
        elif self.ent_importing and self.get_state(self.ent_importing) == "on":
            self._add_import(kwh, slot_idx)
        self._save_cost_tracking_state()

    def _all_warranties(self):
        """apps.yaml's warranties: list, plus anything added straight
        from the dashboard's own "Add component" form (stored in
        warranty_entries.json by the web UI itself, no apps.yaml edit
        or add-on restart needed) -- re-read fresh every call so a
        dashboard addition shows up on the next tick, not just after a
        restart. A dashboard entry sharing a name with an apps.yaml one
        is dropped in favour of the apps.yaml version, on the theory
        that anyone hand-editing apps.yaml for this meant it deliberately."""
        config_entries = [dict(w, source="config") for w in self.warranties_cfg]
        config_names = {w.get("name") for w in self.warranties_cfg}
        dashboard_entries = [dict(w, source="dashboard")
                             for w in self._load_dashboard_json("warranty_entries.json", [])
                             if w.get("name") not in config_names]
        return config_entries + dashboard_entries

    def _update_warranty_tracking(self, now):
        """Rolls the Sigen inverter's own daily battery charge/discharge
        counters into a persisted lifetime total, at day rollover --
        shared across every warranties: entry that opts into throughput
        tracking (throughput_cap_mwh set); everything else in the list
        is a plain calendar countdown needing no tracking at all.

        Reads the two daily sensors on EVERY tick (not just at the tick
        that notices the day has changed) and keeps whatever was last
        seen -- reading them fresh exactly at the rollover tick risks
        the sensors having already reset to the new day's ~0 by then
        (GridLock's own tick runs every 5 minutes, not exactly at
        midnight), silently losing that day's real total. The rollover
        uses whatever was captured on the last tick still within the
        old day instead."""
        if not self._all_warranties():
            return
        t = self.warranty_state.setdefault("_throughput", {})
        today_iso = now.date().isoformat()
        if t.get("day") is None:
            t["day"] = today_iso
        elif today_iso != t["day"]:
            last_charge = t.get("last_charge_reading")
            last_discharge = t.get("last_discharge_reading")
            if last_charge is not None:
                t["lifetime_charge_kwh"] = t.get("lifetime_charge_kwh", 0.0) + last_charge
            if last_discharge is not None:
                t["lifetime_discharge_kwh"] = t.get("lifetime_discharge_kwh", 0.0) + last_discharge
            t["day"] = today_iso
        charge_now = self.get_float_state(self.ent_daily_battery_charge, None)
        discharge_now = self.get_float_state(self.ent_daily_battery_discharge, None)
        if charge_now is not None:
            t["last_charge_reading"] = charge_now
        if discharge_now is not None:
            t["last_discharge_reading"] = discharge_now
        self._publish_warranties(now)
        self._save_json("warranty_state.json", self.warranty_state)

    def _publish_warranties(self, now):
        t = self.warranty_state.get("_throughput", {})
        # today's in-progress total isn't captured into the lifetime
        # figure until rollover (above) -- add whatever's been seen so
        # far today so the dashboard reads as "right now", not "as of
        # yesterday" for most of every day.
        lifetime_charge_kwh = t.get("lifetime_charge_kwh", 0.0) + (t.get("last_charge_reading") or 0.0)
        lifetime_discharge_kwh = t.get("lifetime_discharge_kwh", 0.0) + (t.get("last_discharge_reading") or 0.0)
        items = []
        for w in self._all_warranties():
            warranty_years = float(w.get("warranty_years", 10.0))
            install_date_str = w.get("install_date")
            years_remaining = None
            warranty_end_date = None
            if install_date_str:
                install_date = core_warranty.parse_install_date(install_date_str)
                if install_date is not None:
                    years_remaining = core_warranty.warranty_years_remaining(
                        install_date, warranty_years, now.date())
                    warranty_end_date = (install_date + timedelta(
                        days=warranty_years * 365.25)).isoformat()
                elif w.get("name", "?") not in self._warranty_date_warned:
                    self.log(f"warranties entry {w.get('name', '?')!r} has an install_date "
                             f"{install_date_str!r} that doesn't parse (use DD-MM-YYYY or "
                             "YYYY-MM-DD) — years_remaining will be unavailable for it.",
                             level="WARNING")
                    self._warranty_date_warned.add(w.get("name", "?"))
            entry = {"name": w.get("name", "Component"),
                     "source": w.get("source", "config"),
                     "install_date": install_date_str,
                     "warranty_years": warranty_years,
                     "warranty_end_date": warranty_end_date,
                     "years_remaining": round(years_remaining, 2) if years_remaining is not None else None}
            if "throughput_cap_mwh" in w:
                throughput_cap_mwh = float(w["throughput_cap_mwh"])
                pct_used = core_warranty.throughput_pct_used(lifetime_discharge_kwh, throughput_cap_mwh)
                cycles = core_warranty.equivalent_full_cycles(lifetime_discharge_kwh, self.battery_kwh)
                entry.update({
                    "lifetime_charge_kwh": round(lifetime_charge_kwh, 2),
                    "lifetime_discharge_kwh": round(lifetime_discharge_kwh, 2),
                    "throughput_used_mwh": round(
                        core_warranty.throughput_used_mwh(lifetime_discharge_kwh), 3),
                    "throughput_cap_mwh": throughput_cap_mwh,
                    "throughput_pct_used": round(pct_used, 1) if pct_used is not None else None,
                    "equivalent_full_cycles": round(cycles, 1) if cycles is not None else None,
                    "capacity_retention_pct": w.get("capacity_retention_pct")})
            items.append(entry)
        self.set_state("sensor.gridlock_warranties", state=str(len(items)),
                       attributes={"friendly_name": "GridLock Warranties",
                                   "icon": "mdi:shield-check-outline",
                                   "items": items})

    # ------------------------------------------------------------------
    # SAVING SESSIONS
    # ------------------------------------------------------------------
    def on_saving_event(self, entity, attribute, old, new, kwargs):
        self.check_and_join_sessions()

    def check_and_join_sessions(self):
        if self.get_state("input_boolean.gridlock_enable") == "off":
            return
        # Which join service exists depends on which entity naming was
        # actually discovered (gridlock.py's ent_saving_events discovery
        # tries the new "power_down" suffix first, falling back to the
        # old "saving_session" one) — picking the service by what was
        # actually found is more reliable than guessing/trying one and
        # catching a failure, since a missing-service call doesn't
        # necessarily raise a catchable Python exception through
        # AppDaemon's call_service.
        join_service = ("octopus_energy/join_octoplus_saving_session_event"
                        if self.ent_saving_events
                        and "_octoplus_saving_session_events" in self.ent_saving_events
                        else "octopus_energy/join_octoplus_power_down_session_event")
        # joined_events turned out not to be a reliable enough guard on
        # its own: checking against it (v3.14.0) still let the same batch
        # get joined+notified twice in practice, because the integration
        # can take longer to reflect a fresh join back into joined_events
        # than it takes for ent_saving_events to fire another state-
        # changed event (a second on_saving_event callback landing before
        # the first join has round-tripped). joined_session_codes is
        # GridLock's OWN persisted memory of what it has already
        # submitted — checked and updated synchronously in this same
        # call, so a second callback arriving microseconds later sees it
        # immediately, with no dependency on the integration's own
        # refresh timing at all.
        now = self.get_now()
        pruned = {}
        for code, end in self.joined_session_codes.items():
            try:
                if self._iso(end) > now - timedelta(days=1):
                    pruned[code] = end
            except (ValueError, TypeError):
                continue
        self.joined_session_codes = pruned
        already = (set(self.joined_session_codes) |
                  {ev.get("code") for ev in
                   self._attr_list(self.ent_saving_events, "joined_events")})
        changed = False
        for ev in self._attr_list(self.ent_saving_events, "available_events"):
            code = ev.get("code")
            if not code or code in already:
                continue
            already.add(code)
            self.log(f"Saving Session {code} found - auto-enrolling")
            self.call_service(
                join_service,
                target={"entity_id": self.ent_saving_events},
                event_code=code)
            start = ev.get("start", "")
            end = ev.get("end", "")
            rate = ev.get("octopoints_per_kwh", "?")
            plan_note = self._saving_session_plan_note(start, end)
            self._notify("GridLock: Saving Session joined",
                        f"Joined {start} – {end} at {rate} pts/kWh.{plan_note}")
            self._log_decision("Saving Session joined",
                              f"Joined {start} – {end} at {rate} pts/kWh")
            self.joined_session_codes[code] = end
            changed = True
        if changed:
            self._save_json("saving_session_state.json", self.joined_session_codes)

    def _auto_enroll_edf_flextras(self, kwargs):
        """Auto-enroll in EDF's own free-electricity loyalty perks, same
        "no cost, no downside, don't make the user do it by hand"
        reasoning as Saving Sessions' own auto-join above — confirmed
        directly against the integration's button.py that these three
        are plain opt-ins (join Flextras, register for Power Perks,
        claim the one-off joining bonus), not a financial commitment of
        any kind. Order matters: Power Perks registration only becomes
        possible once actually a Flextras member, so this checks and
        presses in dependency order rather than trying all three
        blindly. Idempotent by construction — each press is gated on the
        real underlying state actually still needing it, so a restart or
        a repeat poll never re-presses something already done, and a
        transient failure just retries next poll rather than being
        silently abandoned. Sunday Saver is deliberately not included
        here — see the discovery comment on ent_edf_power_perks_events
        for why the integration itself doesn't support joining it."""
        if self.get_state("input_boolean.gridlock_enable") == "off":
            return
        if not self.ent_edf_flextras_registered:
            return  # EDF integration not present at all -- nothing to do
        try:
            if (self.get_state(self.ent_edf_flextras_registered) != "on"
                    and self.ent_edf_flextras_join_button):
                self.call_service("button/press",
                                  target={"entity_id": self.ent_edf_flextras_join_button})
                self._log_decision("EDF Flextras joined",
                                  "Auto-enrolled — no cost, unlocks Power Perks free-electricity slots")
                return  # let the next poll see the new registered state before going further
            if (self.get_state(self.ent_edf_flextras_registered) == "on"
                    and self.ent_edf_power_perks_registered
                    and self.get_state(self.ent_edf_power_perks_registered) != "on"
                    and self.ent_edf_power_perks_button):
                self.call_service("button/press",
                                  target={"entity_id": self.ent_edf_power_perks_button})
                self._log_decision("EDF Power Perks registered",
                                  "Auto-enrolled — GridLock will now plan around announced free-electricity windows")
            claimed = self.get_state(self.ent_edf_flextras_bonus_hours, attribute="claimed") \
                if self.ent_edf_flextras_bonus_hours else None
            if (self.get_state(self.ent_edf_flextras_registered) == "on"
                    and not claimed and self.ent_edf_bonus_hours_button):
                self.call_service("button/press",
                                  target={"entity_id": self.ent_edf_bonus_hours_button})
                self._log_decision("EDF Flextras bonus hours claimed", "Auto-claimed the one-off joining bonus")
        except Exception as exc:  # noqa: BLE001 — best-effort, retried next poll
            self.log(f"EDF Flextras auto-enrollment failed: {exc!r}", level="WARNING")
        self._auto_book_edf_flextras()

    def _flextras_hour_value(self):
        """value(date, hour) -> pence a free hour then would save: the learned
        house use in that hour (heat pump and other circuits included) times
        the import rate at that time of day, from the tariff's current day.
        None if neither is known, so booking falls back to the fixed time."""
        tz = self._local_tz()
        rate_by_hour = {}
        try:
            windows = self.tariff_provider.import_windows() or []
        except Exception:  # noqa: BLE001 - no rates, no ranking
            windows = []
        base = self.get_now().astimezone(tz).replace(minute=0, second=0, microsecond=0)
        for h in range(48):
            t = base + timedelta(hours=h)
            if t.hour in rate_by_hour:
                continue
            for ws, we, rate in windows:
                if ws <= t < we:
                    rate_by_hour[t.hour] = float(rate)
                    break
        if len(rate_by_hour) < 24 or not self.load_provider:
            return None

        def value(date, hour):
            t = datetime.fromisoformat(f"{date}T{hour:02d}:00:00").replace(tzinfo=tz)
            kwh = self.load_provider.load_kwh(t) + self.load_provider.load_kwh(t + timedelta(minutes=30))
            return kwh * rate_by_hour[hour] * 100.0
        return value

    def _auto_book_edf_flextras(self):
        """Spend unbooked Flextras free hours: book them on the weekend days EDF
        is offering (core/flextras.py picks which). Once booked they come
        back as free windows on the free-session events entity and the plan
        uses them. Off from the dashboard's EDF perks card."""
        if not self.ent_edf_flextras_hours:
            return
        cfg = core_flextras.clean_settings(self._load_dashboard_json("edf_flextras_settings.json", {}))
        if not cfg["auto_book"]:
            return
        try:
            left = int(math.floor(float(self.get_state(self.ent_edf_flextras_hours)) + 1e-6))
        except (TypeError, ValueError):
            return
        attrs = self.get_state(self.ent_edf_flextras_hours, attribute="all") or {}
        attrs = attrs.get("attributes") or {}
        value_fn = self._flextras_hour_value() if cfg["mode"] == "best" else None
        # What it would book with a few hours in hand, for the dashboard, so
        # the choice can be checked before any hours arrive.
        preview = core_flextras.pick_hours(PREVIEW_FLEXTRAS_HOURS, attrs.get("bookable_days"),
                                           attrs.get("booked_hours"), cfg["start"], value_fn)
        self._flextras_preview = [{"hour": h, "saving_p": (round(value_fn(h[:10], int(h[11:13])), 1)
                                                         if value_fn else None)} for h in preview]
        if left <= 0:
            return
        hours = core_flextras.pick_hours(left, attrs.get("bookable_days"), attrs.get("booked_hours"),
                                         cfg["start"], value_fn)
        if not hours:
            return
        now = self.get_now()
        last = self._flextras_last_try
        if last and last[1] == hours and now - last[0] < core_flextras.RETRY_AFTER:
            return
        self._flextras_last_try = (now, hours)
        try:
            self.call_service("edfenergy_uk/book_flextras_hours", hours=hours, mode="add")
        except Exception as exc:  # noqa: BLE001 - older integration name, then give up till the retry
            try:
                self.call_service("edf_energy/book_flextras_hours", hours=hours, mode="add")
            except Exception as exc2:  # noqa: BLE001
                self.log(f"EDF Flextras booking failed: {exc!r} / {exc2!r}", level="WARNING")
                return
        self._log_decision("EDF Flextras hours booked",
                           f"{len(hours)} free hour{'s' if len(hours) != 1 else ''}: "
                           + ", ".join(hours) + " -- the plan will charge into them")

    def _saving_session_plan_note(self, start, end):
        """Best-effort: solve a fresh plan and report how much battery
        it currently expects to use across this specific session's own
        window, so the join notification says something concrete
        rather than just the raw times/rate. This runs off an HA event
        (available_events updating), not the regular tick, so anything
        going wrong here must never affect the join itself (already
        submitted by the caller above) — only the notification text."""
        try:
            window_start, window_end = self._iso(start), self._iso(end)
            now = self.get_now()
            soc0 = self.get_float_state(self.ent_soc, 50.0)
            slots = self.build_slots(now)
            result = self._solve_plan(slots, soc0, now)
            if result.infeasible:
                return ""
            battery_kwh = sum(
                c["battery_kwh"] for i, c in enumerate(result.cost_trace)
                if window_start <= slots[i]["start"] < window_end)
            if battery_kwh <= 0:
                return ""
            pct = battery_kwh / self.battery_kwh * 100.0
            return f" Plan currently expects to discharge ~{pct:.0f}% of the battery during this window."
        except Exception as exc:  # noqa: BLE001 -- notification content only
            self.log(f"Saving Session plan note failed: {exc!r}", level="WARNING")
            return ""

    def active_saving_session(self, now):
        for ev in self._attr_list(self.ent_saving_events, "joined_events"):
            try:
                if self._iso(ev["start"]) <= now < self._iso(ev["end"]):
                    return ev
            except (KeyError, ValueError):
                continue
        return None

    # ------------------------------------------------------------------
    # SSEN / CARBON / STORM
    # ------------------------------------------------------------------
    def parse_ssen(self, data):
        local = [f for f in data.get("faults", [])
                 if any(postcode_matches(self.ssen_postcode, area)
                        for area in (f.get("affectedAreas") or []))]
        planned = [f for f in local if f.get("type") == "PSI"]
        return {"local": len(local), "planned": len(planned),
                "severe": data.get("severeWeather") is not None,
                "faults": [{"ref": f.get("reference"),
                            "type": f.get("type"),
                            "restore": f.get("estimatedRestorationTimeUtc")}
                           for f in local]}

    def _notify_settings(self):
        return core_summary.clean_settings(self._load_dashboard_json("notify_settings.json", {}))

    def _phone_service(self):
        """The phone GridLock notifies: the dashboard's choice, else apps.yaml's."""
        return self._notify_settings()["service"] or self.notify_service

    def _notify(self, title, message):
        self.call_service("persistent_notification/create",
                          title=title, message=message)
        service = self._phone_service()
        if service and self._notify_settings()["alerts"]:
            try:
                self.call_service(service.replace(".", "/", 1),
                                  title=title, message=message)
            except Exception as exc:  # noqa: BLE001 — a bad notify_service shouldn't break the tick
                self.log(f"notify_service call failed: {exc!r}", level="WARNING")

    def _evening_summary_check(self, kwargs):
        """Once a day at the dashboard's chosen time: today and tonight's plan
        to the phone (core/daily_summary.py)."""
        cfg = self._notify_settings()
        service = cfg["service"] or self.notify_service
        now = self.get_now().astimezone(self._local_tz())
        if not cfg["summary"] or not service or now.strftime("%H:%M") < cfg["summary_time"]:
            return
        state = self._load_json("notify_state.json", {})
        if state.get("summary_day") == now.date().isoformat():
            return
        state["summary_day"] = now.date().isoformat()
        self._save_json("notify_state.json", state)
        try:
            title, message = core_summary.compose(*self._summary_figures(now))
            self.call_service(service.replace(".", "/", 1), title=title, message=message)
            self.log(f"Evening summary sent: {message!r}")
        except Exception as exc:  # noqa: BLE001 - tried again tomorrow
            self.log(f"Evening summary failed: {exc!r}", level="WARNING")

    def _summary_figures(self, now):
        """(today, tonight, tomorrow) for core_summary.compose, from what the
        engine has already published."""
        tz = self._local_tz()
        today = {"cost_gbp": self.get_float_state("sensor.gridlock_calculated_net_cost_today", None),
                 "saved_gbp": self.get_state("sensor.gridlock_savings", attribute="today"),
                 "solar_kwh": self._read_pv_counter()}
        days = core_cop.summarise(self._cop_ledger, now.date(), self._cop_settings(), show_days=1)["days"]
        if days and days[-1]["date"] == now.date().isoformat() and days[-1]["cop"] is not None:
            today.update(cop=days[-1]["cop"], heat_kwh=days[-1]["heat_kwh"], hp_elec_kwh=days[-1]["elec_kwh"])
        table = self.get_state("sensor.gridlock_soc_forecast", attribute="plan_table") or {}
        tonight = core_summary.plan_tonight(table.get("columns"), table.get("rows"))
        hhmm = lambda iso: self._iso(iso).astimezone(tz).strftime("%H:%M")  # noqa: E731
        try:
            for z in self.get_state("sensor.gridlock_gridwarm", attribute="zones") or []:
                d = z.get("dhw") or {}
                if z.get("is_tank") and d.get("window_start") and d.get("status") in ("waiting", "running"):
                    if self._iso(d["window_start"]) - now < timedelta(hours=14):
                        tonight.update(dhw_from=hhmm(d["window_start"]), dhw_to=hhmm(d["window_end"]),
                                       dhw_temp=d.get("daily_target"))
            sh = self.get_state("sensor.gridlock_gridwarm", attribute="space_heating_settings") or {}
            if sh.get("night_setback_enabled") in (True, "true") and sh.get("night_setback_window"):
                tonight.update(setback_temp=sh.get("night_setback_temp"),
                               setback_from=str(sh["night_setback_window"]).split("-")[0])
        except (TypeError, ValueError, KeyError):
            pass
        tomorrow_day = (now + timedelta(days=1)).date()
        solar = sum(v for t, v in self._planning_pv_curve(now).items()
                    if t.astimezone(tz).date() == tomorrow_day)
        return today, tonight, {"solar_kwh": solar if solar > 0 else None}

    def _thermal_derate_factor(self):
        """Scale factor (1.0 = full rate) applied to charge/discharge
        commands based on live inverter temperature — heat in power
        electronics scales roughly with current², so a lower commanded
        rate genuinely reduces heat generation. Full rate below 60°C,
        tapering linearly to 25% by 75°C, holding at 25% above that."""
        temp = self.get_float_state(self.ent_inverter_temp, None)
        if temp is None or temp < 60:
            return 1.0
        if temp >= 75:
            return 0.25
        return 1.0 - (temp - 60) / 15 * 0.75

    def poll_ssen(self, kwargs):
        try:
            req = urllib.request.Request(
                self.ssen_url, headers={"User-Agent": "GridLock/3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)
        except Exception as exc:  # noqa: BLE001 — network is best-effort
            self.log(f"SSEN poll failed: {exc!r}", level="WARNING")
            return
        prev = self.ssen_state
        self.ssen_state = self.parse_ssen(data)
        self.set_state("sensor.gridlock_ssen_local_outages",
                       state=str(self.ssen_state["local"]),
                       attributes={"friendly_name": "SSEN Outages (local)",
                                   "icon": "mdi:transmission-tower-off",
                                   "planned": self.ssen_state["planned"],
                                   "network_severe_weather": self.ssen_state["severe"],
                                   "faults": self.ssen_state["faults"]})
        if bool(self.ssen_state["local"]) != bool(prev["local"]):
            self.tick({})
        if self.ssen_state["planned"] and not prev["planned"]:
            # Say what Storm Watch actually decided (the tick above has just
            # weighed it), not a fixed "will hold at 100%" sent before any
            # decision -- it usually finds enough already banked.
            if self._prev_storm_reserve_sufficient:
                outcome = ("You already have enough charge banked to cover the estimated outage, "
                           "so the battery carries on as normal.")
            else:
                outcome = ("Storm Watch is keeping charge in the battery to cover the estimated "
                           "outage, and will release it once the cut has passed.")
            restore = next((f.get("restore") for f in self.ssen_state["faults"]
                            if f.get("type") == "PSI" and f.get("restore")), None)
            self._notify("GridLock: SSEN planned power cut",
                         f"SSEN lists a planned interruption for {self.ssen_postcode}"
                         + (f" (power back by {restore})" if restore else "") + ". " + outcome)

    def poll_axle(self, kwargs):
        """Fetch the Axle event schedule (see core/axle.py). No API key on
        the dashboard means Axle is off: no request, no events."""
        cfg = core_axle.clean_settings(self._load_dashboard_json("axle_settings.json", {}))
        self._axle_rate = cfg["rate_gbp"]
        now = self.get_now()
        if not cfg["api_key"]:
            self._axle_error = None
            self._set_axle_events([], now)
            self.publish_axle_status(cfg)
            return
        try:
            req = urllib.request.Request(core_axle.API_URL, headers={
                "Authorization": f"Bearer {cfg['api_key']}",
                "Accept": "application/json", "User-Agent": "GridLock/3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                body = resp.read()
            data = json.loads(body) if body.strip() else None
        except urllib.error.HTTPError as exc:
            self._axle_error = ("Axle rejected the API key" if exc.code in (401, 403)
                                else f"Axle returned HTTP {exc.code}")
            self.log(f"Axle poll failed: {self._axle_error}", level="WARNING")
            self.publish_axle_status(cfg)
            return
        except Exception as exc:  # noqa: BLE001 — network is best-effort
            self._axle_error = "Couldn't reach Axle"
            self.log(f"Axle poll failed: {exc!r}", level="WARNING")
            self.publish_axle_status(cfg)
            return
        self._axle_error = None
        self._axle_last_poll = now.isoformat()
        events = core_axle.parse_events(data, now)
        # The API describes the *next* event; one already under way is kept
        # to its end even if it drops out of the response — Axle is
        # commanding the battery through it regardless.
        running = core_axle.event_at(self._axle_events, now)
        if running and running not in events:
            events = sorted(events + [running])
        for start, end, kind in events:
            if (start, end, kind) not in self._axle_events:
                what = ("export: GridLock will have the battery charged and export at full rate"
                        if kind == "export" else "import: GridLock will charge the battery from the grid")
                self._notify("GridLock: Axle grid event",
                             f"{start.astimezone().strftime('%a %H:%M')}–"
                             f"{end.astimezone().strftime('%H:%M')} {what} "
                             f"({cfg['rate_gbp'] * 100:.0f}p/kWh).")
        self._set_axle_events(events, now)
        self.publish_axle_status(cfg)

    def _set_axle_events(self, events, now):
        events = [ev for ev in events if ev[1] > now]
        if events == self._axle_events:
            return
        self._axle_events = events
        self._save_json("axle_events.json", core_axle.to_json(events))
        self.tick({})

    def publish_axle_status(self, cfg):
        """sensor.gridlock_axle for the dashboard card — never the key."""
        now = self.get_now()
        running = core_axle.event_at(self._axle_events, now)
        upcoming = [ev for ev in self._axle_events if ev[0] > now]
        if not cfg["api_key"]:
            state = "Off"
        elif self._axle_error:
            state = "Error"
        elif running:
            state = "Event now"
        elif upcoming:
            state = "Scheduled"
        else:
            state = "No events"
        self.set_state("sensor.gridlock_axle", state=state, attributes={
            "friendly_name": "GridLock Axle Events", "icon": "mdi:transmission-tower-export",
            "enabled": bool(cfg["api_key"]), "rate_gbp": cfg["rate_gbp"],
            "events": core_axle.to_json(self._axle_events),
            "error": self._axle_error, "last_poll": self._axle_last_poll})

    # ------------------------------------------------------------------
    # AUTHO SOLAR (see core/autho_solar.py)
    # ------------------------------------------------------------------
    def _autho_request(self, method, path, body=None):
        cfg = self._autho_cfg
        data = json.dumps(body).encode() if body is not None else None
        req = urllib.request.Request(f"{cfg['url']}{path}", data=data, method=method, headers={
            "Authorization": f"Bearer {cfg['api_key']}", "Accept": "application/json",
            "Content-Type": "application/json", "User-Agent": "GridLock/3"})
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read()
        return json.loads(raw) if raw.strip() else None

    def poll_autho_solar(self, kwargs):
        """Find the site, send queued half-hours, fetch the forecast."""
        self._autho_cfg = cfg = core_autho.clean_settings(self._load_dashboard_json("autho_solar_settings.json", {}))
        now = self.get_now()
        if cfg["mode"] == "off":
            self._autho_error = None
            self._autho_forecast, self._autho_site = {}, None
            self.publish_autho_status(now)
            return
        try:
            self._autho_sites = [{"id": s.get("id"), "name": s.get("name")}
                                 for s in (self._autho_request("GET", "/api/sites") or {}).get("sites", [])]
            self._autho_site = core_autho.pick_site(self._autho_sites, cfg["site_id"])
            if not self._autho_site:
                raise ValueError("No site on this Autho Solar account yet")
            site_id = self._autho_site["id"]
            queue = self._autho_state["queue"]
            while queue:
                batch = queue[:500]
                try:
                    self._autho_request("POST", f"/api/sites/{site_id}/actuals", {"readings": batch})
                except urllib.error.HTTPError as exc:
                    if exc.code != 400:
                        raise
                    # The service refused the batch's contents (not a network or
                    # key problem): drop it rather than retrying it forever.
                    self.log(f"Autho Solar refused {len(batch)} readings: {exc.read()[:200]!r}", level="WARNING")
                del queue[:len(batch)]
                self._save_json("autho_solar_state.json", self._autho_state)
            if self._autho_state.get("relearn"):
                # Readings were re-sent (PV counter backfill): Autho Solar keeps
                # what it first learned from each until told to start again.
                self._autho_request("POST", f"/api/sites/{site_id}/reset-learning")
                self._autho_state.pop("relearn", None)
                self._save_json("autho_solar_state.json", self._autho_state)
                self.log("Autho Solar re-learned the roof from the re-sent readings")
            body = self._autho_request("GET", f"/api/sites/{site_id}/forecast?hours=96")
            self._autho_forecast, self._autho_issued = core_autho.parse_forecast(body)
            self._autho_fetched = now
            self._autho_error = None
        except urllib.error.HTTPError as exc:
            self._autho_error = ("Autho Solar rejected the API key" if exc.code in (401, 403)
                                 else f"Autho Solar returned HTTP {exc.code}")
            self.log(f"Autho Solar poll failed: {self._autho_error}", level="WARNING")
        except ValueError as exc:
            self._autho_error = str(exc)
        except Exception as exc:  # noqa: BLE001 - network is best-effort; Solcast carries on
            self._autho_error = "Couldn't reach Autho Solar"
            self.log(f"Autho Solar poll failed: {exc!r}", level="WARNING")
        self.publish_autho_status(now)

    def _autho_usable(self, now):
        return bool(self._autho_forecast) and core_autho.is_fresh(self._autho_issued, self._autho_fetched, now)

    def _planning_source(self, now):
        if self._autho_cfg["mode"] == "plan" and self._autho_usable(now):
            return "autho_" + self._autho_cfg["plan_case"]
        return "solcast"

    def _planning_pv_curve(self, now):
        """The PV forecast the battery plan uses: Solcast (with its learned
        correction), or Autho Solar in plan mode while its forecast is fresh."""
        solcast = self.forecast_provider.pv_curve()
        if self._planning_source(now) == "solcast":
            return solcast
        return core_autho.planning_curve(self._autho_forecast, self._autho_cfg["plan_case"], solcast)

    def _read_pv_counter(self):
        """PV energy today in kWh, or None if there's no counter right now."""
        v = self.get_float_state(self.ent_pv_energy, None) if self.ent_pv_energy else None
        if v is None or v < 0:
            return None
        unit = str(self.get_state(self.ent_pv_energy, attribute="unit_of_measurement") or "kWh").strip().lower()
        return v / 1000.0 if unit == "wh" else v

    def _pv_counter_step(self, now, counter):
        """kWh the counter says was made since the last tick (None on the
        first reading, after a gap, or with no counter)."""
        last, self._pv_counter_last = self._pv_counter_last, None
        if counter is None:
            return None
        if last is None or not (timedelta(0) < now - last[0] <= core_autho.METER_MAX_GAP):
            self._pv_counter_last = (now, counter)
            return None
        kwh, base = core_autho.counter_step(last[1], counter, now, self._local_tz())
        self._pv_counter_last = (now, base)
        return kwh

    def _pv_counter_backfill(self, kwargs):
        """Once: rebuild the half-hours Autho Solar learned from, and Solcast's
        learned correction, from the PV energy counter's history (they were
        counted from the live power reading, which misses weak light)."""
        state = self._autho_state
        if not self.ent_pv_energy or state.get("meter_backfill") == PV_COUNTER_BACKFILL:
            return
        now = self.get_now()
        start = now - timedelta(days=PV_COUNTER_BACKFILL_DAYS)
        try:
            hist = self.get_history(entity_id=self.ent_pv_energy, start_time=start, end_time=now,
                                    no_attributes=True) or []
        except Exception as exc:  # noqa: BLE001 - retried at the next start
            self.log(f"PV counter backfill: history fetch failed ({exc!r})", level="WARNING")
            return
        unit = str(self.get_state(self.ent_pv_energy, attribute="unit_of_measurement") or "kWh").strip().lower()
        points = []
        for s in (hist[0] if hist else []):
            try:
                t = s["last_changed"]
                t = t if hasattr(t, "isoformat") else datetime.fromisoformat(str(t))
                v = float(s["state"])
            except (KeyError, TypeError, ValueError):
                continue
            points.append((t, v / 1000.0 if unit == "wh" else v))
        if len(points) < 10:
            self.log("PV counter backfill: not enough history yet", level="WARNING")
            return
        series = core_autho.counter_series(points, self._local_tz(), until=now)
        sent = 0
        if self._autho_cfg["mode"] != "off":
            sent = core_autho.backfill_from_counter(state, series, points[0][0], now)
            state["relearn"] = True
        first_hour = points[0][0].astimezone(timezone.utc).replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
        hours = core_autho.energy_by_period(series, first_hour, now.astimezone(timezone.utc), timedelta(hours=1))
        changed = self.forecast_provider.replace_actuals(hours)
        state["meter_backfill"] = PV_COUNTER_BACKFILL
        self._save_json("autho_solar_state.json", state)
        self.log(f"PV counter backfill from {self.ent_pv_energy}: {sent} half-hours re-sent to Autho Solar, "
                 f"{changed} hours of Solcast correction rebuilt")

    def _autho_tick(self, now, pv_kw, pv_counter=None):
        """Every tick: this half-hour's generation, the evening snapshot of
        tomorrow's forecasts, and scoring finished days."""
        if self._autho_cfg["mode"] == "off":
            self._autho_last_sample = None
            return
        state = self._autho_state
        # The last sample time lives in the saved state too, so a restart
        # mid half-hour carries on counting it rather than starting over
        # (add_sample ignores gaps longer than 10 minutes).
        if self._autho_last_sample is None and state.get("last_sample"):
            try:
                self._autho_last_sample = datetime.fromisoformat(state["last_sample"])
            except (TypeError, ValueError):
                pass
        last, self._autho_last_sample = self._autho_last_sample, now
        state["last_sample"] = now.isoformat()
        dt_h = (now - last).total_seconds() / 3600.0 if last else 0.0
        if pv_counter is not None:
            # The counter's half-hours; drop any power-reading half-hour in
            # progress so it can't be sent later over the counter's figure.
            state["accum"] = None
            changed = core_autho.add_meter_reading(state, now, pv_counter, self._local_tz())
        else:
            changed = core_autho.add_sample(state, now, pv_kw, dt_h)
        curves = {"solcast_raw": self.forecast_provider.raw_curve(),
                  "solcast_corrected": self.forecast_provider.pv_curve()}
        if self._autho_usable(now):
            for case in ("p50", "p10", "p90"):
                curves[f"autho_{case}"] = {t: v[case] for t, v in self._autho_forecast.items()}
        changed |= core_autho.take_snapshot(state, now, curves)
        before = len(state["history"])
        core_autho.roll_days(state, now)
        self._save_json("autho_solar_state.json", state)  # every tick: keeps the running half-hour
        if changed or len(state["history"]) != before:
            self.publish_autho_status(now)

    def publish_autho_status(self, now):
        """sensor.gridlock_autho_solar for the Solar tab -- never the key."""
        cfg = self._autho_cfg
        if cfg["mode"] == "off":
            state = "Off"
        elif self._autho_error:
            state = "Error"
        else:
            state = "Planning" if self._planning_source(now) != "solcast" else "Comparing"

        def day_totals(curve):
            out = {}
            for t, v in curve.items():
                d = t.astimezone(timezone.utc).date().isoformat()
                out[d] = out.get(d, 0.0) + v
            return {d: round(v, 2) for d, v in sorted(out.items())[:3]}

        upcoming = {"solcast_raw": day_totals(self.forecast_provider.raw_curve()),
                    "solcast_corrected": day_totals(self.forecast_provider.pv_curve())}
        if self._autho_forecast:
            for case in ("p50", "p10", "p90"):
                upcoming[f"autho_{case}"] = day_totals({t: v[case] for t, v in self._autho_forecast.items()})
        hist = self._autho_state["history"]

        def drop_none(v):
            # A None nested in state attributes has broken the whole dict before.
            if isinstance(v, dict):
                return {k: drop_none(x) for k, x in v.items() if x is not None}
            if isinstance(v, list):
                return [drop_none(x) for x in v if x is not None]
            return v

        self.set_state("sensor.gridlock_autho_solar", state=state, attributes={
            "friendly_name": "GridLock Autho Solar", "icon": "mdi:solar-power-variant-outline",
            "mode": cfg["mode"], "plan_case": cfg["plan_case"], "url": cfg["url"],
            "site": drop_none(self._autho_site or {}), "sites": drop_none(self._autho_sites),
            "error": self._autho_error, "plan_source": self._planning_source(now),
            "last_fetch": self._autho_fetched.isoformat() if self._autho_fetched else None,
            "issued_at": self._autho_issued.isoformat() if self._autho_issued else None,
            "queued": len(self._autho_state["queue"]),
            "upcoming": upcoming, "history": drop_none(hist[-60:]),
            "summary": drop_none(core_autho.summarise(hist))})

    def _agile_slot_key(self, dt):
        dt = dt.astimezone(timezone.utc)
        minute = 30 if dt.minute >= 30 else 0
        return dt.replace(minute=minute, second=0, microsecond=0).strftime("%Y-%m-%dT%H:%M:%SZ")

    def _agile_rate_for(self, dt):
        return self.agile_rates.get(self._agile_slot_key(dt))

    def _find_active_kraken_products(self, *, api_base, products_query, name_match, log_label):
        """Any Kraken-platform brand's public product list, filtered to
        whatever's genuinely live right now — Octopus and EDF both run on
        the same underlying Kraken billing platform (confirmed directly:
        api.edfgb-kraken.energy mirrors api.octopus.energy's exact
        schema), no auth needed for either. More than one product can
        match and be active at once during a rollover — confirmed live:
        EDF ran "Go Electric 12m v2" alongside "Go Electric 18m" during
        one transition, then replaced both with "12m v3" and "18m v2" at
        the exact same launch timestamp shortly after, with genuinely
        different real day rates between the two terms (not a rounding
        difference — 38.19p vs 36.19p). There's no reliable field marking
        one as "the" headline product, so every currently-active match is
        returned rather than guessing at one — callers decide how to use
        them (Agile has never actually had two live at once, so takes the
        most-recently-launched; EDF GoElectric shows one row per term
        rather than silently picking a term-length for you)."""
        try:
            req = urllib.request.Request(
                f"{api_base}/products/?{products_query}",
                headers={"User-Agent": "GridLock/3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                products = json.load(resp).get("results", [])
        except Exception as exc:  # noqa: BLE001 — network is best-effort
            self.log(f"{log_label} product list fetch failed: {exc!r}", level="WARNING")
            return []
        now = self.get_now()
        return [p for p in products
                if name_match in (p.get("full_name") or "")
                and self._iso(p["available_from"]) <= now
                and (not p.get("available_to") or self._iso(p["available_to"]) > now)]

    def _fetch_kraken_tariff_rates(self, *, api_base, code, region, log_label):
        """Real rate/standing-charge records for one specific product code
        + region — both looked up live every poll rather than assumed,
        same "don't guess at something checkable" discipline as
        everywhere else real money is on the line in this codebase.
        Returns (rate_records, standing_records) raw from the API, or
        (None, None) on failure — callers do their own post-processing
        since Octopus Agile (half-hourly bands) and EDF GoElectric (wide
        day/off-peak bands) suit different shapes downstream."""
        try:
            now = self.get_now()
            tariff_code = f"E-1R-{code}-{region}"
            period_from = (now - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
            period_to = (now + timedelta(days=2)).strftime("%Y-%m-%dT00:00:00Z")
            base = f"{api_base}/products/{code}/electricity-tariffs/{tariff_code}"
            rates_req = urllib.request.Request(
                f"{base}/standard-unit-rates/?period_from={period_from}&period_to={period_to}",
                headers={"User-Agent": "GridLock/3"})
            with urllib.request.urlopen(rates_req, timeout=15) as resp:
                rates = json.load(resp).get("results", [])
            standing_req = urllib.request.Request(
                f"{base}/standing-charges/?period_from={period_from}&period_to={period_to}",
                headers={"User-Agent": "GridLock/3"})
            with urllib.request.urlopen(standing_req, timeout=15) as resp:
                standing = json.load(resp).get("results", [])
            return rates, standing
        except Exception as exc:  # noqa: BLE001 — network is best-effort
            self.log(f"{log_label} rate poll failed: {exc!r}", level="WARNING")
            return None, None

    def poll_agile_rates(self, kwargs):
        candidates = self._find_active_kraken_products(
            api_base="https://api.octopus.energy/v1",
            products_query="is_variable=true&brand=OCTOPUS_ENERGY",
            name_match="Agile Octopus", log_label="Agile")
        if not candidates:
            self.log("Agile poll: no currently-active Agile product found", level="WARNING")
            return
        product = max(candidates, key=lambda p: self._iso(p["available_from"]))
        rates, standing = self._fetch_kraken_tariff_rates(
            api_base="https://api.octopus.energy/v1", code=product["code"],
            region=self.agile_region, log_label="Agile")
        if rates is None:
            return
        self.agile_rates = {
            self._agile_slot_key(self._iso(r["valid_from"])): r["value_inc_vat"] / 100.0
            for r in rates if r.get("valid_from") and r.get("value_inc_vat") is not None
        }
        if standing and standing[0].get("value_inc_vat") is not None:
            self.agile_standing_gbp = standing[0]["value_inc_vat"] / 100.0
        self._schedule_ev_agile_charge()

    def _is_on_agile_import(self):
        """Whether the account is genuinely ON Agile import right now, not
        just that agile_region is set (that also drives the "what-if"
        comparison row for accounts on a different real tariff)."""
        if not self.ent_import_rate:
            return False
        for attr in ("tariff", "tariff_code"):
            code = self.get_state(self.ent_import_rate, attribute=attr)
            if code and "AGILE" in str(code).upper():
                return True
        return False

    def _ev_schedule_settings(self):
        """apps.yaml's ev_daily_charge_hours/ev_high_price_notify_p are
        only the fallback default — a value saved from the dashboard's
        own EV Charging card (ev_schedule_settings.json, written by the
        web UI, no apps.yaml edit or add-on restart needed) wins if
        present. Re-read fresh every call, same pattern as
        _all_warranties(), so a dashboard change shows up on the next
        poll rather than only after a restart."""
        dash = self._load_dashboard_json("ev_schedule_settings.json", {})
        try:
            hours = float(dash.get("daily_charge_hours", self.ev_charge_hours_cfg) or 0)
        except (TypeError, ValueError):
            hours = self.ev_charge_hours_cfg
        try:
            notify_p = float(dash.get("high_price_notify_p", self.ev_high_price_notify_p_cfg))
        except (TypeError, ValueError):
            notify_p = self.ev_high_price_notify_p_cfg
        return hours, notify_p

    def _schedule_ev_agile_charge(self):
        """Find the cheapest contiguous ev_charge_hours window in the real
        published Agile rates and write it onto the Hypervolt's own daily
        schedule (see ev_charge_hours_cfg's own comment for why this
        exists and why it doesn't use Hypervolt's "Set Schedule"
        service). Always schedules the cheapest window it can find, even
        on a genuinely expensive day (e.g. a low-wind stretch where even
        the best 6h averages 30p) — the car still needs its charge every
        day regardless, so this never silently skips a day. A price
        notify threshold flags those days instead, so you can step in
        manually if you'd genuinely rather skip one."""
        ev_charge_hours, ev_high_price_notify_p = self._ev_schedule_settings()
        if not (ev_charge_hours and self._is_on_agile_import()):
            return
        rates_by_start = {self._iso(k): v for k, v in self.agile_rates.items()}
        result = find_cheapest_window(rates_by_start, ev_charge_hours, SLOT_MIN)
        if result is None:
            self.log("EV Agile scheduling: no contiguous window found in published rates",
                     level="WARNING")
            return
        best_start, best_end, best_avg = result
        if (best_start, best_end) == self._ev_scheduled_window:
            return  # already set to this exact window -- don't hammer the charger's API
        local_start, local_end = best_start.astimezone(), best_end.astimezone()
        try:
            self.call_service("time/set_value", target={"entity_id": self.ent_ev_schedule_start},
                               time=local_start.strftime("%H:%M:%S"))
            self.call_service("time/set_value", target={"entity_id": self.ent_ev_schedule_end},
                               time=local_end.strftime("%H:%M:%S"))
            self.call_service("text/set_value", target={"entity_id": self.ent_ev_schedule_days},
                               value="")  # blank = every day, matching this schedule's own default
            self.call_service("button/press", target={"entity_id": self.ent_ev_schedule_apply})
        except Exception as exc:  # noqa: BLE001 — best-effort, retried next poll
            self.log(f"EV Agile scheduling: failed to apply schedule: {exc!r}", level="WARNING")
            return
        self._ev_scheduled_window = (best_start, best_end)
        avg_p = best_avg * 100
        self._log_decision(
            "EV Agile Charge Scheduled",
            f"Cheapest {ev_charge_hours:.0f}h window found: "
            f"{local_start.strftime('%H:%M')}–{local_end.strftime('%H:%M')} at {avg_p:.1f}p/kWh avg")
        if avg_p > ev_high_price_notify_p:
            self._notify(
                "GridLock: expensive EV charge window today",
                f"No genuinely cheap Agile window today — the cheapest "
                f"{ev_charge_hours:.0f}h block available averages {avg_p:.1f}p/kWh "
                f"({local_start.strftime('%H:%M')}–{local_end.strftime('%H:%M')}). "
                "Charging anyway so the car doesn't go short — step in manually on the "
                "Hypervolt app if you'd rather skip today.")

    def poll_edf_goelec_rates(self, kwargs):
        """EDF GoElectric — same Kraken platform as Agile above, but a
        fixed-term product (a day/off-peak split over wide bands, not
        half-hourly), so kept as a proper (start, end, rate) window list
        per term.py for core_slots.rate_at() rather than Agile's per-
        half-hour-slot dict — that also means it gets the same "repeat
        the prior day once real data runs out" fallback rate_at() already
        has, for free. Keyed by term length (see
        _find_active_kraken_products) since more than one term can be
        live with genuinely different real rates at once."""
        candidates = self._find_active_kraken_products(
            api_base="https://api.edfgb-kraken.energy/v1",
            products_query="brand=EDF", name_match="Go Electric", log_label="EDF GoElectric")
        if not candidates:
            self.log("EDF GoElectric poll: no currently-active product found", level="WARNING")
            return
        products = {}
        for p in candidates:
            rates, standing = self._fetch_kraken_tariff_rates(
                api_base="https://api.edfgb-kraken.energy/v1", code=p["code"],
                region=self.agile_region, log_label="EDF GoElectric")
            if rates is None:
                continue
            windows = [(self._iso(r["valid_from"]), self._iso(r["valid_to"]), r["value_inc_vat"] / 100.0)
                       for r in rates if r.get("valid_from") and r.get("valid_to")
                       and r.get("value_inc_vat") is not None]
            standing_gbp = (standing[0]["value_inc_vat"] / 100.0
                             if standing and standing[0].get("value_inc_vat") is not None else 0.0)
            term = p.get("term")
            label = f"{term}m" if term else p["code"]
            launched = self._iso(p["available_from"])
            if label not in products or launched > products[label]["launched"]:
                products[label] = {"windows": windows, "standing_gbp": standing_gbp, "launched": launched}
        self.edf_goelec_products = products

    def _octopus_get(self, url):
        req = urllib.request.Request(url, headers={"User-Agent": "GridLock/3"})
        with urllib.request.urlopen(req, timeout=15) as resp:
            return json.load(resp)

    def poll_octopus_compare_rates(self, kwargs):
        """Real prices for the Octopus tariffs in the comparison (see
        core/octopus_compare.py), replacing hand-typed figures."""
        now = self.get_now()
        api = core_octopus.API
        try:
            products = self._octopus_get(f"{api}/products/?is_variable=true&is_business=false&page_size=200")["results"]
        except Exception as exc:  # noqa: BLE001 - network is best-effort
            self.log(f"Octopus product list fetch failed: {exc!r}", level="WARNING")
            return
        try:
            tz = ZoneInfo(self.get_timezone())
        except Exception:  # noqa: BLE001
            tz = ZoneInfo("Europe/London")
        found = {}
        period_from = (now - timedelta(days=1)).strftime("%Y-%m-%dT00:00:00Z")
        period_to = (now + timedelta(days=3)).strftime("%Y-%m-%dT00:00:00Z")
        for name in core_octopus.FAMILIES:
            product = core_octopus.pick_product(products, name, now)
            if not product:
                continue
            try:
                detail = self._octopus_get(f"{api}/products/{product['code']}/")
                kind, tariff = core_octopus.region_tariff(detail, self.agile_region)
                if not tariff:
                    continue
                if kind == "single":
                    recs = self._octopus_get(core_octopus.link(tariff, "standard_unit_rates")
                                             + f"?period_from={period_from}&period_to={period_to}")["results"]
                    windows = core_octopus.windows_from_records(recs)
                else:
                    windows = core_octopus.windows_from_clock(
                        core_octopus.night_window(detail.get("description")),
                        tariff["day_unit_rate_inc_vat"] / 100.0, tariff["night_unit_rate_inc_vat"] / 100.0,
                        now.astimezone(tz).date(), 3, tz)
                standing = core_octopus.standing_gbp(
                    self._octopus_get(core_octopus.link(tariff, "standing_charges")
                                      + f"?period_from={period_from}")["results"])
            except Exception as exc:  # noqa: BLE001 - one tariff failing shouldn't drop the rest
                self.log(f"Octopus {name} rates fetch failed: {exc!r}", level="WARNING")
                continue
            if windows and standing is not None:
                found[name] = {"windows": windows, "standing_gbp": standing, "code": product["code"]}
        if found:
            self.octopus_compare_products = found

    def poll_carbon_intensity(self, kwargs):
        try:
            now_iso = self.get_now().astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")
            req = urllib.request.Request(
                f"https://api.carbonintensity.org.uk/intensity/{now_iso}/fw24h",
                headers={"Accept": "application/json", "User-Agent": "GridLock/3"})
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.load(resp)["data"]
        except Exception as exc:  # noqa: BLE001 — network is best-effort
            self.log(f"Carbon intensity poll failed: {exc!r}", level="WARNING")
            return
        curve = [{"x": self._iso(p["from"]).isoformat(),
                  "y": p["intensity"]["forecast"],
                  "index": p["intensity"]["index"]}
                 for p in data if p.get("intensity", {}).get("forecast") is not None]
        current = curve[0] if curve else None
        self.set_state("sensor.gridlock_carbon_intensity",
                       state=str(current["y"]) if current else "unknown",
                       attributes={"friendly_name": "GridLock Carbon Intensity",
                                   "unit_of_measurement": "gCO2/kWh",
                                   "icon": "mdi:molecule-co2",
                                   "index": current["index"] if current else None,
                                   "forecast_data": curve})

    def grid_connection_off(self):
        """Sigenergy's own "grid connection status" sensor reads e.g. "Off
        Grid (Auto)" once the inverter has actually islanded — a direct,
        authoritative signal, unlike Storm Watch's SSEN-outage-based
        inference, which only predicts a risk rather than confirming the
        site is genuinely disconnected right now. Substring match rather
        than an exact string, since "(Auto)" vs "(Manual)" variants exist
        and neither changes what GridLock should do about it."""
        if not self.ent_grid_connection_status:
            return None
        state = self.get_state(self.ent_grid_connection_status)
        return state if state and "off grid" in str(state).lower() else None

    def _estimated_outage_hours(self, now):
        """SSEN's own estimated restoration time for the current local
        outage(s), if any — real data, not a guess — taking the latest
        among multiple concurrent faults so a second, longer-running fault
        isn't silently ignored. Falls back to storm_fallback_hours when
        there's no such estimate at all (a weather-alert or manual-override
        trigger neither carry one) or it can't be parsed."""
        times = []
        for f in self._storm_faults():
            r = f.get("restore")
            if not r:
                continue
            try:
                times.append(self._iso(r))
            except (ValueError, TypeError):
                continue
        if not times:
            return self.storm_fallback_hours
        hours = (max(times) - now).total_seconds() / 3600.0
        return hours if hours > 0 else self.storm_fallback_hours

    def _expected_load_kwh(self, now, hours):
        n_slots = max(1, round(hours * 2))  # half-hour slots
        return sum(self.load_provider.load_kwh(now + timedelta(minutes=30 * i))
                   for i in range(n_slots))

    def _storm_faults(self):
        """The SSEN faults worth preparing for: planned interruptions only.
        An unplanned fault on this supply has already cut the power (the
        Sigen backs up the house, off-grid handling takes over), so one
        that shows up while the grid is still on is on someone else's
        cable. Counting those had Storm Watch buying at the peak rate for
        a fault down the road (14-12-2026, and once for a 27 h repair)."""
        return [f for f in self.ssen_state.get("faults", []) if f.get("type") == "PSI"]

    def storm_active(self):
        if self.get_state("input_boolean.gridlock_storm_watch") == "on":
            return "manual override"
        faults = self._storm_faults()
        if faults:
            return f"SSEN outage at {self.ssen_postcode} ({len(faults)} fault(s))"
        for ent, severity in self.storm_sources:
            if not ent or not self.entity_exists(ent):
                continue
            state = str(self.get_state(ent)).lower()
            if state not in ("on", "yes", "true"):
                continue
            if not severity:
                return f"{ent} active"
            attrs = self.get_state(ent, attribute="all") or {}
            blob = str(attrs.get("attributes", attrs)).lower()
            for sev in severity:
                if str(sev).lower() in blob:
                    headline = (attrs.get("attributes", attrs) or {}).get(
                        "event", "weather alert")
                    return f"{sev}: {headline}"
        return None

    # ------------------------------------------------------------------
    # ROTA WATCH (core/rota.py): UK rolling power cuts
    # ------------------------------------------------------------------
    def rota_active(self):
        """Why Rota Watch is on, or None. Missing trigger entities are
        skipped (warned about once at start-up), never an error."""
        manual = self.get_state(getattr(self, "rota_manual_entity", core_rota.MANUAL_ENTITY)) == "on"

        def read(ent):
            if not self.entity_exists(ent):
                return None
            obj = self.get_state(ent, attribute="all") or {}
            return obj.get("state"), obj.get("attributes") or {}
        return core_rota.trigger_reason(getattr(self, "rota_sources", None) or [], read, manual)

    def _rota_next_block(self):
        """The block start James typed in, as an aware datetime, or None."""
        ent = getattr(self, "rota_next_block_entity", core_rota.NEXT_BLOCK_ENTITY)
        if not ent or not self.entity_exists(ent):
            return None
        obj = self.get_state(ent, attribute="all") or {}
        return core_rota.parse_block_start(obj.get("state"), obj.get("attributes"), self._local_tz())

    def _rota_letter(self):
        ent = getattr(self, "rota_block_letter_entity", core_rota.BLOCK_LETTER_ENTITY)
        val = self.get_state(ent) if ent and self.entity_exists(ent) else None
        if not val or str(val).lower() in ("unknown", "unavailable"):
            val = None
            for src, _ in getattr(self, "rota_sources", None) or []:
                if self.entity_exists(src):
                    val = self.get_state(src, attribute="rota_block")
                    if val:
                        break
        val = val or getattr(self, "rota_block_letter", None)
        return str(val).strip().upper() if val else None

    def _grid_status_known(self):
        ent = getattr(self, "ent_grid_connection_status", None)
        if not ent:
            return False
        return self.get_state(ent) not in (None, "", "unknown", "unavailable")

    def _rota_dhw_minutes(self):
        """GridLock's own estimate of how long the tank takes from where it
        is now to its normal (night) target -- the same sum the hot water
        planner sizes its runs with. 0 when there's no tank or no reading."""
        try:
            ui_zones, _ = self._ui_space_heating_zone()
        except Exception:  # noqa: BLE001 - no dashboard zone: just the yaml ones
            ui_zones = []
        for zone in list(ui_zones or []) + list(getattr(self, "thermal_zones", None) or []):
            d = zone.get("dhw")
            if not d:
                continue
            tank = self._thermal_internal_temp(zone)
            if tank is None:
                return 0.0
            to = float(d.get("night_target", 48.0))
            params = zone["params"]
            mass = max(params.thermal_mass_wh_per_c, 1.0)
            hp_lim = d.get("hp_max_tank_temp", 55.0)
            out_w = max((params.heat_max_power or 3500.0) * d.get("quiet_output_factor", 1.0), 500.0)
            mins = ((max(0.0, min(to, hp_lim) - tank) * mass) / out_w
                    + (max(0.0, to - max(tank, hp_lim)) * mass)
                    / max(d.get("immersion_power_w", 2000.0), 500.0)) * 60.0
            return mins + 10.0 if mins > 0 else 0.0
        return 0.0

    def _rota_state(self, now):
        """Rota Watch's view of this tick, worked out once and shared by
        the battery, the heating and the status sensor."""
        cache = getattr(self, "_rota_cache", None)
        if cache and cache[0] == now:
            return cache[1]
        hours = getattr(self, "rota_block_hours", core_rota.DEFAULT_BLOCK_HOURS)
        try:
            reason = self.rota_active()
        except Exception as exc:  # noqa: BLE001 - a bad trigger entity never takes the tick down
            self.log(f"Rota Watch: reading the triggers failed: {exc!r}", level="WARNING")
            reason = None
        try:
            start = core_rota.current_block(self._rota_next_block(), now, hours)
        except Exception as exc:  # noqa: BLE001
            self.log(f"Rota Watch: reading the next block failed: {exc!r}", level="WARNING")
            start = None
        try:
            grid_off = bool(self.grid_connection_off())
        except Exception:  # noqa: BLE001 - unknown grid state is treated as on-grid
            grid_off = False
        grid_known = self._grid_status_known() or grid_off
        seen = getattr(self, "_rota_seen_off", None)
        if seen is None:
            seen = self._rota_seen_off = set()
        key = start.isoformat() if start else None
        if key and grid_off and now >= start:
            seen.add(key)
        try:
            dhw_min = self._rota_dhw_minutes()
        except Exception:  # noqa: BLE001
            dhw_min = 0.0
        lead = core_rota.preheat_lead_minutes(dhw_min)
        phase = (core_rota.block_phase(now, start, hours, lead, grid_off=grid_off,
                                       grid_known=grid_known, seen_off=key in seen)
                 if reason else "none")
        st = {"reason": reason, "start": start, "key": key, "phase": phase, "hours": hours,
              "lead_min": lead, "dhw_min": dhw_min, "grid_off": grid_off, "grid_known": grid_known,
              "preheat": bool(reason) and bool(getattr(self, "rota_preheat", True)) and phase == "preheat",
              "idle": phase == "block"}
        self._rota_cache = (now, st)
        return st

    def _rota_tick(self, now):
        """Publishes sensor.gridlock_rota_status and sends Rota Watch's
        phone notifications. Runs after the heating control, so the
        pre-heat word reflects what was commanded this tick."""
        st = self._rota_state(now)
        reason, start, hours = st["reason"], st["start"], st["hours"]
        tz = self._local_tz()
        soc = self.get_float_state(self.ent_soc, 0.0)
        target = getattr(self, "rota_target_soc", 100.0)
        batt_hours = self._battery_hours(soc, now)
        usable = max(0.0, soc - self.floor_soc) / 100.0 * self.cfg.battery_kwh
        one_block = core_rota.block_kwh(self._expected_load_kwh(start or now, hours),
                                        getattr(self.cfg, "reserve_margin_pct", 0.15))
        covered = core_rota.blocks_covered(usable, one_block)
        letter = self._rota_letter()
        heating_now = any((getattr(self, "_rota_preheating", None) or {}).values())
        pre_word = core_rota.preheat_state(bool(getattr(self, "rota_preheat", True)), bool(reason),
                                           start, st["phase"], heating_now)
        mins_to = (start - now).total_seconds() / 60.0 if start else None
        text = core_rota.summary(letter, start, hours, now, tz, soc, target, batt_hours)
        name = f"block {letter}" if letter else "our block"
        cover_txt = (f"Battery {soc:.0f}%, about {batt_hours:.0f} h of normal use"
                     if batt_hours is not None else f"Battery {soc:.0f}%")
        if covered is not None:
            cover_txt += f", {covered:.1f} blocks of {hours:g} h"

        if bool(reason) != bool(getattr(self, "_prev_rota_active", False)):
            if reason:
                self._notify("GridLock: Rota Watch active",
                             f"{reason}. {cover_txt}. Charging to {target:.0f}% at any price and holding "
                             "with no exports, topping back up whenever the grid is on so the battery is "
                             "full before every block."
                             + ("" if start else " Set GridLock Rota next block to the published start "
                                                 "time and the house is pre-heated before it."))
            else:
                self._notify("GridLock: Rota Watch cleared",
                             f"{cover_txt}. Back to normal cost-optimised planning.")
                self._rota_notified = set()
        self._prev_rota_active = bool(reason)

        notified = getattr(self, "_rota_notified", None)
        if notified is None:
            notified = self._rota_notified = set()
        if reason and start is not None:
            if st["phase"] == "preheat" and st["preheat"] and (st["key"], "preheat") not in notified:
                notified.add((st["key"], "preheat"))
                self._notify(f"GridLock: pre-heating for {name}",
                             f"{text}. Heating the hot water to its normal target and warming the house a "
                             "little before the block. During it the heat pump idles except for frost "
                             "protection.")
            if (st["phase"] in ("waiting", "preheat") and mins_to is not None
                    and 0 < mins_to <= core_rota.NOTICE_MIN and (st["key"], "notice") not in notified):
                notified.add((st["key"], "notice"))
                self._notify(f"GridLock: {name} off in {mins_to:.0f} min", f"{text}.")

        self.set_state("sensor.gridlock_rota_status",
                       state="Active" if reason else "Clear",
                       attributes={"friendly_name": "GridLock Rota Watch",
                                   "icon": "mdi:transmission-tower-off" if reason else "mdi:transmission-tower",
                                   "reason": reason or "No rota power cut warnings",
                                   "summary": text if reason else "Clear",
                                   "block": letter,
                                   "block_hours": hours,
                                   "next_block": start.isoformat() if start else None,
                                   "next_block_text": core_rota.when_text(start, now, tz) if start else None,
                                   "block_end_text": (core_rota.hhmm(start + timedelta(hours=hours), tz)
                                                      if start else None),
                                   "minutes_to_block": round(mins_to) if mins_to is not None else None,
                                   "phase": st["phase"],
                                   "target_soc": target,
                                   "battery_soc": round(soc, 1),
                                   "battery_hours": round(batt_hours, 1) if batt_hours is not None else None,
                                   "usable_reserve_kwh": round(usable, 2),
                                   "block_kwh": round(one_block, 2),
                                   "blocks_covered": round(covered, 2) if covered is not None else None,
                                   "covers_block": "yes" if covered is not None and covered >= 1.0 else "no",
                                   "preheat_enabled": "on" if getattr(self, "rota_preheat", True) else "off",
                                   "preheat_state": pre_word,
                                   "preheat_starts": ((start - timedelta(minutes=st["lead_min"])).isoformat()
                                                      if start else None),
                                   "trigger_entities": [e for e, _ in getattr(self, "rota_sources", None) or []]})

    def _ev_is_charging(self):
        """Whether the EV is genuinely drawing charge current right now.
        Prefers the EV's own power reading — real current flowing is the
        actually-reliable signal — over ent_ev's discovered switch/state
        entity. Real bug, confirmed live: a Hypervolt charger's "is
        charging" entity is a switch that reflects whether charging is
        *enabled* (schedule armed), not whether the car is actually
        pulling power, and other chargers expose status as a string
        sensor ("Charging"/"Paused"/"Complete") that never equals the
        literal "on" this used to require — either way EV Protection
        (pausing battery discharge while the EV shares the circuit)
        silently never engaged despite the car genuinely charging.
        Falls back to the old switch-state check only when no power
        entity is configured at all, so this never goes from "wrong" to
        "no signal" instead of "correct"."""
        if self.ent_ev_power:
            kw = self.get_float_state(self.ent_ev_power, 0.0) or 0.0
            return kw > 0.05
        return bool(self.ent_ev) and self.get_state(self.ent_ev) == "on"

    def _track_ev_sessions(self, now):
        """Charging sessions per car at home, for cost per charge and per
        mile: the charger's energy priced at the live import rate each
        tick. A session closes when the car reports complete or is
        unplugged — not on "stopped", which is just smart charging pausing."""
        last = getattr(self, "_ev_session_tick", None)
        self._ev_session_tick = now
        hours = min(0.25, max(0.0, (now - last).total_seconds() / 3600.0)) if last else 0.0
        if not isinstance(getattr(self, "_ev_sessions", None), dict):
            self._ev_sessions = {}
        sessions = self._ev_sessions
        open_ = sessions.setdefault("open", {})
        done = sessions.setdefault("done", [])
        changed = False
        if not isinstance(sessions.get("months"), dict):
            # Month totals outlive the 100-session list; seeded from it once.
            sessions["months"] = core_evh.months_from_sessions(done)
            changed = True
        rate = self.get_float_state(self.ent_import_rate, self.default_import)
        ev_power = getattr(self, "ent_ev_power", None)
        charger_kw = self._read_live_kw(ev_power) if ev_power else None
        for stem in self.ev_vehicle_stems:
            car = self._ev_car(stem)
            rng = self.get_float_state(f"sensor.{stem}_battery_range", None)
            sess = open_.get(stem)
            if car["charging"] and car["home"]:
                if sess is None:
                    sess = open_[stem] = {"name": car["name"], "start": now.isoformat(),
                                          "pct_from": car["pct"], "range_from": rng,
                                          "kwh": 0.0, "cost_gbp": 0.0}
                kw = charger_kw if charger_kw is not None else (
                    self.get_float_state(f"sensor.{stem}_charger_power", 0.0) or 0.0)
                if kw > 0.05 and hours:
                    sess["kwh"] = round(sess["kwh"] + kw * hours, 3)
                    sess["cost_gbp"] = round(sess["cost_gbp"] + kw * hours * rate, 4)
                sess["pct_to"], sess["range_to"] = car["pct"], rng
                changed = True
            elif sess is not None and (not car["plugged_in"]
                                       or car["charging_state"].lower() == "complete"):
                open_.pop(stem)
                if sess["kwh"] >= 0.3:
                    # The car's final level and range, not the last
                    # reading taken while it was still charging.
                    if car["pct"] is not None:
                        sess["pct_to"] = car["pct"]
                    if rng is not None:
                        sess["range_to"] = rng
                    sess.update({"stem": stem, "end": now.isoformat()})
                    done.append(sess)
                    core_evh.add_session(sessions["months"], sess)
                    del done[:-100]
                changed = True
        if changed:
            self._save_json("ev_sessions.json", sessions)

    def _ev_session_stats(self, stem, now):
        """Last charge and this month's charging for one car."""
        sessions = getattr(self, "_ev_sessions", None) or {}
        mine = [x for x in sessions.get("done", []) if x.get("stem") == stem]
        current = sessions.get("open", {}).get(stem)
        out = {}

        def per_mile(x):
            gain = (x.get("range_to") or 0) - (x.get("range_from") or 0)
            return x["cost_gbp"] * 100 / (gain / 1.609) if gain > 5 else None

        if mine:
            last = mine[-1]
            out.update({"last_kwh": round(last["kwh"], 1), "last_cost_gbp": round(last["cost_gbp"], 2),
                        "last_end": last.get("end")})
            p = per_mile(last)
            if p is not None:
                out["last_p_per_mile"] = round(p, 1)
        month = now.astimezone().strftime("%Y-%m")
        this_month = [x for x in mine if str(x.get("start", "")).startswith(month)]
        if current:
            out["session_kwh"] = round(current["kwh"], 1)
            out["session_cost_gbp"] = round(current["cost_gbp"], 2)
            this_month.append(current)
        if this_month:
            out["month_kwh"] = round(sum(x["kwh"] for x in this_month), 1)
            out["month_cost_gbp"] = round(sum(x["cost_gbp"] for x in this_month), 2)
        return out

    def _manage_ev_charge_assist(self):
        """For each Tesla Fleet vehicle discovered (self.ev_vehicle_stems),
        take over active charge control if it's the one currently plugged
        into the shared charger — see core/ev_charge_assist.py's own
        docstring for the full reasoning. "Plugged in" is read from each
        vehicle's OWN charging-state sensor (any state other than
        "disconnected" means a cable is connected — Tesla's real states
        include "Charging"/"Stopped"/"Complete"/"NoPower" etc, none of
        which are "disconnected"), not the shared charger's own state,
        since the charger has no way to tell the two vehicles apart at
        all. last_commanded per vehicle (reset to None once unplugged)
        avoids re-sending an unchanged switch command every tick, same
        pattern as the DHW control's own state["last_commanded"]."""
        if not self.ev_vehicle_stems:
            return
        in_cheap_window = self.get_float_state(
            self.ent_import_rate, self.default_import) <= self.cheap_rate
        if self.ent_dispatch and self.get_state(self.ent_dispatch) == "on":
            in_cheap_window = True
        # Reported always; only commanded when the user turns charge assist
        # on — off by default, since a supplier's smart charging (EDF's,
        # through the charger) usually runs the car and two controllers
        # would fight.
        assist_on = bool(self._load_dashboard_json("ev_schedule_settings.json", {}).get("charge_assist"))
        now = self.get_now()
        self._track_ev_sessions(now)
        cheap_p = min((v for _, _, v in self.tariff_provider.import_windows()),
                      default=self.cheap_rate)
        vehicles = {}
        for stem in self.ev_vehicle_stems:
            car = self._ev_car(stem)
            plugged_in, battery_pct, charge_limit_pct = car["plugged_in"], car["pct"], car["limit"]
            if not isinstance(getattr(self, "_ev_learning", None), dict):
                self._ev_learning = {}
            learned = core_ev_model.learn(
                self._ev_learning.get(stem), charging=car["charging"] and car["home"], pct=battery_pct,
                energy_added_kwh=self.get_float_state(f"sensor.{stem}_charge_energy_added", None),
                power_kw=self.get_float_state(f"sensor.{stem}_charger_power", None))
            if learned != self._ev_learning.get(stem):
                self._ev_learning[stem] = learned
                self._save_json("ev_learning.json", self._ev_learning)
            command = core_ev_charge_assist.should_charge(
                battery_pct, charge_limit_pct, in_cheap_window) if (plugged_in and assist_on) else False
            # Unknown values are left out rather than sent as None/0 — a
            # None reaching HA's state attributes broke the whole nested
            # dict before, and AppDaemon mangles falsy values in here.
            v = {"name": car["name"], "plugged_in": plugged_in,
                 "charging_state": car["charging_state"],
                 "capacity_kwh": round(car["capacity_kwh"], 1),
                 "capacity_learned": car["capacity_learned"],
                 "rate_kw": round(car["rate_kw"], 1), "charging": command}
            for key, val in (("battery_pct", battery_pct), ("charge_limit_pct", charge_limit_pct),
                             ("range_km", self.get_float_state(f"sensor.{stem}_battery_range", None)),
                             ("charger_kw", self.get_float_state(f"sensor.{stem}_charger_power", None))):
                if val is not None:
                    v[key] = round(val, 1)
            if car["need_kwh"] is not None and plugged_in and car["home"]:
                v["need_kwh"] = round(car["need_kwh"], 1)
                v["need_cost_gbp"] = round(car["need_kwh"] * cheap_p, 2)
                if car["charging"] and car["need_kwh"] > 0.05:
                    v["finish"] = core_ev_model.finish_time(
                        car["need_kwh"], car["rate_kw"], now).isoformat()
            v.update(self._ev_session_stats(stem, now))
            hist = core_evh.summarise((self._ev_sessions or {}).get("months"), (self._ev_sessions or {}).get("imported"),
                                      now.astimezone(self._local_tz()).strftime("%Y-%m")).get(stem)
            if hist:
                v["history"] = hist
            vehicles[stem] = v
            if not plugged_in or not assist_on:
                self.ev_vehicle_last_commanded[stem] = None
                continue
            if command == self.ev_vehicle_last_commanded.get(stem):
                continue
            self.ev_vehicle_last_commanded[stem] = command
            # target={"entity_id": ...}, not the plain entity_id= kwarg —
            # matches every other place this codebase commands hardware.
            self.call_service(f"switch/turn_{'on' if command else 'off'}",
                               target={"entity_id": f"switch.{stem}_charge"})
            self._log_decision(
                f"EV Charge Assist: {stem} {'charging' if command else 'idle'}",
                f"{stem} at {battery_pct}% (target {charge_limit_pct}%), "
                f"{'a cheap/dispatch window is active' if in_cheap_window else 'no cheap/dispatch window right now'}")
        overview = ", ".join(
            f"{v['name']}: {v['battery_pct']:.0f}% ({v['charging_state']})"
            if isinstance(v.get("battery_pct"), (int, float)) else f"{v['name']}: {v['charging_state']}"
            for v in vehicles.values()) or "no vehicle"
        self.set_state("sensor.gridlock_ev_charge_assist", state=overview[:255],
                       attributes={"friendly_name": "GridLock EV Charge Assist",
                                   "icon": "mdi:ev-station",
                                   "assist_enabled": assist_on,
                                   "in_cheap_window": in_cheap_window,
                                   "vehicles": vehicles})

    # ------------------------------------------------------------------
    # SLOT MODEL / OPTIMISER
    # ------------------------------------------------------------------
    def _power_down_points_for_session(self, start, end):
        """octopoints_per_kwh for whichever joined Power Down session
        the baseline sensor's own start/end matches — Power Down is
        opt-in, so this has to be cross-referenced against the joined
        list rather than read off the baseline sensor itself (which
        doesn't carry a points figure)."""
        for ev in self._attr_list(self.ent_saving_events, "joined_events"):
            try:
                if self._iso(ev["start"]) == start and self._iso(ev["end"]) == end:
                    return ev.get("octopoints_per_kwh")
            except (KeyError, ValueError, TypeError):
                continue
        return None

    def _octoplus_session_windows(self, baseline_entity, points_lookup=None):
        """Turn a Power Down/Power Up baseline sensor's own per-half-hour
        `baselines` array into (start, end, baseline_kwh, points_per_kwh)
        windows the optimiser can read directly — a genuine predicted
        curve for whichever session the sensor currently reflects (the
        "current or next" one), computed by the integration itself from
        real historic consumption, available ahead of the session
        actually starting. Both baseline sensors are disabled by default
        in HA — if the user hasn't enabled it, this just returns an
        empty list and reward modelling for that programme is silently
        skipped, same as if it was never discovered at all. points_lookup
        is only relevant for Power Down (Power Up has no points field —
        it's credited directly in £, see its discovery comment above)."""
        if not baseline_entity or not self.entity_exists(baseline_entity):
            return []
        state_obj = self.get_state(baseline_entity, attribute="all") or {}
        attrs = state_obj.get("attributes", {}) or {}
        if attrs.get("is_incomplete_calculation"):
            # Not enough matching historic half-hourly data yet (e.g. a
            # new meter) — the integration's own docs flag this as
            # unreliable, so don't feed it into planning.
            return []
        baselines = attrs.get("baselines")
        if not isinstance(baselines, list):
            return []
        points_per_kwh = None
        session_start, session_end = attrs.get("start"), attrs.get("end")
        if points_lookup and session_start and session_end:
            try:
                points_per_kwh = points_lookup(self._iso(session_start), self._iso(session_end))
            except (TypeError, ValueError):
                points_per_kwh = None
        windows = []
        for period in baselines:
            try:
                windows.append((self._iso(period["start"]), self._iso(period["end"]),
                                float(period["baseline"]), points_per_kwh))
            except (KeyError, ValueError, TypeError):
                continue
        return windows

    def _edf_free_electricity_windows(self):
        """Every genuinely-free EDF import window currently known about —
        Power Perks (a real multi-window forward list) plus Sunday Saver
        (a single next-window pair) — each only trusted once its own
        real enrollment signal confirms you actually benefit from it,
        not just that the data happens to be visible. Deliberately not
        wired up: EDF's football/event-tied free electricity and
        Flextras Bonus Hours — their real data shape wasn't available to
        verify (both were unenrolled/inactive when checked, the same
        reason Sunday Saver's own history attribute was double-checked
        against source rather than assumed from an empty example) —
        adding those without seeing a real populated example would be
        guessing at what they actually mean, not reading real data."""
        windows = []
        if self.ent_edf_power_perks_events and self.ent_edf_power_perks_registered \
                and self.get_state(self.ent_edf_power_perks_registered) == "on":
            for period in self._attr_list(self.ent_edf_power_perks_events, "free_electricity_windows"):
                try:
                    windows.append((self._iso(period["start"]), self._iso(period["end"])))
                except (KeyError, ValueError, TypeError):
                    continue
        if self.ent_edf_free_sessions:
            # Booked Flextras hours (and anything else the integration
            # lists as a free session). Flextras hours are only ever
            # listed once booked, so no enrollment gate is needed.
            for ev in self._attr_list(self.ent_edf_free_sessions, "events"):
                try:
                    windows.append((self._iso(ev["start"]), self._iso(ev["end"])))
                except (KeyError, ValueError, TypeError):
                    continue
        if self.ent_edf_sunday_saver_start and self.ent_edf_sunday_saver_end:
            enrolled = self.get_state(self.ent_edf_sunday_saver_start, attribute="is_enrolled")
            start = self.get_state(self.ent_edf_sunday_saver_start)
            end = self.get_state(self.ent_edf_sunday_saver_end)
            if enrolled and start not in (None, "unknown", "unavailable") \
                    and end not in (None, "unknown", "unavailable"):
                try:
                    windows.append((self._iso(start), self._iso(end)))
                except (ValueError, TypeError):
                    pass
        # The same window can arrive from more than one entity.
        return sorted(set(windows))

    def build_slots(self, now):
        live_imp = self.get_float_state(self.ent_import_rate, self.default_import)
        live_exp = self.get_float_state(self.ent_export_rate, self.default_export)
        dispatch, dropped, ev_windows = self._ev_plan_windows(now, self.tariff_provider.dispatch_windows())
        stale = [(s, e, self._peak_import_rate()) for s, e in dropped]
        current = self._stale_dispatch(now)
        if current:
            stale.append(current)
        provider = self.tariff_provider
        return core_slots.build_slots(
            now,
            import_windows=provider.import_windows(),
            export_windows=provider.export_windows(),
            dispatch_windows=dispatch,
            pv_curve=self._planning_pv_curve(now),
            load_kwh_fn=self.load_provider.load_kwh,
            cheap_rate=self.cheap_rate,
            live_import_rate=live_imp, live_export_rate=live_exp,
            default_import_rate=self.default_import, default_export_rate=self.default_export,
            power_down_windows=self._octoplus_session_windows(
                self.ent_power_down_baseline, self._power_down_points_for_session),
            power_up_windows=self._octoplus_session_windows(self.ent_power_up_baseline),
            power_down_export_windows=self._octoplus_session_windows(
                self.ent_power_down_export_baseline, self._power_down_points_for_session),
            power_up_export_windows=self._octoplus_session_windows(self.ent_power_up_export_baseline),
            free_electricity_windows=self._edf_free_electricity_windows(),
            stale_dispatch=stale,
            adjusted_windows=(provider.adjusted_windows() if hasattr(provider, "adjusted_windows")
                              else None),
            ev_windows=ev_windows,
            axle_windows=self._axle_events, axle_rate=self._axle_rate,
            horizon_slots=self.cfg.horizon_slots, slot_min=self.cfg.slot_min)

    def _ev_car(self, stem):
        """A Tesla's own readings plus what's learned about it."""
        charging_state = str(self.get_state(f"sensor.{stem}_charging") or "unknown")
        location = self.get_state(f"device_tracker.{stem}_location")
        learned = (getattr(self, "_ev_learning", {}) or {}).get(stem, {})
        pct = self.get_float_state(f"sensor.{stem}_battery_level", None)
        limit = self.get_float_state(f"number.{stem}_charge_limit", None)
        capacity = learned.get("capacity_kwh") or core_ev_model.DEFAULT_CAPACITY_KWH
        name = str(self.get_state(f"sensor.{stem}_battery_level", attribute="friendly_name") or stem)
        return {
            "stem": stem,
            "name": re.sub(r"\s*battery level$", "", name, flags=re.I) or stem,
            "charging_state": charging_state,
            "plugged_in": charging_state.lower() not in ("disconnected", "unavailable", "unknown"),
            "home": location in (None, "home"),
            "charging": charging_state.lower() == "charging",
            "pct": pct, "limit": limit,
            "capacity_kwh": capacity, "capacity_learned": bool(learned.get("capacity_kwh")),
            "rate_kw": learned.get("rate_kw") or core_ev_model.DEFAULT_RATE_KW,
            "need_kwh": core_ev_model.need_kwh(pct, limit, capacity),
        }

    def _ev_car_on_charger(self):
        """The Tesla plugged in at home that the charger is serving — the
        one charging, else the one needing most. None if no Tesla is
        plugged in at home (another make, or nothing: nothing to trim)."""
        cars = [self._ev_car(stem) for stem in getattr(self, "ev_vehicle_stems", None) or []]
        cars = [c for c in cars if c["plugged_in"] and c["home"] and c["need_kwh"] is not None]
        if not cars:
            return None
        return max(cars, key=lambda c: (c["charging"], c["need_kwh"]))

    def _ev_plan_windows(self, now, dispatch):
        """Dispatch and expected EV charging for the plan, from the car's
        own charge level: a dispatch is cut to the half-hours the car
        needs (the rest won't be billed cheap — the supplier drops it once
        the car reaches its limit), and with nothing scheduled yet the car
        is expected in the next cheap half-hours. -> (dispatch, dropped
        [(start, end)], ev_windows)."""
        car = self._ev_car_on_charger()
        if car is None:
            return dispatch, [], []
        if dispatch:
            kept, dropped = core_ev_model.trim_dispatches(
                dispatch, car["need_kwh"], car["rate_kw"], now, SLOT_MIN)
            return kept, dropped, []
        step = timedelta(minutes=SLOT_MIN)
        next_slot = self._slot_floor(now) + step
        cheap = sorted({t for s, e, v in self.tariff_provider.import_windows()
                        if v <= self.cheap_rate
                        for t in (s + step * k for k in range(int((e - s) / step)))
                        if next_slot <= t < now + timedelta(hours=24)})
        return [], [], core_ev_model.expected_charge(car["need_kwh"], car["rate_kw"], cheap, SLOT_MIN)

    def _peak_import_rate(self):
        peak = max((v for _, _, v in self.tariff_provider.import_windows()), default=self.default_import)
        return max(peak, self.default_import)

    def _stale_dispatch(self, now):
        """The rest of a dispatch in progress that the car isn't drawing in
        (it reached its limit, or paused), priced at the peak rate. The
        supplier keeps the dispatch planned and the rate sensors at the cheap
        rate, but only bills that rate for time the car really charges —
        trusting it here grid-charged the battery at 12 kW after the car
        finished. Future dispatches are left alone."""
        if self._ev_is_charging():
            return None
        provider = self.tariff_provider
        wins = [(s, e) for s, e, _ in provider.dispatch_windows()]
        if hasattr(provider, "adjusted_windows"):
            wins += provider.adjusted_windows()
        slot_start = now.replace(minute=(0 if now.minute < 30 else 30), second=0, microsecond=0)
        # Extend through back-to-back windows covering now.
        end = slot_start
        while True:
            nxt = max((e for s, e in wins if s <= end < e), default=None)
            if nxt is None:
                break
            end = nxt
        if end == slot_start:
            return None
        return (slot_start, end, self._peak_import_rate())

    def _solve_plan(self, slots, soc0, now):
        settings = self._ui_zone_cache[2] if self._ui_zone_cache else None
        buffer_pct = float((settings or {}).get("end_buffer_pct", 10.0))
        if self.cfg.end_buffer_pct != buffer_pct:
            self.cfg = replace(self.cfg, end_buffer_pct=buffer_pct)
        return core_optimizer.solve(slots, soc0, self.cfg, today_date=now.date())

    # ------------------------------------------------------------------
    # OUTPUT
    # ------------------------------------------------------------------
    @staticmethod
    def _fmt_hours(h):
        if h < 0.05:
            return "now"
        return f"in {h:.0f}h" if abs(h - round(h)) < 0.05 else f"in {h:.1f}h"

    def _plan_summary(self, slots, trace, soc0, now):
        n = len(slots)
        if n == 0:
            return ""
        actions = [core_optimizer.action(s) for s in slots]
        parts = []

        dominant = max(set(actions), key=actions.count)
        label = {"ECO": "self-consumption", "CHARGE": "grid charging",
                  "EXPORT": "export"}[dominant]
        ev_note = ", pausing if your EV starts charging" if (dominant == "ECO" and self.ent_ev) else ""
        parts.append(f"Running mainly on {label}{ev_note}")

        export_idxs = [i for i, a in enumerate(actions) if a == "EXPORT"]
        if export_idxs:
            best_i = max(export_idxs, key=lambda i: slots[i]["exp"])
            start = best_i
            while start > 0 and actions[start - 1] == "EXPORT":
                start -= 1
            end = best_i
            while end + 1 < n and actions[end + 1] == "EXPORT":
                end += 1
            kwh_sold = sum(slots[i]["export"] for i in range(start, end + 1))
            pct_batt = (kwh_sold / self.battery_kwh * 100) if self.battery_kwh else 0
            parts.append(f"export looks good {self._fmt_hours(start * 0.5)} "
                         f"({slots[best_i]['exp'] * 100:.0f}p) — sells "
                         f"~{pct_batt:.0f}% of battery capacity then")

        next_cheap = slots[0].get("next_cheap_idx")
        if next_cheap is not None and next_cheap > 0:
            parts.append(f"import drops to off-peak {self._fmt_hours(next_cheap * 0.5)}")
        elif next_cheap == 0:
            parts.append("already in the cheap import window")

        if next_cheap is not None:
            c_start = next_cheap
            while c_start < n and actions[c_start] != "CHARGE":
                c_start += 1
            if c_start < n:
                c_end = c_start
                while c_end + 1 < n and actions[c_end + 1] == "CHARGE":
                    c_end += 1
                soc_before = trace[c_start - 1] if c_start > 0 else soc0
                delta = max(0.0, trace[c_end] - soc_before)
                if delta > 0.5:
                    tomorrow = now.date() + timedelta(days=1)
                    tomorrow_pv = sum(s["pv"] for s in slots if s["start"].date() == tomorrow)
                    solar_note = (f" — tomorrow's forecast ({tomorrow_pv:.0f}kWh solar) covers the rest"
                                  if tomorrow_pv >= self.daily_house_kwh else "")
                    parts.append(f"only a {delta:.0f}% top-up planned then{solar_note}")

        return ". ".join(parts) + "."

    def publish_plan(self, slots, trace, cost_trace, grid_cost, soc0, now, live_label=None):
        summary = self._plan_summary(slots, trace, soc0, now)
        fc = [{"x": s["start"].isoformat(), "y": trace[i]}
              for i, s in enumerate(slots)]
        learned = self.load_provider.learned_series()

        imp_rank = {idx: r + 1 for r, idx in
                    enumerate(sorted(range(len(slots)), key=lambda i: slots[i]["imp"]))}
        exp_rank = {idx: r + 1 for r, idx in
                    enumerate(sorted(range(len(slots)), key=lambda i: -slots[i]["exp"]))}

        # Joined Saving Session windows, computed once rather than per
        # slot — each slot just checks its own start against these.
        saving_windows = []
        for ev in self._attr_list(self.ent_saving_events, "joined_events"):
            try:
                saving_windows.append((self._iso(ev["start"]), self._iso(ev["end"])))
            except (KeyError, ValueError, TypeError):
                continue

        rows = []
        plan_table = []
        for i, s in enumerate(slots):
            in_saving_session = any(ws <= s["start"] < we for ws, we in saving_windows)
            if i == 0 and live_label:
                act = live_label
                ll = live_label.lower()
                if "ev/pv" in ll:
                    colour = "#60a5fa"
                elif "hold" in ll or "protection" in ll:
                    colour = "#fbbf24"
                elif "charg" in ll:
                    colour = "#22c55e"
                elif "export" in ll or "session" in ll:
                    colour = "#38bdf8"
                else:
                    colour = "#a78bfa"
            else:
                act = core_optimizer.action(s)
                colour = {"CHARGE": "#22c55e", "EXPORT": "#38bdf8",
                          "ECO": "#9ca3af"}[act]
                if s.get("axle") == "export" and act == "EXPORT":
                    act = "Axle Event Export"
                elif s.get("axle") == "import" and act == "CHARGE":
                    act = "Axle Event Charge"
                # An "ECO" slot where grid served the load directly and the
                # battery didn't move at all (no charge, no self-consumption,
                # no export) is worth its own label rather than blending
                # into "self-consumption" — but which label depends on WHY
                # the battery sat idle:
                elif act == "ECO" and (s.get("dispatch") or s.get("ev_kwh", 0.0) > 0):
                    # Battery locked while the EV charges (optimizer.py's
                    # ev_locked): solar and grid feed the house and car, so
                    # this isn't self-consumption.
                    act = "EV/PV Bypass"
                    colour = "#60a5fa"
                elif (act == "ECO" and cost_trace[i]["grid_in"] > core_optimizer.EPS
                        and cost_trace[i]["battery_kwh"] <= core_optimizer.EPS):
                    if s["imp"] <= self.cheap_rate:
                        # Deliberate, and cost-optimal: optimizer.py forces
                        # batt_to_load==0 in every cheap/off-peak slot on
                        # purpose — importing fresh at this same cheap rate
                        # is strictly cheaper than cycling stored charge to
                        # avoid paying it, so the battery is held back by
                        # design, not because it ran out. Neutral label, not
                        # a warning — this is the plan working as intended.
                        act = "Bypass"
                        colour = "#60a5fa"
                    elif trace[i] <= self.floor_soc + 2.0 and s["pv"] <= 0.01:
                        # Genuine problem: normal/peak pricing, but the
                        # battery had nothing left to give and grid had to
                        # step in. A slot that fully covers load from the
                        # battery with zero grid import is the reserve
                        # mechanism working as intended (drain it down
                        # before the next cheap slot recharges it), not a
                        # failure — this only fires when grid was actually
                        # needed.
                        act = "Forced Bypass"
                        colour = "#fb923c"
                elif act == "EXPORT" and in_saving_session:
                    # Forecast rows only ever showed plain "EXPORT" here —
                    # the saving_cell 💰 icon below already knew this slot
                    # sits inside a joined Saving Session, but the Action
                    # pill itself didn't say so unless it happened to be
                    # the live (i==0) slot, which gets this same label via
                    # _tick_inner's own live_label. Match that naming here
                    # too, instead of only the current slot getting credit.
                    act = "Saving Session Export"
            ev_cell = (f"<span style='color:#38bdf8'>⚡ {s['ev_kwh']:.2f}</span>"
                       if s.get("ev_kwh", 0.0) > 0 else "—")
            saving_cell = "<span style='color:#facc15'>💰</span>" if in_saving_session else "—"
            # Power Up (Free Electricity) doesn't need its own window
            # list the way Saving Sessions does — no opt-in, so every
            # slot the baseline sensor covers already came straight off
            # build_slots() as power_up_baseline_kwh, no separate
            # joined/available distinction to check against.
            in_power_up_session = s.get("power_up_baseline_kwh") is not None
            # A genuinely free import window (see build_slots()'s
            # free_electricity_windows) shares the same column: without
            # its own marker the only trace of it in the plan is a 0.0p
            # import rate, easy to read past.
            in_free_electricity = bool(s.get("free_electricity"))
            power_up_cell = ("<span style='color:#4ade80'>🆓</span>" if in_free_electricity
                             else "<span style='color:#4ade80'>⚡🆓</span>" if in_power_up_session
                             else "—")
            session_reward_p = cost_trace[i].get("session_reward_gbp", 0.0) * 100
            # Whichever programme applies to this slot (mutually
            # exclusive per slot) — shown alongside grid_kwh so a small
            # reward is self-explanatory: if the baseline itself is
            # small for this half-hour (this user's own historic
            # consumption pattern, not a guess), there's only ever a
            # small amount of "reduction" to credit, no matter how
            # little is actually imported.
            session_baseline_kwh = s.get("power_down_baseline_kwh")
            if session_baseline_kwh is None:
                session_baseline_kwh = s.get("power_up_baseline_kwh")
            if session_baseline_kwh is None:
                session_baseline_kwh = 0.0
            # A Power Down slot can have BOTH an import baseline (above)
            # AND its own export baseline active at the same time — two
            # separate sensors, two separate predicted curves for the
            # same joined session (see core/optimizer.py's export-excess
            # reward term). Reported as its own column rather than
            # folded into session_baseline_kwh, so the dashboard can
            # show both instead of silently picking one.
            session_export_baseline_kwh = s.get("power_down_export_baseline_kwh")
            if session_export_baseline_kwh is None:
                session_export_baseline_kwh = s.get("power_up_export_baseline_kwh")
            if session_export_baseline_kwh is None:
                session_export_baseline_kwh = 0.0
            delta_p = cost_trace[i]["delta"] * 100
            delta_colour = "#22c55e" if delta_p <= 0 else "#fbbf24"
            delta_sign = "+" if delta_p > 0 else ""
            grid_kwh = cost_trace[i]["grid_in"]
            charge_kwh = cost_trace[i]["charge_in"]
            # Battery-side kWh discharged THIS slot (self-consumption +
            # export combined), taken directly from the LP's own
            # variables for slot i — deliberately not reconstructed from
            # a SoC delta against the row above/below, which is exactly
            # the misreading that made a correct decision (the best-
            # priced slot selling the most) look backwards in practice.
            battery_kwh = cost_trace[i]["battery_kwh"]
            rows.append(
                f"<tr style='background:{colour}1a'>"
                f"<td>{s['start'].astimezone().strftime('%a %H:%M')}</td>"
                f"<td>{s['imp']*100:.1f}p</td><td>{s['exp']*100:.1f}p</td>"
                f"<td>{s['pv']:.2f}</td><td>{s['load']:.2f}</td>"
                f"<td>{grid_kwh:.2f}</td>"
                f"<td>{charge_kwh:.2f}</td>"
                f"<td>{battery_kwh:.2f}</td>"
                f"<td style='color:{colour};font-weight:600'>{act}</td>"
                f"<td>{ev_cell}</td>"
                f"<td>{saving_cell}</td>"
                f"<td>{power_up_cell}</td>"
                f"<td>{trace[i]:.0f}%</td>"
                f"<td style='color:{delta_colour}'>{delta_sign}{delta_p:.1f}p</td>"
                f"<td>£{cost_trace[i]['total']:.2f}</td></tr>")
            plan_row = [
                s["start"].astimezone().strftime("%a %H:%M"),
                round(s["imp"] * 100, 2), round(s["exp"] * 100, 2),
                round(s["pv"], 3), round(s["load"], 3), grid_kwh, charge_kwh,
                battery_kwh, act,
                # Always a number, never None — a genuinely missing value
                # in a row this size is exactly what shifted every column
                # after it into the wrong slot in practice (see
                # PLAN_TABLE_COLS' length check below); "was this a
                # dispatch slot" now has its own explicit column instead.
                round(s["ev_kwh"], 3) if s["dispatch"] else 0.0,
                1 if s["dispatch"] else 0,
                1 if in_saving_session else 0,
                1 if in_power_up_session else 0,
                1 if in_free_electricity else 0,
                round(session_reward_p, 2),
                round(session_baseline_kwh, 3),
                round(session_export_baseline_kwh, 3),
                trace[i], round(delta_p, 2), cost_trace[i]["total"],
                imp_rank[i], exp_rank[i],
                round(self._heatpump_slot_kwh(s["start"]), 3)]
            plan_row = [self._json_safe(v) for v in plan_row]
            if len(plan_row) != len(PLAN_TABLE_COLS):
                self.log(f"plan_table row has {len(plan_row)} values, expected "
                         f"{len(PLAN_TABLE_COLS)} — dropping this slot rather than "
                         "publish a misaligned row.", level="ERROR")
                continue
            plan_table.append(plan_row)
        html = ("<table class='gridlock-plan'><tr><th>Slot</th><th>Import</th>"
                "<th>Export</th><th>PV kWh</th><th>Load kWh</th>"
                "<th>Grid kWh</th><th>Charge kWh</th><th>Battery kWh</th><th>Action</th>"
                "<th>EV kWh</th><th>Saving session</th><th>Free</th><th>SoC</th><th>Grid £</th><th>Total £</th></tr>"
                + "".join(rows) + "</table>")
        self.set_state("sensor.gridlock_soc_forecast", state=str(trace[0]),
                       attributes={"friendly_name": "GridLock SoC Forecast",
                                   "unit_of_measurement": "%",
                                   "forecast_data": fc,
                                   "plan_cost_24h": grid_cost,
                                   "plan_summary": summary,
                                   "learned_load_profile": learned,
                                   "plan_table": {"columns": PLAN_TABLE_COLS,
                                                  "rows": plan_table,
                                                  "total_slots": len(slots)},
                                   # What the plan itself is treating as
                                   # free import, and how far ahead it
                                   # looks — lets the dashboard say per
                                   # announced window whether it's being
                                   # planned around yet, rather than
                                   # leaving that to be inferred.
                                   "free_electricity_slots": [
                                       s["start"].isoformat() for s in slots
                                       if s.get("free_electricity")],
                                   "plan_horizon_end": (slots[-1]["end"].isoformat()
                                                        if slots else None)})
        return html

    def publish_compare(self, slots, soc0, live_cost, now, live_end_pct=None):
        # is_live distinguishes "we actually queried this tariff's real
        # rates" (Current, Agile) from "a fixed rate + time windows typed
        # into apps.yaml as an approximation of this tariff's published
        # structure" (every static compare_tariffs entry) -- shown on the
        # dashboard so a close-but-not-identical number between "Current"
        # and a static row for the SAME product you're actually on reads
        # as "estimate vs your real dispatch", not as a discrepancy/bug.
        #
        # The horizon is 48h (HORIZON_SLOTS), not 24h — a configured
        # `standing` figure (a £/day rate, same convention as apps.yaml's
        # own comments) is scaled to it so a 2-day standing charge isn't
        # compared against a 1-day one.
        #
        # Every row carries a standing charge so the ranking is like for
        # like: Current its real one (ent_daily_standing_charge), live rows
        # their published one, and a hand-typed row without a `standing`
        # figure is assumed to match yours (and says so). Comparing unit
        # rates only made the live rows, which include theirs, look about
        # 50p/day worse than the same tariff's "Current" row.
        horizon_hours = len(slots) * SLOT_MIN / 60.0
        live_imp = self.get_float_state(self.ent_import_rate, self.default_import)
        live_exp = self.get_float_state(self.ent_export_rate, self.default_export)
        live_standing = self.get_float_state(self.ent_daily_standing_charge, None)
        assumed_standing = live_standing or 0.0

        def settled(grid_cost, end_pct, imp):
            """Grid cost plus refilling the battery to where it started, at
            that tariff's own cheapest rate in the window. Without this a
            row could run down charge bought on your current tariff and
            look nearly free (an Agile row over a 22h window came out at
            59p/day on 35p-61p rates)."""
            used_kwh = (soc0 - end_pct) / 100.0 * self.cfg.battery_kwh
            paid = [r for r in imp if r > 0.005]
            price = (min(paid) if paid else self.default_import) / max(self.cfg.efficiency, 0.5)
            return grid_cost + used_kwh * price

        def end_pct(result):
            return result.trace[-1] if result.trace else soc0

        live_end = soc0 if live_end_pct is None else live_end_pct
        rows = [("Current (live rates)",
                 settled(live_cost, live_end, [s["imp"] for s in slots]) + assumed_standing * horizon_hours / 24.0, True,
                  {"import_desc": f"{round(live_imp * 100, 1)}p right now",
                   "export_p": round(live_exp * 100, 1),
                   "standing_p": round(live_standing * 100, 1) if live_standing is not None else None},
                  horizon_hours)]
        def replaced_by_live(name):
            n = (name or "").strip().lower()
            if any(n == fam.lower() for fam in self.octopus_compare_products):
                return True
            if n.startswith("flexible") and "Flexible Octopus" in self.octopus_compare_products:
                return True
            return n.startswith("edf goelectric") and bool(self.edf_goelec_products)

        for t in self.compare_tariffs:
            if replaced_by_live(t.get("name")):
                continue  # real published prices below replace the typed-in figures
            imp, exp = [], []
            for s in slots:
                r = float(t.get("import_default", self.default_import))
                for w in t.get("import", []):
                    st = dtime.fromisoformat(w["start"])
                    en = dtime.fromisoformat(w["end"])
                    lt = s["start"].astimezone().time()
                    inside = (st <= lt < en) if st < en else (lt >= st or lt < en)
                    if inside:
                        r = float(w["rate"])
                        break
                imp.append(r)
                exp.append(float(t.get("export", 0.0)))
            cp = [dict(s, charge=0.0, export=0.0, imp=imp[i], exp=exp[i])
                  for i, s in enumerate(slots)]
            result = core_optimizer.solve(cp, soc0, self.cfg, today_date=now.date())
            if result.infeasible:
                self.log(f"Tariff comparison for {t.get('name', 'tariff')!r} "
                         "reported infeasible — skipping it this tick.", level="WARNING")
                continue
            standing = t.get("standing")
            standing_assumed = standing is None
            if standing_assumed:
                standing = assumed_standing
            c = settled(result.grid_cost, end_pct(result), imp) + float(standing) * horizon_hours / 24.0
            default_p = round(float(t.get("import_default", self.default_import)) * 100, 1)
            windows_desc = "; ".join(
                f"{round(float(w['rate']) * 100, 1)}p off-peak {w['start']}–{w['end']}"
                for w in t.get("import", []))
            import_desc = f"{windows_desc} / {default_p}p otherwise" if windows_desc else f"{default_p}p"
            rows.append((f"{t.get('name', 'tariff')} (your figures)", c, False,
                         {"import_desc": import_desc,
                          "export_p": round(float(t.get("export", 0.0)) * 100, 1),
                          "standing_p": round(float(standing) * 100, 1),
                          # only sent when true: HA stores False/0 attributes as 1e-09
                          **({"standing_assumed": True} if standing_assumed else {})},
                         horizon_hours))

        # Agile import only (per the user's own ask — export stays as
        # whatever's actually configured, not also swapped to Agile's own
        # export tariff): real, live half-hourly rates from Octopus's
        # public API, not a flat+windows approximation like the static
        # tariffs above — Agile's whole point is that it doesn't have a
        # fixed daily pattern.
        #
        # Agile only ever publishes ~1 day ahead (tomorrow's rates land
        # around 4pm today), so requiring the FULL 48h comparison horizon
        # to be covered (the first version of this) meant the comparison
        # silently failed almost all day, every day — confirmed live.
        # Compare over whatever prefix of the horizon actually has
        # published rates instead, labelled with how many hours that
        # covers, rather than pretending it's the same 48h window as
        # every other row.
        if self.agile_region and self.agile_rates:
            covered = 0
            for s in slots:
                if self._agile_rate_for(s["start"]) is None:
                    break
                covered += 1
            if covered >= 4:  # at least 2h — anything shorter isn't a useful comparison
                agile_slots = slots[:covered]
                agile_imp = [self._agile_rate_for(s["start"]) for s in agile_slots]
                # EV energy is priced separately below rather than through
                # the LP's own ev_kwh handling (zeroed here) — confirmed
                # live against real data: unlike every other row (a fixed
                # daily off-peak clock window an EV charge can always sit
                # inside), Agile has no such window, so pricing the SAME
                # real dispatched EV kWh at whatever Agile rate happens to
                # apply at IOG's own real dispatch time (this constraint's
                # only other option) isn't a real Agile-native charging
                # strategy — averaging Agile's rate implicitly like that
                # is exactly the mistake the whole-30-days-vs-7.7p analysis
                # caught: some nights beat IOG, most don't, and only a
                # genuine per-day cheapest-window search reflects that.
                ev_total_kwh = sum(s.get("ev_kwh", 0.0) for s in agile_slots)
                cp = [dict(s, charge=0.0, export=0.0, imp=agile_imp[i], exp=s["exp"], ev_kwh=0.0)
                      for i, s in enumerate(agile_slots)]
                result = core_optimizer.solve(cp, soc0, self.cfg, today_date=now.date())
                if result.infeasible:
                    self.log("Agile tariff comparison reported infeasible — "
                             "skipping it this tick.", level="WARNING")
                else:
                    hours = covered * SLOT_MIN / 60.0
                    standing = self.agile_standing_gbp * hours / 24.0
                    lo, hi = min(agile_imp) * 100, max(agile_imp) * 100
                    ev_charge_hours, _ = self._ev_schedule_settings()
                    ev_cost, ev_desc = 0.0, ""
                    if ev_total_kwh > core_optimizer.EPS and ev_charge_hours:
                        rates_by_start = {self._iso(k): v for k, v in self.agile_rates.items()}
                        window = find_cheapest_window(rates_by_start, ev_charge_hours, SLOT_MIN)
                        if window:
                            _, _, ev_avg_rate = window
                            ev_cost = ev_avg_rate * ev_total_kwh
                            ev_desc = f" · EV {ev_total_kwh:.1f}kWh @ {round(ev_avg_rate * 100, 1)}p (best window)"
                    rows.append((f"Octopus Agile (import, next {hours:.0f}h)",
                                 settled(result.grid_cost, end_pct(result), agile_imp) + standing + ev_cost, True,
                                 {"import_desc": f"{round(lo, 1)}p–{round(hi, 1)}p live half-hourly{ev_desc}",
                                  "export_p": round(agile_slots[0]["exp"] * 100, 1),
                                  "standing_p": round(self.agile_standing_gbp * 100, 1)},
                                 hours))
            else:
                self.log("Agile comparison skipped — no published rate data "
                         "yet for the upcoming slots.", level="DEBUG")

        # EDF GoElectric, live via the same Kraken API Agile above uses
        # (see poll_edf_goelec_rates) — a proper window list rather than
        # a per-slot dict, so rate_at()'s prior-day fallback covers the
        # full 48h horizon without needing Agile's own coverage-counting
        # dance. One row per term length (see poll_edf_goelec_rates for
        # why). Export uses edf_export_rate, NOT the slot's own live
        # export price — a real switch to EDF moves your export contract
        # to EDF's own rate too, unlike the Agile row above where import
        # and export stay with the same Octopus account.
        for term, prod in self.edf_goelec_products.items():
            edf_imp = [core_slots.rate_at(prod["windows"], s["start"], self.default_import)
                       for s in slots]
            cp = [dict(s, charge=0.0, export=0.0, imp=edf_imp[i], exp=self.edf_export_rate)
                  for i, s in enumerate(slots)]
            result = core_optimizer.solve(cp, soc0, self.cfg, today_date=now.date())
            if result.infeasible:
                self.log(f"EDF GoElectric ({term}) comparison reported infeasible — "
                         "skipping it this tick.", level="WARNING")
                continue
            standing = prod["standing_gbp"] * horizon_hours / 24.0
            lo, hi = min(edf_imp) * 100, max(edf_imp) * 100
            rows.append((f"EDF GoElectric ({term}, live)", settled(result.grid_cost, end_pct(result), edf_imp) + standing, True,
                         {"import_desc": f"{round(lo, 1)}p–{round(hi, 1)}p live (off-peak/day)",
                          "export_p": round(self.edf_export_rate * 100, 1),
                          "standing_p": round(prod["standing_gbp"] * 100, 1)},
                         horizon_hours))

        # Live Octopus tariffs (poll_octopus_compare_rates): real prices for
        # your region. Export stays as now, same as the Agile row: an
        # Octopus import switch doesn't change who buys your export.
        for name, prod in self.octopus_compare_products.items():
            oct_imp = [core_slots.rate_at(prod["windows"], s["start"], self.default_import) for s in slots]
            cp = [dict(s, charge=0.0, export=0.0, imp=oct_imp[i]) for i, s in enumerate(slots)]
            result = core_optimizer.solve(cp, soc0, self.cfg, today_date=now.date())
            if result.infeasible:
                self.log(f"{name} comparison reported infeasible - skipping it this tick.", level="WARNING")
                continue
            rows.append((f"{name} (live)", settled(result.grid_cost, end_pct(result), oct_imp)
                         + prod["standing_gbp"] * horizon_hours / 24.0, True,
                         {"import_desc": f"{core_octopus.describe(prod['windows'])} live",
                          "export_p": round(slots[0]["exp"] * 100, 1) if slots else None,
                          "standing_p": round(prod["standing_gbp"] * 100, 1)},
                         horizon_hours))

        # Ranked by £/day, not raw £ total — Agile's row covers whatever
        # prefix of the horizon Octopus has actually published (often far
        # short of the full 48h every other row uses), so sorting on the
        # raw total would let a row win purely for covering fewer hours,
        # independent of whether its rate is actually any cheaper.
        # Confirmed live: without this, "best" was technically still
        # correct on the day it was checked, but only because the
        # per-day gap happened to be wide enough to survive the
        # normalisation too — not something the raw-total sort actually
        # guaranteed.
        rows.sort(key=lambda r: r[1] / r[4])
        best_per_day = rows[0][1] / rows[0][4]
        html_rows = "".join(
            f"<tr><td>{n}</td><td>£{c:.2f}</td>"
            f"<td>{'—' if abs(c / h - best_per_day) < 1e-9 else f'+£{(c / h - best_per_day) * h:.2f}'}</td></tr>"
            for n, c, _, _, h in rows)
        html = ("<table class='gridlock-plan'><tr><th>Tariff</th>"
                f"<th>{horizon_hours:.0f}h cost</th><th>vs best</th></tr>" + html_rows +
                "</table>")
        ev_charge_hours, ev_high_price_notify_p = self._ev_schedule_settings()
        self.set_state("sensor.gridlock_tariff_compare", state=rows[0][0],
                       attributes={"friendly_name": "GridLock Tariff Compare",
                                   "results": [{"name": n, "cost": c, "is_live": is_live,
                                                 "cost_per_day": round(c / h * 24, 2), **rate_info}
                                               for n, c, is_live, rate_info, h in rows],
                                   "ev_schedule": {"daily_charge_hours": ev_charge_hours,
                                                    "high_price_notify_p": ev_high_price_notify_p,
                                                    "on_agile": self._is_on_agile_import()}})

    def publish_solar_forecast(self, now):
        curve = self._planning_pv_curve(now)
        horizon_end = now + timedelta(minutes=SLOT_MIN * HORIZON_SLOTS)
        fc = sorted(({"x": t.isoformat(), "y": round(kwh, 3)}
                     for t, kwh in curve.items() if now <= t < horizon_end),
                    key=lambda p: p["x"])
        today_kwh = sum(kwh for t, kwh in curve.items() if t.date() == now.date())
        tomorrow_kwh = sum(kwh for t, kwh in curve.items()
                           if t.date() == (now + timedelta(days=1)).date())
        raw = self.forecast_provider.raw_curve()
        raw_today = sum(kwh for t, kwh in raw.items() if t.date() == now.date())
        raw_tomorrow = sum(kwh for t, kwh in raw.items()
                           if t.date() == (now + timedelta(days=1)).date())
        self.set_state("sensor.gridlock_solar_forecast",
                       state=f"{today_kwh:.2f}",
                       attributes={"friendly_name": "GridLock Solar Forecast",
                                   "unit_of_measurement": "kWh",
                                   "icon": "mdi:solar-power-variant",
                                   "forecast_data": fc,
                                   "today_kwh": round(today_kwh, 2),
                                   "tomorrow_kwh": round(tomorrow_kwh, 2),
                                   "solcast_today_kwh": round(raw_today, 2),
                                   "solcast_tomorrow_kwh": round(raw_tomorrow, 2),
                                   "accuracy": self.forecast_provider.accuracy(),
                                   "source": self._planning_source(now)})

    # ------------------------------------------------------------------
    # HEAT PUMP THERMAL MODEL (GridWarm — see core/thermal.py's
    # docstring for the model itself). Prediction and the anticipation
    # curve are always advisory only. Active control of a zone's own
    # heating switch (control_entity) is a separate, explicit opt-in per
    # zone — off unless configured, gated by a per-zone pause helper,
    # and bounded by a hard safety floor + a cap on continuous off-time
    # (see core.thermal.decide_heating_command), with preconditions on
    # the device itself checked first and a read-back check after. This
    # is the one thing in GridLock that writes to a heating device at
    # all -- a hot water tank's force-heat switch, or the heat pump's
    # own space-heating power switch. Zones come from apps.yaml or from
    # the dashboard (core/space_heating.py); same code path downstream.
    # ------------------------------------------------------------------
    def _build_thermal_zone(self, z):
        """Turn one gridwarm.zones apps.yaml entry into its ThermalParams
        plus the entity IDs needed to read it each tick. Thermal mass can
        be given directly, or derived from heat_volume (a room — air plus
        furniture/fabric, an approximation) or tank_litres (a tank —
        exact water physics, no fudge factor needed) — whichever the
        entry provides."""
        if "thermal_mass_wh_per_c" in z:
            mass = float(z["thermal_mass_wh_per_c"])
        elif "tank_litres" in z:
            mass = core_thermal.thermal_mass_from_litres(float(z["tank_litres"]))
        else:
            mass = core_thermal.thermal_mass_from_volume(float(z.get("heat_volume", 30.0)))
        params = core_thermal.ThermalParams(
            heat_loss_degrees=float(z.get("heat_loss_degrees", 0.0)),
            heat_loss_watts=float(z.get("heat_loss_watts", 0.0)),
            heat_gain_static=float(z.get("heat_gain_static", 0.0)),
            heat_max_power=float(z.get("heat_max_power", 0.0)),
            heat_min_power=float(z.get("heat_min_power", 0.0)),
            heat_share=float(z.get("heat_share", 1.0)),
            heating_cop=float(z.get("heating_cop", 3.0)),
            thermal_mass_wh_per_c=mass,
            hysteresis=float(z.get("hysteresis", 0.5)),
            hysteresis_off=float(z.get("hysteresis_off", 0.1)),
            boost_threshold_degrees=float(z.get("boost_threshold_degrees", 2.0)))
        # tank_litres is what makes a zone a tank rather than a room --
        # the control defaults below differ by kind (a tank's floor is a
        # hot-water figure with a cap for anti-legionella cycles; a
        # room's is a frost/comfort floor with no cap at all).
        is_tank = "tank_litres" in z
        return {"name": z.get("name", "Zone"),
                "internal_temp_entity": z.get("internal_temp_entity"),
                "internal_temp_attribute": z.get("internal_temp_attribute"),
                # Second-choice room reading for when the first is
                # unavailable -- the heat pump's own controller sensor,
                # typically. Read the same way (climate.* auto-detected).
                "internal_temp_fallback_entity": z.get("internal_temp_fallback_entity"),
                "internal_temp_entities": list(z.get("internal_temp_entities") or []),
                "target_temp_entity": z.get("target_temp_entity"),
                "target_temp_attribute": z.get("target_temp_attribute"),
                "external_temp_entity": z.get("external_temp_entity"),
                "external_temp_constant": z.get("external_temp_constant"),
                "weather_entity": z.get("weather_entity"),
                "heating_entity": z.get("heating_entity"),
                # The heating_entity state that means "heating" -- "on" for
                # a binary/switch, or a text sensor's own word (the Midea
                # controller's active-state sensor says "Heating", and
                # unlike its compressor flag isn't also on during a hot
                # water run).
                "heating_entity_state": str(z.get("heating_entity_state", "on")),
                # A fixed target for a zone with no target entity (a room
                # with no thermostat worth trusting -- the dashboard zone
                # always works this way, its target set from the UI).
                "target_temp_constant": (float(z["target_temp_constant"])
                                         if z.get("target_temp_constant") is not None else None),
                "is_tank": is_tank,
                "cop_entity": z.get("cop_entity"),
                "anticipation_lookahead_steps": int(
                    float(z.get("anticipation_lookahead_hours", 3.0)) * 60 / THERMAL_STEP_MIN),
                # active: false keeps the zone predicted and shown on the
                # dashboard as normal, just with its anticipation forced
                # off -- it tracks whatever the thermostat's own target
                # is, no forecast-driven adjustment either way. For a
                # room you specifically want to run as cool as you can
                # get away with, rather than nudged up ahead of a cold
                # snap like the others.
                # A flow-controlled zone's plan already looks ahead at the
                # weather and prices its heat; nudging its target up as well
                # made it heat a house already at target (aiming for 20 °C
                # on a 19 °C setting ahead of a cooler evening).
                "anticipation_sensitivity": (float(z.get("anticipation_sensitivity", 0.3))
                                             if z.get("active", True) and not z.get("flow_entity") else 0.0),
                "anticipation_max_adjust": (float(z.get("anticipation_max_adjust", 2.0))
                                            if z.get("active", True) and not z.get("flow_entity") else 0.0),
                "night_setback": z.get("night_setback"),
                "warmup": z.get("warmup"),
                "recovery": z.get("recovery"),
                # Active control -- opt-in, off unless control_entity is
                # explicitly set. Everything else about this zone (the
                # prediction, the anticipation curve) stays advisory-only
                # regardless; this is the one specific switch GridWarm is
                # allowed to actually command.
                "control_entity": z.get("control_entity"),
                "control_safety_min_temp": float(z.get("control_safety_min_temp",
                                                       45.0 if is_tank else 16.0)),
                "control_max_off_hours": float(z.get("control_max_off_hours",
                                                     6.0 if is_tank else 0.0)),
                # Preconditions on the device itself (see
                # core.thermal.unmet_requirements) -- checked before every
                # write; unmet means Blocked, not a command into the void.
                "control_requires": core_space_heating.clean_requirements(
                    z.get("control_requires")),
                # Dynamic flow temperature (core/flow_control.py) -- opt-in
                # via flow_entity. The emitter rating, COP factor and
                # thermal mass are starting points that self-refine.
                "flow_entity": z.get("flow_entity"),
                "flow_min": float(z.get("flow_min", 35.0)),
                "flow_max": float(z.get("flow_max", 50.0)),
                "flow_max_step": float(z.get("flow_max_step", 3.0)),
                "flow_fallback": float(z.get("flow_fallback", 40.0)),
                "water_dt": float(z.get("water_dt", 5.0)),
                "emitter_rated_w_at_dt50": float(z.get("emitter_rated_w_at_dt50", 10000.0)),
                "config_emitter_rated_w_at_dt50": float(z.get("emitter_rated_w_at_dt50", 10000.0)),
                "cop_eta": float(z.get("cop_eta", 0.45)),
                "config_cop_eta": float(z.get("cop_eta", 0.45)),
                "config_thermal_mass_wh_per_c": mass,
                "comfort_below": float(z.get("comfort_below", 1.0)),
                "comfort_above": float(z.get("comfort_above", 1.0)),
                "tariff_optimise": bool(z.get("tariff_optimise", True)),
                "comfort_priority": str(z.get("comfort_priority", "cop")),
                "min_on_minutes": float(z.get("min_on_minutes", 0.0 if is_tank else 30.0)),
                "min_off_minutes": float(z.get("min_off_minutes", 0.0 if is_tank else 20.0)),
                "emergency_temp": float(z.get("emergency_temp", 10.0)),
                "emergency_stop_temp": float(z.get("emergency_stop_temp", 12.0)),
                "emergency_flow": float(z.get("emergency_flow", 25.0)),
                "solar_gain_w_per_kw_pv": float(z.get("solar_gain_w_per_kw_pv", 0.0)),
                "thermal_power_entity": z.get("thermal_power_entity"),
                "flow_temp_entity": z.get("flow_temp_entity"),
                "return_temp_entity": z.get("return_temp_entity"),
                "compressor_entity": z.get("compressor_entity"),
                "water_flow_entity": z.get("water_flow_entity"),
                "outdoor_voltage_entity": z.get("outdoor_voltage_entity"),
                "outdoor_current_entity": z.get("outdoor_current_entity"),
                "defrost_entity": z.get("defrost_entity"),
                "mode_entity": z.get("mode_entity"),
                "start_delta_entity": z.get("start_delta_entity"),
                "heat_counter_entity": z.get("heat_counter_entity"),
                "elec_counter_entity": z.get("elec_counter_entity"),
                "pump_power_w": float(z.get("pump_power_w", 70.0)),
                # Hot water scheduling (core/dhw_plan.py) -- set by the
                # dashboard hot water zone; None for everything else.
                "dhw": z.get("dhw"),
                # Usable-hot-water estimate — tank zones only (tank_litres
                # is what makes it a tank rather than a room in the first
                # place, see the mass branch above).
                "tank_litres": float(z["tank_litres"]) if "tank_litres" in z else None,
                "shower_temp_c": float(z.get("shower_temp_c", 40.0)),
                "cold_mains_temp_c": float(z.get("cold_mains_temp_c", 10.0)),
                "litres_per_shower": float(z.get("litres_per_shower", 40.0)),
                # The apps.yaml starting figures, kept separate from
                # params.heat_loss_degrees/heat_loss_watts (which drift
                # as they learn) so the dashboard can show "learned vs
                # where it started".
                "config_heat_loss_degrees": params.heat_loss_degrees,
                "config_heat_loss_watts": params.heat_loss_watts,
                "params": params}

    def _apply_learned_thermal(self, zone):
        """Re-apply everything previously learned about a zone (persisted
        in thermal_learning_state.json) over its configured starting
        figures -- at startup and whenever a zone is rebuilt from the
        dashboard settings, so neither resets what the model has learned
        about the house back to the defaults."""
        saved = self.thermal_learning_state.get(zone["name"], {})
        params = zone["params"]
        if saved.get("heat_loss_degrees") is not None:
            params.heat_loss_degrees = saved["heat_loss_degrees"]
        if saved.get("heat_loss_watts") is not None:
            params.heat_loss_watts = saved["heat_loss_watts"]
        if saved.get("thermal_mass_wh_per_c") is not None:
            params.thermal_mass_wh_per_c = saved["thermal_mass_wh_per_c"]
        if saved.get("heat_gain_static") is not None:
            params.heat_gain_static = saved["heat_gain_static"]
        if saved.get("emitter_w_at_dt50") is not None:
            zone["emitter_rated_w_at_dt50"] = saved["emitter_w_at_dt50"]
        # A learnt factor at the 0.8 cap came from counters reading high
        # (before 3.90.0 an unusable reading was taken as 0.8): the
        # configured one is nearer the truth.
        if saved.get("cop_eta") is not None and saved["cop_eta"] < ETA_PINNED:
            zone["cop_eta"] = saved["cop_eta"]
        if saved.get("min_output_w") is not None:
            params.heat_min_power = saved["min_output_w"]

    def _hp_live(self, zone):
        """The heat pump's own live readings a flow-controlled zone uses
        for learning and shows on the dashboard. All optional."""
        g = lambda key: (self.get_float_state(zone[key], None) if zone.get(key) else None)  # noqa: E731
        act_ent = zone.get("mode_entity") or zone.get("heating_entity")
        activity = self.get_state(act_ent) if act_ent else None
        defrost = bool(zone.get("defrost_entity")) and self.get_state(zone["defrost_entity"]) == "on"
        return {"activity": activity if activity not in ("unknown", "unavailable") else None,
                "defrost": "yes" if defrost else "no",
                "thermal_kw": g("thermal_power_entity"),
                "flow_temp": g("flow_temp_entity"),
                "return_temp": g("return_temp_entity"),
                "compressor_hz": g("compressor_entity"),
                "live_cop": g("cop_entity"),
                "flow_setpoint_live": g("flow_entity")}

    def _measure_run_cop(self, zone, now, hp, outdoor_temp):
        """Measures each heat pump run's real COP and calibrates the COP
        model from it (core/flow_control.py). The unit's own COP sensor is
        a lifetime average, useless for this; instead: heat out = water
        flow x (flow - return), electricity in = outdoor unit V x A + the
        indoor pump. Only steady running counts -- the first 10 minutes of
        a run and any defrost are skipped -- integrated over the whole run
        so the sensors' whole-degree and whole-amp steps average out. A
        finished run of 20+ minutes and 0.2+ kWh in gives one measured
        COP, which with the run's average flow and outdoor temperature
        gives the unit's true Carnot factor: heating runs calibrate the
        heating planner, hot water runs the hot water planner."""
        g = lambda key: (self.get_float_state(zone[key], None) if zone.get(key) else None)  # noqa: E731
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        mode_raw = str(self.get_state(zone["mode_entity"]) or "").lower() if zone.get("mode_entity") else ""
        defrost = bool(zone.get("defrost_entity")) and self.get_state(zone["defrost_entity"]) == "on"
        running = (hp.get("compressor_hz") or 0) > 5
        mode = ("heating" if "heat" in mode_raw else "dhw" if "dhw" in mode_raw else None) if running else None
        run = learn.get("cop_run")
        if run and run.get("mode") != mode:
            self._finish_cop_run(zone, run, now)
            run = None
        if mode and run is None:
            run = {"mode": mode, "start": now.isoformat(), "prev": now.isoformat(),
                   "th_wh": 0.0, "el_wh": 0.0, "flow_t": 0.0, "out_t": 0.0, "steady_h": 0.0}
        if run is not None:
            try:
                dt_h = (now - self._iso(run["prev"])).total_seconds() / 3600.0
                age_min = (now - self._iso(run["start"])).total_seconds() / 60.0
            except (ValueError, TypeError, KeyError):
                dt_h, age_min = 0.0, 0.0
            th = core_flow.measured_thermal_w(g("water_flow_entity"), hp.get("flow_temp"), hp.get("return_temp"))
            el = core_flow.measured_electric_w(g("outdoor_voltage_entity"), g("outdoor_current_entity"),
                                               zone.get("pump_power_w", 70.0))
            if 0.0 < dt_h <= 0.3 and age_min >= 10 and not defrost and th is not None and el is not None:
                run["th_wh"] += th * dt_h
                run["el_wh"] += el * dt_h
                run["flow_t"] += (hp.get("flow_temp") or 0.0) * dt_h
                run["out_t"] += (outdoor_temp or 0.0) * dt_h
                run["steady_h"] += dt_h
            run["prev"] = now.isoformat()
        learn["cop_run"] = run

    def _finish_cop_run(self, zone, run, now):
        if run.get("steady_h", 0.0) < 20 / 60.0:
            return
        cop = core_flow.run_cop(run["th_wh"], run["el_wh"])
        if cop is None:
            return
        avg_flow = run["flow_t"] / run["steady_h"]
        avg_out = run["out_t"] / run["steady_h"]
        eta = core_flow.implied_eta(cop, avg_flow, avg_out)
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        runs = learn.setdefault("cop_runs", [])
        runs.append({"ts": now.isoformat(), "mode": run["mode"], "cop": round(cop, 2),
                     "flow": round(avg_flow, 1), "outdoor": round(avg_out, 1),
                     "heat_kwh": round(run["th_wh"] / 1000.0, 2), "elec_kwh": round(run["el_wh"] / 1000.0, 2),
                     "eta": round(eta, 3) if eta is not None else None})
        learn["cop_runs"] = runs[-30:]
        counters = bool(zone.get("heat_counter_entity") and zone.get("elec_counter_entity"))
        # With the unit's kWh counters the COP model is calibrated from whole
        # days instead (_cop_calibrate); single runs only stand in without them.
        if eta is not None and 0.2 <= eta <= 0.8 and not counters:
            if run["mode"] == "heating":
                zone["cop_eta"] = min(0.8, max(0.2, core_flow.blend(zone["cop_eta"], eta, alpha=0.2)))
                learn["cop_eta"] = zone["cop_eta"]
            else:
                hw_learn = self.thermal_learning_state.setdefault("Hot water", {})
                prev = hw_learn.get("dhw_cop_eta") or 0.45
                hw_learn["dhw_cop_eta"] = min(0.8, max(0.2, core_flow.blend(prev, eta, alpha=0.2)))
        self._log_decision(f"GridWarm: measured {'heating' if run['mode'] == 'heating' else 'hot water'} run",
                           f"COP {cop:.2f} at {avg_flow:.0f}°C flow, {avg_out:.0f}°C outside "
                           f"({run['th_wh'] / 1000:.1f} kWh heat for {run['el_wh'] / 1000:.1f} kWh)")
        self._save_json("thermal_learning_state.json", self.thermal_learning_state)

    def _cop_settings(self):
        return core_cop.clean_settings(self._load_dashboard_json("cop_settings.json", {}))

    def _cop_tick(self, zone, now, hp, outdoor, heat_rate_curve):
        """Credit the heat pump counters' increase since the last tick to what
        it was doing (core/cop_report.py), once per tick whichever zone reads
        it, then once a day calibrate the COP model from the week's totals."""
        if self._cop_tick_at == now:
            return
        self._cop_tick_at = now
        heat = self.get_float_state(zone["heat_counter_entity"], None)
        elec = self.get_float_state(zone["elec_counter_entity"], None)
        mode = core_cop.mode_of(self.get_state(zone["mode_entity"]) if zone.get("mode_entity") else None,
                                hp.get("compressor_hz"))
        price_p = None
        try:
            price_p = float(heat_rate_curve[0]) * 100.0 if heat_rate_curve else None
        except (TypeError, ValueError, IndexError):
            price_p = None
        if core_cop.add_reading(self._cop_ledger, now.astimezone(self._local_tz()), heat, elec, mode,
                                outdoor, hp.get("flow_temp"), price_p):
            # ~200 KB: every 30 min (and on stop, terminate()), not every tick.
            saved = getattr(self, "_cop_saved_at", None)
            if saved is None or now - saved >= timedelta(minutes=30) or now < saved:
                self._cop_saved_at = now
                self._save_json("cop_ledger.json", self._cop_ledger)
        self._cop_calibrate(zone, now)

    def _cop_calibrate(self, zone, now):
        """Once a day: the COP model's Carnot factor for heating and for hot
        water from the last week's counter totals (pooled; one day's split is
        too lumpy). Capped at the model's 0.8 -- this unit's measured heating
        COP goes beyond what the model can express, so it settles at the top."""
        today = now.astimezone(self._local_tz()).date()
        if self._cop_calibrated_day == today:
            return
        self._cop_calibrated_day = today
        cfg = self._cop_settings()
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        hw_learn = self.thermal_learning_state.setdefault("Hot water", {})
        notes = []
        for mode in ("heating", "dhw"):
            pooled = core_cop.pooled_mode(self._cop_ledger, mode, today, cfg)
            if not pooled:
                continue
            cop, flow, outdoor, _ = pooled
            eta = core_flow.implied_eta(cop, flow, outdoor)
            if eta is None or eta > 0.8:
                # Beyond what an air-source unit does: the counters read high
                # (this unit's say COP 6-7). Taking that as "the best
                # possible" pinned the model at 0.8, which made the plan's
                # smoothing and comfort costs outweigh the electricity.
                notes.append(f"{'heating' if mode == 'heating' else 'hot water'} COP {cop:.1f} "
                             f"is beyond what the model allows: not used")
                continue
            eta = max(0.2, eta)
            if mode == "heating":
                zone["cop_eta"] = round(core_flow.blend(zone["cop_eta"], eta, alpha=0.5), 3)
                learn["cop_eta"] = zone["cop_eta"]
                notes.append(f"heating COP {cop:.1f} at {flow:.0f}°C flow -> factor {zone['cop_eta']:.2f}")
            else:
                prev = hw_learn.get("dhw_cop_eta") or 0.45
                hw_learn["dhw_cop_eta"] = round(core_flow.blend(prev, eta, alpha=0.5), 3)
                notes.append(f"hot water COP {cop:.1f} at {flow:.0f}°C flow -> factor {hw_learn['dhw_cop_eta']:.2f}")
        mass_note = self._learn_mass_daily(zone, today)
        if mass_note:
            self._save_json("thermal_learning_state.json", self.thermal_learning_state)
            self._log_decision("GridWarm: thermal mass learned", mass_note)
        if notes:
            self._save_json("thermal_learning_state.json", self.thermal_learning_state)
            self._log_decision("GridWarm: COP model calibrated", "Last 7 days from the unit's meters: " + "; ".join(notes))
        self._publish_cop(today, cfg)

    def _learn_mass_daily(self, zone, today, days=7, fit_days=30):
        """The house's thermal mass from the last week's metered heating
        (core/flow_control.py mass_from_daily_heat): each complete day's
        heating kWh from the unit's counters, the day's mean outdoor
        temperature, and the day's mean room temperature as GridWarm saw
        it (the room right now stands in for days from before it kept
        that). -> a note for the log, or None."""
        if zone.get("is_tank") or not zone.get("flow_entity"):
            return None
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        indoor = learn.get("indoor_days") or {}
        now_temp = learn.get("last_indoor")
        all_rows = []
        for k in [k for k in sorted(self._cop_ledger.get("days") or {}) if k < today.isoformat()][-fit_days:]:
            day = self._cop_ledger["days"][k]
            acc = indoor.get(k)
            ind = acc[0] / acc[1] if acc and acc[1] >= 100 else now_temp
            out = day["out_all"] / day["hours"] if day.get("hours") else None
            if day.get("hours", 0) < 20:
                continue
            all_rows.append({"heat_kwh": day["heat"].get("heating", 0.0), "indoor": ind, "outdoor": out})
        rows = all_rows[-days:]
        params = zone["params"]
        # A month of days gives a line: its slope is the heat loss, and where
        # it crosses zero is the free heat (people, appliances, cooking). With
        # too few or too similar days, keep the free heat and fit the mass.
        fit = core_flow.fit_daily_balance(all_rows, params.heat_loss_degrees, params.heat_loss_watts)
        gains_note = ''
        if fit is not None:
            mass, gains = fit
            g_before = params.heat_gain_static
            params.heat_gain_static = gains if not learn.get("gains_from_meters") else core_flow.blend(g_before, gains, alpha=0.3)
            learn["heat_gain_static"] = params.heat_gain_static
            learn["gains_from_meters"] = today.isoformat()
            gains_note = f"; free heat {g_before:.0f} -> {params.heat_gain_static:.0f} W ({len(all_rows)} days)"
        else:
            mass = core_flow.mass_from_daily_heat(rows, params.heat_loss_degrees, params.heat_loss_watts,
                                                  params.heat_gain_static)
        if mass is None:
            return None
        before = params.thermal_mass_wh_per_c
        # The first daily figure replaces a starting value outright; after
        # that each day moves it part of the way.
        first = not learn.get("mass_from_meters")
        params.thermal_mass_wh_per_c = mass if first else core_flow.blend(before, mass, alpha=0.3)
        learn["thermal_mass_wh_per_c"] = params.thermal_mass_wh_per_c
        learn["mass_from_meters"] = today.isoformat()
        return (f"metered heating: thermal mass {before:.0f} -> {params.thermal_mass_wh_per_c:.0f} Wh/°C "
                f"(this fit {mass:.0f}){gains_note}")

    def _publish_cop(self, today, cfg):
        """sensor.gridlock_cop: the headline numbers (the tab reads the full
        ledger itself)."""
        summ = core_cop.summarise(self._cop_ledger, today, cfg, show_days=0)
        p = summ["periods"]
        state = p["week"]["cop"] if p["week"]["cop"] is not None else "unknown"
        attrs = {"friendly_name": "GridLock heat pump COP", "icon": "mdi:heat-pump-outline",
                 "season_start": summ["season_start"]}
        for key, per in p.items():
            for k in ("cop", "heating_cop", "dhw_cop", "heat_kwh", "elec_kwh", "p_per_kwh_heat"):
                if per.get(k) is not None:
                    attrs[f"{key}_{k}"] = per[k]
        self.set_state("sensor.gridlock_cop", state=state, attributes=attrs)

    def _monthly_statistics(self, ids, types, years=3):
        """HA's long-term statistics by calendar month (HA's own timezone):
        {statistic_id: {"YYYY-MM": {type: value}}}. Empty when the recorder
        action isn't there or fails."""
        ids = [i for i in ids if i]
        if not ids:
            return {}
        start = (self.get_now() - timedelta(days=366 * years)).replace(microsecond=0).isoformat()
        try:
            resp = self.call_service("recorder/get_statistics", statistic_ids=ids, start_time=start,
                                     period="month", types=types, return_response=True) or {}
        except Exception as exc:  # noqa: BLE001 - history is a nicety; retried next run
            self.log(f"Monthly history: recorder statistics unavailable ({exc!r})", level="WARNING")
            return {}
        stats = None
        for layer in (resp, resp.get("result"), resp.get("response"),
                      (resp.get("result") or {}).get("response") if isinstance(resp.get("result"), dict) else None):
            if isinstance(layer, dict) and isinstance(layer.get("statistics"), dict):
                stats = layer["statistics"]
                break
        tz = self._local_tz()
        out = {}
        for sid, rows in (stats or {}).items():
            for r in rows or []:
                try:
                    m = self._iso(str(r["start"])).astimezone(tz).strftime("%Y-%m")
                except (KeyError, TypeError, ValueError):
                    continue
                out.setdefault(sid, {})[m] = {k: r.get(k) for k in types}
        return out

    def _import_month_history(self, kwargs):
        """Heat pump meter totals per month into the COP ledger (months before
        it began), and each car's miles and energy added per month."""
        zones = (getattr(self, "_ui_zone_cache", None) or (None, None, None))[1] or []
        zone = next((z for z in zones
                     if not z.get("is_tank") and z.get("heat_counter_entity") and z.get("elec_counter_entity")), None)
        if zone:
            st = self._monthly_statistics([zone["heat_counter_entity"], zone["elec_counter_entity"],
                                           zone.get("external_temp_entity")], ["change", "mean"])
            heat = st.get(zone["heat_counter_entity"]) or {}
            elec = st.get(zone["elec_counter_entity"]) or {}
            out = st.get(zone.get("external_temp_entity")) or {}
            months = {m: {"heat": heat[m].get("change"), "elec": elec[m].get("change"),
                          "outdoor": (out.get(m) or {}).get("mean")}
                      for m in heat if m in elec and (heat[m].get("change") or 0) >= 0 and (elec[m].get("change") or 0) >= 0}
            if months and months != self._cop_ledger.get("imported"):
                core_cop.set_imported(self._cop_ledger, months)
                self._save_json("cop_ledger.json", self._cop_ledger)
        self._ev_import_month_history()

    def _ev_import_month_history(self):
        """Each car's miles (odometer) and energy added per month, from HA's
        long-term statistics, into the session file (core/ev_history.py)."""
        stems = list(getattr(self, "ev_vehicle_stems", None) or [])
        if not stems:
            return
        ids = {stem: (f"sensor.{stem}_odometer", f"sensor.{stem}_charge_energy_added") for stem in stems}
        st = self._monthly_statistics([i for pair in ids.values() for i in pair], ["change"])
        imported = {}
        for stem, (odo, added) in ids.items():
            unit = self.get_state(odo, attribute="unit_of_measurement")
            rows = {}
            for m, r in (st.get(odo) or {}).items():
                if (r.get("change") or 0) > 0:
                    rows.setdefault(m, {})["miles"] = round(core_evh.to_miles(r["change"], unit), 1)
            for m, r in (st.get(added) or {}).items():
                if (r.get("change") or 0) > 0:
                    rows.setdefault(m, {})["added_kwh"] = round(r["change"], 2)
            if rows:
                imported[stem] = rows
        if not isinstance(getattr(self, "_ev_sessions", None), dict):
            self._ev_sessions = {}
        if imported and imported != self._ev_sessions.get("imported"):
            self._ev_sessions["imported"] = imported
            self._save_json("ev_sessions.json", self._ev_sessions)

    def _cop_backfill(self, kwargs):
        """Once, while the ledger is empty: rebuild it from the counters' and
        activity sensor's history, ticking through it every 5 minutes as
        the engine would have."""
        if self._cop_ledger["days"]:
            return
        zones = (getattr(self, "_ui_zone_cache", None) or (None, None, None))[1] or []
        zone = next((z for z in zones
                     if not z.get("is_tank") and z.get("heat_counter_entity") and z.get("elec_counter_entity")), None)
        if not zone:
            tries = (kwargs or {}).get("tries", 0)
            if tries < 10:   # GridWarm's zones load on the first tick
                self.run_in(self._cop_backfill, 120, tries=tries + 1)
            return
        now = self.get_now()
        start = now - timedelta(days=PV_COUNTER_BACKFILL_DAYS)
        ents = {"heat": zone["heat_counter_entity"], "elec": zone["elec_counter_entity"],
                "mode": zone.get("mode_entity"), "out": zone.get("external_temp_entity"),
                "flow": zone.get("flow_temp_entity")}
        series = {}
        try:
            for key, ent in ents.items():
                if not ent:
                    continue
                rows = []
                for st in ((self.get_history(entity_id=ent, start_time=start, end_time=now, no_attributes=True)
                            or [[]])[0] or []):
                    t = st.get("last_changed")
                    t = t if hasattr(t, "isoformat") else datetime.fromisoformat(str(t))
                    v = st.get("state")
                    if v in (None, "unknown", "unavailable", ""):
                        continue
                    rows.append((t, v))
                series[key] = sorted(rows, key=lambda r: r[0])
        except Exception as exc:  # noqa: BLE001 - tried again at the next start
            self.log(f"COP backfill: history fetch failed ({exc!r})", level="WARNING")
            return
        if len(series.get("heat") or []) < 2 or len(series.get("elec") or []) < 2:
            return
        import bisect

        def at(key, t, num=True):
            rows = series.get(key) or []
            i = bisect.bisect_right([r[0] for r in rows], t) - 1
            if i < 0:
                return None
            try:
                return float(rows[i][1]) if num else rows[i][1]
            except (TypeError, ValueError):
                return None
        tz = self._local_tz()
        t = series["heat"][0][0].replace(second=0, microsecond=0) + timedelta(minutes=5)
        ledger = core_cop.clean_ledger({})
        while t < now:
            core_cop.add_reading(ledger, t.astimezone(tz), at("heat", t), at("elec", t),
                                 core_cop.mode_of(at("mode", t, num=False)), at("out", t), at("flow", t))
            t += timedelta(minutes=5)
        if not ledger["days"]:
            return
        self._cop_ledger = ledger
        self._save_json("cop_ledger.json", ledger)
        self._cop_calibrated_day = None
        self.log(f"COP backfill: {len(ledger['days'])} days rebuilt from the heat pump's counters")

    def _cop_breakdown(self, zone, now):
        """COP over four spans, for the dashboard:
        - run: the current run so far, from GridWarm's own measurement
          (flow x ΔT out, outdoor unit V x A + pump in -- the current
          sensor reads whole amps, so it's approximate);
        - last_run: the last finished, measured run;
        - week / month: the unit's own heat-out and electricity-in kWh
          counters, differenced against a daily snapshot (kept 32 days);
          None until enough electricity has gone through for whole-kWh
          counters to mean something;
        - lifetime: the same counters' totals -- what the unit's own COP
          sensor shows."""
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        out = {"run": None, "last_run": None, "week": None, "month": None, "lifetime": None,
               "run_unmeasurable": False}
        # A run figure is only shown when it's physically believable: an
        # implied Carnot fraction above 0.8 means the electricity reading
        # is short (a whole-amp current sensor reading 1 A while the unit
        # makes 5 kW of heat gave "COP 13.5").
        run = learn.get("cop_run")
        if run and (run.get("el_wh") or 0.0) >= 100.0 and run.get("steady_h"):
            cop = run["th_wh"] / run["el_wh"]
            eta = core_flow.implied_eta(cop, run["flow_t"] / run["steady_h"], run["out_t"] / run["steady_h"])
            if eta is not None and eta <= 0.8:
                out["run"] = round(cop, 1)
            else:
                out["run_unmeasurable"] = True
        runs = learn.get("cop_runs") or []
        if runs and runs[-1].get("eta") is not None and runs[-1]["eta"] <= 0.8:
            out["last_run"] = runs[-1].get("cop")
        elif runs:
            out["run_unmeasurable"] = True
        if not (zone.get("heat_counter_entity") and zone.get("elec_counter_entity")):
            return out
        heat = self.get_float_state(zone["heat_counter_entity"], None)
        elec = self.get_float_state(zone["elec_counter_entity"], None)
        if heat is None or elec is None:
            return out
        if elec > 0:
            out["lifetime"] = round(heat / elec, 2)
        snaps = learn.setdefault("cop_counter_snaps", [])
        day = now.astimezone().date().isoformat()
        if not snaps or snaps[-1][0] != day:
            snaps.append([day, heat, elec])
            del snaps[:-32]
        for key, days in (("week", 7), ("month", 30)):
            base = snaps[max(0, len(snaps) - 1 - days)]
            d_heat, d_elec = heat - base[1], elec - base[2]
            if d_elec >= 5.0 and d_heat > 0:
                out[key] = round(d_heat / d_elec, 1)
        return out

    def _learn_water_offset(self, zone, state, now, internal_temp, hp):
        """Adds this tick to the day's heating totals (time switched on, flow
        setpoint, metered heat) and, once a day, learns from them how far the
        water really averages above what the setpoint implies
        (core/flow_control.py learn_water_offset)."""
        heat = self.get_float_state(zone["heat_counter_entity"], None) if zone.get("heat_counter_entity") else None
        if heat is None or not zone.get("control_entity"):
            return
        today = now.astimezone(self._local_tz()).date().isoformat()
        days = state.setdefault("flow_days", {})
        mode = core_cop.mode_of(hp.get("activity"), hp.get("compressor_hz"))
        last = state.get("flow_last")
        # The counter steps in whole kWh and lags: a step just after a run
        # belongs to that run, so credit the last thing the unit heated.
        run_mode = mode if mode in ("heating", "dhw") else (last or {}).get("run_mode")
        state["flow_last"] = {"ts": now.isoformat(), "heat": heat, "run_mode": run_mode}
        if last:
            try:
                hours = (now - self._iso(last["ts"])).total_seconds() / 3600.0
                step = heat - float(last["heat"])
            except (ValueError, TypeError, KeyError):
                hours, step = 0.0, 0.0
            # In a steady run the setpoint follows the water, so the gap between
            # the two says nothing about what a setting delivers.
            steady = (state.get("steady") or {}).get("phase") == "run"
            if 0.0 < hours <= 0.5 and 0.0 <= step <= 10.0 and not steady:
                day = days.setdefault(today, {"hours": 0.0, "set_h": 0.0, "room_h": 0.0, "heat_kwh": 0.0})
                if last.get("run_mode") == "heating":
                    day["heat_kwh"] += step
                sp = hp.get("flow_setpoint_live")
                if mode != "dhw" and sp is not None and self.get_state(zone["control_entity"]) == "on":
                    day["hours"] += hours
                    day["set_h"] += sp * hours
                    day["room_h"] += float(internal_temp) * hours
        for k in sorted(days)[:-10]:
            days.pop(k, None)
        if state.get("flow_offset_day") == today:
            return
        state["flow_offset_day"] = today
        rows = [{"heat_kwh": v["heat_kwh"], "hours": v["hours"], "setpoint": v["set_h"] / v["hours"],
                 "room": v["room_h"] / v["hours"]} for k, v in sorted(days.items()) if k < today and v["hours"] > 0]
        offset = core_flow.learn_water_offset(rows, zone["emitter_rated_w_at_dt50"], zone["water_dt"])
        if offset is not None:
            before = state.get("water_offset")
            state["water_offset"] = round(offset, 2)
            self._log_decision("GridWarm: water temperature offset learned",
                               f"The water averages {offset:.1f}°C above what the setting implies"
                               + (f" (was {before:.1f})" if before is not None else ""))

    def _water_split(self, zone):
        """The flow/return split to plan with: water_dt, less what the water
        really averages above its setpoint (learned). Everything that turns a
        setpoint into radiator output, or back, takes setpoint - split/2 as
        the mean water temperature."""
        offset = self.thermal_learning_state.get(zone["name"], {}).get("water_offset") or 0.0
        return zone["water_dt"] - 2.0 * offset

    def _measured_cop(self, zone, now):
        """(COP, scale): the heating COP from the unit's own counters over the
        last week, and what to multiply the COP model by so the plan's
        electricity and cost match it. The model itself still weighs one flow
        temperature against another; (None, 1.0) without a week of meters."""
        if zone.get("is_tank") or not (zone.get("heat_counter_entity") and zone.get("elec_counter_entity")):
            return None, 1.0
        # Only together with the learned water offset: the model's low heat and
        # low COP roughly cancel in the electricity the battery plan sees, so
        # correcting one alone would leave it short.
        if self.thermal_learning_state.get(zone["name"], {}).get("water_offset") is None:
            return None, 1.0
        today = now.astimezone(self._local_tz()).date()
        pooled = core_cop.pooled_mode(self._cop_ledger, "heating", today, self._cop_settings())
        if not pooled:
            return None, 1.0
        cop, flow, outdoor, _ = pooled
        # Against the setpoints the week was run at, as that's what the plan
        # prices its slots by; the water itself runs hotter than that.
        days = [v for k, v in sorted((self.thermal_learning_state.get(zone["name"], {}).get("flow_days")
                                      or {}).items())[-7:] if v["hours"] > 0]
        hours = sum(v["hours"] for v in days)
        setpoint = sum(v["set_h"] for v in days) / hours if hours >= 6.0 else min(flow, zone["flow_max"])
        model = core_flow.cop_estimate(setpoint, outdoor, zone["cop_eta"])
        return cop, min(2.5, max(0.5, cop / model))

    def _cop_scale_at_water(self, zone, now):
        """What to multiply the COP model by at the water's real temperature
        (a steady plan's) to match the last week's meters. 1.0 without them."""
        if not (zone.get("heat_counter_entity") and zone.get("elec_counter_entity")):
            return 1.0
        today = now.astimezone(self._local_tz()).date()
        pooled = core_cop.pooled_mode(self._cop_ledger, "heating", today, self._cop_settings())
        if not pooled:
            return 1.0
        cop, flow, outdoor, _ = pooled
        return min(2.5, max(0.5, cop / core_flow.cop_estimate(flow, outdoor, zone["cop_eta"])))

    def _steady_run(self, zone, now, room, target):
        """Where the house is in its run and rest (core_flow.steady_phase), with
        a stop that doesn't depend on the room sensor: STEADY_MAX_HOURS of
        running without the house reading any warmer and the plan takes over
        until it's at target (a stuck thermometer, or a window left open).
        -> "run", "rest", or None for the plan."""
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        st = learn.get("steady") or {}
        phase = core_flow.steady_phase(st.get("phase"), room, target)
        if phase != "run" or st.get("phase") != "run" or room >= st.get("temp", room) + 0.3:
            st = {"phase": phase, "since": now.isoformat(), "temp": room}
        learn["steady"] = st
        try:
            hours = (now - self._iso(st["since"])).total_seconds() / 3600.0
        except (ValueError, TypeError, KeyError):
            hours = 0.0
        return None if phase == "run" and hours >= STEADY_MAX_HOURS else phase

    def _expected_cycle(self, zone, heat_kwh):
        """Roughly how the unit will deliver heat_kwh over a day: hours of
        running at its learned minimum output, and the length of its recent
        runs. None until both are known, or if it would hardly rest."""
        min_w = self.thermal_learning_state.get(zone["name"], {}).get("min_output_w")
        run_min = (getattr(self, "_cycling", None) or {}).get("median_min")
        if not min_w or not run_min or run_min < 10 or heat_kwh <= 0:
            return None
        run_h = min(24.0, heat_kwh * 1000.0 / min_w)
        if run_h > 20.0:
            return None
        return {"run_hours": round(run_h, 1), "runs": max(1, int(round(run_h * 60.0 / run_min))),
                "run_min": int(run_min)}

    def _check_cycling(self, sessions, now):
        """Watches for short cycling (core/flow_control.py cycling_stats) and
        says so once a day if it happens."""
        ent = next((e for e in sessions if e.endswith("compressor_running")), None)
        stats = core_flow.cycling_stats(sessions[ent], now) if ent else None
        self._cycling = stats
        if not stats or stats["verdict"] != "short_cycling":
            return
        learn = self.thermal_learning_state.setdefault("_cycling", {})
        today = now.astimezone(self._local_tz()).date().isoformat()
        if learn.get("notified") == today:
            return
        learn["notified"] = today
        self._save_json("thermal_learning_state.json", self.thermal_learning_state)
        text = (f"{stats['short_runs']} compressor runs under {core_flow.SHORT_RUN_MINUTES:.0f} minutes in the last "
                f"24 hours, up to {stats['max_starts_per_hour']} starts in an hour.")
        self._log_decision("GridWarm: heat pump short cycling", text)
        self._notify("GridLock: heat pump is short cycling", text)

    def _update_flow_learning(self, zone, now, internal_temp, external_temp, heating_on, hp):
        """Learns the three numbers dynamic flow control depends on, from
        the heat pump's own live readings while it's heating:
        - the emitter (radiator) rating, from measured thermal output vs
          how far the mean water temperature is above the room;
        - the COP factor (fraction of Carnot), from the live COP sensor
          vs flow and outdoor temperature;
        - the house's thermal mass, from heat delivered over a continuous
          heating run of an hour or more vs how much the room rose
          (shorter intervals drown in the thermometer's 0.1 °C steps).
        Same gradual EMA blend as every other learned figure here, each
        clamped to a physically plausible range. Must run BEFORE
        _update_thermal_learning, which overwrites the prior-tick state
        this reads."""
        if not zone["flow_entity"]:
            return
        state = self.thermal_learning_state.setdefault(zone["name"], {})
        params = zone["params"]
        if internal_temp is not None:
            day_key = now.astimezone(self._local_tz()).date().isoformat()
            indoor = state.setdefault("indoor_days", {})
            acc = indoor.setdefault(day_key, [0.0, 0])
            acc[0] += float(internal_temp)
            acc[1] += 1
            for k in sorted(indoor)[:-10]:
                indoor.pop(k, None)
            state["last_indoor"] = float(internal_temp)
            self._learn_water_offset(zone, state, now, internal_temp, hp)
            # Learn the thermal mass (and the free heat) straight away the
            # first time, rather than waiting for tomorrow's daily
            # calibration. Once per start, so a fit that can't settle yet
            # isn't re-blended every tick.
            tried = self.__dict__.setdefault("_gains_tried", set())
            if (not (state.get("mass_from_meters") and state.get("gains_from_meters"))
                    and zone["name"] not in tried and (self._cop_ledger or {}).get("days")):
                tried.add(zone["name"])
                note = self._learn_mass_daily(zone, now.astimezone(self._local_tz()).date())
                if note:
                    self._save_json("thermal_learning_state.json", self.thermal_learning_state)
                    self._log_decision("GridWarm: thermal mass learned", note)
        thermal_w = (hp["thermal_kw"] or 0.0) * 1000.0
        prior_ts, prior_on = state.get("ts"), state.get("heating_on")
        try:
            elapsed_h = (now - self._iso(prior_ts)).total_seconds() / 3600.0 if prior_ts else None
        except (ValueError, TypeError):
            elapsed_h = None
        # Mean water temperature over the last 20 min of heating: the
        # radiators are only learned once it has settled. While the system
        # is warming from cold, most of the heat goes into the water and
        # the radiators' own metal, not the room -- counting it as room
        # output at a still-low water temperature inflated the rating
        # (27 kW -> 41 kW in one cold start).
        hist = state.get("emitter_hist") or []
        if heating_on and thermal_w > 300.0 and hp["flow_temp"] is not None and hp["return_temp"] is not None:
            hist.append([now.isoformat(), (hp["flow_temp"] + hp["return_temp"]) / 2.0])
            try:
                hist = [h for h in hist if (now - self._iso(h[0])).total_seconds() <= 20 * 60]
            except (ValueError, TypeError):
                hist = hist[-1:]
        else:
            hist = []
        state["emitter_hist"] = hist
        try:
            span_min = (now - self._iso(hist[0][0])).total_seconds() / 60.0 if hist else 0.0
        except (ValueError, TypeError):
            span_min = 0.0
        settled = span_min >= 15.0 and (max(h[1] for h in hist) - min(h[1] for h in hist)) <= 1.0
        if heating_on and thermal_w > 300.0:
            if settled:
                mean = hist[-1][1]
                obs = core_flow.implied_emitter_rating(thermal_w, mean, internal_temp)
                if obs is not None and 500.0 <= obs <= 100000.0:
                    zone["emitter_rated_w_at_dt50"] = core_flow.blend(zone["emitter_rated_w_at_dt50"], obs)
            # The controller's COP sensor is a lifetime average (total kWh
            # out / total kWh in), not a live figure -- learning the Carnot
            # factor from it per tick would just learn a constant. eta
            # stays at its configured value until a real per-run COP
            # source exists.
            # The compressor's real minimum output: once it's been running
            # steadily for 15 min, note its speed; whenever it sits within a
            # few Hz of the slowest it's ever been seen running, the heat it
            # delivers there is what it can turn down to. Blended in, so one
            # odd reading (a defrost, a start-up) can't swing it.
            hz = hp.get("compressor_hz")
            if hz and hz > 5:
                on_since = state.get("comp_on_since")
                if not on_since:
                    state["comp_on_since"] = now.isoformat()
                else:
                    try:
                        steady_min = (now - self._iso(on_since)).total_seconds() / 60.0
                    except (ValueError, TypeError):
                        steady_min = 0.0
                    # Only genuinely slow running counts: "the slowest seen so
                    # far" is no minimum at all if the only steady run so far
                    # was a hard one (a full-power run was learned as a 6.8 kW
                    # "minimum" and pushed the plan to 41 °C flow).
                    if steady_min >= 15 and hz <= MIN_OUTPUT_LEARN_MAX_HZ:
                        state["min_hz"] = min(state.get("min_hz") or hz, hz)
                        if hz <= state["min_hz"] + 3 and 300 < thermal_w < 15000:
                            learned = core_flow.blend(params.heat_min_power or thermal_w, thermal_w, alpha=0.2)
                            params.heat_min_power = min(max(learned, 300.0), params.heat_max_power or 7000.0)
                            state["min_output_w"] = params.heat_min_power
            else:
                state["comp_on_since"] = None
            run = state.get("heat_run")
            if run is None or not prior_on or elapsed_h is None or elapsed_h > 0.3:
                run = {"start_ts": now.isoformat(), "start_temp": internal_temp, "wh": 0.0, "loss_wh": 0.0}
            else:
                loss_w = core_flow.steady_state_loss_w(internal_temp, external_temp, params)
                run["wh"] += thermal_w * elapsed_h
                run["loss_wh"] += loss_w * elapsed_h
                try:
                    run_h = (now - self._iso(run["start_ts"])).total_seconds() / 3600.0
                except (ValueError, TypeError, KeyError):
                    run_h = 0.0
                rise = internal_temp - run["start_temp"]
                # Thermal mass is learned once a day from the metered heat
                # (_learn_mass_daily); a run's rise is too rare to learn
                # from when the heating holds the room rather than lifts it.
                if run_h >= 1.0 and rise >= 0.3:
                    run = {"start_ts": now.isoformat(), "start_temp": internal_temp, "wh": 0.0, "loss_wh": 0.0}
            state["heat_run"] = run
        else:
            state["heat_run"] = None
            if not (hp.get("compressor_hz") or 0) > 5:
                state["comp_on_since"] = None
        state["emitter_w_at_dt50"] = zone["emitter_rated_w_at_dt50"]
        state["cop_eta"] = zone["cop_eta"]
        state["thermal_mass_wh_per_c"] = params.thermal_mass_wh_per_c

    def _update_dhw_learning(self, zone, now, tank_temp, heating_on):
        """Learns when this house draws hot water (core/dhw_plan.py's
        usage profile): every tick's tank-temperature drop beyond
        standing loss, while not heating, is hot water used in that
        half-hour of the day; today's buckets are blended into the
        learned profile at the first tick of each new day."""
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        params = zone["params"]
        local = now.astimezone()
        date_key = local.date().isoformat()
        bucket = core_dhw.profile_bucket(local)
        day = learn.get("dhw_day_buckets")
        if learn.get("dhw_day_date") != date_key:
            if day is not None and learn.get("dhw_day_date"):
                learn["dhw_profile"] = core_dhw.blend_day_into_profile(learn.get("dhw_profile"), day)
                learn["dhw_profile_days"] = int(learn.get("dhw_profile_days", 0)) + 1
            day = [None] * core_dhw.PROFILE_SLOTS
            learn["dhw_day_date"] = date_key
        prev_ts, prev_temp, prev_on = learn.get("dhw_prev_ts"), learn.get("dhw_prev_temp"), learn.get("dhw_prev_on")
        if prev_ts is not None:
            try:
                elapsed_h = (now - self._iso(prev_ts)).total_seconds() / 3600.0
            except (ValueError, TypeError):
                elapsed_h = None
            if elapsed_h is not None:
                wh = core_dhw.draw_wh(prev_temp, tank_temp, elapsed_h, params.heat_loss_watts,
                                      params.thermal_mass_wh_per_c, heating_on or bool(prev_on))
                if wh is not None:
                    day[bucket] = (day[bucket] or 0.0) + wh
        learn["dhw_day_buckets"] = day
        learn["dhw_prev_ts"], learn["dhw_prev_temp"], learn["dhw_prev_on"] = now.isoformat(), tank_temp, heating_on

    def _plan_dhw(self, zone, now, tank_temp, setpoint, external_curve, rate_curve,
                  grid_rate_curve=None, pricing_mode="tariff"):
        """When the DHW circuit gets power (see core/dhw_plan.py): the
        cheapest window by price / predicted COP that finishes before
        the deadline -- the learned usage peak if one is coming, else
        the max-interval guarantee -- committed once it starts so a
        re-plan can't abandon a half-done run, and skipped when the tank
        already covers the learned usage until the next window."""
        d = zone["dhw"]
        per_slot = SLOT_MIN // THERMAL_STEP_MIN
        slot_hours = SLOT_MIN / 60.0
        idx = list(range(0, len(external_curve), per_slot))
        ext = [external_curve[j] for j in idx]
        rates = [rate_curve[j] * 100.0 for j in idx]           # £ -> p
        grid_rates = [(grid_rate_curve or rate_curve)[j] * 100.0 for j in idx]
        setpoint = setpoint if setpoint is not None else 53.0
        hyst = (self.get_float_state(d["start_hysteresis_entity"], 2.0)
                if d.get("start_hysteresis_entity") else 2.0)
        # Measured hot water runs calibrate this zone's COP factor.
        learnt_dhw_eta = self.thermal_learning_state.get(zone["name"], {}).get("dhw_cop_eta")
        d = dict(d, cop_eta=learnt_dhw_eta if learnt_dhw_eta and learnt_dhw_eta < ETA_PINNED else d["cop_eta"])
        run_slots = core_dhw.run_slots_needed(d["run_minutes"], SLOT_MIN)
        state = self._thermal_control_state.setdefault(
            zone["name"], {"off_since": None, "last_commanded": None, "rejected": False,
                           "rejected_notified": False, "blocked_key": None})
        # Legionella cycle bookkeeping lives in the persisted learning state
        # so a restart mid-week (or mid-cycle) doesn't lose it.
        lg_cfg = d.get("legionella") or {}
        lg = self.thermal_learning_state.setdefault(zone["name"], {}).setdefault("legionella", {})
        lg_due = False
        lg_days_since = None
        if lg_cfg.get("enabled"):
            try:
                lg_days_since = ((now - self._iso(lg["last_done"])).total_seconds() / 86400.0
                                 if lg.get("last_done") else None)
            except (ValueError, TypeError):
                lg_days_since = None
            lg_due = lg_days_since is None or lg_days_since >= lg_cfg["interval_days"]
            try:
                if lg_due and lg.get("retry_after") and now < self._iso(lg["retry_after"]):
                    lg_due = False   # failed recently -- not again until the next night
            except (ValueError, TypeError):
                pass
            if lg_due and not lg.get("phase"):
                # Window sized from the actual tank: the heat pump's share at
                # its DHW output, the rest at the immersion's, plus the hold
                # and a 10-minute margin -- capped by the configured maximum.
                mass = max(zone["params"].thermal_mass_wh_per_c, 1.0)
                t0 = tank_temp if tank_temp is not None else setpoint - hyst
                hp_lim = d.get("hp_max_tank_temp", 55.0)
                hp_wh = max(0.0, min(lg_cfg["temp"], hp_lim) - t0) * mass
                imm_wh = max(0.0, lg_cfg["temp"] - max(t0, hp_lim)) * mass
                imm_w = d.get("immersion_power_w", 2000.0)
                heat_min = (hp_wh / max((zone["params"].heat_max_power or 3500.0) * d.get("quiet_output_factor", 1.0), 500.0)
                            + imm_wh / max(imm_w, 500.0)) * 60.0
                cycle_min = min(lg_cfg["window_minutes"], heat_min + lg_cfg["hold_minutes"] + 10.0)
                run_slots = max(run_slots, core_dhw.run_slots_needed(cycle_min, SLOT_MIN))
        # Cost of a kWh of hot water per slot: the COP at the flow the run
        # needs (setpoint + margin, or the legionella temperature on a cycle
        # night) in that slot's outdoor temperature -- colder air, worse COP
        # -- with the share above the heat pump's own DHW limit priced at
        # COP 1, because the immersion does that part.
        heat_target = lg_cfg.get("temp", setpoint) if (lg_due or lg.get("phase")) else setpoint
        hp_limit = d.get("hp_max_tank_temp", 55.0)
        flow = min(heat_target, hp_limit) + d["flow_margin"]
        start_t = min(tank_temp if tank_temp is not None else setpoint - hyst, heat_target - 1.0)
        hp_part = max(0.0, min(heat_target, hp_limit) - start_t)
        imm_part = max(0.0, heat_target - max(start_t, hp_limit))
        cops = []
        for e in ext:
            c = core_flow.cop_estimate(flow, e, d["cop_eta"])
            cops.append((hp_part + imm_part) / (hp_part / c + imm_part / 1.0) if (hp_part + imm_part) > 0 else c)
        scores = [rates[i] / max(cops[i], 0.5) for i in range(min(len(rates), len(cops)))]
        committed = state.get("dhw_window")
        if committed:
            try:
                if now >= self._iso(committed["end"]):
                    state["dhw_last_window_end"] = committed["end"]
                    committed = state["dhw_window"] = None
            except (ValueError, TypeError, KeyError):
                committed = state["dhw_window"] = None
        last_end = state.get("dhw_last_window_end")
        try:
            hours_since = (now - self._iso(last_end)).total_seconds() / 3600.0 if last_end else None
        except (ValueError, TypeError):
            hours_since = None
        deadline = core_dhw.deadline_slots(hours_since, d["max_interval_hours"], slot_hours)
        learn = self.thermal_learning_state.get(zone["name"], {})
        profile = learn.get("dhw_profile")
        bucket = core_dhw.profile_bucket(now.astimezone())
        expected = core_dhw.expected_draw(profile, bucket, len(scores))
        # Learned usage informs the "skip, the tank covers it" check below,
        # but never forces a run: the tank stratifies, so a cool sensor still
        # has showers at the top. Runs are driven by the ready-by times.
        ready = core_dhw.ready_by_slot(expected, d.get("draw_threshold_wh", 300.0), lead_slots=1)
        # The configured ready-by times (hot tank for the morning, showers
        # by the evening) bound the deadline whenever a run is actually
        # needed -- the tank is below the point the unit starts at.
        by = None   # set below from the ready-by temperatures
        # Winter: tonight's target, from the tank's learned losses against
        # its surroundings and the learned usage, so it lasts the day.
        # The setpoint found before a run raised it, persisted: a restart
        # mid-run must still put it back.
        keep = self.thermal_learning_state.setdefault(zone["name"], {})
        base_sp = keep.get("dhw_base_sp") or setpoint
        if d.get("tank_ambient") == "outdoor":
            ambient = sum(ext[:48]) / max(len(ext[:48]), 1) if ext else 10.0
        else:
            ambient = getattr(self, "_house_temp_now", None) or 18.0
        daily_target, daily_loss_c = core_dhw.daily_target_temp(
            d.get("top_up_below", 25.0), base_sp, max(base_sp, d.get("max_daily_setpoint", 55.0)),
            zone["params"].thermal_mass_wh_per_c, zone["params"].heat_loss_watts,
            zone["params"].heat_loss_degrees, ambient, sum(expected[:48]))
        # Ready-by temperatures: predict the tank at each upcoming ready-by
        # with no heating (learned standing loss against its surroundings,
        # learned draws); the first one it would miss sets the deadline and
        # how hot tonight's run goes -- just enough to still be there then.
        mass_r = max(zone["params"].thermal_mass_wh_per_c, 1.0)
        ready_target = None
        local_now = now.astimezone()
        t_now = tank_temp if tank_temp is not None else setpoint - hyst
        for k, want in core_dhw.upcoming_ready_bys(now.astimezone(), d.get("ready_by_times") or [], SLOT_MIN):
            want = want if want is not None else base_sp
            # Draws just before the ready-by are what it's for, not ahead of it.
            draws_k = sum(expected[:max(0, k - core_dhw.READY_BY_OWN_DRAW_SLOTS)])
            drop_k = core_dhw.tank_drop_c(t_now, k * slot_hours, mass_r, zone["params"].heat_loss_watts,
                                          zone["params"].heat_loss_degrees, ambient, draws_k)
            if t_now - drop_k < want - 0.5:
                # Upper bound for sizing: as if heated now and cooling till then.
                heat_to = want + core_dhw.tank_drop_c(want, k * slot_hours, mass_r, zone["params"].heat_loss_watts,
                                                      zone["params"].heat_loss_degrees, ambient, draws_k)
                # The configured clock time itself, for the panel (slots round down).
                label = next((str(e).split("@")[0] for e in (d.get("ready_by_times") or [])
                              if core_dhw.upcoming_ready_bys(local_now, [e], SLOT_MIN) == [(k, core_dhw.parse_ready_by(e)[2])]),
                             None)
                ready_target = {"slots": k, "temp": want, "predicted": round(t_now - drop_k, 1), "label": label,
                                "heat_to": heat_to}
                by = k
                daily_target = min(max(base_sp, d.get("max_daily_setpoint", 55.0)),
                                   max(daily_target, round(heat_to)))
                break
        # A normal run long enough to actually get there: the heat pump's
        # share from the tank's temperature up to tonight's target (to the
        # unit's own limit), the immersion's share above it, plus a margin.
        # A fixed hour cut a cool tank off short of its setpoint.
        if not lg.get("phase") and not lg_due:
            # Once a night, the run is sized for the nightly fill.
            fill_to = max(daily_target, d.get("night_target", 0.0)) if d.get("night_only") else daily_target
            t0n = tank_temp if tank_temp is not None else fill_to - hyst
            hp_lim_n = d.get("hp_max_tank_temp", 55.0)
            mass_n = max(zone["params"].thermal_mass_wh_per_c, 1.0)
            need_min = ((max(0.0, min(fill_to, hp_lim_n) - t0n) * mass_n)
                        / max((zone["params"].heat_max_power or 3500.0) * d.get("quiet_output_factor", 1.0), 500.0)
                        + (max(0.0, fill_to - max(t0n, hp_lim_n)) * mass_n)
                        / max(d.get("immersion_power_w", 2000.0), 500.0)) * 60.0 + 10.0
            run_slots = max(run_slots, core_dhw.run_slots_needed(min(need_min, 240.0), SLOT_MIN))
        low = tank_temp is not None and tank_temp < d.get("top_up_below", 25.0)
        night_only = bool(d.get("night_only"))
        top_up = False
        top_up_to = None
        if night_only:
            # One run a night: only night (or free) slots are candidates, and
            # the ready-by times only size that run. A tank that's genuinely
            # low with the night still far off is the one exception -- topped
            # up soon, to the normal setpoint only.
            mask = core_dhw.night_mask(self._slot_floor(now).astimezone(), len(scores),
                                       d.get("night_window"), SLOT_MIN)
            nn = core_dhw.next_night(mask)
            if low and (nn is None or nn[0] > core_dhw.NIGHT_WAIT_SLOTS):
                top_up = True
                deadline = run_slots + 4
                window = core_dhw.cheapest_window(scores, run_slots, deadline)
            elif (ready_target and tank_temp is not None
                  and ready_target["slots"] > core_dhw.READY_BY_OWN_DRAW_SLOTS
                  and (nn is None or ready_target["slots"] <= nn[0])
                  and tank_temp <= d.get("night_target", 53.0) - core_dhw.READY_BY_DRAWN_C):
                # The day's check: the tank has been drawn down since the night
                # fill and won't hold the ready-by temperature until then, so
                # (with over an hour to go -- a draw just before the ready-by
                # is the evening's own use, left for the night run)
                # top it up before it in the cheapest slot -- only as far as
                # the ready-by needs (plus enough over the tank for the unit's
                # start hysteresis), the night run still does the full fill.
                top_up = True
                top_up_to = min(base_sp, max(round(ready_target["heat_to"] + 1.0), round(tank_temp + hyst + 1.0)))
                need_min = ((top_up_to - tank_temp) * mass_r
                            / max((zone["params"].heat_max_power or 3500.0) * d.get("quiet_output_factor", 1.0), 500.0)
                            * 60.0 + 10.0)
                run_slots = core_dhw.run_slots_needed(min(need_min, 240.0), SLOT_MIN)
                deadline = ready_target["slots"]
                window = core_dhw.cheapest_window(scores, run_slots, deadline)
            else:
                # Free-electricity slots carry a token 1e-9 rate, not 0.
                allowed = [mask[i] or grid_rates[i] <= 0.01 for i in range(len(scores))]
                deadline = nn[1] if nn else len(scores)
                window = core_dhw.cheapest_window(
                    [sc if allowed[i] else sc + 1e4 for i, sc in enumerate(scores)], run_slots, deadline)
                if window and not allowed[window[0]]:
                    window = None
        else:
            if by is not None:
                deadline = min(deadline, max(run_slots, by))
            # Genuinely low tank: top it up in the cheapest slot of the next
            # couple of hours rather than waiting for the night.
            if low:
                deadline = min(deadline, run_slots + 4)
            window = core_dhw.cheapest_window(scores, run_slots, deadline)
        if ready_target and window:
            hrs_after = max(0, ready_target["slots"] - window[1]) * slot_hours
            exact = ready_target["temp"] + core_dhw.tank_drop_c(
                ready_target["temp"], hrs_after, mass_r, zone["params"].heat_loss_watts,
                zone["params"].heat_loss_degrees, ambient,
                sum(expected[window[1]:max(window[1], ready_target["slots"] - core_dhw.READY_BY_OWN_DRAW_SLOTS)]))
            daily_target = min(max(base_sp, d.get("max_daily_setpoint", 55.0)), max(base_sp, round(exact)))
        # A window only starts when there's something to heat: the tank
        # is below the point the unit would start a run at, or the daily
        # guarantee is up. Otherwise "cheapest window is now" on a flat
        # tariff would run the circuit back to back for ever.
        # A run is due when the tank is below the unit's top-up point AND
        # the next ready-by is what the window is racing (the cheapest slot
        # before it gets chosen), when it's below the low threshold, on a
        # legionella night, or when a configured forced-run timer is up.
        night_run = False
        if night_only:
            # The night's one fill: every night, to night_target, whenever the
            # tank is short of it at all -- not only once it's fallen below the
            # unit's own start point, or a warm evening tank skips the night
            # and is cold by the next one. The setpoint is lifted past the
            # unit's start hysteresis from the tank's temperature when the run
            # began, so the unit actually starts for a nearly-full tank.
            night_t = d.get("night_target", 53.0)
            if not top_up:
                start_t = (committed or {}).get("start_temp", tank_temp)
                daily_target = night_t
                if start_t is not None:
                    daily_target = min(max(night_t, d.get("max_daily_setpoint", 55.0)),
                                       max(night_t, round(start_t + hyst + 1.0)))
            night_done = bool(window) and not top_up and learn.get("dhw_night_done") == core_dhw.night_key(
                (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * window[0])).astimezone())
            night_run = not top_up and bool(window) and mask[window[0]]
            needed = top_up or lg_due or (not night_done and (
                low or tank_temp is None or tank_temp < night_t - d.get("hysteresis_off", 0.5)))
        else:
            needed = low or lg_due or deadline <= run_slots or by is not None
        skipped = False
        # Rota Watch pre-heat (core/rota.py): in the window before a known
        # block, the tank is heated to its normal (night) target, booked as
        # a top-up that ends when the block starts -- the time-bound stop
        # that doesn't depend on the tank sensor. The setpoint is lifted
        # just past the unit's start point, as for the night fill, so the
        # unit actually starts for a nearly-full tank.
        rota = self._rota_state(now)
        if (rota["preheat"] and not committed and not lg.get("phase") and not lg_due
                and tank_temp is not None and rota["start"] is not None):
            rota_to = float(d.get("night_target", setpoint))
            if tank_temp < rota_to - 1.0:
                to = min(max(rota_to, d.get("max_daily_setpoint", 55.0)),
                         max(rota_to, round(tank_temp + hyst + 1.0)))
                committed = {"start": now.isoformat(), "end": rota["start"].isoformat(),
                             "start_temp": tank_temp, "top_up": True, "to": to, "rota": True}
                state["dhw_window"] = committed
                self._log_decision(f"GridWarm: {zone['name']} rota pre-heat",
                                   f"Heating the tank from {tank_temp:.0f}°C to {to:.0f}°C before the "
                                   f"{rota['start'].astimezone(self._local_tz()).strftime('%H:%M')} block")
        # A running legionella cycle never gets a fresh window booked under
        # it -- when its window ends the cycle stops (below), full stop. Nor
        # does a rota block: the heat pump idles through it.
        if (not committed and window and window[0] == 0 and needed and not lg.get("phase")
                and rota["phase"] != "block"):
            horizon = max(run_slots, deadline)
            # The night's fill never skips on "warm enough": it's what
            # tomorrow's water comes from.
            if profile and not night_run and not top_up and core_dhw.tank_can_cover(
                    tank_temp, setpoint, hyst, zone["params"].thermal_mass_wh_per_c,
                    sum(expected[:horizon]), zone["params"].heat_loss_watts, horizon * slot_hours):
                # Warm enough for everything the house is expected to draw
                # before the next chance -- count it as done, don't run.
                state["dhw_last_window_end"] = now.isoformat()
                skipped = True
            else:
                committed = {"start": now.isoformat(),
                             "end": (now + timedelta(minutes=SLOT_MIN * run_slots)).isoformat(),
                             "start_temp": tank_temp}
                if top_up:
                    committed["top_up"] = True
                    if top_up_to is not None:
                        committed["to"] = top_up_to
                elif night_only and mask[0]:
                    # Only the night's own run counts as the night's run; a
                    # free-electricity top-up by day doesn't cancel it (the
                    # night run then just finds the tank warm, or not).
                    self.thermal_learning_state.setdefault(zone["name"], {})["dhw_night_done"] = \
                        core_dhw.night_key(now.astimezone())
                state["dhw_window"] = committed
        if committed and committed.get("top_up"):
            # A daytime top-up goes to the normal setpoint, no further; the
            # ready-by check's only as far as the ready-by needs.
            daily_target = committed.get("to") or base_sp
        if (committed and not lg.get("phase") and not lg_due and tank_temp is not None
                and tank_temp >= (committed.get("to") or max(daily_target, base_sp)) - 1.0
                and not self._thermal_heating_on(zone)):
            # The tank is at what this run heats it to and the unit has
            # stopped heating it: the run is over. Holding the booking to its
            # sized end (up to 4 h from a cold tank) kept the house planned
            # around a tank that was already full, with nothing heating either.
            # Within 1 °C (whole-degree sensor, the unit stops a hair short),
            # and only once the unit itself has stopped, so it's never cut short.
            state["dhw_last_window_end"] = now.isoformat()
            committed = state["dhw_window"] = None
        if committed:
            start_iso, end_iso = committed["start"], committed["end"]
        elif window:
            # Projected window: slot-aligned like the chart, not "now + n".
            start_iso = (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * window[0])).isoformat()
            end_iso = (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * window[1])).isoformat()
        else:
            start_iso = end_iso = None
        w_cop = (sum(cops[window[0]:window[1]]) / run_slots) if window else None
        w_price = (sum(rates[window[0]:window[1]]) / run_slots) if window else None
        # Legionella cycle: starts with a committed window, holds the
        # setpoint at legionella_temp until the tank has been there for
        # the hold time, then restores the setpoint it found.
        setpoint_wanted = None
        lg_changed = False
        controllable = (self.get_state(self.ent_gridwarm_mode) == "active"
                        and self.get_state(self._thermal_pause_helper(zone["name"])) != "off")
        # Only in a night run: a daytime top-up is small and on day rates,
        # and pushing it to 60°C made it the dearest heat of the day.
        lg_night = (not night_only or not d.get("night_window") or core_dhw.night_mask(
            self._slot_floor(now).astimezone(), 1, d.get("night_window"), SLOT_MIN)[0])
        if (lg_cfg.get("enabled") and lg_due and not lg.get("phase") and committed
                and not committed.get("top_up") and lg_night and controllable):
            lg.update({"phase": "heating", "started": now.isoformat(), "hold_start": None,
                       "orig_setpoint": (setpoint if setpoint < lg_cfg["temp"] - 0.5
                                         else lg.get("orig_setpoint") or 53.0),
                       "immersion_used": False})
            lg_changed = True
            self._log_decision(f"GridWarm: {zone['name']} legionella cycle",
                               f"Heating the tank to {lg_cfg['temp']:.0f}°C and holding it "
                               f"{lg_cfg['hold_minutes']:.0f} min in this window")
        phase = lg.get("phase")
        if phase:
            orig = lg.get("orig_setpoint") or 53.0
            try:
                elapsed_h = (now - self._iso(lg["started"])).total_seconds() / 3600.0
            except (ValueError, TypeError, KeyError):
                elapsed_h = 0.0
            if d.get("immersion_entity") and self.get_state(d["immersion_entity"]) == "on" \
                    and not lg.get("immersion_used"):
                lg["immersion_used"] = True
                lg_changed = True
            # The tank sensor reads whole degrees and the unit stops a hair
            # short of its setpoint, so "at temperature" means within 1 °C.
            reached = tank_temp is not None and tank_temp >= lg_cfg["temp"] - 1.0
            if not lg_cfg.get("enabled"):
                lg["phase"] = None
                setpoint_wanted = orig
            elif elapsed_h > lg_cfg["max_hours"] or committed is None:
                # Out of time, or the planned window is over: never hold the
                # circuit on into dearer hours chasing it. Try tomorrow night.
                lg.update({"phase": None, "last_failed": now.isoformat(),
                           "retry_after": (now + timedelta(hours=12)).isoformat()})
                setpoint_wanted = orig
                self._log_decision(f"GridWarm: {zone['name']} legionella cycle abandoned",
                                   f"Tank didn't hold {lg_cfg['temp']:.0f}°C "
                                   + ("before the window ended" if committed is None else
                                      f"within {lg_cfg['max_hours']:.0f} h")
                                   + " — setpoint restored, retrying tomorrow night")
            elif phase == "heating":
                setpoint_wanted = lg_cfg["temp"]
                if reached:
                    lg.update({"phase": "holding", "hold_start": now.isoformat()})
            elif phase == "holding":
                setpoint_wanted = lg_cfg["temp"]
                if tank_temp is not None and tank_temp < lg_cfg["temp"] - 2.0:
                    # Dropped out of the band (a big draw-off) -- the hold restarts.
                    lg.update({"phase": "heating", "hold_start": None})
                try:
                    held_min = (now - self._iso(lg["hold_start"])).total_seconds() / 60.0
                except (ValueError, TypeError, KeyError):
                    held_min = 0.0
                if lg.get("phase") == "holding" and held_min >= lg_cfg["hold_minutes"]:
                    lg.update({"phase": None, "last_done": now.isoformat(), "retry_after": None})
                    setpoint_wanted = orig
                    self._log_decision(f"GridWarm: {zone['name']} legionella cycle done",
                                       f"Held {lg_cfg['temp']:.0f}°C for {lg_cfg['hold_minutes']:.0f} min"
                                       + (" (immersion heater helped)" if lg.get("immersion_used") else
                                          " on the heat pump alone"))
            lg_changed = lg_changed or lg.get("phase") != phase
        lg_active = bool(lg.get("phase"))
        if not lg_active and setpoint_wanted is None:
            lower = (committed is not None and committed.get("to") is not None
                     and daily_target < base_sp - 0.5)
            if committed is not None and (daily_target > base_sp + 0.5 or lower):
                keep["dhw_base_sp"] = base_sp
                setpoint_wanted = daily_target
            elif committed is None and keep.get("dhw_base_sp"):
                setpoint_wanted = keep["dhw_base_sp"]
                if abs(setpoint - keep["dhw_base_sp"]) < 0.5:
                    keep["dhw_base_sp"] = None
        if lg_due and lg.get("last_done") == now.isoformat():
            lg_due = False   # finished this tick
        if lg_changed:
            self._save_json("thermal_learning_state.json", self.thermal_learning_state)
        # A plain word for the dashboard -- booleans that are False don't
        # survive the trip through HA's attribute store (see _never_zero_deep).
        if committed is not None:
            status = "running"
        elif skipped:
            status = "skipped"
        elif not needed:
            status = "not_needed"
        else:
            status = "waiting"
        if lg_active:
            status = "running"
        # Predicted tank temperature per slot, for the chart: heats at the
        # unit's DHW output during the planned window up to the setpoint
        # (or the legionella temperature on a cycle), otherwise cools by
        # standing loss plus the learned draw for that half-hour.
        n_show = min(48, len(scores))
        if committed is not None or lg_active:
            w_lo, w_hi = 0, run_slots if not lg_active else n_show
            if committed is not None:
                try:
                    w_hi = max(1, int(math.ceil((self._iso(committed["end"]) - now).total_seconds() / 1800.0)))
                except (ValueError, TypeError, KeyError):
                    pass
        elif window and needed:
            w_lo, w_hi = window[0], window[1]
        else:
            w_lo = w_hi = -1
        heat_to = (lg_cfg.get("temp", setpoint) if (lg_due or lg_active) else max(setpoint, daily_target))
        mass = max(zone["params"].thermal_mass_wh_per_c, 1.0)
        tank_curve = []
        tk = tank_temp if tank_temp is not None else setpoint - hyst
        for i in range(n_show):
            if w_lo <= i < w_hi and tk < heat_to:
                tk = min(heat_to, tk + (zone["params"].heat_max_power or 3500.0) * slot_hours / mass)
            else:
                tk = tk - (zone["params"].heat_loss_watts * slot_hours + (expected[i] if i < len(expected) else 0.0)) / mass
            tank_curve.append(round(tk, 1))
        try:
            lg_next = (self._iso(lg["last_done"]) + timedelta(days=lg_cfg.get("interval_days", 7))).isoformat() \
                if lg.get("last_done") else None
        except (ValueError, TypeError):
            lg_next = None
        # Why a run is booked, for the panel: the tank needs it, the weekly
        # legionella cycle is due, or only the daily guarantee is.
        reason = ("legionella" if (lg_due or lg_active) else
                  "ready_by" if ready_target else
                  "low" if low else
                  "guarantee" if needed else "none")
        return {"heat_now": committed is not None,
                "committed": committed is not None,
                "reason": "rota_preheat" if committed and committed.get("rota") else reason,
                "rota_preheat": "yes" if committed and committed.get("rota") else "no",
                "setpoint_wanted": setpoint_wanted,
                "daily_target": daily_target, "daily_loss_c": daily_loss_c,
                "ready_target": ({"by": (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * ready_target["slots"])).isoformat(),
                                  "label": ready_target.get("label"),
                                  "temp": ready_target["temp"], "predicted": ready_target["predicted"]}
                                 if ready_target else None),
                "ready_by_times": list(d.get("ready_by_times") or []),
                "tank_ambient_temp": round(ambient, 1),
                "legionella": {"enabled": bool(lg_cfg.get("enabled")), "due": lg_due,
                               "phase": lg.get("phase") or ("due" if lg_due else "idle"),
                               "temp": lg_cfg.get("temp"), "hold_minutes": lg_cfg.get("hold_minutes"),
                               "last_done": lg.get("last_done"), "next_due": lg_next,
                               "hold_start": lg.get("hold_start"),
                               "immersion_used": "yes" if lg.get("immersion_used") else "no",
                               "last_failed": lg.get("last_failed")},
                "status": status,
                "pricing_mode": pricing_mode,
                "needed": needed,
                "skipped_covered": skipped,
                "window_start": start_iso, "window_end": end_iso,
                "window_price": round(w_price, 2) if w_price is not None else None,
                "window_cop": round(w_cop, 2) if w_cop is not None else None,
                "window_score": round(window[2], 2) if window else None,
                "price_now": round(rates[0], 2) if rates else None,
                "cop_now": round(cops[0], 2) if cops else None,
                "deadline_hours": round(deadline * slot_hours, 1),
                "ready_by": ((now + timedelta(minutes=SLOT_MIN * ready)).isoformat()
                             if ready is not None else None),
                "hours_since_last": round(hours_since, 1) if hours_since is not None else None,
                "will_heat": core_dhw.unit_will_heat(tank_temp, setpoint, hyst),
                "setpoint": setpoint, "start_hysteresis": hyst,
                "usage_profile_wh": [round(v, 0) for v in (profile or [])],
                "usage_days_learned": int(learn.get("dhw_profile_days", 0)),
                "expected_24h_kwh": round(sum(expected[:48]) / 1000.0, 2),
                "slots": [{"x": (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * i)).isoformat(),
                           "price": round(rates[i], 2), "grid_price": round(grid_rates[i], 2),
                           "cop": round(cops[i], 2),
                           "tank": tank_curve[i] if i < len(tank_curve) else None,
                           "score": round(scores[i], 2)} for i in range(min(48, len(scores)))]}

    @staticmethod
    def _slot_floor(now):
        """The start of the tariff half-hour containing now -- what slot 0
        of every per-slot curve here actually covers."""
        return now.replace(minute=(now.minute // SLOT_MIN) * SLOT_MIN, second=0, microsecond=0)

    def _setback_ready_floor(self, zone, now, tgt, n):
        """After a night setback: the house at (within 0.2 °C of) the day
        target from the window's end, for two hours -- "warm again by
        06:00", not merely back inside the comfort band. None elsewhere."""
        setback = zone.get("night_setback")
        if not setback or n <= 0:
            return None
        mask = core_dhw.night_mask(self._slot_floor(now).astimezone(), n, setback["window"], SLOT_MIN)
        floor = [None] * n
        for i in range(n):
            if not mask[i] and any(mask[j] for j in range(max(0, i - 4), i)):
                floor[i] = tgt[i] - 0.2
        return floor

    def _setback_ceiling(self, zone, now, tgt, n):
        """Through a night setback the band's ceiling stays at the day
        target's (only its floor drops), so the plan may warm the house
        gradually before the window ends. None elsewhere."""
        setback = zone.get("night_setback")
        if not setback or n <= 0 or not tgt:
            return None
        mask = core_dhw.night_mask(self._slot_floor(now).astimezone(), n, setback["window"], SLOT_MIN)
        day = max(tgt)
        return [day + zone["comfort_above"] if mask[i] else None for i in range(n)]

    def _plan_flow(self, zone, now, internal_temp, external_curve, plan_curve, rate_curve,
                   grid_rate_curve=None, pricing_mode="tariff"):
        """The flow-temperature plan for one tick (see core/flow_control.py):
        a least-cost heat schedule over the horizon at half-hour
        resolution, then the flow setpoint that delivers its first slot
        at the lowest temperature the radiators allow."""
        per_slot = SLOT_MIN // THERMAL_STEP_MIN
        slot_hours = SLOT_MIN / 60.0
        idx = list(range(0, len(external_curve), per_slot))
        ext = [external_curve[j] for j in idx]
        tgt = [plan_curve[j] for j in idx]
        # Curves arrive in £/kWh; the planner and the dashboard work in pence.
        rates = ([rate_curve[j] * 100.0 for j in idx] if zone["tariff_optimise"]
                 else [1.0] * len(idx))
        grid_rates = [(grid_rate_curve or rate_curve)[j] * 100.0 for j in idx]
        params = zone["params"]
        emitter, eta = zone["emitter_rated_w_at_dt50"], zone["cop_eta"]
        split = self._water_split(zone)
        measured_cop, cop_scale = self._measured_cop(zone, now)
        # A warm-up (_warmup_check) caps the flow so a thermostat turned up
        # warms the house efficiently instead of flat out.
        fmax = zone.get("flow_max_eff") or zone["flow_max"]
        max_w = params.heat_max_power or 7000.0
        # Radiator output depends on the room as it is: during the night
        # setback the target drops to 16°C while the room stays near 19-20,
        # and pricing heat against 16 over-stated what a flow delivers.
        # And while the house is below target, at the target a flow looks
        # weaker than it is: the plan then asked for 1 °C less than allowed.
        room = [internal_temp] * len(tgt)
        low_w = min(max_w, core_flow.emitter_output_w(
            zone["flow_min"] - split / 2.0, internal_temp, emitter))
        cop_low = [core_flow.cop_estimate(zone["flow_min"], e, eta) for e in ext]
        cop_high = [core_flow.cop_estimate(fmax, e, eta) for e in ext]
        # Slots where the tank's run is booked: the unit can't heat the house.
        t0 = self._slot_floor(now)
        blocked = []
        for i in range(len(ext)):
            s0 = t0 + timedelta(minutes=SLOT_MIN * i)
            s1 = s0 + timedelta(minutes=SLOT_MIN)
            if any(ws < s1 and we > s0 for ws, we in getattr(self, "_dhw_busy", []) or []):
                blocked.append(i)
        segment_curve = [core_flow.heat_segments(room[i], ext[i], emitter, eta, zone["flow_min"],
                                                 fmax, split, 5.0, max_w)
                         for i in range(len(ext))]
        hp = self._hp_live(zone)
        # The plan's first slot is tied (by its smoothing cost) to what's being
        # delivered. The unit runs and rests at its ~5 kW minimum, so this
        # instant's output says "2.7 kWh" mid-run and "0" mid-rest; anchoring
        # to that kept every run planned ~4°C hotter than needed. The last
        # hour's average is what the house is actually getting.
        if not hasattr(self, "_delivered_hist"):
            self._delivered_hist = {}
        hist = self._delivered_hist.setdefault(zone["name"], [])
        hist.append((now, (hp["thermal_kw"] or 0.0) if self._thermal_heating_on(zone) else 0.0))
        hist[:] = [(t, kw) for t, kw in hist if timedelta(0) <= now - t <= timedelta(minutes=60)]
        delivering_kwh = sum(kw for _, kw in hist) / len(hist) * slot_hours
        pv_kw = getattr(self, "_thermal_pv_kw", None) or []
        gain_curve = [pv_kw[j] * zone.get("solar_gain_w_per_kw_pv", 0.0) if j < len(pv_kw) else 0.0
                      for j in idx]
        plan, status = core_flow.plan_heating(
            internal_temp, ext, rates, tgt, params,
            comfort_below=zone["comfort_below"], comfort_above=zone["comfort_above"],
            slot_hours=slot_hours, low_flow_power_w=low_w, cop_low_curve=cop_low,
            cop_high_curve=cop_high, max_power_w=max_w, solver=core_flow.heating_solver(),
            heat_kwh_prev=delivering_kwh, gain_curve_w=gain_curve, segment_curve=segment_curve,
            # The floor per heating slot is what the radiators shed at the
            # lowest flow, NOT the compressor's minimum output: a compressor
            # that can't turn down below (say) 5.6 kW still delivers a low
            # average at a low setpoint by running and resting (that average
            # is learned: _learn_water_offset) -- forcing
            # 5.6 kW into every slot made the plan chase 37 °C flow.
            min_power_w=min(params.heat_min_power or low_w, low_w) or None, blocked_slots=blocked,
            floor_curve=self._setback_ready_floor(zone, now, tgt, len(ext)),
            ceiling_curve=self._setback_ceiling(zone, now, tgt, len(ext)),
            comfort_cost_per_degree_slot=core_flow.COMFORT_COST_BY_PRIORITY.get(
                zone.get("comfort_priority", "cop"), core_flow.COMFORT_COST_PER_DEGREE_SLOT))
        if plan:
            required_w = max(0.0, plan[0]["heat_kwh"] * 1000.0 / slot_hours)
        else:
            required_w = max(0.0, core_flow.steady_state_loss_w(internal_temp, ext[0] if ext else 10.0, params))
        wanted = core_flow.flow_setpoint_for_power(
            required_w, internal_temp, emitter, split, zone["flow_min"], fmax, 1.0)
        # Long runs at the unit's lowest speed, only once that speed is known,
        # and only while the next day needs heating at all.
        steady, steady_plan, why = None, None, None
        # What a run delivers: the unit's lowest output, or what the house loses
        # over the next day when it's too cold for that to hold the target.
        run_w, day_need_w = params.heat_min_power or 0.0, 0.0
        if tgt and run_w:
            day = ext[:int(24 / slot_hours)]
            day_need_w = core_flow.steady_state_loss_w(max(tgt), sum(day) / len(day), params)
            run_w = min(max_w, max(run_w, day_need_w))
        water_c = core_flow.steady_water_temp(run_w, internal_temp, emitter, zone["water_dt"]) if run_w else None
        learn = self.thermal_learning_state.get(zone["name"], {})
        if (tgt and zone.get("mode_entity") and learn.get("min_output_w")
                and sum(p["heat_kwh"] for p in (plan or [])[:48]) > 1.0):
            # A slot booked for hot water stays the tank's.
            if 0 not in blocked:
                steady = self._steady_run(zone, now, internal_temp, max(tgt))
            if steady or 0 in blocked:
                water_scale = self._cop_scale_at_water(zone, now)
                steady_plan = core_flow.steady_plan(
                    internal_temp, steady or (learn.get("steady") or {}).get("phase"), max(tgt), ext, rates, params,
                    run_w, [core_flow.cop_estimate(water_c, e, eta) * water_scale for e in ext],
                    slot_hours, blocked, gain_curve)
                why = core_flow.steady_facts(internal_temp, max(tgt), ext[0], sum(day) / len(day), params,
                                             params.heat_min_power, run_w, water_c, eta, gain_curve[0])
                why["phase"] = steady or "tank"
                why["min_hz"] = learn.get("min_hz")
            if steady == "run":
                running = (hp.get("compressor_hz") or 0) > 5 and self._thermal_heating_on(zone)
                if day_need_w > params.heat_min_power:
                    # Very cold: the steady temperature that covers the loss, no hotter.
                    wanted = min(zone["flow_max"], math.ceil(water_c))
                elif running:
                    # The lowest setting that keeps it going.
                    wanted = zone["flow_min"]
                else:
                    # Never start hotter than where the run will settle.
                    wanted = max(zone["flow_min"], min(wanted, math.floor(water_c - core_flow.RIDE_BELOW_WATER_C)))
                if running:
                    wanted = core_flow.ride_setpoint(wanted, hp.get("flow_temp"))
        ext_now = ext[0] if ext else 10.0
        # The plan is chosen; its electricity and cost are stated at the COP
        # the unit's meters show, not the model's.
        for p in plan or []:
            p["cop"] *= cop_scale
            p["cost"] /= cop_scale
        if steady_plan:
            plan = steady_plan
            required_w = plan[0]["heat_kwh"] * 1000.0 / slot_hours
        # The whole horizon (48 h) for the battery plan's heat pump load --
        # the published plan below is the dashboard's 24 h view, and
        # handing GridLock only that left its second day with no heating.
        if not hasattr(self, "_flow_plan_full"):
            self._flow_plan_full = {}
        self._flow_plan_full[zone["name"]] = [
            ((self._slot_floor(now) + timedelta(minutes=SLOT_MIN * i)).isoformat(), p["heat_kwh"], p["cop"])
            for i, p in enumerate(plan or [])]
        steps_per_day = int(24 / slot_hours)
        today = plan[:steps_per_day]
        heat_kwh = sum(p["heat_kwh"] for p in today)
        elec_kwh = sum(p["heat_kwh"] / max(p["cop"], 0.1) for p in today)
        return {"required_w": required_w,
                "pricing_mode": pricing_mode,
                "required_kw": round(required_w / 1000.0, 2),
                "flow_setpoint_wanted": wanted,
                "predicted_cop": round(plan[0]["cop"] if steady_plan else
                                       core_flow.cop_estimate(wanted, ext_now, eta) * cop_scale, 2),
                "measured_cop": round(measured_cop, 1) if measured_cop else None,
                "cop_scale": round(cop_scale, 3),
                "steady": steady,
                "why": why,
                "steady_water_c": round(water_c, 1) if water_c is not None else None,
                # A steady plan already shows its runs and rests.
                "cycle": None if steady_plan else self._expected_cycle(zone, heat_kwh),
                "low_flow_kw": round(low_w / 1000.0, 2),
                "plan_status": status,
                "plan_heat_kwh_today": round(heat_kwh, 2),
                "plan_elec_kwh_today": round(elec_kwh, 2),
                "plan_cost_today": round(sum(p["cost"] for p in today), 2),
                "plan": [{"x": (self._slot_floor(now) + timedelta(minutes=SLOT_MIN * i)).isoformat(),
                          "heat_kwh": round(p["heat_kwh"], 3), "temp": round(p["temp"], 2),
                          "target": round(tgt[i], 2), "external": round(ext[i], 1),
                          "price": round(p["price"], 2), "grid_price": round(grid_rates[i], 2),
                          "cop": round(p["cop"], 2),
                          "solar_gain_w": round(gain_curve[i], 0) if i < len(gain_curve) else 0.0,
                          "hot_water": "yes" if i in blocked else "no",
                          "flow": None if p["heat_kwh"] <= 1e-6 else round(water_c) if steady_plan
                          else core_flow.flow_setpoint_for_power(
                              p["heat_kwh"] * 1000.0 / slot_hours, p["temp"], emitter,
                              split, zone["flow_min"], fmax, 1.0)}
                         for i, p in enumerate(today)]}

    def _thermal_internal_temp(self, zone):
        """A climate.* entity's own state is its HVAC mode ("heat"/"off"),
        not a temperature — its live reading is the current_temperature
        attribute instead. Auto-detect that by domain so a room zone
        pointed at a climate entity (the common case) works with no
        extra config; internal_temp_attribute can still override it for
        anything that doesn't follow that convention."""
        # Several rooms: the average of every one that's reporting.
        many = zone.get("internal_temp_entities") or []
        if many:
            vals = []
            for ent in many:
                if ent.startswith("climate."):
                    v = self.get_state(ent, attribute="current_temperature")
                else:
                    v = self.get_state(ent)
                try:
                    if v not in (None, "unknown", "unavailable"):
                        vals.append(float(v))
                except (ValueError, TypeError):
                    continue
            if vals:
                zone["_reading_source"] = None
                zone["_rooms_used"] = len(vals)
                return sum(vals) / len(vals)
        for ent, is_fallback in ((zone["internal_temp_entity"], bool(many)),
                                 (zone.get("internal_temp_fallback_entity"), True)):
            if not ent:
                continue
            attr = (None if is_fallback else zone["internal_temp_attribute"]) or (
                "current_temperature" if ent.startswith("climate.") else None)
            if attr:
                v = self.get_state(ent, attribute=attr)
                try:
                    value = float(v) if v not in (None, "unknown", "unavailable") else None
                except (ValueError, TypeError):
                    value = None
            else:
                value = self.get_float_state(ent, None)
            if value is not None:
                zone["_reading_source"] = ent if is_fallback else None
                return value
        zone["_reading_source"] = None
        return None

    def _warmup_check(self, zone, now, target, internal_temp):
        """A thermostat turned up past the zone's warm-up limit is "I'm cold",
        not "heat flat out": the house warms to the limit with the flow
        capped (lifted only if the house is well below it), and once the
        warm-up has had its hours, or the night setback begins, the
        thermostat is set back to where it was. Turning it down is followed
        as-is. Returns the target to plan for."""
        zone["flow_max_eff"] = zone["flow_max"]
        w = zone.get("warmup")
        if not w or zone.get("is_tank") or target is None or not zone.get("target_temp_attribute"):
            return target
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        st = learn.get("warmup")
        top = float(w["max_temp"])
        if target <= top + 0.05:
            learn["warmup_last_ok"] = target
            if st:
                learn["warmup"] = None
                self._save_json("thermal_learning_state.json", self.thermal_learning_state)
                self._log_decision(f"GridWarm: {zone['name']} warm-up over",
                                   f"Thermostat back at {target:.1f}°C")
            return target
        back_to = min(top, float(learn.get("warmup_last_ok") or top - 0.5))
        setback = zone.get("night_setback")
        in_setback = bool(setback) and core_dhw.night_mask(
            self._slot_floor(now).astimezone(), 1, setback["window"], SLOT_MIN)[0]
        if not st or abs(float(st.get("raw", 0)) - target) > 0.05:
            st = {"since": now.isoformat(), "raw": target, "back_to": back_to, "announced": False,
                  "in_setback": in_setback}
            learn["warmup"] = st
            self._save_json("thermal_learning_state.json", self.thermal_learning_state)
            self._log_decision(f"GridWarm: {zone['name']} warm-up",
                               f"Thermostat turned up to {target:.1f}°C: warming to {top:.1f}°C, "
                               f"flow capped at {float(w['flow_cap']):.0f}°C")
        try:
            since = self._iso(st["since"])
        except (TypeError, ValueError, KeyError):
            since = now
        controllable = (self.get_state(self.ent_gridwarm_mode) == "active"
                        and self.get_state(self._thermal_pause_helper(zone["name"])) != "off")
        # The night setback ends a warm-up that began before it; one asked
        # for during the night just runs its hours.
        setback_ends_it = in_setback and not st.get("in_setback")
        if controllable and (now - since >= timedelta(hours=float(w["reset_hours"])) or setback_ends_it):
            try:
                self.call_service("climate/set_temperature", entity_id=zone["target_temp_entity"],
                                  temperature=st["back_to"])
                learn["warmup"] = None
                learn["warmup_last_ok"] = st["back_to"]
                self._save_json("thermal_learning_state.json", self.thermal_learning_state)
                why = "night setback" if setback_ends_it else f"{float(w['reset_hours']):g} h warm-up"
                self._log_decision(f"GridWarm: {zone['name']} thermostat set back",
                                   f"{target:.1f}°C -> {st['back_to']:.1f}°C after the {why}")
                self._warmup_notify(w, "Heating back to normal",
                                    f"The thermostat has gone back to {st['back_to']:.1f}°C after the warm-up.")
                return st["back_to"]
            except Exception as exc:  # noqa: BLE001 - tried again next tick
                self.log(f"GridWarm: setting the thermostat back failed: {exc!r}", level="WARNING")
        cold = internal_temp is not None and internal_temp < top - float(w["release_c"])
        if not cold:
            zone["flow_max_eff"] = min(zone["flow_max"], float(w["flow_cap"]))
        return top

    def _recovery_check(self, zone, now, target, internal_temp):
        """Gentle recovery (core_flow.recovery_cap): below the comfort band
        the flow is capped at the recovery setting until the house is back
        in. Runs after _warmup_check and only ever lowers zone["flow_max_eff"]."""
        r = zone.get("recovery")
        if not r or zone.get("is_tank") or not zone.get("flow_entity") or target is None:
            return
        learn = self.thermal_learning_state.setdefault(zone["name"], {})
        prev = learn.get("recovery")
        fmax = zone.get("flow_max_eff") or zone["flow_max"]
        floor = target - zone["comfort_below"]
        cap, st, event = core_flow.recovery_cap(
            prev, internal_temp, floor, flow_max=fmax, cap=float(r["flow_cap"]),
            safety_min_temp=zone.get("control_safety_min_temp"))
        if st != prev:
            learn["recovery"] = st
            self._save_json("thermal_learning_state.json", self.thermal_learning_state)
        if cap is not None:
            zone["flow_max_eff"] = min(fmax, cap)
        messages = {
            "start": f"House {internal_temp:.1f}°C, below {floor:.1f}°C: warming gently, flow capped at {cap:.0f}°C"
                     if cap is not None else "",
            "end": f"House back to {internal_temp:.1f}°C: gentle recovery over",
            "safety": f"House {internal_temp:.1f}°C below the safety minimum: flow cap lifted",
        }
        if event:
            self._log_decision(f"GridWarm: {zone['name']} recovery", messages[event])

    def _warmup_announce(self, zone, now, flow):
        """Once per warm-up, after the plan: tell whoever turned it up that
        it's happening, and roughly when the house gets there."""
        st = self.thermal_learning_state.get(zone["name"], {}).get("warmup")
        w = zone.get("warmup")
        if not st or not w or st.get("announced"):
            return
        st["announced"] = True
        self._save_json("thermal_learning_state.json", self.thermal_learning_state)
        top = float(w["max_temp"])
        eta = None
        for p in (flow or {}).get("plan") or []:
            if p.get("temp") is not None and p["temp"] >= top - 0.2:
                eta = p.get("x")
                break
        tz = self._local_tz()
        when = ""
        if eta:
            try:
                when = f" It should be there by about {self._iso(eta).astimezone(tz):%H:%M}."
            except (TypeError, ValueError):
                when = ""
        try:
            reset_at = (self._iso(st["since"]) + timedelta(hours=float(w["reset_hours"]))).astimezone(tz)
            reset = f" The thermostat goes back to {st['back_to']:.1f}°C at {reset_at:%H:%M} (or at the night setback)."
        except (TypeError, ValueError, KeyError):
            reset = ""
        self._warmup_notify(w, "Warming up gently",
                            f"Thermostat turned up to {float(st['raw']):.1f}°C. The heat pump is warming the house "
                            f"to {top:.1f}°C at an efficient flow temperature, so it doesn't use far more "
                            f"electricity.{when}{reset}")

    def _warmup_notify(self, w, title, message):
        service = (w or {}).get("notify") or self._phone_service()
        try:
            if service:
                self.call_service(service.replace(".", "/", 1), title=title, message=message)
            else:
                self.call_service("persistent_notification/create", title=title, message=message)
        except Exception as exc:  # noqa: BLE001 - a notification never breaks the tick
            self.log(f"GridWarm warm-up notification failed: {exc!r}", level="WARNING")

    def _thermal_target_temp(self, zone):
        ent = zone["target_temp_entity"]
        if not ent:
            return zone.get("target_temp_constant")
        attr = zone["target_temp_attribute"]
        value = None
        if attr:
            # A thermostat switched off (or gone) has no setpoint worth
            # following -- the zone's own target stands in.
            if self.get_state(ent) not in (None, "unknown", "unavailable", "off"):
                v = self.get_state(ent, attribute=attr)
                try:
                    value = float(v) if v not in (None, "unknown", "unavailable") else None
                except (ValueError, TypeError):
                    value = None
        else:
            value = self.get_float_state(ent, None)
        if value is None:
            return zone.get("target_temp_constant")
        # A room thermostat's setpoint, never a typo'd 200 -- the same
        # bounds the dashboard applies (a tank setpoint is read as-is).
        return min(30.0, max(5.0, value)) if attr else value

    def _thermal_external_temp(self, zone):
        if zone["external_temp_entity"]:
            v = self.get_float_state(zone["external_temp_entity"], None)
            if v is not None:
                return v
        if zone["external_temp_constant"] is not None:
            return float(zone["external_temp_constant"])
        # No outdoor sensor configured: every weather entity carries the
        # current outdoor temperature, so take it from the one serving
        # the forecast (or the configured/any one).
        for ent in self._weather_candidates(zone.get("weather_entity")):
            v = self.get_state(ent, attribute="temperature")
            try:
                if v not in (None, "unknown", "unavailable"):
                    return float(v)
            except (ValueError, TypeError):
                continue
        return 18.0

    @staticmethod
    def _forecast_points(resp, ent):
        """The forecast list out of whatever shape the service response
        arrives in. AppDaemon hands back HA's websocket result, so the
        per-entity data sits under "response" (and sometimes "result"
        above that) -- reading it as if it were the bare per-entity dict
        found nothing, silently, and left the model with a flat outdoor
        curve for a whole day."""
        if not isinstance(resp, dict):
            return []
        for layer in (resp, resp.get("result"), resp.get("response"),
                      (resp.get("result") or {}).get("response") if isinstance(resp.get("result"), dict) else None):
            if isinstance(layer, dict):
                ent_data = layer.get(ent)
                if isinstance(ent_data, dict) and isinstance(ent_data.get("forecast"), list):
                    return ent_data["forecast"]
        return []

    def _weather_candidates(self, configured):
        """Weather entities to ask for a forecast, best first: the one
        that worked last time, the configured one, then every weather.*
        entity HA has. Some (the OpenWeatherMap free tier's) serve no
        forecast at all -- auto-detecting means nobody has to know which
        of theirs does."""
        out = []
        for ent in (self._thermal_weather_ok, configured):
            if ent and ent not in out and self.entity_exists(ent):
                out.append(ent)
        try:
            for ent in self.registry.find_all(domain="weather"):
                if ent not in out:
                    out.append(ent)
        except Exception as exc:  # noqa: BLE001 — registry lookup is best-effort, but say so
            self.log(f"GridWarm: weather entity lookup failed ({exc!r})", level="WARNING")
        return out

    def _thermal_weather_curve(self, weather_entity, now, n_steps, step_minutes, fallback_temp):
        """Best-effort external-temperature forecast for a room zone (a
        tank uses a constant ambient instead — see
        _thermal_external_temp — so never calls this at all). Home
        Assistant moved multi-point weather forecasts from a plain
        attribute to a service call in recent versions; try the older
        attribute first (still exposed by some integrations), then the
        service call, and fall back to holding the current reading flat
        across the whole horizon rather than failing the tick if neither
        is available — a flat approximation is still more useful than no
        forecast at all for an advisory-only feature."""
        points = []
        used = None
        for ent in self._weather_candidates(weather_entity):
            raw = self.get_state(ent, attribute="forecast")
            if isinstance(raw, list) and raw:
                points, used = raw, ent
                break
            # Not loaded yet (HA still starting): try again next tick rather
            # than parking it for the hour a genuinely broken one gets.
            if self.get_state(ent) in (None, "unavailable", "unknown"):
                continue
            warned_at = self._thermal_forecast_warned.get(ent)
            if warned_at is not None and (now - warned_at).total_seconds() < 3600:
                continue
            try:
                resp = self.call_service("weather/get_forecasts", entity_id=ent,
                                         type="hourly", return_response=True) or {}
                points = self._forecast_points(resp, ent)
            except Exception as exc:  # noqa: BLE001 — best-effort only
                points = []
                self.log(f"GridWarm: {ent} gave no hourly forecast ({exc!r}) — trying any other "
                         "weather entity; this one is retried in an hour.", level="WARNING")
            if points:
                used = ent
                break
            self._thermal_forecast_warned[ent] = now
        if used and used != self._thermal_weather_ok:
            self._thermal_weather_ok = used
            self.log(f"GridWarm: outdoor forecast from {used} ({len(points)} points)"
                     + (f" (configured {weather_entity} serves none)" if weather_entity and used != weather_entity else ""))
        elif not used and not self._thermal_weather_ok:
            self.log("GridWarm: no weather entity served an hourly forecast — outdoor temperature held flat",
                     level="WARNING")
        parsed = []
        for p in points:
            try:
                t = self._iso(p.get("datetime") or p.get("period_start"))
                parsed.append((t, float(p["temperature"])))
            except (KeyError, ValueError, TypeError):
                continue
        parsed.sort(key=lambda p: p[0])

        curve, idx = [], 0
        for i in range(n_steps):
            t = now + timedelta(minutes=step_minutes * i)
            while idx + 1 < len(parsed) and parsed[idx + 1][0] <= t:
                idx += 1
            curve.append(parsed[idx][1] if parsed else fallback_temp)
        return curve

    def _heating_rate_curve(self, slots, mode):
        """What the heat pump planners should price a kWh at, per 5-min
        step, in £/kWh (same shape as _thermal_rate_curve):
        - "tariff": the raw import rate, as if there were no battery.
        - "cop": flat (the battery's own energy cost), so the plan just
          minimises electricity -- maximises COP.
        - "battery": from the last solved battery plan (see
          core/effective_price.py): the battery's energy cost where it
          covers the load, the import rate where it runs flat or is
          charging, the export rate where it would otherwise export.
          Falls back to the tariff before the first solve."""
        raw = self._thermal_rate_curve(slots)
        if mode == "tariff":
            return raw
        plan = self._last_plan
        # Wear priced at a realistic per-kWh figure from the dashboard
        # setting -- NOT self.degradation, which is the battery LP's own
        # mode weighting (15p/kWh in eco): a preference about how hard to
        # cycle, not a cost. Using it here made battery energy look like
        # 22p and pushed all the heating into the overnight import slots.
        settings = self._ui_zone_cache[2] if self._ui_zone_cache else None
        wear_gbp = float((settings or {}).get("battery_wear_p_per_kwh", 3.0)) / 100.0
        batt_cost_p = core_effective_price.battery_energy_cost_p(
            plan["slots"] if plan else [], plan["cost_trace"] if plan else [],
            self.cheap_rate, getattr(self.cfg, "efficiency", 0.9), wear_gbp)
        if mode == "cop":
            return [batt_cost_p / 100.0] * len(raw)
        if not plan:
            # Before the first battery solve (the thermal step runs ahead
            # of it in a tick) there is nothing to read the battery's
            # behaviour off -- price at the tariff, never flat: a flat
            # price on the first tick after a restart committed a hot
            # water run at peak rate because "now" had the best COP.
            return raw
        eff_p = core_effective_price.effective_prices_p(plan["slots"], plan["cost_trace"], batt_cost_p)
        by_start = {plan["slots"][i]["start"]: eff_p[i] / 100.0 for i in range(len(eff_p))}
        step_ratio = SLOT_MIN // THERMAL_STEP_MIN
        curve = []
        for s in slots:
            v = by_start.get(s["start"])
            if v is None:
                v = s["imp"] if math.isfinite(s["imp"]) else self.default_import
            curve.extend([v] * step_ratio)
        if len(curve) < THERMAL_HORIZON_STEPS:
            curve.extend([curve[-1] if curve else batt_cost_p / 100.0] * (THERMAL_HORIZON_STEPS - len(curve)))
        return curve[:THERMAL_HORIZON_STEPS]

    def _thermal_pv_curve(self, slots):
        """Forecast PV output in kW per 5-min thermal step, from the
        battery plan's own per-slot PV kWh -- the house model turns a
        share of it into passive solar gain."""
        step_ratio = SLOT_MIN // THERMAL_STEP_MIN
        curve = []
        for s in slots:
            pv_kwh = s.get("pv", 0.0) or 0.0
            kw = pv_kwh / (SLOT_MIN / 60.0) if math.isfinite(pv_kwh) else 0.0
            curve.extend([kw] * step_ratio)
        if len(curve) < THERMAL_HORIZON_STEPS:
            curve.extend([0.0] * (THERMAL_HORIZON_STEPS - len(curve)))
        return curve[:THERMAL_HORIZON_STEPS]

    def _thermal_rate_curve(self, slots):
        """One import rate per 5-min thermal step, aligned to the battery
        plan's own 30-min slots (self.build_slots) — used only to price
        whatever the model predicts it'll draw, for a £ figure alongside
        the kWh one. GridWarm's plan itself doesn't react to price at
        all (see anticipatory_target_curve) — this is purely for
        reporting what today's plan is expected to cost."""
        step_ratio = SLOT_MIN // THERMAL_STEP_MIN
        rate_curve = []
        for s in slots:
            # A single non-finite rate (a bad upstream reading slipping
            # through) would otherwise poison every cost figure it's
            # summed into, not just this one slot -- NaN + anything is
            # NaN.
            imp = s["imp"] if math.isfinite(s["imp"]) else self.default_import
            rate_curve.extend([imp] * step_ratio)
        if len(rate_curve) < THERMAL_HORIZON_STEPS:
            pad_n = THERMAL_HORIZON_STEPS - len(rate_curve)
            rate_curve.extend([rate_curve[-1] if rate_curve else self.default_import] * pad_n)
        return rate_curve[:THERMAL_HORIZON_STEPS]

    def _update_thermal_learning(self, zone, now, internal_temp, external_temp, heating_on):
        """Refines the zone's two heat-loss figures from real cooling.

        One observation = a whole stretch of at least 3 hours with the
        heat off throughout: the average rate the zone's temperature
        changed over it, against the average inside-outside difference.
        Long windows, not tick-to-tick deltas: a room sensor reports in
        0.1 °C (or whole-degree) steps, so over five minutes a reading
        either doesn't move or jumps a full step -- which looked like
        1.2 °C/h of cooling and, with every tick blended in, ratcheted
        the learned loss several times too high on a real install.
        Rises count as much as falls (indoor gains are part of the model:
        rate = heat_loss_degrees * diff + (heat_loss_watts - gains) / mass).

        With 8+ observations spanning a real spread of differences, a line
        fit separates the slope (heat_loss_degrees) from the intercept
        (the fixed term); before that, each observation solves for the
        slope with the fixed term held. Either way the figures move by a
        gentle blend once per new observation, inside physical bounds."""
        name = zone["name"]
        state = self.thermal_learning_state.setdefault(name, {})
        params = zone["params"]
        mass = max(params.thermal_mass_wh_per_c, 1.0)
        new_obs = None
        win = state.get("cool_window")
        if heating_on or internal_temp is None or external_temp is None:
            win = None
        elif win is None:
            win = {"start": now.isoformat(), "t0": internal_temp, "diff_sum": internal_temp - external_temp, "n": 1}
        else:
            win["diff_sum"] += internal_temp - external_temp
            win["n"] += 1
            try:
                hours = (now - self._iso(win["start"])).total_seconds() / 3600.0
            except (ValueError, TypeError, KeyError):
                hours, win = 0.0, None
            if win is not None and hours >= 3.0:
                diff = win["diff_sum"] / win["n"]
                rate = (win["t0"] - internal_temp) / hours
                if abs(diff) >= 2.0:
                    new_obs = {"diff": round(diff, 2), "rate": round(rate, 4)}
                win = {"start": now.isoformat(), "t0": internal_temp, "diff_sum": internal_temp - external_temp, "n": 1}
        state["cool_window"] = win
        if new_obs is not None:
            obs = state.setdefault("observations", [])
            obs.append(new_obs)
            state["observations"] = obs[-200:]
            fitted = core_thermal.fit_heat_loss_params(state["observations"], mass)
            if fitted is not None:
                degrees, watts_total = fitted
                watts = watts_total + params.heat_gain_static   # the fit's intercept is net of gains
                if 0.002 <= degrees <= 0.08 and 0.0 <= watts <= 1500.0:
                    params.heat_loss_degrees = core_thermal.blend_learned_value(params.heat_loss_degrees, degrees, alpha=0.2)
                    # Once the meters have measured the free heat they own the fixed
                    # part of the loss; cool-downs can't tell it apart from the gains.
                    if not state.get("gains_from_meters"):
                        params.heat_loss_watts = core_thermal.blend_learned_value(params.heat_loss_watts, watts, alpha=0.2)
            else:
                implied = (new_obs["rate"] - (params.heat_loss_watts - params.heat_gain_static) / mass) / new_obs["diff"]
                implied = min(0.08, max(0.002, implied))
                params.heat_loss_degrees = core_thermal.blend_learned_value(params.heat_loss_degrees, implied, alpha=0.2)
        state["heat_loss_degrees"] = params.heat_loss_degrees
        state["heat_loss_watts"] = params.heat_loss_watts
        state["observation_count"] = len(state.get("observations", []))
        self._save_json("thermal_learning_state.json", self.thermal_learning_state)

    def _run_thermal_forecast(self, zone, now, rate_curve, heat_rate_curve=None, pricing_mode="tariff"):
        heat_rate_curve = heat_rate_curve if heat_rate_curve is not None else rate_curve
        internal_temp = self._thermal_internal_temp(zone)
        if internal_temp is None:
            return None
        target_temp = self._thermal_target_temp(zone)
        if target_temp is None:
            target_temp = internal_temp
        target_temp = self._warmup_check(zone, now, target_temp, internal_temp)
        self._recovery_check(zone, now, target_temp, internal_temp)
        external_now = self._thermal_external_temp(zone)
        heating_on = self._thermal_heating_on(zone)
        if not zone["is_tank"]:
            self._house_temp_now = internal_temp
        hp = self._hp_live(zone)
        if zone.get("water_flow_entity"):
            self._measure_run_cop(zone, now, hp, external_now)
        if not zone["is_tank"] and zone.get("heat_counter_entity") and zone.get("elec_counter_entity"):
            self._cop_tick(zone, now, hp, external_now, heat_rate_curve)
        self._update_flow_learning(zone, now, internal_temp, external_now, heating_on, hp)
        if zone.get("dhw"):
            self._update_dhw_learning(zone, now, internal_temp, heating_on)
        self._update_thermal_learning(zone, now, internal_temp, external_now, heating_on)

        # A room, or a hot water zone (its COP per slot follows the outdoor
        # temperature), always gets the outdoor forecast -- auto-detected
        # when no weather entity is configured. A plain yaml tank zone
        # loses heat to a constant indoor ambient and has nothing to
        # look ahead at.
        wants_forecast = bool(zone["weather_entity"]) or not zone["is_tank"] or bool(zone.get("dhw"))
        external_curve = (self._thermal_weather_curve(
            zone["weather_entity"], now, THERMAL_HORIZON_STEPS, THERMAL_STEP_MIN, external_now)
            if wants_forecast else [external_now] * THERMAL_HORIZON_STEPS)

        # The GridWarm plan: ease the target down ahead of a forecast
        # warm-up (passive warming will do some of the work) and nudge
        # it up ahead of a forecast cold snap (get ahead of it while
        # it's easy), rather than only reacting to the current outdoor
        # temperature the way a plain weather-compensation curve does.
        # Compared against a fixed-target baseline (no lookahead at
        # all) so the dashboard shows whether the lookahead is actually
        # worth anything, not just asserted to be.
        plan_curve = core_thermal.anticipatory_target_curve(
            target_temp, external_curve, lookahead_steps=zone["anticipation_lookahead_steps"],
            sensitivity=zone["anticipation_sensitivity"], max_adjust=zone["anticipation_max_adjust"])
        # Night setback: the target curve dips across the window (never
        # raised by it), so the plan sees the morning step back up coming.
        setback = zone.get("night_setback")
        if setback and plan_curve:
            mask = core_dhw.night_mask(now.astimezone(), len(plan_curve), setback["window"], THERMAL_STEP_MIN)
            plan_curve = [min(v, setback["temp"]) if mask[k] else v for k, v in enumerate(plan_curve)]
        trace = core_thermal.simulate(internal_temp, external_curve, plan_curve, zone["params"],
                                       heating_on0=heating_on, step_minutes=THERMAL_STEP_MIN)
        baseline_trace = core_thermal.simulate(
            internal_temp, external_curve, [target_temp] * THERMAL_HORIZON_STEPS, zone["params"],
            heating_on0=heating_on, step_minutes=THERMAL_STEP_MIN)

        steps_per_day = int(24 * 60 / THERMAL_STEP_MIN)
        predicted_kwh_today = sum(s["electrical_kw"] * THERMAL_STEP_MIN / 60.0
                                   for s in trace[:steps_per_day])
        baseline_kwh_today = sum(s["electrical_kw"] * THERMAL_STEP_MIN / 60.0
                                  for s in baseline_trace[:steps_per_day])
        predicted_cost_today = sum(s["electrical_kw"] * THERMAL_STEP_MIN / 60.0 * rate_curve[j]
                                    for j, s in enumerate(trace[:steps_per_day]))
        baseline_cost_today = sum(s["electrical_kw"] * THERMAL_STEP_MIN / 60.0 * rate_curve[j]
                                   for j, s in enumerate(baseline_trace[:steps_per_day]))

        # Downsample to one point per battery-plan slot for the dashboard
        # — keeps payload size comparable to the SoC/solar forecasts
        # rather than publishing every 5-min simulation step.
        per_slot = SLOT_MIN // THERMAL_STEP_MIN
        forecast_data = [
            {"x": (now + timedelta(minutes=SLOT_MIN * (i + 1))).isoformat(),
             "internal_temp": round(trace[j]["internal_temp"], 2),
             "external_temp": round(trace[j]["external_temp"], 2),
             "target_temp": round(trace[j]["target_temp"], 2),
             "heating_on": trace[j]["heating_on"],
             "action": ("Ahead of cold" if plan_curve[j] > target_temp + 0.1
                        else "Easing (warm-up)" if plan_curve[j] < target_temp - 0.1
                        else "Steady")}
            for i, j in enumerate(range(per_slot - 1, len(trace), per_slot))]

        live_cop = hp["live_cop"]
        dhw = None
        if zone.get("dhw"):
            try:
                dhw = self._plan_dhw(zone, now, internal_temp, target_temp, external_curve,
                                     heat_rate_curve, rate_curve, pricing_mode)
            except Exception as exc:  # noqa: BLE001 — a plan failure must not drop the zone
                self.log(f"GridWarm: hot water plan for '{zone['name']}' failed: {exc!r}", level="WARNING")
                dhw = None
        flow = None
        if zone["flow_entity"]:
            try:
                flow = self._plan_flow(zone, now, internal_temp, external_curve, plan_curve,
                                       heat_rate_curve, rate_curve, pricing_mode)
            except Exception as exc:  # noqa: BLE001 — a plan failure must not drop the zone
                self.log(f"GridWarm: flow plan for '{zone['name']}' failed: {exc!r}", level="WARNING")
                flow = None
            self._warmup_announce(zone, now, flow)
            if flow and flow["plan_status"] != "empty":
                # The flow plan is the real forecast for this zone -- its
                # cost figures supersede the on/off simulation's.
                predicted_kwh_today = flow["plan_elec_kwh_today"]
                predicted_cost_today = flow["plan_cost_today"]
                # The comparison is priced at the same COP, or the saving would
                # be partly the difference between two COP figures.
                if flow.get("measured_cop"):
                    same = (zone["params"].heating_cop or flow["measured_cop"]) / flow["measured_cop"]
                    baseline_kwh_today *= same
                    baseline_cost_today *= same
        usable_litres = showers = None
        if zone["tank_litres"]:
            usable_litres = core_thermal.usable_hot_water_litres(
                internal_temp, zone["tank_litres"], zone["shower_temp_c"],
                zone["cold_mains_temp_c"])
            showers = core_thermal.showers_available(usable_litres, zone["litres_per_shower"])
        return {"name": zone["name"],
                "current_temp": round(internal_temp, 2),
                "target_temp": round(target_temp, 2),
                "external_temp": round(external_now, 2),
                "heating_on": heating_on,
                "no_reading": False,
                # Set when the primary room sensor was unavailable and the
                # fallback (the heat pump's own controller sensor, say) is
                # being used instead -- the dashboard says so.
                "reading_from_fallback": zone.get("_reading_source"),
                "rooms_averaged": zone.get("_rooms_used") if zone.get("internal_temp_entities") else None,
                "is_tank": zone["is_tank"],
                # Only the dashboard zone's target is GridLock's own to
                # change; a yaml zone's comes from its target entity.
                "target_editable": zone.get("source") == "dashboard" and not zone.get("is_tank"),
                # The model's own first-step decision (already reflects
                # the anticipation-adjusted plan_curve and its hysteresis
                # band) -- this is what active control, if enabled for
                # this zone, actually commands. Distinct from the LIVE
                # "heating_on" above, which is what the hardware is
                # observed doing right now, not what the model wants.
                "desired_heating_on": (dhw["heat_now"] if dhw else
                                       flow["required_w"] >= (zone["params"].heat_min_power or 1500.0) * 0.5
                                       if flow else trace[0]["heating_on"]),
                "flow": flow,
                "dhw": dhw,
                "hp": hp,
                "learned_emitter_w_at_dt50": round(zone["emitter_rated_w_at_dt50"], 0),
                "config_emitter_w_at_dt50": round(zone["config_emitter_rated_w_at_dt50"], 0),
                "learned_cop_eta": round(zone["cop_eta"], 3),
                "config_cop_eta": round(zone["config_cop_eta"], 3),
                "learned_thermal_mass": round(zone["params"].thermal_mass_wh_per_c, 0),
                "config_thermal_mass": round(zone["config_thermal_mass_wh_per_c"], 0),
                "learned_gain_w": round(zone["params"].heat_gain_static or 0.0, 0),
                "gain_from_meters": self.thermal_learning_state.get(zone["name"], {}).get("gains_from_meters"),
                "learned_water_offset": self.thermal_learning_state.get(zone["name"], {}).get("water_offset"),
                "learned_min_output_w": round(zone["params"].heat_min_power or 0.0, 0),
                "measured_runs": (self.thermal_learning_state.get(zone["name"], {}).get("cop_runs") or [])[-10:],
                "min_output_learned": "yes" if self.thermal_learning_state.get(zone["name"], {}).get("min_output_w") else "no",
                "cop": round(live_cop, 2) if live_cop is not None else zone["params"].heating_cop,
                "cop_breakdown": self._cop_breakdown(zone, now),
                "predicted_kwh_today": round(predicted_kwh_today, 2),
                "predicted_kwh_today_baseline": round(baseline_kwh_today, 2),
                "predicted_cost_today": round(predicted_cost_today, 2),
                "predicted_cost_today_baseline": round(baseline_cost_today, 2),
                "usable_hot_water_litres": round(usable_litres, 1) if usable_litres is not None else None,
                "showers_available": round(showers, 1) if showers is not None else None,
                "learned_heat_loss_degrees": round(zone["params"].heat_loss_degrees, 4),
                "config_heat_loss_degrees": round(zone["config_heat_loss_degrees"], 4),
                "learned_heat_loss_watts": round(zone["params"].heat_loss_watts, 1),
                "config_heat_loss_watts": round(zone["config_heat_loss_watts"], 1),
                "thermal_learning_observations": self.thermal_learning_state.get(
                    zone["name"], {}).get("observation_count", 0),
                # Charted only for zones without their own plan (no flow or
                # hot water plan): ~14 KB a zone every tick otherwise unused.
                "forecast_data": [] if (flow or dhw) else forecast_data}

    def _thermal_pause_helper(self, zone_name):
        slug = re.sub(r"[^a-z0-9]+", "_", zone_name.lower()).strip("_")
        return f"input_boolean.gridlock_gridwarm_control_{slug}"

    def _thermal_heating_on(self, zone):
        """Is the zone's heat source running right now, per its
        heating_entity -- compared against heating_entity_state ("on" by
        default), case-insensitively, so a text sensor's "Heating" works
        the same as a switch's "on"."""
        if not zone["heating_entity"]:
            return False
        live = self.get_state(zone["heating_entity"])
        return (live is not None
                and str(live).strip().lower() == str(zone["heating_entity_state"]).strip().lower())

    # ------------------------------------------------------------------
    # FLEXIBLE LOADS (core/flex_loads.py): appliances on smart plugs that
    # need so many hours a day, run in the cheapest half-hours.
    # ------------------------------------------------------------------
    def _flex_settings(self):
        """The dashboard's flex_loads_settings.json, cleaned, cached on mtime."""
        try:
            mtime = os.path.getmtime(self._dashboard_path("flex_loads_settings.json"))
        except OSError:
            mtime = 0.0
        if self._flex_settings_cache[0] != mtime:
            raw = self._load_dashboard_json("flex_loads_settings.json", {}) if mtime else {}
            self._flex_settings_cache = (mtime, core_flex.clean_settings(raw))
        return self._flex_settings_cache[1]

    def _local_tz(self):
        try:
            return ZoneInfo(self.get_timezone())
        except Exception:  # noqa: BLE001
            return ZoneInfo("Europe/London")

    def _flex_prices(self):
        """{slot start: p/kWh of extra load} from the last battery plan, or
        None before the first solve."""
        plan = self._last_plan
        if not plan:
            return None
        settings = self._ui_zone_cache[2] if self._ui_zone_cache else None
        wear_gbp = float((settings or {}).get("battery_wear_p_per_kwh", 3.0)) / 100.0
        batt_cost_p = core_effective_price.battery_energy_cost_p(
            plan["slots"], plan["cost_trace"], self.cheap_rate, getattr(self.cfg, "efficiency", 0.9), wear_gbp)
        eff = core_effective_price.effective_prices_p(plan["slots"], plan["cost_trace"], batt_cost_p)
        return {plan["slots"][i]["start"]: (eff[i], bool(plan["slots"][i].get("axle"))) for i in range(len(eff))}

    def _flex_watch(self, entity):
        if entity and entity not in self._flex_listeners:
            self._flex_listeners[entity] = self.listen_state(self._on_flex_switch_changed, entity)

    def _on_flex_switch_changed(self, entity, attribute, old, new, kwargs):
        """Someone switched a flexible load's plug by hand (it doesn't match
        what GridLock last sent): leave it alone until midnight."""
        if old not in ("on", "off") or new not in ("on", "off"):
            return
        for load in self._flex_settings()["loads"]:
            if load["switch"] != entity or not load["enabled"]:
                continue
            st = self._flex_state.get(load["id"])
            if st is None or st.get("last_cmd") == new or st.get("manual"):
                continue
            st["manual"] = self.get_now().isoformat()
            st["run_started"] = None
            self.log(f"Flex loads: {load['name']} switched {new} by hand; paused until midnight")
            self._save_json("flex_loads_state.json", self._flex_state)
            self._publish_flex_status()

    def _flex_switch(self, load, st, on, now, reason):
        st["last_cmd"] = "on" if on else "off"      # before the call: the state change must read as ours
        if on and not st.get("run_started"):
            st["run_started"] = now.isoformat()
        if not on:
            st["run_started"] = None
        self.call_service(f"{load['switch'].split('.')[0]}/turn_{'on' if on else 'off'}",
                          target={"entity_id": load["switch"]})
        self.log(f"Flex loads: {load['name']} {'on' if on else 'off'} ({reason})")

    def _plan_flex_loads(self, now):
        settings = self._flex_settings()
        tz = self._local_tz()
        local_now = now.astimezone(tz)
        today = core_flex.day_key(local_now)          # noon to noon
        dt_min = (now - self._flex_last_run).total_seconds() / 60.0 if self._flex_last_run else 0.0
        self._flex_last_run = now
        prices = self._flex_prices()
        slot0 = now.replace(minute=(now.minute // 30) * 30, second=0, microsecond=0)
        day_end = core_flex.next_day_start(local_now)
        starts = []
        t = slot0
        while t.astimezone(tz) < day_end:
            starts.append(t)
            t += timedelta(minutes=30)
        storm = self.storm_active()
        islanded = self.grid_connection_off()
        axle_now = core_axle.event_at(self._axle_events, now)
        rota_block = self._rota_state(now)["idle"]
        blocked_now = ("Storm Watch" if storm else "power cut" if islanded else "rota block" if rota_block
                       else "Axle event" if axle_now else None)

        new_state, view = {}, {}
        planned_by_power = {}
        for load in settings["loads"]:
            lid = load["id"]
            st = core_flex.roll_day(self._flex_state.get(lid) or core_flex.empty_day(today), today)
            new_state[lid] = st
            sw = load["switch"]
            sw_state = self.get_state(sw) if sw and self.entity_exists(sw) else None
            is_on = sw_state == "on"
            power_w = None
            if load["power"] and self.entity_exists(load["power"]):
                try:
                    power_w = float(self.get_state(load["power"]))
                except (TypeError, ValueError):
                    power_w = None
            core_flex.add_sample(st, is_on, power_w, dt_min)
            resume_at = settings["resume"].get(lid)
            if st.get("manual") and ((resume_at and resume_at > st["manual"])
                                     or core_flex.manual_expired(st["manual"], local_now)):
                st["manual"] = None
            need = core_flex.slots_needed(load["hours_per_day"], st["on_min"])
            row = {"id": lid, "name": load["name"], "enabled": "yes" if load["enabled"] else "no",
                   "switch": sw, "power": load["power"], "switch_state": sw_state or "missing",
                   "power_w": round(power_w, 1) if power_w is not None else None,
                   "hours_per_day": load["hours_per_day"], "done_h": round(st["on_min"] / 60.0, 2),
                   "left_h": round(max(0.0, load["hours_per_day"] - st["on_min"] / 60.0), 2),
                   "kwh_today": round(st["kwh"], 3), "avg_w": round(st["avg_w"], 0) if st.get("avg_w") else None,
                   "chart": [], "next_run": None}
            if sw:
                self._flex_watch(sw)

            if not load["enabled"] or not sw or sw_state is None or sw_state in ("unavailable", "unknown"):
                if not load["enabled"] and is_on and st.get("last_cmd") == "on":
                    self._flex_switch(load, st, False, now, "turned off on the dashboard")
                row["status"] = ("Off" if not load["enabled"] else "No plug picked" if not sw
                                 else "Plug unavailable")
                view[lid] = row
                continue
            if st.get("manual"):
                row["status"] = "Paused (manual)"
                view[lid] = row
                continue

            # Price and allowed half-hours to midnight.
            m = load["min_block_min"] // 30
            plist, allowed = [], []
            for t in starts:
                p, axle = prices.get(t, (None, False)) if prices else (None, False)
                plist.append(p if p is not None else 999.0)
                allowed.append(p is not None and not axle and core_flex.in_window(load["window"], t.astimezone(tz)))
            if blocked_now and allowed:
                allowed[0] = False
            chosen = set(core_flex.pick_slots(plist, allowed, need, m, core_flex.run_slots_so_far(st, now)))
            want_on = 0 in chosen and need > 0 and not blocked_now
            row["chart"] = [{"t": t.isoformat(), "p": round(plist[i], 2) if plist[i] < 999 else None,
                             "on": "yes" if i in chosen else "no"} for i, t in enumerate(starts)]
            later = sorted(i for i in chosen if i > 0)
            row["next_run"] = starts[later[0]].isoformat() if later else None
            if want_on and plist[0] < 999:
                row["now_price_p"] = round(plist[0], 2)

            if want_on and not is_on:
                self._flex_switch(load, st, True, now, f"cheapest half-hours, {plist[0]:.1f}p/kWh")
                is_on = True
            elif not want_on and is_on:
                self._flex_switch(load, st, False, now, blocked_now or ("done for today" if need == 0 else "waiting for a cheaper half-hour"))
                is_on = False
            elif want_on and st.get("last_cmd") != "on":
                st["last_cmd"], st["run_started"] = "on", st.get("run_started") or now.isoformat()

            # On but drawing next to nothing: tank full, or its own humidistat is satisfied.
            idle = is_on and power_w is not None and power_w < core_flex.IDLE_W
            if idle:
                st["idle_since"] = st.get("idle_since") or now.isoformat()
                idle_min = (now - datetime.fromisoformat(st["idle_since"])).total_seconds() / 60.0
                if idle_min >= core_flex.IDLE_ALERT_MIN:
                    row["idle"] = "yes"
                    if st.get("idle_notified") != today:
                        st["idle_notified"] = today
                        self._notify(f"GridLock: {load['name']} isn't running",
                                     f"Its plug has been on for {idle_min:.0f} minutes but it's drawing under "
                                     f"{core_flex.IDLE_W:.0f} W. The tank may be full, or the room is already dry.")
            else:
                st["idle_since"] = None

            if need == 0:
                row["status"] = "Done for today"
            elif is_on:
                row["status"] = "Running"
            elif blocked_now:
                row["status"] = f"Held off ({blocked_now})"
            elif prices is None:
                row["status"] = "Waiting for the first battery plan"
            elif not chosen:
                row["status"] = "No allowed half-hours left today"
            else:
                row["status"] = "Waiting"
            if need > 0 and prices is not None and len(chosen) < need:
                row["short_h"] = round((need - len(chosen)) / 2.0, 1)

            if load["power"]:
                kw = (st.get("avg_w") or load["rated_w"]) / 1000.0
                planned = planned_by_power.setdefault(load["power"], {})
                for i in chosen:
                    key = self.load_provider.slot_key(starts[i])
                    planned[key] = planned.get(key, 0.0) + kw * 0.5
            view[lid] = row

        # Planned load for the battery plan; drop plugs no longer in use.
        for ent in list(getattr(self, "_flex_planned_entities", set())):
            if ent not in planned_by_power:
                self.load_provider.planned_circuit_kwh.pop(ent, None)
        for ent, planned in planned_by_power.items():
            self.load_provider.planned_circuit_kwh[ent] = planned
        self._flex_planned_entities = set(planned_by_power)

        self._flex_state, self._flex_view = new_state, view
        self._save_json("flex_loads_state.json", self._flex_state)
        self._publish_flex_status()

    def _publish_flex_status(self):
        def drop_none(v):
            if isinstance(v, dict):
                return {k: drop_none(x) for k, x in v.items() if x is not None}
            if isinstance(v, list):
                return [drop_none(x) for x in v if x is not None]
            return v
        loads = [self._flex_view[k] for k in self._flex_view]
        for row in loads:
            st = self._flex_state.get(row["id"]) or {}
            if st.get("manual") and row.get("status") != "Paused (manual)":
                row["status"] = "Paused (manual)"
        running = sum(1 for r in loads if r.get("status") == "Running")
        self.set_state("sensor.gridlock_flex_loads", state=str(running) if loads else "none", attributes={
            "friendly_name": "GridLock Flex loads", "icon": "mdi:power-plug-outline",
            "loads": drop_none(loads)})

    def _watch_dashboard_settings(self, kwargs):
        """Re-plan within 30 s of a change the user just made -- the
        dashboard's settings file, or the setpoint of a thermostat a zone
        takes its target from (turning Qing's dial) -- rather than at the
        next 5-minute tick."""
        self._watch_room_valves()
        try:
            axle_mtime = os.path.getmtime(self._dashboard_path("axle_settings.json"))
        except OSError:
            axle_mtime = 0.0
        try:
            autho_mtime = os.path.getmtime(self._dashboard_path("autho_solar_settings.json"))
        except OSError:
            autho_mtime = 0.0
        if autho_mtime != getattr(self, "_autho_mtime_seen", None):
            first = getattr(self, "_autho_mtime_seen", None) is None
            self._autho_mtime_seen = autho_mtime
            if not first:
                self.poll_autho_solar({})
        try:
            flex_mtime = os.path.getmtime(self._dashboard_path("flex_loads_settings.json"))
        except OSError:
            flex_mtime = 0.0
        if flex_mtime != getattr(self, "_flex_mtime_seen", None):
            first = getattr(self, "_flex_mtime_seen", None) is None
            self._flex_mtime_seen = flex_mtime
            if not first:
                try:
                    self._plan_flex_loads(self.get_now())
                except Exception as exc:  # noqa: BLE001 - the regular tick still runs
                    self.log(f"Flex loads: re-plan after a settings change failed: {exc!r}", level="WARNING")
        if axle_mtime != getattr(self, "_axle_mtime_seen", None):
            # Key added, changed or removed: act on it now, not in 10 min.
            first = getattr(self, "_axle_mtime_seen", None) is None
            self._axle_mtime_seen = axle_mtime
            if not first:
                self.poll_axle({})
        try:
            mtime = os.path.getmtime(self._dashboard_path("gridwarm_settings.json"))
        except OSError:
            mtime = 0.0          # no file yet (all defaults) -- still watch the thermostat
        try:
            zones = self._ui_space_heating_zone()[0] or []
        except Exception:  # noqa: BLE001 — the regular tick still runs
            zones = []
        targets = {z["name"]: self._thermal_target_temp(z) for z in zones
                   if z.get("target_temp_entity") and z.get("target_temp_attribute")}
        if getattr(self, "_dash_mtime_seen", None) is None:
            self._dash_mtime_seen, self._dash_targets_seen = mtime, targets
            return
        if mtime != self._dash_mtime_seen or targets != getattr(self, "_dash_targets_seen", None):
            self._dash_mtime_seen, self._dash_targets_seen = mtime, targets
            try:
                self._publish_thermal_forecast(self.get_now())
            except Exception as exc:  # noqa: BLE001 — the regular tick still runs
                self.log(f"GridWarm: re-plan after a settings change failed: {exc!r}", level="WARNING")

    def _room_valves_key(self):
        """What a room valve has to react to straight away: its row in the
        settings, its thermostat being turned, and it coming back online."""
        rooms = self._ui_space_heating_zone()[1].get("room_valves") or []
        return [(r, self.get_state(r["target_entity"], attribute="temperature") if r["target_entity"] else None,
                 self.get_state(r["valve"]) in (None, "unavailable", "unknown")) for r in rooms]

    def _watch_room_valves(self):
        try:
            if self._room_valves_key() != getattr(self, "_room_valves_seen", None):
                self._room_valves_tick(self.get_now())
        except Exception as exc:  # noqa: BLE001 - the regular tick still runs
            self.log(f"Room valves: check failed: {exc!r}", level="WARNING")

    def _room_valves_tick(self, now):
        """Hold each configured room at its own target with its radiator
        valve (core/room_valve.py). Never starts the heat pump. One bad room
        doesn't stop the others, or the rest of the tick."""
        try:
            settings = self._ui_space_heating_zone()[1]
            rooms = settings.get("room_valves") or []
            if not rooms and not getattr(self, "_room_valves_seen", None):
                return
            self._room_valves_seen = self._room_valves_key()
            heating = (settings.get("heating_entity")
                       and str(self.get_state(settings["heating_entity"])) == settings.get("heating_entity_state"))
        except Exception as exc:  # noqa: BLE001
            self.log(f"Room valves: {exc!r}", level="WARNING")
            return
        out = []
        for r in rooms:
            try:
                out.append(self._room_valve(r, now, bool(heating)))
            except Exception as exc:  # noqa: BLE001
                self.log(f"Room valve '{r['name']}' failed: {exc!r}", level="WARNING")
        self.set_state("sensor.gridlock_room_valves", state=str(len(out)) if out else "none", attributes={
            "friendly_name": "GridLock room valves", "icon": "mdi:radiator",
            "rooms": [{k: v for k, v in r.items() if v is not None} for r in out]})

    def _room_valve(self, r, now, heating):
        def num(value):
            try:
                value = float(value)
                return value if math.isfinite(value) else None
            except (TypeError, ValueError):
                return None

        def climate(entity, key):
            if not entity or self.get_state(entity) in (None, "unavailable", "unknown"):
                return None
            return num(self.get_state(entity, attribute=key))

        # The thermostat's setpoint; while it's offline, the last one it gave.
        last = getattr(self, "_room_valve_targets", None)
        if last is None:
            last = self._room_valve_targets = dict(self._load_json("room_valves_state.json", {}) or {})
        target = climate(r["target_entity"], "temperature")
        if target is None:
            target = (num(last.get(r["valve"])) if r["target_entity"] else None) or r["target"]
        elif last.get(r["valve"]) != target:
            last[r["valve"]] = target
            self._save_json("room_valves_state.json", last)
        room = None
        if r["sensor"]:
            full = self.get_state(r["sensor"], attribute="all") or {}
            room = (climate(r["sensor"], "current_temperature") if r["sensor"].startswith("climate.")
                    else num(full.get("state")))
            ts = full.get("last_reported") or full.get("last_updated")
            try:
                fresh = (now - self._iso(ts)).total_seconds() < core_room_valve.SENSOR_STALE_HOURS * 3600
            except (TypeError, ValueError):
                fresh = False
            if not fresh:
                room = None
        near = climate(r["valve"], "current_temperature")
        setting = climate(r["valve"], "temperature")
        valve_state = self.get_state(r["valve"])
        active = self.get_state(self.ent_gridwarm_mode) == "active"
        # Only a valve that's on: switched off by hand stays off.
        if active and valve_state not in (None, "unavailable", "unknown", "off"):
            new = core_room_valve.new_setting(core_room_valve.valve_setting(target, room, near), setting)
            if new is not None:
                self.call_service("climate/set_temperature", target={"entity_id": r["valve"]}, temperature=new)
                self.log(f"Room valve '{r['name']}': {setting} -> {new} °C (room {room}, valve reads {near}, "
                         f"target {target})")
                setting = new
        doing = core_room_valve.describe(target, room, near, setting, heating, valve_state, bool(r["sensor"]))
        return {"name": r["name"], "valve": r["valve"], "target": target,
                "temp": room if room is not None else near, "setting": setting,
                "doing": doing if active else f"Read only. {doing}"}

    def _ui_space_heating_zone(self):
        """The dashboard-configured space heating zone, from
        gridwarm_settings.json (written by the web UI -- see
        core/space_heating.py for the settings shape and the reference
        install's defaults). Re-read whenever the file changes, same
        no-restart pattern as _ev_schedule_settings(), but cached on
        mtime since building a zone and re-applying its learned
        parameters every tick is pointless churn. Returns (zone, settings)
        -- zone None when the user has hidden it ("configured: false")."""
        path = self._dashboard_path("gridwarm_settings.json")
        try:
            mtime = os.path.getmtime(path)
        except OSError:
            mtime = None
        cached_mtime, cached_zones, cached_settings = self._ui_zone_cache
        if cached_settings is not None and mtime == cached_mtime:
            return cached_zones, cached_settings
        settings = core_space_heating.merge_settings(
            self._load_dashboard_json("gridwarm_settings.json", {}))
        zones = []
        cfgs = []
        if settings["configured"]:
            cfgs.append(("space heating", core_space_heating.to_zone_cfg(settings)))
        if settings["hot_water"]["configured"]:
            cfgs.append(("hot water", core_space_heating.to_hot_water_zone_cfg(settings["hot_water"])))
        for kind, cfg in cfgs:
            zone = self._build_thermal_zone(cfg)
            zone["source"] = "dashboard"
            # Same learned-parameter restore as the apps.yaml zones get at
            # startup -- a settings edit (or restart) mustn't reset what
            # the model has learned about the house back to the defaults.
            self._apply_learned_thermal(zone)
            dis = (zone.get("dhw") or {}).get("unit_disinfect_entity")
            if dis and dis not in self._control_listeners:
                self._control_listeners[dis] = zone["name"]
                self.listen_state(self._on_unit_disinfect, dis)
            if zone["control_entity"]:
                pause_helper = self._thermal_pause_helper(zone["name"])
                if not self.entity_exists(pause_helper):
                    # Virtual fallback, defaults to "not paused" -- the
                    # dashboard's Pause button writes it directly if no
                    # real helper exists, so this one is usable as-is.
                    self.set_state(pause_helper, state="on",
                                   attributes={"friendly_name": f"GridLock GridWarm control: {zone['name']}"})
                self._watch_control_entity(zone)
            self.log(f"GridWarm: dashboard {kind} zone '{zone['name']}' loaded "
                     f"(control_entity={zone['control_entity']})")
            zones.append(zone)
        self._ui_zone_cache = (mtime, zones, settings)
        return zones, settings

    def _watch_control_entity(self, zone):
        """React within seconds, not at the next 5-minute tick, when
        something other than GridWarm flips a controlled switch -- the
        heat pump's own built-in DHW timer most of all (there is no
        Modbus register for that timer, so it can't be deleted; this
        makes it irrelevant instead). Our own writes trigger this too,
        but then the state already matches and nothing happens."""
        entity = zone["control_entity"]
        if not entity or entity in self._control_listeners:
            return
        self._control_listeners[entity] = zone["name"]
        self.listen_state(self._on_control_entity_changed, entity)

    def _on_unit_disinfect(self, entity, attribute, old, new, kwargs):
        """The unit started its own scheduled disinfection. GridWarm's
        legionella cycle replaces it (on the heat pump, in a cheap window,
        an hour at 60 °C -- not hours of immersion), so switch it off,
        unless GridWarm's own cycle is the thing running."""
        if new != "on" or self.get_state(self.ent_gridwarm_mode) != "active":
            return
        name = self._control_listeners.get(entity)
        if name and self.get_state(self._thermal_pause_helper(name)) == "off":
            return
        lg = self.thermal_learning_state.get(name or "", {}).get("legionella", {})
        if lg.get("phase"):
            return
        self.call_service("switch/turn_off", target={"entity_id": entity})
        self._log_decision(f"GridWarm: {name or 'Hot water'} — unit disinfection cancelled",
                           "The heat pump started its own scheduled disinfection (immersion for hours); "
                           "GridWarm's weekly cycle covers legionella. Turn the schedule off on the wired "
                           "controller: DHW menu → Disinfect → Off.")
        self._notify("GridLock: heat pump's own disinfection cancelled",
                     "The unit started its scheduled disinfection, which runs the immersion for hours. "
                     "GridWarm's weekly legionella cycle already covers it, so it was switched off. "
                     "To stop it trying: wired controller → Domestic hot water → Disinfect → Off.")

    def _on_control_entity_changed(self, entity, attribute, old, new, kwargs):
        name = self._control_listeners.get(entity)
        state = self._thermal_control_state.get(name or "")
        if not state or state.get("last_commanded") is None or new not in ("on", "off"):
            return
        if core_thermal.command_matches_state(state["last_commanded"], new):
            return
        if self.get_state(self.ent_gridwarm_mode) != "active":
            return
        if self.get_state(self._thermal_pause_helper(name)) == "off":
            return
        wanted = state["last_commanded"]
        self.call_service(f"switch/turn_{'on' if wanted else 'off'}", target={"entity_id": entity})
        self._log_decision(f"GridWarm: {name} {'ON' if wanted else 'OFF'} re-asserted",
                           f"{entity} was switched {new} by something else (the unit's own timer, "
                           "or a hand) — put back to what the plan wants")

    def _thermal_stub_result(self, zone):
        """What a controlled zone publishes when it has no usable room
        reading (sensor unavailable, dead battery, wrong entity) -- it
        still has to appear on the dashboard with its control status,
        and _control_thermal_zone still has to run for it (on weather
        compensation alone, see there), rather than silently vanish
        along with whatever state its switch was last left in."""
        target = self._thermal_target_temp(zone)
        return {"name": zone["name"],
                "current_temp": None,
                "target_temp": round(target, 2) if target is not None else None,
                "external_temp": round(self._thermal_external_temp(zone), 2),
                "heating_on": self._thermal_heating_on(zone),
                "no_reading": True,
                "is_tank": zone["is_tank"],
                "target_editable": zone.get("source") == "dashboard" and not zone.get("is_tank"),
                "desired_heating_on": True,
                "flow": None,
                "dhw": None,
                "hp": self._hp_live(zone),
                "learned_emitter_w_at_dt50": round(zone["emitter_rated_w_at_dt50"], 0),
                "config_emitter_w_at_dt50": round(zone["config_emitter_rated_w_at_dt50"], 0),
                "learned_cop_eta": round(zone["cop_eta"], 3),
                "config_cop_eta": round(zone["config_cop_eta"], 3),
                "learned_thermal_mass": round(zone["params"].thermal_mass_wh_per_c, 0),
                "config_thermal_mass": round(zone["config_thermal_mass_wh_per_c"], 0),
                "cop": zone["params"].heating_cop,
                "predicted_kwh_today": 0.0, "predicted_kwh_today_baseline": 0.0,
                "predicted_cost_today": 0.0, "predicted_cost_today_baseline": 0.0,
                "usable_hot_water_litres": None, "showers_available": None,
                "learned_heat_loss_degrees": round(zone["params"].heat_loss_degrees, 4),
                "config_heat_loss_degrees": round(zone["config_heat_loss_degrees"], 4),
                "learned_heat_loss_watts": round(zone["params"].heat_loss_watts, 1),
                "config_heat_loss_watts": round(zone["config_heat_loss_watts"], 1),
                "thermal_learning_observations": self.thermal_learning_state.get(
                    zone["name"], {}).get("observation_count", 0),
                "forecast_data": []}

    def _control_thermal_zone(self, zone, now, result):
        """The one place anything in GridLock writes to a heating device
        -- off by default, only runs at all if control_entity is set for
        this zone (a hot water tank's force-heat switch, or the heat
        pump's own space-heating power switch). Gated by the global
        READ-ONLY/ACTIVE master switch and a per-zone pause helper
        (auto-created, same pattern as input_boolean.gridlock_enable) so
        it can be stopped instantly from the UI. Layered on top of the
        plan's own decision, all biased toward heating rather than
        withholding it:
        - core.thermal.decide_heating_command's safety floor / max-off cap
        - control_requires: preconditions on the device itself. While any
          is unmet nothing is written -- the device would ignore it (on
          the Midea unit this was built against the switch reverts within
          seconds, no fault, no log line) -- and the zone shows Blocked
          with the reason, so the fix is a known click, not an afternoon
          of history digging.
        - a read-back check: if the device reverts a command it's re-sent
          every tick and flagged Reverted, so an overridden switch can't
          masquerade as "heating on".
        A zone with no usable room reading (a stub result) runs on plain
        weather compensation from the loss model -- never "just on"."""
        entity = zone["control_entity"]
        if not entity:
            result["control"] = None
            return
        name = zone["name"]
        pause_helper = self._thermal_pause_helper(name)
        state = self._thermal_control_state.setdefault(
            name, {"off_since": None, "last_commanded": None, "rejected": False,
                   "rejected_notified": False, "blocked_key": None})
        # The global master switch (defaults read_only) always wins over
        # a zone's own per-zone pause helper -- both have to say "go"
        # for anything to actually be written.
        read_only = self.get_state(self.ent_gridwarm_mode) != "active"
        paused = read_only or self.get_state(pause_helper) == "off"
        requirements = zone["control_requires"]
        live = {r["entity"]: self.get_state(r["entity"]) for r in requirements}
        unmet = core_thermal.unmet_requirements(requirements, live.get)
        blocked_items = [{"entity": r["entity"], "state": r["state"], "actual": live.get(r["entity"])}
                         for r in requirements if core_thermal.unmet_requirements([r], live.get)]
        live_state = self.get_state(entity)
        # Always published, even while paused/before the first real
        # decision -- the dashboard needs somewhere to show control
        # status regardless of whether a write is about to happen.
        result["control"] = {"entity": entity, "pause_helper": pause_helper,
                              "paused": paused, "commanded": state["last_commanded"],
                              "blocked": unmet, "blocked_items": blocked_items,
                              "rejected": state["rejected"], "live_state": live_state,
                              "flow_entity": zone["flow_entity"],
                              "flow_setpoint": state.get("flow_setpoint"),
                              # A plain word -- False booleans don't survive the
                              # trip through HA's attribute store, so "off" and
                              # "never decided" looked identical on the dashboard.
                              "status": ("paused" if paused else "blocked" if unmet
                                         else "rejected" if state["rejected"]
                                         else "heating" if state["last_commanded"]
                                         else "off" if state["last_commanded"] is False
                                         else "pending")}
        # A hot water setpoint the plan wants (legionella cycle up, then
        # back). Raising it needs control; restoring it happens even when
        # paused -- leaving a 60 °C setpoint behind is never intended.
        sw = (result.get("dhw") or {}).get("setpoint_wanted")
        tgt_ent = zone.get("target_temp_entity")
        if sw is not None and tgt_ent:
            live_sp = self.get_float_state(tgt_ent, None)
            raising = live_sp is None or sw > live_sp + 0.4
            if (live_sp is None or abs(live_sp - sw) > 0.4) and not (paused and raising):
                self.call_service("number/set_value", target={"entity_id": tgt_ent}, value=float(sw))
                lg_on = ((result.get("dhw") or {}).get("legionella") or {}).get("phase") in ("heating", "holding")
                self._log_decision(f"GridWarm: {name} setpoint {sw:.0f}°C",
                                   ("Legionella cycle" if lg_on else "Hot water run") if raising
                                   else "Run over, setpoint restored")
        # Low and slow hot water: the unit's silent mode for the duration of
        # a run GridWarm started, and off again after -- only ever undoing
        # what it switched on itself.
        quiet = (zone.get("dhw") or {}).get("quiet_entity")
        if quiet:
            want_quiet = (not paused) and bool((result.get("dhw") or {}).get("committed"))
            live_q = self.get_state(quiet)
            if want_quiet and live_q == "off":
                self.call_service("switch/turn_on", target={"entity_id": quiet})
                state["quiet_on_by_us"] = True
            elif not want_quiet and state.get("quiet_on_by_us") and live_q == "on":
                self.call_service("switch/turn_off", target={"entity_id": quiet})
                state["quiet_on_by_us"] = False
        if paused:
            state["blocked_key"] = None
            return
        if unmet:
            key = tuple(unmet)
            if state["blocked_key"] != key:
                state["blocked_key"] = key
                self._log_decision(f"GridWarm: {name} BLOCKED",
                                   "Not commanding — the device would ignore it until this is fixed: "
                                   + "; ".join(unmet))
                self._notify(f"GridLock: GridWarm can't control {name}",
                             "A setting on the heat pump itself is overriding its heating switch, so "
                             f"GridWarm isn't commanding it: {'; '.join(unmet)}. Fix it from the GridWarm "
                             "tab (Blocked → Fix) or on the unit's own controller.")
            return
        state["blocked_key"] = None
        no_reading = result.get("no_reading", False)
        off_duration_hours = ((now - state["off_since"]).total_seconds() / 3600.0
                              if state["off_since"] else 0.0)
        flow = result.get("flow")
        flow_entity = zone["flow_entity"]
        setpoint = None
        flow_reason = None
        if no_reading:
            # No room reading to regulate against. Holding heating ON
            # "to be safe" is NOT safe -- it ran a real house flat out at
            # 45°C flow for fourteen hours before anyone noticed. Instead,
            # fall back to plain weather compensation computed here: the
            # heat the house would need at its target in this outdoor
            # temperature, from the learned loss model -- enough to stop
            # it going cold, switched off in mild weather, flow capped.
            # The fallback cap is deliberately low; a thermometer is the
            # real fix and the dashboard says so.
            params = zone["params"]
            target = result["target_temp"] if result.get("target_temp") is not None else 20.0
            need_w = max(0.0, core_flow.steady_state_loss_w(target, result["external_temp"], params))
            currently_on = (state["last_commanded"] if state["last_commanded"] is not None
                            else live_state == "on")
            min_w = params.heat_min_power or 1500.0
            command = need_w > min_w * 0.2 if currently_on else need_w >= min_w * 0.5
            if flow_entity:
                setpoint = min(zone["flow_fallback"], core_flow.flow_setpoint_for_power(
                    need_w, target, zone["emitter_rated_w_at_dt50"], self._water_split(zone),
                    zone["flow_min"], zone["flow_max"], 1.0))
            flow_reason = (f"no room reading — weather compensation only: ~{need_w / 1000.0:.1f} kW to hold "
                           f"{target:.1f}°C at {result['external_temp']:.1f}°C outside")
        elif flow_entity and flow:
            # Dynamic flow temperature: the plan's first slot says how much
            # heat the house needs; decide_flow_command turns that into
            # on/off with demand hysteresis and a rate-limited setpoint.
            currently_on = (state["last_commanded"] if state["last_commanded"] is not None
                            else live_state == "on")
            # Demand hysteresis against the same floor the plan uses.
            floor_w = min(zone["params"].heat_min_power or 1500.0,
                          (flow.get("low_flow_kw") or 1.5) * 1000.0)
            command, setpoint = core_flow.decide_flow_command(
                flow["required_w"], currently_on, floor_w,
                state.get("flow_setpoint"), flow["flow_setpoint_wanted"], zone["flow_max_step"])
            if flow.get("steady"):
                command = flow["steady"] == "run"
            # Same two safety overrides as on/off control, layered on top.
            forced = core_thermal.decide_heating_command(
                command, result["current_temp"], zone["control_safety_min_temp"],
                off_duration_hours, zone["control_max_off_hours"])
            if forced and not command:
                command = True
                setpoint = min(zone.get("flow_max_eff") or zone["flow_max"],
                               max(setpoint, flow["flow_setpoint_wanted"],
                                   (zone["flow_min"] + zone["flow_max"]) / 2.0))
            flow_reason = (f"plan needs {flow['required_kw']:.1f} kW at {result['current_temp']:.1f}°C "
                           f"in / {result['external_temp']:.1f}°C out — predicted COP {flow['predicted_cop']:.2f}")
        else:
            command = core_thermal.decide_heating_command(
                result["desired_heating_on"], result["current_temp"],
                zone["control_safety_min_temp"], off_duration_hours, zone["control_max_off_hours"])
            if zone.get("dhw"):
                command = self._tank_floor_run(zone, state, now, result, command)
        # Rota Watch pre-heat (core/rota.py): in the 60 to 90 min before a
        # known block, a small boost so the house goes into the block warm.
        # Within the zone's own limits: never above its flow_max (or a
        # warm-up's cap), adding at most the gentle-recovery cap. Two stops,
        # one not needing the room sensor: the room reaching the boost, and
        # the block starting (the window is time-bound). No room reading
        # means no boost. The hot water's half is a run booked in _plan_dhw.
        rota = self._rota_state(now)
        is_tank = bool(zone.get("dhw") or zone.get("is_tank") or zone.get("tank_litres"))
        preheating = False
        if is_tank:
            preheating = bool(command) and (result.get("dhw") or {}).get("rota_preheat") == "yes"
        elif rota["preheat"] and not no_reading and result.get("current_temp") is not None:
            base = result.get("target_temp")
            boost_to = (base if base is not None else 20.0) + getattr(self, "rota_preheat_boost_c", 0.5)
            if result["current_temp"] < boost_to:
                command = True
                preheating = True
                when = rota["start"].astimezone(self._local_tz()).strftime("%H:%M")
                # A steady run is already heating the house: lowering its
                # flow here would end it.
                if flow_entity and (flow or {}).get("steady") != "run":
                    fmax = zone.get("flow_max_eff") or zone["flow_max"]
                    gentle = float((zone.get("recovery") or {}).get("flow_cap") or fmax)
                    want = min(fmax, max(setpoint or zone["flow_min"], min(fmax, gentle)))
                    prev = state.get("flow_setpoint")
                    if prev is not None:
                        want = min(want, prev + zone["flow_max_step"])
                    setpoint = max(zone["flow_min"], min(fmax, want))
                    flow_reason = (f"Rota Watch pre-heat before the {when} block: warming the house to "
                                   f"{boost_to:.1f}°C at {setpoint:.0f}°C flow")
                else:
                    flow_reason = f"Rota Watch pre-heat before the {when} block: warming to {boost_to:.1f}°C"
        # Power cut, or a known rota block: the battery is all there is. Hot
        # water waits; space heating only runs if the house is getting
        # dangerously cold, then at the gentlest flow until it's back above
        # the stop temperature. A rota block always ends after
        # rota_block_hours (or when the grid comes back), whatever the
        # grid sensor says.
        try:
            off_grid = bool(self.grid_connection_off())
        except Exception:  # noqa: BLE001 — unknown grid state is treated as on-grid
            off_grid = False
        power_save = off_grid or rota["idle"]
        cut = "Power cut" if off_grid else "Rota block"
        if power_save:
            preheating = False
            if zone.get("dhw"):
                command = False
                flow_reason = f"{cut}: hot water suspended to save the battery"
            elif result.get("current_temp") is not None:
                t = result["current_temp"]
                em = state.get("emergency", False)
                if t <= zone["emergency_temp"] or (em and t < zone["emergency_stop_temp"]):
                    command, em = True, True
                    if flow_entity:
                        setpoint = zone["emergency_flow"]
                    flow_reason = (f"{cut}: house at {t:.1f}°C, emergency heat at "
                                   f"{zone['emergency_flow']:.0f}°C flow until {zone['emergency_stop_temp']:.0f}°C")
                else:
                    command, em = False, False
                    flow_reason = f"{cut}: heating held off to save the battery"
                state["emergency"] = em
        else:
            state["emergency"] = False
        # The unit holding its compressor off: zone on, flow well below
        # the point the unit starts at, compressor idle for 20 minutes --
        # its own room sensor says the room's warm, say. Only the pump is
        # running then, for nothing: stand down for an hour.
        held_off = False
        if flow_entity and not zone.get("dhw") and not power_save:
            hp = self._hp_live(zone)
            t1, t1s = hp.get("flow_temp"), hp.get("flow_setpoint_live")
            delta = (self.get_float_state(zone["start_delta_entity"], 5.0)
                     if zone.get("start_delta_entity") else 5.0)
            mode = str(self.get_state(zone["mode_entity"]) or "").lower() if zone.get("mode_entity") else ""
            refusing = (state["last_commanded"] and live_state == "on" and not (hp.get("compressor_hz") or 0) > 0
                        and "dhw" not in mode and t1 is not None and t1s is not None and t1 <= t1s - delta)
            if refusing:
                state["unit_idle_since"] = state.get("unit_idle_since") or now.isoformat()
            else:
                state["unit_idle_since"] = None
            try:
                idle_min = ((now - self._iso(state["unit_idle_since"])).total_seconds() / 60.0
                            if state.get("unit_idle_since") else 0.0)
            except (ValueError, TypeError):
                idle_min = 0.0
            if idle_min >= 20.0:
                state["held_off_until"] = (now + timedelta(hours=1)).isoformat()
                state["unit_idle_since"] = None
                self._log_decision(f"GridWarm: {name} stood down",
                                   "The unit kept its compressor off for 20 min with the flow well below "
                                   "its start point — it's holding off on its own (its room sensor Ta). "
                                   "Pump off; retrying in an hour")
            try:
                held_off = bool(state.get("held_off_until")) and now < self._iso(state["held_off_until"])
            except (ValueError, TypeError):
                held_off = False
            floor_hit = (result.get("current_temp") is not None
                         and result["current_temp"] <= zone["control_safety_min_temp"])
            if held_off and not floor_hit:
                command = False
                result["control"]["held_off"] = "unit"
        # Anti short-cycling: hold the last command for its minimum time,
        # unless the safety floor is hit or the grid is down.
        if not power_save and not no_reading and not held_off and state["last_commanded"] is not None \
                and command != state["last_commanded"]:
            try:
                since_min = (now - self._iso(state["switched_at"])).total_seconds() / 60.0
            except (ValueError, TypeError, KeyError):
                since_min = 1e9
            floor_hit = (result.get("current_temp") is not None
                         and result["current_temp"] <= zone["control_safety_min_temp"])
            if not floor_hit:
                if state["last_commanded"] and since_min < zone["min_on_minutes"]:
                    command = True
                    setpoint = state.get("flow_setpoint") if flow_entity else setpoint
                elif not state["last_commanded"] and since_min < zone["min_off_minutes"]:
                    command = False
        result["control"]["off_grid"] = "yes" if off_grid else "no"
        result["control"]["rota"] = rota["phase"] if rota["reason"] else "off"
        if not hasattr(self, "_rota_preheating"):
            self._rota_preheating = {}
        self._rota_preheating[name] = bool(preheating and command)
        state["off_since"] = None if command else (state["off_since"] or now)
        result["control"]["commanded"] = command
        result["control"]["status"] = "heating" if command else "off"
        # Flow setpoint first, then the on/off switch -- so the unit starts
        # at the temperature the plan wants, not at whatever was left.
        if flow_entity and setpoint is not None and command:
            setpoint = float(round(setpoint))
            if state.get("flow_setpoint") != setpoint:
                self.call_service("number/set_value", target={"entity_id": flow_entity}, value=setpoint)
                state["flow_setpoint"] = setpoint
                self._log_decision(f"GridWarm: {name} flow {setpoint:.0f}°C", flow_reason or "flow setpoint")
        result["control"]["flow_entity"] = flow_entity
        result["control"]["flow_setpoint"] = state.get("flow_setpoint")
        service = f"switch/turn_{'on' if command else 'off'}"
        if command == state["last_commanded"]:
            if core_thermal.command_matches_state(command, live_state):
                state["rejected"] = False
                result["control"]["rejected"] = False
                return
            # Sent last tick (or earlier), and the device now reads the
            # opposite -- it reverted us. Re-send, flag it, say so once.
            state["rejected"] = True
            result["control"]["rejected"] = True
            self.call_service(service, target={"entity_id": entity})
            self._log_decision(f"GridWarm: {name} {'ON' if command else 'OFF'} re-sent",
                               "The device reverted the last command — something on the unit itself is "
                               "overriding its switch (check its room-thermostat / weather-compensation "
                               "settings, see DOCS.md)")
            if not state["rejected_notified"]:
                state["rejected_notified"] = True
                self._notify(f"GridLock: {name} heating command reverted by the device",
                             f"GridWarm switched {entity} {'on' if command else 'off'} but the unit set it "
                             "back. It's being re-sent each tick. A setting on the unit is overriding its "
                             "switch — add it to this zone's requirements on the GridWarm tab once found, "
                             "so it's checked up front next time.")
            return
        state["last_commanded"] = command
        state["switched_at"] = now.isoformat()
        state["rejected"] = False
        state["rejected_notified"] = False
        result["control"]["rejected"] = False
        # target={"entity_id": ...}, not the plain entity_id= kwarg --
        # matches the one other place in this codebase that actually
        # commands hardware (core/inverter.py's SigenergyAdapter).
        self.call_service(service, target={"entity_id": entity})
        # decide_heating_command only ever forces ON, never OFF -- so "off"
        # can only mean the plan itself wanted off, no override needed.
        if power_save:
            reason = flow_reason or cut
        elif preheating:
            reason = flow_reason or "Rota Watch pre-heat"
        elif no_reading:
            reason = (flow_reason or "No usable room temperature reading") + (
                " — heating on" if command else " — not enough demand, heating off")
        elif not command:
            reason = "GridWarm plan — heating off"
        elif result["current_temp"] <= zone["control_safety_min_temp"]:
            reason = "Safety floor reached — heating forced on regardless of plan"
        elif zone["control_max_off_hours"] > 0 and off_duration_hours >= zone["control_max_off_hours"]:
            reason = ("Held off long enough to hit the safety cap — heating on to give the "
                      "heat pump's own cycles a chance to run")
        else:
            reason = "GridWarm plan — heating on"
        self._log_decision(f"GridWarm: {name} {'ON' if command else 'OFF'}", reason)

    def _tank_floor_run(self, zone, state, now, result, command):
        """A cold tank forced on by the safety floor gets a proper run: until
        it's TANK_FLOOR_RISE_C above the floor and at least TANK_FLOOR_USABLE_C, or TANK_FLOOR_MAX_MIN is up
        (the stop that doesn't depend on the tank sensor). Without this it
        was switched off again as soon as the sensor read 1 °C above the
        floor, minutes after the compressor had started.
        -> the command"""
        temp, floor = result.get("current_temp"), zone["control_safety_min_temp"]
        if temp is None:
            state["floor_run"] = None
            return command
        started = state.get("floor_run")
        if started is None:
            if command and temp <= floor and not result["desired_heating_on"]:
                state["floor_run"] = now.isoformat()
                return True
            return command
        try:
            minutes = (now - self._iso(started)).total_seconds() / 60.0
        except (ValueError, TypeError):
            minutes = TANK_FLOOR_MAX_MIN
        if temp >= max(floor + TANK_FLOOR_RISE_C, TANK_FLOOR_USABLE_C) or minutes >= TANK_FLOOR_MAX_MIN:
            state["floor_run"] = None
            return command
        return True

    def _publish_thermal_forecast(self, now):
        ui_zones, ui_settings = self._ui_space_heating_zone()
        # A yaml zone reading the same sensor as a dashboard zone is the
        # same thing configured twice -- the dashboard one wins, so the
        # old apps.yaml tank entry doesn't show up as a second row.
        ui_sensors = {z["internal_temp_entity"] for z in ui_zones}
        zones = ([z for z in self.thermal_zones if z["internal_temp_entity"] not in ui_sensors]
                 + ui_zones)
        if not zones:
            # Still publish the settings so the dashboard's space heating
            # form has something to show (a hidden zone can be un-hidden).
            self.set_state("sensor.gridlock_gridwarm", state="unknown",
                           attributes={"friendly_name": "GridLock GridWarm",
                                       "icon": "mdi:heat-pump",
                                       "zones": [],
                                       "control_mode": self.get_state(self.ent_gridwarm_mode) or "read_only",
                                       "space_heating_settings": ui_settings,
                                       "hot_water_settings": ui_settings["hot_water"]})
            return
        # Hot water first: the unit heats the tank OR the house, tank first,
        # so the house is planned around whatever run the tank has booked.
        zones = sorted(zones, key=lambda z: 0 if z.get("dhw") else 1)
        self._dhw_busy = []
        slots = self.build_slots(now)
        rate_curve = self._thermal_rate_curve(slots)
        self._thermal_pv_kw = self._thermal_pv_curve(slots)
        pricing_mode = ui_settings.get("heat_pricing", "battery")
        heat_rate_curve = self._heating_rate_curve(slots, pricing_mode)
        zones_out = []
        pairs = []
        for zone in zones:
            try:
                result = self._run_thermal_forecast(zone, now, rate_curve, heat_rate_curve, pricing_mode)
            except Exception as exc:  # noqa: BLE001 — one bad zone shouldn't drop the rest
                self.log(f"Thermal forecast for zone '{zone['name']}' failed: {exc!r}",
                         level="WARNING")
                result = None
            if result is None and zone["control_entity"]:
                # A controlled zone must never just disappear -- its
                # switch is still out there in whatever state it was
                # last left; see _thermal_stub_result.
                result = self._thermal_stub_result(zone)
            if result:
                d = result.get("dhw") or {}
                if d.get("status") in ("running", "waiting") and d.get("window_start") and d.get("window_end"):
                    try:
                        self._dhw_busy.append((self._iso(d["window_start"]), self._iso(d["window_end"])))
                    except (ValueError, TypeError):
                        pass
                zones_out.append(result)
                pairs.append((zone, result))
                try:
                    self._control_thermal_zone(zone, now, result)
                except Exception as exc:  # noqa: BLE001 — never let a control write crash the tick
                    self.log(f"Thermal control for zone '{zone['name']}' failed: {exc!r}",
                             level="ERROR")
        if not zones_out:
            return
        self._publish_heatpump_load(zones, zones_out, now)
        total_cost = sum(z["predicted_cost_today"] for z in zones_out)
        baseline_cost = sum(z["predicted_cost_today_baseline"] for z in zones_out)
        saving = baseline_cost - total_cost
        plan_summary = (
            f"Anticipating temperature swings ahead — easing off before forecast warm-ups, "
            f"adding a little heat ahead of cold snaps — predicted £{total_cost:.2f} today "
            f"across {len(zones_out)} zone{'s' if len(zones_out) != 1 else ''} vs £{baseline_cost:.2f} "
            f"reacting only to the current temperature "
            f"({'saving' if saving >= 0 else 'costing'} £{abs(saving):.2f}).")
        with_reading = [z for z in zones_out if z["current_temp"] is not None]
        try:
            draws = self._hw_draws_tick(now, pairs)
        except Exception as exc:  # noqa: BLE001 - never let this stop the heating tick
            self.log(f"GridWarm: hot water draw count failed: {exc!r}", level="WARNING")
            draws = None
        self.set_state("sensor.gridlock_gridwarm",
                       state=f"{with_reading[0]['current_temp']:.1f}" if with_reading else "unknown",
                       attributes={"friendly_name": "GridLock GridWarm",
                                   "unit_of_measurement": "°C",
                                   "icon": "mdi:heat-pump",
                                   "plan_summary": plan_summary,
                                   "predicted_cost_today_total": round(total_cost, 2),
                                   "predicted_cost_today_baseline_total": round(baseline_cost, 2),
                                   "control_mode": self.get_state(self.ent_gridwarm_mode) or "read_only",
                                   "space_heating_settings": ui_settings,
                                   "hot_water_settings": ui_settings["hot_water"],
                                   "hot_water_draws": draws,
                                   "zones": zones_out})

    def _load_hw_draws(self):
        """Saved draws; the first time, the ones counted while trials existed
        (tuning_state.json, 3.87-3.88)."""
        saved = self._load_json("hot_water_draws.json", None)
        if saved is None:
            saved = (self._load_json("tuning_state.json", {}) or {}).get("draws")
        return saved if isinstance(saved, dict) else None

    def _hw_draws_tick(self, now, pairs):
        """Count hot water draws from the tank zone's reading, once per
        GridWarm tick (core/hot_water_draws.py). Returns the dashboard summary."""
        if not hasattr(self, "_hw_draws"):
            self._hw_draws = self._load_hw_draws()
        for zone, result in pairs:
            if zone.get("is_tank"):
                mode = self.get_state(zone["mode_entity"]) if zone.get("mode_entity") else None
                before = self._hw_draws
                self._hw_draws = core_draws.update_draws(
                    self._hw_draws, now.timestamp(), result.get("current_temp"),
                    str(mode or "").upper() == "DHW")
                if (before or {}).get("events") != self._hw_draws["events"] or \
                        (before or {}).get("count") != self._hw_draws["count"]:
                    self._save_json("hot_water_draws.json", self._hw_draws)
                return core_draws.draws_summary(self._hw_draws, now.timestamp())
        return None

    def _heatpump_slot_kwh(self, slot_start):
        """GridWarm's planned heat pump electricity for one plan slot --
        the figure the load forecast is already carrying (planned where
        there is a plan, else that circuit's learned profile)."""
        try:
            planned = self.load_provider.planned_circuit_kwh.get(HEATPUMP_POWER_ENTITY) or {}
            v = planned.get(self.load_provider.slot_key(slot_start))
            if v is not None:
                return float(v)
            if HEATPUMP_POWER_ENTITY in (self.load_provider.circuit_power_entities or []):
                slot_idx = str(slot_start.hour * 2 + (1 if slot_start.minute >= 30 else 0))
                return float(self.load_provider.circuit_profiles.get(HEATPUMP_POWER_ENTITY, {}).get(slot_idx, 0.0))
        except Exception:  # noqa: BLE001 — a display figure, never worth failing the plan over
            pass
        return 0.0

    def _publish_heatpump_load(self, zones, zones_out, now):
        """Tell the battery plan what the heat pump will draw (see
        HEATPUMP_POWER_ENTITY): the space heating plan's electricity per
        slot plus the hot water run's, keyed by slot; and the live
        estimate as a power sensor for the load learning to subtract."""
        planned = {}
        live_w = 0.0
        by_name = {z["name"]: z for z in zones}
        for r in zones_out:
            zone = by_name.get(r["name"])
            if zone is None:
                continue
            flow = r.get("flow")
            # The battery plan errs towards having enough: the COP model's
            # figure, or the week's measured COP (the unit's own counters)
            # if that's lower.
            week_cop = (r.get("cop_breakdown") or {}).get("week")
            full = (getattr(self, "_flow_plan_full", {}) or {}).get(r["name"]) if flow else None
            rows = full if full else [(p["x"], p["heat_kwh"], p["cop"]) for p in (flow or {}).get("plan") or []]
            for x, heat_kwh, slot_cop in rows:
                try:
                    key = self.load_provider.slot_key(self._iso(x))
                except (ValueError, TypeError):
                    continue
                cop = min(slot_cop, week_cop) if week_cop else slot_cop
                planned[key] = planned.get(key, 0.0) + heat_kwh / max(cop, 0.5)
            dhw = r.get("dhw")
            if dhw and dhw.get("window_start") and dhw.get("window_end"):
                try:
                    start, end = self._iso(dhw["window_start"]), self._iso(dhw["window_end"])
                except (ValueError, TypeError):
                    start = end = None
                if start and end and end > start:
                    tank = r.get("current_temp")
                    setpoint = dhw.get("setpoint") or 53.0
                    hyst = dhw.get("start_hysteresis") or 2.0
                    # Sized to what the run actually heats to: the nightly
                    # fill (or tonight's target), or the legionella
                    # temperature on a cycle night -- not the unit's own
                    # setpoint, which the run raises for its duration.
                    # window_cop already prices the immersion's share above
                    # the heat pump's limit at COP 1.
                    lg = dhw.get("legionella") or {}
                    if lg.get("due") or lg.get("phase") not in (None, "idle"):
                        heat_to = lg.get("temp") or 60.0
                    else:
                        heat_to = max(setpoint, dhw.get("daily_target") or setpoint)
                    from_temp = tank if tank is not None else heat_to - hyst
                    heat_kwh = max(0.0, heat_to - from_temp) * zone["params"].thermal_mass_wh_per_c / 1000.0
                    if dhw.get("committed") or (dhw.get("needed") and dhw.get("status") in ("waiting", "running")):
                        elec = heat_kwh / max(dhw.get("window_cop") or zone["params"].heating_cop, 0.5)
                        n_slots = max(1, int((end - start).total_seconds() // 1800))
                        for i in range(n_slots):
                            key = self.load_provider.slot_key(start + timedelta(minutes=SLOT_MIN * i))
                            planned[key] = planned.get(key, 0.0) + elec / n_slots
            hp = r.get("hp") or {}
            if r.get("heating_on") and hp.get("thermal_kw"):
                flow_t = hp.get("flow_temp") if hp.get("flow_temp") is not None else 45.0
                ext = r.get("external_temp") if r.get("external_temp") is not None else 10.0
                cop = core_flow.cop_estimate(flow_t, ext, zone.get("cop_eta", 0.45))
                live_w += hp["thermal_kw"] * 1000.0 / max(cop, 0.5)
        # Measured beats estimated: the outdoor unit's V x A plus the indoor
        # pump, whenever the unit is actually drawing -- covers space heating,
        # hot water and defrost alike. The estimate above stands in only if
        # those sensors aren't configured.
        for zone in zones:
            if zone.get("outdoor_voltage_entity") and zone.get("outdoor_current_entity"):
                v = self.get_float_state(zone["outdoor_voltage_entity"], None)
                a = self.get_float_state(zone["outdoor_current_entity"], None)
                hz = (self.get_float_state(zone["compressor_entity"], 0.0) or 0.0) if zone.get("compressor_entity") else 0.0
                if v is not None and a is not None:
                    measured = core_flow.measured_electric_w(v, a, zone.get("pump_power_w", 70.0)) \
                        if (a > 0 or hz > 5) else 0.0
                    # ...unless it's physically impossible against the heat
                    # being made: a whole-amp current sensor read 1 A at
                    # 5.9 kW of heat. Then the estimate from heat output and
                    # the COP model stands -- an under-read here left heat
                    # pump use in the learned house load.
                    thermal_w = (self.get_float_state(zone["thermal_power_entity"], 0.0) or 0.0) * 1000.0 \
                        if zone.get("thermal_power_entity") else 0.0
                    flow_t = self.get_float_state(zone["flow_temp_entity"], None) if zone.get("flow_temp_entity") else None
                    ext = self.get_float_state(zone["external_temp_entity"], None) if zone.get("external_temp_entity") else None
                    impossible = False
                    if measured > 0 and thermal_w > 300 and flow_t is not None and ext is not None:
                        cop = thermal_w / measured
                        eta = core_flow.implied_eta(cop, flow_t, ext)
                        impossible = cop >= core_flow.COP_PARASITIC or (eta is not None and eta > 0.8)
                    if not (impossible and live_w > 0):
                        live_w = measured
                break
        self.load_provider.planned_circuit_kwh[HEATPUMP_POWER_ENTITY] = planned
        self.set_state(HEATPUMP_POWER_ENTITY, state=f"{live_w:.0f}",
                       attributes={"friendly_name": "GridLock heat pump power (estimated)",
                                   "unit_of_measurement": "W", "device_class": "power",
                                   "state_class": "measurement", "icon": "mdi:heat-pump",
                                   "planned_kwh_next_24h": round(sum(
                                       v for k, v in planned.items()
                                       if 0 <= k - self.load_provider.slot_key(now) < 48), 2)})

    def _refresh_diagnostic_entities(self):
        """Re-resolve the watched entity list from the static "entities:"
        config plus a live substring scan for "entity_prefix:" — run at
        startup and again on every diagnostics poll so an entity that
        appears on the device later (a firmware update exposing a new
        sensor, say) gets picked up without an add-on restart. AppDaemon
        has no access to HA's device/entity registry (only entity_ids
        and their live state), so "everything for this device" has to be
        done as an entity_id substring match rather than a real registry
        lookup — the assumption is the same naming convention this
        controller already uses throughout ("loft_heatpump_controller_*"
        etc.), not a guess specific to any one device."""
        entities = list(self.gridwarm_diagnostic_static_entities)
        if self.gridwarm_diagnostic_prefix:
            matched = self.registry.find_all(contains=self.gridwarm_diagnostic_prefix)
            entities = list(dict.fromkeys(entities + matched))
        self.gridwarm_diagnostic_entities = entities

    def _on_heatpump_service_call(self, event_name, data, kwargs):
        """Fires on EVERY service call anywhere in HA — filtered down to
        just the watched heat pump entities. Deliberately a live event
        listener rather than reconstructing this after the fact from
        history: the history API only has the resulting state, not which
        service/domain/value actually caused it, which is exactly the
        detail that distinguishes "something external commanded this"
        from "the device reported its own state" (confirmed against a
        real mystery write this session — a number.set_value call on an
        entity GridLock has never touched)."""
        entity_ids = (data.get("service_data") or {}).get("entity_id")
        if entity_ids is None:
            entity_ids = (data.get("target") or {}).get("entity_id")
        if isinstance(entity_ids, str):
            entity_ids = [entity_ids]
        watched = [e for e in (entity_ids or []) if e in self.gridwarm_diagnostic_entities]
        # GridWarm's own writes (a zone's on/off switch, its flow
        # setpoint) go through this same event bus and used to be
        # reported as "external" -- a notification for every command
        # GridLock itself sent. Anything GridWarm controls is excluded;
        # a genuinely external flip of those is caught by the read-back
        # check and the live listener instead, and logged there.
        own = set()
        for zone in list(self.thermal_zones) + list((self._ui_zone_cache[1] or []) if self._ui_zone_cache else []):
            own.update(e for e in (zone.get("control_entity"), zone.get("flow_entity")) if e)
        watched = [e for e in watched if e not in own]
        if not watched:
            return
        now = self.get_now()
        service_data = data.get("service_data") or {}
        value = service_data.get("value")
        if value is None:
            value = service_data.get("option")
        for eid in watched:
            self.heatpump_events.append({
                "ts": now.isoformat(), "entity_id": eid,
                "domain": data.get("domain"), "service": data.get("service"),
                "value": value})
        self.heatpump_events = self.heatpump_events[-100:]
        self._save_json("heatpump_events.json", self.heatpump_events)
        # Logged on the GridWarm tab regardless; a push/persistent
        # notification only if asked for (off by default -- it got noisy).
        settings = self._ui_zone_cache[2] if self._ui_zone_cache else None
        if settings and settings.get("notify_external_commands"):
            self._notify(
                "GridLock: external command on a watched heat pump entity",
                f"{', '.join(watched)} — {data.get('domain')}.{data.get('service')}"
                f"{f' (value: {value})' if value is not None else ''}. "
                "Not from GridLock.")

    def poll_heatpump_diagnostics(self, kwargs):
        self._refresh_diagnostic_entities()
        entities = self.gridwarm_diagnostic_entities
        if not entities:
            return
        live_status = {}
        for eid in entities:
            full = self.get_state(eid, attribute="all") or {}
            attrs = full.get("attributes") or {}
            live_status[eid] = {"name": attrs.get("friendly_name", eid),
                                 "state": full.get("state"),
                                 "unit": attrs.get("unit_of_measurement")}
        # One batched history call for every watched entity, not one
        # request per entity -- get_history() accepts a list and fetches
        # them all in a single /api/history/period round trip. With
        # entity_prefix matching everything on a device (a raw controller
        # dump can easily be 100+ entities), doing this one-at-a-time was
        # slow enough, run synchronously on this app's single worker
        # thread, to back up the real planning tick() behind it.
        sessions = {}
        try:
            hist = self.get_history(entity_id=entities, days=1, no_attributes=True) or []
        except Exception as exc:  # noqa: BLE001 — best-effort, a bad fetch shouldn't crash the poll
            self.log(f"Heat pump diagnostics history fetch failed: {exc!r}", level="WARNING")
            hist = []
        changes_by_entity = {}
        for entity_hist in hist:
            for s in (entity_hist or []):
                eid = s.get("entity_id")
                ts = s.get("last_changed")
                if not eid or ts is None:
                    continue
                # get_history() returns last_changed as a real datetime,
                # not a string -- convert before this ends up in a JSON
                # sensor attribute.
                ts = ts.isoformat() if hasattr(ts, "isoformat") else ts
                changes_by_entity.setdefault(eid, []).append({"ts": ts, "state": s.get("state")})
        temperature_series = {}
        for eid, changes in changes_by_entity.items():
            unit = (live_status.get(eid) or {}).get("unit")
            # A temperature reading becomes a real-valued curve (to chart
            # alongside what the heat pump was actually doing); a
            # discrete/binary entity becomes on/off-style sessions; a
            # numeric-but-not-temperature sensor (voltage, frequency,
            # wifi signal, an ever-changing counter) is neither -- a
            # session log of every distinct reading is just noise, and
            # it isn't a temperature worth charting either, so it's
            # dropped (its current value still shows in Live status).
            segs, series = core_diagnostics.classify_entity_history(changes, unit)
            # Only entities that actually changed state in the window are
            # worth a timeline row -- most of a raw Modbus register dump
            # (capability flags, reserved bits) never changes at all, and
            # a one-session "always been this since forever" row would
            # just be noise next to the ones that genuinely did something.
            if len(segs) > 1:
                sessions[eid] = segs
            if series:
                temperature_series[eid] = series[-200:]
        # Before trimming: a short-cycling unit has more sessions than are kept.
        self._check_cycling(sessions, self.get_now())
        sessions = {eid: segs[-20:] for eid, segs in sessions.items()}
        # The bulk (sessions alone ran to ~420 KB) goes to a state file the
        # web UI reads directly: as sensor attributes it was pushed to every
        # HA frontend on each update and was over the recorder's 16 KB limit.
        self._save_json("heatpump_diagnostics.json", {
            "live_status": live_status,
            "sessions": sessions,
            "temperature_series": temperature_series,
            "watched_entities": entities,
            "cycling": self._cycling,
            "external_events": self.heatpump_events[-20:]})
        self.set_state("sensor.gridlock_heatpump_diagnostics",
                       state=str(len(self.heatpump_events)),
                       attributes={"friendly_name": "GridLock Heat Pump Diagnostics",
                                   "icon": "mdi:heat-pump-outline",
                                   "watched_count": len(entities),
                                   "changing_count": len(sessions),
                                   "external_events": self.heatpump_events[-20:]},
                       # set_state merges by default, which kept the old bulky keys
                       replace=True)

    def _load_circuit_state(self):
        state = self._load_json("circuit_state.json", {})
        self.circuit_day = state.get("day")
        self.circuit_today_kwh = state.get("today_kwh", {})

    def _save_circuit_state(self):
        self._save_json("circuit_state.json",
                         {"day": self.circuit_day, "today_kwh": self.circuit_today_kwh})

    def publish_circuits(self, labeled_entities, now):
        """Live power breakdown for the dashboard — the EV charger (already
        discovered), any Shelly relay's own power sensor (naming
        convention alone, core/registry.py's find_shelly_power_entities —
        works with zero setup, but only for Shelly specifically), and
        anything the user tagged with the "GridLock Power" label in HA
        (see ha_support.yaml's template sensor for why a label rather
        than an apps.yaml list: registry access isn't something
        AppDaemon itself can do, so HA's own Jinja engine does the lookup
        and exposes it as a normal entity attribute instead — this one
        works for any brand, not just Shelly). Renaming what a circuit
        represents needs nothing here — it's just that entity's own
        friendly_name, already editable from Settings > Devices &
        services > Entities."""
        ids = list(dict.fromkeys(
            ([self.ent_ev_power] if self.ent_ev_power else [])
            + (self._attr_list("sensor.gridlock_shelly_power", "entity_ids")
               or self.registry.find_shelly_power_entities())
            + labeled_entities))

        today_iso = now.date().isoformat()
        if self.circuit_day is None:
            self.circuit_day = today_iso
        elif today_iso != self.circuit_day:
            # Roll yesterday's accumulated totals into history and start
            # today fresh — same day-rollover shape as _roll_savings_day,
            # kept in its own file/dict rather than folded into that one
            # since circuits are a dynamic, variable-length set keyed by
            # entity_id, not a handful of fixed named figures.
            self.circuit_history[self.circuit_day] = {
                eid: round(kwh, 3) for eid, kwh in self.circuit_today_kwh.items()}
            self.circuit_history = dict(list(self.circuit_history.items())[-60:])
            self._save_json("circuit_history.json", self.circuit_history)
            self.circuit_day = today_iso
            self.circuit_today_kwh = {}

        circuits = []
        for eid in ids:
            if not self.entity_exists(eid):
                continue
            state = self.get_state(eid, attribute="all") or {}
            attrs = state.get("attributes", {}) or {}
            try:
                power_w = float(state.get("state"))
            except (TypeError, ValueError):
                power_w = None
            if power_w is not None:
                # Self-tracked rather than read off the Shelly's own
                # paired "*_energy" sensor: that sensor is typically a
                # total_increasing lifetime/since-reset counter (meant
                # for HA's own Energy dashboard + a utility_meter helper
                # to slice it into days), not already scoped to "today"
                # the way this figure is labelled — reading it directly
                # would have quietly shown the wrong number. Accumulating
                # this tick's own ~5-minute slice is the same technique
                # _update_savings already uses for its shadow simulation.
                self.circuit_today_kwh[eid] = (
                    self.circuit_today_kwh.get(eid, 0.0) + power_w / 1000.0 * (5 / 60))
            circuits.append({
                "entity_id": eid,
                "name": attrs.get("friendly_name", eid),
                "power_w": power_w,
                "energy_kwh": round(self.circuit_today_kwh.get(eid, 0.0), 3),
            })
        self._save_circuit_state()

        history = [{"date": d, "values": v} for d, v in sorted(self.circuit_history.items())]
        self.set_state("sensor.gridlock_circuits",
                       state=str(len(circuits)),
                       attributes={"friendly_name": "GridLock Power Circuits",
                                   "icon": "mdi:flash",
                                   "circuits": circuits,
                                   "history": history})

    def _publish_load_management(self, site_import_kw, load_mgmt_state, safe_charge_kw):
        # state must be a string — HA's API rejects a raw float/int with a
        # 400 Bad Request (confirmed against a real install: every other
        # set_state() call in this file already wraps its numeric value in
        # an f-string, e.g. publish_solar_forecast's state=f"{today_kwh:.2f}",
        # this one just missed it). Also renamed the "state" attribute key
        # to "load_state" — a HA entity's real top-level state and an
        # attribute confusingly also called "state" is exactly the kind of
        # thing that's easy to misread in Developer Tools > States.
        site_import_a = site_import_kw * 1000.0 / self.mains_voltage
        self.set_state("sensor.gridlock_load_management",
                       state=f"{site_import_a:.1f}",
                       attributes={"friendly_name": "GridLock Load Management",
                                   "unit_of_measurement": "A",
                                   "icon": "mdi:fuse",
                                   "main_fuse_amps": self.main_fuse_amps,
                                   "warn_amps": round(self.load_mgmt_warn_kw * 1000.0 / self.mains_voltage, 1),
                                   "critical_amps": round(self.load_mgmt_critical_kw * 1000.0 / self.mains_voltage, 1),
                                   "safe_charge_kw": round(safe_charge_kw, 2),
                                   "max_charge_kw": self.charge_kw,
                                   "mains_voltage": self.mains_voltage,
                                   "load_state": load_mgmt_state or "normal"})

    def publish_grid_connection_status(self):
        if not self.ent_grid_connection_status:
            return
        off = self.grid_connection_off()
        self.set_state("sensor.gridlock_grid_connection",
                       state="Off Grid" if off else "On Grid",
                       attributes={"friendly_name": "GridLock Grid Connection",
                                   "icon": ("mdi:transmission-tower-off" if off
                                            else "mdi:transmission-tower"),
                                   "raw_state": off or "connected"})

    def _battery_hours(self, soc_pct, now):
        """Hours the battery would run the house at its forecast normal
        use, from now -- None if the forecast is empty."""
        usable = max(0.0, soc_pct - self.floor_soc) / 100.0 * self.cfg.battery_kwh
        kwh = 0.0
        for i in range(96):
            slot = self.load_provider.load_kwh(now + timedelta(minutes=30 * i)) or 0.0
            if kwh + slot >= usable:
                return (i + (usable - kwh) / slot) / 2.0 if slot > 0 else i / 2.0
            kwh += slot
        return 48.0 if kwh > 0 else None

    def _battery_hours_text(self, soc_pct, now):
        hrs = self._battery_hours(soc_pct, now)
        usable = max(0.0, soc_pct - self.floor_soc) / 100.0 * self.cfg.battery_kwh
        if hrs is None:
            return f"{usable:.0f} kWh in the battery"
        return (f"{usable:.0f} kWh in the battery — about {hrs:.0f} h of normal use"
                + ("+" if hrs >= 48 else ""))

    def publish_storm_status(self):
        """Surfaces the SAME reserve-sufficiency numbers storm_decision()
        itself weighs (see _tick_inner) -- without this, "why is it
        still charging at 90%?" has no answer short of reading the code:
        Storm Watch charges toward storm_target_soc regardless of
        current SoC UNLESS the estimated reserve already covers the
        estimated outage, and that comparison isn't visible anywhere
        else. Recomputed independently here (cheap, pure) rather than
        threaded through from _tick_inner's own call, so this stays
        correct regardless of when/how often it's called."""
        reason = self.storm_active()
        outage_hours = expected_load_kwh = usable_kwh = reserve_sufficient = None
        if reason:
            now = self.get_now()
            outage_hours = self._estimated_outage_hours(now)
            expected_load_kwh = self._expected_load_kwh(now, outage_hours)
            soc0 = self.get_float_state(self.ent_soc, 0.0)
            usable_kwh = max(0.0, soc0 - self.floor_soc) / 100.0 * self.battery_kwh
            reserve_sufficient = usable_kwh >= expected_load_kwh
        self.set_state("sensor.gridlock_storm_status",
                       state="Active" if reason else "Clear",
                       attributes={"friendly_name": "GridLock Storm Watch",
                                   "icon": ("mdi:weather-lightning" if reason
                                            else "mdi:weather-partly-cloudy"),
                                   "reason": reason or "No active alerts",
                                   "estimated_outage_hours": round(outage_hours, 1)
                                                              if outage_hours is not None else None,
                                   "expected_load_kwh": round(expected_load_kwh, 2)
                                                        if expected_load_kwh is not None else None,
                                   "usable_reserve_kwh": round(usable_kwh, 2)
                                                          if usable_kwh is not None else None,
                                   "reserve_sufficient": reserve_sufficient,
                                   "battery_hours": (round(self._battery_hours(
                                       self.get_float_state(self.ent_soc, 0.0), self.get_now()) or 0.0, 1)),
                                   "minimum_reserve_hours": self.storm_fallback_hours})

    def update_daily_financials(self):
        now = self.get_now()
        self._update_energy_cost_tracking(now)
        self._update_warranty_tracking(now)
        try:
            self._record_meter_day()
            self._publish_bill(now)
        except Exception as exc:  # noqa: BLE001 - a bill view must never stop the tick
            self.log(f"Bills: {exc!r}", level="WARNING")
        imp = self.get_float_state(self.ent_daily_import_cost, self.tracked_import_cost_today)
        exp = self.get_float_state(self.ent_daily_export_value, self.tracked_export_value_today)
        stand = self.get_float_state(self.ent_daily_standing_charge)
        net = round(imp + stand - exp, 2)
        self._last_actual_energy_cost = imp - exp
        self.set_state("sensor.gridlock_calculated_net_cost_today",
                       state=f"{net:.2f}",
                       attributes={"friendly_name": "GridLock Net Cost Today",
                                   "unit_of_measurement": "£",
                                   "icon": "mdi:currency-gbp",
                                   "import_cost_today": imp,
                                   "export_credit_today": exp,
                                   "standing_charge_today": stand,
                                   "import_cost_calculated_today": round(self.tracked_import_cost_today, 2),
                                   "export_value_calculated_today": round(self.tracked_export_value_today, 2)})

        planned_kwh, completed_kwh = self.tariff_provider.ev_dispatch_totals()
        self.set_state("sensor.gridlock_ev_dispatch_kwh",
                       state=f"{planned_kwh:.2f}",
                       attributes={"friendly_name": "GridLock EV Dispatch kWh",
                                   "unit_of_measurement": "kWh",
                                   "icon": "mdi:ev-station",
                                   "planned_kwh": planned_kwh,
                                   "completed_kwh": completed_kwh})

    # ------------------------------------------------------------------
    # FAILSAFE
    # ------------------------------------------------------------------
    def _update_failsafe_liveness(self, now):
        soc_state = self.get_state(self.ent_soc)
        if soc_state not in (None, "unknown", "unavailable"):
            self._ha_last_live = now

        # Solar forecasting is optional (a no-panels install has no
        # Solcast entities at all, by design) — that absence isn't a
        # link failure, so it must never hold the failsafe in permanent
        # DEGRADED. Only entities that exist but have stopped updating
        # count as a genuine dropped connection.
        solcast_configured = any(self.entity_exists(e) for e in self.ent_solcast)
        if not solcast_configured:
            self._solcast_last_live = now
        elif any(self.get_state(e) not in (None, "unknown", "unavailable")
                for e in self.ent_solcast if self.entity_exists(e)):
            self._solcast_last_live = now

        return core_failsafe.check(now, ha_last_live=self._ha_last_live,
                                    solcast_last_live=self._solcast_last_live)

    # ------------------------------------------------------------------
    # MAIN LOOP
    # ------------------------------------------------------------------
    def on_trigger(self, entity, attribute, old, new, kwargs):
        self.tick({})

    def _on_mode_entity(self, entity, attribute, old, new, kwargs):
        """The inverter's mode changed: re-plan only if something else changed
        it. GridLock's own write (apply()) used to start a second full tick
        within seconds of every mode change."""
        if new is not None and new == getattr(self, "_mode_written", None):
            return
        self.tick({})

    def tick(self, kwargs):
        try:
            self._tick_inner(kwargs)
            self.set_state("sensor.gridlock_heartbeat",
                           state=self.get_now().isoformat(),
                           attributes={"friendly_name": "GridLock Heartbeat",
                                       "device_class": "timestamp"})
        except Exception as exc:  # noqa: BLE001 — never let the loop die
            self.log(f"GridLock tick failed: {exc!r} — entering safe mode",
                     level="ERROR")
            try:
                self.apply(self.mode_eco, self.discharge_kw, self.charge_kw,
                           "Fault (safe mode)",
                           f"Engine error, running self-consumption: {exc}",
                           "")
            except Exception as exc2:  # noqa: BLE001
                self.log(f"Safe-mode apply also failed: {exc2!r}",
                         level="ERROR")

    def _tick_inner(self, kwargs):
        self.update_daily_financials()
        self._resolve_mode()

        if self.get_state("input_boolean.gridlock_enable") == "off":
            self.set_state("sensor.gridlock_status", state="Disabled")
            return

        now = self.get_now()

        # Deadman switch: HA link or Solcast unreachable for >15 minutes
        # continuously -> drop to local self-consumption rather than plan
        # against data that may no longer reflect reality.
        fs = self._update_failsafe_liveness(now)
        if fs.state == core_failsafe.FailsafeState.DEGRADED:
            self.apply(self.mode_eco, self.discharge_kw, self.charge_kw,
                       "Failsafe (safe mode)", fs.reason, "")
            return

        # Main fuse load management: the single highest-priority override,
        # above even Storm Watch. Reacts to the live combined site-import
        # reading (self.ent_grid_power, net of everything — house, EV,
        # hot tub, heat pump, battery) rather than anything planned,
        # since GridLock has no visibility into what the EV/hot tub/heat
        # pump are about to do. Deliberately never discharges the battery
        # to "help" — the whole point of the overnight cheap-rate window
        # this is actually meant for is to charge it, so draining it
        # right back out would defeat the purpose. The only thing this
        # does is smoothly throttle the battery's own charge rate down
        # to whatever headroom is actually left once every other load
        # (Home Assistant knows nothing about) is accounted for — full
        # rate whenever there's room, reduced (never negative/discharge)
        # when there isn't, down to 0 only if genuinely no headroom
        # remains at all.
        if self.load_mgmt_enabled:
            site_import_kw = (self._read_live_kw(self.ent_grid_power) or 0.0) \
                if self.ent_importing and self.get_state(self.ent_importing) == "on" else 0.0
            # Isolate what everything ELSE (not the battery's own
            # charging) is drawing right now, so throttling the charge
            # rate down doesn't chase its own tail — site_import_kw
            # already includes whatever the battery itself is currently
            # pulling for charging.
            battery_charging_now = bool(self.ent_battery_charging) \
                and self.get_state(self.ent_battery_charging) == "on"
            battery_kw_now = (self._read_live_kw(self.ent_battery_power) or 0.0) \
                if battery_charging_now else 0.0
            other_loads_kw = max(0.0, site_import_kw - battery_kw_now)

            throttling = (other_loads_kw + self.charge_kw) > self.load_mgmt_warn_kw
            # Throttle toward the critical ceiling, not the (lower) warn
            # line — warn is only "start paying attention", the real
            # limit charging should never push past is critical, so
            # aiming there uses all the genuinely safe headroom rather
            # than cutting off early.
            safe_charge_kw = max(0.0, min(self.charge_kw, self.load_mgmt_critical_kw - other_loads_kw)) \
                if throttling else self.charge_kw
            # Only "active" when the charge rate genuinely comes down. Past
            # the warn line there's often still headroom under the ceiling
            # for the full rate -- flagging that as a throttle announced
            # "reduced to 10 kW" with 10 kW being the maximum.
            throttling = throttling and safe_charge_kw < self.charge_kw - 0.05
            load_mgmt_state = "throttle" if throttling else None

            self._publish_load_management(site_import_kw, load_mgmt_state, safe_charge_kw)
            if load_mgmt_state != self._prev_load_mgmt_state:
                # Routine and working as intended: logged (and in the decision
                # log below), not sent to the phone or HA's notifications.
                if load_mgmt_state:
                    self.log(f"Load Management engaged: other loads {other_loads_kw:.1f} kW, battery charging "
                             f"held to {safe_charge_kw:.1f} kW for the {self.main_fuse_amps:.0f} A main fuse")
                elif self._prev_load_mgmt_state:
                    self.log("Load Management cleared: full charge rate available again")
            self._prev_load_mgmt_state = load_mgmt_state
            if core_rota.winning_override(fuse_throttle=load_mgmt_state == "throttle") == "fuse":
                if safe_charge_kw > 0.05:
                    # Deliberately no live numbers in this reason string —
                    # _log_decision() only dedupes on an EXACT state+reason
                    # match, and other_loads_kw/safe_charge_kw fluctuate
                    # most ticks even while nothing meaningful has
                    # changed, which would otherwise log a near-duplicate
                    # decision-log entry every 5 minutes throttling is
                    # active instead of one "engaged" entry plus the
                    # existing hourly "Still: ..." check-in. The exact
                    # live figures are still in the notification (sent
                    # once, on genuine transition) and the dashboard
                    # gauge (updated every tick regardless).
                    self.apply(self.mode_charge, 0.0, round(safe_charge_kw, 2),
                               "Load Management — Charging Throttled",
                               "Battery charge rate reduced to fit available headroom under the "
                               f"{self.main_fuse_amps:.0f}A main fuse", "")
                else:
                    self.apply(self.mode_eco, self.discharge_kw, 0.0,
                               "Load Management — Charging Paused",
                               "Other loads alone leave no headroom to charge — paused, "
                               "not discharging", "")
                return

        soc0 = self.get_float_state(self.ent_soc, 50.0)
        # Read fresh every tick, not just once at startup — a newly
        # labelled entity should show up within 5 minutes, not require an
        # AppDaemon restart. sensor.gridlock_power_circuits is the
        # trigger-based HA-side template (ha_support.yaml) bridging the
        # Label registry, which AppDaemon itself can't query at all.
        labeled_circuits = self._attr_list("sensor.gridlock_power_circuits", "entity_ids")
        # Same combined set publish_circuits() itself builds (label +
        # Shelly naming convention) — kept in step so a Shelly picked up
        # by naming alone gets subtracted from the whole-house learning
        # and forecast in its own right too, not just shown live.
        # Shelly relays: from the Shelly integration's own entity list (via
        # the HA-side template, which can see integrations) when it's there
        # -- the same relay exposed again through Matter matched the naming
        # convention too and was counted twice.
        shelly = self._attr_list("sensor.gridlock_shelly_power", "entity_ids")
        if not shelly:
            shelly = self.registry.find_shelly_power_entities()
        all_circuits = list(dict.fromkeys(shelly + labeled_circuits))
        # Confirmed live: the EV power entity can end up carrying the
        # gridlock_power label too (easy mistake — it's a completely
        # ordinary-looking power sensor from the label picker's point of
        # view), which silently reinflates the load forecast by learning
        # its own charging pattern as a "circuit" ON TOP of the
        # ev_entity subtraction already excluding it from house load —
        # exactly the double-count core/forecast.py's own docstring says
        # this design is meant to prevent. That's an HA-side labelling
        # mistake this code can't fix at the source (no registry/label
        # API available here), but it can refuse to act on it — the
        # entity already wired up as ev_power_entity is never a valid
        # circuit no matter what it's labelled, so it's dropped here
        # unconditionally rather than trusting the label.
        if self.ent_ev_power:
            all_circuits = [c for c in all_circuits if c != self.ent_ev_power]
        if self.entity_exists(HEATPUMP_POWER_ENTITY) and HEATPUMP_POWER_ENTITY not in all_circuits:
            all_circuits.append(HEATPUMP_POWER_ENTITY)
        # Flexible loads' plugs: learned and planned on their own, never as
        # general house load.
        for load in self._flex_settings()["loads"]:
            if load["power"] and load["power"] not in all_circuits and self.entity_exists(load["power"]):
                all_circuits.append(load["power"])
        self.load_provider.circuit_power_entities = all_circuits
        self.load_provider.sample(now)
        pv_live_kw = self._read_live_kw(self.ent_pv_power_entities)
        pv_counter = self._read_pv_counter()
        self.forecast_provider.sample(now, pv_live_kw, energy_kwh=self._pv_counter_step(now, pv_counter))
        self._autho_tick(now, pv_live_kw, pv_counter)
        self.publish_circuits(labeled_circuits, now)
        self._update_savings(now)
        self.publish_solar_forecast(now)
        self.publish_storm_status()
        self.publish_grid_connection_status()
        self._publish_thermal_forecast(now)
        self._room_valves_tick(now)
        try:
            self._rota_tick(now)
        except Exception as exc:  # noqa: BLE001 - the status sensor never takes the battery plan down
            self.log(f"Rota Watch: status update failed: {exc!r}", level="WARNING")
        try:
            self._plan_flex_loads(now)
        except Exception as exc:  # noqa: BLE001 - never take the battery plan down with it
            self.log(f"Flex loads: planning failed: {exc!r}", level="WARNING")

        slots = self.build_slots(now)
        result = self._solve_plan(slots, soc0, now)
        if result.infeasible:
            # Shouldn't happen — the on-peak reserve constraint is a soft
            # penalty specifically so the LP always has a solution (see
            # core/optimizer.py) — but if the solver ever reports
            # otherwise, its returned values can't be trusted (observed:
            # a nonsensical SoC trace on a genuinely infeasible solve
            # during review). Fall back to safe self-consumption rather
            # than act on a plan that might not reflect real energy
            # balance.
            self.log("LP solve reported infeasible — falling back to self-consumption "
                     "for this tick.", level="ERROR")
            self.apply(self.mode_eco, self.discharge_kw, self.charge_kw,
                       "Fault (safe mode)", "Optimiser reported infeasible", "")
            return
        slots, trace, cost_trace, grid_cost = result.slots, result.trace, result.cost_trace, result.grid_cost
        self._last_plan = {"slots": slots, "cost_trace": cost_trace, "ts": now.isoformat()}
        self._track_plan_accuracy(now, grid_cost, slots, soc0)
        self._check_solar_deficit(now, slots, cost_trace)

        cur = slots[0]
        action = core_optimizer.action(cur)
        ev_active = self._ev_is_charging()
        self._manage_ev_charge_assist()
        session = self.active_saving_session(now)
        storm = self.storm_active()
        rota_st = self._rota_state(now)
        rota = rota_st["reason"]
        axle_event = core_axle.event_at(getattr(self, "_axle_events", []), now)
        off_grid = self.grid_connection_off()

        if bool(off_grid) != self._prev_off_grid:
            # Storm Watch is a separate, prediction-based signal (SSEN
            # outage feeds, weather alerts) that can easily be the actual
            # cause of a real islanding event — folded into the notification
            # as a likely-cause hint when both are true at once, rather
            # than reporting two disconnected-sounding alerts for what's
            # probably the same real event.
            cause = f" Likely cause: {storm}." if storm else ""
            if off_grid:
                self._notify("GridLock: Off-grid detected",
                            f"Grid connection status: {off_grid}.{cause} Forcing Maximum "
                            "Self Consumption until grid connection returns.")
            else:
                self._notify("GridLock: Grid connection restored",
                            "Back to normal cost-optimised planning.")
        self._prev_off_grid = bool(off_grid)

        if bool(storm) != self._prev_storm_active:
            if storm:
                self._notify("GridLock: Storm Watch active",
                             f"{storm}. {self._battery_hours_text(self.get_float_state(self.ent_soc, 0.0), now)}. "
                             "If the power does go, hot water waits and heating only runs if the house "
                             "gets cold, which stretches it further. Charging at the peak rate only if "
                             "the battery couldn't cover the next "
                             f"{self.storm_fallback_hours:.0f} h.")
            else:
                self._notify("GridLock: Storm Watch cleared",
                            "Back to normal cost-optimised planning.")
        self._prev_storm_active = bool(storm)

        ev_protection_now = ev_active and action != "CHARGE" and not axle_event
        if ev_protection_now and not self._prev_ev_protection:
            # Routine: logged and in the decision log, not sent to the phone.
            self.log("EV/PV Bypass engaged: battery locked while the car charges")
        self._prev_ev_protection = ev_protection_now

        # Computed whenever storm is active regardless of off_grid, not
        # just inside a "storm and not off_grid" branch — both the label
        # below and the apply() logic further down need it either way.
        storm_decision = None
        outage_hours = None
        if storm:
            outage_hours = self._estimated_outage_hours(now)
            expected_load_kwh = self._expected_load_kwh(now, outage_hours)
            usable_kwh = max(0.0, soc0 - self.floor_soc) / 100.0 * self.cfg.battery_kwh
            storm_decision = core_optimizer.storm_decision(
                soc0, storm_target_soc=self.storm_target_soc,
                discharge_kw=self.discharge_kw, charge_kw=self.charge_kw,
                ev_concurrent_charge_kw=self.ev_concurrent_charge_kw, ev_active=ev_active,
                usable_kwh=usable_kwh, expected_load_kwh=expected_load_kwh,
                charge_ok=cur["imp"] <= self.cheap_rate)

        # Logged only on the transition into/out of this state, not every
        # tick it remains true — logging it unconditionally each tick (as
        # first shipped) permanently broke _log_decision's own dedup for
        # BOTH this and whatever the normal plan action logs right after
        # it, since dedup only ever compares against the single immediately
        # preceding entry and these two calls kept alternating. off_grid
        # excluded: off-grid+storm always holds regardless of reserve (see
        # below), so there's nothing to announce standing down from.
        # Rota Watch: charge to full at any price and hold, never standing
        # down on "one block is covered" -- the grid comes back between
        # blocks, so it keeps the battery full for the next one.
        rota_dec = None
        if rota:
            rota_dec = core_rota.rota_decision(
                soc0, target_soc=self.rota_target_soc, discharge_kw=self.discharge_kw,
                charge_kw=self.charge_kw, ev_concurrent_charge_kw=self.ev_concurrent_charge_kw,
                ev_active=ev_active, grid_confirmed_on=rota_st["grid_known"] and not off_grid,
                in_block=rota_st["phase"] == "block")
        winner = core_rota.winning_override(off_grid=bool(off_grid), rota=bool(rota), storm=bool(storm))

        reserve_sufficient_now = (bool(storm_decision) and not storm_decision["override"]
                                  and winner == "storm")
        if reserve_sufficient_now and not self._prev_storm_reserve_sufficient:
            self._log_decision(
                "Storm Watch — Reserve Sufficient",
                f"Weather alert ({storm}): already enough charge banked for the "
                "estimated outage — continuing the normal plan instead of "
                "holding/charging")
        self._prev_storm_reserve_sufficient = reserve_sufficient_now

        if winner == "off_grid_hold" and rota:
            live_label = core_rota.LABEL_OFF_GRID
        elif winner == "off_grid_hold":
            # Always the plain holding label here regardless of what
            # storm_decision says — off-grid means there's genuinely no
            # grid to export TO at all, which "reserve is already
            # sufficient" doesn't change, so the apply() logic below never
            # honours storm_decision's override flag in this combination.
            live_label = "Storm Watch — Holding (Off-Grid)"
        elif winner == "off_grid":
            live_label = "Off-Grid — Self Consumption"
        elif winner == "rota":
            live_label = rota_dec["state"]
        elif winner == "storm":
            live_label = storm_decision["state"]
        elif axle_event:
            live_label = "Axle Event — Exporting" if axle_event[2] == "export" else "Axle Event — Charging"
        elif session and soc0 > self.floor_soc + 5:
            live_label = "Saving Session Export"
        elif ev_active:
            live_label = "Charging (EV concurrent)" if action == "CHARGE" else "EV/PV Bypass"
        else:
            live_label = None

        plan_html = self.publish_plan(slots, trace, cost_trace, grid_cost, soc0, now, live_label)
        # The comparison re-solves a full plan per tariff (7-8 of them); its
        # answer only moves when prices do, so every 30 minutes is plenty.
        last_compare = getattr(self, "_compare_at", None)
        if last_compare is None or now - last_compare >= timedelta(minutes=30) or now < last_compare:
            self._compare_at = now
            self.publish_compare(self.build_slots(now), soc0, grid_cost, now,
                                 live_end_pct=trace[-1] if trace else soc0)
        self.plan = slots

        target = next((trace[i] for i, s in enumerate(slots)
                       if core_optimizer.action(s) == "CHARGE" and
                       (i + 1 == len(slots) or
                        core_optimizer.action(slots[i + 1]) != "CHARGE")),
                      max(self.floor_soc, trace[0]))
        self.set_state("sensor.gridlock_target_soc", state=str(int(target)),
                       attributes={"friendly_name": "GridLock Target SoC",
                                   "unit_of_measurement": "%"})

        # --- Off-grid + Storm Watch together: Storm Watch's own "hold, no
        #     export" behaviour already does exactly what off-grid needs,
        #     so reuse it rather than a separate generic command — but
        #     never its CHARGING branch, which specifically requires
        #     drawing from the grid, impossible while actually islanded. ---
        if winner == "off_grid_hold" and rota:
            # Off-grid during Rota Watch (normally: our block is off). The
            # battery runs the house; nothing can be charged or exported.
            self.apply(self.mode_eco, self.discharge_kw, 0.0, core_rota.LABEL_OFF_GRID,
                       f"Off-grid ({off_grid}) during Rota Watch ({rota}): the battery runs the house, "
                       "no exports", plan_html)
            return
        if winner == "off_grid_hold":
            self.apply(self.mode_eco, storm_decision["disch_kw"], storm_decision["charge_kw"],
                       "Storm Watch — Holding (Off-Grid)",
                       f"Off-grid ({off_grid}) during a storm alert ({storm}): holding "
                       "charge, exports suspended, grid-charging impossible while islanded",
                       plan_html)
            return

        # --- Off-grid on its own (no storm signal) overrides everything:
        #     no grid exists to trade against, so there's nothing to plan
        #     for beyond running the inverter's own self-consumption logic
        #     on whatever PV/battery is actually available. ---
        if winner == "off_grid":
            self.apply(self.mode_eco, self.discharge_kw, self.charge_kw,
                       "Off-Grid — Self Consumption",
                       f"Grid connection status: {off_grid} — no grid to trade "
                       "against, running on PV/battery only until it returns",
                       plan_html)
            return

        # --- Storm Watch overrides everything else: charge & hold, unless
        #     there's already enough banked to cover the estimated outage
        #     (see storm_decision's usable_kwh/expected_load_kwh), in
        #     which case it stands down and the normal price-optimised
        #     action below runs exactly as if there were no storm at all —
        #     Storm Watch still shows Active, it just isn't overriding
        #     anything right now. ---
        # --- Rota Watch: ahead of Storm Watch (it never stands down). ---
        if winner == "rota":
            if rota_dec["charging"]:
                self.apply(self.mode_charge, rota_dec["disch_kw"], rota_dec["charge_kw"],
                           rota_dec["state"],
                           f"Rota Watch ({rota}): charging toward {self.rota_target_soc:.0f}% at any price "
                           f"({cur['imp'] * 100:.1f}p)", plan_html)
            else:
                self.apply(self.mode_eco, rota_dec["disch_kw"], rota_dec["charge_kw"], rota_dec["state"],
                           f"Rota Watch ({rota}): battery full, exports suspended"
                           + (", grid covers the house until the block" if rota_dec["disch_kw"] == 0 else ""),
                           plan_html)
            return

        if winner == "storm":
            if storm_decision["charging"]:
                self.apply(self.mode_charge, storm_decision["disch_kw"], storm_decision["charge_kw"],
                           "Storm Watch — Charging",
                           f"Weather alert ({storm}): charging toward {self.storm_target_soc:.0f}% @ "
                           f"{cur['imp'] * 100:.1f}p — {self._battery_hours_text(soc0, now)}",
                           plan_html)
                return
            if storm_decision["override"]:
                self.apply(self.mode_eco, storm_decision["disch_kw"], storm_decision["charge_kw"],
                           "Storm Watch — Holding",
                           f"Weather alert ({storm}): exports suspended, topping up only at cheap "
                           f"rates — {self._battery_hours_text(soc0, now)}", plan_html)
                return
            # Reserve sufficient: already logged (once, on the transition
            # into this state) further up — nothing more to do here, just
            # fall through to the normal price-optimised action below,
            # which logs its own decision exactly as it would with no
            # storm active at all.

        # --- Axle grid event: Axle commands the battery itself through the
        #     Sigen cloud while one runs, so GridLock does the same thing
        #     rather than fight it — ahead of EV Protection too (a car
        #     charging during an event takes part of the export). Storm
        #     Watch and off-grid, above, still come first. ---
        if axle_event:
            rate_p = getattr(self, "_axle_rate", core_axle.DEFAULT_RATE_GBP) * 100
            until = axle_event[1].astimezone().strftime("%H:%M")
            if axle_event[2] == "export":
                self.apply(self.mode_discharge, self.discharge_kw, self.charge_kw,
                           "Axle Event — Exporting",
                           f"Axle grid event until {until}: exporting at full rate ({rate_p:.0f}p/kWh)",
                           plan_html)
            else:
                self.apply(self.mode_charge, 0.0, self.charge_kw,
                           "Axle Event — Charging",
                           f"Axle import event until {until}: charging from the grid", plan_html)
            return

        # --- Saving session: force export, but only when it's actually
        #     worth it. Joining a session is always free (no downside
        #     to being enrolled, so every one gets joined unconditionally
        #     in check_and_join_sessions) -- but forcing an export is
        #     real battery throughput, priced the same as any other
        #     export-side cycling. A low-reward session isn't worth
        #     draining the battery for. ---
        session_worth_it = (bool(session) and core_optimizer.session_export_worth_it(
            session.get("octopoints_per_kwh") if session else None,
            self.octopoint_value_gbp, self.export_degradation))
        if session and not session_worth_it and not self._prev_session_not_worth_it:
            self._log_decision(
                "Saving Session — Not Worth It",
                f"Session {session.get('code', '')} reward ({session.get('octopoints_per_kwh', '?')} "
                "pts/kWh) is worth less than the export-side degradation cost — running the "
                "normal plan instead of force-exporting")
        self._prev_session_not_worth_it = bool(session) and not session_worth_it
        if session_worth_it and soc0 > self.floor_soc + 5:
            self.apply(self.mode_discharge, self.discharge_kw,
                       self.charge_kw, "Saving Session Export",
                       f"Exporting for session {session.get('code', '')}",
                       plan_html)
            return

        # --- EV active: never let battery feed the car, but DO grid-charge
        #     in cheap/dispatch slots at a reduced rate ---
        if ev_active:
            if action == "CHARGE":
                self.apply(self.mode_charge, 0.0,
                           self.ev_concurrent_charge_kw,
                           "Charging (EV concurrent)",
                           f"Cheap slot + EV: charging at "
                           f"{self.ev_concurrent_charge_kw}kW, discharge 0",
                           plan_html)
            else:
                # "Command Charging (PV First)" keeps the inverter's own PV
                # routing alive (unlike MODE_BYPASS, which switches that off
                # entirely) — charge_kw=0 just blocks the battery itself from
                # taking any of that PV, so surplus solar goes to the house/
                # EV instead of topping up the battery while it's charging.
                self.apply(self.inverter_adapter.MODE_CHARGE_PV_FIRST, 0.0, 0.0,
                           "EV/PV Bypass",
                           "EV charging: battery charge/discharge both "
                           "clamped to 0 — PV still free to serve the house",
                           plan_html)
            return

        if action == "CHARGE":
            self.apply(self.mode_charge, self.discharge_kw, self.charge_kw,
                       "Command Charging",
                       f"Planned charge slot @ {cur['imp']*100:.1f}p"
                       f"{' (dispatch)' if cur['dispatch'] else ''}", plan_html)
        elif action == "EXPORT":
            self.apply(self.mode_discharge, self.discharge_kw, self.charge_kw,
                       "Export",
                       f"Planned export @ {cur['exp']*100:.1f}p", plan_html)
        elif cur["imp"] <= self.cheap_rate:
            # Mirrors the LP's own hard constraint (core/optimizer.py:
            # batt_to_load[i] == 0 whenever imp <= cheap_rate) — importing
            # fresh at this same cheap rate is strictly cheaper than
            # cycling stored charge to avoid paying it. Genuinely switches
            # the inverter into Sigenergy's own documented pass-through
            # state rather than approximating it with disch_kw=0 inside
            # Self Consumption mode — the dashboard's "Bypass" label must
            # match what the hardware is actually doing.
            self.apply(self.inverter_adapter.MODE_BYPASS, 0.0, self.charge_kw,
                       "Bypass",
                       f"Cheap off-peak import @ {cur['imp']*100:.1f}p — "
                       "bypassing battery, holding charge for later", plan_html)
        else:
            self.apply(self.mode_eco, self.discharge_kw, self.charge_kw,
                       "Self Consumption", "Planned ECO slot", plan_html)

    def apply(self, mode, disch_kw, charge_kw, state, reason, plan_html):
        derate = self._thermal_derate_factor()
        if derate < 1.0:
            disch_kw = round(disch_kw * derate, 2)
            charge_kw = round(charge_kw * derate, 2)
            reason = f"{reason} (thermal derate to {derate * 100:.0f}%)"
        if mode == self.mode_eco:
            live_soc = self.get_float_state(self.ent_soc, 50.0)
            pv_now = bool(self.ent_pv_generating) and \
                self.get_state(self.ent_pv_generating) == "on"
            if live_soc <= self.floor_soc + 2.0 and not pv_now:
                # "Maximum Self Consumption" still has the inverter actively
                # hunting for battery power that isn't there once it's at
                # the floor — "Unknown" is Sigenergy's own documented
                # bypass state, passing load straight through to the grid
                # instead. Not while PV is actively generating: an empty
                # battery with free solar arriving should charge from it
                # via normal self-consumption, not sit bypassed.
                mode = self.inverter_adapter.MODE_BYPASS
                state = f"{state} — Forced Bypass"
                reason = f"{reason} (battery at floor — bypass mode)"
        self._log_decision(state, reason)

        desired = {"mode": mode, "disch_kw": disch_kw, "charge_kw": charge_kw}
        if self.ent_discharge_cutoff:
            desired["discharge_cutoff"] = self.floor_soc
        current = self.inverter_adapter.read_state(self)
        writes = self.inverter_adapter.plan_writes(current, desired)
        self._mode_written = mode
        self.inverter_adapter.execute(self, writes)

        self.set_state("sensor.gridlock_status", state=state,
                       attributes={"friendly_name": "GridLock Status",
                                   "icon": "mdi:brain",
                                   "engine_version": VERSION,
                                   "action": reason, "reason": reason,
                                   "soc_entity": self.ent_soc,
                                   "import_rate_entity": self.ent_import_rate,
                                   "export_rate_entity": self.ent_export_rate,
                                   "ev_entity": self.ent_ev,
                                   "dispatch_entity": self.ent_dispatch,
                                   "supplier_domain": self.supplier_domain,
                                   "edf_power_perks_events_entity": self.ent_edf_power_perks_events,
                                   "edf_power_perks_registered_entity":
                                       self.ent_edf_power_perks_registered,
                                   "edf_flextras_registered_entity":
                                       self.ent_edf_flextras_registered,
                                   "edf_sunday_saver_start_entity":
                                       self.ent_edf_sunday_saver_start,
                                   "edf_sunday_saver_end_entity":
                                       self.ent_edf_sunday_saver_end,
                                   "edf_flextras_bonus_hours_entity":
                                       self.ent_edf_flextras_bonus_hours,
                                   "edf_flextras_hours_entity": self.ent_edf_flextras_hours,
                                   "edf_flextras_preview": self._flextras_preview or None,
                                   "ev_vehicle_stems": self.ev_vehicle_stems or None,
                                   "saving_events_entity": self.ent_saving_events,
                                   "daily_import_cost_entity": self.ent_daily_import_cost,
                                   "daily_export_value_entity": self.ent_daily_export_value,
                                   "daily_standing_charge_entity": self.ent_daily_standing_charge,
                                   "pv_power_entities": self.ent_pv_power_entities,
                                   "pv_energy_entity": self.ent_pv_energy,
                                   "grid_power_entity": self.ent_grid_power,
                                   "battery_power_entity": self.ent_battery_power,
                                   "load_power_entity": self.ent_load_power,
                                   "pv_generating_entity": self.ent_pv_generating,
                                   "importing_entity": self.ent_importing,
                                   "exporting_entity": self.ent_exporting,
                                   "battery_charging_entity": self.ent_battery_charging,
                                   "battery_discharging_entity": self.ent_battery_discharging,
                                   "ev_power_entity": self.ent_ev_power,
                                   "inverter_temp_entity": self.ent_inverter_temp,
                                   "battery_temp_entity": self.ent_battery_temp,
                                   "battery_soh_entity": self.ent_battery_soh,
                                   "discharge_cutoff_entity": self.ent_discharge_cutoff,
                                   "battery_risk_profile": self.battery_risk_profile,
                                   "battery_degradation_cost": self.degradation,
                                   "export_degradation_cost": self.export_degradation,
                                   "cheap_rate_threshold": self.cheap_rate,
                                   "thermal_derate": derate,
                                   "storm_watch_entities": [e for e, _ in self.storm_sources if e] or None,
                                   "rota_watch_entities": [e for e, _ in self.rota_sources if e] or None,
                                   "ssen_postcode": self.ssen_postcode or None})
