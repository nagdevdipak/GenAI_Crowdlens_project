import logging
import httpx

from app.config import get_settings

logger = logging.getLogger(__name__)


async def probe_litellm() -> bool:
    settings = get_settings()
    url = f"{settings.LITELLM_BASE_URL.rstrip('/')}/health"
    headers = {"Authorization": f"Bearer {settings.LITELLM_MASTER_KEY}"}
    try:
        async with httpx.AsyncClient(timeout=3.0) as client:
            response = await client.get(url, headers=headers)
            if response.status_code == 200:
                return True
            logger.warning(
                "LiteLLM health probe returned non-200 status %d: %s",
                response.status_code,
                response.text,
            )
            return False
    except Exception as exc:
        logger.error("LiteLLM health probe failed: %s", exc, exc_info=True)
        return False
