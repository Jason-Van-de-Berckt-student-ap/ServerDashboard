"""
Alles wat informatie van de host leest of commando's op de host uitvoert.

De container draait met `pid: host`, `privileged` en de host-root op HOST_ROOT
(read-only). Commando's op de host lopen via `chroot HOST_ROOT`, zonder shell.
"""
import glob
import json
import os
import re
import socket
import subprocess
import threading
import time

import docker
import psutil

import config

# ---------------------------------------------------------------------------
# Basis
# ---------------------------------------------------------------------------

_docker_client = None
_docker_lock = threading.Lock()


def get_docker():
    """Hergebruik 1 docker client i.p.v. bij elk verzoek een nieuwe."""
    global _docker_client
    with _docker_lock:
        if _docker_client is None:
            _docker_client = docker.from_env()
        return _docker_client


def host_path(path):
    """Pad op de host -> pad in de container."""
    if config.HOST_ROOT == '/':
        return path
    return config.HOST_ROOT + '/' + path.lstrip('/')


def host_run(args, timeout=30):
    """Voert een commando uit op de host. Geen shell, dus geen injectie."""
    cmd = list(args) if config.HOST_ROOT == '/' else ['chroot', config.HOST_ROOT, *args]
    env = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
           'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'HOME': '/root'}
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout, env=env)


class Cache:
    """Eenvoudige thread-safe cache met TTL voor dure calls."""

    def __init__(self, ttl):
        self.ttl = ttl
        self.lock = threading.Lock()
        self.time = 0.0
        self.value = None

    def get(self, fn, force=False):
        with self.lock:
            if force or self.value is None or time.time() - self.time > self.ttl:
                self.value = fn()
                self.time = time.time()
            return self.value, time.time() - self.time


def hostname():
    try:
        with open(host_path('/etc/hostname')) as f:
            return f.read().strip() or socket.gethostname()
    except OSError:
        return socket.gethostname()


# ---------------------------------------------------------------------------
# CPU, temperatuur, netwerk
# ---------------------------------------------------------------------------

def read_cpu_temp():
    sensors = getattr(psutil, 'sensors_temperatures', None)
    if not sensors:
        return None
    temps = sensors()
    if not temps:
        return None
    for name in ['coretemp', 'k10temp', 'cpu_thermal', 'zenpower', 'acpitz']:
        if temps.get(name):
            return temps[name][0].current
    for entries in temps.values():  # fallback: eerste beschikbare sensor
        if entries:
            return entries[0].current
    return None


def read_host_net_counters():
    """
    (bytes_recv, bytes_sent) van de host.

    De container heeft een eigen netwerk-namespace, dus psutil.net_io_counters()
    ziet alleen de container. Dankzij `pid: host` is /proc/1 het init-proces van
    de host, en toont /proc/1/net/dev de interfaces van de host.
    """
    try:
        with open('/proc/1/net/dev') as f:
            lines = f.readlines()[2:]
        recv = sent = 0
        for line in lines:
            name, _, data = line.partition(':')
            name = name.strip()
            if config.NET_INTERFACES:
                if name not in config.NET_INTERFACES:
                    continue
            elif name.startswith(config.VIRTUAL_IFACE_PREFIXES):
                continue
            fields = data.split()
            recv += int(fields[0])
            sent += int(fields[8])
        return recv, sent
    except (OSError, ValueError, IndexError):
        io = psutil.net_io_counters()
        return io.bytes_recv, io.bytes_sent


class CpuSampler:
    """CPU-gebruik over een eigen interval, los van psutil.cpu_percent() elders."""

    def __init__(self):
        self.last = psutil.cpu_times()

    def sample(self):
        now = psutil.cpu_times()
        busy = lambda t: sum(t) - t.idle - getattr(t, 'iowait', 0)
        d_total = sum(now) - sum(self.last)
        d_busy = busy(now) - busy(self.last)
        self.last = now
        return round(100 * d_busy / d_total, 1) if d_total > 0 else 0.0


# ---------------------------------------------------------------------------
# Reboot / shutdown status
# ---------------------------------------------------------------------------

def reboot_required():
    path = host_path('/run/reboot-required')
    if not os.path.exists(path):
        return {"required": False, "packages": []}
    pkgs = []
    try:
        with open(path + '.pkgs') as f:
            pkgs = sorted({line.strip() for line in f if line.strip()})
    except OSError:
        pass
    return {"required": True, "packages": pkgs}


def scheduled_shutdown():
    """Lees een geplande shutdown/reboot van systemd (aangemaakt door `shutdown +N`)."""
    try:
        with open(host_path('/run/systemd/shutdown/scheduled')) as f:
            data = dict(line.strip().split('=', 1) for line in f if '=' in line)
        return {"mode": data.get('MODE'), "at": int(data.get('USEC', '0')) / 1_000_000}
    except (OSError, ValueError):
        return None


# ---------------------------------------------------------------------------
# Opslag: mounts en SMART
# ---------------------------------------------------------------------------

LOCAL_FS = {'ext2', 'ext3', 'ext4', 'xfs', 'btrfs', 'zfs', 'vfat', 'exfat', 'ntfs', 'ntfs3',
            'fuseblk', 'f2fs', 'jfs', 'reiserfs', 'fuse.mergerfs'}
SKIP_MOUNT_PREFIXES = ('/var/lib/docker', '/var/lib/containerd', '/snap', '/run', '/proc', '/sys')


def mounts():
    """
    Echte (lokale) bestandssystemen van de host. Netwerk- en fuse-mounts (rclone, nfs, smb)
    worden overgeslagen: statvfs daarop kan blijven hangen als de server weg is.
    """
    source = '/proc/1/mounts'
    if not os.access(source, os.R_OK):
        source = '/proc/self/mounts'
    seen = {}
    with open(source) as f:
        for line in f:
            parts = line.split()
            if len(parts) < 3:
                continue
            device, mountpoint, fstype = parts[0], parts[1].replace('\\040', ' '), parts[2]
            if fstype not in LOCAL_FS or mountpoint.startswith(SKIP_MOUNT_PREFIXES):
                continue
            # Zelfde device meerdere keren gemount (bind mounts): kortste pad houden
            if device in seen and len(seen[device][0]) <= len(mountpoint):
                continue
            seen[device] = (mountpoint, fstype)

    result = []
    for device, (mountpoint, fstype) in seen.items():
        try:
            usage = psutil.disk_usage(host_path(mountpoint))
        except OSError:
            continue
        result.append({
            "device": device, "mountpoint": mountpoint, "fstype": fstype,
            "total": usage.total, "used": usage.used, "free": usage.free, "percent": usage.percent,
        })
    return sorted(result, key=lambda m: m['mountpoint'])


def _smart_device(name, dev_type):
    args = ['smartctl', '-a', '-j', name] + (['-d', dev_type] if dev_type else [])
    out = host_run(args, timeout=30)
    data = json.loads(out.stdout or '{}')  # exitcode is een bitmask, dus stdout altijd proberen
    nvme = data.get('nvme_smart_health_information_log') or {}
    attrs = {a.get('id'): a for a in (data.get('ata_smart_attributes') or {}).get('table', [])}

    def raw(attr_id):
        a = attrs.get(attr_id)
        return a.get('raw', {}).get('value') if a else None

    passed = (data.get('smart_status') or {}).get('passed')
    issues = []
    if passed is False:
        issues.append('SMART-status: FAILED')
    if nvme.get('critical_warning'):
        issues.append(f"NVMe critical warning: {nvme['critical_warning']}")
    if (nvme.get('percentage_used') or 0) >= 90:
        issues.append(f"Slijtage {nvme['percentage_used']}%")
    if nvme.get('media_errors'):
        issues.append(f"Media errors: {nvme['media_errors']}")
    for attr_id, label in ((5, 'Reallocated sectors'), (197, 'Pending sectors'), (198, 'Uncorrectable sectors')):
        if raw(attr_id):
            issues.append(f"{label}: {raw(attr_id)}")

    messages = [m.get('string') for m in (data.get('smartctl') or {}).get('messages', []) if m.get('severity') == 'error']
    return {
        "device": name,
        "model": data.get('model_name') or data.get('model_family') or '?',
        "serial": data.get('serial_number'),
        "capacity": (data.get('user_capacity') or {}).get('bytes'),
        "passed": passed,
        "temperature": (data.get('temperature') or {}).get('current'),
        "power_on_hours": (data.get('power_on_time') or {}).get('hours'),
        "percentage_used": nvme.get('percentage_used'),
        "issues": issues,
        "error": '; '.join(messages) if passed is None and messages else None,
    }


def smart():
    try:
        scan = host_run(['smartctl', '--scan-open', '-j'], timeout=30)
        devices = json.loads(scan.stdout or '{}').get('devices', [])
    except FileNotFoundError:
        return {"available": False, "message": "smartctl niet gevonden op de host", "devices": []}
    except (subprocess.SubprocessError, ValueError) as e:
        return {"available": False, "message": str(e)[:200], "devices": []}

    result = []
    for dev in devices:
        try:
            result.append(_smart_device(dev.get('name'), dev.get('type')))
        except (subprocess.SubprocessError, ValueError) as e:
            result.append({"device": dev.get('name'), "error": str(e)[:200], "issues": [], "passed": None})
    return {"available": True, "devices": result}


# ---------------------------------------------------------------------------
# Pakketupdates (apt)
# ---------------------------------------------------------------------------

INST_RE = re.compile(r'^Inst (\S+) (?:\[(\S+)\] )?\((\S+) (.+?) \[')


def _host_arch():
    """Architectuur van de host (dpkg), bv. amd64."""
    machine = os.uname().machine
    return {'x86_64': 'amd64', 'aarch64': 'arm64', 'armv7l': 'armhf', 'i686': 'i386'}.get(machine, machine)


def apt_updates():
    """
    Simuleert een upgrade (apt-get -s): schrijft niets op de host en neemt geen lock.

    apt-get draait NIET via chroot: de host-root is read-only gemount en apt wil tijdelijke
    bestanden in /tmp schrijven. In plaats daarvan draait de apt van de container, met alle
    paden naar de host (lijsten, bronnen, dpkg-status) en een tijdelijke map in de container.
    """
    root = config.HOST_ROOT.rstrip('/') + '/'
    tmp = '/tmp/apt-dashboard'
    os.makedirs(tmp + '/cache', exist_ok=True)
    foreign = []
    try:
        with open(host_path('/var/lib/dpkg/arch')) as f:
            foreign = [a.strip() for a in f if a.strip()]
    except OSError:
        pass
    arches = ','.join(dict.fromkeys([_host_arch(), *foreign]))
    cmd = [
        'apt-get', '-s', '-q',
        '-o', f'Dir={root}',
        '-o', f'Dir::Etc={root}etc/apt/',
        '-o', f'Dir::State={root}var/lib/apt/',
        '-o', f'Dir::State::Lists={root}var/lib/apt/lists/',
        '-o', f'Dir::State::status={root}var/lib/dpkg/status',
        '-o', f'Dir::Cache={tmp}/cache/',
        '-o', 'Dir::Cache::pkgcache=', '-o', 'Dir::Cache::srcpkgcache=',
        '-o', f'APT::Architecture={_host_arch()}', '-o', f'APT::Architectures={arches}',
        '-o', 'Debug::NoLocking=1',
        'dist-upgrade',
    ]
    env = {'PATH': '/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin',
           'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8', 'TMPDIR': tmp}
    out = subprocess.run(cmd, capture_output=True, text=True, timeout=120, env=env)
    if out.returncode != 0:
        return {"status": "error", "message": (out.stderr or out.stdout).strip()[-400:]}

    packages = []
    for line in out.stdout.splitlines():
        m = INST_RE.match(line)
        if m:
            name, current, new, origin = m.groups()
            packages.append({
                "name": name, "current": current, "new": new, "origin": origin,
                "security": 'security' in origin.lower(),
            })

    lists = glob.glob(host_path('/var/lib/apt/lists/*Release'))
    lists_age = time.time() - max(os.path.getmtime(p) for p in lists) if lists else None
    return {
        "status": "success",
        "packages": sorted(packages, key=lambda p: (not p['security'], p['name'])),
        "security_count": sum(p['security'] for p in packages),
        "lists_age_hours": round(lists_age / 3600, 1) if lists_age is not None else None,
    }


# ---------------------------------------------------------------------------
# Luisterende poorten
# ---------------------------------------------------------------------------

def _decode_addr(hex_addr, ipv6):
    ip_hex, port_hex = hex_addr.split(':')
    port = int(port_hex, 16)
    raw = bytes.fromhex(ip_hex)
    if ipv6:
        # 4 little-endian 32-bit woorden
        raw = b''.join(raw[i:i + 4][::-1] for i in range(0, 16, 4))
        ip = socket.inet_ntop(socket.AF_INET6, raw)
    else:
        ip = socket.inet_ntop(socket.AF_INET, raw[::-1])
    return ip, port


def _socket_owners():
    """inode -> pid, door alle /proc/<pid>/fd links te bekijken."""
    owners = {}
    for fd_dir in glob.glob('/proc/[0-9]*/fd'):
        pid = int(fd_dir.split('/')[2])
        try:
            for fd in os.listdir(fd_dir):
                try:
                    link = os.readlink(f'{fd_dir}/{fd}')
                except OSError:
                    continue
                if link.startswith('socket:['):
                    owners.setdefault(link[8:-1], pid)
        except OSError:
            continue
    return owners


def _pid_container(pid):
    """Container-id van een proces (via cgroup), of None voor gewone hostprocessen."""
    try:
        with open(f'/proc/{pid}/cgroup') as f:
            m = re.search(r'(?:docker[-/])([0-9a-f]{64})', f.read())
            return m.group(1) if m else None
    except OSError:
        return None


def listening_ports():
    sockets = {}
    for proto, path, ipv6 in (('tcp', '/proc/1/net/tcp', False), ('tcp6', '/proc/1/net/tcp6', True)):
        try:
            with open(path) as f:
                lines = f.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if parts[3] != '0A':  # 0A = LISTEN
                continue
            ip, port = _decode_addr(parts[1], ipv6)
            sockets[parts[9]] = (ip, port)

    owners = _socket_owners()

    # Gepubliceerde Docker-poorten -> containernaam
    published, names = {}, {}
    try:
        for c in get_docker().containers.list():
            names[c.id] = c.name
            for binding in (c.attrs.get('NetworkSettings', {}).get('Ports') or {}).values():
                for b in binding or []:
                    if b.get('HostPort'):
                        published[int(b['HostPort'])] = c.name
    except Exception:
        pass

    rows = {}
    for inode, (ip, port) in sockets.items():
        pid = owners.get(inode)
        process, container = None, None
        if pid:
            try:
                with open(f'/proc/{pid}/comm') as f:
                    process = f.read().strip()
            except OSError:
                pass
            cid = _pid_container(pid)
            if cid:
                container = names.get(cid, cid[:12])
        if process == 'docker-proxy' or (container is None and port in published):
            container = published.get(port, container)

        if ip in ('0.0.0.0', '::'):
            scope = 'alle interfaces'
        elif ip.startswith('127.') or ip == '::1':
            scope = 'alleen lokaal'
        else:
            scope = ip
        key = (port, scope)
        # IPv4 en IPv6 van hetzelfde proces op dezelfde poort samenvoegen
        if key not in rows:
            rows[key] = {"port": port, "address": ip, "scope": scope, "pid": pid,
                         "process": process, "container": container,
                         "public": scope == 'alle interfaces'}
    return sorted(rows.values(), key=lambda r: (r['port'], r['scope']))


# ---------------------------------------------------------------------------
# Systemd-services
# ---------------------------------------------------------------------------

def _unit(name):
    return name if '.' in name else f'{name}.service'


def services():
    units = [_unit(s) for s in config.SERVICES]
    if not units:
        return []
    out = host_run(['systemctl', 'show', '--no-pager',
                    '-p', 'Id,Description,LoadState,ActiveState,SubState,UnitFileState,ActiveEnterTimestamp',
                    *units], timeout=15)
    result = []
    for block in out.stdout.strip().split('\n\n'):
        data = dict(line.split('=', 1) for line in block.splitlines() if '=' in line)
        if data.get('Id'):
            result.append({
                "name": data['Id'].removesuffix('.service'),
                "description": data.get('Description', ''),
                "loaded": data.get('LoadState') == 'loaded',
                "active": data.get('ActiveState'),
                "sub": data.get('SubState'),
                "enabled": data.get('UnitFileState'),
                "since": data.get('ActiveEnterTimestamp'),
            })
    return result


def service_action(name, action):
    if name not in config.SERVICES:
        raise PermissionError(f"Service {name} staat niet in de allowlist (SERVICES)")
    if action not in ('start', 'stop', 'restart'):
        raise ValueError("Ongeldige actie")
    out = host_run(['systemctl', action, _unit(name)], timeout=60)
    text = (out.stderr or out.stdout).strip()
    if out.returncode != 0 or 'Running in chroot' in text:
        raise RuntimeError(text[-300:] or f"systemctl {action} mislukt")


# ---------------------------------------------------------------------------
# SSH: logins, mislukte pogingen, actieve sessies
# ---------------------------------------------------------------------------

SSH_PATTERNS = [
    ('login', re.compile(r'^Accepted (?P<method>\S+) for (?P<user>\S+) from (?P<ip>\S+) port \d+')),
    ('failed', re.compile(r'^Failed (?P<method>\S+) for (?:invalid user )?(?P<user>\S*) from (?P<ip>\S+) port \d+')),
    ('failed', re.compile(r'^Invalid user (?P<user>\S*) from (?P<ip>\S+) port \d+')),
    # Bij alleen-sleutel-login logt sshd geen "Failed", maar wel dit:
    ('failed', re.compile(r'^Connection closed by authenticating user (?P<user>\S+) (?P<ip>\S+) port \d+ \[preauth\]')),
]


def ssh_events(since_ts):
    """SSH-gebeurtenissen uit de systemd-journal van de host sinds een unix-tijdstip."""
    out = host_run(['journalctl', '-u', 'ssh.service', '-u', 'sshd.service', '--since', f'@{int(since_ts)}',
                    '-o', 'short-unix', '--no-pager', '-q'], timeout=60)
    if out.returncode not in (0, 1):
        raise RuntimeError((out.stderr or 'journalctl mislukt').strip()[-200:])
    events = []
    for line in out.stdout.splitlines():
        ts_str, _, rest = line.partition(' ')
        _, _, message = rest.partition(': ')
        for kind, rx in SSH_PATTERNS:
            m = rx.match(message)
            if m:
                try:
                    ts = float(ts_str)
                except ValueError:
                    break
                g = m.groupdict()
                events.append({"ts": ts, "kind": kind, "user": g.get('user') or '?',
                               "ip": g.get('ip'), "method": g.get('method')})
                break
    return events


def ssh_sessions():
    """Actieve SSH-sessies op basis van de sshd-processen (werkt dankzij pid: host)."""
    sessions = []
    for proc in psutil.process_iter(['pid', 'ppid', 'cmdline', 'create_time']):
        try:
            cmd = ' '.join(proc.info['cmdline'] or [])
            m = re.match(r'^sshd(?:-session)?: (\S+)@(\S+)', cmd)
            if not m:
                continue
            ip = None
            for candidate in (proc, psutil.Process(proc.info['ppid'])):
                try:
                    conns = candidate.net_connections(kind='inet')
                except (psutil.AccessDenied, psutil.NoSuchProcess):
                    continue
                for c in conns:
                    if c.status == psutil.CONN_ESTABLISHED and c.raddr:
                        ip = c.raddr.ip
                        break
                if ip:
                    break
            sessions.append({"user": m.group(1), "tty": m.group(2), "ip": ip,
                             "since": proc.info['create_time'], "pid": proc.info['pid']})
        except (psutil.NoSuchProcess, psutil.AccessDenied, psutil.ZombieProcess):
            continue
    return sorted(sessions, key=lambda x: x['since'])


def ssh_activity(days=7):
    try:
        events = ssh_events(time.time() - days * 86400)
    except (subprocess.SubprocessError, OSError, RuntimeError) as e:
        return {"available": False, "message": str(e)[:200], "sessions": ssh_sessions()}

    now = time.time()
    logins = [e for e in events if e['kind'] == 'login']
    failed = [e for e in events if e['kind'] == 'failed']
    by_ip = {}
    for e in failed:
        row = by_ip.setdefault(e['ip'], {"ip": e['ip'], "count": 0, "last": 0, "users": set()})
        row['count'] += 1
        row['last'] = max(row['last'], e['ts'])
        row['users'].add(e['user'])
    failed_by_ip = sorted(by_ip.values(), key=lambda r: (-r['count'], -r['last']))[:100]
    for r in failed_by_ip:
        r['users'] = sorted(r['users'])[:10]
    return {
        "available": True,
        "days": days,
        "sessions": ssh_sessions(),
        "logins": sorted(logins, key=lambda e: -e['ts'])[:100],
        "logins_total": len(logins),
        "failed_total": len(failed),
        "failed_24h": sum(1 for e in failed if now - e['ts'] < 86400),
        "failed_ips": len(by_ip),
        "failed_by_ip": failed_by_ip,
    }


# ---------------------------------------------------------------------------
# Docker opruimen
# ---------------------------------------------------------------------------

def _is_dangling(img):
    tags = img.get('RepoTags') or []
    return not tags or tags == ['<none>:<none>']


def docker_usage(protected=()):
    """
    Wat `docker system df` toont, plus per categorie wat er vrij kan komen.
    Volumes worden bewust niet aangeboden: daar staat data in.
    """
    client = get_docker()
    df = client.df()
    images = df.get('Images') or []
    unused = [i for i in images if (i.get('Containers') or 0) == 0]

    def own_size(i):
        return max((i.get('Size') or 0) - max(i.get('SharedSize') or 0, 0), 0)

    stopped = []
    for c in df.get('Containers') or []:
        name = (c.get('Names') or ['?'])[0].lstrip('/')
        if c.get('State') != 'running' and name not in protected:
            stopped.append({"name": name, "image": c.get('Image'), "state": c.get('State'),
                            "status": c.get('Status'), "size": c.get('SizeRw') or 0})
    cache = [b for b in (df.get('BuildCache') or []) if not b.get('InUse') and not b.get('Shared')]
    nets = [n for n in client.networks.list(greedy=True)
            if n.name not in ('bridge', 'host', 'none') and not n.attrs.get('Containers')]

    return {
        "totals": {
            "images": sum(i.get('Size') or 0 for i in images),
            "containers": sum(c.get('SizeRw') or 0 for c in df.get('Containers') or []),
            "volumes": sum(((v.get('UsageData') or {}).get('Size') or 0) for v in df.get('Volumes') or []),
            "build_cache": sum(b.get('Size') or 0 for b in df.get('BuildCache') or []),
        },
        "options": {
            "dangling_images": {"count": sum(_is_dangling(i) for i in unused),
                                "size": sum(own_size(i) for i in unused if _is_dangling(i))},
            "unused_images": {"count": len(unused), "size": sum(own_size(i) for i in unused),
                              "items": sorted(((i.get('RepoTags') or ['<none>'])[0] for i in unused))[:50]},
            "build_cache": {"count": len(cache), "size": sum(b.get('Size') or 0 for b in cache)},
            "stopped_containers": {"count": len(stopped), "size": sum(c['size'] for c in stopped), "items": stopped},
            "networks": {"count": len(nets), "size": 0, "items": [n.name for n in nets]},
        },
    }


def docker_prune(options, protected=()):
    """Voert de gekozen opruimacties uit. Geeft {actie: vrijgekomen bytes/aantal} terug."""
    client = get_docker()
    result, freed = {}, 0
    if 'stopped_containers' in options:
        removed = []
        for c in client.containers.list(all=True, filters={'status': ['exited', 'created', 'dead']}):
            if c.name in protected:
                continue
            c.remove()
            removed.append(c.name)
        result['stopped_containers'] = removed
    if 'unused_images' in options:
        r = client.images.prune(filters={'dangling': False})
        freed += r.get('SpaceReclaimed') or 0
        result['images'] = len(r.get('ImagesDeleted') or [])
    elif 'dangling_images' in options:
        r = client.images.prune(filters={'dangling': True})
        freed += r.get('SpaceReclaimed') or 0
        result['images'] = len(r.get('ImagesDeleted') or [])
    if 'build_cache' in options:
        r = client.api.prune_builds()
        freed += r.get('SpaceReclaimed') or 0
        result['build_cache'] = len(r.get('CachesDeleted') or [])
    if 'networks' in options:
        r = client.networks.prune()
        result['networks'] = r.get('NetworksDeleted') or []
    result['space_reclaimed'] = freed
    return result


# ---------------------------------------------------------------------------
# Syncthing
# ---------------------------------------------------------------------------

def _syncthing_key():
    if config.SYNCTHING_API_KEY:
        return config.SYNCTHING_API_KEY
    import xml.etree.ElementTree as ET
    root = ET.parse(host_path(config.SYNCTHING_CONFIG)).getroot()
    return (root.findtext('gui/apikey') or '').strip()


def syncthing():
    """
    Status van Syncthing: per map en per extern apparaat of het verbonden is
    en hoe ver de synchronisatie is. Alleen GET-requests (niets wordt gewijzigd).
    """
    if not config.SYNCTHING_URL:
        return {"configured": False}
    import requests
    try:
        key = _syncthing_key()
    except (OSError, Exception) as e:
        return {"configured": True, "error": f"Syncthing-config niet leesbaar ({type(e).__name__})"}
    session = requests.Session()
    session.headers['X-API-Key'] = key

    def get(path, **params):
        r = session.get(config.SYNCTHING_URL + path, params=params, timeout=5)
        r.raise_for_status()
        return r.json()

    try:
        my_id = get('/rest/system/status')['myID']
        version = get('/rest/system/version').get('version')
        names = {d['deviceID']: d.get('name') or d['deviceID'][:7] for d in get('/rest/config/devices')}
        connections = get('/rest/system/connections').get('connections', {})
        dev_stats = get('/rest/stats/device')
        folder_stats = get('/rest/stats/folder')

        folders = []
        for f in get('/rest/config/folders'):
            if f.get('paused'):
                continue
            st = get('/rest/db/status', folder=f['id'])
            errors = []
            try:
                errors = [e.get('path', '') + ': ' + e.get('error', '')
                          for e in (get('/rest/folder/errors', folder=f['id']).get('errors') or [])][:20]
            except requests.RequestException:
                pass
            remotes = []
            for d in f.get('devices', []):
                did = d['deviceID']
                if did == my_id:
                    continue
                comp = get('/rest/db/completion', folder=f['id'], device=did)
                conn = connections.get(did, {})
                remotes.append({
                    "id": did, "name": names.get(did, did[:7]),
                    "connected": bool(conn.get('connected')),
                    "address": conn.get('address'),
                    "last_seen": dev_stats.get(did, {}).get('lastSeen'),
                    "completion": round(comp.get('completion', 0), 1),
                    "need_bytes": comp.get('needBytes', 0),
                    "need_items": comp.get('needItems', 0),
                })
            folders.append({
                "id": f['id'], "label": f.get('label') or f['id'], "path": f.get('path'), "type": f.get('type'),
                "versioning": (f.get('versioning') or {}).get('type') or None,
                "state": st.get('state'), "global_bytes": st.get('globalBytes', 0),
                "global_files": st.get('globalFiles', 0), "errors": errors, "error_count": st.get('errors', 0),
                "last_scan": folder_stats.get(f['id'], {}).get('lastScan'),
                "remotes": remotes,
            })
        return {"configured": True, "version": version, "folders": folders}
    except requests.RequestException as e:
        return {"configured": True, "error": f"Syncthing niet bereikbaar op {config.SYNCTHING_URL} ({type(e).__name__})"}


# ---------------------------------------------------------------------------
# Back-ups
# ---------------------------------------------------------------------------

def _newest_mtime(root, max_entries=20000, max_depth=4):
    newest, count = None, 0
    base_depth = root.rstrip('/').count('/')
    for dirpath, dirnames, filenames in os.walk(root):
        if dirpath.count('/') - base_depth >= max_depth:
            dirnames[:] = []
        for name in filenames:
            count += 1
            if count > max_entries:
                return newest
            try:
                m = os.path.getmtime(os.path.join(dirpath, name))
            except OSError:
                continue
            newest = m if newest is None or m > newest else newest
    return newest


def backups():
    result = []
    for name, path in config.BACKUP_PATHS:
        local = host_path(path)
        if not os.path.exists(local):
            result.append({"name": name, "path": path, "status": "missing", "last": None, "age_hours": None})
            continue
        last = os.path.getmtime(local) if os.path.isfile(local) else _newest_mtime(local)
        age = (time.time() - last) / 3600 if last else None
        status = 'ok' if age is not None and age <= config.BACKUP_MAX_AGE_HOURS else 'old'
        result.append({"name": name, "path": path, "status": status, "last": last,
                       "age_hours": round(age, 1) if age is not None else None})
    return result
