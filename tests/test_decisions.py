from datetime import datetime, timezone

from src.optimizer.chips import ChipsOptimizer
from src.optimizer.projections import ProjectionEngine
from src.backtesting import BacktestMetrics


def test_projection_uses_fixture_difficulty_and_injury_status():
    players = [
        {"id": 1, "first_name": "Fit", "second_name": "Player", "team": 1, "ep_next": "6.0", "status": "a"},
        {"id": 2, "first_name": "Injured", "second_name": "Player", "team": 2, "ep_next": "6.0", "status": "i"},
    ]
    fixtures = [{"event": 4, "team_h": 1, "team_h_difficulty": 1, "team_a": 2, "team_a_difficulty": 5}]

    result = ProjectionEngine().project(players, fixtures, gameweek=4)

    assert result[0]["expected_points"] > result[1]["expected_points"]
    assert result[0]["fixture_difficulty"] == 1
    assert result[1]["availability"] == 0.0
    assert "distribution" not in result[0]


def test_projection_consumes_structured_news_status_and_minutes():
    player = {"id": 1, "first_name": "Fit", "second_name": "Player", "team": 1, "ep_next": "6.0", "status": "a"}
    news = [{
        "published_at_utc": "2025-01-01T11:00:00Z",
        "gemini_analysis": {"player_names": ["Fit Player"], "status": "doubtful", "minutes_probability": 0.4},
    }]

    result = ProjectionEngine().project(
        [player],
        [{"event": 4, "team_h": 1, "team_a": 2}],
        gameweek=4,
        news=news,
        prediction_time=datetime(2025, 1, 1, 12, tzinfo=timezone.utc),
    )[0]

    assert result["availability"] == 0.4
    assert result["expected_minutes"] == 36.0


def test_projection_exposes_dynamic_captain_evidence():
    player = {"id": 1, "first_name": "Fit", "second_name": "Player", "team": 1, "ep_next": "6.0", "status": "a"}
    result = ProjectionEngine().project([player], [], gameweek=4, fbref_stats={"Fit Player": {"xG": 2, "PK": 1}}, odds=[])[0]

    assert result["attacking_involvement"] > 0
    assert result["set_piece_involvement"] > 0


def test_projection_uses_sportmonks_xg_without_treating_assists_as_xa():
    player = {
        "id": 1,
        "first_name": "Fit",
        "second_name": "Player",
        "team": 1,
        "element_type": 3,
        "ep_next": "6.0",
        "status": "a",
        "minutes": 900,
        "starts": 10,
    }

    result = ProjectionEngine().project(
        [player],
        [{"event": 4, "team_h": 1, "team_a": 2}],
        gameweek=4,
        sportmonks_stats={
            "Fit Player": {"xG": 2, "xG_per90": 0.2, "minutes": 900, "starts": 10}
        },
    )[0]

    assert result["expected_goals"] == 0.2
    assert result["expected_assists"] is None
    assert result["sportmonks_metrics"]["xG_per90"] == 0.2


def test_projection_uses_fbref_and_market_odds():
    player = {"id": 1, "first_name": "Fit", "second_name": "Player", "team": 1, "team_name": "Team A", "ep_next": "6.0", "status": "a"}
    fixtures = [{"event": 4, "team_h": 1, "team_h_difficulty": 3, "team_a": 2, "team_a_difficulty": 3}]
    odds = [{"home_team": "Team A", "away_team": "Team B", "bookmakers": [{"markets": [{"key": "h2h", "outcomes": [{"name": "Team A", "price": 1.5}, {"name": "Team B", "price": 5.0}]}]}]}]

    without_enrichment = ProjectionEngine().project([player], fixtures, gameweek=4)[0]["expected_points"]
    with_enrichment = ProjectionEngine().project([player], fixtures, gameweek=4, fbref_stats={"Fit Player": {"xG": 10}}, odds=odds)[0]["expected_points"]

    assert with_enrichment == without_enrichment
    assert ProjectionEngine().project(
        [player], fixtures, gameweek=4, fbref_stats={"Fit Player": {"xG": 10}}
    )[0]["attacking_involvement"] > 0


def test_chip_optimizer_ranks_available_chips():
    players = [{"name": "Captain", "expected_points": 8}]
    bench = [{"name": "Bench one", "expected_points": 3}, {"name": "Bench two", "expected_points": 2}]

    result = ChipsOptimizer(players, bench, free_hit_gain=4, wildcard_gain=6).recommend_chip_usage()

    assert result["best_chip"] == "TC"
    assert result["opportunities"]["BB"]["expected_gain"] == 5
    assert "largest positive estimate" in result["recommendation"]["reason"]
    assert "future chip opportunities are not modeled" in result["recommendation"]["reason"]


def test_bench_boost_uses_full_dynamic_bench_value():
    result = ChipsOptimizer(
        [{"name": "Captain", "expected_points": 8}],
        [{"name": "Bench one", "expected_points": 8}, {"name": "Bench two", "expected_points": 7}],
        available={"BB"},
    ).recommend_chip_usage()

    assert result["opportunities"]["BB"]["expected_gain"] == 15


def test_chip_squad_uses_projected_points_for_captain():
    player = {"id": 1, "position": "MID", "expected_points": 7, "distribution": {"mean": 9}}
    assert ChipsOptimizer.captain_score(player) == 7


def test_chip_optimizer_respects_no_available_chips():
    result = ChipsOptimizer([{"name": "Captain", "expected_points": 8}], available=set()).recommend_chip_usage()

    assert result["use_chip"] is None


def test_chip_optimizer_does_not_recommend_zero_gain():
    result = ChipsOptimizer(
        [{"name": "Captain", "expected_points": 0}],
        available={"TC"},
    ).recommend_chip_usage()

    assert result["use_chip"] is None
    assert "positive projected gain" in result["recommendation"]["reason"]


def test_chip_schedule_uses_current_chip_now_and_reserves_future_opportunity():
    positions = ["GKP", "GKP"] + ["DEF"] * 5 + ["MID"] * 5 + ["FWD"] * 3
    squad = []
    pool = []
    for index, position in enumerate(positions):
        current = {
            "id": index + 1,
            "name": f"Current {index + 1}",
            "position": position,
            "team": index // 3 + 1,
            "price": 5,
            "expected_points": 8 if index == 0 else 3,
            "expected_points_by_event": {
                str(event): (
                    (8 if index == 0 else 3)
                    if event == 13
                    else 1
                )
                for event in range(13, 20)
            },
        }
        alternative = {
            "id": index + 16,
            "name": f"Alternative {index + 1}",
            "position": position,
            "team": index // 3 + 6,
            "price": 5,
            "expected_points": 2,
            "expected_points_by_event": {
                str(event): 2 if event == 13 else 10 if event == 14 else 1
                for event in range(13, 20)
            },
        }
        squad.append(current)
        pool.extend((current, alternative))
    rules = {
        "squad_size": 15,
        "starting_size": 11,
        "position_quotas": {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3},
        "position_play_limits": {
            "GKP": (1, 1),
            "DEF": (3, 5),
            "MID": (2, 5),
            "FWD": (1, 3),
        },
        "team_limit": 3,
    }
    starters, bench = ChipsOptimizer.select_lineup(squad, rules=rules)
    result = ChipsOptimizer(
        starters,
        bench,
        available={"TC", "FH"},
        all_players=pool,
        budget=75,
        free_hit_baseline=starters,
        rules=rules,
        current_gameweek=13,
        chip_windows={
            "TC": {
                "start_event": 1,
                "stop_event": 19,
                "remaining_uses": 1,
            },
            "FH": {
                "start_event": 1,
                "stop_event": 19,
                "remaining_uses": 1,
            },
        },
    ).recommend_chip_usage()

    assert result["use_chip"] == "TC"
    assert [(item["gameweek"], item["chip"]) for item in result["schedule"]] == [
        (13, "TC"),
        (14, "FH"),
    ]


def test_chip_schedule_defers_when_forecasts_do_not_cover_expiry_window():
    current = {
        "id": 1,
        "expected_points": 8,
        "wildcard_expected_points": 10,
        "wildcard_projection_available": True,
        "wildcard_confidence": 1.0,
        "expected_points_by_event": {"13": 8},
    }
    optimizer = ChipsOptimizer(
        [current],
        available={"FH", "WC"},
        all_players=[current],
        free_hit_squad={"starting_xi": [{"expected_points": 25}]},
        wildcard_squad={
            "starting_xi": [{
                "wildcard_expected_points": 60,
                "wildcard_projection_available": True,
                "wildcard_confidence": 1.0,
            }]
        },
        free_hit_baseline=[current],
        wildcard_baseline=[current],
        current_gameweek=13,
        chip_windows={
            chip: {
                "start_event": 1,
                "stop_event": 19,
                "remaining_uses": 1,
            }
            for chip in ("FH", "WC")
        },
    )

    result = optimizer.recommend_chip_usage()

    assert result["use_chip"] is None
    assert "complete per-gameweek projections" in result["recommendation"]["reason"]


def test_chip_optimizer_defers_positive_estimates_with_different_horizons():
    current = {
        "expected_points": 5,
        "wildcard_expected_points": 10,
        "wildcard_projection_available": True,
        "wildcard_confidence": 1.0,
        "expected_points_by_event": {str(event): 1 for event in range(1, 11)},
    }
    optimizer = ChipsOptimizer(
        [current],
        available={"FH", "WC"},
        free_hit_squad={"starting_xi": [{"expected_points": 25}]},
        wildcard_squad={"starting_xi": [{
            "wildcard_expected_points": 60,
            "wildcard_projection_available": True,
            "wildcard_confidence": 1.0,
        }]},
        free_hit_baseline=[{"expected_points": 5}],
        wildcard_baseline=[current],
    )

    result = optimizer.recommend_chip_usage()

    assert result["use_chip"] is None
    assert "different gameweek horizons" in result["recommendation"]["reason"]


def test_chip_optimizer_caps_absurd_wildcard_gain():
    players = [{"name": "Captain", "expected_points": 8}]
    optimizer = ChipsOptimizer(players, available={"WC"})
    optimizer.wildcard_squad = {"starting_xi": [{"name": "Wildcard star", "expected_points": 500, "wildcard_expected_points": 500}]}

    result = optimizer.recommend_chip_usage()

    assert result["use_chip"] is None


def test_chip_opportunities_use_independent_projected_gains():
    current = [{"name": "Captain", "expected_points": 10}]
    bench = [{"name": f"Bench {index}", "expected_points": 5} for index in range(4)]
    free_hit_squad = {"starting_xi": [{"expected_points": 40}]}
    wildcard_projection = {
        "wildcard_expected_points": 60,
        "wildcard_projection_available": True,
        "wildcard_confidence": 1.0,
    }
    optimizer = ChipsOptimizer(
        current,
        bench,
        available={"TC", "BB", "FH", "WC"},
        free_hit_squad=free_hit_squad,
        wildcard_squad={"starting_xi": [wildcard_projection]},
    )
    optimizer.players[0].update(wildcard_projection)
    optimizer.wildcard_squad["starting_xi"].append({
        "wildcard_expected_points": 60,
        "wildcard_projection_available": True,
        "wildcard_confidence": 1.0,
    })

    opportunities = optimizer.recommend_chip_usage()["opportunities"]

    assert opportunities["TC"]["expected_gain"] == 10
    assert opportunities["BB"]["expected_gain"] == 20
    assert opportunities["FH"]["expected_gain"] == 30
    assert opportunities["WC"]["expected_gain"] == 60


def test_squad_chips_compare_against_the_current_team_not_transfer_plan():
    current_team_player = {
        "expected_points": 10,
        "wildcard_expected_points": 10,
        "wildcard_projection_available": True,
        "wildcard_confidence": 1.0,
    }
    optimizer = ChipsOptimizer(
        [{"expected_points": 30}],
        available={"FH", "WC"},
        free_hit_squad={"starting_xi": [{"expected_points": 40}]},
        wildcard_squad={"starting_xi": [{
            "wildcard_expected_points": 40,
            "wildcard_projection_available": True,
            "wildcard_confidence": 1.0,
        }]},
        free_hit_baseline=[current_team_player],
        wildcard_baseline=[current_team_player],
    )

    opportunities = optimizer.recommend_chip_usage()["opportunities"]

    assert opportunities["FH"]["expected_gain"] == 30
    assert opportunities["WC"]["expected_gain"] == 30


def test_wildcard_gain_uses_multi_gameweek_baseline_lineup():
    players = []
    for position, count, weekly, horizon in (
        ("GKP", 2, 5, 5),
        ("DEF", 5, 10, 10),
        ("MID", 1, 30, 1),
        ("MID", 1, 1, 30),
        ("MID", 3, 10, 10),
        ("FWD", 3, 30, 30),
    ):
        for index in range(count):
            players.append({
                "id": f"{position}{index}-{len(players)}",
                "name": f"{position} {index}",
                "position": position,
                "team": len(players),
                "expected_points": weekly,
                "wildcard_expected_points": horizon,
                "wildcard_projection_available": True,
                "wildcard_confidence": 1.0,
                "expected_points_by_event": {"5": horizon},
            })

    weekly_lineup, _ = ChipsOptimizer.select_lineup(players)
    wildcard_lineup, _ = ChipsOptimizer.select_lineup(
        players, "wildcard_expected_points"
    )
    optimizer = ChipsOptimizer(
        weekly_lineup,
        available={"WC"},
        wildcard_baseline=wildcard_lineup,
        wildcard_squad={"starting_xi": wildcard_lineup},
    )

    assert optimizer.recommend_chip_usage()["opportunities"]["WC"]["expected_gain"] == 0


def test_squad_chips_include_full_legal_squad_and_lineup():
    players = []
    team_id = 0
    for position, count in (("GKP", 2), ("DEF", 5), ("MID", 5), ("FWD", 3)):
        for index in range(count):
            players.append({"id": f"{position}{index}", "name": f"{position} {index}", "position": position, "team": team_id, "price": 5, "expected_points": 5 + index})
            team_id += 1

    result = ChipsOptimizer(players[:11], players[11:], free_hit_gain=5, wildcard_gain=5, all_players=players, budget=100).recommend_chip_usage()

    squad = result["opportunities"]["FH"]["squad"]
    assert len(squad["players"]) == 15
    assert len(squad["starting_xi"]) == 11
    assert len(squad["bench"]) == 4
    assert result["opportunities"]["FH"]["persistence"] == "one_gameweek_then_revert"
    assert result["opportunities"]["WC"]["persistence"] == "permanent"


def test_wildcard_lineup_uses_multi_gameweek_projection_scores():
    players = []
    team_id = 0
    for position, count in (("GKP", 2), ("DEF", 5), ("MID", 5), ("FWD", 3)):
        for index in range(count):
            players.append({
                "id": f"{position}{index}",
                "name": f"{position} {index}",
                "position": position,
                "team": team_id,
                "price": 5,
                "expected_points": 20,
                "wildcard_expected_points": 20,
                "wildcard_projection_available": True,
                "wildcard_confidence": 1.0,
            })
            team_id += 1
    players[7]["expected_points"] = 1
    players[7]["wildcard_expected_points"] = 100
    players[12]["expected_points"] = 100
    players[12]["wildcard_expected_points"] = 1

    optimizer = ChipsOptimizer(all_players=players, budget=100)
    wildcard = optimizer.build_chip_squad("wildcard_expected_points")

    assert players[7] in wildcard["starting_xi"]
    assert players[12] not in wildcard["starting_xi"]


def test_projection_provides_multi_gameweek_wildcard_value():
    player = {"id": 1, "first_name": "Fit", "second_name": "Player", "team": 1, "ep_next": "6.0", "status": "a"}
    player["expected_points_by_event"] = {"4": 6, "5": 7, "6": 8}

    result = ProjectionEngine().project([player], [], gameweek=4, wildcard_horizon=3)[0]

    assert result["wildcard_expected_points"] == 21
    assert result["wildcard_confidence"] == 1.0
    assert result["wildcard_projection_available"] is True


def test_projection_estimates_minutes_from_historical_starts():
    player = {"id": 1, "first_name": "Regular", "second_name": "Starter", "team": 1, "ep_next": "6.0", "minutes": 360, "starts": 4, "status": "a"}

    result = ProjectionEngine().project([player], [], gameweek=4)[0]

    assert result["expected_minutes"] == 90


def test_projection_builds_multi_gameweek_forecast_from_fpl_and_understat_data():
    player = {
        "id": 1,
        "first_name": "",
        "second_name": "Player",
        "web_name": "Player",
        "team": 1,
        "element_type": 3,
        "element_type_name": "MID",
        "ep_next": "4.0",
        "status": "a",
        "minutes": 900,
        "total_points": 50,
        "goals_scored": 5,
        "assists": 3,
        "expected_goals": 5,
        "expected_assists": 2.5,
    }
    fixtures = [
        {"event": 1, "team_h": 1, "team_a": 10 + index, "finished": True}
        for index in range(10)
    ] + [
        {"event": 5, "team_h": 1, "team_a": 2, "team_a_name": "Beta"},
        {"event": 6, "team_h": 1, "team_a": 3, "team_a_name": "Beta"},
    ]

    result = ProjectionEngine().project(
        [player],
        fixtures,
        gameweek=5,
        wildcard_horizon=2,
        understat_stats={"Player": {"xG_per90": 0.5, "xAG_per90": 0.25}},
        understat_teams={"beta": {"xga_per_match": 2}},
        understat_league_xga=1,
        scoring_rules={
            "goals_scored": {"MID": 8},
            "assists": 4,
        },
    )[0]

    assert result["expected_points_by_event"] == {"5": 4.0, "6": 9.8}
    assert result["wildcard_expected_points"] == 13.8
    assert result["wildcard_projection_available"] is True
    assert result["understat_metrics"]["xG_per90"] == 0.5
    assert result["projection_sources_by_event"]["6"] == [
        "FPL player history",
        "FPL expected goals/assists",
        "Understat",
    ]


def test_lineup_selects_best_legal_formation():
    squad = [{"id": "g", "position": "GKP", "expected_points": 4}]
    squad += [{"id": f"d{index}", "position": "DEF", "expected_points": 3 + index} for index in range(5)]
    squad += [{"id": f"m{index}", "position": "MID", "expected_points": 3 + index} for index in range(5)]
    squad += [{"id": f"f{index}", "position": "FWD", "expected_points": 3 + index} for index in range(3)]
    starters, bench = ChipsOptimizer.select_lineup(squad)
    assert len(starters) == 11
    assert len(bench) == 3


def test_squad_and_lineup_use_supplied_fpl_roster_rules():
    positions = ["GKP"] * 2 + ["DEF"] * 4 + ["MID"] * 6 + ["FWD"] * 3
    squad_rules = {
        "position_quotas": {"GKP": 2, "DEF": 4, "MID": 6, "FWD": 3},
        "position_play_limits": {
            "GKP": (1, 1),
            "DEF": (2, 4),
            "MID": (2, 6),
            "FWD": (1, 3),
        },
        "squad_size": 15,
        "starting_size": 11,
        "team_limit": 2,
    }
    players = [
        {
            "id": index,
            "position": position,
            "team": index,
            "price": 5,
            "expected_points": index,
        }
        for index, position in enumerate(positions)
    ]

    squad = ChipsOptimizer.build_best_squad(players, 100, rules=squad_rules)
    starters, _ = ChipsOptimizer.select_lineup(squad, rules=squad_rules)

    assert len(squad) == squad_rules["squad_size"]
    assert len(starters) == squad_rules["starting_size"]
    for position, quota in squad_rules["position_quotas"].items():
        assert sum(player["position"] == position for player in squad) == quota
    for position, (minimum, maximum) in squad_rules["position_play_limits"].items():
        count = sum(player["position"] == position for player in starters)
        assert minimum <= count <= maximum


def test_backtest_metrics_are_calculated():
    result = BacktestMetrics.evaluate([2, 4, 6], [1, 5, 7])
    assert result["count"] == 3
    assert result["mae"] == 1.0