"""Authorization shared by the features: roles delegated per guild.

Some commands are open to a role each server picks (who organizes raids, who
edits balances). Server staff (Manage Server) always pass; while no role is
configured, only staff do. The role lives in megling.db.settings.

Usage in a cog that has a ``self.settings = SettingsDB()``:

    @has_feature_role(RAID_LEADER)
    async def start(self, ctx): ...

A denied check raises MissingFeatureRole, answered by the global error handler.
"""

from discord import ApplicationContext, Member, Role
from discord.ext import commands

from megling.db.settings import BANKER, RAID_LEADER, SettingsDB

# feature key -> (what the role allows, the command that configures it)
FEATURES = {
    RAID_LEADER: ("organize raids", "/raid config"),
    BANKER: ("manage balances", "/bal config"),
}


class MissingFeatureRole(commands.CheckFailure):
    """The invoker lacks the role a guild delegated a feature to."""

    def __init__(self, feature: str, role_id: int | None):
        super().__init__()
        self.feature = feature
        self.role_id = role_id

    def user_message(self) -> str:
        action, config_command = FEATURES[self.feature]
        if self.role_id:
            return f":no_entry:  **You need the <@&{self.role_id}> role to {action}**"
        return (
            f":no_entry:  **Only staff can {action} here** — an admin can allow a role"
            f" with `{config_command}`"
        )


async def member_has_feature_role(settings: SettingsDB, member: Member, feature: str) -> bool:
    """Staff, or holder of the role the member's guild delegated `feature` to."""
    if member.guild_permissions.manage_guild:
        return True
    role_id = await settings.get_role(member.guild.id, feature)
    return bool(role_id and member.get_role(role_id))


def has_feature_role(feature: str):
    """Command check: see member_has_feature_role. Needs ``cog.settings``."""

    async def predicate(ctx: ApplicationContext) -> bool:
        settings: SettingsDB = ctx.command.cog.settings
        if await member_has_feature_role(settings, ctx.user, feature):
            return True
        raise MissingFeatureRole(feature, await settings.get_role(ctx.guild.id, feature))

    return commands.check(predicate)


async def configure_feature_role(
    ctx: ApplicationContext,
    settings: SettingsDB,
    feature: str,
    role: Role | None,
    clear: bool,
) -> None:
    """Body of the per-feature ``config`` commands: show, set or clear the role."""
    action, _ = FEATURES[feature]
    if clear:
        await settings.set_role(ctx.guild.id, feature, None)
        message = f":gear:  **Cleared — only staff can {action} now**"
    elif role is not None:
        await settings.set_role(ctx.guild.id, feature, role.id)
        message = f":gear:  **Members with {role.mention} can now {action}**"
    else:
        current = await settings.get_role(ctx.guild.id, feature)
        message = (
            f":gear:  **Members with <@&{current}> can {action}**"
            if current
            else f":gear:  **No role set — only staff can {action}**"
        )
    await ctx.respond(message, ephemeral=True)
