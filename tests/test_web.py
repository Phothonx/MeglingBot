"""Web panel: tokens, validation, and the API end to end against a fake bot."""

from datetime import UTC, datetime, timedelta

import pytest
from fakes import GUILD, LEADER, OTHER, SECRET, login

from megling.db.raid import IN_ROLE
from megling.web import auth
from megling.web.raid_api import parse_template, parse_time
from megling.web.server import ApiError

# -- Tokens ---------------------------------------------------------------------------


def test_token_roundtrip():
    token = auth.sign(SECRET, auth.LOGIN, LEADER, GUILD, 60)
    assert auth.verify(SECRET, token, auth.LOGIN) == (LEADER, GUILD)


def test_token_rejections():
    token = auth.sign(SECRET, auth.LOGIN, LEADER, GUILD, 60)
    assert auth.verify(SECRET, token, auth.SESSION) is None  # wrong kind
    assert auth.verify(b"other-secret", token, auth.LOGIN) is None  # wrong secret
    body, mac = token.split(".")
    forged = auth.sign(SECRET, auth.LOGIN, OTHER, GUILD, 60).split(".")[0]
    assert auth.verify(SECRET, f"{forged}.{mac}", auth.LOGIN) is None  # tampered claims
    assert auth.verify(SECRET, auth.sign(SECRET, auth.LOGIN, LEADER, GUILD, -1), auth.LOGIN) is None
    for junk in (None, "", "abc", "a.b.c", "!!.??"):
        assert auth.verify(SECRET, junk, auth.LOGIN) is None


# -- Validation -----------------------------------------------------------------------

TEMPLATE = {
    "name": " Molten Core ",
    "description": "Bring fire resistance",
    "url": "",
    "image": "https://example.com/mc.png",
    "roles": [{"name": "Tank", "icon": ":shield:", "slots": 2}],
}


def test_parse_template():
    name, description, url, image, roles = parse_template(TEMPLATE)
    assert (name, url) == ("Molten Core", "")
    assert roles == [("Tank", "🛡️", 2)]  # shortcodes are normalized


def test_parse_template_accepts_max_roles():
    roles = [{"name": f"r{i}", "icon": "🛡️", "slots": 1} for i in range(40)]
    assert len(parse_template({**TEMPLATE, "roles": roles})[4]) == 40


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"image": "javascript:alert(1)"},
        {"roles": []},
        {"roles": [{"name": "Tank", "icon": "nope", "slots": 2}]},
        {"roles": [{"name": "Tank", "icon": "🛡️", "slots": 0}]},
        {"roles": [{"name": "Tank", "icon": "🛡️", "slots": True}]},
        {"roles": [{"name": "Absent", "icon": "🛡️", "slots": 1}]},  # reserved
        {"roles": [{"name": "unassigned", "icon": "🛡️", "slots": 1}]},  # reserved
        {"roles": [{"name": "Tank", "icon": "🛡️", "slots": 1}] * 2},  # duplicate
        {"roles": [{"name": f"r{i}", "icon": "🛡️", "slots": 1} for i in range(41)]},  # MAX_ROLES + 1
    ],
)
def test_parse_template_rejects(change):
    with pytest.raises(ApiError):
        parse_template({**TEMPLATE, **change})


def test_parse_time_returns_timestamps():
    future = (datetime.now().astimezone() + timedelta(days=1)).replace(microsecond=0)
    assert parse_time(future.isoformat()) == int(future.timestamp())
    # the same instant written with another offset
    assert parse_time(future.astimezone(UTC).isoformat()) == int(future.timestamp())
    with pytest.raises(ApiError):
        parse_time((datetime.now().astimezone() - timedelta(hours=1)).isoformat())
    with pytest.raises(ApiError):
        parse_time("tomorrow")


# -- API end to end -------------------------------------------------------------------


async def create_raid(raid_db, leader=LEADER):
    """A raid with Tank (1 slot, user 100) and Heal (2 slots, user 101); returns
    (raid id, {role name: role id as the API sends it})."""
    template = await raid_db.save_template(
        leader, "mc", "", "", "", [("Tank", "🛡️", 1), ("Heal", "💚", 2)]
    )
    starts = int((datetime.now() + timedelta(hours=2)).timestamp())
    raid_id = await raid_db.create_raid(GUILD, 5, leader, "Molten Core", starts, template)
    roles = {r["name"]: r["roleID"] for r in await raid_db.get_raid_roles(raid_id)}
    await raid_db.signup(raid_id, 100, IN_ROLE, roles["Tank"])
    await raid_db.signup(raid_id, 101, IN_ROLE, roles["Heal"])
    return raid_id, {name: str(role_id) for name, role_id in roles.items()}


async def test_requires_a_session(panel):
    response = await panel.client.get("/api/raids")
    assert response.status == 401
    assert (await panel.client.get("/login?t=forged")).status == 401


async def test_security_headers(panel):
    response = await panel.client.get("/")
    assert response.status == 200
    assert "frame-ancestors 'none'" in response.headers["Content-Security-Policy"]
    assert response.headers["Referrer-Policy"] == "no-referrer"
    assert response.headers["Cache-Control"] == "no-cache"  # panel updates show at once
    assert (await panel.client.get("/api/raids")).headers["Cache-Control"] == "no-store"


async def test_raid_management(panel, raid_db):
    raid_id, roles = await create_raid(raid_db)
    tank, heal = roles["Tank"], roles["Heal"]
    await login(panel, LEADER)
    client = panel.client

    raids = await (await client.get("/api/raids")).json()
    assert [r["id"] for r in raids] == [raid_id]
    raid = await (await client.get(f"/api/raids/{raid_id}")).json()
    assert [(r["id"], r["name"]) for r in raid["roles"]] == [(tank, "Tank"), (heal, "Heal")]
    assert {s["id"]: s["role"] for s in raid["signups"]} == {"100": tank, "101": heal}

    # move: full role refused, absent allowed, then the freed slot is usable
    response = await client.post(f"/api/raids/{raid_id}/move", json={"user": "101", "role": tank})
    assert response.status == 409
    assert (
        await client.post(f"/api/raids/{raid_id}/move", json={"user": "100", "role": "absent"})
    ).ok
    assert (await client.post(f"/api/raids/{raid_id}/move", json={"user": "101", "role": tank})).ok
    # unknown role (or a role name instead of an id) is refused
    response = await client.post(f"/api/raids/{raid_id}/move", json={"user": "101", "role": "Tank"})
    assert response.status == 400
    response = await client.post(
        f"/api/raids/{raid_id}/move", json={"user": "100", "role": "unassigned"}
    )
    assert response.ok  # "No role" has no slot limit
    assert ("refresh", raid_id) in panel.cog.calls

    later = (datetime.now().astimezone() + timedelta(days=2)).replace(second=0, microsecond=0)
    response = await client.patch(f"/api/raids/{raid_id}", json={"time": later.isoformat()})
    assert response.ok
    assert (await raid_db.get_raid(raid_id))["startsAt"] == int(later.timestamp())

    assert (await client.post(f"/api/raids/{raid_id}/start", json={})).ok
    (entry,) = await (await client.get("/api/history")).json()
    assert entry["title"] == "Molten Core"
    assert [(r["name"], r["members"]) for r in entry["roster"]] == [
        ("Tank", ["User 101"]),
        ("No role", ["User 100"]),
    ]
    # a started raid is history: no longer listed nor manageable
    assert await (await client.get("/api/raids")).json() == []
    assert (await client.post(f"/api/raids/{raid_id}/cancel", json={})).status == 404


async def test_state_changes_require_json(panel, raid_db):
    raid_id, _ = await create_raid(raid_db)
    await login(panel, LEADER)
    response = await panel.client.post(f"/api/raids/{raid_id}/cancel", data="x=1")
    assert response.status == 415  # a cross-site form post can't do this
    assert await raid_db.get_raid(raid_id) is not None


async def test_leaders_only_see_their_raids(panel, raid_db):
    raid_id, _ = await create_raid(raid_db, leader=LEADER)
    await login(panel, OTHER)
    assert await (await panel.client.get("/api/raids")).json() == []
    assert (await panel.client.get(f"/api/raids/{raid_id}")).status == 404
    assert (await panel.client.post(f"/api/raids/{raid_id}/cancel", json={})).status == 404


async def test_losing_the_role_ends_access(panel):
    await login(panel, OTHER)
    assert (await panel.client.get("/api/me")).ok
    panel.allowed.discard(OTHER)
    assert (await panel.client.get("/api/me")).status == 403


async def test_templates(panel):
    await login(panel, LEADER)
    client = panel.client
    assert (await client.put("/api/templates", json=TEMPLATE)).ok
    templates = await (await client.get("/api/templates")).json()
    assert templates[0]["name"] == "Molten Core"
    assert templates[0]["roles"][0]["icon"] == "🛡️"
    response = await client.put("/api/templates", json={**TEMPLATE, "roles": []})
    assert response.status == 400
    assert "at least one role" in (await response.json())["error"]
    assert (await client.delete(f"/api/templates/{templates[0]['id']}", json={})).ok
    assert await (await client.get("/api/templates")).json() == []


async def test_emoji_picker(panel):
    await login(panel, LEADER)
    emojis = await (await panel.client.get("/api/emojis")).json()
    assert [e["text"] for e in emojis["server"]] == ["<:tank:111111111111111111>"]
    assert [e["text"] for e in emojis["bot"]] == ["<:megling:333333333333333333>"]
    standard = {e["e"]: e["n"] for e in emojis["unicode"]}
    assert "shield" in standard["🛡️"]
    assert not any("skin tone" in names for names in standard.values())
    # what the picker inserts is accepted by the template validation
    roles = [{"name": "Tank", "icon": emojis["bot"][0]["text"], "slots": 2}]
    assert (await panel.client.put("/api/templates", json={**TEMPLATE, "roles": roles})).ok


async def test_rename_and_duplicate_templates(panel):
    await login(panel, LEADER)
    client = panel.client
    assert (await client.put("/api/templates", json=TEMPLATE)).ok
    # duplicate = save a copy under a new name, without an id
    copy = {**TEMPLATE, "name": "Molten Core (copy)"}
    copy_id = (await (await client.put("/api/templates", json=copy)).json())["id"]
    # a new template can't take an existing name, whatever the case
    response = await client.put("/api/templates", json={**TEMPLATE, "name": "molten core"})
    assert response.status == 409
    # rename the copy (a name with a slash is fine: URLs use ids)
    renamed = {**TEMPLATE, "name": "MC / hardmode", "id": copy_id}
    assert (await client.put("/api/templates", json=renamed)).ok
    templates = await (await client.get("/api/templates")).json()
    assert [(t["id"], t["name"]) for t in templates] == [
        (copy_id, "MC / hardmode"),
        (templates[1]["id"], "Molten Core"),
    ]
    # someone else's template id is not yours to replace
    response = await client.put("/api/templates", json={**TEMPLATE, "name": "x", "id": "999"})
    assert response.status == 404
