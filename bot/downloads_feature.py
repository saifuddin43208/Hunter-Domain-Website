"""Hunter Domain Downloads feature using Gofile for file storage.

Project metadata and Gofile asset references are stored in the existing SQLite
 database. Gofile API credentials are read only from the bot process environment.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import quote

import aiohttp
from aiohttp import web

_DB = None
_ADMIN_ID = None
_ADMIN_ERROR = None

STATUSES = {"Up to Date", "Outdated", "Updating", "Discontinued"}
LOGO_LIMIT = 5 * 1024 * 1024
FILE_LIMIT = 512 * 1024 * 1024
GOFILE_UPLOAD_URL = "https://upload.gofile.io/uploadfile"
GOFILE_API_BASE = "https://api.gofile.io"


def init(db_factory, admin_id, admin_error):
    """Create feature tables and retain trusted application callbacks."""
    global _DB, _ADMIN_ID, _ADMIN_ERROR
    _DB, _ADMIN_ID, _ADMIN_ERROR = db_factory, admin_id, admin_error
    with _DB() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS domain_downloads (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          slug TEXT NOT NULL UNIQUE,
          title TEXT NOT NULL,
          version TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '',
          video_url TEXT NOT NULL DEFAULT '',
          status TEXT NOT NULL DEFAULT 'Up to Date',
          published INTEGER NOT NULL DEFAULT 0,
          logo_key TEXT NOT NULL,
          logo_filename TEXT NOT NULL,
          file_key TEXT NOT NULL,
          file_name TEXT NOT NULL,
          file_size INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        );
        CREATE TABLE IF NOT EXISTS domain_changelogs (
          id INTEGER PRIMARY KEY AUTOINCREMENT,
          download_id INTEGER NOT NULL,
          version TEXT NOT NULL,
          release_date TEXT NOT NULL,
          notes TEXT NOT NULL,
          published INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL,
          updated_at INTEGER NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_domain_changelog_project
          ON domain_changelogs(download_id, release_date DESC, id DESC);
        """)


def _token() -> str:
    # GOFILE_TOKEN is accepted as an alias for installations that already use it.
    return (os.getenv("GOFILE_API_TOKEN") or os.getenv("GOFILE_TOKEN") or "").strip()


def _folder_id() -> str:
    # This must be the actual folder UUID, not a public share code.
    return (
        os.getenv("GOFILE_FOLDER_ID")
        or os.getenv("GOFILE_DESTINATION_FOLDER_ID")
        or ""
    ).strip()


def _headers() -> dict[str, str]:
    token = _token()
    if not token:
        raise RuntimeError(
            "Gofile is not configured. Add GOFILE_API_TOKEN to the bot .env file."
        )
    return {"Authorization": f"Bearer {token}"}


def _safe_name(value: str) -> str:
    value = Path(str(value or "").replace("\\", "/")).name
    value = re.sub(r"[^A-Za-z0-9._ ()-]", "_", value)[:120].strip(" .")
    return value or "download.bin"


def _image_type(path: str) -> str | None:
    with open(path, "rb") as stream:
        header = stream.read(16)
    if header.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if header.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if header.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if header.startswith(b"RIFF") and header[8:12] == b"WEBP":
        return "image/webp"
    return None


def _asset_data(asset_value: str) -> dict:
    """Decode the JSON asset reference stored in the legacy *_key columns."""
    if not asset_value:
        return {}
    try:
        value = json.loads(asset_value)
        return value if isinstance(value, dict) else {}
    except (TypeError, ValueError):
        # Old R2 object keys are intentionally not treated as public Gofile URLs.
        return {}


def _asset_url(asset_value: str, filename: str, inline: bool) -> str:
    asset = _asset_data(asset_value)
    content_id = str(asset.get("id") or "").strip()
    code = str(asset.get("code") or "").strip()

    if inline and content_id:
        servers = asset.get("servers") or []
        if isinstance(servers, list):
            for server in servers:
                server = str(server or "").strip()
                if re.fullmatch(r"[A-Za-z0-9-]+", server):
                    safe_filename = quote(_safe_name(filename), safe="")
                    return f"https://{server}.gofile.io/download/web/{quote(content_id, safe='')}/{safe_filename}"

    # The standard Gofile share page works without the Premium direct-link API.
    if code:
        return f"https://gofile.io/d/{quote(code, safe='')}"
    return ""


def _project_dict(row, include_file=True):
    d = dict(row)
    result = {
        "id": d["id"], "slug": d["slug"], "title": d["title"],
        "version": d["version"], "description": d["description"],
        "video_url": d["video_url"], "status": d["status"],
        "published": bool(d["published"]),
        "logo_url": _asset_url(d["logo_key"], d["logo_filename"], True),
        "file_name": d["file_name"], "file_size": d["file_size"],
        "created_at": d["created_at"], "updated_at": d["updated_at"],
    }
    if include_file and d["status"] != "Discontinued":
        result["download_url"] = _asset_url(d["file_key"], d["file_name"], False)
    else:
        result["download_url"] = ""
    return result


async def _gofile_upload(path: str, filename: str, content_type: str) -> dict:
    """Upload one local temporary file to Gofile and return its asset metadata."""
    headers = _headers()
    timeout = aiohttp.ClientTimeout(total=900, connect=30, sock_read=900)
    form = aiohttp.FormData()
    folder_id = _folder_id()
    if folder_id:
        form.add_field("folderId", folder_id)

    with open(path, "rb") as stream:
        form.add_field(
            "file", stream, filename=filename,
            content_type=content_type or "application/octet-stream",
        )
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(GOFILE_UPLOAD_URL, data=form, headers=headers) as response:
                try:
                    payload = await response.json(content_type=None)
                except Exception:
                    body = (await response.text())[:500]
                    raise RuntimeError(f"Gofile returned an unreadable response (HTTP {response.status}): {body}")

    if response.status >= 400 or payload.get("status") != "ok":
        status = str(payload.get("status") or f"HTTP {response.status}")
        raise RuntimeError(f"Gofile upload failed: {status}")

    data = payload.get("data") or {}
    content_id = str(data.get("id") or "").strip()
    code = str(data.get("code") or "").strip()
    if not content_id or not code:
        raise RuntimeError("Gofile upload succeeded but did not return a file ID and share code.")

    servers = data.get("servers") or []
    if not isinstance(servers, list):
        servers = []
    return {
        "id": content_id,
        "code": code,
        "servers": [str(s) for s in servers if isinstance(s, str)],
        "download_page": str(data.get("downloadPage") or ""),
        "size": int(data.get("size") or os.path.getsize(path)),
    }


async def _delete_gofile_asset(asset_value: str) -> None:
    asset = _asset_data(asset_value)
    content_id = str(asset.get("id") or "").strip()
    if not content_id:
        return
    try:
        timeout = aiohttp.ClientTimeout(total=45, connect=15)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.delete(
                f"{GOFILE_API_BASE}/contents",
                headers=_headers(),
                json={"contentsId": content_id},
            ) as response:
                payload = await response.json(content_type=None)
                if response.status >= 400 or payload.get("status") != "ok":
                    print("Gofile asset cleanup failed:", payload.get("status", response.status))
    except Exception as exc:
        # Metadata changes should not be rolled back just because remote cleanup failed.
        print("Gofile asset cleanup failed:", exc)


def _is_admin(request):
    return bool(_ADMIN_ID and _ADMIN_ID(request))


def _bad(message: str, status: int = 400):
    return _ADMIN_ERROR(message, status) if _ADMIN_ERROR else web.json_response({"ok": False, "error": message}, status=status)


async def public_downloads(request):
    try:
        with _DB() as con:
            rows = con.execute(
                "SELECT * FROM domain_downloads WHERE published=1 ORDER BY updated_at DESC,id DESC"
            ).fetchall()
            items = []
            for row in rows:
                item = _project_dict(row)
                logs = con.execute(
                    "SELECT id,version,release_date,notes FROM domain_changelogs "
                    "WHERE download_id=? AND published=1 ORDER BY release_date DESC,id DESC",
                    (row["id"],),
                ).fetchall()
                item["changelogs"] = [dict(log) for log in logs]
                items.append(item)
        return web.json_response({"items": items})
    except Exception as exc:
        print("Public downloads error:", exc)
        return web.json_response({"error": "downloads_unavailable"}, status=503)


async def admin_downloads(request):
    if not _is_admin(request):
        return _bad("Admin session expired. Sign in again.", 401)
    try:
        with _DB() as con:
            rows = con.execute("SELECT * FROM domain_downloads ORDER BY updated_at DESC,id DESC").fetchall()
            logs = con.execute(
                "SELECT cl.*,d.title AS project_title FROM domain_changelogs cl "
                "JOIN domain_downloads d ON d.id=cl.download_id ORDER BY cl.release_date DESC,cl.id DESC"
            ).fetchall()
        admin_projects = []
        for row in rows:
            item = dict(row)
            item.pop("logo_key", None)
            item.pop("file_key", None)
            admin_projects.append(item)
        return web.json_response({
            "ok": True,
            "downloads": admin_projects,
            "changelogs": [dict(row) for row in logs],
        })
    except Exception as exc:
        print("Admin downloads read error:", exc)
        return _bad("Could not load downloads.", 503)


async def save_download(request):
    if not _is_admin(request):
        return _bad("Admin session expired. Sign in again.", 401)

    temp_paths, created_assets, old_assets = [], [], []
    try:
        reader = await request.multipart()
        fields, uploads = {}, {}
        async for part in reader:
            if part.filename:
                name = part.name
                if name not in ("logo", "file"):
                    return _bad("Unexpected upload field.")
                fd, temp_path = tempfile.mkstemp(prefix="hd-download-")
                temp_paths.append(temp_path)
                size = 0
                limit = LOGO_LIMIT if name == "logo" else FILE_LIMIT
                safe_filename = _safe_name(part.filename)
                with os.fdopen(fd, "wb") as target:
                    while True:
                        chunk = await part.read_chunk(size=1024 * 1024)
                        if not chunk:
                            break
                        size += len(chunk)
                        if size > limit:
                            return _bad("Logo limit is 5 MiB; release file limit is 512 MiB.", 413)
                        target.write(chunk)
                if size == 0:
                    return _bad("Uploaded files cannot be empty.")
                uploads[name] = {"path": temp_path, "filename": safe_filename, "size": size}
            else:
                fields[part.name] = await part.text()

        title = str(fields.get("title", "")).strip()[:100]
        version = str(fields.get("version", "")).strip()[:32]
        description = str(fields.get("description", "")).strip()[:2000]
        video_url = str(fields.get("video_url", "")).strip()[:500]
        status = str(fields.get("status", "Up to Date")).strip()
        published = 1 if str(fields.get("published", "true")).lower() in ("1", "true", "yes", "on") else 0
        raw_id = str(fields.get("id", "")).strip()

        if not title or not version:
            return _bad("Project title and version are required.")
        if status not in STATUSES:
            return _bad("Choose a valid project status.")
        if video_url:
            from urllib.parse import urlparse
            parsed = urlparse(video_url)
            host = (parsed.hostname or "").lower()
            if parsed.scheme != "https" or host not in {
                "youtube.com", "www.youtube.com", "m.youtube.com", "youtu.be", "www.youtu.be"
            }:
                return _bad("Showcase video must be an HTTPS YouTube URL.")
        try:
            project_id = int(raw_id) if raw_id else None
        except ValueError:
            return _bad("Invalid project ID.")

        old = None
        if project_id:
            with _DB() as con:
                old = con.execute("SELECT * FROM domain_downloads WHERE id=?", (project_id,)).fetchone()
            if old is None:
                return _bad("Project not found.", 404)
        if old is None and not {"logo", "file"}.issubset(uploads):
            return _bad("A new project needs both a logo and a release file.")

        uploaded = {}
        for field in ("logo", "file"):
            if field not in uploads:
                continue
            info = uploads[field]
            if field == "logo":
                content_type = _image_type(info["path"])
                if not content_type:
                    return _bad("Logo must be PNG, JPG, GIF or WebP.")
                ext = {"image/png": ".png", "image/jpeg": ".jpg", "image/gif": ".gif", "image/webp": ".webp"}[content_type]
                filename = Path(info["filename"]).stem[:80] + ext
            else:
                content_type = "application/octet-stream"
                filename = info["filename"]

            asset = await _gofile_upload(info["path"], filename, content_type)
            asset_json = json.dumps(asset, separators=(",", ":"))
            uploaded[field] = (asset_json, filename, info["size"])
            created_assets.append(asset_json)

        now = int(time.time())
        with _DB() as con:
            if old is not None:
                old_logo = (old["logo_key"], old["logo_filename"], 0)
                old_file = (old["file_key"], old["file_name"], old["file_size"])
                logo_key, logo_name, _ = uploaded.get("logo", old_logo)
                file_key, file_name, file_size = uploaded.get("file", old_file)
                if "logo" in uploaded:
                    old_assets.append(old["logo_key"])
                if "file" in uploaded:
                    old_assets.append(old["file_key"])
                con.execute(
                    "UPDATE domain_downloads SET title=?,version=?,description=?,video_url=?,status=?,published=?,"
                    "logo_key=?,logo_filename=?,file_key=?,file_name=?,file_size=?,updated_at=? WHERE id=?",
                    (title, version, description, video_url, status, published, logo_key, logo_name,
                     file_key, file_name, file_size, now, project_id),
                )
            else:
                base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-") or "project"
                slug, suffix = base, 2
                while con.execute("SELECT 1 FROM domain_downloads WHERE slug=?", (slug,)).fetchone():
                    slug, suffix = f"{base}-{suffix}", suffix + 1
                logo_key, logo_name, _ = uploaded["logo"]
                file_key, file_name, file_size = uploaded["file"]
                cur = con.execute(
                    "INSERT INTO domain_downloads(slug,title,version,description,video_url,status,published,"
                    "logo_key,logo_filename,file_key,file_name,file_size,created_at,updated_at) "
                    "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    (slug, title, version, description, video_url, status, published,
                     logo_key, logo_name, file_key, file_name, file_size, now, now),
                )
                project_id = cur.lastrowid

        for asset in old_assets:
            await _delete_gofile_asset(asset)
        return web.json_response({"ok": True, "id": project_id})

    except RuntimeError as exc:
        for asset in created_assets:
            await _delete_gofile_asset(asset)
        return _bad(str(exc), 503)
    except Exception as exc:
        for asset in created_assets:
            await _delete_gofile_asset(asset)
        print("Save download failed:", exc)
        return _bad("Could not save the project. Check Gofile configuration and try again.", 500)
    finally:
        for path in temp_paths:
            try:
                os.remove(path)
            except OSError:
                pass


async def delete_download(request):
    if not _is_admin(request):
        return _bad("Admin session expired. Sign in again.", 401)
    try:
        project_id = int(request.match_info["download_id"])
    except ValueError:
        return _bad("Invalid project ID.")
    with _DB() as con:
        row = con.execute("SELECT logo_key,file_key FROM domain_downloads WHERE id=?", (project_id,)).fetchone()
        if row is None:
            return _bad("Project not found.", 404)
        con.execute("DELETE FROM domain_changelogs WHERE download_id=?", (project_id,))
        con.execute("DELETE FROM domain_downloads WHERE id=?", (project_id,))
    await _delete_gofile_asset(row["logo_key"])
    await _delete_gofile_asset(row["file_key"])
    return web.json_response({"ok": True})


async def save_changelog(request):
    if not _is_admin(request):
        return _bad("Admin session expired. Sign in again.", 401)
    try:
        data = await request.json()
    except Exception:
        return _bad("Invalid request.")
    if not isinstance(data, dict):
        return _bad("Invalid request.")
    try:
        project_id = int(data.get("download_id", 0))
    except (TypeError, ValueError):
        return _bad("Choose a project.")
    version = str(data.get("version", "")).strip()[:32]
    release_date = str(data.get("release_date", "")).strip()
    notes = str(data.get("notes", "")).strip()[:8000]
    published = 1 if data.get("published") in (True, 1, "true", "1", "yes", "on") else 0
    if not version or not notes:
        return _bad("Version and update notes are required.")
    try:
        datetime.strptime(release_date, "%Y-%m-%d")
    except ValueError:
        return _bad("Enter a valid release date.")
    with _DB() as con:
        if not con.execute("SELECT 1 FROM domain_downloads WHERE id=?", (project_id,)).fetchone():
            return _bad("Project not found.", 404)
        entry_id = data.get("id")
        if entry_id:
            try:
                entry_id = int(entry_id)
            except (TypeError, ValueError):
                return _bad("Invalid change-log ID.")
            changed = con.execute(
                "UPDATE domain_changelogs SET download_id=?,version=?,release_date=?,notes=?,published=?,updated_at=? WHERE id=?",
                (project_id, version, release_date, notes, published, int(time.time()), entry_id),
            ).rowcount
            if not changed:
                return _bad("Change-log entry not found.", 404)
        else:
            now = int(time.time())
            con.execute(
                "INSERT INTO domain_changelogs(download_id,version,release_date,notes,published,created_at,updated_at) "
                "VALUES(?,?,?,?,?,?,?)",
                (project_id, version, release_date, notes, published, now, now),
            )
    return web.json_response({"ok": True})


async def delete_changelog(request):
    if not _is_admin(request):
        return _bad("Admin session expired. Sign in again.", 401)
    try:
        entry_id = int(request.match_info["entry_id"])
    except ValueError:
        return _bad("Invalid change-log ID.")
    with _DB() as con:
        changed = con.execute("DELETE FROM domain_changelogs WHERE id=?", (entry_id,)).rowcount
    return web.json_response({"ok": bool(changed)}, status=200 if changed else 404)


def routes(app):
    # Existing multipart upload handlers stream data to temporary files. Keep the
    # application's request limit above the supported maximum release size.
    try:
        app._client_max_size = max(int(getattr(app, "_client_max_size", 1024 * 1024)), FILE_LIMIT + 10 * 1024 * 1024)
    except Exception:
        pass

    app.router.add_get("/domain/downloads", public_downloads)
    app.router.add_get("/domain/admin/downloads", admin_downloads)
    app.router.add_post("/domain/admin/download", save_download)
    app.router.add_delete("/domain/admin/download/{download_id}", delete_download)
    app.router.add_post("/domain/admin/changelog", save_changelog)
    app.router.add_delete("/domain/admin/changelog/{entry_id}", delete_changelog)
