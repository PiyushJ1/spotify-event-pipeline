#!/usr/bin/env python3
"""Email each user their month in music. Covers the month before the current one (local time).

Usage:
    python3 scripts/top_songs_past_month.py [--month YYYY-MM] [--preview FILE]

--preview writes the email to FILE instead of sending it.
"""

import argparse
import logging
import os
import sys
from collections import Counter
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts.email_common import (
    TIMEZONE, Play, day_name, duration, heading, load_plays, page, paragraph, plain_list,
    plural, send_email, song_list, top_artists, top_songs,
)
from src.common.db import SessionLocal
from src.common.models import User

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("top_songs_past_month")


def month_before(d: date) -> date:
    """First day of the previous month."""
    return (d.replace(day=1) - timedelta(days=1)).replace(day=1)


def in_month(plays: list[Play], month: date) -> list[Play]:
    return [p for p in plays if (p.day.year, p.day.month) == (month.year, month.month)]


def compared_to(count: int, previous: int, month: date) -> str:
    if not previous:
        return ""
    if abs(count - previous) <= previous * 0.05:
        return f" About the same as {month:%B}."
    word = "more" if count > previous else "fewer"
    return f" {abs(count - previous):,} {word} than {month:%B}."


def top_albums(plays: list[Play], n: int) -> list[tuple[str, int]]:
    """Albums with at least three different songs played, so singles don't count."""
    songs = {}
    for p in plays:
        songs.setdefault(p.album, set()).add(p.song)
    counts = Counter(p.album for p in plays if len(songs[p.album]) >= 3)
    return counts.most_common(n)


def build(history: list[Play], month: date) -> tuple[str, str] | None:
    """(subject, html), or None if nothing was played that month."""
    plays = in_month(history, month)
    if not plays:
        return None
    before = [p for p in history if p.day < month]
    previous = month_before(month)

    busiest, most = Counter(p.day for p in plays).most_common(1)[0]
    body = paragraph(
        f"{plural(len(plays), 'song')}, {duration(sum(p.minutes for p in plays))}."
        + compared_to(len(plays), len(in_month(before, previous)), previous)
    ) + paragraph(f"Your biggest day was {day_name(busiest)}, with {plural(most, 'song')}.")

    songs = top_songs(plays, 10)
    body += heading("Top songs") + song_list([(p, plural(n, "play")) for p, n in songs])
    artists = top_artists(plays, 5)
    body += heading("Top artists") + plain_list([(a, plural(n, "play")) for a, n in artists])
    albums = top_albums(plays, 5)
    if albums:
        body += heading("Top albums") + plain_list([(a, plural(n, "play")) for a, n in albums])

    known = {a for p in before for a in p.artists}
    new = Counter(a for p in plays for a in p.artists if a not in known)
    kept = [(a, n) for a, n in new.most_common(5) if n >= 3]
    if before and kept:
        body += heading("New artists this month") + plain_list(
            [(a, plural(n, "play")) for a, n in kept]
        )

    return f"{month:%B}: {songs[0][0].title} was your most played", page(f"{month:%B %Y}", body)


def main():
    ap = argparse.ArgumentParser(description="Send the monthly listening email")
    ap.add_argument(
        "--month",
        type=lambda s: datetime.strptime(s, "%Y-%m").date(),
        help="month to cover (default: last month)",
    )
    ap.add_argument("--preview", metavar="FILE", help="write the email here, send nothing")
    args = ap.parse_args()
    month = args.month or month_before(datetime.now(TIMEZONE).date())

    with SessionLocal() as db:
        users = [(u.id, u.email) for u in db.query(User).order_by(User.id)]
        for user_id, email in users:
            if not email and not args.preview:
                logger.info("Skipping user %s: no email on record", user_id)
                continue
            result = build(load_plays(db, user_id), month)
            db.rollback()
            if not result:
                logger.info("Skipping user %s: nothing played in %s", user_id, f"{month:%Y-%m}")
                continue
            subject, html = result
            if args.preview:
                with open(args.preview, "w", encoding="utf-8") as f:
                    f.write(html)
                print(f"Subject: {subject}\nWritten to {args.preview}")
                return
            send_email(email, subject, html)


if __name__ == "__main__":
    main()
