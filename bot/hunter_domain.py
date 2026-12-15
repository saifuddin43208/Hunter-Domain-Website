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
import downloads_feature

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
    downloads_feature.init(db, _admin_id, _admin_error)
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
        origin = request.headers.get('Origin', '').strip().rstrip('/')
        origin_allowed = origin in ORIGINS

        # Answer browser preflight requests before they reach the API handlers.
        if request.method == 'OPTIONS':
            resp = web.Response(status=204)
        else:
            try:
                resp = await handler(request)
            except web.HTTPException as exc:
                resp = exc
            except Exception as exc:
                print('domain api error:', exc)
                resp = web.json_response({'error': 'server_error'}, status=500)

        if origin_allowed:
            resp.headers.update({
                'Access-Control-Allow-Origin': origin,
                'Vary': 'Origin',
                'Access-Control-Allow-Methods': 'GET, POST, DELETE, OPTIONS',
                'Access-Control-Allow-Headers': 'Content-Type, Authorization',
                'Access-Control-Max-Age': '86400',
            })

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
    app.router.add_post('/domain/admin/login', admin_login)
    app.router.add_get('/domain/admin/data', admin_data)
    app.router.add_post('/domain/admin/category', admin_save_category)
    app.router.add_delete('/domain/admin/category/{slug}', admin_delete_category)
    app.router.add_post('/domain/admin/article', admin_save_article)
    app.router.add_delete('/domain/admin/article/{cat}/{slug}', admin_delete_article)
    app.router.add_post('/domain/admin/link', admin_add_link)
    app.router.add_delete('/domain/admin/link/{link_id}', admin_delete_link)
    app.router.add_delete('/domain/admin/review/{review_id}', admin_delete_review)
    app.router.add_post('/domain/admin/logout', admin_logout)
    app.router.add_route('OPTIONS', '/domain/{tail:.*}', lambda r: web.Response(status=204))
    downloads_feature.routes(app)


_ADMIN_SESSION_SECONDS = 8 * 3600
_admin_attempts = {}


def _digest(value):
    return hashlib.sha256(value.encode('utf-8')).hexdigest()


def _admin_error(message, status=400):
    return web.json_response({'ok': False, 'error': message}, status=status)


def _admin_id(request):
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '):
        return None
    token = auth[7:].strip()
    if len(token) < 32:
        return None
    with _ctx['db']() as c:
        row = c.execute('SELECT discord_id,expires_at FROM domain_admin_sessions WHERE token_hash=?',
                        (_digest(token),)).fetchone()
        if row and float(row['expires_at']) > time.time() and int(row['discord_id']) == int(os.getenv('BOT_OWNER_ID', '0') or 0):
            return int(row['discord_id'])
        if row:
            c.execute('DELETE FROM domain_admin_sessions WHERE token_hash=?', (_digest(token),))
    return None


async def admin_login(request):
    ip = request.remote or '?'
    now = time.time()
    recent = [t for t in _admin_attempts.get(ip, []) if now - t < 60]
    if len(recent) >= 5:
        _admin_attempts[ip] = recent
        return _admin_error('Too many attempts. Wait one minute and generate a new code.', 429)
    _admin_attempts[ip] = recent + [now]
    try:
        data = await request.json()
    except Exception:
        return _admin_error('Invalid request.')
    code = str(data.get('code', '')).strip() if isinstance(data, dict) else ''
    if not code or len(code) > 100:
        return _admin_error('Enter the one-time code from Discord.', 401)
    code_hash = _digest(code)
    with _ctx['db']() as c:
        row = c.execute('SELECT code_hash,expires_at,created_by FROM domain_admin_codes WHERE id=1').fetchone()
        if not row or float(row['expires_at']) <= now or not hmac.compare_digest(row['code_hash'], code_hash):
            if row and float(row['expires_at']) <= now:
                c.execute('DELETE FROM domain_admin_codes WHERE id=1')
            return _admin_error('Invalid or expired code. Generate a new code in Discord.', 401)
        owner_id = int(os.getenv('BOT_OWNER_ID', '0') or 0)
        if owner_id == 0 or int(row['created_by']) != owner_id:
            c.execute('DELETE FROM domain_admin_codes WHERE id=1')
            return _admin_error('Admin code issuer is not configured as the bot owner.', 403)
        # Consume the code exactly once before issuing an admin session.
        c.execute('DELETE FROM domain_admin_codes WHERE id=1 AND code_hash=?', (code_hash,))
        token = secrets.token_urlsafe(48)
        expires = now + _ADMIN_SESSION_SECONDS
        c.execute('INSERT INTO domain_admin_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)',
                  (_digest(token), owner_id, now, expires))
    return web.json_response({'ok': True, 'token': token, 'expires_at': int(expires)})


async def admin_logout(request):
    owner_id = _admin_id(request)
    if not owner_id:
        return _admin_error('Admin session expired. Sign in again.', 401)
    token = request.headers.get('Authorization', '')[7:].strip()
    with _ctx['db']() as c:
        c.execute('DELETE FROM domain_admin_sessions WHERE token_hash=?', (_digest(token),))
    return web.json_response({'ok': True})


async def admin_data(request):
    if not _admin_id(request):
        return _admin_error('Admin session expired. Sign in again.', 401)
    db = _ctx['db']
    with db() as c:
        categories = [dict(r) for r in c.execute('SELECT slug,name,description,position,enabled FROM doc_categories ORDER BY position,slug').fetchall()]
        articles = [dict(r) for r in c.execute('SELECT cat,slug,title,description,content,status,position,updated_at FROM doc_articles ORDER BY cat,position,id').fetchall()]
        links = [dict(r) for r in c.execute('SELECT id,name,url,description,position FROM domain_links ORDER BY position,id').fetchall()]
        reviews = [dict(r) for r in c.execute('SELECT id,name,rating,body,created_at FROM domain_reviews ORDER BY id DESC LIMIT 100').fetchall()]
    return web.json_response({'ok': True, 'categories': categories, 'articles': articles, 'links': links, 'reviews': reviews})


async def admin_save_category(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    try: d = await request.json()
    except Exception: return _admin_error('Invalid request.')
    if not isinstance(d, dict): return _admin_error('Invalid request.')
    ok, msg = docs_core.save_cat(_ctx['db'], str(d.get('slug','')).strip(), d.get('name'), d.get('description'), d.get('position'), d.get('enabled'))
    return web.json_response({'ok': ok, 'message': msg}, status=200 if ok else 400)


async def admin_delete_category(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    ok, msg = docs_core.delete_cat(_ctx['db'], request.match_info['slug'])
    return web.json_response({'ok': ok, 'message': msg}, status=200 if ok else 400)


async def admin_save_article(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    try: d = await request.json()
    except Exception: return _admin_error('Invalid request.')
    if not isinstance(d, dict): return _admin_error('Invalid request.')
    cat, slug = str(d.get('cat','')).strip(), str(d.get('slug','')).strip()
    title = str(d.get('title','')).strip()
    description = str(d.get('description','')).strip()
    content = str(d.get('content',''))
    status = str(d.get('status','draft')).strip().lower()
    if status not in ('draft','published'): return _admin_error('Status must be draft or published.')
    ok, msg = docs_core.save_article(_ctx['db'], cat, slug, title, description, content, status)
    return web.json_response({'ok': ok, 'message': msg}, status=200 if ok else 400)


async def admin_delete_article(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    ok = docs_core.delete_article(_ctx['db'], request.match_info['cat'], request.match_info['slug'])
    return web.json_response({'ok': ok, 'message': 'Article deleted.' if ok else 'Article not found.'}, status=200 if ok else 404)


async def admin_add_link(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    try: d = await request.json()
    except Exception: return _admin_error('Invalid request.')
    if not isinstance(d, dict): return _admin_error('Invalid request.')
    name = CTRL.sub('', str(d.get('name',''))).strip()[:60]
    url = str(d.get('url','')).strip()[:300]
    description = CTRL.sub('', str(d.get('description',''))).strip()[:160]
    u = urlparse(url)
    if not name or u.scheme != 'https' or not u.netloc:
        return _admin_error('Enter a name and a valid https:// URL.')
    with _ctx['db']() as c:
        pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM domain_links').fetchone()[0]
        cur = c.execute('INSERT INTO domain_links(name,url,description,position,created_at) VALUES(?,?,?,?,?)',
                        (name,url,description,pos,int(time.time())))
    return web.json_response({'ok': True, 'id': cur.lastrowid})


async def admin_delete_link(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    try: link_id = int(request.match_info['link_id'])
    except ValueError: return _admin_error('Invalid link ID.')
    with _ctx['db']() as c: changed = c.execute('DELETE FROM domain_links WHERE id=?', (link_id,)).rowcount
    return web.json_response({'ok': bool(changed), 'message': 'Link deleted.' if changed else 'Link not found.'}, status=200 if changed else 404)


async def admin_delete_review(request):
    if not _admin_id(request): return _admin_error('Admin session expired. Sign in again.', 401)
    try: review_id = int(request.match_info['review_id'])
    except ValueError: return _admin_error('Invalid review ID.')
    with _ctx['db']() as c: changed = c.execute('DELETE FROM domain_reviews WHERE id=?', (review_id,)).rowcount
    return web.json_response({'ok': bool(changed), 'message': 'Review deleted.' if changed else 'Review not found.'}, status=200 if changed else 404)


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


@tasks.loop(minutes=30)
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
