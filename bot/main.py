from dotenv import load_dotenv
load_dotenv()
import os, re, json, time, hmac, hashlib, secrets, sqlite3, asyncio, io
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from aiohttp import web, ClientSession
import discord
from discord import app_commands
from discord.ext import tasks
import hunter_domain
import security_core

TOKEN = os.getenv('DISCORD_TOKEN', '').strip()
OWNER_ID = int(os.getenv('BOT_OWNER_ID', '0') or 0)
GUILD_ID = 1547938679459152032
INVITE_URL = 'https://discord.gg/y9xCbZPp6e'
DB_PATH = os.getenv('DATABASE_PATH', 'hunter_auth.sqlite3')
API_SECRET = os.getenv('API_SECRET', '').strip()
BOT_BANNER_URL = os.getenv('BOT_BANNER_URL', '').strip()
EMOJI_SUCCESS = '<:Coderedeemed:1573340663393550438>'
EMOJI_ERROR = '<:Premiumremoved:1573340960065196233>'
EMOJI_PREMIUM = '<:Premium:1573341332699615282>'
EMOJI_ACCOUNT = '<:Passwordchanged:1573341526900084757>'
EMOJI_UPDATING = '<:Updating:1583000479808495646>'
EMOJI_STOPPED = '<:Stopped:1583000482601893999>'
EMOJI_DISCONTINUED = '<:Discontinued:1583000485235920987>'
EMOJI_RUNNING = '<:Running:1583000488104693850>'
EMOJI_STATUS = '<:status:1583002104426135592>'
EMOJI_LINK = '<:Link:1583014991009681498>'
EMOJI_BOT = '<:bot:1583015823553994883>'
EMOJI_USER = '<:user:1583347417061924957>'
EMOJI_SECURITYLOCK = '<:securitylock:1583347419494752347>'
LIFETIME_UNTIL = 253402300799  # 9999-12-31 UTC
PORT = int(os.getenv('SERVER_PORT', os.getenv('PORT', '8080')))
if not TOKEN: raise RuntimeError('Set DISCORD_TOKEN in Wispbyte environment variables.')
if not API_SECRET or len(API_SECRET) < 32: raise RuntimeError('Set API_SECRET to a random secret of at least 32 characters.')

intents = discord.Intents.default()
intents.guilds = True
intents.members = True
intents.guild_messages = True  # Aggregate message counts; message text is not requested or stored
intents.presences = True  # Required to receive member online/idle/offline statuses
bot = discord.Client(intents=intents)
tree = app_commands.CommandTree(bot)
dismiss_group = app_commands.Group(name='dismiss', description='Manage HUNTER EXTERNAL premium access')
add_group = app_commands.Group(name='add', description='Grant HUNTER EXTERNAL premium access')
http_runner = None


@contextmanager
def db():
    con = sqlite3.connect(DB_PATH, timeout=30)
    con.row_factory = sqlite3.Row
    try:
        # Keep the live database readable only by the bot process on POSIX hosts.
        # This is filesystem protection, not encryption at rest.
        if os.name != "nt":
            try:
                os.chmod(DB_PATH, 0o600)
            except OSError:
                pass
        con.execute("PRAGMA busy_timeout=30000")
        con.execute("PRAGMA foreign_keys=ON")
        con.execute("PRAGMA secure_delete=ON")
        yield con
        con.commit()
    except Exception:
        con.rollback()
        raise
    finally:
        con.close()


def init_db():
    with db() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS settings (
 guild_id INTEGER PRIMARY KEY, role_id INTEGER NOT NULL DEFAULT 0,
 mobile_role_id INTEGER NOT NULL DEFAULT 0, desktop_role_id INTEGER NOT NULL DEFAULT 0,
 signup_role_id INTEGER NOT NULL DEFAULT 0, required_role_id INTEGER NOT NULL DEFAULT 0,
 premium_role_id INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS bot_config (guild_id INTEGER PRIMARY KEY, log_channel_id INTEGER NOT NULL DEFAULT 0, signup_dm_enabled INTEGER NOT NULL DEFAULT 1);
        CREATE TABLE IF NOT EXISTS premium_grants (
 discord_id INTEGER PRIMARY KEY, plan TEXT NOT NULL, expires_at INTEGER NOT NULL DEFAULT 0,
 granted_by INTEGER NOT NULL DEFAULT 0, granted_at INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS feedback_cooldown (discord_id INTEGER PRIMARY KEY, last_at INTEGER NOT NULL DEFAULT 0);
        CREATE TABLE IF NOT EXISTS users (
 discord_id INTEGER PRIMARY KEY, discord_username TEXT NOT NULL, app_username TEXT UNIQUE NOT NULL,
 password_hash TEXT NOT NULL, password_salt TEXT NOT NULL, created_at INTEGER NOT NULL,
 last_login_at INTEGER NOT NULL DEFAULT 0,
 device TEXT NOT NULL DEFAULT '',
 signup_active INTEGER NOT NULL DEFAULT 1, session_version INTEGER NOT NULL DEFAULT 0, session_duration INTEGER NOT NULL DEFAULT 21600);
        ''')
        # Migrate existing databases without deleting registered accounts.
        columns = {row['name'] for row in c.execute('PRAGMA table_info(users)').fetchall()}
        if 'last_login_at' not in columns:
            c.execute('ALTER TABLE users ADD COLUMN last_login_at INTEGER NOT NULL DEFAULT 0')
        if 'username_fix_notified_at' not in columns:
            c.execute('ALTER TABLE users ADD COLUMN username_fix_notified_at INTEGER NOT NULL DEFAULT 0')
        for column, definition in (
            ('device', "TEXT NOT NULL DEFAULT ''"),
            ('signup_active', 'INTEGER NOT NULL DEFAULT 1'),
            ('session_version', 'INTEGER NOT NULL DEFAULT 0'),
            ('session_duration', 'INTEGER NOT NULL DEFAULT 21600')
        ):
            if column not in columns:
                c.execute(f'ALTER TABLE users ADD COLUMN {column} {definition}')
        setting_columns = {row['name'] for row in c.execute('PRAGMA table_info(settings)').fetchall()}
        for column in ('mobile_role_id', 'desktop_role_id', 'signup_role_id', 'required_role_id', 'premium_role_id'):
            if column not in setting_columns:
                c.execute(f'ALTER TABLE settings ADD COLUMN {column} INTEGER NOT NULL DEFAULT 0')
        c.execute('UPDATE settings SET required_role_id=role_id WHERE required_role_id=0 AND role_id<>0')
        bot_columns = {row['name'] for row in c.execute('PRAGMA table_info(bot_config)').fetchall()}
        for column, definition in (('bug_channel_id', 'INTEGER NOT NULL DEFAULT 0'), ('feature_channel_id', 'INTEGER NOT NULL DEFAULT 0'), ('macro_channel_id', 'INTEGER NOT NULL DEFAULT 0'), ('faq_channel_id', 'INTEGER NOT NULL DEFAULT 0'), ('signup_dm_enabled', 'INTEGER NOT NULL DEFAULT 1')):
            if column not in bot_columns:
                c.execute(f'ALTER TABLE bot_config ADD COLUMN {column} {definition}')


def hash_password(password, salt=None):
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac('sha256', password.encode('utf-8'), salt, 310000)
    return salt.hex(), digest.hex()


def verify_password(password, salt_hex, digest_hex):
    try:
        salt = bytes.fromhex(salt_hex)
        _, check = hash_password(password, salt)
        return hmac.compare_digest(check, digest_hex)
    except Exception:
        return False


def make_session(discord_id, premium=False, session_version=0):
    now = int(time.time())
    duration = 12 * 3600 if premium else 6 * 3600
    payload = {'sub': int(discord_id), 'iat': now, 'exp': now + duration, 'ver': int(session_version)}
    raw = json.dumps(payload, separators=(',', ':')).encode()
    body = secrets.token_urlsafe(1) + '.' + __import__('base64').urlsafe_b64encode(raw).decode().rstrip('=')
    sig = hmac.new(API_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
    return body + '.' + sig, payload['exp']


def read_session(request):
    auth = request.headers.get('Authorization', '')
    if not auth.startswith('Bearer '): return None
    token = auth[7:].strip()
    try:
        body, sig = token.rsplit('.', 1)
        expected = hmac.new(API_SECRET.encode(), body.encode(), hashlib.sha256).hexdigest()
        if not hmac.compare_digest(sig, expected): return None
        _, encoded = body.split('.', 1)
        import base64
        payload = json.loads(base64.urlsafe_b64decode(encoded + '=' * (-len(encoded) % 4)))
        if int(payload['exp']) <= int(time.time()): return None
        user_id = int(payload['sub'])
        request['session_payload'] = payload
        with db() as c:
            row = c.execute('SELECT signup_active, session_version FROM users WHERE discord_id=?', (user_id,)).fetchone()
        if not row or not int(row['signup_active']) or int(payload.get('ver', -1)) != int(row['session_version']):
            return None
        return user_id
    except Exception:
        return None


async def get_role_config():
    with db() as c:
        row = c.execute('SELECT * FROM settings WHERE guild_id=?', (GUILD_ID,)).fetchone()
    keys = ('mobile', 'desktop', 'signup', 'required', 'premium')
    if not row: return {key: 0 for key in keys}
    return {'mobile': int(row['mobile_role_id']), 'desktop': int(row['desktop_role_id']),
            'signup': int(row['signup_role_id']), 'required': int(row['required_role_id']),
            'premium': int(row['premium_role_id'])}


async def get_required_role():
    return (await get_role_config())['required']


async def assign_signup_roles(member, device):
    cfg = await get_role_config()
    selected = cfg['mobile'] if device == 'mobile' else cfg['desktop']
    opposite = cfg['desktop'] if device == 'mobile' else cfg['mobile']

    # Resolve configured role IDs and report missing/deleted roles instead of silently skipping them.
    desired_ids = {rid for rid in (cfg['signup'], selected) if rid}
    desired_roles = []
    for role_id in desired_ids:
        role = member.guild.get_role(role_id)
        if role is None:
            print(f'[ROLE CONFIG] Role ID {role_id} does not exist in guild {member.guild.id}.')
            return False, f'Configured role `{role_id}` was not found. Contact the bot owner to correct the configured role ID.'
        desired_roles.append(role)

    old_role = member.guild.get_role(opposite) if opposite else None
    try:
        to_add = [role for role in desired_roles if role not in member.roles]
        if to_add:
            await member.add_roles(*to_add, reason='Hunter External account signup/device selection')
        if old_role and old_role in member.roles:
            await member.remove_roles(old_role, reason='Hunter External device preference changed')
        return True, None
    except discord.Forbidden:
        print(f'[ROLE PERMISSION] Could not assign roles to {member.id}. Check Manage Roles permission and role hierarchy.')
        return False, 'The bot cannot assign the configured roles. An administrator must give it **Manage Roles** permission and move the bot role above the Mobile, Desktop, and Signup roles.'
    except discord.HTTPException as exc:
        print(f'[ROLE API ERROR] Could not update signup roles for {member.id}: {exc}')
        return False, 'Discord rejected the role update. Please contact a server administrator.'


def get_premium_grant(discord_id):
    with db() as c:
        row = c.execute('SELECT plan, expires_at FROM premium_grants WHERE discord_id=?', (discord_id,)).fetchone()
    return (row['plan'], int(row['expires_at'])) if row else None


async def has_premium(discord_id):
    """Premium = the member holds the configured premium role (set with /config-premium).
    Roles given with /add premium carry an expiry; once it has passed the member is no longer premium
    even if the role could not be removed yet."""
    grant = get_premium_grant(discord_id)
    if grant and grant[1] and grant[1] <= int(time.time()):
        return False
    role_id = (await get_role_config())['premium']
    if not role_id:
        return False
    try:
        guild = bot.get_guild(GUILD_ID)
        if not guild:
            return False
        member = guild.get_member(discord_id) or await guild.fetch_member(discord_id)
        return any(r.id == role_id for r in member.roles)
    except Exception:
        return False


async def set_premium_role(discord_id, enabled):
    cfg = await get_role_config()
    if not cfg['premium']: return
    try:
        guild = bot.get_guild(GUILD_ID)
        if not guild: return
        member = guild.get_member(discord_id) or await guild.fetch_member(discord_id)
        role = guild.get_role(cfg['premium'])
        if not role: return
        if enabled and role not in member.roles:
            await member.add_roles(role, reason='Hunter External premium activated')
        elif not enabled and role in member.roles:
            await member.remove_roles(role, reason='Hunter External premium removed')
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        print(f'Could not synchronize premium role for {discord_id}: {exc}')


async def check_member_role(discord_id):
    role_id = await get_required_role()
    if not role_id: return False, 'The server owner has not configured the verification role yet.'
    try:
        guild = bot.get_guild(GUILD_ID)
        if guild:
            member = guild.get_member(discord_id) or await guild.fetch_member(discord_id)
            return any(r.id == role_id for r in member.roles), 'Required role missing.'
        async with ClientSession() as session:
            headers = {'Authorization': f'Bot {TOKEN}'}
            async with session.get(f'https://discord.com/api/v10/guilds/{GUILD_ID}/members/{discord_id}', headers=headers) as resp:
                if resp.status == 404: return False, 'You are not a member of the Hunter server.'
                if resp.status != 200: return False, 'Discord verification is temporarily unavailable.'
                member = await resp.json()
                return role_id in [int(x) for x in member.get('roles', [])], 'Required role missing.'
    except discord.NotFound:
        return False, 'You are not a member of the Hunter server.'
    except Exception:
        return False, 'Discord verification is temporarily unavailable.'


def bot_logo_url():
    if bot.user:
        return bot.user.display_avatar.url
    return None


def bot_banner_url():
    if BOT_BANNER_URL:
        return BOT_BANNER_URL
    banner = getattr(bot.user, 'banner', None) if bot.user else None
    return banner.url if banner else None


def brand_embed(embed):
    """Apply the bot's avatar and configured banner to user-facing embeds."""
    logo = bot_logo_url()
    banner = bot_banner_url()
    if logo:
        embed.set_thumbnail(url=logo)
    if banner:
        embed.set_image(url=banner)
    return embed


def _message_emoji(title):
    value = str(title).casefold()
    if 'discontinued' in value or 'retired' in value:
        return EMOJI_DISCONTINUED
    if any(word in value for word in ('stopped', 'disabled', 'offline', 'ended', 'removed', 'signed out', 'sign-out', 'logout')):
        return EMOJI_STOPPED
    if any(word in value for word in ('running', 'enabled', 'started', 'active', 'available')):
        return EMOJI_RUNNING
    if any(word in value for word in ('update', 'progress', 'release')):
        return EMOJI_UPDATING
    if any(word in value for word in ('status', 'activity', 'statistics')):
        return EMOJI_STATUS
    if 'link' in value:
        return EMOJI_LINK
    if any(word in value for word in ('security', 'password', 'recovery', 'admin')):
        return EMOJI_SECURITYLOCK
    if any(word in value for word in ('account', 'signup', 'sign up', 'user', 'login')):
        return EMOJI_USER
    return EMOJI_BOT


def account_embed(title, description):
    title = str(title)
    if not re.match(r'^<a?:[^:]+:\d+>', title):
        title = f'{_message_emoji(title)} {title}'
    embed = discord.Embed(title=title, description=description, color=0x242424)
    embed.set_footer(text=f'{EMOJI_BOT} HUNTER EXTERNAL | Account Services')
    return brand_embed(embed)


async def require_owner(interaction: discord.Interaction):
    if OWNER_ID == 0 or interaction.user.id != OWNER_ID:
        await interaction.response.send_message(f'{EMOJI_SECURITYLOCK} {EMOJI_ERROR} This command is restricted to the bot owner.', ephemeral=True)
        return False
    return True


async def log_event(title, description, *, color=0x242424):
    """Send an account/premium audit event to the configured logging channel."""
    try:
        with db() as c:
            row = c.execute('SELECT log_channel_id FROM bot_config WHERE guild_id=?', (GUILD_ID,)).fetchone()
        channel_id = int(row['log_channel_id']) if row else 0
        if not channel_id:
            return
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        if not re.match(r'^<a?:[^:]+:\d+>', str(title)):
            title = f'{_message_emoji(title)} {title}'
        embed = discord.Embed(title=title, description=description, color=color, timestamp=datetime.now(timezone.utc))
        embed.set_footer(text=f'{EMOJI_STATUS} HUNTER EXTERNAL | Activity Log')
        await channel.send(embed=embed)
    except Exception as exc:
        print(f'Activity log delivery failed: {exc}')


class ChangePasswordModal(discord.ui.Modal, title='Change HUNTER EXTERNAL Password'):
    current_password = discord.ui.TextInput(label='Current password', placeholder='Enter your current app password', min_length=1, max_length=72)
    new_password = discord.ui.TextInput(label='New password', placeholder='Use a unique password of at least 10 characters', min_length=10, max_length=72)

    async def on_submit(self, interaction: discord.Interaction):
        current = str(self.current_password.value)
        new = str(self.new_password.value)
        with db() as c:
            row = c.execute('SELECT app_username, password_hash, password_salt FROM users WHERE discord_id=?', (interaction.user.id,)).fetchone()
            if not row:
                await interaction.response.send_message('No HUNTER EXTERNAL account is registered to your Discord account.', ephemeral=True)
                return
            if not verify_password(current, row['password_salt'], row['password_hash']):
                await interaction.response.send_message('The current password is incorrect. Your password has not been changed.', ephemeral=True)
                return
            if new == current or new.lower() in {row['app_username'].lower(), 'password123', 'hunterclient'}:
                await interaction.response.send_message('Choose a different, unique app password.', ephemeral=True)
                return
            salt, digest = hash_password(new)
            c.execute('UPDATE users SET password_hash=?, password_salt=? WHERE discord_id=?', (digest, salt, interaction.user.id))
        embed = account_embed(f'{EMOJI_ACCOUNT} Password Updated', 'Your HUNTER EXTERNAL app password has been changed. Use the new password the next time you sign in.')
        await interaction.response.send_message(embed=embed, ephemeral=True)
        await log_event('Password Changed', f'**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**App username:** `{row["app_username"]}`')


class ChangeUsernameModal(discord.ui.Modal, title='Fix HUNTER EXTERNAL Username'):
    current_password = discord.ui.TextInput(label='Current app password', placeholder='Enter your current app password', min_length=1, max_length=72)
    new_username = discord.ui.TextInput(label='Your exact Discord username', placeholder='Enter your Discord username (not display name)', min_length=2, max_length=32)

    async def on_submit(self, interaction: discord.Interaction):
        current = str(self.current_password.value)
        supplied = str(self.new_username.value).strip()
        actual = interaction.user.name
        if supplied.casefold() != actual.casefold():
            await interaction.response.send_message(
                f'{EMOJI_ERROR} Username does not match your current Discord username. Enter **{actual}** exactly, not your server display name, then submit again.',
                ephemeral=True
            )
            return
        with db() as c:
            row = c.execute('SELECT app_username, password_hash, password_salt FROM users WHERE discord_id=?', (interaction.user.id,)).fetchone()
            if not row:
                await interaction.response.send_message(f'{EMOJI_ERROR} No HUNTER EXTERNAL account is linked to your Discord account. Use the signup panel first.', ephemeral=True)
                return
            if not verify_password(current, row['password_salt'], row['password_hash']):
                await interaction.response.send_message(f'{EMOJI_ERROR} The current app password is incorrect. Your username was not changed.', ephemeral=True)
                return
            try:
                c.execute('UPDATE users SET app_username=?, discord_username=?, username_fix_notified_at=0 WHERE discord_id=?',
                          (actual, actual, interaction.user.id))
            except sqlite3.IntegrityError:
                await interaction.response.send_message(f'{EMOJI_ERROR} That username is already linked to another account. Contact staff for help.', ephemeral=True)
                return
        embed = account_embed(f'{EMOJI_SUCCESS} Username Updated',
            f'Your HUNTER EXTERNAL username is now `{actual}`. Use this exact Discord username the next time you sign in.')
        await interaction.response.send_message(embed=embed, ephemeral=True)
        await log_event('App Username Corrected', f'**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**Previous username:** `{row["app_username"]}`\n**New username:** `{actual}`', color=0x2ECC71)



class AccountRecoveryModal(discord.ui.Modal, title='Recover Hunter External Account'):
    new_password = discord.ui.TextInput(label='New app password', placeholder='Create a unique password (10–72 characters)', min_length=10, max_length=72)
    confirm_password = discord.ui.TextInput(label='Confirm new app password', placeholder='Enter the same new password again', min_length=10, max_length=72)

    def __init__(self, device):
        super().__init__()
        self.device = device

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        password = str(self.new_password.value)
        confirmation = str(self.confirm_password.value)
        if password != confirmation:
            await interaction.followup.send(f'{EMOJI_ERROR} The passwords do not match. No changes were made.', ephemeral=True)
            return
        valid, reason = await check_member_role(interaction.user.id)
        if not valid:
            await interaction.followup.send(f'{EMOJI_ERROR} {reason}', ephemeral=True)
            return
        with db() as c:
            row = c.execute('SELECT app_username FROM users WHERE discord_id=?', (interaction.user.id,)).fetchone()
            if not row:
                await interaction.followup.send(f'{EMOJI_ERROR} No Hunter External account is linked to this Discord account.', ephemeral=True)
                return
            if password.lower() in {row['app_username'].lower(), interaction.user.name.lower(), 'password123', 'hunterclient', 'hunterexternal'}:
                await interaction.followup.send(f'{EMOJI_ERROR} Choose a unique password that is not your username or a common password.', ephemeral=True)
                return
            salt, digest = hash_password(password)
            c.execute(
                "UPDATE users SET password_hash=?, password_salt=?, device=?, last_login_at=0, session_version=session_version+1 WHERE discord_id=?",
                (digest, salt, self.device, interaction.user.id)
            )
        guild = bot.get_guild(GUILD_ID)
        if guild:
            try:
                member = guild.get_member(interaction.user.id) or await guild.fetch_member(interaction.user.id)
                await assign_signup_roles(member, self.device)
            except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
                print(f'Could not update recovery roles for {interaction.user.id}: {exc}')
        embed = account_embed(f'{EMOJI_SUCCESS} Account Recovered', 'Your password and device preference have been updated. Previous sessions have been signed out. Sign in again using your new password.')
        embed.add_field(name='Device', value=self.device.title(), inline=True)
        await interaction.followup.send(embed=embed, ephemeral=True)
        await log_event('Account Recovered', f'**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**App username:** `{row["app_username"]}`\n**Device:** {self.device}', color=0x2ECC71)


class RecoveryDeviceSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(
            placeholder='Choose your current Roblox device',
            min_values=1, max_values=1,
            options=[
                discord.SelectOption(label='Desktop', value='desktop', description='I play Roblox on a computer.'),
                discord.SelectOption(label='Mobile', value='mobile', description='I play Roblox on a phone or tablet.')
            ]
        )

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(AccountRecoveryModal(self.values[0]))


class RecoveryDeviceView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(RecoveryDeviceSelect())


class AccountToolsView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label='Change Password', style=discord.ButtonStyle.secondary, custom_id='hunter:change_password')
    async def change_password(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ChangePasswordModal())

    @discord.ui.button(label='Recover Account', style=discord.ButtonStyle.success, custom_id='hunter:recover_account')
    async def recover_account(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild_id != GUILD_ID and not isinstance(interaction.channel, discord.DMChannel):
            await interaction.response.send_message('Use account recovery from the Hunter server or your account-services DM.', ephemeral=True)
            return
        await interaction.response.send_message(
            'Select the device you currently use to play Roblox. Your device role will be updated after recovery:',
            view=RecoveryDeviceView(), ephemeral=True
        )

    @discord.ui.button(label='Change Username', style=discord.ButtonStyle.primary, custom_id='hunter:change_username')
    async def change_username(self, interaction: discord.Interaction, button: discord.ui.Button):
        await interaction.response.send_modal(ChangeUsernameModal())


class SignupModal(discord.ui.Modal, title='Sign Up To Access Hunter External'):
    app_username = discord.ui.TextInput(label='Discord username', placeholder='Enter your exact Discord username', max_length=32)
    app_password = discord.ui.TextInput(label='Create an app password', placeholder='Create a unique app password', min_length=10, max_length=72)

    def __init__(self, device):
        super().__init__()
        self.device = device

    async def on_submit(self, interaction: discord.Interaction):
        await interaction.response.defer(ephemeral=True, thinking=True)
        actual = interaction.user.name
        supplied = str(self.app_username.value).strip()
        if supplied.casefold() != actual.casefold():
            await interaction.followup.send(f'{EMOJI_ERROR} Enter your exact current Discord username: `{actual}`.', ephemeral=True)
            return
        password = str(self.app_password.value)
        if len(password) < 10 or password.lower() in {actual.lower(), 'password123', 'hunterclient', 'hunterexternal'}:
            await interaction.followup.send('Choose a unique app password with at least 10 characters.', ephemeral=True)
            return
        valid, reason = await check_member_role(interaction.user.id)
        if not valid:
            await interaction.followup.send(f'{EMOJI_ERROR} {reason}', ephemeral=True)
            return
        salt, digest = hash_password(password)
        try:
            with db() as c:
                existing = c.execute('SELECT signup_active FROM users WHERE discord_id=?', (interaction.user.id,)).fetchone()
                if existing and int(existing['signup_active']):
                    await interaction.followup.send(f'{EMOJI_ERROR} You already have an active account. Use account recovery if needed.', ephemeral=True)
                    return
                if existing:
                    c.execute(
                        "UPDATE users SET discord_username=?, app_username=?, password_hash=?, password_salt=?, device=?, signup_active=1, session_version=session_version+1, last_login_at=0 WHERE discord_id=?",
                        (actual, supplied, digest, salt, self.device, interaction.user.id))
                else:
                    c.execute(
                        "INSERT INTO users(discord_id,discord_username,app_username,password_hash,password_salt,created_at,device) VALUES(?,?,?,?,?,?,?)",
                        (interaction.user.id, actual, supplied, digest, salt, int(time.time()), self.device))
            guild = bot.get_guild(GUILD_ID)
            role_ok, role_error = False, 'Could not find the configured server.'
            if guild:
                try:
                    member = guild.get_member(interaction.user.id) or await guild.fetch_member(interaction.user.id)
                    role_ok, role_error = await assign_signup_roles(member, self.device)
                except discord.NotFound:
                    role_error = 'Your server membership could not be found.'
                except discord.HTTPException as exc:
                    print(f'[ROLE MEMBER FETCH] Could not fetch {interaction.user.id}: {exc}')
                    role_error = 'Could not verify your server membership.'
            embed = account_embed(f'{EMOJI_ACCOUNT} Hunter External Account Created', 'Your account has been registered successfully.')
            embed.add_field(name='Username', value=f'`{supplied}`', inline=False)
            embed.add_field(name='Device', value=self.device.title(), inline=True)
            embed.add_field(name='Session', value='6 hours standard / 12 hours premium', inline=True)
            embed.add_field(name='Password', value='Stored securely; never displayed or sent in DMs.', inline=False)
            mobile_script = None
            if self.device == 'mobile':
                mobile_script = '```lua\nloadstring(game:HttpGet("https://gist.githubusercontent.com/saifuddin43208/673d19fe8f9d9b596818b19c9f05b3c7/raw/9a8d2f7d328ceccbc801ff8c43661798688b36ad/HunterClient.lua"))()\n```'
            with db() as c:
                dm_config = c.execute('SELECT signup_dm_enabled FROM bot_config WHERE guild_id=?', (GUILD_ID,)).fetchone()
            signup_dm_enabled = True if dm_config is None else bool(dm_config['signup_dm_enabled'])
            if signup_dm_enabled:
                try:
                    await interaction.user.send(content=mobile_script, embed=embed, view=AccountToolsView())
                    dm_status = 'Welcome message and account tools were sent to your DMs.'
                except discord.Forbidden:
                    dm_status = 'Account created, but DMs are unavailable. Enable server Direct Messages.'
            else:
                dm_status = 'Automatic welcome DMs are currently disabled by the bot owner.'
            role_status = 'Your server roles were updated.' if role_ok else f'**Account created, but roles were NOT updated:** {role_error}'
            await interaction.followup.send(f'{EMOJI_USER} {EMOJI_ACCOUNT} Sign-up complete. {dm_status}\n{role_status}', ephemeral=True)
            if not role_ok:
                await log_event('Signup Role Assignment Failed', f'**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**Device:** {self.device}\n**Reason:** {role_error}', color=0xE74C3C)
            await log_event('New Account Registered', f'**User:** {interaction.user.mention} (`{interaction.user.id}`)\n**Username:** `{supplied}`\n**Device:** {self.device}', color=0x2ECC71)
        except sqlite3.IntegrityError:
            await interaction.followup.send(f'{EMOJI_ERROR} This username is already registered. Contact staff.', ephemeral=True)
        except Exception as exc:
            print(f'Hunter External signup failed for {interaction.user.id}: {exc}')
            await interaction.followup.send(
                f'{EMOJI_ERROR} Signup could not be completed because of a server error. Please try again or contact staff.',
                ephemeral=True
            )


class DeviceSelect(discord.ui.Select):
    def __init__(self):
        super().__init__(placeholder='What device do you use to play Roblox?', min_values=1, max_values=1,
            options=[discord.SelectOption(label='Desktop', value='desktop'),
                     discord.SelectOption(label='Mobile', value='mobile')],
            custom_id='hunter:device_select')

    async def callback(self, interaction: discord.Interaction):
        await interaction.response.send_modal(SignupModal(self.values[0]))


class DeviceSelectView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=180)
        self.add_item(DeviceSelect())


class SignupView(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=None)

    @discord.ui.button(label='Recover Account', style=discord.ButtonStyle.success, custom_id='hunter:signup_recover')
    async def recover_account(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message(f'Join the Hunter server first: {INVITE_URL}', ephemeral=True)
            return
        await interaction.response.send_message(
            'Select the device you currently use to play Roblox. Your device role will be updated after recovery:',
            view=RecoveryDeviceView(), ephemeral=True
        )

    @discord.ui.button(label='Sign Up', emoji=EMOJI_ACCOUNT, style=discord.ButtonStyle.primary, custom_id='hunter:signup')
    async def signup(self, interaction: discord.Interaction, button: discord.ui.Button):
        if interaction.guild_id != GUILD_ID:
            await interaction.response.send_message(f'Join the Hunter server first: {INVITE_URL}', ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        valid, reason = await check_member_role(interaction.user.id)
        if not valid:
            await interaction.followup.send(f'{EMOJI_ERROR} {reason}', ephemeral=True)
            return
        await interaction.followup.send('Select the device you use to play Roblox:', view=DeviceSelectView(), ephemeral=True)




@tree.command(name='signup-dm', description='Enable or disable automatic welcome DMs after sign-up (owner only)')
@app_commands.describe(enabled='Turn automatic sign-up DMs on or off')
async def signup_dm_command(interaction: discord.Interaction, enabled: bool):
    if not await require_owner(interaction):
        return
    with db() as c:
        c.execute(
            'INSERT INTO bot_config(guild_id,signup_dm_enabled) VALUES(?,?) '
            'ON CONFLICT(guild_id) DO UPDATE SET signup_dm_enabled=excluded.signup_dm_enabled',
            (GUILD_ID, int(enabled))
        )
    state = f'{EMOJI_RUNNING} enabled' if enabled else f'{EMOJI_STOPPED} disabled'
    await interaction.response.send_message(
        f'{EMOJI_STATUS} Automatic sign-up DMs are now **{state}**.', ephemeral=True
    )


@tree.command(name='logging', description='Set the channel for HUNTER EXTERNAL activity logs')
@app_commands.describe(channel='Text channel where account and premium events will be recorded')
async def logging_command(interaction: discord.Interaction, channel: discord.TextChannel):
    if not await require_owner(interaction):
        return
    if interaction.guild_id != GUILD_ID:
        await interaction.response.send_message(f'{EMOJI_ERROR} Use this command in the configured Hunter server.', ephemeral=True)
        return
    with db() as c:
        c.execute('INSERT INTO bot_config(guild_id,log_channel_id) VALUES(?,?) ON CONFLICT(guild_id) DO UPDATE SET log_channel_id=excluded.log_channel_id', (GUILD_ID, channel.id))
    await interaction.response.send_message(f'{EMOJI_SUCCESS} Activity logs will be sent to {channel.mention}.', ephemeral=True)
    await log_event('Logging Channel Configured', f'**Updated by:** {interaction.user.mention}\n**Channel:** {channel.mention}')




@tree.command(name='config-premium', description='Choose the role that gives members Premium in the Hunter External app')
@app_commands.describe(role='Anyone with this role gets Premium. Give or remove the role to grant or revoke it.')
async def config_premium(interaction: discord.Interaction, role: discord.Role):
    if not await require_owner(interaction): return
    if interaction.guild_id != GUILD_ID:
        await interaction.response.send_message('Use this command in the configured Hunter server.', ephemeral=True)
        return
    with db() as c:
        c.execute(
            'INSERT INTO settings(guild_id,premium_role_id) VALUES(?,?) '
            'ON CONFLICT(guild_id) DO UPDATE SET premium_role_id=excluded.premium_role_id',
            (GUILD_ID, role.id))
    await interaction.response.send_message(
        f'{EMOJI_PREMIUM} **Premium role set to {role.mention}.**\n'
        'Members with this role get Premium in the app. It applies at their next login or when they press **Refresh status** on the Premium page. '
        'Remove the role to take Premium away.', ephemeral=True)
    await log_event('Premium Role Configured', f'**Updated by:** {interaction.user.mention}\n**Role:** {role.mention}')


@tree.command(name='config-feedback', description='Choose where in-app bug reports, feature requests, macro requests and FAQ questions are posted')
@app_commands.describe(bug_channel='Channel for bug reports', feature_channel='Channel for feature requests',
    macro_channel='Channel for macro requests (optional, defaults to the feature channel)',
    faq_channel='Channel for FAQ questions (optional, defaults to the feature channel)')
async def config_feedback(interaction: discord.Interaction, bug_channel: discord.TextChannel,
                          feature_channel: discord.TextChannel, macro_channel: discord.TextChannel | None = None,
                          faq_channel: discord.TextChannel | None = None):
    if not await require_owner(interaction): return
    if interaction.guild_id != GUILD_ID:
        await interaction.response.send_message('Use this command in the configured Hunter server.', ephemeral=True)
        return
    macro = macro_channel or feature_channel
    faq = faq_channel or feature_channel
    with db() as c:
        c.execute(
            'INSERT INTO bot_config(guild_id,bug_channel_id,feature_channel_id,macro_channel_id,faq_channel_id) VALUES(?,?,?,?,?) '
            'ON CONFLICT(guild_id) DO UPDATE SET bug_channel_id=excluded.bug_channel_id, feature_channel_id=excluded.feature_channel_id, macro_channel_id=excluded.macro_channel_id, faq_channel_id=excluded.faq_channel_id',
            (GUILD_ID, bug_channel.id, feature_channel.id, macro.id, faq.id))
    await interaction.response.send_message(
        f'{EMOJI_SUCCESS} **Feedback channels set**\nBugs: {bug_channel.mention}\nFeatures: {feature_channel.mention}\nMacros: {macro.mention}\nFAQ: {faq.mention}\nEach member can send one report, question or request every 12 hours.', ephemeral=True)
    await log_event('Feedback Channels Configured', f'**Updated by:** {interaction.user.mention}\n**Bugs:** {bug_channel.mention}\n**Features:** {feature_channel.mention}\n**Macros:** {macro.mention}\n**FAQ:** {faq.mention}')




def parse_duration(value):
    m = re.fullmatch(r'\s*(\d+)\s*([mhdwy])\s*', value.lower())
    if not m: raise ValueError('Use a duration such as 30m, 12h, 30d, 2w, or 1y.')
    n = int(m.group(1)); unit = m.group(2)
    if n <= 0: raise ValueError('The duration must be greater than zero.')
    return n * {'m':60,'h':3600,'d':86400,'w':604800,'y':31536000}[unit]



@tree.command(name='sign-out', description='Force sign out a registered Hunter External user')
@app_commands.describe(user='The user whose active sessions should be invalidated')
async def sign_out_command(interaction: discord.Interaction, user: discord.User):
    if not await require_owner(interaction):
        return
    with db() as c:
        row = c.execute('SELECT app_username, signup_active FROM users WHERE discord_id=?', (user.id,)).fetchone()
        if not row or not int(row['signup_active']):
            await interaction.response.send_message(f'{EMOJI_ERROR} That user does not have an active Hunter External account.', ephemeral=True)
            return
        c.execute('UPDATE users SET session_version=session_version+1, last_login_at=0 WHERE discord_id=?', (user.id,))
    await interaction.response.send_message(
        f'{EMOJI_SUCCESS} All active sessions for {user.mention} have been invalidated. They must sign in again.',
        ephemeral=True
    )
    try:
        await user.send(embed=account_embed('Hunter External | Signed Out', 'An administrator has signed out your account. Please sign in again to continue.'))
    except (discord.Forbidden, discord.HTTPException):
        pass
    await log_event('User Signed Out', f'**User:** {user.mention} (`{user.id}`)\n**App username:** `{row["app_username"]}`\n**By:** {interaction.user.mention}')

@tree.command(name='status', description='View Hunter External user and premium statistics')
async def status_command(interaction: discord.Interaction):
    if not await require_owner(interaction): return
    with db() as c:
        total = c.execute('SELECT COUNT(*) FROM users WHERE signup_active=1').fetchone()[0]
        premium_rows = c.execute('SELECT discord_id FROM users WHERE signup_active=1').fetchall()
        mobile = c.execute("SELECT COUNT(*) FROM users WHERE signup_active=1 AND device='mobile'").fetchone()[0]
        desktop = c.execute("SELECT COUNT(*) FROM users WHERE signup_active=1 AND device='desktop'").fetchone()[0]
    guild = bot.get_guild(GUILD_ID)
    prem_role = guild.get_role((await get_role_config())['premium']) if guild else None
    role_ids = {m.id for m in prem_role.members} if prem_role else set()
    premium = sum(1 for r in premium_rows if int(r['discord_id']) in role_ids)
    embed = account_embed('Hunter External | Status', 'Current registered account statistics.')
    embed.add_field(name='Active Users', value=str(total), inline=True)
    embed.add_field(name='Premium Users', value=str(premium), inline=True)
    embed.add_field(name='Standard Users', value=str(total-premium), inline=True)
    embed.add_field(name='Mobile', value=str(mobile), inline=True)
    embed.add_field(name='Desktop', value=str(desktop), inline=True)
    await interaction.response.send_message(embed=embed, ephemeral=True)


@tree.command(name='push-update', description='DM all registered users with an update')
@app_commands.describe(description='The update message to send to all registered users')
async def push_update_command(interaction: discord.Interaction, description: str):
    if not await require_owner(interaction): return
    if not description.strip() or len(description) > 3500:
        await interaction.response.send_message('Description must be between 1 and 3,500 characters.', ephemeral=True)
        return
    with db() as c:
        ids = [int(row['discord_id']) for row in c.execute('SELECT discord_id FROM users WHERE signup_active=1').fetchall()]
    await interaction.response.defer(ephemeral=True, thinking=True)
    sent = failed = 0
    for user_id in ids:
        try:
            user = bot.get_user(user_id) or await bot.fetch_user(user_id)
            await user.send(embed=account_embed('Hunter External | New Update', description))
            sent += 1
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            failed += 1
        await asyncio.sleep(0.8)
    await interaction.followup.send(f'{EMOJI_SUCCESS} Update delivery finished.\nSent: **{sent}**\nFailed: **{failed}**\nTotal: **{len(ids)}**', ephemeral=True)
    await log_event('Mass Update Sent', f'**Sent:** {sent}\n**Failed:** {failed}\n**Total:** {len(ids)}')


class ResetSignupView(discord.ui.View):
    def __init__(self, owner_id):
        super().__init__(timeout=60)
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message('Only the command issuer can confirm this reset.', ephemeral=True)
            return False
        return True

    @discord.ui.button(label='Confirm Reset', style=discord.ButtonStyle.danger)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        with db() as c:
            changed = c.execute("UPDATE users SET signup_active=0,password_hash='',password_salt='',last_login_at=0,session_version=session_version+1 WHERE signup_active=1").rowcount
        for item in self.children: item.disabled = True
        await interaction.response.edit_message(
            content=f'{EMOJI_SUCCESS} Reset complete. **{changed} accounts** are signed out and must sign up again. Premium memberships were preserved.',
            view=self)
        await log_event('All Signups Reset', f'**Reset by:** {interaction.user.mention}\n**Accounts:** {changed}', color=0xE74C3C)
        self.stop()

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        for item in self.children: item.disabled = True
        await interaction.response.edit_message(content='Reset cancelled. No accounts were changed.', view=self)
        self.stop()


@tree.command(name='reset-all-sign-up', description='Sign out all accounts and require signup again')
async def reset_all_sign_up(interaction: discord.Interaction):
    if not await require_owner(interaction): return
    with db() as c:
        count = c.execute('SELECT COUNT(*) FROM users WHERE signup_active=1').fetchone()[0]
    await interaction.response.send_message(
        f'**Confirm global signup reset**\nThis will sign out **{count} active accounts**, invalidate sessions, and require users to sign up again. Premium records will be preserved.',
        view=ResetSignupView(interaction.user.id), ephemeral=True)


# Owner-only premium removal. Usage: /dismiss premium user:@member
@dismiss_group.command(name='premium', description='Remove HUNTER EXTERNAL premium (takes the Premium role and clears its timer)')
@app_commands.describe(user='The Discord user whose premium access should be removed')
async def dismiss_premium(interaction: discord.Interaction, user: discord.User):
    if not await require_owner(interaction):
        return
    if not (await get_role_config())['premium']:
        await interaction.response.send_message(f'{EMOJI_ERROR} No premium role is configured yet. Use /config-premium first.', ephemeral=True)
        return
    with db() as c:
        c.execute('DELETE FROM premium_grants WHERE discord_id=?', (user.id,))
    await set_premium_role(user.id, False)
    await interaction.response.send_message(f'{EMOJI_SUCCESS} Premium access has been removed from {user.mention}.', ephemeral=True)
    await log_event('Premium Access Removed', f'**User:** {user.mention} (`{user.id}`)\n**Removed by:** {interaction.user.mention}', color=0xE74C3C)


PLAN_DEFAULT_SECONDS = {'Monthly': 30 * 86400, 'Yearly': 365 * 86400}


# Owner-only premium grant. Usage: /add premium user:@member plan:Monthly role_duration:30d
@add_group.command(name='premium', description='Give a member the Premium role for a plan')
@app_commands.describe(user='The member who gets Premium',
    plan='Monthly, Yearly or Lifetime (Lifetime never expires)',
    role_duration='How long the Premium role lasts before it is taken, e.g. 30d, 12h, 2w, 1y (ignored for Lifetime)')
@app_commands.choices(plan=[app_commands.Choice(name='Monthly', value='Monthly'),
                            app_commands.Choice(name='Yearly', value='Yearly'),
                            app_commands.Choice(name='Lifetime', value='Lifetime')])
async def add_premium(interaction: discord.Interaction, user: discord.Member, plan: app_commands.Choice[str],
                      role_duration: str | None = None):
    if not await require_owner(interaction):
        return
    if interaction.guild_id != GUILD_ID:
        await interaction.response.send_message(f'{EMOJI_ERROR} Use this command in the configured Hunter server.', ephemeral=True)
        return
    cfg = await get_role_config()
    role = interaction.guild.get_role(cfg['premium']) if cfg['premium'] else None
    if not role:
        await interaction.response.send_message(f'{EMOJI_ERROR} The premium role is not configured (or was deleted). Use /config-premium first.', ephemeral=True)
        return

    plan_name = plan.value
    now = int(time.time())
    if plan_name == 'Lifetime':
        expires_at = 0  # 0 = never expires
    else:
        try:
            seconds = parse_duration(role_duration) if role_duration else PLAN_DEFAULT_SECONDS[plan_name]
        except ValueError as exc:
            await interaction.response.send_message(f'{EMOJI_ERROR} {exc}', ephemeral=True)
            return
        # Renewing while still premium adds the new time on top of what is left.
        existing = get_premium_grant(user.id)
        base = existing[1] if existing and existing[1] > now else now
        if existing and existing[1] == 0 and role in user.roles:
            await interaction.response.send_message(f'{EMOJI_ERROR} {user.mention} already has Lifetime premium. Use /dismiss premium first to change it.', ephemeral=True)
            return
        expires_at = base + seconds

    try:
        if role not in user.roles:
            await user.add_roles(role, reason=f'Hunter External premium ({plan_name}) by {interaction.user}')
    except (discord.Forbidden, discord.HTTPException) as exc:
        print(f'[PREMIUM ROLE] Could not give role to {user.id}: {exc}')
        await interaction.response.send_message(
            f'{EMOJI_ERROR} I could not give {role.mention}. Give the bot **Manage Roles** and move its role above the premium role.', ephemeral=True)
        return

    with db() as c:
        c.execute(
            'INSERT INTO premium_grants(discord_id,plan,expires_at,granted_by,granted_at) VALUES(?,?,?,?,?) '
            'ON CONFLICT(discord_id) DO UPDATE SET plan=excluded.plan, expires_at=excluded.expires_at, granted_by=excluded.granted_by, granted_at=excluded.granted_at',
            (user.id, plan_name, expires_at, interaction.user.id, now))
    until = 'never (Lifetime)' if not expires_at else f'<t:{expires_at}:F> (<t:{expires_at}:R>)'
    await interaction.response.send_message(
        f'{EMOJI_PREMIUM} **Premium added**\nMember: {user.mention}\nPlan: **{plan_name}**\nRole: {role.mention}\nRole removed: {until}', ephemeral=True)
    await log_event('Premium Added', f'**User:** {user.mention} (`{user.id}`)\n**Plan:** {plan_name}\n**Role removed:** {until}\n**By:** {interaction.user.mention}', color=0x2ECC71)


@tasks.loop(minutes=1)
async def expire_premium_roles():
    """Takes the premium role away from members whose plan time has run out."""
    now = int(time.time())
    with db() as c:
        due = [(int(r['discord_id']), r['plan']) for r in
               c.execute('SELECT discord_id, plan FROM premium_grants WHERE expires_at>0 AND expires_at<=?', (now,)).fetchall()]
    for discord_id, plan_name in due:
        await set_premium_role(discord_id, False)
        # Only forget the grant once the role is really gone, otherwise try again next minute.
        still_has = False
        try:
            guild = bot.get_guild(GUILD_ID)
            role = guild.get_role((await get_role_config())['premium']) if guild else None
            if role:
                member = guild.get_member(discord_id) or await guild.fetch_member(discord_id)
                still_has = role in member.roles
        except discord.NotFound:
            still_has = False  # left the server
        except Exception:
            still_has = True
        if still_has:
            continue
        with db() as c:
            c.execute('DELETE FROM premium_grants WHERE discord_id=? AND expires_at>0 AND expires_at<=?', (discord_id, now))
        await log_event('Premium Expired', f'**User:** <@{discord_id}> (`{discord_id}`)\n**Plan:** {plan_name}\nThe premium role was removed.', color=0xE74C3C)
        try:
            user = bot.get_user(discord_id) or await bot.fetch_user(discord_id)
            await user.send(embed=account_embed('Hunter External | Premium Ended',
                f'Your {plan_name} premium has ended and the Premium role was removed. Thank you for supporting Hunter External!'))
        except (discord.Forbidden, discord.NotFound, discord.HTTPException):
            pass


@expire_premium_roles.before_loop
async def before_expire_premium_roles():
    await bot.wait_until_ready()






# ---- Owner-only Discord embed composer ----
def _embed_color(value):
    if not value:
        return discord.Colour(0x242424)
    raw = str(value).strip().removeprefix('#')
    if not re.fullmatch(r'[0-9a-fA-F]{6}', raw):
        raise ValueError('Color must be a six-digit hex value, for example #242424.')
    return discord.Colour(int(raw, 16))


def _parse_embed_fields(raw):
    if not raw:
        return []
    fields = []
    for line_number, line in enumerate(str(raw).splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        parts = [part.strip() for part in line.split('|', 2)]
        if len(parts) < 2 or not parts[0] or not parts[1]:
            raise ValueError(f'Field line {line_number} must use: Name | Value | inline (optional).')
        inline = False
        if len(parts) == 3:
            if parts[2].lower() not in ('true', 'false', 'yes', 'no', 'inline', 'block'):
                raise ValueError(f'Field line {line_number}: inline must be true/false.')
            inline = parts[2].lower() in ('true', 'yes', 'inline')
        fields.append((parts[0], parts[1], inline))
    if len(fields) > 25:
        raise ValueError('Discord embeds support a maximum of 25 fields.')
    for name, value, _ in fields:
        if len(name) > 256:
            raise ValueError('Field names must be 256 characters or fewer.')
        if len(value) > 1024:
            raise ValueError('Field values must be 1,024 characters or fewer.')
    return fields


async def _read_embed_image(attachment, label):
    if attachment is None:
        return None
    content_type = (attachment.content_type or '').lower()
    suffix = os.path.splitext(attachment.filename or '')[1].lower()
    allowed = {'.png', '.jpg', '.jpeg', '.gif', '.webp'}
    if not (content_type.startswith('image/') or suffix in allowed):
        raise ValueError(f'{label} must be an image file (PNG, JPG, GIF or WEBP).')
    if attachment.size > 10 * 1024 * 1024:
        raise ValueError(f'{label} must be 10 MB or smaller.')
    data = await attachment.read()
    if not data:
        raise ValueError(f'{label} could not be read. Please upload it again.')
    ext = suffix if suffix in allowed else '.png'
    filename = f'embed-{label.lower().replace(" ", "-")}-{secrets.token_hex(4)}{ext}'
    return (data, filename)


def _apply_embed_options(embed, *, title=None, description=None, color=None, url=None,
                         author=None, author_url=None, author_icon_url=None,
                         footer=None, footer_icon_url=None, fields=None,
                         timestamp=None, image_name=None, thumbnail_name=None,
                         replace_fields=False):
    if title is not None:
        if len(title) > 256:
            raise ValueError('Embed titles must be 256 characters or fewer.')
        embed.title = title or None
    if description is not None:
        if len(description) > 4096:
            raise ValueError('Descriptions must be 4,096 characters or fewer.')
        embed.description = description or None
    if color is not None:
        embed.color = _embed_color(color)
    if url is not None:
        clean_url = url.strip()
        if clean_url and not re.match(r'^https?://', clean_url, re.I):
            raise ValueError('Embed URL must start with https:// or http://.')
        embed.url = clean_url or None
    if author is not None or author_url is not None or author_icon_url is not None:
        current_author = embed.author
        author_name = author if author is not None else getattr(current_author, 'name', None)
        clean_author_url = author_url if author_url is not None else getattr(current_author, 'url', None)
        clean_author_icon = author_icon_url if author_icon_url is not None else getattr(current_author, 'icon_url', None)
        if author is not None and not author:
            embed.remove_author()
        elif author_name:
            if len(author_name) > 256:
                raise ValueError('Author names must be 256 characters or fewer.')
            for label, candidate in (('Author URL', clean_author_url), ('Author icon URL', clean_author_icon)):
                if candidate and not re.match(r'^https?://', candidate, re.I):
                    raise ValueError(f'{label} must start with https:// or http://.')
            embed.set_author(name=author_name, url=clean_author_url or None, icon_url=clean_author_icon or None)
        else:
            raise ValueError('Add an author name before setting an author URL or icon.')
    if footer is not None or footer_icon_url is not None:
        current_footer = embed.footer
        footer_text = footer if footer is not None else getattr(current_footer, 'text', None)
        clean_footer_icon = footer_icon_url if footer_icon_url is not None else getattr(current_footer, 'icon_url', None)
        if footer is not None and not footer:
            embed.remove_footer()
        elif footer_text:
            if len(footer_text) > 2048:
                raise ValueError('Footer text must be 2,048 characters or fewer.')
            if clean_footer_icon and not re.match(r'^https?://', clean_footer_icon, re.I):
                raise ValueError('Footer icon URL must start with https:// or http://.')
            embed.set_footer(text=footer_text, icon_url=clean_footer_icon or None)
        else:
            raise ValueError('Add footer text before setting a footer icon.')
    if replace_fields:
        embed.clear_fields()
        for field_name, field_value, inline in fields or []:
            embed.add_field(name=field_name, value=field_value, inline=inline)
    if timestamp is not None:
        if timestamp:
            embed.timestamp = datetime.now(timezone.utc)
        else:
            embed.timestamp = None
    if image_name:
        embed.set_image(url=f'attachment://{image_name}')
    if thumbnail_name:
        embed.set_thumbnail(url=f'attachment://{thumbnail_name}')
    if not embed.title and not embed.description and not embed.fields:
        raise ValueError('An embed needs a title, description or at least one field.')
    return embed


def _embed_files(image_data=None, thumbnail_data=None):
    files = []
    if image_data:
        files.append(discord.File(io.BytesIO(image_data[0]), filename=image_data[1]))
    if thumbnail_data:
        files.append(discord.File(io.BytesIO(thumbnail_data[0]), filename=thumbnail_data[1]))
    return files


class EmbedConfirmView(discord.ui.View):
    def __init__(self, owner_id, channel, embed, image_data=None, thumbnail_data=None, edit_message=None):
        super().__init__(timeout=180)
        self.owner_id = int(owner_id)
        self.channel = channel
        self.embed = embed
        self.image_data = image_data
        self.thumbnail_data = thumbnail_data
        self.edit_message = edit_message
        self.finished = False

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message('Only the person who created this preview can confirm it.', ephemeral=True)
            return False
        return True

    @discord.ui.button(label='Confirm', style=discord.ButtonStyle.success)
    async def confirm(self, interaction: discord.Interaction, button: discord.ui.Button):
        for child in self.children:
            child.disabled = True
        try:
            files = _embed_files(self.image_data, self.thumbnail_data)
            if self.edit_message is None:
                sent = await self.channel.send(embed=self.embed, files=files,
                    allowed_mentions=discord.AllowedMentions.none())
            else:
                existing = list(self.edit_message.embeds)
                changed = [self.embed] + existing[1:]
                if files:
                    await self.edit_message.edit(embeds=changed, attachments=[*self.edit_message.attachments, *files])
                else:
                    await self.edit_message.edit(embeds=changed)
                sent = self.edit_message
            self.finished = True
            await interaction.response.edit_message(
                content=f'Embed published: {sent.jump_url}', embed=None, attachments=[], view=None)
        except (discord.Forbidden, discord.NotFound, discord.HTTPException) as exc:
            await interaction.response.edit_message(
                content=f'Could not publish the embed: {exc}', view=None)

    @discord.ui.button(label='Cancel', style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button):
        self.finished = True
        for child in self.children:
            child.disabled = True
        await interaction.response.edit_message(content='Embed cancelled. Nothing was published.', embed=None, attachments=[], view=None)

    async def on_timeout(self):
        if self.finished:
            return
        for child in self.children:
            child.disabled = True


async def _prepare_embed_preview(interaction, channel, *, title=None, description=None, color=None,
                                 url=None, author=None, author_url=None, author_icon_url=None,
                                 footer=None, footer_icon_url=None, fields=None,
                                 timestamp=None, image=None, thumbnail=None, edit_message=None,
                                 replace_fields=False):
    try:
        image_data = await _read_embed_image(image, 'Image')
        thumbnail_data = await _read_embed_image(thumbnail, 'Thumbnail')
        image_name = image_data[1] if image_data else None
        thumbnail_name = thumbnail_data[1] if thumbnail_data else None
        embed = discord.Embed()
        if edit_message and edit_message.embeds:
            embed = discord.Embed.from_dict(edit_message.embeds[0].to_dict())
        parsed_fields = _parse_embed_fields(fields) if fields is not None else None
        _apply_embed_options(embed, title=title, description=description, color=color, url=url,
            author=author, author_url=author_url, author_icon_url=author_icon_url,
            footer=footer, footer_icon_url=footer_icon_url, fields=parsed_fields,
            timestamp=timestamp, image_name=image_name, thumbnail_name=thumbnail_name,
            replace_fields=replace_fields)
        if len(embed) > 6000:
            raise ValueError('The combined embed content must be 6,000 characters or fewer.')
        view = EmbedConfirmView(interaction.user.id, channel, embed, image_data, thumbnail_data, edit_message)
        await interaction.response.send_message(
            content='**Preview** — review the embed below, then confirm or cancel.',
            embed=embed, files=_embed_files(image_data, thumbnail_data), view=view, ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)
    except (discord.Forbidden, discord.HTTPException) as exc:
        if interaction.response.is_done():
            await interaction.followup.send(f'Could not prepare the preview: {exc}', ephemeral=True)
        else:
            await interaction.response.send_message(f'Could not prepare the preview: {exc}', ephemeral=True)


@tree.command(name='create-embed', description='Create an embed, preview it, then confirm before publishing')
@app_commands.describe(
    title='Embed title (up to 256 characters)', description='Main embed text (up to 4,096 characters)',
    channel='Where to publish; defaults to this channel', color='Six-digit hex color, e.g. #242424',
    url='Optional URL opened when the title is clicked', author='Optional author name',
    author_url='Optional URL for the author name', author_icon_url='Optional author icon URL',
    footer='Optional footer text', footer_icon_url='Optional footer icon URL',
    fields='One field per line: Name | Value | inline (true/false)',
    image='Optional large image attachment', thumbnail='Optional thumbnail image attachment',
    timestamp='Add the current UTC timestamp')
async def create_embed_command(
    interaction: discord.Interaction,
    title: str,
    description: str,
    channel: discord.TextChannel | None = None,
    color: str = '#242424',
    url: str | None = None,
    author: str | None = None,
    author_url: str | None = None,
    author_icon_url: str | None = None,
    footer: str | None = None,
    footer_icon_url: str | None = None,
    fields: str | None = None,
    image: discord.Attachment | None = None,
    thumbnail: discord.Attachment | None = None,
    timestamp: bool = False,
):
    if not await require_owner(interaction):
        return
    target = channel or interaction.channel
    if target is None or not hasattr(target, 'send'):
        await interaction.response.send_message('Choose a text channel where the bot can send messages.', ephemeral=True)
        return
    await _prepare_embed_preview(interaction, target, title=title, description=description, color=color,
        url=url, author=author, author_url=author_url, author_icon_url=author_icon_url,
        footer=footer, footer_icon_url=footer_icon_url, fields=fields,
        timestamp=timestamp, image=image, thumbnail=thumbnail, replace_fields=True)


@tree.command(name='update-embed', description='Update one of your bot embeds after preview and confirmation')
@app_commands.describe(
    channel='Channel containing the bot message', message_id='ID of the embed message to update',
    title='New title (leave empty to keep the current title)', description='New description (leave empty to keep current text)',
    color='New six-digit hex color, e.g. #242424', url='New title URL', author='New author name',
    author_url='New author URL', author_icon_url='New author icon URL',
    footer='New footer text', footer_icon_url='New footer icon URL', fields='Replace fields: Name | Value | inline (true/false)',
    image='Replace the large image', thumbnail='Replace the thumbnail', timestamp='Set the timestamp on the embed')
async def update_embed_command(
    interaction: discord.Interaction,
    channel: discord.TextChannel,
    message_id: str,
    title: str | None = None,
    description: str | None = None,
    color: str | None = None,
    url: str | None = None,
    author: str | None = None,
    author_url: str | None = None,
    author_icon_url: str | None = None,
    footer: str | None = None,
    footer_icon_url: str | None = None,
    fields: str | None = None,
    image: discord.Attachment | None = None,
    thumbnail: discord.Attachment | None = None,
    timestamp: bool | None = None,
):
    if not await require_owner(interaction):
        return
    if not message_id.isdigit():
        await interaction.response.send_message('Message ID must contain digits only.', ephemeral=True)
        return
    try:
        target_message = await channel.fetch_message(int(message_id))
    except (discord.NotFound, discord.Forbidden, discord.HTTPException) as exc:
        await interaction.response.send_message(f'Could not find that message: {exc}', ephemeral=True)
        return
    if bot.user is None or target_message.author.id != bot.user.id or not target_message.embeds:
        await interaction.response.send_message('You can only update an embed message previously sent by this bot.', ephemeral=True)
        return
    try:
        await _prepare_embed_preview(interaction, channel, title=title, description=description,
            color=color, url=url, author=author, author_url=author_url, author_icon_url=author_icon_url,
            footer=footer, footer_icon_url=footer_icon_url, fields=fields,
            timestamp=timestamp, image=image, thumbnail=thumbnail,
            edit_message=target_message, replace_fields=fields is not None)
    except ValueError as exc:
        await interaction.response.send_message(str(exc), ephemeral=True)


async def api_login(request):
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(db, 'app-login-ip', peer_ip, limit=30, window_seconds=900, block_seconds=900)
    if not allowed:
        hunter_domain._audit('account', 'App login IP rate limit reached',
                             detail=f'ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok':False,'message':f'Too many sign-in attempts. Try again in {retry} seconds.'}, status=429)
    try: data = await request.json()
    except Exception: return web.json_response({'ok':False,'message':'Invalid request.'}, status=400)
    username = str(data.get('username','')).strip()
    password = str(data.get('password',''))
    if not username or not password or len(username)>32 or len(password)>72:
        return web.json_response({'ok':False,'message':'Enter your username and app password.'}, status=400)
    account_key = username.casefold()
    allowed, retry = security_core.consume(db, 'app-login-account', account_key, limit=8, window_seconds=900, block_seconds=900)
    if not allowed:
        hunter_domain._audit('account', 'App login rate limit reached', detail=f'username={username[:32]} ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok':False,'message':f'Too many sign-in attempts for this account. Try again in {retry} seconds.'}, status=429)
    with db() as c:
        row = c.execute('SELECT * FROM users WHERE app_username=? COLLATE NOCASE AND signup_active=1', (username,)).fetchone()
    if not row or not verify_password(password, row['password_salt'], row['password_hash']):
        hunter_domain._audit('account', 'App login failed', subject_id=int(row['discord_id']) if row else 0,
                             detail=f'username={username[:32]} ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok':False,'message':f'{EMOJI_ERROR} Incorrect username or password.'}, status=401)
    security_core.clear(db, 'app-login-account', account_key)
    security_core.clear(db, 'app-login-ip', peer_ip)
    valid, reason = await check_member_role(int(row['discord_id']))
    if not valid:
        return web.json_response({'ok':False,'message':reason,'join_url':INVITE_URL}, status=403)
    now = int(time.time())
    premium = await has_premium(int(row['discord_id']))
    token, exp = make_session(int(row['discord_id']), premium, int(row['session_version']))
    with db() as c:
        c.execute('UPDATE users SET last_login_at=?, session_duration=? WHERE discord_id=?', (now, 12 * 3600 if premium else 6 * 3600, int(row['discord_id'])))
    grant = get_premium_grant(int(row['discord_id']))
    return web.json_response({'ok':True,'token':token,'expires_at':exp,'premium':premium,
                              'premium_until':grant[1] if grant else 0,
                              'feedback_retry_after':feedback_retry_after(int(row['discord_id']))})


async def api_session(request):
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(db, 'app-session-ip', peer_ip, limit=180, window_seconds=60, block_seconds=60)
    if not allowed:
        hunter_domain._audit('account', 'App session check rate limited', detail=f'ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok':False,'message':f'Too many session checks. Try again in {retry} seconds.'}, status=429)
    user_id = read_session(request)
    if not user_id: return web.json_response({'ok':False,'message':'Session expired. Please sign in again.'}, status=401)
    allowed, retry = security_core.consume(db, 'app-session-account', str(user_id), limit=120, window_seconds=60, block_seconds=60)
    if not allowed:
        hunter_domain._audit('account', 'App session account rate limited', subject_id=user_id,
                             detail=f'ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok':False,'message':f'Too many session checks. Try again in {retry} seconds.'}, status=429)
    valid, reason = await check_member_role(user_id)
    if not valid:
        # A Discord hiccup is not the member losing their role: answer 503 so the app keeps the session.
        return web.json_response({'ok':False,'message':reason}, status=503 if 'temporarily' in reason else 403)
    with db() as c:
        row = c.execute('SELECT signup_active FROM users WHERE discord_id=?', (user_id,)).fetchone()
    if not row or not int(row['signup_active']): return web.json_response({'ok':False,'message':'Account not found. Please sign up again.'}, status=404)
    premium = await has_premium(user_id)
    # Sign-in is needed once per 6 hours (12 hours for premium). A 12-hour token stops
    # counting as one the moment the member is no longer premium.
    payload = request.get('session_payload') or {}
    issued = int(payload.get('iat', 0))
    expires = min(int(payload.get('exp', 0)), issued + (12 * 3600 if premium else 6 * 3600))
    if expires <= int(time.time()):
        return web.json_response({'ok':False,'message':'Session expired. Please sign in again.'}, status=401)
    grant = get_premium_grant(user_id)
    return web.json_response({'ok':True,'premium':premium,'premium_until':grant[1] if grant else 0,
                              'expires_at':expires,'feedback_retry_after':feedback_retry_after(user_id)})


async def app_discord_profile(discord_id, fallback_username, fallback_avatar):
    """Return public Discord profile fields for an authenticated website account.

    The bot token remains server-side; only public profile URLs and names are returned.
    Profile lookup failures do not invalidate an otherwise valid app session.
    """
    username = str(fallback_username or "")
    display_name = username
    avatar_url = str(fallback_avatar or "")
    banner_url = ""
    try:
        # Fetch on each authenticated login/session refresh so avatar, global
        # display name and banner reflect the current Discord profile rather
        # than a potentially stale gateway-cache object.
        discord_user = await bot.fetch_user(int(discord_id))
        username = str(getattr(discord_user, "name", "") or username)
        display_name = str(getattr(discord_user, "global_name", None) or username)
        avatar = getattr(discord_user, "display_avatar", None)
        if avatar is not None:
            avatar_url = str(getattr(avatar, "url", "") or avatar_url)
        banner = getattr(discord_user, "banner", None)
        if banner is not None:
            banner_url = str(getattr(banner, "url", "") or "")
    except Exception as exc:
        print(f"Discord profile lookup failed for {int(discord_id)}: {type(exc).__name__}")
    return {
        "username": username,
        "display_name": display_name,
        "avatar_url": avatar_url,
        "banner_url": banner_url,
    }


async def api_domain_app_login(request):
    """Authenticate Hunter External with the existing Hunter Domain website account."""
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(
        db, 'domain-app-login-ip', peer_ip, limit=30, window_seconds=900, block_seconds=900
    )
    if not allowed:
        hunter_domain._audit('account', 'External website-account login IP rate limited',
                             detail=f'ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok': False, 'message': f'Too many sign-in attempts. Try again in {retry} seconds.'}, status=429)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'message': 'Invalid sign-in request.'}, status=400)

    username = str(data.get('username', '')).strip()
    password = str(data.get('password', ''))
    if not username or not password or len(username) > 32 or len(password) > 128:
        return web.json_response({'ok': False, 'message': 'Enter your Discord username and Hunter Domain password.'}, status=400)

    account_key = username.casefold()
    allowed, retry = security_core.consume(
        db, 'domain-app-login-account', account_key, limit=8, window_seconds=900, block_seconds=900
    )
    if not allowed:
        hunter_domain._audit('account', 'External website-account login account rate limited',
                             detail=f'username={username[:32]} ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok': False, 'message': f'Too many sign-in attempts for this account. Try again in {retry} seconds.'}, status=429)

    with db() as con:
        account = con.execute(
            'SELECT discord_id,discord_username,password_salt,password_hash,disabled,avatar_hash '
            'FROM domain_accounts WHERE discord_username=? COLLATE NOCASE LIMIT 1',
            (username,),
        ).fetchone()

    if (not account or int(account['disabled'] or 0)
            or not hunter_domain._verify_password(password, account['password_salt'], account['password_hash'])):
        hunter_domain._audit('account', 'External website-account login failed',
                             subject_id=int(account['discord_id']) if account else 0,
                             detail=f'username={username[:32]} ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok': False, 'message': 'Incorrect Discord username or Hunter Domain password.'}, status=401)

    discord_id = int(account['discord_id'])
    valid, reason = await check_member_role(discord_id)
    if not valid:
        status = 503 if 'temporarily' in str(reason).lower() else 403
        return web.json_response({'ok': False, 'message': reason or 'The required Subscriber role is missing.'}, status=status)

    premium = await has_premium(discord_id)
    now = int(time.time())
    expires_at = now + (12 * 3600 if premium else 6 * 3600)
    token = secrets.token_urlsafe(40)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    with db() as con:
        con.execute(
            'INSERT INTO domain_account_sessions(token_hash,discord_id,created_at,expires_at) VALUES(?,?,?,?)',
            (token_hash, discord_id, now, expires_at),
        )
        con.execute('UPDATE domain_accounts SET last_seen_at=? WHERE discord_id=?', (now, discord_id))

    security_core.clear(db, 'domain-app-login-account', account_key)
    security_core.clear(db, 'domain-app-login-ip', peer_ip)
    hunter_domain._audit('account', 'Hunter External signed in with website account',
                         actor_id=discord_id, subject_id=discord_id,
                         detail=f'premium={str(premium).lower()}')
    profile = await app_discord_profile(
        discord_id, account['discord_username'],
        hunter_domain._avatar_url(discord_id, account['avatar_hash'])
    )
    return web.json_response({
        'ok': True,
        'token': token,
        'expires_at': expires_at,
        'premium': premium,
        **profile,
    })


async def api_domain_app_session(request):
    """Validate a Hunter External bearer token against the website-account session store."""
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(
        db, 'domain-app-session-ip', peer_ip, limit=180, window_seconds=60, block_seconds=60
    )
    if not allowed:
        return web.json_response({'ok': False, 'message': f'Too many session checks. Try again in {retry} seconds.'}, status=429)

    authorization = request.headers.get('Authorization', '')
    token = authorization[7:].strip() if authorization.startswith('Bearer ') else ''
    if not token or len(token) > 256:
        return web.json_response({'ok': False, 'message': 'Session expired. Please sign in again.'}, status=401)
    token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
    now = int(time.time())
    with db() as con:
        row = con.execute(
            'SELECT s.discord_id,s.created_at,s.expires_at,a.disabled,a.discord_username,a.avatar_hash '
            'FROM domain_account_sessions s JOIN domain_accounts a ON a.discord_id=s.discord_id '
            'WHERE s.token_hash=?', (token_hash,),
        ).fetchone()
    if not row or int(row['disabled'] or 0):
        return web.json_response({'ok': False, 'message': 'Session expired. Please sign in again.'}, status=401)

    discord_id = int(row['discord_id'])
    allowed, retry = security_core.consume(
        db, 'domain-app-session-account', str(discord_id), limit=120, window_seconds=60, block_seconds=60
    )
    if not allowed:
        return web.json_response({'ok': False, 'message': f'Too many session checks. Try again in {retry} seconds.'}, status=429)

    valid, reason = await check_member_role(discord_id)
    if not valid:
        status = 503 if 'temporarily' in str(reason).lower() else 403
        return web.json_response({'ok': False, 'message': reason or 'The required Subscriber role is missing.'}, status=status)

    premium = await has_premium(discord_id)
    max_duration = 12 * 3600 if premium else 6 * 3600
    expires_at = min(int(row['expires_at']), int(row['created_at']) + max_duration)
    if expires_at <= now:
        with db() as con:
            con.execute('DELETE FROM domain_account_sessions WHERE token_hash=?', (token_hash,))
        return web.json_response({'ok': False, 'message': 'Session expired. Please sign in again.'}, status=401)

    with db() as con:
        con.execute('UPDATE domain_accounts SET last_seen_at=? WHERE discord_id=?', (now, discord_id))
    profile = await app_discord_profile(
        discord_id, row['discord_username'],
        hunter_domain._avatar_url(discord_id, row['avatar_hash'])
    )
    return web.json_response({
        'ok': True,
        'premium': premium,
        'expires_at': expires_at,
        **profile,
    })


async def api_domain_app_logout(request):
    authorization = request.headers.get('Authorization', '')
    token = authorization[7:].strip() if authorization.startswith('Bearer ') else ''
    if token and len(token) <= 256:
        token_hash = hashlib.sha256(token.encode('utf-8')).hexdigest()
        with db() as con:
            con.execute('DELETE FROM domain_account_sessions WHERE token_hash=?', (token_hash,))
    return web.json_response({'ok': True})


FEEDBACK_KINDS = {
    'bug': ('Bug Report', 0xE74C3C, 'bug_channel_id'),
    'feature': ('Feature Request', 0x3498DB, 'feature_channel_id'),
    'macro': ('Macro Request', 0x9B59B6, 'macro_channel_id'),
    'question': ('FAQ Question', 0xF1C40F, 'faq_channel_id'),
}
FEEDBACK_COOLDOWN = 12 * 3600  # one report / question / request per user every 12 hours
feedback_inflight = set()


def feedback_retry_after(user_id):
    """Seconds until this user may send another report, question or request (0 = allowed now)."""
    with db() as c:
        row = c.execute('SELECT last_at FROM feedback_cooldown WHERE discord_id=?', (user_id,)).fetchone()
    if not row:
        return 0
    return max(0, int(row['last_at']) + FEEDBACK_COOLDOWN - int(time.time()))


def format_wait(seconds):
    seconds = int(seconds)
    return f'{seconds // 3600}h {seconds % 3600 // 60:02d}m'


async def api_feedback(request):
    peer_ip = security_core.client_ip(request)
    allowed, retry = security_core.consume(db, 'app-feedback-ip', peer_ip, limit=20, window_seconds=900, block_seconds=900)
    if not allowed:
        hunter_domain._audit('account', 'App feedback IP rate limited', detail=f'ip={security_core.masked_ip(peer_ip)}')
        return web.json_response({'ok': False, 'retry_after': retry,
            'message': f'Too many feedback requests. Try again in {retry} seconds.'}, status=429)
    # Hunter External now signs in with a Hunter Domain website-account token
    # (opaque token stored in domain_account_sessions), not the legacy users JWT.
    # Accept both formats during migration so older app clients keep working.
    authorization = request.headers.get('Authorization', '')
    bearer = authorization[7:].strip() if authorization.startswith('Bearer ') else ''
    user_id = None
    feedback_user = None
    if bearer and len(bearer) <= 256:
        token_hash = hashlib.sha256(bearer.encode('utf-8')).hexdigest()
        now = int(time.time())
        with db() as con:
            feedback_user = con.execute(
                'SELECT s.discord_id,s.expires_at,a.disabled,a.discord_username '
                'FROM domain_account_sessions s JOIN domain_accounts a ON a.discord_id=s.discord_id '
                'WHERE s.token_hash=?', (token_hash,),
            ).fetchone()
        if feedback_user and not int(feedback_user['disabled'] or 0) and int(feedback_user['expires_at']) > now:
            user_id = int(feedback_user['discord_id'])
            valid, reason = await check_member_role(user_id)
            if not valid:
                status = 503 if 'temporarily' in str(reason).lower() else 403
                return web.json_response({'ok': False, 'message': reason or 'The required Subscriber role is missing.'}, status=status)
        else:
            feedback_user = None
    # Backward compatibility for clients authenticated by the legacy app-login route.
    if not user_id:
        user_id = read_session(request)
        if user_id:
            with db() as con:
                feedback_user = con.execute(
                    'SELECT discord_id,app_username AS discord_username FROM users WHERE discord_id=?',
                    (user_id,),
                ).fetchone()
    if not user_id:
        return web.json_response({'ok': False, 'message': 'Your session expired. Please sign in again.'}, status=401)
    try:
        data = await request.json()
    except Exception:
        return web.json_response({'ok': False, 'message': 'Invalid request.'}, status=400)
    if not isinstance(data, dict):
        return web.json_response({'ok': False, 'message': 'Invalid request.'}, status=400)
    kind = str(data.get('kind', '')).strip().lower()
    text = str(data.get('text', '')).strip()
    if kind not in FEEDBACK_KINDS:
        return web.json_response({'ok': False, 'message': 'Unknown feedback type.'}, status=400)
    if len(text) < 5:
        return web.json_response({'ok': False, 'message': 'Write a few words first.'}, status=400)
    text = discord.utils.escape_mentions(text[:1500])

    # One report / question / request of ANY kind per user every 12 hours.
    wait = feedback_retry_after(user_id)
    if wait > 0 or user_id in feedback_inflight:
        wait = wait or FEEDBACK_COOLDOWN
        return web.json_response({'ok': False, 'retry_after': wait,
            'message': f'You can send another report, question or request in {format_wait(wait)}.'}, status=429)

    title, color, column = FEEDBACK_KINDS[kind]
    with db() as c:
        cfg = c.execute('SELECT * FROM bot_config WHERE guild_id=?', (GUILD_ID,)).fetchone()
        user = feedback_user
    channel_id = int(cfg[column]) if cfg and cfg[column] else 0
    if not channel_id and kind in ('macro', 'question') and cfg:
        channel_id = int(cfg['feature_channel_id'] or 0)
    if not channel_id:
        return web.json_response({'ok': False, 'message': 'Feedback is not set up yet. Please ask staff.'}, status=503)

    feedback_inflight.add(user_id)
    try:
        channel = bot.get_channel(channel_id) or await bot.fetch_channel(channel_id)
        embed = discord.Embed(title=title, description=text, color=color, timestamp=datetime.now(timezone.utc))
        embed.add_field(name='From', value=f'<@{user_id}> (`{user_id}`)', inline=True)
        embed.add_field(name='Discord username', value=f"`{user['discord_username']}`" if user else 'Unknown', inline=True)
        embed.set_footer(text='HUNTER EXTERNAL | In-app feedback')
        owner_mentions = [discord.Object(id=OWNER_ID)] if OWNER_ID > 0 else []
        owner_ping = f"<@{OWNER_ID}>" if OWNER_ID > 0 else None
        allowed_mentions = discord.AllowedMentions(
            everyone=False, roles=False, users=owner_mentions, replied_user=False
        )
        await channel.send(
            content=owner_ping,
            embed=embed,
            allowed_mentions=allowed_mentions,
        )
    except Exception as exc:
        print(f'Feedback delivery failed: {exc}')
        return web.json_response({'ok': False, 'message': 'Could not deliver your message right now. Try again later.'}, status=502)
    finally:
        feedback_inflight.discard(user_id)
    # Only a delivered message starts the 12-hour wait.
    with db() as c:
        c.execute('INSERT INTO feedback_cooldown(discord_id,last_at) VALUES(?,?) ON CONFLICT(discord_id) DO UPDATE SET last_at=excluded.last_at',
                  (user_id, int(time.time())))
    return web.json_response({'ok': True, 'retry_after': FEEDBACK_COOLDOWN,
                              'message': f'{title} sent. You can send another in 12 hours.'})


@web.middleware
async def request_size_middleware(request, handler):
    # Only the authenticated admin release-upload endpoint may receive a
    # large multipart body. Every other API payload is small JSON/form data.
    is_release_upload_request = (
        request.path == "/domain/admin/download"
        and request.method == "POST"
        and request.content_type == "multipart/form-data"
    )
    # Large release uploads use authenticated 3 MiB chunks through Vercel.
    # Keep the legacy multipart allowance for older clients during rollout.
    is_chunk_upload_request = (
        request.path.startswith("/domain/admin/download-upload/")
        and request.method == "PUT"
    )
    proxy_secret = (os.getenv("VERCEL_PROXY_SECRET", "") or "").strip()
    proxy_header = request.headers.get("X-Hunter-Proxy-Secret", "")
    via_website_proxy = len(proxy_secret) >= 32 and hmac.compare_digest(proxy_header, proxy_secret)
    upload_session_required = is_release_upload_request or is_chunk_upload_request
    admin_authenticated = hunter_domain._admin_id(request) is not None if upload_session_required else False
    is_release_upload = is_release_upload_request and via_website_proxy and admin_authenticated
    is_chunk_upload = is_chunk_upload_request and via_website_proxy and admin_authenticated
    if upload_session_required and not via_website_proxy:
        return web.json_response({"error": "This upload must go through the secure website proxy."}, status=403)
    if upload_session_required and not admin_authenticated:
        return web.json_response({"error": "Admin session is missing or expired."}, status=401)
    max_size = 520 * 1024 * 1024 if is_release_upload else (3 * 1024 * 1024 if is_chunk_upload else 256 * 1024)
    if request.content_length is not None and request.content_length > max_size:
        return web.json_response({"error": "Request body is too large."}, status=413)
    if request.can_read_body and request.content_length is None and not is_release_upload:
        return web.json_response({"error": "A bounded Content-Length is required for this request."}, status=411)
    return await handler(request)


async def start_http():
    app = web.Application(
        client_max_size=520 * 1024 * 1024,
        middlewares=[request_size_middleware],
    )  # The one authenticated release-upload route streams up to 512 MiB.
    app.router.add_post('/api/login', api_login)
    app.router.add_get('/api/session', api_session)
    app.router.add_post('/domain/auth/app-login', api_domain_app_login)
    app.router.add_get('/domain/auth/app-session', api_domain_app_session)
    app.router.add_post('/domain/auth/app-logout', api_domain_app_logout)
    app.router.add_post('/api/feedback', api_feedback)
    hunter_domain.routes(app)
    app.router.add_get('/health', lambda req: web.json_response({'ok':True,'service':'hunter-auth'}))
    runner = web.AppRunner(app); await runner.setup()
    site = web.TCPSite(runner, '0.0.0.0', PORT); await site.start()
    return runner






async def notify_users_with_invalid_app_usernames():
    """On startup, DM accounts whose saved app username is not their Discord username."""
    with db() as c:
        rows = c.execute(
            'SELECT discord_id, app_username FROM users WHERE signup_active=1 AND username_fix_notified_at=0'
        ).fetchall()
    for row in rows:
        discord_id = int(row['discord_id'])
        try:
            user = bot.get_user(discord_id) or await bot.fetch_user(discord_id)
            saved = str(row['app_username']).strip()
            if saved.casefold() == user.name.casefold():
                continue
            embed = account_embed(
                f'{EMOJI_ERROR} HUNTER EXTERNAL Username Correction Required',
                'Your saved HUNTER EXTERNAL username does not match your current Discord username. This can happen if a server display name was used during registration. Please correct it using the button below.'
            )
            embed.add_field(name='Saved app username', value=f'`{saved}`', inline=False)
            embed.add_field(name='Required Discord username', value=f'`{user.name}`', inline=False)
            embed.add_field(name='How to fix it', value='Select **Change Username**, enter your current app password, and submit your exact Discord username. Your password is never sent in this message.', inline=False)
            await user.send(embed=embed, view=AccountToolsView())
            with db() as c:
                c.execute('UPDATE users SET username_fix_notified_at=? WHERE discord_id=?', (int(time.time()), discord_id))
        except (discord.Forbidden, discord.NotFound):
            print(f'Could not DM username correction notice to Discord user {discord_id}.')
        except Exception as exc:
            print(f'Username correction notice failed for {discord_id}: {exc}')


@bot.event
async def on_message(message):
    # Store only aggregate daily counts for non-bot messages in the support server.
    # Message text, attachments, and channel contents are never persisted.
    hunter_domain.track_server_message(message)


@bot.event
async def on_member_join(member):
    hunter_domain.track_member_join(member)


@bot.event
async def on_member_remove(member):
    hunter_domain.track_member_remove(member)


@bot.event
async def on_ready():
    try:
        tree.copy_global_to(guild=discord.Object(id=GUILD_ID))
        await tree.sync(guild=discord.Object(id=GUILD_ID))
    except Exception as e: print('Command sync warning:', e)
    if not expire_premium_roles.is_running():
        expire_premium_roles.start()
    if not hunter_domain.sample_online.is_running():
        hunter_domain.sample_online.start()
    await notify_users_with_invalid_app_usernames()
    print(f'Logged in as {bot.user} | API port {PORT}')


async def main():
    global http_runner

    init_db()
    hunter_domain.init(bot, db, GUILD_ID, tree, require_owner)
    bot.add_view(SignupView())
    bot.add_view(AccountToolsView())
    tree.add_command(dismiss_group)
    tree.add_command(add_group)

    http_runner = await start_http()
    try:
        # The async context manager guarantees the Discord client is closed
        # when the host stops/restarts the process or the connection exits.
        async with bot:
            await bot.start(TOKEN, reconnect=True)
    finally:
        if http_runner is not None:
            await http_runner.cleanup()
            http_runner = None


if __name__ == '__main__':
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        # A normal Ctrl+C / hosting shutdown should not print a full traceback.
        print('[SYSTEM] Shutdown signal received; cleanup completed.')
