"""Small Gofile API adapter. Credentials are read only from bot environment."""
from __future__ import annotations

import os
from typing import Any
import aiohttp


class GofileError(RuntimeError):
    pass


class GofileStorage:
    API_BASE = "https://api.gofile.io"
    UPLOAD_URL = "https://upload.gofile.io/uploadfile"

    def __init__(self, token: str | None = None, folder_id: str | None = None):
        self.token = (token or os.getenv("GOFILE_API_TOKEN") or os.getenv("GOFILE_TOKEN") or "").strip()
        self.folder_id = (folder_id or os.getenv("GOFILE_FOLDER_ID") or "").strip()
        if not self.token:
            raise GofileError("GOFILE_API_TOKEN is not configured in the bot environment.")

    def _headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}

    async def upload(self, *, filename: str, content: bytes,
                     content_type: str = "application/octet-stream",
                     folder_id: str | None = None) -> dict[str, Any]:
        if not content:
            raise GofileError("The uploaded file is empty.")
        form = aiohttp.FormData()
        form.add_field("file", content, filename=filename,
                       content_type=content_type or "application/octet-stream")
        target = (folder_id or self.folder_id).strip()
        if target:
            form.add_field("folderId", target)
        timeout = aiohttp.ClientTimeout(total=900, sock_connect=30, sock_read=900)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(self.UPLOAD_URL, data=form, headers=self._headers()) as response:
                payload = await response.json(content_type=None)
                if response.status >= 400 or payload.get("status") != "ok":
                    raise GofileError(f"Gofile upload failed (HTTP {response.status}).")
        data = payload.get("data") or {}
        if not data.get("id") or not data.get("downloadPage"):
            raise GofileError("Gofile returned an incomplete upload response.")
        return {
            "provider": "gofile", "file_id": data["id"],
            "filename": data.get("name", filename), "size": data.get("size"),
            "mime_type": data.get("mimetype", content_type),
            "download_page": data["downloadPage"], "share_code": data.get("code", ""),
            "parent_folder_id": data.get("parentFolder"),
        }

    async def delete(self, file_id: str) -> None:
        if not file_id:
            return
        timeout = aiohttp.ClientTimeout(total=60)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.delete(
                f"{self.API_BASE}/contents",
                json={"contentsId": file_id},
                headers=self._headers(),
            ) as response:
                payload = await response.json(content_type=None)
                if response.status >= 400 or payload.get("status") != "ok":
                    raise GofileError(f"Gofile delete failed (HTTP {response.status}).")
