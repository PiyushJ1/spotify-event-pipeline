#!/usr/bin/env python3
"""Email each user what they played yesterday (local time).

Usage:
    python3 scripts/summarise_past_day.py [--date YYYY-MM-DD] [--preview FILE]

--preview writes the email to FILE instead of sending it.
"""

import argparse
import logging
import os
import sys
from datetime import date, datetime, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from scripts.email_common import (
    TIMEZONE, Play, day_name, duration, first_plays, heading, load_plays, page, paragraph,
    plain_list, plural, remark, send_email, song_list, top_artists, top_songs,
)
from src.common.db import SessionLocal
from src.common.models import User

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("summarise_past_day")

LONG_GAP = timedelta(days=60)


def compared_to_usual(count: int, before: list[Play], day: date) -> str:
    """Compare with the average of the 30 days before."""
    start = day - timedelta(days=30)
    if not before or before[0].day > start:
        return ""  # not enough history yet
    usual = round(sum(p.day >= start for p in before) / 30)
    if count > usual * 1.3:
        return f" More than usual: you average {usual} a day."
    if count < usual * 0.7:
        return f" Less than usual: you average {usual} a day."
    return " About a normal day for you."


def comebacks(before: list[Play], plays: list[Play]) -> list[tuple[Play, date]]:
    """Songs that hadn't been played for a long time, longest gap first."""
    last = {p.song: p for p in before}
    found = {}
    for p in plays:
        old = last.get(p.song)
        if old and p.at - old.at >= LONG_GAP:
            found.setdefault(p.song, (p, old.day))
    return sorted(found.values(), key=lambda x: x[1])


def standout(plays, repeats, old, new, top_artist) -> str:
    """The one thing worth remarking on, or "" on an ordinary day."""
    artist, count = top_artist
    if repeats and repeats[0][1] >= 5:
        p, n = repeats[0]
        return f'"{p.title}" by {p.artist} was played {n} times on {p.day:%A}.'
    if old:
        p, d = old[0]
        return f'"{p.title}" by {p.artist} was played for the first time since {d.day} {d:%B}.'
    if len(plays) >= 10 and count >= len(plays) / 2:
        return f"{count} of the {len(plays)} songs on {plays[0].day:%A} were by {artist}."
    if new:
        return f'"{new[0].title}" by {new[0].artist} was played for the first time ever.'
    return ""


def build(history: list[Play], day: date) -> tuple[str, str] | None:
    """(subject, html), or None if nothing was played that day."""
    plays = [p for p in history if p.day == day]
    if not plays:
        return None
    before = [p for p in history if p.day < day]
    artists = top_artists(plays, 5)

    intro = (
        f"{plural(len(plays), 'song')}, {duration(sum(p.minutes for p in plays))}."
        + compared_to_usual(len(plays), before, day)
    )
    repeats = [(p, n) for p, n in top_songs(plays, 5) if n > 1]
    new = first_plays(before, plays)
    old = comebacks(before, plays)[:3]

    line = remark(standout(plays, repeats, old, new if before else [], artists[0]))
    body = (paragraph(line) if line else "") + paragraph(intro)

    if repeats:
        body += heading("On repeat") + song_list([(p, plural(n, "play")) for p, n in repeats])

    listed = [(a, plural(n, "song")) for a, n in artists if n > 1]
    if listed:
        body += heading("Artists") + plain_list(listed)

    if new and before:
        body += heading("Played for the first time") + song_list([(p, "") for p in new[:5]])
        if len(new) > 5:
            body += paragraph(f"and {len(new) - 5} more.")

    if old:
        body += heading("Back after a while") + song_list(
            [(p, f"last played {d.day} {d:%b}") for p, d in old]
        )

    subject = f"{day:%A}: {plural(len(plays), 'song')}"
    if repeats and repeats[0][1] >= 5:
        subject += f", {repeats[0][0].title} {repeats[0][1]} times"
    elif artists[0][1] > max(2, len(plays) / 3):
        subject += f", mostly {artists[0][0]}"
    return subject, page(day_name(day), body)


def main():
    ap = argparse.ArgumentParser(description="Send the daily listening email")
    ap.add_argument("--date", type=date.fromisoformat, help="day to cover (default: yesterday)")
    ap.add_argument("--preview", metavar="FILE", help="write the email here, send nothing")
    args = ap.parse_args()
    day = args.date or datetime.now(TIMEZONE).date() - timedelta(days=1)

    with SessionLocal() as db:
        users = [(u.id, u.email) for u in db.query(User).order_by(User.id)]
        for user_id, email in users:
            if not email and not args.preview:
                logger.info("Skipping user %s: no email on record", user_id)
                continue
            result = build(load_plays(db, user_id), day)
            db.rollback()
            if not result:
                logger.info("Skipping user %s: nothing played on %s", user_id, day)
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
