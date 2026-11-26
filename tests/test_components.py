"""Components V2 cards: what the bot sends, checked without a Discord connection.

Views need a running event loop, hence the async tests.
"""

import json
from types import SimpleNamespace

from discord import ui
from discord.components import _component_factory

from megling.cogs import raid
from megling.cogs.rolemenu import PICK_ID, build_menu_view, menu_role_ids

RAID = {
    "raidID": 1,
    "title": "Molten Core",
    "url": "https://example.com",
    "image": "https://example.com/mc.png",
    "description": "Bring fire resistance",
    "leaderID": 42,
    "startsAt": 1_796_000_000,
}
ROLES = [
    {"roleID": 7, "name": "Tank", "icon": "🛡️", "slots": 2},
    {"roleID": 8, "name": "Heal", "icon": "💚", "slots": 3},
]
SIGNUPS = [
    {"userID": 1, "status": raid.IN_ROLE, "roleID": 7, "rank": 1},
    {"userID": 2, "status": raid.ABSENT, "roleID": None, "rank": 2},
]


def custom_ids(payload) -> dict[str, dict]:
    """custom_id -> component dict, searched through nested containers/rows."""
    found = {}
    for component in payload:
        if "custom_id" in component:
            found[component["custom_id"]] = component
        found.update(custom_ids(component.get("components", [])))
    return found


async def test_raid_card_states():
    open_card = raid.build_raid_view(None, RAID, ROLES, SIGNUPS, raid.OPEN)
    assert open_card.is_components_v2()
    components = custom_ids(open_card.to_components())
    assert set(components) == {raid.SIGNUP_ID, raid.QUICK_ID, raid.ABSENT_ID}  # rest is on the web
    assert components[raid.ABSENT_ID]["emoji"] == {"name": "🚫"}  # :no_entry_sign: converted
    options = components[raid.SIGNUP_ID]["options"]
    assert [(o["label"], o["value"]) for o in options] == [("Tank", "7"), ("Heal", "8")]
    assert not components[raid.SIGNUP_ID]["disabled"]

    pending = custom_ids(
        raid.build_raid_view(None, RAID, ROLES, SIGNUPS, raid.PENDING).to_components()
    )
    assert pending[raid.SIGNUP_ID]["disabled"]
    assert pending[raid.ABSENT_ID]["disabled"]
    assert pending[raid.QUICK_ID]["disabled"]

    final = raid.build_raid_view(None, RAID, ROLES, SIGNUPS, raid.FINAL)
    assert custom_ids(final.to_components()) == {}


async def test_raid_card_text():
    text = json.dumps(raid.build_raid_view(None, RAID, ROLES, SIGNUPS, raid.OPEN).to_components())
    assert "[Molten Core](https://example.com)" in text
    assert "<t:" in text  # Discord timestamps: shown in each reader's timezone
    assert "**1/5** participants" in text


def test_raid_card_roles_one_line_each():
    texts = raid.raid_card_texts(RAID, ROLES, SIGNUPS, raid.OPEN)
    roles_block, absent_block = texts[2], texts[3]
    assert roles_block.splitlines() == [
        "🛡️ **Tank** · 1/2   `1` <@1>",
        "💚 **Heal** · 0/3",
    ]
    assert absent_block == ":no_entry_sign: **Absent** (1)   `2` <@2>"


def test_raid_card_quick_signups():
    signups = [*SIGNUPS, {"userID": 3, "status": raid.UNASSIGNED, "roleID": None, "rank": 3}]
    header, when, roles_block, *_ = raid.raid_card_texts(RAID, ROLES, signups, raid.OPEN)
    assert roles_block.splitlines()[-1] == ":grey_question: **No role** (1)   `3` <@3>"
    assert "**2/5** participants" in when  # counted as coming
    # hidden while nobody used it
    assert "No role" not in raid.raid_card_texts(RAID, ROLES, SIGNUPS, raid.OPEN)[2]


async def test_persistent_registrations():
    signup = ui.DesignerView(raid.SignupRow(None), raid.ButtonsRow(None), timeout=None)
    assert signup.is_persistent()


async def test_role_menu_roundtrip():
    """The published menu is stateless: role ids are read back from the message."""
    roles = [SimpleNamespace(id=i, name=f"role{i}", mention=f"<@&{i}>") for i in (11, 22)]
    view = build_menu_view("Colours", "", roles, single=False)
    assert view.is_components_v2()
    message = SimpleNamespace(components=[_component_factory(c) for c in view.to_components()])
    assert menu_role_ids(message) == {11, 22}


async def test_role_menu_legacy_message():
    """Menus published before Components V2 (top-level action row) still resolve."""
    legacy = {
        "type": 1,
        "components": [
            {
                "type": 3,
                "custom_id": PICK_ID,
                "options": [{"label": "a", "value": "5"}],
            }
        ],
    }
    message = SimpleNamespace(components=[_component_factory(legacy)])
    assert menu_role_ids(message) == {5}


def test_role_menu_offerable():
    """A creator can only offer roles they could hand out themselves."""
    from discord import Permissions

    from megling.cogs.rolemenu import offerable

    class FakeRole:
        def __init__(self, position, **perms):
            self.position = position
            self.permissions = Permissions(**perms)

        def __lt__(self, other):
            return self.position < other.position

    def creator(owner=False, **perms):
        guild = SimpleNamespace(owner_id=1)
        return SimpleNamespace(
            id=1 if owner else 2,
            guild=guild,
            top_role=FakeRole(10),
            guild_permissions=Permissions(**perms),
        )

    member_role = FakeRole(5, send_messages=True)
    mod_role = FakeRole(5, ban_members=True)
    high_role = FakeRole(20)
    assert not offerable(member_role, creator(manage_guild=True))  # no Manage Roles
    assert offerable(member_role, creator(manage_roles=True, send_messages=True))
    assert not offerable(mod_role, creator(manage_roles=True))  # grants a missing perm
    assert not offerable(high_role, creator(manage_roles=True))  # above their top role
    assert offerable(high_role, creator(owner=True))


async def test_roles_beyond_the_menu_limit():
    """Past 25 roles: on the card, not in the menu (assigned on the panel)."""
    roles = [{"roleID": i, "name": f"Role{i}", "icon": "🛡️", "slots": 5} for i in range(40)]
    view = raid.build_raid_view(None, RAID, roles, [], raid.OPEN)
    menu = custom_ids(view.to_components())[raid.SIGNUP_ID]
    assert len(menu["options"]) == raid.SELECT_LIMIT == 25
    texts = raid.raid_card_texts(RAID, roles, [], raid.OPEN)
    assert len(texts[2].splitlines()) == 40
    # the biggest template still leaves room under Discord's 4000-character limit
    assert sum(len(text) for text in texts) < 2500
