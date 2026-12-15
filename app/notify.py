"""Pushmeldingen via ntfy, Discord en/of Telegram (alles optioneel)."""
import os
import socket
import threading
from datetime import datetime, timezone
from urllib.parse import urlparse

import requests

import config

# ntfy-tags (emoji-shortcodes) -> emoji, voor Discord en Telegram
EMOJI = {
    'warning': '⚠️', 'whale': '🐳', 'repeat': '🔁', 'thermometer': '🌡️',
    'floppy_disk': '💾', 'rotating_light': '🚨', 'package': '📦', 'shield': '🛡️',
    'white_check_mark': '✅', 'key': '🔑', 'no_entry': '⛔', 'bell': '🔔',
    'bar_chart': '📊', 'lock': '🔒', 'broom': '🧹',
}

# Embed-kleur per prioriteit
DISCORD_COLORS = {
    'low': 0x22C55E,      # groen (o.a. "opgelost")
    'default': 0x3B82F6,  # blauw
    'high': 0xF97316,     # oranje
    'urgent': 0xEF4444,   # rood
}

PRIORITY_LABELS = {'low': 'Laag', 'default': 'Normaal', 'high': 'Hoog', 'urgent': 'Urgent'}


def _hostname():
    try:
        with open(os.path.join(config.HOST_ROOT, 'etc/hostname')) as f:
            return f.read().strip()
    except OSError:
        return socket.gethostname()


def _emoji(tags):
    return next((EMOJI[t] for t in (tags or []) if t in EMOJI), '')


def channels():
    """Welke kanalen zijn ingesteld?"""
    result = []
    if config.NTFY_URL:
        result.append('ntfy')
    if config.DISCORD_WEBHOOK_URL:
        result.append('discord')
    if config.TELEGRAM_BOT_TOKEN and config.TELEGRAM_CHAT_ID:
        result.append('telegram')
    if config.CLAUDE_BOT_URL and config.CLAUDE_BOT_TOKEN:
        result.append('claude')
    return result


def _as_text(message, fields):
    """Velden als tekstregels (voor kanalen zonder embeds)."""
    if not fields:
        return message
    return message + ''.join(f"\n\n{name}\n{value}" for name, value, *_ in fields)


def _send_ntfy(title, message, priority, tags, fields=None):
    message = _as_text(message, fields)
    # JSON-publicatie zodat titels met accenten/emoji geen header-problemen geven
    url = urlparse(config.NTFY_URL)
    topic = url.path.strip('/').split('/')[-1]
    base = f"{url.scheme}://{url.netloc}"
    headers = {'Authorization': f'Bearer {config.NTFY_TOKEN}'} if config.NTFY_TOKEN else {}
    prio = {'low': 2, 'default': 3, 'high': 4, 'urgent': 5}.get(priority, 3)
    requests.post(base, json={
        'topic': topic, 'title': title, 'message': message,
        'priority': prio, 'tags': tags or [],
    }, headers=headers, timeout=10).raise_for_status()


def _discord_embed(title, message, priority, tags, fields=None):
    emoji = _emoji(tags)
    return {
        'title': f"{emoji} {title}".strip()[:256],
        'description': message[:4000],
        'color': DISCORD_COLORS.get(priority, DISCORD_COLORS['default']),
        'fields': ([{'name': str(f[0])[:256], 'value': (str(f[1]) or '-')[:1024], 'inline': bool(f[2]) if len(f) > 2 else False}
                    for f in fields[:24]] if fields else
                   [{'name': 'Prioriteit', 'value': PRIORITY_LABELS.get(priority, priority), 'inline': True}]),
        'footer': {'text': f"Server Dashboard · {_hostname()}"},
        'timestamp': datetime.now(timezone.utc).isoformat(),
    }


def _send_discord(title, message, priority, tags, fields=None):
    embed = _discord_embed(title, message, priority, tags, fields)
    payload = {'embeds': [embed], 'allowed_mentions': {'parse': []}}  # nooit @everyone e.d. pingen
    if config.DISCORD_PING and priority in ('high', 'urgent'):
        payload['content'] = config.DISCORD_PING
        payload['allowed_mentions'] = {'parse': ['users', 'roles', 'everyone']}
    requests.post(config.DISCORD_WEBHOOK_URL, json=payload, timeout=10).raise_for_status()


def _send_telegram(title, message, priority, tags, fields=None):
    message = _as_text(message, fields)
    requests.post(
        f"https://api.telegram.org/bot{config.TELEGRAM_BOT_TOKEN}/sendMessage",
        json={'chat_id': config.TELEGRAM_CHAT_ID, 'text': f"{_emoji(tags)} {title}".strip() + f"\n{message}"[:4000]},
        timeout=10,
    ).raise_for_status()


def _send_claude(title, message, priority, tags, fields=None):
    # Alles gaat naar de bot (die post de embed); alleen high/urgent laat hij Claude onderzoeken
    requests.post(config.CLAUDE_BOT_URL, json={
        'title': title, 'message': _as_text(message, fields), 'priority': priority,
        'tags': tags or [], 'host': _hostname(), 'embed': _discord_embed(title, message, priority, tags, fields),
    }, headers={'Authorization': f'Bearer {config.CLAUDE_BOT_TOKEN}'}, timeout=10).raise_for_status()


SENDERS = {'ntfy': _send_ntfy, 'discord': _send_discord, 'telegram': _send_telegram, 'claude': _send_claude}


def send_sync(title, message, priority='default', tags=None, fields=None):
    """
    Verstuurt naar alle kanalen; geeft {kanaal: None | foutmelding} terug.
    fields: optioneel [(naam, waarde, inline?)] -> Discord-embedvelden, elders tekstregels.
    """
    results = {}
    for name in channels():
        try:
            SENDERS[name](title, message, priority, tags, fields)
            results[name] = None
        except Exception as e:
            # Geen URL/token in de foutmelding loggen
            results[name] = type(e).__name__
            print(f"Melding via {name} mislukt: {type(e).__name__}")
    return results


def send(title, message, priority='default', tags=None, fields=None):
    """Niet-blokkerend versturen (in een achtergrondthread)."""
    if channels():
        threading.Thread(target=send_sync, args=(title, message, priority, tags, fields), daemon=True).start()
