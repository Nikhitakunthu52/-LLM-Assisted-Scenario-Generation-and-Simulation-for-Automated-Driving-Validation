---
name: crash-report-to-scenario
description: Turn an NHTSA crash report (CIREN/CISS Crash Viewer .xlsx export, or a report JSON) into a validated esmini OpenSCENARIO scenario with the same fixed procedure every time - facts by rule, gaps labelled, every value traceable. Use for "convert this crash report", "make a scenario from CIREN case X", "extract the scenario parameters".
---

# Crash report → esmini scenario (consistent extraction)

Goal: two people (or two runs) given the same report must end up with the **same scenario**.
So facts are extracted by code, never re-typed, and only real gaps are filled - each one labelled.

Work from the repo folder `crash2sim/`. Python deps: `pip install -r requirements.txt`.
esmini: `ESMINI_BIN` set in `.env` (see `docs/FRIDAY_GUIDE.md`).

## Procedure - do every step, in order

### 1. Convert the raw export (privacy first)
```bash
python scripts/ciren_to_report.py data/raw/<export>.xlsx --id CIREN_<caseno>
# several at once:
python scripts/ciren_batch.py data/raw/*.xlsx
```
- Raw `.xlsx` exports contain medical, demographic and drug/alcohol data. They stay in `data/raw/` (gitignored).
- Never copy occupant, injury, race, age or medical details into any output, prompt, commit or message.

### 2. Extract the fixed facts (no judgement)
```bash
python -c "import json,sys; sys.path.insert(0,'src'); from crash2sim import facts; \
r=json.load(open('data/reports/<file>.json')); f=facts.extract_facts(r); print(facts.facts_prompt_block(f)); print(f.validation)"
```
This gives, with provenance (`edr` / `coded` / `derived`):
- scenario type (manner of collision), vehicle roles (who left the lane / who was struck / who turned)
- light, weather, surface, vehicle body types
- EDR: speed before braking, brake onset, deceleration, impact speed
- validation targets: EDR impact speed, closing speed from delta-V + curb weights

**Do not change any FIXED FACT.** If a fact looks wrong, say so in the report-back; don't overwrite it.

### 3. Fill only the listed gaps
For each field under "FIELDS YOU MUST FILL":
1. Look for it in the narrative. If found, use it; source = `narrative` with the quote (≤ 15 words).
2. Otherwise use `config/defaults.json` (reaction time by light, braking by surface, …); source = `default`.
3. Only if neither fits, choose a value and justify it; source = `assumed`.

Common gaps: speed of a vehicle without EDR, reaction time, when a lane departure started, initial gap.

### 4. Write the spec + evidence table
- Spec: `data/ground_truth/<report_id>.json` (schema: `src/crash2sim/schema.py`), with
  `"validation_targets"` copied from step 2.
- Evidence table in the reply: `field | value | source | evidence`. Every field appears once.

### 5. Validate and run
```bash
python run_pipeline.py --backend ground_truth --reports "data/reports/<file>.json" --video
```
Check: schema valid → esmini runs → `validation.json`. Impact speeds should be within ~10 % of the
EDR/delta-V targets. If not, revisit only `assumed`/`default` fields (never the facts), rerun, and
record what changed and why.

### 6. Report back (fixed format)
```
Case: <id>  Type: <scenario_type>  Roles: ego=<Vn>, other=<Vn>
Facts (rule-based): <n>   Narrative: <n>   Defaults: <n>   Assumed: <n>
Validation: other impact <sim> vs <EDR> km/h | closing <sim> vs <delta-V> km/h
Assumptions that matter most: <1-3 bullets>
Files: data/ground_truth/<id>.json, scenarios/generated/ground_truth/<id>.xosc, outputs/ground_truth/<id>/
```

## Crash types
Templates exist for `rear_end`, `ltap_od` (left turn across path, opposite direction), `head_on`.
Single-vehicle / fixed-object crashes (e.g. CIREN 189) use the trajectory-replay approach in
`ciren_reconstructions/` instead - say so rather than forcing a template.

## Consistency check (when asked to compare runs or models)
```bash
python eval_consistency.py --backend ollama --runs 5 --compare-facts --simulate
```
Reports per-field agreement across runs, with and without the facts layer.
