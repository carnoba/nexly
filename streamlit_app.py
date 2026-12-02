"""Nexly - Streamlit entrypoint.

Renders the Lead Intent and Outreach Generator workspace immediately, then
loads the full multi-tab application. Heavy backend/LLM imports are lazy.
"""

# SQLite compatibility patch must run before sqlite3 is imported anywhere.
try:
    __import__("pysqlite3")
    import sys
    sys.modules["sqlite3"] = sys.modules.pop("pysqlite3")
except ImportError:
    pass

import os
import sys

import streamlit as st

# First Streamlit call - required for Streamlit Cloud health/render.
st.set_page_config(page_title="Nexly - Lead Intent & Outreach", layout="wide")

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_backend_env():
    """Load provider settings from environment and st.secrets without crashing."""
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        val = os.getenv(key)
        if val:
            continue
        try:
            if key in st.secrets:
                os.environ[key] = str(st.secrets[key])
        except Exception:
            pass

    try:
        from dotenv import load_dotenv

        load_dotenv()
    except Exception:
        pass

    os.environ.setdefault("LLM_PROVIDER", "gemini")
    os.environ.setdefault("LLM_MODEL", "gemini/gemini-2.5-flash")


_load_backend_env()

if not os.getenv("NEXLY_DB_PATH"):
    os.environ["NEXLY_DB_PATH"] = (
        "/tmp/nexly.db" if sys.platform.startswith("linux") else os.path.join(ROOT, "nexly.db")
    )

# Render visible workspace immediately so cloud never shows a blank screen.
st.title("Nexly - Lead Intent & Outreach")
st.caption("Lead Intent and Outreach Generator workspace")

if not (os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")):
    st.warning("GEMINI_API_KEY not configured in environment or secrets.")


def _sample_leads():
    return [
        {
            "business_name": "Luna Creative Studio",
            "niche": "Creator studio",
            "signal": "Hiring editors and scaling short-form video for DTC brands.",
            "intent_score": 92,
        },
        {
            "business_name": "FounderFlow Podcast",
            "niche": "Podcast",
            "signal": "Weekly solo-founder interviews, actively looking for sponsors.",
            "intent_score": 88,
        },
        {
            "business_name": "Pixel and Pen",
            "niche": "Creative freelance",
            "signal": "Booking Q1 retainers for copywriting and brand design.",
            "intent_score": 76,
        },
        {
            "business_name": "Nova Merch Co",
            "niche": "Creator commerce",
            "signal": "Launching print-on-demand storefronts for YouTubers.",
            "intent_score": 84,
        },
        {
            "business_name": "SoloStack",
            "niche": "SaaS",
            "signal": "Indie SaaS for solo founders, growing waitlist this quarter.",
            "intent_score": 95,
        },
    ]


def _heuristic_pitch(lead):
    return (
        f"Hi {lead['business_name']}, I noticed {lead['signal'].lower()} "
        f"I help {lead['niche'].lower()} teams turn that momentum into qualified pipeline "
        "without adding headcount. Open to a short idea exchange?"
    )


def _heuristic_analysis(leads):
    out = []
    for lead in leads:
        item = dict(lead)
        item["status"] = "Ready" if item["intent_score"] >= 80 else "Review"
        item["pitch"] = _heuristic_pitch(item)
        out.append(item)
    return out


def _live_analysis(leads):
    """Lazy-load the agent stack only when analysis is requested."""
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY")):
        return None
    try:
        from nexly_crew import run_lead_crew

        results = run_lead_crew(
            [{"business_name": l["business_name"], "website_text": l["signal"]} for l in leads]
        )
        pitches = {r.get("business_name"): r.get("pitch", "") for r in results}
        out = []
        for lead in leads:
            item = dict(lead)
            item["pitch"] = pitches.get(item["business_name"]) or _heuristic_pitch(item)
            item["status"] = "Ready" if item["intent_score"] >= 80 else "Review"
            out.append(item)
        return out
    except Exception:
        return None


if "nexly_workspace_leads" not in st.session_state:
    st.session_state["nexly_workspace_leads"] = _heuristic_analysis(_sample_leads())

st.subheader("Lead Intent and Outreach Generator")
workspace_left, workspace_right = st.columns([1, 1])
with workspace_left:
    if st.button("Refresh Sample Leads", use_container_width=True):
        st.session_state["nexly_workspace_leads"] = _heuristic_analysis(_sample_leads())
        st.rerun()
with workspace_right:
    if st.button("Run Intent Analysis", type="primary", use_container_width=True):
        leads = st.session_state["nexly_workspace_leads"]
        with st.spinner("Analyzing leads..."):
            st.session_state["nexly_workspace_leads"] = _live_analysis(leads) or _heuristic_analysis(leads)
        st.rerun()

workspace_leads = st.session_state["nexly_workspace_leads"]
ws_cols = st.columns(4)
total = len(workspace_leads)
avg = int(sum(l["intent_score"] for l in workspace_leads) / total) if total else 0
high = sum(1 for l in workspace_leads if l["intent_score"] >= 80)
ready = sum(1 for l in workspace_leads if l.get("status") == "Ready")
ws_cols[0].metric("Leads", total)
ws_cols[1].metric("Avg Intent", f"{avg}/100" if total else "0/100")
ws_cols[2].metric("High Intent", high)
ws_cols[3].metric("Outreach Ready", ready)

st.dataframe(
    [
        {
            "Business": l["business_name"],
            "Niche": l["niche"],
            "Intent": l["intent_score"],
            "Status": l["status"],
            "Signal": l["signal"],
        }
        for l in workspace_leads
    ],
    use_container_width=True,
    hide_index=True,
)

selected = st.selectbox(
    "Outreach draft for",
    [l["business_name"] for l in workspace_leads],
)
selected_lead = next(l for l in workspace_leads if l["business_name"] == selected)
st.text_area("Outreach Generator", selected_lead["pitch"], height=140)

# Lightweight schema initialization.
try:
    import db_setup

    db_setup.setup_database(os.environ["NEXLY_DB_PATH"])
except Exception as exc:
    st.error(f"Database initialization failed: {exc}")

# Render full multi-tab application.
import nexly_ui  # noqa: F401