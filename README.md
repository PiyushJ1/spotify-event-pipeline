# Spotify Event Pipeline

Tracks everything I listen to, on Spotify and on my self-hosted [Navidrome](https://www.navidrome.org/) server, in one PostgreSQL database. Emails a short summary every day and month.

## How it works

```mermaid
flowchart LR
    Spotify[Spotify API] -->|hourly| Poller[Poller] --> SQS[AWS SQS] --> Consumer[Consumer] --> DB[(Neon PostgreSQL)]
    Navidrome[(Navidrome play log)] -->|hourly, read-only| Import[Navidrome import] --> DB
    Import -.->|look up tracks| Spotify
    DB --> Emails[Daily and monthly emails]
```

It runs on a home server as two Docker containers built from the same image:

- **`api`**: FastAPI app for connecting a Spotify account (OAuth).
- **`scheduler`**: runs the jobs in [`deploy/crontab`](deploy/crontab) with supercronic. Times are in Sydney time.

| Job | Schedule | Script |
|---|---|---|
| Spotify plays → SQS → database | hourly | `scripts/run_poller_handler.py` |
| Navidrome plays → database | hourly | `scripts/import_navidrome_plays.py` |
| Daily email, covering yesterday | 00:20 every day | `scripts/summarise_past_day.py` |
| Monthly email, covering last month | 00:30 on the 1st | `scripts/top_songs_past_month.py` |

### Spotify plays

The poller fetches each user's 50 most recent plays and sends them to SQS. The consumer then saves the tracks, artists and plays. Fetching the same play twice is harmless: `(user_id, track_id, played_at)` is unique.

### Navidrome plays

Navidrome logs every play in its own SQLite database. The import reads that log and writes new plays straight to PostgreSQL, without SQS. It compares the whole log with what is already stored, so the first run brings in all past plays and a missed run is caught up by the next one.

Tracks are matched to Spotify so both sources share the same track ids and artwork:

1. by ISRC
2. otherwise by title, main artist and length (within 3 seconds)
3. otherwise the play is saved with the file's own tags and an `nd:<navidrome id>` track id

### Emails

The daily email compares the day with the last 30, and lists songs on repeat, top artists, first-time plays and songs that came back after two months or more. The monthly one has the top songs, artists and albums, and new artists.

The daily email can open with one AI-written line. The code picks the fact and the model only words it; if no model gives a usable answer, the email goes out without it.

To see one without sending it (works for `top_songs_past_month.py --month YYYY-MM` too):

```bash
python3 scripts/summarise_past_day.py --date 2026-12-23 --preview email.html
```

## Deployment

Needs Docker, a Spotify app, an SQS queue and a PostgreSQL database.

```bash
git pull
docker compose -f docker-compose.homelab.yml up -d --build
docker compose -f docker-compose.homelab.yml logs -f scheduler
```

Navidrome's data folder is mounted read-only from `../music-server/navidrome`. Set `NAVIDROME_DATA` in `.env` if it is somewhere else.

To import Navidrome plays without waiting for the next hour (`--dry-run` only lists them):

```bash
docker compose -f docker-compose.homelab.yml exec scheduler python scripts/import_navidrome_plays.py --dry-run
```

## Environment variables

Create `.env` in the project root:

```env
SPOTIFY_CLIENT_ID=...
SPOTIFY_CLIENT_SECRET=...
SPOTIFY_CALLBACK_URL=http://127.0.0.1:8000/callback   # docker-compose.homelab.yml overrides this
DATABASE_URL=postgresql://...

AWS_ACCESS_KEY_ID=...
AWS_SECRET_ACCESS_KEY=...
AWS_REGION=ap-southeast-2
SQS_QUEUE_URL=...

RESEND_API_KEY=...        # sends the emails
OPENROUTER_API_KEY=...    # optional: one AI-written line in the daily email
```

Optional:

| Variable | Default | Purpose |
|---|---|---|
| `RESEND_FROM_EMAIL` | Resend's test address | Sender of the emails |
| `OPENROUTER_MODEL` | `openrouter/free` | Model for that line. The default uses whichever free model is available |
| `EMAIL_TIMEZONE` | `Australia/Sydney` | Where a day starts and ends in the emails |
| `NAVIDROME_DATA` | `../music-server/navidrome` | Navidrome's data folder on the host |
| `NAVIDROME_USER` | none | Navidrome username, needed if several people use the server |
| `NAVIDROME_USER_ID` | `1` | `users.id` to save Navidrome plays under |

## Local development

Needs Python 3.12+ and an SQS queue: the code connects to AWS, not to the LocalStack container in `docker-compose.yml`.

```bash
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

docker compose up -d postgres          # DATABASE_URL=postgresql://admin:password@localhost:5432/spotify_db
python3 -m scripts.init_db             # create the tables
uvicorn src.poller.main:app --reload   # then open http://127.0.0.1:8000/login
```

After connecting an account, run the jobs by hand:

```bash
python3 scripts/run_poller_handler.py
NAVIDROME_DB=/path/to/navidrome.db python3 scripts/import_navidrome_plays.py
```

## Project structure

```text
├── docker-compose.homelab.yml        # production: api + scheduler
├── docker-compose.yml                # local PostgreSQL + LocalStack
├── Dockerfile
├── deploy/crontab                    # job schedule
├── alembic/                          # database migrations
├── scripts/
│   ├── run_poller_handler.py         # Spotify poll, then consume the queue
│   ├── import_navidrome_plays.py     # Navidrome import
│   ├── email_common.py               # stats and layout shared by the emails
│   ├── summarise_past_day.py         # daily email
│   ├── top_songs_past_month.py       # monthly email
│   ├── backfill_artist_imgs.py       # fetch missing artist images
│   └── init_db.py                    # create the tables
└── src/
    ├── common/                       # database connection and models
    ├── poller/                       # FastAPI app, OAuth, Spotify poller
    └── worker/consumer.py            # SQS → PostgreSQL
```

## Useful queries

```sql
-- latest plays
SELECT played_at, track_name, artist FROM listening_history ORDER BY played_at DESC LIMIT 20;

-- Navidrome songs with no Spotify match
SELECT id, name, artist FROM tracks WHERE id LIKE 'nd:%';
```

## To do

- Authentication, so users can't see each other's listening history
- A `source` column to tell Spotify and Navidrome plays apart
- Fix the Alembic baseline
- Tests and CI

See also [`TODO.md`](TODO.md).
