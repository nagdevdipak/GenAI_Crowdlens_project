import copy
import httpx
import pytest
import respx

from adapters import AdapterError, HandoffValidationError, MiroSharkAdapter, validate_handoff


def _valid_handoff() -> dict:
    return {
        "simulation_id": "c92d4e18-7b3a-4f60-9d21-5a8c0e6b2f47",
        "reality_seed_md": "# Reality seed\n\n- Price ₹34,999 [item1]",
        "persona_panel": {
            "archetypes": [
                {
                    "name": "Value-conscious student",
                    "proportion": 0.40,
                    "stance": "skeptical",
                    "description": "Students comparing against Pixel a-series.",
                    "language_samples": ["Hard pass at 35k [item1]"],
                    "llm_model": "swarm-model",
                },
                {
                    "name": "Design-led early adopter",
                    "proportion": 0.25,
                    "stance": "supportive",
                    "description": "Values industrial design.",
                    "language_samples": ["Design is genuinely distinct [item2]"],
                    "llm_model": "swarm-model",
                },
                {
                    "name": "Pragmatic upgrader",
                    "proportion": 0.35,
                    "stance": "neutral",
                    "description": "Waits for camera reviews.",
                    "language_samples": ["Waiting for camera reviews [item1]"],
                    "llm_model": "swarm-model",
                },
            ]
        },
        "variants": [
            {
                "variant_id": "e51f7a20-4c6d-4b8e-a390-1d7f2c5e8b64",
                "label": "Price ₹29,999",
                "seed_patch_md": "The launch price is ₹29,999.",
            }
        ],
        "config": {
            "agent_count": 120,
            "rounds": 18,
            "early_stop_flat_rounds": 3,
            "model_alias": "swarm-model",
            "litellm_virtual_key": "sk-litellm-proj-test",
        },
    }


def test_validate_rejects_agent_count_151():
    payload = _valid_handoff()
    payload["config"]["agent_count"] = 151
    with pytest.raises(HandoffValidationError) as exc_info:
        validate_handoff(payload)
    assert any("agent_count" in v for v in exc_info.value.violations)


def test_validate_accepts_150():
    payload = _valid_handoff()
    payload["config"]["agent_count"] = 150
    validate_handoff(payload)


def test_validate_rejects_rounds_31():
    payload = _valid_handoff()
    payload["config"]["rounds"] = 31
    with pytest.raises(HandoffValidationError) as exc_info:
        validate_handoff(payload)
    assert any("rounds" in v for v in exc_info.value.violations)


def test_validate_accepts_30():
    payload = _valid_handoff()
    payload["config"]["rounds"] = 30
    validate_handoff(payload)


def test_validate_rejects_four_variants():
    payload = _valid_handoff()
    base = payload["variants"][0]
    payload["variants"] = [
        {**base, "variant_id": f"v-{i}", "label": f"Variant {i}"}
        for i in range(4)
    ]
    with pytest.raises(HandoffValidationError) as exc_info:
        validate_handoff(payload)
    assert any("variants" in v for v in exc_info.value.violations)


def test_validate_rejects_proportions_sum_1_05():
    payload = _valid_handoff()
    payload["persona_panel"]["archetypes"][0]["proportion"] = 0.45
    with pytest.raises(HandoffValidationError) as exc_info:
        validate_handoff(payload)
    assert any("proportions" in v for v in exc_info.value.violations)


def test_validate_accepts_proportions_sum_0_995():
    payload = _valid_handoff()
    payload["persona_panel"]["archetypes"][0]["proportion"] = 0.395
    validate_handoff(payload)


def test_validate_accepts_three_thirds_rounding_and_low_confidence_flag():
    payload = _valid_handoff()
    for arch in payload["persona_panel"]["archetypes"]:
        arch["proportion"] = 0.333
    payload["low_confidence_panel"] = True
    validate_handoff(payload)


def test_validate_rejects_empty_archetypes():
    payload = _valid_handoff()
    payload["persona_panel"]["archetypes"] = []
    with pytest.raises(HandoffValidationError):
        validate_handoff(payload)


def test_validate_rejects_missing_config_key():
    payload = _valid_handoff()
    del payload["config"]
    with pytest.raises(HandoffValidationError) as exc_info:
        validate_handoff(payload)
    assert any("config" in v for v in exc_info.value.violations)


@pytest.mark.asyncio
@respx.mock
async def test_create_simulation_invalid_payload_makes_no_http_call():
    route = respx.post("http://miroshark:5002/simulations").mock(
        return_value=httpx.Response(202, json={"simulation_id": "x", "run_ids": []})
    )
    adapter = MiroSharkAdapter(token="secret-token")
    bad_payload = copy.deepcopy(_valid_handoff())
    bad_payload["config"]["agent_count"] = 200

    with pytest.raises(HandoffValidationError):
        await adapter.create_simulation(bad_payload)

    assert route.call_count == 0


@pytest.mark.asyncio
@respx.mock
async def test_create_simulation_parses_run_ids():
    payload = _valid_handoff()
    route = respx.post("http://miroshark:5002/simulations").mock(
        return_value=httpx.Response(
            202,
            json={
                "simulation_id": payload["simulation_id"],
                "run_ids": ["run-1111"],
            },
        )
    )
    adapter = MiroSharkAdapter(token="secret-token")
    res = await adapter.create_simulation(payload)

    assert route.called
    assert route.calls.last.request.headers["X-Internal-Token"] == "secret-token"
    assert res == {"simulation_id": payload["simulation_id"], "run_ids": ["run-1111"]}


@pytest.mark.asyncio
@respx.mock
async def test_get_results_parses_runs_shape():
    sim_id = "c92d4e18-7b3a-4f60-9d21-5a8c0e6b2f47"
    body = {
        "simulation_id": sim_id,
        "runs": [
            {
                "run_id": "run-1",
                "variant_id": "var-1",
                "final_sentiment": {"positive": 0.5, "neutral": 0.2, "negative": 0.3},
                "stance_by_archetype": [
                    {"archetype": "Value-conscious student", "support": 0.6, "oppose": 0.3, "neutral": 0.1}
                ],
                "top_objections": [
                    {"theme": "camera unproven", "quote_refs": ["agent_017:12:post_0084"]}
                ],
                "narratives": [{"label": "value-for-money", "momentum": "rising"}],
            }
        ],
    }
    respx.get(f"http://miroshark:5002/simulations/{sim_id}/results").mock(
        return_value=httpx.Response(200, json=body)
    )
    adapter = MiroSharkAdapter(token="secret-token")
    res = await adapter.get_results(sim_id)
    assert res == body


@pytest.mark.asyncio
@respx.mock
async def test_ask_response_has_simulated_true():
    sim_id = "c92d4e18-7b3a-4f60-9d21-5a8c0e6b2f47"
    respx.post(f"http://miroshark:5002/simulations/{sim_id}/ask").mock(
        return_value=httpx.Response(
            200,
            json={
                "answer": "At 34,999 the camera feels unproven.",
                "simulated": True,
                "run_id": "run-1",
                "round_context": [3, 7],
            },
        )
    )
    adapter = MiroSharkAdapter(token="secret-token")
    res = await adapter.ask(sim_id, "run-1", "agent_017", "Why did you oppose?")
    assert res["simulated"] is True
    assert res["run_id"] == "run-1"
    assert res["round_context"] == [3, 7]


@pytest.mark.asyncio
@respx.mock
async def test_error_envelope_mapped_to_adapter_error():
    sim_id = "unknown-sim"
    route = respx.get(f"http://miroshark:5002/simulations/{sim_id}/status").mock(
        return_value=httpx.Response(
            404,
            json={
                "error": {
                    "code": "NOT_FOUND",
                    "message": "Simulation unknown-sim not found",
                    "retryable": False,
                }
            },
        )
    )
    adapter = MiroSharkAdapter(token="secret-token", backoff_factor=0.01)
    with pytest.raises(AdapterError) as exc_info:
        await adapter.get_status(sim_id)

    assert route.call_count == 1
    assert exc_info.value.code == "NOT_FOUND"
    assert exc_info.value.message == "Simulation unknown-sim not found"
    assert exc_info.value.retryable is False
