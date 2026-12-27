"""
This season's Champions League results and fixture list from
football-data.org, in the shape the rest of the pipeline reads
(european.py's cache columns and club ids).

    data/raw/CL/fdorg_<season>.csv      one row per finished match
    data/raw/CL/fixtures_<season>.csv   every match, played or not
    data/reference/cup_clubs.csv        football-data.org id -> our club id

Both season files are written whole on every run, so a corrected score
is picked up. Seasons up to 25-26 stay in the fotmob_<season>.csv caches;
FotMob isn't fetched any more, as its terms don't allow bulk collection
(Dec 2026). The Europa and Conference League aren't on football-data.org's
free tier, so they stop at the results already on file, and there's no
cup xG (model.EUROPEAN_FEATURES does without it).

A club's id is the FotMob id it already has in team_names.csv or the
caches. A club new to our data gets minus its football-data.org id.
"""

import json
import unicodedata
import urllib.request
from pathlib import Path

import pandas as pd

import champions_league
import competitions
from european import CACHE_COLUMNS, TEAM_COLUMNS, TEAMS_PATH, fdorg_path, read_teams
from load_data import RAW_DIR
from team_names import REFERENCE_PATH

CLUBS_PATH = Path(REFERENCE_PATH).with_name("cup_clubs.csv")
CLUB_COLUMNS = ["fd_org_id", "club_id", "name"]

TEAMS_URL = "https://api.football-data.org/v4/competitions/{fd_org}/teams"

# football-data.org has ISO country codes; fotmob_teams.csv, team_names.csv
# and the UEFA coefficients have FIFA's, where they differ
FIFA_CODES = {
    "BGR": "BUL", "CHE": "SUI", "DEU": "GER", "DNK": "DEN", "GRC": "GRE",
    "HRV": "CRO", "NLD": "NED", "PRT": "POR", "XKX": "KVX", "KOS": "KVX",
}

# Clubs from these countries play their home European matches abroad
# (UEFA, since 2022 for Ukraine and Belarus and October 2023 for Israel), so those
# are neutral. football-data.org doesn't give the stadium.
HOME_ABROAD = {"UKR", "ISR", "BLR"}


# ============================================================
# CLUB IDS
# ============================================================

def read_clubs(clubs_path=CLUBS_PATH):

    if not Path(clubs_path).exists():
        return pd.DataFrame(columns=CLUB_COLUMNS)

    return pd.read_csv(clubs_path)


def known_clubs(clubs_path=CLUBS_PATH, reference_path=REFERENCE_PATH):
    """football-data.org id -> our club id: cup_clubs.csv, then team_names.csv."""

    clubs = read_clubs(clubs_path)
    known = dict(zip(clubs["fd_org_id"].astype(int), clubs["club_id"].astype(int)))
    known.update(champions_league.known_fd_org_ids(reference_path))

    return known


def _plain(name):
    """"FK Bodø/Glimt" -> "bodoglimt": letters only, no accents or club initials."""

    text = unicodedata.normalize("NFKD", str(name).replace("ø", "o").replace("Ø", "O"))
    text = "".join(c for c in text if not unicodedata.combining(c)).casefold()
    words = "".join(c if c.isalnum() else " " for c in text).split()

    return "".join(w for w in words if w not in {"fc", "fk", "sk", "sc", "cf", "ac", "if", "bk"})


def fetch_teams(key, div):
    """football-data.org's club list for ``div``'s current season."""

    url = TEAMS_URL.format(fd_org=competitions.get(div)["fd_org"])
    request = urllib.request.Request(url, headers={"X-Auth-Token": key})

    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)["teams"]


def add_new_clubs(missing, fd_teams, teams_path=TEAMS_PATH, clubs_path=CLUBS_PATH):
    """
    Give each football-data.org id in ``missing`` a club id: the id of
    the one club in fotmob_teams.csv with the same country and plain
    name, else a new club (minus its football-data.org id), which is
    added to fotmob_teams.csv. Saves cup_clubs.csv and returns
    {football-data.org id: club id} for the clubs added.
    """

    details = {int(team["id"]): team for team in fd_teams}
    unknown = sorted(set(missing) - set(details))
    if unknown:
        raise ValueError(f"football-data.org club(s) {unknown} aren't in its team list")

    teams = read_teams(teams_path)
    clubs = read_clubs(clubs_path)
    taken = set(clubs["club_id"].astype(int))
    added, new_teams, new_clubs = {}, [], []

    for fd_id in sorted(missing):

        team = details[fd_id]
        code = team["area"]["code"]
        country = FIFA_CODES.get(code, code)
        spellings = {_plain(team[k]) for k in ("name", "shortName") if team.get(k)}

        same = teams[
            (teams["Country"] == country)
            & teams["Name"].map(_plain).isin(spellings)
            & ~teams["FotMobId"].isin(taken)
        ]

        if len(same) == 1:
            club_id, name = int(same["FotMobId"].iloc[0]), same["Name"].iloc[0]
        else:
            club_id, name = -fd_id, team.get("shortName") or team["name"]
            new_teams.append({"FotMobId": club_id, "Name": name, "Country": country})
            print(f"New European club: {name} ({country}), id {club_id}")

        added[fd_id] = club_id
        taken.add(club_id)
        new_clubs.append({"fd_org_id": fd_id, "club_id": club_id, "name": name})

    if new_teams:
        pd.concat(
            [teams, pd.DataFrame(new_teams, columns=TEAM_COLUMNS)], ignore_index=True
        ).sort_values("FotMobId").to_csv(teams_path, index=False)

    pd.concat([clubs, pd.DataFrame(new_clubs)], ignore_index=True)[CLUB_COLUMNS].to_csv(
        clubs_path, index=False
    )

    return added


# ============================================================
# RESULTS
# ============================================================

def parse_score(score):
    """
    A football-data.org ``score`` as cache fields: the 90-minute score,
    the score after extra time (without the shoot-out, which fullTime
    includes), how it ended and who won on penalties. None without a score.
    """

    duration = score.get("duration") or "REGULAR"
    full = score.get("fullTime") or {}
    ninety = full if duration == "REGULAR" else score.get("regularTime") or {}

    if ninety.get("home") is None or ninety.get("away") is None:
        return None

    extra = score.get("extraTime") or {}
    home = ninety["home"] + (extra.get("home") or 0)
    away = ninety["away"] + (extra.get("away") or 0)

    pens = score.get("penalties") or {}
    shootout = duration == "PENALTY_SHOOTOUT" and pens.get("home") is not None

    return {
        "FTHG90": ninety["home"],
        "FTAG90": ninety["away"],
        "FTHG": home,
        "FTAG": away,
        "Reason": {"REGULAR": "FT", "EXTRA_TIME": "AET", "PENALTY_SHOOTOUT": "Pen"}[duration],
        "PenWinner": ("H" if pens["home"] > pens["away"] else "A") if shootout else None,
    }


def _settle_ties(rows):
    """Fill AggHome, AggAway and TieWinner on each second leg and the final."""

    first_legs = {
        (r["Stage"], r["HomeId"], r["AwayId"]): r for r in rows if r["Leg"] == 1
    }

    for row in rows:

        if row["Stage"] == "FINAL":
            home, away = row["FTHG"], row["FTAG"]
        elif row["Leg"] == 2:
            first = first_legs.get((row["Stage"], row["AwayId"], row["HomeId"]))
            if first is None:
                continue
            home, away = row["FTHG"] + first["FTAG"], row["FTAG"] + first["FTHG"]
            row["AggHome"], row["AggAway"] = home, away
        else:
            continue

        row["TieWinner"] = row["PenWinner"] or (
            "H" if home > away else "A" if away > home else None
        )

    return rows


def build_season(matches, known, names, countries, match_ids=None):
    """
    ``(results, fixtures)`` from football-data.org's ``matches``: the
    finished ones as cache rows plus Neutral, and every drawn match as a
    fixture-list row (Round "7" for matchday 7, else its Stage).

    ``known`` maps football-data.org ids to club ids; ``names`` and
    ``countries`` are by club id. ``match_ids`` keeps the id a match
    already has, by (home id, away id, Stage); others use
    football-data.org's.
    """

    match_ids = match_ids or {}
    results, fixtures = [], []

    for match in matches:

        fd_home = (match["homeTeam"] or {}).get("id")
        fd_away = (match["awayTeam"] or {}).get("id")
        if fd_home is None or fd_away is None or match["status"] == "CANCELLED":
            continue

        stage, round_, leg = champions_league.fd_org_round(match["stage"], match.get("matchday"))
        home, away = known[int(fd_home)], known[int(fd_away)]

        both = {
            "MatchId": match_ids.get((home, away, stage), str(match["id"])),
            "HomeId": home, "AwayId": away,
            "HomeTeam": names[home], "AwayTeam": names[away],
        }
        fixtures.append({
            **both,
            "Kickoff": match["utcDate"],
            "Round": round_[2:] if round_.startswith("MD") else stage,
        })

        if match["status"] != "FINISHED":
            continue

        score = parse_score(match["score"])
        if score is None:
            print(f"WARNING: no score yet for {both['HomeTeam']} v {both['AwayTeam']}")
            continue

        results.append({
            **dict.fromkeys(CACHE_COLUMNS), **both, **score,
            "Date": match["utcDate"][:10], "Stage": stage, "Round": round_, "Leg": leg,
            "Neutral": int(stage == "FINAL" or countries.get(home) in HOME_ABROAD),
        })

    results = pd.DataFrame(_settle_ties(results), columns=CACHE_COLUMNS + ["Neutral"])
    for column in ("Leg", "AggHome", "AggAway"):
        results[column] = results[column].astype("Int64")

    fixtures = pd.DataFrame(fixtures, columns=champions_league.FIXTURE_LIST_COLUMNS)

    return (
        results.sort_values(["Date", "MatchId"]).reset_index(drop=True),
        fixtures.sort_values(["Kickoff", "MatchId"]).reset_index(drop=True),
    )


def existing_match_ids(div, season, raw_dir=RAW_DIR):
    """(home id, away id, Stage) -> MatchId in the season's fixture list, if there is one."""

    path = champions_league.fixture_list_path(div, season, raw_dir)
    if not path.exists():
        return {}

    fixtures = pd.read_csv(path, dtype={"MatchId": str, "Round": str})

    return {
        (int(f.HomeId), int(f.AwayId), champions_league.list_stage(f.Round)): f.MatchId
        for f in fixtures.itertuples()
    }


def update(div, season, matches, load_teams, raw_dir=RAW_DIR, teams_path=TEAMS_PATH,
           clubs_path=CLUBS_PATH, reference_path=REFERENCE_PATH):
    """
    Write ``div``'s results and fixture list for ``season`` from
    football-data.org's ``matches`` and return the results.
    ``load_teams`` returns its club list; it's only called when a club
    we don't know yet turns up. Raises, leaving the files alone, if there
    are no matches or fewer results than are already on file.
    """

    known = known_clubs(clubs_path, reference_path)
    ids = {
        int(side["id"]) for match in matches
        for side in (match["homeTeam"], match["awayTeam"]) if side and side.get("id")
    }
    if not ids:
        raise ValueError(f"football-data.org returned no {div} matches")

    if ids - set(known):
        known.update(add_new_clubs(ids - set(known), load_teams(), teams_path, clubs_path))

    teams = read_teams(teams_path)
    names = dict(zip(teams["FotMobId"], teams["Name"]))
    countries = dict(zip(teams["FotMobId"], teams["Country"]))
    for match in matches:  # a modelled league's club that's new to Europe
        for side in (match["homeTeam"], match["awayTeam"]):
            if side and side.get("id"):
                names.setdefault(known[int(side["id"])], side["name"])

    results, fixtures = build_season(
        matches, known, names, countries, existing_match_ids(div, season, raw_dir)
    )

    path = fdorg_path(div, season, raw_dir)
    on_file = len(pd.read_csv(path)) if path.exists() else 0
    if len(results) < on_file:
        raise ValueError(
            f"football-data.org has {len(results)} finished {div} matches, "
            f"fewer than the {on_file} on file - keeping those"
        )

    path.parent.mkdir(parents=True, exist_ok=True)
    results.to_csv(path, index=False)
    fixtures.to_csv(champions_league.fixture_list_path(div, season, raw_dir), index=False)

    return results
