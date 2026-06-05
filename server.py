#!/usr/bin/env python3
"""
Kiro Log Viewer — Local HTTP Server
Serves viewer.html and a JSON API backed by kiro_logs.db.
Run with: python server.py
Then open: http://localhost:8765
"""

import json
import os
import sqlite3
import urllib.parse
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

PORT = 8765
SCRIPT_DIR = Path(__file__).parent
DB_PATH = SCRIPT_DIR / "kiro_logs.db"
HTML_PATH = SCRIPT_DIR / "viewer.html"


def get_db():
    conn = sqlite3.connect(str(DB_PATH))
    conn.row_factory = sqlite3.Row
    return conn


class Handler(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        # Quieter logging — only print non-asset requests
        if not self.path.startswith("/api"):
            return
        print(f"  {self.address_string()} {format % args}")

    def send_json(self, data, status=200):
        body = json.dumps(data, default=str).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def send_error_json(self, msg, status=400):
        self.send_json({"error": msg}, status)

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        # ── Static ──────────────────────────────────────────────────────────
        if path == "/" or path == "/index.html":
            try:
                html = HTML_PATH.read_bytes()
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(html)))
                self.end_headers()
                self.wfile.write(html)
            except FileNotFoundError:
                self.send_error_json("viewer.html not found", 404)
            return

        # ── API ──────────────────────────────────────────────────────────────
        if not DB_PATH.exists():
            self.send_error_json("kiro_logs.db not found — run ingest.py first", 503)
            return

        try:
            conn = get_db()
            cur = conn.cursor()

            # GET /api/users
            if path == "/api/users":
                rows = cur.execute("""
                    SELECT
                        user_id,
                        COUNT(*) as total_messages,
                        MIN(timestamp) as first_seen,
                        MAX(timestamp) as last_seen
                    FROM messages
                    WHERE user_id != ''
                      AND TRIM(COALESCE(prompt_clean, prompt_raw, '')) != ''
                    GROUP BY user_id
                    ORDER BY total_messages DESC
                """).fetchall()
                self.send_json([dict(r) for r in rows])

            # GET /api/user/{user_id}
            elif path.startswith("/api/user/"):
                user_id = urllib.parse.unquote(path[len("/api/user/"):])
                rows = cur.execute("""
                    SELECT
                        session_id,
                        COUNT(*) as message_count,
                        MIN(timestamp) as start_time,
                        MAX(timestamp) as end_time
                    FROM messages
                    WHERE user_id = ?
                      AND TRIM(COALESCE(prompt_clean, prompt_raw, '')) != ''
                    GROUP BY session_id
                    ORDER BY start_time ASC
                """, (user_id,)).fetchall()
                self.send_json([dict(r) for r in rows])

            # GET /api/session/{session_id}
            elif path.startswith("/api/session/"):
                session_id = urllib.parse.unquote(path[len("/api/session/"):])
                rows = cur.execute("""
                    SELECT request_id, user_id, timestamp, prompt_raw,
                           prompt_clean, response, trigger_type, model_id
                    FROM messages
                    WHERE session_id = ?
                    ORDER BY timestamp ASC
                """, (session_id,)).fetchall()
                self.send_json([dict(r) for r in rows])

            # GET /api/usage/{user_id}
            elif path.startswith("/api/usage/"):
                user_id = urllib.parse.unquote(path[len("/api/usage/"):])
                rows = cur.execute("""
                    SELECT date, conversations, total_messages, credits_used,
                           opus_messages, sonnet_messages, subscription_tier
                    FROM usage
                    WHERE user_id = ?
                    ORDER BY date ASC
                """, (user_id,)).fetchall()
                self.send_json([dict(r) for r in rows])

            # GET /api/search?q={query}
            elif path == "/api/search":
                q = qs.get("q", [""])[0].strip()
                if not q:
                    self.send_json([])
                    return
                pattern = f"%{q}%"
                rows = cur.execute("""
                    SELECT request_id, user_id, session_id, timestamp,
                           prompt_clean, response
                    FROM messages
                    WHERE prompt_clean LIKE ? OR response LIKE ?
                    ORDER BY timestamp DESC
                    LIMIT 200
                """, (pattern, pattern)).fetchall()
                self.send_json([dict(r) for r in rows])

            else:
                self.send_error_json("Not found", 404)

            conn.close()

        except Exception as e:
            self.send_error_json(str(e), 500)


def main():
    if not DB_PATH.exists():
        print(f"[WARN] {DB_PATH} not found — run ingest.py first to build the database.")

    server = HTTPServer(("127.0.0.1", PORT), Handler)
    url = f"http://localhost:{PORT}"
    print(f"Kiro Log Viewer running at {url}")
    print("Press Ctrl+C to stop.")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
