class ChipsOptimizer:
    def __init__(self, players=None, bench=None, free_hit_gain=0.0, wildcard_gain=0.0, available=None, minimum_gain=4.0, all_players=None, budget=None, free_hit_squad=None, wildcard_squad=None, free_hit_baseline=None, wildcard_baseline=None):
        self.players = list(players or [])
        self.bench = list(bench or [])
        self.free_hit_gain = float(free_hit_gain)
        self.wildcard_gain = float(wildcard_gain)
        self.available = set({"TC", "BB", "FH", "WC"} if available is None else available)
        self.minimum_gain = minimum_gain
        self.all_players = list(all_players or [])
        self.budget = budget
        self.free_hit_squad = free_hit_squad
        self.wildcard_squad = wildcard_squad
        self.free_hit_baseline = list(free_hit_baseline or [])
        self.wildcard_baseline = list(wildcard_baseline or [])

    def recommend_chip_usage(self):
        captain = max(self.players, key=self._points, default=None)
        free_hit_squad = self.free_hit_squad or self._chip_squad()
        wildcard_squad = self.wildcard_squad or self._chip_squad("wildcard_expected_points")
        opportunities = {
            "TC": {
                "expected_gain": self._dynamic_tc_value(captain),
                "target": captain.get("name") if captain else None,
                "evaluation_available": captain is not None,
                "horizon_gameweeks": 1,
            },
            "BB": {
                "expected_gain": self._dynamic_bb_value(),
                "target": None,
                "evaluation_available": len(self.bench) == 4,
                "horizon_gameweeks": 1,
            },
            "FH": {
                "expected_gain": self._dynamic_fh_value(),
                "target": None,
                "squad": free_hit_squad,
                "persistence": "one_gameweek_then_revert",
                "evaluation_available": bool(free_hit_squad),
                "horizon_gameweeks": 1,
            },
            "WC": {
                "expected_gain": self._dynamic_wc_value(),
                "target": None,
                "squad": wildcard_squad,
                "persistence": "permanent",
                "evaluation_available": self._wildcard_evaluation_available(wildcard_squad),
                "horizon_gameweeks": self._wildcard_horizon(),
            },
        }
        for chip, opportunity in opportunities.items():
            opportunity["expected_gain"] = round(opportunity["expected_gain"], 2)
            opportunity["available"] = chip in self.available
        candidates = [
            chip for chip, opportunity in opportunities.items()
            if opportunity["available"]
            and opportunity["evaluation_available"]
            and opportunity["expected_gain"] >= self.minimum_gain
        ]
        best_chip = max(candidates, key=lambda chip: opportunities[chip]["expected_gain"], default=None)
        recommendation = opportunities.get(best_chip)
        if recommendation:
            horizon = recommendation.get("horizon_gameweeks", 1)
            if horizon > 1:
                reason = (
                    f"the projected gain of {recommendation['expected_gain']:.1f} points "
                    f"over {horizon} gameweeks meets the configured minimum of {self.minimum_gain:.1f}"
                )
            else:
                reason = (
                    f"the projected gain of {recommendation['expected_gain']:.1f} points "
                    f"meets the configured minimum of {self.minimum_gain:.1f}"
                )
            recommendation["reason"] = reason
        else:
            unavailable_evaluations = [
                chip for chip, opportunity in opportunities.items()
                if opportunity["available"] and not opportunity["evaluation_available"]
            ]
            reason = f"no available chip meets the configured minimum of {self.minimum_gain:.1f} points"
            if unavailable_evaluations:
                reason += "; insufficient projection data to evaluate " + ", ".join(unavailable_evaluations)
            recommendation = {
                "expected_gain": 0.0,
                "target": None,
                "reason": reason,
            }
        return {"use_chip": best_chip, "best_chip": best_chip, "opportunities": opportunities, "recommendation": recommendation}

    def _dynamic_wc_value(self):
        if not self._wildcard_evaluation_available():
            return 0.0
        current_players = self.wildcard_baseline or self.players
        current = sum(self._points(player, "wildcard_expected_points") for player in current_players)
        if self.wildcard_squad and self.wildcard_squad.get("starting_xi"):
            proposed = sum(self._points(player, "wildcard_expected_points") for player in self.wildcard_squad["starting_xi"])
        elif self.all_players and self.budget is not None:
            squad = self.build_best_squad(self.all_players, self.budget, "wildcard_expected_points")
            if len(squad) == 15:
                starters, _ = self.select_lineup(squad, "wildcard_expected_points")
                proposed = sum(self._points(player, "wildcard_expected_points") for player in starters)
            else:
                proposed = current
        else:
            proposed = current
        delta = max(0.0, proposed - current)
        return round(delta, 2)

    def _wildcard_horizon(self):
        baseline = self.wildcard_baseline or self.players
        horizons = [
            len(player.get("expected_points_by_event", {}))
            for player in baseline
            if isinstance(player.get("expected_points_by_event"), dict)
        ]
        return max(horizons, default=1)

    def _wildcard_evaluation_available(self, proposed_squad=None):
        current_players = self.wildcard_baseline or self.players
        if not current_players or not all(
            player.get("wildcard_projection_available")
            and float(player.get("wildcard_confidence", 0) or 0) >= 1.0
            for player in current_players
        ):
            return False
        proposed_squad = proposed_squad or self.wildcard_squad or self._chip_squad("wildcard_expected_points")
        return bool(
            proposed_squad
            and self._has_complete_wildcard_projections(proposed_squad.get("starting_xi", []))
        )

    @staticmethod
    def _has_complete_wildcard_projections(players):
        return bool(players) and all(
            player.get("wildcard_projection_available")
            and float(player.get("wildcard_confidence", 0) or 0) >= 1.0
            for player in players
        )

    def _dynamic_fh_value(self):
        current_players = self.free_hit_baseline or self.players
        current = sum(self._points(player) for player in current_players)
        if self.free_hit_squad and self.free_hit_squad.get("starting_xi"):
            proposed = sum(self._points(player) for player in self.free_hit_squad["starting_xi"])
        elif self.all_players and self.budget is not None:
            squad = self.build_best_squad(self.all_players, self.budget)
            if len(squad) == 15:
                starters, _ = self.select_lineup(squad)
                proposed = sum(self._points(player) for player in starters)
            else:
                proposed = current
        else:
            proposed = current
        delta = max(0.0, proposed - current)
        return round(delta, 2)

    def _dynamic_tc_value(self, captain):
        if captain is None:
            return 0.0
        return round(max(0.0, self._points(captain)), 2)

    def _dynamic_bb_value(self):
        if not self.bench:
            return 0.0
        value = sum(self._points(player) for player in self.bench)
        return round(max(0.0, value), 2)

    def _chip_squad(self, score_field="expected_points", lineup_score_field="expected_points"):
        if not self.all_players or self.budget is None:
            return None
        squad = self.build_best_squad(self.all_players, self.budget, score_field)
        if len(squad) != 15:
            return None
        starters, bench = self.select_lineup(squad, lineup_score_field)
        captain = max(starters, key=self.captain_score, default=None)
        vice = max((player for player in starters if player != captain), key=self.captain_score, default=None)
        return {"players": squad, "starting_xi": starters, "bench": bench, "captain": captain, "vice_captain": vice}

    def build_chip_squad(self, score_field="expected_points"):
        return self._chip_squad(score_field, score_field)

    @classmethod
    def build_best_squad(cls, players, budget, score_field="expected_points"):
        quotas = {"GKP": 2, "DEF": 5, "MID": 5, "FWD": 3}
        selected = []
        club_counts = {}
        remaining_budget = float(budget)
        for position, quota in quotas.items():
            options = sorted((player for player in players if player.get("position") == position), key=lambda player: float(player.get("price", 0)))
            for player in options:
                if len([item for item in selected if item.get("position") == position]) >= quota:
                    break
                club = player.get("team")
                price = float(player.get("price", 0))
                if club_counts.get(club, 0) >= 3 or price > remaining_budget:
                    continue
                selected.append(player)
                club_counts[club] = club_counts.get(club, 0) + 1
                remaining_budget -= price
        selected_ids = {player["id"] for player in selected}
        for candidate in sorted(players, key=lambda player: cls._points(player, score_field), reverse=True):
            if candidate["id"] in selected_ids:
                continue
            position = candidate.get("position")
            current_options = [player for player in selected if player.get("position") == position]
            if not current_options:
                continue
            outgoing = min(current_options, key=lambda player: cls._points(player, score_field))
            candidate_price = float(candidate.get("price", 0))
            outgoing_price = float(outgoing.get("price", 0))
            candidate_club = candidate.get("team")
            outgoing_club = outgoing.get("team")
            if candidate_club != outgoing_club and club_counts.get(candidate_club, 0) >= 3:
                continue
            if candidate_price - outgoing_price > remaining_budget:
                continue
            selected.remove(outgoing)
            selected.append(candidate)
            selected_ids.remove(outgoing["id"])
            selected_ids.add(candidate["id"])
            remaining_budget -= candidate_price - outgoing_price
            if outgoing_club != candidate_club:
                club_counts[outgoing_club] -= 1
                club_counts[candidate_club] = club_counts.get(candidate_club, 0) + 1
        return selected

    @classmethod
    def select_lineup(cls, squad, score_field="expected_points"):
        formations = ((3, 4, 3), (3, 5, 2), (4, 3, 3), (4, 4, 2), (4, 5, 1), (5, 3, 2), (5, 4, 1))
        best = None
        for defenders, midfielders, forwards in formations:
            selected = []
            for position, count in (("GKP", 1), ("DEF", defenders), ("MID", midfielders), ("FWD", forwards)):
                selected.extend(sorted((player for player in squad if player.get("position") == position), key=lambda player: cls._points(player, score_field), reverse=True)[:count])
            if len(selected) != 11:
                continue
            score = sum(cls._points(player, score_field) for player in selected)
            if best is None or score > best[0]:
                best = (score, selected)
        starters = best[1] if best else []
        remaining = [player for player in squad if player not in starters]
        starters.extend(sorted(remaining, key=lambda player: cls._points(player, score_field), reverse=True)[:11 - len(starters)])
        bench = sorted(
            (player for player in squad if player not in starters),
            key=lambda player: (player.get("position") == "GKP", -cls._points(player, score_field)),
        )
        return starters, bench

    @staticmethod
    def _points(player, score_field="expected_points"):
        return float(player.get(score_field, 0))

    @staticmethod
    def captain_score(player):
        return float(player.get("expected_points", 0) or 0)


Chips = ChipsOptimizer