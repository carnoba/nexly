"""Nexly - full multi-tab Streamlit application entrypoint.

The cloud entrypoint stays lightweight: only the SQLite compatibility patch,
environment loading, and the Streamlit page config run before the full UI is
rendered. Heavy agent/LLM and browser modules are imported lazily inside the
actions that actually need them.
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

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

import streamlit as st

# Paint the page shell before any backend work.
st.set_page_config(
    page_title="Nexly Intel",
    layout="wide",
    initial_sidebar_state="expanded",
)


def _load_backend_env():
    """Load provider settings silently from st.secrets, then local .env."""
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

# Lightweight schema initialization only.
import db_setup

db_setup.setup_database(os.environ["NEXLY_DB_PATH"])

# Render the full multi-tab UI.
import nexly_ui  # noqa: F401
