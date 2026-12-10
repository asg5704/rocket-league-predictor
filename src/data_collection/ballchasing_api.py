import json
import os
import time
from pathlib import Path
from typing import Dict, Generator, List, Optional

import requests
from dotenv import load_dotenv

load_dotenv()


class BallchasingAPI:
    """
    Client for the Ballchasing API, scoped to RLCS professional match data.

    Pro data is collected in two ways:
      1. Group-based: find community-uploaded RLCS tournament replay groups and
         download every replay in them (most complete, preferred).
      2. Player-based: pull replays for a list of known pro player platform IDs
         (useful for supplementing group coverage or targeting specific players).

    Rate limits (free tier): ~2 requests/second.
    Responses are cached to disk so re-runs skip already-downloaded replays.
    """

    BASE_URL = "https://ballchasing.com/api"

    def __init__(self, api_key: str) -> None:
        self.session = requests.Session()
        self.session.headers.update({"Authorization": api_key})

    def _get(self, url: str, params: Optional[Dict] = None, max_retries: int = 5) -> requests.Response:
        """
        GET with automatic retry-with-backoff on 429 (rate limited).

        Respects the ``Retry-After`` header when Ballchasing sends one;
        otherwise backs off exponentially (2s, 4s, 8s, ...).
        """
        for attempt in range(max_retries + 1):
            response = self.session.get(url, params=params)
            if response.status_code != 429:
                response.raise_for_status()
                return response

            if attempt == max_retries:
                response.raise_for_status()

            retry_after = response.headers.get("Retry-After")
            wait = float(retry_after) if retry_after else 2 ** (attempt + 1)
            print(f"  [rate limited] 429 — retrying in {wait:.0f}s (attempt {attempt + 1}/{max_retries})")
            time.sleep(wait)

        raise RuntimeError("unreachable")  # loop always returns or raises

    # -------------------------------------------------------------------------
    # Auth
    # -------------------------------------------------------------------------

    def ping(self) -> Dict:
        """Verify the API key and return the authenticated uploader's info."""
        response = self._get(f"{self.BASE_URL}/")
        return response.json()

    # -------------------------------------------------------------------------
    # Replay endpoints
    # -------------------------------------------------------------------------

    def get_replay(self, replay_id: str) -> Dict:
        """Fetch full statistics for a single replay."""
        response = self._get(f"{self.BASE_URL}/replays/{replay_id}")
        return response.json()

    def iter_replays(
        self,
        group: Optional[str] = None,
        player_id: Optional[str] = None,
        player_name: Optional[str] = None,
        playlist: Optional[str] = None,
        max_replays: int = 2000,
        delay: float = 1.2,
    ) -> Generator[Dict, None, None]:
        """
        Yield replay metadata dicts, following Ballchasing's cursor pagination.

        :param group: Group ID to scope results to (e.g. an RLCS event group).
        :param player_id: Platform ID, e.g. "steam:76561198xxxxxxxxx".
        :param player_name: Display name filter (partial match supported).
        :param playlist: e.g. "tournament-standard". Pass None to include all.
        :param max_replays: Safety cap on total replays yielded.
        :param delay: Seconds to sleep between paginated requests.
        """
        params: Dict = {"count": 200}
        if group:
            params["group"] = group
        if player_id:
            params["player-id"] = player_id
        if player_name:
            params["player-name"] = player_name
        if playlist:
            params["playlist"] = playlist

        url: Optional[str] = f"{self.BASE_URL}/replays"
        yielded = 0

        while url and yielded < max_replays:
            response = self._get(url, params=params)
            data = response.json()

            for replay in data.get("list", []):
                if yielded >= max_replays:
                    return
                yield replay
                yielded += 1

            # "next" is a full URL with cursor embedded; clear params to avoid conflicts.
            url = data.get("next")
            params = None

            if url:
                time.sleep(delay)

    # -------------------------------------------------------------------------
    # Group endpoints
    # -------------------------------------------------------------------------

    def get_group(self, group_id: str) -> Dict:
        """Fetch metadata for a specific replay group."""
        response = self._get(f"{self.BASE_URL}/groups/{group_id}")
        return response.json()

    def list_groups(
        self,
        name: Optional[str] = None,
        creator: Optional[str] = None,
        count: int = 200,
        parent: Optional[str] = None,
    ) -> List[Dict]:
        """
        Search for replay groups by name or uploader.

        :param name: Partial name match, e.g. "RLCS" or "World Championship".
        :param creator: Filter by uploader's Steam/Epic ID or display name.
        :param parent: Only return direct children of this group ID.
        :param count: Max results to return (API cap is 200).
        :return: List of group metadata dicts.
        """
        params: Dict = {"count": min(count, 200)}
        if name:
            params["name"] = name
        if creator:
            params["creator"] = creator
        if parent:
            params["group"] = parent

        response = self._get(f"{self.BASE_URL}/groups", params=params)
        return response.json().get("list", [])

    def iter_group_tree(self, group_id: str, delay: float = 1.2) -> Generator[str, None, None]:
        """
        Yield ``group_id`` and every descendant group ID (depth-first).

        Ballchasing's ``/replays?group=`` filter is NOT recursive: replays only
        match the exact group that holds them (for RLCS that is the per-series
        leaf group, e.g. ``twis-vs-m80-...``), so parents must be expanded.
        """
        yield group_id
        for child in self.list_groups(parent=group_id):
            time.sleep(delay)
            yield from self.iter_group_tree(child["id"], delay=delay)

    # -------------------------------------------------------------------------
    # Download helpers
    # -------------------------------------------------------------------------

    def download_group_replays(
        self,
        group_id: str,
        output_dir: Path,
        delay: float = 1.2,
        max_replays: int = 2000,
    ) -> int:
        """
        Download all replay JSONs from a Ballchasing group (e.g. an RLCS event).
        Replays already on disk are skipped.

        :param group_id: Ballchasing group ID for the tournament/event.
        :param output_dir: Directory to write cached replay JSON files.
        :param delay: Seconds between API requests (respect rate limits).
        :param max_replays: Safety cap on total replays to process.
        :return: Number of replays newly downloaded this run.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        downloaded = 0
        seen = 0

        def _replays():
            nonlocal seen
            for gid in self.iter_group_tree(group_id, delay=delay):
                for meta in self.iter_replays(group=gid, max_replays=max_replays, delay=delay):
                    if seen >= max_replays:
                        return
                    seen += 1
                    yield meta

        for meta in _replays():
            replay_id = meta["id"]
            filepath = output_dir / f"{replay_id}.json"

            if filepath.exists():
                print(f"  [skip]  {replay_id}")
                continue

            try:
                replay_data = self.get_replay(replay_id)
                with open(filepath, "w") as f:
                    json.dump(replay_data, f)
                downloaded += 1
                print(f"  [saved] {replay_id}  ({downloaded} new)")
                time.sleep(delay)
            except requests.HTTPError as e:
                print(f"  [error] {replay_id}: {e}")

        print(f"\nGroup {group_id}: {downloaded} new replays saved to {output_dir}")
        return downloaded

    def download_player_replays(
        self,
        player_ids: List[str],
        output_dir: Path,
        playlist: Optional[str] = "tournament-standard",
        delay: float = 1.2,
        max_per_player: int = 500,
    ) -> int:
        """
        Download replays for a list of pro players by platform ID.
        Useful for supplementing group-based collection or targeting specific pros.

        :param player_ids: Platform IDs, e.g. ["steam:76561198xxxxxxxxx", ...].
        :param output_dir: Directory to write cached replay JSON files.
        :param playlist: Filter by playlist; None includes all. Use
                         "tournament-standard" for RLCS events.
        :param delay: Seconds between API requests.
        :param max_per_player: Cap on replays fetched per player.
        :return: Total new replays downloaded across all players.
        """
        output_dir = Path(output_dir)
        output_dir.mkdir(parents=True, exist_ok=True)

        total = 0
        for pid in player_ids:
            print(f"\nFetching replays for: {pid}")
            for meta in self.iter_replays(
                player_id=pid,
                playlist=playlist,
                max_replays=max_per_player,
                delay=delay,
            ):
                replay_id = meta["id"]
                filepath = output_dir / f"{replay_id}.json"

                if filepath.exists():
                    continue

                try:
                    replay_data = self.get_replay(replay_id)
                    with open(filepath, "w") as f:
                        json.dump(replay_data, f)
                    total += 1
                    print(f"  [saved] {replay_id}  ({total} total)")
                    time.sleep(delay)
                except requests.HTTPError as e:
                    print(f"  [error] {replay_id}: {e}")

        print(f"\nTotal new replays downloaded: {total}")
        return total


if __name__ == "__main__":
    api_key = os.getenv("BALLCHASING_API_KEY")
    if not api_key:
        raise ValueError("BALLCHASING_API_KEY not set in environment or .env file")

    client = BallchasingAPI(api_key)

    # Verify credentials
    info = client.ping()
    print(f"Authenticated as: {info.get('name')} (Steam ID: {info.get('steam_id')})")

    # Example: search for RLCS replay groups
    groups = client.list_groups(name="RLCS")
    print(f"\nFound {len(groups)} groups matching 'RLCS':")
    for g in groups[:5]:
        print(f"  {g['id']}  {g.get('name')}  (replays: {g.get('direct_replays', '?')})")
