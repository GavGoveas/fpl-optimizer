class TransferOptimizer:
    """Compare legal transfer plans using supplied expected points."""

    def __init__(
        self,
        squad=None,
        players=None,
        bank=0.0,
        free_transfers=1,
        team_limit=3,
        transfer_limit=None,
    ):
        self.squad = list(squad or [])
        self.players = list(players or [])
        self.bank = float(bank)
        self.free_transfers = max(0, int(free_transfers))
        self.team_limit = int(team_limit)
        self.transfer_limit = (
            max(0, int(transfer_limit))
            if transfer_limit is not None
            else len(self.squad)
        )

    @staticmethod
    def calculate_selling_price(purchase_price, current_price):
        if current_price <= purchase_price:
            return current_price
        purchase_tenths = int(round(purchase_price * 10))
        current_tenths = int(round(current_price * 10))
        return (purchase_tenths + (current_tenths - purchase_tenths) // 2) / 10

    @classmethod
    def _selling_price(cls, player):
        selling_price = player.get("selling_price")
        if selling_price is not None:
            return float(selling_price)
        purchase_price = player.get("purchase_price")
        if purchase_price is None:
            purchase_price = player["price"]
        return cls.calculate_selling_price(purchase_price, player["price"])

    @staticmethod
    def _points(player):
        return float(player.get("expected_points", player.get("projection", 0)))

    def _candidate_pairs(self):
        squad_ids = {player["id"] for player in self.squad}
        pairs = []
        for outgoing in self.squad:
            for incoming in self.players:
                if incoming["id"] in squad_ids or incoming["position"] != outgoing["position"]:
                    continue
                gain = self._points(incoming) - self._points(outgoing)
                if gain > 0:
                    pairs.append({"player_out": outgoing, "player_in": incoming, "gain": gain})
        return sorted(pairs, key=lambda pair: pair["gain"], reverse=True)

    def recommend_single_transfer(self):
        if self.transfer_limit <= 0:
            return None
        team_counts = {}
        for player in self.squad:
            team = player.get("team")
            if team is not None:
                team_counts[team] = team_counts.get(team, 0) + 1
        for pair in self._candidate_pairs():
            outgoing = pair["player_out"]
            incoming = pair["player_in"]
            selling_price = self._selling_price(outgoing)
            if float(incoming["price"]) > selling_price + self.bank:
                continue
            outgoing_team = outgoing.get("team")
            incoming_team = incoming.get("team")
            if incoming_team != outgoing_team and incoming_team is not None and team_counts.get(incoming_team, 0) >= self.team_limit:
                continue
            return pair
        return None

    def recommend_multiple_transfers(self, max_transfers=None):
        if max_transfers is None:
            max_transfers = self.transfer_limit
        if max_transfers <= 0:
            return []
        selected_out = set()
        selected_in = set()
        outgoing_total = 0.0
        incoming_total = 0.0
        team_counts = {}
        for player in self.squad:
            team = player.get("team")
            if team is not None:
                team_counts[team] = team_counts.get(team, 0) + 1
        result = []
        for pair in self._candidate_pairs():
            outgoing_id = pair["player_out"]["id"]
            incoming_id = pair["player_in"]["id"]
            if outgoing_id in selected_out or incoming_id in selected_in:
                continue
            outgoing = pair["player_out"]
            incoming = pair["player_in"]
            selling_price = self._selling_price(outgoing)
            if incoming_total + float(incoming["price"]) > outgoing_total + selling_price + self.bank:
                continue
            if incoming.get("team") != outgoing.get("team") and team_counts.get(incoming.get("team"), 0) >= self.team_limit:
                continue
            result.append(pair)
            selected_out.add(outgoing_id)
            selected_in.add(incoming_id)
            outgoing_total += selling_price
            incoming_total += float(incoming["price"])
            if incoming.get("team") != outgoing.get("team"):
                if outgoing.get("team") is not None:
                    team_counts[outgoing["team"]] -= 1
                if incoming.get("team") is not None:
                    team_counts[incoming["team"]] = team_counts.get(incoming["team"], 0) + 1
            if len(result) >= max_transfers:
                break
        return result

    def analyze_transfer_hits(self, max_transfers=None):
        candidates = self.recommend_multiple_transfers(max_transfers)
        best_plan = []
        best_net_gain = 0.0
        gross_gain = 0.0
        for count, transfer in enumerate(candidates, start=1):
            gross_gain += transfer["gain"]
            hit_count = max(0, count - self.free_transfers)
            net_gain = gross_gain - hit_count * 4
            if net_gain > best_net_gain:
                best_net_gain = net_gain
                best_plan = candidates[:count]
        transfers = best_plan
        gross_gain = sum(transfer["gain"] for transfer in transfers)
        hit_count = max(0, len(transfers) - self.free_transfers)
        hit_cost = hit_count * 4
        necessary = best_net_gain > 0
        if not necessary:
            transfers = []
            gross_gain = 0.0
            hit_count = 0
            hit_cost = 0.0
            best_net_gain = 0.0
        return {
            "transfers": transfers,
            "transfer_count": len(transfers),
            "free_transfers_used": min(len(transfers), self.free_transfers),
            "hit_count": hit_count,
            "hit_cost": hit_cost,
            "gross_gain": gross_gain,
            "net_gain": gross_gain - hit_cost,
            "banked_transfer_value": 0.0,
            "hold_baseline": 0.0,
            "transfer_necessary": necessary,
            "should_take_hits": necessary and hit_count > 0,
        }

    def get_recommendations(self):
        analysis = self.analyze_transfer_hits()
        return {
            "recommended_transfers": analysis["transfers"],
            "transfer_strategy": "take_hits" if analysis["should_take_hits"] else "use_free_transfers_only",
            "hit_analysis": analysis,
        }