from types import SimpleNamespace

import requests

from src.data.fpl_api import FPLAPI
from src.data.odds_api import OddsAPI
from src.notifications.whatsapp import format_recommendation
from src.config import Settings
from src.recommendations import RecommendationService
from src.optimizer.transfers import TransferOptimizer


class _FakeSession:
    def __init__(self, payloads):
        self.payloads = payloads

    def get(self, url, params=None, timeout=20):
        class Response:
            def __init__(self, payload):
                self.payload = payload
            def raise_for_status(self):
                return None
            def json(self):
                return self.payload
        if url.endswith("bootstrap-static/"):
            return Response({"events": [{"id": 1, "is_current": False}, {"id": 5, "is_current": True}], "elements": [], "teams": []})
        if url.endswith("entry/3193985/"):
            return Response({"current_event": 5, "name": "Manager", "last_deadline_bank": 0, "last_deadline_value": 1000})
        if url.endswith("entry/3193985/history/"):
            return Response({"current": [{"event": 1, "event_transfers": 0}, {"event": 2, "event_transfers": 1}, {"event": 3, "event_transfers": 0}, {"event": 4, "event_transfers": 2}]})
        if url.endswith("fixtures/"):
            return Response([
                {"event": 5, "team_h": 1, "team_a": 2, "team_h_difficulty": 3, "team_a_difficulty": 2},
                {"event": 6, "team_h": 3, "team_a": 4, "team_h_difficulty": 4, "team_a_difficulty": 2},
            ])
        raise AssertionError(f"Unexpected call: {url}")


def test_upcoming_free_transfers_reconstructs_banked_transfers():
    history = {
        "current": [
            {"event": 1, "event_transfers": 0},
            {"event": 2, "event_transfers": 0},
            {"event": 3, "event_transfers": 1},
        ]
    }

    assert FPLAPI.upcoming_free_transfers(history) == 3
    assert FPLAPI.remaining_free_transfers(history, 3) == 2


def test_free_transfer_cap_uses_bootstrap_configuration():
    assert FPLAPI.free_transfer_cap({"game_settings": {"max_extra_free_transfers": 2}}) == 3
    history = {"current": [{"event": event, "event_transfers": 0} for event in range(1, 5)]}

    assert FPLAPI.remaining_free_transfers(history, 4, max_free_transfers=3) == 3


def test_manager_picks_fall_back_to_latest_published_non_free_hit_gameweek():
    class FakeFPL:
        def __init__(self):
            self.requested_gameweeks = []

        def get_manager_picks(self, manager_id, gameweek):
            self.requested_gameweeks.append(gameweek)
            if gameweek == 13:
                response = requests.Response()
                response.status_code = 404
                raise requests.HTTPError("not published", response=response)
            return {"picks": [{"element": 1, "purchase_price": 50}]}

    fpl = FakeFPL()
    bootstrap = {"events": [{"id": event} for event in range(10, 14)]}
    history = {"chips": [{"event": 12, "name": "freehit"}]}

    picks, source_gameweek = RecommendationService._manager_picks(
        fpl,
        manager_id=123,
        target_gameweek=13,
        bootstrap=bootstrap,
        history=history,
    )

    assert fpl.requested_gameweeks == [13, 11]
    assert source_gameweek == 11
    assert picks["picks"][0]["element"] == 1


def test_manager_picks_do_not_hide_non_404_fpl_errors():
    class FakeFPL:
        @staticmethod
        def get_manager_picks(manager_id, gameweek):
            response = requests.Response()
            response.status_code = 503
            raise requests.HTTPError("upstream unavailable", response=response)

    try:
        RecommendationService._manager_picks(
            FakeFPL(),
            manager_id=123,
            target_gameweek=13,
            bootstrap={"events": [{"id": 12}]},
            history={"chips": []},
        )
    except requests.HTTPError as error:
        assert error.response.status_code == 503
    else:
        raise AssertionError("Expected the original non-404 FPL error")


def test_pick_prices_accept_official_selling_price_without_purchase_price():
    purchase_prices, selling_prices = RecommendationService._pick_prices(
        [{"element": 7, "selling_price": 51}],
        source_gameweek=12,
    )

    assert purchase_prices == {}
    assert selling_prices == {7: 5.1}


def test_pick_prices_reconstruct_from_transfers_and_season_start_cost():
    purchase_prices, selling_prices = RecommendationService._pick_prices(
        [{"element": 7}, {"element": 8}],
        source_gameweek=12,
        elements=[
            {"id": 7, "now_cost": 55, "cost_change_start": 5},
            {"id": 8, "now_cost": 42, "cost_change_start": 2},
        ],
        transfers=[
            {"element_in": 7, "element_in_cost": 48, "event": 8, "time": "2026-10-01T10:00:00Z"},
            {"element_in": 7, "element_in_cost": 52, "event": 12, "time": "2026-11-01T10:00:00Z"},
        ],
        history={"chips": [{"event": 12, "name": "freehit"}]},
    )

    assert purchase_prices == {7: 4.8, 8: 4.0}
    assert selling_prices == {}


def test_pick_prices_fail_when_fpl_omits_both_cost_fields():
    try:
        RecommendationService._pick_prices([{"element": 7}], source_gameweek=12)
    except ValueError as error:
        assert "could not reconstruct purchase prices" in str(error)
    else:
        raise AssertionError("Expected missing pick prices to be reported")


def test_current_gameweek_prefers_next_event_over_current():
    client = FPLAPI(
        base_url="https://fpl.test",
        session=_FakeSession([]),
    )
    client.session = _FakeSession({
        "events": [
            {"id": 4, "is_current": True},
            {"id": 5, "is_next": True},
        ],
        "elements": [],
        "teams": [],
    })

    assert client.get_current_gameweek() == 5


def test_current_gameweek_does_not_fall_back_to_a_completed_event():
    class Session:
        def get(self, url, **kwargs):
            class Response:
                def raise_for_status(self):
                    return None

                def json(self):
                    return {
                        "events": [{"id": 38, "is_previous": True}],
                        "elements": [],
                        "teams": [],
                    }

            return Response()

    client = FPLAPI(
        base_url="https://fpl.test",
        session=Session(),
    )

    assert client.get_current_gameweek() is None


def test_wildcard_and_free_hit_transfers_do_not_spend_free_transfers():
    history = {
        "current": [
            {"event": 1, "event_transfers": 0},
            {"event": 2, "event_transfers": 5},
            {"event": 3, "event_transfers": 0},
            {"event": 4, "event_transfers": 3},
        ],
        "chips": [
            {"event": 2, "name": "freehit"},
            {"event": 4, "name": "wildcard"},
        ],
    }

    assert FPLAPI.remaining_free_transfers(history, 4) == 4


def test_chip_availability_uses_fpl_chip_windows_and_history():
    rules = [
        {"name": "wildcard", "number": 1, "start_event": 1, "stop_event": 19},
        {"name": "wildcard", "number": 1, "start_event": 20, "stop_event": 38},
        {"name": "3xc", "number": 1, "start_event": 1, "stop_event": 38},
    ]
    history = {"chips": [{"name": "wildcard", "event": 10}, {"name": "3xc", "event": 8}]}

    assert RecommendationService._available_chips(rules, history, 15) == set()
    assert RecommendationService._available_chips(rules, history, 20) == {"WC"}
    first_window = RecommendationService._available_chip_windows(rules, history, 15)
    second_window = RecommendationService._available_chip_windows(rules, history, 20)
    assert first_window["WC"] == {
        "start_event": 1,
        "stop_event": 19,
        "remaining_uses": 0,
        "next_start_event": 20,
    }
    assert second_window["WC"] == {
        "start_event": 20,
        "stop_event": 38,
        "remaining_uses": 1,
        "next_start_event": None,
    }


def test_external_injury_records_match_exact_player_names():
    player = {"name": "Bukayo Saka", "web_name": "Saka"}
    updates = {"results": [
        {"player_name": "Bukayo Saka", "injury": "ankle"},
        {"player_name": "Other Player", "injury": "knee"},
    ]}

    assert RecommendationService._find_external_injury(player, updates) == updates["results"][0]


def test_recommendation_build_uses_live_team_value_fdr_and_free_transfers(monkeypatch):
    positions = [1, 1] + [2] * 5 + [3] * 5 + [4] * 3
    elements = [
        {
            "id": index + 1,
            "first_name": "Player",
            "second_name": str(index + 1),
            "web_name": f"Player {index + 1}",
            "element_type": position,
            "team": index % 5 + 1,
            "now_cost": 50,
            "ep_next": {1: "4", 2: "5", 3: "6", 4: "8"}[position],
            "status": "a",
            "chance_of_playing_next_round": 100,
            "minutes": 900,
            "starts": 10,
        }
        for index, position in enumerate(positions)
    ]
    fixtures = [
        {"event": 5, "team_h": 1, "team_a": 2, "team_h_difficulty": 2, "team_a_difficulty": 4},
        {"event": 5, "team_h": 3, "team_a": 4, "team_h_difficulty": 3, "team_a_difficulty": 2},
        {"event": 5, "team_h": 5, "team_a": 6, "team_h_difficulty": 2, "team_a_difficulty": 3},
    ]

    class FakeFPL:
        def get_bootstrap(self):
            return {
                "elements": elements,
                "teams": [{"id": team_id, "name": f"Team {team_id}"} for team_id in range(1, 7)],
                "chips": [],
                "events": [{"id": 5}],
                "element_types": [
                    {
                        "id": 1,
                        "singular_name_short": "GKP",
                        "squad_select": 2,
                        "squad_min_play": 1,
                        "squad_max_play": 1,
                    },
                    {
                        "id": 2,
                        "singular_name_short": "DEF",
                        "squad_select": 5,
                        "squad_min_play": 3,
                        "squad_max_play": 5,
                    },
                    {
                        "id": 3,
                        "singular_name_short": "MID",
                        "squad_select": 5,
                        "squad_min_play": 2,
                        "squad_max_play": 5,
                    },
                    {
                        "id": 4,
                        "singular_name_short": "FWD",
                        "squad_select": 3,
                        "squad_min_play": 1,
                        "squad_max_play": 3,
                    },
                ],
                "game_settings": {
                    "max_extra_free_transfers": 4,
                    "squad_squadsize": 15,
                    "squad_squadplay": 11,
                    "squad_team_limit": 3,
                    "transfers_cap": 20,
                },
                "game_config": {
                    "scoring": {
                        "goals_scored": {"GKP": 10, "DEF": 6, "MID": 5, "FWD": 4},
                        "assists": 3,
                    }
                },
            }

        def get_current_gameweek(self):
            return 5

        def get_manager(self, manager_id):
            return {
                "name": "Manager",
                "value": 1050,
                "bank": 250,
                "last_deadline_value": 1000,
                "last_deadline_bank": 200,
            }

        def get_manager_picks(self, manager_id, gameweek):
            return {"picks": [{"element": player["id"], "purchase_price": 50} for player in elements]}

        def get_manager_history(self, manager_id):
            return {"current": [{"event": event, "event_transfers": 0} for event in range(1, 6)], "chips": []}

        @staticmethod
        def remaining_free_transfers(history, gameweek, max_free_transfers):
            return FPLAPI.remaining_free_transfers(history, gameweek, max_free_transfers)

        def get_fixtures(self):
            return fixtures

    class FakeNews:
        last_error = None

        @staticmethod
        def fetch_news():
            return []

        @staticmethod
        def summarize_with_gemini(items, model):
            return items

    class FakeFBRef:
        @staticmethod
        def fetch_player_stats():
            return {"Player 15": {"xG": 3}}

    monkeypatch.setattr(
        "src.recommendations.settings",
        SimpleNamespace(
            manager_id=None,
            gemini_model="test",
            wildcard_horizon=3,
            soccerdata_api_key="",
            odds_api_key="",
        ),
    )
    service = RecommendationService(
        fpl=FakeFPL(),
        news=FakeNews(),
        fbref=FakeFBRef(),
        soccerdata=object(),
        odds=object(),
    )

    result = service.build(manager_id=123)

    assert result["validation"]["valid"] is True
    assert result["gameweek"] == 5
    assert result["team_value"] == 105
    assert result["squad_sell_value"] == 75
    assert result["bank"] == 25
    assert result["budget"] == 100
    assert result["free_transfers"] == 5
    assert all(player["fixture_difficulty"] is not None for player in result["starting_xi"])
    assert result["sources"] == ["FPL API", "FBRef"]


def test_understat_season_is_derived_from_fpl_deadlines():
    assert RecommendationService._understat_season({
        "events": [{"deadline_time": "2025-08-15T17:30:00Z"}],
    }) == 2025


def test_recommendation_enrichment_calls_understat_for_derived_season(monkeypatch):
    class FakeNews:
        last_error = None

    class FakeFBRef:
        @staticmethod
        def fetch_player_stats():
            return {}

    class FakeUnderstat:
        requested_season = None

        def fetch_season_stats(self, season):
            self.requested_season = season
            return {
                "players": {"Player": {"xG_per90": 0.2}},
                "teams": {},
                "league_xga_per_match": None,
            }

    monkeypatch.setattr(
        "src.recommendations.settings",
        SimpleNamespace(soccerdata_api_key="", odds_api_key=""),
    )
    understat = FakeUnderstat()
    service = RecommendationService(
        news=FakeNews(),
        fbref=FakeFBRef(),
        understat=understat,
        soccerdata=object(),
        odds=object(),
    )

    result = service._fetch_enrichment(gameweek=5, fixtures=[], season=2025)

    assert understat.requested_season == 2025
    assert result["understat"]["players"]["Player"]["xG_per90"] == 0.2
    assert "Understat" in result["available_sources"]
    assert RecommendationService._understat_season({
        "events": [{"deadline_time": "2026-02-01T12:00:00Z"}],
    }) == 2025


def test_recommendation_enrichment_uses_sportmonks_xg_when_configured(monkeypatch):
    class FakeNews:
        last_error = None

    class FakeFBRef:
        @staticmethod
        def fetch_player_stats():
            return {}

    class FakeUnderstat:
        @staticmethod
        def fetch_season_stats(season):
            return {}

    class FakeSportMonks:
        received_players = None

        def fetch_season_stats(self, fpl_players):
            self.received_players = fpl_players
            return {
                "players": {"Bukayo Saka": {"xG_per90": 0.3}},
                "matched_player_count": 1,
                "xg_player_count": 1,
            }

    monkeypatch.setattr(
        "src.recommendations.settings",
        SimpleNamespace(
            sportmonks_api_token="configured",
            soccerdata_api_key="",
            odds_api_key="",
        ),
    )
    sportmonks = FakeSportMonks()
    service = RecommendationService(
        news=FakeNews(),
        fbref=FakeFBRef(),
        understat=FakeUnderstat(),
        sportmonks=sportmonks,
        soccerdata=object(),
        odds=object(),
    )
    fpl_players = [{"first_name": "Bukayo", "second_name": "Saka"}]

    result = service._fetch_enrichment(
        gameweek=13,
        fixtures=[],
        season=2026,
        fpl_players=fpl_players,
    )

    assert sportmonks.received_players == fpl_players
    assert result["sportmonks"]["players"]["Bukayo Saka"]["xG_per90"] == 0.3
    assert "SportMonks" in result["available_sources"]


def test_sportmonks_without_xg_is_not_reported_as_used(monkeypatch):
    class FakeSportMonks:
        @staticmethod
        def fetch_season_stats(fpl_players):
            return {
                "players": {"Bukayo Saka": {"minutes": 900, "starts": 10}},
                "matched_player_count": 1,
                "xg_player_count": 0,
            }

    monkeypatch.setattr(
        "src.recommendations.settings",
        SimpleNamespace(
            sportmonks_api_token="configured",
            soccerdata_api_key="",
            odds_api_key="",
        ),
    )
    service = RecommendationService(
        news=object(),
        fbref=object(),
        understat=object(),
        sportmonks=FakeSportMonks(),
        soccerdata=object(),
        odds=object(),
    )

    result = service._fetch_enrichment(
        gameweek=13,
        fixtures=[],
        season=None,
        fpl_players=[{"first_name": "Bukayo", "second_name": "Saka"}],
    )

    assert "SportMonks" not in result["available_sources"]
    assert "no usable xG values" in result["errors"]["SportMonks"]


def test_fbref_403_is_reported_as_unavailable_without_claiming_source_use(monkeypatch):
    class BlockedFBRef:
        @staticmethod
        def fetch_player_stats():
            response = SimpleNamespace(status_code=403)
            raise requests.HTTPError("forbidden", response=response)

    class FakeUnderstat:
        @staticmethod
        def fetch_season_stats(season):
            return {"players": {"Player": {"xG_per90": 0.2}}}

    monkeypatch.setattr(
        "src.recommendations.settings",
        SimpleNamespace(soccerdata_api_key="", odds_api_key=""),
    )
    service = RecommendationService(
        news=object(),
        fbref=BlockedFBRef(),
        soccerdata=object(),
        odds=object(),
        understat=FakeUnderstat(),
    )

    result = service._fetch_enrichment(gameweek=5, fixtures=[], season=2026)

    assert result["errors"]["FBRef"] == (
        "HTTPError: HTTP 403; upstream denied access and no FBRef data was used"
    )
    assert "FBRef" not in result["available_sources"]
    assert "Understat" in result["available_sources"]


def test_message_labels_the_planned_gameweek():
    message = format_recommendation({
        "gameweek": 5,
        "source_gameweek": 4,
        "current_free_transfers": 1,
        "free_transfers": 2,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [{"name": "Starter"}],
        "bench": [{"name": "Bench"}],
        "chips": {"best_chip": None},
    })

    assert "FPL GW 5 plan" in message
    assert "GW 4 unused free transfers" not in message
    assert "GW 5 free transfers available: 2" in message
    assert "Starting XI: Starter" in message
    assert "Bench order: Bench" in message


def test_message_discloses_when_picks_are_from_the_previous_gameweek():
    message = format_recommendation({
        "gameweek": 13,
        "source_gameweek": 12,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "chips": {"best_chip": None},
    })

    assert "Squad source: GW 12 picks (GW 13 picks not published)" in message


def test_message_distinguishes_holding_transfers():
    message = format_recommendation({
        "gameweek": 5,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "chips": {"best_chip": None},
    })

    assert "Transfer strategy: HOLD TRANSFERS; no move is necessary" in message


def test_squad_chip_suppresses_incompatible_hit_list():
    message = format_recommendation({
        "gameweek": 5,
        "source_gameweek": 4,
        "current_free_transfers": 1,
        "free_transfers": 1,
        "transfers": {
            "should_take_hits": True,
            "transfers": [{"player_out": {"name": "Out"}, "player_in": {"name": "In"}, "gain": 8}],
            "hit_count": 1,
            "hit_cost": 4,
            "net_gain": 4,
        },
        "captain": {"name": "Old captain"},
        "vice_captain": {"name": "Old vice"},
        "chips": {
            "use_chip": "WC",
            "recommendation": {"reason": "the wildcard squad improves the projection"},
            "opportunities": {"WC": {"squad": {"players": [], "starting_xi": [], "bench": [], "captain": {"name": "New captain"}, "vice_captain": {"name": "New vice"}}}},
        },
    })

    assert "USE WC; do not apply the separate hit list" in message
    assert "Out -> In" not in message
    assert "Separate transfer-only plan (not applied): 1 x 4 = 4 points" in message
    assert "\nHits:" not in message
    assert "Captain: New captain" in message


def test_message_states_wildcard_evaluation_horizon():
    message = format_recommendation({
        "gameweek": 13,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "chips": {
            "use_chip": "WC",
            "recommendation": {"reason": "multi-gameweek gain"},
            "opportunities": {
                "WC": {
                    "available": True,
                    "evaluation_available": True,
                    "expected_gain": 76.2,
                    "horizon_gameweeks": 10,
                    "squad": {
                        "players": [],
                        "starting_xi": [],
                        "bench": [],
                        "captain": {"name": "Captain"},
                        "vice_captain": {"name": "Vice"},
                    },
                },
            },
        },
    })

    assert "WC: available; 76.2 projected points over 10 GWs" in message


def test_message_shows_chip_expiry_and_expiry_aware_schedule():
    message = format_recommendation({
        "gameweek": 13,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "chips": {
            "use_chip": "TC",
            "recommendation": {"reason": "expiry-aware schedule"},
            "chip_windows": {
                "FH": {
                    "start_event": 1,
                    "stop_event": 19,
                    "remaining_uses": 1,
                    "next_start_event": 20,
                }
            },
            "schedule": [
                {"chip": "TC", "gameweek": 13, "expected_gain": 8.0, "horizon_gameweeks": 1},
                {"chip": "FH", "gameweek": 14, "expected_gain": 18.0, "horizon_gameweeks": 1},
            ],
            "opportunities": {
                "TC": {"available": True, "evaluation_available": True, "expected_gain": 8.0},
            },
        },
    })

    assert "FH through GW 19 (1 use(s) left); next window starts GW 20" in message
    assert "Expiry-aware chip schedule: TC GW 13 (8.0 pts this GW); FH GW 14 (18.0 pts this GW)" in message
    assert "future transfers and chip interactions are not modeled" in message


def test_message_explains_deferred_chip_choice():
    message = format_recommendation({
        "gameweek": 13,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "chips": {
            "use_chip": None,
            "recommendation": {
                "reason": "chip choice deferred because positive estimates cover different gameweek horizons",
            },
            "opportunities": {"FH": {}, "WC": {}},
        },
    })

    assert "DO NOT USE ANY CHIP because chip choice deferred because" in message


def test_hit_safeguard_uses_free_transfer_without_independent_player_stats():
    optimizer = TransferOptimizer(
        squad=[
            {"id": 1, "position": "MID", "price": 5, "expected_points": 1},
            {"id": 2, "position": "DEF", "price": 5, "expected_points": 1},
        ],
        players=[
            {"id": 3, "position": "MID", "price": 5, "expected_points": 10},
            {"id": 4, "position": "DEF", "price": 5, "expected_points": 9},
        ],
        free_transfers=1,
    )
    raw_hit_plan = optimizer.analyze_transfer_hits()

    guarded_plan = RecommendationService._defer_unverified_hits(
        optimizer,
        raw_hit_plan,
        free_transfers=1,
        external_stats_available=False,
    )

    assert raw_hit_plan["hit_count"] == 1
    assert guarded_plan["hit_count"] == 0
    assert guarded_plan["transfer_count"] == 1
    assert guarded_plan["deferred_hit_plan"]["net_gain"] == 13
    assert "no independent player-stat feed" in guarded_plan["hit_plan_deferred_reason"]
    assert RecommendationService._defer_unverified_hits(
        optimizer,
        raw_hit_plan,
        free_transfers=1,
        external_stats_available=True,
    ) is raw_hit_plan


def test_hit_safeguard_requires_independent_stats_for_every_transfer_player():
    transfer_plan = {
        "transfers": [{
            "player_out": {"name": "Player Out"},
            "player_in": {"name": "Player In"},
        }],
    }
    partial_enrichment = {
        "sportmonks": {
            "players": {"Player In": {"xG_per90": 0.4}},
        },
    }
    complete_enrichment = {
        "sportmonks": {
            "players": {
                "Player Out": {"xG_per90": 0.2},
                "Player In": {"xG_per90": 0.4},
            },
        },
    }

    assert not RecommendationService._has_independent_stats_for_transfer_plan(
        transfer_plan, partial_enrichment
    )
    assert RecommendationService._has_independent_stats_for_transfer_plan(
        transfer_plan, complete_enrichment
    )


def test_message_explains_hit_safeguard():
    message = format_recommendation({
        "gameweek": 13,
        "free_transfers": 1,
        "transfers": {
            "should_take_hits": False,
            "transfers": [{
                "player_out": {"name": "Out"},
                "player_in": {"name": "In"},
                "gain": 7.3,
            }],
            "deferred_hit_plan": {
                "transfer_count": 5,
                "hit_count": 4,
                "hit_cost": 16,
                "net_gain": 13.3,
            },
            "hit_plan_deferred_reason": "no independent player-stat feed was available",
        },
        "starting_xi": [],
        "bench": [],
        "chips": {},
    })

    assert "USE FREE TRANSFER ONLY; extra hits withheld" in message
    assert "model-only net gain: 13.3 points this GW" in message
    assert "no independent player-stat feed was available" in message


def test_transfer_plan_is_applied_before_lineup_selection():
    squad = [
        {"id": 1, "name": "Out", "position": "MID", "expected_points": 2},
        {"id": 2, "name": "Keep", "position": "MID", "expected_points": 6},
    ]
    transfers = [{"player_out": squad[0], "player_in": {"id": 3, "name": "In", "position": "MID", "expected_points": 8}}]

    updated = RecommendationService._apply_transfers(squad, transfers)

    assert [player["name"] for player in updated] == ["In", "Keep"]


def test_captain_score_uses_fdr_without_reapplying_availability():
    player = {"expected_points": 7, "fixture_difficulty": 1, "minutes_probability": 0.4}

    assert round(RecommendationService._captain_score(player), 2) == 8.05


def test_message_includes_captain_candidates():
    message = format_recommendation({
        "gameweek": 5,
        "free_transfers": 1,
        "transfers": {"should_take_hits": False, "transfers": []},
        "starting_xi": [],
        "bench": [],
        "captain": {"name": "Saka"},
        "vice_captain": {"name": "Palmer"},
        "captain_candidates": [{"name": "Saka", "captain_score": 8.4}],
        "chips": {"best_chip": None},
    })
    assert "Captain candidates: Saka (8.4)" in message


def test_message_uses_transfer_list_and_dynamic_chip_strategy_template():
    message = format_recommendation({
        "gameweek": 6,
        "free_transfers": 0,
        "transfers": {
            "should_take_hits": True,
            "transfers": [{
                "player_out": {"name": "Cole Palmer"},
                "player_in": {"name": "Kevin Schade"},
                "gain": 6.5,
            }],
            "hit_count": 1,
            "hit_cost": 4,
            "net_gain": 2.5,
        },
        "starting_xi": [],
        "bench": [],
        "chips": {
            "use_chip": "BB",
            "recommendation": {
                "reason": "dynamic model values BB above the scenario-adjusted alternative",
            },
            "opportunities": {
                "BB": {
                    "available": True,
                    "evaluation_available": True,
                    "expected_gain": 13.6,
                },
            },
        },
    })

    assert "Transfer strategy: TAKE HITS" in message
    assert "\nTransfer List:\n- Cole Palmer -> Kevin Schade (6.5 projected points)" in message
    assert (
        "BB/TC Strategy: USE BB because dynamic model values BB "
        "above the scenario-adjusted alternative"
    ) in message


def test_message_includes_budget_hits_availability_fdr_and_chip_assessments():
    message = format_recommendation({
        "gameweek": 5,
        "free_transfers": 2,
        "team_value": 100.0,
        "squad_sell_value": 98.5,
        "bank": 1.5,
        "transfers": {
            "should_take_hits": True,
            "hit_count": 1,
            "hit_cost": 4,
            "net_gain": 2.5,
            "transfers": [],
        },
        "starting_xi": [{"name": "Saka", "fixture_difficulty": 2}],
        "bench": [],
        "availability_warnings": [{
            "name": "Saka",
            "status": "d",
            "chance_of_playing_next_round": 50,
            "external_update": {"injury": "ankle"},
        }],
        "chips": {
            "use_chip": None,
            "recommendation": {"reason": "insufficient projection data"},
            "opportunities": {
                "WC": {
                    "available": True,
                    "evaluation_available": False,
                    "expected_gain": 0,
                },
            },
        },
        "sources": ["FPL API"],
        "source_errors": {"FBRef": "source unavailable"},
    })

    assert "Team value: £100.0m" in message
    assert "Hits: 1 x 4 = 4 points" in message
    assert "FDR (lower is easier): Saka 2" in message
    assert "external update: ankle" in message
    assert "WC: available; not evaluated (insufficient data)" in message
    assert "FBRef: source unavailable" in message


def test_validation_rejects_inconsistent_transfer_lineup():
    starter = [{"id": 1, "name": "Out", "position": "MID"}]
    recommendation = {
        "starting_xi": starter,
        "bench": [],
        "captain": starter[0],
        "vice_captain": starter[0],
        "transfers": {"transfers": [{"player_out": {"id": 1, "name": "Out"}, "player_in": {"id": 2, "name": "In"}}]},
        "chips": {"use_chip": None},
    }

    result = RecommendationService.validate_recommendation(recommendation, [{"event": 5}], {"events": []})

    assert result["valid"] is False
    assert any("lineup" in error for error in result["errors"])


def test_validation_accepts_available_bench_boost_players():
    starting = [{"id": 0, "position": "GKP", "availability": 1.0}]
    starting += [
        {"id": index, "position": "DEF", "availability": 1.0}
        for index in range(1, 5)
    ]
    starting += [
        {"id": index, "position": "MID", "availability": 1.0}
        for index in range(5, 10)
    ]
    starting += [{"id": 10, "position": "FWD", "availability": 1.0}]
    bench = [
        {"id": 11, "position": "GKP", "availability": 1.0, "minutes_probability": 0.8},
        {"id": 12, "position": "DEF", "availability": 1.0, "minutes_probability": 0.8},
        {"id": 13, "position": "FWD", "availability": 1.0, "minutes_probability": 0.8},
        {"id": 14, "position": "FWD", "availability": 1.0, "minutes_probability": 0.8},
    ]
    captain = starting[5]
    recommendation = {
        "starting_xi": starting,
        "bench": bench,
        "captain": captain,
        "vice_captain": starting[6],
        "transfers": {"transfers": []},
        "chips": {"use_chip": "BB"},
    }

    result = RecommendationService.validate_recommendation(recommendation, [{"event": 5}], {"events": []})

    assert result["valid"] is True


def test_blank_optional_environment_values_use_defaults(monkeypatch):
    monkeypatch.setenv("WILDCARD_HORIZON", "")

    assert Settings().wildcard_horizon == 10