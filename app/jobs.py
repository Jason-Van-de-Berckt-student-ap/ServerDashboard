"""
Achtergrondtaken:
- metrics-sampler (elke minuut naar SQLite, voor de grafieken)
- meldingen (temperatuur, schijf, SMART, containers, back-ups)
- CVE-scan (handmatig of dagelijks) met historie en verschil t.o.v. de vorige scan
- container-update (docker compose pull + up -d)
"""
import glob
import json
import os
import subprocess
import threading
import time
from datetime import datetime

import psutil

import config
import hostinfo
import notify
import store

# ---------------------------------------------------------------------------
# Meldingen met toestand: alleen bij een overgang (ok -> probleem -> ok)
# ---------------------------------------------------------------------------

_active_alerts = {}
_alert_lock = threading.Lock()


def alert(key, condition, title, message, priority='high', tags=None, recovered=None):
    with _alert_lock:
        active = key in _active_alerts
        if condition and not active:
            _active_alerts[key] = time.time()
        elif not condition and active:
            del _active_alerts[key]
        else:
            return
    if condition:
        notify.send(title, message, priority, tags or ['warning'])
        store.audit('systeem', '', 'melding', key, 'verstuurd', f"{title}: {message}")
    else:
        notify.send(f"Opgelost: {title}", recovered or "De waarde is weer normaal.", 'low', ['white_check_mark'])


def active_alerts():
    with _alert_lock:
        return sorted(_active_alerts)


# Containers die bewust via het dashboard gestopt/herstart/geüpdatet zijn
_intentional = {}


def mark_intentional(name):
    _intentional[name] = time.time()


def _is_intentional(name):
    return time.time() - _intentional.get(name, 0) < 600


_container_state = {}


def check_containers():
    try:
        containers = hostinfo.get_docker().containers.list(all=True)
    except Exception as e:
        print(f"Containers controleren mislukt: {e}")
        return
    current = {}
    for c in containers:
        if (c.labels or {}).get('dashboard.alerts') == 'false':
            continue
        state = c.attrs.get('State', {})
        current[c.name] = (c.status, c.attrs.get('RestartCount', 0), state.get('ExitCode'))

    for name, (status, restarts, exit_code) in current.items():
        prev = _container_state.get(name)
        if prev is None:
            continue  # eerste keer gezien: geen melding
        prev_status, prev_restarts, _ = prev
        if _is_intentional(name):
            continue
        stopped = status in ('exited', 'dead') and prev_status == 'running'
        if stopped:
            alert(f"container-stopped:{name}", True, f"Container {name} gestopt",
                  f"Status: {status}, exitcode {exit_code}.", 'high', ['whale'])
        elif status == 'running':
            alert(f"container-stopped:{name}", False, f"Container {name} gestopt", '')
        looping = status == 'restarting' or restarts > prev_restarts
        alert(f"container-restartloop:{name}", looping, f"Container {name} herstart steeds",
              f"Aantal herstarts: {restarts}.", 'high', ['whale', 'repeat'])
    _container_state.clear()
    _container_state.update(current)


def check_thresholds(temp):
    if temp is not None:
        alert('temp', temp >= config.ALERT_TEMP_C, 'CPU-temperatuur hoog',
              f"{temp:.0f} °C (drempel {config.ALERT_TEMP_C} °C).", 'high', ['thermometer'])
    try:
        for m in hostinfo.mounts():
            alert(f"disk:{m['mountpoint']}", m['percent'] >= config.ALERT_DISK_PERCENT,
                  f"Schijf {m['mountpoint']} bijna vol",
                  f"{m['percent']:.0f}% gebruikt (drempel {config.ALERT_DISK_PERCENT}%).", 'high', ['floppy_disk'])
    except OSError as e:
        print(f"Mounts controleren mislukt: {e}")


smart_cache = hostinfo.Cache(ttl=600)


def check_smart():
    data, _ = smart_cache.get(hostinfo.smart, force=True)
    for d in data.get('devices', []):
        alert(f"smart:{d['device']}", bool(d.get('issues')), f"Schijfprobleem {d['device']}",
              f"{d.get('model', '')}: {', '.join(d.get('issues', []))}", 'urgent', ['rotating_light'])


def check_backups():
    for b in hostinfo.backups():
        bad = b['status'] != 'ok'
        detail = 'pad niet gevonden' if b['status'] == 'missing' else f"laatste back-up {b['age_hours']} uur geleden"
        alert(f"backup:{b['name']}", bad, f"Back-up {b['name']} te oud", detail, 'high', ['package'])


# Syncthing: tijdstip waarop elk (map, apparaat) voor het laatst 100% gesynchroniseerd was
sync_last_ok = {}


def sync_overview():
    """Syncthing-status + 'laatst volledig bijgewerkt' per apparaat. Werkt ook sync_last_ok bij."""
    data = hostinfo.syncthing()
    now = int(time.time())
    for f in data.get('folders', []):
        for r in f['remotes']:
            key = f"{f['id']}:{r['id']}"
            if r['connected'] and r['completion'] >= 100:
                sync_last_ok[key] = now
            sync_last_ok.setdefault(key, now)  # nieuw: vanaf nu beginnen tellen
            r['last_ok'] = sync_last_ok[key]
            r['overdue'] = now - sync_last_ok[key] > config.SYNC_MAX_AGE_HOURS * 3600
    data['max_age_hours'] = config.SYNC_MAX_AGE_HOURS
    return data


def check_sync():
    data = sync_overview()
    for f in data.get('folders', []):
        for r in f['remotes']:
            last = datetime.fromtimestamp(r['last_ok']).strftime('%d/%m %H:%M')
            seen = r.get('last_seen') or 'onbekend'
            alert(f"sync:{f['id']}:{r['id']}", r['overdue'],
                  f"Back-up naar {r['name']} niet bijgewerkt",
                  f"Map '{f['label']}' was voor het laatst volledig gesynchroniseerd op {last} "
                  f"(langer dan {config.SYNC_MAX_AGE_HOURS} uur geleden). {r['name']} laatst gezien: {seen[:16].replace('T', ' ')}.",
                  'high', ['package'],
                  recovered=f"Map '{f['label']}' is weer volledig gesynchroniseerd met {r['name']}.")


# ---------------------------------------------------------------------------
# CVE-scan
# ---------------------------------------------------------------------------

scan_lock = threading.Lock()
scan_state = {"state": "idle", "started": None, "finished": None, "message": None, "trigger": None}


def now_iso():
    return datetime.now().isoformat(timespec='seconds')


def compact_trivy(data):
    """Trivy-JSON -> compacte lijst (kleiner om op te slaan, makkelijk te vergelijken)."""
    vulns, seen = [], set()
    for target in data.get('Results') or []:
        for v in target.get('Vulnerabilities') or []:
            key = (v.get('PkgName'), v.get('VulnerabilityID'))
            if key in seen:
                continue
            seen.add(key)
            vulns.append({
                "pkg": v.get('PkgName') or 'onbekend',
                "id": v.get('VulnerabilityID'),
                "severity": v.get('Severity'),
                "url": v.get('PrimaryURL'),
                "installed": v.get('InstalledVersion'),
                "fixed": v.get('FixedVersion'),
                "title": (v.get('Title') or '')[:200],
                "target": target.get('Target'),
            })
    return vulns


def _scan_files():
    return sorted(glob.glob(os.path.join(config.SCAN_DIR, '*.json')))


def _save_scan(scan):
    os.makedirs(config.SCAN_DIR, exist_ok=True)
    name = datetime.now().strftime('%Y%m%d-%H%M%S') + '.json'
    path = os.path.join(config.SCAN_DIR, name)
    with open(path + '.tmp', 'w') as f:
        json.dump(scan, f)
    os.replace(path + '.tmp', path)
    for old in _scan_files()[:-config.SCAN_KEEP]:
        os.remove(old)


def migrate_legacy_scan():
    """Het oude last_scan.json (ruwe Trivy-output) omzetten naar het nieuwe formaat."""
    if not os.path.exists(config.LEGACY_SCAN_FILE) or _scan_files():
        return
    try:
        with open(config.LEGACY_SCAN_FILE) as f:
            old = json.load(f)
        vulns = compact_trivy(old.get('data') or {})
        _save_scan({"started": old.get('started'), "finished": old.get('finished'),
                    "trigger": "manual", "vulns": vulns, "counts": _counts(vulns)})
        os.rename(config.LEGACY_SCAN_FILE, config.LEGACY_SCAN_FILE + '.migrated')
    except (OSError, ValueError) as e:
        print(f"Oude scan migreren mislukt: {e}")


def _counts(vulns):
    counts = {}
    for v in vulns:
        counts[v['severity']] = counts.get(v['severity'], 0) + 1
    return counts


def _load(path):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return None


def scan_overview():
    files = _scan_files()
    last = _load(files[-1]) if files else None
    prev = _load(files[-2]) if len(files) > 1 else None

    diff = None
    if last and prev:
        prev_keys = {(v['pkg'], v['id']) for v in prev['vulns']}
        last_keys = {(v['pkg'], v['id']) for v in last['vulns']}
        for v in last['vulns']:
            v['new'] = (v['pkg'], v['id']) not in prev_keys
        fixed = [v for v in prev['vulns'] if (v['pkg'], v['id']) not in last_keys]
        diff = {"new": sum(v['new'] for v in last['vulns']), "fixed": len(fixed),
                "fixed_list": fixed[:100], "previous": prev.get('finished')}

    history = []
    for path in files[-config.SCAN_KEEP:]:
        s = _load(path)
        if s:
            history.append({"finished": s.get('finished'), "trigger": s.get('trigger'),
                            "counts": s.get('counts', {}), "total": len(s.get('vulns', []))})
    return {**scan_state, "last": last, "diff": diff, "history": history[::-1],
            "schedule": config.SCAN_SCHEDULE}


def _scan_host(trigger):
    # `rootfs` (niet `fs`) zodat ook de Debian/dpkg-pakketten van de host gescand worden
    cmd = ["trivy", "rootfs", config.HOST_ROOT,
           "--scanners", "vuln", "--severity", "HIGH,CRITICAL",
           "--cache-dir", config.TRIVY_CACHE_DIR, "--format", "json", "--no-progress"]
    for d in ("proc", "sys", "dev", "run", "tmp", "var/run", "var/lib/docker",
              "var/lib/containerd", "srv", "mnt", "media", "DATA"):
        cmd += ["--skip-dirs", f"{config.HOST_ROOT.rstrip('/')}/{d}"]

    started = now_iso()
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=3600)
    except subprocess.TimeoutExpired:
        raise RuntimeError("Hostscan duurde te lang (timeout na 60 min)")
    if result.returncode != 0 and not result.stdout:
        raise RuntimeError(f"Hostscan mislukt: {result.stderr.strip()[-500:]}")
    try:
        vulns = compact_trivy(json.loads(result.stdout))
    except ValueError:
        raise RuntimeError("Kon resultaten van de hostscan niet parsen")
    _save_scan({"started": started, "finished": now_iso(), "trigger": trigger,
                "vulns": vulns, "counts": _counts(vulns)})

    overview = scan_overview()
    new_critical = [v for v in overview['last']['vulns'] if v.get('new') and v['severity'] == 'CRITICAL']
    if new_critical:
        notify.send("Nieuwe kritieke CVE's op de host",
                    f"{len(new_critical)} nieuwe CRITICAL: " + ', '.join(v['id'] for v in new_critical[:10]),
                    'high', ['shield'])


# --- Container-images -------------------------------------------------------

IMAGE_SCAN_DIR = os.path.join(config.DATA_DIR, 'image-scans')


def images_to_scan():
    """{image-referentie: [containernamen]} voor alle draaiende containers."""
    refs = {}
    for c in hostinfo.get_docker().containers.list():
        ref = c.attrs.get('Config', {}).get('Image') or (c.image.tags[0] if c.image.tags else c.image.id)
        refs.setdefault(ref, []).append(c.name)
    return dict(sorted(refs.items()))


def _image_scan_files():
    return sorted(glob.glob(os.path.join(IMAGE_SCAN_DIR, '*.json')))


def _scan_images(trigger):
    refs = images_to_scan()
    results, started = {}, now_iso()
    skip_db = False
    for i, (ref, containers) in enumerate(refs.items(), 1):
        scan_state['progress'] = f"image {i}/{len(refs)}: {ref}"
        cmd = ["trivy", "image", ref, "--image-src", "docker",
               "--scanners", "vuln", "--severity", "HIGH,CRITICAL",
               "--cache-dir", config.TRIVY_CACHE_DIR, "--format", "json", "--no-progress", "--quiet"]
        if skip_db:
            cmd.append("--skip-db-update")  # database is al bijgewerkt bij de eerste image
        entry = {"containers": containers, "scanned": None, "vulns": [], "counts": {}, "error": None}
        try:
            out = subprocess.run(cmd, capture_output=True, text=True, timeout=900)
            if out.returncode != 0 and not out.stdout:
                raise RuntimeError(out.stderr.strip()[-300:] or f"exitcode {out.returncode}")
            data = json.loads(out.stdout)
            entry['vulns'] = compact_trivy(data)
            entry['counts'] = _counts(entry['vulns'])
            os_meta = (data.get('Metadata') or {}).get('OS') or {}
            entry['os'] = f"{os_meta.get('Family', '')} {os_meta.get('Name', '')}".strip() or None
            entry['scanned'] = now_iso()
            skip_db = True
        except subprocess.TimeoutExpired:
            entry['error'] = "timeout na 15 min"
        except (ValueError, RuntimeError) as e:
            entry['error'] = str(e)[:300]
        results[ref] = entry

    os.makedirs(IMAGE_SCAN_DIR, exist_ok=True)
    path = os.path.join(IMAGE_SCAN_DIR, datetime.now().strftime('%Y%m%d-%H%M%S') + '.json')
    with open(path + '.tmp', 'w') as f:
        json.dump({"started": started, "finished": now_iso(), "trigger": trigger, "images": results}, f)
    os.replace(path + '.tmp', path)
    for old in _image_scan_files()[:-10]:
        os.remove(old)

    overview = image_scan_overview()
    new_critical = [(ref, v['id']) for ref, img in (overview.get('images') or {}).items()
                    for v in img['vulns'] if v.get('new') and v['severity'] == 'CRITICAL']
    if new_critical:
        per_image = {}
        for ref, cve in new_critical:
            per_image.setdefault(ref, []).append(cve)
        notify.send("Nieuwe kritieke CVE's in container-images",
                    f"{len(new_critical)} nieuwe CRITICAL in {len(per_image)} image(s).", 'high', ['shield', 'whale'],
                    fields=[(ref, ', '.join(cves[:8]) + (' …' if len(cves) > 8 else ''), False)
                            for ref, cves in list(per_image.items())[:10]])


_image_cache = {"path": None, "data": None}


def image_scan_overview():
    """Laatste image-scan, met 'new' per CVE t.o.v. de vorige scan van dezelfde image."""
    files = _image_scan_files()
    if not files:
        return {"last": None, "images": {}}
    if _image_cache['path'] == files[-1]:
        return _image_cache['data']
    last = _load(files[-1]) or {}
    prev = (_load(files[-2]) or {}).get('images', {}) if len(files) > 1 else {}
    images = last.get('images', {})
    for ref, img in images.items():
        before = prev.get(ref)
        keys = {(v['pkg'], v['id']) for v in before['vulns']} if before else None
        for v in img['vulns']:
            v['new'] = keys is not None and (v['pkg'], v['id']) not in keys
    data = {"last": {k: last.get(k) for k in ('started', 'finished', 'trigger')}, "images": images}
    _image_cache.update(path=files[-1], data=data)
    return data


def container_vuln_counts():
    """{containernaam: {CRITICAL: n, HIGH: n}} uit de laatste image-scan."""
    result = {}
    for ref, img in (image_scan_overview().get('images') or {}).items():
        for name in img.get('containers', []):
            result[name] = img.get('counts', {})
    return result


# --- Scan-job (host en/of images, nooit twee Trivy's tegelijk) ---------------

def _run_scan(trigger, kinds):
    errors = []
    try:
        for kind in kinds:
            scan_state['kind'] = kind
            scan_state['progress'] = 'host' if kind == 'host' else 'images voorbereiden'
            try:
                _scan_host(trigger) if kind == 'host' else _scan_images(trigger)
            except Exception as e:
                errors.append(f"{kind}: {str(e)[:300]}")
        scan_state.update(state="error" if errors else "done", finished=now_iso(),
                          message='; '.join(errors) or None, progress=None)
    finally:
        scan_lock.release()


def start_scan(trigger='manual', kinds=('host',)):
    """Start een scan op de achtergrond. False als er al een loopt."""
    if not scan_lock.acquire(blocking=False):
        return False
    scan_state.update(state="running", started=now_iso(), finished=None, message=None,
                      trigger=trigger, kind=kinds[0], kinds=list(kinds), progress=None)
    try:
        threading.Thread(target=_run_scan, args=(trigger, list(kinds)), daemon=True).start()
    except Exception:
        scan_lock.release()
        raise
    return True


# ---------------------------------------------------------------------------
# Container-update (docker compose pull + up -d)
# ---------------------------------------------------------------------------

update_lock = threading.Lock()
update_state = {"state": "idle", "container": None, "started": None, "finished": None, "log": ""}


def compose_info(container):
    labels = container.labels or {}
    project = labels.get('com.docker.compose.project')
    service = labels.get('com.docker.compose.service')
    files = labels.get('com.docker.compose.project.config_files')
    workdir = labels.get('com.docker.compose.project.working_dir')
    if not (project and service and files and workdir):
        return None
    return {"project": project, "service": service, "files": files.split(','), "workdir": workdir}


def _run_update(name, info, on_done):
    base = ['docker', 'compose', '-p', info['project'], '--project-directory', info['workdir']]
    for f in info['files']:
        base += ['-f', f]
    log = []
    try:
        for step in (['pull', info['service']], ['up', '-d', '--no-deps', info['service']]):
            mark_intentional(name)
            out = hostinfo.host_run(base + step, timeout=900)
            log.append(f"$ docker compose {' '.join(step)}\n{out.stdout}{out.stderr}")
            update_state['log'] = '\n'.join(log)[-4000:]
            if out.returncode != 0:
                raise RuntimeError(f"'docker compose {step[0]}' mislukt (exitcode {out.returncode})")
        update_state.update(state="done", finished=now_iso())
        on_done(True, '')
    except Exception as e:
        update_state.update(state="error", finished=now_iso(), message=str(e)[:300])
        on_done(False, str(e))
    finally:
        update_lock.release()


def start_update(container, on_done):
    info = compose_info(container)
    if not info:
        raise ValueError("Deze container is niet met docker compose gestart; update hem handmatig.")
    if not update_lock.acquire(blocking=False):
        return False
    update_state.update(state="running", container=container.name, started=now_iso(),
                        finished=None, log='', message=None)
    threading.Thread(target=_run_update, args=(container.name, info, on_done), daemon=True).start()
    return True


# ---------------------------------------------------------------------------
# SSH-meldingen
# ---------------------------------------------------------------------------

def check_ssh(state):
    """Nieuwe SSH-logins melden + waarschuwen bij veel mislukte pogingen."""
    now = time.time()
    since = state.get('ssh_last_ts') or now  # eerste keer: geen oude logins melden
    events = hostinfo.ssh_events(min(since, now - 900))
    for e in events:
        if e['kind'] == 'login' and e['ts'] > since and config.NOTIFY_ON_SSH_LOGIN:
            when = datetime.fromtimestamp(e['ts']).strftime('%d/%m %H:%M')
            notify.send("SSH-login", f"{e['user']} vanaf {e['ip']} ({e['method']}) om {when}.", 'low', ['lock'])
            store.audit(e['user'], e['ip'], 'ssh-login', hostinfo.hostname(), 'ok', e['method'])
    failed = [e for e in events if e['kind'] == 'failed' and e['ts'] > now - 900]
    ips = sorted({e['ip'] for e in failed})
    alert('ssh-bruteforce', len(failed) >= config.SSH_ALERT_FAILED, "Veel mislukte SSH-pogingen",
          f"{len(failed)} mislukte pogingen in 15 minuten vanaf {len(ips)} IP-adres(sen): {', '.join(ips[:10])}.",
          'high', ['lock'], recovered="Het aantal mislukte SSH-pogingen is weer normaal.")
    state['ssh_last_ts'] = max([since] + [e['ts'] for e in events])


# ---------------------------------------------------------------------------
# Weekoverzicht
# ---------------------------------------------------------------------------

# Wordt door app.py ingesteld (de update-check zit daar)
update_checker = None
DAYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun']


def _fmt_bytes(n):
    n = float(n or 0)
    for unit in ('B', 'KB', 'MB', 'GB', 'TB'):
        if n < 1024:
            return f"{n:.1f} {unit}" if unit != 'B' else f"{int(n)} B"
        n /= 1024
    return f"{n:.1f} PB"


def weekly_summary():
    """Bouwt het weekoverzicht: (titel, tekst, velden)."""
    now = time.time()
    week = now - 7 * 86400
    fields = []

    def safe(fn, default='niet beschikbaar'):
        try:
            return fn()
        except Exception as e:
            print(f"Weekoverzicht: {fn.__name__} mislukt: {e}")
            return default

    # Systeem
    def system():
        st = store.metric_stats(week)
        uptime = _duration(now - psutil.boot_time())
        reboots = store.audit_count('server-online', week)
        lines = [f"Uptime: {uptime} · herstarts deze week: {reboots}"]
        if st['n']:
            lines.append(f"CPU gem. {st['cpu_avg']:.0f}% (max {st['cpu_max']:.0f}%) · RAM gem. {st['mem_avg']:.0f}%")
            if st['temp_max'] is not None:
                lines.append(f"Temperatuur gem. {st['temp_avg']:.0f} °C (max {st['temp_max']:.0f} °C)")
            lines.append(f"Netwerk: ↓ {_fmt_bytes(st['down_bytes'])} · ↑ {_fmt_bytes(st['up_bytes'])}")
        return '\n'.join(lines)
    fields.append(("🖥️ Systeem", safe(system), False))

    def disks():
        return '\n'.join(f"{m['mountpoint']}: {m['percent']:.0f}% ({_fmt_bytes(m['free'])} vrij)"
                         for m in hostinfo.mounts()) or '-'
    fields.append(("💾 Opslag", safe(disks), True))

    def backup():
        lines = []
        for f in sync_overview().get('folders', []):
            for r in f['remotes']:
                last = datetime.fromtimestamp(r['last_ok']).strftime('%d/%m %H:%M')
                lines.append(f"{f['label']} → {r['name']}: {'✅' if not r['overdue'] else '⚠️'} laatst bijgewerkt {last}")
        for b in hostinfo.backups():
            lines.append(f"{b['name']}: {'✅' if b['status'] == 'ok' else '⚠️'} {b['age_hours'] or '-'} uur oud")
        return '\n'.join(lines) or 'geen back-up ingesteld'
    fields.append(("📦 Back-up", safe(backup), True))

    def updates():
        lines = []
        apt = hostinfo.apt_updates()
        if apt.get('status') == 'success':
            lines.append(f"apt: {len(apt['packages'])} updates, waarvan {apt['security_count']} security")
        if hostinfo.reboot_required()['required']:
            lines.append("Herstart nodig voor updates")
        if update_checker:
            u = update_checker()
            names = ', '.join(x['container'] for x in u['updates'][:8])
            lines.append(f"Containers: {len(u['updates'])} update(s) beschikbaar" + (f" ({names})" if names else ''))
        return '\n'.join(lines) or '-'
    fields.append(("⬆️ Updates", safe(updates), False))

    def cves():
        lines = []
        files = _scan_files()
        last = _load(files[-1]) if files else None
        if last:
            c = last.get('counts', {})
            old = next((_load(p) for p in reversed(files) if (_load(p) or {}).get('finished', '') <=
                        datetime.fromtimestamp(week).isoformat()), None)
            diff = ''
            if old:
                ok = {(v['pkg'], v['id']) for v in old['vulns']}
                nk = {(v['pkg'], v['id']) for v in last['vulns']}
                diff = f" · +{len(nk - ok)} nieuw / −{len(ok - nk)} opgelost t.o.v. vorige week"
            lines.append(f"Host: {c.get('CRITICAL', 0)} critical, {c.get('HIGH', 0)} high{diff}")
        imgs = image_scan_overview().get('images') or {}
        if imgs:
            crit = sum(i['counts'].get('CRITICAL', 0) for i in imgs.values())
            high = sum(i['counts'].get('HIGH', 0) for i in imgs.values())
            worst = sorted(imgs.items(), key=lambda kv: -kv[1]['counts'].get('CRITICAL', 0))[:3]
            lines.append(f"Images ({len(imgs)}): {crit} critical, {high} high")
            if crit:
                lines.append("Meeste critical: " + ', '.join(f"{ref} ({i['counts'].get('CRITICAL', 0)})" for ref, i in worst if i['counts'].get('CRITICAL')))
        return '\n'.join(lines) or 'nog geen scan'
    fields.append(("🛡️ Kwetsbaarheden", safe(cves), False))

    def ssh():
        a = hostinfo.ssh_activity(7)
        if not a.get('available'):
            return a.get('message', '-')
        top = ', '.join(f"{r['ip']} ({r['count']}×)" for r in a['failed_by_ip'][:3])
        return (f"{a['logins_total']} geslaagde logins · {a['failed_total']} mislukte pogingen vanaf {a['failed_ips']} IP's"
                + (f"\nMeeste pogingen: {top}" if top else ''))
    fields.append(("🔒 SSH", safe(ssh), False))

    def alerts():
        sent = store.audit_count('melding', week)
        active = active_alerts()
        return f"{sent} melding(en) verstuurd" + (f" · nu actief: {', '.join(active)}" if active else " · niets actief")
    fields.append(("🔔 Waarschuwingen", safe(alerts), False))

    start = datetime.fromtimestamp(week).strftime('%d/%m')
    end = datetime.fromtimestamp(now).strftime('%d/%m')
    return f"Weekoverzicht {hostinfo.hostname()}", f"Periode {start} – {end}.", fields


def send_weekly(user='systeem'):
    title, message, fields = weekly_summary()
    results = notify.send_sync(title, message, 'default', ['bar_chart'], fields=fields)
    store.audit(user, '', 'weekoverzicht', ','.join(results) or '-', 'ok' if not any(results.values()) else 'fout')
    return results


def _weekly_due(state):
    if config.WEEKLY_SUMMARY in ('off', ''):
        return False
    try:
        day, hm = config.WEEKLY_SUMMARY.split()
        target_day = DAYS.index(day[:3])
    except ValueError:
        return False
    now = datetime.now()
    key = now.strftime('%G-W%V')
    return now.weekday() == target_day and now.strftime('%H:%M') >= hm and state.get('weekly_last') != key


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

_started = False

STATE_FILE = os.path.join(config.DATA_DIR, 'state.json')


def _load_state():
    try:
        with open(STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def _save_state(state):
    try:
        os.makedirs(config.DATA_DIR, exist_ok=True)
        with open(STATE_FILE + '.tmp', 'w') as f:
            json.dump(state, f)
        os.replace(STATE_FILE + '.tmp', STATE_FILE)
    except OSError as e:
        print(f"Status opslaan mislukt: {e}")


def _duration(seconds):
    seconds = int(max(seconds, 0))
    if seconds < 90:
        return f"{seconds} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    if seconds < 172800:
        return f"{seconds // 3600} u {round((seconds % 3600) / 60)} min"
    return f"{round(seconds / 86400, 1)} dagen"


def check_boot():
    """
    Melding 'server weer online' als de host opnieuw is opgestart sinds de vorige keer.
    De boot-tijd komt uit /proc/stat van de host (niet per container), dus een herstart
    van alleen de dashboard-container telt niet als herstart van de server.
    """
    state = _load_state()
    boot = int(psutil.boot_time())
    kernel = os.uname().release
    prev_boot, last_seen, prev_kernel = state.get('boot_time'), state.get('last_seen'), state.get('kernel')

    # Kleine marge: boot_time kan een paar seconden verschuiven (NTP)
    if prev_boot and abs(boot - prev_boot) > 60:
        lines = [f"Opgestart om {datetime.fromtimestamp(boot).strftime('%d/%m %H:%M')}."]
        if last_seen and boot > last_seen:
            lines.append(f"Offline sinds ongeveer {datetime.fromtimestamp(last_seen).strftime('%d/%m %H:%M')} "
                         f"(± {_duration(boot - last_seen)}).")

        # Gepland via het dashboard? Zoek een reboot/shutdown in het audit-log vlak voor het uitvallen
        planned = None
        window_start = (last_seen or boot) - 900
        for row in store.audit_list(100):
            if row['action'] in ('reboot', 'shutdown') and row['result'] == 'gepland' and window_start <= row['ts'] <= boot:
                planned = row
                break
        if planned:
            what = 'herstart' if planned['action'] == 'reboot' else 'afsluiting'
            lines.append(f"Geplande {what} via het dashboard door {planned['user']}.")
        else:
            lines.append("Niet via het dashboard gestart: handmatige herstart, stroomonderbreking of crash?")

        if prev_kernel and prev_kernel != kernel:
            lines.append(f"Nieuwe kernel actief: {prev_kernel} → {kernel}.")
        if hostinfo.reboot_required()['required']:
            lines.append("Let op: er is nog steeds een herstart nodig voor updates.")

        notify.send("Server weer online", "\n".join(lines),
                    'default' if planned else 'high', ['white_check_mark'] if planned else ['warning'])
        store.audit('systeem', '', 'server-online', hostinfo.hostname(),
                    'gepland' if planned else 'onverwacht', ' '.join(lines))

    state.update(boot_time=boot, kernel=kernel, last_seen=int(time.time()))
    _save_state(state)
    return state


def _scheduler():
    cpu = hostinfo.CpuSampler()
    last_net = hostinfo.read_host_net_counters()
    last_time = time.time()
    last_slow = 0          # SMART + back-ups (elke 6 uur)
    last_prune = 0
    last_scan_day = None
    time.sleep(5)

    try:
        state = check_boot()
    except Exception as e:
        print(f"Boot-controle mislukt: {e}")
        state = _load_state()
    sync_last_ok.update(state.get('sync_last_ok', {}))
    last_sync_check = 0
    if not state.get('ssh_last_ts'):
        state['ssh_last_ts'] = time.time()  # eerste start: geen oude SSH-logins melden

    while True:
        loop_start = time.time()
        try:
            now = time.time()
            # Hartslag: laatst gezien, om na een herstart de offline-tijd te kunnen schatten
            state['last_seen'] = int(now)
            state['sync_last_ok'] = sync_last_ok
            _save_state(state)

            # Syncthing elke 5 minuten: de PC staat niet altijd aan, dus vaak kijken
            if now - last_sync_check > 300:
                last_sync_check = now
                try:
                    check_sync()
                except Exception as e:
                    print(f"Syncthing-controle mislukt: {e}")

            try:
                check_ssh(state)
            except Exception as e:
                print(f"SSH-controle mislukt: {e}")

            if _weekly_due(state):
                state['weekly_last'] = datetime.now().strftime('%G-W%V')
                threading.Thread(target=send_weekly, daemon=True).start()

            net = hostinfo.read_host_net_counters()
            dt = max(now - last_time, 1)
            down = max(0, net[0] - last_net[0]) / dt
            up = max(0, net[1] - last_net[1]) / dt
            last_net, last_time = net, now

            temp = hostinfo.read_cpu_temp()
            disk = psutil.disk_usage(hostinfo.host_path('/')).percent
            store.add_metric(now, cpu.sample(), psutil.virtual_memory().percent, temp, down, up, disk)

            check_thresholds(temp)
            check_containers()

            if now - last_slow > 6 * 3600:
                last_slow = now
                check_smart()
                check_backups()

            if now - last_prune > 3600:
                last_prune = now
                store.prune()

            if config.SCAN_SCHEDULE not in ('off', ''):
                today = datetime.now().strftime('%Y-%m-%d')
                if datetime.now().strftime('%H:%M') == config.SCAN_SCHEDULE and last_scan_day != today:
                    last_scan_day = today
                    if start_scan('schedule', kinds=('host', 'images')):
                        store.audit('systeem', '', 'cve-scan', 'host + images', 'gestart', 'geplande scan')
        except Exception as e:
            print(f"Scheduler-fout: {e}")
        time.sleep(max(1, 60 - (time.time() - loop_start)))


def start_scheduler():
    global _started
    if _started or config.DISABLE_SCHEDULER:
        return
    _started = True
    threading.Thread(target=_scheduler, daemon=True, name='scheduler').start()
