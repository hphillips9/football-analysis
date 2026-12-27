# Player profiling plan (Phase 10)

Goal: move from teams to players. Three products, one experiment, then a website feature:

1. **Market value model**: predict a player's market value from what he does on the pitch.
2. **Transfer fee model**: predict what a club will actually pay.
3. **Player ratings**: rank players against each other, fairly across positions and leagues.
4. **Feed players into match predictions**: test whether squad or lineup strength lowers log loss.
5. **Player pages** on the site, for current players in the 7 leagues.

Written 2026-12-11, rewritten 2026-12-27. You build it; this doc says where the data is, the order to do things in, and the traps to avoid.

**What changed on 2026-12-27**
- **FotMob is out.** Its terms forbid scraping and bulk retrieval without written consent. No new FotMob collection.
- **Transfermarkt data comes first, on its own.** One dataset is enough for a first value model, with no ID matching.
- **API-Football comes later**, to test whether richer stats help. Its free plan appears to stop at 24-25.

---

## 1. Data sources

| Need | Source | Status |
|---|---|---|
| Market values, transfers, appearances, lineups, match events | **transfermarkt-datasets** ([GitHub](https://github.com/dcaribou/transfermarkt-datasets), also on Kaggle as `davidcariboo/player-scores`) | Main source. Start here |
| Richer player stats (shots, passes, tackles, duels, dribbles) | **API-Football** | Step 4. Limits below |
| Event data, for learning xT/VAEP | **StatsBomb open data** ([GitHub](https://github.com/statsbomb/open-data)) | Optional. Selected competitions only |
| League and club strength | Your own Elo, `src/elo.py` | Already built |

**Not using:** FotMob (terms), or scraping Transfermarkt yourself (terms, and it blocks bots). The `soccerdata` package wraps several scraped sites, FotMob included. Installing it doesn't give you permission, so read a site's terms before using it that way.

### Transfermarkt dataset
Tables you'll use: `players`, `player_valuations`, `appearances`, `games`, `clubs`, `transfers`, `game_lineups`, `game_events` (goals, cards, substitutions).

**Is it still updated?** Our earlier check found it frozen at July 2026, but its README says it refreshes weekly. Settle this in P10-01 from the newest date in each table. If it is frozen, it's fine for training and backtests but can't give current values or squads.

### API-Football limits (checked 2026-12-27)

| | Free plan | Confidence |
|---|---|---|
| Seasons | 22-23, 23-24, 24-25 (their `season` = 2022 to 2024) | Developer reports only |
| Requests | 100 a day | API-Football's own guide |
| `/players` | First 3 pages per query, 20 players a page | API-Football's own guides |

Their pricing and docs pages couldn't be read, so confirm the seasons with a real key before writing the fetcher.

- **Query by team, not league.** Three pages is 60 players: enough for a squad, not a league.
- **Fail loudly.** A blocked season reportedly returns HTTP 200 with an error and no data. Check the `errors` field on every response.
- **Cost, 7 leagues (132 teams), estimated:** season totals for all 3 seasons are about 800-1,200 requests, or 8-12 days. Per-match stats are about 2,400 requests per season, or about 24 days. Use season totals.
- **Paid plan:** reported at about $19 a month for 7,500 requests a day. Only needed for 25-26 onwards.
- **Unknown:** whether it has player xG, and whether you may store the data or show it on a public site.

---

## 2. Order of work

Ticket numbers are unchanged from the first version, so they no longer run in order.

| Step | Ticket | What | Done when |
|---|---|---|---|
| 1 | **P10-01** | Download transfermarkt-datasets and explore it in a notebook | You know the leagues and seasons covered, the newest date in each table, how often values update, and how complete `appearances` is for the 7 leagues |
| 2 | **P10-04** | Feature table from Transfermarkt data alone | One row per valuation, using only data from before its date |
| 2 | **P10-05** | Market value model v1 (§3) | Compared with "last value carried forward" on a held-out season |
| 3 | **P10-09a** | Squad value in the match model (§5) | A result with a CI against the current model |
| 4 | **P10-02** | API-Football season totals: confirm limits, then fetch | 3 seasons for 7 leagues cached on disk |
| 4 | **P10-03** | ID linking: `player_ids.csv` and a coverage report | Over 95% of minutes linked |
| 4 | **P10-05b** | Value model v2: v1 plus API-Football stats | You know whether the extra stats beat v1 on the same rows |
| 5 | **P10-06** | Transfer fee model (§3) | Compared with "fee = market value" |
| 6 | **P10-07** | Ratings v1: percentiles (§4) | A sensible top 20 per position |
| 6 | **P10-08** | Ratings v2: plus-minus (§4) | Compared with v1 at predicting next season's team goal difference |
| 7 | **P10-09b** | Expected-XI and actual-XI features (§5) | A result with a CI against the current model |
| 8 | **P10-10** | Website player pages (§6) | Blocked until there is a source for current players |

**Decision points**
- **After step 2:** if v1 can't beat the carried-forward value, find out why before collecting more data.
- **Before step 4:** if a key shows the free seasons are different, rework the test in §3.
- **After P10-05b:** pay for API-Football only if the extra stats clearly help, or if you want current-season player pages.

---

## 3. Market value and transfer fee models

### Market value v1 (Transfermarkt only)
- **Target:** `log(market_value)`. Values are heavily skewed, so always model the log.
- **Row:** one per valuation date. Features use only data **before** that date.
- **Features:**
  - Age, age², position group
  - Minutes over the last 365 days, and the share of available minutes
  - Goals and assists per 90, shrunk for small samples (T4)
  - Previous valuation, the one before it, and days since
  - League strength and club Elo from `src/elo.py`, as of the date. Clubs outside your leagues won't have a rating, so decide how to handle them
- **Model:** linear regression on the log target, then `HistGradientBoostingRegressor` (scikit-learn is already installed).
- **Validation:** split by **time**: train up to 23-24, tune on 24-25, test once on 25-26. Move these back if P10-01 shows the data ends earlier.
- **Baselines to beat:** (a) the last valuation carried forward, (b) the last valuation × an age curve.
- **Report:** MAE on the log scale and the median absolute % error.

Build **two versions**. With the previous valuation, the model predicts how a value will *change*. Without it, the model says what a player's output is *worth*, and that is the one whose residuals point to "undervalued" players. Expect the second to have a much larger error.

**Honest framing:** Transfermarkt values are crowd opinion, not prices. A good model predicts the crowd.

### Market value v2 (adds API-Football)
Only three seasons are free, so this is a small test:
- Season totals can only be used for valuations dated **after that season ended**. A 23-24 total includes matches a January 2024 valuation couldn't know about.
- Train on valuations following 22-23 and 23-24, test on those following 24-25.
- Score v1 and v2 on **the same rows**, with v1 retrained on the same smaller set. Otherwise you're measuring the sample, not the stats.

### Transfer fees
- Keep permanent moves with a disclosed fee over €0. Loans, free transfers and undisclosed fees go out.
- **Target:** `log(fee)`. The strongest feature will be `log(market value just before the move)`. Add age, position, buying and selling league/club Elo, and the window (summer/winter).
- Keep the model simple (linear or a small GBM), and split by time.
- **Baseline:** fee = market value.

---

## 4. Player ratings

1. **Percentile profiles (v1).** Per-90 stats, minimum about 900 minutes, compared within a position group and adjusted for league strength. Transfermarkt alone only gives goals, assists, cards and minutes, which says little about defenders. API-Football makes this useful, for 22-23 to 24-25.
2. **Plus-minus / RAPM (v2).** For each stretch between substitutions, the target is goal difference per 90, with +1 for each home player on the pitch and -1 for each away player. Fit a **ridge regression**. Lineups and substitution minutes come from `game_lineups` and `game_events`.
   The first version of this plan used xG difference, which needed FotMob. Goals are much noisier, so pool 3 or more seasons, regularise strongly, and don't trust small differences.
3. **Event-based value (v3, optional).** VAEP or xT with `socceraction` on StatsBomb open data. For learning only: it doesn't cover your leagues.

**How to check a rating:** sum the ratings of each team's expected XI before a season, and see how well that predicts its goal difference and points. Compare v1, v2 and plain squad value.

---

## 5. Using players in the match predictions

Test against the current model with the walk-forward and paired bootstrap in `src/evaluate.py`. The Phase 9 model lab (`src/model_lab.py`) is on the `betting-research` branch, not on `main`.

**P10-09a, cheap version (step 3)**
- **Squad market value** (top 18, log), home minus away. It needs club names matched to `team_names.csv`, but no player ID linking.
- Work out each squad from `appearances` up to the match date, not from today's `current_club`.

**P10-09b, later (step 7)**
- **Expected-XI value or rating:** the 11 players with the most minutes in recent matches.
- **Actual-XI minus expected-XI:** how weakened a team is today. It catches rotation and injuries, which Elo and form can't see. It needs lineups about an hour before kickoff (T5).

**Watch**
- Use the valuation and rating **as of the match date**, never a later one.
- Form and Elo already carry most of the team-strength signal. The question is what players add **on top**, so expect a small gain at best from squad value.
- If the Transfermarkt data is frozen, these are research results. Going live needs a current source of squads and values.

---

## 6. Player pages

- **Scope (decided 2026-12-14):** current players in the 7 leagues only, not full history.
- **Hosting:** stay on GitHub Pages, at about 50 KB a page.
- **Blocked on data:** needs current squads and stats. The options are the API-Football paid plan or, if P10-01 shows it still updates, the Transfermarkt dataset.
- **Check the source's terms** on public display before building anything.

---

## 7. Where things go

Same repo. Explore in notebooks, then move code to `src/players/` once it works and you need to reuse it.

```
notebooks/players/
    01_explore_transfermarkt.ipynb
    02_value_model.ipynb
src/players/
    load_transfermarkt.py
    player_features.py
    value_model.py
    fetch_api_football.py            step 4
    link_ids.py                      step 4
    ratings.py                       step 6
data/raw/players/                    not in git
    transfermarkt/<download-date>/*.csv
    api_football/<Div>/<season>/     step 4
data/processed/players/              not in git
data/reference/player_ids.csv        in git, step 4
tests/players/
requirements-players.txt
```

- **Gitignore `data/raw/players/` and `data/processed/players/` before downloading anything.**
- **`player_features.py`, not `features.py`:** `src/features.py` exists, and the same name could make Python import the wrong one.
- **Player packages go in `requirements-players.txt`.** The daily update installs everything in `requirements.txt`.
- **Keep it out of `run_week.py`**, so it can't break the daily predictions.
- **API key:** in an environment variable, never in the code or in git.

### Linking IDs (step 4)
- `player_ids.csv` columns: `tm_id, api_football_id, name, dob`.
- Match on **name + date of birth + club that season**, with fuzzy name matching (`rapidfuzz`), then fix the leftovers by hand.
- Add Transfermarkt and API-Football club spellings to `team_names.csv` as new columns.
- Report the share of minutes linked in each league-season. Aim for over 95% before modelling.

---

## 8. Traps

- **T1 Survivorship:** check that players who retired or left these leagues are still in the dataset.
- **T2 Look-ahead:** current club, position and contract expiry in `players` are today's values. Don't use club or contract for old rows. Position is a smaller risk, but it is still today's.
- **T3 Contract history:** there is no free history of contract expiry. Leave it out of backtests.
- **T4 Small minutes:** per-90 stats from 200 minutes are noise. Shrink them toward the position mean, or set a minutes floor.
- **T5 Lineup timing:** the daily run happens at 08:00 UTC, before lineups are announced. Actual-XI features need a run about 60 minutes before kickoff, or stay research only.
- **T6 API manners:** cache every raw response, make the fetcher resumable, stay under the daily limit, and never request the same thing twice.
- **T7 Repeated players:** the same player appears in many rows, so errors aren't independent. Bootstrap by player, not by row, and use `GroupKFold` by player when tuning.

---

## 9. Learning resources
- `socceraction` docs and the VAEP paper (Decroos et al., 2019)
- RAPM: search "regularized adjusted plus-minus soccer". The basketball write-ups explain the idea well
- Friends of Tracking (YouTube): free lectures on xT, VAEP and player recruitment
