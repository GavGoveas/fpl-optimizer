try:
    from twilio.rest import Client
except ModuleNotFoundError:
    Client = None


class WhatsAppNotifier:
    def __init__(self, account_sid, auth_token, sender, recipient):
        if Client is None:
            raise RuntimeError("twilio is required for WhatsApp delivery; install requirements.txt")
        if not all((account_sid, auth_token, sender, recipient)):
            raise ValueError("Twilio WhatsApp settings are incomplete")
        self.client = Client(account_sid, auth_token)
        self.sender = sender
        self.recipient = recipient

    def send(self, message):
        return self.client.messages.create(body=message, from_=self.sender, to=self.recipient)


def format_recommendation(recommendation):
    transfer = recommendation["transfers"]
    lines = [
        f"FPL GW {recommendation['gameweek']} plan",
        f"GW {recommendation['gameweek']} free transfers available: {recommendation['free_transfers']}",
    ]
    source_gameweek = recommendation.get("source_gameweek")
    if source_gameweek is not None and source_gameweek != recommendation["gameweek"]:
        lines.insert(
            1,
            f"Squad source: GW {source_gameweek} picks (GW {recommendation['gameweek']} picks not published)",
        )
    if recommendation.get("team_value") is not None:
        lines.append(
            f"Team value: £{recommendation['team_value']:.1f}m; "
            f"squad sale value: £{recommendation.get('squad_sell_value', 0):.1f}m; "
            f"bank: £{recommendation.get('bank', 0):.1f}m"
        )
    chip_data = recommendation.get("chips", {})
    chip = chip_data.get("use_chip", chip_data.get("best_chip"))
    chip_squad = chip_data.get("opportunities", {}).get(chip, {}).get("squad") if chip else None
    if chip in {"FH", "WC"} and chip_squad:
        lines.append(f"Transfer strategy: USE {chip}; do not apply the separate hit list")
    else:
        if transfer.get("hit_plan_deferred_reason"):
            strategy = (
                "USE FREE TRANSFER ONLY; extra hits withheld"
                if transfer.get("transfers")
                else "HOLD TRANSFERS; extra hits withheld"
            )
        elif not transfer.get("transfers"):
            strategy = "HOLD TRANSFERS; no move is necessary"
        elif transfer["should_take_hits"]:
            strategy = "TAKE HITS"
        else:
            strategy = "USE FREE TRANSFER ONLY"
        lines.append(f"Transfer strategy: {strategy}")
    lines.extend(["", "Transfer List:"])
    if chip in {"FH", "WC"} and chip_squad:
        lines.append(f"Apply the proposed {chip} squad below; do not apply separate transfers")
    elif transfer.get("transfers"):
        for item in transfer["transfers"]:
            lines.append(f"- {item['player_out']['name']} -> {item['player_in']['name']} ({item['gain']:.1f} projected points)")
    else:
        lines.append("- No transfers recommended")
    if transfer.get("hit_count", 0):
        hit_label = (
            "Separate transfer-only plan (not applied)"
            if chip in {"FH", "WC"} and chip_squad
            else "Hits"
        )
        lines.append(
            f"{hit_label}: {transfer['hit_count']} x 4 = {transfer.get('hit_cost', transfer['hit_count'] * 4)} points; "
            f"net projected gain: {transfer.get('net_gain', 0):.1f}"
        )
    deferred_hit_plan = transfer.get("deferred_hit_plan")
    if deferred_hit_plan:
        lines.append(
            f"Unapplied hit alternative: {deferred_hit_plan['transfer_count']} transfers, "
            f"{deferred_hit_plan['hit_count']} hits ({deferred_hit_plan['hit_cost']} points); "
            f"model-only net gain: {deferred_hit_plan['net_gain']:.1f} points this GW"
        )
        lines.append(f"Hits withheld: {transfer['hit_plan_deferred_reason']}")
    captain = recommendation.get("captain", {})
    vice_captain = recommendation.get("vice_captain", {})
    if chip_squad:
        captain = chip_squad.get("captain") or captain
        vice_captain = chip_squad.get("vice_captain") or vice_captain
    lines.append(f"Captain: {captain.get('name', 'none')}")
    lines.append(f"Vice-captain: {vice_captain.get('name', 'none')}")
    candidates = recommendation.get("captain_candidates", [])
    if candidates:
        lines.append("Captain candidates: " + "; ".join(
            f"{candidate['name']} ({candidate['captain_score']:.1f})" for candidate in candidates[:5]
        ))
    lineup = chip_squad if chip in {"FH", "WC"} and chip_squad else recommendation
    starting_xi = lineup.get("starting_xi", [])
    bench = lineup.get("bench", [])
    lines.append("Starting XI: " + ", ".join(player["name"] for player in starting_xi))
    lines.append("Bench order: " + ", ".join(player["name"] for player in bench))
    fixture_ratings = [
        f"{player['name']} {player['fixture_difficulty']}"
        for player in starting_xi + bench
        if player.get("fixture_difficulty") is not None
    ]
    if fixture_ratings:
        lines.append("FDR (lower is easier): " + "; ".join(fixture_ratings))
    warnings = recommendation.get("availability_warnings", [])
    if warnings:
        lines.append("Availability warnings:")
        for player in warnings:
            chance = player.get("chance_of_playing_next_round")
            availability = player.get("availability")
            detail = f"status {player.get('status', 'unknown')}"
            if chance is not None:
                detail += f", FPL chance {chance}%"
            elif availability is None:
                detail += ", availability unverified"
            external_update = player.get("external_update")
            if isinstance(external_update, dict):
                update = external_update.get("injury") or external_update.get("status") or external_update.get("reason")
                if update:
                    detail += f", external update: {update}"
            lines.append(f"- {player['name']}: {detail}")
    chip_reason = chip_data.get("recommendation", {}).get("reason", "no chip recommendation was generated")
    opportunities = chip_data.get("opportunities", {})
    chip_windows = chip_data.get("chip_windows", {})
    if chip_windows:
        window_details = []
        for chip_name in ("TC", "BB", "FH", "WC"):
            window = chip_windows.get(chip_name)
            if not window:
                continue
            detail = (
                f"{chip_name} through GW {window['stop_event']} "
                f"({window.get('remaining_uses', 0)} use(s) left)"
            )
            if window.get("next_start_event") is not None:
                detail += f"; next window starts GW {window['next_start_event']}"
            window_details.append(detail)
        if window_details:
            lines.append("Chip windows: " + " | ".join(window_details))
    schedule = chip_data.get("schedule", [])
    if schedule:
        scheduled_uses = []
        for planned in schedule:
            horizon = planned.get("horizon_gameweeks", 1)
            period = f"over {horizon} GWs" if horizon > 1 else "this GW"
            scheduled_uses.append(
                f"{planned['chip']} GW {planned['gameweek']} "
                f"({planned['expected_gain']:.1f} pts {period})"
            )
        lines.append(
            "Expiry-aware chip schedule: "
            + "; ".join(scheduled_uses)
            + " (based on the current squad; future transfers and chip interactions are not modeled)"
        )
    if opportunities:
        lines.append("Chip evaluations:")
        for chip_name in ("TC", "BB", "FH", "WC"):
            opportunity = opportunities.get(chip_name)
            if not opportunity:
                continue
            availability = "available" if opportunity.get("available") else "unavailable"
            if not opportunity.get("evaluation_available"):
                evaluation = "not evaluated (insufficient data)"
            else:
                gain = opportunity.get("expected_gain", 0)
                horizon = opportunity.get("horizon_gameweeks", 1)
                if chip_name == "WC" and horizon > 1:
                    evaluation = f"{gain:.1f} projected points over {horizon} GWs"
                else:
                    evaluation = f"{gain:.1f} projected points this GW"
            lines.append(f"- {chip_name}: {availability}; {evaluation}")
    if chip:
        strategy_label = "BB/TC Strategy" if chip in {"BB", "TC"} else "Chip strategy"
        lines.append(f"{strategy_label}: USE {chip} because {chip_reason}")
        chip_squad = recommendation["chips"].get("opportunities", {}).get(chip, {}).get("squad")
        if chip in {"FH", "WC"} and chip_squad:
            persistence = recommendation["chips"]["opportunities"][chip].get("persistence")
            if persistence == "one_gameweek_then_revert":
                lines.append("Free Hit reminder: this squad applies for this GW only, then your original squad returns")
            elif persistence == "permanent":
                lines.append("Wildcard reminder: this squad is permanent")
            lines.append("Proposed full squad:")
            lines.extend(f"- {player['name']} ({player['position']})" for player in chip_squad["players"])
            lines.append("Starting XI: " + ", ".join(player["name"] for player in chip_squad["starting_xi"]))
            lines.append("Bench: " + ", ".join(player["name"] for player in chip_squad["bench"]))
            lines.append(f"Chip captain: {chip_squad['captain']['name']}")
            lines.append(f"Chip vice-captain: {chip_squad['vice_captain']['name']}")
        elif opportunities:
            lines.append(f"No chip recommended: {chip_reason}")
    else:
        lines.append(f"Chip strategy: DO NOT USE ANY CHIP because {chip_reason}")
    sources = recommendation.get("sources", [])
    if sources:
        lines.append("Data sources: " + ", ".join(sources))
    source_errors = recommendation.get("source_errors", {})
    if source_errors:
        lines.append("Optional source errors:")
        lines.extend(f"- {name}: {error}" for name, error in source_errors.items())
    return "\n".join(lines)