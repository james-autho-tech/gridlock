# GridLock add-on — setup

## First start

On first start the add-on writes a template config to its persistent
storage folder, `/addon_configs/gridlock/` (visible over Samba / the
File editor / Studio Code Server add-ons):

- `apps/gridlock/apps.yaml` — model parameters, tariff rates.
  Octopus/EDF and Hypervolt entities are **auto-discovered by naming
  pattern at startup** — nothing to set for a single account/meter/
  charger. EDF's own Home Assistant integration (`stevekirtley/
  HomeAssistant-EDFEnergy`) is a direct fork of BottlecapDave's Octopus
  one, sharing the same entity naming conventions, so switching
  supplier doesn't need any reconfiguration here — whichever one is
  actually installed is what gets found. If discovery is ambiguous
  (multiple accounts/meters), set the affected key explicitly here as a
  **literal value** — not `!secret`. AppDaemon's app-config loader has
  no built-in secrets.yaml support the way HA core does; a `!secret`
  tag here makes the whole file fail to parse and the app silently
  stops publishing anything. The add-on self-heals from that (backs up
  the broken file, restores the template) but it's simplest to just
  not use it.

Open the add-on's sidebar panel (once Ingress is enabled via "Show in
sidebar" on this add-on's Info page) — the "Discovered entities" card
shows exactly which entity got picked for each field, with a red dot
for anything not found. That's the fastest way to confirm discovery
worked, or to see what to override if it picked the wrong one.

Edit `apps.yaml`/`secrets.yaml` as needed, then **restart the
add-on** to pick up changes.

`gridlock.py` is reset from the add-on image on every start — don't
hand-edit it in `addon_config`, it won't persist across restarts.
Ship code changes through the add-on itself (bump `config.yaml`'s
`version`, tag a release) rather than editing the running container.

## The fail-safe watchdog (HA core, not AppDaemon)

The watchdog automation that reverts the inverter to safe
self-consumption if GridLock's heartbeat goes stale has to live in HA
core, not AppDaemon — the whole point is surviving AppDaemon itself
hanging or dying, so it can't depend on AppDaemon to install or run
it. **The add-on installs and keeps this up to date automatically** —
on every start it writes `packages/gridlock.yaml` (the watchdog
automation plus the enable/mode-override helpers) directly into HA
core's own config directory and asks HA to reload it live, no manual
copying or restart required in the common case.

This needs one extra permission granted to the add-on
(`homeassistant_config:rw`, read/write access to HA's own `/config`).
Supervisor will prompt you to approve it the first time you update to
a version that added it — if you don't see the watchdog automation
under Settings → Automations after that, check the add-on's own log
for a `homeassistant_config:rw` warning: if the permission wasn't
granted, the sync is skipped entirely and a one-time manual copy (of
`ha_support.yaml` from the main repo, to
`/config/packages/gridlock.yaml`, followed by restarting HA core) is
the fallback.

## The dashboard

Open via "Open Web UI" on the add-on's Info page, or the sidebar
shortcut once enabled. Tabs:

- **Overview** — live KPIs (current SoC, today's net cost, solar so
  far), the power-flow diagram, and a banner if the inverter is
  currently in Bypass (grid-passthrough — the genuine hardware
  fallback, not a normal state).
- **Plan** — the full 48h slot-by-slot table shown in this add-on's
  screenshots: import/export rate, PV/load/grid/charge/battery kWh,
  the action taken (Charge / Export / ECO / Bypass), SoC, and running
  cost — plus the natural-language summary above it explaining the
  plan in one or two sentences, and a static key explaining each
  Action value.
- **Forecast** — three synced charts (SoC trace, solar forecast vs.
  actual), plus battery health, risk profile comparison, carbon
  intensity, learned load profile, Storm Watch, SSEN Power Track, and
  Saving Sessions.
- **Billing**: on EDF, the next bill (the charge EDF should post for the
  current period, from the smart meter's priced days so far plus recent
  days' average, standing charge, credits since the last charge and the
  monthly smart charging saving until it's posted), every past charge
  against the meter and GridLock's own estimate, and a billing audit:
  billed kWh against the smart meter's half-hours, billed standing charge
  against the tariff, free-hour and Power Perks credits owed against paid,
  and the smart charging saving month by month. "Billing report" opens a
  printable report to save as a PDF and send to EDF; the CSVs hold every
  figure behind it, down to each half-hour. GridLock reads EDF's ledger
  every 6 hours with the EDF integration's API key, asked for at the
  moment of reading and never stored. Then daily real grid spend history,
  and Bill reconciliation (GridLock's estimate against the supplier's own
  figures for the same day, month-to-date totals, and a breakdown by
  tagged circuit or off-peak/on-peak split). GridLock counts import from
  the inverter's grid kWh counters (`grid_import_energy_entity`,
  `grid_export_energy_entity`, found automatically on Sigenergy), not
  from sampled grid power. `smart_charging_saving_gbp` (default 5) is the
  monthly saving to expect.
- **Circuits** — only shown once at least one power circuit is
  detected (see below); live draw and daily energy history per
  circuit.
- **GridWarm** — the house's space heating, configured and controlled
  from the tab itself (see below), plus any extra zones from `apps.yaml`;
  predicted temperature and heating cost per zone, plus COP.
- **Tariffs** — how today's plan compares against other EV/off-peak
  products from E.ON, Utility Warehouse, Ecotricity, Outfox Energy,
  ScottishPower, and Good Energy (see `compare_tariffs` in `apps.yaml` —
  add/edit entries there for anything else, published rates only, never
  guessed). Octopus Agile and EDF GoElectric are both included live
  instead — no config needed beyond region, which is auto-detected from
  your own account's real tariff code (or set `agile_region` in
  `apps.yaml` to override) — real rates pulled straight from each
  supplier's own public API (EDF runs on the same underlying platform as
  Octopus and publishes the same kind of open product API) rather than a
  flat+windows approximation typed in by hand, since neither has a fixed
  daily pattern simple enough to encode statically and staying accurate
  matters more for whichever tariff you're actually shopping against.
  Import only; export stays whatever's actually configured.
  Each row also shows the tariff's actual rate structure (off-peak
  window and rate, standing charge) alongside its projected cost, not
  just the bottom-line total.

  **Reading the numbers**: negative = credit (you'd end the period in
  profit), positive = cost — lower is always better regardless of sign.
  Bar length shows how much *extra* each option would cost you compared
  with your best/current one, not its own raw size, so a barely-worse
  option draws a barely-longer bar. `Current (live rates)` and the Agile
  row use real, live rate data; every `compare_tariffs` entry is marked
  `(est.)` because it's a fixed rate + time-window approximation of that
  tariff's published structure (typed into `apps.yaml`), not that
  product's real live dispatch — if you're actually on one of the listed
  tariffs, a small gap between it and "Current" is expected, not a bug
  (Intelligent Octopus Go's real dispatch window shifts night to night;
  the static entry can only approximate it as a fixed window). Rows are
  ranked by £/day, not their raw total — the Agile row only ever covers
  whatever prefix of the horizon Octopus has actually published (often
  well short of every other row's full 48h), so ranking on the raw
  total could hand it "best" purely for covering fewer hours.

  **EV smart-charging on Agile** (`ev_daily_charge_hours` in
  `apps.yaml`) — Octopus's own Intelligent dispatch already schedules
  EV charging for IOG; Agile has no equivalent. Once your account is
  genuinely on Agile import (auto-detected), GridLock finds the
  cheapest contiguous window of the configured length in the real
  published rates each poll and writes it straight onto the
  Hypervolt's own schedule (not via Hypervolt's "Set Schedule" service,
  which depends on Octopus's Target Rate sensors — removed from the
  integration in late 2025). Always schedules the cheapest window it
  can find, even on a genuinely expensive day, so the car is never left
  short — `ev_high_price_notify_p` just flags those days instead of
  skipping them.

  **Real 30-day tariff backtest** — separate from the forward-looking
  comparison above, and answering a different question: not "what
  would the optimiser plan next," but "what would each tariff's own
  rate structure genuinely have cost, applied to what you actually used
  and exported each day." Built from GridLock's own real per-day
  tracked usage (`savings_history`), accumulated one real day at a
  time, so it can only get more accurate over time, never staler — and
  it can't drift out of sync with itself the way a one-off manual
  calculation can, since it's the same tested code every day. Each
  row shows how many real days it's built from; a tariff added
  recently (or one whose live rate poll failed on a given day, e.g.
  EDF's) has fewer days behind it than one tracked the whole month, so
  don't treat a thin sample the same as a full one.
- **Entities** — every entity GridLock discovered or was told about,
  grouped by category, with current state — the same data as the
  sidebar's Discovered Entities card, in more detail.
- **Log** — the decision log: every action change and why, oldest at
  the bottom, newest at the top (capped to the most recent ~200
  entries).

## Power circuits (Shellys, or any power-monitoring entity)

If you have Shelly relays (or anything else exposing a `device_class:
power` sensor) monitoring individual appliances/circuits, GridLock can
show their live draw on the Circuits tab and factor them into the load
forecast — without listing entity IDs in `apps.yaml` and without
building any renaming UI of its own.

**Shelly relays are picked up automatically, no setup needed** — any
`sensor.*` entity with "shelly" in its entity ID ending in `_power`
(covers every naming variant across Shelly generations/firmwares:
`_power`, `_switch_0_power`, etc.) is included on its own, by naming
convention alone (`core/registry.py`'s `find_shelly_power_entities()`).
For anything else (a different brand's power sensor), or to make
totally sure a specific Shelly is picked up regardless of naming:

1. In Home Assistant: Settings → Areas, labels & zones → Labels →
   create a label named exactly **"GridLock Power"** (GridLock looks the
   label up by this display name, not a fixed ID, so the label's own
   internal ID doesn't matter — just the name).
2. Apply that label to any power sensor you want tracked — the label
   must go on the **entity itself**, not its device (Home Assistant
   doesn't roll device/area labels up to entities, so a label on the
   device is invisible to GridLock). Look for the entity named "Power"
   with a flash icon and `unit_of_measurement: W` — the exact entity
   ID suffix varies by Shelly model/firmware (`_power`,
   `_switch_0_power`, etc.), so go by the icon/unit rather than the
   name. Skip the `binary_sensor.*` diagnostic ones
   (Overcurrent/Overheating/etc.), which carry no wattage.
3. To rename what a circuit represents, rename the entity itself
   (Settings → Devices & services → Entities) — GridLock just displays
   whatever name is already there.

New/removed tags are picked up within 5 minutes, no restart needed.
Each tagged circuit is subtracted from the whole-house load sample
before it's learned, then forecast separately in its own right, so a
circuit with its own distinct pattern (a dryer that only runs some
days, say) doesn't get smeared into the general house-load baseline
the way just ignoring it would.

Why a label rather than an `apps.yaml` list: AppDaemon (what GridLock
actually runs under) has no way to query Home Assistant's own
registries at all, labels included — the lookup happens HA-side
instead, via a small template sensor in the auto-installed
`packages/gridlock.yaml` (see "The fail-safe watchdog" above for how
that file gets there).

The EV charger GridLock already tracks shows up alongside these
automatically too — it doesn't need (or use) this label at all.

## Main fuse load management

On by default at 100A — standard for a UK single-phase domestic supply, which
this add-on is built for. If several high-power things run at once (an EV
charger, a hot tub, a heat pump, and the battery all charging together
overnight on cheap-rate electricity, say), combined site import can genuinely
exceed what the main fuse is rated for and trip it, cutting power to the
whole house.

GridLock can't control the EV charger, hot tub, or heat pump at all — the
only thing it actually commands is the battery. So rather than trying to
predict what those other loads are about to do, it reacts to the live
combined site-import reading (the same grid CT clamp already used
everywhere else) and **smoothly throttles the battery's own charge rate**
down to whatever headroom is genuinely left — full rate whenever there's
room, a reduced rate when there isn't, right down to 0 only if other loads
alone leave no headroom at all. It deliberately never discharges the battery
to help: the whole point of an overnight cheap-rate window is to charge it,
so draining it back out to make room for itself would defeat the purpose.

This is the single highest-priority check every tick, overriding even Storm
Watch — a tripped fuse cuts power to everything, including whatever Storm
Watch was trying to protect against.

If you're not on a 100A single-phase supply (e.g. 3-phase), set
`main_fuse_amps` to your actual per-phase rating, or `false` to disable this
entirely. See `apps.yaml` for the two threshold percentages
(`load_mgmt_warn_pct`/`load_mgmt_critical_pct`) if you want to tune how much
margin is kept below the real trip point.

## Component warranty tracking

Its own always-visible **Warranty** tab — track any component with its
own calendar warranty (an energy controller, a gateway, a heat pump, the
battery itself, ...). No `apps.yaml` edit or add-on restart needed: add
a component directly from the tab's own form (name, install date,
warranty years, and — battery only — a throughput cap). Takes up to 5
minutes to show up after adding (GridLock only re-checks for new
entries on its own regular tick), not instant. Dates are DD-MM-YYYY (UK
format) or YYYY-MM-DD — both are accepted, and always shown back to you
as UK format regardless of which you typed in. Remove one with the 🗑
next to its name.

For scripted/advanced setups, a `warranties` list can also be set
directly in `apps.yaml`, using the exact same fields — an entry defined
there shows "from apps.yaml" instead of a delete button (edit/remove it
in the file instead, so the two can't silently fight each other), and
wins if a dashboard-added entry ever shares its name.

Most components are a plain calendar countdown: an install date plus a
warranty duration in years. The battery is different — Sigenergy's own
SigenStor warranty (confirmed from published EU documentation, not a
UK-specific source; worth checking against your own paperwork) is
throughput-based, not a cycle count: covered for its warranty period OR
until a fixed total energy throughput is reached, whichever comes
first. Set a throughput cap (MWh) on the battery's own entry to opt it
into this — everything else just needs an install date and warranty
years.

Per-module throughput caps (sum whichever you have): BAT 5.0 = 18.20
MWh, BAT 6.0 = 20.44 MWh, BAT 8.0 = 27.30 MWh, BAT 10.0 = 30.66 MWh.

Throughput tracking reads two real sensors from the Sigen inverter
integration itself (`*_daily_battery_charge_energy` /
`*_daily_battery_discharge_energy`, auto-discovered) — these reset
daily, so GridLock rolls each day's final reading into its own
persisted lifetime total (`warranty_state.json`), the same pattern
every other daily-to-lifetime rollover in this app already uses. No
native lifetime/"total"-class battery throughput sensor exists on this
integration (confirmed against a real entity dump) — PV production and
total load consumption both have one, battery charge/discharge only
has the daily-resetting kind.

Discharge energy specifically is what's tracked against the throughput
cap (charge is shown alongside for reference) — which side of
charge/discharge Sigenergy's own warranty wording actually counts isn't
confirmed from published documentation; discharge is the more
conservative choice and the more common convention for a "useful
energy delivered" throughput warranty. "Equivalent full cycles" is
shown too, purely as a more familiar way to picture the same number —
the real warranty measures throughput, not cycles.

## GridWarm: heat pump thermal model + anticipatory plan

If you have a heat pump, GridLock can predict each zone's temperature and
heating cost from a simple physics model of its own heat loss and heat
input — shown on its own **GridWarm** tab alongside the heat pump's COP.
That tab only appears once at least one zone is configured (see below), the
same on-demand pattern the Circuits tab already uses. **Prediction never
writes to any climate or heating entity** — it's safe to try even on a heat
pump GridLock knows nothing else about. A zone can additionally opt
into active control (see "Active control" below), which does write to one
specific switch you configure — off by default, and kept deliberately
separate from prediction, which always stays advisory-only regardless. The
house's own space heating zone is configured entirely from the GridWarm
tab, no `apps.yaml` needed (see "Space heating, configured from the
dashboard").

A plain weather-compensation curve only ever reacts to the *current*
outdoor temperature. GridWarm looks ahead instead, using the same
`weather.*` entity's forecast the dashboard's header already shows current
conditions from (just the forecast data instead of the current reading) —
if it's about to get milder, it eases the target down now, since passive
warming will do some of the work; if it's about to turn colder, it nudges
the target up now, getting ahead of the cold snap while the heat pump is
still running efficiently rather than playing catch-up once it's already
cold. The dashboard compares this against reacting with no lookahead at
all, in both kWh and £, so you can see whether the lookahead is actually
worth anything for your house — it isn't a guaranteed win every day, since
it depends on how much the forecast genuinely swings.

This adjusts the *target* the model works from, not a literal flow
temperature — there's no separate flow-temperature variable simulated here
— but the real effect is the same: heat less now if warmth is coming, a
little more now if cold is coming. Heat output itself stays "low and slow"
(gentle and continuous) unless a zone is genuinely far behind, rather than
cycling to full power like a boiler.

**Learning**: the model's two loss terms — `heat_loss_degrees` (the
dominant one, scales with the internal/external temperature difference)
and `heat_loss_watts` (a smaller, fixed background loss) — both refine
themselves against real cooling periods over time, whenever a zone is
genuinely cooling with heating off at both ends of a tick. Each
observation is added to a rolling buffer (last 500); once there are
enough of them spanning a real spread of conditions (8+, with at least
~2°C of variation in the internal/external difference — not every
observation from a similar mild night), a proper line fit separates the
two terms properly, rather than solving one from a single reading while
assuming the other is already correct. Below that threshold, only
`heat_loss_degrees` refines (the simpler single-point method, holding
`heat_loss_watts` at its current value) so something still improves
during early data collection rather than nothing at all. Either way,
the actual numbers only ever move via the same gradual EMA blend the
learned house-load profile already uses — a single fit, even a good
one, can't swing them on its own; a real, consistent gap between your
house and the numbers you originally typed in shows up within a couple
of weeks. Hover the 🧠 next to a zone's name for both current learned
figures against what they started at, and how many observations they're
based on. This only refines the *prediction* — it's still advisory-only,
nothing about active control changes.

**Renaming a zone**: click the ✏️ next to its name on the GridWarm tab
and type a new one (blank resets it) — no `apps.yaml` edit or add-on
restart needed. This is purely cosmetic and stored by the web UI itself;
the zone's real underlying name (used internally for its learned
parameters and pause helper) never changes, so renaming can't disturb
anything already learned.

A "zone" is either a room (heated by a shared heat pump whose output varies
with outdoor temperature) or a hot water tank (heated by the same heat
pump's separate DHW circuit, losing heat to indoor ambient rather than the
outdoors — with no weather entity, a tank simply has no trend to anticipate
and holds steady, which is expected). Both use the same model, just with
different numbers. Most houses only have one real *heating* zone even if
there are several thermostats scattered around it for reading temperature
in different rooms — in that case, list just one zone (whichever room's
sensor is the most representative) with `heat_share: 1.0`, not one entry
per thermostat. Only list more than one zone if the house genuinely has
separate, independently-heated loops (their own valves/zone controllers,
not just extra thermometers). There's no auto-discovery here — heat-pump-
controller entity names are specific to the installed hardware — so each
zone is listed explicitly under `gridwarm.zones` in `apps.yaml`, which has a
fully-commented single-zone-plus-tank example. Set `gridwarm.active: false`,
or leave the whole block out, to disable this entirely.

A hot water tank zone (`tank_litres` set) also gets a usable-hot-water
estimate on the GridWarm tab, shown as "X showers". This is deliberately
not the same as "how full the tank is" — a tank at or below your configured
shower temperature (`shower_temp_c`, default 40°C) has zero usable hot
water no matter how many litres it holds, since you can't mix hot water UP
to a higher temperature by adding cold, while a tank well above that
temperature yields *more* usable litres than its own physical capacity,
since most of a comfortable shower is topped up from the cold tap, not the
tank. `cold_mains_temp_c` (default 10°C) and `litres_per_shower` (default
40L) tune the conversion — override either with your own real numbers if
you know them.

Each individual zone can also be set `active: false` on its own — it's
still predicted and shown on the dashboard as normal, just with the
forecast-driven adjustment forced off, so it simply tracks whatever the
thermostat itself is set to. Useful for a room you deliberately want to
keep as cool as possible rather than nudged up ahead of a cold snap like
the others.

Some of the numbers involved (heat loss rate, static heat gain, thermal
mass) are genuinely hard to know exactly without instrumenting the house —
if you've previously derived your own figures (e.g. by timing how fast a
room cools with the heating off), reuse them; otherwise the example's
comments explain what each one means and a reasonable starting point. The
model is deliberately approximate for Phase 1 (in particular, `heat_share`
— how much of a shared heat pump's total output reaches any one room — is a
rough guess, not a measurement) — compare the dashboard's predicted vs.
actual temperature line over a few days and adjust the numbers that look
most off, the same way you'd tune any forecast.

### Space heating, configured from the dashboard

The house's own space heating zone doesn't need `apps.yaml` at all. The
GridWarm tab has a **⚙️ Space heating settings** form covering everything:
the room thermometer that counts as "the house", the target temperature,
the safety floor, the heat pump's heating switch to command, the "heating
now" sensor and the value that means heating, outdoor/weather entities,
the heat pump preconditions (below), and the thermal-model numbers under
an "advanced" fold. Saved settings are picked up by the engine on its next
tick — no restart. The zone appears pre-filled for the reference install
this was built against (a Midea air-to-water heat pump on the Mosibi
"Heatpump Controller" ESPHome integration, one radiator loop); every
field is editable, and "Show this zone" unticked hides it entirely.

**The unit's own thermometer, and the H9 that comes with it.** On the
Midea controller, turning on "supports room temperature sensor Ta"
(`switch.<device>_parameter_setting_1_supports_room_temperature_sensor_ta`)
makes `sensor.<device>_room_temperature_ta` a live 1°C-resolution reading
from the wired panel. The firmware also flips "double zone" and "Tw2
enabled" on by itself in the same instant and then reports **H9, "Outlet
water for zone 2 temp. sensor (Tw2) fault"**, because there is no zone 2
sensor. Confirmed on real hardware that H9 is cosmetic for zone 1: with
it showing, zone 1 heating starts the pump and compressor exactly as
normal. The two bits can only be cleared with Ta off (both clears sent
within one 10-second poll window), which also freezes the reading — so
with no other room thermometer, Ta on plus H9 on the panel is the
working configuration.

**Fallback room sensor.** A second room temperature entity is used whenever
the main one is unavailable (a dead battery, a Thread border router down).
The Midea controller's own wired panel has a thermometer: enable the unit's
"supports room temperature sensor Ta" flag (it's a switch on the ESPHome
integration, accepted over Modbus) and `sensor.<device>_room_temperature_ta`
turns from a fixed 25 into a live 1°C-resolution reading, which is the
default fallback. The panel says when the fallback is in use.

**GridLock owns the target.** There's deliberately no thermostat in the
loop for this zone — the target is a number you set from the tab (the ✏️
next to it, or the form), and GridWarm regulates the heat pump's
space-heating power switch against the room reading directly. If that
room reading goes unavailable (dead battery, wrong entity), the zone shows
"no reading" and, while control is active, falls back to **plain weather
compensation**: the heat the house would need at its target in the current
outdoor temperature, from the learned loss model, switched off in mild
weather and with the flow temperature capped low. Never "just on" — a
heating loop with no thermometer and nothing to stop it is how a house
ends up at 26°C overnight. A working room thermometer is the real fix.

`apps.yaml` zones still work exactly as before and can also set
`control_entity` on a room now — the same code path, with the defaults
below — for anyone who prefers the file.

### Dynamic flow temperature (the COP part)

With a flow setpoint entity set ("Flow temperature setpoint" in the form —
the heat pump's zone 1 `T1S` number on the Midea controller), GridWarm
stops treating heating as on/off and runs it the way an efficient
controller should:

- **Plan.** Every tick it solves a small linear programme over the next 48
  half-hours: how much heat to deliver in each slot to keep the room
  inside a comfort band around the target at least cost, given the
  forecast outdoor temperature, the house's learned heat loss and thermal
  mass, the tariff, and a COP that falls as the flow temperature rises.
  Heat in each slot is split into a cheap low-flow portion and a dearer
  high-flow portion, so it only pre-heats in a cheap slot when the saving
  beats the COP it gives up. A comfort cost per degree of deviation keeps
  it tracking the target on a flat tariff instead of parking the house at
  the bottom of the band. If the solver isn't available it falls back to
  a steady-state hold.
- **Act.** The plan's first slot says how much heat the house needs now.
  The radiator curve (output ∝ (mean water − room)^1.3, rated at ΔT50)
  turns that into the lowest flow temperature that delivers it; the
  setpoint is written to the unit before the heating switch is turned on.
  Demand hysteresis stops the compressor being started for a trickle it
  can't modulate down to (on at half the unit's minimum output, off below
  a fifth), and setpoint moves are rate-limited per tick.
- **Low and slow, COP over comfort.** Heat delivered gently (at the
  lowest flow) is priced at a better COP than heat delivered hard, and
  every change in output between half-hours carries a smoothing cost, so
  the plan spreads heat thinly across many hours and ramps rather than
  bursts after a setback. "Priority inside the comfort band" (default
  COP) lets the room drift anywhere inside the band to catch the warmest
  hours; leaving the band is always penalised heavily, which is what
  keeps the house heated.
- **Steady runs.** Once the unit's lowest output is learned, the heating
  runs at that speed for hours: from the moment the house is below target
  until it is 0.5°C above, then it rests. It starts low
  and then keeps the setpoint 5°C under the water (7°C while the
  compressor is above its lowest speed, to slow it down), because the unit shuts
  off when its water gets about 9°C above the setpoint. That can take the
  setpoint above "Highest flow °C"; the water never goes past 50°C. When the
  lowest speed can't cover the next day's heat loss, the setpoint is the one
  steady temperature that does, up to "Highest flow °C". Runs carry on
  through a night setback. Hot water slots, a power cut and the
  safety floor still come first, and 24 hours of running without the house
  getting warmer hands back to the plan. The schedule and the battery plan
  show these runs and rests.
- **Learn.** From the unit's own readings while heating: the radiator
  rating from measured thermal output vs mean water temperature above the
  room, the COP factor (fraction of Carnot) from the live COP sensor, and
  the house's thermal mass from heat delivered over a continuous run vs
  how much the room rose. All blend in gradually, like the heat-loss
  learning. The panel shows each learned figure against where it started.

**What a kWh costs, with a battery.** By default the planners don't price
electricity at the import tariff — that's the wrong number for a house
with a battery sized to carry its heating. They read GridLock's own
battery plan: in a slot the battery covers, a kWh costs the cheap rate it
was charged at, grossed up for round-trip losses plus the configured
wear cost; where the plan expects the battery to run flat before the
next cheap window (or to be charging) the import rate applies; where it
would otherwise be exporting, the export price. Most of the day that's a
flat number, so the plan simply minimises electricity — maximises COP,
heating when the air is warmest at the lowest flow — and only bends to
the tariff where the battery can't cover it. "Price a kWh of heating
electricity by" in the form switches between the battery plan, pure COP
(prices ignored) and the raw tariff; it applies to hot water too.

**Weather, auto-detected.** The outdoor forecast comes from whichever
weather entity actually serves HA's hourly forecast service — the
configured one first, then every weather entity in HA, remembering the
one that works (a failing one is retried hourly). Not all do: the
OpenWeatherMap free tier's serves current conditions only, and a flat
outdoor curve quietly ruins the plan. The outdoor temperature comes from
that entity's own reading when no outdoor sensor is set. The plan chart
shows the forecast line.

**And the battery knows.** It works the other way too: GridWarm hands its
planned heat pump electricity — the space heating plan per half-hour plus
the hot water run — to the battery plan's load forecast slot by slot
(`sensor.gridlock_heatpump_power` carries the live estimate and the next
24 hours' planned kWh), so the battery charges for, and reserves for, the
heating it knows is coming rather than a learned average of what the
heat pump used to do on its own timer. The cheap overnight window and EV
dispatch slots are priced at the cheap import rate, so when the house
is importing anyway the planners prefer those slots, weighed against the
COP they get there.

**How low can the flow go?** Only as low as the unit allows. The Midea
controller reports its heating setpoint range in
`sensor.<device>_temperature_lower/upper_limit_of_t1s_heating_zone_1`:
35 to 65°C with the zone 1 emission type on "Radiator", and anything
written below the lower limit is snapped straight back within seconds.
Setting `select.<device>_zone_1_end_heating_mode_emission_type` to
"Underfloor Heating" switches the range to 25 to 55°C — confirmed on real
hardware, accepted over Modbus, no fault, no other parameter bit
disturbed (the "high/low" bit itself is derived from it and can't be
written directly). With radiators that only changes the allowed
setpoint range, which is the point: the plan can run genuinely low on
mild days. "Lowest flow °C" in the form defaults to 25 accordingly.

The house panel at the top of the tab shows room, target (−/+), flow
setpoint (commanded, what the unit has, actual outlet/return water),
heat pump state, what the plan needs now with its predicted COP, and the
24-hour plan chart. With no flow entity the zone falls back to on/off
control at whatever the unit's own setpoint is.

### Rooms with their own radiator valve

A room can be held at its own target by a smart radiator valve (any
`climate.*` entity), say a bedroom kept at 16 °C in a 20 °C house. Add it under
Space heating settings, "Rooms with their own valve": the valve, the room's
sensor, and optionally a wall thermostat that sets the target. − and + on the
GridWarm page write to that thermostat.

- The valve's own sensor sits beside the radiator, so its setting is shifted by
  however much it differs from the room sensor (-2 to +5 °C at most).
- If the room sensor is unavailable, or hasn't updated for 2 hours, the valve is
  set to the target itself and regulates by its own sensor.
- It never starts the heat pump: a cold room waits for the next run. It can't
  cool a room either.
- Nothing is written while GridWarm is Read only, or to a valve that is off.
- The room isn't part of the house temperature unless you add it there too.

### Hot water, scheduled not timed

The dashboard's hot water zone (⚙️ Hot water settings on the GridWarm
tab) replaces the heat pump's fixed DHW timer. The unit's own hot water
logic is left alone — it still heats to its setpoint and still only
starts a run once the tank has dropped its start hysteresis (dT5_ON)
below it, both read live. GridWarm only decides *when the DHW circuit
gets power*:

- **One window a day, the cheapest.** Every tick it scores each of the
  next 48 half-hours by electricity price divided by the COP it expects at
  the DHW flow temperature (setpoint plus a margin) in that slot's
  forecast outdoor temperature, and picks the cheapest contiguous window
  of the configured run length that finishes before the deadline. On a
  cheap-rate tariff that's overnight; on a flat one it's the warmest part
  of the afternoon. A window only starts when there's something to heat
  (the tank is below the unit's own start point) or the daily guarantee
  is up — otherwise a flat tariff would run it back to back. Once a
  window starts it's committed, so a re-plan can't abandon a half-done
  run.
- **Ready by.** The tank is heated to its setpoint before each ready-by
  time (default 06:30), in the cheapest window before it. Outside that,
  it's only topped up if the sensor falls below 25°C: the tank
  stratifies, so a cool sensor still leaves showers at the top. A floor (default 20°C, effectively off) forces
  a run regardless of plan; a maximum interval (default 24 h) means a
  window can't be postponed for ever chasing a cheaper tomorrow.
- **It learns your usage.** While the tank isn't heating, any temperature
  drop beyond its standing loss is hot water being drawn; that energy is
  logged against the half-hour of the day and blended into a learned
  daily profile (20% per day, like the house-load profile). The plan then
  finishes a run before the first expected draw-off of the day, and skips
  a window entirely when the tank already covers what's expected before
  the next chance. The panel shows how many days it has learned from.
- **Free electricity hours.** EDF Flextras hours you've booked (and
  Power Perks / Sunday Saver windows) are read from the integration's
  free-session entities and priced at 0p in the plan, so the heating
  plan pre-heats to the top of the comfort band and the hot water run
  lands in them whenever they're within reach.
- **Legionella.** Once a week (configurable) the run that would happen
  anyway becomes a pasteurisation cycle: GridWarm raises the unit's DHW
  setpoint to 60°C, keeps the circuit powered until the tank has held
  60°C for 60 minutes, then restores the setpoint (even if paused
  mid-cycle). It notes whether the immersion helped. A cycle that can't
  finish in 5 hours is abandoned and retried next window. The unit's own scheduled disinfection (set on its wired controller; it
  runs the immersion for hours) is cancelled by GridWarm whenever it
  starts on its own. Turn its schedule off too, on the wired controller:
  Domestic hot water → Disinfect → Off.
- **Keep the unit's top-up margin small.** The unit only heats once the
  tank is dT5_ON below its setpoint (10°C out of the box). Set it to
  about 2°C on the unit; GridWarm decides when.
- **The unit's own timer.** There's no Modbus register for it, so it
  can't be deleted from HA — turn it off on the wired controller if you
  can. If it fires anyway, GridWarm watches the DHW switch live and puts
  it back within seconds, so the timer becomes irrelevant.

The switch GridWarm uses is the DHW circuit's power switch, the one the
unit's timer drives. Never the "forced tank heating" switch, which fires
the immersion heater on this unit (see below).

### Active control (hot water tank or space heating)

A zone can set `control_entity` to a switch that turns the heat pump's
heating of that zone on or off — a tank's force-heat switch, or the unit's
own space-heating power switch — and GridWarm will then actually command
it each tick based on its own plan, instead of just predicting. This is
**off unless `control_entity` is set** (in `apps.yaml`, or the dashboard
form's "Heating switch to command") — nothing else about GridWarm changes
behaviour just because this exists.

On top of that, there's a global master switch — the **READ-ONLY / ACTIVE**
toggle on the GridWarm tab (`input_select.gridlock_gridwarm_mode`, auto-
created, defaults to `READ-ONLY`). Nothing gets written to any
`control_entity` unless this is explicitly switched to `ACTIVE`, regardless
of what's configured in `apps.yaml` — a config mistake or an old file
lying around can't silently start controlling hardware on its own. Both
this and each zone's own pause helper have to say "go" for a write to
actually happen.

Use a dedicated "force water tank heating" override built into your heat
pump's own integration for exactly this, if it has one — **not** the
tank's main DHW power/enable switch, which may also gate other internal
functions you don't want interrupted (e.g. anti-legionella disinfection
cycles).

**Test it manually before ever setting `control_entity`, and don't trust
naming or upstream documentation alone.** On the Midea-based "Heatpump
Controller" ESPHome integration this session was built against, the
seemingly obvious candidate — `switch.<device>_forced_water_tank_heating`,
a register [the project's own example automations](https://github.com/Mosibi/Midea-heat-pump-ESPHome)
use for exactly this kind of external control — turned out on real
hardware to trigger the resistive backup/immersion heater instead of the
heat pump compressor (confirmed by a massive power draw with the
compressor never engaging). The register name and the upstream project's
own documented usage both suggested otherwise; neither was reliable
enough on their own. Before enabling this, go to Developer Tools →
Actions in Home Assistant, call `switch.turn_on` against your candidate
entity, and confirm the compressor actually runs and power draw looks
like a heat pump, not a resistive element, before adding it to
`apps.yaml`.

Two safety bounds apply on top of whatever the plan wants, both biased
toward heating rather than withholding it (commanding heat on is always
the safe failure mode here). Their defaults differ by zone kind:

- `control_safety_min_temp` — a hard floor; heating is forced on below
  this regardless of the plan, full stop. Default 45°C for a tank, 16°C
  (a frost/comfort floor) for a room.
- `control_max_off_hours` — caps how long this can hold heating off
  continuously. Default 6 for a tank: GridWarm has no visibility into
  the heat pump's own internal cycles (anti-legionella disinfection in
  particular) — better to occasionally heat "unnecessarily" than risk
  silently suppressing a safety cycle for an extended, indefinite
  stretch. This is a conservative margin, not a confirmed interaction —
  the disinfection function itself is never touched by this feature at
  all, but whether it can still run its own schedule while this switch
  holds heating off hasn't been verified against real hardware
  behaviour. Default 0 (no cap) for a room — there's no hidden cycle to
  protect, a mild day legitimately needs no heat, and the floor above is
  the safety net.

### Heat pump preconditions (`control_requires`) and the read-back check

A heat pump controller has installer-level settings that silently
override its own power switch — no fault code, no log line. Found on real
hardware (the Midea "Heatpump Controller"), both costing an afternoon of
history digging:

- **"Supports room thermostat" ON** (`parameter_setting_1_supports_room_thermostat`)
  hands heating on/off to the unit's thermostat terminals. Any write to
  the zone 1 space-heating switch is accepted and then reverted by the
  unit within about three seconds. The sibling "room thermostat" bit is
  only the thermostat *mode* sub-option and is not the gate.
- **Weather compensation ON with a curve below the unit's minimum**
  (`weather_compensation_zone_1`): the default user curve asked for a 25°C
  flow at 13°C outdoors, under the unit's own 35°C radiator minimum, so it
  sat in "Heating / Idle" with only the external pump relay energised and
  never started the internal pump or compressor. Off, the fixed zone 1
  flow setpoint applies and heating starts within about 90 seconds.

So a zone can list preconditions — entity plus the state it must be in —
checked before every write. While any is unmet nothing is written (the
unit would ignore it anyway) and the zone shows **⛔ Blocked** with the
reason and a one-click **Fix** button per unmet item (confirm first: it
changes a setting on the unit itself; GridWarm re-checks on its next
tick). The dashboard zone ships with the two Midea gates above plus
"operational mode must be Heat" as its defaults; edit or add rows in the
form. In `apps.yaml` it's a list under the zone:

```yaml
control_requires:
  - entity: switch.loft_heatpump_controller_parameter_setting_1_supports_room_thermostat
    state: "off"
  - entity: switch.loft_heatpump_controller_weather_compensation_zone_1
    state: "off"
```

Independently of that, every controlled zone gets a **read-back check**:
if the switch GridWarm last commanded now reads the opposite, the zone
shows **⚠️ Reverted**, the command is re-sent each tick, and one
notification explains what to look at — so an overridden switch can't
masquerade as "heating on". Once the cause is found, add it as a
precondition so it's caught up front next time. (Only a definite
opposite reading counts: an unavailable controller mid-reboot isn't a
rejection.)

A zone's `heating_entity` is normally read as "on" means heating; set
`heating_entity_state` to another word to read a text sensor instead —
the Midea controller's own `active_state` sensor says "Heating", and
unlike its compressor flag isn't also on during a hot water run, so it
doesn't mislead the model's learning.

A real HA helper, `input_boolean.gridlock_gridwarm_control_<zone name>`, is
auto-created as a manual pause switch — flip it (from Settings → Helpers,
or the Pause button next to the zone's Control status on the GridWarm tab)
to instantly stop GridWarm touching the switch and hand control back to the
heat pump's own normal logic. Every command GridWarm actually sends is
also visible in the Log tab, same as every other decision it makes.

**Watch it closely for the first day or two** — confirm hot water is
actually available when needed and the house is warm when it should be,
and pause it immediately via the helper above if anything looks wrong.

### Heat pump diagnostics (`gridwarm.diagnostics`)

Off unless configured. GridWarm tab, "Heat pump activity" card shows
four things for every watched entity:

- **Temperature vs activity** — every temperature entity (outdoor
  ambient, room, tank) charted as a line over the last 24h, with every
  on/off activity timeline (below) aligned on the exact same time axis,
  so "it got cold, then the compressor kicked in" reads as one glance
  instead of separate disconnected views.
- **Live status** — its current value right now, at a glance.
- **Activity** — a timeline of exactly when it turned on/off (or changed
  between any other states) over the last 24h, built from history pulled
  every 30 minutes. Answers "when did it heat", "when did DHW come on"
  directly, rather than a flat list of raw states with no sense of
  duration. An entity that never changed in the window (most of a raw
  Modbus dump — capability flags, reserved bits) doesn't get a timeline
  row, to keep the noisy ones from drowning out the ones that actually
  did something; a numeric sensor with no temperature unit (voltage,
  frequency, wifi signal) is dropped from both this and the temperature
  chart, since a session log of every distinct reading is just noise and
  it isn't a temperature either — its current value still shows in Live
  status above.
- **External commands detected** — a live HA event-bus listener catching
  any real service call touching a watched entity — a genuine external
  command, from an automation, a script, or someone in the UI, with the
  actual service and value. The point is telling "something externally
  commanded this" apart from "the device is just reporting its own state"
  without manually exporting and reading a raw HA logbook CSV — confirmed
  useful against a real mystery `number.set_value` call this way, on an
  entity GridLock had never touched.

Two ways to choose which entities to watch, and they combine if both are
set:

- **`entity_prefix`** (easiest) — watches every entity, in any domain,
  whose entity_id contains this substring, re-checked on every 30-minute
  poll so an entity that appears on the device later (a firmware update
  exposing a new sensor) is picked up on its own, no restart needed. Most
  controller integrations (ESPHome, Modbus bridges, etc.) give every
  entity a shared device-name prefix, so this is usually "the device's own
  name" and nothing more — check Developer Tools > States for what your
  own controller's entities actually share.
- **`entities`** — an explicit list, for a device with no clean shared
  prefix, or to narrow a noisy device (a raw Modbus register dump is
  mostly manufacturer diagnostics — reserved bits, capability flags,
  internal pump outputs — you'll never want flagged) down to just the
  handful you actually care about.

On startup (and after every config reload), GridLock logs exactly how many
entities it resolved and their full list — check the add-on log for a line
starting "GridWarm diagnostics: watching N entities" to confirm your
config actually took effect before checking the dashboard.

## Cold Watch: freeze and cold-house alerts

Alerts only. Cold Watch reads sensors and notifies; it never changes heating, the heat pump, the battery or any
GridLock setting. Off unless apps.yaml has a `cold_watch:` block. Checked every minute.

| Watch | Alerts when | Ends when |
|---|---|---|
| Pipes (`pipe_sensor`) | below 3 C for 20 min; again below 1 C | back above 5 C, or the sensor stops reporting (says so) |
| Frost tonight | from 18:00, the hourly forecast low before 09:00 is below -2 C (once an evening, normal priority) | - |
| Cold house (`rooms`) | any room below 12 C for 30 min, with its cooling rate over 3 h and hours until 10 C | every room 1 C above the limit, or the cold room's sensor stops reporting (says so) |
| Power cut | the same, at 14 C, while the grid status isn't `on_grid`, with the battery SoC | as above; the grid coming back lowers the limit to 12 C |
| Heat pump frost protection | its anti-freezing flags are on for 30 min (every start and stop goes to the logbook) | the flag goes off, or the controller stops reporting it (says so) |
| Heat pump controller offline | unreadable for 15 min while it's below 2 C outside | back online, or 4 C or warmer outside |

A sensor that's unavailable, or hasn't reported for 6 hours, counts as offline. If the only sensor a watch has is
offline for an hour (the pipe sensor on a cold night, every room), a "blind" message says so rather than going quiet.
Real risks are sent as iOS time-sensitive; each alert carries a tag, so its follow-ups ("back to 5.2 C") replace it
on the phone. Every alert also goes to the HA logbook as "GridLock Cold Watch".

```yaml
  cold_watch:
    pipe_sensor: sensor.climate_sensor_w100_temperature   # the coldest spot with pipes
    pipe_name: Garage
    rooms:                     # default: GridWarm's room zones
      - { name: Bedroom 4, entity: sensor.bedroom_4_qing_thermo_temperature }
      - { name: Downstairs, entity: climate.smart_thermostat_x }   # climate: current_temperature
    outdoor_entity: sensor.openweathermap_temperature   # default: GridWarm's external_temp_entity
    weather_entity: weather.forecast_home    # for the frost forecast; default: any that serves hourly
    grid_status_entity: sensor.sigen_plant_grid_connection_status   # default: the discovered one
    soc_entity: sensor.sigen_plant_battery_state_of_charge          # default: sigen_soc
    # heatpump_prefix: loft_heatpump_controller   # default: gridwarm.diagnostics.entity_prefix
    # notify: notify.mobile_app_yourphone         # default: the dashboard's phone
    # Thresholds (defaults shown): pipe_alert_c 3, pipe_alert_minutes 20, pipe_severe_c 1,
    # pipe_clear_c 5, frost_forecast_c -2, frost_warn_time "18:00", room_alert_c 12,
    # outage_room_alert_c 14, room_alert_minutes 30, room_clear_margin_c 1, rate_window_hours 3,
    # rate_target_c 10, antifreeze_alert_minutes 30, hp_offline_minutes 15, hp_offline_outdoor_c 2,
    # stale_minutes 15, blind_minutes 60
```

Cold Watch sends to the phone even with the dashboard's alerts switch off; with no phone set it uses HA's
persistent notifications. Server shutdown in a power cut isn't part of it.

## Rota Watch: UK rolling power cuts

In a national electricity shortage the UK can order rolling power cuts
("rota disconnections"). Every home is in a lettered block (A to U, printed
on the electricity bill) and blocks are cut in turns, usually about 3 hours
at a time. Rota Watch gets the house ready for that. It is a sibling of
Storm Watch with one key difference: the grid comes back between blocks, so
Rota Watch never stands down because the battery "already covers one block".
It tops the battery back up to full every time the grid is on, so it is full
before every block.

### What turns it on

- `sensor.readiness_uk_power` reading `fail` (rolling or rota power cuts
  announced in the news), or
- `sensor.readiness_national_grid` reading `fail` (an Elexon demand control
  warning, the step before rota cuts), or
- the manual switch `input_boolean.gridlock_rota_watch` (created by the
  add-on's HA package).

A `warn` (gas deficit, tight supply or margin warnings) does nothing: it is
only a supply warning. The trigger entities are configurable with
`rota_watch_entity` (one entity, a list, or `{entity, states}` items; the
trigger state defaults to `fail`). A missing entity is a warning in the log
at start-up and is skipped, never a crash. The block letter comes from
`input_text.readiness_rota_block`, else the `rota_block` attribute of the
trigger sensor, else `rota_block` in apps.yaml.

### What the battery does

While Rota Watch is active and the grid is on, it charges toward
`rota_target_soc` (100%) **at any price**, then holds with **no exports**.
Once full, and while the grid status sensor confirms the grid is on and no
block is under way, the battery also stops discharging, so the grid runs the
house and the battery stays at 100% instead of cycling between 99 and 100%.
Inside a known block, or whenever the grid status is unknown, discharging is
always allowed (a zero discharge limit on an islanded inverter would leave
the house without power). When the inverter reports off-grid during Rota
Watch (normally: our block is off), the battery simply runs the house:
"Rota Watch - Holding (Off-Grid)".

The reserve is sized to one block: the forecast load over `rota_block_hours`
(default 3.5) plus the usual `reserve_margin_pct` margin. It is reported as
"blocks covered" but never used to stand down.

### Block times (optional)

Type the next start time of our block from the published schedule into
`input_datetime.gridlock_rota_next_block` (date and time). While it is in
the future GridLock counts down to it, aims to be full by then, and
pre-heats before it. A block is treated as running from that start for
`rota_block_hours`; once it has ended the time is ignored until a new one is
typed in. Without a block time Rota Watch only keeps the battery full.

### Pre-heating before a block (`rota_preheat`, default on)

Only while Rota Watch is active and a block start is known. In the 60 to
90 minutes before the block (the tank's own estimated heat-up time from
GridLock's hot water sums, plus 30 minutes for the house, kept within that
range):

- **Hot water**: a top-up run to its normal target (the night target, 48 C
  on this house), booked to end when the block starts. The tank setpoint is
  lifted just past the unit's start point if needed, as for the night fill,
  and put back after. It stops when the tank gets there or when the block
  starts, whichever is first.
- **House**: a small boost, `rota_preheat_boost_c` (default 0.5 C) above
  the current target, at no more than the gentle-recovery flow cap (32 C)
  and never above the zone's `flow_max` (38 C) or a warm-up's cap, rate
  limited as usual. It stops when the house reaches the boost or when the
  block starts. With no room reading there is no boost.

Everything else still applies: READ-ONLY mode and the zone pause switches
block it, the minimum on and off times hold, nothing is written to the unit
but its normal switches and setpoints (never an installer parameter), and
the master bedroom is not part of any cold or freeze check.

Set `rota_preheat: false` to switch pre-heating off; Rota Watch then never
changes the heating, and the block itself idles the heat pump only if the
inverter actually reports off-grid (the normal power cut behaviour).

### During the block (and any power cut)

The heat pump idles so the battery runs only the essentials: hot water
waits, and space heating runs only if the house falls to `emergency_temp`
(10 C), then at `emergency_flow` (25 C) until it is back to
`emergency_stop_temp` (12 C). The unit's own frost protection is untouched.
Flexible loads wait as in a power cut. Normal heating resumes when the block
ends: as soon as the grid comes back after going off, 15 minutes in if the
grid never went off at all, or after `rota_block_hours` whatever the grid
sensor says (so an unavailable sensor can't keep the heating idle).

### Status and notifications

`sensor.gridlock_rota_status` reads `Active` or `Clear`, with `reason`,
`summary` (for example "Block G off 17:00 to 20:30, battery full, covers
~10 h"), `block`, `next_block` / `next_block_text` / `block_end_text`,
`minutes_to_block`, `phase` (none, waiting, preheat, block, after),
`target_soc`, `battery_soc`, `battery_hours`, `usable_reserve_kwh`,
`block_kwh`, `blocks_covered`, `covers_block`, `preheat_enabled` and
`preheat_state` (no block time, waiting, heating, done, idling for block,
off). The dashboard shows it in the header next to Storm Watch and on the
Weather and alerts panel.

Phone notifications (the "Important alerts" setting): when Rota Watch starts
and stops, with battery hours and blocks covered; when pre-heating starts;
and 30 minutes before a known block.

### Config (`apps.yaml`)

| Option | Default | |
|---|---|---|
| `rota_watch_entity` | the two readiness sensors, state `fail` | what turns it on |
| `rota_watch_manual_entity` | `input_boolean.gridlock_rota_watch` | manual switch |
| `rota_next_block_entity` | `input_datetime.gridlock_rota_next_block` | next block start |
| `rota_block_letter_entity` | `input_text.readiness_rota_block` | our block letter |
| `rota_block` | none | block letter fallback |
| `rota_block_hours` | 3.5 | length of one block |
| `rota_target_soc` | 100 | battery target |
| `rota_preheat` | true | pre-heat before a known block |
| `rota_preheat_boost_c` | 0.5 | house boost above its target |

## Octoplus sessions (Saving/Power Down + Power Up/Free Electricity)

**Saving Sessions (aka Power Down)** — GridLock auto-joins every
available one the moment it's announced (`check_and_join_sessions`),
since joining itself is always free — no downside to being enrolled.
Actually **force-exporting the battery** during a joined session is a
separate decision, and only happens when the reward is genuinely worth
it: the event's own `octopoints_per_kwh` reward, converted to £ via
`octopoint_value_gbp` (default 0.00125 — Octopus's own published rate
of 800 points = £1), is compared against `export_degradation_cost` —
the same per-kWh cost the rest of the plan already prices battery
cycling against. A low-reward session runs the normal price-optimised
plan instead of draining the battery for a reward worth less than the
wear. Shown as "Saving Session — Not Worth It" in the decision log when
this happens.

**Power Up (aka Free Electricity Sessions)** — a different scheme:
Octopus refunds *all* electricity used during the window, rather than
paying points for reducing usage. GridLock reads and plans around these
once you're enrolled (its baseline sensors feed straight into the plan
the same way Saving Session windows do), but **cannot auto-join them**
— checked directly against the integration's own source: there's no
join service for Power Up events at all, only for Power Down/Saving
Sessions. You have to opt in via the Octopus app each time one's
announced.

## Modes (`battery_risk_profile` in `apps.yaml`)

The planning engine is a linear program, not a greedy heuristic — it
solves the whole 48h horizon jointly. **Mode only changes one thing:
how much it costs, in the maths, to cycle the battery.** Everything
else described below (self-consumption, the on-peak reserve, Storm
Watch, off-grid) works exactly the same regardless of which mode is
active.

That one thing — the **degradation cost** (£/kWh) — is actually two
separate figures per mode, because using the battery for your own load
and selling it to the grid are different decisions with different
real-world stakes:

```
selling is worth it when:  export_rate  >  (import_rate ÷ efficiency)  +  export_degradation
                            ^ what you'd earn      ^ what re-buying that       ^ battery wear
                              selling it now          energy back would cost     cost per kWh
```

| Mode | Self-consumption cost | Export cost | What that means in practice |
|---|---|---|---|
| `eco` | `0.09` £/kWh | `0.25` £/kWh | The *lowest* self-consumption cost of the three — no hesitation to use the battery for your own load. But the export bar is deliberately steep: at typical Octopus Agile/IOG spreads it sits above nearly everything, so in practice the battery almost never sells — not because it's hard-blocked, just because the price rarely clears a genuinely exceptional bar. |
| `balanced` (default) | `0.15` £/kWh | `0.15` £/kWh (same figure) | Self-consumption and export share one moderate bar. Exports happen on the routine good days (the better end of a normal Agile/IOG spread), not just rare outliers, but plenty of marginal days still don't clear it. |
| `max_profit` | `0` | `0.03` £/kWh | No hesitation to self-consume at any spread. The export bar is a small floor — just enough to stop pointless fractional-penny cycling — so almost any genuine arbitrage gets taken. |

Override either figure directly with `battery_degradation_cost`
(self-consumption) and/or `export_degradation_cost` (£/kWh) in
`apps.yaml` if you want numbers in between, or ones based on your own
battery's real replacement cost — check the Forecast tab's battery
health panel for the SoH trend these are meant to be weighed against.

**Degradation only ever governs export and grid-charging decisions —
never whether to use the battery to cover your own load.** That's a
separate, mode-independent standing rule:

> **Whenever the import price is above the cheap-rate threshold, the
> battery always covers your load instead of importing, if it has
> charge above the floor to give — full stop, in every mode, even
> `eco`.** Grid import only steps in when the battery is genuinely too
> depleted to help. This isn't a trade-off the mode dial affects; a
> cheaper-to-import-than-degrade slot still self-consumes rather than
> pull from the grid, because the alternative — importing while a
> charged battery sits idle — was found to make no sense to a real user
> watching it happen.

### How everything stacks together

Several independent mechanisms can all have an opinion about what the
battery should do right now. Highest priority wins; each one either
takes over completely or leaves the decision to the level below it:

| Priority | Mechanism | Overrides mode entirely? |
|---|---|---|
| 0 (highest) | **Main fuse load management** | Yes, while other loads leave too little headroom: the charge rate is throttled (or paused) to stay under the main fuse, whatever else is active. |
| 1 | **Off-grid**, confirmed by the inverter's own grid-connection sensor | Yes: no grid to trade against, so price and mode stop mattering: self-consumption only, never charging or exporting. During Rota Watch it shows "Rota Watch - Holding (Off-Grid)", during Storm Watch "Storm Watch - Holding (Off-Grid)"; the outcome is the same. |
| 2 | **Rota Watch** (UK rolling power cuts announced, or its manual switch) | Yes: charges to 100% at any price and holds, no exports, and keeps topping up between blocks. Never stands down while active. See "Rota Watch" above. |
| 3 | **Storm Watch**, while active *and* the battery doesn't already have enough banked for the estimated outage | Yes: charges toward target only at or below `cheap_rate_threshold`, otherwise holds (battery still runs the house, no exports); never buys at the peak rate. Stands down (falls through to normal planning) once the reserve genuinely covers the estimated outage. |
| 4 | **Saving Session** (a joined Octopus event) | Only when the reward is actually worth it: forces export regardless of mode if the session's points-to-£ value beats the export degradation cost; otherwise falls through to the normal plan (see "Octoplus sessions" above). |
| 5 | **EV Protection**, while your EV is charging concurrently | Partially: blocks battery discharge to the house (so it doesn't fight the EV for the shared circuit) and switches to "Command Charging (PV First)" so any solar still reaches the house; doesn't touch export decisions elsewhere in the plan. |
| 6 | **On-peak reserve** | Not an override as such: a standing constraint the mode-driven plan always has to satisfy: enough SoC must survive to reach the next cheap slot without hitting the floor, crediting any solar surplus expected before then. |
| 7 (baseline) | **Mode-driven plan** (the table above) | This is what runs when nothing above is active: CHARGE in cheap slots, self-consume on-peak (always, per the standing rule), export when the mode's own degradation maths says it's worth it. |

## Other config knobs worth knowing about (`apps.yaml`)

- `reserve_margin_pct` (default `0.15`) — extra slack the on-peak
  reserve holds back on top of the bare forecasted load for the rest
  of a peak stretch. The plan re-solves every 5 minutes and can't
  claw back charge an earlier slot already sold — raise this if
  you're seeing more Bypass than expected; lower it toward 0 to
  squeeze closer to the theoretical maximum if your load is very
  predictable.
- `target_daily_net_cost` (balanced mode only, unset by default) —
  once today's cumulative real grid cost drops to/below this figure,
  stop exporting for the rest of today.
- `floor_soc` (default `0`) — reserve the plan won't discharge below,
  even if profitable.
- `min_export_pct` (default `5.0`) — smallest export block worth
  bothering with, as a % of battery capacity; a whole contiguous block
  below this gets dropped back to self-consumption, but a genuinely
  good window is never split up to satisfy it.
- `cheap_rate_threshold` (default `0.10`) — import rate at/below which
  a slot counts as "off-peak", both for pacing self-consumption toward
  the next cheap window and as the hard floor for grid-charging.
- `storm_watch_entity` / `storm_watch_target_soc` — MeteoAlarm-driven
  override, also set off by a planned SSEN interruption for your postcode
  or the manual switch: charge toward target only while the import rate
  is at or below `cheap_rate_threshold`, otherwise hold (the battery still
  runs the house, no exports). It never buys at the peak rate: if the
  warning comes after the cheap window, the outage gets what's in the
  battery.
  Stands down instead if the battery already has enough banked to
  cover the estimated outage — SSEN's own estimated restoration time
  when the trigger is a planned SSEN interruption, otherwise `storm_fallback_hours`
  (default 10) — in which case the normal plan runs as if there were no
  storm at all (still shown as "Active", it just isn't overriding
  anything for that slot). No safety margin added on top of the
  estimate: exactly enough is treated as enough, by design. Rota Watch
  (UK rolling power cuts, see its own section) uses the same override but
  never stands down, and comes before Storm Watch when both are active.

  `sensor.gridlock_storm_status` publishes the actual numbers behind
  this decision — `estimated_outage_hours`, `expected_load_kwh`,
  `usable_reserve_kwh`, `reserve_sufficient` — since "why is it still
  charging at 90%?" has no answer otherwise: on a cheap rate Storm Watch
  charges toward `storm_watch_target_soc` regardless of *current* SoC unless the
  reserve already covers the *estimated outage*, and a high SoC doesn't
  automatically mean it does (a long fallback window, or an
  over-estimated learned load profile, can both push the required
  reserve above what even 90%+ provides).
- `ssen_postcode` — enables SSEN Power Track outage polling directly
  (no HA sensor needed); leave commented out to disable it. Use your full
  postcode (`GU7 2AB`): SSEN lists every postcode a job affects, and a full
  postcode matches only yours. A sector (`GU7 2`) still works but matches
  every street in it. Only planned interruptions turn Storm Watch on: an unplanned fault on this supply has
  already cut the power (off-grid handling takes over), so one seen while
  the grid is on is someone else's cable.
- `grid_connection_status_entity` — Sigenergy's own "grid connection
  status" sensor (auto-discovered off the same device as `sigen_mode` if
  not set). Overrides EVERYTHING else, including Storm Watch, the moment
  the inverter reports actually being off-grid: forces Maximum Self
  Consumption and stops planning against a grid that isn't there. Storm
  Watch is a prediction (SSEN outage feeds, weather alerts); this is a
  direct hardware confirmation, so it takes priority when both fire for
  what's probably the same real event. Shown as its own pill in the
  dashboard header once discovered.

See the fully-commented `apps.yaml.example` shipped in the add-on
image for every option, including hardware entity overrides and the
tariff-comparison block.

## Troubleshooting

- **Dashboard looks frozen / plan hasn't updated in a while** — check
  the add-on's own Supervisor log (Info page → Log tab) for
  `Excessive time spent in callback` warnings. AppDaemon runs this app
  on a single worker thread; if a tick genuinely hangs, nothing after
  it (including the next scheduled tick) can run until it clears.
  Restarting the add-on recovers immediately; if this happens
  repeatedly, it's worth reporting with the log excerpt.
- **A field in Discovered Entities has a red dot** — either the
  integration it depends on isn't set up yet, or discovery guessed
  wrong. Set the matching `*_override` key on this add-on's
  Configuration tab, or the equivalent key in `apps.yaml` directly.
- **Plan shows "⚠️ Bypass"** — this means the battery is genuinely at
  its floor with grid import needed to cover load that slot, not just
  that SoC happens to be low — a slot that fully covers load from the
  battery with zero grid import is the reserve mechanism working as
  intended, not a Bypass condition.
- **A `!secret` tag in `apps.yaml` breaks everything** — see the note
  under First start above; use literal values here instead.
