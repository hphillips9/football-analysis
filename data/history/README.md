# Older results, for testing the Champions League model

Research data only: the daily pipeline doesn't read this folder.

| File | Source |
| --- | --- |
| `cl_results_11-12_to_18-19.csv` | [openfootball/champions-league](https://github.com/openfootball/champions-league) (CC0). `FTHG`/`FTAG`/`FTR` are the 90-minute score |
| `league_results_10-11_to_16-17.csv` | [football-data.co.uk](https://www.football-data.co.uk/), the 7 leagues. 17-18 on is in `data/raw/warmup` |
| `uefa_country_coefficients_11-12_to_18-19.csv` | [kassiesa.net](https://kassiesa.net/uefa/), as each season kicked off |

Club names are the pipeline's own. Away goals counted in every season here
(scrapped from 21-22). The COVID seasons 19-20 and 20-21 are left out.

## Does this history improve the current model? (2026-12-27)

Walk-forward over 736 CL matches, 22-23 to 26-27. Change in log loss against
the current model (0.9232), with a bootstrap 95% interval; negative is better.

| Setup | All 736 | 148 knockout matches |
| --- | --- | --- |
| Older results in the ratings only | -0.0030 (-0.0059, -0.0003) | -0.0044 (-0.0099, +0.0005) |
| Ratings + older CL matches in training (main test) | -0.0023 (-0.0077, +0.0034) | -0.0125 (-0.0274, +0.0020) |
| As above, without the old second legs | -0.0015 (-0.0072, +0.0038) | -0.0136 (-0.0273, -0.0001) |

Not adopted: the main test's interval includes zero.

## Does the first-leg score help, learned from CL ties only? (2026-12-27)

The home side's first-leg lead (capped at 3 goals), with separate terms for the
CL and for the EL/ECL. Base is the current model trained on the older seasons
too. Change in second-leg log loss, with a bootstrap 95% interval; negative is
better.

| Setup | 72 second legs, 22-23 to 25-26 | 70 second legs, 14-15 to 18-19 |
| --- | --- | --- |
| Lead, all seasons (main test) | +0.064 (+0.017, +0.114) | -0.010 (-0.072, +0.053) |
| Lead, no away-goals second legs | +0.123 (+0.060, +0.197) | n/a |
| Ahead/behind only, all seasons | +0.066 (+0.019, +0.114) | -0.005 (-0.057, +0.046) |

Not adopted: worse on recent ties in every version.

## Do rest days help? (2026-12-27)

Days since each side's last league or European match, capped between 2 and 7.
Domestic cups aren't on file, so some sides look more rested than they were.
Only counted when both clubs are in the 7 leagues (425 of the 736 matches);
zero otherwise. Change in log loss over all 736 CL matches, 22-23 to 26-27,
with a bootstrap 95% interval; negative is better.

| Setup | Current model | Current model + older seasons |
| --- | --- | --- |
| Difference in rest days (main test) | +0.0030 (+0.0005, +0.0055) | +0.0006 (-0.0019, +0.0031) |
| Either side on 3 days or fewer | +0.0036 (-0.0015, +0.0088) | +0.0009 (-0.0010, +0.0029) |
| Difference in matches in the last 14 days | +0.0020 (-0.0011, +0.0052) | +0.0011 (-0.0009, +0.0032) |

Not adopted: no version improves either model.
