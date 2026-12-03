import asyncio
import logging
from typing import Optional
import httpx

logger = logging.getLogger(__name__)


class AdapterError(Exception):
    def __init__(
        self,
        code: str,
        message: str,
        retryable: bool = False,
        status_code: Optional[int] = None,
    ):
        super().__init__(f"[{code}] {message}")
        self.code = code
        self.message = message
        self.retryable = retryable
        self.status_code = status_code


def parse_error_response(response: httpx.Response) -> AdapterError:
    """Parse an adapter error envelope verbatim, falling back to UPSTREAM_FAILURE."""
    try:
        err_data = response.json()
        if isinstance(err_data, dict) and isinstance(err_data.get("error"), dict):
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

    return AdapterError(
        code=code,
        message=msg,
        retryable=retryable,
        status_code=response.status_code,
    )


class BaseAdapterClient:
    """Shared async HTTP transport with X-Internal-Token and retryable-only backoff."""

    def __init__(
        self,
        token: str,
        base_url: str,
        client: Optional[httpx.AsyncClient] = None,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
    ):
        self.token = token
        self.base_url = base_url.rstrip("/")
        self._client = client
        self.max_retries = max_retries
        self.backoff_factor = backoff_factor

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

                    exc = parse_error_response(response)
                    if exc.retryable and attempts < self.max_retries:
                        delay = self.backoff_factor * (2 ** (attempts - 1))
                        logger.warning(
                            "Retryable error %s (attempt %d/%d), retrying in %.2fs: %s",
                            exc.code,
                            attempts,
                            self.max_retries,
                            delay,
                            exc.message,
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
