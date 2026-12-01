import json
import math
import unicodedata

import pandas as pd


class Understat:
    LEAGUE = "ENG-Premier League"

    def __init__(self, reader_factory=None, league=None):
        self.reader_factory = reader_factory or self._reader_factory
        self.league = league or self.LEAGUE

    def fetch_season_stats(self, season):
        reader = self.reader_factory(leagues=self.league, seasons=season)
        try:
            player_frame = reader.read_player_season_stats()
            team_frame = reader.read_team_match_stats()
        except json.JSONDecodeError as error:
            raise RuntimeError(
                "Understat upstream returned non-JSON data; no Understat statistics were used"
            ) from error
        players = self._normalize_players(player_frame)
        teams, league_xga_per_match = self._normalize_team_defense(team_frame)
        if not players:
            raise ValueError(f"Understat returned no player stats for season {season}")
        return {
            "season": season,
            "players": players,
            "teams": teams,
            "league_xga_per_match": league_xga_per_match,
        }

    @staticmethod
    def _reader_factory(**kwargs):
        import soccerdata

        return soccerdata.Understat(**kwargs)

    @classmethod
    def _normalize_players(cls, frame):
        if frame is None or frame.empty:
            return {}
        player_index = frame.index.names.index("player") if "player" in frame.index.names else None
        result = {}
        for index, row in frame.iterrows():
            name = index[player_index] if player_index is not None else row.get("player")
            if not isinstance(name, str) or not name.strip():
                continue
            minutes = cls._number(row.get("minutes"))
            xg = cls._number(row.get("xg"))
            xa = cls._number(row.get("xa"))
            if minutes is None or minutes <= 0 or xg is None or xa is None:
                continue
            entry = {
                "name": name.strip(),
                "team": row.get("team"),
                "_team_minutes": minutes,
                "minutes": minutes,
                "matches": cls._number(row.get("matches")) or 0,
                "xG": xg,
                "xAG": xa,
                "90s": minutes / 90,
                "xG_per90": xg * 90 / minutes,
                "xAG_per90": xa * 90 / minutes,
                "source": "Understat",
            }
            existing = result.get(name.strip())
            if existing is None:
                result[name.strip()] = entry
            else:
                existing["minutes"] += minutes
                existing["matches"] += entry["matches"]
                existing["xG"] += xg
                existing["xAG"] += xa
                existing["90s"] = existing["minutes"] / 90
                existing["xG_per90"] = existing["xG"] * 90 / existing["minutes"]
                existing["xAG_per90"] = existing["xAG"] * 90 / existing["minutes"]
                if minutes > existing["_team_minutes"]:
                    existing["team"] = entry["team"]
                    existing["_team_minutes"] = minutes
        for entry in result.values():
            entry.pop("_team_minutes", None)
        return result

    @classmethod
    def _normalize_team_defense(cls, frame):
        if frame is None or frame.empty:
            return {}, None
        totals = {}
        for _, row in frame.iterrows():
            for team_key, xga_key in (("home_team", "away_xg"), ("away_team", "home_xg")):
                team = row.get(team_key)
                xga = cls._number(row.get(xga_key))
                if not isinstance(team, str) or xga is None:
                    continue
                key = cls.normalize_name(team)
                if not key:
                    continue
                values = totals.setdefault(key, {"name": team, "xga": 0.0, "matches": 0})
                values["xga"] += xga
                values["matches"] += 1
        if not totals:
            return {}, None
        league_average = sum(value["xga"] for value in totals.values()) / sum(
            value["matches"] for value in totals.values()
        )
        teams = {
            key: {
                "name": value["name"],
                "xga_per_match": value["xga"] / value["matches"],
                "matches": value["matches"],
            }
            for key, value in totals.items()
            if value["matches"]
        }
        return teams, league_average

    @staticmethod
    def normalize_name(value):
        normalized = unicodedata.normalize("NFKD", str(value or ""))
        ascii_name = normalized.encode("ascii", "ignore").decode("ascii")
        return "".join(character.lower() for character in ascii_name if character.isalnum())

    @staticmethod
    def _number(value):
        try:
            number = float(value)
        except (TypeError, ValueError):
            return None
        return number if math.isfinite(number) else None
