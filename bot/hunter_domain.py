"""Hunter Domain website API for the existing bot. Public, read-mostly; no secrets are returned.
Env: DOMAIN_ORIGINS=comma-separated site origins allowed by CORS (e.g. https://yourdomain.com)"""
import os, re, time, json, secrets, hashlib, hmac
from collections import Counter
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse
from aiohttp import web
import discord
from discord import app_commands
from discord.ext import tasks
import io
from typing import Optional, Literal
import docs_core

# Explicitly allow the production website and the Vercel Git-main deployment.
# Add any additional trusted frontend origins through DOMAIN_ORIGINS in the bot's .env.
DEFAULT_ORIGINS = {
    'https://hunter-domain.vercel.app',
    'https://hunter-domain-git-main-playerhuntergg.vercel.app',
}
ENV_ORIGINS = {
    origin.strip().rstrip('/')
    for origin in os.getenv('DOMAIN_ORIGINS', '').split(',')
    if origin.strip()
}
ORIGINS = DEFAULT_ORIGINS | ENV_ORIGINS
_ctx = {}           # bot, db, guild_id, owner_check
_hits = {}          # ip -> [timestamps] for review rate limiting
_cache = {'t': 0, 'online': None}
CTRL = re.compile(r'[\x00-\x08\x0b-\x1f\x7f]')


def init(bot, db, guild_id, tree, require_owner):
    _ctx.update(bot=bot, db=db, gid=guild_id, owner=require_owner)
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS domain_reviews (id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL, rating INTEGER NOT NULL CHECK(rating BETWEEN 1 AND 5),
          body TEXT NOT NULL, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_links (id INTEGER PRIMARY KEY AUTOINCREMENT,
          name TEXT NOT NULL, url TEXT NOT NULL, description TEXT NOT NULL DEFAULT '',
          position INTEGER NOT NULL DEFAULT 0, created_at INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_online (ts INTEGER PRIMARY KEY, online INTEGER NOT NULL, total INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_admin_codes (
          id INTEGER PRIMARY KEY CHECK(id=1), code_hash TEXT NOT NULL, created_at REAL NOT NULL,
          expires_at REAL NOT NULL, created_by INTEGER NOT NULL);
        CREATE TABLE IF NOT EXISTS domain_admin_sessions (
          token_hash TEXT PRIMARY KEY, discord_id INTEGER NOT NULL, created_at REAL NOT NULL,
          expires_at REAL NOT NULL);
        ''')
    docs_core.init(db)
    g = app_commands.Group(name='domain', description='Manage the Hunter Domain website (owner only)')

    @g.command(name='admin-code', description='Generate a private, one-time website admin login code')
    async def admin_code(i: discord.Interaction):
        if not await require_owner(i):
            return
        code = secrets.token_urlsafe(12)
        now = time.time()
        with db() as c:
            c.execute('DELETE FROM domain_admin_codes')
            c.execute('INSERT INTO domain_admin_codes(id,code_hash,created_at,expires_at,created_by) VALUES(1,?,?,?,?)',
                      (hashlib.sha256(code.encode()).hexdigest(), now, now + 15.0, i.user.id))
        await i.response.send_message(
            f'Website admin login code: `{code}`\nThis code works once and expires in exactly 15 seconds. Do not share it.',
            ephemeral=True)

    @g.command(name='link-add', description='Add a link to the website Links page')
    async def link_add(i: discord.Interaction, name: str, url: str, description: str = ''):
        if not await require_owner(i): return
        u = urlparse(url.strip())
        if u.scheme != 'https' or not u.netloc:
            return await i.response.send_message('URL must start with https://', ephemeral=True)
        with db() as c:
            pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM domain_links').fetchone()[0]
            cur = c.execute('INSERT INTO domain_links(name,url,description,position,created_at) VALUES(?,?,?,?,?)',
                            (CTRL.sub('', name)[:60], url.strip()[:300], CTRL.sub('', description)[:160], pos, int(time.time())))
        await i.response.send_message(f'Link #{cur.lastrowid} added. It is live on the website now.', ephemeral=True)

    @g.command(name='link-remove', description='Remove a website link by ID')
    async def link_remove(i: discord.Interaction, link_id: int):
        if not await require_owner(i): return
        with db() as c:
            n = c.execute('DELETE FROM domain_links WHERE id=?', (link_id,)).rowcount
        await i.response.send_message('Removed.' if n else 'No link with that ID.', ephemeral=True)

    @g.command(name='link-list', description='List website links with IDs')
    async def link_list(i: discord.Interaction):
        if not await require_owner(i): return
        with db() as c:
            rows = c.execute('SELECT id,name,url FROM domain_links ORDER BY position').fetchall()
        await i.response.send_message('\n'.join(f'`{r["id"]}` {r["name"]} - {r["url"]}' for r in rows) or 'No links.', ephemeral=True)

    @g.command(name='review-remove', description='Remove a website review by ID')
    async def review_remove(i: discord.Interaction, review_id: int):
        if not await require_owner(i): return
