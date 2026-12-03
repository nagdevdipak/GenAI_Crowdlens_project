from dataclasses import dataclass
from decimal import Decimal
import logging
import uuid
from typing import Any, Dict, List, Optional

import httpx
from sqlalchemy.orm import Session

from app.config import get_settings
from app.models import CostLedger

logger = logging.getLogger(__name__)


@dataclass
class ChatResult:
    content: str
    usage: Dict[str, Any]
    model: str


def _parse_decimal(val: Any) -> Optional[Decimal]:
    if val is None:
        return None
    try:
        return Decimal(str(val))
    except Exception:
        return None


async def _lookup_model_pricing(
    client: httpx.AsyncClient,
    base_url: str,
    master_key: str,
    model_alias: str,
    tokens_in: Optional[int],
    tokens_out: Optional[int],
) -> Optional[Decimal]:
    """Query LiteLLM /model/info for per-token pricing if available."""
    if tokens_in is None or tokens_out is None:
        return None
    try:
        resp = await client.get(
            f"{base_url}/model/info",
            headers={"Authorization": f"Bearer {master_key}"},
            timeout=5.0,
        )
        if not resp.is_success:
            return None
        info_data = resp.json().get("data", [])
        for entry in info_data:
            if entry.get("model_name") == model_alias:
                model_info = entry.get("model_info") or {}
                in_cost = _parse_decimal(model_info.get("input_cost_per_token"))
                out_cost = _parse_decimal(model_info.get("output_cost_per_token"))
                if in_cost is not None and out_cost is not None:
                    return (Decimal(tokens_in) * in_cost) + (Decimal(tokens_out) * out_cost)
    except Exception as exc:
        logger.warning("Failed to fetch LiteLLM model pricing for %s: %s", model_alias, exc)
    return None


async def chat(
    model_alias: str,
    messages: List[Dict[str, Any]],
    api_key: Optional[str] = None,
    client: Optional[httpx.AsyncClient] = None,
    **kwargs: Any,
) -> ChatResult:
    """
    Call LiteLLM /v1/chat/completions using the configured alias and key.
    Extracts content, token usage, and USD cost from LiteLLM metadata without
    inventing prices.
    """
    settings = get_settings()
    base_url = settings.LITELLM_BASE_URL.rstrip("/")
    # Phase 3 (P3-T4) provisions per-project virtual keys in projects.litellm_key;
    # until then api_key is None and calls fall back to LITELLM_MASTER_KEY.
    token = api_key or settings.LITELLM_MASTER_KEY

    close_client = False
    http_client = client
    if http_client is None:
        http_client = httpx.AsyncClient(timeout=60.0)
        close_client = True

    try:
        resp = await http_client.post(
            f"{base_url}/v1/chat/completions",
            headers={
                "Authorization": f"Bearer {token}",
                "Content-Type": "application/json",
            },
            json={"model": model_alias, "messages": messages, **kwargs},
        )
        if not resp.is_success:
            raise RuntimeError(f"LiteLLM chat error HTTP {resp.status_code}: {resp.text}")

        data = resp.json()
        choices = data.get("choices") or []
        content = ""
        if choices and isinstance(choices[0], dict):
            msg = choices[0].get("message") or {}
            content = msg.get("content") or ""

        raw_usage = data.get("usage") or {}
        tokens_in = raw_usage.get("prompt_tokens")
        tokens_out = raw_usage.get("completion_tokens")

        cost_usd = _parse_decimal(resp.headers.get("x-litellm-response-cost"))
        if cost_usd is None:
            hidden = data.get("_hidden_params") or {}
            cost_usd = _parse_decimal(hidden.get("response_cost"))
        if cost_usd is None:
            cost_usd = _parse_decimal(raw_usage.get("cost_usd")) or _parse_decimal(
                raw_usage.get("cost")
            )
        if cost_usd is None:
            cost_usd = await _lookup_model_pricing(
                http_client, base_url, settings.LITELLM_MASTER_KEY, model_alias, tokens_in, tokens_out
            )

        usage = {
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": float(cost_usd) if cost_usd is not None else None,
        }
        return ChatResult(
            content=content,
            usage=usage,
            model=data.get("model") or model_alias,
        )
    finally:
        if close_client:
            await http_client.aclose()


def record_cost(
    session: Session,
    project_id: uuid.UUID,
    component: str,
    model_alias: Optional[str],
    usage: Optional[Dict[str, Any]],
) -> Optional[CostLedger]:
    """Write a cost_ledger row from LiteLLM/adapter usage metadata."""
    if not usage or not isinstance(usage, dict):
        return None

    tokens_in = usage.get("tokens_in")
    if tokens_in is None:
        tokens_in = usage.get("prompt_tokens")

    tokens_out = usage.get("tokens_out")
    if tokens_out is None:
        tokens_out = usage.get("completion_tokens")

    cost_raw = usage.get("cost_usd")
    if cost_raw is None:
        cost_raw = usage.get("cost")

    cost_dec = _parse_decimal(cost_raw)
    if cost_dec is None:
        if tokens_in is None and tokens_out is None:
            return None
        logger.warning(
            "Cost USD unavailable for project %s component %s; recording tokens with 0 cost",
            project_id,
            component,
        )
        cost_dec = Decimal("0")

    row = CostLedger(
        project_id=project_id,
        component=component,
        model_alias=model_alias,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        cost_usd=cost_dec,
    )
    session.add(row)
    session.commit()
    return row
