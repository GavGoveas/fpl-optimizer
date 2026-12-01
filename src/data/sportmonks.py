import math
import os
import unicodedata

import requests


class SportMonks:
    BASE_URL = "https://api.sportmonks.com/v3/football"
    PREMIER_LEAGUE_ID = 8
    STATISTIC_TYPES = {"minutes": 119, "starts": 322, "xg": 5304}
    PAGE_SIZE = 50
    MAX_PAGES = 30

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
        provider_players = self._season_players(season_id)
        players = self._match_players(provider_players, fpl_names, season_id)
        xg_player_count = sum("xG_per90" in stats for stats in players.values())
        return {
            "season_id": season_id,
            "players": players,
            "matched_player_count": len(players),
            "xg_player_count": xg_player_count,
        }

    def _season_players(self, season_id):
        filters = (
            f"playerStatisticSeasons:{season_id};"
            "playerStatisticDetailTypes:"
            + ",".join(str(type_id) for type_id in self.STATISTIC_TYPES.values())
        )
        params = {
            "include": "statistics.details",
            "filters": filters,
            "per_page": self.PAGE_SIZE,
        }
        players = []
        seen_cursors = set()
        for _ in range(self.MAX_PAGES):
            response = self._get("players", params=params)
            page_players = response.get("data")
            if not isinstance(page_players, list):
                raise ValueError("SportMonks player response is missing its data list")
            players.extend(player for player in page_players if isinstance(player, dict))
            pagination = response.get("pagination")
            if not isinstance(pagination, dict):
                raise ValueError("SportMonks player response is missing pagination metadata")
            if not pagination.get("has_more"):
                return players
            cursor = pagination.get("next_cursor")
            if not cursor or cursor in seen_cursors:
                raise ValueError("SportMonks pagination returned a missing or repeated cursor")
            seen_cursors.add(cursor)
            params = {
                "include": "statistics.details",
                "filters": filters,
                "cursor": cursor,
            }
        raise RuntimeError(
            f"SportMonks player pagination exceeded {self.MAX_PAGES} pages"
        )

    def _get(self, path, *, params=None):
        response = self.session.get(
            f"{self.base_url}/{path.lstrip('/')}",
            params=params,
            timeout=20,
        )
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("SportMonks returned a non-object JSON response")
        if payload.get("errors"):
            raise RuntimeError("SportMonks API returned an error response")
        return payload

    @classmethod
    def _match_players(cls, provider_players, fpl_names, season_id):
        matched = {}
        for provider_player in provider_players:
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
            metrics = cls._player_metrics(provider_player, season_id)
            if metrics:
                matched[fpl_name] = metrics
        return matched

    @classmethod
    def _player_metrics(cls, player, season_id):
        totals = {}
        statistics = player.get("statistics")
        if not isinstance(statistics, list):
            return {}
        for statistic in statistics:
            if not isinstance(statistic, dict):
                continue
            if str(statistic.get("season_id")) != str(season_id):
                continue
            details = statistic.get("details")
            if not isinstance(details, list):
                continue
            for detail in details:
                if not isinstance(detail, dict):
                    continue
                type_id = detail.get("type_id")
                if type_id not in cls.STATISTIC_TYPES.values():
                    continue
                value = cls._number(detail.get("value"))
                if value is not None:
                    totals[type_id] = totals.get(type_id, 0.0) + value

        metrics = {}
        minutes = totals.get(cls.STATISTIC_TYPES["minutes"])
        starts = totals.get(cls.STATISTIC_TYPES["starts"])
        xg = totals.get(cls.STATISTIC_TYPES["xg"])
        if minutes is not None:
            metrics["minutes"] = minutes
        if starts is not None:
            metrics["starts"] = starts
        if xg is not None:
            metrics["xG"] = xg
            if minutes is not None and minutes > 0:
                metrics["xG_per90"] = xg * 90 / minutes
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
