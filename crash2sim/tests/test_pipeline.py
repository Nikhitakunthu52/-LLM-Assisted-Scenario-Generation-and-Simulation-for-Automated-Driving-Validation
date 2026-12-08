"""Fast checks: every ground-truth spec validates, builds to well-formed XML, and the
rules baseline always emits schema-valid output. Run: pytest -q"""
import json
import sys
from pathlib import Path
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from crash2sim import build, extract, schema  # noqa: E402

GT = sorted((ROOT / "data" / "ground_truth").glob("*.json"))
REPORTS = sorted((ROOT / "data" / "reports").glob("*.json"))


def test_ground_truth_valid_and_buildable(tmp_path):
    assert GT
    for p in GT:
        spec = {k: v for k, v in json.loads(p.read_text()).items() if k != "validation_targets"}
        assert schema.validate(spec) == [], p.name
        clean, _ = schema.sanitize(spec)
        xosc = build.build_xosc(clean, p.stem, tmp_path)
        root = ET.parse(xosc).getroot()
        assert root.tag == "OpenSCENARIO"
        assert "{{" not in xosc.read_text()


def test_rules_backend_schema_valid():
    for p in REPORTS:
        spec, _, _ = extract.extract(json.loads(p.read_text()), "rules")
        assert schema.validate(spec) == [], p.name


def test_sanitize_fills_missing_gap():
    spec = json.loads((ROOT / "data" / "ground_truth" / "CISS_A1.json").read_text())
    if spec["scenario_type"] == "rear_end":
        spec["other"]["gap_m"] = None
        clean, notes = schema.sanitize(spec)
        assert clean["other"]["gap_m"] > 0 and notes


def test_ciren_converter_drops_personal_data():
    sys.path.insert(0, str(ROOT / "scripts"))
    from ciren_to_report import scrub_narrative
    txt = "This crash involves a seriously-injured 32-year-old driver.\nV1, driven by the 32-year-old female driver (CIREN case subject), went west.\nThe driver was transported to a hospital."
    out = scrub_narrative(txt)
    assert "year-old" not in out and "hospital" not in out and "injur" not in out
    assert "went west" in out


def test_facts_layer_ciren_head_on():
    from crash2sim import facts
    rep = json.loads((ROOT / "data" / "reports" / "CIREN_8392_head_on.json").read_text())
    f = facts.extract_facts(rep)
    assert f.values["scenario_type"] == "head_on"
    assert f.values["_roles"]["other"] == "V1"                 # the Focus left its lane
    assert f.values["other.brake_ttc_s"] == 1.5                # EDR brake onset
    assert f.validation["other_impact_speed_kph"] == 70.6      # EDR impact speed
    assert 105 < f.validation["closing_speed_kph_from_delta_v"] < 118
    spec = facts.fill_defaults(f)
    assert schema.validate(spec) == []
    # deterministic: same report -> identical spec
    assert facts.fill_defaults(facts.extract_facts(rep)) == spec


def test_facts_override_llm_values():
    from crash2sim import facts
    rep = json.loads((ROOT / "data" / "reports" / "CIREN_8392_head_on.json").read_text())
    f = facts.extract_facts(rep)
    llm = facts.fill_defaults(f)
    llm["other"]["speed_kph"] = 55.0                           # an LLM (or a person) guessing
    fixed, over = facts.apply_facts(llm, f)
    assert fixed["other"]["speed_kph"] == f.values["other.speed_kph"] and over


def test_whatif_variation_builds_adas(tmp_path):
    from crash2sim import whatif
    spec = {k: v for k, v in json.loads((ROOT / "data" / "ground_truth" / "CIREN_8392.json").read_text()).items()
            if k != "validation_targets"}
    s, why = whatif.apply_variation(spec, {"environment": {"surface": "icy", "weather": "fog"},
                                           "adas": {"aeb": "camera", "lka_other": True}})
    assert s["ego"]["brake_decel_mps2"] <= 0.2 * 9.81 + 1e-6   # friction cap
    assert s["adas"]["aeb"]["range_m"] < 60                    # camera range in fog at night
    xml = build.build_xosc(s, "wi", tmp_path).read_text()
    assert "AEBEvent" in xml and "LKAEvent" in xml
    ET.fromstring(xml.encode())


def test_sun_position_known_value():
    import datetime as dt
    from crash2sim import enrich
    e = enrich.sun_position(33.95, -83.38, dt.datetime(2017, 10, 1, 17, 30, tzinfo=dt.timezone.utc))
    assert abs(e["elevation_deg"] - 52.5) < 0.5                # Athens GA solar noon, Oct 1


def test_generated_xosc_pass_openscenario_xsd(tmp_path):
    from lxml import etree
    from crash2sim import whatif
    xsd = etree.XMLSchema(etree.parse(str(ROOT / "sim_assets" / "schema" / "OpenSCENARIOv1.3.xsd")))
    for p in GT:
        spec = {k: v for k, v in json.loads(p.read_text()).items() if k != "validation_targets"}
        clean, _ = schema.sanitize(spec)
        for s in (clean, whatif.apply_variation(clean, {"environment": {"weather": "fog"},
                                                        "adas": {"aeb": "camera", "lka_other": True}})[0]):
            x = build.build_xosc(s, p.stem, tmp_path)
            assert xsd.validate(etree.parse(str(x))), f"{p.stem}: {xsd.error_log.last_error}"
