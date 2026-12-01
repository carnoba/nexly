"""Nexly Intel - Streamlit Community Cloud entrypoint.

UI-first design: only lightweight modules are imported at startup so the
first WebSocket frame paints reliably on small cloud containers. All heavy
agent/LLM imports happen lazily inside the analysis action.
"""

# SQLite compatibility patch must run before the sqlite3 import.
try:
    __import__("pysqlite3")
    import sys as _sys
    _sys.modules["sqlite3"] = _sys.modules.pop("pysqlite3")
except ImportError:
    pass

import csv
import io
import os
import sys
from datetime import datetime

try:
    from dotenv import load_dotenv
except ImportError:
    def load_dotenv(*_args, **_kwargs):
        return False

import streamlit as st

st.set_page_config(
    page_title="Nexly Intel",
    layout="wide",
    initial_sidebar_state="expanded",
)


# ---------------------------------------------------------------------------
# Backend environment (never rendered in the UI)
# ---------------------------------------------------------------------------
def _load_backend_env():
    """Load provider settings silently from st.secrets, then .env."""
    try:
        for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
            try:
                if key in st.secrets:
                    os.environ[key] = str(st.secrets[key])
            except Exception:
                pass
    except Exception:
        pass

    try:
        load_dotenv()
    except Exception:
        pass

    os.environ.setdefault("LLM_PROVIDER", "gemini")
    os.environ.setdefault("LLM_MODEL", "gemini/gemini-2.5-flash")


def _has_backend_key():
    _load_backend_env()
    return bool(os.getenv("GEMINI_API_KEY") or os.getenv("OPENAI_API_KEY"))


# ---------------------------------------------------------------------------
# Deterministic fallback engine
# ---------------------------------------------------------------------------
def _sample_leads():
    now = datetime.now().strftime("%Y-%m-%d %H:%M")
    return [
        {
            "business_name": "Luna Creative Studio",
            "email": "hello@lunacreative.co",
            "website": "https://lunacreative.co",
            "niche": "Creator studio",
            "signal": "Hiring editors and scaling short-form video for DTC brands.",
            "intent_score": 92,
            "status": "Ready",
            "added": now,
        },
        {
            "business_name": "FounderFlow Podcast",
            "email": "team@founderflow.io",
            "website": "https://founderflow.io",
            "niche": "Podcast",
            "signal": "Weekly solo-founder interviews, actively looking for sponsors.",
            "intent_score": 88,
            "status": "Ready",
            "added": now,
        },
        {
            "business_name": "Pixel and Pen",
            "email": "contact@pixelandpen.com",
            "website": "https://pixelandpen.com",
            "niche": "Creative freelance",
            "signal": "Booking Q1 retainers for copywriting and brand design.",
            "intent_score": 76,
            "status": "Review",
            "added": now,
        },
        {
            "business_name": "Nova Merch Co",
            "email": "hi@novamerch.com",
            "website": "https://novamerch.com",
            "niche": "Creator commerce",
            "signal": "Launching print-on-demand storefronts for YouTubers.",
            "intent_score": 84,
            "status": "Ready",
            "added": now,
        },
        {
            "business_name": "SoloStack",
            "email": "founder@solostack.app",
            "website": "https://solostack.app",
            "niche": "SaaS",
            "signal": "Indie SaaS for solo founders, growing waitlist this quarter.",
            "intent_score": 95,
            "status": "Ready",
            "added": now,
        },
    ]


def _heuristic_pitch(lead):
    return (
        f"Hi {lead['business_name']}, I noticed {lead['signal'].lower()} "
        f"I help {lead['niche'].lower()} teams turn that momentum into qualified "
        "pipeline without adding headcount. Open to a short idea exchange?"
    )


def _heuristic_analysis(leads):
    out = []
    for lead in leads:
        item = dict(lead)
        item["intent_score"] = int(item.get("intent_score", 70))
        item["status"] = "Ready" if item["intent_score"] >= 80 else "Review"
        item["pitch"] = _heuristic_pitch(item)
        out.append(item)
    return out


def _live_analysis(leads):
    """Lazy-load heavy agent stack only when an analysis is requested."""
    if not _has_backend_key():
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
            out.append(item)
        return out
    except Exception:
        return None


def _analyze(leads):
    result = _live_analysis(leads)
    if result is None:
        result = _heuristic_analysis(leads)
    st.session_state["leads"] = result
    st.session_state["last_analysis"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")


def _to_csv(leads):
    buffer = io.StringIO()
    writer = csv.DictWriter(buffer, fieldnames=list(leads[0].keys()))
    writer.writeheader()
    writer.writerows(leads)
    return buffer.getvalue().encode("utf-8")


# ---------------------------------------------------------------------------
# UI paints immediately
# ---------------------------------------------------------------------------
st.title("Nexly Intel")
st.caption("AI lead intelligence for creators, solo founders, and digital builders.")

with st.sidebar:
    st.header("Workspace")
    st.caption("Demo mode runs fully offline with deterministic scoring.")
    if st.button("Load Sample Creator Campaign", use_container_width=True):
        st.session_state["leads"] = _heuristic_analysis(_sample_leads())
        st.session_state["last_analysis"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        st.rerun()
    if st.button("Run Intent Analysis", type="primary", use_container_width=True):
        leads = st.session_state.get("leads") or _sample_leads()
        with st.spinner("Analyzing leads..."):
            _analyze(leads)
        st.rerun()
    st.divider()
    st.caption("AI backend: configured" if _has_backend_key() else "AI backend: heuristic mode")

leads = st.session_state.get("leads", [])

metric_cols = st.columns(4)
total = len(leads)
avg = int(sum(l.get("intent_score", 0) for l in leads) / total) if total else 0
high = sum(1 for l in leads if l.get("intent_score", 0) >= 80)
ready = sum(1 for l in leads if l.get("status") == "Ready")
metric_cols[0].metric("Leads", total)
metric_cols[1].metric("Avg Intent", f"{avg}/100" if total else "0/100")
metric_cols[2].metric("High Intent", high)
metric_cols[3].metric("Outreach Ready", ready)

st.subheader("Lead Intent")
if leads:
    st.dataframe(
        [
            {
                "Business": l.get("business_name", ""),
                "Niche": l.get("niche", ""),
                "Intent": l.get("intent_score", 0),
                "Status": l.get("status", ""),
                "Signal": l.get("signal", ""),
            }
            for l in leads
        ],
        use_container_width=True,
        hide_index=True,
    )
    st.download_button(
        "Download Leads (CSV)",
        _to_csv(leads),
        file_name="nexly_leads.csv",
        mime="text/csv",
    )
else:
    st.info("Load the sample creator campaign or run intent analysis to populate the workspace.")

st.subheader("Outreach Generator")
if leads:
    names = [l.get("business_name", "") for l in leads]
    selected = st.selectbox("Select a lead", names)
    lead = next(l for l in leads if l.get("business_name") == selected)
    st.text_area("Personalized outreach draft", lead.get("pitch", ""), height=140)
    if st.session_state.get("last_analysis"):
        st.caption(f"Last analysis: {st.session_state['last_analysis']}")
else:
    st.caption("Outreach drafts appear after analysis.")
