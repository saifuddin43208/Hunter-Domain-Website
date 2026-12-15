"""Hunter Domain Downloads API backed by Gofile and the existing SQLite DB."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from urllib.parse import urlparse

from aiohttp import web
import aiohttp

_DB = None
_ADMIN_ID = None
_ADMIN_ERROR = None
STATUSES = {"Up to Date", "Outdated", "Updating", "Discontinued"}
LOGO_LIMIT = 5 * 1024 * 1024
FILE_LIMIT = 512 * 1024 * 1024
GOFILE_UPLOAD_URL = "https://upload.gofile.io/uploadfile"


def init(db_factory, admin_id, admin_error):
    global _DB, _ADMIN_ID, _ADMIN_ERROR
    _DB, _ADMIN_ID, _ADMIN_ERROR = db_factory, admin_id, admin_error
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
        CREATE INDEX IF NOT EXISTS idx_domain_changelog_project
          ON domain_changelogs(download_id, release_date DESC, id DESC);
        """)
        # Additive migrations only; never discard existing download records.
        for column, definition in (
            ("logo_url", "TEXT NOT NULL DEFAULT ''"),
            ("file_url", "TEXT NOT NULL DEFAULT ''"),
            ("logo_share_code", "TEXT NOT NULL DEFAULT ''"),
            ("file_share_code", "TEXT NOT NULL DEFAULT ''"),
        ):
            columns = {r["name"] for r in con.execute("PRAGMA table_info(domain_downloads)")}
            if column not in columns:
                con.execute(f"ALTER TABLE domain_downloads ADD COLUMN {column} {definition}")


def _token():
    return (os.getenv("GOFILE_API_TOKEN") or os.getenv("GOFILE_TOKEN") or "").strip()


def _folder_id():
    return (os.getenv("GOFILE_FOLDER_ID") or os.getenv("GOFILE_DESTINATION_FOLDER_ID") or "").strip()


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


async def _upload_gofile(field, limit):
    if field is None:
        return None
    token = _token()
    if not token:
        raise RuntimeError("Gofile is not configured. Add GOFILE_API_TOKEN to the bot environment.")
    folder = _folder_id()
    if not folder:
        raise RuntimeError("Gofile destination is not configured. Add GOFILE_FOLDER_ID to the bot environment.")
    if limit == LOGO_LIMIT and not str(getattr(field, "content_type", "")).lower().startswith("image/"):
        raise ValueError("Project logo must be an image file.")
    content = field.file.read(limit + 1)
    if len(content) > limit:
        raise ValueError(f"{field.filename} exceeds the {limit // (1024 * 1024)} MB upload limit.")
    if not content:
        raise ValueError(f"{field.filename} is empty.")
    form = aiohttp.FormData()
    form.add_field("file", content, filename=_safe_name(field.filename),
                   content_type=field.content_type or "application/octet-stream")
    form.add_field("folderId", folder)
    timeout = aiohttp.ClientTimeout(total=900, sock_connect=30, sock_read=900)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.post(GOFILE_UPLOAD_URL, data=form,
                                headers={"Authorization": f"Bearer {token}"}) as response:
            payload = await response.json(content_type=None)
            if response.status >= 400 or payload.get("status") != "ok":
                raise RuntimeError(f"Gofile upload failed (HTTP {response.status}). Check the Gofile token and destination folder.")
    data = payload.get("data") or {}
    file_id = str(data.get("id") or "")
    page = str(data.get("downloadPage") or "")
    share_code = str(data.get("code") or "")
    if not file_id or not page:
        raise RuntimeError("Gofile returned an incomplete upload response.")
    parsed = urlparse(page)
    if parsed.scheme != "https" or not parsed.netloc or not parsed.netloc.endswith("gofile.io"):
        raise RuntimeError("Gofile returned an unexpected download URL; upload was not saved.")
    return {"id": file_id, "url": page, "code": share_code,
            "name": str(data.get("name") or _safe_name(field.filename)),
            "size": int(data.get("size") or len(content))}



async def _delete_gofile(content_ids):
    ids = [str(value).strip() for value in content_ids if value and not str(value).startswith("http") ]
    if not ids or not _token():
        return
    timeout = aiohttp.ClientTimeout(total=60, sock_connect=20, sock_read=40)
    async with aiohttp.ClientSession(timeout=timeout) as session:
        async with session.delete(
            "https://api.gofile.io/contents",
            json={"contentsId": ",".join(ids)},
            headers={"Authorization": f"Bearer {_token()}"},
        ) as response:
            payload = await response.json(content_type=None)
            if response.status >= 400 or payload.get("status") != "ok":
                raise RuntimeError(f"Gofile content cleanup failed (HTTP {response.status}).")

def _legacy_url(value, code=""):
    value = str(value or "").strip()
    if value.startswith("https://"):
        return value
    code = str(code or "").strip()
    return f"https://gofile.io/d/{code}" if code else ""


def _project(row, changelogs=None, *, public=False):
    d = dict(row)
    status = d.get("status") or "Up to Date"
    project_id = int(d["id"])
    if public:
        # Gofile's share/downloadPage URLs are HTML pages, not image or raw-file URLs.
        # Serve assets through our backend so the owner token stays server-side.
        logo_url = f"/domain/downloads/{project_id}/logo" if (d.get("logo_key") or d.get("logo_url")) else ""
        file_url = f"/domain/downloads/{project_id}/file" if (d.get("file_key") or d.get("file_url")) else ""
    else:
        logo_url = d.get("logo_url") or _legacy_url(d.get("logo_key"), d.get("logo_share_code"))
        file_url = d.get("file_url") or _legacy_url(d.get("file_key"), d.get("file_share_code"))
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
    with _DB() as con:
        projects = con.execute("SELECT * FROM domain_downloads WHERE published=1 ORDER BY title COLLATE NOCASE,id").fetchall()
        result = []
        for row in projects:
            logs = con.execute("SELECT version,release_date,notes FROM domain_changelogs WHERE download_id=? AND published=1 ORDER BY release_date DESC,id DESC", (row["id"],)).fetchall()
            result.append(_project(row, [dict(x) for x in logs], public=True))
    return web.json_response({"items": result})



def _gofile_code(value, stored_page):
    """Return the public Gofile code, falling back to a code embedded in its page URL."""
    code = str(value or "").strip()
    if code:
        return code
    page = str(stored_page or "").strip()
    try:
        parsed = urlparse(page)
        if parsed.scheme == "https" and (
            parsed.hostname == "gofile.io" or parsed.hostname == "gofile.is"
            or (parsed.hostname or "").endswith(".gofile.io")
            or (parsed.hostname or "").endswith(".gofile.is")
        ):
            parts = [part for part in parsed.path.split("/") if part]
            if len(parts) >= 2 and parts[0] in ("d", "dl"):
                return parts[1]
    except Exception:
        pass
    return ""


async def public_asset(request):
    """Stream an uploaded Gofile logo or release without exposing the Gofile token."""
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

    if kind == "logo":
        code = _gofile_code(row["logo_share_code"], row["logo_url"])
        if not code:
            code = str(row["logo_key"] or "").strip()
        filename = _safe_name(row["logo_filename"] or "project-logo")
        expected_image = True
    else:
        code = _gofile_code(row["file_share_code"], row["file_url"])
        if not code:
            code = str(row["file_key"] or "").strip()
        filename = _safe_name(row["file_name"] or "download.bin")
        expected_image = False

    if not code:
        return _error("This Gofile asset has no usable file code. Re-upload the asset from the admin panel.", 404)

    token = _token()
    if not token:
        return _error("Gofile storage is not configured on the backend.", 503)

    # Keep the original Gofile hostname when available, then try its current .is/.io
    # counterpart. The official API documents /dl/{code} as the owner-authenticated
    # direct-download route; the bearer token never reaches the browser.
    stored_page = row["logo_url"] if kind == "logo" else row["file_url"]
    try:
        parsed_page = urlparse(str(stored_page or ""))
        original_host = parsed_page.hostname if parsed_page.scheme == "https" else None
    except Exception:
        original_host = None
    hosts = []
    if original_host and (
        original_host == "gofile.io" or original_host == "gofile.is"
        or original_host.endswith(".gofile.io") or original_host.endswith(".gofile.is")
    ):
        hosts.append(original_host)
    if original_host == "gofile.io":
        hosts.append("gofile.is")
    elif original_host == "gofile.is":
        hosts.append("gofile.io")
    else:
        hosts.extend(["gofile.is", "gofile.io"])

    request_headers = {"Authorization": f"Bearer {token}", "Accept": "*/*"}
    if request.headers.get("Range"):
        request_headers["Range"] = request.headers["Range"]
    timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=1800)

    async with aiohttp.ClientSession(timeout=timeout, auto_decompress=False) as session:
        upstream = None
        for host in dict.fromkeys(hosts):
            try:
                candidate = await session.get(
                    f"https://{host}/dl/{code}",
                    headers=request_headers,
                    allow_redirects=True,
                    max_redirects=8,
                )
            except aiohttp.ClientError as exc:
                print(f"Gofile {kind} proxy connection warning: {type(exc).__name__}")
                continue
            if candidate.status in (400, 401, 403, 404, 405):
                candidate.release()
                continue
            upstream = candidate
            break

        if upstream is None:
            return _error("Gofile could not provide this asset. Check that the file is public and its code is valid.", 502)

        async with upstream:
            if upstream.status not in (200, 206):
                return _error(f"Gofile returned HTTP {upstream.status} for this asset.", 502)

            content_type = upstream.headers.get("Content-Type", "application/octet-stream").split(";")[0].strip()
            if expected_image and not content_type.lower().startswith("image/"):
                return _error("The stored project logo is not being served as an image. Re-upload it as PNG, JPG, WEBP or GIF.", 502)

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


async def admin_save_download(request):
    error = _authorized(request)
    if error: return error
    try:
        data, logo_field, file_field = await _read_project_form(request)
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
        logo = await _upload_gofile(logo_field, LOGO_LIMIT) if logo_field else None
        release = await _upload_gofile(file_field, FILE_LIMIT) if file_field else None
        if not old and (not logo or not release):
            return _error("A new project requires both a logo and a release file.")
        if old:
            slug = old["slug"]
            old_asset_ids = []
            if logo and old["logo_key"] and old["logo_key"] != logo["id"]:
                old_asset_ids.append(old["logo_key"])
            if release and old["file_key"] and old["file_key"] != release["id"]:
                old_asset_ids.append(old["file_key"])
            values = {
                "logo_key": logo["id"] if logo else old["logo_key"],
                "logo_filename": logo["name"] if logo else old["logo_filename"],
                "logo_url": logo["url"] if logo else old["logo_url"],
                "logo_share_code": logo["code"] if logo else old["logo_share_code"],
                "file_key": release["id"] if release else old["file_key"],
                "file_name": release["name"] if release else old["file_name"],
                "file_url": release["url"] if release else old["file_url"],
                "file_share_code": release["code"] if release else old["file_share_code"],
                "file_size": release["size"] if release else old["file_size"],
            }
            with _DB() as con:
                con.execute("""UPDATE domain_downloads SET title=?,version=?,description=?,video_url=?,status=?,published=?,
                    logo_key=?,logo_filename=?,logo_url=?,logo_share_code=?,file_key=?,file_name=?,file_url=?,file_share_code=?,file_size=?,updated_at=? WHERE id=?""",
                    (title, version, description, video_url, status, published, values["logo_key"], values["logo_filename"], values["logo_url"], values["logo_share_code"], values["file_key"], values["file_name"], values["file_url"], values["file_share_code"], values["file_size"], now, project_id))
            if old_asset_ids:
                try:
                    await _delete_gofile(old_asset_ids)
                except Exception as cleanup_error:
                    print(f"Gofile replaced-asset cleanup warning: {cleanup_error}")
        else:
            base = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:55] or "project"
            slug = base
            with _DB() as con:
                suffix = 2
                while con.execute("SELECT 1 FROM domain_downloads WHERE slug=?", (slug,)).fetchone():
                    slug = f"{base}-{suffix}"; suffix += 1
                con.execute("""INSERT INTO domain_downloads(slug,title,version,description,video_url,status,published,
                    logo_key,logo_filename,logo_url,logo_share_code,file_key,file_name,file_url,file_share_code,file_size,created_at,updated_at)
                    VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (slug,title,version,description,video_url,status,published,logo["id"],logo["name"],logo["url"],logo["code"],release["id"],release["name"],release["url"],release["code"],release["size"],now,now))
        return web.json_response({"ok": True, "id": project_id or None})
    except ValueError as exc:
        return _error(str(exc))
    except (aiohttp.ClientError, RuntimeError) as exc:
        print(f"Downloads/Gofile save failed: {type(exc).__name__}: {exc}")
        return _error(str(exc) if "Gofile" in str(exc) else "Gofile upload failed. Check the server logs and Gofile configuration.", 502)


async def admin_delete_download(request):
    error = _authorized(request)
    if error: return error
    project_id = int(request.match_info["download_id"])
    with _DB() as con:
        project = con.execute("SELECT logo_key,file_key FROM domain_downloads WHERE id=?", (project_id,)).fetchone()
        if not project:
            return _error("Project not found.", 404)
        asset_ids = [project["logo_key"], project["file_key"]]
    try:
        await _delete_gofile(asset_ids)
    except Exception as cleanup_error:
        print(f"Gofile project-delete cleanup warning: {cleanup_error}")
    with _DB() as con:
        con.execute("DELETE FROM domain_changelogs WHERE download_id=?", (project_id,))
        con.execute("DELETE FROM domain_downloads WHERE id=?", (project_id,))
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
    return web.json_response({"ok": True})


async def admin_delete_changelog(request):
    error = _authorized(request)
    if error: return error
    with _DB() as con:
        count = con.execute("DELETE FROM domain_changelogs WHERE id=?", (int(request.match_info["changelog_id"]),)).rowcount
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


def routes(app):
    app.router.add_get("/domain/downloads", public_downloads)
    app.router.add_get("/domain/downloads/{download_id}/{asset_kind}", public_asset)
    app.router.add_get("/domain/admin/downloads", admin_downloads)
    app.router.add_post("/domain/admin/download", admin_save_download)
    app.router.add_delete("/domain/admin/download/{download_id}", admin_delete_download)
    app.router.add_post("/domain/admin/changelog", admin_save_changelog)
    app.router.add_delete("/domain/admin/changelog/{changelog_id}", admin_delete_changelog)
