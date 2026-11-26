# MeglingBot

A small multi-server Discord bot built on [Pycord](https://pycord.dev). Each feature is
self-contained, simple to use from Discord's own UI (slash commands, menus, modals) and
configured per server.

| Feature | Commands | What it does |
|---|---|---|
| Voice creator | `/vc setup` `claim` `clean` | Join a lobby to get your own temporary voice channel; you manage it with Discord's native channel settings. Empty channels are deleted. |
| Raid planner | `/raid start` `panel` `config` | Signup cards in Discord (role select, Quick signup without a role, Absent). Everything else is on a **web panel**: templates, live raids (move members between roles, change title/time, start, cancel) and history. |
| Balances | `/bal show` `top` `give` `edit` `set` `log` `config` | A per-server currency with a banker role, `+500` / `-30%` expressions, debts and a transaction log. |
| Role menus | `/rolemenu create` | Self-assign role menus built with Discord's role picker. Creators can only offer roles below their own top role. Stateless: deleting the message removes the menu. |
| Embeds | `/embed` | Post embeds from JSON (pasted or as a file) designed on [discohook](https://discohook.org) / [embed.dan.onl](https://embed.dan.onl). |
| Admin | `/ping` `/admin prune` | Latency check, bulk delete. |
| Owner | `/owner reload` `guilds` `shutdown` | Bot-owner only: hot reload, server list, stop. |

## Permissions model

- **Server staff** are recognised by their Discord permissions (Manage Server, Manage
  Messages, Manage Roles…). Each server can adjust who sees what under
  *Server Settings → Integrations*.
- **Delegated roles**: staff can open raid organizing (`/raid config`) and balance
  management (`/bal config`) to a role of their choice. Staff always keep access.
- **Bot owner** commands (`/owner`) check the application owner (or team). Set
  `OWNER_GUILD_ID` to register them only on your own server.
- The bot never pings `@everyone`, `@here` or roles, whatever text users put in
  titles or menus.

## Running

Requirements: [Nix](https://nixos.org) with flakes (provides Python 3.12, the dependencies,
ruff and pytest). With direnv, `cd` into the repo is enough. Otherwise run `nix develop`.

1. Create an application on the [developer portal](https://discord.com/developers/applications),
   enable the **Server Members** privileged intent, and copy the bot token.
2. Create `.env`:

   ```env
   DISCORD_TOKEN=your-token
   # optional: register /owner only on this server
   OWNER_GUILD_ID=123456789012345678

   # raid web panel (defaults shown)
   WEB_HOST=127.0.0.1
   WEB_PORT=8080
   WEB_PUBLIC_URL=http://localhost:8080   # the address users open, e.g. https://raids.example.com
   # WEB_SECRET=...                       # default: generated into db/web_secret
   ```

3. Start it: `python main.py` (devshell) or `nix run` (packaged build).

The bot writes its state to `db/` (one SQLite file per feature, plus `settings.db`) and its
logs to `logs/bot.log`. Both are relative to the working directory, so a deployment just
picks a writable directory.

**Raid web panel**: it is served by the bot itself on `WEB_HOST:WEB_PORT`. To reach it from
outside, put it behind a reverse proxy (Caddy, nginx) or a tunnel with HTTPS, and set
`WEB_PUBLIC_URL` to the public address. There is no password: `/raid panel` gives raid
leaders a personal link valid 15 minutes, which opens a 12-hour session. Access is
re-checked on every request (raid-leader role, server membership). Leaders see their own
raids, staff see all raids of the server. Templates are personal and work on every server.
The template editor has an emoji picker with the server's emojis and the bot's own
application emojis (uploaded under *Emojis* in the developer portal, usable on every
server). The history page lists every started raid of the server with its roster;
cancelled raids are deleted.

**Invite permissions**: View Channels, Send Messages, Embed Links, Read Message History,
Manage Messages, Manage Roles, Manage Channels, Move Members, Connect, Use External Emojis
(raid cards can use emojis from other servers and the bot's own emojis). Role menus can only
hand out roles placed below the bot's highest role.

## Logs

`logs/bot.log` (rotating, 5 × 1 MB) and the console receive:

- `megling.audit`: every slash command with its options, who ran it and where, plus
  denied attempts.
- errors from commands, buttons, menus, modals and background tasks, with a traceback and
  the server/user context. The user gets an ephemeral "unexpected error" message instead
  of Discord's "interaction failed".
- feature events: balance changes, signups, role menu changes, guild joins and leaves.
- web panel logins and every action taken on it (`Web: moved user … in raid …`).

## Development

```sh
pytest           # tests (no Discord connection needed), including the web panel in a
                 # headless Chromium (tests/test_browser.py, browsers from the devshell)
ruff check .     # lint
ruff format .    # format
```

Layout:

```
main.py                 bootstrap: logging, intents, allowed mentions, startup
megling/
  events.py             audit log + every error handler
  checks.py             delegated-role checks shared by features
  extloader.py          (re)loads the cogs, hot reload included
  logsetup.py           logging configuration
  utils.py              shared parsers (emoji, URLs, message components)
  cogs/<feature>.py     one feature per file: commands, views, modals
  db/<feature>.py       one database manager per feature (aiosqlite)
  db/base.py            shared connection/transaction/migration plumbing
  db/settings.py        per-server settings shared by features
  web/server.py         web panel HTTP server: magic-link auth, sessions, security headers
  web/raid_api.py       raid panel JSON API
  web/static/           the panel page (HTML + CSS + vanilla JS, no build step)
tests/                  pytest suite
```

See [CLAUDE.md](CLAUDE.md) for the conventions used across the codebase.
