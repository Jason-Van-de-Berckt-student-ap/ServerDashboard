"""SQLite-opslag voor metrics-historie en het audit-log."""
import os
import sqlite3
import threading
import time
from contextlib import closing

from config import DATA_DIR, DB_FILE, HISTORY_DAYS

_lock = threading.Lock()

# range -> (periode in seconden, bucketgrootte in seconden)
RANGES = {
    '1h': (3600, 60),
    '24h': (86400, 300),
    '7d': (7 * 86400, 1800),
}


def _connect():
    conn = sqlite3.connect(DB_FILE, timeout=10)
    conn.row_factory = sqlite3.Row
    return conn


def init():
    os.makedirs(DATA_DIR, exist_ok=True)
    with _lock, closing(_connect()) as conn, conn:
        conn.execute('PRAGMA journal_mode=WAL')
        conn.executescript('''
            CREATE TABLE IF NOT EXISTS metrics (
                ts INTEGER PRIMARY KEY,
                cpu REAL, mem REAL, temp REAL,
                net_down REAL, net_up REAL, disk REAL
            );
            CREATE TABLE IF NOT EXISTS audit (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                ts INTEGER NOT NULL,
                user TEXT, ip TEXT, action TEXT, target TEXT, result TEXT, detail TEXT
            );
            CREATE INDEX IF NOT EXISTS audit_ts ON audit(ts);
            CREATE TABLE IF NOT EXISTS links (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                name TEXT NOT NULL, url TEXT NOT NULL, icon TEXT, description TEXT,
                check_enabled INTEGER NOT NULL DEFAULT 1, verify_tls INTEGER NOT NULL DEFAULT 1,
                position INTEGER NOT NULL DEFAULT 0
            );
        ''')


def add_metric(ts, cpu, mem, temp, net_down, net_up, disk):
    with _lock, closing(_connect()) as conn, conn:
        conn.execute(
            'INSERT OR REPLACE INTO metrics VALUES (?, ?, ?, ?, ?, ?, ?)',
            (int(ts), cpu, mem, temp, net_down, net_up, disk),
        )


def prune():
    cutoff = int(time.time()) - HISTORY_DAYS * 86400
    with _lock, closing(_connect()) as conn, conn:
        conn.execute('DELETE FROM metrics WHERE ts < ?', (cutoff,))
        # Audit-log 1 jaar bewaren
        conn.execute('DELETE FROM audit WHERE ts < ?', (int(time.time()) - 365 * 86400,))


def history(range_key):
    period, bucket = RANGES.get(range_key, RANGES['24h'])
    since = int(time.time()) - period
    with _lock, closing(_connect()) as conn:
        rows = conn.execute('''
            SELECT (ts / :b) * :b AS t,
                   AVG(cpu) AS cpu, AVG(mem) AS mem, AVG(temp) AS temp,
                   AVG(net_down) AS net_down, AVG(net_up) AS net_up, AVG(disk) AS disk
            FROM metrics WHERE ts >= :since
            GROUP BY t ORDER BY t
        ''', {'b': bucket, 'since': since}).fetchall()
    return {'range': range_key, 'bucket': bucket, 'points': [dict(r) for r in rows]}


def metric_stats(since):
    """Gemiddelde en maximum per metric sinds een unix-tijdstip (voor het weekoverzicht)."""
    with _lock, closing(_connect()) as conn:
        row = conn.execute('''
            SELECT COUNT(*) AS n, AVG(cpu) AS cpu_avg, MAX(cpu) AS cpu_max, AVG(mem) AS mem_avg, MAX(mem) AS mem_max,
                   AVG(temp) AS temp_avg, MAX(temp) AS temp_max, SUM(net_down) * 60 AS down_bytes, SUM(net_up) * 60 AS up_bytes
            FROM metrics WHERE ts >= ?''', (int(since),)).fetchone()
    return dict(row)


def audit_count(action, since, result=None):
    with _lock, closing(_connect()) as conn:
        q = 'SELECT COUNT(*) FROM audit WHERE action = ? AND ts >= ?' + (' AND result = ?' if result else '')
        return conn.execute(q, (action, int(since), *([result] if result else []))).fetchone()[0]


def audit(user, ip, action, target='', result='ok', detail=''):
    try:
        with _lock, closing(_connect()) as conn, conn:
            conn.execute(
                'INSERT INTO audit (ts, user, ip, action, target, result, detail) VALUES (?, ?, ?, ?, ?, ?, ?)',
                (int(time.time()), user or '', ip or '', action, target or '', result, (detail or '')[:500]),
            )
    except sqlite3.Error as e:
        # Audit mag de actie zelf nooit laten mislukken
        print(f"Audit-log schrijven mislukt: {e}")


# --- Dienstenlinks ----------------------------------------------------------

LINK_FIELDS = ('name', 'url', 'icon', 'description', 'check_enabled', 'verify_tls')


def links_list():
    with _lock, closing(_connect()) as conn:
        return [dict(r) for r in conn.execute('SELECT * FROM links ORDER BY position, id').fetchall()]


def link_get(link_id):
    with _lock, closing(_connect()) as conn:
        r = conn.execute('SELECT * FROM links WHERE id = ?', (link_id,)).fetchone()
    return dict(r) if r else None


def link_create(data):
    with _lock, closing(_connect()) as conn, conn:
        pos = conn.execute('SELECT COALESCE(MAX(position), -1) + 1 FROM links').fetchone()[0]
        cur = conn.execute(f"INSERT INTO links ({', '.join(LINK_FIELDS)}, position) VALUES ({', '.join('?' * len(LINK_FIELDS))}, ?)",
                           (*[data[k] for k in LINK_FIELDS], pos))
        return cur.lastrowid


def link_update(link_id, data):
    with _lock, closing(_connect()) as conn, conn:
        conn.execute(f"UPDATE links SET {', '.join(f'{k} = ?' for k in LINK_FIELDS)} WHERE id = ?",
                     (*[data[k] for k in LINK_FIELDS], link_id))


def link_delete(link_id):
    with _lock, closing(_connect()) as conn, conn:
        conn.execute('DELETE FROM links WHERE id = ?', (link_id,))


def link_move(link_id, direction):
    """Wissel van plaats met de vorige/volgende link."""
    with _lock, closing(_connect()) as conn, conn:
        ids = [r[0] for r in conn.execute('SELECT id FROM links ORDER BY position, id')]
        if link_id not in ids:
            return
        i = ids.index(link_id)
        j = i - 1 if direction == 'up' else i + 1
        if 0 <= j < len(ids):
            ids[i], ids[j] = ids[j], ids[i]
        for pos, lid in enumerate(ids):
            conn.execute('UPDATE links SET position = ? WHERE id = ?', (pos, lid))


def audit_list(limit=200):
    with _lock, closing(_connect()) as conn:
        rows = conn.execute('SELECT * FROM audit ORDER BY id DESC LIMIT ?', (limit,)).fetchall()
    return [dict(r) for r in rows]
