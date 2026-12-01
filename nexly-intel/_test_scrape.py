"""Quick live test: scrape real Reddit RSS into a temp DB."""
import os, sys, logging
logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from scrapers import reddit_rss

counts = reddit_rss.scrape_to_db(
    subreddits=["SaaS", "startups"],
    limit_per_sub=5,
    db_path=os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t.db"),
)
print("COUNTS", counts)

import sqlite3
conn = sqlite3.connect(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t.db"))
conn.row_factory = sqlite3.Row
rows = conn.execute("SELECT id, subreddit, title, permalink, status FROM intel_posts").fetchall()
print("PENDING_POSTS", len(rows))
for r in rows:
    print(" -", r["id"], r["subreddit"], "|", (r["title"] or "")[:60], "|", r["status"])
conn.close()
os.remove(os.path.join(os.path.dirname(os.path.abspath(__file__)), "_t.db"))