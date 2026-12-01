"""nexly-intel.core.config

Lazy loaders for ICP rules, agent/task config, and common paths.

Configuration files live in ``nexly-intel/config/`` and can be edited without
touching code. Env vars (see ``.env.example``) override defaults where noted.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml

# ---------------------------------------------------------------- paths
PACKAGE_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = PACKAGE_DIR / "config"

AGENTS_CONFIG_PATH = os.getenv("NEXLY_AGENTS_CONFIG", str(CONFIG_DIR / "agents.yaml"))
TASKS_CONFIG_PATH = os.getenv("NEXLY_TASKS_CONFIG", str(CONFIG_DIR / "tasks.yaml"))
ICP_RULES_PATH = os.getenv("NEXLY_ICP_RULES", str(CONFIG_DIR / "icp_rules.json"))

# Database locations (fall back to Nexly's existing nexly.db at repo root).
REPO_ROOT = PACKAGE_DIR.parent
INTEL_DB_PATH = os.getenv("INTEL_DB_PATH", str(PACKAGE_DIR / "intel.db"))
NEXLY_DB_PATH = os.getenv("NEXLY_DB_PATH", str(REPO_ROOT / "nexly.db"))


def load_yaml(path: str | Path) -> dict[str, Any]:
    """Load a YAML file, returning ``{}`` on any load error (never raises)."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        with p.open("r", encoding="utf-8") as fh:
            data = yaml.safe_load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001 - caller handles missing configs gracefully
        return {}


def load_json(path: str | Path) -> dict[str, Any]:
    """Load a JSON file, returning ``{}`` on any load error (never raises)."""
    p = Path(path)
    if not p.exists():
        return {}
    try:
        with p.open("r", encoding="utf-8") as fh:
            data = json.load(fh)
        return data if isinstance(data, dict) else {}
    except Exception:  # noqa: BLE001
        return {}


def load_agents_config() -> dict[str, Any]:
    """Return the agents.yaml mapping (agent name -> {role, goal, backstory})."""
    return load_yaml(AGENTS_CONFIG_PATH)


def load_tasks_config() -> dict[str, Any]:
    """Return the tasks.yaml mapping (task key -> description/expected_output)."""
    return load_yaml(TASKS_CONFIG_PATH)


def load_icp_rules() -> dict[str, Any]:
    """Return ICP rules (target_niches, negative_keywords, thresholds)."""
    return load_json(ICP_RULES_PATH)


def icp_params(rules: dict[str, Any] | None = None) -> dict[str, Any]:
    """Flatten ICP rules into CrewAI task ``inputs`` placeholders."""
    rules = rules or load_icp_rules()
    return {
        "target_niches": ", ".join(rules.get("target_niches", [])),
        "negative_keywords": ", ".join(rules.get("negative_keywords", [])),
    }