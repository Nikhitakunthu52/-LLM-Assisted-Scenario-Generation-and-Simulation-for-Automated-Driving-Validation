#!/usr/bin/env python3
"""How consistently does a backend turn the same report into the same scenario?

Runs extraction N times per report (and optionally with/without the facts layer), then
measures per-field agreement: share of runs that match the most common value (numbers
match within +/-5 %). Optionally simulates every run to show the spread in outcome.

  python eval_consistency.py --backend ollama --runs 5                 # LLM + facts layer
  python eval_consistency.py --backend ollama --runs 5 --no-facts      # LLM alone
  python eval_consistency.py --backend ollama --runs 5 --compare-facts # both, side by side
  python eval_consistency.py --backend facts --runs 3 --simulate       # deterministic reference

Writes outputs/consistency/<tag>.csv and outputs/consistency/consistency.png
"""
from __future__ import annotations

import argparse
import json
import os
import sys
from collections import Counter
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from crash2sim import analyze, build, extract, schema, simulate  # noqa: E402
from crash2sim.analyze import INK, INK2, SURF, plt  # noqa: E402

FIELDS = ["scenario_type", "environment.light", "environment.weather", "environment.surface",
          "ego.vehicle", "ego.speed_kph", "ego.reacts", "ego.reaction_time_s", "ego.brake_decel_mps2",
          "other.vehicle", "other.maneuver", "other.speed_kph", "other.decel_mps2"]


def get(spec: dict, path: str):
    cur = spec
    for k in path.split("."):
        cur = (cur or {}).get(k)
    return cur


def agreement(values: list) -> float:
    vals = [v for v in values if v is not None]
    if not vals:
        return float("nan")
    if all(isinstance(v, (int, float)) and not isinstance(v, bool) for v in vals):
        med = sorted(vals)[len(vals) // 2]
        return sum(abs(v - med) <= max(0.05 * abs(med), 0.05) for v in vals) / len(values)
    return Counter(map(str, vals)).most_common(1)[0][1] / len(values)


def run(backend, model, runs, use_facts, simulate_runs, reports):
    tag = f"{backend}{'-' + model if model else ''}{'' if use_facts else '-nofacts'}".replace(":", "-")
    rows, outcome = [], []
    for rp in reports:
        rep = json.loads(rp.read_text())
        rid = rep["report_id"]
        specs = []
        for i in range(runs):
            try:
                spec, _, _ = extract.extract(rep, backend, model, use_facts=use_facts)
                if schema.validate(spec):
                    specs.append(None)
                    continue
                spec, _ = schema.sanitize(spec)
                specs.append(spec)
            except Exception as e:  # noqa: BLE001
                print(f"  {rid} run {i}: {e}")
                specs.append(None)
            if simulate_runs and specs[-1]:
                d = ROOT / "outputs" / "consistency" / tag / f"{rid}_run{i}"
                x = build.build_xosc(specs[-1], f"{rid}_run{i}", d)
                sim = simulate.run(x, d)
                if sim["ok"]:
                    other = {"rear_end": "Lead", "ltap_od": "NPC", "head_on": "Other"}[specs[-1]["scenario_type"]]
                    m = analyze.metrics(sim["csv"], other, sim["collision_time"])
                    outcome.append({"report_id": rid, "run": i, **{k: m.get(k) for k in
                                    ("sim_collision", "impact_speed_ego_kph", "impact_speed_other_kph")}})
        valid = [s for s in specs if s]
        row = {"tag": tag, "report_id": rid, "runs": runs, "valid_runs": len(valid)}
        for f in FIELDS:
            row[f] = agreement([get(s, f) for s in valid]) if valid else float("nan")
        row["mean_agreement"] = round(pd.Series([row[f] for f in FIELDS]).mean(), 3)
        rows.append(row)
        print(f"  {tag:28s} {rid:12s} valid {len(valid)}/{runs}  mean field agreement {row['mean_agreement']:.0%}")
    return pd.DataFrame(rows), pd.DataFrame(outcome)


def figure(df: pd.DataFrame, out: Path):
    tags = list(df.tag.unique())
    fig, axes = plt.subplots(1, len(tags), figsize=(5.2 * len(tags), 0.55 * df.report_id.nunique() + 2.6),
                             squeeze=False)
    for ax, tag in zip(axes[0], tags):
        d = df[df.tag == tag].set_index("report_id")[FIELDS]
        ax.imshow(d.values.astype(float), cmap="Blues", vmin=0, vmax=1, aspect="auto")
        for (i, j), v in pd.DataFrame(d.values).stack().items():
            ax.text(j, i, "–" if pd.isna(v) else f"{v:.0%}", ha="center", va="center", fontsize=7,
                    color="#ffffff" if (not pd.isna(v) and v > 0.6) else INK)
        ax.set_xticks(range(len(FIELDS)), [f.split(".")[-1] for f in FIELDS], rotation=60, ha="right", fontsize=8)
        ax.set_yticks(range(len(d)), d.index)
        ax.set_title(tag); ax.grid(False)
    fig.suptitle("Same report, repeated runs: share of runs agreeing on each field", x=0.01, ha="left",
                 fontsize=12, fontweight="bold")
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--backend", default="ollama", choices=list(extract.BACKENDS))
    ap.add_argument("--model", default=None)
    ap.add_argument("--runs", type=int, default=5)
    ap.add_argument("--reports", default="data/reports/*.json")
    ap.add_argument("--no-facts", action="store_true")
    ap.add_argument("--compare-facts", action="store_true", help="run with AND without the facts layer")
    ap.add_argument("--simulate", action="store_true", help="also simulate each run (outcome spread)")
    a = ap.parse_args()
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())
    if a.backend == "ollama":   # LLM runs: allow sampling so repeated runs can differ like real use
        os.environ.setdefault("LLM_TEMPERATURE", "0.7")
    reports = sorted(ROOT.glob(a.reports))
    out = ROOT / "outputs" / "consistency"
    out.mkdir(parents=True, exist_ok=True)
    modes = [True, False] if a.compare_facts else [not a.no_facts]
    frames, outs = [], []
    for uf in modes:
        d, o = run(a.backend, a.model, a.runs, uf, a.simulate, reports)
        frames.append(d); outs.append(o)
    df = pd.concat(frames)
    tagname = frames[0].tag.iloc[0].replace("-nofacts", "") + ("-compare" if a.compare_facts else "")
    df.to_csv(out / f"{tagname}.csv", index=False)
    if any(len(o) for o in outs):
        pd.concat(outs).to_csv(out / f"{tagname}_outcomes.csv", index=False)
    # merge with earlier results for one combined figure
    allcsv = pd.concat([pd.read_csv(p) for p in out.glob("*.csv") if not p.stem.endswith("_outcomes")])
    allcsv = allcsv.drop_duplicates(subset=["tag", "report_id"], keep="last")
    figure(allcsv, out / "consistency.png")
    print(f"wrote {out / (tagname + '.csv')} and {out / 'consistency.png'}")


if __name__ == "__main__":
    main()
