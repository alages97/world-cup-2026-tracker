# World Cup Match Analyzer

Dependency-free Python tool for browsing FIFA World Cup Polymarket match markets and inspecting one fixture at a time.

## What it uses

- **Odds:** Polymarket Gamma API, `series_slug=soccer-fifwc`.
- **Team strength:** World Football Elo live TSV files from `eloratings.net`.
- **Recent form:** each team’s last completed matches from Elo team-history TSVs.

The script does not recommend bets. It is an individual match analyzer: market odds, Elo rank/rating, last-10 recent form, opponent Elo, goal averages, and liquidity context.

## Local UI

```bash
cd /Users/alages/Documents/world-cup-ev
python3 world_cup_analyzer.py --serve
```

Open:

```text
http://127.0.0.1:8765
```

The homepage lists upcoming World Cup games. Click any match to see the individual match page.

## CLI Usage

List upcoming games:

```bash
python3 world_cup_analyzer.py --days 7
```

Analyze a specific Polymarket match slug:

```bash
python3 world_cup_analyzer.py --slug fifwc-hai-sco-2026-06-13
```

Use more/less recent form. Default is `10`:

```bash
python3 world_cup_analyzer.py --slug fifwc-hai-sco-2026-06-13 --form-matches 8
```

Write upcoming games to CSV:

```bash
python3 world_cup_analyzer.py --days 14 --output data/output/world_cup_matches.csv
```
