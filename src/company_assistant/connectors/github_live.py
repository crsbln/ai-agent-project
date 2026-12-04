"""Read-only connector for one live GitHub repository, with a local fallback.

Design choices (see deliverables/DECISIONS.md):

- Only ``GET /repos/{owner}/{repo}/issues`` is called. Pull requests are dropped.
- Only the fields the product needs are kept: number, title, body (truncated),
  state, author, assignees, labels, update time and the issue URL.
- The stable source ID is derived from the repository name and the issue number,
  never from the title, so a renamed issue keeps its citation.
- API access is not employee access: live issues are visible to Engineering
  only, whatever the token could read.
- The token (optional for public repositories) is sent only in the HTTP header.
  It never enters a document, a prompt, a trace or an error message.
- Any failure returns a controlled ``local_fallback`` state with no live records,
  so the assistant can say "live source unavailable" instead of inventing data.
"""

import json
import re
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Literal

import httpx
from pydantic import BaseModel, Field

from company_assistant.models import CompanyDocument, EmployeeRole

GITHUB_API = "https://api.github.com"
LIVE_ALLOWED_ROLES: frozenset[EmployeeRole] = frozenset({"engineering"})
REPOSITORY_PATTERN = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
MAX_PAGES = 3
PER_PAGE = 50
BODY_LIMIT = 1200

LiveStatus = Literal["live", "live_cached", "local_fallback", "disabled"]


class LiveGitHubResult(BaseModel):
    """Outcome of one synchronization attempt, shown in the status panel."""

    status: LiveStatus
    repository: str | None = None
    documents: list[CompanyDocument] = Field(default_factory=list)
    fetched_at: datetime | None = None
    error: str | None = None
    requests_made: int = 0

    @property
    def label(self) -> str:
        if self.status in {"live", "live_cached"}:
            age = ""
            if self.fetched_at:
                minutes = int((datetime.now(UTC) - self.fetched_at).total_seconds() // 60)
                age = f", fetched {minutes} min ago"
            return f"Live: {self.repository} ({len(self.documents)} issues{age})"
        if self.status == "disabled":
            return "Live source not configured: local export only"
        return f"Live source unavailable ({self.error}): local export only"


def live_source_id(repository: str, number: int) -> str:
    """Stable ID from repository name and issue number (not the title)."""

    repo_name = repository.split("/")[-1]
    slug = re.sub(r"[^A-Z0-9]+", "-", repo_name.upper()).strip("-")
    return f"GHLIVE-{slug}-{number}"


def _clean_body(body: str | None) -> str:
    text = re.sub(r"<!--.*?-->", " ", body or "", flags=re.DOTALL)
    text = " ".join(text.split())
    return text[:BODY_LIMIT] + ("..." if len(text) > BODY_LIMIT else "")


def normalize_live_issue(raw: dict, repository: str) -> CompanyDocument:
    """Map one GitHub REST issue onto the shared CompanyDocument contract."""

    number = int(raw["number"])
    labels = [label["name"] for label in raw.get("labels", []) if "name" in label]
    assignees = [person["login"] for person in raw.get("assignees", []) or []]
    state = str(raw.get("state", "unknown"))
    details = (
        f"State: {state}\nLabels: {', '.join(labels) or 'none'}\n"
        f"Assignees: {', '.join(assignees) or 'Unassigned'}\n"
        f"Repository: {repository} (live, read-only)\n\n{_clean_body(raw.get('body'))}"
    )
    return CompanyDocument(
        source_id=live_source_id(repository, number),
        source_type="github",
        title=f"{repository}#{number}: {raw.get('title', 'Untitled issue')}",
        content=details,
        source_path=str(raw.get("html_url", f"https://github.com/{repository}/issues/{number}")),
        allowed_roles=LIVE_ALLOWED_ROLES,
        confidentiality="internal",
        author=(raw.get("user") or {}).get("login"),
        occurred_at=datetime.fromisoformat(str(raw["updated_at"]).replace("Z", "+00:00")),
        metadata={
            "number": number,
            "state": state,
            "labels": ", ".join(labels),
            "assignees": ", ".join(assignees),
            "url": raw.get("html_url"),
            "repository": repository,
            "live": True,
        },
    )


def _next_link(link_header: str | None) -> str | None:
    if not link_header:
        return None
    for part in link_header.split(","):
        if 'rel="next"' in part:
            return part[part.find("<") + 1 : part.find(">")]
    return None


def fetch_live_issues(
    repository: str,
    token: str = "",
    max_issues: int = 40,
    client: httpx.Client | None = None,
) -> LiveGitHubResult:
    """Fetch recently updated open issues; never raises, never leaks the token."""

    if not repository:
        return LiveGitHubResult(status="disabled")
    if not REPOSITORY_PATTERN.match(repository):
        return LiveGitHubResult(
            status="local_fallback", repository=repository, error="invalid repository name"
        )

    headers = {
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "northstar-assistant-prototype",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    url: str | None = (
        f"{GITHUB_API}/repos/{repository}/issues"
        f"?state=open&sort=updated&direction=desc&per_page={PER_PAGE}"
    )
    owns_client = client is None
    http = client or httpx.Client(timeout=10.0)
    documents: list[CompanyDocument] = []
    requests_made = 0
    try:
        while url and requests_made < MAX_PAGES and len(documents) < max_issues:
            response = http.get(url, headers=headers)
            requests_made += 1
            if response.status_code == 403 and response.headers.get(
                "x-ratelimit-remaining"
            ) == "0":
                return LiveGitHubResult(
                    status="local_fallback",
                    repository=repository,
                    error="GitHub rate limit reached",
                    requests_made=requests_made,
                )
            if response.status_code != 200:
                return LiveGitHubResult(
                    status="local_fallback",
                    repository=repository,
                    error=f"GitHub API returned HTTP {response.status_code}",
                    requests_made=requests_made,
                )
            for raw in response.json():
                if "pull_request" in raw:
                    continue
                documents.append(normalize_live_issue(raw, repository))
                if len(documents) >= max_issues:
                    break
            url = _next_link(response.headers.get("link"))
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as error:
        return LiveGitHubResult(
            status="local_fallback",
            repository=repository,
            error=f"{type(error).__name__} while contacting GitHub",
            requests_made=requests_made,
        )
    finally:
        if owns_client:
            http.close()
    return LiveGitHubResult(
        status="live",
        repository=repository,
        documents=documents,
        fetched_at=datetime.now(UTC),
        requests_made=requests_made,
    )


def load_live_issues_cached(
    repository: str,
    token: str,
    cache_path: Path,
    cache_minutes: int = 15,
    max_issues: int = 40,
    force: bool = False,
    client: httpx.Client | None = None,
) -> LiveGitHubResult:
    """Reuse a recent successful fetch to stay far below GitHub's rate limits.

    Unauthenticated calls allow 60 requests per hour. One sync costs at most
    three requests, and the cache means a page reload costs none.
    """

    if not repository:
        return LiveGitHubResult(status="disabled")
    if not force and cache_path.exists():
        try:
            cached = LiveGitHubResult.model_validate_json(cache_path.read_text("utf-8"))
            fresh = cached.fetched_at and datetime.now(UTC) - cached.fetched_at < timedelta(
                minutes=cache_minutes
            )
            if cached.repository == repository and cached.status == "live" and fresh:
                return cached.model_copy(update={"status": "live_cached", "requests_made": 0})
        except (ValueError, OSError):
            pass  # A broken cache is ignored and replaced by a fresh fetch.
    result = fetch_live_issues(repository, token, max_issues=max_issues, client=client)
    if result.status == "live":
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(result.model_dump(mode="json")), encoding="utf-8")
        tmp.replace(cache_path)
    return result
