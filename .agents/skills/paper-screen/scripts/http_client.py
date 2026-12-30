"""Rate-limited, retry-capable, disk-cached HTTP client for academic APIs."""
from __future__ import annotations

import hashlib
import json
import threading
import time
from pathlib import Path
from typing import Any, Dict, Optional

import httpx


class RateLimiter:
    """Thread-safe simple token interval limiter."""

    def __init__(self, rps: float) -> None:
        self.min_interval = 1.0 / max(rps, 0.1)
        self._lock = threading.Lock()
        self._last = 0.0

    def wait(self) -> None:
        with self._lock:
            now = time.monotonic()
            elapsed = now - self._last
            if elapsed < self.min_interval:
                time.sleep(self.min_interval - elapsed)
            self._last = time.monotonic()


class CachedAPIClient:
    """Respectful HTTP client with per-service rate limiting, backoff, and disk cache."""

    def __init__(
        self,
        cache_dir: Path,
        rate_limits: Optional[Dict[str, float]] = None,
        user_agent: str = "paper-screen/2.0",
        timeout: float = 35.0,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self.user_agent = user_agent
        self.timeout = timeout
        self._limiters: Dict[str, RateLimiter] = {
            k: RateLimiter(v) for k, v in (rate_limits or {}).items()
        }
        self._client = httpx.Client(
            timeout=httpx.Timeout(timeout, connect=15.0),
            follow_redirects=True,
            headers={"User-Agent": user_agent},
        )

    def close(self) -> None:
        self._client.close()

    def __enter__(self) -> "CachedAPIClient":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()

    def _limiter(self, service: str) -> RateLimiter:
        if service not in self._limiters:
            self._limiters[service] = RateLimiter(2.0)
        return self._limiters[service]

    @staticmethod
    def _cache_key(service: str, url: str, params: Optional[Dict[str, Any]]) -> str:
        sanitized = {}
        for k, v in sorted((params or {}).items()):
            if k.lower() in ("api_key", "apikey"):
                continue
            sanitized[k] = v
        payload = json.dumps({"service": service, "url": url, "params": sanitized}, sort_keys=True)
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:24]

    def get_cached(
        self,
        service: str,
        url: str,
        params: Optional[Dict[str, Any]] = None,
        headers: Optional[Dict[str, str]] = None,
        expect_json: bool = True,
        max_retries: int = 4,
        use_cache: bool = True,
    ) -> tuple[Optional[Any], int, Dict[str, str], Optional[Path]]:
        """Execute a GET request with caching and exponential backoff on 429/5xx."""
        key = self._cache_key(service, url, params)
        ext = "json" if expect_json else "txt"
        svc_dir = self.cache_dir / service
        svc_dir.mkdir(parents=True, exist_ok=True)
        cache_path = svc_dir / f"{key}.{ext}"

        if use_cache and cache_path.exists():
            raw = cache_path.read_text(encoding="utf-8", errors="replace")
            if expect_json:
                try:
                    return json.loads(raw), 200, {"X-PaperScreen-Cache": "HIT"}, cache_path
                except json.JSONDecodeError:
                    pass
            else:
                return raw, 200, {"X-PaperScreen-Cache": "HIT"}, cache_path

        req_headers = {"User-Agent": self.user_agent}
        if headers:
            req_headers.update(headers)

        last_status = 0
        last_headers: Dict[str, str] = {}
        for attempt in range(max_retries + 1):
            self._limiter(service).wait()
            try:
                resp = self._client.get(url, params=params, headers=req_headers)
                last_status = resp.status_code
                last_headers = dict(resp.headers)
                if resp.status_code == 200:
                    if expect_json:
                        data = resp.json()
                        if use_cache:
                            cache_path.write_text(
                                json.dumps(data, ensure_ascii=False), encoding="utf-8"
                            )
                        return data, 200, last_headers, cache_path
                    text = resp.text
                    if use_cache:
                        cache_path.write_text(text, encoding="utf-8")
                    return text, 200, last_headers, cache_path

                if resp.status_code in (429, 500, 502, 503, 504) and attempt < max_retries:
                    retry_after = resp.headers.get("Retry-After")
                    if retry_after and retry_after.isdigit():
                        sleep_s = min(float(retry_after), 30.0)
                    else:
                        sleep_s = min(2.0 ** (attempt + 1), 20.0)
                    time.sleep(sleep_s)
                    continue
                return None, resp.status_code, last_headers, None
            except (httpx.TimeoutException, httpx.TransportError, ValueError):
                if attempt < max_retries:
                    time.sleep(min(2.0 ** (attempt + 1), 15.0))
                    continue
                return None, last_status, last_headers, None
        return None, last_status, last_headers, None
