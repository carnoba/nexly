# nexly-intel — AI Lead & Intent Scoring Engine

Scrapes social posts (Reddit RSS first), scores each one for **B2B buying
intent** with a **CrewAI** agent crew, and syncs qualified leads into Nexly's
`leads` table. **No mocked/hardcoded data** — every score is produced by a real
LLM call and validated against a Pydantic schema.

## Structure

```
nexly-intel/
  schemas.py               # Pydantic output model (IntentAnalysisResult)
  run_scorer.py            # CLI entry point
  core/
    config.py              # YAML/JSON + path loaders
    llm_factory.py         # Gemini/OpenAI pluggable LLM factory
  agents/
    intent_crew.py         # IntentScoringCrew (2 agents, sequential)
  config/
    agents.yaml            # agent roles/goals/backstories
    tasks.yaml             # task descriptions (prompts)
    icp_rules.json         # target niches, negative keywords, threshold
  pipeline/
    db.py                  # SQLite (intel_posts / intel_scores) + nexly sync
    scorer.py              # async worker process_unscored_posts(...)
```

## Setup

```bash
pip install -r nexly-intel/requirements.txt
cp nexly-intel/.env.example nexly-intel/.env   # or repo root .env
# set LLM_PROVIDER (gemini|openai) and the matching API key
```

CrewAI 1.15.20 and its dependencies are installed separately for speed — see
the repo root `requirements.txt` (which now includes `crewai==1.15.20`,
`feedparser`, `PyYAML`).

## CLI

```bash
# Show current intel posts
python nexly-intel/run_scorer.py --status

# Dry-run: print config + candidates without calling the LLM
python nexly-intel/run_scorer.py --dry-run

# Score up to 5 posts, auto-qualify leads scoring >= 60 into nexly.db
python nexly-intel/run_scorer.py --limit 5 --min-score 60
```

When no posts exist yet, the CLI seeds a couple of realistic sample posts so a
smoke test works end-to-end. Set a real `GEMINI_API_KEY` / `OPENAI_API_KEY` and
drop `--dry-run` to score them with live LLM calls.

## As a library

```python
import asyncio
from pipeline.scorer import process_unscored_posts

summary = asyncio.run(process_unscored_posts(batch_size=10, min_score_threshold=65))
print(summary)  # {fetched, scored, failed, qualified, skipped_low}
```

`process_unscored_posts`:
1. Fetches pending `intel_posts` rows (`score IS NULL` / `status = 'pending'`).
2. Scores each through `IntentScoringCrew.run(...)` — a real CrewAI sequential
   crew of `intent_analyst` → `outreach_strategist`.
3. Writes `intent_score`/`icp_fit`/`pain_point`/`generated_pitch` into
   `intel_posts` + `intel_scores`.
4. If `intent_score >= threshold`, upserts the lead into `nexly.db`'s `leads`
   table (`lead_score`, `niche`, `generated_pitch`, `icp_fit`, ...).

## Customization (no code changes)

Edit files under `config/`:
- **agents.yaml** — change agent roles/goals/backstories.
- **tasks.yaml** — change the intent-scoring and pitch prompts.
- **icp_rules.json** — set target niches, negative keywords, and the
  `min_intent_threshold`.

Environment variables are documented in `.env.example` (`LLM_PROVIDER`,
`LLM_MODEL`, `GEMINI_API_KEY`, `OPENAI_API_KEY`, `INTEL_DB_PATH`,
`NEXLY_DB_PATH`).