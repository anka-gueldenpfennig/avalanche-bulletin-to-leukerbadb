from __future__ import annotations
import requests
from collections import OrderedDict
import argparse
from zoneinfo import ZoneInfo
from datetime import date, datetime, timezone
from supabase import create_client, Client
import os


# ---- METHODS ----
def _as_utc(value: datetime | str) -> datetime:
    if isinstance(value, str):
        if value.endswith("Z"):
            value = value[:-1] + "+00:00"
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("valid_until must include a time zone or UTC offset")
    return value.astimezone(timezone.utc)


def upsert_avalanche_bulletin(
    supabase: Client,
    main_rows: list[dict],
    problem_rows: list[dict],
) -> None:
    """Write one bulletin and its complete problem list for the same expiry.

    An empty problem list clears prior problems for that expiry.
    Pass an initialized Supabase client from create_client(DB_URL, DB_KEY).
    PostgreSQL sets updated_at on both tables.
    """
    if len(main_rows) != 1:
        raise ValueError("Expected exactly one row in main_rows")

    bulletin = main_rows[0]
    valid_until = _as_utc(bulletin["valid_until"])
    problems = []

    for row in problem_rows:
        problem_number = row["problem_number"]
        if _as_utc(row["valid_until"]) != valid_until:
            raise ValueError(f"Problem {problem_number} has a different valid_until")

        snow_problem = row.get("snow_problem")
        if snow_problem is not None and (
            not isinstance(snow_problem, list)
            or any(not isinstance(label, str) for label in snow_problem)
        ):
            raise ValueError(
                f"Problem {problem_number}: snow_problem must be a list of strings or None"
            )

        problems.append(
            {
                "problem_number": problem_number,
                "snow_problem": snow_problem,
                "elevation_lower_bound": row.get("elevation_lower_bound"),
                "elevation_upper_bound": row.get("elevation_upper_bound"),
                "exposition": row.get("exposition"),
                "details": row.get("details"),
            }
        )

    supabase.rpc(
        "upsert_avalanche_bulletin",
        {
            "p_valid_until": valid_until.isoformat(),
            "p_danger_level": bulletin["danger_level"],
            "p_danger_level_subdivision": bulletin.get("danger_level_subdivision"),
            "p_warning_light": bulletin.get("warning_light"),
            "p_problems": problems,
        },
    ).execute()

# --- grouping methods ---
# Normalize elevation ranges for grouping
def _elev_key(elev):
    if not elev:
        return ('all', None, None)
    return (
        'range',
        elev.get('lowerBound'),  # can be None
        elev.get('upperBound'),  # can be None
    )


# aspects order for the compass rose icon
def _aspects_key(aspects):
    if aspects in (None, [], ['N', 'NO', 'O', 'SO', 'S', 'SW', 'W', 'NW']):
        return ('all',)
    return tuple(aspects)  # keep order to avoid surprise


# tidy comment field for grouping
def _comment_key(c):
    return (c or '').strip()

# check for "Sonstige Probleme" type
def is_pure_other(entries):
    return all(pt == "no_distinct_avalanche_problem" for pt, _ in entries)
# --- end of grouping methods ---

# handling date input
def parse_active_at(s: str) -> datetime:
    """
    Accepts:
      - 'today' → returns today at 08:00 in Europe/Zurich
      - 'YYYY-MM-DD' → builds 08:00 local time that day
      - 'YYYY-MM-DDTHH:MM[:SS][+/-HH:MM]' → parsed as-is (timezone-aware)
    """
    TZ = ZoneInfo("Europe/Zurich")

    if s == "today":
        return datetime.now(TZ).replace(hour=8, minute=0, second=0, microsecond=0)

    try:
        # Full ISO with or without offset
        return datetime.fromisoformat(s)
    except ValueError:
        # Maybe just a date
        d = date.fromisoformat(s)
        return datetime(d.year, d.month, d.day, 8, 0, tzinfo=TZ)

# find highest warning level in dangerRatings to define overall warning level
def highest_warning(region_info):
    # iterate through warnings and collect highest only for overall warning level
    for dr in region_info.get("dangerRatings", []):
        # check if there is a previous warning (ie: more than one). If yes, save it to old_warning. If not, save 0
        if 'mainValue' in locals() and mainValue is not None:
            old_warning = warning_numbers.get(mainValue, mainValue)
        else:
            old_warning = 0

        # get new mainValue
        mainValue = dr.get("mainValue")

        # only save new mainValue number if it's higher than the previous one -> always show highest overall level
        new_warning = warning_numbers.get(mainValue, mainValue)

        if new_warning > old_warning:
            mainValue = new_warning
        else:
            mainValue = old_warning

    return mainValue

# get the +/-/= too
def warning_subdivision(region_info):
    dr = region_info.get("dangerRatings", [])[0]
    mainValue = dr.get("customData")
    ch = mainValue.get("CH")
    sub = ch.get("subdivision")
    sub_sign = subdiv_dict.get(sub, sub)

    return sub_sign

# MAIN CODE
# dictionary definitions (translations, warning levels, hex codes for warning level colouring)
warning_numbers = {
    "low": 1,
    "moderate": 2,
    "considerable": 3,
    "high": 4,
    "very_high": 5
}

warnings = {
    1: "gering",
    2: "mässig",
    3: "erheblich",
    4: "gross",
    5: "sehr gross"
}

snow_type = {
    "new_snow": "Neuschnee",
    "wind_slab": "Triebschnee",
    "gliding_snow": "Gleitschnee",
    "wet_snow": "Nassschnee",
    "persistent_weak_layers": "Altschnee"
}

aspects_dict = {
    'N': 'N',
    'NE': 'NO',
    'E': 'O',
    'SE': 'SO',
    'S': 'S',
    'SW': 'SW',
    'W': 'W',
    'NW': 'NW'
}

subdiv_dict = {
    "neutral": "=",
    "minus": "-",
    "plus": "+",
    "equal": "="
}

# Global Config
REGION_ID = "CH-4211"  # Leukerbad - Lötschental
LANG = "de"

# ------- CONFIG -----------
# Local dev only: load .env
if os.path.exists(".env"):
    from dotenv import load_dotenv
    load_dotenv()

# --- Read config from environment ---
DB_URL = os.environ["DB_URL"]
DB_KEY = os.environ["DB_KEY"]

# connect to supabase LeukerbaDB project
supabase = create_client(DB_URL, DB_KEY)

# for automation
parser = argparse.ArgumentParser()
parser.add_argument("--date", default="today")
parser.add_argument("--out", default="bulletin/output/bulletin.html")
args = parser.parse_args()

# figure out date
ACTIVE_AT = parse_active_at(args.date)

url = f"https://aws.slf.ch/api/bulletin/caaml/{LANG}/geojson"
params = {"activeAt": ACTIVE_AT}

# get data from SLF API
resp = requests.get(url, params=params)
resp.raise_for_status()
data = resp.json()

# get bulletin for Leukerbad - Lötschental region ID
region_info = None
for feat in data.get("features", []):
    for r in feat.get("properties", {}).get("regions", []):
        if r.get("regionID") == REGION_ID:
            region_info = feat["properties"]
            break
    if region_info:
        break

# return error if no active bulletin
if not region_info:
    print(f"Region {REGION_ID} nicht gefunden.")
# otherwise start building rows
else:
    # get highest warning level
    mainValue = highest_warning(region_info)
    subdiv_value = warning_subdivision(region_info)

    # individual problems section
    # Build groups keyed by identical non-type info
    groups = OrderedDict()
    for ap in region_info.get("avalancheProblems", []):
        elev = ap.get("elevation", {})
        aspects = ap.get("aspects")
        k = (_elev_key(elev), _aspects_key(aspects), _comment_key(ap.get("comment")))

        if k not in groups:
            # Compute elevation bounds once per group
            if elev:
                if elev.get("lowerBound"):
                    lower = int(elev.get("lowerBound"))
                else:
                    lower = None

                if elev.get("upperBound"):
                    upper = int(elev.get("upperBound"))
                else:
                    upper = None
            else:
                lower = None
                upper = None

            # exposition - if none, empty list, or all (API gives inconsistent input): all aspects apply
            if aspects in (None, [], ['N', 'NE', 'E', 'SE', 'S', 'SW', 'W', 'NW']):
                de_asp_list = ['N', 'NO', 'O', 'SO', 'S', 'SW', 'W', 'NW']

            # otherwise, make list of aspects while changing letters to correct German ones
            else:
                de_asp_list = []
                for aspect in aspects:
                    de_asp = aspects_dict.get(aspect)
                    if de_asp is None:
                        de_asp = aspect

                    de_asp_list.append(de_asp)

            # group problem types by same elevation/exposition/comment to deduplicate
            groups[k] = {
                "problem_entries": [],  # will collect (problem_type, german_type)
                "upper": upper,
                "lower": lower,
                "expo_list": de_asp_list,
                "comment": ap.get("comment"),
            }

        pt = ap.get("problemType")
        german = snow_type.get(pt, pt)
        groups[k]["problem_entries"].append((pt, german))

    all_groups = []
    other_groups = []
    for g in groups.values():
        (other_groups if is_pure_other(g["problem_entries"]) else all_groups).append(g)

    all_groups.extend(other_groups)

    warning_light = (mainValue >=3)
    updated_at = datetime.now()

    row = {
        "valid_until": ACTIVE_AT,
        "danger_level": mainValue,
        "danger_level_subdivision": subdiv_value,
        "warning_light": warning_light,
        "updated_at": updated_at
    }

    rows_main = [row]

    rows_problems = []
    count = 1

    for problem in all_groups:
        problem_entries = problem.get("problem_entries")

        if problem_entries:
            snow_problem = [item[1] for item in problem_entries]

        else:
            snow_problem = None

        row = {"valid_until": ACTIVE_AT,
               "problem_number": count,
               "snow_problem": snow_problem,
               "elevation_lower_bound": problem.get("lower"),
               "elevation_upper_bound": problem.get("upper"),
               "exposition": problem.get("expo_list"),
               "details": problem.get("comment"),
               "updated_at": updated_at
               }

        rows_problems.append(row)
        count += 1

    upsert_avalanche_bulletin(supabase, rows_main, rows_problems)

    print("Upserted ", len(rows_main)+len(rows_problems), " rows!")