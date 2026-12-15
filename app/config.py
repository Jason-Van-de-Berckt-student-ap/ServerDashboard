"""
Centrale configuratie via environment variables.
Verplichte secrets (secret key, OAuth) staan in app.py; dit zijn de optionele instellingen.
Zie .env.example voor uitleg per variabele.
"""
import os


def env_list(name, default=''):
    return [x.strip() for x in os.environ.get(name, default).split(',') if x.strip()]


def env_int(name, default):
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return int(default)


def env_bool(name, default):
    return os.environ.get(name, str(default)).strip().lower() in ('1', 'true', 'yes', 'ja', 'on')


# --- Paden -----------------------------------------------------------------
# Root van de host, read-only gemount in de container (zie docker-compose.yml)
HOST_ROOT = os.environ.get('HOST_ROOT', '/mnt/host').rstrip('/') or '/'
DATA_DIR = os.environ.get('DATA_DIR', '/data')
DB_FILE = os.path.join(DATA_DIR, 'dashboard.db')
SCAN_DIR = os.path.join(DATA_DIR, 'scans')
LEGACY_SCAN_FILE = os.path.join(DATA_DIR, 'last_scan.json')
TRIVY_CACHE_DIR = os.path.join(DATA_DIR, 'trivy-cache')

# --- Docker ----------------------------------------------------------------
PROTECTED_CONTAINERS = set(env_list('PROTECTED_CONTAINERS', 'proxy-nginx-proxy-manager-1'))
UPDATE_CACHE_SECONDS = env_int('UPDATE_CACHE_SECONDS', 600)

# --- Netwerk ---------------------------------------------------------------
NET_INTERFACES = set(env_list('NET_INTERFACES'))
VIRTUAL_IFACE_PREFIXES = ('lo', 'docker', 'br-', 'veth', 'virbr', 'vnet', 'tap')

# Map van Nginx Proxy Manager op de host (voor de netwerkkaart: proxy hosts, streams, redirects)
NPM_DATA_DIR = os.environ.get('NPM_DATA_DIR', '/home/jason/proxy/data').strip().rstrip('/')

# --- Cloudflare ------------------------------------------------------------
# Het dashboard zit achter Cloudflare -> NPM. Het echte bezoekers-IP staat dan in de header
# CF-Connecting-IP. Die wordt ALLEEN vertrouwd als het verzoek van een Cloudflare-adres komt
# (anders kan iemand die NPM rechtstreeks benadert de header vervalsen).
# Bron: https://www.cloudflare.com/ips/ (opgehaald 3 november 2026). Overschrijven kan met
# CLOUDFLARE_IPS (komma-gescheiden); TRUST_CLOUDFLARE=false zet dit uit.
TRUST_CLOUDFLARE = env_bool('TRUST_CLOUDFLARE', True)
CLOUDFLARE_IPS = env_list('CLOUDFLARE_IPS', ','.join([
    '173.245.48.0/20', '103.21.244.0/22', '103.22.200.0/22', '103.31.4.0/22', '141.101.64.0/18',
    '108.162.192.0/18', '190.93.240.0/20', '188.114.96.0/20', '197.234.240.0/22', '198.41.128.0/17',
    '162.158.0.0/15', '104.16.0.0/13', '104.24.0.0/14', '172.64.0.0/13', '131.0.72.0/22',
    '2400:cb00::/32', '2606:4700::/32', '2803:f800::/32', '2405:b500::/32', '2405:8100::/32',
    '2a06:98c0::/29', '2c0f:f248::/32',
]))

# --- Integraties -----------------------------------------------------------
# Systemd-services die via het dashboard beheerd mogen worden (allowlist)
SERVICES = env_list('SERVICES', 'ssh,smbd,rclone,tailscaled,netbird,mariadb,redis-server,cron')

# Back-ups: "Naam=/pad/op/host,Naam2=/ander/pad"
BACKUP_PATHS = []
for item in env_list('BACKUP_PATHS'):
    name, sep, path = item.partition('=')
    if sep and path.strip().startswith('/'):
        BACKUP_PATHS.append((name.strip(), path.strip()))
BACKUP_MAX_AGE_HOURS = env_int('BACKUP_MAX_AGE_HOURS', 26)

# Syncthing (back-up naar een ander apparaat). De API-sleutel wordt uit de Syncthing-config
# op de host gelezen, tenzij SYNCTHING_API_KEY is ingesteld. Leeg SYNCTHING_URL = uit.
SYNCTHING_URL = os.environ.get('SYNCTHING_URL', 'http://172.20.0.1:8384').strip().rstrip('/')
SYNCTHING_CONFIG = os.environ.get('SYNCTHING_CONFIG', '/home/jason/.config/syncthing/config.xml').strip()
SYNCTHING_API_KEY = os.environ.get('SYNCTHING_API_KEY', '').strip()
# Melding als een apparaat al zo lang niet meer volledig gesynchroniseerd is
SYNC_MAX_AGE_HOURS = env_int('SYNC_MAX_AGE_HOURS', 168)

# --- CVE-scan --------------------------------------------------------------
# Tijdstip voor de dagelijkse scan (HH:MM, lokale tijd) of "off"
SCAN_SCHEDULE = os.environ.get('SCAN_SCHEDULE', '03:30').strip().lower()
SCAN_KEEP = env_int('SCAN_KEEP', 30)

# --- Weekoverzicht ---------------------------------------------------------
# Dag en tijd ("mon 09:00", dagen: mon tue wed thu fri sat sun) of "off"
WEEKLY_SUMMARY = os.environ.get('WEEKLY_SUMMARY', 'mon 09:00').strip().lower()

# --- SSH --------------------------------------------------------------------
NOTIFY_ON_SSH_LOGIN = env_bool('NOTIFY_ON_SSH_LOGIN', True)
# Melding bij zoveel mislukte SSH-pogingen binnen 15 minuten
SSH_ALERT_FAILED = env_int('SSH_ALERT_FAILED', 20)

# --- Historie --------------------------------------------------------------
HISTORY_DAYS = env_int('HISTORY_DAYS', 8)

# --- Drempels & meldingen --------------------------------------------------
DISK_WARN_PERCENT = env_int('DISK_WARN_PERCENT', 85)     # oranje in de UI
ALERT_DISK_PERCENT = env_int('ALERT_DISK_PERCENT', 90)   # melding
ALERT_TEMP_C = env_int('ALERT_TEMP_C', 85)
NOTIFY_ON_LOGIN = env_bool('NOTIFY_ON_LOGIN', True)

NTFY_URL = os.environ.get('NTFY_URL', '').strip()           # bv. https://ntfy.sh/mijn-geheime-topic
NTFY_TOKEN = os.environ.get('NTFY_TOKEN', '').strip()
DISCORD_WEBHOOK_URL = os.environ.get('DISCORD_WEBHOOK_URL', '').strip()
# Optioneel: wie gepingd wordt bij hoge/urgente meldingen, bv. "<@123456789>" of "<@&rol-id>"
DISCORD_PING = os.environ.get('DISCORD_PING', '').strip()
TELEGRAM_BOT_TOKEN = os.environ.get('TELEGRAM_BOT_TOKEN', '').strip()
TELEGRAM_CHAT_ID = os.environ.get('TELEGRAM_CHAT_ID', '').strip()
# Claude-bot (zie bot/): ontvangt meldingen om te onderzoeken, bv. http://claude-bot:8080/alert
CLAUDE_BOT_URL = os.environ.get('CLAUDE_BOT_URL', '').strip()
CLAUDE_BOT_TOKEN = os.environ.get('CLAUDE_BOT_TOKEN', '').strip()

# Achtergrondtaken uitschakelen (alleen voor testen)
DISABLE_SCHEDULER = env_bool('DISABLE_SCHEDULER', False)
