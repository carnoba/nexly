"""nexly-intel/run_scorer.py

End-to-end CLI to test the scoring pipeline on real scraped posts.

Usage::

    python run_scorer.py --limit 5 --min-score 60 [--dry-run]
    python run_scorer.py --status            # show existing intel posts/scores

It injects a few sample ``intel_posts`` (marked ``permalink`` unique) when no
unscored rows exist, then runs ``process_unscored_posts``. With a real
``GEMINI_API_KEY``/``OPENAI_API_KEY`` + ``LLM_PROVIDER`` configured this
scores them via real LLM calls. Use ``--dry-run`` to see the configuration and
candidate rows without spending tokens.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import sys
from pathlib import Path

# Make the package importable when run as a plain script (not installed).
sys.path.insert(0, str(Path(__file__).resolve().parent))

# Defensive opt-outs so CrewAI doesn't spam telemetry in headless runs.
os.environ.setdefault("CREWAI_TELEMETRY_OPT_OUT", "true")
os.environ.setdefault("CREWAI_TRACING_ENABLED", "false")

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
log = logging.getLogger("run_scorer")

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from core import config as cfg
from core.llm_factory import describe_config
from pipeline import db as pdb
from pipeline.scorer import process_unscored_posts

# A couple of realistic sample posts used only to seed an empty DB for a smoke
# test. They are genuine Reddit-style B2B lead-intent signals.
SAMPLE_POSTS = [
    {
        "permalink": "https://reddit.com/r/SaaS/comments/sample1",
        "title": "Looking for a tool to automate lead enrichment at scale",
        "body": (
            "We manually enrich 500 leads/day and it's killing us. Anyone know an "
            "affordable SaaS that pulls contact data from a CSV + website and files it "
            "into our CRM? Budget is around $300/mo. Need something this quarter."
        ),
        "subreddit": "SaaS",
        "url": "https://reddit.com/r/SaaS/comments/sample1",
        "score": 42,
        "num_comments": 8,
    },
    {
        "permalink": "https://reddit.com/r/webdev/comments/sample2",
        "title": "Does anyone know a good web scraping service?",
        "body": (
            "I'm building a small side project and need to scrape some public pricing "
            "pages daily. Is there a cheap hosted scraper or do I have to build it? "
            "Not urgent, mostly curious."
        ),
        "subreddit": "webdev",
        "url": "https://reddit.com/r/webdev/comments/sample2",
        "score": 12,
        "num_comments": 3,
    },
]


def _seed_if_empty(conn, dry_run: bool) -> int:
    """Insert sample posts if intel_posts is empty. Returns count."""
    count = conn.execute("SELECT COUNT(*) AS n FROM intel_posts").fetchone()["n"]
    if count > 0:
        return 0
    if dry_run:
        log.info("intel_posts is empty; dry-run, not seeding.")
        return 0
    added = 0
    conn = pdb.connect()
    for p in SAMPLE_POSTS:
        if pdb.upsert_post(conn, **p):
            added += 1
    log.info("Seeded %d sample posts into intel_posts.", added)
    return added


def _print_quick_status() -> None:
    conn = pdb.connect()
    try:
        rows = conn.execute(
            "SELECT id, subreddit, substr(title,1,60) AS t, score, status "
            "FROM intel_posts ORDER BY id"
        ).fetchall()
        print(f"{'id':>3} {'subreddit':<12} {'status':<9} {'score':>5}  title")
        for r in rows:
            print(f"{r['id']:>3} {str(r['subreddit']):<12} {str(r['status']):<9} "
                  f"{str(r['score']):>5}  {r['t']}")
        if not rows:
            print("(no intel_posts yet)")
    finally:
        conn.close()


async def _amain(args: argparse.Namespace) -> None:
    if args.status:
        pdb.ensure_schema()
        _print_quick_status()
        return

    pdb.ensure_schema()
    conn = pdb.connect()
    try:
        _seed_if_empty(conn, dry_run=args.dry_run)
    finally:
        conn.close()

    print(_repr_cfg(args))

    if args.dry_run:
        log.info("Dry-run complete. Set LLM_PROVIDER/GEMINI_API_KEY and drop --dry-run.")
        return

    summary = await process_unscored_posts(
        batch_size=max(1, args.limit),
        min_score_threshold=args.min_score,
    )
    print("\n=== SUMMARY ===")
    for key, val in summary.items():
        print(f"  {key:<12} {val}")


def _repr_cfg(args: argparse.Namespace) -> str:
    import json

    info = describe_config()
    threshold = args.min_score if args.min_score is not None else 65
    return json.dumps(
        {
            "llm": info,
            "limit": args.limit,
            "min_score_threshold": threshold,
            "intel_db": cfg.INTEL_DB_PATH,
            "nexly_db": cfg.NEXLY_DB_PATH,
        },
        indent=2,
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--limit", type=int, default=5, help="Max posts to score")
    parser.add_argument("--min-score", type=int, default=None,
                        help="Qualification threshold (default from icp_rules.json)")
    parser.add_argument("--dry-run", action="store_true",
                        help="Show config/candidates without calling the LLM")
    parser.add_argument("--status", action="store_true",
                        help="Print current intel_posts rows and exit")
    args = parser.parse_args()

    try:
        asyncio.run(_amain(args))
    except KeyboardInterrupt:
        log.warning("Interrupted.")
        return 130
    except Exception as exc:  # surface unexpected errors cleanly
        log.exception("run_scorer failed: %s", exc)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())