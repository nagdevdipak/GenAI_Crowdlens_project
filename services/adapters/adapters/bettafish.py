import asyncio
import copy
import logging
from typing import Any, Dict, List, Optional
import httpx

logger = logging.getLogger(__name__)


class AdapterError(Exception):
    def __init__(self, code: str, message: str, retryable: bool = False, status_code: Optional[int] = None):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


def _strip_pii(item: dict) -> dict:
    """
    Remove platform-user PII keys (R5 compliance).
    Drops 'author', 'username', 'avatar', 'author_url', 'profile_url',
    and any profile-like URL key, leaving canonical item 'url' intact.
    Does not mutate input.
    """
    stripped = copy.copy(item)
    forbidden_keys = {"author", "username", "avatar", "author_url", "profile_url"}

    for key in list(stripped.keys()):
        if key in forbidden_keys:
            del stripped[key]
        elif key != "url" and key.endswith("_url"):
            # Check for avatar or profile pattern in key name or string value
            lower_k = key.lower()
            if "avatar" in lower_k or "profile" in lower_k or "user" in lower_k or "author" in lower_k:
                del stripped[key]

    return stripped


class BettaFishAdapter:
    def __init__(
        self,
        token: str,
        base_url: str = "http://bettafish:5001",
        client: Optional[httpx.AsyncClient] = None,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
    ):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._client = client
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor

    async def _get_client(self) -> httpx.AsyncClient:
        if self._client is not None:
            return self._client
        return httpx.AsyncClient()

    async def _request(self, method: str, path: str, **kwargs) -> dict:
        url = f"{self.base_url}{path}"
        headers = kwargs.pop("headers", {})
        headers["X-Internal-Token"] = self.token
        headers.setdefault("Content-Type", "application/json")

        close_client = False
        client = self._client
        if client is None:
            client = httpx.AsyncClient()
            close_client = True

        try:
            attempts = 0
            while True:
                attempts += 1
                try:
                    response = await client.request(method, url, headers=headers, **kwargs)
                    if response.is_success:
                        return response.json()

                    # Handle error envelope
                    try:
                        err_data = response.json()
                        if isinstance(err_data, dict) and "error" in err_data:
                            err = err_data["error"]
                            code = err.get("code", "UPSTREAM_FAILURE")
                            msg = err.get("message", response.text)
                            retryable = bool(err.get("retryable", False))
                        else:
                            code = "UPSTREAM_FAILURE"
                            msg = f"HTTP {response.status_code}: {response.text}"
                            retryable = response.status_code in {502, 503, 504}
                    except Exception:
                        code = "UPSTREAM_FAILURE"
                        msg = f"HTTP {response.status_code}: {response.text}"
                        retryable = response.status_code in {502, 503, 504}

                    exc = AdapterError(
                        code=code,
                        message=msg,
                        retryable=retryable,
                        status_code=response.status_code,
                    )

                    if retryable and attempts < self.max_retries:
                        delay = self.backoff_factor * (2 ** (attempts - 1))
                        logger.warning(
                            "Retryable error %s (attempt %d/%d), retrying in %.2fs: %s",
                            code,
                            attempts,
                            self.max_retries,
                            delay,
                            msg,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise exc

                except httpx.TransportError as t_err:
                    if attempts < self.max_retries:
                        delay = self.backoff_factor * (2 ** (attempts - 1))
                        logger.warning(
                            "Transport error (attempt %d/%d), retrying in %.2fs: %s",
                            attempts,
                            self.max_retries,
                            delay,
                            t_err,
                        )
                        await asyncio.sleep(delay)
                        continue
                    raise AdapterError(
                        code="UPSTREAM_FAILURE",
                        message=f"Transport error after {attempts} attempts: {t_err}",
                        retryable=False,
                    ) from t_err
        finally:
            if close_client:
                await client.aclose()

    async def start_collect(self, payload: dict) -> dict:
        return await self._request("POST", "/collect", json=payload)

    async def get_status(self, job_id: str) -> dict:
        return await self._request("GET", f"/collect/{job_id}/status")

    async def get_items(
        self,
        job_id: str,
        source: Optional[str] = None,
        offset: int = 0,
        limit: int = 100,
    ) -> dict:
        params: Dict[str, Any] = {"offset": offset, "limit": limit}
        if source:
            params["source"] = source

        data = await self._request("GET", f"/collect/{job_id}/items", params=params)
        if "items" in data and isinstance(data["items"], list):
            data["items"] = [_strip_pii(item) for item in data["items"]]
        return data

    async def start_analyze(self, job_id: str) -> dict:
        return await self._request("POST", f"/analyze/{job_id}", json={})

    async def get_analysis(self, report_id: str) -> dict:
        return await self._request("GET", f"/analyze/{report_id}")
