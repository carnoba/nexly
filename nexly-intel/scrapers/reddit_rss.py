"""nexly-intel.scrapers.reddit_rss

Reddit RSS scraper: pulls fresh public posts from configured subreddits into
``intel_posts`` (the intake table read by the scorer).

Uses the public RSS endpoints (no auth needed):
    https://www.reddit.com/r/{subreddit}/new/.rss?limit={n}

Network/parse errors are caught and reported in the returned counters so the
pipeline never crashes on a single bad subreddit.
"""

from __future__ import annotations

import html as html_mod
import logging
import re
import time
from typing import Any

try:
    import feedparser
except Exception:  # pragma: no cover - optional dependency
    feedparser = None  # type: ignore[assignment]

from core import config as cfg
from pipeline import db as pdb

log = logging.getLogger("nexly_intel.reddit_rss")

RSS_BASE = "https://www.reddit.com/r/{subreddit}/new/.rss"

_TAG_RE = re.compile(r"<[^>]+>")


def _strip_html(text: str | None) -> str:
    """Strip HTML tags and collapse whitespace from an RSS summary."""
    if not text:
        return ""
    cleaned = _TAG_RE.sub("", text)
    return html_mod.unescape(cleaned).strip()


def _entry_to_post(entry: Any, subreddit: str) -> dict[str, Any]:
    """Normalize one feedparser entry into an ``intel_posts``-shaped dict."""
    permalink = getattr(entry, "id", None) or getattr(entry, "link", "") or ""
    url = getattr(entry, "link", None) or permalink

    author = ""
    author_detail = getattr(entry, "author_detail", None)
    if author_detail:
        author = author_detail.get("name", "") or author_detail.get("email", "")
    if not author:
        author = getattr(entry, "author", "") or ""

    created_utc = None
    published = getattr(entry, "published_parsed", None)
    if published:
        try:
            created_utc = time.mktime(published)
        except Exception:  # noqa: BLE001
            created_utc = None

    body = _strip_html(getattr(entry, "summary", None) or "")
    if not body:
        body = _strip_html(getattr(entry, "content", None) or "")

    return {
        "permalink": permalink,
        "title": getattr(entry, "title", "") or "",
        "body": body,
        "subreddit": subreddit,
        "url": url,
        "author": author,
        "created_utc": created_utc,
        "raw": getattr(entry, "raw", None) if hasattr(entry, "raw") else "",
    }


def fetch_subreddit(subreddit: str, limit: int = 10) -> list[dict[str, Any]]:
    """Fetch up to ``limit`` posts from one subreddit's RSS feed."""
    if feedparser is None:
        log.warning("feedparser not installed; skipping subreddit %r", subreddit)
        return []
    url = RSS_BASE.format(subreddit=subreddit) + f"?limit={int(limit)}"
    feed = feedparser.parse(url)
    return [_entry_to_post(e, subreddit) for e in (feed.entries or [])]


def scrape_to_db(
    subreddits: list[str] | None = None,
    limit_per_sub: int = 10,
    db_path: str | None = None,
) -> dict[str, int]:
    """Scrape posts for the given subreddits and upsert them into intel_posts.

    Returns a counters dict::

        {"fetched", "inserted", "existing", "errors", "subreddits"}
    """
    subreddits = subreddits or cfg.load_icp_rules().get("default_subreddits", [])
    pdb.ensure_schema(db_path)

    counts = {"fetched": 0, "inserted": 0, "existing": 0, "errors": 0,
             "subreddits": len(subreddits)}

    conn = pdb.connect(db_path)
    try:
        # Preload known permalinks to distinguish new vs existing inserts.
        known = {
            r["permalink"]
            for r in conn.execute("SELECT permalink FROM intel_posts").fetchall()
        }
        for sub in subreddits:
            try:
                posts = fetch_subreddit(sub, limit_per_sub)
            except Exception as exc:  # noqa: BLE001
                log.error("RSS fetch failed for %r: %s", sub, exc)
                counts["errors"] += 1
                continue

            for post in posts:
                counts["fetched"] += 1
                permalink = post["permalink"]
                if not permalink:
                    continue
                if permalink in known:
                    counts["existing"] += 1
                    continue
                ok = pdb.upsert_post(conn, **post, source="reddit_rss")
                if ok is not None:
                    counts["inserted"] += 1
                    known.add(permalink)
                else:
                    counts["existing"] += 1
    finally:
        conn.close()

    log.info("reddit_rss scraped %d posts -> inserted=%d new=%d existing=%d",
            counts["fetched"], counts["inserted"], counts["inserted"],
            counts["existing"])
    return counts