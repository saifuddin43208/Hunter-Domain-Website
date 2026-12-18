"""Hunter Domain website API (accounts, reviews, downloads, docs, admin and statistics).

Website passwords and server-side sessions are stored as hashes. Admin access
uses one-time Discord-owner codes. Bot, OAuth and storage credentials are never
returned to website clients.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import re
import secrets
import time
import traceback
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

import discord
from aiohttp import web, ClientSession
from discord import app_commands
from discord.ext import tasks

import docs_core
import downloads_feature
import security_core

DEFAULT_ORIGINS = {
    "https://hunter-domain.vercel.app",
    "https://hunter-domain-git-main-playerhuntergg.vercel.app",
}
ORIGINS = DEFAULT_ORIGINS | {
    item.strip().rstrip("/") for item in os.getenv("DOMAIN_ORIGINS", "").split(",") if item.strip()
}
_ctx: dict = {}
_cache = {"t": 0, "online": None}
_stats_cache = {"at": 0, "payload": None}
CTRL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")


def _clean(value, limit=500):
    return CTRL.sub("", str(value or "")).strip()[:limit]


def _json_error(message, status=400):
    return web.json_response({"error": message}, status=status)


def _db():
    return _ctx["db"]


def _admin_id(request):
    auth = request.headers.get("Authorization", "")
    if not auth.startswith("Bearer "):
        return None
    token = auth[7:].strip()
    if not token or len(token) > 256:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = time.time()
    with _db()() as con:
        row = con.execute(
            "SELECT discord_id,expires_at FROM domain_admin_sessions WHERE token_hash=?", (digest,)
        ).fetchone()
        if not row or float(row["expires_at"]) <= now:
            if row:
                con.execute("DELETE FROM domain_admin_sessions WHERE token_hash=?", (digest,))
            return None
        return int(row["discord_id"])


def _admin_error(request):
    if _admin_id(request) is None:
        return _json_error("Admin session is missing or expired. Sign in again.", 401)
    return None


def init(bot, db, guild_id, tree, require_owner):
    _ctx.update(
        bot=bot, db=db, gid=int(guild_id), owner=require_owner,
        bot_token=os.getenv("DISCORD_TOKEN", "").strip(),
        oauth_client_id=os.getenv("DISCORD_CLIENT_ID", "").strip(),
        oauth_client_secret=os.getenv("DISCORD_CLIENT_SECRET", "").strip(),
        oauth_redirect_uri=os.getenv("DISCORD_REDIRECT_URI", "https://hunter-domain.vercel.app/domain/auth/callback").strip(),
    )
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS domain_reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
          body TEXT NOT NULL, created_at INTEGER NOT NULL,
          discord_id INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS domain_links (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_online (
          ts INTEGER PRIMARY KEY, online INTEGER NOT NULL, total INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_admin_codes (
          id INTEGER PRIMARY KEY CHECK(id=1), code_hash TEXT NOT NULL,
          created_at REAL NOT NULL, expires_at REAL NOT NULL, created_by INTEGER NOT NULL,
          attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS domain_admin_sessions (
          token_hash TEXT PRIMARY KEY, discord_id INTEGER NOT NULL,
          created_at REAL NOT NULL, expires_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_domain_reviews_date ON domain_reviews(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_domain_online_ts ON domain_online(ts);
        CREATE TABLE IF NOT EXISTS domain_accounts (
          discord_id INTEGER PRIMARY KEY, discord_username TEXT NOT NULL,
          display_name TEXT NOT NULL DEFAULT '', avatar_hash TEXT NOT NULL DEFAULT '',
          banner_hash TEXT NOT NULL DEFAULT '', guilds_json TEXT NOT NULL DEFAULT '[]',
          roles_json TEXT NOT NULL DEFAULT '[]', joined_at INTEGER NOT NULL DEFAULT 0,
          bio TEXT NOT NULL DEFAULT '', password_salt TEXT NOT NULL,
          password_hash TEXT NOT NULL, created_at INTEGER NOT NULL,
          last_login_at INTEGER NOT NULL DEFAULT 0, last_seen_at INTEGER NOT NULL DEFAULT 0,
          disabled INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS domain_oauth_states (
          state_hash TEXT PRIMARY KEY, created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_oauth_pending (
          token_hash TEXT PRIMARY KEY, discord_id INTEGER NOT NULL,
          discord_username TEXT NOT NULL, display_name TEXT NOT NULL,
          avatar_hash TEXT NOT NULL DEFAULT '', banner_hash TEXT NOT NULL DEFAULT '',
          guilds_json TEXT NOT NULL DEFAULT '[]', roles_json TEXT NOT NULL DEFAULT '[]',
          joined_at INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL,
          existing_account INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS domain_account_sessions (
          token_hash TEXT PRIMARY KEY, discord_id INTEGER NOT NULL,
          created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_password_reset_codes (
          discord_id INTEGER PRIMARY KEY, code_hash TEXT NOT NULL,
          created_at INTEGER NOT NULL, expires_at INTEGER NOT NULL, attempts INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS domain_account_activity (
          discord_id INTEGER NOT NULL, day TEXT NOT NULL, message_count INTEGER NOT NULL DEFAULT 0,
          PRIMARY KEY(discord_id, day));
        CREATE TABLE IF NOT EXISTS domain_audit_logs (
          id INTEGER PRIMARY KEY AUTOINCREMENT, category TEXT NOT NULL,
          action TEXT NOT NULL, actor_id INTEGER NOT NULL DEFAULT 0,
          subject_id INTEGER NOT NULL DEFAULT 0, detail TEXT NOT NULL DEFAULT '',
          created_at INTEGER NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_domain_audit_created ON domain_audit_logs(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_domain_activity_day ON domain_account_activity(day,discord_id);
        """)
        admin_columns = {row["name"] for row in con.execute("PRAGMA table_info(domain_admin_codes)")}
        if "attempts" not in admin_columns:
            con.execute("ALTER TABLE domain_admin_codes ADD COLUMN attempts INTEGER NOT NULL DEFAULT 0")
        review_columns = {row["name"] for row in con.execute("PRAGMA table_info(domain_reviews)")}
        if "discord_id" not in review_columns:
            con.execute("ALTER TABLE domain_reviews ADD COLUMN discord_id INTEGER NOT NULL DEFAULT 0")
        con.execute("CREATE INDEX IF NOT EXISTS idx_domain_reviews_author ON domain_reviews(discord_id)")
    security_core.init(db)
    docs_core.init(db)
    downloads_feature.init(db, _admin_id, _admin_error, website_account_id, _audit, _subscriber_role_check)

    group = app_commands.Group(name="domain", description="Manage the Hunter Domain website (owner only)")

    @group.command(name="admin-code", description="Generate a private, one-time website admin login code")
    async def admin_code(interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        code = secrets.token_urlsafe(12)
        now = time.time()
        with db() as con:
            con.execute("DELETE FROM domain_admin_codes")
            con.execute("DELETE FROM domain_admin_sessions WHERE expires_at<?", (now,))
            con.execute(
                "INSERT INTO domain_admin_codes(id,code_hash,created_at,expires_at,created_by) VALUES(1,?,?,?,?)",
                (hashlib.sha256(code.encode()).hexdigest(), now, now + 30, interaction.user.id),
            )
        _audit("admin", "Admin login code generated", actor_id=interaction.user.id)
        await interaction.response.send_message(
            f"Website admin login code: `{code}`\nThis code works once and expires in 30 seconds. Do not share it.",
            ephemeral=True,
        )

    @group.command(name="link-add", description="Add a link to the website Links page")
    async def link_add(interaction: discord.Interaction, name: str, url: str, description: str = ""):
        await interaction.response.send_message(
            'This command is currently disabled. Please use the Hunter Domain website or the current support channels.', ephemeral=True
        )

    @group.command(name="link-remove", description="Remove a website link by ID")
    async def link_remove(interaction: discord.Interaction, link_id: int):
        if not await require_owner(interaction):
            return
        with db() as con:
            count = con.execute("DELETE FROM domain_links WHERE id=?", (link_id,)).rowcount
        if count: _audit("admin", "Website link removed from Discord", actor_id=interaction.user.id, detail=f"Link #{link_id}")
        await interaction.response.send_message("Removed." if count else "No link with that ID.", ephemeral=True)

    @group.command(name="link-list", description="List website links with IDs")
    async def link_list(interaction: discord.Interaction):
        await interaction.response.send_message(
            'This command is currently disabled. Please use the Hunter Domain website or the current support channels.', ephemeral=True
        )

    @group.command(name="review-remove", description="Remove a website review by ID")
    async def review_remove(interaction: discord.Interaction, review_id: int):
        await interaction.response.send_message(
            'This command is currently disabled. Please use the Hunter Domain website or the current support channels.', ephemeral=True
        )

    tree.add_command(group)


async def _store_online_snapshot(guild, sample_time=None):
    """Persist one presence snapshot only when the member cache is complete."""
    members = list(getattr(guild, "members", []) or [])
    expected_total = int(getattr(guild, "member_count", 0) or 0)
    if expected_total and len(members) < expected_total:
        raise RuntimeError(
            f"Member cache incomplete ({len(members)}/{expected_total}); snapshot skipped."
        )
    if expected_total and not members:
        raise RuntimeError("Member cache is empty; refusing to record a false zero.")
    now = int(sample_time or time.time())
    online = sum(
        1 for member in members
        if not getattr(member, "bot", False)
        and getattr(member, "status", discord.Status.offline) != discord.Status.offline
    )
    total = expected_total or len(members)
    with _db()() as con:
        con.execute(
            "INSERT OR REPLACE INTO domain_online(ts,online,total) VALUES(?,?,?)",
            (now, online, total),
        )
        con.execute("DELETE FROM domain_online WHERE ts<?", (now - 8 * 86400,))
    _stats_cache.update(at=0, payload=None)
    return online, total


@tasks.loop(minutes=30, reconnect=True)
async def sample_online():
    # Catch every failure inside the loop. An uncaught task-loop exception stops
    # future samples, which previously left the chart frozen at its first point.
    try:
        bot = _ctx.get("bot")
        guild_id = int(_ctx.get("gid", 0) or 0)
        if bot is None or not guild_id:
            print("Hunter Domain online sampler: bot or guild is not initialized.")
            return
        guild = bot.get_guild(guild_id)
        if guild is None:
            print("Hunter Domain online sampler: configured guild is not cached; waiting for reconnect.")
            return

        # Discord presence counts need the full member cache. Do not write a
        # misleading sample when the member list is only partially populated.
        if hasattr(guild, "chunk") and (
            not getattr(guild, "chunked", False)
            or (getattr(guild, "member_count", 0) and
                len(getattr(guild, "members", []) or []) < int(guild.member_count))
        ):
            await guild.chunk(cache=True)

        online, total = await _store_online_snapshot(guild)
        print(f"Hunter Domain online sampler: saved {online} online of {total} members.")
    except Exception as exc:
        # Keep the 30-minute task alive and make the failure visible in Wispbyte logs.
        print(f"Hunter Domain online sampler failed: {type(exc).__name__}: {exc}")


@sample_online.error
async def _sample_online_error(error):
    print(f"Hunter Domain online sampler task error: {type(error).__name__}: {error}")


@sample_online.before_loop
async def _before_sample_online():
    await _ctx["bot"].wait_until_ready()


API_REVISION = "downloads-2026-12-18"


def _http_exception_response(exc):
    """Turn aiohttp's plain-text 405 into JSON that names the allowed methods."""
    if isinstance(exc, web.HTTPMethodNotAllowed):
        allowed = sorted(exc.allowed_methods) if getattr(exc, "allowed_methods", None) else []
        response = _json_error(
            f"This endpoint does not accept {exc.method}. Allowed methods: {', '.join(allowed) or 'none'}.", 405
        )
        if allowed:
            response.headers["Allow"] = ", ".join(allowed)
        return response
    return exc


@web.middleware
async def cors_middleware(request, handler):
    origin = request.headers.get("Origin", "").rstrip("/")
    path = request.path
    proxy_secret = (os.getenv("VERCEL_PROXY_SECRET", "") or "").strip()
    protected_website_route = path == "/domain" or path.startswith("/domain/")

    if protected_website_route:
        supplied = request.headers.get("X-Hunter-Proxy-Secret", "")
        if len(proxy_secret) < 32:
            response = _json_error("The website proxy has not been configured on the backend.", 503)
        elif not hmac.compare_digest(supplied, proxy_secret):
            response = _json_error("This endpoint accepts requests through the Hunter Domain website only.", 403)
        elif request.method == "OPTIONS":
            response = web.Response(status=204)
        else:
            try:
                response = await handler(request)
            except web.HTTPException as exc:
                response = _http_exception_response(exc)
            except Exception as exc:
                print(
                    "Hunter Domain API error "
                    f"[{request.method} {request.path}]: "
                    f"{type(exc).__name__}: {exc}"
                )
                traceback.print_exc()
                response = _json_error("The server could not complete this request.", 500)
    elif request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except web.HTTPException as exc:
            response = _http_exception_response(exc)
        except Exception as exc:
            print(
                "Hunter Domain API error "
                f"[{request.method} {request.path}]: "
                f"{type(exc).__name__}: {exc}"
            )
            traceback.print_exc()
            response = _json_error("The server could not complete this request.", 500)

    response.headers["Cache-Control"] = "no-store, private"
    response.headers["Pragma"] = "no-cache"
    response.headers["X-HD-API-Revision"] = API_REVISION
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    response.headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()"
    if origin in ORIGINS:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Vary"] = "Origin"
        response.headers["Access-Control-Allow-Headers"] = "Authorization, Content-Type"
        response.headers["Access-Control-Allow-Methods"] = "GET, HEAD, POST, DELETE, OPTIONS"
    return response


async def _body(request):
    try:
        return await request.json()
    except Exception:
        return {}


async def stats(request):
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "stats-ip", peer_ip, limit=120, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many statistics requests. Try again in {retry} seconds.", 429)
    now_epoch = int(time.time())
    cached = _stats_cache.get("payload")
    if cached is not None and now_epoch - int(_stats_cache.get("at", 0)) < 60:
        return web.json_response(cached, headers={"Cache-Control": "no-store, private"})

    bot = _ctx["bot"]
    guild = bot.get_guild(_ctx["gid"])
    if guild is None:
        try:
            guild = await bot.fetch_guild(_ctx["gid"])
        except Exception:
            guild = None
    if guild is None:
        payload = {"total": None, "today": None, "week": None, "month": None,
                   "online": None, "joins": {"labels": [], "values": []},
                   "online_series": {"labels": [], "values": []}}
        _stats_cache.update(at=now_epoch, payload=payload)
        return web.json_response(payload, headers={"Cache-Control": "no-store, private"})

    # Chunk once when possible, then serve the cached snapshot for 60 seconds.
    if hasattr(guild, "chunk") and not getattr(guild, "chunked", True):
        try:
            await guild.chunk(cache=True)
        except Exception as exc:
            print(f"Hunter Domain stats member-cache warning: {type(exc).__name__}")
    now = datetime.now(timezone.utc)
    members = list(getattr(guild, "members", []) or [])
    expected_members = int(getattr(guild, "member_count", 0) or 0)
    members_complete = not expected_members or len(members) >= expected_members
    joined = [m.joined_at for m in members if getattr(m, "joined_at", None)] if members_complete else []
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    labels, values = [], []
    for day_offset in range(29, -1, -1):
        day = today - timedelta(days=day_offset)
        labels.append(day.strftime("%m/%d/%Y"))
        values.append(sum(1 for dt in joined if day <= dt < day + timedelta(days=1)))
    online_now = (
        sum(1 for m in members if getattr(m, "status", discord.Status.offline) != discord.Status.offline and not getattr(m, "bot", False))
        if members_complete else None
    )
    # If the sampler task stopped or the process was restarted, generate a
    # genuine snapshot when the latest sample is missing or more than 35 min old.
    # The helper refuses incomplete member caches rather than recording fake zeroes.
    with _db()() as con:
        latest = con.execute("SELECT MAX(ts) AS ts FROM domain_online").fetchone()["ts"]
    if latest is None or now_epoch - int(latest) >= 35 * 60:
        try:
            if hasattr(guild, "chunk") and (
                not getattr(guild, "chunked", False)
                or (getattr(guild, "member_count", 0) and
                    len(getattr(guild, "members", []) or []) < int(guild.member_count))
            ):
                await guild.chunk(cache=True)
            await _store_online_snapshot(guild, now_epoch)
        except Exception as exc:
            print(f"Hunter Domain stats live-sample warning: {type(exc).__name__}: {exc}")
    with _db()() as con:
        samples = con.execute(
            "SELECT ts,online FROM domain_online WHERE ts>=? ORDER BY ts",
            (now_epoch - 86400,),
        ).fetchall()
    online_labels = [datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%m/%d/%Y") for r in samples]
    online_dates = [datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%m/%d/%Y %H:%M UTC") for r in samples]
    online_values = [int(r["online"]) for r in samples]
    payload = {
        "total": getattr(guild, "member_count", None) or len(members),
        "today": sum(1 for dt in joined if dt >= today) if members_complete else None,
        "week": sum(1 for dt in joined if dt >= week) if members_complete else None,
        "month": sum(1 for dt in joined if dt >= month) if members_complete else None,
        "online": online_now,
        "joins": {
            "labels": labels,
            "date_labels": [(today - timedelta(days=offset)).strftime("%m/%d/%Y") for offset in range(29, -1, -1)],
            "values": values,
        },
        "online_series": {"labels": online_labels, "date_labels": online_dates, "values": online_values},
    }
    _stats_cache.update(at=now_epoch, payload=payload)
    return web.json_response(payload, headers={"Cache-Control": "no-store, private"})


async def reviews_get(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "reviews-read-ip", ip, limit=120, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many requests. Try again in {retry} seconds.", 429)
    with _db()() as con:
        rows = con.execute("SELECT id,name,rating,body,created_at FROM domain_reviews ORDER BY created_at DESC,id DESC LIMIT 250").fetchall()
    items = [dict(row) for row in rows]
    total = len(items)
    average = sum(int(item["rating"]) for item in items) / total if total else 0
    return web.json_response({"items": items, "total": total, "average": average})


async def reviews_post(request):
    user_id = website_account_id(request)
    if not user_id:
        return _json_error("Sign in with Discord to submit a review.", 401)
    data = await _body(request)
    if _clean(data.get("website"), 200):
        return web.json_response({"ok": True})
    with _db()() as con:
        account = con.execute("SELECT display_name,discord_username FROM domain_accounts WHERE discord_id=? AND disabled=0", (user_id,)).fetchone()
    if not account:
        return _json_error("Your website account is unavailable. Sign in again.", 401)
    name, body = _clean(account["display_name"] or account["discord_username"], 32), _clean(data.get("body"), 500)
    try:
        rating = int(data.get("rating", 0))
    except (TypeError, ValueError):
        rating = 0
    if not name or len(body) < 3 or rating not in range(1, 6):
        return _json_error("Enter a name, a rating from 1 to 5, and a review of at least 3 characters.")
    ip = security_core.client_ip(request)
    allowed_ip, retry_ip = security_core.consume(_db(), "review-ip", ip, limit=10, window_seconds=3600, block_seconds=3600)
    allowed_user, retry_user = security_core.consume(_db(), "review-account", str(user_id), limit=1, window_seconds=3600, block_seconds=3600)
    if not allowed_ip or not allowed_user:
        retry = max(retry_ip, retry_user)
        _audit("review", "Review submission rate limited", actor_id=user_id, subject_id=user_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Please wait {retry} seconds before submitting another review.", 429)
    now = int(time.time())
    with _db()() as con:
        con.execute("INSERT INTO domain_reviews(name,rating,body,created_at,discord_id) VALUES(?,?,?,?,?)", (name, rating, body, now, int(user_id)))
    _audit("review", "Review submitted", actor_id=user_id, subject_id=user_id, detail=f"Rating: {rating}/5")
    return web.json_response({"ok": True})


async def links_get(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "links-read-ip", ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many requests. Try again in {retry} seconds.", 429)
    with _db()() as con:
        rows = con.execute("SELECT id,name,url,description,position FROM domain_links ORDER BY position,id").fetchall()
    return web.json_response({"items": [dict(row) for row in rows]})


async def docs_index(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "docs-read-ip", ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many requests. Try again in {retry} seconds.", 429)
    return web.json_response(docs_core.index(_db()))


async def docs_category(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "docs-read-ip", ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many requests. Try again in {retry} seconds.", 429)
    category = docs_core.category(_db(), request.match_info["cat"])
    if not category:
        return _json_error("Document not found.", 404)
    return web.json_response(category)


async def docs_article(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "docs-read-ip", ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many requests. Try again in {retry} seconds.", 429)
    article = docs_core.article(_db(), request.match_info["cat"], request.match_info["slug"])
    if not article:
        return _json_error("Document not found.", 404)
    return web.json_response(article)


def _require_admin(request):
    admin_id = _admin_id(request)
    if admin_id is None:
        return _json_error("Admin session is missing or expired. Sign in again.", 401)
    ip = security_core.client_ip(request)
    allowed_user, retry_user = security_core.consume(
        _db(), "admin-api-account", str(admin_id), limit=360, window_seconds=60, block_seconds=60
    )
    allowed_ip, retry_ip = security_core.consume(
        _db(), "admin-api-ip", ip, limit=600, window_seconds=60, block_seconds=60
    )
    if not allowed_user or not allowed_ip:
        retry = max(retry_user, retry_ip)
        _audit("admin", "Admin API rate limited", actor_id=admin_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many admin requests. Try again in {retry} seconds.", 429)
    return None


async def admin_login(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "admin-login-ip", ip, limit=20, window_seconds=900, block_seconds=900)
    if not allowed:
        _audit("admin", "Admin login rate limited", detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many admin login attempts. Try again in {retry} seconds.", 429)
    data = await _body(request)
    code = str(data.get("code", "")).strip()
    if not code or len(code) > 100:
        return _json_error("Enter the one-time Discord admin code.", 400)
    now = time.time()
    token = None
    created_by = 0
    failure_message = "The code is invalid or has expired. Generate a new code in Discord."
    with _db()() as con:
        con.execute("BEGIN IMMEDIATE")
        row = con.execute("SELECT code_hash,created_by,expires_at,attempts FROM domain_admin_codes WHERE id=1").fetchone()
        if not row or float(row["expires_at"]) < now:
            con.execute("DELETE FROM domain_admin_codes WHERE id=1")
        elif int(row["attempts"] or 0) >= 5:
            con.execute("DELETE FROM domain_admin_codes WHERE id=1")
        else:
            supplied = hashlib.sha256(code.encode()).hexdigest()
            if hmac.compare_digest(supplied, row["code_hash"]):
                created_by = int(row["created_by"])
                con.execute("DELETE FROM domain_admin_codes WHERE id=1")
                token = secrets.token_urlsafe(36)
                con.execute("INSERT INTO domain_admin_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)",
                            (hashlib.sha256(token.encode()).hexdigest(), created_by, now, now + 12 * 3600))
            else:
                attempts = int(row["attempts"] or 0) + 1
                if attempts >= 5:
                    con.execute("DELETE FROM domain_admin_codes WHERE id=1")
                else:
                    con.execute("UPDATE domain_admin_codes SET attempts=? WHERE id=1", (attempts,))
    if not token:
        _audit("admin", "Admin login failed", subject_id=created_by,
               detail=f"failed_code_attempt ip={security_core.masked_ip(ip)}")
        return _json_error(failure_message, 401)
    security_core.clear(_db(), "admin-login-ip", ip)
    _audit("admin", "Admin signed in", actor_id=created_by, detail=f"ip={security_core.masked_ip(ip)}")
    return web.json_response({"ok": True, "token": token, "expires_at": int(now + 12 * 3600)})


async def admin_data(request):
    error = _require_admin(request)
    if error:
        return error
    with _db()() as con:
        categories = [dict(r) for r in con.execute("SELECT slug,name,description,position,enabled FROM doc_categories ORDER BY position,slug")]
        articles = [dict(r) for r in con.execute("SELECT cat,slug,status,position,title,description,content FROM doc_articles ORDER BY cat,position,id")]
        links = [dict(r) for r in con.execute("SELECT id,name,url,description,position FROM domain_links ORDER BY position,id")]
        reviews = [dict(r) for r in con.execute("SELECT id,name,rating,body,created_at FROM domain_reviews ORDER BY created_at DESC,id DESC LIMIT 300")]
    return web.json_response({"categories": categories, "articles": articles, "links": links, "reviews": reviews})


async def admin_save_category(request):
    error = _require_admin(request)
    if error: return error
    data = await _body(request)
    ok, message = docs_core.save_cat(_db(), _clean(data.get("slug"), 60), _clean(data.get("name"), 80),
                                     _clean(data.get("description"), 200), int(data["position"]) if data.get("position") is not None else None,
                                     bool(data["enabled"]) if data.get("enabled") is not None else None,
                                     _clean(data.get("old_slug") or data.get("slug"), 60))
    if ok: _audit("admin", "Documentation category saved", actor_id=_admin_id(request), detail=_clean(data.get("slug"), 60))
    return web.json_response({"ok": ok, "message": message}, status=200 if ok else 400)


async def admin_delete_category(request):
    error = _require_admin(request)
    if error: return error
    slug = request.match_info["slug"]
    ok, message = docs_core.delete_cat(_db(), slug)
    if ok: _audit("admin", "Documentation category deleted", actor_id=_admin_id(request), detail=slug)
    return web.json_response({"ok": ok, "message": message}, status=200 if ok else 400)


async def admin_save_article(request):
    error = _require_admin(request)
    if error: return error
    data = await _body(request)
    status = data.get("status", "draft")
    if status not in ("draft", "published"):
        return _json_error("Invalid article status.")
    ok, message = docs_core.save_article(_db(), _clean(data.get("cat"), 60), _clean(data.get("slug"), 60),
                                         _clean(data.get("title"), 120), _clean(data.get("description"), 200),
                                         str(data.get("content", "")), status)
    if ok: _audit("admin", "Documentation article saved", actor_id=_admin_id(request), detail=f"{_clean(data.get('cat'),60)}/{_clean(data.get('slug'),60)}")
    return web.json_response({"ok": ok, "message": message}, status=200 if ok else 400)


async def admin_delete_article(request):
    error = _require_admin(request)
    if error: return error
    cat, slug = request.match_info["cat"], request.match_info["slug"]
    deleted = docs_core.delete_article(_db(), cat, slug)
    if deleted: _audit("admin", "Documentation article deleted", actor_id=_admin_id(request), detail=f"{cat}/{slug}")
    return web.json_response({"ok": deleted}, status=200 if deleted else 404)


async def admin_add_link(request):
    error = _require_admin(request)
    if error: return error
    data = await _body(request)
    name, url = _clean(data.get("name"), 60), str(data.get("url", "")).strip()
    parsed = urlparse(url)
    if not name or parsed.scheme != "https" or not parsed.netloc:
        return _json_error("Enter a name and a valid HTTPS URL.")
    with _db()() as con:
        pos = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM domain_links").fetchone()[0]
        con.execute("INSERT INTO domain_links(name,url,description,position,created_at) VALUES(?,?,?,?,?)",
                    (name, url[:500], _clean(data.get("description"), 200), pos, int(time.time())))
    _audit("admin", "Website link added", actor_id=_admin_id(request), detail=name)
    return web.json_response({"ok": True})


async def admin_delete_link(request):
    error = _require_admin(request)
    if error: return error
    link_id = int(request.match_info["link_id"])
    with _db()() as con:
        count = con.execute("DELETE FROM domain_links WHERE id=?", (link_id,)).rowcount
    if count: _audit("admin", "Website link deleted", actor_id=_admin_id(request), detail=f"Link #{link_id}")
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


async def admin_delete_review(request):
    error = _require_admin(request)
    if error: return error
    with _db()() as con:
        count = con.execute("DELETE FROM domain_reviews WHERE id=?", (int(request.match_info["review_id"]),)).rowcount
    if count: _audit("admin", "Website review deleted", actor_id=_admin_id(request), detail=f"Review #{request.match_info['review_id']}")
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


async def admin_logout(request):
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        digest = hashlib.sha256(token[7:].strip().encode()).hexdigest()
        with _db()() as con:
            row = con.execute("SELECT discord_id FROM domain_admin_sessions WHERE token_hash=?", (digest,)).fetchone()
            con.execute("DELETE FROM domain_admin_sessions WHERE token_hash=?", (digest,))
        if row: _audit("admin", "Admin signed out", actor_id=int(row["discord_id"]))
    return web.json_response({"ok": True})



# ---------------- Website Discord accounts ----------------
# OAuth tokens are used only during the callback and are never returned to the
# browser or written to SQLite. Only password hashes and short-lived session
# token hashes are stored.
WEBSITE_SESSION_COOKIE = "hd_account"
WEBSITE_PENDING_COOKIE = "hd_pending"
WEBSITE_OAUTH_COOKIE = "hd_oauth_state"
WEBSITE_SESSION_SECONDS = 14 * 24 * 3600
WEBSITE_PENDING_SECONDS = 10 * 60
PASSWORD_ITERATIONS = 310_000


def _hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, PASSWORD_ITERATIONS)
    return salt.hex(), digest.hex()


def _verify_password(password, salt_hex, digest_hex):
    try:
        _, check = _hash_password(password, bytes.fromhex(salt_hex))
        return hmac.compare_digest(check, digest_hex)
    except Exception:
        return False


def _avatar_url(discord_id, avatar_hash):
    if not avatar_hash:
        return f"https://cdn.discordapp.com/embed/avatars/{int(discord_id) % 6}.png"
    ext = "gif" if str(avatar_hash).startswith("a_") else "png"
    return f"https://cdn.discordapp.com/avatars/{discord_id}/{avatar_hash}.{ext}?size=256"


def _banner_url(discord_id, banner_hash):
    if not banner_hash:
        return ""
    ext = "gif" if str(banner_hash).startswith("a_") else "png"
    return f"https://cdn.discordapp.com/banners/{discord_id}/{banner_hash}.{ext}?size=1024"


def _account_profile(row, include_guilds=True):
    if not row:
        return None
    did = int(row["discord_id"])
    try: guilds = json.loads(row["guilds_json"] or "[]")
    except Exception: guilds = []
    try: roles = json.loads(row["roles_json"] or "[]")
    except Exception: roles = []
    out = {
        "discord_id": str(did), "username": row["discord_username"],
        "display_name": row["display_name"] or row["discord_username"],
        "avatar_url": _avatar_url(did, row["avatar_hash"]),
        "banner_url": _banner_url(did, row["banner_hash"]),
        "joined_at": int(row["joined_at"] or 0),
        "created_at": int(row["created_at"] or 0),
        "last_login_at": int(row["last_login_at"] or 0),
        "last_seen_at": int(row["last_seen_at"] or 0),
        "roles": roles, "bio": row["bio"] or "",
        "bio_available": False,
    }
    if include_guilds:
        out["guilds"] = [{"id": str(g.get("id", "")), "name": str(g.get("name", "")),
                           "icon": str(g.get("icon") or ""), "owner": bool(g.get("owner", False))}
                          for g in guilds if isinstance(g, dict)]
    return out


def website_account_id(request):
    token = request.cookies.get(WEBSITE_SESSION_COOKIE, "")
    if not token or len(token) > 256:
        return None
    digest = hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())
    with _db()() as con:
        row = con.execute(
            "SELECT s.discord_id,a.disabled FROM domain_account_sessions s "
            "JOIN domain_accounts a ON a.discord_id=s.discord_id WHERE s.token_hash=? AND s.expires_at>?",
            (digest, now),
        ).fetchone()
        if not row or int(row["disabled"] or 0):
            if row is None:
                con.execute("DELETE FROM domain_account_sessions WHERE token_hash=?", (digest,))
            return None
        con.execute("UPDATE domain_accounts SET last_seen_at=? WHERE discord_id=?", (now, int(row["discord_id"])))
        return int(row["discord_id"])


def _configured_role_id(env_name):
    raw = os.getenv(env_name, "").strip()
    if not raw.isdigit():
        return None
    value = int(raw)
    return value if value > 0 else None


async def _support_member(user_id):
    """Fetch a member from the configured support server; distinguish absent from unavailable."""
    bot = _ctx.get("bot")
    guild_id = int(_ctx.get("gid") or 0)
    if bot is None or not guild_id:
        return None, "unavailable"
    guild = bot.get_guild(guild_id)
    if guild is None:
        return None, "unavailable"
    member = guild.get_member(int(user_id))
    if member is not None:
        return member, "ok"
    try:
        return await guild.fetch_member(int(user_id)), "ok"
    except discord.NotFound:
        return None, "not_member"
    except (discord.Forbidden, discord.HTTPException):
        return None, "unavailable"
    except Exception as exc:
        print(f"Hunter Domain member lookup warning: {type(exc).__name__}")
        return None, "unavailable"


async def _subscriber_role_check(user_id):
    """Return True/False, or None when role verification is not configured/available."""
    role_id = _configured_role_id("SUBSCRIBER_ROLE_ID")
    if role_id is None:
        return None
    guild = _ctx.get("bot").get_guild(int(_ctx.get("gid") or 0)) if _ctx.get("bot") else None
    if guild is None or guild.get_role(role_id) is None:
        return None
    member, state = await _support_member(user_id)
    if state == "not_member":
        return False
    if state != "ok" or member is None:
        return None
    return any(int(role.id) == role_id for role in member.roles)


async def _grant_hunter_x_role(user_id):
    """Assign the configured HunterX User role after a successful website sign-in."""
    role_id = _configured_role_id("HUNTER_X_ROLE_ID")
    if role_id is None:
        print("Hunter Domain role assignment skipped: HUNTER_X_ROLE_ID is not configured.")
        return False
    bot = _ctx.get("bot")
    guild = bot.get_guild(int(_ctx.get("gid") or 0)) if bot else None
    if guild is None:
        print("Hunter Domain role assignment unavailable: support server is not cached.")
        return False
    role = guild.get_role(role_id)
    if role is None:
        print("Hunter Domain role assignment skipped: HUNTER_X_ROLE_ID does not match a role in the support server.")
        return False
    member, state = await _support_member(user_id)
    if state != "ok" or member is None:
        print(f"Hunter Domain role assignment unavailable: member lookup returned {state}.")
        return False
    member_roles = list(member.roles)
    if not any(int(existing.id) == role_id for existing in member_roles):
        try:
            await member.add_roles(role, reason="Hunter Domain website account sign-in")
            # Update the local role snapshot as the gateway cache may refresh a moment later.
            member_roles.append(role)
        except (discord.Forbidden, discord.HTTPException) as exc:
            print(f"Hunter Domain role assignment failed: {type(exc).__name__}. Check Manage Roles and role hierarchy.")
            return False
        except Exception as exc:
            print(f"Hunter Domain role assignment failed: {type(exc).__name__}")
            return False
    roles = [r.name for r in sorted((r for r in member_roles if r.name != "@everyone"), key=lambda item: (item.position, item.id), reverse=True)]
    joined_at = int(member.joined_at.timestamp()) if member.joined_at else 0
    with _db()() as con:
        con.execute("UPDATE domain_accounts SET roles_json=?,joined_at=CASE WHEN ? > 0 THEN ? ELSE joined_at END WHERE discord_id=?",
                    (json.dumps(roles, separators=(",", ":")), joined_at, joined_at, int(user_id)))
    return True


def _audit(category, action, actor_id=0, subject_id=0, detail=""):
    try:
        with _db()() as con:
            con.execute(
                "INSERT INTO domain_audit_logs(category,action,actor_id,subject_id,detail,created_at) VALUES(?,?,?,?,?,?)",
                (_clean(category, 32), _clean(action, 120), int(actor_id or 0), int(subject_id or 0), _clean(detail, 500), int(time.time())),
            )
    except Exception as exc:
        print(f"Hunter Domain audit log warning: {type(exc).__name__}")


def track_server_message(message):
    """Track counts only; never store message contents, attachments, or channel text."""
    if not message or not getattr(message, "guild", None) or message.guild.id != _ctx.get("gid"):
        return
    if getattr(message.author, "bot", False):
        return
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    with _db()() as con:
        con.execute(
            "INSERT INTO domain_account_activity(discord_id,day,message_count) VALUES(?,?,1) "
            "ON CONFLICT(discord_id,day) DO UPDATE SET message_count=message_count+1",
            (int(message.author.id), day),
        )


def track_member_join(member):
    if not member or not getattr(member, "guild", None) or member.guild.id != _ctx.get("gid"):
        return
    if not getattr(member, "bot", False):
        _audit("server", "Member joined the support server", actor_id=member.id, subject_id=member.id)


def track_member_remove(member):
    if not member or not getattr(member, "guild", None) or member.guild.id != _ctx.get("gid"):
        return
    if getattr(member, "bot", False):
        return
    _audit("server", "Member left the support server", actor_id=member.id, subject_id=member.id)
    with _db()() as con:
        row = con.execute("SELECT guilds_json FROM domain_accounts WHERE discord_id=?", (int(member.id),)).fetchone()
        if row:
            try:
                guilds = json.loads(row["guilds_json"] or "[]")
            except Exception:
                guilds = []
            guilds = [g for g in guilds if str(g.get("id", "")) != str(_ctx.get("gid"))]
            con.execute("UPDATE domain_accounts SET joined_at=0,roles_json='[]',guilds_json=? WHERE discord_id=?",
                        (json.dumps(guilds, separators=(",", ":")), int(member.id)))


async def oauth_start(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "oauth-start-ip", ip, limit=20, window_seconds=600, block_seconds=600)
    if not allowed:
        _audit("account", "Discord OAuth rate limited", detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many Discord sign-in requests. Try again in {retry} seconds.", 429)
    client_id = _ctx.get("oauth_client_id", "")
    redirect_uri = _ctx.get("oauth_redirect_uri", "")
    if not client_id or not _ctx.get("oauth_client_secret") or not redirect_uri:
        return _json_error("Discord OAuth is not configured on the bot host. Add DISCORD_CLIENT_ID, DISCORD_CLIENT_SECRET and DISCORD_REDIRECT_URI.", 503)
    state = secrets.token_urlsafe(32)
    now = int(time.time())
    with _db()() as con:
        con.execute("DELETE FROM domain_oauth_states WHERE expires_at<?", (now,))
        con.execute("DELETE FROM domain_oauth_pending WHERE created_at<?", (now - WEBSITE_PENDING_SECONDS,))
        con.execute("DELETE FROM domain_account_sessions WHERE expires_at<?", (now,))
        con.execute("DELETE FROM domain_password_reset_codes WHERE expires_at<?", (now,))
        con.execute("DELETE FROM domain_admin_sessions WHERE expires_at<?", (now,))
        con.execute("INSERT INTO domain_oauth_states(state_hash,created_at,expires_at) VALUES(?,?,?)",
                    (hashlib.sha256(state.encode()).hexdigest(), now, now + 600))
    params = {
        "client_id": client_id, "redirect_uri": redirect_uri,
        "response_type": "code", "scope": "identify guilds guilds.join",
        "state": state,
    }
    from urllib.parse import urlencode
    response = web.HTTPFound("https://discord.com/oauth2/authorize?" + urlencode(params))
    response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}={state}; Path=/; Max-Age=600; HttpOnly; Secure; SameSite=Lax")
    raise response


async def oauth_callback(request):
    if request.query.get("error"):
        response = web.HTTPFound("/sign-in?auth_error=discord_cancelled")
        response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
        raise response
    code = request.query.get("code", "")
    state = request.query.get("state", "")
    browser_state = request.cookies.get(WEBSITE_OAUTH_COOKIE, "")
    if (not code or not state or not browser_state or
            not hmac.compare_digest(state, browser_state) or
            len(code) > 2048 or len(state) > 256):
        response = web.HTTPFound("/sign-in?auth_error=invalid_callback")
        response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
        raise response
    now = int(time.time())
    state_hash = hashlib.sha256(state.encode()).hexdigest()
    with _db()() as con:
        saved = con.execute("SELECT expires_at FROM domain_oauth_states WHERE state_hash=?", (state_hash,)).fetchone()
        con.execute("DELETE FROM domain_oauth_states WHERE state_hash=?", (state_hash,))
    if not saved or int(saved["expires_at"]) < now:
        response = web.HTTPFound("/sign-in?auth_error=state_expired")
        response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
        raise response

    client_id = _ctx.get("oauth_client_id", "")
    client_secret = _ctx.get("oauth_client_secret", "")
    redirect_uri = _ctx.get("oauth_redirect_uri", "")
    bot_token = _ctx.get("bot_token", "")
    if not client_id or not client_secret or not redirect_uri or not bot_token:
        response = web.HTTPFound("/sign-in?auth_error=oauth_not_configured")
        response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
        raise response

    timeout = __import__("aiohttp").ClientTimeout(total=25, sock_connect=10, sock_read=15)
    try:
        async with ClientSession(timeout=timeout) as session:
            async with session.post(
                "https://discord.com/api/v10/oauth2/token",
                data={"client_id": client_id, "client_secret": client_secret,
                      "grant_type": "authorization_code", "code": code,
                      "redirect_uri": redirect_uri},
                headers={"Accept": "application/json"},
            ) as response:
                token_data = await response.json(content_type=None)
                if response.status >= 400 or not token_data.get("access_token"):
                    print(f"Discord OAuth token exchange failed: HTTP {response.status}")
                    raise ValueError("token_exchange")
            access_token = token_data["access_token"]
            oauth_headers = {"Authorization": f"Bearer {access_token}", "Accept": "application/json"}
            async with session.get("https://discord.com/api/v10/users/@me", headers=oauth_headers) as response:
                user = await response.json(content_type=None)
                if response.status >= 400 or not user.get("id"):
                    raise ValueError("user_profile")
            guilds_data = []
            after = None
            for _page in range(20):  # Supports up to 4,000 servers while avoiding unbounded requests.
                params = {"limit": 200}
                if after:
                    params["after"] = after
                async with session.get("https://discord.com/api/v10/users/@me/guilds",
                                       params=params, headers=oauth_headers) as response:
                    page_data = await response.json(content_type=None)
                    if response.status >= 400 or not isinstance(page_data, list):
                        raise ValueError("guild_list")
                guilds_data.extend(page_data)
                if len(page_data) < 200:
                    break
                next_after = str(page_data[-1].get("id", "")) if page_data else ""
                if not next_after or next_after == after:
                    break
                after = next_after
            guilds = [{"id": str(g.get("id", "")), "name": str(g.get("name", "")),
                       "icon": str(g.get("icon") or ""), "owner": bool(g.get("owner", False))}
                      for g in guilds_data if isinstance(g, dict) and g.get("id")]
            user_id = int(user["id"])
            guild_id = int(_ctx["gid"])
            is_member = any(g["id"] == str(guild_id) for g in guilds)
            joined_by_flow = not is_member
            if joined_by_flow:
                async with session.put(
                    f"https://discord.com/api/v10/guilds/{guild_id}/members/{user_id}",
                    json={"access_token": access_token},
                    headers={"Authorization": f"Bot {bot_token}", "Content-Type": "application/json"},
                ) as response:
                    if response.status not in (200, 201, 204):
                        body = await response.text()
                        print(f"Discord auto-join failed: HTTP {response.status}; {body[:300]}")
                        raise ValueError("auto_join_failed")
                # The OAuth guild list was fetched before the join. Include the
                # support server in the stored profile immediately after success.
                support_guild = _ctx["bot"].get_guild(guild_id)
                guilds.append({"id": str(guild_id),
                               "name": support_guild.name if support_guild else "Hunter Domain Support Server",
                               "icon": str(support_guild.icon.key) if support_guild and support_guild.icon else "",
                               "owner": False})
    except ValueError as exc:
        reason = str(exc)
        suffix = "join_failed" if reason == "auto_join_failed" else "oauth_failed"
        raise web.HTTPFound(f"/sign-in?auth_error={suffix}")
    except Exception as exc:
        print(f"Discord OAuth callback failed: {type(exc).__name__}: {exc}")
        raise web.HTTPFound("/sign-in?auth_error=oauth_failed")

    # Refresh member details from the bot's own guild cache/API. No message content
    # or unrelated server data is requested from Discord.
    joined_at = 0
    roles = []
    try:
        guild = _ctx["bot"].get_guild(guild_id)
        member = guild.get_member(user_id) if guild else None
        if member is None and guild:
            member = await guild.fetch_member(user_id)
        if member:
            joined_at = int(member.joined_at.timestamp()) if member.joined_at else 0
            roles = [r.name for r in sorted((r for r in member.roles if r.name != "@everyone"), key=lambda role: (role.position, role.id), reverse=True)]
    except Exception:
        pass
    if not joined_at:
        # A successful guilds.join confirms membership even if the bot's cache
        # has not refreshed yet. We mark the OAuth completion time temporarily.
        joined_at = now

    username = _clean(user.get("username"), 80) or "Discord user"
    display_name = _clean(user.get("global_name") or username, 80)
    avatar_hash = _clean(user.get("avatar"), 128)
    banner_hash = _clean(user.get("banner"), 128)
    with _db()() as con:
        old = con.execute("SELECT 1 FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
        pending = secrets.token_urlsafe(36)
        con.execute(
            "INSERT INTO domain_oauth_pending(token_hash,discord_id,discord_username,display_name,avatar_hash,banner_hash,guilds_json,roles_json,joined_at,created_at,existing_account) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (hashlib.sha256(pending.encode()).hexdigest(), user_id, username, display_name, avatar_hash, banner_hash,
             json.dumps(guilds, separators=(",", ":")), json.dumps(roles, separators=(",", ":")), joined_at,
             now, 1 if old else 0),
        )
        if old:
            con.execute("UPDATE domain_accounts SET discord_username=?,display_name=?,avatar_hash=?,banner_hash=?,guilds_json=?,roles_json=?,joined_at=?,last_seen_at=? WHERE discord_id=?",
                        (username, display_name, avatar_hash, banner_hash, json.dumps(guilds), json.dumps(roles), joined_at, now, user_id))
    _audit("account", "Discord OAuth authorized", actor_id=user_id, subject_id=user_id,
           detail="Existing website account" if old else "New website account")
    response = web.HTTPFound("/sign-in?auth=continue")
    response.headers.add("Set-Cookie", f"{WEBSITE_PENDING_COOKIE}={pending}; Path=/; Max-Age={WEBSITE_PENDING_SECONDS}; HttpOnly; Secure; SameSite=Lax")
    response.headers.add("Set-Cookie", f"{WEBSITE_OAUTH_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    raise response


async def auth_pending(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "oauth-pending-ip", ip, limit=90, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many sign-in status checks. Try again in {retry} seconds.", 429)
    token = request.cookies.get(WEBSITE_PENDING_COOKIE, "")
    if not token or len(token) > 256:
        return _json_error("Your Discord sign-in has expired. Start again.", 401)
    digest = hashlib.sha256(token.encode()).hexdigest()
    with _db()() as con:
        row = con.execute("SELECT * FROM domain_oauth_pending WHERE token_hash=? AND created_at>?",
                          (digest, int(time.time()) - WEBSITE_PENDING_SECONDS)).fetchone()
    if not row:
        return _json_error("Your Discord sign-in has expired. Start again.", 401)
    user = {
        "discord_id": str(row["discord_id"]), "username": row["discord_username"],
        "display_name": row["display_name"],
        "avatar_url": _avatar_url(row["discord_id"], row["avatar_hash"]),
        "mode": "login" if int(row["existing_account"]) else "create",
    }
    return web.json_response({"ok": True, "user": user})


async def auth_complete(request):
    token = request.cookies.get(WEBSITE_PENDING_COOKIE, "")
    if not token or len(token) > 256:
        return _json_error("Your Discord sign-in expired. Start again.", 401)
    digest = hashlib.sha256(token.encode()).hexdigest()
    data = await _body(request)
    password = str(data.get("password", ""))
    confirm = str(data.get("confirm_password", ""))
    if not password or len(password) > 128:
        return _json_error("Enter a password between 12 and 128 characters.", 400)
    if len(password) < 12:
        return _json_error("Use at least 12 characters for your password.", 400)

    now = int(time.time())
    with _db()() as con:
        pending = con.execute("SELECT * FROM domain_oauth_pending WHERE token_hash=? AND created_at>?",
                              (digest, now - WEBSITE_PENDING_SECONDS)).fetchone()
    if not pending:
        return _json_error("Your Discord sign-in expired. Start again.", 401)
    user_id = int(pending["discord_id"])
    ip = security_core.client_ip(request)
    allowed_ip, retry_ip = security_core.consume(_db(), "website-password-ip", ip, limit=40, window_seconds=900, block_seconds=900)
    allowed_user, retry_user = security_core.consume(_db(), "website-password-account", str(user_id), limit=8, window_seconds=900, block_seconds=900)
    if not allowed_ip or not allowed_user:
        retry = max(retry_ip, retry_user)
        _audit("account", "Website password attempt rate limited", actor_id=user_id, subject_id=user_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many password attempts. Try again in {retry} seconds.", 429)

    with _db()() as con:
        existing = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
        # Existing accounts only enter their saved password. Confirmation is
        # required exclusively while creating the first website account.
        if existing is None and not hmac.compare_digest(password, confirm):
            con.execute("INSERT INTO domain_audit_logs(category,action,actor_id,subject_id,detail,created_at) VALUES(?,?,?,?,?,?)",
                        ("account", "Website password confirmation failed", user_id, user_id,
                         f"ip={security_core.masked_ip(ip)}", now))
            return _json_error("The two passwords do not match.", 400)
        if existing:
            if int(existing["disabled"] or 0):
                return _json_error("This website account is disabled. Contact the site owner.", 403)
            if not _verify_password(password, existing["password_salt"], existing["password_hash"]):
                con.execute("INSERT INTO domain_audit_logs(category,action,actor_id,subject_id,detail,created_at) VALUES(?,?,?,?,?,?)",
                            ("account", "Website password login failed", user_id, user_id,
                             f"ip={security_core.masked_ip(ip)}", now))
                return _json_error("That password is incorrect.", 401)
            con.execute("UPDATE domain_accounts SET discord_username=?,display_name=?,avatar_hash=?,banner_hash=?,guilds_json=?,roles_json=?,joined_at=?,last_login_at=?,last_seen_at=? WHERE discord_id=?",
                        (pending["discord_username"], pending["display_name"], pending["avatar_hash"], pending["banner_hash"], pending["guilds_json"], pending["roles_json"], pending["joined_at"], now, now, user_id))
            event = "Website account signed in"
        else:
            salt, digest_pw = _hash_password(password)
            con.execute(
                "INSERT INTO domain_accounts(discord_id,discord_username,display_name,avatar_hash,banner_hash,guilds_json,roles_json,joined_at,password_salt,password_hash,created_at,last_login_at,last_seen_at) "
                "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (user_id, pending["discord_username"], pending["display_name"], pending["avatar_hash"], pending["banner_hash"],
                 pending["guilds_json"], pending["roles_json"], pending["joined_at"], salt, digest_pw, now, now, now),
            )
            event = "Website account created"
        con.execute("DELETE FROM domain_oauth_pending WHERE token_hash=?", (digest,))
        session = secrets.token_urlsafe(40)
        con.execute("INSERT INTO domain_account_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)",
                    (hashlib.sha256(session.encode()).hexdigest(), user_id, now, now + WEBSITE_SESSION_SECONDS))
        account = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
    # The website sign-in remains successful even if Discord role assignment is
    # temporarily unavailable; the failure is logged and can be retried next sign-in.
    try:
        await _grant_hunter_x_role(user_id)
    except Exception as exc:
        print(f"Hunter Domain role assignment warning: {type(exc).__name__}")
    with _db()() as con:
        account = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
    security_core.clear(_db(), "website-password-account", str(user_id))
    security_core.clear(_db(), "website-password-ip", ip)
    _audit("account", event, actor_id=user_id, subject_id=user_id)
    response = web.json_response({"ok": True, "user": _account_profile(account)})
    response.headers.add("Set-Cookie", f"{WEBSITE_SESSION_COOKIE}={session}; Path=/; Max-Age={WEBSITE_SESSION_SECONDS}; HttpOnly; Secure; SameSite=Lax")
    response.headers.add("Set-Cookie", f"{WEBSITE_PENDING_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    return response


async def auth_password_forgot(request):
    """Send a 6-digit one-time reset code to the Discord account verified by OAuth."""
    token = request.cookies.get(WEBSITE_PENDING_COOKIE, "")
    if not token or len(token) > 256:
        return _json_error("Your Discord sign-in session expired. Start again.", 401)
    pending_hash = hashlib.sha256(token.encode()).hexdigest()
    now = int(time.time())
    with _db()() as con:
        pending = con.execute(
            "SELECT discord_id,existing_account FROM domain_oauth_pending WHERE token_hash=? AND created_at>?",
            (pending_hash, now - WEBSITE_PENDING_SECONDS),
        ).fetchone()
        if not pending or not int(pending["existing_account"]):
            return _json_error("Start sign-in with the Discord account linked to your existing website account.", 400)
        user_id = int(pending["discord_id"])
        account = con.execute("SELECT disabled FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
        if not account or int(account["disabled"] or 0):
            return _json_error("This account cannot reset its password.", 403)
        previous = con.execute("SELECT created_at FROM domain_password_reset_codes WHERE discord_id=?", (user_id,)).fetchone()
    ip = security_core.client_ip(request)
    allowed_ip, retry_ip = security_core.consume(_db(), "password-reset-request-ip", ip, limit=10, window_seconds=3600, block_seconds=3600)
    allowed_user, retry_user = security_core.consume(_db(), "password-reset-request-account", str(user_id), limit=4, window_seconds=3600, block_seconds=3600)
    if not allowed_ip or not allowed_user:
        retry = max(retry_ip, retry_user)
        _audit("account", "Password reset request rate limited", actor_id=user_id, subject_id=user_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many reset-code requests. Try again in {retry} seconds.", 429)
    if previous and now - int(previous["created_at"]) < 30:
        return _json_error("A reset code was already sent recently. Wait until 30 seconds have passed before requesting another.", 429)

    code = f"{secrets.randbelow(1_000_000):06d}"
    secret = (_ctx.get("bot_token") or "").encode("utf-8")
    code_hash = hmac.new(secret, f"{user_id}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()
    with _db()() as con:
        con.execute(
            "INSERT INTO domain_password_reset_codes(discord_id,code_hash,created_at,expires_at,attempts) VALUES(?,?,?,?,0) "
            "ON CONFLICT(discord_id) DO UPDATE SET code_hash=excluded.code_hash,created_at=excluded.created_at,expires_at=excluded.expires_at,attempts=0",
            (user_id, code_hash, now, now + 60),
        )
    try:
        discord_user = await _ctx["bot"].fetch_user(user_id)
        await discord_user.send(
            f"Your Hunter Domain website password reset code is: **{code}**\n\n"
            "This code expires in **1 minute** and can be used once. Do not share it with anyone. "
            "If you did not request this code, you can ignore this message."
        )
    except Exception as exc:
        with _db()() as con:
            con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (user_id,))
        print(f"Hunter Domain password reset DM failed for {user_id}: {type(exc).__name__}")
        return _json_error("The bot could not DM you. Enable Direct Messages from the Hunter Domain server, then try again.", 503)
    _audit("account", "Website password reset code sent", actor_id=user_id, subject_id=user_id,
           detail=f"ip={security_core.masked_ip(ip)}")
    return web.json_response({"ok": True, "message": "A 6-digit reset code was sent to your Discord DMs. It expires in 1 minute."})


async def auth_password_reset(request):
    """Verify a short-lived DM code and replace the website password."""
    token = request.cookies.get(WEBSITE_PENDING_COOKIE, "")
    if not token or len(token) > 256:
        return _json_error("Your Discord sign-in session expired. Start again.", 401)
    pending_hash = hashlib.sha256(token.encode()).hexdigest()
    data = await _body(request)
    code = str(data.get("code", "")).strip()
    password = str(data.get("password", ""))
    confirm = str(data.get("confirm_password", ""))
    if not re.fullmatch(r"\d{6}", code):
        return _json_error("Enter the 6-digit code from your Discord DMs.", 400)
    if len(password) < 12 or len(password) > 128:
        return _json_error("Use a password between 12 and 128 characters.", 400)
    if not hmac.compare_digest(password, confirm):
        return _json_error("The two passwords do not match.", 400)

    now = int(time.time())
    with _db()() as con:
        pending = con.execute(
            "SELECT discord_id,existing_account FROM domain_oauth_pending WHERE token_hash=? AND created_at>?",
            (pending_hash, now - WEBSITE_PENDING_SECONDS),
        ).fetchone()
    if not pending or not int(pending["existing_account"]):
        return _json_error("Start sign-in with the Discord account linked to your existing website account.", 401)
    user_id = int(pending["discord_id"])
    ip = security_core.client_ip(request)
    allowed_ip, retry_ip = security_core.consume(_db(), "password-reset-verify-ip", ip, limit=20, window_seconds=3600, block_seconds=3600)
    allowed_user, retry_user = security_core.consume(_db(), "password-reset-verify-account", str(user_id), limit=8, window_seconds=3600, block_seconds=3600)
    if not allowed_ip or not allowed_user:
        retry = max(retry_ip, retry_user)
        _audit("account", "Password reset verification rate limited", actor_id=user_id, subject_id=user_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many reset attempts. Try again in {retry} seconds.", 429)

    with _db()() as con:
        reset = con.execute("SELECT * FROM domain_password_reset_codes WHERE discord_id=?", (user_id,)).fetchone()
        if not reset or int(reset["expires_at"]) <= now:
            con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (user_id,))
            return _json_error("That reset code has expired. Request a new one.", 400)
        if int(reset["attempts"]) >= 5:
            con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (user_id,))
            return _json_error("Too many incorrect attempts. Request a new code.", 429)
        secret = (_ctx.get("bot_token") or "").encode("utf-8")
        expected = hmac.new(secret, f"{user_id}:{code}".encode("utf-8"), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected, reset["code_hash"]):
            attempts = int(reset["attempts"]) + 1
            con.execute("INSERT INTO domain_audit_logs(category,action,actor_id,subject_id,detail,created_at) VALUES(?,?,?,?,?,?)",
                        ("account", "Password reset code failed", user_id, user_id,
                         f"ip={security_core.masked_ip(ip)}", now))
            if attempts >= 5:
                con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (user_id,))
                return _json_error("That code is incorrect. Too many attempts; request a new code.", 429)
            con.execute("UPDATE domain_password_reset_codes SET attempts=? WHERE discord_id=?", (attempts, user_id))
            return _json_error(f"That code is incorrect. {5-attempts} attempts remain.", 400)
        account = con.execute("SELECT * FROM domain_accounts WHERE discord_id=? AND disabled=0", (user_id,)).fetchone()
        if not account:
            return _json_error("This account cannot reset its password.", 403)
        salt, digest_pw = _hash_password(password)
        con.execute("UPDATE domain_accounts SET password_salt=?,password_hash=?,last_login_at=?,last_seen_at=? WHERE discord_id=?",
                    (salt, digest_pw, now, now, user_id))
        con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (user_id,))
        con.execute("DELETE FROM domain_oauth_pending WHERE token_hash=?", (pending_hash,))
        con.execute("DELETE FROM domain_account_sessions WHERE discord_id=?", (user_id,))
        session = secrets.token_urlsafe(40)
        con.execute("INSERT INTO domain_account_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)",
                    (hashlib.sha256(session.encode()).hexdigest(), user_id, now, now + WEBSITE_SESSION_SECONDS))
        updated = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
    # Password reset also creates a signed-in session, so ensure the account role is present.
    try:
        await _grant_hunter_x_role(user_id)
    except Exception as exc:
        print(f"Hunter Domain role assignment warning: {type(exc).__name__}")
    with _db() as con:
        updated = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
    security_core.clear(_db(), "password-reset-verify-account", str(user_id))
    security_core.clear(_db(), "password-reset-verify-ip", ip)
    _audit("account", "Website password reset completed", actor_id=user_id, subject_id=user_id)
    response = web.json_response({"ok": True, "user": _account_profile(updated)})
    response.headers.add("Set-Cookie", f"{WEBSITE_SESSION_COOKIE}={session}; Path=/; Max-Age={WEBSITE_SESSION_SECONDS}; HttpOnly; Secure; SameSite=Lax")
    response.headers.add("Set-Cookie", f"{WEBSITE_PENDING_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    return response


async def auth_me(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "website-profile-ip", ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many profile requests. Try again in {retry} seconds.", 429)
    user_id = website_account_id(request)
    if not user_id:
        return _json_error("Sign in to view your profile.", 401)
    with _db()() as con:
        account = con.execute("SELECT * FROM domain_accounts WHERE discord_id=? AND disabled=0", (user_id,)).fetchone()
        today = datetime.now(timezone.utc).date()
        week_start = today - timedelta(days=today.weekday())
        month_start = today.replace(day=1)
        week = con.execute("SELECT COALESCE(SUM(message_count),0) FROM domain_account_activity WHERE discord_id=? AND day>=?", (user_id, week_start.isoformat())).fetchone()[0]
        month = con.execute("SELECT COALESCE(SUM(message_count),0) FROM domain_account_activity WHERE discord_id=? AND day>=?", (user_id, month_start.isoformat())).fetchone()[0]
        total = con.execute("SELECT COALESCE(SUM(message_count),0) FROM domain_account_activity WHERE discord_id=?", (user_id,)).fetchone()[0]
        days = con.execute("SELECT day,message_count FROM domain_account_activity WHERE discord_id=? AND day>=? ORDER BY day", (user_id, min(week_start, month_start).isoformat())).fetchall()
    if not account:
        return _json_error("Website account not found. Sign in again.", 401)
    profile = _account_profile(account)
    profile["activity"] = {"messages_this_week": int(week), "messages_this_month": int(month),
                           "messages_total": int(total), "messages_tracked": int(total), "history": [dict(r) for r in days]}
    profile["server_name"] = "Hunter Domain Support Server"
    # Refresh support-server membership and roles when possible. On temporary
    # Discord API failures, fall back to the last verified membership record.
    member = None
    membership_known = False
    try:
        guild = _ctx["bot"].get_guild(int(_ctx["gid"]))
        if guild is not None:
            member = guild.get_member(int(user_id))
            if member is None:
                member = await guild.fetch_member(int(user_id))
            membership_known = member is not None
    except discord.NotFound:
        membership_known = True
    except Exception:
        membership_known = False
    if member is not None:
        current_roles = [r.name for r in sorted((r for r in member.roles if r.name != "@everyone"), key=lambda role: (role.position, role.id), reverse=True)]
        current_joined = int(member.joined_at.timestamp()) if member.joined_at else int(account["joined_at"] or 0)
        profile["roles"] = current_roles
        profile["joined_at"] = current_joined
        profile["server_member"] = True
        profile["screening_status"] = "Pending" if bool(getattr(member, "pending", False)) else "Complete"
        with _db()() as con:
            con.execute("UPDATE domain_accounts SET roles_json=?,joined_at=? WHERE discord_id=?",
                        (json.dumps(current_roles, separators=(",", ":")), current_joined, int(user_id)))
    elif membership_known:
        profile["roles"] = []
        profile["joined_at"] = 0
        profile["server_member"] = False
        profile["screening_status"] = "Not a server member"
        with _db()() as con:
            con.execute("UPDATE domain_accounts SET roles_json='[]',joined_at=0 WHERE discord_id=?", (int(user_id),))
    else:
        profile["server_member"] = bool(profile["joined_at"])
        profile["screening_status"] = "Not available"
    return web.json_response({"ok": True, "user": profile})


async def auth_logout(request):
    token = request.cookies.get(WEBSITE_SESSION_COOKIE, "")
    user_id = website_account_id(request)
    if token:
        with _db()() as con:
            con.execute("DELETE FROM domain_account_sessions WHERE token_hash=?", (hashlib.sha256(token.encode()).hexdigest(),))
    if user_id:
        _audit("account", "Website account signed out", actor_id=user_id, subject_id=user_id)
    response = web.json_response({"ok": True})
    response.headers.add("Set-Cookie", f"{WEBSITE_SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    return response


async def auth_delete_me(request):
    user_id = website_account_id(request)
    if not user_id:
        return _json_error("Sign in to delete your account.", 401)
    ip = security_core.client_ip(request)
    allowed_ip, retry_ip = security_core.consume(
        _db(), "account-delete-ip", ip, limit=3, window_seconds=86400, block_seconds=86400
    )
    allowed_user, retry_user = security_core.consume(
        _db(), "account-delete-user", str(user_id), limit=1, window_seconds=86400, block_seconds=86400
    )
    if not allowed_ip or not allowed_user:
        retry = max(retry_ip, retry_user)
        _audit("account", "Account deletion rate limited", actor_id=user_id, subject_id=user_id,
               detail=f"ip={security_core.masked_ip(ip)}")
        return _json_error(f"Too many account deletion requests. Try again in {retry} seconds.", 429)
    with _db() as con:
        account = con.execute("SELECT discord_id FROM domain_accounts WHERE discord_id=?", (int(user_id),)).fetchone()
        if not account:
            return _json_error("Website account not found.", 404)
        con.execute("DELETE FROM domain_account_sessions WHERE discord_id=?", (int(user_id),))
        con.execute("DELETE FROM domain_password_reset_codes WHERE discord_id=?", (int(user_id),))
        con.execute("DELETE FROM domain_account_activity WHERE discord_id=?", (int(user_id),))
        con.execute("DELETE FROM domain_oauth_pending WHERE discord_id=?", (int(user_id),))
        con.execute("DELETE FROM domain_reviews WHERE discord_id=?", (int(user_id),))
        # Download events identify the account; remove them with the account record.
        if con.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='domain_download_events'").fetchone():
            con.execute("DELETE FROM domain_download_events WHERE discord_id=?", (int(user_id),))
        # Remove prior audit rows tied to this account. Keep only an anonymous completion event.
        con.execute("DELETE FROM domain_audit_logs WHERE actor_id=? OR subject_id=?", (int(user_id), int(user_id)))
        con.execute("DELETE FROM domain_accounts WHERE discord_id=?", (int(user_id),))
        con.execute("INSERT INTO domain_audit_logs(category,action,actor_id,subject_id,detail,created_at) VALUES(?,?,?,?,?,?)",
                    ("account", "Website account deleted", 0, 0, "Account and linked website data deleted", int(time.time())))
    # Remove account-keyed limiter entries so a deleted account is not retained
    # in the security table. IP-keyed counters are retained because they belong
    # to the network address, not the deleted account.
    for scope in (
        "website-password-account", "password-reset-request-account",
        "password-reset-verify-account",
    ):
        security_core.clear(_db(), scope, str(user_id))
    response = web.json_response({"ok": True})
    response.headers.add("Set-Cookie", f"{WEBSITE_SESSION_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    response.headers.add("Set-Cookie", f"{WEBSITE_PENDING_COOKIE}=; Path=/; Max-Age=0; HttpOnly; Secure; SameSite=Lax")
    return response

_download_stats_cache = {"at": 0, "payload": None}


async def download_stats(request):
    ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(_db(), "download-stats-ip", ip, limit=90, window_seconds=60, block_seconds=60)
    if not allowed:
        return _json_error(f"Too many analytics requests. Try again in {retry} seconds.", 429)
    now_epoch = int(time.time())
    cached = _download_stats_cache.get("payload")
    if cached is not None and now_epoch - int(_download_stats_cache.get("at", 0)) < 60:
        return web.json_response(cached, headers={"Cache-Control": "no-store, private"})
    now = datetime.now(timezone.utc)
    today = now.date()
    week_start = today - timedelta(days=today.weekday())
    month_start = today.replace(day=1)
    with _db()() as con:
        total = int(con.execute("SELECT COUNT(*) FROM domain_download_events").fetchone()[0])
        today_count = int(con.execute("SELECT COUNT(*) FROM domain_download_events WHERE created_at>=?", (int(datetime.combine(today, datetime.min.time(), tzinfo=timezone.utc).timestamp()),)).fetchone()[0])
        week_count = int(con.execute("SELECT COUNT(*) FROM domain_download_events WHERE created_at>=?", (int(datetime.combine(week_start, datetime.min.time(), tzinfo=timezone.utc).timestamp()),)).fetchone()[0])
        month_count = int(con.execute("SELECT COUNT(*) FROM domain_download_events WHERE created_at>=?", (int(datetime.combine(month_start, datetime.min.time(), tzinfo=timezone.utc).timestamp()),)).fetchone()[0])
        chart_start = int(datetime.combine(today - timedelta(days=29), datetime.min.time(), tzinfo=timezone.utc).timestamp())
        rows = con.execute("SELECT date(created_at,'unixepoch') AS day,COUNT(*) AS total FROM domain_download_events WHERE created_at>=? GROUP BY day ORDER BY day", (chart_start,)).fetchall()
        project_rows = con.execute("SELECT d.title,COUNT(e.id) AS total FROM domain_download_events e LEFT JOIN domain_downloads d ON d.id=e.project_id GROUP BY e.project_id ORDER BY total DESC LIMIT 20").fetchall()
    daily = {r["day"]: int(r["total"]) for r in rows}
    # Keep axis labels compact, but send full dates for readable hover/focus tips.
    chart_labels = [(today-timedelta(days=i)).strftime("%m/%d/%Y") for i in range(29,-1,-1)]
    chart_dates = [(today-timedelta(days=i)).strftime("%m/%d/%Y") for i in range(29,-1,-1)]
    chart_values = [daily.get((today-timedelta(days=i)).isoformat(), 0) for i in range(29,-1,-1)]
    week_labels = [(week_start + timedelta(days=i)).strftime("%a") for i in range(7)]
    week_dates = [(week_start + timedelta(days=i)).strftime("%m/%d/%Y") for i in range(7)]
    week_values = [daily.get((week_start + timedelta(days=i)).isoformat(), 0) for i in range(7)]
    payload = {"total": total, "today": today_count, "week": week_count,
               "month": month_count,
               "daily": {"labels": chart_labels, "date_labels": chart_dates, "values": chart_values},
               "week_daily": {"labels": week_labels, "date_labels": week_dates, "values": week_values},
               "projects": [dict(r) for r in project_rows]}
    _download_stats_cache.update(at=now_epoch, payload=payload)
    return web.json_response(payload, headers={"Cache-Control": "no-store, private"})


async def admin_accounts(request):
    error = _require_admin(request)
    if error: return error
    q = _clean(request.query.get("q", ""), 100)
    with _db()() as con:
        sql = "SELECT discord_id,discord_username,display_name,avatar_hash,created_at,last_login_at,last_seen_at,joined_at,disabled FROM domain_accounts"
        params = []
        if q:
            sql += " WHERE discord_username LIKE ? OR display_name LIKE ? OR CAST(discord_id AS TEXT) LIKE ?"
            params.extend([f"%{q}%"]*3)
        sql += " ORDER BY created_at DESC LIMIT 250"
        rows = con.execute(sql, params).fetchall()
    result = []
    for r in rows:
        item = dict(r)
        item["discord_id"] = str(item["discord_id"])
        item["avatar_url"] = _avatar_url(item["discord_id"], item["avatar_hash"])
        result.append(item)
    return web.json_response({"accounts": result})


async def admin_account_detail(request):
    error = _require_admin(request)
    if error: return error
    try: user_id = int(request.match_info["discord_id"])
    except Exception: return _json_error("Invalid Discord account ID.", 400)
    with _db()() as con:
        row = con.execute("SELECT * FROM domain_accounts WHERE discord_id=?", (user_id,)).fetchone()
        activity = con.execute("SELECT day,message_count FROM domain_account_activity WHERE discord_id=? ORDER BY day DESC LIMIT 90", (user_id,)).fetchall()
        total = con.execute("SELECT COALESCE(SUM(message_count),0) FROM domain_account_activity WHERE discord_id=?", (user_id,)).fetchone()[0]
    if not row: return _json_error("Account not found.", 404)
    profile = _account_profile(row)
    profile["messages_total"] = int(total)
    profile["messages_tracked"] = int(total)
    profile["activity_history"] = [dict(r) for r in activity]
    return web.json_response({"account": profile})


async def admin_logs(request):
    error = _require_admin(request)
    if error: return error
    q = _clean(request.query.get("q", ""), 120)
    category = _clean(request.query.get("category", ""), 32)
    try: limit = max(1, min(500, int(request.query.get("limit", "250"))))
    except Exception: limit = 250
    sql = "SELECT id,category,action,actor_id,subject_id,detail,created_at FROM domain_audit_logs WHERE 1=1"
    args = []
    if category and category in ("account", "review", "download", "admin", "server"):
        sql += " AND category=?"; args.append(category)
    if q:
        sql += " AND (action LIKE ? OR detail LIKE ? OR CAST(actor_id AS TEXT) LIKE ? OR CAST(subject_id AS TEXT) LIKE ?)"
        args.extend([f"%{q}%"]*4)
    period = _clean(request.query.get("period", "all"), 12)
    period_seconds = {"24h": 86400, "7d": 7 * 86400, "30d": 30 * 86400}.get(period)
    if period_seconds:
        sql += " AND created_at>=?"; args.append(int(time.time()) - period_seconds)
    sql += " ORDER BY created_at DESC,id DESC LIMIT ?"; args.append(limit)
    with _db()() as con:
        logs = [dict(r) for r in con.execute(sql, args).fetchall()]
    return web.json_response({"logs": logs})

def routes(app):
    app.middlewares.append(cors_middleware)
    app.router.add_route("OPTIONS", "/domain/{tail:.*}", lambda request: web.Response(status=204))
    app.router.add_get("/domain/stats", stats)
    app.router.add_get("/domain/download-stats", download_stats)
    app.router.add_get("/domain/auth/discord", oauth_start)
    app.router.add_get("/domain/auth/callback", oauth_callback)
    app.router.add_get("/domain/auth/pending", auth_pending)
    app.router.add_post("/domain/auth/complete", auth_complete)
    app.router.add_post("/domain/auth/password/forgot", auth_password_forgot)
    app.router.add_post("/domain/auth/password/reset", auth_password_reset)
    app.router.add_get("/domain/auth/me", auth_me)
    app.router.add_post("/domain/auth/logout", auth_logout)
    app.router.add_delete("/domain/auth/me", auth_delete_me)
    app.router.add_get("/domain/reviews", reviews_get)
    app.router.add_post("/domain/reviews", reviews_post)
    app.router.add_get("/domain/links", links_get)
    app.router.add_get("/domain/docs", docs_index)
    app.router.add_get("/domain/docs/{cat}", docs_category)
    app.router.add_get("/domain/docs/{cat}/{slug}", docs_article)
    app.router.add_post("/domain/admin/login", admin_login)
    app.router.add_post("/domain/admin/logout", admin_logout)
    app.router.add_get("/domain/admin/data", admin_data)
    app.router.add_get("/domain/admin/accounts", admin_accounts)
    app.router.add_get("/domain/admin/accounts/{discord_id}", admin_account_detail)
    app.router.add_get("/domain/admin/logs", admin_logs)
    app.router.add_post("/domain/admin/category", admin_save_category)
    app.router.add_delete("/domain/admin/category/{slug}", admin_delete_category)
    app.router.add_post("/domain/admin/article", admin_save_article)
    app.router.add_delete("/domain/admin/article/{cat}/{slug}", admin_delete_article)
    app.router.add_post("/domain/admin/link", admin_add_link)
    app.router.add_delete("/domain/admin/link/{link_id}", admin_delete_link)
    app.router.add_delete("/domain/admin/review/{review_id}", admin_delete_review)
    downloads_feature.routes(app)
