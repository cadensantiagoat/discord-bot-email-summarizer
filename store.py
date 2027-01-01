"""Remembers which emails were handled and a short record of each flagged item. Never the email text."""
import sqlite3
from datetime import UTC, datetime, timedelta

SCHEMA = """
CREATE TABLE IF NOT EXISTS seen (
    account TEXT, gmail_id TEXT, message_id TEXT, attempts INTEGER DEFAULT 0, done INTEGER DEFAULT 0,
    updated TEXT, PRIMARY KEY (account, gmail_id));
CREATE INDEX IF NOT EXISTS seen_message ON seen (message_id);
CREATE TABLE IF NOT EXISTS items (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT, gmail_id TEXT, sender TEXT, subject TEXT, received TEXT,
    category TEXT, title TEXT, company TEXT, location TEXT, relocation INTEGER,
    deadline TEXT, reason TEXT, link TEXT);
CREATE TABLE IF NOT EXISTS chunks (
    account TEXT, gmail_id TEXT, n INTEGER, received TEXT, vector BLOB, PRIMARY KEY (account, gmail_id, n));
CREATE TABLE IF NOT EXISTS state (key TEXT PRIMARY KEY, value TEXT);
"""
FIELDS = ("category", "title", "company", "location", "relocation", "deadline", "reason", "link")


def _ago(days):
    return (datetime.now(UTC) - timedelta(days=days)).isoformat(timespec="seconds")


class Store:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        if "thread_id" not in [c["name"] for c in self.db.execute("PRAGMA table_info(items)")]:
            self.db.execute("ALTER TABLE items ADD COLUMN thread_id TEXT")

    def is_done(self, account, gmail_id):
        row = self.db.execute(
            "SELECT done FROM seen WHERE account = ? AND gmail_id = ?", (account, gmail_id)).fetchone()
        return bool(row and row["done"])

    def is_duplicate(self, message_id):
        """True if the same email was already handled, for example in the other account."""
        return bool(message_id and self.db.execute(
            "SELECT 1 FROM seen WHERE message_id = ? AND done = 1", (message_id,)).fetchone())

    def attempts(self, mail):
        row = self.db.execute("SELECT attempts FROM seen WHERE account = ? AND gmail_id = ?",
                              (mail.account, mail.gmail_id)).fetchone()
        return row["attempts"] if row else 0

    def _mark(self, mail, done, failed):
        self.db.execute(
            """INSERT INTO seen (account, gmail_id, message_id, attempts, done, updated) VALUES (?, ?, ?, ?, ?, ?)
               ON CONFLICT DO UPDATE SET attempts = attempts + excluded.attempts, done = excluded.done,
               updated = excluded.updated""",
            (mail.account, mail.gmail_id, mail.message_id, failed, done, _ago(0)))

    def failed(self, mail):
        with self.db:
            self._mark(mail, 0, 1)

    def _already_listed(self, item):
        """True if the same job was flagged in the last 30 days, since job alerts repeat postings."""
        return bool(item["company"] and item["category"] in ("opportunity", "maybe") and self.db.execute(
            """SELECT 1 FROM items WHERE category IN ('opportunity', 'maybe') AND received > ?
               AND lower(title) = lower(?) AND lower(company) = lower(?) AND location IS ?""",
            (_ago(30), item["title"], item["company"], item["location"])).fetchone())

    def finish(self, mail, items):
        """Save the items and mark the email handled, together, so a crash can neither lose nor repeat them."""
        with self.db:
            self._mark(mail, 1, 0)
            for item in items:
                if self._already_listed(item):
                    continue
                self.db.execute(
                    f"INSERT INTO items (account, gmail_id, thread_id, sender, subject, received, {', '.join(FIELDS)}) "
                    f"VALUES ({', '.join('?' * (6 + len(FIELDS)))})",
                    (mail.account, mail.gmail_id, mail.thread_id, mail.sender, mail.subject, mail.received,
                     *(item[f] for f in FIELDS)))

    def items_after(self, item_id):
        return self.db.execute("SELECT * FROM items WHERE id > ? ORDER BY id", (item_id,)).fetchall()

    def item(self, item_id):
        return self.db.execute("SELECT * FROM items WHERE id = ?", (item_id,)).fetchone()

    def items_since(self, days):
        return self.db.execute("SELECT * FROM items WHERE received > ? ORDER BY id", (_ago(days),)).fetchall()

    def search(self, words, days=None, limit=5):
        """Return the newest items containing every word."""
        words = [w.removesuffix("ing") for w in words.split()]  # so "engineering" also finds "engineer"
        text = "title || ' ' || ifnull(company, '') || ' ' || ifnull(location, '') || ' ' || subject || ' ' || sender"
        return self.db.execute(
            f"SELECT * FROM items WHERE received > ? {f'AND {text} LIKE ? ' * len(words)}"
            "ORDER BY received DESC LIMIT ?",
            (_ago(days or 365), *(f"%{w}%" for w in words), limit)).fetchall()

    def is_indexed(self, account, gmail_id):
        return bool(self.db.execute(
            "SELECT 1 FROM chunks WHERE account = ? AND gmail_id = ?", (account, gmail_id)).fetchone())

    def add_vectors(self, mail, vectors):
        with self.db:
            self.db.executemany("INSERT OR REPLACE INTO chunks VALUES (?, ?, ?, ?, ?)",
                                [(mail.account, mail.gmail_id, n, mail.received, v) for n, v in enumerate(vectors)])

    def vectors(self, days):
        return self.db.execute("SELECT * FROM chunks WHERE received > ?", (_ago(days),)).fetchall()

    def get(self, key, default=None):
        row = self.db.execute("SELECT value FROM state WHERE key = ?", (key,)).fetchone()
        return row["value"] if row else default

    def set(self, key, value):
        with self.db:
            self.db.execute("INSERT OR REPLACE INTO state VALUES (?, ?)", (key, str(value)))

    def prune(self):
        with self.db:
            self.db.execute("DELETE FROM items WHERE received < ?", (_ago(365),))
            # must outlive mail.LOOKBACK_DAYS, or old emails would be sorted again
            self.db.execute("DELETE FROM seen WHERE updated < ?", (_ago(60),))
            # a little longer than rag.DAYS, or emails at the edge would be indexed again and again
            self.db.execute("DELETE FROM chunks WHERE received < ?", (_ago(92),))
