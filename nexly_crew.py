"""nexly_crew.py
CrewAI integration layer for Nexly multi-agent orchestration.

Maps environment variables to the CrewAI `LLM` class and exposes
`run_lead_crew()` which runs a small agent crew (Researcher -> Copywriter)
over a list of leads. Degrades gracefully if CrewAI is not installed yet, so
the rest of the Nexly app is never broken by this integration.

Env vars used:
    LLM_PROVIDER   -> "gemini" (default) or "openai"
    GEMINI_API_KEY -> API key for Gemini models
    OPENAI_API_KEY -> API key for OpenAI models
    LLM_MODEL      -> explicit model name (overrides defaults)
"""

import os
import yaml

from nexly_utils import log_activity

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
CONFIG_PATH = os.path.join(BASE_DIR, "nexly_crew_config.yaml")

DEFAULT_MODELS = {
    "gemini": "gemini/gemini-1.5-flash",
    "openai": "gpt-4o-mini",
}


def load_config(path=CONFIG_PATH):
    """Load the crew configuration YAML. Returns {} if missing/invalid."""
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return yaml.safe_load(fh) or {}
    except FileNotFoundError:
        log_activity("Crew", "Config", f"Missing config: {path}", "Warning")
        return {}
    except Exception as exc:
        log_activity("Crew", "ConfigError", str(exc), "Error")
        return {}


def build_llm():
    """Create a CrewAI LLM from env vars. Returns None if unavailable."""
    try:
        from crewai import LLM
    except ImportError as exc:
        log_activity("Crew", "Unavailable",
                     f"crewai not installed: {exc}", "Warning")
        return None

    provider = (os.getenv("LLM_PROVIDER") or "gemini").strip().lower()
    explicit_model = (os.getenv("LLM_MODEL") or "").strip()

    if provider == "openai":
        api_key = os.getenv("OPENAI_API_KEY")
        model = explicit_model or DEFAULT_MODELS["openai"]
    elif provider == "gemini":
        api_key = os.getenv("GEMINI_API_KEY")
        model = explicit_model or DEFAULT_MODELS["gemini"]
        if api_key:
            os.environ["GEMINI_API_KEY"] = api_key
    else:
        log_activity("Crew", "Provider", f"Unknown provider {provider!r}",
                     "Error")
        return None

    if not api_key:
        log_activity("Crew", "NoKey",
                     f"No API key found for provider {provider!r}", "Warning")
        return None

    return LLM(model=model, api_key=api_key)


def _fallback(leads, reason):
    """Static pitch fallback when CrewAI is not usable."""
    log_activity("Crew", "Fallback", reason, "Warning")
    out = []
    for lead in leads or []:
        lead = dict(lead)
        lead.setdefault(
            "pitch",
            f"I noticed {lead.get('business_name', 'your business')} online "
            "and was impressed by your services.")
        out.append(lead)
    return out

def run_lead_crew(leads, context=None):
    """Run the Researcher -> Copywriter crew over a list of lead dicts.

    Each lead dict should contain at least `business_name` and optionally
    `website_text`. Returns a list of dicts with an added `pitch` key
    (and `error` key on failure). Falls back to a static pitch when CrewAI
    is unavailable so callers always get usable output.
    """
    llm = build_llm()
    if llm is None:
        return _fallback(leads, reason="crewai/LLM unavailable")

    try:
        from crewai import Agent, Task, Crew, Process
    except ImportError as exc:
        log_activity("Crew", "Unavailable", str(exc), "Warning")
        return _fallback(leads, reason=str(exc))

    cfg = load_config()
    agent_cfg = cfg.get("agents", {})
    task_cfg = cfg.get("tasks", {})

    researcher = Agent(
        role=agent_cfg.get("researcher", {}).get("role", "Lead Researcher"),
        goal=agent_cfg.get("researcher", {}).get(
            "goal", "Understand the lead's business."),
        backstory=agent_cfg.get("researcher", {}).get(
            "backstory", "A veteran B2B analyst."),
        llm=llm,
        verbose=False,
        allow_delegation=False,
    )

    copywriter = Agent(
        role=agent_cfg.get("copywriter", {}).get("role", "Outreach Copywriter"),
        goal=agent_cfg.get("copywriter", {}).get(
            "goal", "Write a compelling cold email opener."),
        backstory=agent_cfg.get("copywriter", {}).get(
            "backstory", "A high-conversion email copywriter."),
        llm=llm,
        verbose=False,
        allow_delegation=False,
    )

    crew = Crew(
        agents=[researcher, copywriter],
        tasks=[
            Task(
                description=task_cfg.get("research", {}).get(
                    "description",
                    "Analyze the business {business_name} using the site "
                    "text: {website_text}"),
                expected_output=task_cfg.get("research", {}).get(
                    "expected_output",
                    "A 2-3 sentence summary of what the business does."),
                agent=researcher,
            ),
            Task(
                description=task_cfg.get("pitch", {}).get(
                    "description",
                    "Write one personalized cold-email opening line (under "
                    "20 words) for {business_name} based on the research."),
                expected_output=task_cfg.get("pitch", {}).get(
                    "expected_output", "Just the opening sentence, nothing else."),
                agent=copywriter,
                output_file=task_cfg.get("pitch", {}).get("output_file"),
            ),
        ],
        process=Process.sequential,
        verbose=False,
    )

    results = []
    for lead in leads or []:
        name = lead.get("business_name", "Unknown Business")
        site_text = (lead.get("website_text") or "")[:2000]
        try:
            output = crew.kickoff(inputs={
                "business_name": name,
                "website_text": site_text,
            })
            lead = dict(lead)
            lead["pitch"] = getattr(output, "raw", str(output)).strip()
            results.append(lead)
            log_activity("Crew", "Pitched", name, "Success")
        except Exception as exc:
            lead = dict(lead)
            lead["pitch"] = (f"I noticed {name} online and was impressed "
                             "by your services.")
            lead["error"] = str(exc)
            results.append(lead)
            log_activity("Crew", "PitchError", f"{name}: {exc}", "Warning")
    return results


if __name__ == "__main__":
    demo = [{"business_name": "Acme Coffee",
             "website_text": "Acme Coffee roasts single-origin beans in Austin."}]
    print(run_lead_crew(demo))
