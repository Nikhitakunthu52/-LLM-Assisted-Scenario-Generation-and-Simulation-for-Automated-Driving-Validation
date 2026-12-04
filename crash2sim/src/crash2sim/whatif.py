"""What-if analysis: recreate a crash, then change ADAS behaviour or environment conditions
in the ~5 s before impact and see how the outcome changes.

A *variation* is a dict, e.g.
    {"name": "night + AEB radar",
     "environment": {"light": "night", "surface": "wet"},     # override reported conditions
     "adas": {"aeb": "radar", "lka_other": True}}

Effects of environment on behaviour are modelled explicitly (config/environment_effects.json),
because esmini renders light/weather but does not change vehicle behaviour by itself:
  * surface  -> tyre friction caps every deceleration at mu*g
  * light/weather -> driver reaction time (relative to the reported conditions)
  * light/weather -> ADAS sensor range (camera degrades at night/fog, radar much less)
  * snow -> lane keeping unavailable (markings covered)
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
EFFECTS = json.loads((ROOT / "config" / "environment_effects.json").read_text())
G = 9.81


def sensor_range(sensor: str, light: str, weather: str) -> float:
    if sensor == "fusion":
        return max(sensor_range("camera", light, weather), sensor_range("radar", light, weather))
    base = EFFECTS["sensor_range_m"][sensor][light]
    return round(base * EFFECTS["weather_range_factor"][sensor][weather], 1)


def apply_variation(spec: dict, var: dict) -> tuple[dict, dict]:
    """Return (modified spec, explanation dict)."""
    s = copy.deepcopy(spec)
    rep_env = dict(spec["environment"])
    env = dict(rep_env, **(var.get("environment") or {}))
    if "light" in (var.get("environment") or {}):      # changed lighting replaces enriched sun data
        for k in ("sun_elevation_deg", "sun_azimuth_deg", "sun_illuminance", "date_time"):
            env.pop(k, None)
    s["environment"] = env
    why = {"environment": env}

    # 1. friction caps all decelerations
    mu = EFFECTS["friction_mu"][env["surface"]]
    cap = round(mu * G, 2)
    why["friction_mu"] = mu
    for path in (("ego", "brake_decel_mps2"), ("other", "decel_mps2")):
        v = s[path[0]].get(path[1]) or 0
        if v > cap:
            s[path[0]][path[1]] = cap

    # 2. driver reaction time relative to reported conditions
    add = EFFECTS["driver_reaction_add_s"]
    delta = (add["light"][env["light"]] - add["light"][rep_env["light"]]) + \
            (add["weather"][env["weather"]] - add["weather"][rep_env["weather"]])
    if s["ego"]["reacts"]:
        s["ego"]["reaction_time_s"] = round(max(0.3, s["ego"]["reaction_time_s"] + delta), 2)
    why["ego_reaction_time_s"] = s["ego"]["reaction_time_s"]

    # 3. ADAS
    adas = var.get("adas") or {}
    s["adas"] = {}
    if adas.get("aeb"):
        sensor = adas["aeb"] if isinstance(adas["aeb"], str) else "radar"
        a = EFFECTS["aeb"]
        rng = sensor_range(sensor, env["light"], env["weather"])
        dec = min(a["decel_mps2"], cap)
        s["adas"]["aeb"] = {"ttc_s": a["ttc_s"], "range_m": rng, "decel_mps2": dec, "sensor": sensor}
        if s["ego"]["reacts"]:       # brake assist: driver braking at least as strong as AEB
            s["ego"]["brake_decel_mps2"] = max(s["ego"]["brake_decel_mps2"], dec)
        why["aeb"] = f"{sensor}, range {rng} m, TTC<{a['ttc_s']} s, {dec} m/s^2"
    if adas.get("lka_other") and s["scenario_type"] == "head_on":
        l = EFFECTS["lka"]
        if l["available"][env["weather"]]:
            s["adas"]["lka_other"] = {"delay_s": l["delay_s"], "max_lateral_acc_mps2": min(l["max_lateral_acc_mps2"], cap)}
            why["lka_other"] = f"steers back after {l['delay_s']} s"
        else:
            why["lka_other"] = "unavailable (lane markings not visible)"
    return s, why


# A standard grid: reported conditions + a few changed environments x ADAS options
def standard_grid(spec: dict) -> list[dict]:
    rep = spec["environment"]
    envs = [("as reported", {}),
            ("day", {"light": "day"}),
            ("wet road", {"surface": "wet"}),
            ("fog", {"weather": "fog"}),
            ("icy road", {"surface": "icy"})]
    adas = [("no ADAS", {}), ("AEB camera", {"aeb": "camera"}), ("AEB radar", {"aeb": "radar"})]
    if spec["scenario_type"] == "head_on":
        adas += [("LKA on drifting car", {"lka_other": True}),
                 ("AEB radar + LKA", {"aeb": "radar", "lka_other": True})]
    grid = []
    for en, e in envs:
        for an, a in adas:
            grid.append({"env_name": en, "adas_name": an, "environment": e, "adas": a,
                         "reported_env": f"{rep['light']}, {rep['weather']}, {rep['surface']}"})
    return grid
