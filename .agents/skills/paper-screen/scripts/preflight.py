"""Environment, dependency, and credential preflight checker for paper-screen."""
from __future__ import annotations

import importlib
import json
import sys
from pathlib import Path
from typing import Any, Dict, List

SCRIPT_DIR = Path(__file__).resolve().parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

from config_loader import load_config, load_credentials, mask_secret


REQUIRED_MODULES = ("httpx", "rapidfuzz", "pypdf", "yaml")


def run_preflight(config_path: Path | None = None) -> Dict[str, Any]:
    missing: List[str] = []
    versions: Dict[str, str] = {}
    for mod in REQUIRED_MODULES:
        try:
            m = importlib.import_module(mod)
            versions[mod] = getattr(m, "__version__", "installed")
        except ImportError:
            missing.append(mod)

    cfg = load_config(config_path) if "yaml" not in missing else {}
    creds = load_credentials(cfg) if cfg else {}

    cred_status = {
        "secrets_file": creds.get("SECRETS_PATH", ""),
        "secrets_file_exists": Path(creds.get("SECRETS_PATH", "")).exists() if creds.get("SECRETS_PATH") else False,
        "OPENALEX_API_KEY": bool(creds.get("OPENALEX_API_KEY")),
        "OPENALEX_API_KEY_masked": mask_secret(creds.get("OPENALEX_API_KEY", "")),
        "WOS_API_KEY": bool(creds.get("WOS_API_KEY")),
        "WOS_API_KEY_masked": mask_secret(creds.get("WOS_API_KEY", "")),
        "USER_EMAIL": bool(creds.get("USER_EMAIL")),
        "USER_EMAIL_value": creds.get("USER_EMAIL", "") or "(未配置)",
        "NCBI_API_KEY": bool(creds.get("NCBI_API_KEY")),
        "NCBI_API_KEY_masked": mask_secret(creds.get("NCBI_API_KEY", "")),
    }

    advisories: List[str] = []
    if not cred_status["OPENALEX_API_KEY"]:
        advisories.append("建议配置免费 OPENALEX_API_KEY（https://openalex.org/settings/api）以获得 10 倍额度与完整滚雪球分页。")
    if not cred_status["WOS_API_KEY"]:
        advisories.append("未配置 WOS_API_KEY：可申请免费 WoS Starter API Key，或通过 --wos-export 导入校园网 WoS 导出文件。")
    if not cred_status["USER_EMAIL"]:
        advisories.append("强烈建议配置真实 USER_EMAIL 以启用 Unpaywall 合法 OA 全文发现。")

    return {
        "ok": len(missing) == 0,
        "python": sys.version.split()[0],
        "python_executable": sys.executable,
        "missing_modules": missing,
        "installed_modules": versions,
        "credentials": cred_status,
        "advisories": advisories,
    }


def main() -> int:
    res = run_preflight()
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
