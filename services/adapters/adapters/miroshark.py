import math
from typing import Any, Dict, List, Optional
import httpx

from adapters._envelope import BaseAdapterClient

_VALID_STANCES = {"supportive", "skeptical", "neutral", "hostile"}


class HandoffValidationError(Exception):
    def __init__(self, violations: List[str]):
        self.violations = violations
        super().__init__("; ".join(violations))


def _is_real_int(val: Any) -> bool:
    return isinstance(val, int) and not isinstance(val, bool)


def _is_non_empty_str(val: Any) -> bool:
    return isinstance(val, str) and bool(val.strip())


def validate_panel(panel: Any) -> List[str]:
    """Validate persona_panel structure and proportion sum (1.0 +- 0.01)."""
    violations: List[str] = []
    if not isinstance(panel, dict):
        return ["persona_panel must be a dict"]

    archetypes = panel.get("archetypes")
    if not isinstance(archetypes, list) or len(archetypes) == 0:
        return ["persona_panel.archetypes must be a non-empty list"]

    proportions: List[float] = []
    for idx, arch in enumerate(archetypes):
        prefix = f"persona_panel.archetypes[{idx}]"
        if not isinstance(arch, dict):
            violations.append(f"{prefix} must be a dict")
            continue

        if not _is_non_empty_str(arch.get("name")):
            violations.append(f"{prefix}.name must be a non-empty string")

        prop = arch.get("proportion")
        if (
            not isinstance(prop, (int, float))
            or isinstance(prop, bool)
            or not math.isfinite(float(prop))
            or float(prop) <= 0.0
            or float(prop) > 1.0
        ):
            violations.append(f"{prefix}.proportion must be in (0, 1]")
        else:
            proportions.append(float(prop))

        stance = arch.get("stance")
        if stance not in _VALID_STANCES:
            violations.append(f"{prefix}.stance must be one of {sorted(_VALID_STANCES)}")

        if not _is_non_empty_str(arch.get("description")):
            violations.append(f"{prefix}.description must be a non-empty string")

        if not isinstance(arch.get("language_samples"), list):
            violations.append(f"{prefix}.language_samples must be a list")

        if not _is_non_empty_str(arch.get("llm_model")):
            violations.append(f"{prefix}.llm_model must be a non-empty string")

    if len(proportions) == len(archetypes):
        total = math.fsum(proportions)
        if abs(total - 1.0) > 0.01:
            violations.append(
                f"persona_panel.archetypes proportions sum to {total:.4f}, expected 1.0 +/- 0.01"
            )

    return violations


def validate_handoff(payload: Any) -> None:
    """
    Pure validator for MiroShark handoff payload per adapter-contract.md §2.
    Raises HandoffValidationError before any network call if any constraint fails.
    """
    if not isinstance(payload, dict):
        raise HandoffValidationError(["handoff payload must be a dict"])

    violations: List[str] = []
    required_keys = ("simulation_id", "reality_seed_md", "persona_panel", "variants", "config")
    for key in required_keys:
        if key not in payload:
            violations.append(f"missing required key '{key}'")

    if "simulation_id" in payload and not _is_non_empty_str(payload.get("simulation_id")):
        violations.append("simulation_id must be a non-empty string")

    if "reality_seed_md" in payload:
        seed = payload.get("reality_seed_md")
        if not _is_non_empty_str(seed):
            violations.append("reality_seed_md must be a non-empty string")
        elif len(seed) > 50000:
            violations.append("reality_seed_md must be <= 50000 chars")

    if "persona_panel" in payload:
        violations.extend(validate_panel(payload.get("persona_panel")))

    if "variants" in payload:
        variants = payload.get("variants")
        if not isinstance(variants, list) or len(variants) == 0:
            violations.append("variants must be a non-empty list")
        else:
            if len(variants) > 3:
                violations.append(f"variants count {len(variants)} exceeds max 3")
            for idx, variant in enumerate(variants):
                prefix = f"variants[{idx}]"
                if not isinstance(variant, dict):
                    violations.append(f"{prefix} must be a dict")
                    continue
                if not _is_non_empty_str(variant.get("variant_id")):
                    violations.append(f"{prefix}.variant_id must be a non-empty string")
                if not _is_non_empty_str(variant.get("label")):
                    violations.append(f"{prefix}.label must be a non-empty string")
                if not _is_non_empty_str(variant.get("seed_patch_md")):
                    violations.append(f"{prefix}.seed_patch_md must be a non-empty string")

    if "config" in payload:
        config = payload.get("config")
        if not isinstance(config, dict):
            violations.append("config must be a dict")
        else:
            agent_count = config.get("agent_count")
            if not _is_real_int(agent_count) or agent_count < 1 or agent_count > 150:
                violations.append("config.agent_count must be an integer in [1, 150]")

            rounds = config.get("rounds")
            if not _is_real_int(rounds) or rounds < 1 or rounds > 30:
                violations.append("config.rounds must be an integer in [1, 30]")

            if "early_stop_flat_rounds" in config:
                early_stop = config.get("early_stop_flat_rounds")
                if not _is_real_int(early_stop) or early_stop < 2 or (
                    _is_real_int(rounds) and early_stop >= rounds
                ):
                    violations.append(
                        "config.early_stop_flat_rounds must be an integer >= 2 and < config.rounds"
                    )

            if not _is_non_empty_str(config.get("model_alias")):
                violations.append("config.model_alias must be a non-empty string")
            if not _is_non_empty_str(config.get("litellm_virtual_key")):
                violations.append("config.litellm_virtual_key must be a non-empty string")

    if violations:
        raise HandoffValidationError(violations)


class MiroSharkAdapter(BaseAdapterClient):
    def __init__(
        self,
        token: str,
        base_url: str = "http://miroshark:5002",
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

    async def create_simulation(self, payload: Dict[str, Any]) -> dict:
        validate_handoff(payload)
        return await self._request("POST", "/simulations", json=payload)

    async def get_status(self, simulation_id: str) -> dict:
        return await self._request("GET", f"/simulations/{simulation_id}/status")

    async def get_results(self, simulation_id: str) -> dict:
        return await self._request("GET", f"/simulations/{simulation_id}/results")

    async def ask(
        self,
        simulation_id: str,
        run_id: str,
        agent_id: str,
        question: str,
    ) -> dict:
        return await self._request(
            "POST",
            f"/simulations/{simulation_id}/ask",
            json={"run_id": run_id, "agent_id": agent_id, "question": question},
        )


__all__ = [
    "HandoffValidationError",
    "MiroSharkAdapter",
    "validate_handoff",
    "validate_panel",
]
