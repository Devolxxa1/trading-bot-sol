"""Tiny HTTP client with caching, timeouts and polite retries."""

from __future__ import annotations

import logging
import threading
import time
from typing import Any

import requests

from config import CFG

log = logging.getLogger("memecoin.http")


class ApiClient:
    def __init__(self, timeout: float | None = None, cache_ttl: float | None = None):
        self.timeout = timeout if timeout is not None else CFG.request_timeout
        self.cache_ttl = cache_ttl if cache_ttl is not None else CFG.cache_ttl_seconds
        self.session = requests.Session()
        self.session.headers.update({"User-Agent": CFG.user_agent, "Accept": "application/json"})
        self._cache: dict[str, tuple[float, Any]] = {}
        self._lock = threading.RLock()
        self._last_request = 0.0

    def get(
        self,
        url: str,
        *,
        params: dict[str, Any] | None = None,
        cache: bool = True,
        retries: int = 2,
        min_interval: float = 0.12,
    ) -> Any:
        key = f"GET {url} {sorted((params or {}).items())}"
        if cache:
            with self._lock:
                cached = self._cache.get(key)
                if cached and cached[0] > time.time():
                    return cached[1]

        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            wait = min_interval - (time.time() - self._last_request)
            if wait > 0:
                time.sleep(wait)
            self._last_request = time.time()
            try:
                response = self.session.get(url, params=params, timeout=self.timeout)
                if response.status_code == 429 or response.status_code >= 500:
                    raise RuntimeError(f"HTTP {response.status_code} from {url}")
                response.raise_for_status()
                data = response.json()
                if cache:
                    with self._lock:
                        self._cache[key] = (time.time() + self.cache_ttl, data)
                return data
            except Exception as exc:
                last_exc = exc
                log.warning("GET %s failed (attempt %d/%d): %s", url, attempt + 1, retries + 1, exc)
                if attempt < retries:
                    time.sleep(0.7 * (2**attempt))
        if last_exc:
            raise last_exc
        return None

    def post(
        self,
        url: str,
        *,
        json_body: Any = None,
        headers: dict[str, str] | None = None,
        retries: int = 1,
    ) -> Any:
        last_exc: Exception | None = None
        for attempt in range(retries + 1):
            try:
                response = self.session.post(
                    url, json=json_body, headers=headers, timeout=self.timeout
                )
                if response.status_code == 429 or response.status_code >= 500:
                    raise RuntimeError(f"HTTP {response.status_code} from {url}")
                response.raise_for_status()
                return response.json()
            except Exception as exc:
                last_exc = exc
                log.warning("POST %s failed (attempt %d/%d): %s", url, attempt + 1, retries + 1, exc)
                if attempt < retries:
                    time.sleep(0.7 * (2**attempt))
        if last_exc:
            raise last_exc
        return None

    def post_multipart(
        self,
        url: str,
        *,
        data: dict[str, Any] | None = None,
        files: dict[str, Any] | None = None,
        timeout: float | None = None,
    ) -> Any:
        """POST multipart/form-data (used for Telegram sendPhoto)."""
        response = self.session.post(
            url,
            data=data or {},
            files=files,
            timeout=timeout if timeout is not None else self.timeout,
        )
        response.raise_for_status()
        return response.json()

    def clear_cache(self) -> None:
        with self._lock:
            self._cache.clear()


CLIENT = ApiClient()
