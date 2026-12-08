"""
Netwerkkaart: welke netwerken er zijn, welke containers eraan hangen en hoe verkeer loopt
(Internet -> Cloudflare -> Nginx Proxy Manager -> container/hostdienst).

Bronnen (allemaal read-only):
  * Docker API                         -> netwerken, containers, IP's, gepubliceerde poorten
  * NPM-config op de host              -> proxy hosts, streams en redirects
  * /proc/1/net/{dev,route,fib_trie}   -> interfaces, adressen en verkeerstellers van de host
  * DNS                                -> loopt een domein via Cloudflare of rechtstreeks?
"""
import glob
import ipaddress
import os
import re
import socket
import time
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutureTimeout

import config
import hostinfo

CLOUDFLARE_NETS = [ipaddress.ip_network(n, strict=False) for n in config.CLOUDFLARE_IPS]

# ---------------------------------------------------------------------------
# Host: interfaces, adressen, routes
# ---------------------------------------------------------------------------


def _hex_ip(value):
    """Little-endian hex uit /proc/net/route -> IPv4Address."""
    return ipaddress.IPv4Address(int(value, 16).to_bytes(4, 'little'))


def _routes():
    routes = []
    try:
        with open('/proc/1/net/route') as f:
            lines = f.readlines()[1:]
    except OSError:
        return routes
    for line in lines:
        p = line.split()
        if len(p) < 8:
            continue
        try:
            dest, gateway, mask = _hex_ip(p[1]), _hex_ip(p[2]), _hex_ip(p[7])
            net = ipaddress.IPv4Network(f'{dest}/{mask}', strict=False)
        except ValueError:
            continue
        routes.append({"iface": p[0], "net": net, "gateway": gateway if int(gateway) else None})
    return routes


def _local_addresses():
    """Lokale IPv4-adressen van de host uit /proc/1/net/fib_trie (de 'LOCAL'-regels)."""
    found = set()
    try:
        with open('/proc/1/net/fib_trie') as f:
            lines = f.read().splitlines()
    except OSError:
        return found
    last_ip = None
    for line in lines:
        m = re.search(r'\|--\s+(\d+\.\d+\.\d+\.\d+)', line)
        if m:
            last_ip = m.group(1)
        elif last_ip and '/32 host LOCAL' in line:
            found.add(ipaddress.IPv4Address(last_ip))
    return found


def _iface_kind(name):
    if name == 'lo':
        return 'loopback'
    if name.startswith('veth'):
        return 'veth'
    if name.startswith('br-') or name in ('docker0', 'pterodactyl0'):
        return 'docker'
    if name.startswith('wg'):
        return 'wireguard'
    if name.startswith('wt'):
        return 'netbird'
    if name.startswith(('tailscale', 'ts')):
        return 'tailscale'
    if name.startswith(('tun', 'tap')):
        return 'vpn'
    if name.startswith(('virbr', 'vnet')):
        return 'vm'
    return 'physical'


def read_counters():
    """{iface: [rx_bytes, tx_bytes]} van de host."""
    out = {}
    try:
        with open('/proc/1/net/dev') as f:
            lines = f.readlines()[2:]
    except OSError:
        return out
    for line in lines:
        name, _, data = line.partition(':')
        fields = data.split()
        if len(fields) >= 9:
            out[name.strip()] = [int(fields[0]), int(fields[8])]
    return out


def host_interfaces():
    routes = _routes()
    local = _local_addresses()
    counters = read_counters()

    # Elk lokaal adres koppelen aan de interface met de meest specifieke route die het bevat
    addrs = {}
    for ip in local:
        if ip.is_loopback:
            continue
        best = None
        for r in routes:
            if ip in r['net'] and r['net'].prefixlen < 32 and (best is None or r['net'].prefixlen > best['net'].prefixlen):
                best = r
        if best:
            addrs.setdefault(best['iface'], []).append(f"{ip}/{best['net'].prefixlen}")

    default = next((r for r in routes if r['net'].prefixlen == 0 and r['gateway']), None)
    interfaces = []
    for name in counters:
        kind = _iface_kind(name)
        if kind in ('loopback', 'veth'):
            continue
        interfaces.append({
            "name": name,
            "kind": kind,
            "addresses": sorted(addrs.get(name, [])),
            "rx": counters[name][0],
            "tx": counters[name][1],
            "default_route": bool(default and default['iface'] == name),
        })
    interfaces.sort(key=lambda i: (['physical', 'wireguard', 'netbird', 'tailscale', 'vpn', 'vm', 'docker'].index(i['kind']), i['name']))
    return {
        "interfaces": interfaces,
        "veth_count": sum(1 for n in counters if n.startswith('veth')),
        "gateway": str(default['gateway']) if default else None,
        "gateway_iface": default['iface'] if default else None,
        "local_ips": sorted(str(ip) for ip in local if not ip.is_loopback),
    }


# ---------------------------------------------------------------------------
# Nginx Proxy Manager
# ---------------------------------------------------------------------------

_SET_RE = re.compile(r'set\s+\$(\w+)\s+"?([^";]+)"?\s*;')


def _read(path):
    try:
        with open(path, errors='replace') as f:
            return f.read()
    except OSError:
        return ''


def _strip_comments(text):
    return '\n'.join(line.split('#', 1)[0] for line in text.splitlines())


def npm_config():
    base = hostinfo.host_path(os.path.join(config.NPM_DATA_DIR, 'nginx'))
    result = {"available": os.path.isdir(base), "proxy_hosts": [], "redirects": [], "streams": []}
    if not result["available"]:
        return result

    for path in sorted(glob.glob(os.path.join(base, 'proxy_host', '*.conf')), key=_conf_sort_key):
        text = _strip_comments(_read(path))
        values = dict(_SET_RE.findall(text))
        names = re.search(r'server_name\s+([^;]+);', text)
        if not names or 'server' not in values:
            continue
        try:
            port = int(values.get('port', 80))
        except ValueError:
            port = None
        result["proxy_hosts"].append({
            "id": os.path.basename(path).split('.')[0],
            "domains": names.group(1).split(),
            "scheme": values.get('forward_scheme', 'http'),
            "host": values['server'],
            "port": port,
            "ssl": bool(re.search(r'listen\s+443\s+ssl', text)),
            "force_ssl": 'force-ssl.conf' in text,
            "access_list": bool(re.search(r'include\s+/data/access/\d+\.conf', text)) or 'auth_basic' in text,
            "websockets": 'Upgrade $http_upgrade' in text or '$http_upgrade' in text,
        })

    for path in sorted(glob.glob(os.path.join(base, 'redirection_host', '*.conf')), key=_conf_sort_key):
        text = _strip_comments(_read(path))
        names = re.search(r'server_name\s+([^;]+);', text)
        target = re.search(r'return\s+\d+\s+([^;]+);', text)
        if names:
            result["redirects"].append({
                "id": os.path.basename(path).split('.')[0],
                "domains": names.group(1).split(),
                "target": target.group(1).strip() if target else '',
            })

    for path in sorted(glob.glob(os.path.join(base, 'stream', '*.conf')), key=_conf_sort_key):
        text = _strip_comments(_read(path))
        for block in re.findall(r'server\s*\{(.*?)\}', text, re.S):
            listen = re.search(r'listen\s+(?:\[::\]:)?(\d+)(\s+udp)?', block)
            target = re.search(r'proxy_pass\s+([^;]+);', block)
            if listen and target:
                host, _, port = target.group(1).strip().rpartition(':')
                result["streams"].append({
                    "id": os.path.basename(path).split('.')[0],
                    "listen": int(listen.group(1)),
                    "proto": 'udp' if listen.group(2) else 'tcp',
                    "host": host or target.group(1).strip(),
                    "port": int(port) if port.isdigit() else None,
                })
    # Dezelfde stream luistert vaak op IPv4 en IPv6: dubbele weghalen
    seen, unique = set(), []
    for s in result["streams"]:
        key = (s['listen'], s['proto'], s['host'], s['port'])
        if key not in seen:
            seen.add(key)
            unique.append(s)
    result["streams"] = unique
    return result


def _conf_sort_key(path):
    stem = os.path.basename(path).split('.')[0]
    return (0, int(stem)) if stem.isdigit() else (1, stem)


# ---------------------------------------------------------------------------
# DNS: via Cloudflare of rechtstreeks?
# ---------------------------------------------------------------------------

_dns_cache = {}
_dns_pool = ThreadPoolExecutor(max_workers=8)


def _resolve(domain):
    try:
        infos = socket.getaddrinfo(domain, None, proto=socket.IPPROTO_TCP)
        return sorted({i[4][0] for i in infos})
    except OSError:
        return []


def resolve_all(domains, ttl=600):
    now = time.time()
    todo = [d for d in set(domains) if d not in _dns_cache or now - _dns_cache[d][0] > ttl]
    futures = {d: _dns_pool.submit(_resolve, d) for d in todo}
    for d, fut in futures.items():
        try:
            _dns_cache[d] = (now, fut.result(timeout=4))
        except FutureTimeout:
            _dns_cache[d] = (now - ttl + 60, [])  # over een minuut opnieuw proberen
    out = {}
    for d in domains:
        ips = _dns_cache.get(d, (0, []))[1]
        cf = False
        for ip in ips:
            try:
                addr = ipaddress.ip_address(ip)
            except ValueError:
                continue
            if any(addr in net for net in CLOUDFLARE_NETS):
                cf = True
        out[d] = {"ips": ips, "cloudflare": cf}
    return out


# ---------------------------------------------------------------------------
# Docker
# ---------------------------------------------------------------------------


def docker_state():
    client = hostinfo.get_docker()
    api = client.api

    networks = []
    by_id = {}
    for n in api.networks():
        if n.get('Name') == 'none':
            continue
        ipam = (n.get('IPAM') or {}).get('Config') or []
        opts = n.get('Options') or {}
        if n.get('Driver') == 'bridge':
            bridge = opts.get('com.docker.network.bridge.name') or f"br-{n['Id'][:12]}"
        else:
            bridge = None
        labels = n.get('Labels') or {}
        net = {
            "id": n['Id'][:12],
            "name": n['Name'],
            "driver": n.get('Driver'),
            "internal": bool(n.get('Internal')),
            "subnets": [c.get('Subnet') for c in ipam if c.get('Subnet')],
            "gateways": [c.get('Gateway') for c in ipam if c.get('Gateway')],
            "bridge": bridge,
            "project": labels.get('com.docker.compose.project'),
            "containers": [],
        }
        networks.append(net)
        by_id[n['Id']] = net

    containers = []
    for c in client.containers.list(all=True):
        attrs = c.attrs
        settings = attrs.get('NetworkSettings') or {}
        host_config = attrs.get('HostConfig') or {}
        labels = (attrs.get('Config') or {}).get('Labels') or {}
        mode = host_config.get('NetworkMode') or 'default'

        nets = []
        for net_name, info in (settings.get('Networks') or {}).items():
            aliases = set(info.get('Aliases') or []) | set(info.get('DNSNames') or [])
            nets.append({
                "name": net_name,
                "ip": info.get('IPAddress') or None,
                "aliases": sorted(a for a in aliases if a and not re.fullmatch(r'[0-9a-f]{12,64}', a)),
            })
            net = by_id.get(info.get('NetworkID'))
            if net is not None:
                net["containers"].append({"name": c.name, "ip": info.get('IPAddress') or None, "status": c.status})

        ports = []
        for container_port, bindings in (settings.get('Ports') or {}).items():
            cport, _, proto = container_port.partition('/')
            for b in bindings or []:
                if b.get('HostPort'):
                    ports.append({"host_ip": b.get('HostIp') or '0.0.0.0', "host_port": int(b['HostPort']),
                                  "container_port": int(cport), "proto": proto or 'tcp'})
        # IPv4- en IPv6-binding van dezelfde poort samenvoegen
        merged = {}
        for p in ports:
            key = (p['host_port'], p['container_port'], p['proto'])
            if key not in merged or p['host_ip'] not in ('::', '[::]'):
                merged[key] = p
        ports = sorted(merged.values(), key=lambda p: (p['host_port'], p['proto']))

        image = (attrs.get('Config') or {}).get('Image') or (c.image.tags[0] if c.image and c.image.tags else '')
        containers.append({
            "name": c.name,
            "status": c.status,
            "image": image,
            "mode": mode,
            "networks": nets,
            "ports": ports,
            "project": labels.get('com.docker.compose.project'),
            "service": labels.get('com.docker.compose.service'),
        })

    for net in networks:
        net["containers"].sort(key=lambda x: x['name'])
    containers.sort(key=lambda x: x['name'])
    return networks, containers


# ---------------------------------------------------------------------------
# Alles samen: de route van elk verzoek
# ---------------------------------------------------------------------------

NPM_IMAGE_HINT = 'nginx-proxy-manager'


def _find_npm(containers):
    for c in containers:
        if NPM_IMAGE_HINT in (c['image'] or '') or NPM_IMAGE_HINT in c['name']:
            return c
    return None


def _resolve_target(host, port, containers, host_info, host_ports):
    """
    Waar komt een verzoek naar host:port uiteindelijk terecht?
    Geeft {"type": "container"|"host"|"external"|"unknown", "name", "via", "detail"}.
    """
    host = (host or '').strip()
    local_ips = set(host_info['local_ips']) | {'127.0.0.1', 'localhost', 'host.docker.internal'}

    # 1. Containernaam of netwerk-alias (verkeer blijft binnen een Docker-netwerk)
    for c in containers:
        if host == c['name'] or any(host in n['aliases'] for n in c['networks']):
            shared = [n['name'] for n in c['networks']]
            return {"type": "container", "name": c['name'], "via": "docker-dns",
                    "detail": f"naam '{host}' op netwerk {', '.join(shared) or '?'}"}

    # 2. IP van een container
    for c in containers:
        for n in c['networks']:
            if n['ip'] and n['ip'] == host:
                return {"type": "container", "name": c['name'], "via": "container-ip",
                        "detail": f"container-IP op {n['name']}"}

    # 3. Adres van de host zelf: via een gepubliceerde poort (docker-proxy) of een hostdienst
    if host in local_ips:
        for c in containers:
            for p in c['ports']:
                if p['host_port'] == port and p['host_ip'] in ('0.0.0.0', '::', host):
                    return {"type": "container", "name": c['name'], "via": "published-port",
                            "detail": f"via de host ({host}:{port} → container :{p['container_port']})"}
        listener = next((p for p in host_ports if p['port'] == port), None)
        if listener and listener.get('container'):
            return {"type": "container", "name": listener['container'], "via": "published-port",
                    "detail": f"via de host ({host}:{port})"}
        process = listener['process'] if listener else None
        return {"type": "host", "name": process or f"poort {port}", "via": "host",
                "detail": f"dienst op de host ({host}:{port})" + ('' if listener else ' — luistert nu niet')}

    try:
        ipaddress.ip_address(host)
        is_ip = True
    except ValueError:
        is_ip = False
    return {"type": "external", "name": f"{host}:{port}", "via": "external",
            "detail": "ander apparaat / extern adres" if is_ip else "naam onbekend binnen Docker"}


def build():
    host_info = host_interfaces()
    networks, containers = docker_state()
    npm = npm_config()
    try:
        host_ports = hostinfo.listening_ports()
    except Exception:
        host_ports = []

    npm_container = _find_npm(containers)
    domains = [d for h in npm['proxy_hosts'] for d in h['domains']]
    dns = resolve_all(domains) if domains else {}

    routes = []
    for h in npm['proxy_hosts']:
        target = _resolve_target(h['host'], h['port'], containers, host_info, host_ports)
        routes.append({**h, "target": target,
                       "dns": {d: dns.get(d, {"ips": [], "cloudflare": False}) for d in h['domains']}})
    streams = []
    for s in npm['streams']:
        streams.append({**s, "target": _resolve_target(s['host'], s['port'], containers, host_info, host_ports)})

    # Hostdiensten die op alle interfaces luisteren en niet bij een container horen
    host_services = [
        {"port": p['port'], "process": p.get('process'), "scope": p.get('scope')}
        for p in host_ports if not p.get('container') and p.get('public')
    ]

    # Kleur/hoofdnetwerk van een container: het eerste niet-standaard netwerk
    return {
        "status": "success",
        "generated": time.time(),
        "host": host_info,
        "networks": networks,
        "containers": containers,
        "npm": {
            "available": npm['available'],
            "container": npm_container['name'] if npm_container else None,
            "networks": [n['name'] for n in npm_container['networks']] if npm_container else [],
            "routes": routes,
            "redirects": npm['redirects'],
            "streams": streams,
        },
        "host_services": host_services,
    }
