"""Zelftest voor /alert en de toestemmingslogica: python test_bot.py"""
import asyncio
import os
from types import SimpleNamespace

os.environ.update(DISCORD_BOT_TOKEN='x', DISCORD_CHANNEL_ID='1', DISCORD_OWNER_IDS='42', CLAUDE_BOT_TOKEN='t' * 32,
                  DASHBOARD_API_TOKEN='d' * 32)

from aiohttp import web  # noqa: E402
from aiohttp.test_utils import TestClient, TestServer  # noqa: E402

import agent  # noqa: E402

real_choose = agent.choose_channel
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

    # Kanaal kiezen: hergebruiken, aanmaken in de categorie, cache per titel, maximum en terugval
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
    assert choices == [('Disk vol', ['meldingen'])], choices          # 'elders' zit in een andere categorie
    assert (await real_pick({'title': 'Disk vol'})).name == 'opslag'  # uit de cache
    assert (await real_pick({'title': 'SMART'})).name == 'opslag'     # bestaand kanaal hergebruikt
    assert len(choices) == 2 and [c.name for c in guild.text_channels].count('opslag') == 1
    assert (await real_pick({'title': 'Kapot'})) is home              # Claude faalt -> standaardkanaal
    bot.MAX_CHANNELS = 2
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
    assert opts.tools == [] and opts.setting_sources == []
    assert not any('action' in t for t in opts.allowed_tools), opts.allowed_tools
    action = ('mcp__dashboard__container_action', {'container': 'web', 'action': 'restart'})
    assert (await opts.can_use_tool(*action, None)).behavior == 'allow'
    answer = False
    assert (await opts.can_use_tool(*action, None)).behavior == 'deny'
    assert (await opts.can_use_tool('Bash', {'command': 'rm -rf /'}, None)).behavior == 'deny'
    assert asked == ['Claude wil: Container web: restart'] * 2, asked
    print('ok')


asyncio.run(main())
