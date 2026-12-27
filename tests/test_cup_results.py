"""
Tests for cup_results.py: the CL's results and fixture list from
football-data.org.

    python tests/test_cup_results.py     (or pytest tests/)
"""

import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import champions_league as cl
import cup_results
from european import TEAM_COLUMNS, load_cache, read_teams

PSG, INTER, DONETSK = 1, 2, 3
KNOWN = {11: PSG, 12: INTER, 13: DONETSK}
NAMES = {PSG: "PSG", INTER: "Inter", DONETSK: "Shakhtar Donetsk"}
COUNTRIES = {PSG: "FRA", INTER: "ITA", DONETSK: "UKR"}


def _match(match_id, home, away, stage, matchday, date, score=None, status="FINISHED"):
    return {
        "id": match_id, "utcDate": f"{date}T20:00:00Z", "status": status,
        "stage": stage, "matchday": matchday,
        "homeTeam": {"id": home, "name": f"fd {home}"},
        "awayTeam": {"id": away, "name": f"fd {away}"},
        "score": score or {"duration": "REGULAR", "fullTime": {"home": None, "away": None}},
    }


def _full_time(home, away):
    return {"duration": "REGULAR", "fullTime": {"home": home, "away": away}}


def test_scores_at_90_minutes_after_extra_time_and_on_penalties():
    assert cup_results.parse_score(_full_time(2, 1)) == {
        "FTHG90": 2, "FTAG90": 1, "FTHG": 2, "FTAG": 1, "Reason": "FT", "PenWinner": None,
    }

    # Juventus v Galatasaray, Feb 2026
    extra_time = cup_results.parse_score({
        "duration": "EXTRA_TIME", "fullTime": {"home": 3, "away": 2},
        "regularTime": {"home": 3, "away": 0}, "extraTime": {"home": 0, "away": 2},
    })
    assert (extra_time["FTHG90"], extra_time["FTAG90"]) == (3, 0)
    assert (extra_time["FTHG"], extra_time["FTAG"], extra_time["Reason"]) == (3, 2, "AET")

    # Liverpool v PSG, Mar 2025: fullTime counts the shoot-out's goals
    penalties = cup_results.parse_score({
        "duration": "PENALTY_SHOOTOUT", "fullTime": {"home": 1, "away": 5},
        "regularTime": {"home": 0, "away": 1}, "extraTime": {"home": 0, "away": 0},
        "penalties": {"home": 1, "away": 4},
    })
    assert (penalties["FTHG"], penalties["FTAG"]) == (0, 1)
    assert (penalties["Reason"], penalties["PenWinner"]) == ("Pen", "A")

    assert cup_results.parse_score({"duration": "REGULAR", "fullTime": {"home": None, "away": None}}) is None


def test_season_has_ties_neutral_venues_and_kept_match_ids():
    results, fixtures = cup_results.build_season([
        _match(100, 13, 11, "LEAGUE_STAGE", 7, "2027-01-19", _full_time(0, 0)),
        _match(101, 11, 12, "LAST_16", 1, "2027-03-09", _full_time(1, 0)),
        _match(102, 12, 11, "LAST_16", 2, "2027-03-17", _full_time(3, 1)),
        _match(103, 11, 13, "QUARTER_FINALS", 1, "2027-04-06", status="TIMED"),
        {**_match(104, 11, 12, "FINAL", None, "2027-06-05"), "homeTeam": {"id": None}},
    ], KNOWN, NAMES, COUNTRIES, match_ids={(DONETSK, PSG, "LEAGUE_PHASE"): "6112244"})

    assert results["MatchId"].tolist() == ["6112244", "101", "102"]
    assert results["Round"].tolist() == ["MD7", "R16", "R16"]
    assert results["Neutral"].tolist() == [1, 0, 0]  # Shakhtar play abroad

    first, second = results.iloc[1], results.iloc[2]
    assert pd.isna(first["TieWinner"]) and pd.isna(first["AggHome"])
    assert (second["AggHome"], second["AggAway"], second["TieWinner"]) == (3, 2, "H")

    # The unplayed quarter-final is listed, the undrawn final isn't
    assert fixtures["MatchId"].tolist() == ["6112244", "101", "102", "103"]
    assert fixtures["Round"].map(cl.list_stage).tolist() == ["LEAGUE_PHASE", "R16", "R16", "QF"]
    assert [cl.list_stage(r) for r in ("3", "playoff", "1/8")] == ["LEAGUE_PHASE", "KO_PLAYOFF", "R16"]


def _world(folder):
    teams_path, clubs_path = folder / "teams.csv", folder / "cup_clubs.csv"
    reference_path = folder / "team_names.csv"
    pd.DataFrame([
        {"FotMobId": 1, "Name": "PSG", "Country": "FRA"},
        {"FotMobId": 2, "Name": "Bodø/Glimt", "Country": "NOR"},
    ], columns=TEAM_COLUMNS).to_csv(teams_path, index=False)
    pd.DataFrame({
        "canonical_name": ["Paris SG"], "fotmob_id": [1], "football_data_org_id": [11],
    }).to_csv(reference_path, index=False)
    return dict(raw_dir=folder, teams_path=teams_path, clubs_path=clubs_path,
                reference_path=reference_path)


def test_update_matches_old_clubs_adds_new_ones_and_never_loses_results():
    fd_teams = [
        {"id": 12, "name": "FK Bodø/Glimt", "shortName": "Bodø/Glimt", "area": {"code": "NOR"}},
        {"id": 13, "name": "FC Neu", "shortName": "Neu", "area": {"code": "CHE"}},
    ]
    matches = [
        _match(100, 11, 12, "LEAGUE_STAGE", 1, "2026-09-15", _full_time(1, 0)),
        _match(101, 13, 11, "LEAGUE_STAGE", 2, "2026-09-29", _full_time(0, 2)),
    ]

    with tempfile.TemporaryDirectory() as tmp:
        world = _world(Path(tmp))
        asked = []

        def load_teams():
            asked.append(1)
            return fd_teams

        cup_results.update("CL", "26-27", matches, load_teams, **world)
        cup_results.update("CL", "26-27", matches, load_teams, **world)
        assert asked == [1]  # both new clubs are known the second time

        cache = load_cache(["CL"], Path(tmp))
        assert cache["HomeId"].tolist() == [1, -13] and cache["AwayId"].tolist() == [2, 1]

        teams = read_teams(world["teams_path"]).set_index("FotMobId")
        assert (teams.at[-13, "Name"], teams.at[-13, "Country"]) == ("Neu", "SUI")
        assert len(teams) == 3

        try:
            cup_results.update("CL", "26-27", matches[:1], load_teams, **world)
            raise AssertionError("expected fewer results than on file to raise")
        except ValueError as exc:
            assert "fewer than the 2 on file" in str(exc)
        assert len(load_cache(["CL"], Path(tmp))) == 2


def test_football_data_org_results_replace_the_fotmob_cache_for_a_season():
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp) / "CL"
        folder.mkdir()
        for name, match_id in [("fotmob_25-26", "1"), ("fotmob_26-27", "2"), ("fdorg_26-27", "3")]:
            pd.DataFrame({"MatchId": [match_id]}).to_csv(folder / f"{name}.csv", index=False)

        cache = load_cache(["CL"], Path(tmp))

    assert cache[["Season", "MatchId"]].values.tolist() == [["25-26", "1"], ["26-27", "3"]]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok  {name}")
