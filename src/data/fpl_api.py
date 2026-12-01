from typing import Any

import requests

from src.config import settings


class FPLAPI:
    def __init__(self, base_url: str | None = None, session: requests.Session | None = None):
        self.base_url = (base_url or settings.fpl_api_url).rstrip("/") + "/"
        self.session = session or requests.Session()
        self.players: list[dict[str, Any]] = []
        self.teams: list[dict[str, Any]] = []

    def _get(self, path: str, **params: Any) -> Any:
        response = self.session.get(f"{self.base_url}{path}", params=params, timeout=20)
        response.raise_for_status()
        return response.json()

    def get_bootstrap(self) -> dict[str, Any]:
        data = self._get("bootstrap-static/")
        self.players = data.get("elements", [])
        self.teams = data.get("teams", [])
        return data

    def get_players(self):
        return self.get_bootstrap().get("elements", [])

    def get_teams(self):
        if not self.teams:
            self.get_bootstrap()
        return self.teams

    def get_player_data(self, player_id: int):
        if not self.players:
            self.get_bootstrap()
        return next((player for player in self.players if player["id"] == player_id), None)

    def get_team_data(self, team_id: int):
        return next((team for team in self.get_teams() if team["id"] == team_id), None)

    def get_fixtures(self):
        return self._get("fixtures/")

    def get_current_gameweek(self):
        events = self.get_bootstrap().get("events", [])
        current = next((event for event in events if event.get("is_next")), None)
        if current is None:
            current = next((event for event in events if event.get("is_current")), None)
        return current["id"] if current else None

    def get_current_gameweek_fixtures(self, gameweek: int | None = None):
        gw = gameweek if gameweek is not None else self.get_current_gameweek()
        if gw is None:
            return []
        fixtures = self._get("fixtures/", event=gw)
        if isinstance(fixtures, list):
            return fixtures
        return fixtures.get("fixtures", [])

    def get_manager_picks(self, manager_id: int, gameweek: int):
        return self._get(f"entry/{manager_id}/event/{gameweek}/picks/")

    def get_manager_history(self, manager_id: int):
        return self._get(f"entry/{manager_id}/history/")

    def get_manager_transfers(self, manager_id: int):
        return self._get(f"entry/{manager_id}/transfers/")

    def get_manager(self, manager_id: int):
        return self._get(f"entry/{manager_id}/")

    def get_manager_free_transfers(self, manager_id: int, gameweek: int | None = None):
        entry = self.get_manager(manager_id)
        history = self.get_manager_history(manager_id)
        bootstrap = self.get_bootstrap()
        target_gameweek = gameweek if gameweek is not None else entry.get("current_event") or next(
            (event["id"] for event in bootstrap.get("events", []) if event.get("is_next")),
            None,
        )
        if target_gameweek is None:
            target_gameweek = next(
                (event["id"] for event in bootstrap.get("events", []) if event.get("is_current")),
                None,
            )
        if target_gameweek is None:
            raise ValueError("The FPL API did not identify a gameweek for free-transfer calculation")
        cap = self.free_transfer_cap(bootstrap)
        return self.remaining_free_transfers(history, target_gameweek, cap)

    @staticmethod
    def upcoming_free_transfers(history, max_free_transfers=5):
        available = 1
        chips_by_event = FPLAPI._chips_by_event(history)
        for event in sorted(history.get("current", []), key=lambda item: item.get("event", 0)):
            transfers = int(event.get("event_transfers", 0) or 0)
            free_transfers_used = 0 if chips_by_event.get(event.get("event"), set()) & {"freehit", "wildcard"} else min(transfers, available)
            available = min(max_free_transfers, available - free_transfers_used + 1)
        return available

    @staticmethod
    def remaining_free_transfers(history, gameweek, max_free_transfers=5):
        available = 1
        chips_by_event = FPLAPI._chips_by_event(history)
        for event in sorted(history.get("current", []), key=lambda item: item.get("event", 0)):
            transfers = int(event.get("event_transfers", 0) or 0)
            used = 0 if chips_by_event.get(event.get("event"), set()) & {"freehit", "wildcard"} else min(transfers, available)
            available -= used
            if event.get("event") == gameweek:
                return max(0, available)
            available = min(max_free_transfers, available + 1)
        return max(0, available)

    @staticmethod
    def free_transfer_cap(bootstrap):
        extra_transfers = (bootstrap.get("game_settings") or {}).get("max_extra_free_transfers")
        if extra_transfers is None:
            raise ValueError("FPL bootstrap is missing game_settings.max_extra_free_transfers")
        try:
            extra_transfers = int(extra_transfers)
        except (TypeError, ValueError) as error:
            raise ValueError("FPL max_extra_free_transfers must be a non-negative integer") from error
        if extra_transfers < 0:
            raise ValueError("FPL max_extra_free_transfers must be a non-negative integer")
        return extra_transfers + 1

    @staticmethod
    def _chips_by_event(history):
        chips_by_event = {}
        for chip in history.get("chips", []):
            name = "".join(character for character in str(chip.get("name", "")).lower() if character.isalnum())
            chips_by_event.setdefault(chip.get("event"), set()).add(name)
        return chips_by_event