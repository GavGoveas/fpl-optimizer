import requests
from datetime import datetime

from src.config import settings
from src.data.fbref import FBRef
from src.data.fpl_api import FPLAPI
from src.data.news import News
from src.data.odds_api import OddsAPI
from src.data.soccerdata import SoccerData
from src.data.understat import Understat
from src.optimizer.chips import ChipsOptimizer
from src.optimizer.projections import ProjectionEngine
from src.optimizer.transfers import TransferOptimizer


class RecommendationService:
    """Assemble live FPL state and optional enrichment into one recommendation."""

    POSITIONS = {1: "GKP", 2: "DEF", 3: "MID", 4: "FWD"}
    CHIP_CODES = {"3xc": "TC", "bboost": "BB", "freehit": "FH", "wildcard": "WC"}

    def __init__(self, fpl=None, news=None, projection_engine=None, fbref=None, soccerdata=None, odds=None, understat=None):
        self.fpl = fpl or FPLAPI()
        self.news = news or News(settings.rss_urls, settings.gemini_api_key)
        self.projection_engine = projection_engine or ProjectionEngine()
        self.fbref = fbref or FBRef()
        self.soccerdata = soccerdata or SoccerData(settings.soccerdata_api_key, settings.soccerdata_url)
        self.odds = odds or OddsAPI(settings.odds_api_key, settings.odds_api_url)
        self.understat = understat or Understat()

    def build(self, manager_id=None, gameweek=None, news_items=None):
        manager_id = manager_id if manager_id is not None else settings.manager_id
        if manager_id is None:
            raise ValueError("FPL_MANAGER_ID must be configured")
        bootstrap = self.fpl.get_bootstrap()
        gameweek = gameweek if gameweek is not None else self.fpl.get_current_gameweek()
        if gameweek is None:
            raise ValueError("The FPL API did not identify a current or upcoming gameweek")
        manager = self.fpl.get_manager(manager_id)
        history = self.fpl.get_manager_history(manager_id)
        picks_data, source_gameweek = self._manager_picks(
            self.fpl,
            manager_id,
            gameweek,
            bootstrap,
            history,
        )
        picks = picks_data["picks"]
        manager_transfers = []
        if any(
            pick.get("purchase_price") is None and pick.get("selling_price") is None
            for pick in picks
        ):
            manager_transfers = self.fpl.get_manager_transfers(manager_id)
        purchase_prices, selling_prices = self._pick_prices(
            picks,
            source_gameweek,
            bootstrap.get("elements", []),
            manager_transfers,
            history,
        )
        team_value_tenths = manager.get("value")
        if team_value_tenths is None:
            team_value_tenths = manager.get("last_deadline_value")
        bank_tenths = manager.get("bank")
        if bank_tenths is None:
            bank_tenths = manager.get("last_deadline_bank")
        if team_value_tenths is None or bank_tenths is None:
            raise ValueError("FPL manager response is missing team value or bank")
        team_value = team_value_tenths / 10
        bank = bank_tenths / 10
        news_items = news_items if news_items is not None else self.news.fetch_news()
        classified_news = self.news.summarize_with_gemini(news_items, model=settings.gemini_model)
        if isinstance(classified_news, dict):
            news_items = classified_news["source_items"]
            gemini_source = True
        else:
            gemini_source = False
        fixtures = self.fpl.get_fixtures()
        team_names = {team["id"]: team["name"] for team in bootstrap.get("teams", [])}
        fixtures = [
            {
                **fixture,
                "team_h_name": team_names.get(fixture.get("team_h"), ""),
                "team_a_name": team_names.get(fixture.get("team_a"), ""),
            }
            for fixture in fixtures
        ]
        gameweek_fixtures = [fixture for fixture in fixtures if fixture.get("event") == gameweek]
        season = self._understat_season(bootstrap)
        enrichment = self._fetch_enrichment(gameweek, gameweek_fixtures, season)
        if gemini_source:
            enrichment["available_sources"].append("Gemini")
        gemini_error = getattr(self.news, "last_error", None)
        if gemini_error:
            enrichment["errors"]["Gemini"] = gemini_error
        elements = [dict(player, team_name=team_names.get(player.get("team"), "")) for player in bootstrap["elements"]]
        projected = self.projection_engine.project(
            elements, fixtures, gameweek, news_items,
            enrichment["fbref"], enrichment["odds"],
            wildcard_horizon=settings.wildcard_horizon,
            understat_stats=enrichment["understat"].get("players", {}),
            understat_teams=enrichment["understat"].get("teams", {}),
            understat_league_xga=enrichment["understat"].get("league_xga_per_match"),
        )
        for player in projected:
            player["external_injury_update"] = self._find_external_injury(
                player, enrichment.get("injuries")
            )
        by_id = {player["id"]: self._normalize(player) for player in projected}
        squad = []
        for pick in picks:
            player = by_id[pick["element"]]
            player["purchase_price"] = purchase_prices.get(player["id"])
            if player["id"] in selling_prices:
                player["selling_price"] = selling_prices[player["id"]]
            squad.append(player)
        squad_sell_value = sum(TransferOptimizer._selling_price(player) for player in squad)
        budget = squad_sell_value + bank
        squad_ids = {player["id"] for player in squad}
        players = [player for player in by_id.values() if player["id"] not in squad_ids]
        max_free_transfers = FPLAPI.free_transfer_cap(bootstrap)
        current_free_transfers = self.fpl.remaining_free_transfers(history, gameweek, max_free_transfers)
        free_transfers = current_free_transfers
        transfer_analysis = TransferOptimizer(
            squad=squad,
            players=players,
            bank=bank,
            free_transfers=free_transfers,
        ).analyze_transfer_hits()
        transfer_squad = self._apply_transfers(squad, transfer_analysis["transfers"])
        starting, bench = ChipsOptimizer.select_lineup(transfer_squad)
        current_starting, _ = ChipsOptimizer.select_lineup(squad)
        current_wildcard_starting, _ = ChipsOptimizer.select_lineup(
            squad, "wildcard_expected_points"
        )
        available_chips = self._available_chips(bootstrap.get("chips", []), history, gameweek)
        all_players = list(by_id.values())
        chip_optimizer = ChipsOptimizer(
            starting,
            bench,
            available=available_chips,
            all_players=all_players,
            budget=budget,
            free_hit_baseline=current_starting,
            wildcard_baseline=current_wildcard_starting,
        )
        free_hit_squad = chip_optimizer.build_chip_squad("expected_points")
        wildcard_squad = chip_optimizer.build_chip_squad("wildcard_expected_points")
        chip_optimizer.free_hit_squad = free_hit_squad
        chip_optimizer.wildcard_squad = wildcard_squad
        chip_optimizer.free_hit_gain = self._lineup_gain(starting, free_hit_squad["starting_xi"] if free_hit_squad else [], "expected_points")
        chip_optimizer.wildcard_gain = self._lineup_gain(starting, wildcard_squad["starting_xi"] if wildcard_squad else [], "wildcard_expected_points")
        chip_analysis = chip_optimizer.recommend_chip_usage()
        selected_chip = chip_analysis.get("use_chip")
        selected_chip_squad = chip_analysis.get("opportunities", {}).get(selected_chip, {}).get("squad") if selected_chip else None
        if selected_chip in {"FH", "WC"} and selected_chip_squad:
            starting = selected_chip_squad["starting_xi"]
            bench = selected_chip_squad["bench"]
        captain = max(starting, key=self._captain_score, default=None)
        vice_candidates = [player for player in starting if not captain or player["id"] != captain["id"]]
        vice_captain = max(vice_candidates, key=self._captain_score, default=None)
        if selected_chip_squad:
            selected_chip_squad["captain"] = captain
            selected_chip_squad["vice_captain"] = vice_captain
        captain_candidates = [
            {
                "name": player["name"],
                "position": player["position"],
                "captain_score": round(self._captain_score(player), 2),
                "expected_points": player.get("expected_points", 0),
                "expected_minutes": player.get("expected_minutes", 0),
                "fixture_difficulty": player.get("fixture_difficulty"),
                "clean_sheet_probability": player.get("clean_sheet_probability"),
                "attacking_involvement": player.get("attacking_involvement", 0),
                "set_piece_involvement": player.get("set_piece_involvement", 0),
                "anytime_goal_probability": player.get("anytime_goal_probability", 0),
            }
            for player in sorted(starting, key=self._captain_score, reverse=True)
        ]
        recommendation = {
            "manager_id": manager_id,
            "gameweek": gameweek,
            "source_gameweek": source_gameweek,
            "manager_name": manager.get("name"),
            "team_value": team_value,
            "squad_sell_value": squad_sell_value,
            "bank": bank,
            "budget": budget,
            "current_free_transfers": current_free_transfers,
            "free_transfers": free_transfers,
            "transfers": transfer_analysis,
            "chips": chip_analysis,
            "starting_xi": starting,
            "bench": bench,
            "captain": captain,
            "vice_captain": vice_captain,
            "captain_candidates": captain_candidates,
            "availability_warnings": [
                {
                    "name": player["name"],
                    "status": player.get("status", "a"),
                    "chance_of_playing_next_round": player.get("chance_of_playing_next_round"),
                    "availability": player.get("availability"),
                    "external_update": player.get("external_injury_update"),
                }
                for player in transfer_squad
                if player.get("availability") is None
                or player.get("status", "a") != "a"
                or player.get("chance_of_playing_next_round") is not None
                and player["chance_of_playing_next_round"] < 100
                or player.get("external_injury_update") is not None
            ],
            "sources": ["FPL API"] + (["RSS news"] if news_items else []) + enrichment["available_sources"],
            "source_errors": enrichment["errors"],
        }
        recommendation["validation"] = self.validate_recommendation(recommendation, gameweek_fixtures, bootstrap)
        if not recommendation["validation"]["valid"]:
            raise ValueError("Recommendation validation failed: " + "; ".join(recommendation["validation"]["errors"]))
        return recommendation

    @classmethod
    def _manager_picks(cls, fpl, manager_id, target_gameweek, bootstrap, history):
        try:
            response = fpl.get_manager_picks(manager_id, target_gameweek)
            if not isinstance(response, dict) or not isinstance(response.get("picks"), list):
                raise ValueError(f"FPL returned an invalid picks response for GW {target_gameweek}")
            return response, target_gameweek
        except requests.HTTPError as error:
            if getattr(getattr(error, "response", None), "status_code", None) != 404:
                raise
            target_error = error

        free_hit_events = {
            event for event, chips in FPLAPI._chips_by_event(history).items()
            if "freehit" in chips
        }
        source_gameweeks = sorted(
            {
                int(event["id"])
                for event in bootstrap.get("events", [])
                if event.get("id") is not None and int(event["id"]) < target_gameweek
            },
            reverse=True,
        )
        for source_gameweek in source_gameweeks:
            if source_gameweek in free_hit_events:
                continue
            try:
                response = fpl.get_manager_picks(manager_id, source_gameweek)
            except requests.HTTPError as error:
                if getattr(getattr(error, "response", None), "status_code", None) == 404:
                    continue
                raise
            if not isinstance(response, dict) or not isinstance(response.get("picks"), list):
                raise ValueError(f"FPL returned an invalid picks response for GW {source_gameweek}")
            return response, source_gameweek
        raise RuntimeError(
            f"FPL has not published GW {target_gameweek} picks and no earlier non-Free-Hit squad was available"
        ) from target_error

    @staticmethod
    def _pick_prices(picks, source_gameweek, elements=None, transfers=None, history=None):
        purchase_prices = {}
        selling_prices = {}
        missing_prices = []
        elements_by_id = {
            element["id"]: element for element in (elements or [])
            if element.get("id") is not None
        }
        free_hit_events = {
            int(event) for event, chips in FPLAPI._chips_by_event(history or {}).items()
            if "freehit" in chips
        }
        latest_incoming = {}
        if transfers is not None and not isinstance(transfers, list):
            raise ValueError("FPL manager transfers response must be a list")
        for transfer in transfers or []:
            element = transfer.get("element_in")
            event = transfer.get("event")
            cost = transfer.get("element_in_cost")
            if element is None or event is None or cost is None:
                continue
            event = int(event)
            if event > source_gameweek or event in free_hit_events:
                continue
            timestamp = str(transfer.get("time") or "")
            if element not in latest_incoming or (event, timestamp) > latest_incoming[element][:2]:
                latest_incoming[element] = (event, timestamp, float(cost) / 10)
        for pick in picks:
            element = pick.get("element")
            purchase_price = pick.get("purchase_price")
            selling_price = pick.get("selling_price")
            if element is None:
                raise ValueError(f"FPL GW {source_gameweek} pick is missing its player ID")
            if purchase_price is not None:
                purchase_prices[element] = float(purchase_price) / 10
            if selling_price is not None:
                selling_prices[element] = float(selling_price) / 10
            if purchase_price is None and selling_price is None:
                transfer_price = latest_incoming.get(element)
                if transfer_price is not None:
                    purchase_prices[element] = transfer_price[2]
                    continue
                player = elements_by_id.get(element, {})
                current_cost = player.get("now_cost")
                cost_change = player.get("cost_change_start")
                if current_cost is not None and cost_change is not None:
                    purchase_prices[element] = (float(current_cost) - float(cost_change)) / 10
                else:
                    missing_prices.append(element)
        if missing_prices:
            raise ValueError(
                f"FPL could not reconstruct purchase prices for GW {source_gameweek} "
                f"player IDs: {', '.join(map(str, missing_prices))}"
            )
        return purchase_prices, selling_prices

    @classmethod
    def _available_chips(cls, chip_rules, history, gameweek):
        available = set()
        if not isinstance(chip_rules, list):
            return available
        history_chips = history.get("chips", [])
        for rule in chip_rules:
            chip_name = "".join(character for character in str(rule.get("name", "")).lower() if character.isalnum())
            chip_code = cls.CHIP_CODES.get(chip_name)
            start_event = rule.get("start_event")
            stop_event = rule.get("stop_event")
            if chip_code is None or start_event is None or stop_event is None:
                continue
            start_event = int(start_event)
            stop_event = int(stop_event)
            if not start_event <= gameweek <= stop_event:
                continue
            used = sum(
                1
                for chip in history_chips
                if "".join(character for character in str(chip.get("name", "")).lower() if character.isalnum()) == chip_name
                and start_event <= int(chip.get("event", 0)) <= stop_event
            )
            if used < int(rule.get("number", 0)):
                available.add(chip_code)
        return available

    @classmethod
    def validate_recommendation(cls, recommendation, fixtures, bootstrap):
        errors = []
        starting = recommendation.get("starting_xi", [])
        bench = recommendation.get("bench", [])
        all_players = starting + bench
        player_ids = [player.get("id") for player in all_players]
        if len(starting) != 11 or len(bench) != 4:
            errors.append("lineup must contain exactly 11 starters and 4 bench players")
        if len(set(player_ids)) != len(player_ids):
            errors.append("lineup contains duplicate players")
        if not fixtures:
            errors.append("no fixtures were returned for the target gameweek")
        if not recommendation.get("captain") or recommendation["captain"].get("id") not in {player.get("id") for player in starting}:
            errors.append("captain is not in the starting XI")
        if not recommendation.get("vice_captain") or recommendation["vice_captain"].get("id") not in {player.get("id") for player in starting}:
            errors.append("vice-captain is not in the starting XI")
        transfer = recommendation.get("transfers", {})
        final_ids = set(player_ids)
        if recommendation.get("chips", {}).get("use_chip") not in {"FH", "WC"}:
            for move in transfer.get("transfers", []):
                outgoing_id = move.get("player_out", {}).get("id")
                incoming_id = move.get("player_in", {}).get("id")
                if outgoing_id in final_ids:
                    errors.append(f"transferred-out player remains in final squad: {move.get('player_out', {}).get('name', outgoing_id)}")
                if incoming_id not in final_ids:
                    errors.append(f"transferred-in player is missing from final squad: {move.get('player_in', {}).get('name', incoming_id)}")
        if recommendation.get("chips", {}).get("use_chip") == "BB":
            unavailable_bench = [
                player.get("name", "unknown") for player in bench
                if float(player.get("minutes_probability", 0) or 0) <= 0 or float(player.get("availability", 0) or 0) <= 0
            ]
            if unavailable_bench:
                errors.append("Bench Boost bench includes unavailable players: " + ", ".join(unavailable_bench))
        captain = recommendation.get("captain") or {}
        if captain.get("position") in {"DEF", "GKP"}:
            evidence = sum(float(captain.get(field, 0) or 0) for field in ("attacking_involvement", "set_piece_involvement", "anytime_goal_probability"))
            if evidence <= 0:
                errors.append("defensive captain has no live attacking, set-piece, or goal evidence")
        return {"valid": not errors, "errors": errors, "checks": {"fixtures": bool(fixtures), "lineup": len(starting) == 11 and len(bench) == 4, "captain": bool(recommendation.get("captain")), "bench_boost": recommendation.get("chips", {}).get("use_chip") != "BB" or not errors}}

    @staticmethod
    def _apply_transfers(squad, transfers):
        updated = list(squad)
        for transfer in transfers:
            outgoing_id = transfer.get("player_out", {}).get("id")
            incoming = transfer.get("player_in")
            if outgoing_id is None or not incoming:
                continue
            outgoing_index = next((index for index, player in enumerate(updated) if player.get("id") == outgoing_id), None)
            if outgoing_index is not None and not any(player.get("id") == incoming.get("id") for player in updated):
                updated[outgoing_index] = incoming
        return updated

    @staticmethod
    def _captain_score(player):
        projected = float(player.get("expected_points", 0) or 0)
        fixture_difficulty = player.get("fixture_difficulty")
        fixture_factor = 1.0 if fixture_difficulty is None else max(0.7, min(1.2, 1.15 - (float(fixture_difficulty) - 1) * 0.125))
        evidence = float(player.get("attacking_involvement", 0) or 0) + float(player.get("set_piece_involvement", 0) or 0) + float(player.get("anytime_goal_probability", 0) or 0)
        if player.get("position") in {"DEF", "GKP"} and evidence <= 0:
            return 0.0
        return projected * fixture_factor * (1.0 + min(0.25, float(player.get("anytime_goal_probability", 0) or 0)))

    @staticmethod
    def _understat_season(bootstrap):
        deadlines = []
        for event in bootstrap.get("events", []):
            deadline = event.get("deadline_time")
            if not deadline:
                continue
            try:
                deadlines.append(datetime.fromisoformat(str(deadline).replace("Z", "+00:00")))
            except ValueError:
                continue
        if not deadlines:
            return None
        season_start = min(deadlines)
        return season_start.year - (1 if season_start.month <= 6 else 0)

    def _fetch_enrichment(self, gameweek=None, fixtures=None, season=None):
        values = {"fbref": {}, "odds": [], "understat": {}, "available_sources": [], "errors": {}}
        fixtures = fixtures if fixtures is not None else self.fpl.get_current_gameweek_fixtures(gameweek) if gameweek is not None else self.fpl.get_fixtures()
        providers = (("FBRef", self.fbref, "fetch_player_stats"),)
        if season is not None:
            providers += (("Understat", self.understat, "fetch_season_stats"),)
        else:
            values["errors"]["Understat"] = "FPL event deadlines are unavailable; season could not be determined"
        if settings.soccerdata_api_key:
            providers += (("Soccerdata", self.soccerdata, "get_injury_updates"),)
        if settings.odds_api_key:
            providers += (("Odds API", self.odds, "get_player_goal_scorer_market"),)
        for name, provider, method_name in providers:
            try:
                if name == "Odds API":
                    result = provider.get_player_goal_scorer_market(sport="soccer_epl", region="uk", fpl_fixtures=fixtures)
                elif name == "Understat":
                    result = provider.fetch_season_stats(season)
                elif name == "Soccerdata":
                    result = provider.get_injury_updates()
                else:
                    result = getattr(provider, method_name)()
                if name == "FBRef":
                    if result:
                        values["fbref"] = result
                        values["available_sources"].append(name)
                    else:
                        values["errors"][name] = "No player statistics were returned"
                elif name == "Understat":
                    if result.get("players"):
                        values["understat"] = result
                        values["available_sources"].append(name)
                    else:
                        values["errors"][name] = "No player statistics were returned"
                elif name == "Odds API":
                    if result:
                        values["odds"] = result
                        values["available_sources"].append(name)
                    else:
                        values["errors"][name] = "No player goal-scorer odds were returned"
                elif name == "Soccerdata":
                    if isinstance(result, dict) and result.get("available") is False:
                        values["errors"][name] = "Provider reports that injury data is unavailable"
                    else:
                        values["injuries"] = result
                        values["available_sources"].append(name)
                elif result:
                    values["available_sources"].append(name)
            except Exception as error:
                if isinstance(error, requests.RequestException):
                    status = getattr(getattr(error, "response", None), "status_code", None)
                    if name == "FBRef" and status == 403:
                        detail = "HTTP 403; upstream denied access and no FBRef data was used"
                    else:
                        detail = f"HTTP {status}" if status is not None else type(error).__name__
                    values["errors"][name] = f"{type(error).__name__}: {detail}"
                else:
                    values["errors"][name] = f"{type(error).__name__}: {error}"
        return values

    @classmethod
    def _normalize(cls, player):
        return {
            "id": player["id"],
            "name": f"{player.get('first_name', '')} {player.get('second_name', '')}".strip(),
            "position": cls.POSITIONS[player["element_type"]],
            "price": player["now_cost"] / 10,
            "team": player["team"],
            "expected_points": player["expected_points"],
            "wildcard_expected_points": player["wildcard_expected_points"],
            "wildcard_confidence": player["wildcard_confidence"],
            "wildcard_projection_available": player.get("wildcard_projection_available", False),
            "expected_points_by_event": player.get("expected_points_by_event", {}),
            "projection_sources_by_event": player.get("projection_sources_by_event", {}),
            "availability": player.get("availability", 1.0),
            "status": player.get("status", "a"),
            "chance_of_playing_next_round": player.get("chance_of_playing_next_round"),
            "expected_minutes": player["expected_minutes"],
            "minutes_probability": player.get("minutes_probability"),
            "clean_sheet_probability": player.get("clean_sheet_probability"),
            "fixture_difficulty": player.get("fixture_difficulty"),
            "external_injury_update": player.get("external_injury_update"),
            "attacking_involvement": player.get("attacking_involvement", 0),
            "set_piece_involvement": player.get("set_piece_involvement", 0),
            "anytime_goal_probability": player.get("anytime_goal_probability", 0),
            "distribution": player.get("distribution", {}),
            "form": player.get("form"),
        }

    @staticmethod
    def _find_external_injury(player, payload):
        if isinstance(payload, dict):
            records = payload.get("results", payload.get("injuries", payload.get("data", [])))
        else:
            records = payload
        if not isinstance(records, list):
            return None
        names = {
            "".join(character for character in value.lower() if character.isalnum())
            for value in (player.get("name", ""), player.get("web_name", ""))
            if isinstance(value, str) and value
        }
        for record in records:
            if not isinstance(record, dict):
                continue
            external_name = record.get("player_name") or record.get("name") or record.get("player")
            if isinstance(external_name, dict):
                external_name = external_name.get("name")
            if not isinstance(external_name, str):
                continue
            normalized_name = "".join(
                character for character in external_name.lower() if character.isalnum()
            )
            if normalized_name in names:
                return record
        return None

    @staticmethod
    def _replacement_gain(current_players, candidate_players):
        candidates_by_position = {}
        for player in candidate_players:
            candidates_by_position.setdefault(player["position"], []).append(player)
        used = set()
        gain = 0.0
        for current in current_players:
            options = sorted(
                (player for player in candidates_by_position.get(current["position"], []) if player["id"] not in used),
                key=lambda player: player["expected_points"],
                reverse=True,
            )
            if options:
                replacement = options[0]
                difference = replacement["expected_points"] - current["expected_points"]
                if difference > 0:
                    gain += difference
                    used.add(replacement["id"])
        return round(gain, 2)

    @staticmethod
    def _lineup_gain(current_players, proposed_players, score_field="expected_points"):
        current_points = sum(player.get(score_field, 0) for player in current_players)
        proposed_points = sum(player.get(score_field, 0) for player in proposed_players)
        return round(max(0.0, proposed_points - current_points), 2)