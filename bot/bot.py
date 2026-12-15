"""
Claude-bot voor Discord: ontvangt meldingen van het dashboard (POST /alert), laat Claude ze
onderzoeken (agent.py) en vraagt toestemming voor acties via knoppen. Draait als aparte, niet-privileged container (zie docker-compose.yml).
"""
import asyncio
import hmac
import os

import discord
from aiohttp import web

import agent

DISCORD_BOT_TOKEN = os.environ['DISCORD_BOT_TOKEN']
CHANNEL_ID = int(os.environ['DISCORD_CHANNEL_ID'])
# Alleen deze Discord-gebruikers mogen op Toestaan/Weigeren klikken
OWNER_IDS = {int(x) for x in os.environ['DISCORD_OWNER_IDS'].split(',') if x.strip()}
ALERT_TOKEN = os.environ['CLAUDE_BOT_TOKEN']
ASK_TIMEOUT = int(os.environ.get('ASK_TIMEOUT', '1800'))  # seconden; daarna = geweigerd
CHAT_CHANNEL = 'claude-chat'  # hier antwoordt Claude op berichten van de eigenaar
MAX_CHANNELS = 12  # zoveel kanalen mag Claude in de categorie hebben; daarna gaat alles naar DISCORD_CHANNEL_ID

if not OWNER_IDS or len(ALERT_TOKEN) < 32:
    raise RuntimeError("DISCORD_OWNER_IDS mag niet leeg zijn en CLAUDE_BOT_TOKEN moet minstens 32 tekens hebben")


class Permission(discord.ui.View):
    def __init__(self):
        super().__init__(timeout=ASK_TIMEOUT)
        self.result = asyncio.get_running_loop().create_future()
        self.message = None

    async def interaction_check(self, interaction):
        if interaction.user.id in OWNER_IDS:
            return True
        await interaction.response.send_message("Jij mag dit niet beslissen.", ephemeral=True)
        return False

    async def _decide(self, interaction, allowed):
        if self.result.done():
            return
        self.result.set_result(allowed)
        for item in self.children:
            item.disabled = True
        label = '✅ Toegestaan' if allowed else '⛔ Geweigerd'
        await interaction.response.edit_message(content=f"{label} door {interaction.user.mention}", view=self)
        self.stop()

    @discord.ui.button(label='Toestaan', style=discord.ButtonStyle.success)
    async def allow(self, interaction, _button):
        await self._decide(interaction, True)

    @discord.ui.button(label='Weigeren', style=discord.ButtonStyle.danger)
    async def deny(self, interaction, _button):
        await self._decide(interaction, False)

    async def on_timeout(self):
        if not self.result.done():
            self.result.set_result(False)
            if self.message:
                await self.message.edit(content="⌛ Verlopen (geweigerd)", view=None)


class Bot(discord.Client):
    def __init__(self):
        intents = discord.Intents.default()
        intents.message_content = True  # privileged intent: aanzetten in de Developer Portal
        super().__init__(intents=intents)
        self.tasks = set()  # referenties bewaren, anders kan asyncio lopende taken opruimen
        self.busy = asyncio.Lock()  # één onderzoek tegelijk (kosten, en geen botsende acties)
        self.channel_lock = asyncio.Lock()  # voorkomt dat twee meldingen hetzelfde kanaal tegelijk aanmaken
        self.channel_for_title = {}  # zelfde titel -> zelfde kanaal, zonder Claude opnieuw te vragen
        self.chat = None             # het chatkanaal (na on_ready)
        self.chat_busy = asyncio.Lock()  # los van meldingen: een wachtende knop blokkeert de chat niet
        self.chat_session = None     # sessie-id, zodat Claude het gesprek onthoudt tot 'reset'

    async def setup_hook(self):
        app = web.Application()
        app.router.add_post('/alert', handle_alert)
        runner = web.AppRunner(app)
        await runner.setup()
        await web.TCPSite(runner, '0.0.0.0', 8080).start()

    async def home_channel(self):
        await self.wait_until_ready()
        return self.get_channel(CHANNEL_ID) or await self.fetch_channel(CHANNEL_ID)

    async def pick_channel(self, alert):
        """Kanaal dat Claude kiest; nieuw kanaal komt in de categorie van DISCORD_CHANNEL_ID."""
        home = await self.home_channel()
        async with self.channel_lock:
            cached = self.get_channel(self.channel_for_title.get(alert['title'], 0))
            if cached:
                return cached
            existing = [c for c in home.guild.text_channels if c.category == home.category and c.name != CHAT_CHANNEL]
            try:
                name = await agent.choose_channel(alert, [c.name for c in existing])
            except Exception as e:
                print(f"Kanaal kiezen mislukt: {e!r}")
                return home
            channel = discord.utils.get(existing, name=name)
            if channel is None:
                if len(existing) >= MAX_CHANNELS:
                    return home
                channel = await home.guild.create_text_channel(name, category=home.category,
                                                               reason="Home Agent: nieuw meldingenkanaal")
            self.channel_for_title[alert['title']] = channel.id
            return channel

    async def on_ready(self):
        home = await self.home_channel()
        self.chat = discord.utils.get(home.guild.text_channels, name=CHAT_CHANNEL, category=home.category) or \
            await home.guild.create_text_channel(CHAT_CHANNEL, category=home.category,
                                                 topic="Praat met Claude over de server. Typ 'reset' voor een nieuw gesprek.")

    async def on_message(self, message):
        if message.author.bot or message.author.id not in OWNER_IDS or not self.chat or \
                message.channel.id != self.chat.id or not message.content.strip():
            return
        if message.content.strip().lower() == 'reset':
            self.chat_session = None
            await message.reply("Nieuw gesprek gestart.", mention_author=False)
            return
        async with self.chat_busy, message.channel.typing():
            try:
                answer, cost, self.chat_session = await agent.run(
                    message.content, lambda question, detail='': self.ask_permission(question, detail, message.channel),
                    "Vanuit de chat", self.chat_session)
            except Exception as e:
                print(f"Chat mislukt: {e!r}")
                self.chat_session = None  # bv. sessie weg na herstart container: volgende keer vers beginnen
                answer, cost = f"❌ Mislukt: {type(e).__name__}: {str(e)[:500]}", None
        footer = f"\n\n-# kosten: ${cost:.3f}" if cost is not None else ''
        await self.say(answer + footer, message.channel)

    async def ask_permission(self, question, detail='', channel=None):
        """Vraagt toestemming in Discord. False bij Weigeren of na ASK_TIMEOUT (fail closed)."""
        view = Permission()
        channel = channel or await self.home_channel()
        view.message = await channel.send(
            embed=discord.Embed(title=question[:256], description=detail[:4000], color=0xF97316),
            view=view, allowed_mentions=discord.AllowedMentions.none())
        return await view.result

    async def say(self, text, channel):
        for i in range(0, len(text), 1900):  # Discord-limiet is 2000 tekens per bericht
            await channel.send(text[i:i + 1900], allowed_mentions=discord.AllowedMentions.none())

    async def post_alert(self, alert, channel):
        """De melding zelf, zoals de Discord-webhook van het dashboard hem toonde."""
        embed = alert.get('embed')
        embed = discord.Embed.from_dict(embed) if isinstance(embed, dict) else \
            discord.Embed(title=str(alert['title'])[:256], description=str(alert.get('message', ''))[:4000])
        urgent = alert.get('priority') in ('high', 'urgent')
        await channel.send(content=' '.join(f'<@{i}>' for i in OWNER_IDS) if urgent else None, embed=embed,
                           allowed_mentions=discord.AllowedMentions(everyone=False, roles=False, users=True))

    async def on_alert(self, alert):
        channel = await self.pick_channel(alert)
        await self.post_alert(alert, channel)
        if alert.get('priority') not in ('high', 'urgent'):
            return  # logins, "Opgelost", weekoverzicht e.d.: alleen tonen
        async with self.busy:
            await self.say(f"🔎 Claude onderzoekt: **{alert['title']}**", channel)
            try:
                report, cost = await agent.investigate(
                    alert, lambda question, detail='': self.ask_permission(question, detail, channel))
            except Exception as e:
                print(f"Onderzoek mislukt: {e!r}")
                await self.say(f"❌ Onderzoek mislukt: {type(e).__name__}: {str(e)[:500]}", channel)
                return
            footer = f"\n\n-# kosten: ${cost:.3f}" if cost is not None else ''
            await self.say(f"🧠 **{alert['title']}**\n\n{report}{footer}", channel)


bot = Bot()


async def handle_alert(request):
    auth = request.headers.get('Authorization', '')
    if not hmac.compare_digest(auth.encode(), f'Bearer {ALERT_TOKEN}'.encode()):
        return web.Response(status=401)
    try:
        alert = await request.json()
        str(alert['title'])
    except (ValueError, KeyError, TypeError):
        return web.Response(status=400)
    # Meteen antwoorden: het dashboard wacht niet op een klik
    task = asyncio.create_task(bot.on_alert(alert))
    bot.tasks.add(task)
    task.add_done_callback(bot.tasks.discard)
    return web.Response(status=202)


if __name__ == '__main__':
    bot.run(DISCORD_BOT_TOKEN)
