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

# Ensure project root is on path.
ROOT = os.path.dirname(os.path.abspath(__file__))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

# Load Streamlit secrets into environment (if present).
try:
    import streamlit as st
    for _key in ("GEMINI_API_KEY", "OPENAI_API_KEY", "LLM_PROVIDER", "LLM_MODEL"):
        try:
            if _key in st.secrets:
                os.environ[_key] = str(st.secrets[_key])
        except Exception:
            pass
except Exception:
    pass

# Writable DB location for cloud.
if not os.getenv("NEXLY_DB_PATH"):
    os.environ["NEXLY_DB_PATH"] = "/tmp/nexly.db" if sys.platform.startswith("linux") else os.path.join(ROOT, "nexly.db")

# Initialize schema before importing UI.
import db_setup
db_setup.setup_database(os.environ["NEXLY_DB_PATH"])

# Launch the main UI module.
import nexly_ui  # noqa: F401