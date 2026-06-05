#!/usr/bin/env python3
"""
Kiro Log Ingestion Script
Walks kiro-logs (.json.gz) and kiro-user-activity (.csv) folders,
parses everything, and writes to kiro_logs.db in the same directory.
"""

import gzip
import json
import os
import csv
import sqlite3
import re
from datetime import datetime, timezone
from pathlib import Path

# ── Paths ─────────────────────────────────────────────────────────────────────
SCRIPT_DIR = Path(__file__).parent
DB_PATH = SCRIPT_DIR / "kiro_logs.db"
LOGS_DIR = SCRIPT_DIR / "kiro-logs"
USAGE_DIR = SCRIPT_DIR / "kiro-user-activity"


# ── DB Setup ──────────────────────────────────────────────────────────────────
def setup_db(conn):
    cur = conn.cursor()
    cur.executescript("""
        DROP TABLE IF EXISTS messages;
        DROP TABLE IF EXISTS usage;

        CREATE TABLE messages (
            request_id    TEXT PRIMARY KEY,
            user_id       TEXT NOT NULL,
            timestamp     TEXT NOT NULL,
            session_id    TEXT NOT NULL,
            prompt_raw    TEXT,
            prompt_clean  TEXT,
            response      TEXT,
            trigger_type  TEXT,
            model_id      TEXT
        );

        CREATE TABLE usage (
            date               TEXT NOT NULL,
            user_id            TEXT NOT NULL,
            conversations      INTEGER,
            total_messages     INTEGER,
            credits_used       REAL,
            opus_messages      INTEGER,
            sonnet_messages    INTEGER,
            subscription_tier  TEXT,
            PRIMARY KEY (date, user_id)
        );

        CREATE INDEX IF NOT EXISTS idx_messages_user    ON messages(user_id);
        CREATE INDEX IF NOT EXISTS idx_messages_session ON messages(session_id);
        CREATE INDEX IF NOT EXISTS idx_messages_ts      ON messages(timestamp);
    """)
    conn.commit()


# ── Helpers ───────────────────────────────────────────────────────────────────
def strip_user_id(raw: str) -> str:
    """Strip prefix like 'd-90677fd253.' from userId, return bare UUID."""
    if "." in raw:
        return raw.split(".", 1)[1]
    return raw


def clean_prompt(raw: str) -> str:
    """
    If the prompt contains 'following request:', extract the text between
    'following request:\n\n"' and the next '"'.
    Otherwise return the full prompt.
    """
    marker = "following request:"
    if marker not in raw:
        return raw
    idx = raw.find(marker) + len(marker)
    # Skip whitespace/newlines then opening quote
    rest = raw[idx:].lstrip()
    if rest.startswith('"'):
        rest = rest[1:]
        end = rest.find('"')
        if end != -1:
            return rest[:end]
    return raw


# ── Ingest chat logs ──────────────────────────────────────────────────────────
def ingest_logs(conn):
    if not LOGS_DIR.exists():
        print(f"[WARN] Logs directory not found: {LOGS_DIR}")
        return

    rows = []
    files_ok = 0
    files_err = 0

    gz_files = list(LOGS_DIR.rglob("*.json.gz"))
    total = len(gz_files)
    print(f"Found {total} .json.gz files")

    for i, path in enumerate(gz_files, 1):
        if i % 500 == 0:
            print(f"  Parsing log files... {i}/{total}")
        try:
            with gzip.open(path, "rt", encoding="utf-8") as f:
                data = json.load(f)
            for record in data.get("records", []):
                req = record.get("generateAssistantResponseEventRequest", {})
                resp = record.get("generateAssistantResponseEventResponse", {})

                request_id = resp.get("requestId", "")
                if not request_id:
                    continue

                raw_user_id = req.get("userId", "")
                user_id = strip_user_id(raw_user_id) if raw_user_id else ""
                timestamp = req.get("timeStamp", "")
                prompt_raw = req.get("prompt", "") or ""
                prompt_clean = clean_prompt(prompt_raw)
                response = resp.get("assistantResponse", "") or ""
                trigger_type = req.get("chatTriggerType", "")
                model_id = req.get("modelId", "")

                rows.append({
                    "request_id": request_id,
                    "user_id": user_id,
                    "timestamp": timestamp,
                    "session_id": "",  # filled in later
                    "prompt_raw": prompt_raw,
                    "prompt_clean": prompt_clean,
                    "response": response,
                    "trigger_type": trigger_type,
                    "model_id": model_id,
                })
            files_ok += 1
        except Exception as e:
            files_err += 1
            # Uncomment for verbose error logging:
            # print(f"  [SKIP] {path.name}: {e}")

    print(f"Parsed {files_ok} files, skipped {files_err} errors. {len(rows)} records loaded.")
    return rows


# ── Session inference ─────────────────────────────────────────────────────────
SESSION_GAP_MINUTES = 30


def assign_sessions(rows):
    """
    Group messages per user, sort by timestamp, split on 30-min gaps.
    Session ID format: {user_id}_{YYYYMMDD}_{session_index}
    """
    # Group by user
    by_user = {}
    for row in rows:
        uid = row["user_id"]
        by_user.setdefault(uid, []).append(row)

    def parse_ts(ts):
        try:
            # Remove sub-second precision beyond 6 digits for fromisoformat compat
            ts_clean = re.sub(r'(\.\d{6})\d+', r'\1', ts).rstrip("Z")
            return datetime.fromisoformat(ts_clean).replace(tzinfo=timezone.utc)
        except Exception:
            return None

    for uid, user_rows in by_user.items():
        # Sort; rows with unparseable timestamps go to end
        user_rows.sort(key=lambda r: parse_ts(r["timestamp"]) or datetime.max.replace(tzinfo=timezone.utc))

        session_idx = 0
        prev_dt = None
        # Track session start date for naming
        session_date = ""

        for row in user_rows:
            dt = parse_ts(row["timestamp"])
            if dt is None:
                row["session_id"] = f"{uid}_unknown_{session_idx}"
                continue

            date_str = dt.strftime("%Y%m%d")

            if prev_dt is None:
                # First message
                session_idx = 0
                session_date = date_str
            else:
                gap = (dt - prev_dt).total_seconds() / 60
                if gap > SESSION_GAP_MINUTES:
                    session_idx += 1
                    session_date = date_str

            row["session_id"] = f"{uid}_{session_date}_{session_idx}"
            prev_dt = dt

    return rows


# ── Ingest usage CSVs ─────────────────────────────────────────────────────────
def ingest_usage(conn):
    if not USAGE_DIR.exists():
        print(f"[WARN] Usage directory not found: {USAGE_DIR}")
        return

    csv_files = list(USAGE_DIR.rglob("*.csv"))
    total = len(csv_files)
    print(f"Found {total} .csv usage files")

    rows = []
    files_ok = 0
    files_err = 0

    for path in csv_files:
        try:
            with open(path, "r", encoding="utf-8") as f:
                reader = csv.DictReader(f)
                for row in reader:
                    # Strip BOM / whitespace from keys
                    row = {k.strip().lstrip("﻿"): v.strip() for k, v in row.items()}

                    date = row.get("Date", "").strip()
                    user_id = row.get("UserId", "").strip().strip('"')
                    conversations = _int(row.get("Chat_Conversations"))
                    total_messages = _int(row.get("Total_Messages"))
                    credits_used = _float(row.get("Credits_Used"))
                    opus_messages = _int(row.get("claude_opus_4.6_messages"))
                    sonnet_messages = _int(row.get("claude_sonnet_4.6_messages"))
                    subscription_tier = row.get("Subscription_Tier", "")

                    if not date or not user_id:
                        continue

                    rows.append((
                        date, user_id, conversations, total_messages,
                        credits_used, opus_messages, sonnet_messages,
                        subscription_tier,
                    ))
            files_ok += 1
        except Exception as e:
            files_err += 1
            # print(f"  [SKIP] {path.name}: {e}")

    cur = conn.cursor()
    cur.executemany("""
        INSERT OR REPLACE INTO usage
            (date, user_id, conversations, total_messages, credits_used,
             opus_messages, sonnet_messages, subscription_tier)
        VALUES (?,?,?,?,?,?,?,?)
    """, rows)
    conn.commit()
    print(f"Inserted {len(rows)} usage rows from {files_ok} files, {files_err} errors.")


def _int(v):
    try:
        return int(float(v)) if v else None
    except Exception:
        return None


def _float(v):
    try:
        return float(v) if v else None
    except Exception:
        return None


# ── Main ──────────────────────────────────────────────────────────────────────
def main():
    print(f"Database: {DB_PATH}")
    conn = sqlite3.connect(DB_PATH)

    print("Setting up database...")
    setup_db(conn)

    print("\n── Chat logs ────────────────────────────────")
    rows = ingest_logs(conn)

    print("\nAssigning session IDs...")
    rows = assign_sessions(rows)

    print("Writing messages to database...")
    cur = conn.cursor()
    cur.executemany("""
        INSERT OR REPLACE INTO messages
            (request_id, user_id, timestamp, session_id, prompt_raw,
             prompt_clean, response, trigger_type, model_id)
        VALUES (:request_id, :user_id, :timestamp, :session_id, :prompt_raw,
                :prompt_clean, :response, :trigger_type, :model_id)
    """, rows)
    conn.commit()

    msg_count = cur.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
    user_count = cur.execute("SELECT COUNT(DISTINCT user_id) FROM messages").fetchone()[0]
    session_count = cur.execute("SELECT COUNT(DISTINCT session_id) FROM messages").fetchone()[0]
    print(f"Inserted {msg_count} messages, {user_count} users, {session_count} sessions.")

    print("\n── Usage reports ────────────────────────────")
    ingest_usage(conn)

    conn.close()
    print("\nDone. Database ready at:", DB_PATH)


if __name__ == "__main__":
    main()
