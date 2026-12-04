#!/usr/bin/env python3
"""What if the conditions or the driver-assist systems had been different in the last ~5 s?

Recreates a crash from its ground-truth spec, then reruns it in esmini under a grid of
environment changes (day, wet, fog, icy) x ADAS options (AEB camera / radar, lane keeping),
and reports whether the crash still happens and how hard.

  python whatif.py CIREN_8392                       # standard grid
  python whatif.py CIREN_8392 --videos              # + side-by-side videos of key variants
  python whatif.py CISS_A1 --spec data/ground_truth/CISS_A1.json

Outputs: outputs/whatif/<id>/results.csv, outcome_matrix.png, *.mp4
Effect assumptions: config/environment_effects.json
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from crash2sim import analyze, build, schema, simulate, whatif  # noqa: E402
from crash2sim.analyze import INK, INK2, plt  # noqa: E402

OTHER = {"rear_end": "Lead", "ltap_od": "NPC", "head_on": "Other"}


def load_env():
    env = ROOT / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            if "=" in line and not line.strip().startswith("#"):
                k, v = line.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip())


def masses(rid: str) -> tuple[float, float] | None:
    """(ego, other) curb weights from the report, for delta-V."""
    for rp in (ROOT / "data" / "reports").glob(f"{rid}*.json"):
        c = json.loads(rp.read_text()).get("coded_fields", {})
        try:
            from crash2sim import facts
            f = facts.extract_facts(json.loads(rp.read_text()))
            e, o = f.values["_roles"]["ego"], f.values["_roles"]["other"]
            return float(c[f"{e}_curbwt"]), float(c[f"{o}_curbwt"])
        except (KeyError, TypeError, ValueError):
            return None
    return None


def run_one(spec, var, rid, i, out_root):
    s, why = whatif.apply_variation(spec, var)
    d = out_root / "runs" / f"v{i:02d}"
    x = build.build_xosc(s, f"{rid}_v{i:02d}", d)
    sim = simulate.run(x, d)
    other = OTHER[s["scenario_type"]]
    m = analyze.metrics(sim["csv"], other, sim["collision_time"]) if sim["ok"] else {}
    return s, why, x, sim, m


def matrix_figure(df: pd.DataFrame, title: str, out: Path):
    envs = list(dict.fromkeys(df.env_name))
    adas = list(dict.fromkeys(df.adas_name))
    fig, ax = plt.subplots(figsize=(2.25 * len(adas) + 1.6, 0.85 * len(envs) + 1.6))
    vmax = max(df.severity_kph.max(), 1)
    ax.set_xlim(0, len(adas)); ax.set_ylim(len(envs), 0)
    for i, e in enumerate(envs):
        for j, a in enumerate(adas):
            r = df[(df.env_name == e) & (df.adas_name == a)].iloc[0]
            if not r.sim_collision:
                fill, txt, col = "#2a78d6", "avoided", "#ffffff"
            else:
                shade = 0.18 + 0.72 * (r.severity_kph / vmax)
                fill = plt.cm.Oranges(shade)
                txt = f"{r.severity_kph:.0f} km/h"
                col = "#ffffff" if shade > 0.55 else INK
            ax.add_patch(plt.Rectangle((j + 0.03, i + 0.05), 0.94, 0.9, color=fill, lw=0))
            ax.text(j + 0.5, i + 0.42, txt, ha="center", va="center", fontsize=10, color=col, fontweight="bold")
            sub = f"ego ΔV {r.ego_delta_v_kph:.0f}" if r.sim_collision and pd.notna(r.get("ego_delta_v_kph")) else ""
            if sub:
                ax.text(j + 0.5, i + 0.72, sub, ha="center", va="center", fontsize=7.5, color=col)
    ax.set_xticks([j + 0.5 for j in range(len(adas))], adas, fontsize=9)
    ax.xaxis.tick_top()
    ax.set_yticks([i + 0.5 for i in range(len(envs))], envs, fontsize=9)
    ax.grid(False); ax.tick_params(length=0)
    for sp in ax.spines.values():
        sp.set_visible(False)
    fig.suptitle(title, x=0.01, y=1.04, ha="left", fontsize=12, fontweight="bold")
    fig.text(0.01, -0.04, "Cell = impact severity (closing speed for head-on, relative speed for rear-end); "
             "ΔV = ego velocity change from momentum. Blue = crash avoided.", fontsize=8, color=INK2)
    fig.savefig(out, dpi=150, bbox_inches="tight")
    plt.close(fig)


def side_by_side(videos: list[tuple[str, Path]], out: Path):
    font = "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"
    ins, filt = [], []
    for k, (label, v) in enumerate(videos):
        ins += ["-i", str(v)]
        dt = f"drawtext=text='{label}':x=16:y=16:fontsize=24:fontcolor=white:box=1:boxcolor=black@0.55:boxborderw=8"
        if Path(font).exists():
            dt = dt.replace("drawtext=", f"drawtext=fontfile={font}:")
        filt.append(f"[{k}:v]scale=640:360,{dt},tpad=stop_mode=clone:stop_duration=6[v{k}]")
    filt.append("".join(f"[v{k}]" for k in range(len(videos))) +
                f"{'hstack' if len(videos) <= 3 else 'xstack'}=inputs={len(videos)}" +
                ("" if len(videos) <= 3 else ":layout=0_0|w0_0|0_h0|w0_h0") + ",trim=duration=9[o]")
    subprocess.run(["ffmpeg", "-y", "-loglevel", "error", *ins, "-filter_complex", ";".join(filt), "-map", "[o]",
                    "-c:v", "libx264", "-preset", "veryfast", "-pix_fmt", "yuv420p", str(out)], check=False)
    return out if out.exists() else None


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report_id")
    ap.add_argument("--spec", default=None, help="spec JSON (default data/ground_truth/<id>.json)")
    ap.add_argument("--videos", action="store_true")
    a = ap.parse_args()
    load_env()
    rid = a.report_id
    spec = json.loads(Path(a.spec or ROOT / "data" / "ground_truth" / f"{rid}.json").read_text())
    targets = spec.pop("validation_targets", None)
    spec, _ = schema.sanitize(spec)
    out_root = ROOT / "outputs" / "whatif" / rid
    out_root.mkdir(parents=True, exist_ok=True)
    mm = masses(rid)

    rows, runs = [], {}
    for i, var in enumerate(whatif.standard_grid(spec)):
        s, why, x, sim, m = run_one(spec, var, rid, i, out_root)
        runs[(var["env_name"], var["adas_name"])] = x
        hit = bool(m.get("sim_collision"))
        if s["scenario_type"] == "head_on":
            sev = m.get("closing_speed_kph") if hit else 0
        elif s["scenario_type"] == "rear_end":
            sev = m.get("delta_v_kph") if hit else 0
        else:
            sev = m.get("impact_speed_ego_kph") if hit else 0
        dv = None
        if hit and mm and sev:
            dv = round(sev * mm[1] / (mm[0] + mm[1]), 1)
        rows.append({"env_name": var["env_name"], "adas_name": var["adas_name"], "sim_collision": hit,
                     "severity_kph": sev or 0, "ego_delta_v_kph": dv,
                     "impact_speed_ego_kph": m.get("impact_speed_ego_kph"),
                     "impact_speed_other_kph": m.get("impact_speed_other_kph"),
                     "collision_time_s": m.get("collision_time_s"),
                     "ego_reaction_time_s": why.get("ego_reaction_time_s"), "friction_mu": why.get("friction_mu"),
                     "aeb": why.get("aeb", ""), "lka": why.get("lka_other", ""), "xosc": str(x.relative_to(ROOT))})
        print(f"  {var['env_name']:12s} | {var['adas_name']:20s} | "
              f"{'CRASH ' + str(round(sev or 0)) + ' km/h' if hit else 'avoided'}"
              f"{'' if not why.get('aeb') else '  [AEB ' + why['aeb'] + ']'}")
    df = pd.DataFrame(rows)
    df.to_csv(out_root / "results.csv", index=False)
    rep = spec["environment"]
    matrix_figure(df, f"{rid}: what if conditions or driver assistance had been different? "
                      f"(reported: {rep['light']}, {rep['weather']}, {rep['surface']})",
                  out_root / "outcome_matrix.png")
    print(f"wrote {out_root.relative_to(ROOT)}/results.csv and outcome_matrix.png")

    if a.videos:
        picks = [("as reported", "no ADAS", "As reported (no ADAS)"),
                 ("as reported", "AEB radar", "AEB radar"),
                 ("as reported", "LKA on drifting car", "Lane keeping on drifting car"),
                 ("icy road", "no ADAS", "Icy road")]
        vids = []
        for e, ad, label in picks:
            if (e, ad) in runs:
                v = simulate.record_video(runs[(e, ad)], out_root / f"{e}_{ad}.mp4".replace(" ", "_"),
                                          daylight=False)
                if v:
                    vids.append((label, v))
        if vids:
            sb = side_by_side(vids, out_root / "whatif_comparison.mp4")
            print("video:", sb.relative_to(ROOT) if sb else "failed")


if __name__ == "__main__":
    main()
