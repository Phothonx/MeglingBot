"""Self-role menus: members pick their own roles from a select menu.

    /rolemenu create title: [description] [mode]
        opens an ephemeral builder: pick the roles with Discord's native role
        picker, preview the menu, then publish it to the channel.

The published menu is *stateless*: the configured roles live in the message's
own select options, and the persistent callback reads them back from the
message — no database, nothing breaks on restart, and deleting the message is
all it takes to remove a menu. Selections are synced: whatever a member
submits is exactly the set of menu roles they end up with.

Both the menu and the builder are Components V2 cards (text + select in one
container). Menus published before that (embed + select) keep working.

Requires Manage Server to create menus. The bot can only hand out roles below
its own top role, and a creator can only offer roles they could hand out
themselves (Manage Roles, below their top role, no permission they lack), so
a menu can't be used to escalate privileges. Other roles are skipped at build
time, and everything is checked again when the menu is published.
"""

import logging

import discord
from discord import (
    ApplicationContext,
    Bot,
    ButtonStyle,
    Colour,
    ComponentType,
    Interaction,
    InteractionContextType,
    Member,
    Option,
    Permissions,
    Role,
    SelectOption,
    SlashCommandGroup,
    ui,
)
from discord.ext import commands

from megling.utils import emojize, iter_components

logger = logging.getLogger(__name__)

PICK_ID = "rolemenu:pick"


def assignable(role: Role, me: Member) -> bool:
    """Can the bot safely hand out this role?"""
    return not role.managed and not role.is_default() and role.position < me.top_role.position


def offerable(role: Role, creator: Member) -> bool:
    """May this member put the role in a menu? Only if they could hand it out
    themselves: Manage Roles, the role below their top role, and no permission
    on it that they don't hold. The server owner may offer any role."""
    if creator.id == creator.guild.owner_id:
        return True
    perms = creator.guild_permissions
    return (
        perms.manage_roles
        and role < creator.top_role
        and (role.permissions.value & ~perms.value) == 0
    )


def menu_role_ids(message: discord.Message) -> set[int]:
    """Read the configured role ids back from the published select's options."""
    for component in iter_components(message.components):
        if getattr(component, "custom_id", None) == PICK_ID:
            return {int(option.value) for option in component.options}
    return set()


# -- Published menu (persistent, stateless) ---------------------------------------


class PickRow(ui.ActionRow):
    """The member-facing select. One instance, registered at startup, serves
    every published menu: the roles are read from the clicked message."""

    @ui.select(
        custom_id=PICK_ID,
        placeholder="Pick your roles",
        min_values=0,
        options=[SelectOption(label="placeholder")],  # real options live in the message
    )
    async def pick(self, select: ui.Select, interaction: Interaction):
        member = interaction.user
        guild = interaction.guild
        chosen = {int(value) for value in select.values}
        configured = menu_role_ids(interaction.message)

        to_add, to_remove = [], []
        for role_id in configured:
            role = guild.get_role(role_id)
            if role is None or not assignable(role, guild.me):
                continue
            has_role = role in member.roles
            if role_id in chosen and not has_role:
                to_add.append(role)
            elif role_id not in chosen and has_role:
                to_remove.append(role)

        try:
            if to_add:
                await member.add_roles(*to_add, reason="Role menu")
            if to_remove:
                await member.remove_roles(*to_remove, reason="Role menu")
        except discord.Forbidden:
            await interaction.response.send_message(
                ":x:  **I am missing permissions to manage these roles**", ephemeral=True
            )
            return
        if to_add or to_remove:
            logger.info(
                "Role menu: user %s in guild %s +%s -%s",
                member.id,
                guild.id,
                [role.id for role in to_add],
                [role.id for role in to_remove],
            )

        parts = []
        if to_add:
            parts.append("added " + " ".join(role.mention for role in to_add))
        if to_remove:
            parts.append("removed " + " ".join(role.mention for role in to_remove))
        summary = " and ".join(parts) or "no changes"
        await interaction.response.send_message(
            f":white_check_mark:  **Roles updated:** {summary}", ephemeral=True
        )


def menu_text(title: str, description: str, roles: list[Role]) -> str:
    return f"## {title}\n{description or 'Use the menu below to pick your roles.'}\n\n" + "\n".join(
        role.mention for role in roles
    )


def build_menu_view(title: str, description: str, roles: list[Role], single: bool):
    """The card posted to the channel: text and role select in one container."""
    row = PickRow()
    select = row.get_item(PICK_ID)
    select.options = [SelectOption(label=role.name, value=str(role.id)) for role in roles]
    select.max_values = 1 if single else len(select.options)
    container = ui.Container(
        ui.TextDisplay(menu_text(title, description, roles)), row, colour=Colour.blurple()
    )
    # store=False: clicks are served by the PickRow registered at startup
    return ui.DesignerView(container, timeout=None, store=False)


# -- Builder (ephemeral) -------------------------------------------------------------


class BuilderPickerRow(ui.ActionRow):
    @ui.select(
        select_type=ComponentType.role_select,
        placeholder="Add roles to the menu…",
        min_values=1,
        max_values=25,
    )
    async def pick_roles(self, select: ui.Select, interaction: Interaction):
        # Selections accumulate: the picker only displays a couple dozen roles
        # at once, so bigger menus are built by searching and picking in batches.
        builder: MenuBuilderView = self.view
        me = interaction.guild.me
        for role in select.values:
            if not (assignable(role, me) and offerable(role, interaction.user)):
                if role not in builder.skipped:
                    builder.skipped.append(role)
            elif role not in builder.roles and len(builder.roles) < 25:
                builder.roles.append(role)  # published select caps at 25 options
        await interaction.response.edit_message(view=builder.render())


class BuilderButtonsRow(ui.ActionRow):
    @ui.button(label="Remove all roles", emoji=emojize(":recycle:"), style=ButtonStyle.grey)
    async def reset_roles(self, button: ui.Button, interaction: Interaction):
        builder: MenuBuilderView = self.view
        builder.roles.clear()
        builder.skipped.clear()
        await interaction.response.edit_message(view=builder.render())

    @ui.button(label="Publish", emoji=emojize(":outbox_tray:"), style=ButtonStyle.green)
    async def publish(self, button: ui.Button, interaction: Interaction):
        builder: MenuBuilderView = self.view
        # Re-check: permissions or role positions may have changed meanwhile.
        me, creator = interaction.guild.me, interaction.user
        builder.roles = [r for r in builder.roles if assignable(r, me) and offerable(r, creator)]
        if not builder.roles:
            await interaction.response.send_message(
                ":x:  **Pick at least one role first**", ephemeral=True
            )
            return
        view = build_menu_view(
            builder.menu_title, builder.description, builder.roles, builder.single
        )
        try:
            await interaction.channel.send(view=view)
        except discord.HTTPException:
            await interaction.response.send_message(
                ":x:  **I could not post in this channel**", ephemeral=True
            )
            return
        logger.info(
            "Role menu %r published in guild %s with %d role(s)",
            builder.menu_title,
            interaction.guild.id,
            len(builder.roles),
        )
        builder.stop()
        # The menu is posted; make the ephemeral builder disappear.
        await interaction.response.defer()
        await interaction.delete_original_response()

    @ui.button(label="Cancel", emoji=emojize(":wastebasket:"), style=ButtonStyle.grey)
    async def cancel(self, button: ui.Button, interaction: Interaction):
        self.view.stop()
        await interaction.response.defer()
        await interaction.delete_original_response()


class MenuBuilderView(ui.DesignerView):
    """Live preview of the menu above the builder controls."""

    def __init__(self, title: str, description: str, single: bool):
        super().__init__(timeout=600)
        self.menu_title = title
        self.description = description
        self.single = single
        self.roles: list[Role] = []
        self.skipped: list[Role] = []
        self.picker_row = BuilderPickerRow()
        self.buttons_row = BuilderButtonsRow()
        self.render()

    def render(self) -> "MenuBuilderView":
        """Rebuild the preview from the current state; returns self for edit_message."""
        self.clear_items()
        container = ui.Container(colour=Colour.dark_grey())
        container.add_text(f"-# Preview — nothing is published yet\n## {self.menu_title}")
        container.add_text(self.description or "*No description*")
        container.add_separator()
        container.add_text(
            f"**Roles ({len(self.roles)}/25)**\n"
            + ("\n".join(role.mention for role in self.roles) or "*Pick roles below*")
        )
        if self.skipped:
            container.add_text(
                ":warning: **Skipped** — I can't assign these, or you couldn't yourself\n"
                + "\n".join(role.mention for role in self.skipped)
            )
        mode = "Single choice" if self.single else "Multiple choices"
        container.add_text(
            f"-# {mode} — type in the picker to search; pick again to add more roles"
        )
        container.add_item(self.picker_row)
        container.add_item(self.buttons_row)
        self.add_item(container)
        return self


# -- The cog ---------------------------------------------------------------------------


class RoleMenu(commands.Cog):
    def __init__(self, bot: Bot):
        self.bot = bot
        # revive published menus after restarts
        bot.add_view(ui.DesignerView(PickRow(), timeout=None))

    rolemenu = SlashCommandGroup(
        "rolemenu",
        description="Self-role menus",
        default_member_permissions=Permissions(manage_guild=True),
        contexts={InteractionContextType.guild},
    )

    @rolemenu.command(name="create", description="Build and publish a self-role menu")
    @commands.has_guild_permissions(manage_guild=True)
    async def create(
        self,
        ctx: ApplicationContext,
        title: Option(str, "Menu title", max_length=100),
        description: Option(str, "Text shown above the menu", required=False, default=""),
        mode: Option(
            str,
            "Can members hold several of these roles at once?",
            choices=["multiple", "single"],
            default="multiple",
        ),
    ):
        builder = MenuBuilderView(title, description, single=(mode == "single"))
        await ctx.respond(view=builder, ephemeral=True)


def setup(bot: Bot):
    bot.add_cog(RoleMenu(bot))
