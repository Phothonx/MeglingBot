"""Small helpers shared by the cogs: input parsing, emojis, message inspection."""

import re
import unicodedata
from collections.abc import Iterator
from urllib.parse import urlparse

import emoji as emoji_lib
from discord import PartialEmoji

CUSTOM_EMOJI_PATTERN = re.compile(r"<a?:\w+:\d{13,20}>")  # snowflake ids
SHORTCODE_PATTERN = re.compile(r":[\w+-]+:")


def parse_emoji(text: str) -> PartialEmoji | None:
    """Parse a custom discord emoji (<:name:id>), a unicode emoji, or a
    :shortcode: as copied from Discord's emoji picker."""
    text = text.strip()
    if CUSTOM_EMOJI_PATTERN.fullmatch(text):
        return PartialEmoji.from_str(text)
    if SHORTCODE_PATTERN.fullmatch(text):
        text = emoji_lib.emojize(text, language="alias")  # unknown names pass through
    if emoji_lib.is_emoji(text):  # any single emoji: keycaps, flags, ZWJ sequences…
        return PartialEmoji(name=text)
    if text and all(unicodedata.category(char) in {"So", "Sk", "Cf", "Mn"} for char in text):
        return PartialEmoji(name=text)
    return None


def emojize(text: str) -> str:
    """Replace :shortcodes: with the emojis themselves.

    The code writes emojis as :shortcodes:. Message text, embed descriptions
    and embed field values render them on their own; wrap with this the places
    Discord shows text as-is: embed titles and field names, component emojis
    (buttons, selects) and channel names.
    """
    return emoji_lib.emojize(text, language="alias")


def valid_url(text: str | None) -> bool:
    """True for well-formed http(s) URLs — the only schemes Discord embeds accept."""
    if not text:
        return False
    parsed = urlparse(text.strip())
    return parsed.scheme in ("http", "https") and bool(parsed.netloc)


def iter_components(components: list) -> Iterator:
    """Every component of a message, nested ones included (containers, rows...)."""
    for component in components:
        yield component
        yield from iter_components(getattr(component, "components", None) or [])
