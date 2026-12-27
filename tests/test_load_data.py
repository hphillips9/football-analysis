"""
Tests for load_data's xG cascade and FotMob rate-limit handling.

    python tests/test_load_data.py     (or pytest tests/)
"""

import sys
import tempfile
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import load_data
from load_data import XG_COLUMNS, merge_xg

ALIASES = {"Arsenal": "Arsenal", "Chelsea": "Chelsea", "Spurs": "Tottenham", "Tottenham": "Tottenham"}


def _matches():
    # Every row has football-data xG except the last
    return pd.DataFrame({
        "Div": "E0",
        "Season": "26-27",
        "HomeTeam": ["Arsenal", "Chelsea", "Tottenham", "Arsenal"],
        "AwayTeam": ["Chelsea", "Tottenham", "Arsenal", "Tottenham"],
        "HxG": [1.0, 2.0, 3.0, None],
        "AxG": [0.1, 0.2, 0.3, None],
    })


def _xg(rows):
    return pd.DataFrame(
        [("E0", "26-27", *row) for row in rows], columns=XG_COLUMNS
    )


def test_cascade_prefers_football_data_then_fotmob_then_understat():
    matches = _matches()
    matches.loc[1, ["HxG", "AxG"]] = None  # Chelsea v Tottenham
    fotmob = _xg([("Arsenal", "Chelsea", 9.0, 9.0), ("Chelsea", "Spurs", 1.1, 0.15)])
    understat = _xg([
        ("Arsenal", "Chelsea", 9.0, 9.0),
        ("Chelsea", "Spurs", 9.0, 9.0),
        ("Arsenal", "Spurs", 1.4, 0.4),
    ])

    merged = merge_xg(matches, fotmob, understat, ALIASES)

    assert merged["XGSource"].tolist() == ["football-data", "FotMob", "football-data", "Understat"]
    assert merged["HomeXG"].tolist() == [1.0, 1.1, 3.0, 1.4]
    assert merged["AwayXG"].tolist() == [0.1, 0.15, 0.3, 0.4]
    # The raw football-data columns are kept as they were
    assert merged["HxG"].tolist()[::2] == [1.0, 3.0]
    assert pd.isna(merged.at[1, "HxG"])


def test_cascade_without_football_data_columns_or_any_source():
    matches = _matches().drop(columns=["HxG", "AxG"])
    empty = pd.DataFrame(columns=XG_COLUMNS)

    merged = merge_xg(matches, _xg([("Chelsea", "Tottenham", 1.0, 1.0)]), empty, ALIASES)

    assert merged["XGSource"].tolist() == [None, "FotMob", None, None]
    assert merged["HomeXG"].isna().tolist() == [True, False, True, True]


def test_fotmob_xg_comes_from_the_caches_only():
    # A season with no cache (a new one) is left out, never fetched
    def no_network(*args, **kwargs):
        raise AssertionError("league xG must not be fetched from FotMob")

    get, load_data._fotmob_get = load_data._fotmob_get, no_network

    try:
        with tempfile.TemporaryDirectory() as raw_dir:
            folder = load_data.competition_dir("E0", Path(raw_dir))
            folder.mkdir(parents=True, exist_ok=True)
            pd.DataFrame({
                "HomeTeam": ["Arsenal"], "AwayTeam": ["Chelsea"], "HomeXG": [1.1], "AwayXG": [0.2],
            }).to_csv(folder / "fotmob_25-26.csv", index=False)

            seasons = {"25-26": "2025-2026", "26-27": "2026-2027"}
            xg = load_data.load_fotmob_xg("E0", seasons, raw_dir=Path(raw_dir))
            none = load_data.load_fotmob_xg("D1", seasons, raw_dir=Path(raw_dir))
    finally:
        load_data._fotmob_get = get

    assert xg["Season"].tolist() == ["25-26"]
    assert none.empty and list(none.columns) == XG_COLUMNS


class _Response:

    def __init__(self, status_code):
        self.status_code = status_code

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(self.status_code)

    text = '<script id="__NEXT_DATA__" type="application/json">{"props": {"pageProps": {"ok": true}}}</script>'


class _Session:

    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.calls = 0

    def get(self, *args, **kwargs):
        self.calls += 1
        return _Response(self.statuses.pop(0))


def test_fotmob_backs_off_on_429_then_gives_up():
    waits = []
    sleep, load_data.time.sleep = load_data.time.sleep, waits.append

    try:
        session = _Session([429, 429, 200])
        assert load_data._fotmob_get(session, "leagues", {"id": 47}) == {"ok": True}
        assert waits == [load_data.FOTMOB_BACKOFF, load_data.FOTMOB_BACKOFF * 2]

        waits.clear()
        session = _Session([429] * (load_data.FOTMOB_MAX_RETRIES + 1))
        try:
            load_data._fotmob_get(session, "leagues", {"id": 47})
            raise AssertionError("expected the final 429 to raise")
        except RuntimeError:
            pass
        assert session.calls == load_data.FOTMOB_MAX_RETRIES + 1
        assert len(waits) == load_data.FOTMOB_MAX_RETRIES
    finally:
        load_data.time.sleep = sleep


def test_fotmob_season_skips_non_numeric_rounds(tmp_path=None):
    # Eredivisie European play-offs come through as rounds "1/2"/"final" (F9)
    def match(match_id, round_):
        return {
            "id": match_id, "round": round_,
            "status": {"finished": True, "utcTime": "2022-05-20T18:00:00Z"},
            "home": {"name": "Ajax"}, "away": {"name": "PSV"},
        }

    league = {"fixtures": {"allMatches": [
        match("1", 34), match("2", "34"), match("3", "1/2"), match("4", "final"),
    ]}}
    requested = []

    def fake_get(session, endpoint, params):
        if endpoint == "leagues":
            return league
        requested.append(params["matchId"])
        return {"content": {"stats": {"Periods": {"All": {"stats": [{"stats": [
            {"key": "expected_goals", "stats": ["1.5", "0.5"]}
        ]}]}}}}}

    get, sleep = load_data._fotmob_get, load_data.time.sleep
    load_data._fotmob_get, load_data.time.sleep = fake_get, lambda _: None

    try:
        frame = load_data._fetch_fotmob_season(
            "2021-2022", Path(tmp_path or ROOT / "no-such-dir") / "fotmob.csv", 57
        )
    finally:
        load_data._fotmob_get, load_data.time.sleep = get, sleep

    assert requested == ["1", "2"]
    assert frame["MatchId"].tolist() == ["1", "2"]


if __name__ == "__main__":
    for name, test in list(globals().items()):
        if name.startswith("test_"):
            test()
            print(f"ok  {name}")
