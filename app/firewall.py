"""
Firewallbeheer (ufw) op de host.

ufw moet naar /etc/ufw schrijven en iptables in de netwerk-namespace van de host aanpassen.
De host-root is read-only in de container gemount, dus ufw draait via
`chroot HOST_ROOT nsenter --target 1 --mount --net -- ufw ...`: dat is de echte mount- en
netwerkomgeving van de host. Er wordt nooit een shell gebruikt; elk argument wordt eerst
gevalideerd.

Beveiliging tegen jezelf buitensluiten:
  * de SSH-poort (uit sshd_config) wordt altijd toegestaan voordat ufw wordt ingeschakeld;
  * de laatste regel die de SSH-poort toestaat kan niet verwijderd worden.

Let op: Docker publiceert poorten met eigen iptables-regels die vóór ufw liggen.
Gepubliceerde containerpoorten worden dus NIET door ufw tegengehouden.
"""
import glob
import ipaddress
import os
import re
import shlex

import config
import hostinfo
import netmap

ACTIONS = ('allow', 'deny', 'reject', 'limit')
PROTOS = ('tcp', 'udp', 'both')
COMMENT_RE = re.compile(r"^[\w .,:/()+&@#-]{0,60}$", re.UNICODE)
PORT_RE = re.compile(r'^(\d{1,5})(?::(\d{1,5}))?$')
IFACE_RE = re.compile(r'^[a-zA-Z0-9_.-]{1,15}$')
DOCKER_SUPERNET = ipaddress.ip_network('172.16.0.0/12')


class FirewallError(Exception):
    pass


# ---------------------------------------------------------------------------
# ufw uitvoeren op de host
# ---------------------------------------------------------------------------

def _ufw(args, timeout=60):
    out = hostinfo.host_run(['nsenter', '--target', '1', '--mount', '--net', '--', 'ufw', *args], timeout=timeout)
    text = ((out.stdout or '') + (out.stderr or '')).strip()
    return out.returncode, text


def _ufw_ok(args):
    code, text = _ufw(args)
    if code != 0 or text.startswith('ERROR') or 'Could not' in text:
        raise FirewallError(text[-400:] or f"ufw {' '.join(args)} mislukt")
    return text


# ---------------------------------------------------------------------------
# Lezen
# ---------------------------------------------------------------------------

def ssh_port():
    """Poort van sshd (laatste 'Port' in sshd_config of de bestanden in sshd_config.d)."""
    port = 22
    files = [hostinfo.host_path('/etc/ssh/sshd_config')] + sorted(glob.glob(hostinfo.host_path('/etc/ssh/sshd_config.d/*.conf')))
    for path in files:
        try:
            with open(path) as f:
                for line in f:
                    m = re.match(r'\s*Port\s+(\d+)', line)
                    if m:
                        port = int(m.group(1))
        except OSError:
            continue
    return port


def _defaults():
    values = {}
    try:
        with open(hostinfo.host_path('/etc/default/ufw')) as f:
            for line in f:
                m = re.match(r'\s*DEFAULT_(INPUT|OUTPUT|FORWARD)_POLICY="?(\w+)"?', line)
                if m:
                    values[m.group(1).lower()] = m.group(2).lower()
    except OSError:
        pass
    return values


def _nftables_enabled():
    out = hostinfo.host_run(['systemctl', 'is-enabled', 'nftables.service'], timeout=15)
    return out.stdout.strip() == 'enabled'


def parse_rule(spec):
    """'ufw allow from 192.168.0.0/24 to any port 445 proto tcp comment 'x'' -> dict."""
    try:
        tokens = shlex.split(spec)
    except ValueError:
        tokens = spec.split()
    if tokens and tokens[0] == 'ufw':
        tokens = tokens[1:]
    rule = {"spec": spec, "action": None, "route": False, "direction": 'in', "iface": None,
            "from": 'any', "to": 'any', "port": None, "proto": None, "app": None, "comment": ''}
    i = 0
    if tokens and tokens[0] == 'route':
        rule['route'] = True
        i += 1
    if i < len(tokens) and tokens[i] in ACTIONS:
        rule['action'] = tokens[i]
        i += 1
    simple = True
    while i < len(tokens):
        t = tokens[i]
        nxt = tokens[i + 1] if i + 1 < len(tokens) else None
        if t in ('in', 'out'):
            rule['direction'] = t
            if nxt == 'on':
                rule['iface'] = tokens[i + 2] if i + 2 < len(tokens) else None
                i += 2
        elif t == 'from' and nxt:
            rule['from'] = nxt; simple = False; i += 1
        elif t == 'to' and nxt:
            rule['to'] = nxt; simple = False; i += 1
        elif t == 'port' and nxt:
            rule['port'] = nxt; i += 1
        elif t == 'proto' and nxt:
            rule['proto'] = nxt; i += 1
        elif t == 'app' and nxt:
            rule['app'] = nxt; i += 1
        elif t == 'comment' and nxt is not None:
            rule['comment'] = nxt; i += 1
        elif simple and rule['port'] is None:
            # Korte vorm: "allow 666/tcp", "allow 80", "allow OpenSSH"
            port, _, proto = t.partition('/')
            if re.fullmatch(r'[\d:,]+', port):
                rule['port'] = port
                rule['proto'] = proto or None
            else:
                rule['app'] = t
        i += 1
    return rule


def list_rules():
    code, text = _ufw(['show', 'added'])
    if code != 0:
        raise FirewallError(text[-400:] or 'ufw show added mislukt')
    return [parse_rule(line.strip()) for line in text.splitlines() if line.strip().startswith('ufw ')]


def is_active():
    code, text = _ufw(['status'])
    if code != 0:
        raise FirewallError(text[-400:] or 'ufw status mislukt')
    return 'Status: active' in text


def _port_matches(rule_port, port):
    if not rule_port:
        return True  # regel zonder poort = alle poorten
    for part in str(rule_port).split(','):
        lo, _, hi = part.partition(':')
        try:
            if int(lo) <= port <= int(hi or lo):
                return True
        except ValueError:
            continue
    return False


def covers(rule, port, proto='tcp'):
    """Laat deze regel inkomend verkeer naar port/proto toe?"""
    return (rule['action'] in ('allow', 'limit') and not rule['route'] and rule['direction'] == 'in'
            and rule['app'] is None and _port_matches(rule['port'], port)
            and (rule['proto'] in (None, proto)))


def _source_label(rule):
    src = rule['from']
    label = 'overal' if src in ('any', 'Anywhere') else src
    if rule['iface']:
        label += f' (via {rule["iface"]})'
    return label


def _docker_scope(scope):
    """Luistert de dienst alleen op een Docker-gateway (bv. 172.20.0.1)?"""
    try:
        return ipaddress.ip_address(scope) in DOCKER_SUPERNET
    except ValueError:
        return False


def udp_listeners():
    """Gebonden UDP-sockets van de host (niet op localhost), met het programma erachter."""
    found = {}
    for path, ipv6 in (('/proc/1/net/udp', False), ('/proc/1/net/udp6', True)):
        try:
            with open(path) as f:
                lines = f.readlines()[1:]
        except OSError:
            continue
        for line in lines:
            parts = line.split()
            if len(parts) < 10 or parts[3] != '07':  # 07 = ongebonden/luisterend
                continue
            ip, port = hostinfo._decode_addr(parts[1], ipv6)
            if ip.startswith('127.') or ip == '::1' or ip.startswith('fe80') or port == 0:
                continue
            scope = 'alle interfaces' if ip in ('0.0.0.0', '::') else ip
            found.setdefault((port, scope), parts[9])
    owners = hostinfo._socket_owners() if found else {}
    out = []
    for (port, scope), inode in sorted(found.items()):
        pid = owners.get(inode)
        process = None
        if pid:
            if hostinfo._pid_container(pid):
                continue  # hoort bij een container (gepubliceerde poort)
            try:
                with open(f'/proc/{pid}/comm') as f:
                    process = f.read().strip()
            except OSError:
                pass
        out.append({"port": port, "scope": scope, "process": process})
    # Zelfde poort op IPv4 en IPv6 maar één keer tonen
    seen, unique = set(), []
    for p in out:
        if (p['port'], p['scope']) not in seen:
            seen.add((p['port'], p['scope']))
            unique.append(p)
    return unique


# ---------------------------------------------------------------------------
# Bronnen (presets) voor het formulier
# ---------------------------------------------------------------------------

def sources(host_info=None, networks=None):
    host_info = host_info or netmap.host_interfaces()
    out = [{"key": "any", "label": "Overal (internet, LAN en VPN)", "cidrs": ['any']}]
    for iface in host_info['interfaces']:
        if not iface['addresses']:
            continue
        nets = sorted({str(ipaddress.ip_interface(a).network) for a in iface['addresses']})
        if iface['kind'] == 'physical':
            out.append({"key": f"if:{iface['name']}", "label": f"LAN ({', '.join(nets)})", "cidrs": nets})
        elif iface['kind'] in ('wireguard', 'netbird', 'tailscale', 'vpn'):
            name = {'wireguard': 'WireGuard', 'netbird': 'NetBird', 'tailscale': 'Tailscale'}.get(iface['kind'], 'VPN')
            out.append({"key": f"if:{iface['name']}", "label": f"{name} ({', '.join(nets)})", "cidrs": nets})
    docker = [str(DOCKER_SUPERNET)]
    for n in networks or []:
        for s in n.get('subnets', []):
            try:
                net = ipaddress.ip_network(s)
            except ValueError:
                continue
            if net.version == 4 and not net.subnet_of(DOCKER_SUPERNET) and str(net) not in docker:
                docker.append(str(net))
    out.append({"key": "docker", "label": f"Docker-containers ({', '.join(docker)})", "cidrs": docker})
    return out


# ---------------------------------------------------------------------------
# Overzicht
# ---------------------------------------------------------------------------

def overview():
    host_info = netmap.host_interfaces()
    try:
        networks, containers = netmap.docker_state()
    except Exception:
        networks, containers = [], []
    rules = list_rules()
    active = is_active()
    sshp = ssh_port()

    ssh_rules = [r for r in rules if covers(r, sshp, 'tcp')]
    for r in rules:
        r['source_label'] = _source_label(r)
        r['protected'] = len(ssh_rules) == 1 and r is ssh_rules[0]

    # Diensten die op de host zelf luisteren (niet alleen op localhost)
    try:
        listening = hostinfo.listening_ports()
    except Exception:
        listening = []
    host_ports = []
    for p in listening:
        if p.get('container') or p['scope'] == 'alleen lokaal':
            continue
        host_ports.append({
            "port": p['port'], "proto": 'tcp', "process": p.get('process'), "scope": p['scope'],
            "allowed_by": [r['source_label'] for r in rules if covers(r, p['port'], 'tcp')],
            "ssh": p['port'] == sshp, "docker_only": _docker_scope(p['scope']),
        })
    # UDP (VPN's zoals WireGuard/NetBird/Tailscale, Syncthing-discovery): die wil je niet per ongeluk blokkeren
    has_wireguard = any(i['kind'] == 'wireguard' for i in host_info['interfaces'])
    published = {p['host_port'] for c in containers for p in c['ports']}
    for p in udp_listeners():
        if p['process'] == 'docker-proxy' or p['port'] in published:
            continue  # gepubliceerde containerpoort: die staat bij de Docker-poorten
        process = p['process'] or ('kernel (WireGuard?)' if has_wireguard else 'kernel')
        host_ports.append({
            "port": p['port'], "proto": 'udp', "process": process, "scope": p['scope'],
            "allowed_by": [r['source_label'] for r in rules if covers(r, p['port'], 'udp')],
            "ssh": False, "docker_only": _docker_scope(p['scope']),
        })
    host_ports.sort(key=lambda p: (p['port'], p['proto']))

    docker_ports = []
    for c in containers:
        for p in c['ports']:
            docker_ports.append({"container": c['name'], **p})
    docker_ports.sort(key=lambda p: p['host_port'])

    return {
        "status": "success",
        "active": active,
        "defaults": _defaults(),
        "ssh_port": sshp,
        "ssh_allowed": bool(ssh_rules),
        "nftables_enabled": _nftables_enabled(),
        "rules": rules,
        "host_ports": host_ports,
        "docker_ports": docker_ports,
        "sources": sources(host_info, networks),
    }


# ---------------------------------------------------------------------------
# Wijzigen
# ---------------------------------------------------------------------------

def _validate_port(port):
    m = PORT_RE.match(str(port or '').strip())
    if not m:
        raise ValueError("Poort moet een getal (bv. 8080) of een bereik (bv. 25500:25600) zijn")
    lo, hi = int(m.group(1)), int(m.group(2) or m.group(1))
    if not (1 <= lo <= 65535 and 1 <= hi <= 65535 and lo <= hi):
        raise ValueError("Poort moet tussen 1 en 65535 liggen")
    return f'{lo}:{hi}' if hi != lo else str(lo), hi != lo


def _resolve_source(source, custom, src_list):
    if source == 'custom':
        try:
            net = ipaddress.ip_network(str(custom or '').strip(), strict=False)
        except ValueError:
            raise ValueError("Ongeldig IP-adres of subnet (bv. 192.168.0.50 of 10.0.0.0/24)")
        return [str(net) if net.num_addresses > 1 else str(net.network_address)]
    preset = next((s for s in src_list if s['key'] == source), None)
    if not preset:
        raise ValueError("Onbekende bron")
    return preset['cidrs']


def add_rule(data):
    """Voegt een of meer ufw-regels toe. Geeft de toegevoegde specs terug."""
    action = data.get('action', 'allow')
    if action not in ACTIONS:
        raise ValueError("Ongeldige actie")
    proto = data.get('proto', 'tcp')
    if proto not in PROTOS:
        raise ValueError("Ongeldig protocol")
    port, is_range = _validate_port(data.get('port'))
    comment = str(data.get('comment') or '').strip()
    if not COMMENT_RE.match(comment):
        raise ValueError("Omschrijving: max. 60 tekens, geen aanhalingstekens of speciale tekens")

    try:
        networks, _ = netmap.docker_state()
    except Exception:
        networks = []
    cidrs = _resolve_source(data.get('source', 'any'), data.get('custom'), sources(networks=networks))

    protos = ['tcp', 'udp'] if proto == 'both' and is_range else ([proto] if proto != 'both' else [None])
    added = []
    for cidr in cidrs:
        for pr in protos:
            args = [action, 'from', cidr, 'to', 'any', 'port', port]
            if pr:
                args += ['proto', pr]
            if comment:
                args += ['comment', comment]
            _ufw_ok(args)
            added.append(' '.join(args))
    return added


def delete_rule(spec):
    rules = list_rules()
    rule = next((r for r in rules if r['spec'] == spec), None)
    if rule is None:
        raise ValueError("Regel niet gevonden (misschien al verwijderd)")
    sshp = ssh_port()
    ssh_rules = [r for r in rules if covers(r, sshp, 'tcp')]
    if len(ssh_rules) == 1 and ssh_rules[0]['spec'] == spec:
        raise PermissionError(f"Dit is de enige regel die SSH (poort {sshp}) toestaat. Voeg eerst een andere SSH-regel toe.")

    tokens = shlex.split(spec)[1:]  # zonder 'ufw'
    # Eerst zonder commentaar proberen (ufw matcht daar niet altijd op), daarna exact
    without_comment = []
    skip = False
    for t in tokens:
        if skip:
            skip = False
            continue
        if t == 'comment':
            skip = True
            continue
        without_comment.append(t)
    code, text = _ufw(['delete', *without_comment])
    if code != 0 or 'Could not delete' in text or text.startswith('ERROR'):
        _ufw_ok(['delete', *tokens])


def ensure_ssh_allowed():
    """Zorgt dat de SSH-poort is toegestaan. Geeft True terug als er een regel is toegevoegd."""
    sshp = ssh_port()
    if any(covers(r, sshp, 'tcp') for r in list_rules()):
        return False
    _ufw_ok(['allow', f'{sshp}/tcp', 'comment', 'SSH (automatisch toegevoegd door dashboard)'])
    return True


def enable():
    added = ensure_ssh_allowed()
    _ufw_ok(['--force', 'enable'])
    return added


def disable():
    _ufw_ok(['disable'])
