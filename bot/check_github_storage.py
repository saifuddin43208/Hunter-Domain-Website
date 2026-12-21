"""Check the private GitHub storage configuration from the Wispbyte console.

Run from the bot directory, with the same environment as the bot:
    python check_github_storage.py

It calls the real GitHub API with GITHUB_TOKEN, prints a pass/fail line for each
check and explains the first failure. The token is never printed. Exit code 0 =
storage is reachable and private, 1 = a problem was found.

This script can only DIAGNOSE token problems. Token ownership, repository
selection and Contents permission are changed on github.com, not in code.
"""
from __future__ import annotations

import asyncio
import sys

try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from github_release_storage import GitHubReleaseStorage, GitHubStorageError, load_storage_config


async def main() -> int:
    config = load_storage_config()
    problem = config.problem()
    if problem:
        print(f"[FAIL] configuration: {problem}")
        return 1
    result = await GitHubReleaseStorage().diagnose()
    for check in result["checks"]:
        print(f"[{'ok' if check['ok'] else 'FAIL'}] {check['name']}: {check['detail']}")
    print()
    print(("RESULT: OK - " if result["ok"] else f"RESULT: {result['code']} - ") + result["message"])
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    try:
        raise SystemExit(asyncio.run(main()))
    except GitHubStorageError as exc:
        print(f"[FAIL] {exc}")
        raise SystemExit(1)
