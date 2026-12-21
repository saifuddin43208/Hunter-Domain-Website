"""Private GitHub storage adapter for Hunter Domain project assets.

The configured repository must be private. All public delivery is proxied by
Wispbyte using the server-side token; the website never receives a raw asset URL.

Configuration is resolved in ONE place (``load_storage_config``) and is used by
uploads, release creation, logo lookup and downloads, so they can never point at
different repositories or branches.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from urllib.parse import quote, urlencode, urlparse

import aiohttp

# Existing variable names, in priority order. The *_STORAGE_* names win.
REPOSITORY_ENV_NAMES = ("GITHUB_STORAGE_REPOSITORY", "GITHUB_REPOSITORY")
BRANCH_ENV_NAMES = ("GITHUB_STORAGE_BRANCH", "GITHUB_BRANCH")
TOKEN_ENV_NAME = "GITHUB_TOKEN"
REPOSITORY_PATTERN = re.compile(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+")


class GitHubStorageError(RuntimeError):
    """A safe, user-displayable GitHub storage error (never includes secrets)."""


@dataclass(frozen=True)
class StorageConfig:
    """Resolved private-storage settings. ``token`` is never printed or logged."""
    token: str = field(default="", repr=False)
    repository: str = ""
    repository_env: str = REPOSITORY_ENV_NAMES[0]
    branch: str = ""
    branch_env: str = BRANCH_ENV_NAMES[0]
    shadowed_repository_env: str = ""  # a lower-priority variable that is set but ignored

    @property
    def owner(self) -> str:
        return self.repository.split("/", 1)[0] if "/" in self.repository else ""

    @property
    def repo(self) -> str:
        return self.repository.split("/", 1)[1] if "/" in self.repository else ""

    def problem(self) -> str:
        """Return a configuration problem description, or an empty string."""
        if not self.token:
            return f"GitHub storage is not configured. Add {TOKEN_ENV_NAME} to the Wispbyte environment."
        if not REPOSITORY_PATTERN.fullmatch(self.repository):
            return (
                f"GitHub storage repository is missing or invalid. Set {REPOSITORY_ENV_NAMES[0]} "
                "to the private storage repository in owner/repository format."
            )
        return ""


def _first_env(names: tuple[str, ...]) -> tuple[str, str]:
    for name in names:
        value = (os.getenv(name, "") or "").strip()
        if value:
            return value, name
    return "", names[0]


def load_storage_config(token: str | None = None, repository: str | None = None,
                        branch: str | None = None) -> StorageConfig:
    """Single source of truth for upload, release, lookup and download handlers."""
    token_value = token if token is not None else os.getenv(TOKEN_ENV_NAME, "")
    repo_value, repo_env = (repository.strip(), REPOSITORY_ENV_NAMES[0]) if repository is not None \
        else _first_env(REPOSITORY_ENV_NAMES)
    branch_value, branch_env = (branch.strip(), BRANCH_ENV_NAMES[0]) if branch is not None \
        else _first_env(BRANCH_ENV_NAMES)
    shadowed = ""
    if repository is None and repo_env == REPOSITORY_ENV_NAMES[0]:
        other = (os.getenv(REPOSITORY_ENV_NAMES[1], "") or "").strip()
        if other and other.casefold() != repo_value.casefold():
            shadowed = REPOSITORY_ENV_NAMES[1]
    return StorageConfig(
        token=(token_value or "").strip(), repository=repo_value, repository_env=repo_env,
        branch=branch_value, branch_env=branch_env, shadowed_repository_env=shadowed,
    )


def _token_kind(token: str) -> str:
    if token.startswith("github_pat_"):
        return "fine-grained personal access token"
    if token.startswith("ghp_"):
        return "classic personal access token"
    if token.startswith(("ghs_", "ghu_")):
        return "GitHub App token"
    if token.startswith("gho_"):
        return "OAuth token"
    return "token of unrecognised format"


class GitHubReleaseStorage:
    API_BASE = "https://api.github.com"
    API_VERSION = "2026-03-10"
    # Wispbyte connections to api.github.com can be slow to establish. Keep
    # release uploads long-running, but allow more time for API connection setup.
    UPLOAD_TIMEOUT = aiohttp.ClientTimeout(total=1200, sock_connect=60, sock_read=900)
    API_TIMEOUT = aiohttp.ClientTimeout(total=120, sock_connect=45, sock_read=90)
    ACCESS_CACHE_SECONDS = 60
    _access_cache: dict[tuple[str, str, str], float] = {}

    def __init__(self, token: str | None = None, repository: str | None = None,
                 branch: str | None = None):
        config = load_storage_config(token, repository, branch)
        self.config = config
        self.token = config.token
        self.repository = config.repository
        self.repository_env_name = config.repository_env
        self.branch = config.branch
        problem = config.problem()
        if problem:
            raise GitHubStorageError(problem)
        self.owner, self.repo = self.repository.split("/", 1)
        self._repo_checked = False
        self.private = False

    @property
    def _headers(self) -> dict[str, str]:
        return {
            "Accept": "application/vnd.github+json",
            "Authorization": f"Bearer {self.token}",
            "X-GitHub-Api-Version": self.API_VERSION,
            "User-Agent": "Hunter-Domain-Website",
        }

    def _repo_url(self, suffix: str = "") -> str:
        return f"{self.API_BASE}/repos/{self.owner}/{self.repo}{suffix}"

    def _redact(self, text: str) -> str:
        return text.replace(self.token, "[token]") if self.token else text

    def _cache_key(self) -> tuple[str, str, str]:
        return (hashlib.sha256(self.token.encode()).hexdigest()[:16], self.repository.casefold(), self.branch)

    def _api_message(self, status: int, payload: object, *, method: str = "", url: str = "",
                     headers: dict | None = None) -> str:
        headers = headers or {}
        path = urlparse(url).path if url else ""
        repo_path = f"/repos/{self.owner}/{self.repo}"
        message = payload.get("message") if isinstance(payload, dict) else ""
        message = self._redact(message.replace("\n", " ")[:180]) if isinstance(message, str) else ""

        if status == 404:
            if path.rstrip("/") == repo_path:
                return (
                    f"GitHub cannot access storage repository '{self.repository}'. Check the "
                    f"{self.repository_env_name} value and confirm {TOKEN_ENV_NAME} has access to that repository. "
                    "GitHub returns 404 (not 403) for private repositories that the token cannot access."
                )
            if "/branches/" in path:
                return (
                    f"GitHub could not find branch '{self.branch}' in storage repository '{self.repository}'. "
                    f"Set {BRANCH_ENV_NAMES[0]} to an existing branch, or leave it empty to use the repository default. "
                    "A repository with no commits has no branch: add a README first."
                )
            if path.endswith("/releases") and method.upper() == "POST":
                return (
                    "GitHub found the storage repository but refused release creation (HTTP 404). "
                    "Confirm the token has push access and repository Contents: Read and write permission. "
                    "If the target branch introduces changes under .github/workflows compared with the default branch, "
                    "the token also needs Workflows: Read and write."
                )
            if "/contents/" in path:
                return (
                    f"GitHub could not access the storage file path in '{self.repository}'. "
                    "Check repository access, branch name, and Contents: Read and write permission."
                )
            if "uploads.github.com" in url:
                return "GitHub could not find the release asset upload target. Retry after checking the repository and release permissions."
            return f"GitHub returned HTTP 404 for a resource in storage repository '{self.repository}'."

        if status == 401:
            return (
                f"GitHub rejected {TOKEN_ENV_NAME} (HTTP 401 Bad credentials). The token is invalid, expired or revoked. "
                f"Create a new token for '{self.owner}' with access to '{self.repo}' (Contents: Read and write), "
                f"update {TOKEN_ENV_NAME} in Wispbyte and restart the bot."
            )
        if status == 403:
            if headers.get("x-github-sso"):
                return (
                    f"GitHub returned HTTP 403: {TOKEN_ENV_NAME} must be authorized for SAML SSO by the "
                    f"'{self.owner}' organization (Settings > Developer settings > Tokens > Configure SSO)."
                )
            if headers.get("x-ratelimit-remaining") == "0" or "rate limit" in message.lower():
                return "GitHub returned HTTP 403: API rate limit reached. Wait a few minutes and retry."
            if "not accessible by" in message.lower():
                return (
                    f"GitHub returned HTTP 403: the token lacks a required permission ({message}). "
                    f"Grant Contents: Read and write on '{self.repository}' and update {TOKEN_ENV_NAME} in Wispbyte."
                )
            detail = f" GitHub says: {message}" if message else ""
            return (
                f"GitHub API returned HTTP 403. Check that {TOKEN_ENV_NAME} is not expired, is selected for "
                f"'{self.repository}', has Contents: Read and write permission, and (for organizations) is approved/SSO-authorized.{detail}"
            )
        if message:
            return f"GitHub API returned HTTP {status}: {message}"
        return f"GitHub API returned HTTP {status}. Check the backend logs and token permissions."

    async def _request_raw(self, method: str, url: str, *, json_body: dict | None = None,
                           params: dict | None = None) -> tuple[int, dict, object]:
        """Return (status, lower-cased response headers, parsed JSON). Never raises on HTTP status."""
        # Retry only idempotent reads. Retrying release creation (POST) or
        # content writes (PUT) after a timeout could create duplicate releases
        # or produce an uncertain commit state.
        retryable = method.upper() in {"GET", "HEAD"}
        attempts = 3 if retryable else 1
        last_error = None

        for attempt in range(attempts):
            try:
                async with aiohttp.ClientSession(timeout=self.API_TIMEOUT) as session:
                    async with session.request(method, url, headers=self._headers,
                                               json=json_body, params=params) as response:
                        raw = await response.read()
                        try:
                            payload = json.loads(raw.decode("utf-8")) if raw else {}
                        except (UnicodeDecodeError, ValueError):
                            payload = {}
                        return response.status, {k.lower(): v for k, v in response.headers.items()}, payload
            except (aiohttp.ClientError, TimeoutError) as exc:
                last_error = exc
                if attempt + 1 >= attempts:
                    break
                # Short exponential backoff for transient DNS/connectivity
                # failures. No credentials or request bodies are logged.
                await asyncio.sleep(1.5 * (2 ** attempt))

        host = urlparse(url).hostname or "GitHub"
        raise GitHubStorageError(
            f"Could not connect to {host} after {attempts} attempt(s) "
            f"({type(last_error).__name__}). Check Wispbyte outbound HTTPS/DNS connectivity "
            "and retry. No release file was confirmed uploaded."
        ) from last_error

    async def _request_json(self, method: str, url: str, *, expected: tuple[int, ...] = (200,),
                            json_body: dict | None = None, params: dict | None = None,
                            allow_404: bool = False) -> dict | list | None:
        status, headers, payload = await self._request_raw(method, url, json_body=json_body, params=params)
        if allow_404 and status == 404:
            return None
        if status not in expected:
            raise GitHubStorageError(self._api_message(status, payload, method=method, url=url, headers=headers))
        return payload

    # ------------------------------------------------------------------ diagnostics
    async def diagnose(self) -> dict:
        """Run authenticated access checks and explain the first failure.

        Returns ``{"ok", "code", "message", "checks": [{"name","ok","detail"}]}``.
        Nothing returned here contains the token. ``code`` is one of: ok,
        token_invalid, token_forbidden, sso_required, owner_not_found, account_mismatch,
        repo_not_visible, repo_public, no_push, branch_missing, error.
        """
        checks: list[dict] = []

        def add(name: str, ok: bool, detail: str) -> None:
            checks.append({"name": name, "ok": ok, "detail": detail})

        def result(ok: bool, code: str, message: str) -> dict:
            return {"ok": ok, "code": code, "message": message, "checks": checks}

        add("configuration", True,
            f"repository {self.repository} (from {self.repository_env_name}); "
            f"branch {self.branch or '(repository default)'}; token is a {_token_kind(self.token)}"
            + (f"; {self.config.shadowed_repository_env} is set but IGNORED" if self.config.shadowed_repository_env else ""))

        # 1. Does the token authenticate at all? (expired / revoked / SSO)
        status, hdr, payload = await self._request_raw("GET", f"{self.API_BASE}/user")
        login = str(payload.get("login") or "") if isinstance(payload, dict) else ""
        expiry = hdr.get("github-authentication-token-expiration", "")
        if status == 401:
            add("token authenticates", False, "GitHub answered 401 Bad credentials")
            return result(False, "token_invalid", self._api_message(401, payload, url=f"{self.API_BASE}/user"))
        if status == 403:
            add("token authenticates", False, "GitHub answered 403")
            code = "sso_required" if hdr.get("x-github-sso") else "token_forbidden"
            return result(False, code, self._api_message(403, payload, url=f"{self.API_BASE}/user", headers=hdr))
        if status != 200:
            add("token authenticates", False, f"GitHub answered HTTP {status} for GET /user")
            return result(False, "error", self._api_message(status, payload, url=f"{self.API_BASE}/user", headers=hdr))
        add("token authenticates", True, f"authenticated as '{login}'" + (f"; token expires {expiry}" if expiry else ""))

        # 2. Repository visibility for THIS token
        status, hdr, repo = await self._request_raw("GET", self._repo_url())
        if status == 404:
            owner_status, _, owner = await self._request_raw("GET", f"{self.API_BASE}/users/{quote(self.owner, safe='')}")
            if owner_status == 404:
                add("repository owner exists", False, f"no GitHub user or organization named '{self.owner}'")
                return result(False, "owner_not_found",
                              f"GitHub has no account named '{self.owner}'. Fix the owner part of {self.repository_env_name}.")
            owner_type = str(owner.get("type") or "") if isinstance(owner, dict) else ""
            add("repository owner exists", True, f"'{self.owner}' is a GitHub {owner_type or 'account'}")
            add("repository visible to token", False,
                "GitHub answered 404 (also returned for a PRIVATE repository the token cannot see)")
            if owner_type == "User" and login and login.casefold() != self.owner.casefold():
                return result(False, "account_mismatch",
                    f"GitHub token authenticates as '{login}', but the storage repository '{self.repository}' belongs to "
                    f"'{self.owner}'. Create a token whose resource owner is '{self.owner}', select the private repository "
                    f"'{self.repo}' in token repository access, and grant Contents: Read and write. Then update "
                    f"{TOKEN_ENV_NAME} in Wispbyte and restart the bot.")
            org_hint = (" For organization-owned repositories, also check organization approval of the token and SSO authorization."
                        if owner_type == "Organization" else "")
            return result(False, "repo_not_visible",
                f"GitHub cannot see private storage repository '{self.repository}' for the current token. Confirm the "
                f"repository exists and is private, then check the token's resource owner and selected repository access: "
                f"select '{self.repo}' under '{self.owner}' and grant Contents: Read and write.{org_hint} "
                f"Update {TOKEN_ENV_NAME} in Wispbyte and restart the bot.")
        if status in (401, 403):
            add("repository visible to token", False, f"GitHub answered {status}")
            return result(False, "sso_required" if hdr.get("x-github-sso") else "token_forbidden",
                          self._api_message(status, repo, url=self._repo_url(), headers=hdr))
        if status != 200 or not isinstance(repo, dict):
            add("repository visible to token", False, f"GitHub answered HTTP {status}")
            return result(False, "error", self._api_message(status, repo, url=self._repo_url(), headers=hdr))
        add("repository visible to token", True, f"{repo.get('full_name', self.repository)} found")

        if repo.get("private") is not True:
            add("repository is private", False, "the repository is PUBLIC")
            return result(False, "repo_public",
                f"The configured GitHub storage repository '{self.repository}' is public. Release files must stay private so "
                f"the website sign-in gate cannot be bypassed. Use a separate private repository in {REPOSITORY_ENV_NAMES[0]}; "
                "do not use the public website source repository.")
        add("repository is private", True, "private")

        perms = repo.get("permissions") if isinstance(repo.get("permissions"), dict) else {}
        if perms and perms.get("push") is not True and perms.get("admin") is not True:
            add("write access", False, "permissions.push is false")
            return result(False, "no_push",
                f"The token can read '{self.repository}' but cannot write to it. Grant Contents: Read and write "
                f"(fine-grained token) or the repo scope (classic token), then update {TOKEN_ENV_NAME} in Wispbyte.")
        add("write access", True,
            "account role allows push. Whether the token itself has Contents: Read and write is only proven "
            "by the first real upload; a 403/404 on release creation means it does not")

        branch = self.branch or str(repo.get("default_branch") or "")
        if not branch:
            add("branch", False, "GitHub reported no default branch")
            return result(False, "branch_missing",
                f"GitHub did not report a default branch for '{self.repository}'. The repository may be empty: add a README, "
                f"or set {BRANCH_ENV_NAMES[0]}.")
        bstatus, bhdr, bpayload = await self._request_raw("GET", self._repo_url("/branches/" + quote(branch, safe="")))
        if bstatus != 200:
            add("branch", False, f"branch '{branch}' answered HTTP {bstatus}")
            return result(False, "branch_missing",
                          self._api_message(bstatus, bpayload, method="GET", url=self._repo_url("/branches/x"), headers=bhdr))
        add("branch", True, f"branch '{branch}' exists")
        return result(True, "ok", f"GitHub storage '{self.repository}' (branch '{branch}') is reachable and private.")

    async def _ensure_private_repository(self) -> str:
        """Verify private repo + branch once; explain failures with a full diagnosis."""
        if self._repo_checked:
            return self.branch
        status, hdr, payload = await self._request_raw("GET", self._repo_url())
        if status != 200 or not isinstance(payload, dict):
            diagnosis = await self.diagnose()
            if diagnosis["ok"]:  # transient; trust the full check
                status, hdr, payload = await self._request_raw("GET", self._repo_url())
            else:
                raise GitHubStorageError(diagnosis["message"])
        if payload.get("private") is not True:
            raise GitHubStorageError((await self.diagnose())["message"])
        self.private = True
        if not self.branch:
            self.branch = str(payload.get("default_branch") or "").strip()
        if not self.branch:
            raise GitHubStorageError(
                f"GitHub did not report a default branch. Set {BRANCH_ENV_NAMES[0]} in Wispbyte or leave it empty to use the default.")
        # Validate the branch before creating a release; GitHub can report a
        # misleading 404 later if target_commitish does not exist.
        await self._request_json("GET", self._repo_url("/branches/" + quote(self.branch, safe="")))
        self._repo_checked = True
        self._access_cache[self._cache_key()] = time.time()
        return self.branch

    async def check_access(self) -> str:
        """Cheap pre-flight used before accepting a large upload (cached briefly)."""
        if time.time() - self._access_cache.get(self._cache_key(), 0) < self.ACCESS_CACHE_SECONDS:
            return self.branch
        return await self._ensure_private_repository()

    async def upload_logo(self, *, slug: str, filename: str, content: bytes,
                          content_type: str) -> dict:
        if not content:
            raise GitHubStorageError("The project logo is empty.")
        branch = await self._ensure_private_repository()
        safe_slug = re.sub(r"[^a-z0-9-]+", "-", str(slug).lower()).strip("-")[:60] or "project"
        safe_filename = re.sub(r"[^A-Za-z0-9._()-]+", "_", str(filename).replace("\\", "/").split("/")[-1])[:120].strip(" .") or "logo.png"
        path = f"website/assets/project-logos/{safe_slug}/{safe_filename}"
        encoded_path = quote(path, safe="/")
        current = await self._request_json(
            "GET", self._repo_url(f"/contents/{encoded_path}"),
            params={"ref": branch}, allow_404=True,
        )
        body = {
            "message": f"Update project logo for {safe_slug}",
            "content": base64.b64encode(content).decode("ascii"),
            "branch": branch,
        }
        if isinstance(current, dict) and current.get("sha"):
            body["sha"] = current["sha"]
        saved = await self._request_json(
            "PUT", self._repo_url(f"/contents/{encoded_path}"),
            expected=(200, 201), json_body=body,
        )
        # Store the API resource URL, not a public raw URL. The API serves this
        # private file only through the backend's authenticated proxy.
        private_url = self._repo_url(f"/contents/{encoded_path}") + "?ref=" + quote(branch, safe="")
        return {
            "provider": "github_private", "id": path, "key": path, "path": path,
            "url": private_url, "name": safe_filename,
            "mime": content_type or "application/octet-stream", "size": len(content),
        }

    async def upload_release_asset(self, *, slug: str, title: str, version: str,
                                   filename: str, content,
                                   content_type: str, size: int | None = None) -> dict:
        if content is None:
            raise GitHubStorageError("The release file is empty.")
        # Stream the spooled upload file in bounded chunks; do not materialize a
        # 512 MiB release asset as a Python bytes object.
        if hasattr(content, "seek") and hasattr(content, "read"):
            content.seek(0, os.SEEK_END)
            actual_size = content.tell()
            content.seek(0)
        else:
            raise GitHubStorageError("The release upload must be a seekable file stream.")
        size = actual_size if size is None else int(size)
        if size <= 0:
            raise GitHubStorageError("The release file is empty.")
        if actual_size != size:
            raise GitHubStorageError("The release file size changed during upload. Please retry.")
        branch = await self._ensure_private_repository()
        safe_slug = re.sub(r"[^a-z0-9-]+", "-", str(slug).lower()).strip("-")[:60] or "project"
        safe_version = re.sub(r"[^A-Za-z0-9._-]+", "-", str(version)).strip(".-")[:40] or "version"
        safe_filename = re.sub(r"[^A-Za-z0-9._ ()-]", "_", str(filename).replace("\\", "/").split("/")[-1])[:120].strip(" .") or "release.bin"
        import secrets
        tag = f"hd-{safe_slug}-v{safe_version}-{int(time.time())}-{secrets.token_hex(3)}"
        release = await self._request_json(
            "POST", self._repo_url("/releases"), expected=(201,),
            json_body={
                "tag_name": tag,
                "target_commitish": branch,
                "name": f"{title} v{version}",
                "body": f"Project: {title}\nVersion: {version}\n\nUploaded through the Hunter Domain admin panel.",
                "draft": False,
                "prerelease": False,
                "generate_release_notes": False,
            },
        )
        if not isinstance(release, dict) or not release.get("id") or not release.get("upload_url"):
            raise GitHubStorageError("GitHub created an incomplete release response; no project record was changed.")
        upload_url = str(release["upload_url"]).split("{", 1)[0]
        parsed_upload = urlparse(upload_url)
        if parsed_upload.scheme != "https" or parsed_upload.hostname != "uploads.github.com":
            raise GitHubStorageError("GitHub returned an unexpected release-upload URL.")
        url = upload_url + "?" + urlencode({"name": safe_filename})
        headers = self._headers
        headers["Content-Type"] = content_type or "application/octet-stream"
        headers["Content-Length"] = str(size)
        payload_stream = aiohttp.payload.IOBasePayload(
            content, filename=safe_filename,
            content_type=content_type or "application/octet-stream",
        )
        try:
            async with aiohttp.ClientSession(timeout=self.UPLOAD_TIMEOUT) as session:
                async with session.post(url, data=payload_stream, headers=headers) as response:
                    raw = await response.read()
                    try:
                        payload = json.loads(raw.decode("utf-8")) if raw else {}
                    except (UnicodeDecodeError, ValueError):
                        payload = {}
                    if response.status not in (200, 201):
                        raise GitHubStorageError(self._api_message(response.status, payload, method="POST", url=url))
        except GitHubStorageError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise GitHubStorageError(f"The release upload connection failed ({type(exc).__name__}). Check the GitHub release and try again.") from exc
        download_url = payload.get("browser_download_url") if isinstance(payload, dict) else ""
        asset_id = payload.get("id") if isinstance(payload, dict) else None
        if not asset_id or not isinstance(download_url, str) or not download_url.startswith("https://github.com/"):
            raise GitHubStorageError("GitHub uploaded the release file but returned incomplete download details.")
        return {
            "provider": "github_private", "id": str(asset_id), "key": str(asset_id),
            "url": download_url, "name": str(payload.get("name") or safe_filename),
            "mime": str(payload.get("content_type") or content_type or "application/octet-stream"),
            # `content` is a seekable file stream, not a bytes object. Use
            # the verified stream size as the fallback if GitHub omits `size`.
            "size": int(payload.get("size") or size),
            "release_id": str(release["id"]), "release_tag": tag,
            "release_url": str(release.get("html_url") or ""),
        }
