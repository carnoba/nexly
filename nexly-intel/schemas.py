"""nexly-intel.schemas

Pydantic schemas for structured agent output from the CrewAI intent crew.
Every scored post is evaluated dynamically by real LLM calls and validated
against ``IntentAnalysisResult`` before it touches the database.
"""

from __future__ import annotations

import enum
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ICPFit(str, enum.Enum):
    """How well a post matches the target ICP rules."""

    HIGH = "High"
    MEDIUM = "Medium"
    LOW = "Low"
    NONE = "None"


# Score constrained to 0-100. ``int`` avoids accidental bool/float coercion.
Score = Annotated[int, Field(ge=0, le=100)]


class IntentAnalysisResult(BaseModel):
    """Structured output produced by the CrewAI intent crew for one post.

    Attributes:
        intent_score:
            ``int`` from 0 to 100 reflecting how close this post is to a
            qualified B2B lead.
        icp_fit:
            One of "High", "Medium", "Low", "None" matching the TCP rules.
        buying_signal_detected:
            Whether the post contains an explicit buying/solution-seeking
            signal (e.g. "looking for a tool", "need a way to…").
        primary_pain_point:
            The exact issue the author is complaining about or seeking help
            for, stated in their own terms.
        budget_or_urgency_hints:
            Summary of any budget / timeline hints, e.g. "looking for paid
            tool", "urgent", or "unknown".
        custom_outreach_pitch:
            A personalized two-sentence value proposition tailored strictly to
            this post's text.
        reasoning:
            Brief explanation of why this score was assigned.
    """

    model_config = ConfigDict(use_enum_values=False, extra="forbid")

    intent_score: Score = Field(
        ...,
        description="Buying intent score, integer from 0 to 100.",
    )
    icp_fit: ICPFit = Field(
        ...,
        description='ICP fit: "High", "Medium", "Low", or "None".',
    )
    buying_signal_detected: bool = Field(
        ...,
        description="True if the post shows an explicit buying / solution-seeking signal.",
    )
    primary_pain_point: str = Field(
        ...,
        description="The exact issue the author is complaining about or seeking help with.",
    )
    budget_or_urgency_hints: str = Field(
        ...,
        description='Budget / urgency hints, e.g. "looking for paid tool", "urgent", or "unknown".',
    )
    custom_outreach_pitch: str = Field(
        ...,
        description="A personalized two-sentence value proposition tailored to the post text.",
    )
    reasoning: str = Field(
        ...,
        description="Brief explanation of why this score was assigned.",
    )

    @field_validator("intent_score")
    @classmethod
    def _coerce_score(cls, value: int) -> int:
        """Normalize any numeric to an int within 0..100 (guards LLM output)."""
        if value is None:
            raise ValueError("intent_score is required (0-100 integer).")
        try:
            value = int(value)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"intent_score must be an integer, got {value!r}") from exc
        if value < 0 or value > 100:
            raise ValueError(f"intent_score must be between 0 and 100, got {value}")
        return value

    @field_validator("icp_fit", mode="before")
    @classmethod
    def _normalize_icp(cls, value: object) -> object:
        """Accept case/whitespace variations of the ICP enum labels."""
        if isinstance(value, str):
            value = value.strip().title()
        return value

    @field_validator("primary_pain_point", "custom_outreach_pitch", "reasoning")
    @classmethod
    def _trim_blank(cls, value: str) -> str:
        value = re.sub(r"\s+", " ", value or "").strip()
        return value

    def to_lead_dict(self) -> dict[str, object]:
        """Flatten to a DB-write-friendly mapping (DB column names)."""
        return {
            "lead_score": self.intent_score,
            "icp_fit": self.icp_fit.value,
            "buying_signal_detected": int(self.buying_signal_detected),
            "pain_point": self.primary_pain_point,
            "budget_urgency": self.budget_or_urgency_hints,
            "generated_pitch": self.custom_outreach_pitch,
            "intent_reasoning": self.reasoning,
        }


class IntentScoringBatch(BaseModel):
    """Container returned by the worker for one post + one crew run."""

    model_config = ConfigDict(extra="allow")

    post_id: int
    subreddit: str | None = None
    url: str | None = None
    result: IntentAnalysisResult