import sqlite3
import datetime
import os
import asyncio
import sys
import tempfile
import re
from urllib.parse import urlparse

# Windows Asyncio Fix
if sys.platform == 'win32':
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

def resolve_db_path():
    """Use the configured path, then the project directory, then the temp directory."""
    configured = os.getenv("NEXLY_DB_PATH")
    if configured:
        return configured
    if sys.platform.startswith("linux"):
        return "/tmp/nexly.db"
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), "nexly.db")
    if os.access(os.path.dirname(local), os.W_OK):
        return local
    return os.path.join(tempfile.gettempdir(), "nexly.db")


DB_PATH = resolve_db_path()

def log_activity(module, action, details, status="Info"):
    """Professional logging for Nexly Dashboard."""
    timestamp = datetime.datetime.now().strftime("%H:%M:%S")
    print(f"[{timestamp}] [{module}] {action}: {details}")
    try:
        conn = sqlite3.connect(DB_PATH)
        cursor = conn.cursor()
        cursor.execute('''
            INSERT INTO activity_logs (module, action, details, status)
            VALUES (?, ?, ?, ?)
        ''', (module, action, details, status))
        conn.commit()
        conn.close()
    except:
        pass

def get_db_connection():
    return sqlite3.connect(DB_PATH, check_same_thread=False)

_TAG_STOPWORDS = {
    "com", "net", "org", "co", "io", "us", "uk", "ca", "au", "www", "http", "https",
    "mail", "email", "info", "contact", "gmail", "yahoo", "outlook", "hotmail",
    "icloud", "aol", "proton", "live", "msn",
}


def generate_lead_tags(lead_data, campaign_niche=""):
    parts = []
    for key in ("business_name", "niche", "industry", "city", "tags", "website"):
        val = lead_data.get(key)
        if val and str(val).strip().lower() not in ("", "n/a", "none"):
            parts.append(str(val))
    if campaign_niche:
        parts.append(str(campaign_niche))

    email = str(lead_data.get("email") or "").strip().lower()
    if "@" in email:
        domain = email.split("@", 1)[1]
        parts.append(domain.replace(".", " ").replace("-", " "))

    website = str(lead_data.get("website") or "").strip()
    if website and website.lower() not in ("", "n/a", "none"):
        try:
            netloc = urlparse(website if "://" in website else "https://" + website).netloc.lower()
            netloc = netloc.replace("www.", "")
            parts.append(netloc.replace(".", " ").replace("-", " "))
        except Exception:
            pass

    tokens = []
    for part in parts:
        for token in re.split(r"[^a-z0-9]+", str(part).lower()):
            if len(token) < 2 or token.isdigit() or token in _TAG_STOPWORDS:
                continue
            if token not in tokens:
                tokens.append(token)

    if not tokens:
        fallback_source = str(campaign_niche or lead_data.get("niche") or "lead")
        tokens = [
            token for token in re.split(r"[^a-z0-9]+", fallback_source.lower())
            if len(token) >= 2 and token not in _TAG_STOPWORDS and not token.isdigit()
        ] or ["lead"]

    return ", ".join(tokens[:20])


def save_lead(lead_data):
    """Saves lead with advanced deduplication."""
    try:
        data = dict(lead_data)
        if not str(data.get("tags") or "").strip():
            data["tags"] = generate_lead_tags(data, data.get("niche") or "")

        conn = get_db_connection()
        cursor = conn.cursor()

        # Check if already exists in this campaign (By name)
        cursor.execute(
            "SELECT id FROM leads WHERE business_name = ? AND campaign_id = ?",
            (data.get("business_name"), data.get("campaign_id")),
        )
        if cursor.fetchone():
            conn.close()
            return False

        # Check if email is unique globally (only if it's a real email)
        email = data.get("email")
        if email and email != "N/A":
            cursor.execute("SELECT id FROM leads WHERE email = ?", (email,))
            if cursor.fetchone():
                conn.close()
                return False

        try:
            columns = ", ".join(data.keys())
            placeholders = ", ".join(["?" for _ in data])
            query = f"INSERT INTO leads ({columns}) VALUES ({placeholders})"
            cursor.execute(query, list(data.values()))
        except sqlite3.OperationalError as exc:
            if "no column named tags" in str(exc).lower() and "tags" in data:
                data.pop("tags", None)
                columns = ", ".join(data.keys())
                placeholders = ", ".join(["?" for _ in data])
                query = f"INSERT INTO leads ({columns}) VALUES ({placeholders})"
                cursor.execute(query, list(data.values()))
            else:
                raise

        conn.commit()
        conn.close()
        return True
    except Exception as e:
        log_activity("DB", "Error", str(e), "Error")
        return False
