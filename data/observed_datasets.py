# data/observed_datasets.py
#
# Observed (real-world) case datasets that can be selected in the dashboard and
# compared against model output. Each dataset is a cross-tab of case counts by
# age and vaccination-up-to-date status.
#
# NO case data is bundled with the app. Datasets come from either:
#   (a) CSVs an operator places in data/observed/ on the server, or
#   (b) a CSV the user uploads at runtime, held in their Streamlit session only
#       (never written to disk, never visible to other users/sessions).
# This keeps potentially sensitive local surveillance data out of the shipped
# code and out of the broader user base.
#
# Mapping to the pertussis partial-immunity model:
#   - "No"  (not up to date) -> naive-track cases      ~ I  (E_to_I)
#   - "Yes" (up to date)     -> partial-track cases    ~ Ip (Ep_to_Ip)
#   - "Unknown"              -> unresolved; excluded from track shares
#
# Ages 1-21 are single years; older rows are explicit bands. "50+" is not split
# into 50-64 / 65+ in the source data.

import csv
import glob
import io
import os

from constants import DEFAULT_AGE_GROUPS  # ["0-1","1-6","7-10","11-19","20-49","50-64","65+"]

# Directory holding operator-supplied observed-case CSVs (one dataset per file).
# Empty by default — nothing ships here.
OBSERVED_DIR = os.path.join(os.path.dirname(__file__), "observed")


def _age_label_to_band(label):
    """Map a source age label to one of DEFAULT_AGE_GROUPS, or None if it can't be
    parsed (so a messy row is skipped rather than crashing). Accepts single years
    ("16"), ranges ("22-24") and open-ended tops ("50+", "65+")."""
    label = (label or "").strip()
    try:
        if label.endswith("+"):
            lo = int(label[:-1])
        elif "-" in label:
            lo = int(label.split("-")[0])
        else:
            lo = int(label)
    except (TypeError, ValueError):
        return None
    if lo < 1:
        return "0-1"
    if lo <= 6:
        return "1-6"
    if lo <= 10:
        return "7-10"
    if lo <= 19:
        return "11-19"
    if lo <= 49:
        return "20-49"
    if lo <= 64:
        return "50-64"
    return "65+"


def aggregate_to_bands(raw: dict) -> dict:
    """
    Aggregate a raw cross-tab into the model's age bands.

    `raw` maps age_label -> {"No":, "Unknown":, "Yes":}.
    Returns a dict: band -> {"No":, "Unknown":, "Yes":, "total":, "naive":, "partial":}
    where naive == No and partial == Yes (track proxies).
    """
    bands = {ag: {"No": 0, "Unknown": 0, "Yes": 0} for ag in DEFAULT_AGE_GROUPS}
    for label, counts in raw.items():
        band = _age_label_to_band(label)
        if band is None:
            continue  # unparseable age label -> skip rather than crash
        for k in ("No", "Unknown", "Yes"):
            bands[band][k] += counts.get(k, 0)
    for ag, c in bands.items():
        c["total"] = c["No"] + c["Unknown"] + c["Yes"]
        c["naive"] = c["No"]       # not-up-to-date -> naive track (I)
        c["partial"] = c["Yes"]    # up-to-date     -> partial track (Ip)
    return bands


def summary(raw: dict) -> dict:
    """Overall totals and case-based track shares (excluding Unknown)."""
    no = sum(c["No"] for c in raw.values())
    unk = sum(c["Unknown"] for c in raw.values())
    yes = sum(c["Yes"] for c in raw.values())
    known = no + yes
    return {
        "No": no, "Unknown": unk, "Yes": yes, "total": no + unk + yes,
        "naive_share": (no / known) if known else None,
        "partial_share": (yes / known) if known else None,
    }


def coverage_from_raw(raw: dict) -> dict:
    """Derive an age-band coverage profile (% up-to-date) from a case cross-tab:
    % up-to-date (band) = Yes / (Yes + No), excluding Unknown.

    When the source folds 65+ into "50+", 65+ is backfilled from the 50-64 value.

    NOTE: this is the vaccinated *share of cases*, a proxy for population coverage
    (in a highly vaccinated population many cases are breakthroughs)."""
    bands = aggregate_to_bands(raw)
    prof = {}
    for ag in DEFAULT_AGE_GROUPS:
        known = bands[ag]["naive"] + bands[ag]["partial"]  # No + Yes
        prof[ag] = round(100.0 * bands[ag]["partial"] / known, 1) if known > 0 else 0.0
    if prof.get("65+", 0.0) == 0.0 and bands["65+"]["total"] == 0:
        prof["65+"] = prof.get("50-64", 0.0)
    return prof


# ----------------------------------------------------------------------------
# CSV parsing
# ----------------------------------------------------------------------------
# A dataset CSV has an optional metadata header (comment lines beginning with
# "#", as "# key: value") followed by a data table. Two table shapes are accepted:
#
#   (1) age × vaccination-status cross-tab (the primary / "prior" format):
#         # name: My County pertussis cases
#         age_label,No,Unknown,Yes
#         1,4,0,6
#         50+,3,1,7
#
#   (2) a direct coverage table (percent up-to-date per band):
#         age_band,pct_up_to_date
#         0-1,45
#         65+,60
#
# age_label follows the LANE_COUNTY convention (single years, "lo-hi" bands, or
# "50+"); it is folded into the model's bands by _age_label_to_band.

_PCT_COLS = ("pct", "percent", "coverage", "% immune", "pct_up_to_date",
             "up_to_date_pct", "immune_pct", "coverage_pct")
_AGE_COLS = ("age_band", "age_label", "age", "band")


def _split_meta_and_table(text: str):
    """Return (meta_dict, data_lines) — strip '# key: value' comment lines."""
    meta: dict = {}
    data_lines: list = []
    for line in io.StringIO(text):
        s = line.strip()
        if not s:
            continue
        if s.startswith("#"):
            body = s[1:].strip()
            if ":" in body:
                k, v = body.split(":", 1)
                meta[k.strip().lower()] = v.strip()
            continue
        data_lines.append(line)
    return meta, data_lines


def _to_int(x):
    try:
        return int(float(x))
    except (TypeError, ValueError):
        return 0


def parse_raw_csv_text(text: str):
    """Parse a cross-tab CSV (text). Returns (meta, raw) where raw maps
    age_label -> {"No":, "Unknown":, "Yes":}. Rows with a blank age label are
    skipped; missing count columns default to 0. Headers are case-insensitive."""
    meta, data_lines = _split_meta_and_table(text)
    raw: dict = {}
    reader = csv.DictReader(data_lines)
    for row in reader:
        r = {(k or "").strip().lower(): v for k, v in row.items()}
        label = next((str(r[c]).strip() for c in _AGE_COLS if r.get(c)), "")
        if not label:
            continue
        raw[label] = {
            "No": _to_int(r.get("no")),
            "Unknown": _to_int(r.get("unknown")),
            "Yes": _to_int(r.get("yes")),
        }
    return meta, raw


def load_raw_from_csv(path: str):
    """Parse one observed-case CSV file. Returns (meta, raw)."""
    with open(path, newline="", encoding="utf-8-sig") as f:
        return parse_raw_csv_text(f.read())


def coverage_from_csv_text(text: str):
    """Return (meta, {band: pct}) from an uploaded CSV, tolerant of two shapes:
    a direct percent column (see _PCT_COLS) keyed by age band/label, or an
    age×vaccination-status cross-tab (derive % up-to-date via coverage_from_raw).
    Returns ({}, None) if neither shape yields data."""
    meta, data_lines = _split_meta_and_table(text)
    reader = csv.DictReader(data_lines)
    fields = [(f or "").strip().lower() for f in (reader.fieldnames or [])]
    pct_col = next((c for c in _PCT_COLS if c in fields), None)

    if pct_col:
        mapping: dict = {}
        for row in reader:
            r = {(k or "").strip().lower(): v for k, v in row.items()}
            label = next((str(r[c]).strip() for c in _AGE_COLS if r.get(c)), "")
            if not label:
                continue
            band = label if label in DEFAULT_AGE_GROUPS else _age_label_to_band(label)
            try:
                mapping[band] = float(r[pct_col])
            except (TypeError, ValueError):
                continue
        prof = {ag: float(mapping.get(ag, 0.0)) for ag in DEFAULT_AGE_GROUPS}
        return meta, prof

    # Fall back to the cross-tab shape.
    _, raw = parse_raw_csv_text(text)
    if raw:
        return meta, coverage_from_raw(raw)
    return meta, None


def _discover_csv_datasets() -> dict:
    """Build the observed-dataset registry from every CSV in OBSERVED_DIR."""
    out: dict = {}
    if not os.path.isdir(OBSERVED_DIR):
        return out
    for path in sorted(glob.glob(os.path.join(OBSERVED_DIR, "*.csv"))):
        try:
            meta, raw = load_raw_from_csv(path)
        except Exception:
            continue  # skip malformed files rather than crash the app
        if not raw:
            continue
        name = meta.get("name") or os.path.splitext(os.path.basename(path))[0]
        out[name] = {
            "geography_hint": meta.get("geography_hint"),
            "raw": raw,
            "note": meta.get("note", ""),
            "source": meta.get("source", ""),
            "source_path": path,
        }
    return out


# Registry of operator-supplied observed datasets (name -> metadata + raw).
# Loaded from data/observed/*.csv; empty when none are present. Nothing is
# bundled. A user-uploaded dataset lives in session state, not here (see
# effective_registry).
OBSERVED_DATASETS = _discover_csv_datasets()


def effective_registry(uploaded: dict | None = None) -> dict:
    """Operator-supplied datasets plus the caller's session-uploaded one (if any).
    `uploaded` is the st.session_state['uploaded_observed'] dict or None. Kept out
    of OBSERVED_DATASETS so one user's upload never leaks into another's session."""
    reg = dict(OBSERVED_DATASETS)
    if uploaded and uploaded.get("raw") and uploaded.get("name"):
        reg[uploaded["name"]] = uploaded
    return reg


# ----------------------------------------------------------------------------
# Downloadable upload templates (blank skeletons, one row per model age band)
# ----------------------------------------------------------------------------
# Cross-tab: counts by age and vaccination-up-to-date status. Feeds both the
# coverage profile (derived % up-to-date) and the observed-case comparison.
CROSSTAB_TEMPLATE_CSV = (
    "# name: My area pertussis cases\n"
    "# source:\n"
    "# geography_hint:\n"
    "#\n"
    "# source and geography_hint are optional. A geography_hint looks like\n"
    "# United_States__Oregon__Lane_County\n"
    "#\n"
    "# One row per age group. No = not up to date, Yes = up to date, Unknown =\n"
    "# unknown status (excluded). Age labels may be model bands (below), single\n"
    "# years (e.g. 16), ranges (e.g. 22-24), or open tops (50+, 65+).\n"
    "age_label,No,Unknown,Yes\n"
    "0-1,0,0,0\n"
    "1-6,0,0,0\n"
    "7-10,0,0,0\n"
    "11-19,0,0,0\n"
    "20-49,0,0,0\n"
    "50-64,0,0,0\n"
    "65+,0,0,0\n"
)

# Direct coverage: percent up-to-date per band (used only for the coverage grid).
COVERAGE_TEMPLATE_CSV = (
    "# name: My area coverage\n"
    "#\n"
    "# pct_up_to_date = percent of this age band that is immune / up to date (0-100).\n"
    "age_band,pct_up_to_date\n"
    "0-1,0\n"
    "1-6,0\n"
    "7-10,0\n"
    "11-19,0\n"
    "20-49,0\n"
    "50-64,0\n"
    "65+,0\n"
)
