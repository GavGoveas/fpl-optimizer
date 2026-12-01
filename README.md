# FPL Optimizer

FPL Optimizer builds a validated Fantasy Premier League recommendation for a
manager's current or upcoming gameweek and sends it to Telegram.

## Features

- Uses the official FPL API for manager picks, current prices, fixtures, player
  history, availability, chip rules, and free-transfer limits.
- Reconstructs missing pick purchase prices from official transfer records and
  FPL season-start price changes.
- If target-gameweek picks are not yet published, uses the latest published
  non-Free-Hit squad and labels the source gameweek in the recommendation.
- Enriches player statistics with FBRef, Understat, and SportMonks when those
  sources are available. SportMonks xG is used only when returned by the
  account; it discovers the active EPL season and fetches that season's team
  squads instead of scanning the global player list. No xA is inferred from
  assists. Optional Odds API scorer markets and RSS/Gemini availability
  analysis are included when configured.
- Produces multi-gameweek estimates from FPL minutes, points, and expected-goal
  history, with available FBRef/Understat rates and opponent xGA. FPL's
  official expected points, xG, and xA remain the fallback when optional feeds
  are unavailable.
- When no independent player-stat feed supplies usable player data, uses the
  best available free-transfer plan and withholds point hits based only on
  single-gameweek FPL projections. Any withheld hit estimate is labeled as
  model-only and is not included in the recommended squad.
- Evaluates chips independently, then schedules available uses within the
  active chip windows from the FPL API. The schedule allows at most one chip
  per gameweek and is withheld when per-gameweek forecasts do not cover the
  remaining active windows through expiry. Wildcard gains cover the configured
  multi-gameweek horizon; other chip gains cover one gameweek. Future plans use
  the current squad, so later transfers and interactions between chips are not
  modeled. There is no fixed 4-point cutoff.
- Reports provider failures instead of substituting synthetic player data.

## Setup

Install dependencies and configure environment values from `.env.example`:

```powershell
python -m pip install -r requirements.txt
```

`FPL_MANAGER_ID`, `TELEGRAM_BOT_TOKEN`, and `TELEGRAM_CHAT_ID` are required for
delivery. `ODDS_API_KEY`, `GEMINI_API_KEY`, `SOCCERDATA_API_KEY`, and
`SPORTMONKS_API_TOKEN` are optional enrichment credentials. SportMonks documents
player xG as requiring an xG add-on; a token without xG coverage will be reported
as unavailable for scoring projections rather than treated as usable data.

## Run

To build and send a recommendation locally:

```powershell
python -m src.run_recommendation
```

To run it in GitHub Actions, configure the required values as repository
secrets, open the repository's **Actions** tab, select **Friday FPL
recommendation**, and choose **Run workflow**. The scheduled run is Friday at
19:00 India Standard Time.

Understat and FBRef availability depends on their upstream services. FBRef may
deny automated requests, and Understat may return an unavailable page instead
of data. These failures are reported; the workflow continues using available
FPL data and does not treat missing provider data as present. Public FotMob and
SofaScore endpoints returned HTTP 404 and 403 respectively in live checks,
and the Premier League public stats endpoint did not return player xG/xA data;
these are not treated as verified substitutes.
