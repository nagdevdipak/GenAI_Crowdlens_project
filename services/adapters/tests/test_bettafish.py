import json
from pathlib import Path
import httpx
import pytest
import respx

from adapters.bettafish import AdapterError, BettaFishAdapter, _strip_pii

FIXTURES_DIR = Path(__file__).parent / "fixtures"


@pytest.fixture
def fixtures_items():
    with open(FIXTURES_DIR / "collected_items.json") as f:
        return json.load(f)


@pytest.mark.asyncio
@respx.mock
async def test_start_collect_happy_path():
    respx.post("http://bettafish:5001/collect").respond(
        status_code=202,
        json={"job_id": "test-job-uuid", "status": "queued"},
    )

    adapter = BettaFishAdapter(token="secret-token", backoff_factor=0.01)
    payload = {
        "job_id": "test-job-uuid",
        "topic": "Test topic",
        "keywords": ["test"],
        "sources": ["reddit"],
        "region": "global",
        "languages": ["en"],
        "max_items_per_source": 100,
        "time_window_days": 30,
    }
    result = await adapter.start_collect(payload)
    assert result == {"job_id": "test-job-uuid", "status": "queued"}


@pytest.mark.asyncio
@respx.mock
async def test_get_status_happy_path():
    respx.get("http://bettafish:5001/collect/test-job-uuid/status").respond(
        status_code=200,
        json={
            "job_id": "test-job-uuid",
            "status": "running",
            "progress": {"reddit": {"collected": 50, "target": 100}},
            "error": None,
        },
    )

    adapter = BettaFishAdapter(token="secret-token")
    result = await adapter.get_status("test-job-uuid")
    assert result["status"] == "running"
    assert result["progress"]["reddit"]["collected"] == 50


@pytest.mark.asyncio
@respx.mock
async def test_get_items_strips_author(fixtures_items):
    respx.get("http://bettafish:5001/collect/test-job-uuid/items").respond(
        status_code=200,
        json=fixtures_items,
    )

    adapter = BettaFishAdapter(token="secret-token")
    data = await adapter.get_items("test-job-uuid")
    item = data["items"][0]

    assert "author" not in item
    assert "username" not in item
    assert "avatar" not in item
    assert "profile_url" not in item
    assert item["source"] == "reddit"
    assert item["url"] == "https://www.reddit.com/r/IndiaTech/comments/1abc2d3/nothing_phone_3_launch_price_thread/"


def test_strip_pii_removes_avatar_and_profile_urls():
    raw_item = {
        "item_id": "12345",
        "author": "john_doe",
        "avatar": "http://img.com/avatar.jpg",
        "user_profile_url": "http://reddit.com/u/john_doe",
        "author_url": "http://reddit.com/u/john_doe",
        "url": "https://reddit.com/r/test/comments/123",
        "text": "Hello world",
    }
    cleaned = _strip_pii(raw_item)
    assert "author" not in cleaned
    assert "avatar" not in cleaned
    assert "user_profile_url" not in cleaned
    assert "author_url" not in cleaned
    assert cleaned["url"] == "https://reddit.com/r/test/comments/123"
    assert cleaned["text"] == "Hello world"


def test_strip_pii_does_not_mutate_input():
    raw_item = {
        "item_id": "12345",
        "author": "jane_doe",
        "url": "https://reddit.com/r/test",
    }
    cleaned = _strip_pii(raw_item)
    assert "author" in raw_item
    assert "author" not in cleaned


@pytest.mark.asyncio
@respx.mock
async def test_retryable_error_retried_three_times():
    route = respx.get("http://bettafish:5001/collect/test-job/status")
    route.side_effect = [
        httpx.Response(500, json={"error": {"code": "UPSTREAM_FAILURE", "message": "fail 1", "retryable": True}}),
        httpx.Response(500, json={"error": {"code": "UPSTREAM_FAILURE", "message": "fail 2", "retryable": True}}),
        httpx.Response(200, json={"job_id": "test-job", "status": "running"}),
    ]

    adapter = BettaFishAdapter(token="token", backoff_factor=0.01)
    result = await adapter.get_status("test-job")
    assert result["status"] == "running"
    assert route.call_count == 3


@pytest.mark.asyncio
@respx.mock
async def test_non_retryable_error_raises_immediately():
    route = respx.get("http://bettafish:5001/collect/test-job/status").respond(
        status_code=400,
        json={"error": {"code": "INVALID_INPUT", "message": "invalid input parameters", "retryable": False}},
    )

    adapter = BettaFishAdapter(token="token", backoff_factor=0.01)
    with pytest.raises(AdapterError) as exc_info:
        await adapter.get_status("test-job")

    assert exc_info.value.code == "INVALID_INPUT"
    assert not exc_info.value.retryable
    assert route.call_count == 1


@pytest.mark.asyncio
@respx.mock
async def test_error_code_and_message_preserved():
    respx.get("http://bettafish:5001/collect/test-job/status").respond(
        status_code=429,
        json={"error": {"code": "RATE_LIMITED", "message": "Rate limit exceeded for Reddit API", "retryable": False}},
    )

    adapter = BettaFishAdapter(token="token", backoff_factor=0.01)
    with pytest.raises(AdapterError) as exc_info:
        await adapter.get_status("test-job")

    assert exc_info.value.code == "RATE_LIMITED"
    assert exc_info.value.message == "Rate limit exceeded for Reddit API"


@pytest.mark.asyncio
@respx.mock
async def test_transport_error_retried_then_raised():
    route = respx.get("http://bettafish:5001/collect/test-job/status")
    route.side_effect = httpx.ConnectError("Connection refused")

    adapter = BettaFishAdapter(token="token", backoff_factor=0.01, max_retries=3)
    with pytest.raises(AdapterError) as exc_info:
        await adapter.get_status("test-job")

    assert exc_info.value.code == "UPSTREAM_FAILURE"
    assert route.call_count == 3


@pytest.mark.asyncio
@respx.mock
async def test_internal_token_header_sent():
    route = respx.post("http://bettafish:5001/analyze/test-job").respond(
        status_code=202,
        json={"report_id": "rep-123", "status": "running"},
    )

    adapter = BettaFishAdapter(token="my-super-secret-token")
    await adapter.start_analyze("test-job")

    assert route.call_count == 1
    request = route.calls[0].request
    assert request.headers.get("X-Internal-Token") == "my-super-secret-token"
