"""Documentation storage and validation. Pure sqlite, no Discord or web imports, so it can be tested alone."""
import re, time
from docs_seed import CATS, ARTS

SLUG = re.compile(r'^[a-z0-9]+(-[a-z0-9]+)*$')
MAX_MD = 60000
_BAD = [
    (re.compile(r'!\['), 'images are not allowed'),
    (re.compile(r'<\s*/?\s*[A-Za-z!]'), 'raw HTML is not allowed'),
    (re.compile(r'\]\(\s*(?:javascript|data|vbscript):', re.I), 'unsafe link'),
    (re.compile('[\U0001F000-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\uFE0F\u200D]'), 'emojis are not allowed'),
]


def validate_md(text):
    """Return an error string, or None if the Markdown is acceptable."""
    if len(text) > MAX_MD: return 'content is too long'
    for rx, msg in _BAD:
        if rx.search(text): return msg
    return None


def init(db):
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS doc_categories (slug TEXT PRIMARY KEY, name TEXT NOT NULL,
          description TEXT NOT NULL DEFAULT '', position INTEGER NOT NULL DEFAULT 0, enabled INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS doc_articles (id INTEGER PRIMARY KEY AUTOINCREMENT,
          cat TEXT NOT NULL REFERENCES doc_categories(slug) ON DELETE CASCADE, slug TEXT NOT NULL,
          title TEXT NOT NULL, description TEXT NOT NULL DEFAULT '', content TEXT NOT NULL,
          status TEXT NOT NULL DEFAULT 'draft' CHECK(status IN ('draft','published')),
          position INTEGER NOT NULL DEFAULT 0, updated_at INTEGER, UNIQUE(cat, slug));
        CREATE INDEX IF NOT EXISTS idx_doc_pub ON doc_articles(cat, status, position);
        ''')
        if c.execute('SELECT COUNT(*) FROM doc_categories').fetchone()[0] == 0:
            for i, (s, n, d) in enumerate(CATS): c.execute('INSERT INTO doc_categories VALUES(?,?,?,?,1)', (s, n, d, i))
            pos = {}
            for cat, slug, title, desc, body in ARTS:
                assert validate_md(body) is None, (cat, slug, validate_md(body))
                pos[cat] = pos.get(cat, 0) + 1
                c.execute('INSERT INTO doc_articles(cat,slug,title,description,content,status,position,updated_at) VALUES(?,?,?,?,?,?,?,NULL)',
                          (cat, slug, title, desc, body, 'published', pos[cat]))
        version = c.execute('PRAGMA user_version').fetchone()[0]
        if version < 2:
            migrate(c)
            c.execute('PRAGMA user_version=2')
            version = 2
        if version < 3:
            migrate_website_accounts(c)
            c.execute('PRAGMA user_version=3')


def migrate(c):
    """One-time changes for databases created from the first seed (runs while user_version < 2)."""
    if c.execute("SELECT 1 FROM doc_categories WHERE slug='terms-privacy'").fetchone() and \
       not c.execute("SELECT 1 FROM doc_categories WHERE slug='terms-of-service'").fetchone():
        pos = c.execute("SELECT position FROM doc_categories WHERE slug='terms-privacy'").fetchone()[0]
        c.execute('UPDATE doc_categories SET position=position+1 WHERE position>?', (pos,))
        c.execute("INSERT INTO doc_categories VALUES('terms-of-service','Terms of Service','The rules for using Hunter Domain and its products.',?,1)", (pos,))
        c.execute("INSERT INTO doc_categories VALUES('privacy-policy','Privacy Policy','What is stored and why.',?,1)", (pos + 1,))
        for slug in ('terms-of-service', 'privacy-policy'):
            c.execute("UPDATE doc_articles SET cat=? WHERE cat='terms-privacy' AND slug=?", (slug, slug))
        if not c.execute("SELECT 1 FROM doc_articles WHERE cat='terms-privacy'").fetchone():
            c.execute("DELETE FROM doc_categories WHERE slug='terms-privacy'")
    c.execute("DELETE FROM doc_articles WHERE cat='website' AND slug='settings'")
    for slug, old, new in (('website-navigation', 'seven pages', 'six pages'), ('website-navigation', '- Settings\n', ''),
                           ('premium-access', '#documentation-terms-privacy--terms-of-service', '#documentation-terms-of-service'),
                           ('privacy-policy', 'Display preferences such as scale, font, accent color, sidebar state and the chosen atmosphere are saved',
                            'Display preferences, namely the sidebar state and the chosen atmosphere, are saved')):
        c.execute('UPDATE doc_articles SET content=REPLACE(content,?,?) WHERE slug=?', (old, new, slug))


def migrate_website_accounts(c):
    """Update untouched shipped copy and add the account guide without overwriting admin edits."""
    replacements = {
        ("website", "website-overview"): [
            ("You can browse the whole site and download available products without creating an account.",
             "You can browse the public pages as a guest. A website account connected through Discord is required to download files or submit a review.")],
        ("website", "website-navigation"): [
            ("The website currently has six pages:\n\n- Home\n- Reviews\n- Statistics\n- Downloads\n- Links\n- Documentation",
             "The website's main navigation includes:\n\n- Home\n- Reviews\n- Statistics, with Server Analytics and Download Analytics\n- Downloads\n- Links\n- Documentation\n- Profile, available after signing in")],
        ("website", "reviews"): [
            ("You can write your own review on the same page.",
             "To submit a review, sign in with Discord. The review uses your Discord display name; guest visitors can read reviews but cannot submit one.")],
        ("website", "statistics"): [
            ("## Download statistics\n\nDownload counts for Hunter External are planned for this page. They are not shown yet.",
             "The Statistics navigation expands into two sections: Server Analytics and Download Analytics. Download Analytics shows total recorded downloads, downloads today, this week and this month, plus daily and current-week charts. These counts begin when download tracking is enabled.")],
        ("website", "downloads"): [
            ("No account is needed to download.",
             "Sign in with Discord to download a file. Guests can view project descriptions and change-logs, but file requests are checked by the website API as well as the page interface.")],
        ("privacy-policy", "privacy-policy"): [
            ("On the website, a review you submit (the name you enter, your rating and your text) is stored and shown publicly.",
             "On the website, a review you submit (your Discord display name, rating and review text) is stored and shown publicly. A separate Hunter Domain website account stores your Discord user ID, username, display name, avatar and banner hashes, server list, support-server roles and join information, and account timestamps. Website passwords are stored as salted PBKDF2 hashes, not in plain text. The site uses a secure session cookie whose token is stored only as a hash.\n\nThe website requests Discord identity and server-list access for sign-in and support-server membership. Its OAuth access token is used during authorization and is not stored in the website database. The website does not request an email address. Message activity is stored only as per-user daily counts; message contents, attachments and channel text are not stored. Activity tracking begins when enabled, so historical counts before that date are unavailable. Standard Discord OAuth does not provide a user bio.\n\nHunter Domain website accounts are separate from the existing Hunter External account system; the two account databases and passwords are not merged.")]
    }
    for (key, pairs) in replacements.items():
        row = c.execute("SELECT content FROM doc_articles WHERE cat=? AND slug=?", key).fetchone()
        if not row:
            continue
        content = row["content"]
        updated = content
        for old, new in pairs:
            updated = updated.replace(old, new)
        if updated != content:
            c.execute("UPDATE doc_articles SET content=?,updated_at=? WHERE cat=? AND slug=?",
                      (updated, int(time.time()), key[0], key[1]))
    # New guide is additive. If an administrator has already created it, leave it untouched.
    if c.execute("SELECT 1 FROM doc_categories WHERE slug='website'").fetchone() and not c.execute(
        "SELECT 1 FROM doc_articles WHERE cat='website' AND slug='website-accounts'").fetchone():
        pos = c.execute("SELECT COALESCE(MAX(position),0)+1 FROM doc_articles WHERE cat='website'").fetchone()[0]
        body = ("Hunter Domain website accounts are separate from Hunter External accounts.\n\n"
                "Continue with Discord to create or access your account. The website requests your basic Discord identity and server list. If you are not already in the Hunter Domain support server, the bot can add you during authorization.\n\n"
                "On first sign-in, create a website password and retype it to confirm. On later sign-ins, enter the same password after authorizing Discord. The password is stored as a salted PBKDF2 hash, not as readable text. The website does not ask for your email address.\n\n"
                "Signed-in users can access file downloads, submit reviews and view their profile. Guests can browse public pages but cannot download files or submit reviews.\n\n"
                "The profile shows Discord identity, avatar and banner when available, support-server join information, roles, server list and message counts. Message counts are stored as daily totals only; message text and attachments are not saved. Activity tracking starts when enabled, so older message totals are not available.\n\n"
                "Standard Discord OAuth does not provide a user bio, so the website marks bio information as unavailable.")
        c.execute("INSERT INTO doc_articles(cat,slug,title,description,content,status,position,updated_at) VALUES(?,?,?,?,?,?,?,NULL)",
                  ("website", "website-accounts", "Website Accounts", "Discord sign-in, passwords and profile information.", body, "published", pos))


def index(db):
    with db() as c:
        cats = c.execute('SELECT slug,name,description FROM doc_categories WHERE enabled=1 ORDER BY position,slug').fetchall()
        out = []
        for k in cats:
            arts = c.execute("SELECT slug,title,description,updated_at FROM doc_articles WHERE cat=? AND status='published' ORDER BY position,id", (k['slug'],)).fetchall()
            out.append({**dict(k), 'articles': [dict(a) for a in arts]})
    return {'categories': out}


def article(db, cat, slug):
    with db() as c:
        r = c.execute("SELECT a.title,a.description,a.content,a.updated_at,a.cat FROM doc_articles a JOIN doc_categories k ON k.slug=a.cat "
                      "WHERE a.cat=? AND a.slug=? AND a.status='published' AND k.enabled=1", (cat, slug)).fetchone()
    return dict(r) if r else None


def save_article(db, cat, slug, title=None, description=None, content=None, status=None):
    if not (SLUG.match(cat) and SLUG.match(slug) and len(slug) <= 60): return False, 'Slugs use lowercase letters, digits and single hyphens.'
    if content is not None:
        err = validate_md(content)
        if err: return False, 'Rejected: ' + err + '.'
    with db() as c:
        if not c.execute('SELECT 1 FROM doc_categories WHERE slug=?', (cat,)).fetchone(): return False, 'No such category.'
        row = c.execute('SELECT id FROM doc_articles WHERE cat=? AND slug=?', (cat, slug)).fetchone()
        now = int(time.time())
        if not row:
            if not (title and content): return False, 'A new article needs a title and a Markdown file.'
            pos = c.execute('SELECT COALESCE(MAX(position),0)+1 FROM doc_articles WHERE cat=?', (cat,)).fetchone()[0]
            c.execute('INSERT INTO doc_articles(cat,slug,title,description,content,status,position,updated_at) VALUES(?,?,?,?,?,?,?,?)',
                      (cat, slug, title[:120], (description or '')[:200], content, status or 'draft', pos, now))
            return True, 'Created as ' + (status or 'draft') + '.'
        if title or description is not None or content is not None:
            c.execute('UPDATE doc_articles SET updated_at=? WHERE id=?', (now, row['id']))
        if title: c.execute('UPDATE doc_articles SET title=? WHERE id=?', (title[:120], row['id']))
        if description is not None: c.execute('UPDATE doc_articles SET description=? WHERE id=?', (description[:200], row['id']))
        if content is not None: c.execute('UPDATE doc_articles SET content=? WHERE id=?', (content, row['id']))
        if status: c.execute('UPDATE doc_articles SET status=? WHERE id=?', (status, row['id']))
    return True, 'Saved.'


def delete_article(db, cat, slug):
    with db() as c: return c.execute('DELETE FROM doc_articles WHERE cat=? AND slug=?', (cat, slug)).rowcount > 0


def order_article(db, cat, slug, position):
    with db() as c: return c.execute('UPDATE doc_articles SET position=? WHERE cat=? AND slug=?', (position, cat, slug)).rowcount > 0


def get_content(db, cat, slug):
    with db() as c:
        r = c.execute('SELECT content FROM doc_articles WHERE cat=? AND slug=?', (cat, slug)).fetchone()
    return r['content'] if r else None


def save_cat(db, slug, name=None, description=None, position=None, enabled=None, old_slug=None):
    if not (SLUG.match(slug) and len(slug) <= 60): return False, 'Slugs use lowercase letters, digits and single hyphens.'
    old_slug = (old_slug or slug).strip()
    if not (SLUG.match(old_slug) and len(old_slug) <= 60): return False, 'The original category slug is invalid.'
    with db() as c:
        c.execute('BEGIN')
        c.execute('PRAGMA defer_foreign_keys=ON')
        row = c.execute('SELECT 1 FROM doc_categories WHERE slug=?', (old_slug,)).fetchone()
        if not row:
            if not name: return False, 'A new category needs a name.'
            pos = position if position is not None else c.execute('SELECT COALESCE(MAX(position),0)+1 FROM doc_categories').fetchone()[0]
            c.execute('INSERT INTO doc_categories VALUES(?,?,?,?,?)', (slug, name[:80], (description or '')[:200], pos, 1 if enabled in (None, True) else 0))
            return True, 'Category created.'
        if old_slug != slug:
            if c.execute('SELECT 1 FROM doc_categories WHERE slug=?', (slug,)).fetchone(): return False, 'A category with that slug already exists.'
            c.execute('UPDATE doc_categories SET slug=? WHERE slug=?', (slug, old_slug))
            c.execute('UPDATE doc_articles SET cat=? WHERE cat=?', (slug, old_slug))
        if name: c.execute('UPDATE doc_categories SET name=? WHERE slug=?', (name[:80], slug))
        if description is not None: c.execute('UPDATE doc_categories SET description=? WHERE slug=?', (description[:200], slug))
        if position is not None: c.execute('UPDATE doc_categories SET position=? WHERE slug=?', (position, slug))
        if enabled is not None: c.execute('UPDATE doc_categories SET enabled=? WHERE slug=?', (1 if enabled else 0, slug))
    return True, 'Saved.'


def delete_cat(db, slug):
    with db() as c:
        if c.execute('SELECT 1 FROM doc_articles WHERE cat=?', (slug,)).fetchone(): return False, 'Category still has articles. Delete or move them first.'
        return (True, 'Deleted.') if c.execute('DELETE FROM doc_categories WHERE slug=?', (slug,)).rowcount else (False, 'No such category.')


def listing(db):
    with db() as c:
        return c.execute('SELECT a.cat,a.slug,a.status,a.position,a.title,k.enabled FROM doc_articles a JOIN doc_categories k ON k.slug=a.cat ORDER BY k.position,a.position,a.id').fetchall()


def category(db, cat):
    """One category with every published article and its content, for the single-page document view."""
    with db() as c:
        k = c.execute('SELECT slug,name,description FROM doc_categories WHERE slug=? AND enabled=1', (cat,)).fetchone()
        if not k: return None
        arts = c.execute("SELECT slug,title,description,content,updated_at FROM doc_articles WHERE cat=? AND status='published' ORDER BY position,id", (cat,)).fetchall()
    return {**dict(k), 'articles': [dict(a) for a in arts]}
