"""
Predict the next round of fixtures and record the bets.

    python src/predict_next_matches.py

The Elo, feature and model code lives in elo.py, features.py and
model.py. Their public names are re-exported here so existing imports
(the pipeline scripts and notebooks 16-19) keep working unchanged.
"""

import pandas as pd

import competitions
from bet_schema import BET_KEY, add_missing_columns, round_for, season_for, write_bets
from elo import is_cup
from european import results_for_elo
from load_data import read_matches
from team_names import load_alias_map, normalize_team_names

from elo import (  # noqa: F401 - re-exported
    HOME_ADVANTAGE,
    UPDATE_SIZE,
    PROMOTED_ELO,
    expected_result,
    new_rating,
    build_elo_feature,
)
from features import (  # noqa: F401 - re-exported
    calculate_season_stats,
    build_goals_per_game_feature,
    calculate_team_xgd_last5,
    build_xgd_last5_feature,
    build_future_features,
    build_history,
)
from model import (  # noqa: F401 - re-exported
    FEATURES,
    PROB_COLUMNS,
    make_model,
    train_model,
    train_models,
    predict_fixtures,
)


BETS_PATH = "data/raw/Bets.csv"

# A postponed game is predicted again once it's this close to its new date
REPREDICT_WINDOW = pd.Timedelta(days=7)


# ============================================================
# PREDICT THE NEXT ROUND
# ============================================================

def infer_gameweek(fixtures, matches, bets_path=BETS_PATH):
    """
    Best guess at the gameweek for a batch of upcoming fixtures.

    Dates alone don't pin a gameweek down (midweek + weekend rounds,
    postponements), so the signal used is: one more than the highest
    gameweek already seen this season - across both played matches and
    fixtures already sitting in Bets.csv. If this exact batch is already
    recorded, its stored gameweek is reused. An explicit "GW<n>" line at
    the top of Next_Matchweek.txt overrides all of this (handled in
    future_games_parser).

    Each competition counts its own gameweeks, so ``matches`` and the
    bets are narrowed to the fixtures' Div where both carry one.
    """

    if "Div" in fixtures.columns and "Div" in matches.columns:
        matches = matches[matches["Div"].isin(set(fixtures["Div"]))]

    ordered = matches.sort_values("MatchDateTime")
    latest_season = ordered["Season"].iloc[-1]
    latest_played = ordered["MatchDateTime"].max()

    counter = ordered.loc[ordered["Season"] == latest_season, "Gameweek"].max()
    counter = int(counter) if pd.notna(counter) else 0

    try:
        bets = pd.read_csv(bets_path)
        if "Div" in fixtures.columns:
            bets = bets[bets["Div"].isin(set(fixtures["Div"]))]
        bets_when = pd.to_datetime(
            bets["Date"] + " " + bets["Time"], dayfirst=True
        )

        # This exact batch already recorded -> reuse its gameweek
        recorded = fixtures.merge(
            bets[["Date", "HomeTeam", "AwayTeam", "Gameweek"]],
            on=["Date", "HomeTeam", "AwayTeam"],
            how="left",
        )["Gameweek"]

        if recorded.notna().all():
            return recorded.astype(int).to_numpy()

        # Otherwise pending bets (after the last played match) advance the count
        pending = bets.loc[bets_when > latest_played, "Gameweek"].dropna()
        if len(pending):
            counter = max(counter, int(pending.max()))

    except (FileNotFoundError, KeyError):
        pass

    return pd.Series(counter + 1, index=fixtures.index)


def load_model(matches_path="data/processed/all_matches.csv"):
    """
    Build the features over the whole match history and train on it.
    Returns ``(matches, models, elos, team_history)`` for predict_round
    (models as model.train_models gives them).

    The history includes the European rows (CL, EL, ECL), so a CL
    fixture has its clubs' CL form (scope S3, notebook 23) and
    shared-scale Elo. The league models train on league matches only;
    the CL's European model on the European rows (notebook 22, setup
    (c)). ``matches`` is the league rows, as before.
    """

    history = read_matches(matches_path, cups=True)

    history, elos, team_history = build_history(
        history, european=results_for_elo(history)
    )

    models = train_models(history)

    matches = history
    if "Div" in history.columns and history["Div"].map(is_cup).any():
        matches = history[~history["Div"].map(is_cup)].reset_index(drop=True)
        if matches["Gameweek"].notna().all():
            matches["Gameweek"] = matches["Gameweek"].astype(int)

    return matches, models, elos, team_history


def predict_round(future, trained, source_name="Future_Fixtures.csv"):
    """
    Score upcoming fixtures with load_model's output. League fixtures'
    names are normalised and a missing Gameweek inferred; the Div is
    carried through when the fixtures have one.

    Cup fixtures (fetch_fixtures' CL path) arrive with their clubs'
    names already resolved through FotMob ids - clubs from outside the
    modelled leagues aren't in team_names.csv - and have a Round
    (MD5, R16, ...) rather than a gameweek.
    """

    matches, models, elos, team_history = trained

    future = future.copy()

    league = (
        ~future["Div"].map(is_cup) if "Div" in future.columns
        else pd.Series(True, index=future.index)
    )

    alias_map = load_alias_map()

    for side in ("HomeTeam", "AwayTeam"):
        future.loc[league, side] = normalize_team_names(
            future.loc[league, side], alias_map, source_name=source_name
        )

    if "Gameweek" not in future.columns:
        future["Gameweek"] = pd.NA
    needs_gameweek = league & future["Gameweek"].isna()
    if needs_gameweek.any():
        future.loc[needs_gameweek, "Gameweek"] = infer_gameweek(future[needs_gameweek], matches)

    results = predict_fixtures(future, models, elos, team_history)

    if "Div" in future.columns:
        results.insert(0, "Div", future["Div"].to_numpy())

    # A cup fixture's round label and FotMob id go on its bet
    for column in ("Round", "MatchId"):
        if column in future.columns:
            results[column] = future[column].to_numpy()

    return results


def predict_next_matches(
    matches_path="data/processed/all_matches.csv",
    fixtures_path="data/raw/Future_Fixtures.csv"
):

    return predict_round(
        pd.read_csv(fixtures_path), load_model(matches_path), source_name=fixtures_path
    )

def add_bets(predictions, bets_path=BETS_PATH):

    bets = pd.read_csv(bets_path)

    predictions = predictions.rename(columns={"Prediction": "PredictedResult"})
    if "Div" not in predictions.columns:
        predictions = predictions.assign(Div="E0")

    # Carry the gameweek and probabilities through if the caller supplied them
    for column in ["Gameweek", *PROB_COLUMNS.values()]:
        if column not in predictions.columns:
            predictions[column] = pd.NA

    if "Season" not in predictions.columns:
        predictions["Season"] = season_for(predictions["Date"])
    # A league's round is its gameweek; a cup fixture brings its own (MD5, R16)
    from_gameweek = round_for(predictions["Gameweek"]).to_numpy()
    if "Round" not in predictions.columns:
        predictions["Round"] = from_gameweek
    else:
        predictions["Round"] = predictions["Round"].where(predictions["Round"].notna(), from_gameweek)

    key = BET_KEY

    alias_map = load_alias_map()

    bets_key = bets[key].copy()
    bets_key["HomeTeam"] = bets_key["HomeTeam"].replace(alias_map)
    bets_key["AwayTeam"] = bets_key["AwayTeam"].replace(alias_map)

    existing = set(map(tuple, bets_key.to_numpy()))

    is_new = [
        tuple(row) not in existing
        for row in predictions[key].to_numpy()
    ]

    new_bets = predictions[is_new]

    if new_bets.empty:
        print("No new bets to add.")
        return 0

    with open(bets_path, encoding="utf-8") as f:
        needs_newline = not f.read().endswith("\n")

    # Append only, so existing rows keep their exact formatting
    with open(bets_path, "a", encoding="utf-8", newline="") as f:

        if needs_newline:
            f.write("\n")

        new_bets.reindex(columns=bets.columns).to_csv(
            f, header=False, index=False
        )

    print(f"Added {len(new_bets)} new bet(s) to {bets_path}:")
    print(
        new_bets[["Div", "Date", "Time", "HomeTeam", "AwayTeam", "PredictedResult"]]
        .to_string(index=False)
    )

    return len(new_bets)


def postponed_bets(divs=None, bets_path=BETS_PATH, now=None):
    """
    Unsettled league bets on postponed games that are now due: from an
    earlier gameweek than their competition's latest, and kicking off
    within REPREDICT_WINDOW of ``now`` (UK time). Their dates are already
    the new ones (fetch_fixtures.reschedule_bets), but the prediction was
    made for the original round, maybe months ago.
    """

    if now is None:
        now = pd.Timestamp.now(tz="Europe/London").tz_localize(None)

    bets = pd.read_csv(bets_path)
    bets = bets[
        (bets["Season"] == competitions.CURRENT_SEASON)
        & bets["Div"].isin(competitions.leagues(divs))
    ]
    latest = bets.groupby("Div")["Gameweek"].transform("max")
    kickoff = pd.to_datetime(bets["Date"] + " " + bets["Time"], dayfirst=True)

    return bets[
        bets["ActualResult"].isna()
        & (bets["Gameweek"] < latest)
        & (kickoff > now)
        & (kickoff <= now + REPREDICT_WINDOW)
    ]


def repredict(due, trained, bets_path=BETS_PATH):
    """
    Score the ``due`` bets (postponed_bets) again on today's ratings and
    form, replacing their pick and probabilities. Runs every day until
    kick-off, so the last one counts. Returns how many were scored.
    """

    results = predict_round(
        due[["Div", "Gameweek", "Date", "Time", "HomeTeam", "AwayTeam"]],
        trained, source_name="Bets.csv",
    )

    bets = add_missing_columns(pd.read_csv(bets_path))
    probs = list(PROB_COLUMNS.values())

    for i, (_, new) in zip(due.index, results.iterrows()):
        old = bets.loc[i]
        print(
            f"{old['Div']}: {old['HomeTeam']} v {old['AwayTeam']} (GW{old['Gameweek']:g}, now "
            f"{old['Date']}) predicted again: {old['PredictedResult']} "
            f"{'/'.join(f'{old[c]:.1f}' for c in probs)} -> {new['Prediction']} "
            f"{'/'.join(f'{new[c]:.1f}' for c in probs)}"
        )
        bets.loc[i, "PredictedResult"] = new["Prediction"]
        for column in probs:
            bets.loc[i, column] = round(float(new[column]), 1)

    write_bets(bets, bets_path)

    return len(due)


def print_predictions(results):

    print()
    print("=" * 110)
    print("NEXT GAMEWEEK PREDICTIONS")
    print("=" * 110)

    columns = ["Date", "Time", "HomeTeam", "AwayTeam"]
    if "Gameweek" in results.columns:
        columns = ["Gameweek"] + columns

    print(
        results[
            columns
            + FEATURES
            + ["Prediction", "HomeProb", "DrawProb", "AwayProb"]
        ].to_string(index=False)
    )


if __name__ == "__main__":

    results = predict_next_matches()
    add_bets(
        results[
            [c for c in ["Div"] if c in results.columns]
            + ["Gameweek", "Date", "Time", "HomeTeam", "AwayTeam", "Prediction"]
            + list(PROB_COLUMNS.values())
        ]
    )
    print_predictions(results)

