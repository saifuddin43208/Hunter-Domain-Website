"""Hunter Domain website API for the existing bot. Public, read-mostly; no secrets are returned.
Env: DOMAIN_ORIGINS=comma-separated site origins allowed by CORS (e.g. https://yourdomain.com)"""
import os, re, time, json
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

ORIGINS = {o.strip().rstrip('/') for o in os.getenv('DOMAIN_ORIGINS', '').split(',') if o.strip()}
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
        ''')
    docs_core.init(db)
    g = app_commands.Group(name='domain', description='Manage the Hunter Domain website (owner only)')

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
        with db() as c:
            n = c.execute('DELETE FROM domain_reviews WHERE id=?', (review_id,)).rowcount
        await i.response.send_message('Removed.' if n else 'No review with that ID.', ephemeral=True)

    # ---- documentation management (owner only; the admin terminal will replace these later) ----
    MDLIMIT = docs_core.MAX_MD

    @g.command(name='doc-save', description='Create or update a documentation article from a Markdown file')
    @app_commands.describe(category='Category slug', slug='Article slug', title='Title', description='Short description',
                           status='draft hides it from the public', file='Markdown file (.md or .txt)')
    async def doc_save(i: discord.Interaction, category: str, slug: str, title: Optional[str] = None, description: Optional[str] = None,
                       status: Optional[Literal['draft', 'published']] = None, file: Optional[discord.Attachment] = None):
        if not await require_owner(i): return
        await i.response.defer(ephemeral=True)
        content = None
        if file:
            if file.size > MDLIMIT or not file.filename.lower().endswith(('.md', '.txt')):
                return await i.followup.send('Attach a .md or .txt file under 60 KB.', ephemeral=True)
            try: content = (await file.read()).decode('utf-8')
            except Exception: return await i.followup.send('The file must be UTF-8 text.', ephemeral=True)
        ok, msg = docs_core.save_article(db, category, slug, title, description, content, status)
        await i.followup.send(msg, ephemeral=True)

    @g.command(name='doc-export', description='Download an article as a Markdown file for editing')
    async def doc_export(i: discord.Interaction, category: str, slug: str):
        if not await require_owner(i): return
        t = docs_core.get_content(db, category, slug)
        if t is None: return await i.response.send_message('No such article.', ephemeral=True)
        await i.response.send_message(file=discord.File(io.BytesIO(t.encode()), filename=f'{slug}.md'), ephemeral=True)

    @g.command(name='doc-list', description='List all articles, including drafts')
    async def doc_list(i: discord.Interaction):
        if not await require_owner(i): return
        rows = docs_core.listing(db)
        txt = '\n'.join(f'{r["position"]}. `{r["cat"]}/{r["slug"]}` [{r["status"]}{"" if r["enabled"] else ", category off"}] {r["title"]}' for r in rows)
        await i.response.send_message(txt[:1900] or 'No articles.', ephemeral=True)

    @g.command(name='doc-order', description='Set an article position inside its category')
    async def doc_order(i: discord.Interaction, category: str, slug: str, position: int):
        if not await require_owner(i): return
        await i.response.send_message('Done.' if docs_core.order_article(db, category, slug, position) else 'No such article.', ephemeral=True)

    @g.command(name='doc-delete', description='Permanently delete an article')
    async def doc_delete(i: discord.Interaction, category: str, slug: str, confirm: bool = False):
        if not await require_owner(i): return
        if not confirm: return await i.response.send_message('This cannot be undone. Run again with confirm set to True. Use doc-export first to keep a copy.', ephemeral=True)
        await i.response.send_message('Deleted.' if docs_core.delete_article(db, category, slug) else 'No such article.', ephemeral=True)

    @g.command(name='cat-save', description='Create or update a documentation category')
    async def cat_save(i: discord.Interaction, slug: str, name: Optional[str] = None, description: Optional[str] = None,
                       position: Optional[int] = None, enabled: Optional[bool] = None):
        if not await require_owner(i): return
        await i.response.send_message(docs_core.save_cat(db, slug, name, description, position, enabled)[1], ephemeral=True)

    @g.command(name='cat-delete', description='Delete an empty documentation category')
    async def cat_delete(i: discord.Interaction, slug: str, confirm: bool = False):
        if not await require_owner(i): return
        if not confirm: return await i.response.send_message('Run again with confirm set to True.', ephemeral=True)
        await i.response.send_message(docs_core.delete_cat(db, slug)[1], ephemeral=True)

    tree.add_command(g)


def routes(app):
    @web.middleware
    async def cors(request, handler):
        if not request.path.startswith('/domain/'):
            return await handler(request)
        origin = request.headers.get('Origin', '').rstrip('/')
        ok = origin in ORIGINS
        if request.method == 'OPTIONS':
            resp = web.Response(status=204)
        else:
            try: resp = await handler(request)
            except web.HTTPException as e: resp = e
            except Exception as e:
                print('domain api error:', e)
                resp = web.json_response({'error': 'server_error'}, status=500)
        if ok:
            resp.headers.update({'Access-Control-Allow-Origin': origin, 'Vary': 'Origin',
                                 'Access-Control-Allow-Methods': 'GET,POST', 'Access-Control-Allow-Headers': 'Content-Type'})
        resp.headers['Cache-Control'] = 'no-store'
        return resp
    app.middlewares.append(cors)
    app.router.add_get('/domain/stats', stats)
    app.router.add_get('/domain/reviews', reviews_get)
    app.router.add_post('/domain/reviews', reviews_post)
    app.router.add_get('/domain/links', links_get)
    app.router.add_get('/domain/docs', docs_index)
    app.router.add_get('/domain/docs/{cat}', docs_category)
    app.router.add_get('/domain/docs/{cat}/{slug}', docs_article)
    app.router.add_route('OPTIONS', '/domain/{tail:.*}', lambda r: web.Response(status=204))


async def stats(request):
    bot, db, gid = _ctx['bot'], _ctx['db'], _ctx['gid']
    g = bot.get_guild(gid)
    if not g: return web.json_response({'error': 'unavailable'}, status=503)
    now = datetime.now(timezone.utc)
    d0 = now.replace(hour=0, minute=0, second=0, microsecond=0)
    wk, mo = d0 - timedelta(days=d0.weekday()), d0.replace(day=1)
    js = [m.joined_at for m in g.members if m.joined_at]
    if time.time() - _cache['t'] > 60:   # online count via Discord's guild counts (no presence intent needed)
        try:
            gi = await bot.fetch_guild(gid, with_counts=True)
            _cache.update(t=time.time(), online=gi.approximate_presence_count)
        except Exception as e: print('online count failed:', e)
    per = Counter(j.date() for j in js)
    days = [(d0 - timedelta(days=29 - k)).date() for k in range(30)]
    with db() as c:
        s = c.execute('SELECT ts,online FROM domain_online WHERE ts>? ORDER BY ts', (int(time.time()) - 86400,)).fetchall()
    return web.json_response({
        'total': g.member_count, 'today': sum(j >= d0 for j in js), 'week': sum(j >= wk for j in js),
        'month': sum(j >= mo for j in js), 'online': _cache['online'],
        'joins': {'labels': [d.strftime('%b %d') for d in days], 'values': [per.get(d, 0) for d in days]},
        'online_series': {'labels': [datetime.fromtimestamp(r['ts'], timezone.utc).strftime('%H:%M') for r in s],
                          'values': [r['online'] for r in s]}})


@tasks.loop(minutes=15)
async def sample_online():
    bot, db, gid = _ctx['bot'], _ctx['db'], _ctx['gid']
    try:
        gi = await bot.fetch_guild(gid, with_counts=True)
        with db() as c:
            c.execute('INSERT OR REPLACE INTO domain_online VALUES(?,?,?)', (int(time.time()), gi.approximate_presence_count or 0, gi.approximate_member_count or 0))
            c.execute('DELETE FROM domain_online WHERE ts<?', (int(time.time()) - 14 * 86400,))
    except Exception as e: print('online sample failed:', e)


async def reviews_get(request):
    with _ctx['db']() as c:
        t = c.execute('SELECT COUNT(*) n, AVG(rating) a FROM domain_reviews').fetchone()
        rows = c.execute('SELECT name,rating,body,created_at FROM domain_reviews ORDER BY id DESC LIMIT 50').fetchall()
    return web.json_response({'total': t['n'], 'average': round(t['a'] or 0, 2), 'items': [dict(r) for r in rows]})


async def reviews_post(request):
    try: d = await request.json()
    except Exception: return web.json_response({'error': 'bad_json'}, status=400)
    if not isinstance(d, dict): return web.json_response({'error': 'bad_json'}, status=400)
    if d.get('website'): return web.json_response({'ok': True}, status=201)   # honeypot
    name = re.sub(r'\s+', ' ', CTRL.sub('', str(d.get('name', '')))).strip()
    body = CTRL.sub('', str(d.get('body', ''))).strip()
    rating = d.get('rating')
    if not (1 <= len(name) <= 32 and 3 <= len(body) <= 500 and isinstance(rating, int) and 1 <= rating <= 5):
        return web.json_response({'error': 'invalid'}, status=400)
    ip, now = request.remote or '?', time.time()   # behind a proxy, configure the real client IP instead
    h = [t for t in _hits.get(ip, []) if now - t < 3600]
    if len(h) >= 3 or (h and now - h[-1] < 30):
        return web.json_response({'error': 'rate_limited'}, status=429)
    _hits[ip] = h + [now]
    with _ctx['db']() as c:
        c.execute('INSERT INTO domain_reviews(name,rating,body,created_at) VALUES(?,?,?,?)', (name, rating, body, int(now)))
    return web.json_response({'ok': True}, status=201)


async def links_get(request):
    with _ctx['db']() as c:
        rows = c.execute('SELECT name,url,description FROM domain_links ORDER BY position,id').fetchall()
    return web.json_response({'items': [dict(r) for r in rows]})


async def docs_index(request):
    return web.json_response(docs_core.index(_ctx['db']))


async def docs_article(request):
    a = docs_core.article(_ctx['db'], request.match_info['cat'], request.match_info['slug'])
    return web.json_response(a) if a else web.json_response({'error': 'not_found'}, status=404)


async def docs_category(request):
    c = docs_core.category(_ctx['db'], request.match_info['cat'])
    return web.json_response(c) if c else web.json_response({'error': 'not_found'}, status=404)
