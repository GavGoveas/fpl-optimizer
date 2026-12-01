import json

import pytest
import requests
import pandas as pd

from src.data.fbref import FBRef
from src.data.fpl_api import FPLAPI
from src.data.news import News
from src.data.odds_api import OddsAPI
from src.data.soccerdata import SoccerData
from src.data.sportmonks import SportMonks
from src.data.understat import Understat


class FakeResponse:
    def __init__(self, payload, status=200):
        self.payload = payload
        self.status = status

    def raise_for_status(self):
        if self.status >= 400:
            raise RuntimeError(self.status)

    def json(self):
        return self.payload


class FakeSession:
    def __init__(self, payload):
        self.payload = payload
        self.calls = []

    def get(self, url, **kwargs):
        self.calls.append((url, kwargs))
        return FakeResponse(self.payload)


def test_fpl_client_normalizes_bootstrap_and_manager_endpoints():
    session = FakeSession({"elements": [{"id": 1}], "teams": [{"id": 10}], "events": [{"id": 4, "is_current": True}]})
    client = FPLAPI(base_url="https://fpl.test", session=session)

    assert client.get_players() == [{"id": 1}]
    assert client.get_current_gameweek() == 4
    assert client.get_manager_picks(123, 4) == {"elements": [{"id": 1}], "teams": [{"id": 10}], "events": [{"id": 4, "is_current": True}]}


def test_fpl_client_fetches_manager_transfer_prices():
    session = FakeSession([])
    client = FPLAPI(base_url="https://fpl.test", session=session)

    assert client.get_manager_transfers(123) == []
    assert session.calls[0][0] == "https://fpl.test/entry/123/transfers/"


def test_optional_adapters_use_injected_sessions():
    odds_session = FakeSession([{"home_team": "A", "away_team": "B"}])
    assert OddsAPI(api_key="key", base_url="https://odds.test", session=odds_session).get_market_data() == [{"home_team": "A", "away_team": "B"}]

    soccer_session = FakeSession({"teams": []})
    assert SoccerData(api_key="key", base_url="https://soccer.test", session=soccer_session).fetch_league_data("pl") == {"teams": []}


def test_sportmonks_fetches_current_season_stats_from_team_squads():
    player = {
        "id": 42,
        "name": "Bukayo Saka",
        "firstname": "Bukayo",
        "lastname": "Saka",
    }
    squads = {
        100: [{
            "player_id": 42,
            "player": player,
            "details": [
                {"type_id": 119, "value": {"total": 900}},
                {"type_id": 322, "value": {"total": 10}},
                {"type_id": 5304, "value": {"expected": 5.2, "actual": 5}},
            ],
        }],
        101: [{
            "player_id": 42,
            "player": player,
            "details": [
                {"type_id": 119, "value": {"total": 100}},
                {"type_id": 322, "value": {"total": 1}},
                {"type_id": 5304, "value": {"expected": 0.8, "actual": 1}},
            ],
        }],
    }

    class SportMonksSession:
        headers = {}

        def __init__(self):
            self.calls = []

        def get(self, url, **kwargs):
            self.calls.append((url, kwargs))
            if url.endswith("/leagues/8"):
                return FakeResponse({
                    "data": {"currentseason": {"id": 2026}},
                })
            if url.endswith("/teams/seasons/2026"):
                return FakeResponse({"data": [{"id": 100}, {"id": 101}]})
            if url.endswith("/squads/seasons/2026/teams/100"):
                return FakeResponse({"data": squads[100]})
            if url.endswith("/squads/seasons/2026/teams/101"):
                return FakeResponse({"data": squads[101]})
            raise AssertionError(f"Unexpected SportMonks endpoint: {url}")

    session = SportMonksSession()
    result = SportMonks(
        api_token="test-token",
        base_url="https://sportmonks.test/v3/football",
        session=session,
    ).fetch_season_stats([{"first_name": "Bukayo", "second_name": "Saka"}])

    assert session.headers["Authorization"] == "test-token"
    assert len(session.calls) == 4
    team_params = session.calls[1][1]["params"]
    squad_params = session.calls[2][1]["params"]
    assert team_params == {"per_page": 50, "page": 1}
    assert squad_params["include"] == "player;details"
    assert squad_params["filters"] == "playerstatisticdetailTypes:119,322,5304"
    assert session.calls[3][0].endswith("/squads/seasons/2026/teams/101")
    assert result["season_id"] == 2026
    assert result["matched_player_count"] == 1
    assert result["xg_player_count"] == 1
    assert result["players"]["Bukayo Saka"] == {
        "minutes": 1000,
        "starts": 11,
        "xG": 6.0,
        "xG_per90": 0.54,
    }
    assert "xA_per90" not in result["players"]["Bukayo Saka"]


def test_sportmonks_surfaces_upstream_error_message():
    class ErrorResponse:
        status_code = 400

        def raise_for_status(self):
            raise requests.HTTPError("Bad Request", response=self)

        def json(self):
            return {"message": "Expected Goals add-on is required"}

    class ErrorSession:
        headers = {}

        def get(self, url, **kwargs):
            return ErrorResponse()

    client = SportMonks(api_token="test-token", session=ErrorSession())

    with pytest.raises(requests.HTTPError, match="Expected Goals add-on is required"):
        client._get("players")


def test_sportmonks_requires_pagination_signal_for_full_team_page():
    client = SportMonks(
        api_token="test-token",
        session=FakeSession({"data": [{"id": team_id} for team_id in range(50)]}),
    )

    with pytest.raises(ValueError, match="pagination metadata for a full page"):
        client._season_team_ids(2026)


def test_fbref_does_not_retry_upstream_forbidden_response():
    class ForbiddenResponse:
        status_code = 403
        text = ""

    class ForbiddenSession:
        headers = {}

        def __init__(self):
            self.calls = 0

        def get(self, url, **kwargs):
            self.calls += 1
            return ForbiddenResponse()

    session = ForbiddenSession()

    with pytest.raises(requests.HTTPError, match="HTTP 403") as error:
        FBRef(session=session).fetch_player_stats()

    assert session.calls == 1
    assert error.value.response.status_code == 403


def test_news_filters_injuries_and_press_conferences():
    news = News()
    items = [
        {"title": "Player injury update", "summary": "Ruled out"},
        {"title": "Manager presser", "summary": "Speaks to media"},
        {"title": "Match preview", "summary": "Kick-off details"},
    ]

    assert len(news.get_injury_updates(items)) == 1
    assert len(news.get_press_conference_info(items)) == 1


def test_news_keeps_full_feed_and_structured_gemini_analysis():
    news = News(gemini_api_key="key")
    items = [{"title": f"Item {index}", "summary": "Update"} for index in range(21)]

    class GeminiResponse:
        def raise_for_status(self):
            return None

        def json(self):
            return {"candidates": [{"content": {"parts": [{"text": '{"analyses": [' + ",".join('{\"title\": \"ok\"}' for _ in items) + ']}'}]}}]}

    class GeminiSession:
        def post(self, *args, **kwargs):
            assert kwargs["headers"] == {"x-goog-api-key": "key"}
            assert "params" not in kwargs
            return GeminiResponse()

    news.session = GeminiSession()
    result = news.summarize_with_gemini(items)

    assert len(result["source_items"]) == 21
    assert result["source_items"][0]["gemini_analysis"]["title"] == "ok"


def test_rss_publication_time_is_normalized_for_availability_freshness(monkeypatch):
    class FeedParser:
        @staticmethod
        def parse(url):
            return type("Feed", (), {"entries": [{
                "title": "Player update",
                "published": "Wed, 01 Jan 2025 11:00:00 GMT",
                "published_parsed": (2025, 1, 1, 11, 0, 0, 2, 1, 0),
            }]})()

    monkeypatch.setattr("src.data.news.feedparser", FeedParser)

    result = News(["https://news.test/feed"]).fetch_news()

    assert result[0]["published_at_utc"] == "2025-01-01T11:00:00+00:00"


def test_gemini_failure_is_returned_as_an_explicit_source_error():
    news = News(gemini_api_key="key")

    class GeminiSession:
        def post(self, *args, **kwargs):
            raise requests.ConnectionError("unexpected failure")

    news.session = GeminiSession()
    result = news.summarize_with_gemini([{"title": "Update"}])

    assert result == [{"title": "Update"}]
    assert news.last_error == "ConnectionError: ConnectionError"


def test_odds_yes_no_outcomes_are_de_vigged_per_player():
    api = OddsAPI(api_key="key")
    api.get_event_fixtures = lambda **kwargs: [{"id": "event-1", "home_team": "A", "away_team": "B"}]
    api._request = lambda *args, **kwargs: {
        "bookmakers": [{
            "key": "book",
            "markets": [{
                "key": "player_goal_scorer_anytime",
                "outcomes": [
                    {"name": "Yes", "description": "Haaland", "price": 2.0},
                    {"name": "No", "description": "Haaland", "price": 1.8},
                    {"name": "Yes", "description": "Salah", "price": 4.0},
                ],
            }],
        }],
    }

    odds = api.get_player_goal_scorer_market(fixture_ids=["event-1"])
    by_name = {item["player"]: item for item in odds}

    assert round(by_name["Haaland"]["probability"], 4) == 0.4737
    assert by_name["Haaland"]["vig_free"] is True
    assert by_name["Salah"]["probability"] == 0.25
    assert by_name["Salah"]["vig_free"] is False


def test_understat_normalizes_player_rates_and_team_xga():
    player_index = pd.MultiIndex.from_tuples(
        [("ENG-Premier League", 2025, "Player"), ("ENG-Premier League", 2025, "Player")],
        names=["league", "season", "player"],
    )
    player_frame = pd.DataFrame([
        {"team": "Old Team", "minutes": 900, "matches": 10, "xg": 5, "xa": 2},
        {"team": "New Team", "minutes": 450, "matches": 5, "xg": 3, "xa": 1},
    ], index=player_index)
    team_frame = pd.DataFrame([
        {"home_team": "Alpha", "away_team": "Beta", "home_xg": 2, "away_xg": 1},
        {"home_team": "Beta", "away_team": "Alpha", "home_xg": 1, "away_xg": 3},
    ])

    class Reader:
        def read_player_season_stats(self):
            return player_frame

        def read_team_match_stats(self):
            return team_frame

    result = Understat(reader_factory=lambda **kwargs: Reader()).fetch_season_stats(2025)

    assert result["players"]["Player"]["team"] == "Old Team"
    assert result["players"]["Player"]["minutes"] == 1350
    assert round(result["players"]["Player"]["xG_per90"], 4) == 0.5333
    assert result["teams"]["alpha"]["xga_per_match"] == 1
    assert result["teams"]["beta"]["xga_per_match"] == 2.5
    assert result["league_xga_per_match"] == 1.75


def test_understat_reports_non_json_upstream_response():
    class Reader:
        def read_player_season_stats(self):
            raise json.JSONDecodeError("invalid upstream response", "", 0)

    with pytest.raises(RuntimeError, match="Understat upstream returned non-JSON data"):
        Understat(reader_factory=lambda **kwargs: Reader()).fetch_season_stats(2026)