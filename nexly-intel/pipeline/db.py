"""nexly-intel.pipeline.db

Thin SQLite access layer for the intent engine.

Tables
------
``intel_posts``
    Raw scraped posts as the source of truth (mirrors the intake schema used
    by the Reddit RSS scraper). Unscored rows have ``score IS NULL`` and
    ``status = 'pending'``.

``intel_scores``
    One row per scored post: the validated intent analysis + generated pitch.
    ``synced_to_leads`` records whether the qualified lead was copied into the
    Nexly ``leads`` table.

Both are created idempotently; any Dialect quirks are isolated here so the
scorer stays SQL-agnostic.
"""

from __future__ import annotations

import logging
import os
import sqlite3
from pathlib import Path

from core.config import INTEL_DB_PATH, NEXLY_DB_PATH

log = logging.getLogger("nexly_intel.db")


def connect(path: str | os.PathLike | None = None) -> sqlite3.Connection:
    """Open a SQLite connection (thread-safe for the worker loop)."""
    path = str(path or INTEL_DB_PATH)
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    return conn


# ------------------------------------------------------------------ schema
INTEL_POSTS_SQL = """
CREATE TABLE IF NOT EXISTS intel_posts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source TEXT NOT NULL DEFAULT 'reddit_rss',
    platform TEXT NOT NULL DEFAULT 'reddit',
    subreddit TEXT,
    title TEXT,
    body TEXT,
    url TEXT,
    permalink TEXT,
    author TEXT,
    score INTEGER,
    num_comments INTEGER,
    created_utc REAL,
    raw TEXT,
    status TEXT NOT NULL DEFAULT 'pending',
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(permalink)
)
"""

INTEL_SCORES_SQL = """
CREATE TABLE IF NOT EXISTS intel_scores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    post_id INTEGER NOT NULL,
    intent_score INTEGER NOT NULL,
    icp_fit TEXT,
    buying_signal_detected INTEGER,
    pain_point TEXT,
    budget_urgency TEXT,
    generated_pitch TEXT,
    intent_reasoning TEXT,
    synced_to_leads INTEGER DEFAULT 0,
    scored_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    FOREIGN KEY (post_id) REFERENCES intel_posts(id)
)
"""
# Base column additions to the Nexly leads table (migrated in place).
NEXLY_LEAD_MIGRATIONS = [
    ("icp_fit", "TEXT"),
    ("pain_point", "TEXT"),
    ("budget_urgency", "TEXT"),
    ("generated_pitch", "TEXT"),
    ("intent_reasoning", "TEXT"),
]


def ensure_schema(path: str | os.PathLike | None = None) -> None:
    """Create intel tables (and migrate nexly.db's leads table) if needed."""
    conn = connect(path)
    try:
        conn.executescript(INTEL_POSTS_SQL)
        conn.executescript(INTEL_SCORES_SQL)
        conn.commit()
    finally:
        conn.close()

    _migrate_nexly_leads()


def _migrate_nexly_leads() -> None:
    """Add intent columns to the Nexly ``leads`` table (idempotent)."""
    conn = connect(NEXLY_DB_PATH)
    try:
        cols = [r[1] for r in conn.execute("PRAGMA table_info(leads)").fetchall()]
        for name, typ in NEXLY_LEAD_MIGRATIONS:
            if name not in cols:
                conn.execute(f"ALTER TABLE leads ADD COLUMN {name} {typ}")
                log.info("Migrated nexly.db: added leads.%s", name)
        conn.commit()
    except sqlite3.OperationalError as exc:
        log.warning("Could not migrate nexly.db leads table: %s", exc)
    finally:
        conn.close()
# ------------------------------------------------------------------ intel_posts
def upsert_post(
    conn: sqlite3.Connection,
    *,
    permalink: str,
    title: str,
    body: str,
    subreddit: str = "",
    url: str = "",
    author: str = "",
    score: int | None = None,
    num_comments: int | None = None,
    created_utc: float | None = None,
    raw: str = "",
    source: str = "reddit_rss",
) -> int | None:
    """Insert a post if its permalink is new; otherwise ignore (return None)."""
    if not permalink:
        return None
    try:
        conn.execute(
            "INSERT OR IGNORE INTO intel_posts "
            "(source, platform, subreddit, title, body, url, permalink, author, "
            " score, num_comments, created_utc, raw) "
            "VALUES (?, 'reddit', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (source, subreddit, title, body, url, permalink, author,
             score, num_comments, created_utc, raw),
        )
        conn.commit()
    except sqlite3.Error as exc:
        log.error("upsert_post failed for %s: %s", permalink, exc)
        return None
    row = conn.execute(
        "SELECT id FROM intel_posts WHERE permalink = ?", (permalink,)
    ).fetchone()
    return row["id"] if row else None


def fetch_unscored(
    conn: sqlite3.Connection, limit: int = 10
) -> list[sqlite3.Row]:
    """Return posts that have not yet been scored (pending / score IS NULL)."""
    try:
        return conn.execute(
            "SELECT * FROM intel_posts "
            "WHERE (score IS NULL OR status = 'pending') "
            "ORDER BY id LIMIT ?",
            (limit,),
        ).fetchall()
    except sqlite3.Error as exc:
        log.error("fetch_unscored failed: %s", exc)
        return []


def mark_scored(
    conn: sqlite3.Connection,
    post_id: int,
    *,
    intent_score: int,
    icp_fit: str,
    buying_signal: bool,
    pain_point: str,
    budget_urgency: str,
    pitch: str,
    reasoning: str,
    synced: bool,
) -> None:
    """Persist the score on intel_posts + a row in intel_scores."""
    try:
        conn.execute(
            "UPDATE intel_posts SET score=?, status=? WHERE id=?",
            (intent_score, "scored", post_id),
        )
        conn.execute(
            "INSERT INTO intel_scores "
            "(post_id, intent_score, icp_fit, buying_signal_detected, pain_point, "
            " budget_urgency, generated_pitch, intent_reasoning, synced_to_leads) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (post_id, intent_score, icp_fit, int(buying_signal), pain_point,
             budget_urgency, pitch, reasoning, int(synced)),
        )
        conn.commit()
    except sqlite3.Error as exc:
        log.error("mark_scored failed for post %s: %s", post_id, exc)
        raise
# ------------------------------------------------------------------ nexly sync
def upsert_qualified_lead(
    conn: sqlite3.Connection,
    *,
    post: sqlite3.Row,
    intent_score: int,
    icp_fit: str,
    pain_point: str,
    budget_urgency: str,
    pitch: str,
    reasoning: str,
    niche: str = "",
    campaign_id: int | None = None,
) -> bool:
    """Copy a qualified post into the Nexly ``leads`` table (deduped).

    Returns True if inserted, False if it already existed (duplicate).
    """
    title = post["title"] or ""
    subreddit = post["subreddit"] or ""
    url = post["url"] or post["permalink"] or ""

    business_name = title[:200] if title else subreddit
    try:
        existing = conn.execute(
            "SELECT id FROM leads WHERE website = ?", (url,)
        ).fetchone()
        if existing is not None:
            return False

        conn.execute(
            "INSERT INTO leads "
            "(campaign_id, business_name, email, phone, website, linkedin_url, "
            " niche, city, lead_score, status, step, sender_email, icp_fit, "
            " pain_point, budget_urgency, generated_pitch, intent_reasoning) "
            "VALUES (?, ?, 'N/A', 'N/A', ?, 'N/A', ?, '', ?, 'Found', 0, '', "
            " ?, ?, ?, ?, ?)",
            (
                campaign_id,
                business_name,
                url,
                niche or subreddit,
                intent_score,
                icp_fit,
                pain_point or (post["body"] or "")[:500],
                budget_urgency,
                pitch,
                reasoning,
            ),
        )
        conn.commit()
        return True
    except sqlite3.Error as exc:
        log.error("upsert_qualified_lead failed for %s: %s", business_name, exc)
        return False