"""Hunter Domain website API (reviews, links, docs, admin and statistics).

All website administration uses one-time Discord-owner codes and short-lived
server-side sessions. No bot or Gofile credentials are returned to clients.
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
from aiohttp import web
from discord import app_commands
from discord.ext import tasks

import docs_core
import downloads_feature

DEFAULT_ORIGINS = {
    "https://hunter-domain.vercel.app",
    "https://hunter-domain-git-main-playerhuntergg.vercel.app",
}
ORIGINS = DEFAULT_ORIGINS | {
    item.strip().rstrip("/") for item in os.getenv("DOMAIN_ORIGINS", "").split(",") if item.strip()
}
_ctx: dict = {}
_hits: dict[str, list[float]] = {}
_cache = {"t": 0, "online": None}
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
    _ctx.update(bot=bot, db=db, gid=int(guild_id), owner=require_owner)
    with db() as con:
        con.executescript("""
        CREATE TABLE IF NOT EXISTS domain_reviews (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,
          rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
          body TEXT NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_links (
          id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, url TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0,
          created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_online (
          ts INTEGER PRIMARY KEY, online INTEGER NOT NULL, total INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_admin_codes (
          id INTEGER PRIMARY KEY CHECK(id=1), code_hash TEXT NOT NULL,
          created_at REAL NOT NULL, expires_at REAL NOT NULL, created_by INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_admin_sessions (
          token_hash TEXT PRIMARY KEY, discord_id INTEGER NOT NULL,
          created_at REAL NOT NULL, expires_at REAL NOT NULL);
        CREATE INDEX IF NOT EXISTS idx_domain_reviews_date ON domain_reviews(created_at DESC);
        CREATE INDEX IF NOT EXISTS idx_domain_online_ts ON domain_online(ts);
        """)
    docs_core.init(db)
    downloads_feature.init(db, _admin_id, _admin_error)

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
                (hashlib.sha256(code.encode()).hexdigest(), now, now + 15, interaction.user.id),
            )
        await interaction.response.send_message(
            f"Website admin login code: `{code}`\nThis code works once and expires in 15 seconds. Do not share it.",
            ephemeral=True,
        )

    @group.command(name="link-add", description="Add a link to the website Links page")
    async def link_add(interaction: discord.Interaction, name: str, url: str, description: str = ""):
        if not await require_owner(interaction):
            return
        parsed = urlparse(url.strip())
        if parsed.scheme != "https" or not parsed.netloc:
            await interaction.response.send_message("URL must start with https://", ephemeral=True)
            return
        with db() as con:
            position = con.execute("SELECT COALESCE(MAX(position),0)+1 FROM domain_links").fetchone()[0]
            cur = con.execute(
                "INSERT INTO domain_links(name,url,description,position,created_at) VALUES(?,?,?,?,?)",
                (_clean(name, 60), url.strip()[:500], _clean(description, 200), position, int(time.time())),
            )
        await interaction.response.send_message(f"Link #{cur.lastrowid} added.", ephemeral=True)

    @group.command(name="link-remove", description="Remove a website link by ID")
    async def link_remove(interaction: discord.Interaction, link_id: int):
        if not await require_owner(interaction):
            return
        with db() as con:
            count = con.execute("DELETE FROM domain_links WHERE id=?", (link_id,)).rowcount
        await interaction.response.send_message("Removed." if count else "No link with that ID.", ephemeral=True)

    @group.command(name="link-list", description="List website links with IDs")
    async def link_list(interaction: discord.Interaction):
        if not await require_owner(interaction):
            return
        with db() as con:
            rows = con.execute("SELECT id,name,url FROM domain_links ORDER BY position").fetchall()
        message = "\n".join(f"`{r['id']}` {r['name']} - {r['url']}" for r in rows) or "No links."
        await interaction.response.send_message(message[:1900], ephemeral=True)

    @group.command(name="review-remove", description="Remove a website review by ID")
    async def review_remove(interaction: discord.Interaction, review_id: int):
        if not await require_owner(interaction):
            return
        with db() as con:
            count = con.execute("DELETE FROM domain_reviews WHERE id=?", (review_id,)).rowcount
        await interaction.response.send_message("Removed." if count else "No review with that ID.", ephemeral=True)

    tree.add_command(group)


@tasks.loop(minutes=30)
async def sample_online():
    bot = _ctx.get("bot")
    if bot is None:
        return
    guild = bot.get_guild(_ctx.get("gid", 0))
    if guild is None:
        return
    try:
        await guild.chunk(cache=True)
    except Exception:
        pass
    now = int(time.time())
    online = sum(1 for member in guild.members if member.status != discord.Status.offline and not member.bot)
    with _db()() as con:
        con.execute("INSERT OR REPLACE INTO domain_online(ts,online,total) VALUES(?,?,?)", (now, online, guild.member_count or len(guild.members)))
        con.execute("DELETE FROM domain_online WHERE ts<?", (now - 8 * 86400,))


@sample_online.before_loop
async def _before_sample_online():
    await _ctx["bot"].wait_until_ready()


@web.middleware
async def cors_middleware(request, handler):
    origin = request.headers.get("Origin", "").rstrip("/")
    if request.method == "OPTIONS":
        response = web.Response(status=204)
    else:
        try:
            response = await handler(request)
        except web.HTTPException:
            raise
        except Exception as exc:
            # Keep the public response generic, but log the exact route and full
            # traceback on Wispbyte so serialization/type errors can be traced
            # to their originating handler instead of being silently masked.
            print(
                "Hunter Domain API error "
                f"[{request.method} {request.path}]: "
                f"{type(exc).__name__}: {exc}"
            )
            traceback.print_exc()
            response = _json_error("The server could not complete this request.", 500)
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
    bot = _ctx["bot"]
    guild = bot.get_guild(_ctx["gid"])
    if guild is None:
        return web.json_response({"total": None, "today": None, "week": None, "month": None,
                                  "online": None, "joins": {"labels": [], "values": []},
                                  "online_series": {"labels": [], "values": []}})
    now = datetime.now(timezone.utc)
    members = list(guild.members)
    joined = [m.joined_at for m in members if m.joined_at]
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    week = today - timedelta(days=today.weekday())
    month = today.replace(day=1)
    labels, values = [], []
    for day_offset in range(29, -1, -1):
        day = today - timedelta(days=day_offset)
        labels.append(day.strftime("%d %b"))
        values.append(sum(1 for dt in joined if day <= dt < day + timedelta(days=1)))
    with _db()() as con:
        samples = con.execute("SELECT ts,online FROM domain_online WHERE ts>=? ORDER BY ts", (int(time.time()) - 86400,)).fetchall()
    online_labels = [datetime.fromtimestamp(r["ts"], timezone.utc).strftime("%H:%M") for r in samples]
    online_values = [int(r["online"]) for r in samples]
    online_now = sum(1 for m in members if m.status != discord.Status.offline and not m.bot)
    return web.json_response({
        "total": guild.member_count if guild.member_count is not None else len(members),
        "today": sum(1 for dt in joined if dt >= today),
        "week": sum(1 for dt in joined if dt >= week),
        "month": sum(1 for dt in joined if dt >= month),
        "online": online_now,
        "joins": {"labels": labels, "values": values},
        "online_series": {"labels": online_labels, "values": online_values},
    })


async def reviews_get(request):
    with _db()() as con:
        rows = con.execute("SELECT id,name,rating,body,created_at FROM domain_reviews ORDER BY created_at DESC,id DESC LIMIT 250").fetchall()
    items = [dict(row) for row in rows]
    total = len(items)
    average = sum(int(item["rating"]) for item in items) / total if total else 0
    return web.json_response({"items": items, "total": total, "average": average})


async def reviews_post(request):
    data = await _body(request)
    if _clean(data.get("website"), 200):
        return web.json_response({"ok": True})
    name, body = _clean(data.get("name"), 32), _clean(data.get("body"), 500)
    try:
        rating = int(data.get("rating", 0))
    except (TypeError, ValueError):
        rating = 0
    if not name or len(body) < 3 or rating not in range(1, 6):
        return _json_error("Enter a name, a rating from 1 to 5, and a review of at least 3 characters.")
    ip = request.headers.get("CF-Connecting-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0].strip() or "unknown"
    now = time.time()
    history = [stamp for stamp in _hits.get(ip, []) if now - stamp < 3600]
    if history:
        _hits[ip] = history
        return _json_error("rate_limited", 429)
    _hits[ip] = [now]
    with _db()() as con:
        con.execute("INSERT INTO domain_reviews(name,rating,body,created_at) VALUES(?,?,?,?)", (name, rating, body, int(now)))
    return web.json_response({"ok": True})


async def links_get(request):
    with _db()() as con:
        rows = con.execute("SELECT id,name,url,description,position FROM domain_links ORDER BY position,id").fetchall()
    return web.json_response({"items": [dict(row) for row in rows]})


async def docs_index(request):
    return web.json_response(docs_core.index(_db()))


async def docs_category(request):
    category = docs_core.category(_db(), request.match_info["cat"])
    if not category:
        return _json_error("Document not found.", 404)
    return web.json_response(category)


async def docs_article(request):
    article = docs_core.article(_db(), request.match_info["cat"], request.match_info["slug"])
    if not article:
        return _json_error("Document not found.", 404)
    return web.json_response(article)


def _require_admin(request):
    error = _admin_error(request)
    return error


async def admin_login(request):
    data = await _body(request)
    code = str(data.get("code", "")).strip()
    if not code or len(code) > 100:
        return _json_error("Enter the one-time Discord admin code.", 400)
    now = time.time()
    with _db()() as con:
        row = con.execute("SELECT code_hash,created_by,expires_at FROM domain_admin_codes WHERE id=1").fetchone()
        con.execute("DELETE FROM domain_admin_codes WHERE id=1")
        if not row or float(row["expires_at"]) < now:
            return _json_error("The code is invalid or has expired. Generate a new code in Discord.", 401)
        supplied = hashlib.sha256(code.encode()).hexdigest()
        if not hmac.compare_digest(supplied, row["code_hash"]):
            return _json_error("The code is invalid or has expired. Generate a new code in Discord.", 401)
        token = secrets.token_urlsafe(36)
        con.execute("INSERT INTO domain_admin_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)",
                    (hashlib.sha256(token.encode()).hexdigest(), int(row["created_by"]), now, now + 12 * 3600))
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
                                     bool(data["enabled"]) if data.get("enabled") is not None else None)
    return web.json_response({"ok": ok, "message": message}, status=200 if ok else 400)


async def admin_delete_category(request):
    error = _require_admin(request)
    if error: return error
    ok, message = docs_core.delete_cat(_db(), request.match_info["slug"])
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
    return web.json_response({"ok": ok, "message": message}, status=200 if ok else 400)


async def admin_delete_article(request):
    error = _require_admin(request)
    if error: return error
    cat, slug = request.match_info["cat"], request.match_info["slug"]
    deleted = docs_core.delete_article(_db(), cat, slug)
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
    return web.json_response({"ok": True})


async def admin_delete_link(request):
    error = _require_admin(request)
    if error: return error
    with _db()() as con:
        count = con.execute("DELETE FROM domain_links WHERE id=?", (int(request.match_info["link_id"]),)).rowcount
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


async def admin_delete_review(request):
    error = _require_admin(request)
    if error: return error
    with _db()() as con:
        count = con.execute("DELETE FROM domain_reviews WHERE id=?", (int(request.match_info["review_id"]),)).rowcount
    return web.json_response({"ok": bool(count)}, status=200 if count else 404)


async def admin_logout(request):
    token = request.headers.get("Authorization", "")
    if token.startswith("Bearer "):
        digest = hashlib.sha256(token[7:].strip().encode()).hexdigest()
        with _db()() as con:
            con.execute("DELETE FROM domain_admin_sessions WHERE token_hash=?", (digest,))
    return web.json_response({"ok": True})


def routes(app):
    app.middlewares.append(cors_middleware)
    app.router.add_route("OPTIONS", "/domain/{tail:.*}", lambda request: web.Response(status=204))
    app.router.add_get("/domain/stats", stats)
    app.router.add_get("/domain/reviews", reviews_get)
    app.router.add_post("/domain/reviews", reviews_post)
    app.router.add_get("/domain/links", links_get)
    app.router.add_get("/domain/docs", docs_index)
    app.router.add_get("/domain/docs/{cat}", docs_category)
    app.router.add_get("/domain/docs/{cat}/{slug}", docs_article)
    app.router.add_post("/domain/admin/login", admin_login)
    app.router.add_post("/domain/admin/logout", admin_logout)
    app.router.add_get("/domain/admin/data", admin_data)
    app.router.add_post("/domain/admin/category", admin_save_category)
    app.router.add_delete("/domain/admin/category/{slug}", admin_delete_category)
    app.router.add_post("/domain/admin/article", admin_save_article)
    app.router.add_delete("/domain/admin/article/{cat}/{slug}", admin_delete_article)
    app.router.add_post("/domain/admin/link", admin_add_link)
    app.router.add_delete("/domain/admin/link/{link_id}", admin_delete_link)
    app.router.add_delete("/domain/admin/review/{review_id}", admin_delete_review)
    downloads_feature.routes(app)
