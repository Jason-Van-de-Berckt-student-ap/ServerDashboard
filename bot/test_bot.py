"""Zelftest voor /alert en de toestemmingslogica: python test_bot.py"""
import asyncio
import os
import tempfile
from types import SimpleNamespace

os.environ.update(DISCORD_BOT_TOKEN='x', DISCORD_CHANNEL_ID='1', DISCORD_OWNER_IDS='42', CLAUDE_BOT_TOKEN='t' * 32,
                  DASHBOARD_API_TOKEN='d' * 32, RULES_FILE=os.path.join(tempfile.mkdtemp(), 'afspraken.json'))

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import agent  # noqa: E402

real_choose, real_run = agent.choose_channel, agent.run
import bot  # noqa: E402


async def main():
    received = []

    real_on_alert = bot.bot.on_alert

    async def fake_on_alert(alert):
        received.append(alert)
    bot.bot.on_alert = fake_on_alert

    app = web.Application()
    app.router.add_post('/alert', bot.handle_alert)
    async with TestClient(TestServer(app)) as client:
        good = {'Authorization': 'Bearer ' + 't' * 32}
        assert (await client.post('/alert', json={'title': 'x'})).status == 401
        assert (await client.post('/alert', json={'title': 'x'}, headers={'Authorization': 'Bearer fout'})).status == 401
        assert (await client.post('/alert', data='geen json', headers=good)).status == 400
        assert (await client.post('/alert', json={'geen': 'titel'}, headers=good)).status == 400
        assert (await client.post('/alert', json={'title': 'Disk vol'}, headers=good)).status == 202
        await asyncio.sleep(0)
        assert received == [{'title': 'Disk vol'}], received

    # Alles wordt gepost, alleen high/urgent onderzocht
    posted, investigated = [], []

    async def fake_post(alert, _channel):
        posted.append(alert['title'])

    async def fake_say(_text, _channel):
        pass

    async def fake_pick(_alert):
        return 'kanaal'

    async def fake_investigate(alert, _ask):
        investigated.append(alert['title'])
        return 'rapport', 0.01
    real_pick = bot.bot.pick_channel
    bot.bot.post_alert, bot.bot.say, bot.bot.pick_channel = fake_post, fake_say, fake_pick
    real_investigate, agent.investigate = agent.investigate, fake_investigate
    for title, prio in [('Login', 'low'), ('Weekoverzicht', 'default'), ('Disk vol', 'high'), ('Brand', 'urgent')]:
        await real_on_alert({'title': title, 'priority': prio})
    assert posted == ['Login', 'Weekoverzicht', 'Disk vol', 'Brand'], posted
    assert investigated == ['Disk vol', 'Brand'], investigated
    agent.investigate = real_investigate

    # Chat: alleen de eigenaar, alleen in het chatkanaal; sessie blijft tot 'reset'
    said, runs = [], []

    async def capture_say(text, _channel):
        said.append(text)

    async def fake_run(prompt, _ask, reason, resume=None):
        runs.append((prompt, resume))
        return f'antwoord op {prompt}', 0.02, 'sessie-1'

    class Typing:
        async def __aenter__(self):
            pass

        async def __aexit__(self, *_):
            pass

    def msg(text, author=42, channel=5, is_bot=False):
        async def reply(text, mention_author=True):
            said.append(text)
        return SimpleNamespace(content=text, author=SimpleNamespace(id=author, bot=is_bot),
                               channel=SimpleNamespace(id=channel, typing=Typing), reply=reply)
    bot.bot.say, agent.run, bot.bot.chat = capture_say, fake_run, SimpleNamespace(id=5)
    await bot.bot.on_message(msg('hoe gaat het?', author=7))            # geen eigenaar
    await bot.bot.on_message(msg('hoe gaat het?', channel=6))           # ander kanaal
    await bot.bot.on_message(msg('hoe gaat het?', is_bot=True))         # bot
    assert runs == [] and said == []
    await bot.bot.on_message(msg('hoe gaat het?'))
    await bot.bot.on_message(msg('en de schijf?'))
    assert runs == [('hoe gaat het?', None), ('en de schijf?', 'sessie-1')], runs
    await bot.bot.on_message(msg('reset'))
    await bot.bot.on_message(msg('nieuw'))
    assert runs[-1] == ('nieuw', None) and said[0].startswith('antwoord op hoe gaat het?'), (runs, said)
    agent.run = real_run

    # Kanaal kiezen: hergebruiken, aanmaken in de categorie, maximum en terugval
    class Guild:
        text_channels = []

        async def create_text_channel(self, name, category=None, reason=None):
            channel = SimpleNamespace(name=name, category=category, id=100 + len(self.text_channels))
            self.text_channels.append(channel)
            return channel
    guild = Guild()
    home = SimpleNamespace(name='meldingen', category='cat', guild=guild, id=1)
    guild.text_channels += [home, SimpleNamespace(name='elders', category='andere', id=2)]
    choices = []

    async def fake_choose(alert, existing):
        choices.append((alert['title'], existing))
        if alert['title'] == 'Kapot':
            raise ValueError('ongeldig')
        return 'opslag'

    async def fake_home():
        return home
    agent.choose_channel, bot.bot.home_channel = fake_choose, fake_home
    bot.bot.get_channel = lambda i: next((c for c in guild.text_channels if c.id == i), None)
    assert (await real_pick({'title': 'Disk vol'})).name == 'opslag'
    assert choices == [('Disk vol', [])], choices                     # zonder standaardkanaal; 'elders' = andere categorie
    assert (await real_pick({'title': 'SMART'})).name == 'opslag'     # bestaand kanaal hergebruikt
    assert [c.name for c in guild.text_channels].count('opslag') == 1
    assert (await real_pick({'title': 'Kapot'})) is home              # Claude faalt -> standaardkanaal

    async def choose_home(_alert, _existing):
        return 'meldingen'
    agent.choose_channel = choose_home
    assert (await real_pick({'title': 'X'})) is home                  # naam van het standaardkanaal: geen kopie
    assert [c.name for c in guild.text_channels].count('meldingen') == 1
    bot.MAX_CHANNELS = 1  # alleen onderwerpkanalen tellen mee (opslag)
    count = len(guild.text_channels)

    async def choose_new(_alert, _existing):
        return 'nieuw'
    agent.choose_channel = choose_new
    assert (await real_pick({'title': 'Temp'})) is home               # maximum bereikt
    assert len(guild.text_channels) == count

    # Naam van Claude wordt gecontroleerd
    def result(text):
        m = agent.ResultMessage.__new__(agent.ResultMessage)
        m.result = text
        return m

    for answer, expected in [('#Opslag\n', 'opslag'), ('rm -rf /', None), ('a' * 40, None), ('', None)]:
        async def one(prompt, options, answer=answer):
            assert options.tools == [] and options.max_turns == 1
            yield result(answer)
        agent.query = one
        try:
            got = await real_choose({'title': 'x'}, [])
        except ValueError:
            got = None
        assert got == expected, (answer, got)

    # Toestemming: acties vragen het de eigenaar, al het andere wordt geweigerd zonder te vragen
    captured, asked = {}, []

    async def fake_query(prompt, options):
        captured['options'] = options
        return
        yield
    agent.query = fake_query
    answer = True

    async def ask(question, detail=''):
        asked.append(question)
        return answer
    await agent.investigate({'title': 'Disk vol'}, ask)
    opts = captured['options']
    assert opts.tools == [] and opts.setting_sources == [] and opts.resume is None
    assert not any('action' in t for t in opts.allowed_tools), opts.allowed_tools
    action = ('mcp__dashboard__container_action', {'container': 'web', 'action': 'restart'})
    assert (await opts.can_use_tool(*action, None)).behavior == 'allow'
    answer = False
    assert (await opts.can_use_tool(*action, None)).behavior == 'deny'
    assert (await opts.can_use_tool('Bash', {'command': 'rm -rf /'}, None)).behavior == 'deny'
    assert asked == ['Claude wil: Container web: restart'] * 2, asked

    # Afspraken: bewaren, tonen, verwijderen, grenzen; wijzigen gaat langs de knoppen
    async def call(t, args):
        return (await t.handler(args))['content'][0]['text']
    assert await call(agent.list_rules, {}) == '(geen)'
    assert await call(agent.add_rule, {'rule': '  SSH-logins vanaf 192.168.16.2:\n kanaal jenkins-builds '}) == 'Bewaard als afspraak 1.'
    assert (await agent.add_rule.handler({'rule': 'x' * 301}))['is_error']
    assert agent.load_rules() == ['SSH-logins vanaf 192.168.16.2: kanaal jenkins-builds']
    assert '1. SSH-logins vanaf 192.168.16.2' in agent.rules_text()
    asked.clear()
    answer = True
    allowed = await opts.can_use_tool('mcp__dashboard__add_rule', {'rule': 'iets'}, None)
    assert allowed.behavior == 'allow' and asked == ['Claude wil: Afspraak bewaren: iets'], asked
    assert 'mcp__dashboard__list_rules' in opts.allowed_tools and 'mcp__dashboard__add_rule' not in opts.allowed_tools

    seen = {}

    async def spy(prompt, options):
        seen['system'] = options.system_prompt
        yield result('jenkins-builds')
    agent.query = spy
    assert await real_choose({'title': 'SSH-login'}, []) == 'jenkins-builds'
    assert '192.168.16.2' in seen['system']
    assert await call(agent.remove_rule, {'number': 2}) == 'Onbekend nummer.'
    assert (await call(agent.remove_rule, {'number': 1})).startswith('Verwijderd')
    assert agent.load_rules() == []
    print('ok')


asyncio.run(main())
