"""GitHub storage adapter for Hunter Domain project logos and release assets.

Credentials are read only from the backend environment. Project logos are
committed to the configured repository; release files are uploaded as assets
attached to public GitHub Releases.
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
        self.repository = (repository if repository is not None else
                           os.getenv("GITHUB_REPOSITORY", "")).strip()
        self.branch = (branch if branch is not None else os.getenv("GITHUB_BRANCH", "")).strip()
        if not self.token:
            raise GitHubStorageError("GitHub storage is not configured. Add GITHUB_TOKEN to the Wispbyte environment.")
        if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", self.repository):
            raise GitHubStorageError("GITHUB_REPOSITORY must use the format owner/repository.")
        self.owner, self.repo = self.repository.split("/", 1)
        self._repo_checked = False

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

    @staticmethod
    def _api_message(status: int, payload: object) -> str:
        message = payload.get("message") if isinstance(payload, dict) else ""
        if isinstance(message, str) and message:
            message = message.replace("\n", " ")[:240]
            return f"GitHub API returned HTTP {status}: {message}"
        if status in (401, 403):
            return f"GitHub API returned HTTP {status}. Check the token, repository selection, and Contents permission."
        if status == 404:
            return "GitHub could not find the configured repository or requested resource."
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
                        raise GitHubStorageError(self._api_message(response.status, payload))
                    return payload
        except GitHubStorageError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise GitHubStorageError(f"Could not connect to GitHub ({type(exc).__name__}). Try again later.") from exc

    async def _ensure_public_repository(self) -> str:
        if self._repo_checked:
            return self.branch
        payload = await self._request_json("GET", self._repo_url())
        if not isinstance(payload, dict):
            raise GitHubStorageError("GitHub returned an invalid repository response.")
        if payload.get("private") is True:
            raise GitHubStorageError("The configured GitHub repository is private. Public website downloads require a public repository.")
        default_branch = str(payload.get("default_branch") or "").strip()
        if not self.branch:
            self.branch = default_branch
        if not self.branch:
            raise GitHubStorageError("GitHub did not report a default branch. Set GITHUB_BRANCH in Wispbyte.")
        self._repo_checked = True
        return self.branch

    async def upload_logo(self, *, slug: str, filename: str, content: bytes,
                          content_type: str) -> dict:
        if not content:
            raise GitHubStorageError("The project logo is empty.")
        branch = await self._ensure_public_repository()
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
        # Do not persist the API's `download_url`: GitHub documents those URLs
        # as temporary. Build the stable raw URL from the public repo/branch/path.
        download_url = f"https://raw.githubusercontent.com/{self.owner}/{self.repo}/{quote(branch, safe='')}/{encoded_path}"
        parsed = urlparse(str(download_url))
        if parsed.scheme != "https" or parsed.hostname != "raw.githubusercontent.com":
            raise GitHubStorageError("GitHub returned an unexpected project-logo URL.")
        return {
            "provider": "github", "id": path, "key": path, "path": path,
            "url": str(download_url), "name": safe_filename,
            "mime": content_type or "application/octet-stream", "size": len(content),
        }

    async def upload_release_asset(self, *, slug: str, title: str, version: str,
                                   filename: str, content: bytes,
                                   content_type: str) -> dict:
        if not content:
            raise GitHubStorageError("The release file is empty.")
        branch = await self._ensure_public_repository()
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
        headers["Content-Length"] = str(len(content))
        try:
            async with aiohttp.ClientSession(timeout=self.UPLOAD_TIMEOUT) as session:
                async with session.post(url, data=content, headers=headers) as response:
                    raw = await response.read()
                    try:
                        payload = __import__("json").loads(raw.decode("utf-8")) if raw else {}
                    except (UnicodeDecodeError, ValueError):
                        payload = {}
                    if response.status not in (200, 201):
                        raise GitHubStorageError(self._api_message(response.status, payload))
        except GitHubStorageError:
            raise
        except (aiohttp.ClientError, TimeoutError) as exc:
            raise GitHubStorageError(f"The release upload connection failed ({type(exc).__name__}). Check the GitHub release and try again.") from exc
        download_url = payload.get("browser_download_url") if isinstance(payload, dict) else ""
        asset_id = payload.get("id") if isinstance(payload, dict) else None
        if not asset_id or not isinstance(download_url, str) or not download_url.startswith("https://github.com/"):
            raise GitHubStorageError("GitHub uploaded the release file but returned incomplete download details.")
        return {
            "provider": "github", "id": str(asset_id), "key": str(asset_id),
            "url": download_url, "name": str(payload.get("name") or safe_filename),
            "mime": str(payload.get("content_type") or content_type or "application/octet-stream"),
            "size": int(payload.get("size") or len(content)),
            "release_id": str(release["id"]), "release_tag": tag,
            "release_url": str(release.get("html_url") or ""),
        }
