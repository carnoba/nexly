"""nexly-intel/run_pipeline.py — single end-to-end entry point.

Runs the full Nexly-Intel pipeline in one go:

    STEP 1  scrapers/reddit_rss.py   -> fetch fresh live Reddit posts into intel.db
    STEP 2  pipeline/scorer.py        -> score new posts with the Gemini LLM crew
    STEP 3  print unified summary     -> scraped + scored + qualified leads

Usage::

    python nexly-intel/run_pipeline.py
    python nexly-intel/run_pipeline.py --subreddit SaaS --subreddit startups --limit-per-sub 15
    python nexly-intel/run_pipeline.py --min-score 70 --no-score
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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    datefmt="%H:%M:%S",
)
log = logging.getLogger("run_pipeline")

try:
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

from core import config as cfg
from pipeline import db as pdb
from pipeline.scorer import process_unscored_posts
from scrapers import reddit_rss


def _pending_count(db_path: str | None) -> int:
    conn = pdb.connect(db_path)
    try:
        row = conn.execute(
            "SELECT COUNT(*) AS n FROM intel_posts "
            "WHERE (score IS NULL OR status='pending')"
        ).fetchone()
        return int(row["n"]) if row else 0
    finally:
        conn.close()
def _qualified_leads(db_path: str | None) -> list[dict]:
    """Pull recently synced qualified leads (scores joined with posts)."""
    conn = pdb.connect(db_path)
    try:
        rows = conn.execute(
            "SELECT p.subreddit, p.title, s.intent_score, s.icp_fit, "
            "       s.generated_pitch, s.pain_point, s.scored_at "
            "FROM intel_scores s "
            "JOIN intel_posts p ON p.id = s.post_id "
            "WHERE s.synced_to_leads = 1 "
            "ORDER BY s.scored_at DESC LIMIT 20"
        ).fetchall()
        return [dict(r) for r in rows]
    finally:
        conn.close()


async def _run_scorer(batch_size: int, min_score: int | None, db_path: str | None):
    return await process_unscored_posts(
        batch_size=batch_size,
        min_score_threshold=min_score,
        intake_db_path=db_path,
    )


def _print_summary(scrape: dict, score: dict, db_path: str | None) -> None:
    print("\n" + "=" * 68)
    print("  NEXLY-INTEL — PIPELINE SUMMARY")
    print("=" * 68)
    print(f"  Scraped   : fetched={scrape['fetched']}  new={scrape['inserted']}  "
          f"already_known={scrape['existing']}  errors={scrape['errors']}")
    print(f"  Scored    : attempted={score['fetched']}  ok={score['scored']}  "
          f"failed={score['failed']}")
    print(f"  Leads     : qualified={score['qualified']}  "
          f"below_threshold={score['skipped_low']}")
    print("-" * 68)

    leads = _qualified_leads(db_path)
    if leads:
        print(f"  {len(leads)} qualified lead(s) synced into the leads pipeline:\n")
        for lead in leads:
            print(f"    r/{lead['subreddit']:<14} score={lead['intent_score']:>3} "
                  f"({lead['icp_fit']})")
            print(f"      {lead['title']}")
            if lead.get("generated_pitch"):
                print(f"      PITCH: {lead['generated_pitch']}")
            print()
    else:
        print("  No qualified leads synced this run.\n")
    print("=" * 68)
def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Nexly-Intel end-to-end pipeline: scrape -> score -> sync."
    )
    parser.add_argument("--subreddit", action="append", default=None,
                        help="Subreddit to scrape (repeatable). Defaults to icp_rules.json")
    parser.add_argument("--limit-per-sub", type=int, default=10,
                        help="Max posts per subreddit per run")
    parser.add_argument("--min-score", type=int, default=None,
                        help="Qualification threshold (default from icp_rules.json)")
    parser.add_argument("--batch", type=int, default=None,
                        help="Scorer batch size (default = number of pending posts)")
    parser.add_argument("--db", default=None,
                        help="Path to intel.db (default from config/env)")
    parser.add_argument("--no-score", action="store_true",
                        help="Scrape only; skip the LLM scoring step")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    db_path = args.db or cfg.INTEL_DB_PATH

    # ----------------------------------------------------------------- STEP 1
    print("STEP 1 — Scraping Reddit RSS feeds ...")
    scrape = reddit_rss.scrape_to_db(
        subreddits=args.subreddit,
        limit_per_sub=args.limit_per_sub,
        db_path=db_path,
    )

    # ----------------------------------------------------------------- STEP 2
    score = {"fetched": 0, "scored": 0, "failed": 0, "qualified": 0,
             "skipped_low": 0}
    if args.no_score:
        log.info("--no-score: skipping LLM scoring.")
    else:
        print("STEP 2 — Scoring new posts with Gemini LLM crew ...")
        pending = _pending_count(db_path)
        if pending:
            batch = args.batch or pending
            try:
                score = asyncio.run(_run_scorer(batch, args.min_score, db_path))
            except KeyboardInterrupt:
                log.warning("Interrupted during scoring.")
                return 130
        else:
            log.info("No pending posts to score.")

    # ----------------------------------------------------------------- STEP 3
    _print_summary(scrape, score, db_path)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())