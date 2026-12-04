#!/usr/bin/env python3
"""Convert many CIREN/CISS Crash Viewer exports at once and triage them.

  python scripts/ciren_batch.py data/raw/*.xlsx
  python scripts/ciren_batch.py data/raw/*.xlsx --run      # also simulate every supported case

For each export:
  1. data/reports/CIREN_<case>.json        (privacy-scrubbed, see ciren_to_report.py)
  2. data/ground_truth_drafts/<id>.json    (facts + documented defaults; review before promoting
                                            to data/ground_truth/)
  3. a triage row: crash type, template supported?, EDR present?, how many values are facts vs defaults

Writes data/batch_triage.csv. Unsupported crash types (e.g. single vehicle into a fixed object)
are listed so they can be rebuilt with the trajectory-replay approach in ciren_reconstructions/.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "scripts"))
from ciren_to_report import convert  # noqa: E402
from crash2sim import facts, schema  # noqa: E402

ap = argparse.ArgumentParser()
ap.add_argument("xlsx", nargs="+", type=Path)
ap.add_argument("--run", action="store_true")
a = ap.parse_args()

drafts = ROOT / "data" / "ground_truth_drafts"
drafts.mkdir(parents=True, exist_ok=True)
rows = []
for x in a.xlsx:
    try:
        tmp = convert(x, "tmp")
        case = re.sub(r"[^0-9A-Za-z]+", "-", str(tmp["case_id"])).strip("-")
        rid = f"CIREN_{case}"
        tmp["report_id"] = rid
        (ROOT / "data" / "reports" / f"{rid}.json").write_text(json.dumps(tmp, indent=2, ensure_ascii=False))
        f = facts.extract_facts(tmp)
        st = f.values.get("scenario_type")
        has_edr = bool(tmp.get("edr_precrash"))
        n_facts = sum(p["source"] in ("edr", "coded", "derived") for p in f.prov)
        row = {"file": x.name, "report_id": rid, "mancoll": tmp["coded_fields"].get("mancoll"),
               "scenario_type": st or "UNSUPPORTED", "edr": has_edr, "facts": n_facts,
               "light": f.values.get("environment.light"), "weather": f.values.get("environment.weather")}
        if st:
            spec = facts.fill_defaults(f)
            row["defaults"] = sum(p["source"] == "default" for p in f.prov)
            errs = schema.validate(spec)
            spec["validation_targets"] = f.validation
            (drafts / f"{rid}.json").write_text(json.dumps(spec, indent=2))
            row["schema_ok"] = not errs
        rows.append(row)
        print(f"{x.name:40s} -> {rid:22s} {row['scenario_type']:12s} EDR={has_edr!s:5s} facts={n_facts}")
    except Exception as e:  # noqa: BLE001
        print(f"{x.name}: FAILED {e}")
        rows.append({"file": x.name, "scenario_type": f"ERROR: {e}"})

import pandas as pd  # noqa: E402
pd.DataFrame(rows).to_csv(ROOT / "data" / "batch_triage.csv", index=False)
print(f"\ntriage -> data/batch_triage.csv   drafts -> {drafts.relative_to(ROOT)}/")
if a.run:
    for r in rows:
        if r.get("scenario_type") in ("rear_end", "ltap_od", "head_on"):
            subprocess.run([sys.executable, str(ROOT / "run_pipeline.py"), "--backend", "facts",
                            "--reports", f"data/reports/{r['report_id']}.json"], cwd=ROOT)
