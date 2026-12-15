#!/usr/bin/env python3
"""Idempotent Hunter Domain Downloads integration patch (Gofile edition).

Run from the repository root. This script never edits or replaces any .env file.
The full feature modules are bot/downloads_feature.py and bot/hunter_domain.py.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
BOT = ROOT / "bot"
WEB = ROOT / "website"


def require(path: Path):
    if not path.is_file():
        raise SystemExit(f"Required project file is missing: {path.relative_to(ROOT)}")


def patch_text(path: Path, old: str, new: str, label: str):
    text = path.read_text(encoding="utf-8")
    if new in text:
        print(f"[ok] {label} already applied")
        return
    if old not in text:
        raise SystemExit(f"Cannot safely patch {label}: expected source text was not found in {path.relative_to(ROOT)}")
    path.write_text(text.replace(old, new, 1), encoding="utf-8")
    print(f"[patched] {label}")


def main():
    for rel in (
        "bot/main.py", "bot/hunter_domain.py", "bot/downloads_feature.py",
        "bot/gofile_storage.py", "bot/requirements.txt",
        "website/index.html", "website/downloads.js", "website/downloads.css",
        "website/api-config.js", "website/vercel.json",
    ):
        require(ROOT / rel)

    # The aiohttp limit must allow the configured 512 MiB release upload plus logo/overhead.
    patch_text(
        BOT / "main.py",
        "app = web.Application(client_max_size=128*1024)",
        "app = web.Application(client_max_size=520 * 1024 * 1024)  # Downloads: up to 512 MiB release + logo and multipart overhead",
        "backend upload request limit",
    )

    html = WEB / "index.html"
    patch_text(
        html,
        '''  <section class="page" data-page="downloads" hidden>\n    <h1>Downloads</h1><p class="sub">Project releases.</p>\n    <div class="empty"><b>No downloads published</b>Entries appear here after they are added through the backend.</div>\n  </section>''',
        '''  <section class="page" data-page="downloads" hidden>\n    <h1>Downloads</h1><p class="sub">Project releases.</p>\n    <div id="downloadsList" class="download-grid" aria-live="polite"><div class="empty">Loading downloads...</div></div>\n  </section>''',
        "public Downloads container",
    )
    patch_text(
        html,
        '<script src="api-config.js"></script>',
        '<link rel="stylesheet" href="downloads.css">\n<script src="api-config.js"></script>\n<script src="downloads.js" defer></script>',
        "public Downloads assets",
    )
    patch_text(
        html,
        '  document.title=(h==="home"?"":PAGES.filter(function(p){return p[0]===h})[0][1]+" · ")+"Hunter Domain";\n}',
        '  document.title=(h==="home"?"":PAGES.filter(function(p){return p[0]===h})[0][1]+" · ")+"Hunter Domain";\n  if(h==="downloads"&&window.HDDownloads)window.HDDownloads.load();\n}',
        "public Downloads navigation loader",
    )

    # Downloads uses aiohttp already present in bot/requirements.txt; never add boto3/R2.
    (BOT / "requirements-downloads.txt").write_text(
        "# No extra package required: Downloads uses aiohttp from requirements.txt and the Gofile HTTP API.\n",
        encoding="utf-8",
    )
    print("[ok] Gofile implementation files verified")
    print("[ok] .env files were not read, changed, or replaced")
    print("\nGofile settings required in the Wispbyte bot environment (or bot/.env):")
    print("  GOFILE_API_TOKEN=your-token")
    print("  GOFILE_FOLDER_ID=your-folder-uuid")
    print("\nNo Cloudflare R2 settings or boto3 dependency are used.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, UnicodeError) as exc:
        print(f"Patch failed: {exc}", file=sys.stderr)
        raise SystemExit(1)
