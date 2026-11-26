"""MeglingBot entry point: logging, bot construction, startup."""

import logging
from os import getenv

import discord
from dotenv import load_dotenv

from megling.db.settings import SettingsDB
from megling.events import register_events
from megling.extloader import load_extensions
from megling.logsetup import setup_logging

setup_logging()
logger = logging.getLogger("megling.main")

# Least privilege: only the gateway events the features use. `members` is a
# privileged intent (enable it in the developer portal): it keeps the member
# cache filled for display names and permission overwrites. `emojis_and_stickers`
# keeps server emojis current for the raid panel's emoji picker.
INTENTS = discord.Intents(guilds=True, members=True, voice_states=True, emojis_and_stickers=True)

# Nothing the bot posts may ping @everyone/@here or a role, whatever text a
# user managed to put in it (raid titles, role menus...). Users still get
# pinged where intended (raid start, balance transfers).
ALLOWED_MENTIONS = discord.AllowedMentions(
    everyone=False, roles=False, users=True, replied_user=False
)

# cache_app_emojis: the bot's own emojis (uploaded in the developer portal),
# usable on every server like Nitro emojis, are offered in the emoji picker.
bot = discord.Bot(intents=INTENTS, allowed_mentions=ALLOWED_MENTIONS, cache_app_emojis=True)
register_events(bot)

_extensions_loaded = False


@bot.event
async def on_connect():
    """Load the cogs on first connect: views and task loops need the running
    event loop, so this can't happen before bot.run(). Overriding on_connect
    replaces Pycord's built-in auto-sync, hence the explicit sync_commands."""
    global _extensions_loaded
    if not _extensions_loaded:
        _extensions_loaded = True
        await SettingsDB().init()  # shared by several cogs; migrates legacy settings
        load_extensions(bot)
        await bot.sync_commands()
        logger.info("Slash commands synced")


@bot.event
async def on_ready():
    infos = await bot.application_info()
    logger.info(
        "App: %s (id %s) | owner: %s | %d guild(s)",
        infos.name,
        infos.id,
        infos.owner.name if infos.owner else "?",
        len(bot.guilds),
    )
    logger.info("Logged in as %s — ready", bot.user)


BANNER = r"""

 __  __            _ _             ____        _
|  \/  | ___  __ _| (_)_ __   __ _| __ )  ___ | |_
| |\/| |/ _ \/ _` | | | '_ \ / _` |  _ \ / _ \| __|
| |  | |  __| (_| | | | | | | (_| | |_) | (_) | |_
|_|  |_|\___|\__, |_|_|_| |_|\__, |____/ \___/ \__|
             |___/           |___/
                                       By Phothonx.

----------------------------------------------------
Launching MeglingBot...
"""

if __name__ == "__main__":
    logger.info(BANNER)
    load_dotenv()
    token = getenv("DISCORD_TOKEN")
    if not token:
        raise ValueError("Missing DISCORD_TOKEN in .env file.")
    bot.run(token)
