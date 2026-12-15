"""Hunter Domain Downloads feature: project uploads, release statuses and per-project change logs.

Integrates with the existing hunter_domain API and its SQLite database.
Persistent objects are stored in Cloudflare R2 (S3-compatible API).
"""
from __future__ import annotations

import asyncio
import os
import re
import tempfile
import time
import uuid
from datetime import datetime
from pathlib import Path
from urllib.parse import quote, urlparse

from aiohttp import web

_DB = None
_ADMIN_ID = None
_ADMIN_ERROR = None
_R2 = None
STATUSES = {"Up to Date", "Outdated", "Updating", "Discontinued"}
LOGO_LIMIT = 5 * 1024 * 1024
FILE_LIMIT = 512 * 1024 * 1024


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


def _client():
    global _R2
    if _R2 is not None:
        return _R2
    account = os.getenv("R2_ACCOUNT_ID", "").strip()
    access_key = os.getenv("R2_ACCESS_KEY_ID", "").strip()
    secret_key = os.getenv("R2_SECRET_ACCESS_KEY", "").strip()
    bucket = os.getenv("R2_BUCKET", "").strip()
    if not all((account, access_key, secret_key, bucket)):
        raise RuntimeError("R2 is not configured. Add the R2 environment variables to the bot host.")
    import boto3
    _R2 = boto3.client(
        "s3",
        endpoint_url=f"https://{account}.r2.cloudflarestorage.com",
        aws_access_key_id=access_key,
        aws_secret_access_key=secret_key,
        region_name="auto",
    )
    return _R2


def _bucket():
    return os.getenv("R2_BUCKET", "").strip()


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


def _object_url(key: str, filename: str, inline: bool) -> str:
    if not key:
        return ""
    public_base = os.getenv("R2_PUBLIC_BASE_URL", "").strip().rstrip("/")
    if public_base:
        return f"{public_base}/{quote(key, safe='/')}"
    safe_filename = re.sub(r'[^A-Za-z0-9._ -]', "_", filename)[:120] or "file"
    disposition = "inline" if inline else "attachment"
    return _client().generate_presigned_url(
        "get_object",
        Params={
            "Bucket": _bucket(),
            "Key": key,
            "ResponseContentDisposition": f'{disposition}; filename="{safe_filename}"',
        },
        ExpiresIn=3600,
    )


def _upload_sync(path: str, key: str, content_type: str, filename: str, inline: bool) -> None:
    disposition = "inline" if inline else "attachment"
    safe_filename = re.sub(r'[^A-Za-z0-9._ -]', "_", filename)[:120] or "file"
    _client().upload_file(
        path, _bucket(), key,
        ExtraArgs={
            "ContentType": content_type,
            "ContentDisposition": f'{disposition}; filename="{safe_filename}"',
            "CacheControl": "public, max-age=3600",
        },
    )


async def _upload(path: str, key: str, content_type: str, filename: str, inline: bool) -> None:
    await asyncio.to_thread(_upload_sync, path, key, content_type, filename, inline)


async def _delete_object(key: str) -> None:
    if not key:
        return
    try:
        await asyncio.to_thread(_client().delete_object, Bucket=_bucket(), Key=key)
    except Exception as exc:  # Do not fail the whole metadata operation on cleanup errors.
        print("R2 object cleanup failed:", exc)


def _project_dict(row, include_file=True):
    d = dict(row)
    result = {
        "id": d["id"], "slug": d["slug"], "title": d["title"],
        "version": d["version"], "description": d["description"],
        "video_url": d["video_url"], "status": d["status"],
        "published": bool(d["published"]),
        "logo_url": _object_url(d["logo_key"], d["logo_filename"], True),
        "file_name": d["file_name"], "file_size": d["file_size"],
        "created_at": d["created_at"], "updated_at": d["updated_at"],
    }
    if include_file and d["status"] != "Discontinued":
        result["download_url"] = _object_url(d["file_key"], d["file_name"], False)
    else:
        result["download_url"] = ""
    return result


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
        # Admin list data does not need signed asset URLs. This keeps the admin
        # panel usable before R2 credentials are configured, while uploads still
        # require R2 to be configured.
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
    temp_paths, created_keys, old_keys = [], [], []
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
                inline = True
            else:
                content_type = "application/octet-stream"
                filename = info["filename"]
                inline = False
            key = f"downloads/{uuid.uuid4().hex}/{field}/{filename}"
            await _upload(info["path"], key, content_type, filename, inline)
            uploaded[field] = (key, filename, info["size"])
            created_keys.append(key)

        now = int(time.time())
        with _DB() as con:
            if old is not None:
                old_logo = (old["logo_key"], old["logo_filename"], 0)
                old_file = (old["file_key"], old["file_name"], old["file_size"])
                logo_key, logo_name, _ = uploaded.get("logo", old_logo)
                file_key, file_name, file_size = uploaded.get("file", old_file)
                if "logo" in uploaded:
                    old_keys.append(old["logo_key"])
                if "file" in uploaded:
                    old_keys.append(old["file_key"])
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
        for key in old_keys:
            await _delete_object(key)
        return web.json_response({"ok": True, "id": project_id})
    except RuntimeError as exc:
        for key in created_keys:
            await _delete_object(key)
        return _bad(str(exc), 503)
    except Exception as exc:
        for key in created_keys:
            await _delete_object(key)
        print("Save download failed:", exc)
        return _bad("Could not save the project. Check R2 configuration and try again.", 500)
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
    await _delete_object(row["logo_key"])
    await _delete_object(row["file_key"])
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
    app.router.add_get("/domain/downloads", public_downloads)
    app.router.add_get("/domain/admin/downloads", admin_downloads)
    app.router.add_post("/domain/admin/download", save_download)
    app.router.add_delete("/domain/admin/download/{download_id}", delete_download)
    app.router.add_post("/domain/admin/changelog", save_changelog)
    app.router.add_delete("/domain/admin/changelog/{entry_id}", delete_changelog)
