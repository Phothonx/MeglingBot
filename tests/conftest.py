"""Shared fixtures. Tests never touch the real db/ folder: every database
manager is pointed at a fresh temporary directory."""

import pytest
from fakes import open_panel

from megling.db.balance import BalanceDB
from megling.db.raid import RaidDB
from megling.db.settings import SettingsDB
from megling.db.voice import VoiceDB


@pytest.fixture
async def balance_db(tmp_path):
    db = BalanceDB(str(tmp_path / "balance.db"))
    await db.init()
    return db


@pytest.fixture
async def raid_db(tmp_path):
    db = RaidDB(str(tmp_path / "raid.db"))
    await db.init()
    return db


@pytest.fixture
async def voice_db(tmp_path):
    db = VoiceDB(str(tmp_path / "voice.db"))
    await db.init()
    return db


@pytest.fixture
async def settings_db(tmp_path):
    db = SettingsDB(str(tmp_path / "settings.db"))
    await db.init()
    return db


@pytest.fixture
async def panel(raid_db, monkeypatch):
    async with open_panel(raid_db, monkeypatch) as opened:
        yield opened
