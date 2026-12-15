"""
Gofile storage adapter for Hunter Domain.

This module handles storage only. It does not register website/admin routes or
modify the existing admin UI. Keep GOFILE_TOKEN server-side in info.env.
"""
from __future__ import annotations

import os
from typing import Any

import aiohttp


class GofileError(RuntimeError):
    pass


class GofileStorage:
    API_BASE = "https://api.gofile.is"
    UPLOAD_URL = "https://upload.gofile.is/uploadfile"

    def __init__(self, token: str | None = None, folder_id: str | None = None):
        self.token = (token or os.getenv("GOFILE_TOKEN", "")).strip()
        self.folder_id = (folder_id or os.getenv("GOFILE_FOLDER_ID", "")).strip()
        if not self.token:
            raise GofileError("GOFILE_TOKEN is not configured.")

    @staticmethod
    def _headers(token: str) -> dict[str, str]:
        return {"Authorization": f"Bearer {token}"}

    async def upload(
        self,
        *,
        filename: str,
        content: bytes,
        content_type: str = "application/octet-stream",
        folder_id: str | None = None,
    ) -> dict[str, Any]:
        if not content:
            raise GofileError("The uploaded file is empty.")

        target_folder = (folder_id or self.folder_id).strip()
        form = aiohttp.FormData()
        form.add_field(
            "file",
            content,
            filename=filename,
            content_type=content_type or "application/octet-stream",
        )
        if target_folder:
            form.add_field("folderId", target_folder)

        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=900)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.post(
                self.UPLOAD_URL,
                data=form,
                headers=self._headers(self.token),
            ) as response:
                payload = await response.json(content_type=None)
                if response.status >= 400 or payload.get("status") != "ok":
                    raise GofileError(
                        f"Gofile upload failed (HTTP {response.status}): "
                        f"{payload.get('status', 'unknown error')}"
                    )

        data = payload.get("data") or {}
        file_id = data.get("id")
        download_page = data.get("downloadPage")
        if not file_id or not download_page:
            raise GofileError("Gofile returned an incomplete upload response.")

        return {
            "provider": "gofile",
            "file_id": file_id,
            "filename": data.get("name", filename),
            "size": data.get("size"),
            "mime_type": data.get("mimetype", content_type),
            "download_page": download_page,
            "share_code": data.get("code"),
            "parent_folder_id": data.get("parentFolder"),
        }

    async def delete(self, file_id: str) -> None:
        if not file_id:
            return
        timeout = aiohttp.ClientTimeout(total=30)
        async with aiohttp.ClientSession(timeout=timeout) as session:
            async with session.delete(
                f"{self.API_BASE}/contents",
                json={"contentsId": file_id},
                headers=self._headers(self.token),
            ) as response:
                payload = await response.json(content_type=None)
                if response.status >= 400 or payload.get("status") != "ok":
                    raise GofileError(
                        f"Gofile delete failed (HTTP {response.status}): "
                        f"{payload.get('status', 'unknown error')}"
                    )
