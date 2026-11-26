"""Voice creator cleanup against a fake bot cache (no Discord connection)."""

from types import SimpleNamespace

from megling.cogs.voice import Voice


class FakeChannel:
    def __init__(self, channel_id, members=()):
        self.id = channel_id
        self.members = list(members)
        self.deleted = False

    async def delete(self, reason=None):
        self.deleted = True


def fake_bot(guilds):
    return SimpleNamespace(get_guild=lambda guild_id: guilds.get(guild_id))


def fake_guild(*channels, unavailable=False):
    by_id = {channel.id: channel for channel in channels}
    return SimpleNamespace(unavailable=unavailable, get_channel=by_id.get)


def make_cog(bot, db):
    cog = Voice.__new__(Voice)  # skip __init__: no task loop, no real bot
    cog.bot, cog.db = bot, db
    return cog


async def test_cleanup_forgets_deleted_lobbies(voice_db):
    await voice_db.set_lobby(1, 100)  # lobby still exists
    await voice_db.set_lobby(2, 200)  # lobby deleted while the bot was offline
    await voice_db.set_lobby(3, 300)  # bot no longer in that server
    await voice_db.set_lobby(4, 400)  # server temporarily unavailable: keep
    bot = fake_bot(
        {
            1: fake_guild(FakeChannel(100)),
            2: fake_guild(),
            4: fake_guild(unavailable=True),
        }
    )
    lobbies, channels = await make_cog(bot, voice_db).cleanup_stale_data()
    assert (lobbies, channels) == (2, 0)
    assert sorted(row["guildID"] for row in await voice_db.all_lobbies()) == [1, 4]


async def test_cleanup_temp_channels(voice_db):
    busy, empty = FakeChannel(10, members=["someone"]), FakeChannel(11)
    await voice_db.add_temp_channel(10, 1, 99)
    await voice_db.add_temp_channel(11, 1, 99)
    await voice_db.add_temp_channel(12, 1, 99)  # already deleted on Discord
    bot = fake_bot({1: fake_guild(busy, empty)})
    assert await make_cog(bot, voice_db).cleanup_stale_data() == (0, 2)
    assert empty.deleted and not busy.deleted
    assert [row["channelID"] for row in await voice_db.all_temp_channels()] == [10]
