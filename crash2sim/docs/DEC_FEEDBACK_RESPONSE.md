# Response to Dr. Tang's feedback (Nov 20 follow-up)

Branch: `dec-feedback` · everything below runs from `crash2sim/`.

Project goal, as Dr. Tang put it: **recreate a crash from a report, then examine how changing ADAS
behaviour or environmental conditions about 5 seconds before the crash (weather, lighting,
longitudinal/lateral control) affects the outcome.**

---

## 1. Consistent extraction (agent / SKILL)

**Problem, shown on our own data:** two team members rebuilt the same CIREN case (3-C4-2017-002 =
Marco's "case 11" = our `CIREN_8392`) and got different numbers:

| | Case 11 (case pages, by hand) | Facts layer (export + EDR, by rule) |
|---|---|---|
| Focus speed before the event | 80 km/h (assumed from limit) | **87.5 km/h** (EDR mean, −5 s … brake onset) |
| Focus brake onset | ~1 s before impact, 0.7 g | **1.5 s**, 2.1 m/s² (EDR) |
| Focus impact speed | ~55 km/h | **70.6 km/h** (EDR) |
| Civic impact speed | ~55 km/h | ~41 km/h (delta-V + masses) |
| Closing speed | ~110 km/h | ~112 km/h |

Both match the closing speed, but split it differently: the case pages don't show the EDR.

**What we built**
- `src/crash2sim/facts.py` - **deterministic facts layer.** Scenario type, vehicle roles, light/weather/
  surface, body types, EDR speed/brake onset/deceleration and validation targets (EDR impact speed,
  closing speed from delta-V) are extracted by fixed rules, each with provenance
  (`edr` / `coded` / `derived` / `enriched` / `default` / `assumed`).
- **Structured prompt:** the LLM receives the facts as `FIXED FACTS` plus an explicit list of the
  fields it must fill; afterwards the facts are forced back onto its output (any change is logged in
  `provenance.json`). The LLM only decides what the report genuinely does not say.
- `--backend facts`: no LLM at all - facts + documented defaults (`config/defaults.json`).
  On CIREN_8392 it reproduces the crash with **no hand tuning**: Focus impact 74 vs 70.6 km/h (EDR),
  Civic 44 vs ~41 km/h, closing 118 vs ~112 km/h.
- **SKILL:** `.claude/skills/crash-report-to-scenario/SKILL.md` - a fixed 6-step procedure for Claude
  (convert → facts → fill only listed gaps → spec + evidence table → run + validate → fixed report
  format). Works in Claude Code from the repo, or uploaded as a skill in claude.ai.
- `eval_consistency.py` - runs the same report N times and measures per-field agreement, **with vs
  without** the facts layer, and optionally simulates every run to show the spread in outcome.

```bash
python eval_consistency.py --backend ollama --runs 5 --compare-facts --simulate
```
> Still to run on a laptop with Ollama: the LLM numbers for this comparison (my build environment
> cannot download model weights). The rule-based backends are deterministic (100 % agreement).

## 2. Night demo + which parameter controls sunlight

- Video: `outputs/night_demo/CIREN_8392_day_vs_night.mp4` (side by side) and `CIREN_8392_night.mp4`.
- **The parameter:** `Storyboard/Init/GlobalAction/EnvironmentAction/Environment/Weather/Sun@illuminance`
  (lux). We tested each candidate in esmini 3.x: only **`illuminance`** changes the rendered brightness;
  `TimeOfDay@dateTime` and `Sun@elevation` are stored but don't change the image.
  Brightness is roughly proportional to lux: 90 000 = full day; **real night values (< 1 000 lux)
  render black**, so videos use 20 000 lux as a "visible night".
- **Important for the goal:** in esmini, lighting and weather are *visual only* - the day and night runs
  crash at exactly the same time and speed. To study how environment affects the outcome, the effects
  must be modelled → section 4.

## 3a. GPS and weather from reports

| Source | GPS | Crash time | Weather / light |
|---|---|---|---|
| CIREN / CISS | **No** (removed for privacy; only a masked ZIP of the driver's residence) | year + month only | coded categories (Clear, Dark, Dry) |
| FARS (fatal crashes) | **Yes** (LATITUDE/LONGITUD) | to the minute | coded categories |
| SGO (ADS/ADAS) | city + state | date + time | coded fields / narrative |
| State police reports | often lat/lon or address | to the minute | coded + narrative |

**Built:** `src/crash2sim/enrich.py` + `scripts/enrich_report.py`. Given lat/lon + time it computes the
**sun elevation/azimuth/illuminance** (NOAA algorithm, offline) and pulls **hourly historical weather**
(Open-Meteo archive / ERA5, free, needs internet) → weather, precipitation, wet/icy surface. The facts
layer then prefers this over coded categories, and the scenario gets the exact sun position and time.
For CIREN, enrichment is not possible (no GPS/hour) - coded categories are used.

## 3b. More CIREN scenarios and other report types

- `scripts/ciren_batch.py data/raw/*.xlsx` converts many exports at once, scrubs personal data, writes
  draft specs (facts + defaults) and a triage table: crash type, template supported?, EDR present?
  → `--run` simulates every supported case.
- **Ask:** export 10-20 more CIREN cases from Crash Viewer (prefer cases with EDR; types: head-on,
  rear-end, left turn across path). Single-vehicle / fixed-object cases (like case 189) go to the
  trajectory-replay approach in `ciren_reconstructions/`.
- Next report types: **FARS** (adds GPS + exact time for enrichment), **CISS** (same format as CIREN,
  larger sample), **SGO** (real ADS/ADAS crashes).

## 4. The goal: what if ADAS or the environment had been different in the last 5 s?

`whatif.py` recreates a crash, then reruns it in esmini under a grid of
**environment** (as reported / day / wet / fog / icy) × **ADAS** (none / AEB camera / AEB radar /
lane keeping on the drifting car / AEB + LKA). The simulation starts ~5 s before the reported impact,
matching the EDR window.

```bash
python whatif.py CIREN_8392 --videos
```

How environment changes behaviour (`config/environment_effects.json`, tunable):
- **surface → friction** caps all braking (dry 0.8 g, wet 0.55 g, ice 0.2 g)
- **light/weather → driver reaction time** (relative to the reported conditions)
- **light/weather → sensor range**: camera 150 m day / 70 m night, ×0.35 in fog; radar ~160 m, ×0.9 in fog
- AEB: brakes when TTC < 1.6 s **and** the target is within sensor range
- LKA: steers the departing car back 0.4 s after the drift starts; unavailable in snow

**Result - CIREN_8392 (real head-on, night):** `outputs/whatif/CIREN_8392/outcome_matrix.png`

| | no ADAS | AEB camera | AEB radar | LKA on drifting car |
|---|---|---|---|---|
| as reported (night, dry) | 113 km/h | 105 | 101 | **avoided** |
| day | 93 | 82 | 82 | **avoided** |
| wet road | 124 | 124 | 122 | **avoided** |
| fog | 126 | 122 (camera blind) | 101 | **avoided** |
| icy road | 151 | 151 | 150 | **avoided** |

(closing speed at impact; the as-reported cell gives Civic ΔV 59 km/h vs **60 km/h measured by CIREN**)

Findings:
1. **AEB alone cannot prevent this head-on** - braking only the car that stayed in its lane reduces the
   closing speed by ~10 %. The crash is prevented only by **lateral control on the departing car** (LKA/ELK).
2. **Camera AEB loses most of its benefit at night and in fog**; radar keeps it.
3. **Daylight alone** (shorter reaction) cuts the closing speed from 113 to 93 km/h.
4. A **wet or icy road** makes it worse for everyone (less braking for both cars).

Rear-end (`CISS_A1`, placeholder report): AEB avoids the crash in dry/day/fog, reduces it on wet roads,
and does nothing on ice. `python whatif.py CISS_A1`

## Limits
- Effect values (reaction add-ons, sensor ranges, AEB/LKA parameters) are engineering assumptions in a
  config file - Bosch input on realistic ADAS parameters would make the results much stronger.
- No crash physics after impact; severity = closing / relative speed and momentum ΔV.
- The LLM consistency numbers still need to be run with Ollama.
