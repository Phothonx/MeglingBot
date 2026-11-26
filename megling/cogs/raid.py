"""Raid planner: Discord for signing up, a web panel for everything else.

    /raid start template: title: when:   raid leader: post a signup card
    /raid panel                          raid leader: get a link to the web panel
    /raid config role:                   staff: choose the raid-leader role

The signup card (Components V2) has a role select, a Quick signup button
(coming, role decided later by the leader) and an Absent button. Templates
may have up to 40 roles: the first 25 are in the menu, the others are shown
on the card and assigned by the leader on the panel.
Templates, live raid management (move members between roles, change the
title or time, start, cancel) and the history live on the web panel
(megling/web), served by this cog from the bot's process.

Lifecycle (Raids.status): open -> pending when the start time arrives
(signups close, participants get a single ping) -> started when the leader
starts it from the panel (the card freezes into a recap; the raid stays in
the database as history). Postponing a pending raid reopens it and retracts
the ping. Raids left pending for 24 h are started automatically. Cancelling
deletes the raid. Select options carry role ids, never names.

The card is *persistent*: fixed custom_ids, raid resolved from the message
id, so it keeps working after restarts. Times are shown as Discord timestamps,
so every reader sees them in their own timezone. Organizing is restricted to
the guild's raid-leader role (staff always may); signing up is open to all.
"""

import contextlib
import logging
import re
import time
from datetime import datetime, timedelta

import discord
from discord import (
    AllowedMentions,
    ApplicationContext,
    AutocompleteContext,
    Bot,
    ButtonStyle,
    Colour,
    Interaction,
    InteractionContextType,
    MediaGalleryItem,
    Member,
    Option,
    Role,
    SelectOption,
    SlashCommandGroup,
    ui,
)
from discord.ext import commands, tasks

from megling.checks import configure_feature_role, has_feature_role, member_has_feature_role
from megling.db import raid as status
from megling.db.raid import ABSENT, IN_ROLE, UNASSIGNED, RaidDB
from megling.db.settings import RAID_LEADER, SettingsDB
from megling.utils import emojize, parse_emoji, valid_url
from megling.web.raid_api import RaidAPI
from megling.web.server import WebPanel

logger = logging.getLogger(__name__)

SIGNUP_ID = "raid:signup"
ABSENT_ID = "raid:absent"
# Discord caps a select at 25 options: a template's first 25 roles are in the
# menu, the others are shown on the card but assigned by the leader on the panel.
SELECT_LIMIT = 25
QUICK_ID = "raid:quick"

# The card lists every participant: rendering it must not ping them.
NO_PINGS = AllowedMentions.none()

STALE_AFTER = 24 * 3600  # pending raids nobody started are auto-started after this

RELATIVE_TIME_PATTERN = re.compile(r"\+(?:(\d+)h)?(?:(\d+)m)?")
TIME_HELP = "try `21:00`, `05/07 21:00` or `+2h`"


def parse_raid_time(text: str, now: datetime | None = None) -> datetime | None:
    """Parse '21:00', '2026-07-05 21:00', '05/07 21:00' or relative '+2h30m'.

    Absolute times are read in the bot host's timezone (the web panel uses
    the browser's instead).
    """
    text = text.strip()
    now = now or datetime.now()

    match = RELATIVE_TIME_PATTERN.fullmatch(text)
    if match and (match.group(1) or match.group(2)):
        hours, minutes = int(match.group(1) or 0), int(match.group(2) or 0)
        return now + timedelta(hours=hours, minutes=minutes)

    for fmt in ("%Y-%m-%d %H:%M", "%d/%m/%Y %H:%M", "%d/%m %H:%M", "%H:%M"):
        try:
            parsed = datetime.strptime(text, fmt)
        except ValueError:
            continue
        if fmt == "%H:%M":  # today, or tomorrow if that time already passed
            parsed = now.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
            if parsed < now:
                parsed += timedelta(days=1)
        elif fmt == "%d/%m %H:%M":  # this year, or next if already passed
            parsed = parsed.replace(year=now.year)
            if parsed < now:
                parsed = parsed.replace(year=now.year + 1)
        return parsed
    return None


def raid_is_due(raid) -> bool:
    """Has the raid's start time passed?"""
    return raid["startsAt"] <= time.time()


def timestamp_of(raid) -> int:
    return raid["startsAt"]


# -- Raid card (Components V2) -------------------------------------------------------

OPEN, PENDING, FINAL = "open", "pending", "final"
FOOTERS = {
    OPEN: "Sign up with the menu below",
    PENDING: "Signups closed — the raid is about to start",
    FINAL: "Raid finished",
}


def roster_lines(signups, signup_status: str, role_id: int | None = None) -> list[str]:
    """`rank` @member entries of one role (or of the unassigned/absent group)."""
    return [
        f"`{signup['rank']}` <@{signup['userID']}>"
        for signup in signups
        if signup["status"] == signup_status and signup["roleID"] == role_id
    ]


def raid_card_texts(raid, roles, signups, state: str) -> list[str]:
    """The text blocks of a raid card, top to bottom (image goes after the first)."""
    title = raid["title"]
    heading = f"## [{title}]({raid['url']})" if valid_url(raid["url"]) else f"## {title}"
    if state == FINAL:
        heading = f"-# :crossed_swords: This raid has started\n{heading}"
    header = f"{heading}\nLed by <@{raid['leaderID']}>"
    if raid["description"]:
        header += f"\n\n{raid['description']}"

    # One line per role, members inline: keeps big templates compact.
    lines, total, capacity = [], 0, 0
    for role in roles:
        members = roster_lines(signups, IN_ROLE, role["roleID"])
        total += len(members)
        capacity += role["slots"]
        line = f"{role['icon']} **{role['name']}** · {len(members)}/{role['slots']}"
        lines.append(line + ("   " + "  ".join(members) if members else ""))
    # Quick signups: coming, role to be decided by the leader on the panel.
    unassigned = roster_lines(signups, UNASSIGNED)
    if unassigned:
        total += len(unassigned)
        lines.append(f":grey_question: **No role** ({len(unassigned)})   " + "  ".join(unassigned))
    timestamp = timestamp_of(raid)
    when = (
        f":calendar: <t:{timestamp}:F> · <t:{timestamp}:R>\n"
        f":busts_in_silhouette: **{total}/{capacity}** participants"
    )
    absents = roster_lines(signups, ABSENT)
    absent = f":no_entry_sign: **Absent** ({len(absents)})" + (
        "   " + "  ".join(absents) if absents else ""
    )
    return [header, when, "\n".join(lines), absent, f"-# {FOOTERS[state]}"]


async def resolve_raid(db: RaidDB, interaction: Interaction):
    """The live raid of the clicked card, or None (after telling the user)."""
    raid = await db.get_raid_by_message(interaction.message.id)
    if raid is None:
        await interaction.response.send_message(
            ":interrobang:  **This raid is no longer active**", ephemeral=True
        )
    return raid


async def signups_open(raid, interaction: Interaction) -> bool:
    """Server-side guard: the card may still show enabled components."""
    if raid["status"] != status.OPEN or raid_is_due(raid):
        await interaction.response.send_message(
            ":no_entry:  **Signups are closed — the raid is about to start**", ephemeral=True
        )
        return False
    return True


class SignupRow(ui.ActionRow):
    """Role select + Absent button of a raid card. The instance registered at
    startup serves every card: the raid is resolved from the clicked message."""

    def __init__(self, db: RaidDB):
        super().__init__()
        self.db = db

    @ui.select(
        custom_id=SIGNUP_ID,
        placeholder="Choose your role",
        min_values=1,
        max_values=1,
        options=[SelectOption(label="placeholder")],  # real options live in the message
    )
    async def signup(self, select: ui.Select, interaction: Interaction):
        value = select.values[0]  # read before any await: this item is shared
        raid = await resolve_raid(self.db, interaction)
        if raid is None or not await signups_open(raid, interaction):
            return
        # only the roles offered in the menu (a forged value can't reach the others)
        offered = (await self.db.get_raid_roles(raid["raidID"]))[:SELECT_LIMIT]
        role = next((r for r in offered if str(r["roleID"]) == value), None)
        if role is None:
            await interaction.response.send_message(
                ":interrobang:  **This role does not exist anymore**", ephemeral=True
            )
            return
        if not await self.db.signup(raid["raidID"], interaction.user.id, IN_ROLE, role["roleID"]):
            await interaction.response.send_message(
                f":no_entry:  **`{role['name']}` is full ({role['slots']}/{role['slots']})**",
                ephemeral=True,
            )
            return
        # Updating the raid card *is* the interaction response: no extra message.
        await edit_card_response(interaction, await render_raid(self.db, raid["raidID"]))


class ButtonsRow(ui.ActionRow):
    """Quick signup (no role) and Absent: pseudo-roles without a slot limit."""

    def __init__(self, db: RaidDB):
        super().__init__()
        self.db = db

    async def _sign(self, interaction: Interaction, signup_status: str) -> None:
        raid = await resolve_raid(self.db, interaction)
        if raid is None or not await signups_open(raid, interaction):
            return
        await self.db.signup(raid["raidID"], interaction.user.id, signup_status)
        await edit_card_response(interaction, await render_raid(self.db, raid["raidID"]))

    @ui.button(
        label="Quick signup",
        emoji=emojize(":white_check_mark:"),
        style=ButtonStyle.green,
        custom_id=QUICK_ID,
    )
    async def quick(self, button: ui.Button, interaction: Interaction):
        await self._sign(interaction, UNASSIGNED)

    @ui.button(
        label="Absent",
        emoji=emojize(":no_entry_sign:"),
        style=ButtonStyle.grey,
        custom_id=ABSENT_ID,
    )
    async def absent(self, button: ui.Button, interaction: Interaction):
        await self._sign(interaction, ABSENT)


def build_raid_view(db: RaidDB, raid, roles, signups, state: str) -> ui.DesignerView:
    """The full raid card. Pending cards grey out signing up; final cards
    have no components left."""
    texts = raid_card_texts(raid, roles, signups, state)
    container = ui.Container(colour=Colour.dark_grey() if state == FINAL else Colour.blue())
    container.add_text(texts[0])
    if valid_url(raid["image"]):
        container.add_gallery(MediaGalleryItem(raid["image"]))
    container.add_text(texts[1])
    container.add_separator()
    for text in texts[2:]:
        container.add_text(text)

    if state != FINAL:
        signup_row = SignupRow(db)
        select = signup_row.get_item(SIGNUP_ID)
        select.options = [
            SelectOption(
                label=role["name"],
                value=str(role["roleID"]),
                emoji=parse_emoji(role["icon"]),
                description=f"{role['slots']} slot(s)",
            )
            for role in roles[:SELECT_LIMIT]
        ]
        buttons_row = ButtonsRow(db)
        if state == PENDING:
            select.disabled = True
            buttons_row.disable_all_items()
        container.add_item(signup_row)
        container.add_item(buttons_row)
    # store=False: clicks are served by the rows registered at startup
    return ui.DesignerView(container, timeout=None, store=False)


def notice_view(text: str) -> ui.DesignerView:
    """A one-line grey card (cancelled raid...)."""
    container = ui.Container(ui.TextDisplay(text), colour=Colour.dark_grey())
    return ui.DesignerView(container, store=False)


async def render_raid(db: RaidDB, raid_id: int) -> ui.DesignerView:
    """Current card of a raid, from its status (and start time: a raid past
    its start shows closed even before the lifecycle task marks it pending)."""
    raid = await db.get_raid(raid_id)
    if raid is None:
        return notice_view(":interrobang:  **This raid is no longer active**")
    roles = await db.get_raid_roles(raid_id)
    signups = await db.get_signups(raid_id)
    if raid["status"] == status.STARTED:
        state = FINAL
    elif raid["status"] == status.PENDING or raid_is_due(raid):
        state = PENDING
    else:
        state = OPEN
    return build_raid_view(db, raid, roles, signups, state)


def legacy_cleanup(message: discord.Message | None) -> dict:
    """Extra edit kwargs for raid messages posted before the V2 migration:
    a V2 message may not keep content or embeds."""
    if message is None or message.flags.is_components_v2:
        return {}
    return {"content": None, "embeds": []}


async def edit_card(message: discord.Message, view: ui.DesignerView) -> None:
    await message.edit(view=view, allowed_mentions=NO_PINGS, **legacy_cleanup(message))


async def edit_card_response(interaction: Interaction, view: ui.DesignerView) -> None:
    await interaction.response.edit_message(view=view, **legacy_cleanup(interaction.message))


# -- The cog --------------------------------------------------------------------------


async def template_autocomplete(ctx: AutocompleteContext) -> list[str]:
    """Suggest the invoking user's template names."""
    db: RaidDB = ctx.command.cog.db
    templates = await db.list_templates(ctx.interaction.user.id)
    query = (ctx.value or "").lower()
    return [t["name"] for t in templates if query in t["name"].lower()][:25]


class Raid(commands.Cog):
    def __init__(self, bot: Bot):
        self.bot = bot
        self.db = RaidDB()
        self.settings = SettingsDB()
        # revive the signup cards after restarts
        bot.add_view(ui.DesignerView(SignupRow(self.db), ButtonsRow(self.db), timeout=None))
        self.web = WebPanel(bot, authorize=self.may_organize)
        self.web.add_routes(RaidAPI(self).routes())
        self.lifecycle_tick.start()

    def cog_unload(self):
        self.lifecycle_tick.cancel()
        self.web.stop()

    async def may_organize(self, member: Member) -> bool:
        return await member_has_feature_role(self.settings, member, RAID_LEADER)

    # -- Discord side effects (also used by the web panel) ----------------------------

    async def _fetch_message(self, channel_id: int, message_id: int | None):
        """A message of a raid, or None if it (or its channel) is gone."""
        if message_id is None:
            return None
        try:
            channel = self.bot.get_channel(channel_id) or await self.bot.fetch_channel(channel_id)
            return await channel.fetch_message(message_id)
        except discord.HTTPException:
            return None

    async def _delete_ping(self, raid) -> None:
        ping = await self._fetch_message(raid["channelID"], raid["pingMessageID"])
        if ping is not None:
            with contextlib.suppress(discord.HTTPException):
                await ping.delete()

    async def refresh(self, raid_id: int) -> None:
        """Re-render the signup card after any change to the raid or its signups."""
        raid = await self.db.get_raid(raid_id)
        if raid is None:
            return
        message = await self._fetch_message(raid["channelID"], raid["messageID"])
        if message is None:
            logger.warning("The card of raid %s is gone", raid_id)
            return
        try:
            await edit_card(message, await render_raid(self.db, raid_id))
        except discord.HTTPException:
            logger.exception("Could not refresh the card of raid %s", raid_id)

    async def reschedule(
        self, raid_id: int, *, title: str | None = None, starts_at: int | None = None
    ) -> None:
        """Edit a raid. Postponing after the start ping retracts it: signups
        reopen and a fresh ping fires at the new time."""
        await self.db.update_raid(raid_id, title=title, starts_at=starts_at)
        raid = await self.db.get_raid(raid_id)
        if raid is not None and raid["status"] == status.PENDING and not raid_is_due(raid):
            await self._delete_ping(raid)
            await self.db.reopen(raid_id)
        await self.refresh(raid_id)

    async def start_raid(self, raid_id: int) -> None:
        """Freeze the card into the recap; the raid joins the history."""
        await self.db.mark_started(raid_id)
        await self.refresh(raid_id)

    async def cancel_raid(self, raid_id: int) -> None:
        raid = await self.db.get_raid(raid_id)
        if raid is None:
            return
        # The card goes away; a plain line says what happened.
        message = await self._fetch_message(raid["channelID"], raid["messageID"])
        if message is not None:
            try:
                await message.delete()
                await message.channel.send(
                    f":x:  **Raid `{raid['title']}` was cancelled**", allowed_mentions=NO_PINGS
                )
            except discord.HTTPException:
                logger.warning("Could not clean up the card of cancelled raid %s", raid_id)
        await self._delete_ping(raid)
        await self.db.delete_raid(raid_id)

    # -- Lifecycle: open -> pending (signups closed, one ping) -> started --------------

    @tasks.loop(minutes=5)
    async def lifecycle_tick(self):
        try:
            due = await self.db.due_raids()
            stale = await self.db.stale_raids(int(time.time()) - STALE_AFTER)
        except Exception:  # task loops stop for good on an unhandled exception
            logger.exception("Could not list due raids")
            return
        for raid in due:
            try:  # one broken raid must not stop the others
                await self._announce_start(raid)
            except Exception:
                logger.exception("Could not close the signups of raid %s", raid["raidID"])
        for raid in stale:
            try:
                logger.info("Raid %s was never started — auto-starting", raid["raidID"])
                await self.start_raid(raid["raidID"])
            except Exception:
                logger.exception("Could not auto-start raid %s", raid["raidID"])

    async def _announce_start(self, raid) -> None:
        """Start time reached: close signups and ping the participants once."""
        raid_id = raid["raidID"]
        signups = await self.db.get_signups(raid_id)
        mentions = {f"<@{s['userID']}>" for s in signups if s["status"] != ABSENT}
        mentions.add(f"<@{raid['leaderID']}>")
        try:
            channel = self.bot.get_channel(raid["channelID"]) or await self.bot.fetch_channel(
                raid["channelID"]
            )
            ping = await channel.send(
                f":mega: {' '.join(sorted(mentions))} **`{raid['title']}` starts now!**"
            )
        except discord.HTTPException:
            # signups close anyway: a raid must not stay open past its start
            logger.exception("Could not announce the start of raid %s", raid_id)
            ping = None
        await self.db.mark_pending(raid_id, ping.id if ping else None)
        await self.refresh(raid_id)  # renders closed
        logger.info("Raid %s is pending start", raid_id)

    @lifecycle_tick.before_loop
    async def prepare(self):
        await self.db.init()
        try:  # a panel failure (busy port...) must not stop the raid lifecycle
            await self.web.start()
        except Exception:
            logger.exception("Could not start the web panel")
        await self.bot.wait_until_ready()

    @lifecycle_tick.error
    async def lifecycle_error(self, error: BaseException):
        logger.error("Raid lifecycle task stopped", exc_info=error)

    # -- Commands ------------------------------------------------------------------

    # Visible to everyone; organizing is authorized at runtime by has_feature_role().
    raid = SlashCommandGroup(
        "raid",
        description="Raid planner",
        contexts={InteractionContextType.guild},
    )

    @raid.command(name="config", description="Choose which role can organize raids (staff only)")
    @commands.has_guild_permissions(manage_guild=True)
    async def config(
        self,
        ctx: ApplicationContext,
        role: Option(Role, "Role allowed to organize raids", required=False, default=None),
        clear: Option(bool, "Reset: only staff can organize raids", required=False, default=False),
    ):
        await configure_feature_role(ctx, self.settings, RAID_LEADER, role, clear)

    @raid.command(name="panel", description="Open the raid panel: templates, live raids, history")
    @has_feature_role(RAID_LEADER)
    async def panel(self, ctx: ApplicationContext):
        await ctx.respond(
            ":link:  **Your raid panel** — personal link, valid 15 minutes, don't share it",
            view=ui.View(ui.Button(label="Open the panel", url=self.web.login_url(ctx.user))),
            ephemeral=True,
        )

    @raid.command(name="start", description="Launch a raid from one of your templates")
    @has_feature_role(RAID_LEADER)
    async def start(
        self,
        ctx: ApplicationContext,
        template: Option(str, "Template to use", autocomplete=template_autocomplete),
        title: Option(str, "Raid title", max_length=100),
        when: Option(str, "Start time: 21:00, 05/07 21:00, 2026-07-05 21:00 or +2h30m"),
    ):
        template_row = await self.db.find_template(ctx.user.id, template)
        roles = await self.db.get_template_roles(template_row["templateID"]) if template_row else []
        if not roles:
            await ctx.respond(
                f":x:  **No usable template named `{template}`** — create one with `/raid panel`",
                ephemeral=True,
            )
            return
        raid_time = parse_raid_time(when)
        if raid_time is None:
            await ctx.respond(f":x:  **Could not parse that time** — {TIME_HELP}", ephemeral=True)
            return
        if raid_time < datetime.now():
            await ctx.respond(":x:  **That time is in the past**", ephemeral=True)
            return

        await ctx.defer(ephemeral=True)
        raid_id = await self.db.create_raid(
            guild_id=ctx.guild.id,
            channel_id=ctx.channel.id,
            leader_id=ctx.user.id,
            title=title,
            starts_at=int(raid_time.timestamp()),
            template_id=template_row["templateID"],
        )
        try:
            message = await ctx.channel.send(
                view=await render_raid(self.db, raid_id), allowed_mentions=NO_PINGS
            )
        except discord.HTTPException:
            await self.db.delete_raid(raid_id)
            raise
        await self.db.set_message(raid_id, message.id)
        # The card is public; the leader alone gets the link to manage it.
        await ctx.followup.send(
            ":crossed_swords:  **Raid posted** — manage it from the panel",
            view=ui.View(
                ui.Button(label="Manage", url=self.web.login_url(ctx.user, f"raid/{raid_id}"))
            ),
            ephemeral=True,
        )


def setup(bot: Bot):
    bot.add_cog(Raid(bot))
