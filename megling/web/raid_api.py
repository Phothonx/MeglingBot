"""JSON API of the raid panel (mounted on megling.web.server.WebPanel).

    GET    /api/raids                  live raids: yours, or the server's for staff
    GET    /api/raids/{id}             one raid with roles and roster
    PATCH  /api/raids/{id}             {title?, time?} edit / postpone
    POST   /api/raids/{id}/move        {user, role} move a member: role is a role id,
                                       "unassigned" or "absent"
    POST   /api/raids/{id}/start       freeze the card; the raid joins the history
    POST   /api/raids/{id}/cancel      delete the raid
    GET    /api/templates              your templates
    PUT    /api/templates              {id?, name, description, url, image, roles}
                                       create, or replace template `id` (renaming it)
    DELETE /api/templates/{id}         delete one
    GET    /api/history                the server's started raids
    GET    /api/emojis                 emoji picker: server, bot and standard emojis

Discord ids are sent as strings (they overflow JavaScript numbers). Times are
stored as Unix timestamps; they go out as ISO strings with an offset and come
back as ISO strings with any offset (the browser's).

Discord side effects (refreshing the card, pings) go through the raid cog,
passed in as `cog`, so this module never imports the cog module.
"""

import json
import logging
import time
from datetime import datetime
from functools import cache

import emoji as emoji_lib
from aiohttp import web

from megling.db.raid import ABSENT, IN_ROLE, PENDING, STARTED, UNASSIGNED
from megling.utils import parse_emoji, valid_url
from megling.web.server import ApiError, Viewer

logger = logging.getLogger(__name__)
audit = logging.getLogger("megling.audit")

# Only the first 25 roles fit in the Discord signup menu; the rest are assigned
# on the panel. The cap keeps the card under Discord's 4000-character limit.
MAX_ROLES = 40
MAX_SLOTS = 99


# -- Validation (pure, unit-tested) --------------------------------------------------


def _text(body: dict, key: str, max_length: int, required: bool = False) -> str:
    value = body.get(key) or ""
    if not isinstance(value, str):
        raise ApiError(400, f"{key} must be text")
    value = value.strip()
    if required and not value:
        raise ApiError(400, f"{key} is required")
    if len(value) > max_length:
        raise ApiError(400, f"{key} is too long (max {max_length})")
    return value


def parse_template(body: dict) -> tuple[str, str, str, str, list[tuple[str, str, int]]]:
    """Validate a template payload: (name, description, url, image, roles)."""
    name = _text(body, "name", 50, required=True)
    description = _text(body, "description", 1000)
    url = _text(body, "url", 500)
    image = _text(body, "image", 500)
    for label, link in (("Title link", url), ("Image", image)):
        if link and not valid_url(link):
            raise ApiError(400, f"{label} must be an http(s) link")

    raw_roles = body.get("roles")
    if not isinstance(raw_roles, list) or not raw_roles:
        raise ApiError(400, "A template needs at least one role")
    if len(raw_roles) > MAX_ROLES:
        raise ApiError(400, f"A template can have at most {MAX_ROLES} roles")
    roles, seen = [], set()
    for raw in raw_roles:
        if not isinstance(raw, dict):
            raise ApiError(400, "Invalid role")
        role_name = _text(raw, "name", 20, required=True)
        if role_name.lower() in seen or role_name.lower() in (ABSENT, UNASSIGNED):
            raise ApiError(400, f"Role name {role_name!r} is used twice or reserved")
        seen.add(role_name.lower())
        emoji = parse_emoji(_text(raw, "icon", 60, required=True))
        if emoji is None:
            raise ApiError(400, f"The icon of {role_name!r} is not an emoji")
        slots = raw.get("slots")
        if not isinstance(slots, int) or isinstance(slots, bool) or not 1 <= slots <= MAX_SLOTS:
            raise ApiError(400, f"Slots of {role_name!r} must be between 1 and {MAX_SLOTS}")
        roles.append((role_name, str(emoji), slots))
    return name, description, url, image, roles


def parse_time(text) -> int:
    """An ISO time (any offset; naive = host-local) -> a future Unix timestamp."""
    if not isinstance(text, str):
        raise ApiError(400, "time must be an ISO date")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError as error:
        raise ApiError(400, "time must be an ISO date") from error
    timestamp = int(moment.timestamp())
    if timestamp <= time.time():
        raise ApiError(400, "That time is in the past")
    return timestamp


def iso(timestamp: int) -> str:
    """Unix timestamp -> ISO with the host's offset, for browsers."""
    return datetime.fromtimestamp(timestamp).astimezone().isoformat()


def icon_url(icon: str) -> str | None:
    """Image of a custom emoji (browsers can't render <:name:id>)."""
    emoji = parse_emoji(icon)
    return emoji.url if emoji is not None and emoji.id else None


@cache
def unicode_emojis() -> list[dict]:
    """Every standard emoji with its searchable names, for the picker.

    Skin-tone variants are left out (the base emoji covers them) and so are
    the newest emojis, which Discord clients may not render yet.
    """
    entries = []
    for char, data in emoji_lib.EMOJI_DATA.items():
        if (
            data.get("status") != emoji_lib.STATUS["fully_qualified"]
            or "skin_tone" in data["en"]
            or data.get("E", 0) > 15
        ):
            continue
        names = {data["en"], *data.get("alias", [])}
        entries.append({"e": char, "n": " ".join(n.strip(":").replace("_", " ") for n in names)})
    return entries


async def read_json(request: web.Request) -> dict:
    try:
        body = await request.json()
    except json.JSONDecodeError as error:
        raise ApiError(400, "Invalid JSON") from error
    if not isinstance(body, dict):
        raise ApiError(400, "Expected a JSON object")
    return body


# -- Handlers -----------------------------------------------------------------------------


def role_json(role) -> dict:
    out = {"name": role["name"], "icon": role["icon"], "icon_url": icon_url(role["icon"])}
    return out | {"slots": role["slots"]}


def signup_role(signup) -> str:
    """A signup's place as the panel names it: a role id, "unassigned" or "absent"."""
    return str(signup["roleID"]) if signup["status"] == IN_ROLE else signup["status"]


class RaidAPI:
    def __init__(self, cog):
        self.cog = cog
        self.db = cog.db

    def routes(self) -> list[web.RouteDef]:
        return [
            web.get("/api/raids", self.list_raids),
            web.get("/api/raids/{id:\\d+}", self.get_raid),
            web.patch("/api/raids/{id:\\d+}", self.edit_raid),
            web.post("/api/raids/{id:\\d+}/move", self.move),
            web.post("/api/raids/{id:\\d+}/start", self.start),
            web.post("/api/raids/{id:\\d+}/cancel", self.cancel),
            web.get("/api/templates", self.list_templates),
            web.put("/api/templates", self.save_template),
            web.delete("/api/templates/{id:\\d+}", self.delete_template),
            web.get("/api/history", self.history),
            web.get("/api/emojis", self.emojis),
        ]

    @staticmethod
    def _member(viewer: Viewer, user_id: int) -> dict:
        member = viewer.guild.get_member(user_id)
        return {
            "id": str(user_id),
            "name": member.display_name if member else f"User {user_id}",
            "avatar": member.display_avatar.url if member else None,
        }

    async def _raid(self, request: web.Request):
        """The requested live raid, if the viewer may manage it (leader or staff)."""
        viewer: Viewer = request["viewer"]
        raid = await self.db.get_raid(int(request.match_info["id"]))
        if (
            raid is None
            or raid["status"] == STARTED
            or raid["guildID"] != viewer.guild.id
            or not (viewer.is_staff or raid["leaderID"] == viewer.member.id)
        ):
            raise ApiError(404, "This raid doesn't exist or is not yours")
        return raid

    def _audit(self, request: web.Request, action: str, *args) -> None:
        viewer: Viewer = request["viewer"]
        audit.info(
            "Web: " + action + " — by %s (%s) in guild %s",
            *args,
            viewer.member,
            viewer.member.id,
            viewer.guild.id,
        )

    # -- Raids -----------------------------------------------------------------------

    async def list_raids(self, request: web.Request) -> web.Response:
        viewer: Viewer = request["viewer"]
        leader = None if viewer.is_staff else viewer.member.id
        raids = []
        for raid in await self.db.get_guild_raids(viewer.guild.id, leader):
            roles = await self.db.get_raid_roles(raid["raidID"])
            signups = await self.db.get_signups(raid["raidID"])
            raids.append(
                {
                    "id": raid["raidID"],
                    "title": raid["title"],
                    "time": iso(raid["startsAt"]),
                    "leader": self._member(viewer, raid["leaderID"]),
                    "signed": sum(1 for s in signups if s["status"] != ABSENT),
                    "capacity": sum(r["slots"] for r in roles),
                    "pending": raid["status"] == PENDING,
                }
            )
        return web.json_response(raids)

    async def get_raid(self, request: web.Request) -> web.Response:
        viewer: Viewer = request["viewer"]
        raid = await self._raid(request)
        roles = await self.db.get_raid_roles(raid["raidID"])
        signups = await self.db.get_signups(raid["raidID"])
        return web.json_response(
            {
                "id": raid["raidID"],
                "title": raid["title"],
                "time": iso(raid["startsAt"]),
                "leader": self._member(viewer, raid["leaderID"]),
                "pending": raid["status"] == PENDING,
                "roles": [{"id": str(r["roleID"]), **role_json(r)} for r in roles],
                "signups": [
                    {**self._member(viewer, s["userID"]), "role": signup_role(s), "rank": s["rank"]}
                    for s in signups
                ],
            }
        )

    async def edit_raid(self, request: web.Request) -> web.Response:
        raid = await self._raid(request)
        body = await read_json(request)
        title = (_text(body, "title", 100) if "title" in body else "") or None
        starts_at = parse_time(body["time"]) if "time" in body else None
        await self.cog.reschedule(raid["raidID"], title=title, starts_at=starts_at)
        self._audit(request, "edited raid %s (title=%r, time=%s)", raid["raidID"], title, starts_at)
        return web.json_response({"ok": True})

    async def move(self, request: web.Request) -> web.Response:
        raid = await self._raid(request)
        body = await read_json(request)
        try:
            user_id = int(body.get("user"))
        except (TypeError, ValueError) as error:
            raise ApiError(400, "Invalid user") from error
        target = body.get("role")
        if not any(s["userID"] == user_id for s in await self.db.get_signups(raid["raidID"])):
            raise ApiError(404, "This member is not signed up")
        if target in (ABSENT, UNASSIGNED):  # no slot limit
            moved = await self.db.signup(raid["raidID"], user_id, target)
            label = target
        else:
            roles = {str(r["roleID"]): r for r in await self.db.get_raid_roles(raid["raidID"])}
            role = roles.get(str(target))
            if role is None:
                raise ApiError(400, "Unknown role")
            moved = await self.db.signup(raid["raidID"], user_id, IN_ROLE, role["roleID"])
            label = role["name"]
            if not moved:
                raise ApiError(409, f"{label} is full")
        await self.cog.refresh(raid["raidID"])
        self._audit(request, "moved user %s to %r in raid %s", user_id, label, raid["raidID"])
        return web.json_response({"ok": True})

    async def start(self, request: web.Request) -> web.Response:
        raid = await self._raid(request)
        await self.cog.start_raid(raid["raidID"])
        self._audit(request, "started raid %s", raid["raidID"])
        return web.json_response({"ok": True})

    async def cancel(self, request: web.Request) -> web.Response:
        raid = await self._raid(request)
        await self.cog.cancel_raid(raid["raidID"])
        self._audit(request, "cancelled raid %s", raid["raidID"])
        return web.json_response({"ok": True})

    # -- Templates (personal: they follow you across servers) ------------------------------

    async def list_templates(self, request: web.Request) -> web.Response:
        owner = request["viewer"].member.id
        templates = []
        for template in await self.db.list_templates(owner):
            roles = await self.db.get_template_roles(template["templateID"])
            templates.append(
                {
                    "id": str(template["templateID"]),
                    "name": template["name"],
                    "description": template["description"],
                    "url": template["url"],
                    "image": template["image"],
                    "roles": [role_json(r) for r in roles],
                }
            )
        return web.json_response(templates)

    async def save_template(self, request: web.Request) -> web.Response:
        body = await read_json(request)
        name, description, url, image, roles = parse_template(body)
        template_id = body.get("id")  # absent when creating or duplicating
        if template_id is not None:
            try:
                template_id = int(template_id)
            except (TypeError, ValueError) as error:
                raise ApiError(400, "Invalid template id") from error
        owner = request["viewer"].member.id
        saved = await self.db.save_template(
            owner, name, description, url, image, roles, template_id
        )
        if saved is None:
            if template_id is not None and not await self.db.get_template(owner, template_id):
                raise ApiError(404, "No such template")
            raise ApiError(409, f"You already have a template named {name!r}")
        self._audit(request, "saved template %s %r", saved, name)
        return web.json_response({"ok": True, "id": str(saved)})

    async def delete_template(self, request: web.Request) -> web.Response:
        template_id = int(request.match_info["id"])
        if not await self.db.delete_template(request["viewer"].member.id, template_id):
            raise ApiError(404, "No such template")
        self._audit(request, "deleted template %s", template_id)
        return web.json_response({"ok": True})

    # -- History ---------------------------------------------------------------------------

    async def history(self, request: web.Request) -> web.Response:
        viewer: Viewer = request["viewer"]
        entries = []
        for raid in await self.db.get_history(viewer.guild.id, 50):
            roles = await self.db.get_raid_roles(raid["raidID"])
            signups = await self.db.get_signups(raid["raidID"])
            groups = [
                (role_json(r), [s for s in signups if s["roleID"] == r["roleID"]]) for r in roles
            ]
            unassigned = [s for s in signups if s["status"] == UNASSIGNED]
            if unassigned:
                groups.append(({"name": "No role", "icon": "❔", "icon_url": None}, unassigned))
            entries.append(
                {
                    "title": raid["title"],
                    "time": iso(raid["startsAt"]),
                    "leader": self._member(viewer, raid["leaderID"]),
                    "roster": [
                        {
                            **role,
                            "members": [self._member(viewer, s["userID"])["name"] for s in members],
                        }
                        for role, members in groups
                        if members
                    ],
                }
            )
        return web.json_response(entries)

    # -- Emoji picker ------------------------------------------------------------------

    async def emojis(self, request: web.Request) -> web.Response:
        """Everything the picker offers: the server's custom emojis (usable
        anywhere the bot has Use External Emojis), the application's own (usable
        on every server, like Nitro emojis — uploaded in the developer portal)
        and the standard emojis with their names, for search."""
        viewer: Viewer = request["viewer"]

        def entry(emoji) -> dict:
            return {"name": emoji.name, "text": str(emoji), "url": emoji.url}

        response = web.json_response(
            {
                "server": [entry(e) for e in viewer.guild.emojis if e.available],
                "bot": [entry(e) for e in self.cog.bot.app_emojis],
                "unicode": unicode_emojis(),
            }
        )
        response.enable_compression()  # ~90 KB of emoji names, shrinks well
        return response
