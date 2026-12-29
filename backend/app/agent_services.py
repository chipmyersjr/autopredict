"""Local inference and Brave research boundaries, without application retries."""

from contextlib import asynccontextmanager
from dataclasses import dataclass
from urllib.parse import urlsplit
import re

import httpx

from app.settings import Settings
from app.monitor import Operation, model_request_hook, model_response_hook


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
        event_hooks={"request": [model_request_hook], "response": [model_response_hook]},
    )
    # Some SDK releases populate Authorization from OLLAMA_API_KEY even when
    # headers were supplied. This dedicated client's requests never use it.
    client._client.headers.pop("authorization", None)
    client._autopredict_monitor_hooks = True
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


def validate_research(query, purpose):
    if not isinstance(query, str) or not query.strip() or len(query) > 500 or len(query.split()) > 75:
        raise ResearchFailure("Invalid research query")
    if not isinstance(purpose, str) or not purpose.strip() or len(purpose) > 160:
        raise ResearchFailure("Invalid research purpose")


def redact_evidence(value):
    # Do not persist credentials embedded in queries, labels or URLs.
    value = re.sub(r"(?i)(https?://)[^/\s@]+@", r"\1[redacted]@", value)
    value = re.sub(r"(?i)(bearer\s+)[^\s]+", r"\1[redacted]", value)
    return re.sub(r"(?i)((?:api[_-]?key|token|password|secret|authorization)\s*[=:]\s*)[^\s&]+", r"\1[redacted]", value)


def permitted_metadata(results):
    # Retention rights for the deployed Brave subscription are unverified.
    # Never store titles/snippets. Remove URL query/fragment and user info.
    rows = []
    for result in results[:5]:
        parsed = urlsplit(result.url)
        rows.append({"url": redact_evidence(f"{parsed.scheme}://{parsed.netloc}{parsed.path}")[:2048]})
    return rows


class BraveSearch:
    def __init__(self, client, key, reserve, *, recorder=None):
        self.client = client
        self.key = key
        self.reserve = reserve
        self.recorder = recorder

    async def web_search(self, query: str, purpose: str = "General research") -> list[SearchResult]:
        validate_research(query, purpose)
        if not self.key.get_secret_value().strip():
            raise StopRunResearch("Brave Search API key is missing.")
        secret = self.key.get_secret_value()
        trace = self.recorder.reserve(query.strip().replace(secret, "[redacted]")[:500],
            purpose.strip().replace(secret, "[redacted]")[:160]) if self.recorder else self.reserve()
        if self.recorder:
            self.recorder.dispatch(trace)
        operation = Operation("web_search", tool="web_search")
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
            rows = response.json()["web"]["results"]
            if not isinstance(rows, list):
                raise ResearchFailure("Research unavailable")
            if not rows:
                operation.finish("empty")
                if self.recorder:
                    self.recorder.finish(trace, "empty", [])
                return []
            results = normalize_results(rows)
            operation.finish("successful")
            if self.recorder:
                self.recorder.finish(trace, "successful", [
                    SearchResult("", r.url.replace(secret, "[redacted]"), "") for r in results])
            return results
        except (StopRunResearch, ResearchFailure):
            operation.finish("failed")
            if self.recorder:
                self.recorder.finish(trace, "failed", [])
            raise
        except (httpx.HTTPError, ValueError, TypeError, KeyError):
            operation.finish("failed")
            if self.recorder:
                self.recorder.finish(trace, "failed", [])
            raise ResearchFailure("Research unavailable") from None
