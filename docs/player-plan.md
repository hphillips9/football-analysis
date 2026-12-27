# Player profiling plan (Phase 10)

Goal: move from teams to players. Three products, then one experiment:

1. **Market value model**: predict a player's market value from what he does on the pitch.
2. **Transfer fee model**: predict what a club will actually pay.
3. **Player ratings**: rank players against each other, fairly across positions and leagues.
4. **Feed players into match predictions**: test whether lineup or squad strength lowers log loss in the Phase 9 lab.

Written 2026-12-11. You build it; this doc says where the data is, the order to do things in, and the traps to avoid.

---

## 1. Data sources

### What you need, and where to get it

| Need | Best free source | Notes |
|---|---|---|
| Market values (history) | **transfermarkt-datasets** (github.com/dcaribou/transfermarkt-datasets, also on Kaggle as `davidcariboo/player-scores`) | Clean CSVs, refreshed weekly: `players`, `player_valuations`, `transfers`, `appearances`, `game_lineups`, `games`, `clubs`. Start here. Don't scrape Transfermarkt yourself: its terms forbid it and it blocks bots. |
| Transfer fees | Same dataset (`transfers.csv`) | Loans, free transfers and undisclosed fees are mixed in. Filter them out (see §3). |
| Per-match player stats + lineups | **FotMob** `matchDetails`, which you already call | The same response you use for xG has lineups, minutes, player ratings, shots, xG/xA per player. You already have a polite, resumable backfill (P9-03), so this is the cheapest new data you can get. |
| Season xG/xA per player | **Understat** (top 5 + RFPL, from 14-15) | `soccerdata` or the `understat` package. Good for cross-checking FotMob. |
| Event data (for advanced ratings) | **StatsBomb open data** (github.com/statsbomb/open-data) | Free, but only selected competitions and seasons. Use it to *learn* VAEP/xT, not as your main feed. |
| Rating baseline / wages | **SoFIFA** (EA FC ratings) via `soccerdata` | A useful "what the crowd thinks" benchmark for your own ratings. |
| Contract expiry | Transfermarkt dataset (`players.contract_expiration_date`) | It is the current value only, not history. See trap T3. |
| Lineups before kickoff | football-data.org / API-Football (100 req/day free) | Only needed if you want predicted XIs in the live pipeline (§5). |

Check before relying on it: **FBref** used to be the go-to for advanced per-90 stats, but it lost its Opta advanced data in early 2026. Treat it as basic stats only, or skip it.

The **`soccerdata`** Python package (probberechts/soccerdata) wraps most of these (Understat, FotMob, SoFIFA, ClubElo, WhoScored). It caches locally and is worth installing.

### Joining the sources

This is most of the work. Every source has its own player IDs and team names.

- Make `data/reference/player_ids.csv` with columns `tm_id, fotmob_id, understat_id, name, dob`. Match on **name + date of birth + current club**, using fuzzy name matching (`rapidfuzz`), and fix the leftovers by hand.
- Join clubs through your existing `team_names.csv` and add aliases for the Transfermarkt and FotMob spellings.
- Write a coverage test in the style of P9-03: what share of minutes in each league-season links to a `tm_id`. Aim for over 95% before modelling.

### Suggested layout
```
data/raw/players/transfermarkt/<snapshot-date>/*.csv
data/raw/players/fotmob/<Div>/<season>/<match_id>.json   (or extend the existing cache)
data/processed/players/player_match.parquet   one row per player per match
data/processed/players/player_season.parquet  one row per player per season per club
src/players/   fetch_tm.py, fetch_fotmob_players.py, link_ids.py, features.py, value_model.py, ratings.py
```

---

## 2. Milestones

| Ticket | What | Done when |
|---|---|---|
| **P10-01** | Download transfermarkt-datasets, look around in a notebook | You know the row counts, the leagues and seasons covered, and how often valuations update (about twice a season per player) |
| **P10-02** | Pull per-player match data out of your FotMob cache (and fetch what's missing) | `player_match.parquet` for 7 leagues, 15-16 onwards |
| **P10-03** | ID linking: `player_ids.csv` and a coverage report | Over 95% of minutes linked |
| **P10-04** | Build the player-season feature table | Per-90 stats, minutes share, age, position, league strength |
| **P10-05** | Market value model (§3) | Beats the "last value carried forward" baseline on a held-out season |
| **P10-06** | Transfer fee model (§3) | Beats "fee = market value" |
| **P10-07** | Player ratings v1: percentiles (§4) | A sensible top 20 per position |
| **P10-08** | Player ratings v2: plus-minus (§4) | Beats v1 at predicting next season's team xG difference |
| **P10-09** | Squad/lineup features in the match model lab (§5) | Variant-log entry with a CI against the current baseline |
| **P10-10** | Website: player pages | Optional, after P10-09 |

Do P10-09's cheap version (squad market value) **early**, straight after P10-01. It needs no ID linking, and it tells you fast whether players help predictions at all.

---

## 3. Market value and transfer fee models

### Market value
- **Target:** `log(market_value)`. Values are heavily skewed, so always model the log.
- **Row:** one per valuation date. Features use only data **before** that date.
- **Features:**
  - Age, age², position group (GK/CB/FB/CM/AM/W/ST)
  - Minutes share last season and this season (playing time drives value most)
  - Per-90: npxG, xA, shots, key passes, progressive actions, tackles + interceptions (by position)
  - **League strength:** your shared-scale Elo from `src/elo.py` (league average). This is your edge over most hobby models.
  - Club Elo (players at big clubs are valued higher)
  - International caps, previous valuation, change since last valuation
  - Years left on contract (see T3)
- **Model:** start with linear regression on the log target, then try LightGBM/`HistGradientBoostingRegressor`.
- **Validation:** split by **time** (train ≤ 22-23, test 23-24), and keep a player's rows on one side only when tuning (`GroupKFold` by player).
- **Baselines you must beat:** (a) the last valuation carried forward, (b) the last valuation × an age curve. Report MAE on the log scale (≈ typical % error) and the median absolute % error.
- **Honest framing:** Transfermarkt values are crowd opinion, not prices. A good model predicts the crowd. The interesting output is the **residual**: players your model rates far above their TM value are "undervalued".

### Transfer fees
- Filter to permanent moves with a disclosed fee over €0. Loans, free transfers and swap deals go out.
- **Target:** `log(fee)`. Your strongest feature will be `log(market value at the time of the move)`. Add contract years left, age, buying league/club Elo, selling league/club Elo, and the transfer window (summer/winter).
- You'll have a few thousand rows, so keep the model simple (linear or a small GBM).
- **Baseline:** fee = market value. Expect the model to learn that clubs in rich leagues pay a premium and that short contracts cut the price.

---

## 4. Player ratings ("how do players rank")

Build it in three steps, each more ambitious than the last:

1. **Percentile profiles (v1).** Per-90 stats, minimum about 900 minutes, compared within the same position group. Adjust for league with a multiplier from your Elo: a striker's npxG/90 in N1 is worth less than in E0. Gives radar charts and "similar players" (cosine similarity on the standardised stat vector). Easy and good for the website.
2. **Plus-minus / RAPM (v2).** For each stretch of a match between substitutions, the target is the xG difference per 90, and the features are +1 for each home player on the pitch and −1 for each away player. Fit a **ridge regression**, so each player's coefficient is their contribution to xG difference. Needs the lineups and substitution minutes from FotMob. It is noisy per season, so pool 2-3 seasons and use the regularisation strength from CV. It works across positions and catches defenders and midfielders that box-score stats miss.
3. **Event-based value (v3, optional).** VAEP or xT using the `socceraction` package on StatsBomb open data. Good for learning, but you can't run it on all 7 leagues for free.

**How to check a rating is good:** sum the ratings of each team's expected XI before the season, and see how well that predicts the team's xG difference and points that season. Compare v1, v2, and plain squad market value. That's the honest test, and it leads straight into §5.

---

## 5. Using players in the match predictions

This is the payoff. Run it in the Phase 9 lab against the current baseline, with the same tune seasons and CI method.

Candidate features, cheapest first:
1. **Squad market value** (sum or top 18, log), home minus away. Transfermarkt squad value is known to predict well on its own. It needs no lineups.
2. **Expected-XI value or rating:** the 11 players with the most minutes in the last N matches.
3. **Actual-XI rating** minus expected-XI rating, i.e. "how weakened is this team today". This catches rotation and injuries, which Elo and form can't see. It is probably the biggest gain, but it needs lineups about an hour before kickoff, so it only works if the live pipeline runs after lineups come out (see T5).

Watch:
- **Leakage:** use the valuation and rating **as of the match date**. Never a later one.
- Your form and Elo already carry most of the team-strength signal. The question is whether players add anything **on top**. Expect a small gain from (1), and a real gain from (3) only if lineups are known.
- Compare with the market as well. Bookmakers price lineups in, so (3) is where you could close part of the log-loss gap with the market.

---

## 6. Traps

- **T1 Survivorship:** the dataset is weighted toward players who are still active. Check that players who retired or dropped out of the leagues are still in it.
- **T2 Look-ahead:** "current club", "position" and "contract expiry" in `players.csv` are today's values. Don't use them for 2018 rows.
- **T3 Contract history:** there is no free history of contract expiry. Use it only for recent rows, or leave it out of backtests.
- **T4 Small minutes:** per-90 stats from 200 minutes are noise. Shrink them toward the position mean (empirical Bayes) or set a minutes floor.
- **T5 Lineup timing:** your daily run happens before lineups are announced. Actual-XI features need a run about 60 minutes before kickoff, or must stay a research-only result.
- **T6 Scraping manners:** keep the P9-03 rules: one request at a time, ≥1 s between requests, back off on 429, cache everything, rerun from the cache.

---

## 7. Learning resources
- `soccerdata` docs: one interface for most of the sources above
- `socceraction` docs + the VAEP paper (Decroos et al., 2019)
- RAPM in football: search "regularized adjusted plus-minus soccer", and the basketball RAPM write-ups explain the idea well
- Friends of Tracking (YouTube): free lectures on xT, VAEP, pitch control and player recruitment
