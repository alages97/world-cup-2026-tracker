#!/usr/bin/env python3
from __future__ import annotations

import argparse
import csv
import html
import json
import math
import sys
import time
import unicodedata
import urllib.parse
import urllib.request
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any


POLYMARKET_EVENTS_URL = "https://gamma-api.polymarket.com/events"
ELO_BASE_URL = "https://www.eloratings.net"
CACHE_DIR = Path(__file__).with_name("data") / "cache"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0 Safari/537.36"
)

ALIASES = {
    "Bosnia": "Bosnia and Herzegovina",
    "Bosnia-Herzegovina": "Bosnia and Herzegovina",
    "Cabo Verde": "Cape Verde",
    "Congo DR": "DR Congo",
    "Curacao": "Curaçao",
    "Czech Republic": "Czechia",
    "Ivory Coast": "Côte d'Ivoire",
    "IR Iran": "Iran",
    "Korea Republic": "South Korea",
    "South Korea": "South Korea",
    "Türkiye": "Turkey",
    "USA": "United States",
    "US": "United States",
}

_WARNED: set[str] = set()


class UpstreamFetchError(RuntimeError):
    pass


@dataclass(frozen=True)
class TeamElo:
    code: str
    name: str
    page_name: str
    rank: int
    rating: float
    rating_change: float
    rating_3m_change: float
    rating_6m_change: float
    rating_1y_change: float


@dataclass(frozen=True)
class MatchRecord:
    date: str
    tournament: str
    home: str
    away: str
    score: str
    result: str
    opponent: str
    opponent_elo: float
    opponent_rank: int
    team_elo: float
    team_rank: int
    elo_delta: float


@dataclass(frozen=True)
class MoneylineOutcome:
    event_slug: str
    event_title: str
    start_time: str
    team_home: str
    team_away: str
    outcome: str
    market_slug: str
    question: str
    price: float
    best_bid: float
    best_ask: float
    price_source: str
    liquidity: float
    volume_24h: float


def warn_once(key: str, message: str) -> None:
    if key in _WARNED:
        return
    _WARNED.add(key)
    print(f"warning: {message}", file=sys.stderr)


def cache_path_for_url(url: str) -> Path | None:
    prefix = f"{ELO_BASE_URL}/"
    if not url.startswith(prefix):
        return None
    cache_name = urllib.parse.quote(url.removeprefix(prefix), safe="._-")
    return CACHE_DIR / cache_name


def read_cached_text(url: str) -> str | None:
    path = cache_path_for_url(url)
    if path is None or not path.exists():
        return None
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        warn_once(f"cache-read:{path}", f"could not read cached {url}: {exc}")
        return None


def write_cached_text(url: str, text: str) -> None:
    path = cache_path_for_url(url)
    if path is None:
        return
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    except OSError as exc:
        warn_once(f"cache-write:{path}", f"could not cache {url}: {exc}")


def http_text(url: str, timeout: float = 25, retries: int = 2) -> str:
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
    last_exc: Exception | None = None
    for attempt in range(retries + 1):
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                text = response.read().decode("utf-8", errors="replace")
            write_cached_text(url, text)
            return text
        except Exception as exc:
            last_exc = exc
            if attempt < retries:
                time.sleep(0.35 * (attempt + 1))

    cached = read_cached_text(url)
    if cached is not None:
        warn_once(f"cache-fallback:{url}", f"using cached data for {url}: {last_exc}")
        return cached

    raise UpstreamFetchError(f"failed to fetch {url}: {last_exc}") from last_exc


def http_json(url: str, timeout: float = 25) -> Any:
    return json.loads(http_text(url, timeout=timeout))


def parse_float(value: Any, default: float = math.nan) -> float:
    if value is None or value == "":
        return default
    try:
        return float(str(value).replace("−", "-"))
    except (TypeError, ValueError):
        return default


def parse_int(value: Any, default: int = 0) -> int:
    if value is None or value == "":
        return default
    try:
        return int(float(str(value).replace("−", "-")))
    except (TypeError, ValueError):
        return default


def parse_jsonish_list(value: Any) -> list[Any]:
    if isinstance(value, list):
        return value
    if isinstance(value, str):
        try:
            loaded = json.loads(value)
            return loaded if isinstance(loaded, list) else []
        except json.JSONDecodeError:
            return []
    return []


def parse_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    normalized = value.replace("Z", "+00:00")
    try:
        parsed = datetime.fromisoformat(normalized)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.astimezone(timezone.utc)


def display_pct(value: float) -> str:
    if not math.isfinite(value):
        return "n/a"
    return f"{value * 100:.1f}%"


def display_money(value: float) -> str:
    if not math.isfinite(value):
        return "n/a"
    return f"{value:.3f}"


def canonical_team(name: str) -> str:
    cleaned = " ".join(name.replace("\u00a0", " ").split())
    return ALIASES.get(cleaned, cleaned)


@lru_cache(maxsize=1)
def load_team_names() -> tuple[dict[str, str], dict[str, str]]:
    try:
        text = http_text(f"{ELO_BASE_URL}/en.teams.tsv")
    except Exception as exc:
        warn_once("elo-team-names", f"Elo team names unavailable; continuing without them: {exc}")
        return {}, {}

    code_to_name = {}
    canonical_to_page_name = {}
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            raw_name = parts[1]
            canonical = canonical_team(raw_name)
            code_to_name[parts[0]] = canonical
            canonical_to_page_name[canonical] = raw_name
    return code_to_name, canonical_to_page_name


@lru_cache(maxsize=1)
def load_elo_ratings() -> dict[str, TeamElo]:
    code_to_name, canonical_to_page_name = load_team_names()
    try:
        text = http_text(f"{ELO_BASE_URL}/World.tsv")
    except Exception as exc:
        warn_once("elo-ratings", f"Elo ratings unavailable; continuing without ratings: {exc}")
        return {}

    ratings: dict[str, TeamElo] = {}

    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 18:
            continue

        code = parts[2]
        name = canonical_team(code_to_name.get(code, code))
        rating = parse_float(parts[3])
        if not math.isfinite(rating):
            continue

        ratings[name] = TeamElo(
            code=code,
            name=name,
            page_name=canonical_to_page_name.get(name, name),
            rank=parse_int(parts[0]),
            rating=rating,
            rating_change=parse_float(parts[11], 0.0),
            rating_3m_change=parse_float(parts[13], 0.0),
            rating_6m_change=parse_float(parts[15], 0.0),
            rating_1y_change=parse_float(parts[17], 0.0),
        )

    return ratings


def elo_page_slug(page_name: str) -> str:
    normalized = unicodedata.normalize("NFKD", page_name)
    without_accents = "".join(char for char in normalized if not unicodedata.combining(char))
    safe = without_accents.replace(" ", "_")
    return urllib.parse.quote(safe, safe="_-")


def load_recent_matches(team: str, ratings: dict[str, TeamElo], limit: int = 5) -> list[MatchRecord]:
    if not ratings:
        return []

    canonical = canonical_team(team)
    elo = ratings.get(canonical)
    page_name = elo.page_name if elo else canonical
    code_to_name, _ = load_team_names()
    url = f"{ELO_BASE_URL}/{elo_page_slug(page_name)}.tsv"

    try:
        text = http_text(url)
    except Exception:
        return []

    records: list[MatchRecord] = []
    for line in text.splitlines():
        parts = line.split("\t")
        if len(parts) < 16:
            continue

        home = canonical_team(code_to_name.get(parts[3], parts[3]))
        away = canonical_team(code_to_name.get(parts[4], parts[4]))
        home_goals = parse_int(parts[5])
        away_goals = parse_int(parts[6])
        home_delta = parse_float(parts[9], 0.0)
        home_post_elo = parse_float(parts[10])
        away_post_elo = parse_float(parts[11])
        home_pre_elo = home_post_elo - home_delta
        away_pre_elo = away_post_elo + home_delta
        home_rank = parse_int(parts[14])
        away_rank = parse_int(parts[15])

        if home == canonical:
            opponent = away
            opponent_elo = away_pre_elo
            opponent_rank = away_rank
            team_elo = home_pre_elo
            team_rank = home_rank
            elo_delta = home_delta
            goals_for = home_goals
            goals_against = away_goals
        elif away == canonical:
            opponent = home
            opponent_elo = home_pre_elo
            opponent_rank = home_rank
            team_elo = away_pre_elo
            team_rank = away_rank
            elo_delta = -home_delta
            goals_for = away_goals
            goals_against = home_goals
        else:
            continue

        if goals_for > goals_against:
            result = "W"
        elif goals_for == goals_against:
            result = "D"
        else:
            result = "L"

        records.append(
            MatchRecord(
                date=f"{parts[0]}-{parts[1]}-{parts[2]}",
                tournament=parts[7],
                home=home,
                away=away,
                score=f"{home_goals}-{away_goals}",
                result=result,
                opponent=opponent,
                opponent_elo=opponent_elo,
                opponent_rank=opponent_rank,
                team_elo=team_elo,
                team_rank=team_rank,
                elo_delta=elo_delta,
            )
        )

    return records[-limit:]


def polymarket_events(params: dict[str, Any]) -> list[dict[str, Any]]:
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v is not None})
    url = f"{POLYMARKET_EVENTS_URL}?{query}"
    data = http_json(url)
    if not isinstance(data, list):
        raise RuntimeError(f"Unexpected Polymarket response for {url}: {type(data).__name__}")
    return data


def fetch_world_cup_events(args: argparse.Namespace) -> list[dict[str, Any]]:
    if args.slug:
        events = polymarket_events({"slug": args.slug})
        if not events:
            raise RuntimeError(f"No Polymarket event found for slug: {args.slug}")
        return events

    all_events: list[dict[str, Any]] = []
    for offset in range(0, args.max_events, args.page_size):
        page = polymarket_events(
            {
                "limit": args.page_size,
                "offset": offset,
                "active": "true",
                "closed": "false",
                "series_slug": "soccer-fifwc",
            }
        )
        if not page:
            break
        all_events.extend(page)
        if len(page) < args.page_size:
            break
    return all_events


def parse_match_teams(event: dict[str, Any]) -> tuple[str, str] | None:
    teams = event.get("teams")
    if isinstance(teams, list) and len(teams) >= 2:
        names = []
        for team in teams[:2]:
            if isinstance(team, dict):
                names.append(team.get("name") or team.get("title") or team.get("abbreviation"))
            else:
                names.append(str(team))
        if names[0] and names[1]:
            return canonical_team(str(names[0])), canonical_team(str(names[1]))

    title = str(event.get("title") or "")
    if " vs. " in title:
        left, right = title.split(" vs. ", 1)
        return canonical_team(left), canonical_team(right)
    if " vs " in title:
        left, right = title.split(" vs ", 1)
        return canonical_team(left), canonical_team(right)
    return None


def infer_outcome(market: dict[str, Any], home: str, away: str) -> str | None:
    question = str(market.get("question") or "")
    slug = str(market.get("slug") or "")
    sports_type = str(market.get("sportsMarketType") or "")

    if sports_type and sports_type != "moneyline":
        return None

    lower_question = question.lower()
    lower_slug = slug.lower()
    if "draw" in lower_question or lower_slug.endswith("-draw"):
        return "Draw"
    if lower_question.startswith(f"will {home.lower()} win") or slug.endswith(f"-{team_slug(home)}"):
        return home
    if lower_question.startswith(f"will {away.lower()} win") or slug.endswith(f"-{team_slug(away)}"):
        return away

    if " win " in lower_question or lower_question.endswith(" win?"):
        if home.lower() in lower_question:
            return home
        if away.lower() in lower_question:
            return away
    return None


def team_slug(team: str) -> str:
    replacements = {
        "Switzerland": "che",
        "Qatar": "qat",
        "Brazil": "bra",
        "Morocco": "mar",
        "Haiti": "hai",
        "Scotland": "sco",
        "Australia": "aus",
        "Turkey": "tur",
        "Türkiye": "tur",
        "Germany": "ger",
        "Curaçao": "kor",
        "Netherlands": "nld",
        "Japan": "jpn",
        "United States": "usa",
    }
    return replacements.get(team, team.lower()[:3])


def market_yes_price(market: dict[str, Any]) -> tuple[float, float, float, str]:
    best_ask = parse_float(market.get("bestAsk"))
    best_bid = parse_float(market.get("bestBid"))
    last = parse_float(market.get("lastTradePrice"))
    prices = parse_jsonish_list(market.get("outcomePrices"))
    outcome_price = parse_float(prices[0]) if prices else math.nan

    if math.isfinite(best_ask) and best_ask > 0:
        return best_ask, best_bid, best_ask, "bestAsk"
    if math.isfinite(outcome_price) and outcome_price > 0:
        return outcome_price, best_bid, best_ask, "outcomePrices[Yes]"
    if math.isfinite(last) and last > 0:
        return last, best_bid, best_ask, "lastTradePrice"
    return math.nan, best_bid, best_ask, "missing"


def extract_moneyline_outcomes(event: dict[str, Any]) -> list[MoneylineOutcome]:
    teams = parse_match_teams(event)
    if teams is None:
        return []
    home, away = teams

    outcomes: list[MoneylineOutcome] = []
    for market in event.get("markets") or []:
        if not isinstance(market, dict):
            continue

        outcome = infer_outcome(market, home, away)
        if outcome is None:
            continue

        price, best_bid, best_ask, price_source = market_yes_price(market)
        if not math.isfinite(price) or price <= 0 or price >= 1:
            continue

        outcomes.append(
            MoneylineOutcome(
                event_slug=str(event.get("slug") or ""),
                event_title=str(event.get("title") or ""),
                start_time=str(event.get("endDate") or event.get("startTime") or ""),
                team_home=home,
                team_away=away,
                outcome=outcome,
                market_slug=str(market.get("slug") or ""),
                question=str(market.get("question") or ""),
                price=price,
                best_bid=best_bid,
                best_ask=best_ask,
                price_source=price_source,
                liquidity=parse_float(market.get("liquidityNum") or market.get("liquidity"), 0.0),
                volume_24h=parse_float(market.get("volume24hr") or market.get("volume24hrClob"), 0.0),
            )
        )
    return outcomes


def format_rank(value: Any) -> str:
    if value == "" or value is None:
        return "n/a"
    try:
        return f"#{int(value)}"
    except (TypeError, ValueError):
        return "n/a"


def format_rating(value: Any) -> str:
    parsed = parse_float(value)
    if not math.isfinite(parsed):
        return "n/a"
    return f"{parsed:.0f}"


def format_amount(value: Any) -> str:
    parsed = parse_float(value, 0.0)
    if abs(parsed) >= 1_000_000:
        return f"{parsed / 1_000_000:.1f}M"
    if abs(parsed) >= 1_000:
        return f"{parsed / 1_000:.1f}K"
    return f"{parsed:.0f}"


def fmt_price(value: Any) -> str:
    parsed = parse_float(value)
    if not math.isfinite(parsed):
        return "n/a"
    return f"{parsed:.3f}"


def fmt_probability(value: Any) -> str:
    parsed = parse_float(value)
    if not math.isfinite(parsed):
        return "n/a"
    return f"{parsed * 100:.1f}%"


def fmt_average(value: float) -> str:
    if not math.isfinite(value):
        return "n/a"
    return f"{value:.2f}"


def event_start(event: dict[str, Any]) -> datetime | None:
    return parse_dt(event.get("endDate") or event.get("startTime"))


def is_upcoming_event(event: dict[str, Any], args: argparse.Namespace) -> bool:
    start = event_start(event)
    if start is None:
        return True
    now = datetime.now(timezone.utc)
    return now - timedelta(minutes=args.started_grace_minutes) <= start <= now + timedelta(days=args.days)


def outcome_sort_key(outcome: MoneylineOutcome) -> int:
    if outcome.outcome == outcome.team_home:
        return 0
    if outcome.outcome == "Draw":
        return 1
    if outcome.outcome == outcome.team_away:
        return 2
    return 3


def moneyline_for_event(event: dict[str, Any]) -> list[MoneylineOutcome]:
    return sorted(extract_moneyline_outcomes(event), key=outcome_sort_key)


def match_summary(event: dict[str, Any], ratings: dict[str, TeamElo]) -> dict[str, Any] | None:
    teams = parse_match_teams(event)
    if teams is None:
        return None
    home, away = teams
    outcomes = moneyline_for_event(event)
    if not outcomes:
        return None

    prices = {outcome.outcome: outcome.price for outcome in outcomes}
    ask_sum = sum(outcome.price for outcome in outcomes)
    favorite = min(outcomes, key=lambda item: item.price)
    favorite = max(outcomes, key=lambda item: item.price)
    home_elo = ratings.get(home)
    away_elo = ratings.get(away)

    return {
        "event": event,
        "slug": event.get("slug", ""),
        "title": event.get("title", ""),
        "start": event.get("endDate") or event.get("startTime") or "",
        "home": home,
        "away": away,
        "home_elo": home_elo,
        "away_elo": away_elo,
        "outcomes": outcomes,
        "prices": prices,
        "ask_sum": ask_sum,
        "favorite": favorite.outcome,
        "liquidity": sum(outcome.liquidity for outcome in outcomes),
        "volume_24h": sum(outcome.volume_24h for outcome in outcomes),
    }


def fetch_match_summaries(args: argparse.Namespace) -> list[dict[str, Any]]:
    ratings = load_elo_ratings()
    events = fetch_world_cup_events(args)
    summaries = []
    for event in events:
        if not args.slug and not is_upcoming_event(event, args):
            continue
        summary = match_summary(event, ratings)
        if summary is not None:
            summaries.append(summary)
    summaries.sort(key=lambda item: item["start"])
    return summaries


def recent_form_string(matches: list[MatchRecord]) -> str:
    if not matches:
        return "n/a"
    return " ".join(match.result for match in matches)


def team_form_stats(matches: list[MatchRecord]) -> str:
    wins = sum(1 for match in matches if match.result == "W")
    draws = sum(1 for match in matches if match.result == "D")
    losses = sum(1 for match in matches if match.result == "L")
    goals_for, goals_against = team_goal_totals(matches)
    return f"{wins}W-{draws}D-{losses}L, goals {goals_for}-{goals_against}"


def team_goal_totals(matches: list[MatchRecord]) -> tuple[int, int]:
    goals_for = 0
    goals_against = 0
    for match in matches:
        home_goals, away_goals = [parse_int(part) for part in match.score.split("-")]
        if match.home == match.opponent:
            goals_for += away_goals
            goals_against += home_goals
        else:
            goals_for += home_goals
            goals_against += away_goals
    return goals_for, goals_against


def team_goal_averages(matches: list[MatchRecord]) -> tuple[float, float, float]:
    if not matches:
        return math.nan, math.nan, math.nan
    goals_for, goals_against = team_goal_totals(matches)
    count = len(matches)
    avg_for = goals_for / count
    avg_against = goals_against / count
    avg_total = (goals_for + goals_against) / count
    return avg_for, avg_against, avg_total


def result_marker(result: str) -> str:
    return {"W": "W", "D": "D", "L": "L"}.get(result, result)


def result_word(result: str) -> str:
    return {"W": "Win", "D": "Draw", "L": "Loss"}.get(result, result)


def result_class(result: str) -> str:
    return {"W": "win", "D": "draw", "L": "loss"}.get(result, "")


def print_team_card(team: str, ratings: dict[str, TeamElo], limit: int) -> None:
    elo = ratings.get(team)
    matches = load_recent_matches(team, ratings, limit=limit)
    avg_for, avg_against, avg_total = team_goal_averages(matches)
    print(f"{team}")
    print(f"  Elo: {format_rank(elo.rank if elo else '')} / {format_rating(elo.rating if elo else '')}")
    print(f"  Form: {recent_form_string(matches)} | {team_form_stats(matches) if matches else 'n/a'}")
    print(
        f"  Averages: scored {fmt_average(avg_for)}, "
        f"conceded {fmt_average(avg_against)}, total goals {fmt_average(avg_total)}"
    )
    print("  Date        Res   Scoreline                         Opponent                 Opp Elo       ΔElo  Comp")
    print("  " + "-" * 94)

    if not matches:
        print("  recent matches unavailable from Elo history")
        return

    for match in matches:
        match_text = f"{match.home} {match.score} {match.away}"
        opponent_text = f"{match.opponent} {format_rank(match.opponent_rank)}/{match.opponent_elo:.0f}"
        print(
            f"  {match.date:<10}  {result_marker(match.result):<3}   "
            f"{match_text:<33} {opponent_text:<24} {match.elo_delta:+5.0f}  {match.tournament}"
        )


def print_match_report(summary: dict[str, Any], args: argparse.Namespace) -> None:
    ratings = load_elo_ratings()
    home = summary["home"]
    away = summary["away"]
    home_elo = summary["home_elo"]
    away_elo = summary["away_elo"]

    print("World Cup match analyzer")
    print(f"{summary['title']} | {summary['start']} UTC | slug: {summary['slug']}")
    print()
    print("Teams")
    print(f"  {home:<24} Elo {format_rank(home_elo.rank if home_elo else ''):<6} rating {format_rating(home_elo.rating if home_elo else '')}")
    print(f"  {away:<24} Elo {format_rank(away_elo.rank if away_elo else ''):<6} rating {format_rating(away_elo.rating if away_elo else '')}")
    print()
    print("Polymarket moneyline")
    print("  Outcome                 Ask     Bid     Implied   Liquidity   24h Vol   Market")
    print("  " + "-" * 94)
    for outcome in summary["outcomes"]:
        print(
            f"  {outcome.outcome:<22} {fmt_price(outcome.price):>6}  "
            f"{fmt_price(outcome.best_bid):>6}  {fmt_probability(outcome.price):>8}  "
            f"{format_amount(outcome.liquidity):>9}  {format_amount(outcome.volume_24h):>8}   "
            f"{outcome.market_slug}"
        )
    print(f"  Overround / ask sum: {summary['ask_sum']:.3f}")
    print(f"  Market favorite: {summary['favorite']}")
    print()
    print("Recent form")
    print_team_card(home, ratings, args.form_matches)
    print()
    print_team_card(away, ratings, args.form_matches)


def print_upcoming_report(summaries: list[dict[str, Any]], args: argparse.Namespace) -> None:
    if not summaries:
        print("No upcoming World Cup match markets found with the current filters.")
        return

    print("Upcoming World Cup matches")
    print(f"Showing {min(len(summaries), args.limit)} of {len(summaries)} matches. Use --slug for a detailed match report.")
    print()
    print("Start UTC          Match                         Home     Draw     Away     Favorite      Slug")
    print("-" * 112)
    for summary in summaries[: args.limit]:
        home = summary["home"]
        away = summary["away"]
        prices = summary["prices"]
        print(
            f"{summary['start'][:16]:<18} "
            f"{summary['title'][:29]:<29} "
            f"{fmt_price(prices.get(home)):>6}  "
            f"{fmt_price(prices.get('Draw')):>6}  "
            f"{fmt_price(prices.get(away)):>6}  "
            f"{summary['favorite'][:13]:<13} "
            f"{summary['slug']}"
        )


def write_csv(path: Path, summaries: list[dict[str, Any]]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fieldnames = [
        "start",
        "match",
        "slug",
        "home",
        "away",
        "home_price",
        "draw_price",
        "away_price",
        "favorite",
        "home_elo_rank",
        "home_elo_rating",
        "away_elo_rank",
        "away_elo_rating",
        "ask_sum",
        "liquidity",
        "volume_24h",
    ]
    with path.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=fieldnames)
        writer.writeheader()
        for summary in summaries:
            home = summary["home"]
            away = summary["away"]
            prices = summary["prices"]
            home_elo = summary["home_elo"]
            away_elo = summary["away_elo"]
            writer.writerow(
                {
                    "start": summary["start"],
                    "match": summary["title"],
                    "slug": summary["slug"],
                    "home": home,
                    "away": away,
                    "home_price": prices.get(home, ""),
                    "draw_price": prices.get("Draw", ""),
                    "away_price": prices.get(away, ""),
                    "favorite": summary["favorite"],
                    "home_elo_rank": home_elo.rank if home_elo else "",
                    "home_elo_rating": home_elo.rating if home_elo else "",
                    "away_elo_rank": away_elo.rank if away_elo else "",
                    "away_elo_rating": away_elo.rating if away_elo else "",
                    "ask_sum": summary["ask_sum"],
                    "liquidity": summary["liquidity"],
                    "volume_24h": summary["volume_24h"],
                }
            )


def esc(value: Any) -> str:
    return html.escape(str(value), quote=True)


def html_page(title: str, body: str) -> str:
    return f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>{esc(title)}</title>
  <style>
    :root {{ color-scheme: dark; --bg:#0c1116; --card:#151c24; --card2:#101820; --muted:#9aa7b4; --line:#293443; --text:#eef4fb; --accent:#65d6ad; --green:#4ade80; --yellow:#facc15; --red:#fb7185; }}
    body {{ margin:0; font-family:-apple-system,BlinkMacSystemFont,Segoe UI,Roboto,sans-serif; background:var(--bg); color:var(--text); }}
    a {{ color:var(--accent); text-decoration:none; }}
    .wrap {{ max-width:1480px; margin:0 auto; padding:28px 34px; }}
    .top {{ display:flex; align-items:flex-start; justify-content:space-between; gap:16px; margin-bottom:20px; }}
    .muted {{ color:var(--muted); }}
    .card {{ background:var(--card); border:1px solid var(--line); border-radius:16px; padding:18px; margin:14px 0; }}
    .card h2 {{ margin:0 0 12px; }}
    .notice {{ background:#221f17; border:1px solid #5b4b22; color:#f8df8a; border-radius:10px; padding:10px 12px; margin:0 0 14px; }}
    .team-head {{ display:flex; justify-content:space-between; gap:16px; align-items:flex-start; margin-bottom:14px; }}
    .team-title {{ font-size:22px; font-weight:700; margin:0 0 4px; }}
    .stats {{ display:grid; grid-template-columns:repeat(3,minmax(0,1fr)); gap:10px; margin:12px 0 14px; }}
    .stat {{ background:var(--card2); border:1px solid var(--line); border-radius:12px; padding:10px; }}
    .stat-label {{ color:var(--muted); font-size:12px; margin-bottom:3px; }}
    .stat-value {{ font-size:18px; font-weight:700; }}
    .form-row {{ display:flex; flex-wrap:wrap; gap:7px; align-items:center; }}
    .badge {{ display:inline-flex; align-items:center; justify-content:center; min-width:28px; height:28px; border-radius:999px; font-weight:800; font-size:13px; color:#071016; }}
    .badge.win {{ background:var(--green); }}
    .badge.draw {{ background:var(--yellow); }}
    .badge.loss {{ background:var(--red); }}
    .delta-pos {{ color:var(--green); }}
    .delta-neg {{ color:var(--red); }}
    .scoreline {{ font-weight:700; }}
    .nowrap {{ white-space:nowrap; }}
    table {{ width:100%; border-collapse:collapse; }}
    th, td {{ padding:10px 9px; border-bottom:1px solid var(--line); text-align:left; vertical-align:top; }}
    th {{ color:var(--muted); font-weight:600; font-size:13px; }}
    .pill {{ display:inline-block; padding:3px 8px; border-radius:999px; background:#20302b; color:var(--accent); font-size:12px; }}
    .price {{ font-variant-numeric:tabular-nums; }}
    .grid {{ display:grid; grid-template-columns:minmax(0,1fr) minmax(0,1fr); gap:18px; align-items:start; }}
    .form-table th:nth-child(1), .form-table td:nth-child(1) {{ width:92px; }}
    .form-table th:nth-child(2), .form-table td:nth-child(2) {{ width:54px; text-align:center; }}
    .form-table th:nth-child(5), .form-table td:nth-child(5) {{ width:84px; }}
    .form-table th:nth-child(6), .form-table td:nth-child(6) {{ width:52px; text-align:right; }}
    .form-table td:nth-child(3), .form-table td:nth-child(4) {{ white-space:normal; }}
    .table-scroll {{ overflow-x:auto; max-width:100%; }}
    .form-table {{ min-width:660px; table-layout:fixed; }}
    .form-table th, .form-table td {{ overflow:hidden; text-overflow:ellipsis; }}
    @media (max-width:1100px) {{ .grid {{ grid-template-columns:1fr; }} }}
    @media (max-width:800px) {{ .stats {{ grid-template-columns:1fr; }} .wrap {{ padding:16px; }} table {{ font-size:14px; }} .form-table td:nth-child(3), .form-table td:nth-child(4) {{ white-space:normal; }} }}
  </style>
</head>
<body><main class="wrap">{body}</main></body></html>"""


def elo_notice(ratings: dict[str, TeamElo]) -> str:
    if ratings:
        return ""
    return "<div class='notice'>Elo data from eloratings.net is unavailable right now; market data is shown without Elo ratings or recent form.</div>"


def render_home(args: argparse.Namespace) -> str:
    summaries = fetch_match_summaries(args)
    ratings = load_elo_ratings()
    rows = []
    for summary in summaries:
        home = summary["home"]
        away = summary["away"]
        prices = summary["prices"]
        rows.append(
            "<tr>"
            f"<td>{esc(summary['start'][:16])}</td>"
            f"<td><a href='/match?slug={urllib.parse.quote(str(summary['slug']))}'>{esc(summary['title'])}</a></td>"
            f"<td class='price'>{esc(fmt_price(prices.get(home)))}</td>"
            f"<td class='price'>{esc(fmt_price(prices.get('Draw')))}</td>"
            f"<td class='price'>{esc(fmt_price(prices.get(away)))}</td>"
            f"<td><span class='pill'>{esc(summary['favorite'])}</span></td>"
            f"<td class='muted'>{esc(format_amount(summary['liquidity']))}</td>"
            "</tr>"
        )

    body = f"""
<div class="top">
  <div>
    <h1>World Cup match browser</h1>
    <div class="muted">Upcoming Polymarket FIFA World Cup match markets. Click a match for odds, Elo, and recent form.</div>
  </div>
  <div class="muted">Window: next {esc(args.days)} days</div>
</div>
{elo_notice(ratings)}
<div class="card">
  <table>
    <thead><tr><th>Start UTC</th><th>Match</th><th>Home</th><th>Draw</th><th>Away</th><th>Market favorite</th><th>Liquidity</th></tr></thead>
    <tbody>{''.join(rows)}</tbody>
  </table>
</div>
"""
    return html_page("World Cup match browser", body)


def render_recent_form_html(team: str, ratings: dict[str, TeamElo], limit: int) -> str:
    elo = ratings.get(team)
    matches = load_recent_matches(team, ratings, limit=limit)
    avg_for, avg_against, avg_total = team_goal_averages(matches)
    rows = []
    for match in matches:
        delta_class = "delta-pos" if match.elo_delta > 0 else "delta-neg" if match.elo_delta < 0 else "muted"
        rows.append(
            "<tr>"
            f"<td class='nowrap'>{esc(match.date)}</td>"
            f"<td><span class='badge {esc(result_class(match.result))}' title='{esc(result_word(match.result))}'>{esc(match.result)}</span></td>"
            f"<td><span class='scoreline'>{esc(match.home)} {esc(match.score)} {esc(match.away)}</span><div class='muted'>{esc(match.tournament)}</div></td>"
            f"<td>{esc(match.opponent)}<div class='muted'>Opponent</div></td>"
            f"<td class='price nowrap'>{esc(format_rank(match.opponent_rank))} · {match.opponent_elo:.0f}</td>"
            f"<td class='price nowrap {delta_class}'>{match.elo_delta:+.0f}</td>"
            "</tr>"
        )

    form_badges = "".join(
        f"<span class='badge {esc(result_class(match.result))}' title='{esc(result_word(match.result))}'>{esc(match.result)}</span>"
        for match in matches
    )
    form_badges = form_badges or "<span class='muted'>n/a</span>"

    return f"""
<div class="card">
  <div class="team-head">
    <div>
      <div class="team-title">{esc(team)}</div>
      <div class="muted">Last {len(matches)} completed matches · oldest → newest</div>
    </div>
    <span class="pill">Elo {esc(format_rank(elo.rank if elo else ""))}</span>
  </div>
  <div class="stats">
    <div class="stat"><div class="stat-label">Elo Rating</div><div class="stat-value">{esc(format_rating(elo.rating if elo else ""))}</div></div>
    <div class="stat"><div class="stat-label">Form</div><div class="stat-value"><div class="form-row">{form_badges}</div></div></div>
    <div class="stat"><div class="stat-label">Record / Goals</div><div class="stat-value">{esc(team_form_stats(matches) if matches else "n/a")}</div></div>
    <div class="stat"><div class="stat-label">Avg Scored</div><div class="stat-value">{esc(fmt_average(avg_for))}</div></div>
    <div class="stat"><div class="stat-label">Avg Conceded</div><div class="stat-value">{esc(fmt_average(avg_against))}</div></div>
    <div class="stat"><div class="stat-label">Avg Total Goals</div><div class="stat-value">{esc(fmt_average(avg_total))}</div></div>
  </div>
  <div class="table-scroll">
    <table class="form-table">
      <thead><tr><th>Date</th><th>Result</th><th>Score</th><th>Opponent</th><th>Opp Elo</th><th>ΔElo</th></tr></thead>
      <tbody>{''.join(rows)}</tbody>
    </table>
  </div>
</div>"""


def render_match(slug: str, args: argparse.Namespace) -> str:
    detail_args = argparse.Namespace(**vars(args))
    detail_args.slug = slug
    summaries = fetch_match_summaries(detail_args)
    if not summaries:
        return html_page("Match not found", "<div class='card'><h1>Match not found</h1><p><a href='/'>Back</a></p></div>")

    summary = summaries[0]
    ratings = load_elo_ratings()
    home = summary["home"]
    away = summary["away"]
    home_elo = summary["home_elo"]
    away_elo = summary["away_elo"]
    prices_rows = []
    for outcome in summary["outcomes"]:
        prices_rows.append(
            "<tr>"
            f"<td>{esc(outcome.outcome)}</td>"
            f"<td class='price'>{esc(fmt_price(outcome.price))}</td>"
            f"<td class='price'>{esc(fmt_price(outcome.best_bid))}</td>"
            f"<td class='price'>{esc(fmt_probability(outcome.price))}</td>"
            f"<td class='price'>{esc(format_amount(outcome.liquidity))}</td>"
            f"<td class='price'>{esc(format_amount(outcome.volume_24h))}</td>"
            f"<td class='muted'>{esc(outcome.market_slug)}</td>"
            "</tr>"
        )

    body = f"""
<p><a href="/">← Back to all matches</a></p>
<div class="top">
  <div>
    <h1>{esc(summary['title'])}</h1>
    <div class="muted">{esc(summary['start'])} UTC · {esc(summary['slug'])}</div>
    <div class="form-row" style="margin-top:10px">
      <span class="pill">{esc(home)} {esc(format_rank(home_elo.rank if home_elo else ""))} / {esc(format_rating(home_elo.rating if home_elo else ""))}</span>
      <span class="pill">{esc(away)} {esc(format_rank(away_elo.rank if away_elo else ""))} / {esc(format_rating(away_elo.rating if away_elo else ""))}</span>
    </div>
  </div>
  <div><span class="pill">Market favorite: {esc(summary['favorite'])}</span></div>
</div>
<div class="card">
  <h2>Polymarket moneyline</h2>
  <table>
    <thead><tr><th>Outcome</th><th>Ask</th><th>Bid</th><th>Implied</th><th>Liquidity</th><th>24h Vol</th><th>Market</th></tr></thead>
    <tbody>{''.join(prices_rows)}</tbody>
  </table>
  <p class="muted">Ask sum / overround: {summary['ask_sum']:.3f}</p>
</div>
<div class="grid">
  {render_recent_form_html(home, ratings, args.form_matches)}
  {render_recent_form_html(away, ratings, args.form_matches)}
</div>
"""
    body = f"{elo_notice(ratings)}{body}"
    return html_page(str(summary["title"]), body)


def make_handler(args: argparse.Namespace) -> type[BaseHTTPRequestHandler]:
    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            parsed = urllib.parse.urlparse(self.path)
            try:
                if parsed.path == "/":
                    payload = render_home(args)
                    status = 200
                elif parsed.path == "/match":
                    query = urllib.parse.parse_qs(parsed.query)
                    slug = query.get("slug", [""])[0]
                    payload = render_match(slug, args)
                    status = 200
                else:
                    payload = html_page("Not found", "<div class='card'><h1>Not found</h1><p><a href='/'>Back</a></p></div>")
                    status = 404
            except Exception as exc:
                payload = html_page("Error", f"<div class='card'><h1>Error</h1><pre>{esc(exc)}</pre><p><a href='/'>Back</a></p></div>")
                status = 500

            encoded = payload.encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: Any) -> None:
            print(f"{self.address_string()} - {format % args}")

    return Handler


def serve(args: argparse.Namespace) -> int:
    server = HTTPServer((args.host, args.port), make_handler(args))
    print(f"Serving World Cup browser at http://{args.host}:{args.port}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        server.server_close()
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Browse and analyze FIFA World Cup Polymarket match markets.")
    parser.add_argument("--slug", help="Specific Polymarket event slug, e.g. fifwc-hai-sco-2026-06-13")
    parser.add_argument("--days", type=float, default=7, help="List upcoming events within this many days")
    parser.add_argument("--limit", type=int, default=30, help="Rows to print in upcoming-match mode")
    parser.add_argument("--output", help="Optional CSV output path for upcoming-match mode")
    parser.add_argument("--form-matches", type=int, default=10, help="Recent completed matches to show in fixture mode")
    parser.add_argument("--page-size", type=int, default=100, help="Polymarket page size")
    parser.add_argument("--max-events", type=int, default=300, help="Maximum Polymarket events to page through")
    parser.add_argument("--started-grace-minutes", type=float, default=5, help="Keep events started within this window")
    parser.add_argument("--serve", action="store_true", help="Start a localhost UI")
    parser.add_argument("--host", default="127.0.0.1", help="Localhost UI bind host")
    parser.add_argument("--port", type=int, default=8765, help="Localhost UI port")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        if args.serve:
            return serve(args)

        summaries = fetch_match_summaries(args)
        if args.slug:
            if not summaries:
                print(f"No match found for slug: {args.slug}", file=sys.stderr)
                return 1
            print_match_report(summaries[0], args)
        else:
            print_upcoming_report(summaries, args)

        if args.output:
            write_csv(Path(args.output), summaries)
            print(f"\nwrote {len(summaries)} rows to {args.output}")
    except Exception as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
