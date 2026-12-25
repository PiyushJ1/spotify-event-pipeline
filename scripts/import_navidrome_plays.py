#!/usr/bin/env python3
"""Copy plays from Navidrome's own play log straight into listening_history (no SQS).

Usage:
    python3 scripts/import_navidrome_plays.py [--dry-run] [--since YYYY-MM-DD]

Navidrome's SQLite database is only ever read. Every run compares its whole play log with what is
already stored, so there is no cursor to keep: the first run brings in all past plays, later runs
only the new ones, and a run that fails part-way is picked up by the next one.

Tracks are looked up on Spotify by ISRC, then by title, artist and length, so they share ids, artists
and artwork with plays that came from Spotify. Songs Spotify doesn't have are stored with an
"nd:<navidrome id>" id.

Environment variables used:
- DATABASE_URL, SPOTIFY_CLIENT_ID, SPOTIFY_CLIENT_SECRET
- NAVIDROME_DB       path to navidrome.db (default /navidrome/navidrome.db)
- NAVIDROME_USER     Navidrome username; only needed if several people use the server
- NAVIDROME_USER_ID  id in our users table to store the plays under (default 1)
"""

import argparse
import json
import logging
import os
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime, timezone

import requests
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from src.common.db import SessionLocal
from src.common.models import Artist, ListeningHistory, Track, TrackArtist, User

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("import_navidrome_plays")

NAVIDROME_DB = os.getenv("NAVIDROME_DB", "/navidrome/navidrome.db")
NAVIDROME_USER = os.getenv("NAVIDROME_USER")
USER_ID = int(os.getenv("NAVIDROME_USER_ID", "1"))
MAX_LENGTH_DIFF_MS = 3000  # for matches by title: a bigger gap is probably another version


def normalise(text: str) -> str:
    """Letters and digits only, without the featured artists. Keeps (Remix), (Live) and so on."""
    text = re.sub(r"[(\[]\s*(feat|ft|with)\b[^)\]]*[)\]]|\s(feat|ft)\.?\s.*", "", text, flags=re.I)
    text = unicodedata.normalize("NFKD", text.lower().replace("$", "s"))
    return "".join(c for c in text if c.isalnum())


def read_plays(since: datetime | None) -> list[dict]:
    """Every play in Navidrome's log, oldest first."""
    con = sqlite3.connect(f"file:{NAVIDROME_DB}?mode=ro", uri=True, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            """
            SELECT s.submission_time, u.user_name, m.id AS media_id, m.title, m.artist,
                   m.album, m.duration, m.tags, m.participants
            FROM scrobbles s
            JOIN media_file m ON m.id = s.media_file_id
            JOIN user u ON u.id = s.user_id
            WHERE s.submission_time >= ?
            ORDER BY s.submission_time, s.id
            """,
            (int(since.timestamp()) if since else 0,),
        ).fetchall()
    finally:
        con.close()

    if NAVIDROME_USER:
        rows = [r for r in rows if r["user_name"] == NAVIDROME_USER]
    elif len({r["user_name"] for r in rows}) > 1:
        sys.exit("Several people have plays in Navidrome: set NAVIDROME_USER")

    plays = []
    for r in rows:
        isrcs = json.loads(r["tags"] or "{}").get("isrc") or [{}]
        artists = json.loads(r["participants"] or "{}").get("artist") or []
        plays.append(
            {
                "played_at": datetime.fromtimestamp(r["submission_time"], timezone.utc),
                "media_id": r["media_id"],
                "title": r["title"],
                "artist": r["artist"],
                "artists": [{"id": f"nd:{a['id']}", "name": a["name"]} for a in artists],
                "album": r["album"],
                "duration_ms": round((r["duration"] or 0) * 1000),
                "isrc": isrcs[0].get("value"),
            }
        )
    return plays


class Spotify:
    """Track lookups with the app's own credentials, so no user token is touched."""

    def __init__(self):
        self.session = requests.Session()
        resp = self.session.post(
            "https://accounts.spotify.com/api/token",
            data={"grant_type": "client_credentials"},
            auth=(os.environ["SPOTIFY_CLIENT_ID"], os.environ["SPOTIFY_CLIENT_SECRET"]),
            timeout=15,
        )
        resp.raise_for_status()
        self.session.headers["Authorization"] = f"Bearer {resp.json()['access_token']}"

    def get(self, path: str, **params) -> dict:
        for _ in range(4):
            resp = self.session.get(
                f"https://api.spotify.com/v1/{path}", params=params, timeout=15
            )
            if resp.status_code != 429:
                break
            wait = int(resp.headers.get("Retry-After", 5))
            if wait > 60:  # a long ban: give up now, the next run carries on from here
                break
            time.sleep(wait + 1)
        resp.raise_for_status()
        return resp.json()

    def search(self, query: str) -> list[dict]:
        return self.get("search", q=query, type="track", limit=10)["tracks"]["items"]

    def track(self, play: dict) -> dict | None:
        items = self.search(f"isrc:{play['isrc']}") if play["isrc"] else []
        if not items:
            items = self.by_title(play)
        # One recording can sit on several albums: prefer the one it was played from.
        same_album = [t for t in items if t["album"]["name"].lower() == play["album"].lower()]
        return (same_album or items or [None])[0]

    def by_title(self, play: dict) -> list[dict]:
        """Songs with the same title and main artist, and close to the same length."""
        title = re.sub(r"\s*[(\[]\s*(feat|ft|with)\b.*", "", play["title"], flags=re.I)
        return [
            t
            for t in self.search(f"{title} {play['artist']}"[:200])  # Spotify rejects very long queries
            if normalise(t["name"]) == normalise(play["title"])
            # Some files hold every artist in one name ("Headie One, M Huncho"): compare the start.
            and normalise(play["artist"]).startswith(normalise(t["artists"][0]["name"]))
            and abs(t["duration_ms"] - play["duration_ms"]) <= MAX_LENGTH_DIFF_MS
        ]

    def artist_image(self, artist_id: str) -> str | None:
        images = self.get(f"artists/{artist_id}").get("images")
        return images[0]["url"] if images else None


def describe(play: dict, spotify: Spotify) -> dict:
    """The tracks row for a play, plus its artists."""
    found = spotify.track(play)
    if found:
        images = found["album"].get("images")
        return {
            "id": found["id"],
            "name": found["name"],
            "artist": ", ".join(a["name"] for a in found["artists"]),
            "artists": [{"id": a["id"], "name": a["name"]} for a in found["artists"]],
            "album": found["album"]["name"],
            "image_url": images[0]["url"] if images else "",
            "duration_ms": found["duration_ms"],
            "popularity": found.get("popularity") or 0,
        }
    # image_url and popularity are NOT NULL in the tracks table
    return {
        "id": f"nd:{play['media_id']}",
        "name": play["title"],
        "artist": ", ".join(a["name"] for a in play["artists"]) or play["artist"],
        "artists": play["artists"],
        "album": play["album"],
        "image_url": "",
        "duration_ms": play["duration_ms"],
        "popularity": 0,
    }


def save(db, play: dict, track: dict, spotify: Spotify) -> bool:
    """Store one play in one transaction. False if it was already there."""
    columns = {k: v for k, v in track.items() if k != "artists"}
    db.execute(insert(Track).values(**columns).on_conflict_do_nothing())

    for a in track["artists"]:
        if not db.get(Artist, a["id"]):
            image = None if a["id"].startswith("nd:") else spotify.artist_image(a["id"])
            db.execute(insert(Artist).values(**a, image_url=image).on_conflict_do_nothing())
        db.execute(
            insert(TrackArtist)
            .values(track_id=track["id"], artist_id=a["id"])
            .on_conflict_do_nothing()
        )

    result = db.execute(
        insert(ListeningHistory)
        .values(
            track_id=track["id"],
            track_name=track["name"],
            artist=track["artist"],
            user_id=USER_ID,
            played_at=play["played_at"],
        )
        .on_conflict_do_nothing()
    )
    db.commit()
    return result.rowcount == 1


def main():
    ap = argparse.ArgumentParser(description="Import Navidrome plays into listening_history")
    ap.add_argument("--dry-run", action="store_true", help="show new plays, write nothing")
    ap.add_argument(
        "--since",
        type=lambda s: datetime.strptime(s, "%Y-%m-%d").replace(tzinfo=timezone.utc),
        help="ignore plays before this date (UTC)",
    )
    args = ap.parse_args()

    plays = read_plays(args.since)
    with SessionLocal() as db:
        if not db.get(User, USER_ID):
            sys.exit(f"No user {USER_ID} in the users table")

        # Spotify's timestamps have milliseconds, Navidrome's are whole seconds, so an exact match
        # on the time means this very play was already imported.
        stored = set(
            db.scalars(
                select(ListeningHistory.played_at).where(ListeningHistory.user_id == USER_ID)
            )
        )
        new = [p for p in plays if p["played_at"] not in stored]
        logger.info("%d plays in Navidrome, %d new", len(plays), len(new))

        if args.dry_run:
            for p in new:
                print(f"{p['played_at']:%Y-%m-%d %H:%M:%S}  {p['artist']} - {p['title']}")
            return
        if not new:
            return
        db.rollback()  # don't hold a transaction open during the lookups

        spotify, tracks, saved = Spotify(), {}, 0
        for p in new:
            if p["media_id"] not in tracks:
                tracks[p["media_id"]] = describe(p, spotify)
            saved += save(db, p, tracks[p["media_id"]], spotify)

    unmatched = sum(t["id"].startswith("nd:") for t in tracks.values())
    logger.info(
        "Saved %d plays of %d songs (%d songs not found on Spotify)",
        saved, len(tracks), unmatched,
    )


if __name__ == "__main__":
    main()
