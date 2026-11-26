"""A fake bot and guild for the web panel tests (API and browser)."""

from contextlib import asynccontextmanager
from types import SimpleNamespace

from aiohttp.test_utils import TestClient, TestServer

from megling.web.raid_api import RaidAPI
from megling.web.server import WebPanel

SECRET = b"test-secret"
GUILD, LEADER, OTHER = 1, 10, 20


class FakeEmoji:
    def __init__(self, name, emoji_id, available=True):
        self.name, self.id, self.available = name, emoji_id, available
        self.url = f"https://cdn.discordapp.com/emojis/{emoji_id}.png"

    def __str__(self):
        return f"<:{self.name}:{self.id}>"


EMOJI = FakeEmoji("tank", 111111111111111111)
UNAVAILABLE_EMOJI = FakeEmoji("lost", 222222222222222222, available=False)  # boost lost
BOT_EMOJI = FakeEmoji("megling", 333333333333333333)


def fake_member(user_id, guild, staff=False):
    return SimpleNamespace(
        id=user_id,
        guild=guild,
        display_name=f"user{user_id}",
        display_avatar=SimpleNamespace(url="https://cdn/avatar.png"),
        guild_permissions=SimpleNamespace(manage_guild=staff),
    )


class FakeCog:
    """Records the Discord side effects instead of touching Discord."""

    def __init__(self, db, app_emojis=()):
        self.db = db
        self.bot = SimpleNamespace(app_emojis=list(app_emojis))
        self.calls = []

    async def refresh(self, raid_id):
        self.calls.append(("refresh", raid_id))

    async def reschedule(self, raid_id, title=None, starts_at=None):
        await self.db.update_raid(raid_id, title=title, starts_at=starts_at)
        self.calls.append(("reschedule", raid_id))

    async def start_raid(self, raid_id):
        await self.db.mark_started(raid_id)
        self.calls.append(("start", raid_id))

    async def cancel_raid(self, raid_id):
        await self.db.delete_raid(raid_id)
        self.calls.append(("cancel", raid_id))


@asynccontextmanager
async def open_panel(raid_db, monkeypatch):
    """The real web panel (aiohttp on a free local port) over a fake guild."""
    monkeypatch.setenv("WEB_SECRET", SECRET.decode())
    guild = SimpleNamespace(id=GUILD, name="Test guild", emojis=[EMOJI, UNAVAILABLE_EMOJI])
    members = {LEADER: fake_member(LEADER, guild), OTHER: fake_member(OTHER, guild)}
    guild.get_member = members.get
    allowed = {LEADER, OTHER}
    bot = SimpleNamespace(get_guild=lambda guild_id: guild if guild_id == GUILD else None)

    async def authorize(member):
        return member.id in allowed

    web = WebPanel(bot, authorize)
    cog = FakeCog(raid_db, app_emojis=[BOT_EMOJI])
    web.add_routes(RaidAPI(cog).routes())
    client = TestClient(TestServer(web.app))
    await client.start_server()
    yield SimpleNamespace(client=client, web=web, cog=cog, members=members, allowed=allowed)
    await client.close()


async def login(panel, user_id):
    response = await panel.client.get(
        panel.web.login_url(panel.members[user_id]).split(panel.web.public_url)[1],
        allow_redirects=False,
    )
    assert response.status == 302
    assert "HttpOnly" in response.headers["Set-Cookie"]
