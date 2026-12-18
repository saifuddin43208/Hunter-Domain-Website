"""Private GitHub storage adapter for Hunter Domain project assets.

The configured repository must be private. All public delivery is proxied by
Wispbyte using the server-side token; the website never receives a raw asset URL.
"""
from __future__ import annotations

import base64
import os
import re
from urllib.parse import quote, urlencode, urlparse

import aiohttp


class GitHubStorageError(RuntimeError):
    """A safe, user-displayable GitHub storage error (never includes secrets)."""


class GitHubReleaseStorage:
    API_BASE = "https://api.github.com"
    API_VERSION = "2026-03-10"
    UPLOAD_TIMEOUT = aiohttp.ClientTimeout(total=900, sock_connect=30, sock_read=900)
    API_TIMEOUT = aiohttp.ClientTimeout(total=60, sock_connect=20, sock_read=45)

    def __init__(self, token: str | None = None, repository: str | None = None,
                 branch: str | None = None):
        self.token = (token if token is not None else os.getenv("GITHUB_TOKEN", "")).strip()
        configured_repository = (
            repository
            if repository is not None
            else (os.getenv("GITHUB_STORAGE_REPOSITORY", "").strip()
                  or os.getenv("GITHUB_REPOSITORY", "").strip())
        )
        self.repository = str(configured_repository or "").strip()
        self.repository_env_name = (
            "GITHUB_STORAGE_REPOSITORY"
            if os.getenv("GITHUB_STORAGE_REPOSITORY", "").strip()
            else "GITHUB_REPOSITORY"
        )
        configured_branch = (
            branch
            if branch is not None
            else (os.getenv("GITHUB_STORAGE_BRANCH", "").strip()
                  or os.getenv("GITHUB_BRANCH", "").strip())
        )
        self.branch = str(configured_branch or "").strip()
        if not self.token:
            raise GitHubStorageError("GitHub storage is not configured. Add GITHUB_TOKEN to the Wispbyte environment.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise GitHubStorageError(
                "GitHub storage repository is missing or invalid. Set GITHUB_STORAGE_REPOSITORY "
                "to a private repository in owner/repository format."
            )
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

    def _api_message(self, status: int, payload: object, *, method: str = "", url: str = "") -> str:
        path = urlparse(url).path if url else ""
        repo_path = f"/repos/{self.owner}/{self.repo}"
        message = payload.get("message") if isinstance(payload, dict) else ""
        message = message.replace("\n", " ")[:180] if isinstance(message, str) else ""

        if status == 404:
            if path.rstrip("/") == repo_path:
                return (
                    f"GitHub cannot access storage repository '{self.repository}'. Check the "
                    f"{self.repository_env_name} value and confirm GITHUB_TOKEN has access to that repository. "
                    "GitHub returns 404 for private repositories that the token cannot access."
                )
            if "/branches/" in path:
                return (
                    f"GitHub could not find branch '{self.branch}' in storage repository '{self.repository}'. "
                    "Set GITHUB_STORAGE_BRANCH to an existing branch, or leave it empty to use the repository default."
                )
            if path.endswith("/releases") and method.upper() == "POST":
                return (
                    f"GitHub found the storage repository but refused release creation (HTTP 404). "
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

        if status in (401, 403):
            detail = f" GitHub says: {message}" if message else ""
            return (
                f"GitHub API returned HTTP {status}. Check that GITHUB_TOKEN is valid, selected for "
                f"'{self.repository}', and has Contents: Read and write permission.{detail}"
            )
        if message:
            return f"GitHub API returned HTTP {status}: {message}"
        return f"GitHub API returned HTTP {status}. Check the backend logs and token permissions."

    async def _request_json(self, method: str, url: str, *, expected: tuple[int, ...] = (200,),
                            json_body: dict | None = None, params: dict | None = None,
                            allow_404: bool = False) -> dict | list | None:
        try:
            async with aiohttp.ClientSession(timeout=self.API_TIMEOUT) as session:
                async with session.request(method, url, headers=self._headers,
                                           json=json_body, params=params) as response:
                    raw = await response.read()
                    try:
                        payload = __import__("json").loads(raw.decode("utf-8")) if raw else {}
                    except (UnicodeDecodeError, ValueError):
                        payload = {}
                    if allow_404 and response.status == 404:
                        return None
                    if response.status not in expected:
                        raise GitHubStorageError(self._api_message(response.status, payload, method=method, url=url))
                    return payload
        except GitHubStorageError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise GitHubStorageError(f"Could not connect to GitHub ({type(exc).__name__}). Try again later.") from exc

    async def _ensure_private_repository(self) -> str:
        """Compatibility name; new storage is permitted only in a private repo."""
        if self._repo_checked:
            return self.branch
        try:
            payload = await self._request_json("GET", self._repo_url())
        except GitHubStorageError as exc:
            # GitHub intentionally returns 404 for private repositories that a
            # token cannot see. Check /user so the operator can verify which
            # account the Wispbyte token actually belongs to without exposing it.
            if "cannot access storage repository" not in str(exc).lower():
                raise
            authenticated_login = ""
            identity_error = ""
            try:
                identity = await self._request_json("GET", f"{self.API_BASE}/user")
                if isinstance(identity, dict):
                    authenticated_login = str(identity.get("login") or "").strip()
            except GitHubStorageError as user_exc:
                identity_error = str(user_exc)
            if "HTTP 401" in identity_error:
                raise GitHubStorageError(
                    "GITHUB_TOKEN is invalid, expired, or revoked. Generate a new token with access to "
                    f"'{self.owner}/{self.repo}', update GITHUB_TOKEN in Wispbyte, and restart the bot."
                ) from exc
            if "HTTP 403" in identity_error:
                raise GitHubStorageError(
                    "GitHub rejected GITHUB_TOKEN while checking its account. Check token expiry, "
                    "organization approval/SSO authorization, and account access; then update GITHUB_TOKEN "
                    "in Wispbyte and restart the bot."
                ) from exc
            if authenticated_login and authenticated_login.casefold() != self.owner.casefold():
                raise GitHubStorageError(
                    f"GitHub token authenticates as '{authenticated_login}', but the storage repository "
                    f"'{self.repository}' belongs to '{self.owner}'. Create/use a token whose resource owner "
                    f"is '{self.owner}', select the private repository '{self.repo}' in token repository access, "
                    "and grant Contents: Read and write. Then update GITHUB_TOKEN in Wispbyte and restart the bot."
                ) from exc
            raise GitHubStorageError(
                f"GitHub cannot see private storage repository '{self.repository}' for the current token. "
                f"Confirm the repository exists and is private, then check the token's resource owner and "
                f"selected repository access: select '{self.repo}' under '{self.owner}' and grant "
                "Contents: Read and write. For organization-owned repositories, also check any required "
                "organization approval or SSO authorization. Update GITHUB_TOKEN in Wispbyte and restart the bot."
            ) from exc
        if not isinstance(payload, dict):
            raise GitHubStorageError("GitHub returned an invalid repository response.")
        if payload.get("private") is not True:
            raise GitHubStorageError(
                f"The configured GitHub storage repository '{self.repository}' is public. "
                "Release files must stay private so the website sign-in gate cannot be bypassed. "
                "Use a separate private repository in GITHUB_STORAGE_REPOSITORY; do not use the public website source repository."
            )
        self.private = True
        default_branch = str(payload.get("default_branch") or "").strip()
        if not self.branch:
            self.branch = default_branch
        if not self.branch:
            raise GitHubStorageError("GitHub did not report a default branch. Set GITHUB_STORAGE_BRANCH in Wispbyte or leave it empty to use the default.")

        # Validate an explicit branch before creating a release; GitHub can report
        # a misleading 404 later if target_commitish does not exist or is inaccessible.
        branch_path = "/branches/" + quote(self.branch, safe="")
        branch_payload = await self._request_json("GET", self._repo_url(branch_path))
        if not isinstance(branch_payload, dict) or not branch_payload.get("name"):
            raise GitHubStorageError(
                f"GitHub did not confirm branch '{self.branch}' in '{self.repository}'. "
                "Check GITHUB_STORAGE_BRANCH or leave it empty to use the default branch."
            )
        self._repo_checked = True
        return self.branch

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
        import time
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
                        payload = __import__("json").loads(raw.decode("utf-8")) if raw else {}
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
            "size": int(payload.get("size") or len(content)),
            "release_id": str(release["id"]), "release_tag": tag,
            "release_url": str(release.get("html_url") or ""),
        }
