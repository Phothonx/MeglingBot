# MeglingBot: conventions

A Pycord 2.8 (slash-only `discord.Bot`) multi-server Discord bot. Read README.md for the
features. Goals: each feature simple to code, simple to use, powerful; multi-server,
secure, logged, up to date with the Discord API.

## Workflow

- Environment: Nix devshell (`flake.nix`), **Python 3.12** pinned (py-cord imports
  `audioop`, removed in 3.13). Runtime deps are listed once in `flake.nix`
  (`pythonDeps`); `pyproject.toml` only configures ruff and pytest.
- Before finishing a change: `ruff format . && ruff check . && pytest`.
- `pytest` needs no Discord connection. `tests/test_browser.py` drives the web panel in
  headless Chromium (Playwright, from the devshell) over the fake guild of
  `tests/fakes.py`: cover every new panel action there, not only in the API tests. Put DB tests on the `tmp_path` fixtures of
  `tests/conftest.py` and never touch the real `db/`. Views must be built inside async
  tests (they need a running loop).
- Do not start the real bot (`python main.py`) without asking: it connects to live
  servers and its background tasks edit real messages.
- The user reviews one area at a time. Discuss feature changes before implementing them.

## Architecture

- `main.py` is bootstrap only. Cogs are loaded in a once-guarded `on_connect`, because views
  and task loops need the running loop. Overriding `on_connect` disables Pycord's
  auto-sync, so `sync_commands()` is called explicitly.
- `megling/events.py` owns **all** error handling (`on_application_command_error`,
  `on_view_error`, `on_modal_error`, `on_error`) and the audit log. Cogs do not define
  `cog_command_error` or per-view `on_error`.
- A feature = `megling/cogs/<name>.py` (+ `megling/db/<name>.py` if it stores data),
  registered in `extloader.extensions`.
- Hot reload (`/owner reload`) re-imports the shared `megling.*` modules too, so module
  globals must tolerate being reloaded.

## Web panel (megling/web)

- aiohttp inside the bot process, started by the raid cog (`before_loop`) and stopped in
  `cog_unload`. A hot reload waits for the old server to release the port.
- Auth is magic links only (`auth.py`: HMAC-signed claims, login 15 min → session cookie
  12 h). `WebPanel.resolve_viewer` re-resolves the member and re-runs `authorize` on every
  `/api/` request. Never trust ids from the client: scope every query to `viewer.guild`
  and check ownership (leader or staff).
- API handlers raise `ApiError(status, message)` and never touch Discord directly. Discord
  side effects go through cog methods (`refresh`, `reschedule`, `start_raid`,
  `cancel_raid`), so the web modules never import a cog module.
- Send Discord ids to the browser as strings. Send times as ISO strings with an offset and
  accept any offset back (`parse_time`).
- Front end: `static/app.js` is vanilla JS. Build the DOM with `h()` and `textContent`,
  **never `innerHTML`**. The CSP forbids inline scripts and styles. Keep it small, with no
  framework and no build step.
- State-changing requests must send a JSON body (the middleware rejects anything else),
  so `api()` always sends one.

## Data

- One SQLite file per feature, through a `Database` subclass (`megling/db/base.py`):
  `SCHEMA` holds idempotent `CREATE … IF NOT EXISTS` statements; `prepare()` (before the
  schema) and `migrate()` (after) hold the rest. A table rewrite backs the file up first
  (`VACUUM INTO <db>.<date>.bak`) and is tested against a DB in the old format.
- Schema design (see `megling/db/raid.py`): integer ids as keys, never names; foreign keys
  with `ON DELETE CASCADE` (enforced: `_connect()` turns them on); explicit `position` /
  `rank` columns for order, never `rowid`; explicit `status` columns instead of states
  inferred from other columns; `NOT NULL`, `CHECK` and `UNIQUE` constraints for every
  invariant, the Python checks being only friendlier errors.
- Any read-then-write (balances, capacity checks, ranks) goes in **one**
  `async with self._transaction()` (BEGIN IMMEDIATE). Never check in one call and write
  in another.
- Rows are `aiosqlite.Row` (`row["col"]` or `row[0]`). Wrap `fetchall()` in `list()`.
- Everything is scoped by `guildID` except raid templates, which belong to a user and
  work across servers.
- Per-server delegated roles live in `megling/db/settings.py` (`GuildRoles`, feature
  keys such as `RAID_LEADER` / `BANKER`). Gate commands with
  `@has_feature_role(FEATURE)` and implement `config` with `configure_feature_role`
  (`megling/checks.py`). The cog needs `self.settings = SettingsDB()`.
- Times are stored as Unix timestamps (`INTEGER`, UTC; `unixepoch()` as SQL default) and
  always **displayed** as Discord timestamps (`<t:…:F>`, `<t:…:R>`), which every reader
  sees in their own timezone. Only user input (`/raid start when:`) is read in the host's
  timezone. Older tables (balance log) still use `CURRENT_TIMESTAMP` (UTC text).

## Discord UI

- Use **Components V2** (`ui.DesignerView` + `ui.Container`/`TextDisplay`/`ActionRow`…)
  for messages that carry interactive components: raid cards, role menus and builders. Use plain embeds for read-only output (balances, history, logs) and for `/embed`.
  A V2 message cannot have `content` or `embeds`.
- Buttons and selects in a `DesignerView` live in `ui.ActionRow` subclasses using the
  `@ui.button` / `@ui.select` decorators. The callback's `self` is the row; reach shared
  state with `self.view`.
- **Persistent** components use fixed `custom_id`s (`feature:action`). Register one
  instance with `bot.add_view(...)` in the cog's `__init__`, send per-message views with
  `store=False`, and resolve the state from the message (id in DB, or the message's own
  components for stateless role menus). A shared registered item is refreshed on every
  click, so read `select.values` **before the first await**.
- Modals: `ui.DesignerModal` with `ui.Label(label, InputText(...), description=...)`.
- Messages that mention many users must not ping them: pass
  `allowed_mentions=AllowedMentions.none()`. The bot-wide default already blocks
  everyone/here/roles.
- Ephemeral policy: no confirmation ephemerals when the result is visible to everyone.
  For example signups answer through `response.edit_message`, and `/raid start` only
  sends the leader an ephemeral link to manage the raid. Keep ephemerals for errors, panels and builders.
- Emojis are written as `:shortcodes:` in the Python code, never as literal emoji
  characters. Message text, TextDisplays, embed descriptions and embed field values render
  them as-is. Wrap with `megling.utils.emojize()` where Discord shows raw text: embed titles
  and field names, button/select emojis, channel names. The web front end is the
  exception, because browsers don't render shortcodes.
- Message style: `:emoji:  **Text**` (two spaces). Validate user URLs with `valid_url`
  and emojis with `parse_emoji` before storing them.
- Server-only commands: `contexts={InteractionContextType.guild}` (not the deprecated
  `guild_only`).

## Code style

- ruff (line length 100, E/W/F/I/UP/B/SIM), 4 spaces, double quotes.
- Each module has a docstring listing its commands, who may use them and its design
  choices. Sections are separated with `# -- Title ----`.
- Logging: module-level `logger = logging.getLogger(__name__)`, `%`-style args,
  `logger.exception` in `except` blocks, schema chatter at DEBUG.
- Task loops die on an unhandled exception: wrap each item/iteration in
  `try/except Exception: logger.exception(...)` and add a `@loop.error` handler.
- Code, comments and bot texts are in English.
