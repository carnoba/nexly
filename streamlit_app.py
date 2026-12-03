"""Nexly Streamlit entrypoint.

Restores the original multi-tab UI from nexly_ui.py with cloud-safe startup:
SQLite patch, page config, safe secret loading, then the full interface.
"""

# SQLite compatibility patch must run before sqlite3 is imported.
try:
    __import__("pysqlite3")
    import sys

    sys.modules["sqlite3"] = sys.modules.pop("pysqlite3")
except ImportError:
    pass

import os
import sys

import streamlit as st

IS_CLOUD = os.path.exists("/mount/src") or bool(os.getenv("STREAMLIT_SHARING_MODE")) or os.name != "nt"

# First Streamlit call.
st.set_page_config(page_title="Nexly Elite v3.0", layout="wide")

ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)


def _load_backend_env():
    """Load backend settings from os.getenv, then st.secrets, then .env."""
    for key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        if os.getenv(key):
            continue
        try:
            if key in st.secrets:
                os.environ[key] = str(st.secrets[key])
        except Exception:
            pass

    try:
        from dotenv import load_dotenv

        load_dotenv(os.path.join(ROOT, ".env"))
    except Exception:
        pass

    os.environ.setdefault("LLM_PROVIDER", "gemini")
    os.environ.setdefault("LLM_MODEL", "gemini/gemini-2.5-flash")


_load_backend_env()

if not os.getenv("NEXLY_DB_PATH"):
    os.environ["NEXLY_DB_PATH"] = (
        "/tmp/nexly.db"
        if sys.platform.startswith("linux")
        else os.path.join(ROOT, "nexly.db")
    )

# Execute the original multi-tab interface on every Streamlit rerun.
import runpy  # noqa: E402

runpy.run_path(os.path.join(ROOT, "nexly_ui.py"), run_name="nexly_ui_runtime")
