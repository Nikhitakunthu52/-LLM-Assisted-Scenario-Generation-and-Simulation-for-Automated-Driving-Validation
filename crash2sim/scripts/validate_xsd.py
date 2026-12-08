#!/usr/bin/env python3
"""Validate every generated .xosc against the official OpenSCENARIO 1.3 XSD (spec Q1).

  python scripts/validate_xsd.py            # all scenarios + outputs
  python scripts/validate_xsd.py path/to/file.xosc ...
"""
import glob
import sys
from pathlib import Path

from lxml import etree

ROOT = Path(__file__).resolve().parents[1]
schema = etree.XMLSchema(etree.parse(str(ROOT / "sim_assets" / "schema" / "OpenSCENARIOv1.3.xsd")))
files = sys.argv[1:] or sorted({f for pat in ("scenarios/**/*.xosc", "outputs/**/*.xosc", "ciren_reconstructions/**/*.xosc")
                                for f in glob.glob(str(ROOT / pat), recursive=True) if "_render" not in f})
bad = 0
for f in files:
    if not schema.validate(etree.parse(f)):
        bad += 1
        print(f"FAIL {Path(f).relative_to(ROOT) if Path(f).is_relative_to(ROOT) else f}: {schema.error_log.last_error.message}")
print(f"{len(files) - bad}/{len(files)} files pass the OpenSCENARIO 1.3 XSD")
sys.exit(1 if bad else 0)
