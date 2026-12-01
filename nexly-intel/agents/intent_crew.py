"""nexly-intel.agents.intent_crew

CrewAI orchestration for intent scoring + pitch generation.

Pipeline
--------
1. ``intent_analyst`` reads a raw post and produces a structured
   ``IntentAnalysis`` (score, ICP fit, buying signal, pain point, budget,
   reasoning) via ``output_pydantic``.
2. ``outreach_strategist`` consumes that analysis and writes a two-sentence
   personalized pitch.
3. ``IntentScoringCrew.run()`` combines both into a validated
   ``IntentAnalysisResult`` (the public deliverable defined in schemas.py).

A single sequential Crew executes both tasks; no mocked/hardcoded scores are
produced — every post is evaluated by a real LLM call.
"""

from __future__ import annotations

import logging
from typing import Any

from pydantic import BaseModel, Field

from core import config as cfg
from core.llm_factory import build_llm
from schemas import ICPFit, IntentAnalysisResult

log = logging.getLogger("nexly_intel.intent_crew")


class IntentAnalysis(BaseModel):
    """Intermediate structured output of the intent-analyst task (task 1)."""

    intent_score: int = Field(ge=0, le=100)
    icp_fit: ICPFit
    buying_signal_detected: bool
    primary_pain_point: str
    budget_or_urgency_hints: str
    reasoning: str
class IntentScoringCrew:
    """Wraps the CrewAI agent/task definitions and kicks off scoring."""

    def __init__(
        self,
        rules: dict[str, Any] | None = None,
        llm=None,
        temperature: float | None = None,
        verbose: bool = False,
    ) -> None:
        self.rules = rules or cfg.load_icp_rules()
        self.agent_cfg = cfg.load_agents_config()
        self.task_cfg = cfg.load_tasks_config()
        self.temperature = temperature
        self.verbose = verbose
        # ``llm`` may be injected for tests; otherwise built from env.
        self._llm = llm if llm is not None else build_llm(temperature=temperature)

    # ----------------------------------------------------------- build helpers
    def _agent_spec(self, name: str) -> dict[str, str]:
        spec = (self.agent_cfg or {}).get(name, {}) or {}
        return {
            "role": spec.get("role", name.replace("_", " ").title()),
            "goal": spec.get("goal", ""),
            "backstory": spec.get("backstory", ""),
        }

    def _task_spec(self, key: str) -> dict[str, str]:
        spec = (self.task_cfg or {}).get(key, {}) or {}
        return {
            "description": spec.get("description", ""),
            "expected_output": spec.get("expected_output", ""),
        }

    def build_crew(self):
        """Instantiate the CrewAI ``Agent``/``Task``/``Crew`` objects."""
        from crewai import Agent, Crew, Process, Task  # noqa: PLC0415 (lazy)

        analyst_spec = self._agent_spec("intent_analyst")
        strategist_spec = self._agent_spec("outreach_strategist")

        analyst = Agent(
            role=analyst_spec["role"],
            goal=analyst_spec["goal"],
            backstory=analyst_spec["backstory"],
            llm=self._llm,
            verbose=self.verbose,
            allow_delegation=False,
        )
        strategist = Agent(
            role=strategist_spec["role"],
            goal=strategist_spec["goal"],
            backstory=strategist_spec["backstory"],
            llm=self._llm,
            verbose=self.verbose,
            allow_delegation=False,
        )

        analysis_task = Task(
            description=self._task_spec("analyze_buying_intent_task")["description"],
            expected_output=self._task_spec("analyze_buying_intent_task")["expected_output"],
            agent=analyst,
            output_pydantic=IntentAnalysis,
        )
        pitch_task = Task(
            description=self._task_spec("generate_outreach_pitch_task")["description"],
            expected_output=self._task_spec("generate_outreach_pitch_task")["expected_output"],
            agent=strategist,
            context=[analysis_task],  # strategist sees the analyst's output
        )

        crew = Crew(
            agents=[analyst, strategist],
            tasks=[analysis_task, pitch_task],
            process=Process.sequential,
            verbose=self.verbose,
        )
        return crew, analysis_task, pitch_task
# ------------------------------------------------------------- run
    def run(
        self,
        post_title: str,
        post_body: str,
        subreddit: str = "",
        post_url: str = "",
    ) -> IntentAnalysisResult | None:
        """Score one real post with a real LLM call.

        Returns a validated ``IntentAnalysisResult``, or ``None`` on failure
        (already logged). Raises nothing so a background loop won't die.
        """
        if self._llm is None:
            log.warning("No usable LLM; skipping scoring for post=%r", post_title)
            return None

        inputs = {
            "post_title": (post_title or "").strip(),
            "post_body": (post_body or "").strip()[:8000],
            "subreddit": (subreddit or ""),
            "post_url": (post_url or ""),
            **cfg.icp_params(self.rules),
        }

        try:
            crew, analysis_task, pitch_task = self.build_crew()
            crew.kickoff(inputs=inputs)
        except Exception as exc:  # provider errors (auth/rate-limit/timeout)
            log.error("Crew kickoff failed for post=%r: %s", post_title, exc)
            return None

        # The analyst echoes its structured output back through task context
        # as a JSON string. Parse leniently so real LLM output still validates.
        analysis = self._extract_analysis(pitch_task, analysis_task)
        pitch_text = self._extract_pitch(pitch_task, analysis)
        if analysis is None:
            log.warning("No structured analysis captured for post=%r", post_title)
            return None

        return IntentAnalysisResult(
            intent_score=int(analysis.intent_score),
            icp_fit=analysis.icp_fit,
            buying_signal_detected=bool(analysis.buying_signal_detected),
            primary_pain_point=analysis.primary_pain_point,
            budget_or_urgency_hints=analysis.budget_or_urgency_hints,
            custom_outreach_pitch=pitch_text,
            reasoning=analysis.reasoning,
        )
# ------------------------------------------------------------- extract
    @staticmethod
    def _extract_analysis(pitch_task, analysis_task):
        """Best-effort parse of the analyst's structured output."""
        import json  # noqa: PLC0415 (lazy)

        # 1) Real pydantic object attached to the analysis task output.
        ana_out = getattr(analysis_task, "output", None)
        if ana_out is not None:
            pyd = getattr(ana_out, "pydantic", None)
            if isinstance(pyd, IntentAnalysis):
                return pyd

        # 2) analysis echoed into the pitch task context.
        ctx = getattr(pitch_task, "context", None) or []
        raw = None
        if ctx:
            src = ctx[0]
            raw = getattr(getattr(src, "output", None), "raw", None)
        if not raw:
            raw = getattr(ana_out, "raw", None) or ""

        try:
            data = json.loads(raw)
        except Exception:  # noqa: BLE001
            return None
        if not isinstance(data, dict):
            return None
        try:
            return IntentAnalysis.model_validate(data)
        except Exception as exc:  # noqa: BLE001
            log.warning("Failed to parse analyst output into IntentAnalysis: %s", exc)
            return None

    @staticmethod
    def _extract_pitch(pitch_task, analysis) -> str:
        """Pull the pitch string from the pitch task output or the analysis."""
        import json  # noqa: PLC0415 (lazy)

        pit_out = getattr(pitch_task, "output", None)
        if pit_out is not None:
            pyd = getattr(pit_out, "pydantic", None)
            raw = getattr(pit_out, "raw", "") or ""
            if isinstance(pyd, dict) and pyd.get("custom_outreach_pitch"):
                return str(pyd["custom_outreach_pitch"])
            for candidate in (raw, getattr(pit_out, "raw", "") or ""):
                try:
                    parsed = json.loads(candidate)
                    if isinstance(parsed, dict) and parsed.get("custom_outreach_pitch"):
                        return str(parsed["custom_outreach_pitch"])
                except Exception:  # noqa: BLE001
                    continue
            if raw.strip():
                return raw.strip()
        # Fall back to whatever the analyst supplied (keeps output non-empty).
        return getattr(analysis, "custom_outreach_pitch", "") if analysis else ""

    def min_intent_threshold(self) -> int:
        """The ICP-configured minimum score to auto-promote a lead."""
        return int(self.rules.get("min_intent_threshold", 65))