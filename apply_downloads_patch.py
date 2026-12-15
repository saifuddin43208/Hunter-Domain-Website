#!/usr/bin/env python3
"""Validate the GitHub-backed Hunter Domain Downloads files.

This helper is intentionally read-only. It does not edit project files, read
.env files, change the SQLite database, or print environment-variable values.
"""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent


def main() -> None:
    required = (
        "bot/main.py",
        "bot/hunter_domain.py",
        "bot/downloads_feature.py",
        "bot/github_release_storage.py",
        "bot/requirements.txt",
        "website/downloads.js",
        "website/vercel.json",
    )
    missing = [name for name in required if not (ROOT / name).is_file()]
    if missing:
        raise SystemExit("Missing required files:\n  " + "\n  ".join(missing))

    downloads = (ROOT / "bot/downloads_feature.py").read_text(encoding="utf-8")
    storage = (ROOT / "bot/github_release_storage.py").read_text(encoding="utf-8")
    frontend = (ROOT / "website/downloads.js").read_text(encoding="utf-8")
    requirements = (ROOT / "bot/requirements.txt").read_text(encoding="utf-8")

    checks = {
        "Downloads backend uses GitHub storage": "GitHubReleaseStorage" in downloads,
        "GitHub storage adapter exists": "class GitHubReleaseStorage" in storage,
        "aiohttp is installed by the bot requirements": "aiohttp" in requirements,
        "Public Downloads page uses saved asset URLs": "project.download_url" in frontend and "project.logo_url" in frontend,
        "512 MiB request limit is configured": "client_max_size=520 * 1024 * 1024" in (ROOT / "bot/main.py").read_text(encoding="utf-8"),
    }
    for label, passed in checks.items():
        print(f"[{ 'ok' if passed else 'missing' }] {label}")
    if not all(checks.values()):
        raise SystemExit("Validation failed. Apply the GitHub storage patch and check the missing item(s).")

    print("\nSet GITHUB_TOKEN and GITHUB_REPOSITORY in the Wispbyte environment.")
    print("Existing Gofile records remain in legacy mode until their logo and release file are re-uploaded.")
    print("This check did not read or modify .env, database, or any project file.")


if __name__ == "__main__":
    try:
        main()
    except (OSError, UnicodeError) as exc:
        print(f"Validation failed: {type(exc).__name__}", file=sys.stderr)
        raise SystemExit(1)
