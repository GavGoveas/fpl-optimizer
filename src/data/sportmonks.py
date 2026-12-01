import math
import os
import unicodedata

import requests


class SportMonks:
    BASE_URL = "https://api.sportmonks.com/v3/football"
    PREMIER_LEAGUE_ID = 8
    STATISTIC_TYPES = {"minutes": 119, "starts": 322, "xg": 5304}
    PAGE_SIZE = 50
    MAX_TEAM_PAGES = 10

    def __init__(self, api_token=None, base_url=None, league_id=None, session=None):
        self.api_token = (api_token or os.getenv("SPORTMONKS_API_TOKEN", "")).strip()
        self.base_url = (base_url or self.BASE_URL).rstrip("/")
        self.league_id = int(
            self.PREMIER_LEAGUE_ID if league_id is None else league_id
        )
        self.session = session if session is not None else requests.Session()
        if not hasattr(self.session, "headers"):
            self.session.headers = {}
        self.session.headers.update({
            "Authorization": self.api_token,
            "Accept": "application/json",
        })

    def fetch_season_stats(self, fpl_players):
        if not self.api_token:
            raise ValueError("SPORTMONKS_API_TOKEN is required")
        if not isinstance(fpl_players, list):
            raise ValueError("FPL player list must be a list")

        league_response = self._get(
            f"leagues/{self.league_id}",
            params={"include": "currentSeason"},
        )
        league_data = league_response.get("data")
        current_season = next(
            (
                league_data.get(key)
                for key in ("currentseason", "current_season", "currentSeason")
                if isinstance(league_data, dict)
                and isinstance(league_data.get(key), dict)
            ),
            None,
        )
        season_id = current_season.get("id") if isinstance(current_season, dict) else None
        if season_id is None:
            raise ValueError("SportMonks did not return the current Premier League season")

        fpl_names = self._fpl_names(fpl_players)
        team_ids = self._season_team_ids(season_id)
        players = {}
        for team_id in team_ids:
            squad = self._team_season_squad(season_id, team_id)
            self._merge_squad_players(players, squad, fpl_names)
        xg_player_count = sum("xG_per90" in stats for stats in players.values())
        return {
            "season_id": season_id,
            "players": players,
            "matched_player_count": len(players),
            "xg_player_count": xg_player_count,
        }

    def _season_team_ids(self, season_id):
        team_ids = []
        for page in range(1, self.MAX_TEAM_PAGES + 1):
            response = self._get(
                f"teams/seasons/{season_id}",
                params={"per_page": self.PAGE_SIZE, "page": page},
            )
            teams = response.get("data")
            if not isinstance(teams, list):
                raise ValueError("SportMonks team response is missing its data list")
            team_ids.extend(
                team["id"]
                for team in teams
                if isinstance(team, dict) and team.get("id") is not None
            )
            pagination = response.get("pagination")
            if not isinstance(pagination, dict):
                metadata = response.get("meta")
                pagination = (
                    metadata.get("pagination")
                    if isinstance(metadata, dict)
                    else None
                )
            has_more = pagination.get("has_more") if isinstance(pagination, dict) else None
            if has_more is False or (
                has_more is None and len(teams) < self.PAGE_SIZE
            ):
                return team_ids
            if has_more is not True:
                raise ValueError(
                    "SportMonks team response is missing pagination metadata for a full page"
                )
        raise RuntimeError(f"SportMonks team pagination exceeded {self.MAX_TEAM_PAGES} pages")

    def _team_season_squad(self, season_id, team_id):
        response = self._get(
            f"squads/seasons/{season_id}/teams/{team_id}",
            params={
                "include": "player;details",
                "filters": "playerstatisticdetailTypes:"
                + ",".join(str(type_id) for type_id in self.STATISTIC_TYPES.values()),
            },
        )
        squad = response.get("data")
        if not isinstance(squad, list):
            raise ValueError("SportMonks squad response is missing its data list")
        return squad

    def _get(self, path, *, params=None):
        response = self.session.get(
            f"{self.base_url}/{path.lstrip('/')}",
            params=params,
            timeout=20,
        )
        try:
            response.raise_for_status()
        except requests.HTTPError as error:
            try:
                error_payload = response.json()
            except ValueError:
                error_payload = {}
            if isinstance(error_payload, dict):
                detail = error_payload.get("errors") or error_payload.get("message")
                if detail:
                    raise requests.HTTPError(
                        f"SportMonks HTTP {response.status_code}: {str(detail)[:500]}",
                        response=response,
                    ) from error
            raise
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("SportMonks returned a non-object JSON response")
        if payload.get("errors"):
            raise RuntimeError("SportMonks API returned an error response")
        return payload

    @classmethod
    def _merge_squad_players(cls, matched, squad, fpl_names):
        for squad_entry in squad:
            if not isinstance(squad_entry, dict):
                continue
            provider_player = squad_entry.get("player")
            if not isinstance(provider_player, dict):
                continue
            name_keys = {
                cls._normalize_name(provider_player.get("name")),
                cls._normalize_name(
                    f"{provider_player.get('firstname', '')} "
                    f"{provider_player.get('lastname', '')}"
                ),
            }
            matches = {
                fpl_names[key]
                for key in name_keys
                if key and key in fpl_names
            }
            if len(matches) != 1:
                continue

            fpl_name = matches.pop()
            metrics = cls._squad_metrics(squad_entry.get("details"))
            if not metrics:
                continue
            existing = matched.setdefault(fpl_name, {})
            for key, value in metrics.items():
                existing[key] = existing.get(key, 0.0) + value
            minutes = existing.get("minutes")
            xg = existing.get("xG")
            if minutes and xg is not None:
                existing["xG_per90"] = xg * 90 / minutes

    @classmethod
    def _squad_metrics(cls, details):
        if not isinstance(details, list):
            return {}
        totals = {}
        for detail in details:
            if not isinstance(detail, dict):
                continue
            type_id = detail.get("type_id")
            if type_id not in cls.STATISTIC_TYPES.values():
                continue
            value = detail.get("value")
            if type_id == cls.STATISTIC_TYPES["xg"] and isinstance(value, dict):
                amount = cls._number(value.get("expected"))
                if amount is None:
                    amount = cls._number(value.get("total"))
            else:
                amount = cls._number(value)
            if amount is not None:
                totals[type_id] = totals.get(type_id, 0.0) + amount

        metrics = {}
        for key in ("minutes", "starts", "xg"):
            total = totals.get(cls.STATISTIC_TYPES[key])
            if total is not None:
                metrics["xG" if key == "xg" else key] = total
        return metrics

    @staticmethod
    def _fpl_names(fpl_players):
        names = {}
        ambiguous = set()
        for player in fpl_players:
            if not isinstance(player, dict):
                continue
            full_name = " ".join(
                part for part in (
                    str(player.get("first_name") or "").strip(),
                    str(player.get("second_name") or "").strip(),
                )
                if part
            )
            key = SportMonks._normalize_name(full_name)
            if not key:
                continue
            if key in names:
                ambiguous.add(key)
            else:
                names[key] = full_name
        for key in ambiguous:
            names.pop(key, None)
        return names

    @staticmethod
    def _normalize_name(value):
        normalized = unicodedata.normalize("NFKD", str(value or ""))
        ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
        return "".join(character.lower() for character in ascii_name if character.isalnum())

    @staticmethod
    def _number(value):
        if isinstance(value, dict):
            value = value.get("total")
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
