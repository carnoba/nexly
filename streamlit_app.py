# Streamlit Community Cloud entrypoint for Nexly.
# Keep the SQLite compatibility patch FIRST.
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

st.set_page_config(page_title="Nexly Intel", layout="wide")

# Load Streamlit secrets into environment (if present).
try:
    for _key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        try:
            if _key in st.secrets:
                os.environ[_key] = str(st.secrets[_key])
        except Exception:
            pass
except Exception:
    pass

if not os.getenv("NEXLY_DB_PATH"):
    os.environ["NEXLY_DB_PATH"] = "/tmp/nexly.db" if sys.platform.startswith("linux") else os.path.join(ROOT, "nexly.db")

import db_setup
db_setup.setup_database(os.environ["NEXLY_DB_PATH"])

# Render main UI (module-level).
import nexly_ui  # noqa: F401