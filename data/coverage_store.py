# data/coverage_store.py
#
# Persistent store of named "vaccination coverage / immunity by age" profiles,
# backed by a JSON file so they survive between sessions. Managed from the
# Vaccination Planner page and selectable from the main dashboard's Initial
# conditions (applies as age-stratified starting immunity for the pertussis model).
#
# A profile maps each model age band -> percent immune / up-to-date.
#
# NO coverage data is bundled: the store starts with a single neutral, all-zero
# "Uniform (editable)" profile. Real profiles are created by uploading a case
# cross-tab (age x vaccination status) or a direct coverage CSV on the
# Vaccination Planner page, or by editing the grid there. This keeps potentially
# sensitive local data out of the shipped code.

from __future__ import annotations
import json
from copy import deepcopy
from pathlib import Path

from constants import DEFAULT_AGE_GROUPS

_STORE_PATH = Path(__file__).with_name("saved_coverage.json")

# Neutral starting profile (no bundled data). Kept so profile selectors are never
# empty and the "cannot delete the last/default profile" guard has a target.
DEFAULT_PROFILE_NAME = "Uniform (editable)"


def default_coverage() -> dict:
    """Neutral seed profile: 0% in every band (edit or upload to populate)."""
    return {ag: 0.0 for ag in DEFAULT_AGE_GROUPS}


def _normalise(mapping: dict) -> dict:
    """Return a profile with every model age band present (missing -> 0)."""
    return {ag: float(mapping.get(ag, 0.0)) for ag in DEFAULT_AGE_GROUPS}


def _seed() -> dict:
    return {DEFAULT_PROFILE_NAME: default_coverage()}


def _write(store: dict) -> None:
    with open(_STORE_PATH, "w", encoding="utf-8") as f:
        json.dump(store, f, indent=2)


def load_saved_coverage() -> dict:
    """Return {profile_name: {age_band: pct}}. Creates the file seeded with the
    neutral profile on first access (or if unreadable)."""
    if not _STORE_PATH.exists():
        seed = _seed()
        _write(seed)
        return seed
    try:
        with open(_STORE_PATH, "r", encoding="utf-8") as f:
            data = json.load(f)
        if not isinstance(data, dict):
            raise ValueError("store is not a dict")
        return {name: _normalise(prof) for name, prof in data.items()}
    except Exception:
        seed = _seed()
        _write(seed)
        return seed


def save_coverage_profile(name: str, mapping: dict) -> dict:
    """Create or overwrite a named coverage profile and persist it."""
    store = load_saved_coverage()
    store[name] = _normalise(mapping)
    _write(store)
    return store


def delete_coverage_profile(name: str) -> dict:
    """Remove a named profile (re-seeds the neutral default if the store empties)."""
    store = load_saved_coverage()
    store.pop(name, None)
    if not store:
        store = _seed()
    _write(store)
    return store


def get_coverage_profile(name: str) -> dict:
    """Return a deep copy of a named profile (neutral default if missing)."""
    return deepcopy(load_saved_coverage().get(name, default_coverage()))
