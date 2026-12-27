"""
Pull the next round of every enabled competition from the
football-data.org API and write them to data/raw/Future_Fixtures.csv
for predict_next_matches.

A cup (the Champions League) goes through champions_league.py: its
clubs and match ids come from pairing with FotMob's fixture list, its
results are counted in the FotMob cache, and its fixtures carry Round,
Stage, Leg, Neutral, MatchId and HomeLeague/AwayLeague (no Gameweek).

The API key is read from the FOOTBALL_DATA_API_KEY environment variable
(a GitHub Actions secret in CI). Locally it can live in a .env file at
the repo root, which is git-ignored:

    FOOTBALL_DATA_API_KEY=your-key-here
"""

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

import champions_league
import competitions
import european
from cup_results import known_clubs
from bet_schema import add_missing_columns, write_bets
from fetch_results import results_path
from load_data import RAW_DIR
from team_names import load_alias_map, normalize_team_names

API_URL = "https://api.football-data.org/v4/competitions/{fd_org}/matches"
API_KEY_VAR = "FOOTBALL_DATA_API_KEY"
ENV_FILE = Path(__file__).resolve().parents[1] / ".env"

OUTPUT_PATH = "data/raw/Future_Fixtures.csv"
BETS_PATH = "data/raw/Bets.csv"

UK_TIMEZONE = "Europe/London"
UPCOMING_STATUSES = {"SCHEDULED", "TIMED"}
# Not finished yet, but kicked off or about to (POSTPONED etc. excluded)
UNPLAYED_STATUSES = UPCOMING_STATUSES | {"IN_PLAY", "PAUSED"}

# A matchday with at least this many unplayed games is a proper round;
# fewer means stragglers (rearranged games from an earlier round)
MIN_ROUND_SIZE = 5

RETRY_DELAYS = (5, 20, 60)  # seconds between the 4 attempts

# Free tier allows 10 requests a minute
REQUEST_GAP = 6.5  # seconds between competitions

FRAME_COLUMNS = [
    "Gameweek", "Status", "Kickoff", "Div", "Date", "Time", "HomeTeam", "AwayTeam",
]

OUTPUT_COLUMNS = ["Gameweek", "Div", "Date", "Time", "HomeTeam", "AwayTeam"]
# Written only when a cup fixture is in the batch
CUP_OUTPUT_COLUMNS = [
    "Round", "Stage", "Leg", "Neutral", "MatchId", "HomeLeague", "AwayLeague",
]


def api_key(var=API_KEY_VAR):
    """An API key (football-data.org's by default) from the environment or .env, else None."""

    key = os.environ.get(var)

    if not key and ENV_FILE.exists():
        for line in ENV_FILE.read_text(encoding="utf-8").splitlines():
            name, _, value = line.partition("=")
            if name.strip() == var:
                key = value.strip().strip("\"'")

    return key or None


def _get_matches(key, div):
    """Every match of ``div``'s current season, retrying transient
    failures. Raises ConnectionError if it still can't after every attempt."""

    url = API_URL.format(fd_org=competitions.get(div)["fd_org"])
    last_error = None

    for delay in (0, *RETRY_DELAYS):

        if delay:
            print(f"  retrying in {delay}s ...")
            time.sleep(delay)

        try:
            request = urllib.request.Request(url, headers={"X-Auth-Token": key})
            with urllib.request.urlopen(request, timeout=30) as response:
                return json.load(response)["matches"]

        except urllib.error.HTTPError as error:
            last_error = error
            print(f"  football-data.org -> {error}")
            # A bad key won't fix itself; rate limits (429) and 5xx might
            if error.code in (400, 401, 403, 404):
                break

        except (urllib.error.URLError, TimeoutError, ValueError) as error:
            last_error = error
            print(f"  football-data.org -> {error}")

    raise ConnectionError(f"could not fetch {div} fixtures: {last_error}")


def _to_frame(matches, div):

    rows = []

    for match in matches:

        kickoff = pd.Timestamp(match["utcDate"]).tz_convert(UK_TIMEZONE)

        rows.append({
            "Gameweek": match["matchday"],
            "Status": match["status"],
            "Kickoff": kickoff,
            "Div": div,
            "Date": kickoff.strftime("%d/%m/%Y"),
            "Time": kickoff.strftime("%H:%M"),
            "HomeTeam": match["homeTeam"]["name"],
            "AwayTeam": match["awayTeam"]["name"],
        })

    return pd.DataFrame(rows, columns=FRAME_COLUMNS)


def _bet_rows(fixtures, bets_path):
    """
    For each fixture, its bet's Gameweek in Bets.csv: NaN when there's no
    bet, or the bet has no gameweek (cups). The flag says which fixtures
    have a bet at all.
    """

    try:
        bets = pd.read_csv(bets_path)
    except FileNotFoundError:
        return pd.Series(False, index=fixtures.index), pd.Series(np.nan, index=fixtures.index)

    key = ["Div", "Date", "HomeTeam", "AwayTeam"]
    keys = map(tuple, bets[key].replace(load_alias_map()).to_numpy())
    gameweeks = pd.to_numeric(bets["Gameweek"], errors="coerce").to_numpy()
    recorded = dict(zip(keys, gameweeks))
    rows = [tuple(row) for row in fixtures[key].to_numpy()]

    return (
        pd.Series([row in recorded for row in rows], index=fixtures.index),
        pd.Series([recorded.get(row, np.nan) for row in rows], index=fixtures.index, dtype=float),
    )


def _already_bet(fixtures, bets_path):

    return _bet_rows(fixtures, bets_path)[0]


def reschedule_bets(fixtures, bets_path=BETS_PATH):
    """
    Move each unsettled bet whose fixture has been rearranged (postponed,
    then given a new date or kick-off time) to the fixture's current
    date and time, so it settles on the day it's played - settling
    matches on the date (fetch_results) - and doesn't get a second bet.
    Its prediction is refreshed nearer the new date
    (predict_next_matches.repredict). In a league each pairing happens once a season, so a bet is
    found by (HomeTeam, AwayTeam). Returns how many bets moved.

    ``fixtures`` is the whole season for one league Div, with normalised
    names. A fixture still POSTPONED with no new date is left alone.
    """

    try:
        bets = add_missing_columns(pd.read_csv(bets_path))
    except FileNotFoundError:
        return 0

    div = fixtures["Div"].iloc[0]
    dated = fixtures[fixtures["Status"].isin(UNPLAYED_STATUSES | {"FINISHED"})]
    when = {
        (home, away): (date, time)
        for home, away, date, time
        in dated[["HomeTeam", "AwayTeam", "Date", "Time"]].itertuples(index=False)
    }

    alias_map = load_alias_map()
    unsettled = bets[
        (bets["Div"] == div)
        & (bets["Season"] == competitions.CURRENT_SEASON)
        & bets["ActualResult"].isna()
    ]
    moved = 0

    for i, bet in unsettled.iterrows():

        pair = (
            alias_map.get(bet["HomeTeam"], bet["HomeTeam"]),
            alias_map.get(bet["AwayTeam"], bet["AwayTeam"]),
        )
        new = when.get(pair)

        if new is None or new == (bet["Date"], bet["Time"]):
            continue

        print(
            f"{div}: {bet['HomeTeam']} v {bet['AwayTeam']} rearranged - bet moved "
            f"from {bet['Date']} {bet['Time']} to {new[0]} {new[1]}"
        )
        bets.loc[i, ["Date", "Time"]] = new
        moved += 1

    if moved:
        write_bets(bets, bets_path)

    return moved


def select_next_round(upcoming, min_round_size=MIN_ROUND_SIZE):
    """
    The earliest matchday with a full-ish round still to predict, plus
    any rearranged games that kick off before that round finishes.
    Stragglers from earlier matchdays keep their own matchday as their
    Gameweek. Games brought forward from a later matchday (La Liga's
    Supercopa clubs, say, playing a January fixture in December) take
    this round's Gameweek: the site and the one-round-at-a-time check
    both go by the highest gameweek bet on, so a lone "GW23" would hijack
    both. Only a handful from any later matchday count as brought
    forward; a full round in the window is the next round, not early.
    """

    sizes = upcoming["Gameweek"].value_counts()
    rounds = sorted(sizes[sizes >= min_round_size].index)

    if not rounds:
        return upcoming

    next_round = rounds[0]
    round_end = upcoming.loc[upcoming["Gameweek"] == next_round, "Kickoff"].max()
    in_window = upcoming["Kickoff"] <= round_end

    later = upcoming[(upcoming["Gameweek"] > next_round) & in_window]
    early_counts = later["Gameweek"].value_counts()
    brought_forward = upcoming["Gameweek"].isin(early_counts[early_counts < min_round_size].index) & in_window

    selected = upcoming[
        (upcoming["Gameweek"] == next_round)
        | ((upcoming["Gameweek"] < next_round) & in_window)
        | brought_forward
    ].copy()
    selected.loc[brought_forward[selected.index], "Gameweek"] = next_round

    return selected


def _following_round_start(upcoming, min_round_size=MIN_ROUND_SIZE):
    """
    When the next round still to predict gets going, or None if there
    isn't a full one: a day before the kick-off that makes it a full-ish
    round, so a few of its games brought forward don't count as its start.
    """

    sizes = upcoming["Gameweek"].value_counts()
    rounds = sizes[sizes >= min_round_size].index

    if rounds.empty:
        return None

    kickoffs = upcoming.loc[upcoming["Gameweek"] == rounds.min(), "Kickoff"].sort_values()

    return kickoffs.iloc[min_round_size - 1] - pd.Timedelta(days=1)


def next_round(fixtures, bets_path=BETS_PATH, on_file=None, source=None,
               min_round_size=MIN_ROUND_SIZE):
    """
    One competition's next round of unpredicted fixtures, or None when
    there's nothing to predict yet - either a round we've already bet on
    is still being played, every upcoming round is already in Bets.csv,
    or the last round's results haven't all reached the results file
    (predicting then would use stale Elo / form).

    ``fixtures`` is the whole season for one Div, with normalised names.
    Each competition waits only on its own rounds. ``on_file`` is how
    many results are on file (default: the rows of its results file),
    ``source`` where they are.
    """

    div = fixtures["Div"].iloc[0]

    if on_file is None:
        source = results_path(div)
        on_file = len(pd.read_csv(source))

    finished = (fixtures["Status"] == "FINISHED").sum()

    if on_file < finished:
        print(
            f"{div}: football-data.org lists {finished} finished match(es) but "
            f"{source} only has {on_file} - waiting for the results "
            f"before predicting."
        )
        return None

    # Only one round in play at a time: wait until every fixture we've
    # bet on in the latest round is finished. A rearranged game from an
    # earlier round (its bet moved to the new date by reschedule_bets)
    # doesn't hold the competition up - it may be weeks away. Rounds go
    # by the gameweek each bet was placed under, not the API's matchday:
    # a game brought forward from a later round (see select_next_round)
    # is bet as this round, and its own matchday would make that later
    # round look reached, letting the next one through early.
    bet_on, bet_gameweek = _bet_rows(fixtures, bets_path)
    gameweek = bet_gameweek.fillna(fixtures["Gameweek"].astype(float))
    latest = gameweek[bet_on].max()
    in_progress = fixtures[
        bet_on
        & fixtures["Status"].isin(UNPLAYED_STATUSES)
        & (gameweek >= latest)
    ]

    upcoming = fixtures[fixtures["Status"].isin(UPCOMING_STATUSES)]
    upcoming = upcoming[~_already_bet(upcoming, bets_path)]

    # Nor does a game from the latest round itself, once it's rearranged
    # to after the following round starts: waiting for it would miss
    # every round in between.
    following = _following_round_start(upcoming, min_round_size)
    if following is not None:
        in_progress = in_progress[in_progress["Kickoff"] < following]

    if not in_progress.empty:
        rounds = ", ".join(f"GW{gw:g}" for gw in sorted(gameweek[in_progress.index].unique()))
        print(
            f"{div}: {len(in_progress)} bet fixture(s) from {rounds} still to be "
            f"played - waiting before predicting the next round."
        )
        return None

    if upcoming.empty:
        print(f"{div}: every upcoming fixture already has a bet - nothing to predict.")
        return None

    return select_next_round(upcoming, min_round_size)


def _cup_round(key, div, bets_path, raw_dir=RAW_DIR):
    """
    A cup's next round (see next_round), or None. Its rounds are the
    league-phase matchdays and each knockout leg, however few matches
    (one final); results are counted in its results file.
    """

    season = competitions.CURRENT_SEASON
    fd = champions_league.fd_org_frame(_get_matches(key, div), div)

    if fd.empty:
        print(f"{div}: football-data.org returned no matches.")
        return None

    fixtures = champions_league.resolve_fixtures(
        fd,
        champions_league.read_fixture_list(div, season, raw_dir),
        season,
        known=known_clubs(),
        european_rows=european.load_european([div], raw_dir=raw_dir),
    )

    kickoff = fixtures["KickoffUTC"].dt.tz_convert(UK_TIMEZONE)
    fixtures = fixtures.assign(
        Kickoff=kickoff,
        Date=kickoff.dt.strftime("%d/%m/%Y"),
        Time=kickoff.dt.strftime("%H:%M"),
        # next_round's round number; a cup fixture has no gameweek
        Gameweek=fixtures["RoundOrder"],
    )

    cache = european.results_cache_path(div, season, raw_dir)
    upcoming = next_round(
        fixtures, bets_path, on_file=len(european.read_cache(cache)), source=cache,
        min_round_size=1,
    )

    if upcoming is None:
        return None

    return upcoming.assign(Gameweek=pd.NA)


def _competition_round(key, div, alias_map, bets_path):
    """One competition's next round (see next_round), or None."""

    if competitions.get(div)["kind"] == "cup":
        return _cup_round(key, div, bets_path)

    fixtures = _to_frame(_get_matches(key, div), div)

    if fixtures.empty:
        print(f"{div}: football-data.org returned no matches.")
        return None

    for side in ["HomeTeam", "AwayTeam"]:
        fixtures[side] = normalize_team_names(
            fixtures[side], alias_map, source_name="football-data.org"
        )

    reschedule_bets(fixtures, bets_path)

    return next_round(fixtures, bets_path)


def fetch_next_fixtures(output_path=OUTPUT_PATH, bets_path=BETS_PATH, divs=None, status=None):
    """
    Write the next round of every enabled competition (see next_round)
    to ``output_path``. Returns the fixtures, or None when no
    competition has anything to predict yet.

    With ``status`` (a run_status.RunStatus), a competition that fails -
    an outage or an unknown team name - is recorded there and skipped,
    and the others carry on. Without one, the failure is raised.
    """

    key = api_key()
    if key is None:
        raise RuntimeError(f"{API_KEY_VAR} is not set (environment or .env)")

    alias_map = load_alias_map()
    rounds = []

    for n, div in enumerate(divs or competitions.enabled()):

        if n:
            time.sleep(REQUEST_GAP)

        try:
            future = _competition_round(key, div, alias_map, bets_path)
        except Exception as exc:
            if status is None:
                raise
            status.fail(div, exc)
            continue

        if future is not None:
            rounds.append(future)

    if not rounds:
        return None

    columns = OUTPUT_COLUMNS
    if any(competitions.get(div)["kind"] == "cup" for div in pd.concat(rounds)["Div"].unique()):
        columns = OUTPUT_COLUMNS + CUP_OUTPUT_COLUMNS

    future = (
        pd.concat(rounds)
        .sort_values(["Kickoff", "HomeTeam"])
        .reindex(columns=columns)
    )

    future.to_csv(output_path, index=False)

    print(f"Wrote {len(future)} fixture(s) to {output_path}:")
    print(future.to_string(index=False))

    return future


if __name__ == "__main__":
    fetch_next_fixtures()
