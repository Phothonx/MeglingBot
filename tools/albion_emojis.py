"""Build Discord emoji images for Albion Online: every T8 weapon and every battle mount.

    python tools/albion_emojis.py [output_dir]      (default: emojis/albion)

Writes 128 px PNGs named after the emoji they become (weapons/great_fire_staff.png,
mounts/gold_behemoth.png), ready to upload as application emojis in the Discord
developer portal (Emojis tab). Re-run after a game update to pick up new items.

Sources:
    item list  https://github.com/ao-data/ao-bin-dumps (formatted/items.txt)
    images     https://render.albiononline.com (official item render service)
"""

import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

ITEMS_URL = "https://raw.githubusercontent.com/ao-data/ao-bin-dumps/master/formatted/items.txt"
RENDER_URL = "https://render.albiononline.com/v1/item/{}.png?quality=1&size=128"
TIER_PREFIX = re.compile(r"^(Beginner|Novice|Journeyman|Adept|Expert|Master|Grandmaster|Elder)'s ")

# Battle mounts that are regular items (the others come from season chests and
# are matched by their Crystal/Gold/Silver/Bronze variants).
REGULAR_BATTLE_MOUNTS = [
    "T8_MOUNT_MAMMOTH_BATTLE@1",
    "T7_MOUNT_SWAMPDRAGON_BATTLE",
    "T7_MOUNT_ARMORED_SWAMPDRAGON_BATTLE",
    "T6_MOUNT_SIEGE_BALLISTA",
]
SEASON_MOUNT = re.compile(r"^UNIQUE_MOUNT_[A-Z_]+_(CRYSTAL|GOLD|SILVER|BRONZE)$")
WEAPON = re.compile(r"^T8_(MAIN|2H)_(?!TOOL_)[A-Z0-9_]+$")


def emoji_name(display_name: str) -> str:
    """Discord emoji names: 2-32 characters among letters, digits and _."""
    name = TIER_PREFIX.sub("", display_name).lower().replace("'", "")
    return re.sub(r"[^a-z0-9]+", "_", name).strip("_")[:32]


def load_items() -> dict[str, str]:
    """Item id -> English display name."""
    with urllib.request.urlopen(ITEMS_URL, timeout=30) as response:
        text = response.read().decode("utf-8")
    items = {}
    for line in text.splitlines():
        parts = [part.strip() for part in line.split(":")]
        if len(parts) >= 3 and parts[2]:
            items[parts[1]] = ":".join(parts[2:])
    return items


def select(items: dict[str, str]) -> dict[str, dict[str, str]]:
    """{"weapons": {emoji_name: item_id}, "mounts": {...}}"""
    weapons = {}
    for item_id in items:
        if WEAPON.match(item_id):
            # Some T8 weapons carry a unique name ("Vendetta's Wrath"); the
            # T4 name ("Adept's Great Fire Staff") is the generic one.
            generic = items.get("T4" + item_id[2:], items[item_id])
            weapons[emoji_name(generic)] = item_id
    mounts = {emoji_name(items[i]): i for i in REGULAR_BATTLE_MOUNTS if i in items}
    mounts |= {emoji_name(items[i]): i for i in items if SEASON_MOUNT.match(i)}
    return {"weapons": weapons, "mounts": mounts}


def download(item_id: str, path: Path) -> str | None:
    """Save one render; returns the item id if the render service has none."""
    url = RENDER_URL.format(urllib.parse.quote(item_id))
    try:
        with urllib.request.urlopen(url, timeout=30) as response:
            path.write_bytes(response.read())
    except urllib.error.HTTPError:
        return item_id
    return None


def main() -> None:
    out = Path(sys.argv[1] if len(sys.argv) > 1 else "emojis/albion")
    groups = select(load_items())
    jobs = []
    for group, entries in groups.items():
        (out / group).mkdir(parents=True, exist_ok=True)
        jobs += [(item_id, out / group / f"{name}.png") for name, item_id in entries.items()]
    with ThreadPoolExecutor(max_workers=8) as pool:
        missing = [item for item in pool.map(lambda job: download(*job), jobs) if item]
    for group in groups:
        print(f"{group}: {len(list((out / group).glob('*.png')))} emojis in {out / group}")
    if missing:
        print("No render for:", ", ".join(missing))


if __name__ == "__main__":
    main()
