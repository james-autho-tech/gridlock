# Changelog

## 3.103.0 - 2026-12-29

### Phone
- No page scrolls sideways: wide tables show the main figures on one line, tap a row for the rest
- Plan: shorter summary, half-hours line up under each step, mode comparison folded away
- Billing report: each bill is a card on a phone, print layout unchanged
- Charts: last date label no longer cut off

## 3.102.0 - 2026-12-29

### Phone
- New layout under 700 px wide: tabs along the bottom (Now, Plan, Heat, Money, More) and a one-line header
- Now: what the battery is doing and until when, the house, the next 48 hours, prices, cars
- Plan: the 48 hours as steps with their cost; tap one for its half-hours. The full table, CSV and Eco / Balanced / Max profit are here
- Heat: why it's running or resting, bigger target buttons, last and next 24 hours
- Other pages: nothing runs off the side, wide tables keep their first column, buttons are at least 44 px tall
- Desktop layout unchanged

### Fixed
- Overview: the plan cost said 24h but was for the whole 48 hours
- Billing: "1e-9 days from the smart meter" when there were none, and the plan accuracy date is DD-MM-YYYY
- GridWarm: no longer says the house is 0.0 °C when the room sensor has no reading

## 3.101.0 - 2026-12-20

### GridWarm
- New: rooms with their own radiator valve. Each is held at its own target, with one line on the page: temperature, target with − and +, and what the radiator is doing
- The valve's setting allows for its own sensor reading differently from the room
- Never starts the heat pump: a cold room waits for the next run
- No room reading for 2 hours: the valve holds the target by its own sensor
- Set up under Space heating settings, Rooms with their own valve

## 3.100.2 - 2026-12-19

### GridWarm
- Hot water: a run forced by the tank's safety floor now heats to at least 40 °C (stopped at 30 °C before), still ending after 60 minutes at most
- Removed the 7 °C gap while the pump is above its lowest speed: it never brought the pump back to 29 Hz after a burst

## 3.100.1 - 2026-12-17

### GridWarm
- Fixed: after one of the pump's own 5 minute bursts it could stay at a faster speed for hours. The setting no longer chases the water through a burst
- The setting stays 5 °C under the water (was 4), and 7 °C while the pump is above its lowest speed, to bring it back down

## 3.100.0 - 2026-12-17

### GridWarm
- Says what it is doing and why: the water temperature it is running at, until when, and the reason
- New bar: how much of the heat replaces what the house loses, and how much warms it
- "Why?" opens the detail: why this temperature, why not cooler or hotter, when it stops, what would change it
- Tiles: water now and where it is heading, how fast the house is warming, when it reaches target. The pump's own setting is now small print
- Removed from the target tile: the night temperature and drift lines, which no longer apply to steady runs

## 3.99.2 - 2026-12-17

### GridWarm
- The schedule, cost and battery plan now use the steady run itself (lowest speed, then rest). They used the old low-flow plan, which left the battery expecting too little heating
- While running, the setting is always the lowest that keeps the pump going
- Too cold for the lowest speed to hold the house: the setting becomes the one steady temperature that covers the heat loss, up to your highest flow
- Fixed: the learned water offset no longer counts steady runs, where the setting follows the water

## 3.99.1 - 2026-12-17

### GridWarm
- Long, steady runs: the compressor stays at its lowest speed for hours instead of stopping every hour or two
- The flow starts at the lowest setting and follows 4 °C under the water as it warms, so the pump neither speeds up nor shuts off. Water never above 50 °C
- Runs from the moment the house is below target until it is 0.5 °C above, then rests
- Works out the water temperature your radiators can hold at the pump's lowest output
- Fixed: with the house below target the plan asked for 1 °C less flow than allowed
- Safety stop: after 24 hours without the house getting warmer, back to the plan

## 3.99.0 - 2026-12-16

### GridWarm
- Learns how much heat a flow setting really delivers: the water averages above its setting because the pump can't turn down far enough. Replayed over 8 days, the average miss falls from 21 to 3 kWh a day
- Electricity and cost use the heating COP from the pump's own meters
- Schedule shows the expected runs and rests, and the hours the pump will really run
- Trust check allows for the plan letting the house cool or warm
- Flow limits unchanged: never above the maximum you set

### Short cycling
- Fixed: a tank at its safety floor was heated for a few minutes, then switched off. It now gets a proper run: 10 °C above the floor, or 60 minutes
- New check on the GridWarm tab: starts, typical and shortest run over 24 hours
- Alert, at most once a day: 3 or more runs under 10 minutes, or 4 starts in an hour

## 3.98.6 - 2026-12-14

### Overview
- Price sign: prices of 100p or more (or negative) shrink to fit the sign

## 3.98.5 - 2026-12-14

### Overview
- Price sign and pump screen drawn as plain SVG text, each line fitted to its strip of the face: no CSS 3D, no measuring the page, shows in every browser

## 3.98.4 - 2026-12-14

### Overview
- Price sign and pump screen placed from the picture's layout size and re-placed whenever it changes size: no more blank or shrunken sign in a zoomed or resized panel

## 3.98.3 - 2026-12-14

### Overview
- Price sign and pump screen drawn onto their faces in true perspective: no text spilling over the edges or overlapping
- Cheap rate's start time on its own line under the price

## 3.98.2 - 2026-12-14

### Dashboard
- A page left open reloads itself after an add-on update, instead of drawing new data with old code (the price sign showed blank)

## 3.98.1 - 2026-12-14

### Overview
- Price sign bigger and turned to face you, numbers readable
- Phones: picture cropped to the station so it fills the width; the six figures in a grid under it

## 3.98.0 - 2026-12-14

### Overview
- Power-flow picture is now a forecourt at night: solar panels on the canopy roof, the shop is the home, the car at a pump-style charger, battery cabinet, heat pump by the shop, grid pole
- Live price sign: price now, cheapest coming rate and when, export price
- Pump screen: the car's charging rate and cost per hour, or the next cheap time

## 3.97.2 - 2026-12-14

### Heat pump COP
- One sentence first, one row of figures: 7 days, 30 days, season, year, saved against gas
- Day chart (heating COP, hot water COP, outside temperature) beside the weather chart; low-flow days (30 °C or less) shown in green
- Years box is now the total row of the months table; COP bars inside the table
- Days table and settings folded; settings labels above their boxes
- Removed: months bar chart, duplicate days bar chart, empty "same month last year" column

## 3.97.1 - 2026-12-14

### GridWarm
- Trust panel: last week's heat adjusted to tomorrow's weather before comparing with the plan
- Schedule: room readings no longer overlap at the now line or clip at the end

## 3.97.0 - 2026-12-14

### GridWarm
- Learns the house's free heat (people, appliances, cooking) and thermal mass together from a month of metered heating against the weather
- Learned free heat survives restarts and settings saves; cool-downs stop overriding the fixed loss once the meters have measured it
- Trust panel: free heat row

## 3.96.1 - 2026-12-14

### GridWarm
- Trust panel: COP factor says when it's still the starting value (the meters' COP is beyond what the model allows) instead of claiming it came from the meters

## 3.96.0 - 2026-12-14

### Forecast
- Rebuilt as lanes on one timeline: price, battery plan (charge, hold, use battery, sell), battery %, solar against house use; one sentence and the totals above
- Storm Watch, Rota Watch, SSEN, grid carbon and battery health in one row; full Rota Watch panel only while it's active
- Removed: carbon chart, learned usage chart (house use is the dashed line), separate battery temperature tiles
- Risk profile comparison and cycling protection moved to Plan; EDF perks and saving sessions moved to Tariffs

## 3.95.2 - 2026-12-14

### GridWarm
- Schedule: one heat pump line with labelled Heating, Hot water and Resting blocks (immersion as a red mark), faded for what it did, solid for the plan; legend underneath
- Headline: hours of heating and the share of heat on the night rate (was wrong when one run spanned both rates)
- Trust panel: one verdict line, "What the plan is built on" folded once everything is learned
- Status line: House and Hot water say On/Off/Paused, the heat pump's own state is said once; Compressor tile reads Off when resting; flow tile shows "plan wants" only when it differs

## 3.95.1 - 2026-12-14

### GridWarm
- What the heat pump is doing (heating the house, hot water, resting, defrosting) first on the status line
- One heat pump tile (compressor, water out and back, COP, fault); Plan tile and the separate heat pump row removed (their figures are on the schedule and in the tile)

## 3.95.0 - 2026-12-14

### GridWarm
- Thermal mass learned daily from the unit's metered heating against the day's mean room and outdoor temperatures (was stuck on its 8,000 Wh/°C starting value: low-and-slow heating never lifts the room fast enough for the old run-based learner)
- Run-based thermal mass learner removed
- Trust panel: thermal mass source reads "Learned from the metered heat"

## 3.94.5 - 2026-12-14

### GridWarm
- Schedule now runs from 24 hours ago to 24 hours ahead: what the heat pump did (house heating, hot water, immersion, faded) left of a "now" line, the plan right of it
- Past prices drawn from the tariff's daily pattern (fixed time-of-use tariffs only)
- Separate "last 24 hours" bars under the heat pump removed

## 3.94.4 - 2026-12-14

### GridWarm
- Hot water folded into the schedule: status and pause next to the house, tank temperature and legionella on its schedule row; separate hot water section, zones table, rooms chart and shower list removed when the schedule is shown
- New heat pump row: what it's doing, compressor, flow and return, outside, COP, faults (shows the unit's fault code)
- Last 24 hours as three bars: compressor, hot water, immersion
- One line when something other than GridLock changes the heat pump, list behind a click
- Raw readings, temperature chart and valve bars folded under "All heat pump readings"

## 3.94.3 - 2026-12-14

### GridWarm
- Heating chart replaced by a schedule: price row, house heating and hot water runs as blocks, expected room temperature
- New "Can you trust this plan?" panel: planned heat vs the last 7 days, plus which model values are learned

### Dashboard look
- Overview strip and GridWarm figures fill the whole row, no gap at the end

## 3.94.2 - 2026-12-14

### Dashboard look
- Overview figures in one compact strip: tiles only as wide as they need, smaller numbers and sparklines, cars at the end of the same row

## 3.94.1 - 2026-12-14

### Dashboard look
- Pages use the full window width (no 1240px cap leaving the right side empty)
- Overview: cars and EV planned in their own row with wider tiles, prices and money in one row
- House picture up to 1100px wide

## 3.94.0 - 2026-12-14

### Dashboard look
- New palette: graphite with orange for peak/cost, blue for cheap/export, sage for savings, sand for load
- IBM Plex Sans and Plex Mono, bundled in the add-on (`assets/fonts/`, SIL Open Font License), no internet needed
- Sections separated by hairlines instead of rounded cards; flat bars, no gradients, glow or pulsing
- No emoji, no all-caps labels or pills; action tags in sentence case with a small colour square
- Plan table shading: blue for cheap slots, orange that deepens with price, grey for size
- Engine messages shown without long dashes; smallest text raised to 12px

## 3.93.2 - 2026-12-14

### Changes
- Storm Watch charges only at or below `cheap_rate_threshold`; never buys at the peak rate (the "below 10 h minimum" peak top-up is gone). Not cheap: holds, battery still runs the house, no exports
- `ssen_postcode` / `ssen_postcode_override` accepts a full postcode and then matches only that postcode in SSEN's job list; a sector (`GU7 2`) still matches the whole sector

## 3.93.1 - 2026-12-14

### Fixes
- Storm Watch: unplanned SSEN faults no longer trigger it, only planned interruptions (a fault down the road had it grid-charging at 10 kW on the peak rate)
- Removed the 2 h "fresh fault" rule and `ssen_first_seen.json` tracking (a fault that blipped out of SSEN's feed came back looking new)

## 3.93.0 - 2026-12-13

### Rota Watch (new): UK rolling power cuts
- On when `sensor.readiness_uk_power` or `sensor.readiness_national_grid` reads `fail`, or `input_boolean.gridlock_rota_watch` is on; `warn` does nothing
- Charges to 100% at any price, holds with no exports, tops back up whenever the grid is on; never stands down on "one block covered"
- Once full with the grid confirmed on, the grid runs the house so the battery stays at 100%
- Precedence: main fuse, off-grid, Rota Watch, Storm Watch, then the rest
- Optional block start `input_datetime.gridlock_rota_next_block`: countdown, coverage, pre-heat
- Pre-heat in the 60 to 90 min before a block: hot water to its night target, small house boost within the flow limits; ends at the block start
- During a block the heat pump idles (emergency heat only); resumes when the grid returns or after `rota_block_hours`
- `sensor.gridlock_rota_status`; phone alerts on start, stop, pre-heat and 30 min before a block
- Shown in the dashboard header and Weather and alerts panel
- Config: `rota_watch_entity`, `rota_block_hours` (3.5), `rota_target_soc` (100), `rota_preheat` (on), `rota_preheat_boost_c` (0.5)

### Changes
- Hot water panel shows its run window as "02:00 to 04:30"

## 3.92.2 - 2026-12-11

### Fixes
- Cold Watch sensor attributes replaced, not merged (a stale key from 3.92.0 stayed)

## 3.92.1 - 2026-12-11

### Fixes
- Cold Watch sensor showed no heat pump frost flags (HA drops a nested False): published as on/off/unavailable words

## 3.92.0 - 2026-12-11

### Cold Watch (new, alerts only)
- Pipe freeze: alert below 3 C for 20 min, again below 1 C, all clear above 5 C
- Frost tonight: evening warning when the forecast low is below -2 C
- Cold house: any room below 12 C for 30 min, with cooling rate and hours until 10 C
- Power cut: same alert at 14 C while off grid, with the battery SoC
- Heat pump frost protection logged; alert after 30 min, or controller offline 15 min below 2 C outside
- Sensor offline or silent: alert says so and ends instead of going quiet
- Time-sensitive for real risk, tagged so follow-ups replace the alert; everything in the logbook
- `sensor.gridlock_cold_watch`; opt-in `cold_watch:` block in apps.yaml

## 3.91.9 - 2026-12-11

### Fixes
- Heat pump diagnostics sensor still carried its old bulky attributes after 3.91.8 (state update merged instead of replacing)

## 3.91.8 - 2026-12-11

### Performance
- Heat pump diagnostics data (sessions, temperature series, live status) kept in a state file the dashboard reads, not in sensor attributes: the sensor drops from ~480 KB to a few KB, so HA stops pushing it to every open frontend and the recorder stops warning

## 3.91.7 - 2026-12-11

### Fixes
- Bill sensor stopped updating since 3.91.5 (audit read before it was loaded)

## 3.91.6 - 2026-12-11

### Billing
- Smart charging saving matched to the month before it's paid (EDF pays each month's £5 in the first week of the next): October's was not missing; this month's is expected and counted in the forecast
- Credits show whether they're on the last statement or in the balance for the next one

## 3.91.5 - 2026-12-11

### Billing
- Each day records how GridLock counted it; days counted from sampled power (before 3.91, about 20% high) are never compared with a bill or the meter, and show as "old count" instead of a false £40 gap
- Forecast scales GridLock's own estimate only by days counted the same way
- Past bills: the meter column explains a gap from days with no smart-charge slots on record
- Report links readable on the dark dashboard

## 3.91.4 - 2026-12-11

### Billing
- Smart-charge slot records judged a day at a time (the records have gaps, e.g. 29 Sep to 4 Oct), and the report names the days with none

## 3.91.3 - 2026-12-11

### Billing
- Smart-charge slots kept in their own history (the EDF integration's stored dispatches, the dispatching sensor, EDF's completed dispatches) and used to price half-hours: a peak half-hour in a slot is billed at off-peak. Guessing slots from hourly costs priced October £41 above the bill; November now reconciles to the penny
- Each day's meter cost is the exact half-hour pricing, for the forecast and the bill comparison too
- Report: usage difference per bill and a reconciliation line; peak kWh before the first slot on record is shown with what it could explain
- Half-hourly CSV adds whether slot records reach that half-hour

## 3.91.2 - 2026-12-11

### Billing
- Tariff rates fetched back to the oldest half-hour held, not only the last few days

## 3.91.1 - 2026-12-11

### Billing
- Half-hours priced at the tariff's published rates; a peak half-hour EDF priced at off-peak is marked as a smart-charge slot
- Audit's meter cost from those priced half-hours; usage only judged when every day of the period is costed (no false finding on a part-covered first bill)
- Half-hourly CSV adds tariff rate, billed rate and smart-charge slot columns

## 3.91.0 - 2026-12-11

### Billing
- Import counted from the inverter's grid kWh counters, not grid power sampled every 5 minutes (which ran 15 to 20% above the meter)
- EDF: ledger, statements, tariff and the smart meter's half-hours read every 6 hours, with the integration's API key asked for at the time and never stored
- Next bill: the charge EDF should post for the current period, from the smart meter's priced days, recent days' average and the standing charge, scaled by how the last bill compared with the meter; credits since the last charge and the monthly smart charging saving until it's posted
- Past charges against the meter's figures and GridLock's estimate
- Billing audit: billed kWh against the meter's half-hours, billed standing charge against the tariff, free hours and Power Perks owed against credited, smart charging saving month by month
- Printable billing report (save as PDF) and CSVs: bills, daily, half-hourly, free sessions, credits, smart charging
- Daily bill reconciliation fed from EDF's previous-day cost, past days backfilled from its statistics
- `sensor.gridlock_bill`

## 3.90.0 - 2026-12-06

### GridWarm
- Heating plan anchored to the last hour's average heat delivered, not this minute's: runs were planned about 4°C hotter than needed because the unit cycles at its minimum output
- Radiator output priced against the room as it is, not the night setback target
- Legionella cycle starts only in the night run when hot water is night only, never in a daytime top-up
- Gentle recovery ends 0.2°C above the floor, so it can't flick on and off
- Safety override stays within the flow cap
- COP counters reading at the model's limit are ignored rather than pinning efficiency at 0.8

### Efficiency
- GridLock's own work mode writes no longer trigger a second full run
- Tariff comparison worked out every 30 min instead of every few minutes
- Unused plan_html and compare_html attributes dropped; per-zone forecast data only where it's charted
- State files written atomically; COP ledger saved every 30 min and on shutdown
- Dashboard stops polling while its tab is hidden

## 3.89.1 - 2026-12-06

### GridWarm
- Gentle recovery: the cap is always the current recovery flow cap (a lowered cap applied only from the next catch-up), and it no longer climbs when the house warms slowly; a big room behind big radiators takes its time at the cap. Lifted only below the safety floor
- Recovery settings for the minimum warming rate, step and check interval removed; default cap 32°C

## 3.89.0 - 2026-12-06

### GridWarm
- Learning by trial removed: worth about £2 to £3 a year here, not the complexity
- Hot water draws stay, in their own list: a draw about twice one shower's usual fall shows as "probably 2 showers" (one shower learnt from the last 14 days, 12°C until 5 draws are seen)

## 3.88.0 - 2026-12-06

### GridWarm
- Counts hot water draws (showers, baths) from the tank sensor: a fall of 5°C or more within 20 minutes while the tank isn't being heated; the count restarts each time the tank is heated
- A hot water trial stops on a low tank (below 12°C, 06:00 to 22:00) only if fewer than 3 draws came out of it since it was heated
- Hot water draws on the GridWarm tab: each one's time, how far the tank reading fell and over how long, against the household's typical draw (bigger than 1.5x typical highlighted); 14 days kept

## 3.87.3 - 2026-12-06

### GridWarm
- Hot water trial tank check runs 06:00 to 22:00 only: a low tank late in the evening is refilled by the night run

## 3.87.2 - 2026-12-06

### GridWarm
- Hot water trials stop again if the tank reads below 12°C (near cold mains: the tank really emptied); normal use reads 15-25°C with the showers still hot. Setting back on the GridWarm form

## 3.87.1 - 2026-12-06

### GridWarm
- Hot water trials no longer stop on a low tank reading: the tank sensor reads 15-25°C every day while the showers stay hot, so it can't tell when the water runs short. Changing the hot water target by hand ends the trial instead
- Tank stop temperature setting removed

## 3.87.0 - 2026-12-06

### GridWarm
- Learning by trial: one setting at a time tried a step lower (recovery flow cap, hot water night target), alternating with the old value in 4-day blocks that switch at noon
- Scored on the heat pump's own counters, weather adjusted; kept only if at least 2% better over 2 to 3 pairs of blocks and the house and tank stayed comfortable
- Stops early and goes back if the house stays below its band for an hour or the tank falls below 38°C; a hand change or switching trials off cancels
- Trials and lessons learnt card on the GridWarm tab; phone notification when a trial starts, a change is kept or rejected, or a trial stops; settings under the GridWarm form (off by default)

### Tests
- Engine fixture starts the COP ledger the way the engine does (two COP tests were failing on a bare ledger)
- COP calibration test covers both cases: a run calibrates without the unit's counters, the counters' daily totals do with them
- Night fill test runs without a ready-by (a drawn-down tank otherwise gets a daytime top-up first, by design since 3.76.0)

## 3.86.0 - 2026-12-06

### GridWarm
- Gentle recovery: below the comfort band the flow is capped at 35°C while the house keeps warming; the cap rises 2°C only if it warms slower than 0.15°C/h over 45 min (no cap below the safety floor)
- Settings on the GridWarm tab (on by default); each start, raise and end in the decision log

## 3.85.0 - 2026-11-18

### Phone app
- GridLock's own API for the phone app on port 8098: the dashboard's data and controls, straight from GridLock rather than through Home Assistant
- Every request needs the app key (made on first start, kept in the engine folder); address and key on the Notifications page

## 3.84.4 - 2026-11-16

### Overview
- House view: HOME's line now lands where the house's supply (the violet wire from the battery) goes in, instead of on an upstairs window; its figure sits in front beside the battery's

## 3.84.3 - 2026-11-16

### Overview
- House view: pulses on the car, heat pump and house wires now run out from the battery to them (they were running backwards, into the battery)

## 3.84.2 - 2026-11-16

### Notifications
- EV/PV Bypass and Load Management (main fuse) engaged/cleared no longer go to the phone or HA's notifications; still in the decision log and the add-on log

## 3.84.1 - 2026-11-16

### Overview
- House view: each figure sits beside its own thing with a short line (solar above the roof, grid above the pole, car beside the garage, battery and heat pump in front), not all hanging from the top
- Colour-coded: one colour per thing for its wire, pulses, line, dot and name (solar amber, grid orange importing / cyan exporting, battery green, car blue, heat pump red, home violet), bright when busy
- Cropped to the house, bottom fades out; the shadow layer that showed as dark boxes removed; the car's dot is on the car

## 3.84.0 - 2026-11-16

### Overview
- Power flow is now a proper 3D-rendered house at night (garage with the car, panels on the roof, battery on the wall, heat pump, meter and grid pole), replacing the hand-drawn one
- Live layer drawn exactly over it: wires along the walls breathe while they carry power, glowing pulses glide the way the power goes (quicker for more), figures along the top with leader lines
- The picture and its wire positions come from tools/house/render_house.py (Blender); served cached, about 95 KB

## 3.83.2 - 2026-11-16

### Overview
- House view tidied: drawn larger to fill the width, figures evenly spaced along the top, each leader line bends once under its text and drops straight onto its thing
- Garage has a low pitched roof instead of a flat dark slab

## 3.83.1 - 2026-11-16

### Overview
- House: back roof slope drawn, so the roof reads as a roof instead of the gable wall poking up behind one slope
- New wire from the battery into the house, pulsing with the house's use (the biggest flow wasn't shown at all)
- Car drawn as a parked car seen through the garage door; battery strip breathes while it charges or discharges
- Lighter leader lines; the square ground shadow removed

## 3.83.0 - 2026-11-16

### Overview
- Live power flow redrawn as an angled 3D house at night: panels on the roof, battery on the front wall, car in the garage, heat pump outside, grid on a pole; windows glow with the house's use
- Wires run along the walls to the battery; a busy wire breathes and a soft glowing pulse glides along it the way the power goes, quicker for more power
- Figures along the top (kW, name, status such as "charging 1.2 kW") with thin leader lines down to each thing

## 3.82.1 - 2026-11-15

### Car charging
- The first month the odometer has figures for counts as partial (it started mid-month): miles shown as part, no p/mile, left out of the year's p/mile

## 3.82.0 - 2026-11-15

### Overview
- Live power flow is now a house at the top of the Overview: solar onto the roof, grid and battery on the left, car and heat pump on the right
- Thin cables with small pulses running the way the power goes (quicker for bigger flows); line icons and text labels instead of emoji; battery icon shows its charge

### Heat pump COP
- Years: COP, heat, electricity, cost and what a gas boiler would have cost, per calendar year
- Month by month: chart and table (COP, heating and hot water COP, heat, electricity, average outside, cost, gas equivalent, same month last year)
- Months before GridLock's own record come from the heat pump meters' history in Home Assistant (whole months from install, marked)
- Days older than 400 are kept as part of their month instead of being dropped

### Car charging
- Per car, by month and year: home charging cost, kWh, p/kWh, miles driven (odometer), p/mile, number of charges, and what the car says it added
- Month totals kept for good (the session list still keeps the last 100); months before session tracking estimated from the car's own figure, marked ~
- Needs the car's odometer sensor enabled in Home Assistant (Tesla ships it disabled)

## 3.81.2 - 2026-11-13

### GridWarm hot water
- A hot water run ends once the tank is at its target and the unit has stopped, not at the end of its booked window; the house can heat straight away (a 4 h night run from a cold tank kept the house off for 3 h after the tank was full)
- Decision log calls an ordinary run's setpoint change "Hot water run" / "Run over, setpoint restored"; "Legionella cycle" only for a real one

### Tests
- Engine test fixture sets the COP bookkeeping, so the House zone tests run again (20 were failing since 3.79.0)

## 3.81.1 - 2026-11-09

### GridWarm dashboard
- Heat pump tile and status say what the unit is really doing (heating the house, heating the tank, defrosting, compressor resting) from its compressor and activity readings, not just whether GridWarm has heating switched on
- Per-run COP figures and the "needs a power meter" note removed (COP comes from the unit's meters now; see the Heat pump COP tab)
- COP factor note says it's set daily from the meters

## 3.81.0 - 2026-11-09

### Notifications (new page, System)
- Pick the phone from the dashboard (any notify action HA offers); overrides apps.yaml's `notify_service`
- Important alerts to the phone on/off (Storm Watch, power cuts, off-grid, Axle and saving sessions, loads that won't run, heating commands overridden)
- Evening summary at a chosen time (default 21:00): today's cost, saving, solar and heat pump COP; tonight's battery charge, hot water run and heating setback; tomorrow's solar
- Send a test message from the page; GridWarm warm-ups use this phone unless set separately

## 3.80.0 - 2026-11-09

### GridWarm warm-up
- A thermostat turned up past the warm-up limit (default 20.5 °C) is taken as "I'm cold": the house warms to the limit with the flow capped (default 38 °C) instead of running flat out
- Cap lifted if the house is well below the limit (default 1.5 °C), so a cold house still recovers
- Thermostat set back to where it was after the warm-up (default 3 h) or when the night setback begins; one turned up during the night just runs its hours
- Phone notification when a warm-up starts (with when the house should be warm) and when the thermostat is set back
- Turning the thermostat down is always followed as-is; all settings on the GridWarm tab

## 3.79.0 - 2026-11-09

### Heat pump COP (new tab)
- COP from the heat pump's own heat and electricity kWh meters, day by day, split heating / hot water
- Last 7 days, last 30 days and season so far (SCOP); daily COP chart, COP against outdoor temperature, table of days
- Cost per kWh of heat against a gas boiler (gas price and boiler efficiency editable)
- Allowance for what the unit's meter usually misses: indoor pump while running and standby (editable)
- Share: download an image card or a self-contained web page; optional name, nothing else identifying
- Rebuilt from Home Assistant's history on first start; works with any heat pump that has the two kWh meters set in GridWarm

### GridWarm
- COP model calibrated once a day from the last 7 days of meter totals instead of single runs (which the whole-amp current sensor made unreadable), so predicted COP and planned heat pump kWh match reality
- `sensor.gridlock_cop` with the headline figures

## 3.78.0 - 2026-11-06

### EDF Flextras
- Free hours now booked when they save most: each bookable hour scored by the house's learned use then (heat pump included) times the rate, best hours first, soonest day on a tie
- "At a fixed time" still available from the EDF perks card
- Card previews the hours it would book, with the rough saving, even with no hours to spend yet

## 3.77.0 - 2026-11-06

### EDF Flextras
- Free hours booked automatically: any unbooked Flextras hours go on the weekend days EDF offers, one a day from the chosen time (default 14:00), soonest first
- Booked hours come back as free windows, so the plan charges the battery and runs loads into them
- EDF perks card: free hours left and booked, auto-booking switch and start time; only shown on EDF with Flextras joined
- Flextras booked hours labelled as such in the free windows list (were shown as Power Perks)

## 3.76.1 - 2026-11-06

### GridWarm hot water
- The ready-by top-up only books with over an hour to go: a draw just before the ready-by (the evening's own showers) is left for the night run instead of reheating straight away

## 3.76.0 - 2026-11-04

### GridWarm hot water
- Night-only mode now keeps its ready-by times: once the tank has been drawn down (10 °C or more below the night fill) and is heading under a ready-by temperature, it's topped up before then in the cheapest slot
- The top-up heats only as far as the ready-by needs (unit setpoint lowered for the run, restored after); the night run still does the full fill
- Previously ready-bys only sized the night run, so a morning shower that left the tank just above the 25 °C top-up point meant a cold evening

## 3.75.0 - 2026-11-04

### Solar
- Generation now measured from the inverter's PV energy today counter, not the live PV power reading, which shows 0 in weak light (it missed up to half of a dull day)
- Used for the half-hours sent to Autho Solar, the forecast scoring and Solcast's learned correction; the power reading stands in if there's no counter
- One-off rebuild on update: the last 10 days re-sent to Autho Solar from Home Assistant's history, Autho Solar re-learns the roof, Solcast's correction rebuilt
- Entities tab shows the counter in use; add-on option `pv_energy_entity_override` to pick another

### Fixes
- `grid_connection_status_entity_override` add-on option was never passed to the engine

## 3.74.2 - 2026-11-04

### GridWarm
- Outdoor forecast picked up as soon as the weather entity loads after an HA restart (was held flat for up to an hour)

### Suppliers
- Checked against EDF Energy (UK) 21.0.1 (new `edfenergy_uk` domain): entity ids, rates, dispatches and free-electricity windows unchanged, nothing needed

## 3.74.1 - 2026-11-03

### Dashboard
- Side menu replaces the single row of 12 tabs: Overview, then Energy (Plan, Forecast, Solar), Home (GridWarm, Flex loads, Circuits), Money (Billing, Tariffs) and System (Warranty, Entities, Log)
- On narrow screens it folds into a menu button showing the current page

## 3.74.0 - 2026-11-03

### Flex loads (new tab)
- Smart-plug appliances that need so many hours a day but don't mind when (dehumidifier, heated airer): pick the plug and its power sensor, set hours a day
- GridLock runs each in the half-hours where an extra kWh costs least: cheap night rate, battery energy it already has, or spare solar it would export
- Runs kept to a minimum length (default 1 hour) so compressors aren't cycled; optional allowed hours
- Hours counted noon to noon, so a whole cheap night is one day's choice
- Never runs during Storm Watch, a power cut or an Axle event
- Switching a plug by hand pauses GridLock's control of it until midnight (Resume button on the tab)
- Alert if a plug is on but drawing under 5 W for 30 minutes (tank full, or room already dry)
- Planned running fed into the battery plan; the plug's power is learned on its own, not as house load

### Pricing
- Slots exporting spare solar now price an extra kWh at the export rate given up (was the battery's charge cost); affects GridWarm's battery pricing on sunny days

## 3.73.0 - 2026-11-03

### Solar tab
- Scored half-hour by half-hour, not just on the day total: each forecast's half-hour misses added up as a % of the day, shown on the scoreboard tiles and per day in the table
- Autho Solar's range is checked every daylight half-hour, as well as on the day total
- New "Half-hour by half-hour" chart: any of the last 14 scored days, or today so far, with every forecast against actual generation and Autho Solar's range; hover a half-hour for every figure
- "Closest" ties on the day total go to the forecast with the better half-hours

## 3.72.3 - 2026-11-03

### Fix
- Autho Solar: a restart part-way through a half-hour no longer drops that half-hour's generation reading

## 3.72.2 - 2026-11-03

### Fix
- Tariff and risk profile comparisons now settle the battery back to its starting level at each option's own cheapest rate; rows could look nearly free by running down charge bought on your current tariff (Agile showed 59p/day on 35p to 61p rates)

## 3.72.1 - 2026-11-03

### Fix
- After a restart the first plan ran 5 minutes late and the Agile, EDF GoElectric, SSEN and carbon polls an interval late (up to an hour), so the tariff comparison lost its EDF and Agile rows for the first hour; they now start within a minute, with the first plan after the price polls

## 3.72.0 - 2026-11-03

### Tariff comparison
- Intelligent Octopus Go, Octopus Go, Cosy Octopus and Flexible Octopus now use real published prices and standing charges for your region, fetched hourly from Octopus (both single-rate and four-rate EV tariffs); they replace the hand-typed rows of the same name
- Every row includes a standing charge, so rows compare like for like: Current uses your real one, hand-typed rows without one assume yours and say so
- Hand-typed rows are labelled "your figures"; the hand-typed EDF GoElectric row is dropped while the live EDF rows are available

### Fix
- Risk profile comparison totals now cover the last 28 days shown, and leave out days before 21 October 2026 whose plans used a load forecast about 3x too high
- Solar tab no longer shows "1e-09 readings waiting" when nothing is queued

## 3.71.1 - 2026-11-03

### Fix
- Engine failed to start on 3.71.0 when no Autho Solar state file existed yet

## 3.71.0 - 2026-11-03

### Autho Solar (new Solar tab)
- Optional second solar forecast, on once an Autho Solar API key is saved on the Solar tab
- Sends each completed half-hour of PV generation to Autho Solar, which learns the roof from it; readings queue on disk while it's unreachable
- Every evening at 21:00 records tomorrow's forecast from Solcast, Solcast corrected and Autho Solar, then scores each against actual generation (day error, half-hour error, closest forecast, days inside Autho Solar's range)
- Compare only by default: the battery plan keeps using Solcast
- Use for planning: plans with Autho Solar's median or pessimistic forecast, Solcast fills gaps and takes over if Autho Solar is missing or more than 3 hours stale

## 3.70.0 - 2026-11-02

### Solar forecast accuracy
- Solcast's forecast is now scaled by how the array has actually performed against it: live PV vs the forecast given at the start of each day, learned per hour of day over the last 14 days
- Only ever scales down (capped at 1.0): over-forecasting meant a too-small overnight top-up and a flat battery at the evening peak
- Solar Forecast sensor shows the raw Solcast figures and the learned factors alongside the corrected forecast

### Fix
- Engine dropped into safe mode when a car's charge level was unavailable

## 3.69.2 - 2026-11-02

### Fix
- Hot water: the nightly fill now runs every night the tank is short of the night target, not only once it falls 2 °C below it — a warm evening tank no longer skips the night and goes cold by the next one
- Nightly fill no longer skipped on a "tank can cover tomorrow" usage estimate
- Setpoint for a nearly-full tank's fill is lifted past the unit's start hysteresis (capped at 55 °C) so the unit actually starts

## 3.69.1 - 2026-10-27

### Fix
- Dashboard failed to load in 3.69.0 (a duplicated script helper)

## 3.69.0 - 2026-10-27

### EV-aware planning
- The plan cuts a supplier's smart-charge dispatch to what the car on the charger actually needs (its % and charge limit, at the learned charge rate). The half-hour it finishes in stays cheap; the rest of the dispatch is planned at the peak rate where the published rate was dispatch-adjusted, since the supplier drops it once the car is full. The tariff's own off-peak is untouched
- Car plugged in with nothing scheduled yet: its expected charge is planned into the next cheap half-hours (battery locked alongside it, as live), so the cost forecast includes it
- No Tesla plugged in at home: dispatches are trusted as before
- Learns each car's battery size (energy added per % gained) and charging rate
- Charging sessions are costed at the live import rate: car tiles show what's needed, finish time and expected cost while charging, the last charge's kWh, cost and p/mile, and this month's total
- Any EV charging slot (dispatch or expected) now caps battery charging at `ev_concurrent_charge_kw`, matching live

## 3.68.2 - 2026-10-27

### Fix
- Car tiles no longer show "0.0 kW" for an idle charger

## 3.68.1 - 2026-10-27

### EV
- Overview shows a tile per discovered car: charge %, bar against its charge limit, charging state, charger kW and range
- GridLock no longer starts/stops the car's charging unless **GridLock controls charging** is ticked on that tile (off by default) — a supplier's smart charging through the charger usually runs the car, and two controllers fight
- Saving the EV Charging (Agile) card no longer drops other EV settings

## 3.68.0 - 2026-10-27

### Axle grid events (optional)
- New **Axle grid events** card on the Tariffs tab. Off until an Axle API key (the Home Assistant token from the Axle app, Events Only mode) is saved; removing the key turns it off again
- With a key, GridLock polls Axle's event schedule every 10 minutes (and straight away after saving), notifies on each new event, and shows them on the card
- The plan prices export events at the event payment (£1/kWh by default, editable) and shows the battery exporting flat out through them, so it charges beforehand on cheap rates and keeps enough for the evening rather than importing at peak. Import events make importing free and charge the battery
- Live: during an event GridLock exports (or charges) at full rate itself, matching what Axle commands through the Sigen cloud instead of fighting it. Storm Watch and off-grid still take priority; an event under way is followed to its end
- Plan rows show **AXLE EXPORT** / **AXLE CHARGE**; the API key is never published to Home Assistant

## 3.67.31 - 2026-10-27

### Fix
- A smart-charge dispatch the car has stopped drawing in (charge limit reached, or paused) is priced at the peak rate for the rest of that dispatch: the supplier keeps it planned and the rate sensors cheap, but only bills the cheap rate for time the car actually charges. GridLock had grid-charged the battery at 12 kW after the car hit 80%. Later dispatches and the normal off-peak stay cheap; the dispatch is trusted again as soon as the car draws power

## 3.67.30 - 2026-10-27

### Plan
- Slots where the EV charges and the battery is locked show **EV/PV Bypass** instead of ECO (ECO is self-consumption, with solar and the battery supporting the house). The live status, notification and power-flow note use the same name in place of "EV Protection"

## 3.67.29 - 2026-10-27

### Fix
- The plan now locks the battery while the EV charges, matching live EV Protection: no solar into the battery in those slots, so surplus PV feeds the car instead of being banked. It had shown the battery filling from solar across a dispatch (33% → 70%) while the real battery never moved. Cheap grid charging alongside the car is still allowed up to `ev_concurrent_charge_kw`

## 3.67.28 - 2026-10-27

### Storm Watch
- On a cheap or free rate it tops up toward its target even when the reserve already covers the estimated outage; the "enough banked, carry on" stand-down now only applies when charging would cost the peak rate

## 3.67.27 - 2026-10-24

### Storm Watch
- No longer "charge to 100% regardless of rates": with a reserve short of the estimated outage it tops up only at cheap/free rates, and pays the peak rate only while the battery couldn't cover the next `storm_fallback_hours` (10 h) of normal use; otherwise it holds (exports suspended)
- Reports the cover in hours ("22 kWh — about 21 h of normal use") in its alert, status and `sensor.gridlock_storm_status` (`battery_hours`)

## 3.67.26 - 2026-10-24

### Fix
- Storm Watch ignores an unplanned SSEN fault in the postcode once it has been open 2 h without this house losing power (first-seen times persisted). A fault open since the previous evening had it charging to 100% at the 34p peak rate, sized to the 27 h until SSEN expected to fix someone else's supply. Planned interruptions and weather alerts still count

## 3.67.25 - 2026-10-24

### GridWarm
- Night setback (default on, 16 °C, 22:00–06:00): the target dips across the window and the plan, seeing the morning step coming, warms the house gradually on the cheap rate to within 0.2 °C of the day target by the window's end, held for two hours. Only the band's floor drops overnight; its ceiling stays at the day level so the warm-up isn't squeezed into the last hour
- The Target tile shows the followed thermostat's setpoint (it showed the saved fallback, 19 °C, while GridWarm was using 20 °C), and notes the night setback

## 3.67.24 - 2026-10-24

### GridWarm
- A change to the followed thermostat's setpoint is acted on within 30 s (same watch as dashboard settings), not at the next 5-minute tick

## 3.67.23 - 2026-10-24

### GridWarm
- No fallback room sensor by default (was the unit's Ta). With the unit's Ta flag off, Ta reads a fixed 25 °C, which would look like a warm house and never heat; with no room reading GridWarm uses weather compensation until one returns. The fallback can be left blank in the form

## 3.67.22 - 2026-10-24

### GridWarm
- House target can follow a room thermostat's setpoint ("Take the target from", default Qing's Tado): turn its dial or use its app and GridWarm follows; the dashboard −/+ writes back to it. The dashboard target is the fallback while it's off or unavailable

## 3.67.21 - 2026-10-23

### Battery
- Among equally cheap slots the battery charges early, not in the last one: an EV smart-charge dispatch can end early, and charge already stored covers the evening instead of the peak rate

## 3.67.20 - 2026-10-23

### Fix
- The battery plan gets GridWarm's whole 48 h heating plan, not the dashboard's 24 h view — its second day had no heat pump load at all

## 3.67.19 - 2026-10-23

### Fix
- Heat pump load given to the battery plan was too low every day (planned 0–2.7 kWh, metered 2–9 kWh):
  - Hot water run sized to what it actually heats to (the nightly fill or the legionella temperature), not the unit's own setpoint
  - Hot water run counted whenever one is needed and booked, not only when the unit would start at its own setpoint
  - Space heating electricity uses the lower of the COP model and the week's measured COP

## 3.67.18 - 2026-10-23

### Fix
- Heat pump power (and so the house load GridLock learns with it taken out) falls back to heat output ÷ the COP model when the outdoor unit's V × A is physically impossible against the heat being made. The whole-amp current sensor read 1 A at 5.9 kW of heat, leaving most of the heat pump's draw in the learned house load

## 3.67.17 - 2026-10-23

### Fix
- Run COP is only shown when physically believable (implied Carnot fraction ≤ 0.8); otherwise the tile says per-run COP needs a power meter. The outdoor unit's whole-amp current sensor read 1 A at 5.9 kW of heat ("COP 13.5")
- "Last run" COP read the wrong key and never showed

## 3.67.16 - 2026-10-23

### Dashboard
- COP breakdown on the heat pump tile: this run (or last run), week, month and lifetime. Week/month from the unit's own kWh counters; the run figure is GridWarm's measurement, approximate (whole-amp current sensor)

## 3.67.15 - 2026-10-23

### Fix
- Radiator rating is only learned once the mean water temperature has settled (within 1 °C over 15+ min). From a cold start most of the heat warms the water and radiator metal, not the room; counting it as room output inflated the rating from 27 kW to 41 kW in one run

### Dashboard
- Weekly COP from the unit's own heat-out / electricity-in counters, shown ahead of its COP sensor (a lifetime ratio — 3.66 here — including years of hotter running)

## 3.67.14 - 2026-10-22

### Fix
- End-of-plan battery energy is valued at the horizon's real cheapest rate (capped at the cheap threshold), not the 10p "cheap" threshold itself: at 10p, buying at 6.66p overnight just to hold looked profitable, so 3.67.13 filled the battery the night before a free hour and wasted most of it

## 3.67.13 - 2026-10-22

### Battery
- Energy left in the battery at the end of the 48 h plan is now valued (cheap rate, less losses). Before, a free-electricity hour near the plan's end stored only enough for the last few hours (0.4 kWh); now free energy is stored at the full charge rate

### Hot water
- Free-electricity slots qualify for a run in once-a-night mode (they carry a token 1e-9 rate, which the `<= 0` check missed); a free top-up by day doesn't cancel the night's run

## 3.67.12 - 2026-10-22

### Battery
- End-of-day margin (default 10%, dashboard setting): the plan aims to reach each cheap window with this much left instead of landing on the floor. A margin, not a floor: valued below the peak rate, so the plan charges a little more overnight to keep it but never imports at peak to protect it, and the inverter's discharge cutoff stays at floor_soc

## 3.67.11 - 2026-10-22

### Fix
- Flow-controlled zones heat to the set target: the old forecast "anticipation" nudge (up to +2 °C ahead of a cooler evening) is off for them, since the plan already looks ahead. It had the house heating at 18.9 °C on a 19 °C setting, aiming for 20.1 °C
- When the unit keeps its compressor off for 20 min with the flow well below its start point (its own room sensor satisfied), GridWarm switches the zone off for an hour instead of running the pump for nothing

## 3.67.10 - 2026-10-22

### Fix
- Space heating no longer forces the compressor's minimum output into every heating slot. The compressor bottoms out at ~5.6 kW (29 Hz), the radiators shed that only at ~37 °C, so the plan chased the overshoot from 27 °C to 37 °C overnight. The floor is now what the radiators take at the lowest flow; the unit reaches a low average by running and resting at a low setpoint

## 3.67.9 - 2026-10-21

### Fix
- The tank setpoint found before a run raised it is now persisted; a restart mid-run left the unit at the run's 53 °C instead of putting it back

## 3.67.8 - 2026-10-21

### Hot water
- The nightly run always heats to a fixed 53 °C (new "Nightly run heats to" setting) instead of a target worked out from the ready-by; ready-by times are a prediction only in once-a-night mode
- Daytime top-up threshold back to 25 °C (3.67.7 raised it to 40): a tank that's cool after the evening showers is fine until the night run

## 3.67.7 - 2026-10-21

### Hot water
- Once a night: the tank is heated in one run inside the night window (default 23:00-05:30), sized to still meet the ready-by. Ready-by times no longer start runs at peak
- Outside the night, it only heats if the tank drops below 40 °C (was 25), and then only to the normal setpoint; a low tank within 6 h of the night waits for it
- Draws learned in the hour before a ready-by are the use it's for; they no longer count against it (a 46 °C tank at 19:01 started a peak run for 19:30)
- New settings: "Once a night" toggle and night window

## 3.67.6 - 2026-10-21

### Fix
- The compressor minimum-output learner took "the slowest speed seen so far" as the minimum, so a single hard run (60 Hz, 6.8 kW) was learned as the minimum and the plan, unable to run gentler than 6.8 kW, asked for ~41 °C flow. It now only learns at genuinely low compressor speeds (≤30 Hz)

## 3.67.5 - 2026-10-21

### Fix
- House target −/+ felt unresponsive: the tile showed GridWarm's last-run value, so it didn't change for up to 5 minutes and repeated presses all stepped from the old number. It now shows the saved target immediately (with "applying" until GridWarm catches up), presses accumulate, and GridWarm re-plans within 30 seconds of any dashboard setting change

## 3.67.4 - 2026-10-20

### Fix
- The main fuse bar now reads the grid live like the power flow does; it used the engine's 5-minute figure, so straight after a battery charge stopped it could show twice the current the flow diagram did

## 3.67.3 - 2026-10-20

### Fix
- Circuits tab used its own Shelly list: it still showed the Matter duplicate, and picked up GridLock's own Shelly-count helper as if it were a power circuit; it now uses the same Shelly-integration list as the load learning, and GridLock's own sensors are never treated as circuits

## 3.67.2 - 2026-10-20

### Fix
- Energy flow diagram laid out as sources on the left (solar, grid, battery) and loads on the right (car, home, heat pump)

## 3.67.1 - 2026-10-20

### Fix
- Hot water chart's predicted tank line now heats to the ready-by target rather than the plain setpoint, and the panel names the configured ready-by time (19:30) rather than its half-hour slot (19:00)

## 3.67.0 - 2026-10-20

### New
- Hot water ready-by temperatures: entries like `19:30@45` (at least 45 °C by 19:30). GridWarm predicts the tank at that time from its learned standing loss and usage; if it would fall short, it books the cheapest window before then and heats just hot enough to still be there (the setpoint raised for the run, restored after). Default `19:30@45`; the panel shows the target and why a run is booked

## 3.66.1 - 2026-10-20

### Fix
- The battery plan's house-load forecast was several times too high (around 100 kWh/day for a house using about 30): power sensors reporting in watts — Shelly relays, the Hypervolt EV charger, GridLock's own heat pump sensor — were read as kilowatts, so a light circuit idling at 3 W was learned as 3 kW. All load readings are now unit-aware, in both the load learner and the engine's live readings
- A Shelly relay also added to Home Assistant through Matter was counted as a second circuit; Shelly circuits now come from the Shelly integration's own entity list (a new template sensor in the HA package), with the naming convention only as a fallback

## 3.66.0 - 2026-10-20

### New
- Heat pump gets its own node in the energy flow diagram, taken out of Home like the car; `sensor.gridlock_heatpump_power` now carries the measured draw (outdoor unit V × A plus the indoor pump) for space heating, hot water and defrost alike, falling back to the estimate only without those sensors

## 3.65.4 - 2026-10-20

### Fix
- Energy flow diagram counted the car twice: Home showed the inverter's total load, which includes the EV charger; Home is now everything except the car, which keeps its own node

## 3.65.3 - 2026-10-20

### Fix
- Load management reported itself active ("charge rate reduced to 10 kW", the maximum) whenever site load passed the warning line, even when there was still headroom under the ceiling for full-rate charging; it's now only active, and only notifies, when the charge rate genuinely comes down, and the banner shows the limit against the maximum

## 3.65.2 - 2026-10-20

### Fix
- The SSEN planned power cut notification said "Storm Watch will hold the battery at 100%" before Storm Watch had decided anything; it's now sent after the decision and says what actually happens — usually that enough charge is already banked and the battery carries on as normal

## 3.65.1 - 2026-10-20

### Fix
- Heat-loss learning ratcheted upwards: it compared readings five minutes apart (a 0.1 °C sensor step looked like 1.2 °C/h of cooling) and blended the fit in on every tick, so a house that barely cools was learned as cooling six times faster within a day and the plan scheduled heavy heating. It now learns from whole 3-hour stretches with the heat off, counts rises as well as falls, allows for indoor gains, and blends once per new observation within physical bounds

## 3.65.0 - 2026-10-20

### New
- Hot water and space heating are planned together: the unit heats the tank or the house, never both, and does the tank first — so hot water is planned first each tick and the house plan works around its booked run (no space heat planned in those half-hours, catching up either side). The battery forecast sees the true sequence; the house chart shades the hot water half-hours

## 3.64.1 - 2026-10-19

### Fix
- Reference install's house temperature is the one Tado in the room it's heated for (Bedroom 4), not an average of three; averaging stays available in the settings

## 3.64.0 - 2026-10-19

### New
- The house temperature can be the average of several rooms: every selected sensor that's reporting is averaged, so the house is heated to how it is as a whole rather than its warmest spot; a single sensor remains as the fallback. Defaults to the reference install's three Tado rooms, with the heat pump's own sensor as fallback
- Room picker (multi-select) in the space heating settings; the room tile shows how many rooms are averaged

### Fix
- Default heat-loss starting figure 0.010 °C/h per °C (measured on the reference house from three days of the heating off) instead of 0.035, which had the plan expecting the house to cool several times faster than it does

## 3.63.0 - 2026-10-19

### New
- Guard against the heat pump's own scheduled disinfection: when the unit switches its disinfect on by itself (a weekly schedule on its wired controller, which runs the immersion for hours), GridWarm switches it back off, logs it and notifies — unless GridWarm's own legionella cycle is the one running. On by default; the schedule itself should also be turned off on the wired controller

## 3.62.0 - 2026-10-18

### New
- Hot water panel: the tank's everyday temperature has −/+ buttons on the Tank tile, written straight to the unit's DHW setpoint (40–60 °C; the legionella cycle still goes to 60 °C on its own)
- Tank size is a dropdown of common cylinder sizes in the hot water settings

## 3.61.1 - 2026-10-18

### Fix
- Hot water tank defaults to 250 litres (the reference install's cylinder), so run lengths, thermal mass and the winter target are sized for the real tank

## 3.61.0 - 2026-10-18

### New
- Measured COP: each heat pump run's real efficiency is measured — heat out from the flow meter and flow/return temperatures, electricity in from the outdoor unit's voltage × current plus the indoor pump — over steady running only (first 10 minutes and defrosts skipped). A run of 20+ minutes calibrates the COP model's Carnot factor for your unit: heating runs for the heating planner, hot water runs for the hot water planner. Each measured run is logged, and the latest shows with the learned figures

## 3.60.1 - 2026-10-18

### Fix
- Hot water chart showed the "cheapest slot if needed" in green like a booked run even when the tank needs nothing; it's now a dashed outline labelled as such, and green only marks a run that's due or happening

## 3.60.0 - 2026-10-18

### New
- Low and slow hot water: the unit's silent mode is switched on for each hot water run (capping compressor speed, so the coil runs cooler for the same tank — better COP, quieter at night) and off after; GridWarm only ever switches off what it switched on. Runs are sized at 70 % of full output to suit. On by default, a checkbox in hot water settings

## 3.59.1 - 2026-10-18

### Fix
- Ordinary hot water runs are sized from the tank's actual temperature (heat pump share to its limit, immersion share above, plus 10 minutes) instead of a fixed hour, which cut a cool tank off short of its setpoint — 30 °C to 53 °C now gets about 90 minutes

## 3.59.0 - 2026-10-18

### New
- Learns the compressor's real minimum output: after 15 minutes of steady running, the heat delivered while the compressor sits within a few Hz of its slowest observed speed is blended into the minimum the plan uses (replacing the 2 kW default), so the plan runs at the coolest flow the unit can actually sustain. Shown with the other learned figures

## 3.58.0 - 2026-10-18

### New
- The heating plan knows the compressor's minimum output: each half-hour is either off or a real run (at least the minimum output, or all the radiators can take), so it no longer plans trickles of a few tens of watts the heat pump can't deliver — and the Plan tile's "heats from" time is one it will actually act on. Solved with an 8 s cap and a 2 % optimality tolerance; if the integer solve doesn't finish, it falls back to the continuous plan rather than to no heating

## 3.57.0 - 2026-10-18

### New
- Winter-aware hot water: the nightly run heats hot enough that, after a day of the tank's learned standing loss (against the house, or the outdoors for a loft/garage tank) plus learned usage, it's still above the top-up line by the next night — never below the unit's setpoint, capped at 55 °C (the heat pump's own limit) by default; the setpoint is raised for the run and restored after. The tank tile shows the daily loss and tonight's target when it's above the setpoint

## 3.56.1 - 2026-10-18

### Fix
- Hot water heats once, before the morning ready-by (default 06:30 only), in the cheapest window; by day it only tops up if the tank sensor falls below 25 °C (configurable) — the tank stratifies, so a cool sensor still has showers at the top. Learned usage no longer pulls runs into the afternoon; it still lets a warm tank skip a night it doesn't need

## 3.56.0 - 2026-10-18

### New
- Anti short-cycling: once space heating is switched on it stays on at least 30 minutes, once off it rests at least 20 (both configurable; the safety floor overrides)
- Power-cut mode: with the grid down, hot water is suspended and space heating held off to save the battery — unless the house falls to 10 °C, then it runs at the unit's gentlest 25 °C flow until it's back to 12 °C (all configurable)

### Fix
- The dashboard saved the whole default settings block whenever anything changed, freezing every default into the file so improved defaults (like dropping the hot water forced-run timer) never reached an install that had saved once; it now saves only what differs from the defaults

## 3.55.5 - 2026-10-18

### Fix
- Hot water's "run at least every 24 h" guarantee is off by default: with ready-by times and a small unit top-up margin it added nothing, and as the 24 h ran out it hid the cheap overnight slots and pointed at peak-rate hours instead. The panel only mentions a forced run when one is configured

## 3.55.4 - 2026-10-18

### Fix
- House Plan tile said "No heat needed" whenever the current half-hour needed none, even with heating planned later; it now says "Off now · heats from 23:00" (flow and COP of that slot) or "No heat in the next 24 h"

## 3.55.3 - 2026-10-18

### Fix
- Legionella window sized from the actual tank (heat pump share, immersion share, the hold and a 10-minute margin) instead of a fixed 3 hours

## 3.55.2 - 2026-10-18

### Fix
- Legionella cycle never counted its hold: the tank sensor reads whole degrees and the unit stops just short of its setpoint, so the tank sat at 59 °C for hours while the cycle waited for 59.5. "At temperature" now means within 1 °C, and a big draw-off during the hold restarts it
- A cycle that didn't finish kept the hot water circuit powered past its window (into peak hours) and immediately started another; it now stops when its window ends, restores the setpoint and retries the next night
- Hot water slots on a legionella night are costed at the COP of the higher flow, with the share above the heat pump's own limit (default 55 °C) at COP 1 for the immersion
- The hot water panel said "tank is below 51 °C" when a run was booked for the legionella cycle; it now says why a run is booked

## 3.55.1 - 2026-10-17

### New
- Hot water chart overlays the predicted tank temperature (right-hand axis): heating through the planned window to the setpoint, or 60 °C on a legionella night, then cooling with standing loss and learned usage; legend added

## 3.55.0 - 2026-10-17

### New
- Legionella cycle: once a week (configurable), in the cheapest window the hot water plan picks anyway, GridWarm raises the tank setpoint to 60 °C, keeps the circuit powered until the tank has held 60 °C for 60 minutes, then restores the setpoint. It records whether the immersion heater helped; a cycle that can't finish within 5 hours is abandoned with the setpoint restored and retried at the next window. The setpoint is always restored, even if GridWarm is paused mid-cycle. Shown as its own tile on the hot water panel

## 3.54.1 - 2026-10-17

### Fix
- Hot water no longer waits for the tank to fall 10 °C below its setpoint: that was the unit's own dT5_ON margin. Set it small on the unit (2 °C); GridWarm reads it live and decides when. The panel now calls it a top-up margin, and the fallback when it can't be read is 2 °C

## 3.54.0 - 2026-10-17

### New
- Low and slow, properly: the heating plan now prices heat as a staircase, one step per flow temperature (25, 30 … 50 °C), each at its real marginal COP, instead of two tiers (gentle up to 25 °C flow, then everything at the 50 °C COP). A steady trickle at low flow is now genuinely the cheapest shape, so the plan starts earlier and runs flatter rather than coasting and then doing a block at higher flow
- Sunshine counts: a share of the PV forecast (default 250 W per kW of forecast PV, configurable) is added to the house model as passive solar gain, so sunny days don't get heat they don't need

### Fix
- The COP model had a hard 6.0 ceiling that made 25 °C and 30 °C flow look equally good on mild days; it now uses a parasitic-loss term, so every degree of flow saved is rewarded

## 3.53.2 - 2026-10-17

### Fix
- Hot water panel: the status pill said "tank warm enough" while the tile said a run was due — the pill now follows the hot water plan ("Off — next run 23:00"); the run tile spells out the comparison in pence per kWh of hot water; zero counts no longer show as "1e-9"

## 3.53.1 - 2026-10-17

### Fix
- Battery-plan pricing fell back to a flat battery cost on the first tick after a restart (before the first battery solve), which made "now" the cheapest hot water window on COP alone and committed a run at peak rate; it now falls back to the tariff until the battery plan exists

## 3.53.0 - 2026-10-17

### New
- Hot water "ready by" times (default 06:30 and 18:30): whenever the tank is below the point the unit starts a run at, the run is scheduled to finish before the next of these — a hot tank for the morning, enough for showers by the evening — in the cheapest window before then. The floor now defaults to 20 °C (effectively off); the daily guarantee stays

### Fix
- Nothing saved from the dashboard ever reached the engine: the web UI wrote its settings files under `/opt/appdaemon/apps/gridlock/` while the engine runs from `/config/apps/gridlock/`. The UI now writes where the engine reads (GridWarm settings, hot water settings, EV hours, warranties)

## 3.52.3 - 2026-10-17

### Fix
- The fail-safe watchdog package (`packages/gridlock.yaml`, which also carries the GridWarm mode selector and the engine master switch helpers) was never installed: the Supervisor mounts the HA config at `/homeassistant`, and the start script only looked at two other paths. It now finds it, installs the package and reloads the helpers on start

## 3.52.2 - 2026-10-17

### Fix
- The outdoor forecast was only fetched when a weather entity was explicitly configured, so the auto-detect default (blank) never looked one up — room and hot water zones now always build the forecast, auto-detecting the entity

## 3.52.1 - 2026-10-17

### Fix
- The hourly outdoor forecast never reached the heating plan: AppDaemon returns HA's websocket-shaped service response (the per-entity data sits under "response"), which the engine read as if it were the bare entity dict and found nothing, silently. The model had been holding the outdoor temperature flat all along. It now reads the right shape and logs which weather entity it's using and how many points it got

## 3.52.0 - 2026-10-17

### New
- The heat pump's planned electricity is now a column of GridLock's own plan (`heatpump_kwh`, part of Load): shown as its own series on the Forecast chart, a column in the Plan table and the CSV export, so you can see what the battery plan is being asked to carry for heating and hot water, slot by slot

### Fix
- House and Hot water panels said "Waiting for first tick" for a zone that had decided "off" — a false boolean doesn't survive HA's attribute store; the engine now publishes a plain status word

## 3.51.2 - 2026-10-17

### Fix
- Default outdoor temperature is the heat pump's own outdoor-unit sensor (always present, no cloud), with the weather entity used only for the forecast ahead

## 3.51.1 - 2026-10-17

### Fix
- Weather auto-detection in 3.51.0 called the entity registry with a wrong argument, which was swallowed as "no weather entity found" — the outdoor temperature fell back to the 18 °C placeholder and the plan thought the house needed no heat; it now lists weather entities correctly and logs a lookup failure instead of hiding it
- The hot water panel's projected window is aligned to the tariff half-hours

## 3.51.0 - 2026-10-17

### New
- Weather is auto-detected: the forecast comes from whichever weather entity actually serves HA's hourly forecasts (the configured one first, then every weather entity in HA, remembering the one that works and retrying failures hourly), and the outdoor temperature from that entity's own reading when no outdoor sensor is set. Both fields default to auto
- The house plan chart shows the outdoor forecast line
- Battery wear is priced at a realistic, configurable figure (default 3p/kWh) in the battery-plan pricing

### Fix
- The OpenWeatherMap free-tier weather entity serves no forecast, and a failed fetch was never retried, so the heating plan was silently working from a flat outdoor temperature all day
- Battery energy for heating was being priced with the battery LP's "eco" degradation weighting (15p/kWh, a cycling preference rather than a cost), which made battery-covered hours look like 22p and pushed heating into the overnight import slots

## 3.50.0 - 2026-10-17

### New
- COP over comfort: a "Priority inside the comfort band" setting, defaulting to COP — the plan drifts freely within the band to catch the warmest hours and the lowest flow, while leaving the band stays heavily penalised, so the house is still kept heated
- Low and slow: the heating plan now charges every change in heat output between half-hours, anchored to what the unit is delivering right now, so after a setback it ramps up at low flow rather than slamming full power like a boiler
- Booked EDF Flextras hours (and any other free session the integration lists) are read from the free-session events entity and priced at 0p in the plan, so heating pre-heats and hot water runs land in them
- Flow floor of 25 °C: with the unit's zone 1 emission type set to "Underfloor Heating" its setpoint range becomes 25–55 °C (confirmed on real hardware, accepted over Modbus, no fault); "Lowest flow °C" now defaults to 25
- Hot water panel says "Not needed" with the unit's start point when the tank is warm, instead of implying a run is about to start

### Fix
- GridWarm's own switch and setpoint commands were being reported as "external commands" by the diagnostics watcher, with a notification each time — its own controlled entities are now excluded, and the external-command notification is opt-in (still listed on the tab)

## 3.49.0 - 2026-10-17

### New
- The battery plan now knows the heating is coming: GridWarm hands its planned heat pump electricity (space heating per half-hour, plus the hot water run) to the load forecast slot by slot, so the battery charges for and reserves for it instead of guessing from a learned average; the live draw is published as `sensor.gridlock_heatpump_power` (thermal output ÷ modelled COP) and subtracted from the whole-house load learning like any other circuit

### Fix
- The controller's COP sensor is a lifetime average, not a live reading — the COP factor is no longer "learned" from it (that would only ever learn a constant); the panel labels it as lifetime COP

## 3.48.0 - 2026-10-17

### New
- Heating and hot water are priced the way the battery actually makes electricity cost: from GridLock's own battery plan, a slot costs the cheap rate the battery was charged at (grossed up for losses and wear) where the battery covers the load, the import rate where the plan expects it to run flat or be charging, and the export rate where it would otherwise export. With a battery sized to carry the heating that's flat most of the day, so the plan simply minimises electricity — maximises COP — and only bends to the tariff where the battery genuinely can't cover it
- "Price a kWh of heating electricity by" setting: the battery plan (default), nothing but COP, or the raw tariff; applies to hot water too. Chart tooltips show the tariff price alongside the effective one where they differ

### Fix
- The heating plan was pricing electricity 100× too low (rates are £/kWh internally, the planner expected pence), so predicted costs showed as £0.01 and the tariff never influenced the plan

## 3.47.1 - 2026-10-17

### Fix
- GridWarm charts have real axes now: °C on the left, kWh per half-hour (or p/kWh for hot water) on the right, gridlines, and time labels rendered as HTML so they're no longer stretched by the SVG; slot times align to the tariff half-hours instead of "now + 30 minutes"
- The flow setpoint is shown under the time axis rather than as text inside the chart
- The old simulation line charts are no longer repeated beneath a zone that has its own plan chart
- House panel tiles say "off" / "No heat needed — room is above target" instead of "—" and "0.0 kW" when idle

## 3.47.0 - 2026-10-17

### New
- Hot water is now scheduled by GridWarm instead of the heat pump's fixed timer: the DHW circuit is powered for one window a day, the cheapest by electricity price divided by the COP predicted at the DHW flow temperature in that slot's forecast outdoor temperature — so a mild afternoon can beat a cold night, and on a cheap-rate tariff it still goes overnight. A floor forces a run if the tank gets low, and a maximum interval guarantees it runs at least once a day. The unit's own DHW logic (setpoint, start hysteresis) is untouched and read live
- Hot water usage learning: every tank-temperature drop beyond standing loss while not heating is logged as hot water drawn in that half-hour of the day and blended into a learned daily profile; the plan then finishes a run before the first expected draw-off and skips a window when the tank already covers what's expected before the next chance
- Hot water panel on the GridWarm tab: tank, setpoint and the unit's start point, the next run (time, price, COP, why then), what's been learned about usage, a 24-hour chart of hot-water cost per half-hour with the chosen window highlighted and the learned usage profile beneath; settings in their own form, saving per field
- Controlled switches are now watched live: if anything else flips one (the unit's built-in DHW timer, a hand on the panel), GridWarm puts it back within seconds rather than at its next tick — the Modbus map has no timer register, so this is how the timer is made irrelevant
- An apps.yaml zone reading the same sensor as a dashboard zone is dropped in favour of the dashboard one, so the old tank entry doesn't show twice

## 3.46.1 - 2026-10-17

### New
- Fallback room temperature: a second sensor used whenever the main one is unavailable — the panel says when the fallback is in use
- Default room sensor is now the heat pump's own controller thermometer (its Ta reading, once "supports room temperature sensor Ta" is enabled on the unit) with the Tado as fallback, and the default target is 15 °C

## 3.46.0 - 2026-10-17

### New
- GridWarm runs space heating the efficient way: a dynamic flow-temperature controller sets the heat pump's zone 1 flow setpoint every tick to the lowest that meets a least-cost heat plan for the next 48 hours, re-planned from the room temperature, weather forecast and tariff — long low-flow runs for COP, heat shifted into cheap half-hours when the house's thermal mass makes that pay after the COP penalty, demand hysteresis so the compressor isn't cycled for a trickle, rate-limited setpoint moves
- The plan is a small linear programme (same solver as the battery plan) with a comfort band around the target, a comfort cost per degree of deviation so it tracks the target on a flat tariff, and a safe steady-state fallback if the solver is unavailable
- Self-learning from the heat pump's own readings: radiator output curve from measured thermal output, COP factor from the live COP sensor, house thermal mass from continuous heating runs — on top of the existing heat-loss learning
- House heating panel at the top of the GridWarm tab: room, target with −/+ buttons, flow setpoint (commanded / on the unit / actual water temperatures), heat pump state with compressor and COP, what the plan needs now, and a 24-hour chart of planned heat per half-hour coloured by price against the room temperature and target band
- Space heating settings use dropdowns of your real Home Assistant entities (friendly names shown), grouped into Room & weather / What GridWarm commands / Flow temperature & comfort / Heat pump readings / Preconditions / Thermal model
- Heat pump activity card hides Modbus register noise (reserved bits, capability flags, slave-unit status) by default, with a toggle
- Engine version shown on the GridWarm tab and published on the status sensor
- `packages/gridlock.yaml` now ships the GridWarm mode selector as a real helper

### Fix
- A controlled zone with no usable room reading was held ON indefinitely (3.45.0); it now runs on weather compensation computed from the loss model — off in mild weather, flow capped at the "no reading" cap (default 38 °C) — and the panel says so
- The READ-ONLY / ACTIVE toggle did nothing on an install without the real helper — the engine's virtual selector has no select service; the dashboard now writes its state directly in that case
- The dashboard zone's default thermal mass was a single room's figure (from the apps.yaml example), which would have told the planner the whole house needs a few hundred watts; it now starts from a whole-house figure and learns from there

## 3.45.0 - 2026-10-16

### New
- GridWarm can now run space heating, not just the hot water tank: a room zone with `control_entity` set is switched on/off each tick from its own model, behind the same READ-ONLY / ACTIVE master switch and per-zone pause helper
- Room-appropriate control defaults — a 16 °C safety floor (tank: 45 °C) and no continuous-off cap (tank: 6 h), both overridable per zone
- `target_temp_constant` — a zone with no thermostat worth trusting gets a GridLock-owned target (`input_number.gridlock_gridwarm_target_<zone>`), adjustable from the GridWarm tab's ✏️
- `control_requires` — preconditions on the heat pump itself (installer flags, weather compensation, operating mode) checked before every write; the zone shows ⛔ Blocked with the reason instead of commanding a switch the unit will ignore
- Read-back check — if the device reverts a command, the zone shows ⚠️ Reverted, the command is re-sent each tick, and a notification explains what to look at
- `heating_entity_state` — read a text sensor's own "Heating" (or similar) as the heating-on signal instead of a binary on/off, so a shared compressor flag isn't mistaken for space heating during a hot water run
- Docs: the two silent gates found on the Midea "Heatpump Controller" that stop space heating starting with no fault code (room-thermostat-present flag, weather-compensation curve below the unit's minimum flow temperature)

### Fix
- Settings saved from the dashboard (EV charging hours, added warranties) were written un-namespaced but read back through the per-site state path, so the engine never saw a dashboard edit — all dashboard-written files now read from the plain path the web UI writes
- GridWarm's Pause button now works for a zone whose pause helper was never created as a real HA helper (falls back to writing the engine's virtual entity directly)

## 3.44.0 - 2026-10-02

### New
- Plan table marks free-electricity slots with 🆓 (column renamed "Free", shared with Power Up) — previously the only sign was a 0.0p import rate
- EDF perks panel says per announced window whether it's in the plan, beyond the plan horizon, or not being planned around
- Plan CSV export includes a "Free electricity" column
- EDF perks panel explains that bonus hours are banked hours with no scheduled time, not plannable windows

### Fix
- EDF perks panel labelled every window "Power Perks" regardless of its real source, and listed a Sunday Saver window twice

## 3.43.0 - 2026-09-29

### New
- Alerts tab shows an EDF perks panel in place of Saving sessions when import is on EDF — Flextras / Power Perks / Sunday Saver status, bonus hours, and upcoming free-electricity windows

### Fix
- A previous supplier's leftover Saving Sessions / Power Up entities are no longer planned around or auto-joined once import has moved to a different supplier

## 3.42.1 - 2026-09-29

### Fix
- A previous supplier's leftover smart-charging dispatch entity is no longer picked up once import has moved to a different supplier — dispatch is part of the import tariff, so it could only ever be stale

## 3.42.0 - 2026-09-29

### New
- Entities tab now shows which supplier is in use, plus EDF's own Power Perks / Flextras / Sunday Saver entities when on EDF
- Entities tab now lists every vehicle EV Charge Assist discovered, under EV

### Fix
- Export rate discovery now tries the import rate's own supplier integration first — a previous supplier's still-installed integration could win the match after a switch
- Octopus-only rows (IOG dispatch, Saving sessions) no longer show as "not found" on an EDF account

## 3.41.2 - 2026-09-23

### Fix
- Fixed `sensor.gridlock_ev_charge_assist` showing both vehicles as empty — a raw `None` for a disconnected car's battery %/target silently wiped the whole nested vehicle entry, the same serialisation failure mode `_json_safe()` already exists to guard against elsewhere

## 3.41.1 - 2026-09-22

### Fix
- EV Charge Assist now actually visible — new `sensor.gridlock_ev_charge_assist` (which car's connected, its real battery %/target, whether it's charging right now) and every command change logs into the existing GridLock Decision Log, instead of silently flipping a switch with no way to see what happened or why

## 3.41.0 - 2026-09-22

### Improvement
- New EV Charge Assist — auto-discovers every Tesla Fleet vehicle and directly commands whichever one is actually plugged into the shared charger to charge during cheap/dispatch windows, using its own real battery %/target from Tesla (not the charger, which can't tell vehicles apart or read a Tesla's true state of charge)

## 3.40.0 - 2026-09-20

### Fix
- EV charging power now correctly excluded from house load and from live EV Protection detection even when the discovered "is charging" entity doesn't report the state expected (a Hypervolt charger's own switch reflects whether charging is enabled, not whether current is actually flowing) — the EV's own power reading is now the authoritative signal instead

## 3.39.0 - 2026-09-20

### Fix
- EV charging on Agile card now hidden unless you're actually on Agile import, instead of always showing as "safe to set up ahead of time" (still shows if a previously-saved value needs fixing, so it stays reachable)
- Daily charge hours now rejects anything between 0 and 30 minutes (e.g. a stray "1e-9") instead of accepting any value in the 0-24 range

## 3.38.0 - 2026-09-20

### Fix
- Sped up how fast the learned load forecast adapts to a genuine weather/season change (~6-7 days instead of ~20) — a heat pump not split out as its own tracked circuit was baking a run of cold days straight into the house average, forecasting that same inflated load for weeks after a warm spell arrived

## 3.37.0 - 2026-09-20

### Fix
- Fixed battery being held back from a slot's own on-peak load (grid importing instead) whenever a real future off-peak window existed — battery already spent on today's own required self-consumption is now credited back against the future reserve target instead of competing with it

## 3.36.0 - 2026-09-20

### Fix
- Fixed grid importing to cover load in slots where PV was simultaneously available and being routed into the battery instead — PV now always serves load first, hard rule, no exceptions

## 3.35.0 - 2026-09-20

### Fix
- Fixed battery sitting idle on a full charge during flat-rate periods instead of covering load, then dumping everything late — optimiser now prefers using the battery now over deferring when cost is otherwise tied

## 3.34.0 - 2026-09-20

### Improvement
- Auto-enrolls in EDF's Flextras free-electricity perks — same "no cost, no downside, don't make the user do it by hand" reasoning as Saving Sessions' own existing auto-join, and checked directly against the integration's own button.py to confirm these are plain opt-ins, not a financial commitment: joins Flextras, registers for Power Perks once eligible, and claims the one-off joining bonus. Sunday Saver is deliberately excluded — the integration's own maintainer left its join action out on purpose ("that endpoint is not known, and guessing it risks unintended account changes"), so it still needs enrolling by hand in EDF's app
- Also wired up Sunday Saver's real free-electricity window (once manually enrolled) alongside Power Perks — both now feed the same free-electricity import-rate override from v3.33.0

## 3.33.0 - 2026-09-20

### Improvement
- New EDF Power Perks support — genuinely real, structured free-electricity windows straight from EDF's own API (confirmed live: not routed through the same third-party feed Octopus's broken Free Electricity Sessions depends on). Applied as a straight import-rate override (the whole window is free, not a baseline-vs-excess reward like Power Up), and only trusted once the account's own registration sensor confirms you're actually enrolled to benefit — the windows are visible in EDF's event entity regardless of enrollment, so reading them unconditionally would have planned around a discount that isn't really yours. No auto-join — enrolling is a real account action (EDF's own button entity), not something GridLock presses on your behalf
- New `core/slots.py` `free_electricity_windows` parameter, unit tested

## 3.32.2 - 2026-09-20

### Fix
- Finished the EDF-parity audit: renamed `OctopusTariffProvider`/`_detect_octopus_region` to `KrakenTariffProvider`/`_detect_dno_region`, since both were already fully brand-agnostic in practice (they just read whatever entity was actually discovered) but still named as if they weren't — confusing given `stevekirtley/HomeAssistant-EDFEnergy` is now a fully supported, auto-detected integration, not an afterthought bolted on. No behaviour change; audited every remaining Octopus-specific discovery point and confirmed the only ones left genuinely Octopus-only (Saving Sessions, Power Up/Free Electricity) are correctly so, since EDF's own integration has those features removed at the source

## 3.32.1 - 2026-09-20

### Fix
- GridLock's live rate/dispatch entity discovery was hardcoded to Octopus's own integration naming (`octopus_energy_`) — a real switch away from Octopus wouldn't just be "less reliably supported," it would silently find nothing at all, since EDF's Home Assistant integration uses a different domain (`edf_energy`). Confirmed directly against source: EDF's integration is a literal fork of Octopus's own, sharing every entity suffix convention, only the prefix differs — discovery now checks both, with zero guessing about entity names required either way

## 3.32.0 - 2026-09-20

### Improvement
- New real 30-day tariff backtest — a genuinely different question from the existing forward-looking comparison: not "what would the optimiser plan next," but "what would each tariff's own real rate structure actually have cost, applied to what you genuinely used and exported each day." Built from GridLock's own real per-day tracked usage, accumulated automatically one real day at a time on the Tariffs tab. Written specifically because doing this exact calculation by hand (cross-referencing several separately-fetched real data sources across a long conversation) produced two different answers for the same real numbers before the mistake was caught — this replaces that fragile, error-prone manual process with a tested, single-source-of-truth calculation that can't silently disagree with itself
- New `core/tariff_backtest.py` (`backtest_day_cost`, `edf_windows_to_daily_pattern`) — pure functions, unit tested, including a real-shaped EDF off-peak-window extraction case and a midnight-wrapping off-peak window case

## 3.31.0 - 2026-09-19

### Fix
- Octopus Agile's comparison row was pricing your real dispatched EV charge at whatever Agile rate happened to apply at IOG's own real dispatch time — not a real Agile-native strategy, and not what a genuine per-day cheapest-window search would find. Confirmed live with a real 30-day analysis: averaging Agile's rate like that hides that IOG's guaranteed rate actually beats Agile's best available window on the large majority of real days. EV energy is now priced separately via the same cheapest-window search the EV Agile scheduling feature itself uses, shown as its own line in the row's rate description

### Improvement
- Tariff comparison list tightened further (narrower bars, denser rows) after still looking oversized

## 3.30.4 - 2026-09-19

### Fix
- The v3.27.3 fix for the EV-power-entity-double-labelled-as-a-circuit bug only stopped *stale, removed* circuit entries from lingering forever — it didn't help if the entity was still actively mislabelled, which is exactly what was still happening live: the evening load forecast was still inflated 8-10x (6.0kWh forecast vs a real 0.45kWh baseline), causing the battery to sit idle all afternoon defensively reserving for a peak that isn't real. No API exists to fix a Home Assistant label from here, so instead the EV power entity is now unconditionally excluded from the circuit list in code, regardless of what it's labelled — it's never a valid circuit no matter what

## 3.30.3 - 2026-09-19

### Fix
- Tariff comparison card left a large empty void beside the (now-narrower) bars, since the row's own capped width sat inside a much wider card — capped the whole list's width instead of just the bar column, and squared off the bar's rounded corners

## 3.30.2 - 2026-09-19

### Fix
- Tariff comparison rows had gotten visually heavy — the £/day figure was appended inline onto the cost value, wrapping across several lines on anything but a very wide screen, and the bar track stretched full-width on wide monitors making the whole card feel oversized. £/day is now its own small line under the total instead of an inline suffix, and the bar column has a sane max width

## 3.30.1 - 2026-09-19

### Improvement
- EV Agile charging settings (`ev_daily_charge_hours`, `ev_high_price_notify_p`) are now dashboard-editable from a new "EV charging on Agile" card on the Tariffs tab — no `apps.yaml` edit or add-on restart needed, same pattern as component warranties. `apps.yaml` keys still work as a fallback default for anyone who prefers config-as-code; a dashboard-set value wins if present

## 3.30.0 - 2026-09-19

### Improvement
- New EV smart-charging on Octopus Agile (`ev_daily_charge_hours` in `apps.yaml`) — Intelligent Octopus Go already schedules EV charging via Octopus's own dispatch; Agile has no equivalent, so without this the car just charges at whatever the live rate happens to be. GridLock now finds the cheapest contiguous window of the configured length in the real published Agile rates each poll and writes it directly onto the Hypervolt's own schedule. Deliberately doesn't use Hypervolt's own "Set Schedule" service, which depends on Octopus's Target Rate sensors — removed from the integration entirely in late 2025, so that mechanism no longer works on current installs. Always schedules the cheapest window it can find even on a genuinely expensive day (the car still needs its charge) — `ev_high_price_notify_p` flags those days instead of skipping them
- New `core/ev_schedule.py` (`find_cheapest_window`) — pure function, unit tested, including against a real-shaped Agile pricing sample (a cheap negative-price overnight stretch correctly preferred over a flat expensive day)

## 3.29.2 - 2026-09-19

### Fix
- Tariff comparison was ranking rows by raw £ total, but Octopus Agile's row only ever covers whatever prefix of the horizon has published rates (often far short of every other row's full 48h) — a shorter window could technically win the "best" trophy purely by covering fewer hours, independent of whether its rate is actually cheaper. Now ranked by £/day, with each row's £/day shown alongside its real total so the comparison basis is visible, not hidden

## 3.29.1 - 2026-09-19

### Fix
- EDF GoElectric's live comparison row was pricing export at whatever your current live export rate is (e.g. real Octopus Agile Outgoing rates) instead of a real EDF export rate — a full supplier switch moves your export contract too, unlike the Agile import-only row (same Octopus account, export genuinely untouched). Overstated how good EDF would look, especially for anyone exporting meaningfully. Now uses a real confirmed `edf_export_rate` (0.13 default, override in `apps.yaml` with your own quote — no public EDF export-tariff product exists to fetch this live)
- EDF is currently running two "Go Electric" contract terms live at the exact same launch timestamp (12m and 18m) with genuinely different real day rates (38.19p vs 36.19p, confirmed live) — the comparison was silently picking one arbitrarily. Now shows one row per term rather than guessing which you'd actually be quoted

## 3.29.0 - 2026-09-16

### Improvement
- EDF GoElectric is now fetched live from EDF's own public API instead of a static hand-typed guess in `compare_tariffs` — confirmed live: EDF runs on the same Kraken billing platform as Octopus and publishes the exact same kind of open, unauthenticated product API (`api.edfgb-kraken.energy`). No config needed beyond the same auto-detected region Agile already uses. This also caught and fixed the static entry's own day-rate being stale (28.91p configured vs 32.998p real, region H) and its standing charge never having been populated at all
- Generalized the Agile rate-fetching logic into a shared Kraken-platform poller reused by both Octopus Agile and EDF GoElectric, including correctly picking the most-recently-launched product when a supplier runs two overlapping variants at once (confirmed live: EDF currently runs "Go Electric 12m v2" and "Go Electric 18m" simultaneously during a rollover) rather than an arbitrary first match

## 3.28.0 - 2026-09-16

### Improvement
- Tariff comparison now shows each option's actual rate structure alongside its projected cost — off-peak rate and window (or a live half-hourly range for Agile), export rate, and standing charge (or "not configured" when a `compare_tariffs` entry hasn't set one) — so you can see *why* a tariff wins, not just that it does
- `agile_region` is now auto-detected from your own account's real tariff code (the same region letter Octopus itself derived from your address) instead of requiring you to go find and type it in — `apps.yaml`'s `agile_region` is now optional, only needed to override

## 3.27.4 - 2026-09-16

### Fix
- Tariff comparison's "Current (live rates)" could price out tens of pounds worse than a static `compare_tariffs` entry for the exact same real tariff (confirmed live: IOG's own entry at £29.82 vs "Current" at £42.58 on a 48h horizon) — Octopus only ever publishes ~24-30h of real half-hourly rates ahead, so the second night of a 48h comparison had no published rate data and silently collapsed to one flat, non-time-varying default rate: no off-peak window modelled at all, even for a tariff whose entire point is a cheap overnight window every night. Now repeats the prior day's same time-of-day rate once real data runs out — the same fallback already used for PV forecasts past Solcast's own horizon, for the same reason

## 3.27.3 - 2026-09-16

### Fix
- Plan's forecasted load could run 3-5x higher than real historical consumption whenever a circuit-tracking label (`gridlock_power`) was also applied to an entity already used as `ev_power_entity` (confirmed live: a Hypervolt EV power sensor labelled both ways) — its charging pattern got learned a second time as a standalone "circuit" and added back on top of house load, on top of its own `ev_entity` subtraction, exactly the double-count `core/forecast.py` says it's designed to prevent. The pure house-only learned profile (`learned_load_profile`, the Forecast tab's chart) was never affected, only the plan's actual `load_kwh()` total, which is why the chart looked fine while the Plan tab didn't
- `load_kwh()` also summed every entity ever persisted in `circuit_profiles.json`, not just currently-labelled ones — a circuit removed or re-labelled later (including fixing the issue above) would have kept contributing its last-learned figure forever, since nothing else prunes that file. Now only entities still in the discovered circuit list are counted

## 3.27.2 - 2026-09-16

### Fix
- Reverted part of 3.27.1: adding "Current"'s real live standing charge to the comparison biased it against every `compare_tariffs` entry, since `standing` on those defaults to £0 unless explicitly configured (undocumented until 3.27.1, so realistically none were) — confirmed live by a user on IOG whose own tariff's static entry came out cheaper than "Current" for no reason but this. Comparison is unit-rate-only again unless you've explicitly configured `standing` on the entries you want it counted for; the 48h horizon-scaling for whenever it is configured stays from 3.27.1

## 3.27.1 - 2026-09-16

### Fix
- Tariff comparison's "Current (live rates)" row never included your live standing charge, while `compare_tariffs` entries and Agile did (when set) — made your current tariff look artificially cheaper than every alternative regardless of the real numbers. Now pulled from the same live standing-charge sensor used elsewhere on the dashboard
- Every `standing` figure in the comparison (live and `compare_tariffs`) was being added as a flat one-day amount even though the comparison horizon is actually 48h, understating two-day standing costs by half. Now scaled to the real horizon length, and the (previously undocumented, so never actually used) `standing:` key in `compare_tariffs` is documented in `apps.yaml.example`
- Tariff comparison table's `compare_html` attribute was mislabelled "24h cost" — the comparison has always run over 48h. Now labelled with the real horizon

## 3.27.0 - 2026-09-09

### Fix
- Saving/Power Down Sessions were force-exporting the battery unconditionally whenever joined — the event's own points reward (`octopoints_per_kwh`) was shown in the join notification but never actually weighed against the cost of discharging. Now only force-exports when the reward (converted to £ via the real 800-points-£1 rate, `octopoint_value_gbp`, configurable) beats `export_degradation_cost`; otherwise runs the normal price-optimised plan instead and logs "Saving Session — Not Worth It". Joining itself stays unconditional (always free, no downside)
- Tariff comparison's Risk Profile Comparison card was highlighting whichever mode had the lowest £ total with a trophy — max_profit winning that comparison is a foregone conclusion by construction, so the highlight never actually told you anything. Now highlights whichever mode you're actually running instead

### Improvement
- Forecast tab's PV/Load/SoC/rate charts had no scale indicator at all — merged the PV/Load and Battery SoC charts into one (they're the same "what's my energy doing" story) with a shared time axis, and added a real scale caption (max value shown) to every previously-unlabelled chart across the dashboard: Daily Cost History, Bill Reconciliation, Circuit daily energy, Carbon intensity, Learned house usage
- Checked whether Octopus's "Free Electricity Sessions" (aka Power Up) could be auto-joined the same way Saving Sessions already are: no — confirmed directly against the integration's own source, there's no join service for Power Up events at all. GridLock already reads and plans around them once you're enrolled via the Octopus app; documented this clearly in DOCS.md rather than leaving it unexplained

## 3.26.1 - 2026-09-04

### Improvement
- `sensor.gridlock_storm_status` now publishes the actual numbers behind the charge/stand-down decision — `estimated_outage_hours`, `expected_load_kwh`, `usable_reserve_kwh`, `reserve_sufficient` — since "why is it still charging at 90%?" had no answer anywhere short of reading the code. Storm Watch charges toward `storm_watch_target_soc` regardless of *current* SoC unless the reserve already covers the *estimated outage*, and a high SoC doesn't automatically mean it does

## 3.26.0 - 2026-09-01

### Improvement
- Component warranties are now fully editable from the dashboard — an "Add a component" form directly on the Warranty tab (name, install date, years, and a throughput cap for the battery), writing to a local file GridLock reads on its next tick. No `apps.yaml` edit or add-on restart needed for the common case. The tab is now always visible (previously hidden until something was already configured, which made it impossible to reach the form for your first entry). `apps.yaml`'s `warranties:` list still works for scripted/advanced setups — an entry defined there shows "from apps.yaml" instead of a delete button, and wins if a dashboard-added entry shares its name

## 3.25.1 - 2026-09-01

### Fix
- Component warranties moved off the Overview tab onto its own dedicated **Warranty** tab (only appears once at least one entry is configured, same on-demand pattern as Circuits/GridWarm) — Overview shouldn't keep accumulating unrelated cards just because there's room on the page

## 3.25.0 - 2026-09-01

### Improvement
- New component warranty tracking (`warranties` in `apps.yaml`) — track any component's calendar warranty (energy controller, gateway, heat pump, ...), plus the battery's own throughput-based SigenStor warranty specifically (confirmed from published EU documentation: covered for its warranty period OR until a fixed total energy throughput is reached, whichever comes first — not a cycle count). Battery throughput is tracked from the Sigen inverter's own real daily charge/discharge sensors, rolled into a persisted lifetime total at day rollover since no native lifetime-class sensor exists for this on the integration. Shown as a new "Component warranties" card on the Overview tab. Dates accepted as DD-MM-YYYY (UK) or YYYY-MM-DD
- New `core/warranty.py` (`throughput_pct_used`, `equivalent_full_cycles`, `warranty_years_remaining`, `parse_install_date`) — pure functions, unit tested

### Fix
- Fixed an unrelated regression introduced partway through this session's own work: `_save_cost_tracking_state()` (persists the running daily import/export cost tracking every tick) had been accidentally left orphaned at the end of an in-progress edit instead of at the end of `_update_energy_cost_tracking` — cost-tracking state would only have been saved once a warranty feature was configured, not every tick as intended. Caught and fixed before shipping

### Fix
- No functional change to the add-on itself. Repo cleanup: removed `apps/gridlock/` (a redundant dev-source copy of `gridlock.py`/`core/`), root `ha_support.yaml`, `hacs.json`, and `dashboard.yaml` — these only ever existed to support the HACS + separate-AppDaemon-add-on and manual-install paths, which this project no longer supports (Supervisor add-on only, going forward). `gridlock_addon/` is now the single source of truth for everything. Updated CI accordingly (dropped the now-meaningless mirror-drift check, fixed the remaining jobs' paths) and repointed `tests/conftest.py` at the one remaining copy

## 3.24.1 - 2026-08-31

### Improvement
- GridWarm zone names are now renameable straight from the dashboard (✏️ next to the name) — no `apps.yaml` edit or add-on restart needed. Purely cosmetic, stored by the web UI itself; the zone's real internal name (used for its learned thermal parameters and pause helper) is untouched, so renaming can't disturb anything already learned

## 3.24.0 - 2026-08-31

### Improvement
- GridWarm's learning now separates its two loss terms properly instead of only touching one: `heat_loss_watts` (the fixed background loss) now refines alongside `heat_loss_degrees`, via a proper least-squares fit over a rolling buffer of real cooling-period observations once there are enough of them (8+, spanning a real spread of conditions) — rather than solving one term per single reading while silently assuming the other was already correct. Falls back to the simpler single-point method below that threshold, so something still improves during early data collection
- 🧠 tooltip on the GridWarm tab now shows both learned figures against their starting values, and how many real observations they're based on — a confidence signal that wasn't there before (no way to tell "well-calibrated" from "still on 3 data points")
- New `core/thermal.py` (`fit_heat_loss_params`) — pure ordinary-least-squares line fit, unit tested

## 3.23.0 - 2026-08-31

### Improvement
- GridWarm's thermal model now learns: `heat_loss_degrees` refines itself against real cooling periods (heating off at both ends of a tick) instead of staying fixed at whatever figure was typed into `apps.yaml`. Same gradual EMA blend the learned house-load profile already uses — one reading can't swing it, a real consistent difference shows up over a couple of weeks. Hover the 🧠 next to a zone's name on the GridWarm tab for its current learned figure vs where it started. Prediction only — still advisory-only, no change to active control
- New `core/thermal.py` (`implied_heat_loss_degrees`, `blend_learned_value`) backs this — pure functions, unit tested

## 3.22.0 - 2026-08-31

### Improvement
- Five more EV/off-peak tariffs added to the default `compare_tariffs` template — Utility Warehouse EV Double Gold, Ecotricity Smart EV, Outfox Energy My EV, ScottishPower EV Saver, and Good Energy EV Charge — real published rates researched and sourced (Aug 2026), same "illustrative, check your own region" caveat as the existing EDF/E.ON entries
- Investigated uSwitch's API as a way to pull a live tariff database automatically instead of hand-maintaining entries: not viable for a self-hosted add-on — it's a Partner API gated behind a business OAuth relationship, not an open API like Octopus's Agile endpoint this add-on already uses

## 3.21.2 - 2026-08-31

### Fix
- CI's add-on-schema validation job had been failing on every push since it was added — `boot`, `hassio_role`, `ingress_port`, and `startup` in `config.yaml` were all set explicitly to values that are already the schema default, which HA's add-on linter treats as an error. Removed all four (no behaviour change — same defaults either way, confirmed `ingress_port`'s default is 8099, which is what GridLock's web server already runs on)
- Dropped `armv7`/`armhf`/`i386` from `arch` (`config.yaml`) and `build_from` (`build.yaml`) — Home Assistant stopped supporting these architectures in December 2025; keeping them only produced linter warnings for platforms that can no longer run this add-on anyway

## 3.21.1 - 2026-08-30

### Fix
- Tariff comparison bar length used the raw magnitude of each cost (`Math.abs(cost)`), throwing away the sign — a big credit (great) and an equally-big cost (bad) drew identical bars, and a barely-worse option could draw a wildly different bar length than the one right next to it. Now measures how much *extra* each option costs versus your best/current one, so bar length and the £ value's own ranking always agree
- Cost values were shown as bare `£1.98`/`£-1.98`, leaving which sign is good genuinely ambiguous. Now labelled explicitly — `£X credit` (green) or `£X cost` (amber)

### Improvement
- Every `compare_tariffs` entry is now marked `(est.)` — a fixed rate + time-window approximation typed into `apps.yaml`, not that product's real live dispatch. Addresses confusion when you're actually on one of the compared tariffs and its estimate doesn't exactly match `Current (live rates)` (expected — e.g. Intelligent Octopus Go's real dispatch window shifts night to night; the static entry can only approximate it as a fixed window)
- Hover tooltip (ⓘ) on tariff types most people won't recognise by name — E7/Economy 7, Agile, Cosy, Go, GoElectric, Next Drive — explaining what each actually is

## 3.21.0 - 2026-08-30

### Improvement
- Heat pump activity card now plots a real temperature-vs-activity chart: every watched temperature entity (outdoor ambient, room, tank) as a line over the last 24h, with every on/off activity timeline (compressor, DHW, etc.) aligned underneath on the exact same time axis — so "did it get cold, then did the compressor kick in" is a single glance instead of separate disconnected views
- A numeric sensor with no temperature unit (voltage, frequency, wifi signal, an ever-changing counter) is no longer forced into a noisy on/off-style timeline of every distinct reading — it's dropped from both views (its current value still shows in Live status), since neither treatment fit it
- New `core/diagnostics.py` (`classify_entity_history`) decides curve vs sessions vs drop per entity — pure function, unit tested

## 3.20.2 - 2026-08-30

### Fix
- Heat pump diagnostics history fetch was firing one `get_history()` call per watched entity — 264 sequential round trips with a wide `entity_prefix` match, run synchronously on GridLock's single worker thread. Confirmed live this was slow enough to back up the real planning `tick()` behind it ("Excessive time spent in callback GridLock.tick" every 5 minutes) and likely why the diagnostics card never finished updating. Batched into one `get_history()` call for every watched entity, since it natively accepts a list
- Weather forecast lookup for GridWarm's anticipation feature (`weather/get_forecasts`) was retrying every single tick forever once a weather integration is confirmed not to support it, each attempt a real (failing) round trip. Now tried once per entity and never retried again after a confirmed failure

## 3.20.1 - 2026-08-30

### Improvement
- Replaced every capsule-shaped ("pill") badge — header status indicators (Storm Watch/On Grid/Solar), plan-table action tags (CHARGE/EXPORT/BYPASS/etc.), and the zone control cell — with a flat rectangular tag (small border-radius, solid left accent bar) instead. Same colours and theme, just a flatter shape. Mode toggle and GridWarm control toggle tightened to match

## 3.20.0 - 2026-08-30

### Improvement
- Heat pump activity card (GridWarm tab) is now a full status view, not just an external-command log: a live-status grid showing the current value of every watched entity, plus a per-entity timeline of exactly when it turned on/off (or changed state) over the last 24h — answers "when did it heat, when did DHW come on" directly, instead of just "here are its last 8 raw states"
- New `core/diagnostics.py` (`compute_state_sessions`) turns raw history into on/off/state runs with start/end times — pure function, unit tested

## 3.19.1 - 2026-08-30

### Fix
- Heat pump diagnostics: swap the hand-typed `entities:` list for a much simpler `entity_prefix:` option that auto-watches every entity (any domain) sharing a device's name prefix — no more one-off typos in a long list of exact entity_ids silently leaving the feature dark with no visible error. `entities:` is still supported and combines with `entity_prefix:` for narrowing a noisy device
- GridLock now logs exactly how many diagnostic entities it resolved (and their full list) on startup — "GridWarm diagnostics: watching N entities" — so a misconfiguration shows up in the add-on log immediately instead of only as a silently-empty dashboard card
- New `HASensorRegistry.find_all()` (all matches, not just the best one) backs the prefix scan, reusing the same domain-nested-vs-flat `get_state()` normalisation the rest of entity discovery already relies on

## 3.19.0 - 2026-08-30

### Improvement
- New GridWarm heat pump diagnostics (`gridwarm.diagnostics.entities` in `apps.yaml`, off by default) — GridLock watches HA's event bus live for any real external command (service call) touching a listed entity, with the actual service and value, plus a 24h state-change timeline pulled every 30 minutes. Shown on the GridWarm tab as "Heat pump activity". Built specifically to answer "did GridWarm just do that" without manually exporting a raw HA logbook CSV

## 3.18.2 - 2026-08-16

### Fix
- Agile tariff comparison required the polled rate data to cover the *entire* 48h comparison horizon before showing up at all — Agile only ever publishes ~1 day ahead (tomorrow's rates land around 4pm), so this silently failed almost all day, every day, confirmed live. Now compares over whatever prefix of the horizon actually has published rates, labelled with how many hours that covers, instead of requiring full coverage that's rarely possible

## 3.18.1 - 2026-08-16

### Docs
- Rewrote the Modes section in DOCS.md — real self-consumption/export degradation figures per mode (not the same number for both, and eco isn't a hard export block, just a steep bar), plus a new priority table showing exactly how off-grid, Storm Watch, Saving Sessions, EV Protection, the on-peak reserve, and the mode-driven plan all stack together

## 3.18.0 - 2026-08-16

### Improvement
- Octopus Agile can now be added to the Tariffs comparison (`agile_region` in `apps.yaml`) — real half-hourly rates pulled live from Octopus's own public API, not a flat-rate approximation. Import only, since export stays whatever's actually configured. Off by default: Agile rates are region-specific and this add-on is shared across installs, so there's no safe default to silently assume

### Fix
- Learned house-load forecasting had a real, persistent bias: each 5-minute sample was extrapolated as if that power level were sustained for the *entire* 30-minute slot, then blended into the learned average up to six separate times per slot — a brief appliance spike (kettle, oven) during just one of those six ticks got recorded as if it ran for the whole half hour, repeated every time something briefly spikes around the same time of day. This doesn't self-correct with more data, since the observations fed into the average were themselves wrong, not just noisy. Now accumulates each tick's real contribution across the full slot and blends the true total once the slot actually completes

## 3.17.0 - 2026-08-16

### Improvement
- On-peak import is no longer a pure economic trade-off against battery degradation cost — user's explicit policy: self-consumption from the battery must win over importing whenever there's charge above the floor to give, full stop, even in the rare case where the degradation cost alone would have been higher than the avoided import under the old model. Soft-enforced (a heavily-penalised slack, same mechanism as the on-peak reserve constraint) so a genuinely depleted battery still falls back to grid import rather than making the whole 48h plan infeasible

## 3.16.2 - 2026-08-16

### Fix
- On-peak reserve calculation discarded credit for midday solar surplus when deciding how much charge to protect for later — summing each slot's own `max(0, load - pv)` before adding them up meant a surplus slot contributed exactly zero instead of a negative figure that should offset a deficit slot later in the same stretch. Confirmed against a real plan: this inflated the required reserve past what the battery can physically hold, forcing a phantom shortfall that pinned SoC at 100% for an entire afternoon. Now sums the net figure across the whole stretch and only floors the final total

## 3.16.1 - 2026-08-16

### Fix
- "Storm Watch — Reserve Sufficient" spammed a fresh decision-log entry every 5-minute tick instead of only on genuine change — the reason text embedded the estimated outage hours, which ticks down constantly, so it never matched the previous entry; on top of that, logging it as a second decision alongside whatever the normal plan action already logs permanently broke dedup for both, since dedup only compares against the single immediately-preceding entry. Now logged once, on the transition into the state, exactly like every other Storm Watch/off-grid notification

## 3.16.0 - 2026-08-16

### Improvement
- Storm Watch now stands down instead of forcing charge/hold when there's already enough battery banked to cover the estimated outage — uses SSEN's own estimated restoration time for a real SSEN-triggered outage, falling back to a configurable `storm_fallback_hours` (default 10) for triggers with no such estimate (weather alerts, manual override). When reserve is sufficient the normal price-optimised plan runs exactly as it would with no storm active at all, including export if that's what it calculates as best — Storm Watch still shows "Active", it just isn't overriding anything for that slot. No safety margin added on top of the estimate, by explicit choice

## 3.15.2 - 2026-08-16

### Fix
- Storm Watch's "Holding" state left the battery's charge-rate limit at its full configured value instead of zero — confirmed live: SoC 100%, state already showing "Storm Watch — Holding", but the inverter kept pulling ~1.7kW of grid import straight into an already-full battery, because "Maximum Self Consumption" mode doesn't itself know there's no headroom left, only the commanded rate limit does. Holding now genuinely holds: no further charging, regardless of EV state

## 3.15.1 - 2026-08-16

### Improvement
- Off-grid no longer blindly overrides Storm Watch — when both are active at once (usually the same real event), Storm Watch's own "Holding" state and reason stay the primary label, with off-grid folded in as context, since it already does exactly what's needed (no export, protect the held charge). Storm Watch's "charge toward target" behaviour is still skipped while genuinely off-grid, since there's no grid to charge from. The plain "Off-Grid — Self Consumption" label now only appears for a real unexpected outage with no storm/SSEN signal at all

## 3.15.0 - 2026-08-16

### Improvement
- New off-grid override: Sigenergy's own "grid connection status" sensor (auto-discovered off the same device as `sigen_mode`) forces Maximum Self Consumption the moment the inverter reports actually being islanded — takes priority over everything, including Storm Watch, since there's no grid left to plan or trade against at all. Notifies and logs on both the transition into and out of it, folding in Storm Watch's own reason as a likely-cause hint when both fire together (usually the same real event). New "OFF GRID" / "On Grid" pill in the dashboard header, shown only once the sensor is found

## 3.14.1 - 2026-08-15

### Fix
- The 3.14.0 fix for duplicate Saving Session joins wasn't enough — checking against `joined_events` still allowed the same batch to be joined and notified twice, because the Octopus integration can take longer to reflect a fresh join back into `joined_events` than it takes for a second state-changed event to fire and re-run the check. Auto-join now keeps its own persisted record of every code it has ever submitted, checked and updated synchronously in the same call, with no dependency on the integration's own refresh timing

## 3.14.0 - 2026-08-15

### Fix
- Saving Session auto-join could repeatedly re-submit and re-notify for a session already joined moments earlier — `available_events` isn't guaranteed to have dropped it yet by the time the next state-change fires. Now cross-checked against `joined_events` directly before joining or notifying
- Saving Session joins now also show up in GridLock's own persistent decision log (the dashboard's Log tab), not just a dismissible HA notification that's easy to lose

### Improvement
- GridWarm's Hot Water Tank zone now estimates usable hot water as "X showers", not just raw tank temperature — a tank at or below your shower temperature has zero usable hot water regardless of how full it is (can't mix hot water UP with cold), while a tank well above it yields more usable litres than its own physical capacity, since most of a shower is topped up from the cold tap. New optional `shower_temp_c` / `cold_mains_temp_c` / `litres_per_shower` zone config, sensible UK defaults if left unset

## 3.13.5 - 2026-08-11

### Fix
- Plan table's Saving/Power Up cells showed a misleading "+0.0p" whenever the reward rounded to zero (e.g. no reliable Octopus baseline yet) instead of just showing the plain icon. A reward that rounds to nothing now shows nothing, rather than implying GridLock calculated a real (if tiny) figure

## 3.13.4 - 2026-08-11

### Fix
- Session reward discovery only ever looked for the `_octoplus_power_down_baseline` sensor — accounts on the classic Saving Sessions programme (via the `_octoplus_saving_session_events` fallback) have a completely separate `_octoplus_saving_session_baseline` sensor instead, which was never being found, so reward tracking could never produce anything for them regardless of what was enabled in HA. Baseline discovery (both import and export) now tries both suffixes, mirroring the fallback already used for the events entity itself

## 3.13.3 - 2026-08-11

### Improvement
- EV Protection now uses "Command Charging (PV First)" with battery charge/discharge both clamped to 0, instead of Eco mode — keeps the inverter's own PV routing alive (unlike bypass) so solar generated while the EV is charging goes straight to the house instead of topping up the battery mid-EV-session

## 3.13.2 - 2026-08-11

### Fix
- Cheap off-peak "Bypass" slots now actually switch the inverter to Sigenergy's own documented pass-through state ("Unknown"), not just Eco mode with discharge capped to 0. Same end result electrically, but the dashboard's "Bypass" label now matches what the hardware is really set to, not an approximation of it

## 3.13.1 - 2026-08-11

### Fix
- Live control never actually held the battery back during cheap off-peak import slots — the Plan table's "Bypass" label reflects a hard rule in the optimizer's own math (don't cycle the battery to serve load when importing fresh at the same cheap rate is strictly cheaper), but the live tick just sent plain "Maximum Self Consumption" mode with the full discharge rate allowed, so the real inverter drained the battery anyway. Cheap-rate ECO slots now cap discharge to 0, actually preserving the battery for the next peak/export window like the plan always claimed

## 3.13.0 - 2026-08-10

### Fix
- Plan table's cost figures (`cost_delta_p`/`total_gbp`) silently excluded EV charging cost — a row showing 0.27 grid kWh and 3.70 EV kWh at 3.5p only priced the 0.27, understating the real cost of that slot. EV charging cost is now folded directly into the same grid £ figures rather than tracked separately
- Dashboard tables with a scrollable header row (the Plan table) weren't actually sticking on scroll — two nested scroll containers (one for vertical, one for horizontal) fought each other and broke the sticky positioning. Merged into a single scroll container per table so the header row now stays pinned while scrolling

## 3.12.1 - 2026-08-10

### Fix
- GridWarm's READ-ONLY/ACTIVE toggle appeared to do nothing when clicked — it was reading its displayed state from `sensor.gridlock_gridwarm`'s own attributes, which only republish once per 5-minute tick (and not at all with no zones configured), instead of the `input_select` directly and live like the battery mode toggle does. The click itself was working the whole time; the dashboard just hadn't caught up

## 3.12.0 - 2026-08-10

### Improvement
- New global master switch for GridWarm active control — a READ-ONLY/ACTIVE segmented toggle on the GridWarm tab (`input_select.gridlock_gridwarm_mode`, auto-created, defaults READ-ONLY). Nothing gets written to any `control_entity` unless this is explicitly switched to ACTIVE, on top of each zone's own pause helper — a config mistake or leftover `control_entity` can't silently start controlling hardware

## 3.11.1 - 2026-08-10

### Fix
- Retracted the `forced_water_tank_heating` example as a recommended GridWarm control entity — confirmed on a real install that it triggers the resistive backup heater (massive power draw, compressor never engaged), not the heat pump compressor, despite the register naming and the upstream project's own example automations both suggesting otherwise. `apps.yaml`/DOCS.md now warn explicitly: test any candidate control entity in Developer Tools → Actions and confirm the compressor actually runs before ever setting `control_entity`

## 3.11.0 - 2026-08-10

### Improvement
- New: GridWarm active control for a hot water tank zone — set `control_entity` on a zone to let GridWarm actually command a forced-heating switch each tick based on its own plan, instead of only predicting. Off unless explicitly configured; the first thing in GridLock that writes to a heating device at all
- Two safety bounds always apply on top of the plan, both biased toward heating rather than withholding it: a hard minimum-temperature floor, and a cap on how long heating can be held off continuously (a conservative margin against unconfirmed interactions with the heat pump's own internal cycles, e.g. anti-legionella disinfection)
- A real HA helper (`input_boolean.gridlock_gridwarm_control_<zone>`) is auto-created as a manual pause switch, with a Pause/Resume button next to the zone's live control status on the GridWarm tab — every command is also visible in the Log tab
- Room zones are explicitly not covered by this — active control stays limited to DHW for now, given the higher stakes of writing to a live thermostat

## 3.10.1 - 2026-08-09

### Fix
- `get_float_state()` now rejects non-finite readings (a literal "nan"/"inf" state string parses successfully in Python's `float()`, so one bad upstream sensor could silently poison every downstream calculation that read it) — root cause of GridWarm showing "£NaN" for every zone's predicted cost
- GridWarm's own rate curve additionally guards against a non-finite import rate as a second line of defence
- Fixed a latent indentation bug in the Hot Water Tank example — `hysteresis`/`hysteresis_off` were one level too shallow, silently outside that zone's own config block

### Improvement
- Shipped example simplified to one heating zone (most houses have a single loop even with several thermostats scattered around it for temperature reading) plus the hot water tank, instead of three separate room entries — `heat_share: 1.0` now that it's the only zone, not a three-way split

## 3.10.0 - 2026-08-09

### Improvement
- GridWarm now looks ahead at each zone's outdoor temperature forecast — easing the target down before a forecast warm-up, nudging it up ahead of a forecast cold snap — instead of only reacting to the current outdoor temperature the way a plain weather-compensation curve does
- Compares this against reacting with no lookahead at all, in both kWh and £, on a new consolidated GridWarm tab: one compact zone table plus a combined chart per zone group (rooms together, hot water tank separate — its temperature range would otherwise flatten the room lines)
- Heat output stays low-and-slow (gentle, continuous) unless a zone is genuinely far behind, rather than cycling to full power like a boiler
- Config restructured under a named `gridwarm:` block with its own `active` flag (was a bare `thermal_zones:` list, easy to mis-indent) — each zone can also be set `active: false` on its own to exclude it from the forecast-driven adjustment while still predicting and displaying it
- Plan table's Action pill now shows "Saving Session Export" for any forecast row that falls inside a joined Saving Session window, not just the current live slot

### Fix
- GridWarm no longer implies its plan beats real weather compensation's own efficiency — the model doesn't simulate flow temperature, so comparisons and labels now honestly describe it as "with lookahead" vs "reacting only to the current temperature", not "vs weather compensation"

## 3.9.4 - 2026-08-09

### Fix
- Corrected the Hot Water Tank example's `internal_temp_entity` — was pointed at a different DHW-circuit sensor (T1S) instead of the tank's own measured temperature (T5), reading several degrees hot on a real install

## 3.9.3 - 2026-08-09

### Fix
- GridWarm room zones pointed at a `climate.*` entity were silently dropped — a climate entity's own state is its HVAC mode, not a temperature, so the live reading needs its `current_temperature` attribute instead (now auto-detected by domain, confirmed against a real install where only the non-climate hot water tank zone was showing up)

## 3.9.2 - 2026-08-09

### Improvement
- GridWarm now has its own dashboard tab (moved out of Forecast) — only shown once a heat pump zone is configured, same on-demand pattern as the Circuits tab

## 3.9.1 - 2026-08-09

### Improvement
- Renamed the heat pump thermal model feature to GridWarm (dashboard card, sensor, docs, config comments)

## 3.9.0 - 2026-08-09

### Improvement
- New: heat pump thermal model (Phase 1, advisory only) — predicts each configured zone's temperature and heating cost from its own heat loss/gain, shown on a new Forecast tab card alongside COP
- Covers any number of rooms sharing one heat pump, plus a hot water tank, each modelled independently via a new `thermal_zones` block in `apps.yaml`
- Never writes to any climate/heating entity — prediction and display only

## 3.8.2 - 2026-08-08

### Fix
- Load Management's sensor was never actually being created — its `state` was passed as a raw float instead of a string, which HA's API rejects outright (confirmed against a real install's log, spamming a 400 Bad Request every 5 minutes)
- Load Management decision-log entries no longer embed live-changing figures in the reason text, which defeated the log's own dedup and would have spammed a new entry every 5 minutes while active

## 3.8.1 - 2026-08-07

### Improvement
- Plan table's Grid kWh column now also colour-coded (green at 0, same as Load/Charge/Battery)

## 3.8.0 - 2026-08-07

### Improvement
- New: main fuse load management, on by default at 100A — smoothly throttles the battery's own charge rate down to whatever headroom is left when the EV charger, hot tub, heat pump etc. combine with it, instead of letting site import risk tripping the main fuse
- Never discharges to "help" — only ever reduces the charge rate (down to 0 if genuinely needed), since draining the battery back out during a cheap-rate charging window would defeat the point
- Highest-priority check every tick, overriding even Storm Watch
- New Overview gauge showing live site import against the fuse rating, plus a banner while throttling is active
- Also colour-coded PV/Load/Charge/Battery kWh columns in the plan table (green the more favourable the value)
- Entities tab cards now cap their width so they wrap onto multiple rows instead of stretching thin across one

## 3.7.2 - 2026-08-07

### Fix
- Power Circuits label lookup now resolves the label's actual ID via `label_id("GridLock Power")` instead of a guessed `gridlock_power` slug, which didn't always match
- Shelly relays are now auto-detected by naming convention alone (any `sensor.*shelly*_power`), no label needed — the label still works for any other brand

## 3.7.1 - 2026-08-07

### Improvement
- New dedicated "Billing" tab — Daily cost history and Bill reconciliation moved out of Forecast into their own page

## 3.7.0 - 2026-08-07

### Improvement
- New "Bill reconciliation" card (Forecast tab): GridLock's own live cost estimate charted against the real Octopus bill entity, 28-day history
- Month-to-date bill vs estimate totals
- Daily breakdown by tagged circuit (blended-rate cost estimate) when any are detected, else an exact off-peak/on-peak cost split

## 3.6.4 - 2026-08-07

### Improvement
- Power Circuits tab moved out of Forecast into its own dedicated tab, hidden until at least one circuit is detected
- New "Daily energy — last 28 days" chart per circuit
- "Today" energy figure is now self-tracked per circuit instead of read off the Shelly's own lifetime/since-reset energy sensor, which wasn't actually scoped to "today"

## 3.6.3 - 2026-08-07

### Fix
- HA config directory detection now checks both `/homeassistant_config` and `/homeassistant/config` and uses whichever actually exists, instead of assuming a single fixed path

## 3.6.2 - 2026-08-07

### Fix
- Reverted the 3.6.1 `hassio_role` change (didn't fix it, disproved against Home Assistant's own Samba add-on)
- `map:` entries switched to the structured `type`/`read_only` syntax instead of the old shorthand, to fix `homeassistant_config` not mounting

## 3.6.1 - 2026-08-07

### Fix
- `hassio_role` raised from `default` to `manager` — `homeassistant_config:rw` was never actually mounting under `default`, so the fail-safe watchdog automation and the Power Circuits label bridge silently never installed, on every install to date

## 3.6.0 - 2026-08-07

### Improvement
- New: labelled power circuits — tag any power sensor (e.g. a Shelly relay) with a "GridLock Power" label in HA and it shows up as a live bar chart on the Forecast tab, no apps.yaml editing needed
- Labelled circuits are now subtracted from the whole-house load sample and forecast separately, so their own pattern doesn't distort the learned baseline
- EV charger now also shown on the same Power Circuits card, for consistency

## 3.5.8 - 2026-08-05

### Fix
- Added the missing STORM_HOLD row to the new Action key table

## 3.5.7 - 2026-08-05

### Improvement
- Replaced the Action column's hover tooltips with a plain, always-visible key table above the full plan

## 3.5.6 - 2026-08-05

### Improvement
- Added hover explanations for the Action column's Bypass and Forced Bypass pills, plus a summary tooltip on the column header

## 3.5.5 - 2026-08-05

### Improvement
- Plan table now labels deliberate cheap-import passthrough slots "Bypass" instead of "ECO" — battery held back on purpose, not self-consumption
- Renamed the genuine floor-forced case to "Forced Bypass" so it stays visually distinct (warning styling) from the new, cost-optimal "Bypass" label

## 3.5.4 - 2026-08-05

### Improvement
- Power Down now also rewards exporting above its own export-side baseline, on top of the existing import-reduction credit
- Saving Session tooltip and CSV export now show the export baseline alongside the import one
- Power Up's export baseline is discovered but not yet used in the plan

## 3.5.3 - 2026-08-05

### Improvement
- Plan table's Saving/Power Up tooltips now show the actual predicted baseline (kWh) alongside your real import, so a small reward is self-explanatory (proportional to a small baseline gap, not money left on the table) instead of looking unexplained
- New `session_baseline_kwh` field in the plan table and CSV export

## 3.5.2 - 2026-08-05

### Improvement
- Plan table's Saving/Power Up cells now show the expected reward in pence directly on the row, not just in a hover tooltip, and the column headers explain what each programme actually rewards (importing less / consuming more, not exporting) so a row showing ECO with 0 grid import doesn't read as "the reward wasn't worth it"
- Added Intelligent Octopus Go, EDF GoElectric, and E.ON Next Drive to the tariff comparison list (`compare_tariffs`) — rates checked against each supplier's own published figures; IOG's variable smart-dispatch bonus hours can't be represented in a static comparison, so it only reflects the guaranteed overnight window

## 3.5.1 - 2026-08-05

### Improvement
- Date/time axis labels added to the Forecast tab's three bar charts (Learned House Usage, Carbon Intensity, Real grid spend per day) — previously bare bars with no ticks, only a hover tooltip

## 3.5.0 - 2026-08-03

### Improvement
- Octopus Saving Sessions discovery now recognises both the new "Power Down" entity naming and the old "Saving Sessions" naming, and joins sessions via whichever service actually exists — old entities/services are removed in January 2027 per Octopus's own deprecation notice
- New: Octoplus "Power Up" (formerly Free Electricity Sessions) support — a genuinely separate programme from Power Down (rewards consuming *more* than a predicted baseline, credited in £ at your own unit rate, not octopoints; no join step, automatic once enrolled)
- The LP now weighs both programmes' real economics directly: Power Down's octopoints-per-kWh reward for reducing below a predicted baseline, and Power Up's £-per-kWh credit for exceeding one — both read from the integration's own baseline sensor (a genuine forward-looking per-half-hour prediction, not a guess), modelled with a MILP-safe formulation that can't be gamed and stays solvable even when a slot is unavoidably forced past its baseline in either direction
- Plan table (and dashboard) now shows a Power Up marker alongside the existing Saving Session one, plus the expected £ reward/credit per slot
- Session rewards are reported as their own figure, kept fully separate from the real grid import/export cost figures — they're real money, but not money reflected on the electricity bill

### Fix
- Caught and fixed a real Big-M bug before it shipped: the two session-reward MILP constraints each need a bound big enough to cover the "release" case in *both* directions, not just one — the initial version was infeasible (and reported a negative reward) whenever a slot was genuinely forced above a Power Down baseline, caught by a dedicated regression test built specifically to probe that case

## 3.4.3 - 2026-08-03

### Improvement
- New notification: once daily in the evening, GridLock checks tomorrow's plan for a genuine solar shortfall (reads the LP's own reserve_shortfall, not a hand-rolled load comparison, so it can't false-positive on a normal low-overnight-SoC summer day) and suggests plugging in the EV if solar alone won't cover the reserve

## 3.4.2 - 2026-08-03

### Improvement
- Saving Session join notification now includes a fresh, best-effort plan note — how much of the battery it currently expects to discharge across that specific session's window
- Plan table (and CSV export) now has a "Saving session" column marking every slot that falls inside a joined Saving Session window

## 3.4.1 - 2026-08-03

### Fix
- The 48h plan now respects EV concurrent-charging during dispatch slots (charge rate capped to `ev_concurrent_charge_kw`, battery export blocked) instead of only applying that rule live, to the current slot

## 3.4.0
- **Self-consumption and export now have separate £/kWh cost
  thresholds per mode**, replacing two special cases that made eco and
  max_profit harder to reason about (and, in eco's case, impossible to
  tune at all):
  - `eco` used to hard-block battery export outright (`export_ub`
    forced to 0 regardless of price) — replaced with a soft, much
    higher export-specific threshold (0.25 default). At typical
    Octopus Agile/IOG spreads this still sits above nearly everything,
    so day-to-day behaviour is effectively unchanged, but a genuinely
    exceptional price can now clear it instead of being hard-blocked
    no matter how good it gets. Self-consumption (using the battery
    for your own load) is untouched — same 0.09 default as before.
  - `max_profit` used to hard-force its degradation cost to 0
    regardless of what was configured, self-consumption and export
    alike — sold at literally any positive margin, including a
    fraction of a penny, and silently ignored an explicit override.
    Self-consumption cost is now a clean, respected 0 (unchanged
    behaviour); export gets a small real floor instead (0.03 default)
    — "go ham", but with a tiny buffer against pointless micro-cycling
    rather than zero threshold at all.
  - `balanced` is unchanged — same single 0.15 threshold (from 3.3.2)
    for both self-consumption and export.
  - New optional `export_degradation_cost` in `apps.yaml`, alongside
    the existing `battery_degradation_cost` (which now applies to
    self-consumption specifically).
  - Fixed a bug this change would otherwise have introduced in the
    Risk Profile Comparison panel: its per-mode forecast used
    `dataclasses.replace()` to swap in each mode's degradation cost for
    comparison, but only ever set `degradation`, not
    `export_degradation` — every comparison profile would have
    silently inherited whichever mode is *currently* live's export
    threshold instead of its own. Fixed before it could ship broken.

## 3.3.2
- **Balanced mode's default degradation cost raised from 5p to
  15p/kWh** — the Risk Profile Comparison panel showed balanced
  tracking max_profit within ~6% (£48.22 vs £51.47 forecasted), nowhere
  near eco. Checked directly against a real day's plan (3.5p cheap
  import, mostly 10-24p export): every single export slot in it
  cleared a 5p degradation cost, so balanced was in practice selling
  from the battery almost every day regardless of how good the window
  actually was. Verified before picking the new number — doubling to
  10p (the obvious first guess) only suppresses the weakest ~12 of 51
  real slots; the 15-24p range that makes up most of what was actually
  happening stays comfortably profitable even at 10p. 15p was chosen
  as the number that leaves only the genuinely best few slots per day
  (20-24p+) still clearing it, cutting out the routine daily cycling.
  This is a real trade-off (less forecasted profit for less wear), not
  a free improvement — override with `battery_degradation_cost` in
  `apps.yaml` if you want a different point on that trade-off.

## 3.3.1
- **Fix: a genuine solver timeout could surface as "Engine error"
  instead of the intended safe reserve-infeasible fallback.** 3.2.5
  added a hard time limit to both solver backends specifically so a
  hard MILP instance could never hang the app indefinitely — assumed a
  timeout would always come back as a plain non-optimal status. It
  doesn't, for GLPK specifically: confirmed directly against a real
  glpsol binary that when `--tmlim` cuts the search off *before* it
  ever finds a first feasible solution (as opposed to finding one and
  then running out of time), glpsol exits non-zero and PuLP raises
  `PulpSolverError` rather than reporting a status — which escaped
  `_solve_lp` entirely and hit the much broader "Engine error" handler
  instead, exactly as seen live in production right after 3.2.5 shipped
  (the failsafe still caught it and fell back to safe self-consumption
  correctly — this wasn't a safety issue, just the wrong path with a
  noisier error). `_solve_lp` now catches this and reports
  `infeasible=True` like any other non-optimal status. Also raised the
  solver time limit from 8s to 15s, since the real instance that
  triggered this was genuinely solvable, just slower than 8s allowed —
  still well within a single tick's budget even at 3 solves worst case.

## 3.3.0
- **The fail-safe watchdog (HA core automation + helpers) is now
  installed and kept up to date automatically** — no more manually
  copying `ha_support.yaml` into `/config/packages/` and restarting
  Home Assistant yourself. On every start the add-on writes/refreshes
  `packages/gridlock.yaml` directly into HA core's own config
  directory and asks HA to reload it live (`automation.reload`,
  `input_boolean.reload`, `input_select.reload`), so a brand-new or
  updated watchdog picks up without a full HA restart in the common
  case.
  - Needs a new permission: `homeassistant_config:rw` (read/write
    access to HA's own `/config`, not just this add-on's own
    persistent storage). Supervisor will prompt for approval on
    update; if it's declined or not yet granted, the add-on logs a
    clear warning and skips the sync rather than failing to start —
    the old manual copy-and-restart flow still works as a fallback.
  - Why this matters: this is the safety net specifically meant to
    survive AppDaemon itself hanging (see 3.2.5) — it's independent of
    the AppDaemon process by design, so it can't be something
    AppDaemon has to remember to set up for itself either. Making it
    automatic closes the gap where it could be silently missing (or
    stale) on a real, already-deployed install without anyone
    noticing until an incident needed it.

## 3.2.6
- **Docs only.** Expanded `README.md` (the add-on store's Info-tab
  intro) and `DOCS.md` (the Documentation tab) — feature list and
  hardware/account requirements, a tour of the dashboard's six tabs, a
  table of the three optimiser modes, a reference for the config knobs
  most worth knowing about (`reserve_margin_pct`, `target_daily_net_cost`,
  `floor_soc`, `min_export_pct`, `cheap_rate_threshold`, Storm Watch,
  SSEN), and a troubleshooting section (frozen dashboard/stuck tick,
  red-dot discovery, the real meaning of a Bypass row, the `!secret`
  gotcha). No code changed.

## 3.2.5
- **Fix: the app could hang for hours with no error logged, freezing
  the plan and every dashboard reading it.** Confirmed in production —
  the add-on's own log showed a single AppDaemon worker thread stall
  for over three hours mid-tick, then resume, with zero exception or
  traceback anywhere. Root cause: 3.2.3's PV-routing-priority fix added
  one binary "battery full" variable per slot, turning the solve from a
  pure LP into a MILP — and neither solver backend (GLPK, CBC) had a
  time limit configured, so a hard branch-and-bound instance on real
  data could in principle run indefinitely, blocking the app's single
  worker thread (and therefore every subsequent scheduled tick) until it
  eventually finished. Two changes: (1) both solvers now get a hard
  8-second `timeLimit` — if a solve can't finish in time it returns
  whatever it has (or nothing), which surfaces as `PlanResult.infeasible`
  and falls back to safe self-consumption, the same existing safety net
  already used for a genuinely-unsolvable reserve; (2) the PV-routing
  gate's Big-M coefficient is now `pv[i]` itself (the tightest valid
  bound — `pv_to_grid` can never exceed that slot's own PV anyway)
  instead of an arbitrary `1e5` constant, which was needlessly weakening
  the MILP's relaxation at every branch-and-bound node and is the likely
  reason it was slow to solve at all. A 96-slot solve on realistic data
  now completes in well under a second.

## 3.2.4
- **Fix: plan rows showing "⚠️ Bypass" when the battery fully covered
  load with zero grid import.** The plan table relabeled any ECO slot
  as Bypass purely because its *projected* SoC ended near the floor
  with no forecast PV — it never checked whether the slot actually
  needed the grid. Draining the battery down to the floor by the last
  slot before a cheap recharge is the reserve mechanism working exactly
  as intended, not a failure; only relabel a slot as Bypass when it
  genuinely had to import for load that slot (`grid_kwh > 0`).
- **Fix: "Planned outages" tile showing the literal string `1e-9`
  instead of `0`.** GridLock's own `set_state()` override nudges every
  real zero in a published attributes dict to `1e-9` (a workaround for
  Home Assistant silently dropping true-zero attribute values) — the
  web UI displayed that raw value unrounded, so zero planned outages
  rendered as `1e-9` in the tile's "active outage" colour instead of a
  clean `0` in green. Not a live-data problem — it happens regardless
  of which SSEN postcode is configured.

## 3.2.3
- **Fix: PV surplus could bypass the battery and export directly even
  while there was still headroom to charge.** The LP treated
  `pv_to_battery` vs `pv_to_grid` as a free economic choice — and once
  the on-peak reserve was satisfied, selling PV directly at a decent
  export rate often looked cheaper than storing it for later use, so
  the battery could sit pegged at whatever level overnight charging left
  it (e.g. ~75%) for an entire high-solar day while every kWh of surplus
  PV exported straight past it. That's not actually a choice the
  software gets to make: a Sigenergy inverter running self-consumption
  mode routes surplus PV into the battery until it's full in hardware,
  before any of it can reach the grid — no matter what the plan's own
  arithmetic says is more profitable. `pv_to_grid` is now hard-gated so
  it can only be nonzero once a slot's SoC is genuinely at capacity;
  since there's no "waste PV" variable, the solver's only way to
  balance the energy equation while the battery isn't full is to route
  surplus into `pv_to_batt` instead. A plain Big-M constraint on SoC
  alone isn't sound here (it goes infeasible below full — this needed
  one binary "battery full" indicator per slot instead, so it's
  technically a small MILP now rather than a pure LP for this one
  constraint). Separately verified — with the routing modeled correctly
  — that charging fully overnight from a cheap rate is *still* the
  right call whenever the export rate is decent, not a leftover bug:
  any headroom deliberately left for "free" solar to fill just displaces
  that same solar's real export revenue, which is worse than the small
  overnight import cost. Reducing overnight charge to "just the morning
  gap" on the assumption solar charging is free was the wrong fix; this
  release fixes the actual hardware-modeling gap instead.

## 3.2.2
- **Fix: battery cycling for load during genuinely cheap/off-peak
  slots.** With a fully-charged battery and nothing better to do with
  the charge, the LP still drained it to serve load during cheap
  slots — because battery self-consumption only costs the degradation
  rate in the objective (e.g. 5p/kWh), and that's often *less* than a
  genuinely cheap import rate (e.g. 10p), making the LP "prefer"
  cycling stored charge to "save" a few pence that were never really
  saved: that charge came from the grid at this same cheap rate a slot
  or two earlier (or gets topped up at it again shortly), so routing
  load through the battery instead of importing it directly is a real
  net loss (round-trip efficiency + degradation) for zero benefit. The
  old heuristic had this exact rule ("leave the battery alone and
  import instead" once already in a cheap slot); the LP rewrite dropped
  it. Off-peak load (whenever the battery isn't also charging that
  slot) now comes straight from grid or PV, never the battery.

## 3.2.1
- **New "Battery kWh" plan table column.** The only way to see how much
  battery a slot actually used was to subtract its SoC from the row
  above's — and that's exactly backwards to get wrong: a row's SoC is
  the level *after* that slot's own action, so a slot's real usage is
  (previous row's SoC − this row's SoC), not the other way round. Read
  the wrong direction and the best-priced export slot (which correctly
  sold the most) looks like it barely sold anything, while an ordinary
  ECO slot right after it (not selling anything, just serving a small
  load) looks like a big sale at a cheap price — confirmed against a
  real report that read it exactly backwards. `battery_kwh` is taken
  directly from the optimiser's own per-slot variables and needs no
  diff against any other row to mean something.

## 3.2.0
- **New `reserve_margin_pct` (default 0.15)**: the on-peak reserve
  constraint now holds back extra slack on top of the bare forecasted
  load for the rest of a peak stretch, rather than reserving for
  exactly 100% of a point-estimate. Why: the plan re-solves every 5
  minutes and can't claw back charge an earlier slot already exported
  or discharged — if the learned load forecast for a later slot drifts
  upward *after* an earlier slot already sold against the old, lower
  estimate, that energy is gone, and no amount of "try harder" in a
  later solve recovers it. A reserve built with zero margin cuts
  exactly to the wire against its own forecast being right, which real
  house load rarely is slot to slot — this is a direct, concrete
  response to a real report of the battery being sold down too far and
  landing in Bypass with genuine load still ahead of it. Set it to 0
  to go back to the exact-forecast reserve if your load is very
  predictable and you'd rather have the extra export; raise it further
  if you're still seeing Bypass you don't think should happen.

## 3.1.3
- **Fix: battery draining to empty and hitting Bypass mid-afternoon on a
  day forecast at 30-50+ kWh solar.** Root cause: Solcast only publishes
  a "today" and a "tomorrow" forecast sensor — the 48h horizon (added in
  the LP rewrite) reaches into the day *after* tomorrow for a large part
  of the day from any afternoon/evening "now", which neither sensor
  covers at all. `core/slots.py` was defaulting missing PV data to
  `0.0` — "assume zero solar", the single most pessimistic possible
  planning assumption — for that entire stretch, correctly-by-its-own-
  logic draining the battery for load it (wrongly) believed had no
  solar coming to offset it. Now falls back to the same time-of-day
  from 24h earlier (real Solcast data, already fetched, just for the
  wrong day) whenever Solcast's own coverage runs out, rather than
  inventing a zero.

## 3.1.2
- **Fix: the actual cause of the corrupted Plan tab.** 3.1.1 fixed a
  real bug (a stray NaN able to slip past a truthy-check guard) but it
  wasn't the one causing the reported corruption — confirmed by
  checking a pre-3.1.1 report against that same tick's still-intact
  `plan_html` string: every "missing" plan_table cell, without
  exception, was a value that should have been exactly `0`/`0.0` for
  that slot. Something between AppDaemon's `set_state()` and Home
  Assistant's own state storage silently drops any dict key or list
  element equal to exactly zero (also confirmed independently on
  `sensor.gridlock_solar_forecast`'s forecast points at night, where
  `pv=0` made the whole point vanish rather than read as zero).
  Rather than chase which exact layer does this, `GridLock.set_state()`
  now nudges every such value by a display-invisible epsilon
  (`1e-9`) before publishing — applied once at the single call site
  every sensor this app publishes goes through, so it covers all of
  them, not just plan_table. The web UI's one place that read a
  0/1 flag with a truthy check (the EV-dispatch column) is updated to
  compare numerically instead, since `1e-9` is still truthy in JS.

## 3.1.1
- **Fix: corrupted Plan tab** — real-world report showed the Action/EV kWh/
  SoC/Grid £/Total £ columns full of stray numbers and "NaN". Root cause:
  `pulp.value(x) or 0.0`, used to guard every solver read in
  `core/optimizer.py`, doesn't actually catch `NaN` — `NaN` is truthy in
  Python, so `float('nan') or 0.0` evaluates to `nan`, not `0.0`. A stray
  NaN reaching a published plan_table row correlated with that row
  arriving short by a few values, which silently misaligned every column
  after the gap in the web UI. Fixed at the source (`core/optimizer.py`'s
  `_val()` now explicitly rejects non-finite values, not just `None`) and
  defended in two more places: `gridlock.py` sanitises every plan_table
  cell and now hard-asserts each row's length before publishing it
  (dropping, not corrupting, a slot if this ever recurs), and the web UI
  independently validates row length before rendering. Also removes the
  one previously-intentional `None` in the row (the EV kWh cell) in
  favour of a number plus an explicit new `dispatch` column, since a
  `None` in the row was itself part of what made the row length variable.

## 3.1.0
- **Web UI visual overhaul**: action pill badges (CHARGE/EXPORT/ECO/
  STORM_HOLD/BYPASS) with a glowing warning treatment for bypass;
  price-heatmap-shaded rate columns (relative to your own configured
  `cheap_rate_threshold`, not a fixed pence figure); mini SoC progress
  bars in the plan table instead of raw percentages; KPI sparklines on
  Import/Export/Today-net/Saved-7d/Plan-cost tiles, all from real
  already-computed data (nothing fabricated); a live weather + Solcast
  yield + Storm Watch status widget in the header; an animated "⚠️
  BYPASS ACTIVE" banner and pulsing warning flow-line when the inverter
  drops into bypass; the Forecast tab's solar/SoC chart replaced with 3
  perfectly-aligned stacked charts (PV vs load, SoC curve, rate
  step-bars) sharing one synced hover tooltip; the Tariffs tab is now an
  interactive relative-cost bar comparison; the Entities tab groups
  discovered entities into Battery/Inverter/Grid/EV/Weather/Tariff cards
  with live connection-status dots; Log tab entries get a 🔴 prefix on
  bypass/fault entries.
- **New: switch `eco`/`balanced`/`max_profit` live from the web UI**, no
  AppDaemon restart — a 3-way segmented control in the header now
  actually changes the running strategy (via a new
  `input_select.gridlock_mode_override` helper, auto-created the same
  way `input_boolean.gridlock_enable` already was; "auto" defers to
  apps.yaml's `battery_risk_profile`, unchanged for anyone who never
  touches the control). This is the one functional change in this
  release — everything else above is presentation-only, reading data
  the engine already published.
- New `daily_savings_history` on `sensor.gridlock_savings` (baseline
  minus actual, per day) — feeds the Saved (7d) KPI sparkline; same
  already-tracked numbers `_savings_totals` sums, just kept per-day.
- New `cheap_rate_threshold` on `sensor.gridlock_status` — lets the web
  UI's heatmap/price colouring scale to your actual configured
  threshold instead of guessing at one.

## 3.0.0
- **Replaced the hill-climbing heuristic optimiser with a real linear
  program** (PuLP, GLPK-backed on this add-on's Alpine image). Solves
  the whole 48h/96-slot horizon jointly instead of searching step by
  step — the plan-cost figures should be equal or better than before,
  never worse, for the same rates/PV/load.
- **`battery_risk_profile`'s three values (`eco`/`balanced`/`max_profit`)
  are now real behavioural modes**, not just a degradation-cost scalar
  under one shared behaviour: `eco` now hard-blocks all battery-to-grid
  export (only direct solar surplus can be sold); `balanced` exports
  only where the margin clears the degradation cost, with an optional
  `target_daily_net_cost` cutoff; `max_profit` zeroes the degradation
  cost and sells any profitable margin, preserving only enough SoC for
  load until the next off-peak slot. Existing configs keep working
  unchanged — nothing new to set unless you want the daily-cost cutoff.
- **Hard on-peak reserve constraint**: the LP now guarantees enough SoC
  survives an on-peak stretch to cover the rest of its forecasted load
  before allowing further export/self-consumption drain, rather than the
  old soft export-cap heuristic doing the same job on a best-effort basis.
- **New 15-minute HA/Solcast failsafe**: if the SoC sensor or the
  Solcast forecast (when configured) goes continuously unavailable for
  more than 15 minutes, GridLock drops to local self-consumption
  immediately rather than keep planning against stale data — separate
  from, and faster to react to, the existing broad-exception safe mode.
- **Real-time bypass guardrail**: the inverter's own mode entity is now
  watched directly — an unexpected external change (manual override, a
  fault reverting it to `Unknown`/bypass) triggers an immediate re-plan
  instead of waiting up to 5 minutes for the next scheduled tick.
- **EV load separation**: the learned house-load profile now subtracts
  live EV draw while the car's actually charging, so plug-in events stop
  distorting the learned per-half-hour baseline.
- **Auto-reads nominal battery capacity and a hardware charge/discharge
  rate ceiling** from HA where available (a capacity sensor; the
  charge/discharge `number.*` entities' own declared `max`), clamping a
  misconfigured `apps.yaml` rate to what the inverter actually supports.
- **Multiple sites from one AppDaemon instance**: persisted state
  (learned load profile, savings history, decision log, cost tracking)
  is now namespaced per `apps.yaml` block, so a second `gridlock_<site>:`
  block no longer shares/corrupts the first site's files. An existing
  single-site install's state is migrated across automatically on first
  start under this version — nothing manual needed.
- **Internals split into a pure-Python `core/` package** (optimiser,
  dedup, failsafe, HA entity discovery, inverter/tariff/forecast
  providers) with no AppDaemon/HA dependency, plus a `tests/` unit-test
  suite that runs without a live HA instance
  (`pip install pulp pytest && pytest tests/`).
- **`conserve_battery_for_peak` is superseded** — the LP always paces
  battery use optimally across the whole horizon on its own; the key is
  still parsed (logged, not an error) but no longer changes behaviour.
- Read-only telemetry discovery added for GivTCP/Solis naming
  conventions (capacity/SoC/power) — control (mode switching, charge/
  discharge limits) stays Sigenergy-only; see the README's "Hardware
  support" section for why.

## 2.30.0
- **New `export_rate_kw` setting** — caps how fast EXPORT is allowed
  to sell per slot, separate from `discharge_rate_kw` (self-consumption
  still uses the full hardware rate for real load). Lowering it spreads
  the same total volume across more slots for a gentler peak discharge
  current. Defaults to `discharge_rate_kw` — **no behaviour change
  unless set explicitly**: tested at half rate on a real evening
  export window and found ~24% less total profit, not "the same
  money" — the good export window is only ever so many slots long,
  and once it runs out of slots to spread into, less total volume
  gets sold at a good rate overall. Worth setting deliberately with
  that tradeoff in mind, not as a blind default.

## 2.29.1
- **New "Charge kWh" column**, next to "Grid kWh". Reported directly:
  a CHARGE row showed Grid=4.41kWh against Load=3.91kWh but SoC only
  moved 1 point (1%→2%), which looked like the battery was somehow
  charging far slower than its rated rate. Root cause: CHARGE mode
  never discharges the battery for the concurrent load (it's served
  directly from the grid instead), so "Grid kWh" there was always the
  battery top-up *and* the house load added together — in this exact
  row, only ~0.5kWh of that 4.41kWh actually went into the battery,
  the rest was the load passing straight through. Verified against the
  exact reported numbers: 0.5kWh charge + 3.91kWh load = 4.41kWh,
  matching precisely. The new column isolates just the top-up amount.

## 2.29.0
- **Extended the planning horizon from 24h to 28h.** Root cause of
  the battery still hitting empty (and bypass) before the next
  off-peak window, even after the export-reserve fix in 2.28.0: for
  slots late in the evening (e.g. the export event, or the tail after
  it), the *next* off-peak window sometimes fell just past the exact
  24h boundary — invisible to `next_cheap_idx`/`remaining_deficit`,
  so there was nothing to ration EXPORT or self-consumption against.
  Confirmed directly: a slot at Thu 18:00 (from a plan built at Wed
  23:00) couldn't see the following off-peak window at all under the
  old 24h horizon; under 28h it's visible 5.5h ahead, exactly where
  the reserve logic needs it. The extra 4h always lands in the small
  hours of the next day (PV is correctly ~0 there regardless), and
  stays within Octopus's day-ahead rates and Solcast's forecast
  window for all but the very latest "now" times. ~22ms per plan
  recompute in testing (up from ~16ms), negligible against the
  5-minute tick; plan_table payload grows from ~8KB to ~9.3KB, still
  well under HA's ~16KB attribute limit.

## 2.28.1
- **Bypass mode now shows in the plan table itself**, not just the
  live status line. It was only ever computed inside `apply()` for
  whatever's happening right now — the plan table's row labels (and
  even row 0, "now") never reflected it, so a whole overnight stretch
  genuinely running in bypass would just show plain "ECO" throughout.
  Rows now show **"ECO (Bypass)"** wherever the forecasted SoC for
  that slot is at/near the floor with no PV expected — the same
  condition `apply()` uses live, just evaluated against the forecast
  instead of the live reading, so it's visible for the whole stretch
  it applies to rather than only whichever slot happens to be current.

## 2.28.0
- **EXPORT now reserves enough charge to reach the next off-peak
  window before selling anything further.** Reported directly: the
  evening export event was selling flat-out, and if that left too
  little behind, the following few hours before the next cheap window
  paid real grid cost for ordinary self-consumption. EXPORT now caps
  itself, per slot, at whatever's left over *after* protecting the
  same forecasted self-consumption need the pacing/weighting logic
  already tracks (`remaining_deficit`/`next_cheap_idx`) — it only
  sells genuine surplus beyond that, rather than everything down to
  the floor. No cap at all when there's no off-peak window in sight
  (nothing to reserve for) — a genuinely good, one-off export rate
  still sells flat-out exactly as before.

## 2.27.1
- **Added a fine-grained (0.05kWh) refinement pass after the main
  0.5kWh hill-climb**, to close small residual grid-import gaps the
  coarse step is too blunt to profitably fix. Reported directly: a
  tiny 0.06kWh shortfall at the very edge of the 24h horizon cost
  1.6p imported at peak rate — buying that same amount off-peak
  overnight would only cost ~0.2p, a clear win, but a whole 0.5kWh
  charge step costs more than the 1.6p it'd save (most of the step
  goes unused), so the coarse pass correctly left it alone. The new
  finer pass picks up exactly this kind of small, genuine improvement
  without changing how the coarse pass behaves for everything else.
  Negligible performance cost (~16ms per full plan recompute in
  testing, against a 5-minute tick interval). The hard no-peak-charge
  rule from 2.24.2 applies identically to both passes.

## 2.27.0
- **Self-consumption no longer rations available battery charge by
  default.** If there's charge above the floor, it's now spent
  covering the load in front of it, immediately — not held back for a
  hypothetically-better-value slot later in the same stretch. This
  reverts the default behaviour from the pacing/weighting work in
  2.23.0/2.24.1 for the ECO branch specifically; that logic never
  touched EXPORT decisions (a separate part of the optimiser) and
  still doesn't. The old behaviour (ration self-consumption toward a
  future off-peak window, and leave the battery alone during an
  already-cheap slot) is still available as an opt-in via
  `conserve_battery_for_peak: true` in `apps.yaml`, off by default.

## 2.26.0
- New **"Grid kWh" column** on the plan table, next to "Load kWh" —
  shows exactly how much of that slot's load actually came from the
  grid, so the "Grid £"/"Total £" columns (renamed from the plain
  "Cost"/"Total" they were before) are no longer something you have
  to take on faith. Every cost figure has only ever reflected real
  grid import at that slot's actual rate — nothing for banking energy
  for later, nothing speculative — but repeated questions about ECO
  slots "costing money" made clear the table wasn't showing its own
  working. Now it does: Load minus Grid is exactly what PV/battery
  covered for free.

## 2.25.1
- **Widened the bypass-mode trigger from `floor_soc + 0.5` to
  `floor_soc + 2.0`.** Reported from a real plan: SoC repeatedly
  bottomed out at 1-2% and stayed there, never hitting the old 0.5-point
  margin, so "Unknown" bypass never actually engaged despite the
  battery genuinely being empty in practice. Real SoC sensors report
  in whole percent and the BMS itself likely keeps some invisible
  reserve below what's shown, so requiring near-exact equality to the
  floor was never going to fire in the real world. Confirmed 1% and 2%
  now correctly trigger it while 3%+ doesn't.

## 2.25.0
- **New minimum export size** (`min_export_pct`, default 5% of battery
  capacity). Caught from a reported plan: an isolated slot with a
  merely-okay export rate sold a fraction of a percent of the battery
  for about a penny of genuine extra credit — technically a marginal
  improvement by the cost math, but not worth the SoC it spent right
  before a stretch that needed every bit of reserve to reach off-peak
  without hitting the floor. Now a whole contiguous export block is
  only kept if its total sale clears the threshold; anything smaller
  reverts to self-consumption. A genuinely good export window (like
  the big evening sell-off) is unaffected — it was always well above
  this threshold anyway.
- New `cheap_rate_threshold` documented in `apps.yaml` (default 0.10)
  — this already existed as a code default but was never actually
  written into the template; it governs both the off-peak pacing
  boundary and the hard no-peak-charging rule from 2.24.2.

## 2.24.3
- **Bypass mode now shows clearly in the status dot and decision log**,
  the same way ECO/CHARGE/EXPORT/EV Protection already do — it was
  only ever mentioned in the reason text before ("...battery at floor
  — bypass mode"), so it was easy to miss unless you read the full
  sentence. The state label itself now says e.g. "Self Consumption —
  Bypass", with its own amber dot colour.

## 2.24.2
- **Grid-charging is now a hard rule, not just cost-math discouragement:
  never charges on a peak-rate slot, full stop — the only exception is
  Storm Watch, which charges to target regardless of rate on purpose
  (a critical weather alert), and which bypasses the planner entirely
  rather than going through this rule.** Previously the optimiser only
  avoided peak charging because round-trip efficiency loss usually
  made it cost more than it saved — true for a flat two-tier tariff
  like IOG, but not guaranteed for a tariff with a genuinely tiered
  peak (e.g. a moderate day rate next to a much higher super-peak),
  where charging during the cheaper-but-still-peak slot could
  mathematically reduce total cost despite neither slot being
  off-peak. Now that's blocked outright: a slot only gets considered
  for CHARGE if its own rate is at or below the configured cheap-rate
  threshold.

## 2.24.1
- **Fixed pacing rationing evenly by time instead of by need.** Caught
  from a real reported plan: a 0.98kWh slot got nearly its full ask
  covered by the battery, then a 3.13kWh spike two slots later got the
  *exact same* ration and mostly had to import at 27.4p — because
  pacing (2.23.0) split the remaining headroom evenly across
  slots-until-off-peak, with no regard for which of those slots
  actually needs it. Now each slot's share is weighted by its own
  forecasted load-minus-PV against the whole stretch's total, so a big
  predicted load gets proportionally more of the remaining battery and
  a small one doesn't soak up a flat ration it didn't need. Same total
  budget, same floor-safe guarantee — just allocated where the plan
  already knows it'll matter.

## 2.24.0
- New **plan summary** — a one-sentence digest above the plan table
  (Overview and Plan tabs), e.g. *"Running mainly on self-consumption,
  pausing if your EV starts charging. export looks good in 9h (35p) —
  sells ~10% of battery capacity then. import drops to off-peak in
  12h. only a 10% top-up planned then — tomorrow's forecast (18kWh
  solar) covers the rest."* Every figure in it is read straight off
  the plan already computed each tick (dominant action, best export
  slot and its rate/volume, next off-peak window, the planned
  grid-charge top-up and tomorrow's solar forecast next to it) — not
  an invented explanation of the optimiser's reasoning, since it
  doesn't record one anywhere to honestly report.

## 2.23.2
- **Fixed the whole ingress page's `<script>` block silently breaking**
  in the browser ("Uncaught SyntaxError: unterminated regular
  expression literal"), introduced by the CSV export in 2.23.0. Root
  cause: the page template is a plain Python triple-quoted string, and
  the JS inside used `\n` (regex character class, and the CSV blob's
  line-join) — Python itself was interpreting those as real newline
  characters before the page was ever served, splitting a regex
  literal and a string literal across lines. Static checks against the
  source file didn't catch this (the escape sequences look correct on
  disk; the corruption only happens when Python evaluates the string),
  which is how it slipped through in 2.23.0/2.23.1 — now caught by
  actually evaluating the template the way the server does, not just
  reading the file. Fixed by making the template a raw string so
  Python leaves the embedded JS/CSS alone.

## 2.23.1
- Two follow-up fixes to the pacing/bypass logic from 2.23.0, both
  caught by direct questions rather than a bug report:
  - **Bypass mode no longer engages while PV is actively generating.**
    An empty battery with free solar arriving should still charge from
    it via normal self-consumption — bypass is only for "genuinely
    nothing useful to do," and absorbing PV is always useful.
  - **Self-consumption no longer spends stored battery charge while
    already sitting in a cheap/off-peak slot.** Discharging the
    battery to serve load when the grid import rate is already at the
    cheap threshold saves nothing over importing fresh, and costs a
    real round-trip efficiency loss for zero benefit — now it leaves
    the battery alone and imports instead, keeping whatever's stored
    available for the next expensive stretch.

## 2.23.0
- **Paced battery discharge toward the next off-peak window.** Plain
  self-consumption slots (no CHARGE or EXPORT candidate beat the
  hill-climb there — see 2.22.1) used to drain the battery at whatever
  rate the load demanded, which could hit the floor early in a long
  peak stretch and then import the rest of it at the full peak rate.
  Now, whenever a cheaper window is still visible later in the
  horizon, the remaining charge above the floor is rationed evenly
  across the slots left until then — recalculated fresh every slot
  from the actual battery level, so it self-corrects if PV covers some
  of those slots along the way. This only touches the "nothing better
  to do" fallback: a genuinely good EXPORT opportunity (or an active
  Saving Session, handled separately) still discharges flat-out, never
  paced.
- New **"Unknown" bypass mode**: once the battery's actually at the
  floor, GridLock now sends Sigenergy's documented bypass state
  instead of "Maximum Self Consumption" — the inverter has nothing
  left to give at that point, so there's no reason to leave it
  actively hunting for battery power that isn't there. Applies
  uniformly everywhere GridLock would otherwise command self-
  consumption (planned ECO slots, EV Protection, fault/safe-mode
  fallback), decided centrally in `apply()` from the live SoC reading.
- New **hardware discharge-cutoff safety net**: `floor_soc` only ever
  existed in GridLock's own 5-minute planning loop, with nothing
  stopping the real battery discharging past it if that loop ever hung
  mid-command. Now auto-discovers and syncs
  `number.sigen_plant_ess_discharge_cut_off_state_of_charge` (or your
  own override) to match `floor_soc` on every apply.
- **`floor_soc` default changed from 10 to 0.** If you're happy for
  the battery to reach empty, there's nothing to change; set it back
  above 0 in `apps.yaml` if you'd rather keep a margin.
- New **CSV export** on the Plan tab — downloads the full 24h plan
  table (rate, PV, load, action, SoC, cost, and each slot's import/
  export rank against the rest of the horizon) for anyone who wants
  to check GridLock's numbers themselves.
- Fixed the flow diagram's Battery node value label getting clipped
  off the bottom of the SVG.

## 2.22.1
- **Fixed a real planning bug**, caught from a user-reported full 24h
  plan: once the battery hit its floor, EXPORT slots kept selling PV
  surplus at whatever that slot's rate happened to be, instead of
  charging the empty battery — traced one exact figure (a reported
  "-20.5p" cost with SoC flat at the floor) to precisely 1.60kWh PV
  surplus × 12.8p, confirming zero battery discharge was actually
  involved despite the row being labelled EXPORT. Now, when there's
  nothing left to discharge, the slot falls back to self-consumption
  instead of still selling the PV.
- End-to-end effect (verified against a scenario shaped like the
  reported data): the optimiser now holds the battery back through
  mediocre-rate morning/midday windows — still capturing PV-overflow
  revenue automatically whenever the battery's already full, same as
  before — and concentrates the actual battery discharge into the
  genuinely best rate window later in the day, instead of squandering
  charge early at a fraction of the price it could fetch a few hours
  on.

## 2.22.0
- New **thermal derating**: once the inverter's temperature reads
  above 60°C, every charge/discharge command GridLock sends now gets
  scaled down (linear taper to 25% by 75°C, same thresholds already
  shown on the Battery health panel). Heat in power electronics scales
  roughly with current², so a lower commanded rate genuinely reduces
  further heat generation — an extra safety margin on top of whatever
  thermal protection the inverter already has built in, not a
  replacement for it (unverified what that protection actually is).
  Verified the derate curve at every boundary before shipping,
  including against a real reported 62.4°C (→ 88% of configured rate).
  Shown on the Battery health panel whenever it's actively reducing
  the rate, and in the decision log's reason text.

## 2.21.0
- New **carbon intensity** tracking (Forecast tab) — GB grid
  gCO2/kWh from National Grid ESO's free public API, 30-min blocks
  matching GridLock's own slot size, colour-coded by the API's own
  very-low/low/moderate/high/very-high bands. Informational only,
  not fed into cost planning — no solid basis to pick a £-per-gCO2
  conversion rate, so it's shown, not decided on.
- New **risk profile comparison** (Forecast tab) — once a day,
  alongside the existing plan-accuracy forecast snapshot, also
  computes what `eco`/`balanced`/`max_profit` would each have
  predicted for that day using the same real rates/PV/load, then
  sums across every day recorded. Not a real-outcome backtest (that
  would mean running all three profiles continuously rather than
  just the active one — too expensive to do every 5 minutes) but a
  genuine forecast-vs-forecast comparison building up over time,
  cheap since it only runs once daily.
- Fixed a bug in the day-rollover logic that would have silently
  wiped the "forecast" (plan accuracy) and any profile-comparison
  data recorded earlier that day — it was replacing the whole day's
  history entry instead of merging into it. Caught before it could
  lose real data, verified with a multi-day rollover test.

## 2.20.1
- Bumped the `balanced` risk profile's degradation cost from 3p/kWh
  to 5p/kWh — 3p meant the optimiser would actively discharge the
  battery for margins that barely covered assumed wear, especially on
  cheaply-acquired overnight charge. `eco` (9p) and `max_profit` (1p)
  unchanged.

## 2.20.0
- Storm Watch panel redesigned to match the SSEN/Battery health tile
  style, for visual consistency across the Forecast tab.
- Ran a full audit of apps.yaml against the four-piece override
  wiring (gridlock.py fallback chain, Configuration tab options +
  schema, run script) — all 15 overrides now confirmed consistent
  across every piece, closing the gap where the schema bug slipped
  through last release.
- New **Daily cost history** chart (Forecast tab) — real grid spend
  per day over the last 28 days, reusing the same data already
  persisted for the Savings feature.
- New **plan accuracy** tracking: snapshots the plan's own 24h cost
  forecast at the start of each day, then compares it against what
  actually happened once the day ends — shown as plain "predicted £X,
  actual £Y" figures, not an invented accuracy score.
- New **proactive notifications** for Storm Watch starting/clearing, a
  Saving Session being joined, and EV Protection engaging — always to
  HA's persistent_notification (no setup needed), and optionally also
  to a specific `notify_service` (e.g. your phone) if configured.
  Fires once per event, not every 5-minute tick it continues.

## 2.19.1
- Fixed the plan table's Cost/Total columns (and "Plan cost 24h")
  showing rising cost during pure self-consumption slots, before any
  real grid import was happening — a battery_risk_profile degradation
  assumption was bleeding into the displayed figures. Self-consumption
  discharging your own battery to serve load doesn't touch a meter, so
  it now correctly shows £0 for those slots; only real grid import/
  export shows a cost, matching what you'd actually see on a bill.
  The degradation cost still discourages the optimiser from cycling
  the battery for thin arbitrage margins internally — it's just no
  longer mixed into the user-facing £ figures. Verified against a
  synthetic overnight scenario (SoC draining to the floor): every
  slot above the floor now shows exactly £0.00, cost only appears
  once real grid import begins.

## 2.19.0
- **Fixed another uncommented-placeholder bug**: `battery_degradation_cost:
  0.03` was live in the shipped apps.yaml template — same class of issue
  as the export-value one just fixed. It's now commented out (an
  optional override), which also means it would have silently blocked
  the new setting below from ever taking effect for anyone using the
  template as-is.
- New `battery_risk_profile` setting (eco / balanced / max_profit) —
  a friendlier dial on the existing degradation-cost deterrent (the
  optimiser's only real lever against cycling the battery for thin
  arbitrage margins) rather than a new invented wear model, since
  there's no solid Sigenergy degradation-vs-cycle-depth data to build
  one from. eco needs a much bigger price spread before it'll
  discharge; max_profit takes any margin above cost; balanced matches
  today's existing default (unchanged behaviour if you don't set it).
  An explicit `battery_degradation_cost` still overrides the profile.
- New **Battery health** panel (renamed from System temperature) adds
  a State of Health tile (auto-discovered, prefers the plant-level
  aggregate) alongside the existing temperature ones, plus a line
  showing the active risk profile and its effective £/kWh threshold.

## 2.18.0
- **Fixed a real bug**: `daily_export_value_entity` in the shipped
  apps.yaml template was uncommented, pointing every fresh install at
  a placeholder entity name that doesn't exist for anyone — silently
  making "Today net" ignore all export credit (defaulted to £0) unless
  someone happened to override it correctly. Also had no auto-discovery
  or Configuration tab override at all, unlike every other entity.
- Export cost now auto-discovers the same way import cost already did
  (sibling `_current_accumulative_cost` sensor off the export MPAN),
  plus a `daily_export_value_entity_override` Configuration tab field
  and it's now shown in Discovered Entities.
- New: GridLock also tracks its own running import/export total every
  tick from live grid power + direction + rates — used automatically
  whenever the Octopus sensor is missing or reports unknown/
  unavailable (so "Today net" is never silently wrong for want of a
  working sensor), and always shown as a tooltip on the Today net tile
  labelled as a calculation, not billing data, so it's never confused
  with the real figure when both are available.

## 2.17.0
- New **savings tracking**: GridLock now runs a shadow
  self-consumption-only battery alongside the real one, tick by tick,
  using the same real PV/load/rate readings — the gap between what
  that hypothetical would have cost and what was actually paid (from
  the existing real net-cost sensor) is what the active plan is
  actually worth. New `sensor.gridlock_savings` (today/week/month/
  all_time), plus a "Saved (7d)" tile on the Overview page. History is
  persisted so week/month totals survive restarts; resets daily so a
  bad day can't compound forever into a misleading baseline.

## 2.16.1
- Saving Sessions now shows actual Octopoints earned per session
  (`rewarded_octopoints`, already in the Octopus integration's own
  data — no calculation needed) instead of just the pts/kWh rate, plus
  a running total across every settled session. Shows "pending" for
  sessions Octopus hasn't settled yet (usually the day or two after a
  session ends).

## 2.16.0
- Removed the self-updater feature (`update_repo`/`update_token`/
  `auto_update`) — this required a fine-grained GitHub PAT and was
  redundant with the Supervisor add-on's own update mechanism (HA's
  Add-on Store already handles this), so it added a security-sensitive
  config option nobody needed to see.
- `gridlock.py` no longer tracks its own separate `VERSION` — it now
  reads the add-on's `config.yaml` version at startup (the single
  source of truth for the add-on install path), instead of two version
  numbers that had to be bumped in sync by hand on every release.
- Removed references to other projects from the docs/comments —
  everything here describes GridLock's own behaviour on its own terms.

## 2.15.0
- Live power flow diagram is now Sankey-style: each line's thickness
  scales to that flow's actual kW, relative to whichever flow is
  biggest right now, instead of every line being the same width. The
  centre hub also grows/shrinks with total flow. Makes it obvious at a
  glance where most of the power's actually going, not just that it's
  flowing.
- Dropped the self-updater block from apps.yaml's template — it's
  only relevant to the older HACS/manual install path, not this
  Supervisor add-on (which updates through the HA Add-on Store), and
  was just clutter in the config every add-on user sees. Still fully
  documented in the README for HACS installs, and the code itself is
  unchanged.

## 2.14.2
- SSEN Power Track no longer shows a misleading "0 local fault(s)"
  when no postcode is set (polling is off until one's configured, so
  it was always reading as "all clear" by default) — now says plainly
  that polling is off and where to set the postcode.

## 2.14.1
- Fix Inverter/Battery cells in the System temperature panel showing
  the identical value — every Sigenergy entity is namespaced
  "sigen_inverter_..." regardless of which subsystem it's actually
  about (battery SoC is literally "sigen_inverter_battery_state_of_
  charge"), so matching on "inverter" as a keyword matched everything
  and both discoveries landed on the same sensor. Now matches "pcs"
  (Power Conversion System — the actual inverter internals) first,
  explicitly excluding anything with "cell"/"battery" in the name.
- Inverter temp / Battery cell temp now show up in the Discovered
  Entities panel like every other auto-discovered entity, plus new
  Configuration tab overrides (`inverter_temp_entity_override`,
  `battery_temp_entity_override`) and apps.yaml keys, for setups where
  the "pcs"/"cell" keywords still pick the wrong sensor.

## 2.14.0
- Decision log now drops in a "Still: ..." check-in once an hour even
  when nothing's changed, instead of going completely silent for
  however long the plan stays steady — a long quiet stretch is normal
  (most ticks change nothing) but looked identical to the engine
  having stopped.
- New **System temperature** panel on the Forecast tab — auto-discovers
  the Sigenergy inverter and battery-cell temperature sensors, shown
  as colour-coded tiles (green/amber/red). Solar and battery
  efficiency both fall off in high heat; this is a sanity check on the
  forecast, not a factor fed into it (no reliable derating curve to
  calculate that from).
- The 24h plan table now has **Cost** (this slot's £ cost/saving) and
  **Total** (running total through that slot) columns — makes it
  possible to see which slots are actually moving the needle rather
  than just the 24h total.
- Plan rows are now tinted by action (green charge, cyan export/
  session, amber hold/EV-protection, grey eco) instead of just the
  Action column text, for a faster scan down 48 rows.

## 2.13.1
- Merged the Forecast tab's Solar forecast and Battery forecast charts
  into one **Energy forecast** chart — solar generation as bars against
  the planned battery % as a line, on a shared 24h timeline. Also fixes
  the previous Solar chart rendering as a flat line: it was aggregating
  by hour across however many days Solcast happened to return (could be
  a week+ on some accounts), so a handful of far-future days dwarfed the
  scale and every real bar rounded down to nothing. The new chart is
  built from the same 48 half-hour slots the plan itself uses, so it's
  always exactly the next 24h.

## 2.13.0
- Saving Sessions now show real dates (e.g. "29 Jul, 18:00") instead
  of just a weekday, which was ambiguous across months.
- New `storm_watch_entity_override` Configuration tab field, matching
  the existing `ssen_postcode_override` pattern — Storm Watch can now
  be set from apps.yaml (`storm_watch_entity:`) or the add-on's
  Configuration tab, whichever's easier.
- Clearer "not found" message in the Discovered Entities panel,
  pointing at the Configuration tab as well as apps.yaml.
- Nav bar reordered by how often each tab actually gets used:
  Overview, Plan, Forecast, Tariffs, Entities, Log (Entities/Log are
  mostly one-time setup/diagnostic, so they moved to the end).
- "Plan cost 24h" and "Today net" tiles are now colour-coded — green
  when the plan nets you money (zero or negative cost), amber when
  it's going to cost you, so it's readable at a glance.
- New **Battery forecast** chart on the Forecast tab — the planned
  battery % over the next 24h, i.e. the actual "battery calculator"
  behind the plan (was already computed for the optimiser, just never
  shown).
- New **Learned house usage** chart on the Forecast tab, showing the
  per-half-hour load profile GridLock has learned from live readings —
  previously tracked internally but invisible in the UI.

## 2.12.0
- Add a Configuration tab (Supervisor add-on's native UI) exposing
  entity overrides for anything auto-discovery might get wrong:
  EV charging/power, IOG dispatch, import/export rate, saving
  events, grid/battery/load power, SSEN postcode. Written to
  addon_overrides.json, read as a fallback between apps.yaml's own
  values and auto-discovery — apps.yaml itself is never touched.
  Not a "select your inverter/EV brand" system (that would need real
  entity-naming data from other hardware brands to build reliably,
  which isn't available) — a form-based way to fix discovery misses
  without hand-editing YAML, for the hardware GridLock already
  supports.
- grid_power_entity / battery_power_entity are now also overridable
  directly in apps.yaml (previously had no override path at all).

## 2.11.0
- Add a **Forecast** tab: Solcast solar forecast as a bar chart
  (today/tomorrow totals + hourly breakdown), Storm Watch status,
  SSEN Power Track outage status, and upcoming Saving Sessions —
  all data GridLock already pulled in but never surfaced anywhere.
- New sensor.gridlock_solar_forecast and sensor.gridlock_storm_status
  publish this so it's available outside the web UI too.

## 2.10.0
- Surface Storm Watch (MeteoAlarm) and SSEN postcode config in the
  Discovered Entities panel — previously invisible there since
  they're user-configured, not auto-discovered.
- Split the action tape: a compact "Next up" preview stays on
  Overview, full 24h detail moves to its own **Plan** tab.

## 2.9.3
- Fix the actual "Loading…" root cause, found via the browser console
  (Firefox): `Uncaught SyntaxError: unexpected token: identifier` at
  the one place in the page's JS with a backslash-escaped apostrophe
  (`GridLock\'s`). The source file has the correct two-character `\'`
  escape, but something between the add-on and the browser (Ingress
  proxy content handling, most likely) was stripping the backslash,
  truncating the string early and leaving `s plan changes...` to be
  parsed as JS. Removed the only escaped apostrophe in the file rather
  than rely on an escape sequence that isn't surviving the trip intact.

## 2.9.2
- Send `Cache-Control: no-store` on the web UI's page response — it
  has no separate .js file (the JS is inline in the HTML), so a
  cached page silently serves stale code after every update with no
  visible sign anything's wrong.

## 2.9.1
- Fix the web UI hanging on "Loading…" forever with no error: it was
  making 20+ sequential blocking HTTP calls to HA's API per page
  load (one per entity), so any single slow one stalled the whole
  response with nothing to show for it. Now fetches all states in one
  bulk call. Also added a 15s client-side timeout so a genuine failure
  shows an error instead of hanging indefinitely.

## 2.9.0
- Add a readable decision log: a running history of what GridLock
  actually did and why (state changes, not every 5-min tick), viewable
  in the web UI's new **Log** tab instead of only ever seeing the
  current status.
- Add this changelog.

## 2.8.3
- Split the web UI into tabs (Overview / Entities / Tariffs) behind a
  sticky top nav instead of one long scrolling page.
- Flow diagram scales to fill most of the screen width, with a
  pulsing glow on active nodes/lines and a glowing hub dot.

## 2.8.2
- Fix EV dispatch kWh: Octopus merges contiguous slots into one
  dispatch window and reports one total for it — that total was being
  shown on every slot inside the window instead of split across them.

## 2.8.1
- Fix PV power triple-counting in the flow diagram — Sigenergy exposes
  both an aggregate and four per-string PV power sensors at once; only
  the aggregate is used now.

## 2.8.0
- Add an EV node + protection badge to the live power-flow diagram.
- Surface PV/Grid/Battery/Load/EV power entities in the Discovered
  Entities panel so discovery failures are visible instead of silent.

## 2.7.0
- Add a live animated power-flow diagram (Solar/Grid/Battery/Home) to
  the Ingress web UI.
- Track how much energy Octopus's Intelligent dispatch has committed
  to the car (planned/completed kWh).
- Fix the action tape not reflecting live EV Protection/Storm/Session
  overrides for the current slot — it showed the theoretical
  battery-only plan even when a live override was actually applied.

## 2.6.0
- Learn real house-load usage from history instead of a flat daily
  average, via an auto-discovered power sensor.

## 2.5.x
- Fix export day-rate discovery and Hypervolt/Octopus entity naming
  drift across integration versions (dead/restored duplicate entities
  picked over the live ones).

## 2.4.x
- Auto-discover Octopus and Hypervolt entities by naming pattern —
  no manual entity ID config needed for a single account/meter/charger.
- Self-heal on a broken `apps.yaml` (backs up and restores the
  template) instead of silently failing to start.
- Fix `set -o errexit` silently killing the add-on's startup script on
  any non-zero exit from its helper scripts.

## 2.3.x
- Fix AppDaemon config persistence (`addon_config` maps to `/config`
  inside the container, not `/addon_config`).
- Fix missing `latitude`/`longitude`/`elevation` required by AppDaemon,
  pulled from HA core's own config at startup.

## 2.2.x and earlier
- Initial Supervisor add-on packaging (HACS-style install, bundled
  AppDaemon runtime, no separate AppDaemon add-on required).
