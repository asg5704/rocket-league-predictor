"""
player_aliases.py

Canonical player IDs.

One player can appear in replays under more than one platform account (e.g. an
Epic ID and a Steam ID). Elo, archetypes and synergy are all keyed on
player_id, so every extra account must be mapped to one canonical ID *before*
any of them run.

Add new accounts to ALIASES (extra ID -> canonical ID, preferring Steam). The
list is maintained by hand. The replay parser applies it to new downloads.

Existing data must then be rewritten once, because the downloader dedups stats
on (match_id, player_id):
    python -m src.data_collection.player_aliases
"""

from __future__ import annotations

from pathlib import Path

ALIASES: dict[str, str] = {
    # kv1.exe: Epic -> Steam
    "296fb9be36c945aa87e8421c5e937cd1": "76561198804681575",
}


def canonical_player_id(player_id: str) -> str:
    """Return the canonical ID for a player (unknown IDs pass through)."""
    return ALIASES.get(player_id, player_id)


def normalize_player_stats(path: Path) -> int:
    """Rewrite player_id in a player_stats parquet in place. Returns rows changed."""
    import pandas as pd

    df = pd.read_parquet(path)
    new = df["player_id"].map(canonical_player_id)
    changed = int((new != df["player_id"]).sum())
    if not changed:
        return 0
    df["player_id"] = new
    # Both accounts in one match would mean the alias is wrong: don't drop rows.
    if df.duplicated(subset=["match_id", "player_id"]).any():
        raise ValueError("alias would put one player in a match twice; check ALIASES")
    df.to_parquet(path, index=False)
    return changed


if __name__ == "__main__":
    p = Path("data/processed/player_stats.parquet")
    print(f"{normalize_player_stats(p)} player-stat rows rewritten in {p}")
