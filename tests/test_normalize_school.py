"""
Unit tests for normalize_school() in src/setup/dependencies.py.

Ensures:
1. All 10 official school codes normalize cleanly regardless of case/whitespace.
2. Full human-readable school names normalize cleanly to their canonical code.
3. Short custom/new school codes (e.g. SoDS, SoAI, SoCEE, SoCMS, SoTEST) are
   NEVER coerced via accidental substring collisions (like "sod" in "sods").
"""

import os
import sys

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..")))

import pytest
from src.setup.dependencies import normalize_school


@pytest.mark.parametrize(
    "raw,expected",
    [
        ("SoCSEA", "SoCSEA"),
        ("socsea", "SoCSEA"),
        ("  SOCSEA  ", "SoCSEA"),
        ("SoBB", "SoBB"),
        ("sobb", "SoBB"),
        ("SoCE", "SoCE"),
        ("SoEMR", "SoEMR"),
        ("SoCM", "SoCM"),
        ("SoMCS", "SoMCS"),
        ("SoD", "SoD"),
        ("sod", "SoD"),
        ("SoAA", "SoAA"),
        ("SoHSS", "SoHSS"),
        ("CISR", "CISR"),
        ("cisr", "CISR"),
    ],
)
def test_exact_school_codes(raw, expected):
    assert normalize_school(raw) == expected


@pytest.mark.parametrize(
    "full_name,expected",
    [
        ("School of Computer Science, Engineering & Applications", "SoCSEA"),
        ("School of Bio-Engineering Sciences & Research", "SoBB"),
        ("School of Continual Education", "SoCE"),
        ("School of Civil Engineering", "SoCE"),
        ("School of Engineering, Management & Research", "SoEMR"),
        ("School of Commerce and Management", "SoCM"),
        ("School of Media & Communication Studies", "SoMCS"),
        ("School of Design", "SoD"),
        ("School of Architecture and Applied Arts", "SoAA"),
        ("School of Humanities & Social Sciences", "SoHSS"),
        ("Center for Interdisciplinary Research (CISR)", "CISR"),
    ],
)
def test_full_school_names(full_name, expected):
    assert normalize_school(full_name) == expected


@pytest.mark.parametrize(
    "custom_code",
    [
        "SoDS",       # Must NOT match SoD ("sod" substring)
        "SoAI",       # New custom school code
        "SoCEE",      # Must NOT match SoCE ("soce" substring)
        "SoCMS",      # Must NOT match SoCM ("socm" substring)
        "SoTEST",     # Dynamic test school
        "SoD_2027",   # Custom underscore code
        "SoLaw",      # Future school code
    ],
)
def test_custom_short_codes_not_misrouted(custom_code):
    assert normalize_school(custom_code) == custom_code


def test_empty_and_none_inputs():
    assert normalize_school(None) is None
    assert normalize_school("") == ""
