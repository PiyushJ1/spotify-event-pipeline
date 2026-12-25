"""Shared by the summary emails: loading plays, small stats helpers, layout and sending."""

import logging
import os
from collections import Counter, defaultdict
from dataclasses import dataclass
from datetime import date, datetime
from html import escape
from zoneinfo import ZoneInfo

import requests
from sqlalchemy import select

from src.common.models import Artist, ListeningHistory, Track, TrackArtist

logger = logging.getLogger("emails")

RESEND_API_KEY = os.getenv("RESEND_API_KEY")
RESEND_FROM_EMAIL = os.getenv("RESEND_FROM_EMAIL", "Listening log <onboarding@resend.dev>")
TIMEZONE = ZoneInfo(os.getenv("EMAIL_TIMEZONE", "Australia/Sydney"))


@dataclass(frozen=True)
class Play:
    at: datetime  # local time
    title: str
    artist: str
    artists: tuple[str, ...]
    album: str
    image: str
    minutes: float

    @property
    def day(self) -> date:
        return self.at.date()

    @property
    def song(self) -> tuple[str, str]:
        """The same song can have several track ids (single, album, deluxe), so count by name."""
        return self.title.lower(), self.artist.lower()


def load_plays(db, user_id: int) -> list[Play]:
    """Everything the user has played, oldest first."""
    linked = defaultdict(list)
    for track_id, name in db.execute(
        select(TrackArtist.track_id, Artist.name).join(Artist, Artist.id == TrackArtist.artist_id)
    ):
        linked[track_id].append(name)

    rows = db.execute(
        select(ListeningHistory.played_at, Track)
        .join(Track, Track.id == ListeningHistory.track_id)
        .where(ListeningHistory.user_id == user_id)
        .order_by(ListeningHistory.played_at)
    )
    return [
        Play(
            at=played_at.astimezone(TIMEZONE),
            title=t.name,
            artist=t.artist,
            # tracks saved before the artists table existed have no links
            artists=tuple(linked.get(t.id) or t.artist.split(", ")),
            album=t.album,
            image=t.image_url,
            minutes=t.duration_ms / 60000,
        )
        for played_at, t in rows
    ]


def top_songs(plays: list[Play], n: int) -> list[tuple[Play, int]]:
    counts = Counter(p.song for p in plays)
    latest = {p.song: p for p in plays}
    return [(latest[song], count) for song, count in counts.most_common(n)]


def top_artists(plays: list[Play], n: int) -> list[tuple[str, int]]:
    return Counter(a for p in plays for a in p.artists).most_common(n)


def first_plays(before: list[Play], plays: list[Play]) -> list[Play]:
    """Songs in `plays` that were never played before."""
    known, new = {p.song for p in before}, []
    for p in plays:
        if p.song not in known:
            known.add(p.song)
            new.append(p)
    return new


# ---------- wording ----------
def plural(n: int, word: str) -> str:
    return f"{n:,} {word}{'' if n == 1 else 's'}"


def duration(minutes: float) -> str:
    minutes = round(minutes)
    if minutes < 60:
        return plural(minutes, "minute")
    if minutes >= 600:
        return plural(round(minutes / 60), "hour")
    if minutes % 60 == 0:
        return plural(minutes // 60, "hour")
    return f"{minutes // 60}h {minutes % 60}m"


def day_name(d: date, year: bool = False) -> str:
    return f"{d:%A} {d.day} {d:%B}" + (f" {d.year}" if year else "")


# ---------- layout: plain tables and inline styles, which every mail app can show ----------
GREY = "color:#767676"


def heading(text: str) -> str:
    return f'<h2 style="font-size:15px;font-weight:600;margin:32px 0 6px">{escape(text)}</h2>'


def paragraph(text: str) -> str:
    return f'<p style="font-size:15px;line-height:1.5;margin:0 0 6px">{escape(text)}</p>'


def song_list(rows: list[tuple[Play, str]]) -> str:
    """Cover, title and artist, with a short note on the right."""
    html = ""
    for p, note in rows:
        cover = (
            f'<img src="{escape(p.image)}" width="40" height="40" alt="" style="display:block;width:40px;height:40px">'
            if p.image
            else '<div style="width:40px;height:40px;background:#e8e8e8"></div>'
        )
        html += f"""<tr>
<td width="52" style="width:52px;padding:5px 0">{cover}</td>
<td style="padding:5px 12px 5px 0;font-size:15px;line-height:1.35">{escape(p.title)}<br><span style="font-size:13px;{GREY}">{escape(p.artist)}</span></td>
<td align="right" style="padding:5px 0;font-size:13px;white-space:nowrap;{GREY}">{escape(note)}</td>
</tr>"""
    return f'<table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="width:100%">{html}</table>'


def plain_list(rows: list[tuple[str, str]]) -> str:
    html = "".join(
        f'<tr><td style="padding:4px 12px 4px 0;font-size:15px">{escape(name)}</td>'
        f'<td align="right" style="padding:4px 0;font-size:13px;white-space:nowrap;{GREY}">{escape(note)}</td></tr>'
        for name, note in rows
    )
    return f'<table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="width:100%">{html}</table>'


def page(title: str, body: str) -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><meta name="viewport" content="width=device-width"><title>{escape(title)}</title></head>
<body style="margin:0;padding:0;background:#ffffff;color:#1a1a1a;font-family:-apple-system,'Segoe UI',Roboto,Helvetica,Arial,sans-serif">
<table width="100%" cellpadding="0" cellspacing="0" role="presentation"><tr><td align="center" style="padding:28px 20px">
<table width="100%" cellpadding="0" cellspacing="0" role="presentation" style="width:100%;max-width:520px"><tr><td align="left">
<h1 style="font-size:22px;font-weight:600;margin:0 0 10px">{escape(title)}</h1>
{body}
<p style="font-size:12px;margin:36px 0 0;{GREY}">Spotify and Navidrome plays, {escape(TIMEZONE.key.split("/")[-1].replace("_", " "))} time.</p>
</td></tr></table>
</td></tr></table>
</body>
</html>"""


def send_email(to_email: str, subject: str, html_body: str):
    try:
        resp = requests.post(
            "https://api.resend.com/emails",
            headers={"Authorization": f"Bearer {RESEND_API_KEY}"},
            json={
                "from": RESEND_FROM_EMAIL,
                "to": [to_email],
                "subject": subject,
                "html": html_body,
            },
            timeout=30,
        )
        resp.raise_for_status()
        logger.info("Email sent, id: %s", resp.json().get("id"))
    except Exception as e:
        logger.exception("Resend email failed: %s", e)
