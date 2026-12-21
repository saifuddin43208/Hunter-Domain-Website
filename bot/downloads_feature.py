"""Hunter Domain Downloads API using GitHub for new assets and SQLite metadata.

Legacy Gofile records remain readable only while existing published assets are
migrated. All new admin uploads are sent to GitHub.
"""
from __future__ import annotations

import os
import json
import re
import time
import uuid
import tempfile
from types import SimpleNamespace
from pathlib import Path
from urllib.parse import urljoin, urlparse

from aiohttp import web
import aiohttp

from github_release_storage import GitHubReleaseStorage, GitHubStorageError, load_storage_config
import security_core

_DB = None
_ADMIN_ID = None
_ADMIN_ERROR = None
_WEBSITE_SESSION = None
_AUDIT = None
_SUBSCRIBER_CHECK = None
_UPLOAD_SESSIONS = {}
_UPLOAD_CHUNK_MAX = 3 * 1024 * 1024
STATUSES = {"Up to Date", "Outdated", "Updating", "Discontinued"}
LOGO_LIMIT = 5 * 1024 * 1024
FILE_LIMIT = 512 * 1024 * 1024
GOFILE_API_BASE = "https://api.gofile.io"


def init(db_factory, admin_id, admin_error, website_session=None, audit=None, subscriber_check=None):
    global _DB, _ADMIN_ID, _ADMIN_ERROR, _WEBSITE_SESSION, _AUDIT, _SUBSCRIBER_CHECK
    _DB, _ADMIN_ID, _ADMIN_ERROR = db_factory, admin_id, admin_error
    _WEBSITE_SESSION, _AUDIT, _SUBSCRIBER_CHECK = website_session, audit, subscriber_check
    with _DB() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS domain_downloads (
          id INTEGER PRIMARY KEY AUTOINCREMENT, slug TEXT NOT NULL UNIQUE,
          title TEXT NOT NULL, version TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          video_url TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'Up to Date',
          published INTEGER NOT NULL DEFAULT 0, logo_key TEXT NOT NULL DEFAULT '',
          logo_filename TEXT NOT NULL DEFAULT '', file_key TEXT NOT NULL DEFAULT '',
          file_name TEXT NOT NULL DEFAULT '', file_size INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_changelogs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, download_id INTEGER NOT NULL,
          version TEXT NOT NULL, release_date TEXT NOT NULL, notes TEXT NOT NULL,
          published INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL, updated_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_download_events (
          id INTEGER PRIMARY KEY AUTOINCREMENT, project_id INTEGER NOT NULL,
          discord_id INTEGER NOT NULL, created_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_domain_download_events_created ON domain_download_events(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_domain_download_events_project ON domain_download_events(project_id,created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_domain_changelog_project
          ON domain_changelogs(download_id, release_date DESC, id DESC);
        """)
        # Additive migrations only; never discard existing download records.
        for column, definition in (
            ("logo_url", "TEXT NOT NULL DEFAULT ''"),
            ("file_url", "TEXT NOT NULL DEFAULT ''"),
            ("logo_share_code", "TEXT NOT NULL DEFAULT ''"),
            ("file_share_code", "TEXT NOT NULL DEFAULT ''"),
            ("logo_mime", "TEXT NOT NULL DEFAULT ''"),
            ("file_mime", "TEXT NOT NULL DEFAULT ''"),
            # Existing rows default to Gofile so their already-published assets
            # remain available until they are re-uploaded through the admin panel.
            ("logo_provider", "TEXT NOT NULL DEFAULT 'gofile'"),
            ("file_provider", "TEXT NOT NULL DEFAULT 'gofile'"),
        ):
            columns = {r["name"] for r in con.execute("PRAGMA table_info(domain_downloads)")}
            if column not in columns:
                con.execute(f"ALTER TABLE domain_downloads ADD COLUMN {column} {definition}")


def _token():
    return (os.getenv("GOFILE_API_TOKEN") or os.getenv("GOFILE_TOKEN") or "").strip()


def _safe_name(value):
    name = Path(str(value or "file.bin").replace("\\", "/")).name
    name = re.sub(r"[^A-Za-z0-9._ ()-]", "_", name)[:120].strip(" .")
    return name or "file.bin"


def _clean(value, limit):
    return str(value or "").replace("\x00", "").strip()[:limit]


def _error(message, status=400):
    return web.json_response({"error": message}, status=status)


def _authorized(request):
    error = _ADMIN_ERROR(request) if _ADMIN_ERROR else _error("Admin is not configured.", 503)
    return error


async def _delete_gofile(content_ids):
    ids = [str(value).strip() for value in content_ids if value and not str(value).startswith("http") ]
    if not ids or not _token():
        return
    timeout = aiohttp.ClientTimeout(total=60, sock_connect=20, sock_read=40)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.delete(
            f"{GOFILE_API_BASE}/contents",
            json={"contentsId": ",".join(ids)},
            headers={"Authorization": f"Bearer {_token()}"},
        ) as response:
            payload = await response.json(content_type=None)
            if response.status >= 400 or payload.get("status") != "ok":
                raise RuntimeError(f"Gofile content cleanup failed (HTTP {response.status}).")

def _logo_type_from_signature(file_obj):
    """Return an allowed image MIME type based on bytes, never the client label."""
    file_obj.seek(0)
    header = file_obj.read(16)
    file_obj.seek(0)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header[:4] == b"RIFF" and header[8:12] == b"WEBP":
        return "image/webp"
    return ""


async def _upload_github_logo(field, slug):
    if field is None:
        return None
    file_obj = field.file
    content_type = _logo_type_from_signature(file_obj)
    if not content_type:
        raise ValueError("Project logos must be valid PNG, JPG, WEBP or GIF files. SVG and other formats are not accepted.")
    content = file_obj.read(LOGO_LIMIT + 1)
    file_obj.seek(0)
    if len(content) > LOGO_LIMIT:
        raise ValueError(f"{field.filename} exceeds the {LOGO_LIMIT // (1024 * 1024)} MB upload limit.")
    if not content:
        raise ValueError(f"{field.filename} is empty.")
    storage = GitHubReleaseStorage()
    return await storage.upload_logo(
        slug=slug, filename=_safe_name(field.filename), content=content,
        content_type=content_type,
    )


async def _upload_github_release(field, slug, title, version):
    if field is None:
        return None
    file_obj = field.file
    file_obj.seek(0, os.SEEK_END)
    size = file_obj.tell()
    file_obj.seek(0)
    if size > FILE_LIMIT:
        raise ValueError(f"{field.filename} exceeds the {FILE_LIMIT // (1024 * 1024)} MB upload limit.")
    if size <= 0:
        raise ValueError(f"{field.filename} is empty.")
    storage = GitHubReleaseStorage()
    return await storage.upload_release_asset(
        slug=slug, title=title, version=version,
        filename=_safe_name(field.filename), content=file_obj, size=size,
        content_type=getattr(field, "content_type", "") or "application/octet-stream",
    )


def _legacy_url(value, code=""):
    value = str(value or "").strip()
    if value.startswith("https://"):
        return value
    code = str(code or "").strip()
    return f"https://gofile.is/d/{code}" if code else ""


def _project(row, changelogs=None, *, public=False):
    d = dict(row)
    status = d.get("status") or "Up to Date"
    project_id = int(d["id"])
    logo_provider = (d.get("logo_provider") or "gofile").lower()
    file_provider = (d.get("file_provider") or "gofile").lower()

    has_logo = bool(d.get("logo_key") or d.get("logo_url") or d.get("logo_share_code"))
    has_file = bool(d.get("file_key") or d.get("file_url") or d.get("file_share_code"))

    # Both private GitHub assets and legacy provider records must go through
    # the backend proxy. Never expose a storage URL in either public or admin
    # API responses; this keeps private repository URLs/tokens server-side.
    if logo_provider in ("github", "github_private"):
        logo_url = f"/domain/downloads/{project_id}/logo" if has_logo else ""
    elif public:
        logo_url = f"/domain/downloads/{project_id}/logo" if has_logo else ""
    else:
        logo_url = d.get("logo_url") or _legacy_url(d.get("logo_key"), d.get("logo_share_code"))

    if has_file:
        file_url = f"/domain/downloads/{project_id}/file"
    else:
        file_url = ""

    return {
        "id": project_id, "slug": d["slug"], "title": d["title"], "version": d["version"],
        "description": d.get("description", ""), "video_url": d.get("video_url", ""),
        "status": status, "published": bool(d.get("published")), "logo_url": logo_url,
        "download_url": "" if status == "Discontinued" else file_url,
        "file_name": d.get("file_name", ""), "file_size": d.get("file_size", 0),
        "created_at": d.get("created_at"), "updated_at": d.get("updated_at"),
        "changelogs": changelogs or [],
    }


async def public_downloads(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_DB, "downloads-list-ip", ip, limit=120, window_seconds=60, block_seconds=60)
    if not allowed:
        return _error(f"Too many requests. Try again in {retry} seconds.", 429)
    with _DB() as con:
        projects = con.execute("SELECT * FROM domain_downloads WHERE published=1 ORDER BY title COLLATE NOCASE,id").fetchall()
        result = []
        for row in projects:
            logs = con.execute("SELECT version,release_date,notes FROM domain_changelogs WHERE download_id=? AND published=1 ORDER BY release_date DESC,id DESC", (row["id"],)).fetchall()
            result.append(_project(row, [dict(x) for x in logs], public=True))
    return web.json_response({"items": result})



def _gofile_file_code(value):
    """Extract a Gofile share code from a code or Gofile share URL.

    Gofile has both older six-character codes and newer eight-character codes;
    older public links may also contain UUID-shaped identifiers.
    """
    value = str(value or "").strip()
    if not value:
        return ""
    from_url = value.startswith(("https://", "http://"))
    if from_url:
        parsed = urlparse(value)
        host = (parsed.hostname or "").lower()
        if not (host == "gofile.io" or host.endswith(".gofile.io") or
                host == "gofile.is" or host.endswith(".gofile.is")):
            return ""
        parts = [part for part in parsed.path.split("/") if part]
        if len(parts) >= 2 and parts[-2].lower() in ("d", "dl"):
            value = parts[-1]
        else:
            return ""
    # Bare share codes are 6 or 8 alphanumeric characters. UUIDs are file IDs
    # and must be resolved through the API, not mistaken for share codes.
    pattern = r"[A-Za-z0-9-]{6,64}" if from_url else r"[A-Za-z0-9]{6,8}"
    return value if re.fullmatch(pattern, value) else ""


def _valid_gofile_url(value):
    """Only allow HTTPS URLs hosted by Gofile or its subdomains."""
    try:
        parsed = urlparse(str(value or "").strip())
        host = (parsed.hostname or "").lower()
        return (parsed.scheme == "https" and not parsed.username and not parsed.password
                and parsed.port in (None, 443)
                and (host == "gofile.io" or host.endswith(".gofile.io")
                     or host == "gofile.is" or host.endswith(".gofile.is")))
    except ValueError:
        return False


async def _resolve_gofile_asset(file_id):
    """Resolve a Gofile file UUID to its storage download URL.

    Gofile's current Contents API returns a file's web-download URL in
    `link` (or in a folder's `children` entries). The /d/{code} and /dl/{code}
    routes are share/landing pages and must not be treated as raw file URLs.
    """
    value = str(file_id or "").strip()
    if not value or not _token():
        return "", ""

    # A stored full URL may already be a storage download URL. Share-page URLs
    # are deliberately excluded because they return HTML.
    if _valid_gofile_url(value) and not _gofile_file_code(value):
        parsed = urlparse(value)
        if "/download/" in parsed.path:
            return "", value

    # A share code alone cannot identify which file inside a folder is needed.
    # Resolve using the UUID stored in logo_key/file_key instead.
    if not re.fullmatch(r"[0-9a-fA-F-]{32,36}", value):
        return "", ""

    timeout = aiohttp.ClientTimeout(total=30, sock_connect=15, sock_read=20)
    headers = {"Authorization": f"Bearer {_token()}", "Accept": "application/json"}
    endpoint = f"{GOFILE_API_BASE}/contents/{value}"
    try:
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.get(endpoint, headers=headers) as response:
                payload = await response.json(content_type=None)
                if response.status != 200 or payload.get("status") != "ok":
                    status = str(payload.get("status") or f"HTTP {response.status}")
                    print(f"Gofile metadata lookup failed: {status}")
                    return "", ""
    except (aiohttp.ClientError, ValueError) as exc:
        print(f"Gofile metadata lookup warning: {type(exc).__name__}")
        return "", ""

    data = payload.get("data") or {}
    # A file lookup normally returns the file metadata directly.
    direct = data.get("link") or data.get("directLink")
    if direct and _valid_gofile_url(direct):
        parsed = urlparse(str(direct))
        if "/download/" in parsed.path:
            return "", str(direct)

    # If the stored ID is a folder UUID, find the requested file among children.
    children = data.get("children") or data.get("childs") or {}
    if isinstance(children, dict):
        for child in children.values():
            if not isinstance(child, dict):
                continue
            direct = child.get("link") or child.get("directLink")
            if direct and _valid_gofile_url(direct):
                parsed = urlparse(str(direct))
                if "/download/" in parsed.path:
                    return "", str(direct)
    return "", ""


async def _gofile_get_with_auth_redirects(session, url, headers, max_redirects=8):
    """GET a Gofile URL, preserving auth only across verified Gofile redirects.

    aiohttp intentionally strips Authorization when it follows a redirect to a
    different host. Gofile's /dl/{code} endpoint can redirect to a storage
    subdomain, and that second request still needs the owner's Bearer token.
    Follow redirects ourselves and forward the token only to HTTPS Gofile hosts.
    """
    current_url = str(url)
    visited = set()
    redirect_statuses = {301, 302, 303, 307, 308}

    for _ in range(max_redirects + 1):
        if not _valid_gofile_url(current_url):
            return None, "untrusted_redirect"
        if current_url in visited:
            return None, "redirect_loop"
        visited.add(current_url)

        response = await session.get(
            current_url,
            headers=dict(headers),
            allow_redirects=False,
        )
        if response.status not in redirect_statuses:
            return response, ""

        location = response.headers.get("Location")
        if not location:
            return response, ""

        next_url = urljoin(current_url, location)
        response.release()
        if not _valid_gofile_url(next_url):
            return None, "untrusted_redirect"
        current_url = next_url

    return None, "too_many_redirects"


async def _serve_github_asset(request, row, kind, project_id, account_id, record_download):
    """Stream private GitHub assets from the same repository used for uploads."""
    # Same resolver as uploads (github_release_storage.load_storage_config), so a
    # download can never read from a different repository than the one written to.
    config = load_storage_config()
    if config.problem():
        return _error(
            "Private GitHub storage is not configured on the backend. Set GITHUB_STORAGE_REPOSITORY "
            "and GITHUB_TOKEN in the Wispbyte environment.", 503
        )
    token = config.token
    owner, repo = config.owner, config.repo
    api_base = f"https://api.github.com/repos/{owner}/{repo}"
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/vnd.github.raw" if kind == "logo" else "application/octet-stream",
        "X-GitHub-Api-Version": "2026-03-10",
        "User-Agent": "Hunter-Domain-Website",
    }
    if kind == "logo":
        path = str(row["logo_key"] or "").strip().replace("\\", "/")
        if not path or path.startswith("/") or ".." in path.split("/"):
            return _error("The project logo record is invalid.", 502)
        from urllib.parse import quote
        branch = config.branch
        query = "?ref=" + quote(branch, safe="") if branch else ""
        target = api_base + "/contents/" + quote(path, safe="/") + query
        filename = _safe_name(row["logo_filename"] or "project-logo")
        stored_mime = str(row["logo_mime"] or "")
    else:
        asset_id = str(row["file_key"] or "").strip()
        if not asset_id.isdigit():
            return _error("The private release asset record is invalid.", 502)
        target = api_base + "/releases/assets/" + asset_id
        filename = _safe_name(row["file_name"] or "download.bin")
        stored_mime = str(row["file_mime"] or "")

    timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=1800)
    upstream = None
    try:
        async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as session:
            async with session.request(
                request.method, target, headers=headers, allow_redirects=True, max_redirects=6
            ) as response:
                final_url = urlparse(str(getattr(response, "url", target)))
                allowed_hosts = {
                    "api.github.com", "github.com", "raw.githubusercontent.com",
                    "objects.githubusercontent.com", "release-assets.githubusercontent.com",
                }
                if final_url.scheme != "https" or final_url.hostname not in allowed_hosts:
                    return _error("GitHub redirected the asset request to an untrusted host.", 502)
                if response.status not in (200, 206):
                    print(f"Private GitHub {kind} proxy: HTTP {response.status} from {owner}/{repo}")
                    hint = " The backend token cannot read the private storage repository." if response.status in (401, 403, 404) else ""
                    return _error(f"GitHub returned HTTP {response.status} for this asset.{hint}", 502)
                upstream_type = response.headers.get("Content-Type", "application/octet-stream").split(";")[0].strip().lower()
                if upstream_type in ("text/html", "application/xhtml+xml", "application/json"):
                    return _error("GitHub returned metadata instead of the requested private asset.", 502)
                import mimetypes
                guessed_type = mimetypes.guess_type(filename)[0] or ""
                content_type = stored_mime or guessed_type or upstream_type or "application/octet-stream"
                if kind == "logo" and not content_type.startswith("image/"):
                    return _error("The project logo is not a recognized image file.", 502)
                if kind == "file":
                    record_download()
                safe_ascii = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or "asset.bin"
                from urllib.parse import quote
                response_headers = {
                    "Content-Type": content_type,
                    "Content-Disposition": "{0}; filename=\"{1}\"; filename*=UTF-8''{2}".format(
                        "inline" if kind == "logo" else "attachment", safe_ascii, quote(filename)
                    ),
                    "Cache-Control": "public, max-age=1800" if kind == "logo" else "private, no-store",
                    "X-Content-Type-Options": "nosniff",
                }
                if kind == "logo":
                    response_headers["Content-Security-Policy"] = "sandbox; default-src 'none'; img-src 'self' data:"
                for name in ("Content-Length", "Content-Range", "ETag", "Last-Modified", "Accept-Ranges"):
                    if name in response.headers:
                        response_headers[name] = response.headers[name]
                outgoing = web.StreamResponse(status=response.status, headers=response_headers)
                await outgoing.prepare(request)
                if request.method != "HEAD":
                    async for chunk in response.content.iter_chunked(256 * 1024):
                        await outgoing.write(chunk)
                await outgoing.write_eof()
                return outgoing
    except (aiohttp.ClientError, TimeoutError) as exc:
        print(f"Private GitHub {kind} proxy warning: {type(exc).__name__}")
        return _error("GitHub could not provide this asset right now. Try again later.", 502)


async def public_asset(request):
    """Serve public logos and proxy authenticated release files from GitHub or legacy Gofile."""
    try:
        project_id = int(request.match_info["download_id"])
    except (KeyError, TypeError, ValueError):
        return _error("Project not found.", 404)

    kind = request.match_info.get("asset_kind", "")
    if kind not in ("logo", "file"):
        return _error("Asset not found.", 404)

    with _DB() as con:
        row = con.execute(
            "SELECT * FROM domain_downloads WHERE id=? AND published=1", (project_id,)
        ).fetchone()
    if not row:
        return _error("Project not found.", 404)
    if kind == "file" and (row["status"] or "") == "Discontinued":
        return _error("This project is discontinued.", 410)

    account_id = None
    if kind == "file":
        account_id = _WEBSITE_SESSION(request) if callable(_WEBSITE_SESSION) else None
        if not account_id:
            return _error("Sign in with Discord to download this file.", 401)
        if not callable(_SUBSCRIBER_CHECK):
            return _error("Download role verification is not configured on the server.", 503)
        try:
            has_subscriber_role = await _SUBSCRIBER_CHECK(int(account_id))
        except Exception as exc:
            print(f"Subscriber role verification warning: {type(exc).__name__}")
            has_subscriber_role = None
        if has_subscriber_role is None:
            return _error("Discord role verification is temporarily unavailable. Try again shortly.", 503)
        if not has_subscriber_role:
            if callable(_AUDIT):
                _AUDIT("download", "Download blocked: Subscriber role required", actor_id=account_id, subject_id=account_id)
            return _error("The Subscriber role in the Hunter Domain support server is required to download files.", 403)
        ip = security_core.client_ip(request)
        allowed_ip, retry_ip = security_core.consume(_DB, "download-ip", ip, limit=100, window_seconds=3600, block_seconds=3600)
        allowed_user, retry_user = security_core.consume(_DB, "download-account", str(account_id), limit=40, window_seconds=3600, block_seconds=3600)
        if not allowed_ip or not allowed_user:
            retry = max(retry_ip, retry_user)
            if callable(_AUDIT):
                _AUDIT("download", "Download rate limited", actor_id=account_id, subject_id=account_id,
                       detail=f"ip={security_core.masked_ip(ip)}")
            return _error(f"Too many downloads. Try again in {retry} seconds.", 429)

    def record_download():
        # Count only after the storage provider has returned a valid file
        # response. HEAD checks and failed upstream lookups are not downloads.
        if kind != "file" or not account_id or request.method == "HEAD":
            return
        with _DB() as con:
            con.execute("INSERT INTO domain_download_events(project_id,discord_id,created_at) VALUES(?,?,?)",
                        (project_id, int(account_id), int(time.time())))
        if callable(_AUDIT):
            _AUDIT("download", "Project file download served", actor_id=account_id,
                   subject_id=account_id, detail=f"{row['title']} (project #{project_id})")

    provider_column = "logo_provider" if kind == "logo" else "file_provider"
    url_column = "logo_url" if kind == "logo" else "file_url"
    if kind == "logo":
        filename = _safe_name(row["logo_filename"] or "project-logo")
        stored_mime = row["logo_mime"] or ""
    else:
        filename = _safe_name(row["file_name"] or "download.bin")
        stored_mime = row["file_mime"] or ""
    if (row[provider_column] or "gofile").lower() in ("github", "github_private"):
        return await _serve_github_asset(request, row, kind, project_id, account_id, record_download)

    if kind == "logo":
        stored_url = row["logo_url"] or ""
        code = (_gofile_file_code(row["logo_share_code"])
                or _gofile_file_code(row["logo_key"])
                or _gofile_file_code(stored_url))
        file_id = row["logo_key"]
        filename = _safe_name(row["logo_filename"] or "project-logo")
        stored_mime = row["logo_mime"] or ""
        expected_image = True
    else:
        stored_url = row["file_url"] or ""
        code = (_gofile_file_code(row["file_share_code"])
                or _gofile_file_code(row["file_key"])
                or _gofile_file_code(stored_url))
        file_id = row["file_key"]
        filename = _safe_name(row["file_name"] or "download.bin")
        stored_mime = row["file_mime"] or ""
        expected_image = False

    # Resolve the actual file UUID first. `logo_share_code`/`file_share_code`
    # can be a parent-folder code on older records; /dl/{code} returns HTML.
    code = ""
    resolved_code, direct_url = await _resolve_gofile_asset(file_id)
    if not direct_url:
        # Only use a legacy code if metadata lookup did not yield a storage URL.
        # This is a compatibility fallback, not the preferred download route.
        code = (_gofile_file_code(row["logo_share_code"] if kind == "logo" else row["file_share_code"])
                or _gofile_file_code(file_id)
                or _gofile_file_code(stored_url))
        if resolved_code:
            code = resolved_code
    if not code and not direct_url:
        return _error(
            "Gofile could not resolve this file to a storage download URL. "
            "Check that the backend token owns the file and that the account can access the Contents API.",
            502,
        )

    token = _token()
    if not token:
        return _error("Gofile storage is not configured on the backend.", 503)

    request_headers = {"Accept": "*/*"}
    # Keep the token server-side and send it to the verified Gofile storage host
    # as well as legacy code endpoints when the content is owner-restricted.
    request_headers["Authorization"] = f"Bearer {token}"
    if request.headers.get("Range"):
        request_headers["Range"] = request.headers["Range"]
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=1800)

    async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as session:
        upstream = None
        candidates = ([direct_url] if direct_url else [])
        if code:
            # gofile.is is the current documented download host. Try it first;
            # gofile.io remains only as a backward-compatible legacy fallback.
            candidates.extend([f"https://gofile.is/dl/{code}", f"https://gofile.io/dl/{code}"])
        saw_html_page = False
        for source_url in candidates:
            try:
                candidate, redirect_error = await _gofile_get_with_auth_redirects(
                    session, source_url, request_headers, max_redirects=8
                )
            except aiohttp.ClientError as exc:
                print(f"Gofile {kind} proxy connection warning: {type(exc).__name__}")
                continue
            if redirect_error:
                print(f"Gofile {kind} proxy redirect stopped: {redirect_error}")
                continue
            if candidate is None:
                continue
            if candidate.status not in (200, 206):
                candidate.release()
                continue
            candidate_type = candidate.headers.get("Content-Type", "").split(";")[0].strip().lower()
            if candidate_type in ("text/html", "application/xhtml+xml"):
                # A landing page from one host should not prevent trying the
                # alternate Gofile host; only fail after all candidates fail.
                final_url = getattr(candidate, "url", None)
                final_host = urlparse(str(final_url or source_url)).hostname or "unknown"
                print(
                    f"Gofile {kind} proxy received HTML: HTTP {candidate.status} "
                    f"from {final_host}; authenticated redirects were followed."
                )
                saw_html_page = True
                candidate.release()
                continue
            upstream = candidate
            break
        if upstream is None:
            if saw_html_page:
                return _error("Gofile still returned its HTML page after authenticated redirects. Check that GOFILE_API_TOKEN on Wispbyte is the same account used to upload this file.", 502)
            return _error("Gofile could not provide this asset. Check that the file is public and its code is valid.", 502)

        async with upstream:
            final_url = getattr(upstream, "url", None)
            if final_url is not None and not _valid_gofile_url(str(final_url)):
                return _error("Gofile redirected the asset request to an untrusted host.", 502)
            if upstream.status not in (200, 206):
                return _error(f"Gofile returned HTTP {upstream.status} for this asset.", 502)

            upstream_type = upstream.headers.get("Content-Type", "application/octet-stream").split(";")[0].strip().lower()
            if upstream_type in ("text/html", "application/xhtml+xml"):
                return _error("Gofile returned its web page instead of the raw file. The file code or Gofile permissions are invalid; re-upload this asset.", 502)

            import mimetypes
            guessed_type = mimetypes.guess_type(filename)[0] or ""
            content_type = stored_mime or guessed_type or upstream_type or "application/octet-stream"
            if expected_image and not content_type.lower().startswith("image/"):
                return _error("The uploaded logo does not have a recognized image MIME type. Re-upload it as PNG, JPG, WEBP or GIF.", 502)

            record_download()
            disposition = "inline" if expected_image else "attachment"
            safe_ascii = re.sub(r"[^A-Za-z0-9._-]", "_", filename) or ("logo" if expected_image else "download.bin")
            from urllib.parse import quote
            headers = {
                "Content-Type": content_type,
                "Content-Disposition": '{0}; filename="{1}"; filename*=UTF-8\'\'{2}'.format(disposition, safe_ascii, quote(filename)),
                "Cache-Control": "public, max-age=1800" if expected_image else "private, no-store",
                "X-Content-Type-Options": "nosniff",
                "Accept-Ranges": upstream.headers.get("Accept-Ranges", "bytes"),
            }
            for header in ("Content-Length", "Content-Range", "ETag", "Last-Modified"):
                if header in upstream.headers:
                    headers[header] = upstream.headers[header]

            response = web.StreamResponse(status=upstream.status, headers=headers)
            await response.prepare(request)
            async for chunk in upstream.content.iter_chunked(256 * 1024):
                await response.write(chunk)
            await response.write_eof()
            return response


async def admin_downloads(request):
    error = _authorized(request)
    if error: return error
    with _DB() as con:
        projects = con.execute("SELECT * FROM domain_downloads ORDER BY updated_at DESC,id DESC").fetchall()
        logs = con.execute("SELECT c.*,d.title AS project_title FROM domain_changelogs c LEFT JOIN domain_downloads d ON d.id=c.download_id ORDER BY c.release_date DESC,c.id DESC").fetchall()
    return web.json_response({"downloads": [_project(row) for row in projects], "changelogs": [dict(r) for r in logs]})


async def _read_project_form(request):
    content_type = request.headers.get("Content-Type", "")
    if "multipart/form-data" in content_type:
        form = await request.post()
        return form, form.get("logo"), form.get("file")
    data = await request.json()
    return data, None, None


async def admin_start_download_upload(request):
    error = _authorized(request)
    if error: return error
    try:
        # The upload initializer accepts metadata in a query parameter as well
        # as the legacy JSON POST body. The GET form avoids upstream gateways
        # that reject populated POST bodies before they reach aiohttp.
        if request.method == "GET":
            raw_files = request.query.get("files", "")
            if not raw_files or len(raw_files) > 16000:
                return _error("Upload file metadata is missing or too large.")
            try:
                files = json.loads(raw_files)
            except (TypeError, ValueError):
                return _error("Invalid upload file metadata.")
        else:
            data = await request.json()
            files = data.get("files") or {}
        if not isinstance(files, dict) or not files or any(kind not in ("logo", "file") for kind in files):
            return _error("Choose a project logo and/or release file.")
        # Fail before the browser sends up to 512 MiB if GitHub storage is unusable.
        try:
            await GitHubReleaseStorage().check_access()
        except GitHubStorageError as exc:
            print(f"Downloads/GitHub storage pre-flight failed: {exc}")
            return _error(str(exc), 502)
        session_id = uuid.uuid4().hex
        entries = {}
        for kind, info in files.items():
            size = int(info.get("size") or 0)
            limit = LOGO_LIMIT if kind == "logo" else FILE_LIMIT
            if size <= 0 or size > limit:
                return _error(f"{kind.title()} file size is invalid or exceeds its upload limit.")
            handle = tempfile.NamedTemporaryFile(prefix="hd-upload-", delete=False)
            handle.close()
            entries[kind] = {"path": handle.name, "filename": _safe_name(info.get("filename")),
                             "content_type": _clean(info.get("content_type"), 120), "size": size, "received": 0}
        _UPLOAD_SESSIONS[session_id] = {"files": entries, "created": time.time(), "owner": _ADMIN_ID(request)}
        summary = ", ".join(f"{kind}={entry['size']} bytes ({entry['filename']})" for kind, entry in entries.items())
        print(f"[Downloads] Upload session initialized: {summary}")
        return web.json_response({"upload_id": session_id, "chunk_size": _UPLOAD_CHUNK_MAX})
    except (TypeError, ValueError) as exc:
        print(f"[Downloads] Upload initialization rejected: {type(exc).__name__}: {str(exc)[:240]}")
        return _error("Invalid upload initialization request.")
    except Exception as exc:
        print(f"[Downloads] Upload initialization failed: {type(exc).__name__}: {str(exc)[:240]}")
        return _error("The server could not initialize the upload. Check the Wispbyte logs.", 500)


async def admin_receive_download_chunk(request):
    error = _authorized(request)
    if error: return error
    upload_id, kind = request.match_info["upload_id"], request.match_info["kind"]
    session = _UPLOAD_SESSIONS.get(upload_id)
    if not session or session.get("owner") != _ADMIN_ID(request):
        print(f"[Downloads] Upload chunk rejected: session missing or owner mismatch (kind={kind}).")
        return _error("Upload session expired. Start the upload again.", 404)
    entry = session["files"].get(kind)
    if not entry:
        print(f"[Downloads] Upload chunk rejected: unexpected file kind '{kind}'.")
        return _error("Unknown upload file.", 404)
    try: offset = int(request.query.get("offset", "-1"))
    except ValueError:
        print(f"[Downloads] Upload chunk rejected: invalid offset (kind={kind}).")
        return _error("Invalid chunk offset.")
    if offset != entry["received"]:
        print(f"[Downloads] Upload chunk offset mismatch: kind={kind}, expected={entry['received']}, got={offset}.")
        return _error("Chunk offset does not match the expected position.", 409)
    if request.content_length is not None and request.content_length > _UPLOAD_CHUNK_MAX:
        print(f"[Downloads] Upload chunk too large: kind={kind}, length={request.content_length}.")
        return _error("Chunk is too large.", 413)
    remaining = entry["size"] - entry["received"]
    if remaining <= 0:
        print(f"[Downloads] Upload chunk rejected: file already complete (kind={kind}).")
        return _error("This file is already complete.", 409)
    written = 0
    try:
        with open(entry["path"], "r+b") as target:
            target.seek(offset)
            async for chunk in request.content.iter_chunked(256 * 1024):
                written += len(chunk)
                if written > _UPLOAD_CHUNK_MAX or written > remaining:
                    print(f"[Downloads] Upload chunk overflow: kind={kind}, offset={offset}, bytes={written}.")
                    return _error("Chunk exceeds the allowed size.", 413)
                target.write(chunk)
    except Exception as exc:
        print(f"[Downloads] Failed to write upload chunk: kind={kind}, offset={offset}, {type(exc).__name__}: {str(exc)[:240]}")
        return _error("The server could not write this upload chunk. Check the Wispbyte logs.", 500)
    if written <= 0:
        print(f"[Downloads] Empty upload chunk received: kind={kind}, offset={offset}.")
        return _error("Empty upload chunk.")
    entry["received"] += written
    if entry["received"] == entry["size"]:
        print(f"[Downloads] Upload file fully received: kind={kind}, filename={entry['filename']}, size={entry['size']} bytes.")
    return web.json_response({"ok": True, "received": entry["received"], "size": entry["size"]})


def _discard_upload_session(session_id):
    session = _UPLOAD_SESSIONS.pop(session_id, None)
    if not session: return
    for entry in session.get("files", {}).values():
        try: os.unlink(entry["path"])
        except OSError: pass


async def admin_save_download(request):
    error = _authorized(request)
    if error: return error
    try:
        data, logo_field, file_field = await _read_project_form(request)
        upload_session_id = str(data.get("upload_session_id") or "").strip()
        upload_session = _UPLOAD_SESSIONS.get(upload_session_id) if upload_session_id else None
        if upload_session_id and (not upload_session or upload_session.get("owner") != _ADMIN_ID(request)):
            return _error("Upload session expired. Please upload the files again.", 404)
        if upload_session_id:
            for kind, entry in upload_session["files"].items():
                if entry["received"] != entry["size"]:
                    print(f"[Downloads] Finalize blocked: {kind} incomplete ({entry['received']}/{entry['size']} bytes).")
                    return _error(f"{kind.title()} upload is incomplete ({entry['received']} of {entry['size']} bytes).", 400)
            if "logo" in upload_session["files"]:
                entry = upload_session["files"]["logo"]
                logo_field = SimpleNamespace(file=open(entry["path"], "rb"), filename=entry["filename"], content_type=entry["content_type"])
            if "file" in upload_session["files"]:
                entry = upload_session["files"]["file"]
                file_field = SimpleNamespace(file=open(entry["path"], "rb"), filename=entry["filename"], content_type=entry["content_type"])
        project_id = int(data.get("id") or 0)
        title = _clean(data.get("title"), 100)
        version = _clean(data.get("version"), 40)
        description = _clean(data.get("description"), 3000)
        video_url = _clean(data.get("video_url"), 500)
        status = _clean(data.get("status") or "Up to Date", 30)
        published = 1 if str(data.get("published", "false")).lower() in ("1", "true", "yes", "on") else 0
        if not title or not version:
            return _error("Project title and version are required.")
        if status not in STATUSES:
            return _error("Invalid project status.")
        if video_url:
            parsed = urlparse(video_url)
            if parsed.scheme != "https" or parsed.netloc not in ("youtube.com", "www.youtube.com", "youtu.be", "www.youtube-nocookie.com"):
                return _error("Showcase video must be a valid HTTPS YouTube URL.")
        now = int(time.time())
        with _DB() as con:
            old = con.execute("SELECT * FROM domain_downloads WHERE id=?", (project_id,)).fetchone() if project_id else None
            if project_id and not old:
                return _error("Project not found.", 404)
            if not project_id and (logo_field is None or file_field is None):
                return _error("A new project requires both a logo and a release file.")
            if old:
                slug = old["slug"]
            else:
                base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:55] or "project"
                slug = base
                suffix = 2
                while con.execute("SELECT 1 FROM domain_downloads WHERE slug=?", (slug,)).fetchone():
                    slug = f"{base}-{suffix}"
                    suffix += 1

        # New uploads always go to GitHub. Existing Gofile assets are left intact
        # until their replacements are uploaded, so a partial migration does not
        # break a currently published project.
        print(f"[Downloads] Saving project '{title}': logo={'yes' if logo_field else 'keep'}, release_file={'yes' if file_field else 'keep'}.")
        logo = await _upload_github_logo(logo_field, slug) if logo_field else None
        if logo:
            print(f"[Downloads] Project logo stored: {logo['name']} ({logo['size']} bytes).")
        release = await _upload_github_release(file_field, slug, title, version) if file_field else None
        if release:
            print(f"[Downloads] Release file stored: {release['name']} ({release['size']} bytes).")
        if not old and (not logo or not release):
            return _error("A new project requires both a logo and a release file.")

        if old:
            legacy_asset_ids = []
            if logo and (old["logo_provider"] or "gofile").lower() == "gofile" and old["logo_key"]:
                legacy_asset_ids.append(old["logo_key"])
            if release and (old["file_provider"] or "gofile").lower() == "gofile" and old["file_key"]:
                legacy_asset_ids.append(old["file_key"])
            values = {
                "logo_key": logo["key"] if logo else old["logo_key"],
                "logo_filename": logo["name"] if logo else old["logo_filename"],
                "logo_url": logo["url"] if logo else old["logo_url"],
                "logo_share_code": "" if logo else old["logo_share_code"],
                "logo_mime": logo["mime"] if logo else old["logo_mime"],
                "logo_provider": logo["provider"] if logo else (old["logo_provider"] or "gofile"),
                "file_key": release["key"] if release else old["file_key"],
                "file_name": release["name"] if release else old["file_name"],
                "file_url": release["url"] if release else old["file_url"],
                "file_share_code": "" if release else old["file_share_code"],
                "file_mime": release["mime"] if release else old["file_mime"],
                "file_provider": release["provider"] if release else (old["file_provider"] or "gofile"),
                "file_size": release["size"] if release else old["file_size"],
            }
            with _DB() as con:
                con.execute("""UPDATE domain_downloads SET title=?,version=?,description=?,video_url=?,status=?,published=?,
                    logo_key=?,logo_filename=?,logo_url=?,logo_share_code=?,logo_mime=?,logo_provider=?,
                    file_key=?,file_name=?,file_url=?,file_share_code=?,file_mime=?,file_provider=?,file_size=?,updated_at=? WHERE id=?""",
                    (title, version, description, video_url, status, published,
                     values["logo_key"], values["logo_filename"], values["logo_url"], values["logo_share_code"], values["logo_mime"], values["logo_provider"],
                     values["file_key"], values["file_name"], values["file_url"], values["file_share_code"], values["file_mime"], values["file_provider"], values["file_size"], now, project_id))
            if legacy_asset_ids:
                try:
                    await _delete_gofile(legacy_asset_ids)
                except Exception as cleanup_error:
                    print(f"Legacy Gofile replaced-asset cleanup warning: {type(cleanup_error).__name__}")
        else:
            with _DB() as con:
                con.execute("""INSERT INTO domain_downloads(slug,title,version,description,video_url,status,published,
                    logo_key,logo_filename,logo_url,logo_share_code,logo_mime,logo_provider,
                    file_key,file_name,file_url,file_share_code,file_mime,file_provider,file_size,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (slug,title,version,description,video_url,status,published,
                     logo["key"],logo["name"],logo["url"],"",logo["mime"],logo["provider"],
                     release["key"],release["name"],release["url"],"",release["mime"],release["provider"],release["size"],now,now))
        if callable(_AUDIT):
            _AUDIT("admin", "Download project saved", actor_id=_ADMIN_ID(request), detail=f"{title} (project #{project_id or 'new'})")
        return web.json_response({"ok": True, "id": project_id or None})
    except ValueError as exc:
        return _error(str(exc))
    except GitHubStorageError as exc:
        print(f"Downloads/GitHub save failed: {type(exc).__name__}: {exc}")
        return _error(str(exc), 502)
    except (aiohttp.ClientError, RuntimeError) as exc:
        print(f"[Downloads] Save failed: {type(exc).__name__}: {str(exc)[:320]}")
        return _error("The upload could not be completed. Check the Wispbyte server logs and GitHub configuration.", 502)
    except Exception as exc:
        # Do not let an unexpected release-streaming error disappear as an
        # unhandled aiohttp 500 with no actionable detail in the admin panel.
        print(f"[Downloads] Unexpected save failure: {type(exc).__name__}: {str(exc)[:320]}")
        return _error("An unexpected error interrupted the upload. Check the Wispbyte logs for the Downloads error details.", 500)
    finally:
        for field in (locals().get("logo_field"), locals().get("file_field")):
            try:
                if field and getattr(field, "file", None): field.file.close()
            except Exception: pass
        if locals().get("upload_session_id"):
            _discard_upload_session(upload_session_id)


async def admin_delete_download(request):
    error = _authorized(request)
    if error: return error
    project_id = int(request.match_info["download_id"])
    with _DB() as con:
        project = con.execute("SELECT logo_key,file_key,logo_provider,file_provider FROM domain_downloads WHERE id=?", (project_id,)).fetchone()
        if not project:
            return _error("Project not found.", 404)
        asset_ids = []
        if (project["logo_provider"] or "gofile").lower() == "gofile":
            asset_ids.append(project["logo_key"])
        if (project["file_provider"] or "gofile").lower() == "gofile":
            asset_ids.append(project["file_key"])
    try:
        await _delete_gofile(asset_ids)
    except Exception as cleanup_error:
        print(f"Legacy Gofile project-delete cleanup warning: {type(cleanup_error).__name__}")
    with _DB() as con:
        con.execute("DELETE FROM domain_changelogs WHERE download_id=?", (project_id,))
        con.execute("DELETE FROM domain_downloads WHERE id=?", (project_id,))
    if callable(_AUDIT):
        _AUDIT("admin", "Download project deleted", actor_id=_ADMIN_ID(request), detail=f"Project #{project_id}")
    return web.json_response({"ok": True})


async def admin_save_changelog(request):
    error = _authorized(request)
    if error: return error
    try:
        data = await request.json()
        log_id = int(data.get("id") or 0)
        project_id = int(data.get("download_id") or 0)
    except (TypeError, ValueError):
        return _error("Invalid project or change-log ID.")
    version = _clean(data.get("version"), 40)
    release_date = _clean(data.get("release_date"), 10)
    notes = _clean(data.get("notes"), 8000)
    published = 1 if data.get("published") is True or str(data.get("published")).lower() == "true" else 0
    if not version or not notes:
        return _error("Version and update notes are required.")
    try:
        from datetime import date
        date.fromisoformat(release_date)
    except ValueError:
        return _error("Release date must use YYYY-MM-DD.")
    now = int(time.time())
    with _DB() as con:
        if not con.execute("SELECT 1 FROM domain_downloads WHERE id=?", (project_id,)).fetchone():
            return _error("Project not found.", 404)
        if log_id:
            count = con.execute("UPDATE domain_changelogs SET download_id=?,version=?,release_date=?,notes=?,published=?,updated_at=? WHERE id=?",
                                (project_id,version,release_date,notes,published,now,log_id)).rowcount
            if not count: return _error("Change-log entry not found.", 404)
        else:
            con.execute("INSERT INTO domain_changelogs(download_id,version,release_date,notes,published,created_at,updated_at) VALUES(?,?,?,?,?,?,?)",
                        (project_id,version,release_date,notes,published,now,now))
    if callable(_AUDIT):
        _AUDIT("admin", "Change-log entry saved", actor_id=_ADMIN_ID(request), detail=f"Project #{project_id}, version {version}")
    return web.json_response({"ok": True})


async def admin_delete_changelog(request):
    error = _authorized(request)
    if error: return error
    with _DB() as con:
        count = con.execute("DELETE FROM domain_changelogs WHERE id=?", (int(request.match_info["changelog_id"]),)).rowcount
    if count and callable(_AUDIT):
        _AUDIT("admin", "Change-log entry deleted", actor_id=_ADMIN_ID(request), detail=f"Change-log #{request.match_info['changelog_id']}")
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


def routes(app):
    app.router.add_get("/domain/downloads", public_downloads)
    app.router.add_get("/domain/downloads/{download_id}/{asset_kind}", public_asset, allow_head=True)
    app.router.add_get("/domain/admin/downloads", admin_downloads)
    app.router.add_get("/domain/admin/download-upload/start", admin_start_download_upload)
    app.router.add_post("/domain/admin/download-upload/start", admin_start_download_upload)
    app.router.add_put("/domain/admin/download-upload/{upload_id}/{kind}", admin_receive_download_chunk)
    app.router.add_post("/domain/admin/download", admin_save_download)
    # Backward-compatible alias for cached admin pages that still finalize at
    # /download/complete. Without this exact POST route, aiohttp can match the
    # DELETE /download/{download_id} route and return HTTP 405 for "complete".
    app.router.add_post("/domain/admin/download/complete", admin_save_download)
    app.router.add_delete("/domain/admin/download/{download_id}", admin_delete_download)
    app.router.add_post("/domain/admin/changelog", admin_save_changelog)
    app.router.add_delete("/domain/admin/changelog/{changelog_id}", admin_delete_changelog)
