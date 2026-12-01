"""nexly-intel.pipeline.scorer

Async worker that scores pending posts with the CrewAI intent crew and syncs
qualified leads into the Nexly database.

Flow for ``process_unscored_posts(batch_size, min_score_threshold)``:
    1. Fetch unscored ``intel_posts`` rows (``score IS NULL`` / ``pending``).
    2. Score each post with ``IntentScoringCrew.run(...)`` (real LLM call,
       validated into ``IntentAnalysisResult``).
    3. Persist the score back to ``intel_posts`` + ``intel_scores``.
    4. If ``intent_score >= min_score_threshold``, copy/upsert the qualified
       lead into the Nexly ``leads`` table (setting ``lead_score``, ``niche``,
       ``generated_pitch``, etc).

Errors are logged and never raise out of the loop, so the background worker
keeps running across a bad batch.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from agents.intent_crew import IntentScoringCrew
from core import config as cfg
from pipeline import db as pdb
from schemas import IntentAnalysisResult

log = logging.getLogger("nexly_intel.scorer")


def _post_identity(post: Any) -> str:
    return (post["title"] if post["title"] else post.get("permalink", ""))[:80]


async def process_unscored_posts(
    batch_size: int = 10,
    min_score_threshold: int | None = None,
    intake_db_path: str | None = None,
    crew: IntentScoringCrew | None = None,
) -> dict[str, int]:
    """Score up to ``batch_size`` pending posts.

    Returns a summary dict::

        {
            "fetched": int,
            "scored": int,
            "failed": int,
            "qualified": int,   # met threshold and inserted into leads
            "skipped_low": int, # scored but below threshold
        }

    The function is async to fit a background event loop; the LLM call itself
    is the blocking part and is run inline per post (fine for batch sizes <= a
    few dozen).
    """
    crew = crew or IntentScoringCrew()
    threshold = (
        min_score_threshold
        if min_score_threshold is not None
        else crew.min_intent_threshold()
    )

    pdb.ensure_schema(intake_db_path)
    conn = pdb.connect(intake_db_path)
    summary = {"fetched": 0, "scored": 0, "failed": 0, "qualified": 0, "skipped_low": 0}
    try:
        posts = pdb.fetch_unscored(conn, limit=batch_size)
        summary["fetched"] = len(posts)
        for post in posts:
            if crew._llm is None:  # no LLM configured -> stop processing
                log.warning("LLM unavailable; halting scoring after %d posts", summary["scored"])
                break
            # CrewAI's kickoff is a (blocking) synchronous call; run it in a
            # worker thread so it never trips "invoked synchronously from a
            # running event loop" when used from async context.
            result = await asyncio.to_thread(
                crew.run,
                post_title=post["title"] or "",
                post_body=post["body"] or "",
                subreddit=post["subreddit"] or "",
                post_url=post["url"] or post["permalink"] or "",
            )
            if result is None:
                summary["failed"] += 1
                continue

            _persist(conn, post, result, threshold, summary)
    finally:
        conn.close()
    return summary


def _persist(
    conn,
    post,
    result: IntentAnalysisResult,
    threshold: int,
    summary: dict[str, int],
) -> None:
    """Write a scored result + optionally sync to leads."""
    qualified = result.intent_score >= threshold

    # Determine actual sync outcome before marking the score, so the
    # ``synced_to_leads`` flag always reflects reality (never guessed).
    synced = False
    if qualified:
        inserted = pdb.upsert_qualified_lead(
            conn,
            post=post,
            intent_score=result.intent_score,
            icp_fit=result.icp_fit.value,
            pain_point=result.primary_pain_point,
            budget_urgency=result.budget_or_urgency_hints,
            pitch=result.custom_outreach_pitch,
            reasoning=result.reasoning,
            niche=", ".join(cfg.load_icp_rules().get("target_niches", [])),
        )
        if inserted:
            synced = True
            summary["qualified"] += 1
            log.info("Qualified lead synced -> %s (score=%d)",
                     _post_identity(post), result.intent_score)
        else:
            log.info("Duplicate lead skipped (already in leads): %s",
                     _post_identity(post))

    # 1) Mark scored in intel tables with the true sync outcome.
    pdb.mark_scored(
        conn,
        post["id"],
        intent_score=result.intent_score,
        icp_fit=result.icp_fit.value,
        buying_signal=result.buying_signal_detected,
        pain_point=result.primary_pain_point,
        budget_urgency=result.budget_or_urgency_hints,
        pitch=result.custom_outreach_pitch,
        reasoning=result.reasoning,
        synced=synced,
    )
    summary["scored"] += 1

    if not qualified:
        summary["skipped_low"] += 1