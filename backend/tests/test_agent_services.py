import asyncio
from concurrent.futures import ThreadPoolExecutor

import httpx
import pytest

from app.agent_profiles import load_profile
from app.agent_services import BraveSearch, ResearchFailure, StopRunResearch, local_model_client
from app.settings import Settings


def test_profiles_are_server_owned():
    assert "quarterback" in load_profile("FootballAnalysisExpert")
    for name in ("../settings.py", "/etc/passwd", "FootballAnalysisExpert.md", "unknown"):
        with pytest.raises(ValueError, match="Unknown"):
            load_profile(name)


def test_brave_request_and_normalization():
    reservations = []
    def respond(request):
        assert request.url.host == "api.search.brave.com"
        assert request.url.params["q"] == "query" and request.url.params["count"] == "5"
        assert request.headers["X-Subscription-Token"] == "fixture"
        rows = [{"title": "bad", "url": "file:///tmp/private", "description": "x"}] + [
            {"title": "T" * 250, "url": "https://example.test", "description": "b" * 1200}
        ] * 8
        return httpx.Response(200, json={"web": {"results": rows}})
    async def run():
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            key = Settings(_env_file=None, brave_search_api_key="fixture").brave_search_api_key
            search = BraveSearch(client, key, lambda: reservations.append(1))
            results = await search.web_search(" query ")
            assert len(results) == 5 and len(results[0].snippet) == 1000 and len(results[0].title) == 200
            with pytest.raises(ResearchFailure):
                await search.web_search("")
    asyncio.run(run())
    assert reservations == [1]


@pytest.mark.parametrize("status,code,error", [
    (401, "", StopRunResearch), (422, "SUBSCRIPTION_TOKEN_INVALID", StopRunResearch),
    (429, "QUOTA_LIMITED", StopRunResearch), (429, "RATE_LIMITED", StopRunResearch),
    (500, "", ResearchFailure), (200, "", ResearchFailure),
])
def test_brave_errors(status, code, error):
    async def run():
        response = httpx.Response(status, json={"error": {"code": code}})
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: response)) as client:
            key = Settings(_env_file=None, brave_search_api_key="fixture").brave_search_api_key
            with pytest.raises(error):
                await BraveSearch(client, key, lambda: None).web_search("football")
    asyncio.run(run())


def test_native_local_chat_is_keyless_and_closes(monkeypatch):
    monkeypatch.setenv("OLLAMA_API_KEY", "unrelated-secret")
    monkeypatch.setenv("CFBD_API_KEY", "private-cfbd")
    requests = []

    def respond(request):
        requests.append(request)
        return httpx.Response(200, json={"model": "fixture", "message": {"role": "assistant", "content": "ok"}, "done": True})

    async def run():
        settings = Settings(_env_file=None, ollama_host="http://fixture:11434", ollama_model="fixture")
        async with local_model_client(settings, transport=httpx.MockTransport(respond)) as client:
            result = await client.chat(model=settings.ollama_model, messages=[{"role": "user", "content": "test"}])
            assert result.message.content == "ok"
            assert client._client.timeout.connect == 10
            assert client._client.timeout.read == 180
        assert client._client.is_closed
    asyncio.run(run())
    assert len(requests) == 1
    assert str(requests[0].url) == "http://fixture:11434/api/chat"
    assert not requests[0].headers.get("authorization")
    assert "secret" not in str(requests[0].headers)


def test_concurrent_agent_seed_preserves_existing(migrated_database):
    from sqlalchemy.orm import Session
    from app.models import Strategy
    from app.seed_strategy import AGENT_STRATEGY_ID, seed_agent_strategy

    engine, _ = migrated_database
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(lambda _: seed_agent_strategy(engine), range(2))) == [False, True]
    with Session(engine) as session:
        record = session.get(Strategy, AGENT_STRATEGY_ID)
        assert record.config == {"profile": "FootballAnalysisExpert"}
        record.name = "Preserved"
        record.is_active = False
        session.commit()
    assert seed_agent_strategy(engine) is False
    with Session(engine) as session:
        record = session.get(Strategy, AGENT_STRATEGY_ID)
        assert record.name == "Preserved"
        assert record.is_active is False
