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
