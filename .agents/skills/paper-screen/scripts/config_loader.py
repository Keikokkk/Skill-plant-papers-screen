"""Configuration and private credential loader for paper-screen."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict

import yaml

try:
    from dotenv import dotenv_values
except ImportError:  # pragma: no cover
    dotenv_values = None


SKILL_ROOT = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = SKILL_ROOT / "config.yaml"


def _parse_env_fallback(path: Path) -> Dict[str, str]:
    values: Dict[str, str] = {}
    if not path.exists():
        return values
    for raw_line in path.read_text(encoding="utf-8", errors="ignore").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip().strip('"').strip("'")
        if key and val:
            values[key] = val
    return values


def load_config(config_path: Path | None = None) -> Dict[str, Any]:
    path = Path(config_path) if config_path else DEFAULT_CONFIG_PATH
    with path.open("r", encoding="utf-8") as fh:
        cfg = yaml.safe_load(fh) or {}
    return cfg


def load_credentials(cfg: Dict[str, Any] | None = None) -> Dict[str, str]:
    """Load credentials from secrets.env and environment variables (env wins)."""
    cfg = cfg or load_config()
    secrets_rel = cfg.get("credentials", {}).get("secrets_file", "~/.config/paper-screen/secrets.env")
    secrets_path = Path(os.path.expanduser(secrets_rel))

    file_vals: Dict[str, str] = {}
    if secrets_path.exists():
        if dotenv_values is not None:
            raw = dotenv_values(secrets_path)
            file_vals = {k: str(v).strip() for k, v in raw.items() if k and v and str(v).strip()}
        else:
            file_vals = _parse_env_fallback(secrets_path)

    keys = ("USER_EMAIL", "OPENALEX_API_KEY", "WOS_API_KEY", "WOS_EXPANDED_API_KEY", "NCBI_API_KEY")
    creds: Dict[str, str] = {"SECRETS_PATH": str(secrets_path)}
    for k in keys:
        env_val = os.environ.get(k, "").strip()
        creds[k] = env_val or file_vals.get(k, "")
    return creds


def mask_secret(value: str) -> str:
    if not value:
        return "(未配置)"
    if len(value) <= 8:
        return "*" * len(value)
    return f"{value[:4]}...{value[-4:]}"
