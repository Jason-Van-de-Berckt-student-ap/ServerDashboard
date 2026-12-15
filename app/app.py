from flask import Flask, render_template, jsonify, request, redirect, session, url_for
from werkzeug.middleware.proxy_fix import ProxyFix
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse
from datetime import datetime, timedelta
from functools import wraps
import hashlib
import hmac
import ipaddress
import os
import platform
import re
import secrets
import subprocess
import threading
import time

import docker
import psutil
import requests
import speedtest

import config
import firewall
import hostinfo
import jobs
import netmap
import notify
import store

# ---------------------------------------------------------------------------
# Configuratie
# ---------------------------------------------------------------------------

def require_env(name):
    value = os.environ.get(name)
    if not value:
        raise RuntimeError(f"Environment variable {name} is verplicht maar niet ingesteld")
    return value


app = Flask(__name__)

# Geen default: de app start niet zonder echte secret key
app.secret_key = require_env('FLASK_SECRET_KEY')

OAUTH_CLIENT_ID = require_env('OAUTH_CLIENT_ID')
OAUTH_CLIENT_SECRET = require_env('OAUTH_CLIENT_SECRET')
OAUTH_REDIRECT_URI = os.environ.get('OAUTH_REDIRECT_URI')

# Alleen deze GitHub-gebruikers mogen inloggen (komma-gescheiden, hoofdletterongevoelig)
ALLOWED_USERS = {u.lower() for u in config.env_list('ALLOWED_USERS')}
if not ALLOWED_USERS:
    raise RuntimeError("ALLOWED_USERS mag niet leeg zijn")

# API-token voor de Claude-bot (bot/). Werkt alleen op deze endpoints; acties lopen door
# dezelfde checks (PROTECTED_CONTAINERS, SERVICES) en komen als gebruiker 'claude' in de audit-log.
API_TOKEN = os.environ.get('DASHBOARD_API_TOKEN', '').strip()
if API_TOKEN and len(API_TOKEN) < 32:
    raise RuntimeError("DASHBOARD_API_TOKEN moet minstens 32 tekens hebben")
API_TOKEN_USER = 'claude'
API_TOKEN_ENDPOINTS = {
    'metrics', 'host_status', 'get_containers', 'container_stats', 'container_logs',
    'container_update_status', 'check_updates', 'storage', 'services', 'backups', 'audit_log',
    'scan_status', 'image_scan_status', 'ssh_activity',
    'container_action', 'service_action',
}

# Je zit achter nginx-proxy-manager (HTTPS). Zet COOKIE_SECURE=false alleen voor lokaal testen.
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=os.environ.get('COOKIE_SECURE', 'true').lower() != 'false',
    PERMANENT_SESSION_LIFETIME=timedelta(hours=12),
)

# Vertrouw X-Forwarded-* headers van precies 1 proxy (nginx-proxy-manager).
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1)

OAUTH_AUTHORIZE_URL = 'https://github.com/login/oauth/authorize'
OAUTH_TOKEN_URL = 'https://github.com/login/oauth/access_token'
OAUTH_USER_API = 'https://api.github.com/user'

CSP = "; ".join([
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self'",
    "img-src 'self' data: https://avatars.githubusercontent.com",
    "connect-src 'self'",
    "frame-src 'none'",
    "frame-ancestors 'none'",
    "object-src 'none'",
    "base-uri 'none'",
    "form-action 'self'",
])

# ---------------------------------------------------------------------------
# Opstart
# ---------------------------------------------------------------------------

store.init()
jobs.migrate_legacy_scan()
jobs.start_scheduler()

net_lock = threading.Lock()
last_net_io = hostinfo.read_host_net_counters()
last_net_time = time.time()

update_lock = threading.Lock()
update_cache = {"time": 0.0, "result": None}

speedtest_lock = threading.Lock()

apt_cache = hostinfo.Cache(ttl=1800)
ports_cache = hostinfo.Cache(ttl=60)
stats_cache = hostinfo.Cache(ttl=10)
network_cache = hostinfo.Cache(ttl=30)

# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def token_user():
    auth = request.headers.get('Authorization', '')
    # Alleen rechtstreeks over het Docker-netwerk; via NPM/Cloudflare (X-Forwarded-For) nooit
    if API_TOKEN and request.endpoint in API_TOKEN_ENDPOINTS and 'X-Forwarded-For' not in request.headers and \
            hmac.compare_digest(auth.encode(), f'Bearer {API_TOKEN}'.encode()):
        return API_TOKEN_USER
    return None


def current_user():
    return session.get('user_id') or token_user()


CLOUDFLARE_NETS = [ipaddress.ip_network(n, strict=False) for n in config.CLOUDFLARE_IPS]


def _in_cloudflare(addr):
    try:
        ip = ipaddress.ip_address(addr)
    except ValueError:
        return False
    return any(ip in net for net in CLOUDFLARE_NETS)


def client_ip():
    """
    Echt bezoekers-IP. remote_addr is (via ProxyFix) het adres dat NPM zag; achter Cloudflare
    is dat een Cloudflare-server. Alleen dan vertrouwen we CF-Connecting-IP.
    """
    peer = request.remote_addr or ''
    if config.TRUST_CLOUDFLARE and _in_cloudflare(peer):
        real = request.headers.get('CF-Connecting-IP', '').strip()
        try:
            return str(ipaddress.ip_address(real))
        except ValueError:
            pass
    return peer


def audit(action, target='', result='ok', detail=''):
    store.audit(current_user(), client_ip(), action, target, result, detail)


def is_authenticated():
    return current_user() is not None


def api_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_authenticated():
            return jsonify({"status": "error", "message": "Niet ingelogd"}), 401
        return fn(*args, **kwargs)
    return wrapper


def page_login_required(fn):
    @wraps(fn)
    def wrapper(*args, **kwargs):
        if not is_authenticated():
            return redirect(url_for('home'))
        return fn(*args, **kwargs)
    return wrapper


def error(message, code=400):
    return jsonify({"status": "error", "message": message}), code


# Eenvoudige rate limiter (in-memory; we draaien met 1 gunicorn-worker)
_rate = {}
_rate_lock = threading.Lock()


def rate_limited(key, limit, window):
    now = time.time()
    with _rate_lock:
        hits = [t for t in _rate.get(key, []) if now - t < window]
        limited = len(hits) >= limit
        if not limited:
            hits.append(now)
        _rate[key] = hits
        if len(_rate) > 10000:  # geheugen begrenzen
            _rate.clear()
    return limited


@app.before_request
def csrf_origin_check():
    """
    CSRF-bescherming voor alle state-changing requests:
    de Origin (of Referer) moet overeenkomen met de host waarop het dashboard draait.
    """
    if request.method in ('POST', 'PUT', 'PATCH', 'DELETE') and not token_user():  # CSRF raakt alleen cookies
        source = request.headers.get('Origin') or request.headers.get('Referer')
        if not source:
            return error("Origin ontbreekt", 403)
        if urlparse(source).netloc != request.host:
            return error("Ongeldige Origin", 403)


@app.after_request
def security_headers(resp):
    resp.headers.setdefault('Content-Security-Policy', CSP)
    resp.headers.setdefault('X-Content-Type-Options', 'nosniff')
    resp.headers.setdefault('X-Frame-Options', 'DENY')
    resp.headers.setdefault('Referrer-Policy', 'same-origin')
    if request.path.startswith('/api/'):
        resp.headers.setdefault('Cache-Control', 'no-store')
    return resp


@app.context_processor
def template_globals():
    return {
        "user": current_user(),
        "avatar": session.get('avatar_url'),
        "asset": asset_url,
    }


# Cache-busting: ?v=<hash van de inhoud>. Browsers en Cloudflare cachen statische bestanden
# urenlang; met een andere URL per versie wordt een nieuwe JS/CSS altijd direct opgehaald.
_asset_versions = {}


def asset_url(filename):
    version = _asset_versions.get(filename)
    if version is None:
        try:
            with open(os.path.join(app.static_folder, filename), 'rb') as f:
                version = hashlib.sha256(f.read()).hexdigest()[:10]
        except OSError:
            version = str(int(time.time()))
        _asset_versions[filename] = version
    return url_for('static', filename=filename, v=version)


# ---------------------------------------------------------------------------
# Authenticatie (GitHub OAuth)
# ---------------------------------------------------------------------------

@app.route('/login')
def login():
    if rate_limited(f"login:{client_ip()}", limit=10, window=300):
        return "Te veel inlogpogingen, probeer het over enkele minuten opnieuw.", 429
    state = secrets.token_urlsafe(32)
    session['oauth_state'] = state
    params = requests.compat.urlencode({
        'client_id': OAUTH_CLIENT_ID,
        'scope': 'read:user',
        'state': state,
        **({'redirect_uri': OAUTH_REDIRECT_URI} if OAUTH_REDIRECT_URI else {}),
    })
    return redirect(f"{OAUTH_AUTHORIZE_URL}?{params}")


@app.route('/callback')
def callback():
    if rate_limited(f"callback:{client_ip()}", limit=10, window=300):
        return "Te veel inlogpogingen, probeer het over enkele minuten opnieuw.", 429

    expected_state = session.pop('oauth_state', None)
    received_state = request.args.get('state', '')
    if not expected_state or not hmac.compare_digest(expected_state, received_state):
        return "Ongeldige state parameter", 400

    code = request.args.get('code')
    if not code:
        return "Geen code ontvangen van provider", 400

    try:
        token_resp = requests.post(
            OAUTH_TOKEN_URL,
            data={
                'client_id': OAUTH_CLIENT_ID,
                'client_secret': OAUTH_CLIENT_SECRET,
                'code': code,
                **({'redirect_uri': OAUTH_REDIRECT_URI} if OAUTH_REDIRECT_URI else {}),
            },
            headers={'Accept': 'application/json'},
            timeout=10,
        )
        token_resp.raise_for_status()
        token_data = token_resp.json()

        access_token = token_data.get('access_token')
        if not access_token:
            err = token_data.get('error_description') or token_data.get('error')
            return f"Authenticatie mislukt{': ' + err if err else ''}", 400

        user_resp = requests.get(
            OAUTH_USER_API,
            headers={'Authorization': f'Bearer {access_token}', 'Accept': 'application/json'},
            timeout=10,
        )
        user_resp.raise_for_status()
        user_data = user_resp.json()
    except (requests.RequestException, ValueError):
        return "Kon niet communiceren met GitHub", 502

    login_name = (user_data.get('login') or '').lower()
    if login_name not in ALLOWED_USERS:
        store.audit(login_name, client_ip(), 'login', '', 'geweigerd', 'niet in ALLOWED_USERS')
        notify.send("Geweigerde login op dashboard", f"GitHub-gebruiker '{login_name}' vanaf {client_ip()}",
                    'high', ['no_entry'])
        session.clear()
        return "Geen toegang", 403

    session.clear()  # voorkomt session fixation
    session.permanent = True
    session['user_id'] = user_data.get('login')
    session['avatar_url'] = user_data.get('avatar_url')

    audit('login')
    if config.NOTIFY_ON_LOGIN:
        notify.send("Login op dashboard", f"{session['user_id']} vanaf {client_ip()}", 'low', ['key'])
    return redirect(url_for('home'))


@app.route('/logout')
def logout():
    if is_authenticated():
        audit('logout')
    session.clear()
    return redirect(url_for('home'))


# ---------------------------------------------------------------------------
# Pagina's
# ---------------------------------------------------------------------------

@app.route('/')
def home():
    if not is_authenticated():
        return render_template('login.html')
    return render_template('index.html', page='dashboard')


@app.route('/system')
@page_login_required
def system_page():
    return render_template('system.html', page='system')


@app.route('/security')
@page_login_required
def security():
    return render_template('security.html', page='security')


@app.route('/network')
@page_login_required
def network_page():
    return render_template('network.html', page='network')


@app.route('/firewall')
@page_login_required
def firewall_page():
    return render_template('firewall.html', page='firewall')


# ---------------------------------------------------------------------------
# API: metrics & historie
# ---------------------------------------------------------------------------

@app.route('/api/metrics')
@api_login_required
def metrics():
    global last_net_io, last_net_time

    cpu_percent = psutil.cpu_percent(interval=None)
    mem = psutil.virtual_memory()
    disk = psutil.disk_usage(hostinfo.host_path('/'))
    uptime = datetime.now() - datetime.fromtimestamp(psutil.boot_time())

    # Lock: meerdere tabs/requests tegelijk mogen de delta niet door elkaar halen
    with net_lock:
        current_net_io = hostinfo.read_host_net_counters()
        current_time = time.time()
        time_delta = max(current_time - last_net_time, 0.001)
        # max(0, ...): counters kunnen resetten (interface herstart)
        bytes_recv_sec = max(0, current_net_io[0] - last_net_io[0]) / time_delta
        bytes_sent_sec = max(0, current_net_io[1] - last_net_io[1]) / time_delta
        last_net_io = current_net_io
        last_net_time = current_time

    return jsonify({
        "os": {
            "name": f"{platform.system()} {platform.release()}",
            "uptime": str(uptime).split('.')[0],
            "arch": platform.machine(),
        },
        "cpu": {
            "usage": cpu_percent,
            "cores": psutil.cpu_count(logical=False),
            "threads": psutil.cpu_count(logical=True),
            "temp": hostinfo.read_cpu_temp(),
            "load": [round(x, 2) for x in os.getloadavg()],
        },
        "memory": {"total": mem.total, "used": mem.used, "percent": mem.percent},
        "disk": {"total": disk.total, "used": disk.used, "percent": disk.percent},
        "network": {"up_speed": bytes_sent_sec, "down_speed": bytes_recv_sec},
    })


@app.route('/api/history')
@api_login_required
def history():
    range_key = request.args.get('range', '24h')
    if range_key not in store.RANGES:
        return error("Ongeldige periode")
    return jsonify({"status": "success", **store.history(range_key)})


@app.route('/api/host/status')
@api_login_required
def host_status():
    """Kleine status voor de banners bovenaan elke pagina."""
    return jsonify({
        "status": "success",
        "hostname": hostinfo.hostname(),
        "reboot_required": hostinfo.reboot_required(),
        "scheduled": hostinfo.scheduled_shutdown(),
        "alerts": jobs.active_alerts(),
        "notify_channels": notify.channels(),
        "weekly_summary": config.WEEKLY_SUMMARY,
    })


# ---------------------------------------------------------------------------
# API: speedtest
# ---------------------------------------------------------------------------

@app.route('/api/speedtest')
@api_login_required
def run_speedtest():
    if not speedtest_lock.acquire(blocking=False):
        return error("Er loopt al een speedtest", 429)
    try:
        st = speedtest.Speedtest()
        st.get_best_server()
        download_speed = st.download() / 1_000_000  # Mbps
        upload_speed = st.upload() / 1_000_000      # Mbps
        return jsonify({
            "status": "success",
            "download": round(download_speed, 2),
            "upload": round(upload_speed, 2),
            "ping": round(st.results.ping, 2),
            "server": st.results.server,
        })
    except Exception as e:
        return error(str(e), 500)
    finally:
        speedtest_lock.release()


# ---------------------------------------------------------------------------
# API: update-check (licht, via registry-digest i.p.v. volledige pull)
# ---------------------------------------------------------------------------

def short_digest(digest):
    """'sha256:abcd...' -> 'abcd...' (12 tekens)"""
    return (digest or '').split(':')[-1][:12]


def run_update_check():
    client = hostinfo.get_docker()
    updates, skipped, errors = [], [], []
    checked = 0

    for container in client.containers.list():
        try:
            image = container.image
            image_name = container.attrs.get('Config', {}).get('Image') or (image.tags[0] if image.tags else None)

            if not image_name:
                skipped.append({"container": container.name, "image": "unknown", "reason": "geen image-naam"})
                continue
            if (container.labels or {}).get('dashboard.update-check') == 'false':
                skipped.append({"container": container.name, "image": image_name, "reason": "uitgeschakeld via label"})
                continue
            if '@sha256:' in image_name:
                skipped.append({"container": container.name, "image": image_name, "reason": "vastgepind op digest"})
                continue
            repo_digests = image.attrs.get('RepoDigests') or []
            if not repo_digests:
                skipped.append({"container": container.name, "image": image_name, "reason": "lokaal gebouwd"})
                continue

            checked += 1
            remote_digest = client.images.get_registry_data(image_name).id
            local_digests = [d.split('@', 1)[1] for d in repo_digests if '@' in d]

            if remote_digest not in local_digests:
                updates.append({
                    "container": container.name,
                    "id": container.short_id,
                    "image": image_name,
                    "current_id": short_digest(local_digests[0]) if local_digests else short_digest(image.id),
                    "latest_id": short_digest(remote_digest),
                    "can_update": bool(jobs.compose_info(container)) and not is_protected(container),
                    "status": "update_available",
                })
        except Exception as e:
            print(f"Error checking {container.name}: {e}")
            errors.append({"container": container.name, "message": str(e)[:200]})

    return {"updates": updates, "skipped": skipped, "errors": errors, "checked_count": checked}


jobs.update_checker = run_update_check  # voor het weekoverzicht


@app.route('/api/updates')
@api_login_required
def check_updates():
    force = request.args.get('refresh') == '1'
    with update_lock:
        age = time.time() - update_cache["time"]
        if not force and update_cache["result"] is not None and age < config.UPDATE_CACHE_SECONDS:
            return jsonify({**update_cache["result"], "cached": True, "cache_age": f"{age:.0f}s"})
        start = time.time()
        try:
            result = run_update_check()
        except Exception as e:
            return error(str(e), 500)
        result["status"] = "success"
        result["duration"] = f"{time.time() - start:.2f}s"
        update_cache["time"] = time.time()
        update_cache["result"] = result
    return jsonify({**result, "cached": False})


# ---------------------------------------------------------------------------
# API: processen
# ---------------------------------------------------------------------------

@app.route('/api/processes')
@api_login_required
def get_processes():
    sort = request.args.get('sort', 'mem')
    procs = []
    for proc in psutil.process_iter(['pid', 'name', 'username', 'memory_percent']):
        try:
            proc.cpu_percent(None)  # eerste meting is altijd 0: "primen"
            procs.append(proc)
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    time.sleep(0.5)  # meetinterval voor CPU%

    data = []
    for proc in procs:
        try:
            data.append({**proc.info, "cpu_percent": round(proc.cpu_percent(None), 1)})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            pass

    key = 'cpu_percent' if sort == 'cpu' else 'memory_percent'
    top = sorted(data, key=lambda p: p[key] or 0, reverse=True)[:8]
    return jsonify({"status": "success", "sort": sort, "data": top})


# ---------------------------------------------------------------------------
# API: containers
# ---------------------------------------------------------------------------

def is_self(container):
    """Is dit de container waar het dashboard zelf in draait? (HOSTNAME = container-id)"""
    own_id = os.environ.get('HOSTNAME', '')
    return bool(own_id) and container.id.startswith(own_id)


def is_protected(container):
    return is_self(container) or container.name in config.PROTECTED_CONTAINERS


@app.route('/api/containers')
@api_login_required
def get_containers():
    try:
        data = []
        vulns = jobs.container_vuln_counts()
        for c in hostinfo.get_docker().containers.list(all=True):
            data.append({
                "id": c.short_id,
                "name": c.name,
                "status": c.status,
                "image": c.image.tags[0] if c.image.tags else "unknown",
                "protected": is_protected(c),
                "compose": bool(jobs.compose_info(c)),
                "vulns": vulns.get(c.name),
            })
        return jsonify({"status": "success", "data": data})
    except Exception as e:
        return error(str(e), 500)


def _container_stats(c):
    try:
        s = c.stats(stream=False)
        cpu = s.get('cpu_stats', {})
        pre = s.get('precpu_stats', {})
        cpu_delta = cpu.get('cpu_usage', {}).get('total_usage', 0) - pre.get('cpu_usage', {}).get('total_usage', 0)
        sys_delta = cpu.get('system_cpu_usage', 0) - pre.get('system_cpu_usage', 0)
        online = cpu.get('online_cpus') or len(cpu.get('cpu_usage', {}).get('percpu_usage') or []) or 1
        cpu_pct = (cpu_delta / sys_delta) * online * 100 if sys_delta > 0 and cpu_delta > 0 else 0.0

        mem = s.get('memory_stats', {})
        usage = mem.get('usage', 0)
        stats = mem.get('stats', {})
        usage -= stats.get('inactive_file', stats.get('cache', 0))  # zoals `docker stats`
        limit = mem.get('limit') or 0
        return c.short_id, {
            "cpu": round(cpu_pct, 1),
            "mem": max(usage, 0),
            "mem_limit": limit,
            "mem_percent": round(100 * usage / limit, 1) if limit else None,
        }
    except Exception:
        return c.short_id, None


def all_container_stats():
    running = hostinfo.get_docker().containers.list()
    with ThreadPoolExecutor(max_workers=8) as pool:
        return dict(pool.map(_container_stats, running))


@app.route('/api/containers/stats')
@api_login_required
def container_stats():
    try:
        data, age = stats_cache.get(all_container_stats)
        return jsonify({"status": "success", "data": data, "age": round(age, 1)})
    except Exception as e:
        return error(str(e), 500)


ANSI_RE = re.compile(r'\x1b\[[0-9;?]*[ -/]*[@-~]')


@app.route('/api/container/<container_id>/logs')
@api_login_required
def container_logs(container_id):
    try:
        tail = min(max(int(request.args.get('tail', 200)), 10), 2000)
    except ValueError:
        tail = 200
    try:
        c = hostinfo.get_docker().containers.get(container_id)
        raw = c.logs(tail=tail, timestamps=True).decode('utf-8', errors='replace')
        return jsonify({"status": "success", "name": c.name, "logs": ANSI_RE.sub('', raw)})
    except docker.errors.NotFound:
        return error("Container niet gevonden", 404)
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/container/<action>/<container_id>', methods=['POST'])
@api_login_required
def container_action(action, container_id):
    if action not in ('start', 'stop', 'restart', 'update'):
        return error("Ongeldige actie")
    try:
        container = hostinfo.get_docker().containers.get(container_id)
        if is_protected(container):
            audit(f'container-{action}', container.name, 'geweigerd', 'beschermde container')
            return error(f"Container {container.name} is beschermd en kan niet via het dashboard beheerd worden", 403)

        if action == 'update':
            def on_done(ok, msg, name=container.name, user=current_user(), ip=client_ip()):
                store.audit(user, ip, 'container-update', name, 'ok' if ok else 'fout', msg)
                with update_lock:
                    update_cache["result"] = None  # update-check opnieuw laten lopen
                notify.send(f"Container {name} geüpdatet" if ok else f"Update van {name} mislukt",
                            msg or 'pull + up -d uitgevoerd', 'default' if ok else 'high', ['whale'])
            try:
                started = jobs.start_update(container, on_done)
            except ValueError as e:
                return error(str(e))
            if not started:
                return error("Er loopt al een update", 409)
            audit('container-update', container.name, 'gestart')
            return jsonify({"status": "success", "message": f"Update van {container.name} gestart"}), 202

        jobs.mark_intentional(container.name)
        getattr(container, action)()
        audit(f'container-{action}', container.name)
        return jsonify({"status": "success", "message": f"Container {container.name}: {action} uitgevoerd"})
    except docker.errors.NotFound:
        return error("Container niet gevonden", 404)
    except Exception as e:
        audit(f'container-{action}', container_id, 'fout', str(e))
        return error(str(e), 500)


@app.route('/api/container-update/status')
@api_login_required
def container_update_status():
    return jsonify({"status": "success", **jobs.update_state})


# ---------------------------------------------------------------------------
# API: server acties (met bevestiging + 1 minuut vertraging, annuleerbaar)
# ---------------------------------------------------------------------------

@app.route('/api/action/<action>', methods=['POST'])
@api_login_required
def server_action(action):
    if action == 'cancel':
        out = hostinfo.host_run(['shutdown', '-c'])
        audit('shutdown-annuleren', '', 'ok' if out.returncode == 0 else 'fout', out.stderr.strip())
        if out.returncode != 0:
            return error(f"Annuleren mislukt: {out.stderr.strip()}", 500)
        return jsonify({"status": "success", "message": "Geplande herstart/afsluiting geannuleerd"})

    if action not in ('reboot', 'shutdown'):
        return error("Ongeldige actie")

    expected = hostinfo.hostname()
    given = ((request.get_json(silent=True) or {}).get('confirm') or '').strip()
    if not hmac.compare_digest(given.lower(), expected.lower()):
        audit(action, expected, 'geweigerd', 'verkeerde bevestiging')
        return error(f"Typ de hostnaam '{expected}' om te bevestigen", 400)

    flag = '-r' if action == 'reboot' else '-h'
    word = 'herstart' if action == 'reboot' else 'afgesloten'
    try:
        out = hostinfo.host_run(['shutdown', flag, '+1', f"Server wordt {word} via het dashboard door {current_user()}"])
    except subprocess.SubprocessError as e:
        return error(str(e), 500)
    if out.returncode != 0:
        audit(action, expected, 'fout', out.stderr.strip())
        return error(f"Mislukt: {out.stderr.strip()}", 500)

    audit(action, expected, 'gepland', 'over 1 minuut')
    notify.send(f"Server wordt {word}", f"Gepland door {current_user()} vanaf {client_ip()} (over 1 minuut).",
                'high', ['warning'])
    return jsonify({"status": "success", "message": f"Server wordt over 1 minuut {word}. Je kunt dit nog annuleren."})


# ---------------------------------------------------------------------------
# API: systeem (opslag, apt, poorten, services, back-ups)
# ---------------------------------------------------------------------------

@app.route('/api/storage')
@api_login_required
def storage():
    try:
        mounts = hostinfo.mounts()
    except OSError:
        mounts = []
    smart_data, age = jobs.smart_cache.get(hostinfo.smart, force=request.args.get('refresh') == '1')
    return jsonify({"status": "success", "mounts": mounts, "smart": smart_data,
                    "smart_age": round(age), "warn_percent": config.DISK_WARN_PERCENT,
                    "alert_percent": config.ALERT_DISK_PERCENT})


@app.route('/api/apt')
@api_login_required
def apt():
    try:
        data, age = apt_cache.get(hostinfo.apt_updates, force=request.args.get('refresh') == '1')
    except (subprocess.SubprocessError, OSError) as e:
        return error(str(e), 500)
    return jsonify({**data, "age": round(age), "reboot_required": hostinfo.reboot_required()})


@app.route('/api/ports')
@api_login_required
def ports():
    try:
        data, age = ports_cache.get(hostinfo.listening_ports, force=request.args.get('refresh') == '1')
        return jsonify({"status": "success", "data": data, "age": round(age)})
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/network')
@api_login_required
def network():
    try:
        data, age = network_cache.get(netmap.build, force=request.args.get('refresh') == '1')
        return jsonify({**data, "age": round(age)})
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/network/traffic')
@api_login_required
def network_traffic():
    return jsonify({"status": "success", "time": time.time(), "data": netmap.read_counters()})


# ---------------------------------------------------------------------------
# API: firewall (ufw)
# ---------------------------------------------------------------------------

firewall_lock = threading.Lock()


def _firewall_call(name, target, fn):
    """Voert een firewallwijziging uit (één tegelijk) en logt die in de audit-log."""
    if rate_limited(f'firewall:{current_user()}', 30, 60):
        return error("Te veel firewallwijzigingen, wacht even", 429)
    with firewall_lock:
        try:
            result = fn()
        except PermissionError as e:
            audit(name, target, 'geweigerd', str(e))
            return error(str(e), 403)
        except ValueError as e:
            return error(str(e))
        except firewall.FirewallError as e:
            audit(name, target, 'fout', str(e))
            return error(str(e), 500)
        except Exception as e:
            audit(name, target, 'fout', str(e))
            return error(str(e), 500)
    audit(name, target)
    return result


@app.route('/api/firewall')
@api_login_required
def firewall_overview():
    try:
        return jsonify(firewall.overview())
    except firewall.FirewallError as e:
        return error(f"ufw kon niet uitgelezen worden: {e}", 500)
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/firewall/rule', methods=['POST'])
@api_login_required
def firewall_add():
    data = request.get_json(silent=True) or {}
    target = f"{data.get('action')} {data.get('port')}/{data.get('proto')} van {data.get('source')}"

    def run():
        added = firewall.add_rule(data)
        return jsonify({"status": "success", "message": f"{len(added)} regel(s) toegevoegd", "added": added})
    return _firewall_call('firewall-regel-toevoegen', target, run)


@app.route('/api/firewall/delete', methods=['POST'])
@api_login_required
def firewall_delete():
    spec = str((request.get_json(silent=True) or {}).get('spec', ''))

    def run():
        firewall.delete_rule(spec)
        return jsonify({"status": "success", "message": "Regel verwijderd"})
    return _firewall_call('firewall-regel-verwijderen', spec, run)


@app.route('/api/firewall/<action>', methods=['POST'])
@api_login_required
def firewall_toggle(action):
    if action not in ('enable', 'disable'):
        return error("Ongeldige actie", 404)

    def run():
        if action == 'enable':
            added = firewall.enable()
            msg = "Firewall ingeschakeld" + (" (SSH-regel automatisch toegevoegd)" if added else "")
        else:
            firewall.disable()
            msg = "Firewall uitgeschakeld"
        return jsonify({"status": "success", "message": msg})
    return _firewall_call(f'firewall-{action}', 'ufw', run)


@app.route('/api/services')
@api_login_required
def services():
    try:
        return jsonify({"status": "success", "data": hostinfo.services()})
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/service/<name>/<action>', methods=['POST'])
@api_login_required
def service_action(name, action):
    try:
        hostinfo.service_action(name, action)
    except PermissionError as e:
        audit(f'service-{action}', name, 'geweigerd', str(e))
        return error(str(e), 403)
    except ValueError as e:
        return error(str(e))
    except Exception as e:
        audit(f'service-{action}', name, 'fout', str(e))
        return error(str(e), 500)
    audit(f'service-{action}', name)
    return jsonify({"status": "success", "message": f"{name}: {action} uitgevoerd"})


@app.route('/api/backups')
@api_login_required
def backups():
    return jsonify({"status": "success", "configured": bool(config.BACKUP_PATHS),
                    "max_age_hours": config.BACKUP_MAX_AGE_HOURS, "data": hostinfo.backups(),
                    "syncthing": jobs.sync_overview()})


# ---------------------------------------------------------------------------
# API: audit-log & meldingen
# ---------------------------------------------------------------------------

@app.route('/api/audit')
@api_login_required
def audit_log():
    return jsonify({"status": "success", "data": store.audit_list(200)})


@app.route('/api/notify/test', methods=['POST'])
@api_login_required
def notify_test():
    if not notify.channels():
        return error("Geen meldingskanaal ingesteld (NTFY_URL, DISCORD_WEBHOOK_URL of TELEGRAM_*)")
    results = notify.send_sync("Testmelding", f"Verstuurd door {current_user()} vanaf het dashboard.", 'default', ['bell'])
    failed = {k: v for k, v in results.items() if v}
    audit('melding-test', ','.join(results), 'fout' if failed else 'ok', str(failed) if failed else '')
    if failed:
        return error(f"Mislukt voor: {', '.join(f'{k} ({v})' for k, v in failed.items())}", 502)
    return jsonify({"status": "success", "message": f"Testmelding verstuurd via {', '.join(results)}"})


# ---------------------------------------------------------------------------
# API: CVE scan (trivy)
# ---------------------------------------------------------------------------

@app.route('/api/scan', methods=['POST'])
@api_login_required
def start_scan():
    """Start een scan op de achtergrond; de frontend vraagt de status op via GET."""
    kind = (request.get_json(silent=True) or {}).get('kind', 'host')
    kinds = {'host': ('host',), 'images': ('images',), 'all': ('host', 'images')}.get(kind)
    if not kinds:
        return error("Ongeldig scantype")
    try:
        if not jobs.start_scan('manual', kinds=kinds):
            return error("Er loopt al een scan", 409)
    except Exception as e:
        return error(str(e), 500)
    audit('cve-scan', ' + '.join(kinds), 'gestart')
    return jsonify({"status": "success", "state": "running"}), 202


@app.route('/api/scan', methods=['GET'])
@api_login_required
def scan_status():
    """Status van de huidige scan + laatste resultaat, verschil en historie."""
    return jsonify({"status": "success", **jobs.scan_overview()})


@app.route('/api/scan/images')
@api_login_required
def image_scan_status():
    data = jobs.image_scan_overview()
    try:
        current = jobs.images_to_scan()
    except Exception:
        current = {}
    return jsonify({"status": "success", "scan": {k: jobs.scan_state.get(k) for k in ('state', 'kind', 'progress')},
                    **data, "not_scanned": [r for r in current if r not in (data.get('images') or {})]})


# ---------------------------------------------------------------------------
# API: SSH
# ---------------------------------------------------------------------------

ssh_cache = hostinfo.Cache(ttl=60)


@app.route('/api/ssh')
@api_login_required
def ssh_activity():
    data, age = ssh_cache.get(hostinfo.ssh_activity, force=request.args.get('refresh') == '1')
    return jsonify({"status": "success", **data, "age": round(age)})


# ---------------------------------------------------------------------------
# API: Docker opruimen
# ---------------------------------------------------------------------------

docker_usage_cache = hostinfo.Cache(ttl=120)
PRUNE_OPTIONS = {'dangling_images', 'unused_images', 'build_cache', 'stopped_containers', 'networks'}


@app.route('/api/docker/usage')
@api_login_required
def docker_usage():
    try:
        data, age = docker_usage_cache.get(lambda: hostinfo.docker_usage(config.PROTECTED_CONTAINERS),
                                           force=request.args.get('refresh') == '1')
        return jsonify({"status": "success", **data, "age": round(age)})
    except Exception as e:
        return error(str(e), 500)


@app.route('/api/docker/prune', methods=['POST'])
@api_login_required
def docker_prune():
    options = set((request.get_json(silent=True) or {}).get('options') or [])
    if not options or not options <= PRUNE_OPTIONS:
        return error("Kies minstens één geldige opruimactie")
    try:
        result = hostinfo.docker_prune(options, config.PROTECTED_CONTAINERS)
    except Exception as e:
        audit('docker-opruimen', ','.join(sorted(options)), 'fout', str(e))
        return error(str(e), 500)
    docker_usage_cache.time = 0
    freed = result.get('space_reclaimed', 0)
    audit('docker-opruimen', ','.join(sorted(options)), 'ok', f"{freed} bytes vrijgemaakt; {result}")
    return jsonify({"status": "success", "result": result,
                    "message": f"Opgeruimd: {freed / 1024 ** 3:.2f} GB vrijgemaakt"})


# ---------------------------------------------------------------------------
# API: weekoverzicht
# ---------------------------------------------------------------------------

@app.route('/api/notify/weekly', methods=['POST'])
@api_login_required
def notify_weekly():
    if not notify.channels():
        return error("Geen meldingskanaal ingesteld")
    results = jobs.send_weekly(current_user())
    failed = {k: v for k, v in results.items() if v}
    if failed:
        return error(f"Mislukt voor: {', '.join(f'{k} ({v})' for k, v in failed.items())}", 502)
    return jsonify({"status": "success", "message": f"Weekoverzicht verstuurd via {', '.join(results)}"})


# ---------------------------------------------------------------------------
# API: dienstenlinks
# ---------------------------------------------------------------------------

link_status = {}            # id -> {"up": bool, "code": int|None, "ms": int|None, "checked": ts, "error": str|None}
_link_check_lock = threading.Lock()


def _check_link(link):
    start = time.time()
    try:
        r = requests.get(link['url'], timeout=5, allow_redirects=True, verify=bool(link['verify_tls']),
                         headers={'User-Agent': 'ServerDashboard-statuscheck/1.0'}, stream=True)
        r.close()
        return {"up": r.status_code < 500, "code": r.status_code, "ms": round((time.time() - start) * 1000),
                "checked": time.time(), "error": None}
    except requests.exceptions.SSLError:
        return {"up": False, "code": None, "ms": None, "checked": time.time(), "error": "TLS-certificaat ongeldig"}
    except requests.RequestException as e:
        return {"up": False, "code": None, "ms": None, "checked": time.time(), "error": type(e).__name__}


def _refresh_link_status(force=False):
    if not _link_check_lock.acquire(blocking=False):
        return
    try:
        todo = [l for l in store.links_list() if l['check_enabled'] and
                (force or time.time() - link_status.get(l['id'], {}).get('checked', 0) > 60)]
        with ThreadPoolExecutor(max_workers=8) as pool:
            for link, status in zip(todo, pool.map(_check_link, todo)):
                link_status[link['id']] = status
    finally:
        _link_check_lock.release()


def _validate_link(data):
    name = str(data.get('name') or '').strip()
    url = str(data.get('url') or '').strip()
    if not name or len(name) > 60:
        raise ValueError("Naam is verplicht (max. 60 tekens)")
    parsed = urlparse(url)
    if parsed.scheme not in ('http', 'https') or not parsed.netloc or len(url) > 500:
        raise ValueError("URL moet beginnen met http:// of https://")
    return {
        "name": name, "url": url,
        "icon": str(data.get('icon') or '').strip()[:8] or None,
        "description": str(data.get('description') or '').strip()[:120] or None,
        "check_enabled": 1 if data.get('check_enabled', True) else 0,
        "verify_tls": 1 if data.get('verify_tls', True) else 0,
    }


@app.route('/api/links')
@api_login_required
def links():
    # Status ververst op de achtergrond; je krijgt meteen de laatst bekende status
    threading.Thread(target=_refresh_link_status, daemon=True).start()
    return jsonify({"status": "success",
                    "data": [{**l, "status": link_status.get(l['id'])} for l in store.links_list()]})


@app.route('/api/links', methods=['POST'])
@api_login_required
def link_create():
    try:
        data = _validate_link(request.get_json(silent=True) or {})
    except ValueError as e:
        return error(str(e))
    link_id = store.link_create(data)
    audit('link-toevoegen', data['name'], 'ok', data['url'])
    threading.Thread(target=_refresh_link_status, args=(True,), daemon=True).start()
    return jsonify({"status": "success", "id": link_id, "message": f"{data['name']} toegevoegd"}), 201


@app.route('/api/links/<int:link_id>', methods=['PUT', 'DELETE'])
@api_login_required
def link_change(link_id):
    link = store.link_get(link_id)
    if not link:
        return error("Link niet gevonden", 404)
    if request.method == 'DELETE':
        store.link_delete(link_id)
        link_status.pop(link_id, None)
        audit('link-verwijderen', link['name'], 'ok', link['url'])
        return jsonify({"status": "success", "message": f"{link['name']} verwijderd"})
    try:
        data = _validate_link(request.get_json(silent=True) or {})
    except ValueError as e:
        return error(str(e))
    store.link_update(link_id, data)
    link_status.pop(link_id, None)
    audit('link-wijzigen', data['name'], 'ok', data['url'])
    threading.Thread(target=_refresh_link_status, args=(True,), daemon=True).start()
    return jsonify({"status": "success", "message": f"{data['name']} opgeslagen"})


@app.route('/api/links/<int:link_id>/move/<direction>', methods=['POST'])
@api_login_required
def link_move(link_id, direction):
    if direction not in ('up', 'down'):
        return error("Ongeldige richting")
    store.link_move(link_id, direction)
    return jsonify({"status": "success"})


# ---------------------------------------------------------------------------
# PWA: manifest, service worker, offline-pagina
# ---------------------------------------------------------------------------

@app.route('/manifest.webmanifest')
def manifest():
    icon = lambda name, size, purpose='any': {"src": asset_url(f'icons/{name}'), "sizes": size,
                                              "type": "image/png", "purpose": purpose}
    resp = jsonify({
        "id": "/",
        "name": "Server Dashboard",
        "short_name": "Dashboard",
        "description": "Beheer en monitoring van debian-server-jason",
        "lang": "nl",
        "start_url": "/?bron=app",
        "scope": "/",
        "display": "standalone",
        "background_color": "#111827",
        "theme_color": "#1f2937",
        "icons": [icon('icon-192.png', '192x192'), icon('icon-512.png', '512x512'),
                  icon('maskable-512.png', '512x512', 'maskable')],
        "shortcuts": [
            {"name": "Systeem", "url": "/system", "icons": [icon('icon-192.png', '192x192')]},
            {"name": "Beveiliging", "url": "/security", "icons": [icon('icon-192.png', '192x192')]},
        ],
    })
    resp.mimetype = 'application/manifest+json'
    return resp


@app.route('/sw.js')
def service_worker():
    # Versie = hash van de offline-bestanden, zodat een nieuwe versie zichzelf bijwerkt
    version = '-'.join(asset_url(f).split('v=')[-1] for f in ('css/offline.css', 'icons/icon-192.png'))
    resp = app.response_class(render_template('sw.js', version=version,
                                              offline_css=asset_url('css/offline.css'),
                                              icon=asset_url('icons/icon-192.png')),
                              mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache'
    return resp


@app.route('/offline')
def offline():
    return render_template('offline.html')


if __name__ == '__main__':
    # Alleen voor lokaal testen; in de container draait gunicorn (zie Dockerfile).
    # Debug staat uit: de Werkzeug debugger geeft anders remote code execution.
    app.run(host='0.0.0.0', port=5000, debug=False, threaded=True)
