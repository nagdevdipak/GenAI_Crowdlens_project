import copy
from typing import Any, Dict, Optional
import httpx

from adapters._envelope import AdapterError, BaseAdapterClient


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
            lower_k = key.lower()
            if "avatar" in lower_k or "profile" in lower_k or "user" in lower_k or "author" in lower_k:
                del stripped[key]

    return stripped


class BettaFishAdapter(BaseAdapterClient):
    def __init__(
        self,
        token: str,
        base_url: str = "http://bettafish:5001",
        client: Optional[httpx.AsyncClient] = None,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
    ):
        super().__init__(
            token=token,
            base_url=base_url,
            client=client,
            max_retries=max_retries,
            backoff_factor=backoff_factor,
        )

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


__all__ = ["AdapterError", "BettaFishAdapter", "_strip_pii"]
