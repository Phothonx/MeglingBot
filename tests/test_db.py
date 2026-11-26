"""Database managers against throwaway SQLite files (see conftest.py)."""

import asyncio
import time
from datetime import datetime, timedelta

import aiosqlite
import pytest

from megling.db.raid import ABSENT, IN_ROLE, UNASSIGNED, RaidDB
from megling.db.settings import BANKER, RAID_LEADER, SettingsDB

GUILD, ALICE, BOB, BANKER_ID = 1, 10, 20, 99

# -- Balances ---------------------------------------------------------------------------


async def test_adjust_and_log(balance_db):
    assert await balance_db.adjust(GUILD, ALICE, 500, BANKER_ID, "salary") == 500
    assert await balance_db.adjust(GUILD, ALICE, -800, BANKER_ID) == -300  # debt allowed
    log = await balance_db.get_log(GUILD, ALICE)
    assert [row["delta"] for row in log] == [-800, 500]
    assert log[1]["reason"] == "salary"


async def test_update_without_change_writes_nothing(balance_db):
    assert await balance_db.update(GUILD, ALICE, lambda current: current, BANKER_ID) == (0, 0)
    assert await balance_db.get_log(GUILD) == []


async def test_balances_are_per_guild(balance_db):
    await balance_db.adjust(GUILD, ALICE, 100, BANKER_ID)
    assert await balance_db.get_balance(GUILD + 1, ALICE) == 0


async def test_transfer(balance_db):
    await balance_db.adjust(GUILD, ALICE, 100, BANKER_ID)
    assert await balance_db.transfer(GUILD, ALICE, BOB, 60)
    assert await balance_db.get_balance(GUILD, ALICE) == 40
    assert await balance_db.get_balance(GUILD, BOB) == 60
    assert not await balance_db.transfer(GUILD, ALICE, BOB, 41)  # insufficient funds
    assert await balance_db.get_balance(GUILD, ALICE) == 40


async def test_concurrent_transfers_cannot_double_spend(balance_db):
    await balance_db.adjust(GUILD, ALICE, 100, BANKER_ID)
    results = await asyncio.gather(*(balance_db.transfer(GUILD, ALICE, BOB, 100) for _ in range(5)))
    assert results.count(True) == 1
    assert await balance_db.get_balance(GUILD, ALICE) == 0
    assert await balance_db.get_balance(GUILD, BOB) == 100


async def test_concurrent_adjusts_lose_no_update(balance_db):
    await asyncio.gather(*(balance_db.adjust(GUILD, ALICE, 1, BANKER_ID) for _ in range(20)))
    assert await balance_db.get_balance(GUILD, ALICE) == 20


async def test_top_and_bottom(balance_db):
    await balance_db.adjust(GUILD, ALICE, 300, BANKER_ID)
    await balance_db.adjust(GUILD, BOB, -50, BANKER_ID)
    assert [row["userID"] for row in await balance_db.top(GUILD)] == [ALICE]
    assert [row["userID"] for row in await balance_db.bottom(GUILD)] == [BOB]


# -- Raids ------------------------------------------------------------------------------


async def make_raid(raid_db, slots=2, starts_in=timedelta(hours=2)):
    """A raid with one Tank role; returns (raid id, Tank role id)."""
    template = await raid_db.save_template(ALICE, "mc", "d", "", "", [("Tank", "🛡️", slots)])
    starts = int((datetime.now() + starts_in).timestamp())
    raid_id = await raid_db.create_raid(GUILD, 5, ALICE, "Molten Core", starts, template)
    await raid_db.set_message(raid_id, 1234)
    (role,) = await raid_db.get_raid_roles(raid_id)
    return raid_id, role["roleID"]


async def test_template_names_are_unique_and_renamable(raid_db):
    roles = [("Tank", "🛡️", 2)]
    mc = await raid_db.save_template(ALICE, "mc", "", "", "", roles)
    ony = await raid_db.save_template(ALICE, "ony", "", "", "", roles)
    # creating over an existing name (any case), or renaming onto one, is refused
    assert await raid_db.save_template(ALICE, "MC", "x", "", "", roles) is None
    assert await raid_db.save_template(ALICE, "ony", "x", "", "", roles, mc) is None
    assert (await raid_db.get_template(ALICE, mc))["description"] == ""
    # rename keeps the id and the roles
    assert await raid_db.save_template(ALICE, "molten", "", "", "", roles, mc) == mc
    assert [t["name"] for t in await raid_db.list_templates(ALICE)] == ["molten", "ony"]
    assert (await raid_db.find_template(ALICE, "MOLTEN"))["templateID"] == mc
    # someone else's template can't be replaced; another user may reuse a name
    assert await raid_db.save_template(BOB, "x", "", "", "", roles, ony) is None
    assert await raid_db.save_template(BOB, "molten", "", "", "", roles)


async def test_save_template_replaces_roles_in_order(raid_db):
    order = [("Tank", "🛡️", 2), ("Healer", "💚", 3), ("DPS", "⚔️", 5)]
    template = await raid_db.save_template(ALICE, "mc", "d", "", "", order)
    assert [r["name"] for r in await raid_db.get_template_roles(template)] == [
        "Tank",
        "Healer",
        "DPS",
    ]
    await raid_db.save_template(ALICE, "mc", "d2", "", "", [("Dps", "⚔️", 5)], template)
    assert [r["name"] for r in await raid_db.get_template_roles(template)] == ["Dps"]
    assert (await raid_db.get_template(ALICE, template))["description"] == "d2"
    assert await raid_db.list_templates(BOB) == []  # templates are personal


async def test_database_rejects_bad_rows(raid_db):
    with pytest.raises(aiosqlite.IntegrityError):  # slots >= 1
        await raid_db.save_template(ALICE, "mc", "", "", "", [("Tank", "🛡️", 0)])
    assert await raid_db.list_templates(ALICE) == []  # rolled back entirely
    with pytest.raises(aiosqlite.IntegrityError):  # signups need an existing raid
        await raid_db.signup(999, ALICE, ABSENT)


async def test_raid_snapshot_keeps_role_order(raid_db):
    order = [("Tank", "🛡️", 2), ("Healer", "💚", 3), ("DPS", "⚔️", 5)]
    template = await raid_db.save_template(ALICE, "mc", "", "", "", order)
    raid_id = await raid_db.create_raid(GUILD, 5, ALICE, "x", 2_000_000_000, template)
    assert [r["name"] for r in await raid_db.get_raid_roles(raid_id)] == ["Tank", "Healer", "DPS"]


async def test_guild_raids(raid_db):
    raid_id, _ = await make_raid(raid_db)
    assert [r["raidID"] for r in await raid_db.get_guild_raids(GUILD)] == [raid_id]
    assert [r["raidID"] for r in await raid_db.get_guild_raids(GUILD, ALICE)] == [raid_id]
    assert await raid_db.get_guild_raids(GUILD, BOB) == []
    assert await raid_db.get_guild_raids(GUILD + 1) == []


async def test_raid_snapshot_survives_template_deletion(raid_db):
    raid_id, _ = await make_raid(raid_db)
    (template,) = await raid_db.list_templates(ALICE)
    assert await raid_db.delete_template(ALICE, template["templateID"])
    assert await raid_db.get_template_roles(template["templateID"]) == []  # cascaded
    raid = await raid_db.get_raid_by_message(1234)
    assert raid["raidID"] == raid_id and raid["templateID"] is None
    assert [r["name"] for r in await raid_db.get_raid_roles(raid_id)] == ["Tank"]


async def test_signup_respects_capacity(raid_db):
    raid_id, tank = await make_raid(raid_db, slots=1)
    assert await raid_db.signup(raid_id, ALICE, IN_ROLE, tank)
    assert not await raid_db.signup(raid_id, BOB, IN_ROLE, tank)  # full
    assert await raid_db.signup(raid_id, ALICE, IN_ROLE, tank)  # already in it: fine
    assert await raid_db.signup(raid_id, BOB, ABSENT)  # no cap
    assert await raid_db.signup(raid_id, 30, UNASSIGNED)  # no cap


async def test_signup_refuses_another_raids_role(raid_db):
    raid_id, _ = await make_raid(raid_db)
    other = await raid_db.save_template(BOB, "ony", "", "", "", [("Heal", "💚", 5)])
    other_raid = await raid_db.create_raid(GUILD, 5, BOB, "Onyxia", 2_000_000_000, other)
    (other_role,) = await raid_db.get_raid_roles(other_raid)
    assert not await raid_db.signup(raid_id, ALICE, IN_ROLE, other_role["roleID"])
    with pytest.raises(LookupError):
        await raid_db.create_raid(GUILD, 5, BOB, "x", 2_000_000_000, 999)


async def test_concurrent_signups_cannot_overfill(raid_db):
    raid_id, tank = await make_raid(raid_db, slots=2)
    results = await asyncio.gather(
        *(raid_db.signup(raid_id, user, IN_ROLE, tank) for user in range(100, 110))
    )
    assert results.count(True) == 2
    signups = await raid_db.get_signups(raid_id)
    assert sorted(s["rank"] for s in signups) == [1, 2]


async def test_switching_role_keeps_rank(raid_db):
    raid_id, tank = await make_raid(raid_db)
    await raid_db.signup(raid_id, ALICE, IN_ROLE, tank)
    await raid_db.signup(raid_id, BOB, IN_ROLE, tank)
    await raid_db.signup(raid_id, ALICE, ABSENT)
    ranks = {
        s["userID"]: (s["status"], s["roleID"], s["rank"])
        for s in await raid_db.get_signups(raid_id)
    }
    assert ranks == {ALICE: (ABSENT, None, 1), BOB: (IN_ROLE, tank, 2)}


async def test_lifecycle(raid_db):
    raid_id, tank = await make_raid(raid_db, starts_in=-timedelta(minutes=1))
    await raid_db.signup(raid_id, BOB, IN_ROLE, tank)
    assert [r["raidID"] for r in await raid_db.due_raids()] == [raid_id]
    await raid_db.mark_pending(raid_id, 777)
    assert await raid_db.due_raids() == []  # closed once
    assert (await raid_db.get_raid(raid_id))["pingMessageID"] == 777
    assert [r["raidID"] for r in await raid_db.stale_raids(int(time.time()))] == [raid_id]

    await raid_db.mark_started(raid_id)
    assert await raid_db.get_guild_raids(GUILD) == []
    assert await raid_db.get_raid_by_message(1234) is None  # the card is frozen
    (entry,) = await raid_db.get_history(GUILD)
    assert entry["title"] == "Molten Core" and entry["startedAt"]
    assert [s["userID"] for s in await raid_db.get_signups(raid_id)] == [BOB]  # roster kept


async def test_cancel_cascades(raid_db):
    raid_id, tank = await make_raid(raid_db)
    await raid_db.signup(raid_id, BOB, IN_ROLE, tank)
    await raid_db.delete_raid(raid_id)
    assert await raid_db.get_raid(raid_id) is None
    assert await raid_db.get_raid_roles(raid_id) == []
    assert await raid_db.get_signups(raid_id) == []


async def test_legacy_raid_db_is_upgraded(tmp_path):
    """The first schema: templates are kept (roles in order), the rest dropped."""
    path = tmp_path / "raid.db"
    async with aiosqlite.connect(path) as db:
        await db.executescript(
            """
            CREATE TABLE RaidTemplates (templateName TEXT, url TEXT, description TEXT,
                image TEXT, ownerID INTEGER, PRIMARY KEY (templateName, ownerID));
            CREATE TABLE TemplateRoles (templateName TEXT, roleName TEXT, roleIcon TEXT,
                maxSlots INTEGER, ownerID INTEGER, PRIMARY KEY (templateName, ownerID, roleName));
            CREATE TABLE Raids (raidID INTEGER PRIMARY KEY, guildID INTEGER, raidTime TEXT);
            CREATE TABLE RaidLog (logID INTEGER PRIMARY KEY, roster TEXT);
            INSERT INTO RaidTemplates VALUES ('mc', NULL, 'desc', NULL, 10);
            INSERT INTO TemplateRoles VALUES ('mc', 'Zerk', '⚔️', 5, 10);
            INSERT INTO TemplateRoles VALUES ('mc', 'Arcane', '🔮', 1, 10);
            INSERT INTO Raids VALUES (1, 1, '2026-01-01 21:00:00');
            INSERT INTO RaidLog VALUES (1, '{}');
            """
        )
        await db.commit()

    upgraded = RaidDB(str(path))
    await upgraded.init()
    (template,) = await upgraded.list_templates(ALICE)
    assert (template["name"], template["description"], template["url"]) == ("mc", "desc", "")
    roles = await upgraded.get_template_roles(template["templateID"])
    assert [(r["name"], r["slots"]) for r in roles] == [("Zerk", 5), ("Arcane", 1)]
    assert await upgraded.get_history(1) == []
    assert len(list(tmp_path.glob("raid.db.*.bak"))) == 1  # backup of the old file

    await upgraded.init()  # idempotent
    assert len(await upgraded.list_templates(ALICE)) == 1


# -- Voice --------------------------------------------------------------------------------


async def test_voice_channels(voice_db):
    await voice_db.set_lobby(GUILD, 500)
    assert await voice_db.get_lobby(GUILD) == 500
    await voice_db.add_temp_channel(600, GUILD, ALICE)
    await voice_db.set_owner(600, BOB)
    assert await voice_db.get_owner(600) == BOB
    assert [tuple(row) for row in await voice_db.all_temp_channels()] == [(600, GUILD)]
    await voice_db.remove_temp_channel(600)
    assert await voice_db.get_owner(600) is None


async def test_voice_lobby_removal_and_guild_forget(voice_db):
    await voice_db.set_lobby(GUILD, 500)
    await voice_db.set_lobby(GUILD + 1, 501)
    await voice_db.remove_lobby(GUILD)
    assert await voice_db.get_lobby(GUILD) is None
    assert [tuple(row) for row in await voice_db.all_lobbies()] == [(GUILD + 1, 501)]

    await voice_db.add_temp_channel(600, GUILD + 1, ALICE)
    await voice_db.add_temp_channel(700, GUILD, BOB)
    await voice_db.forget_guild(GUILD + 1)
    assert await voice_db.all_lobbies() == []
    assert [row["channelID"] for row in await voice_db.all_temp_channels()] == [700]


# -- Settings -------------------------------------------------------------------------------


async def test_feature_roles(settings_db):
    assert await settings_db.get_role(GUILD, BANKER) is None
    await settings_db.set_role(GUILD, BANKER, 77)
    await settings_db.set_role(GUILD, RAID_LEADER, 88)
    assert await settings_db.get_role(GUILD, BANKER) == 77
    await settings_db.set_role(GUILD, BANKER, None)
    assert await settings_db.get_role(GUILD, BANKER) is None
    assert await settings_db.get_role(GUILD, RAID_LEADER) == 88


async def test_legacy_settings_are_migrated(tmp_path):
    # Databases from before settings.db kept the roles in their own GuildSettings table.
    for filename, column, role_id in (
        ("raid.db", "leaderRoleID", 1),
        ("balance.db", "bankerRoleID", 2),
    ):
        async with aiosqlite.connect(tmp_path / filename) as db:
            await db.execute(f"CREATE TABLE GuildSettings (guildID INTEGER PRIMARY KEY, {column})")
            await db.execute("INSERT INTO GuildSettings VALUES (?, ?)", (GUILD, role_id))
            await db.commit()

    settings = SettingsDB(str(tmp_path / "settings.db"))
    await settings.init()
    assert await settings.get_role(GUILD, RAID_LEADER) == 1
    assert await settings.get_role(GUILD, BANKER) == 2

    async with aiosqlite.connect(tmp_path / "raid.db") as db:
        cursor = await db.execute("SELECT name FROM sqlite_master WHERE name = 'GuildSettings'")
        assert await cursor.fetchone() is None  # legacy table dropped
    await settings.init()  # idempotent
    assert await settings.get_role(GUILD, BANKER) == 2
