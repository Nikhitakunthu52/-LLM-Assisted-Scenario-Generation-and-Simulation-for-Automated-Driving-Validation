#!/usr/bin/env python3
"""Closed-loop ADAS test with esmini's built-in controllers.

Our what-if AEB/LKA are open-loop scripted triggers. Here the ego vehicle is instead driven
by an esmini controller that reads the scene every time step and decides braking itself:

  ALKS_R157SM_Controller  (UN R157 Automated Lane Keeping System) with safety models
      Regulation | ReferenceDriver | RSS | FSM
  ACCController           (adaptive cruise control, time gap 1.0 s)

The scripted driver reaction is removed, so the controller alone must handle the hazard.

  python closed_loop.py CISS_A1
  python closed_loop.py CIREN_8392 --videos
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT / "src"))
from crash2sim import analyze, build, schema, simulate  # noqa: E402
from whatif import OTHER, load_env, matrix_figure  # noqa: E402

CONTROLLERS = {
    "scripted driver (as reported)": None,
    "ALKS - Regulation": ("ALKS_R157SM_Controller", {"model": "Regulation", "cruise": "true"}),
    "ALKS - Reference Driver": ("ALKS_R157SM_Controller", {"model": "ReferenceDriver", "cruise": "true"}),
    "ALKS - RSS": ("ALKS_R157SM_Controller", {"model": "RSS", "cruise": "true"}),
    "ALKS - FSM": ("ALKS_R157SM_Controller", {"model": "FSM", "cruise": "true"}),
    "ACC (1.0 s gap)": ("ACCController", {"timeGap": "1.0", "mode": "override", "setSpeed": "{v}"}),
}


def inject_controller(xml: str, name: str, props: dict, ego_speed_mps: float) -> str:
    p = "\n".join(f'                  <Property name="{k}" value="{v.format(v=ego_speed_mps)}"/>'
                  for k, v in props.items())
    ctrl = f"""         <ObjectController>
            <Controller name="{name}">
               <Properties>
{p}
               </Properties>
            </Controller>
         </ObjectController>
"""
    xml = re.sub(r'(<ScenarioObject name="Ego">\s*<CatalogReference[^>]*/>\n)', lambda m: m.group(1) + ctrl, xml, count=1)
    activate = """               <PrivateAction>
                  <ControllerAction>
                     <ActivateControllerAction longitudinal="true" lateral="false"/>
                  </ControllerAction>
               </PrivateAction>
"""
    i = xml.index('<Private entityRef="Ego">')
    j = xml.index("</Private>", i)
    return xml[:j] + activate.lstrip(" ") + "            " + xml[j:]


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("report_id")
    ap.add_argument("--videos", action="store_true")
    a = ap.parse_args()
    load_env()
    rid = a.report_id
    spec = json.loads((ROOT / "data" / "ground_truth" / f"{rid}.json").read_text())
    spec.pop("validation_targets", None)
    spec, _ = schema.sanitize(spec)
    out = ROOT / "outputs" / "closed_loop" / rid
    other = OTHER[spec["scenario_type"]]
    rows = []
    for label, ctrl in CONTROLLERS.items():
        s = json.loads(json.dumps(spec))
        if ctrl:
            s["ego"]["reacts"] = False                # controller replaces the scripted driver
        d = out / re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
        x = build.build_xosc(s, rid, d)
        if ctrl:
            x.write_text(inject_controller(x.read_text(), ctrl[0], ctrl[1], build.kph(s["ego"]["speed_kph"])))
        sim = simulate.run(x, d)
        if not sim["ok"]:
            print(f"  {label:32s} esmini error: {sim['errors'][:2]}")
            continue
        m = analyze.metrics(sim["csv"], other, sim["collision_time"])
        hit = m["sim_collision"]
        sev = (m.get("closing_speed_kph") if other == "Other" else m.get("delta_v_kph") if other == "Lead"
               else m.get("impact_speed_ego_kph")) if hit else 0
        rows.append({"env_name": "closed loop", "adas_name": label, "sim_collision": hit, "severity_kph": sev or 0,
                     "ego_delta_v_kph": None, "ego_brake_start_s": m.get("ego_brake_start_s"),
                     "collision_time_s": m.get("collision_time_s"), "min_distance_m": m.get("min_center_distance_m")})
        print(f"  {label:32s} {'CRASH ' + str(round(sev or 0)) + ' km/h' if hit else 'avoided':16s} "
              f"ego brakes at {m.get('ego_brake_start_s')} s, impact {m.get('collision_time_s')}")
        if a.videos:
            simulate.record_video(x, d / "scenario.mp4", daylight=True)
    df = pd.DataFrame(rows)
    out.mkdir(parents=True, exist_ok=True)
    df.to_csv(out / "results.csv", index=False)
    print(f"wrote {out.relative_to(ROOT)}/results.csv")


if __name__ == "__main__":
    main()
