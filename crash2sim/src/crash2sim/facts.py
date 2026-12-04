"""Deterministic fact extraction: coded fields + EDR -> partial scenario spec WITH provenance.

Why: an LLM reading the same report twice (or two people reading it - see CIREN case 11
vs CIREN_8392) can produce different numbers. Everything the report states in coded
form or the EDR records is extracted here by fixed rules, so it is identical on every
run. The LLM (or a person) only fills what is genuinely missing, and those fills are
labelled "assumed".

Every value gets a provenance record:
    {"field": "other.speed_kph", "value": 84.0, "source": "edr",
     "evidence": "V1 EDR mean speed -5.0..-2.0 s (before brake onset)"}
Sources: edr | coded | derived (computed from edr/coded) | enriched (GPS+time) | narrative | assumed | default
"""
from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
DEFAULTS = json.loads((ROOT / "config" / "defaults.json").read_text())

LIGHT = {"daylight": "day", "dawn": "dusk", "dusk": "dusk", "dark": "night"}
WEATHER = {"clear": "clear", "cloudy": "clear", "rain": "rain", "fog": "fog", "smog": "fog", "smoke": "fog",
           "snow": "snow", "sleet": "snow", "hail": "snow", "freezing": "snow"}
SURFACE = {"dry": "dry", "wet": "wet", "water": "wet", "ice": "icy", "frost": "icy", "snow": "icy", "slush": "icy"}
BODY = [("motorcycle", "motorcycle"), ("bus", "bus"), ("van", "van"), ("pickup", "pickup"),
        ("utility", "suv"), ("suv", "suv"), ("truck", "truck"), ("tractor", "truck"), ("sedan", "car"),
        ("coupe", "car"), ("hatchback", "car"), ("wagon", "car"), ("convertible", "car")]
BRAKE_WORDS = ("brak",)
STEER_WORDS = ("steer",)
NO_AVOID = ("no avoidance", "no driver present", "none")


def _lookup(table: dict, text) -> str | None:
    t = str(text or "").lower()
    for k, v in table.items():
        if k in t:
            return v
    return None


def _body(text) -> str | None:
    t = str(text or "").lower()
    for k, v in BODY:
        if k in t:
            return v
    return None


class Facts:
    def __init__(self):
        self.values: dict[str, object] = {}
        self.prov: list[dict] = []
        self.validation: dict[str, object] = {}

    def set(self, field: str, value, source: str, evidence: str):
        self.values[field] = value
        self.prov = [p for p in self.prov if p["field"] != field]
        self.prov.append({"field": field, "value": value, "source": source, "evidence": evidence})


def _veh(coded: dict, n: int, key: str):
    return coded.get(f"V{n}_{key}")


def _assign_roles(coded: dict, stype: str) -> tuple[int, int, str]:
    """Return (ego_vehicle_no, other_vehicle_no, reason)."""
    n = int(coded.get("vehicles") or 2)
    vs = list(range(1, n + 1))
    if stype == "head_on":
        for v in vs:
            if "left original travel lane" in str(_veh(coded, v, "preloc")).lower() or \
               "this vehicle traveling" in str(_veh(coded, v, "critcat")).lower():
                other = v
                ego = next(x for x in vs if x != v)
                return ego, other, f"V{other} left its lane (preloc/critcat) -> other; V{ego} stayed in lane -> ego"
    if stype == "rear_end":
        for v in vs:
            if "back" in str(_veh(coded, v, "damplane")).lower() or "rear" in str(_veh(coded, v, "damplane")).lower():
                other = v
                ego = next(x for x in vs if x != v)
                return ego, other, f"V{other} damaged at back -> struck lead (other); V{ego} -> striking (ego)"
    if stype == "ltap_od":
        for v in vs:
            if "left" in str(_veh(coded, v, "premove")).lower():
                other = v
                ego = next(x for x in vs if x != v)
                return ego, other, f"V{other} pre-move turning left -> other; V{ego} -> ego"
    return 1, 2 if n > 1 else 1, "default V1=ego, V2=other (roles not determinable from coded fields)"


def scenario_type(coded: dict) -> tuple[str | None, str]:
    txt = " ".join(str(coded.get(k, "")) for k in coded
                   if k.endswith(("mancoll", "crashconf", "crashtype", "premove", "pre_event"))).lower()
    if "head-on" in txt or "head on" in txt or "front-to-front" in txt:
        return "head_on", "manner of collision / crash configuration = head-on"
    if "rear-end" in txt or "rear end" in txt or "front-to-rear" in txt:
        return "rear_end", "manner of collision = rear-end"
    if "turning left" in txt and ("angle" in txt or "opposite direction" in txt or "turn across path" in txt):
        return "ltap_od", "angle / opposite direction with a vehicle turning left"
    return None, "crash type not covered by templates (rear_end, ltap_od, head_on)"


def _edr_series(report: dict, n: int, sig: str) -> list[list]:
    return (report.get("edr_precrash") or {}).get(f"V{n}", {}).get(sig, [])


def edr_kinematics(report: dict, n: int) -> dict | None:
    """Speed before braking, brake onset, impact speed, mean deceleration from the EDR."""
    sp = [(float(t), float(v)) for t, v in _edr_series(report, n, "speed_kph") if v is not None]
    if not sp:
        return None
    sp.sort()
    br = [(float(t), str(v)) for t, v in _edr_series(report, n, "service_brake")]
    onset = next((t for t, v in sorted(br) if v.lower().startswith("engaged") or v.lower() == "on"), None)
    pre = [v for t, v in sp if onset is None or t < onset]
    out = {"t0": sp[0][0], "speed_first": sp[0][1], "speed_impact": sp[-1][1],
           "speed_before_brake": round(sum(pre) / len(pre), 1) if pre else sp[0][1],
           "brake_onset_s": onset}
    if onset is not None:
        v_on = next(v for t, v in sp if t >= onset)
        dt = sp[-1][0] - onset
        out["speed_at_brake"] = v_on
        out["decel_mps2"] = round(max(0.0, (v_on - sp[-1][1]) / 3.6 / dt), 2) if dt > 0 else None
    return out


def extract_facts(report: dict) -> Facts:
    """Rule-based facts from a CIREN/CISS-style report JSON (see scripts/ciren_to_report.py)."""
    f = Facts()
    c = report.get("coded_fields", {})

    st, why = scenario_type(c)
    if st:
        f.set("scenario_type", st, "coded", why)
        f.set("other.maneuver", {"head_on": "lane_departure", "ltap_od": "left_turn"}.get(st, "decelerate"),
              "derived", f"implied by scenario_type {st}")
    ego, oth, why_roles = _assign_roles(c, st or "")
    f.values["_roles"] = {"ego": f"V{ego}", "other": f"V{oth}", "reason": why_roles}

    for fld, key, table in (("environment.light", "lightcond", LIGHT), ("environment.weather", "weather", WEATHER),
                            ("environment.surface", "surfcond", SURFACE)):
        raw = _veh(c, ego, key) or c.get(key)
        val = _lookup(table, raw)
        if val:
            f.set(fld, val, "coded", f"V{ego}_{key} = '{raw}'")

    enr = report.get("enrichment")
    if enr:   # GPS + time enrichment beats coded categories
        loc = enr["location"]
        f.set("environment.light", enr["light"], "enriched",
              f"sun elevation {enr['sun']['elevation_deg']} deg at {loc['lat']},{loc['lon']} {loc['time_local']}")
        for k, src in (("sun_elevation_deg", "elevation_deg"), ("sun_azimuth_deg", "azimuth_deg"),
                       ("sun_illuminance", "illuminance_lux")):
            f.set(f"environment.{k}", enr["sun"][src], "enriched", "NOAA solar position")
        f.set("environment.date_time", loc["time_local"][:19], "enriched", "crash time")
        if "weather" in enr:
            w = enr["weather"]
            f.set("environment.weather", w["weather"], "enriched", f"{w['source']} WMO code {w['weather_code']}")
            f.set("environment.surface", w["surface"], "enriched",
                  f"{w['source']} precip {w['precipitation_mm']} mm, {w['temperature_c']} C")

    for role, n in (("ego", ego), ("other", oth)):
        b = _body(_veh(c, n, "bodytype"))
        if b:
            f.set(f"{role}.vehicle", b, "coded", f"V{n}_bodytype = '{_veh(c, n, 'bodytype')}'")

    # avoidance maneuver -> reacts
    man = str(_veh(c, ego, "maneuver") or "").lower()
    if any(w in man for w in BRAKE_WORDS + STEER_WORDS):
        f.set("ego.reacts", True, "coded", f"V{ego}_maneuver = '{_veh(c, ego, 'maneuver')}'")
    elif any(w in man for w in NO_AVOID):
        f.set("ego.reacts", False, "coded", f"V{ego}_maneuver = '{_veh(c, ego, 'maneuver')}'")

    # EDR kinematics
    for role, n in (("ego", ego), ("other", oth)):
        k = edr_kinematics(report, n)
        if not k:
            continue
        f.set(f"{role}.speed_kph", k["speed_before_brake"], "edr",
              f"V{n} EDR mean speed {k['t0']:+.1f} s .. brake onset ({k['brake_onset_s']} s)")
        f.validation[f"{role}_impact_speed_kph"] = k["speed_impact"]
        if k.get("brake_onset_s") is not None:
            f.validation[f"{role}_brake_onset_before_impact_s"] = abs(k["brake_onset_s"])
            if role == "other":
                f.set("other.brake_ttc_s", abs(k["brake_onset_s"]), "edr",
                      f"V{n} EDR service brake first 'Engaged' at {k['brake_onset_s']} s")
            if k.get("decel_mps2"):
                fld = "other.decel_mps2" if role == "other" else "ego.brake_decel_mps2"
                f.set(fld, k["decel_mps2"], "derived",
                      f"V{n} EDR {k['speed_at_brake']} -> {k['speed_impact']} km/h over {abs(k['brake_onset_s'])} s")
            if role == "ego":
                f.set("ego.reacts", True, "edr", f"V{n} EDR service brake engaged before impact")

    # delta-V + masses -> closing speed (momentum), a validation target
    try:
        dv1, dv2 = float(_veh(c, oth, "dvtotal")), float(_veh(c, ego, "dvtotal"))
        m_o, m_e = float(_veh(c, oth, "curbwt")), float(_veh(c, ego, "curbwt"))
        closing = round((dv1 * (m_o + m_e) / m_e + dv2 * (m_o + m_e) / m_o) / 2, 1)
        f.validation["closing_speed_kph_from_delta_v"] = closing
        if "other_impact_speed_kph" in f.validation and st == "head_on":
            f.validation["ego_impact_speed_kph_est"] = round(closing - f.validation["other_impact_speed_kph"], 1)
        f.validation["delta_v_note"] = str(_veh(c, oth, "dvconf") or "")
    except (TypeError, ValueError):
        pass

    try:
        f.values["_speed_limit_kph"] = float(_veh(c, ego, "speedlimit"))
    except (TypeError, ValueError):
        pass
    f.set("collision_reported", True, "coded", "case is an investigated crash (vehicles made contact)")
    return f


def fill_defaults(f: Facts) -> dict:
    """Build a full spec: facts first, then documented defaults (config/defaults.json) for the gaps."""
    v = f.values
    st = v.get("scenario_type", "rear_end")
    env = {k: v.get(f"environment.{k}", d) for k, d in (("light", "day"), ("weather", "clear"), ("surface", "dry"))}
    for k in ("sun_elevation_deg", "sun_azimuth_deg", "sun_illuminance", "date_time"):
        if f"environment.{k}" in v:
            env[k] = v[f"environment.{k}"]
    limit = v.get("_speed_limit_kph", 50.0)

    def get(field, default, why):
        if field in v:
            return v[field]
        f.set(field, default, "default", why)
        return default

    reacts = get("ego.reacts", True, "defaults: assume ego reacted (most investigated crashes code an avoidance attempt)")
    rt = DEFAULTS["reaction_time_s"][env["light"]]
    dec = DEFAULTS["brake_decel_mps2"][env["surface"]]
    spec = {
        "scenario_type": st,
        "environment": env,
        "ego": {
            "vehicle": get("ego.vehicle", "car", "defaults: passenger car"),
            "speed_kph": get("ego.speed_kph", limit, f"defaults: posted limit {limit} km/h"),
            "reacts": reacts,
            "reaction_time_s": get("ego.reaction_time_s", rt if reacts else 0,
                                   f"defaults: {env['light']} perception-reaction time"),
            "brake_decel_mps2": get("ego.brake_decel_mps2", dec if reacts else 0,
                                    f"defaults: {env['surface']} braking"),
        },
        "other": {
            "vehicle": get("other.vehicle", "car", "defaults: passenger car"),
            "maneuver": {"head_on": "lane_departure", "ltap_od": "left_turn"}.get(st, "decelerate"),
            "speed_kph": get("other.speed_kph", 20.0 if st == "ltap_od" else limit,
                             "defaults: typical turn speed" if st == "ltap_od" else f"defaults: posted limit {limit} km/h"),
            "final_speed_kph": 15.0 if st == "ltap_od" else 0.0,
            "decel_mps2": get("other.decel_mps2", 3.0 if st != "ltap_od" else 0.0, "defaults: moderate braking"),
            "brake_ttc_s": v.get("other.brake_ttc_s"),
            "gap_m": None,
        },
        "collision_reported": v.get("collision_reported", True),
        "assumptions": [f"{p['field']} = {p['value']} ({p['evidence']})" for p in f.prov if p["source"] in ("default", "assumed")],
        "missing_info": [],
        "confidence": "high" if sum(p["source"] in ("edr", "coded", "derived") for p in f.prov) >= 8 else "medium",
    }
    if st == "ltap_od":
        spec["other"]["final_speed_kph"] = 15.0
    return spec


def facts_prompt_block(f: Facts) -> str:
    """Structured block given to the LLM: fixed facts + the list of fields it must fill."""
    lines = ["FIXED FACTS (extracted by rule from coded fields / EDR - copy exactly, do not change):"]
    for p in f.prov:
        lines.append(f"- {p['field']} = {json.dumps(p['value'])}   [{p['source']}: {p['evidence']}]")
    roles = f.values.get("_roles")
    if roles:
        lines.append(f"- roles: ego = {roles['ego']}, other = {roles['other']}   [{roles['reason']}]")
    todo = [fld for fld in REQUIRED_FIELDS if fld not in f.values]
    lines.append("\nFIELDS YOU MUST FILL (not stated in coded data/EDR - use the narrative, then typical values;"
                 " list each one in 'assumptions' with the value and reason):")
    lines += [f"- {fld}" for fld in todo] or ["- (none)"]
    return "\n".join(lines)


REQUIRED_FIELDS = ["scenario_type", "environment.light", "environment.weather", "environment.surface",
                   "ego.vehicle", "ego.speed_kph", "ego.reacts", "ego.reaction_time_s", "ego.brake_decel_mps2",
                   "other.vehicle", "other.maneuver", "other.speed_kph", "other.final_speed_kph",
                   "other.decel_mps2", "collision_reported"]


def apply_facts(spec: dict, f: Facts) -> tuple[dict, list[str]]:
    """Force fixed facts onto an LLM spec. Returns (spec, list of overridden fields)."""
    overridden = []
    for p in f.prov:
        if p["source"] not in ("edr", "coded", "derived", "enriched"):
            continue
        parts = p["field"].split(".")
        tgt = spec
        for k in parts[:-1]:
            tgt = tgt.setdefault(k, {})
        if tgt.get(parts[-1]) != p["value"]:
            overridden.append(f"{p['field']}: LLM {tgt.get(parts[-1])!r} -> {p['value']!r}")
            tgt[parts[-1]] = p["value"]
    return spec, overridden
