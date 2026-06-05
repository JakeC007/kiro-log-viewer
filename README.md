# kiro-log-viewer

A local tool for browsing AWS S3 prompt logs exported from the Kiro IDE. Ingests raw `.json.gz` chat logs and `.csv` usage reports into a SQLite database and serves a web UI for exploring conversations.

![screenshot](docs/screenshot.png)

## Features

- Parses gzipped JSON chat logs and CSV usage reports into a local SQLite database
- Infers sessions by clustering each user's messages within 30-minute gaps
- Extracts the human's actual request from Kiro's boilerplate prompt wrapper
- Three-column viewer: user list, session browser, chat thread
- Full-text search across all prompts and responses
- Per-day usage bar showing credits, message counts, and model breakdown
- Raw prompt toggle to reveal the full boilerplate behind any cleaned prompt

## Requirements

- Python 3.8+
- No external dependencies just the standard library only :star2:

## Setup

1. Clone the repository
2. Place your data folders alongside the scripts:

```
kiro-log-viewer/
  ingest.py
  server.py
  viewer.html
  kiro-logs/           ← .json.gz chat log files
  kiro-user-activity/  ← .csv usage report files
```

3. Build the database:

```
python ingest.py
```

4. Start the viewer:

```
python server.py
```

5. Open `http://localhost:8765`

## Notes

- `kiro_logs.db` and data folders are `.gitignore`d — don't commit raw logs
- Re-running `ingest.py` drops and recreates the tables, so it's safe to run repeatedly
- `conversationId` is always null in the source logs; sessions are inferred from timing
- If a prompt doesn't match the expected boilerplate pattern, `prompt_clean` falls back to the full raw prompt
- Both the code and the README in this repo were cleaned up/refactored by claude