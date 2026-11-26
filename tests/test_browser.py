"""The web panel driven by a real headless browser (Playwright + Chromium).

The API tests call the endpoints directly; these go through app.js, so they
catch front-end mistakes (a field missing from a request, a broken page).
The panel runs for real over a fake guild and a temporary database. Any
JavaScript error or failed API call on the page fails the test.

Needs the devshell (Playwright and its browsers come from nixpkgs); skipped
when Playwright is not installed.
"""

import asyncio
import os
from datetime import datetime, timedelta

import pytest
from fakes import LEADER

playwright_api = pytest.importorskip("playwright.async_api")

from megling.db.raid import ABSENT, IN_ROLE  # noqa: E402


@pytest.fixture
async def page(panel):
    """A logged-in leader's browser tab on the panel."""
    async with playwright_api.async_playwright() as playwright:
        # A host-wide LD_LIBRARY_PATH (audio libraries...) can mix in libraries
        # built for another glibc: the browser gets a clean environment.
        env = {k: v for k, v in os.environ.items() if k != "LD_LIBRARY_PATH"}
        browser = await playwright.chromium.launch(env=env)
        tab = await browser.new_page()
        errors = []
        tab.on("pageerror", lambda error: errors.append(f"JS error: {error}"))
        tab.on("dialog", lambda dialog: dialog.accept())  # confirm() prompts
        tab.set_default_timeout(5000)

        def base(path=""):
            return str(panel.client.make_url(path))

        login = panel.web.login_url(panel.members[LEADER]).split(panel.web.public_url)[1]
        await tab.goto(base(login))
        tab.base = base
        tab.errors = errors
        yield tab
        await browser.close()
        assert errors == []


async def expect_toast(tab, text):
    toast = tab.locator("#toast")
    await toast.filter(has_text=text).wait_for()
    assert "error" not in (await toast.get_attribute("class") or "")


async def fill_role(row, name, icon, slots):
    inputs = row.locator("input")
    await inputs.nth(0).fill(name)
    await inputs.nth(1).fill(icon)
    await inputs.nth(2).fill(str(slots))


async def test_template_editor(page, raid_db):
    # create
    await page.goto(page.base("/#template/"))
    await page.get_by_label("Name").fill("Molten Core")
    rows = page.locator("table.roles tbody tr")
    await fill_role(rows.nth(0), "Tank", ":shield:", 2)
    await page.get_by_role("button", name="+ Add role").click()
    await fill_role(rows.nth(1), "Heal", "💚", 3)
    await page.get_by_role("button", name="Save", exact=True).click()
    await expect_toast(page, "Template saved")
    await page.get_by_role("link", name="Molten Core").click()

    # saving without any change works (regression: the name was not sent)
    await page.get_by_role("heading", name="Molten Core").wait_for()
    await page.get_by_role("button", name="Save", exact=True).click()
    await expect_toast(page, "Template saved")

    # reorder by dragging the handle, rename, save
    await page.get_by_role("link", name="Molten Core").click()
    rows = page.locator("table.roles tbody tr")
    await rows.nth(1).locator(".grip").drag_to(rows.nth(0), target_position={"x": 5, "y": 2})
    await page.get_by_label("Name").fill("MC")
    await page.get_by_role("button", name="Save", exact=True).click()
    await expect_toast(page, "Template saved")
    (template,) = await raid_db.list_templates(LEADER)
    assert template["name"] == "MC"
    roles = await raid_db.get_template_roles(template["templateID"])
    assert [(r["name"], r["icon"], r["slots"]) for r in roles] == [
        ("Heal", "💚", 3),
        ("Tank", "🛡️", 2),
    ]

    # duplicate: prefilled copy, nothing created until saved
    await page.get_by_role("link", name="MC").click()
    await page.get_by_role("button", name="Duplicate").click()
    assert await page.get_by_label("Name").input_value() == "MC (copy)"
    assert len(await raid_db.list_templates(LEADER)) == 1
    await page.get_by_role("button", name="Save", exact=True).click()
    await expect_toast(page, "Template saved")
    assert [t["name"] for t in await raid_db.list_templates(LEADER)] == ["MC", "MC (copy)"]

    # an error keeps the form filled in
    await page.get_by_role("link", name="MC (copy)").click()
    await page.get_by_label("Name").fill("mc")  # taken (case-insensitive)
    await page.get_by_role("button", name="Save", exact=True).click()
    await page.locator("#toast.error").filter(has_text="already have").wait_for()
    assert await page.get_by_label("Name").input_value() == "mc"

    # delete
    await page.get_by_role("button", name="Delete").click()
    await expect_toast(page, "Template deleted")
    assert [t["name"] for t in await raid_db.list_templates(LEADER)] == ["MC"]


async def test_raid_page(page, raid_db, panel):
    template = await raid_db.save_template(
        LEADER, "mc", "", "", "", [("Tank", "🛡️", 1), ("Heal", "💚", 2)]
    )
    starts = int((datetime.now() + timedelta(hours=2)).timestamp())
    raid_id = await raid_db.create_raid(1, 5, LEADER, "Molten Core", starts, template)
    tank, heal = [r["roleID"] for r in await raid_db.get_raid_roles(raid_id)]
    await raid_db.signup(raid_id, 100, IN_ROLE, tank)
    await raid_db.signup(raid_id, 101, IN_ROLE, heal)

    await page.goto(page.base("/#raids"))
    await page.get_by_role("link", name="Molten Core").click()

    async def move(user, option):
        await (
            page.locator(".member", has_text=f"User {user}")
            .locator("select")
            .select_option(label=option)
        )

    def column(title):
        return page.locator(".role").filter(has=page.locator("h3", has_text=title))

    # full role: error toast, nothing moved
    await move(101, "Tank")
    await page.locator("#toast.error").filter(has_text="Tank is full").wait_for()
    await move(100, "Absent")
    await column("Absent").locator(".member", has_text="User 100").wait_for()
    await move(101, "Tank")
    await column("Tank").locator(".member", has_text="User 101").wait_for()
    signups = {s["userID"]: (s["status"], s["roleID"]) for s in await raid_db.get_signups(raid_id)}
    assert signups == {100: (ABSENT, None), 101: (IN_ROLE, tank)}

    # edit the title
    await page.get_by_label("Title").fill("MC tonight")
    await page.get_by_role("button", name="Save", exact=True).click()
    await expect_toast(page, "Raid updated")
    assert (await raid_db.get_raid(raid_id))["title"] == "MC tonight"

    # start: leaves the live list, shows in the history
    await page.get_by_role("button", name="Start raid").click()
    await expect_toast(page, "Raid started")
    await page.goto(page.base("/#history"))
    await page.get_by_text("MC tonight").wait_for()
    await page.get_by_text("User 101").wait_for()
    assert ("start", raid_id) in panel.cog.calls


async def test_a_slow_page_does_not_replace_the_next_one(page):
    """Regression: the raid list answering late used to overwrite the editor."""

    async def slow(route):
        await asyncio.sleep(1)
        await route.continue_()

    await page.route("**/api/raids", slow)
    await page.goto(page.base("/#raids"))
    await page.evaluate("location.hash = '#template/'")
    await page.get_by_role("heading", name="New template").wait_for()
    await asyncio.sleep(1.5)  # the slow raid list has answered by now
    assert await page.get_by_role("heading", name="New template").is_visible()
