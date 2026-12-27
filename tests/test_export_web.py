"""
Tests for the cup parts of the web export (P6-01): round numbers for cup
bets, the knockout bracket and the league-phase table.

    python tests/test_export_web.py     (or pytest tests/)
"""

import sys
from pathlib import Path

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import export_web
from export_web import (
    _bracket_order,
    _rank_group,
    _rank_league_phase,
    build_cup_history,
    build_knockouts,
    build_league_phase,
    build_stats,
    cup_rounds,
)


def _bets(rows):
    frame = pd.DataFrame(rows, columns=["Season", "Round", "HomeTeam", "AwayTeam", "Kickoff"])
    frame["Kickoff"] = pd.to_datetime(frame["Kickoff"])
    return frame


def test_cup_rounds_numbers_matchdays_and_knockout_legs():

    bets = _bets([
        ("26-27", "MD1", "A", "B", "2026-09-08 20:00"),
        ("26-27", "MD8", "C", "D", "2027-01-27 20:00"),
        ("26-27", "R16", "B", "A", "2027-03-17 20:00"),   # second leg
        ("26-27", "R16", "A", "B", "2027-03-10 20:00"),   # first leg
        ("26-27", "KO_PLAYOFF", "E", "F", "2027-02-17 20:00"),
        ("26-27", "FINAL", "A", "C", "2027-05-29 20:00"),
    ])

    assert cup_rounds(bets).tolist() == [1, 8, 12, 11, 9, 17]


def test_cup_rounds_rejects_an_unknown_round():

    bets = _bets([("26-27", "GROUP_X", "A", "B", "2026-09-08 20:00")])

    try:
        cup_rounds(bets)
    except ValueError as exc:
        assert "GROUP_X" in str(exc)
    else:
        raise AssertionError("an unknown round should fail")


def test_league_phase_ranking_breaks_ties_on_away_goals_then_wins():

    def row(team, points, gf, ga, away_gf, won, away_won=0):
        return {"team": team, "points": points, "gf": gf, "ga": ga,
                "awayGf": away_gf, "won": won, "awayWon": away_won}

    ranked = _rank_league_phase([
        row("Low away goals", 10, 8, 4, 2, 3),
        row("More points", 11, 5, 5, 0, 3),
        row("High away goals", 10, 8, 4, 5, 3),
        row("Worse GD", 10, 9, 6, 9, 3),
    ])

    assert [r["team"] for r in ranked] == [
        "More points", "High away goals", "Low away goals", "Worse GD",
    ]
    assert ranked[1]["gd"] == 4 and "awayGf" not in ranked[1]


def test_bracket_order_follows_the_next_round_back():

    def tie(a, b):
        return {"teams": [a, b]}

    rounds = {
        "QF": [tie("C", "D"), tie("G", "H"), tie("A", "B"), tie("E", "F")],
        "SF": [tie("A", "E"), tie("C", "G")],
        "FINAL": [tie("C", "A")],
    }

    ordered = _bracket_order(rounds)

    # The final's first side came through the second semi, so that semi comes first
    assert [t["teams"] for t in ordered["SF"]] == [["C", "G"], ["A", "E"]]
    assert [t["teams"] for t in ordered["QF"]] == [
        ["C", "D"], ["G", "H"], ["A", "B"], ["E", "F"],
    ]


def _cup_row(stage, leg, date, home, away, hg, ag, aet=(None, None), pens=None, winner=None):
    return {
        "Div": "CL", "Season": "25-26", "Stage": stage, "Round": stage, "Leg": leg,
        "MatchDateTime": pd.Timestamp(date), "MatchId": f"{home}-{away}-{date}",
        "HomeTeam": home, "AwayTeam": away, "FTHG": hg, "FTAG": ag,
        "FTR": "H" if hg > ag else "A" if hg < ag else "D",
        "AETHG": aet[0], "AETAG": aet[1], "PenWinner": pens, "TieWinner": winner,
        "Neutral": 0, "HomeLeague": "E0", "AwayLeague": "SP1",
    }


def test_knockouts_aggregate_extra_time_and_last_season_fallback():

    matches = pd.DataFrame([
        _cup_row("SF", 1, "2026-04-28", "A", "B", 2, 1),
        _cup_row("SF", 2, "2026-05-05", "B", "A", 2, 1, aet=(3, 1), winner="B"),
        _cup_row("SF", 1, "2026-04-29", "C", "D", 0, 0),
        _cup_row("SF", 2, "2026-05-06", "D", "C", 1, 1, aet=(1, 1), pens="C", winner="C"),
        _cup_row("FINAL", np.nan, "2026-05-30", "B", "C", 1, 0, winner="B"),
    ])
    no_bets = pd.DataFrame(columns=["MatchId", "PredictedResult", "HomeProb", "DrawProb", "AwayProb"])

    # 26-27 has no knockout ties yet, so 25-26's bracket is shown
    ko = build_knockouts("CL", matches, None, no_bets, "26-27")

    assert ko["season"] == "25-26" and ko["current"] is False
    assert [r["stage"] for r in ko["rounds"]] == ["SF", "FINAL"]

    first, second = ko["rounds"][0]["ties"]
    assert first["teams"] == ["A", "B"]
    assert first["aggregate"] == [3, 4]          # 2-1, then 3-1 to B after extra time
    assert first["winner"] == "B" and first["decidedBy"] == "extra time"
    assert [leg["leg"] for leg in first["legs"]] == [1, 2]

    assert second["aggregate"] == [1, 1]
    assert second["winner"] == "C" and second["decidedBy"] == "penalties"

    final = ko["rounds"][1]["ties"][0]
    assert final["legs"][0]["leg"] is None and final["decidedBy"] == "90 minutes"


def test_group_ranking_uses_matches_between_level_clubs_first():

    # A and B finish level on 7; B has the far better goal difference but
    # A won their meeting. C and D trail
    group = pd.DataFrame([
        _cup_row("GROUP", np.nan, "2023-09-19", "A", "B", 1, 0),
        _cup_row("GROUP", np.nan, "2023-10-03", "A", "C", 1, 1),
        _cup_row("GROUP", np.nan, "2023-10-24", "A", "D", 1, 0),
        _cup_row("GROUP", np.nan, "2023-11-07", "B", "C", 6, 0),
        _cup_row("GROUP", np.nan, "2023-11-28", "B", "D", 6, 0),
        _cup_row("GROUP", np.nan, "2023-12-12", "D", "B", 1, 1),
        _cup_row("GROUP", np.nan, "2023-12-13", "C", "D", 0, 1),
    ])

    table = _rank_group(group)

    assert [r["team"] for r in table] == ["A", "B", "D", "C"]
    assert table[0]["points"] == table[1]["points"] == 7 and table[1]["gd"] > table[0]["gd"]
    assert [r["position"] for r in table] == [1, 2, 3, 4]


def test_cup_history_skips_seasons_the_model_cant_predict():

    rows = [
        {**_cup_row("GROUP", np.nan, "2023-09-19", "A", "B", 2, 0), "Season": season, "Round": "MD1", "MatchId": f"{season}g"}
        for season in ("22-23", "23-24")
    ] + [
        {**_cup_row("FINAL", np.nan, "2024-06-01", "A", "B", 0, 1, winner="B"), "Season": season, "MatchId": f"{season}f"}
        for season in ("22-23", "23-24", "24-25")
    ]
    matches = pd.DataFrame(rows)

    class Progression:
        def __init__(self): self.rows = matches
        def model(self, season): return None if season == "22-23" else "model"
        def tie(self, stage, legs): return None
        def score(self): return None

    saved = export_web.leg_probabilities
    export_web.leg_probabilities = lambda model, legs: np.tile([0.5, 0.3, 0.2], (len(legs), 1))
    groups = ROOT / "tests" / "_groups_tmp.csv"
    groups.write_text("Season,Group,Team\n23-24,A,A\n23-24,A,B\n", encoding="utf-8")
    try:
        history = build_cup_history("CL", matches, "24-25", Progression(), groups)
    finally:
        export_web.leg_probabilities = saved
        groups.unlink()

    # 22-23 has nothing before it to learn from; 24-25 is the current season
    assert [s["season"] for s in history] == ["23-24"]

    past = history[0]
    assert past["champion"] == "B" and past["matches"] == 2
    assert past["right"] == 1 and past["homeWins"] == 1      # home pick: right, then wrong
    assert past["leaguePhase"] is None and past["groups"][0]["name"] == "A"
    assert past["phaseMatches"][0]["prediction"]["homeProb"] == 50.0
    assert past["rounds"][0]["ties"][0]["legs"][0]["prediction"]["pick"] == "H"


def test_league_phase_projects_remaining_fixtures():

    played = pd.DataFrame([
        {**_cup_row("LEAGUE_PHASE", np.nan, "2026-09-08", "A", "B", 2, 0), "Season": "26-27", "MatchId": "1"},
    ])
    fixtures = pd.DataFrame({
        "MatchId": ["1", "2"],
        "Round": ["1", "2"],
        "HomeId": [1, 2],
        "AwayId": [2, 1],
        "HomeTeam": ["A", "B"],
        "AwayTeam": ["B", "A"],
        "KickoffUTC": pd.to_datetime(["2026-09-08T19:00Z", "2026-10-01T19:00Z"], utc=True),
        "Stage": ["LEAGUE_PHASE", "LEAGUE_PHASE"],
    })

    def fake_predict(frame, *args):
        out = frame[["HomeTeam", "AwayTeam"]].copy()
        out["HomeProb"], out["DrawProb"], out["AwayProb"] = 50.0, 30.0, 20.0
        return out

    saved = export_web.predict_fixtures, export_web.club_leagues
    export_web.predict_fixtures = fake_predict
    export_web.club_leagues = lambda ids, *a, **k: {1: "E0", 2: "SP1"}
    try:
        phase = build_league_phase("CL", played, fixtures, "26-27", (None, None, None), pd.DataFrame())
    finally:
        export_web.predict_fixtures, export_web.club_leagues = saved

    assert phase["playedFixtures"] == 1 and phase["remainingFixtures"] == 1
    assert [r["team"] for r in phase["current"]] == ["A", "B"]
    assert phase["current"][0]["points"] == 3 and phase["current"][0]["league"] == "E0"

    # B at home: 3 x 0.5 + 0.3 = 1.8 -> 2; A away: 3 + 3 x 0.2 + 0.3 = 3.9 -> 4
    projected = {r["team"]: r for r in phase["projected"]}
    assert projected["A"]["points"] == 4 and projected["B"]["points"] == 2
    assert projected["A"]["played"] == 2


def test_stats_log_loss_and_unpriced_bets():

    bets = pd.DataFrame({
        "Div": "CL", "Gameweek": [1, 1],
        "Kickoff": pd.to_datetime(["2026-09-08 20:00", "2026-09-08 20:00"]),
        "HomeTeam": ["A", "C"], "AwayTeam": ["B", "D"],
        "Date": "08/09/2026",
        "PredictedResult": ["H", "H"], "ActualResult": ["H", "A"],
        "HomeProb": [50.0, 60.0], "DrawProb": [30.0, 20.0], "AwayProb": [20.0, 20.0],
        "Bet": [0, 0], "Profit": [np.nan, np.nan], "Backfilled": [1, 1],
    })
    bets["Won"] = bets["PredictedResult"] == bets["ActualResult"]
    bets["PickProb"] = bets[["HomeProb", "DrawProb", "AwayProb"]].max(axis=1)

    stats = build_stats(bets)

    assert stats["logLoss"] == round(-(np.log(0.5) + np.log(0.2)) / 2, 3)
    assert stats["pricedBets"] == 0 and stats["staked"] == 0 and stats["roi"] == 0.0
    assert stats["hitRate"] == 50.0


def test_backfilled_span_is_the_mid_season_join_only():

    # GW1-2 backfilled on joining, GW3 live, then one game the live run
    # missed backfilled in GW3: the note covers GW1-2 only
    bets = pd.DataFrame({
        "Div": "SP1", "Gameweek": [1, 2, 3, 3],
        "Kickoff": pd.to_datetime(["2026-08-15", "2026-08-22", "2026-08-29", "2026-08-27"]),
        "HomeTeam": ["A", "C", "E", "G"], "AwayTeam": ["B", "D", "F", "H"],
        "Date": "15/08/2026",
        "PredictedResult": "H", "ActualResult": "H",
        "HomeProb": 50.0, "DrawProb": 30.0, "AwayProb": 20.0,
        "Bet": 1, "Profit": 1.0, "OddsH": 2.0, "Backfilled": [1, 1, np.nan, 1],
    })
    bets["Won"] = bets["PredictedResult"] == bets["ActualResult"]
    bets["PickProb"] = bets[["HomeProb", "DrawProb", "AwayProb"]].max(axis=1)

    stats = build_stats(bets)

    assert stats["backfilledBets"] == 2
    assert stats["backfilledGameweeks"] == [1, 2]

    # Overall stats mix competitions: another one live from GW1 doesn't
    # hide this one's mid-season backfill
    e0 = bets.iloc[[2]].assign(Div="E0", Gameweek=1, HomeTeam="X")
    stats = build_stats(pd.concat([bets, e0], ignore_index=True))

    assert stats["backfilledBets"] == 2
    assert stats["backfilledGameweeks"] == [1, 2]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok  {name}")
