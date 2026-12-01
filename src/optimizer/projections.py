import math
import unicodedata
from datetime import datetime, timedelta, timezone


class ProjectionEngine:
    GOAL_POINTS = {1: 6, 2: 6, 3: 5, 4: 4}
    ASSIST_POINTS = 3

    def project(
        self,
        players,
        fixtures=None,
        gameweek=None,
        news=None,
        fbref_stats=None,
        odds=None,
        wildcard_horizon=3,
        news_freshness_hours=72,
        prediction_time=None,
        understat_stats=None,
        understat_teams=None,
        understat_league_xga=None,
        scoring_rules=None,
        sportmonks_stats=None,
    ):
        fixtures = fixtures or []
        understat_stats = understat_stats or {}
        sportmonks_stats = sportmonks_stats or {}
        understat_teams = understat_teams or {}
        played_matches = self._played_matches(fixtures)
        fixture_map = self._fixture_map(fixtures or [], gameweek)
        now = prediction_time or datetime.now(timezone.utc)
        if now.tzinfo is None:
            raise ValueError("prediction_time must be timezone-aware")
        freshness_limit = timedelta(hours=max(0.0, float(news_freshness_hours)))
        news_items = [item for item in (news or []) if self._news_is_fresh(item, now, freshness_limit)]
        projections = []
        for player in players:
            name = f"{player.get('first_name', '')} {player.get('second_name', '')}".strip()
            base = float(player.get("ep_next") or 0)
            difficulty = fixture_map.get(player.get("team"))
            player_fixtures = [
                fixture for fixture in fixtures
                if fixture.get("event") == gameweek
                and player.get("team") in (fixture.get("team_h"), fixture.get("team_a"))
            ]
            fixture_count = len(player_fixtures)
            availability = self._availability(player, name, news_items)
            minutes_probability = self._minutes_probability(player, name, news_items)
            source_stats = self._lookup_stats(fbref_stats or {}, player, name)
            understat_player = self._lookup_stats(understat_stats, player, name)
            sportmonks_player = self._lookup_stats(sportmonks_stats, player, name)
            combined_stats = dict(understat_player)
            combined_stats.update(source_stats)
            if not combined_stats.get("xG"):
                combined_stats.update(sportmonks_player)
            attacking_signal, set_piece_signal = self._captain_evidence(name, {name: combined_stats}, player)
            goal_probability = self._player_goal_probability(player, odds or [])
            xg_per90 = self._expected_rate(
                player, source_stats, understat_player, sportmonks_player, "xg"
            )
            xa_per90 = self._expected_rate(
                player, source_stats, understat_player, sportmonks_player, "xa"
            )
            expected_goals = xg_per90 * minutes_probability if xg_per90 is not None else None
            expected_assists = xa_per90 * minutes_probability if xa_per90 is not None else None
            event_points = {}
            projection_sources = {}
            covered_events = 0
            expected_points_by_event = player.get("expected_points_by_event", {})
            first_event = gameweek if gameweek is not None else 1
            horizon_events = range(first_event, first_event + max(0, wildcard_horizon))
            for event in horizon_events:
                given_points = expected_points_by_event.get(str(event), expected_points_by_event.get(event))
                event_fixtures = [
                    fixture for fixture in fixtures
                    if fixture.get("event") == event
                    and player.get("team") in (fixture.get("team_h"), fixture.get("team_a"))
                ]
                if given_points is not None:
                    points = float(given_points)
                    sources = ["Provided event forecast"]
                elif not event_fixtures:
                    points = 0.0
                    sources = ["FPL fixtures"]
                elif event == gameweek and player.get("ep_next") is not None:
                    points = base * (availability if availability is not None else 1.0)
                    sources = ["FPL API"]
                else:
                    points = self._historical_fixture_projection(
                        player,
                        xg_per90,
                        xa_per90,
                        played_matches.get(player.get("team"), 0),
                        event_fixtures,
                        understat_teams,
                        understat_league_xga,
                        scoring_rules,
                    )
                    sources = self._historical_projection_sources(
                        player,
                        source_stats,
                        understat_player,
                        sportmonks_player,
                    )
                if points is None:
                    continue
                event_points[str(event)] = round(points, 2)
                projection_sources[str(event)] = sources
                covered_events += 1
            horizon_points = sum(event_points.values())
            horizon_size = max(0, wildcard_horizon)
            enriched = dict(player)
            enriched.update({
                "name": name,
                "fixture_difficulty": difficulty,
                "availability": availability,
                "expected_minutes": round(90 * minutes_probability, 1),
                "expected_points": round(base * (availability if availability is not None else 1.0), 2) if fixture_count else 0.0,
                "availability_verified": availability is not None,
                "wildcard_expected_points": round(horizon_points, 2),
                "wildcard_confidence": round(covered_events / horizon_size, 2) if horizon_size else 0.0,
                "wildcard_projection_available": bool(horizon_size and covered_events == horizon_size),
                "expected_points_by_event": event_points,
                "projection_sources_by_event": projection_sources,
                "fixture_count": fixture_count,
                "attacking_involvement": round(attacking_signal, 4),
                "set_piece_involvement": round(set_piece_signal, 4),
                "anytime_goal_probability": round(goal_probability, 4),
            })
            enriched["minutes_probability"] = round(minutes_probability, 3)
            clean_sheet_probability = self._fixture_clean_sheet_probability(fixtures, player.get("team"), gameweek)
            enriched["clean_sheet_probability"] = clean_sheet_probability
            enriched["expected_goals"] = expected_goals
            enriched["expected_assists"] = expected_assists
            enriched["fbref_metrics"] = source_stats
            enriched["understat_metrics"] = understat_player
            enriched["sportmonks_metrics"] = sportmonks_player
            projections.append(enriched)
        return projections

    @staticmethod
    def _played_matches(fixtures):
        counts = {}
        for fixture in fixtures:
            if not fixture.get("finished"):
                continue
            for key in ("team_h", "team_a"):
                team = fixture.get(key)
                if team is not None:
                    counts[team] = counts.get(team, 0) + 1
        return counts

    @classmethod
    def _lookup_stats(cls, stats, player, name):
        names = [name, player.get("web_name", "")]
        normalized_names = {cls._normalize_name(value) for value in names if value}
        for key, values in stats.items():
            if cls._normalize_name(key) in normalized_names and isinstance(values, dict):
                return values
        return {}

    @classmethod
    def _expected_rate(
        cls, player, fbref_stats, understat_stats, sportmonks_stats, metric
    ):
        rates = []
        fpl_minutes = cls._number(player.get("minutes"))
        fpl_metric = cls._number(player.get("expected_goals" if metric == "xg" else "expected_assists"))
        if fpl_minutes and fpl_metric is not None:
            rates.append(fpl_metric * 90 / fpl_minutes)
        understat_rate = cls._number(understat_stats.get("xG_per90" if metric == "xg" else "xAG_per90"))
        if understat_rate is not None:
            rates.append(understat_rate)
        fbref_metric = cls._number(fbref_stats.get("xG" if metric == "xg" else "xAG"))
        fbref_nineties = cls._number(fbref_stats.get("90s"))
        if fbref_metric is not None and fbref_nineties:
            rates.append(fbref_metric / fbref_nineties)
        sportmonks_rate = cls._number(
            sportmonks_stats.get("xG_per90" if metric == "xg" else "xA_per90")
        )
        if sportmonks_rate is not None:
            rates.append(sportmonks_rate)
        return sum(rates) / len(rates) if rates else None

    @classmethod
    def _historical_projection_sources(
        cls, player, fbref_stats, understat_stats, sportmonks_stats=None
    ):
        sportmonks_stats = sportmonks_stats or {}
        sources = ["FPL player history"]
        if (
            cls._number(player.get("minutes"))
            and cls._number(player.get("expected_goals")) is not None
            and cls._number(player.get("expected_assists")) is not None
        ):
            sources.append("FPL expected goals/assists")
        if (
            cls._number(understat_stats.get("xG_per90")) is not None
            or cls._number(understat_stats.get("xAG_per90")) is not None
        ):
            sources.append("Understat")
        if (
            cls._number(fbref_stats.get("90s"))
            and (
                cls._number(fbref_stats.get("xG")) is not None
                or cls._number(fbref_stats.get("xAG")) is not None
            )
        ):
            sources.append("FBRef")
        if (
            cls._number(sportmonks_stats.get("xG_per90")) is not None
            or cls._number(sportmonks_stats.get("xA_per90")) is not None
        ):
            sources.append("SportMonks")
        return sources

    @classmethod
    def _historical_fixture_projection(
        cls,
        player,
        xg_per90,
        xa_per90,
        played_matches,
        fixtures,
        understat_teams,
        league_xga_per_match,
        scoring_rules=None,
    ):
        minutes = cls._number(player.get("minutes"))
        total_points = cls._number(player.get("total_points"))
        if not minutes or not played_matches or total_points is None or xg_per90 is None or xa_per90 is None:
            return None
        future_minutes = minutes / played_matches
        if scoring_rules is None:
            goal_points = cls.GOAL_POINTS.get(player.get("element_type"))
            assist_points = cls.ASSIST_POINTS
        else:
            goal_points = cls._number(
                scoring_rules.get("goals_scored", {}).get(
                    player.get("element_type_name")
                )
            )
            assist_points = cls._number(scoring_rules.get("assists"))
        if goal_points is None or assist_points is None:
            return None
        actual_attack_points = (
            cls._number(player.get("goals_scored")) or 0
        ) * goal_points + (cls._number(player.get("assists")) or 0) * assist_points
        residual_per90 = (total_points - actual_attack_points) * 90 / minutes
        attack_points_per90 = xg_per90 * goal_points + xa_per90 * assist_points
        points = 0.0
        for fixture in fixtures:
            factor = cls._opponent_factor(
                player,
                fixture,
                understat_teams,
                league_xga_per_match,
            )
            points += (
                residual_per90 + attack_points_per90 * factor
            ) * future_minutes / 90
        return points

    @classmethod
    def _opponent_factor(cls, player, fixture, understat_teams, league_xga_per_match):
        if not league_xga_per_match or league_xga_per_match <= 0:
            return 1.0
        opponent_name = None
        if fixture.get("team_h") == player.get("team"):
            opponent_name = fixture.get("team_a_name")
        elif fixture.get("team_a") == player.get("team"):
            opponent_name = fixture.get("team_h_name")
        opponent = understat_teams.get(cls._normalize_name(opponent_name), {})
        opponent_xga = cls._number(opponent.get("xga_per_match"))
        if opponent_xga is None:
            return 1.0
        return opponent_xga / league_xga_per_match

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None

    @staticmethod
    def _fixture_map(fixtures, gameweek):
        values = {}
        for fixture in fixtures:
            if gameweek is not None and fixture.get("event") != gameweek:
                continue
            for team_key, difficulty_key in (("team_h", "team_h_difficulty"), ("team_a", "team_a_difficulty")):
                team = fixture.get(team_key)
                difficulty = fixture.get(difficulty_key)
                if team is not None and difficulty is not None:
                    values.setdefault(team, []).append(float(difficulty))
        return {team: sum(scores) / len(scores) for team, scores in values.items()}

    @staticmethod
    def _availability(player, name, news_items):
        if player.get("status", "a") in {"i", "s", "u"}:
            return 0.0
        chance = player.get("chance_of_playing_next_round")
        if chance is not None and chance <= 25:
            return 0.0
        normalized_name = ProjectionEngine._normalize_name(name)
        for item in news_items:
            analysis = item.get("gemini_analysis")
            if not isinstance(analysis, dict):
                continue
            names = [ProjectionEngine._normalize_name(value) for value in analysis.get("player_names", [])]
            if normalized_name not in names:
                continue
            status = str(analysis.get("status", "unknown")).lower()
            if status in {"injured", "suspended", "ruled_out"}:
                return 0.0
            if status == "doubtful":
                probability = analysis.get("availability_probability", analysis.get("minutes_probability"))
                if probability is not None:
                    return max(0.0, min(1.0, float(probability)))
                continue
            if status in {"available", "expected_to_start"}:
                return 1.0
        if chance is not None:
            return max(0.0, min(1.0, float(chance) / 100))
        if player.get("status") == "d":
            return None
        return 1.0

    @staticmethod
    def _minutes_probability(player, name, news_items):
        chance = player.get("chance_of_playing_next_round")
        if chance is not None:
            return max(0.0, min(1.0, float(chance) / 100))
        normalized_name = ProjectionEngine._normalize_name(name)
        for item in news_items:
            analysis = item.get("gemini_analysis")
            if not isinstance(analysis, dict):
                continue
            names = [ProjectionEngine._normalize_name(value) for value in analysis.get("player_names", [])]
            if normalized_name in names and analysis.get("minutes_probability") is not None:
                try:
                    return max(0.0, min(1.0, float(analysis["minutes_probability"])))
                except (TypeError, ValueError):
                    continue
        minutes = float(player.get("minutes", 0) or 0)
        starts = float(player.get("starts", 0) or 0)
        if minutes <= 0:
            return 0.0
        historical_start_rate = starts / max(1.0, minutes / 90)
        return max(0.0, min(1.0, historical_start_rate))

    @staticmethod
    def _news_is_fresh(item, now, freshness_limit):
        timestamp = item.get("published_at_utc")
        if not timestamp:
            return False
        try:
            published = datetime.fromisoformat(str(timestamp).replace("Z", "+00:00"))
        except ValueError:
            return False
        if published.tzinfo is None:
            return False
        age = now.astimezone(timezone.utc) - published.astimezone(timezone.utc)
        return timedelta(0) <= age <= freshness_limit

    @staticmethod
    def _normalize_name(value):
        normalized = unicodedata.normalize("NFKD", str(value or ""))
        ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
        return "".join(ch.lower() for ch in ascii_name if ch.isalnum())

    @staticmethod
    def _captain_evidence(name, stats, player):
        values = stats.get(name, {})
        attacking = sum(float(values.get(key, 0) or 0) for key in ("xG", "xAG", "Gls", "Ast", "Sh", "SoT"))
        set_piece = sum(float(values.get(key, 0) or 0) for key in ("PK", "FK", "CK"))
        attacking += sum(float(player.get(key, 0) or 0) for key in ("goals", "assists", "shots", "key_passes"))
        set_piece += sum(float(player.get(key, 0) or 0) for key in ("penalties_order", "corners_order", "direct_freekicks_order"))
        return attacking, set_piece

    @staticmethod
    def _player_goal_probability(player, odds):
        player_name = ProjectionEngine._normalize_name(player.get("name") or f"{player.get('first_name', '')} {player.get('second_name', '')}")
        probabilities = [
            float(item.get("probability", 0) or 0)
            for item in odds
            if ProjectionEngine._normalize_name(item.get("player")) == player_name
        ]
        return max(probabilities, default=0.0)

    @staticmethod
    def _fixture_clean_sheet_probability(fixtures, team_id, gameweek):
        values = []
        for fixture in fixtures:
            if fixture.get("event") != gameweek:
                continue
            key = "team_h_clean_sheet_probability" if fixture.get("team_h") == team_id else "team_a_clean_sheet_probability" if fixture.get("team_a") == team_id else None
            if key and fixture.get(key) is not None:
                values.append(max(0.0, min(1.0, float(fixture[key]))))
        if not values:
            return None
        return round(1 - __import__("math").prod(1 - value for value in values), 4)


Projections = ProjectionEngine