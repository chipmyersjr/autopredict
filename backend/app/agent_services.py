"""Local inference and Brave research boundaries, without application retries."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

from app.settings import Settings


class ResearchFailure(Exception):
    """Safe public classification; never include provider response details."""


@asynccontextmanager
async def local_model_client(settings: Settings, *, transport=None):
    from ollama import AsyncClient

    # Override SDK environment-key injection, disable proxy/netrc discovery and
    # HTTP transport retries. No model pull or hosted fallback is performed.
    client = AsyncClient(
        host=settings.ollama_host,
        headers={"Authorization": ""},
        timeout=httpx.Timeout(180, connect=10),
        trust_env=False,
        follow_redirects=False,
        transport=transport or httpx.AsyncHTTPTransport(retries=0),
    )
    # Some SDK releases populate Authorization from OLLAMA_API_KEY even when
    # headers were supplied. This dedicated client's requests never use it.
    client._client.headers.pop("authorization", None)
    try:
        yield client
    finally:
        await client._client.aclose()


@dataclass(frozen=True)
class SearchResult:
    title: str
    url: str
    snippet: str


def normalize_results(rows) -> list[SearchResult]:
    results = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        title, url, body = (row.get(key) for key in ("title", "url", "description"))
        if not all(isinstance(value, str) and value.strip() for value in (title, url, body)):
            continue
        url = url.strip()
        try:
            parsed = urlsplit(url)
            valid = parsed.scheme in {"http", "https"} and parsed.hostname and not parsed.username and not parsed.password
        except ValueError:
            valid = False
        if not valid or len(url) > 2048:
            continue
        results.append(SearchResult(title.strip()[:200], url, body.strip()[:1000]))
        if len(results) == 5:
            break
    if not results:
        raise ResearchFailure("Research unavailable")
    return results


class StopRunResearch(Exception):
    """Only fixed, public explanations may be persisted on a Run."""


class GameSearchLimit(Exception):
    """Finish the game using evidence already collected."""


class BraveSearch:
    def __init__(self, client, key, reserve):
        self.client = client
        self.key = key
        self.reserve = reserve

    async def web_search(self, query: str) -> list[SearchResult]:
        if not isinstance(query, str) or not query.strip() or len(query) > 500 or len(query.split()) > 75:
            raise ResearchFailure("Invalid research query")
        if not self.key.get_secret_value().strip():
            raise StopRunResearch("Brave Search API key is missing.")
        self.reserve()
        try:
            response = await self.client.get(
                "https://api.search.brave.com/res/v1/web/search",
                headers={"X-Subscription-Token": self.key.get_secret_value()},
                params={"q": query.strip(), "count": 5, "text_decorations": "false"},
            )
            if response.is_error:
                try:
                    code = response.json()["error"]["code"]
                except (ValueError, KeyError, TypeError):
                    code = None
                if code == "QUOTA_LIMITED" or response.status_code == 402:
                    raise StopRunResearch("Brave Search quota is exhausted.")
                if response.status_code in (401, 403) or code in ("SUBSCRIPTION_TOKEN_INVALID", "SUBSCRIPTION_TOKEN_NOT_FOUND"):
                    raise StopRunResearch("Brave Search rejected the API key or plan.")
                if response.status_code == 429:
                    raise StopRunResearch("Brave Search rate limit reached.")
            response.raise_for_status()
            return normalize_results(response.json()["web"]["results"])
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            raise ResearchFailure("Research unavailable") from None
