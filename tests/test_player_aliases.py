import json
from pathlib import Path

import pandas as pd
import pytest

from src.data_collection.player_aliases import (
    ALIASES,
    canonical_player_id,
    normalize_player_stats,
)
from src.data_collection.replay_parser import _parse_player_stats

_DATA = Path(__file__).resolve().parents[1] / "data" / "processed"
EXTRA, MAIN = next(iter(ALIASES.items()))


def test_alias_maps_and_unknown_passes_through():
    assert canonical_player_id(EXTRA) == MAIN
    assert canonical_player_id("123") == "123"


def test_canonical_ids_are_never_aliases():
    assert not set(ALIASES.values()) & set(ALIASES)


def test_parser_applies_alias():
    player = {"id": {"platform": "epic", "id": EXTRA}}
    assert _parse_player_stats(player, "m1", "blue", "private")["player_id"] == MAIN


def test_normalize_player_stats_rewrites_file_once(tmp_path):
    path = tmp_path / "player_stats.parquet"
    pd.DataFrame({"match_id": ["m1", "m2"], "player_id": [EXTRA, MAIN]}).to_parquet(path)
    assert normalize_player_stats(path) == 1
    assert list(pd.read_parquet(path)["player_id"]) == [MAIN, MAIN]
    assert normalize_player_stats(path) == 0


def test_normalize_refuses_to_merge_two_players_in_one_match(tmp_path):
    path = tmp_path / "player_stats.parquet"
    pd.DataFrame({"match_id": ["m1", "m1"], "player_id": [EXTRA, MAIN]}).to_parquet(path)
    with pytest.raises(ValueError):
        normalize_player_stats(path)
    assert list(pd.read_parquet(path)["player_id"]) == [EXTRA, MAIN]


def test_real_player_names_are_unique():
    """A repeated display name usually means a second account: add it to ALIASES."""
    names = json.loads((_DATA / "player_names.json").read_text())
    # Referee/admin dummy accounts share names; the API drops them too.
    lowered = pd.Series(
        [n.lower() for n in names.values() if not any(k in n.lower() for k in ("referee", "admin"))]
    )
    assert sorted(lowered[lowered.duplicated()]) == []
    assert not set(names) & set(ALIASES), "aliased IDs need no name entry"
