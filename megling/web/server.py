"""The web panel's HTTP server: aiohttp, running inside the bot's process.

Running in-process means a change made on the panel can update the Discord
messages right away, with the same database managers and no sync to manage.

Access is by magic link only: a slash command hands an ephemeral, signed link
(``/login?t=…``, valid 15 min) that turns into a 12 h session cookie. Every
API request re-resolves the member from the bot's cache and re-checks the
feature's permission, so losing the role (or leaving the server) ends access
immediately.

Hardening: HttpOnly + SameSite=Strict cookie (Secure over https), state
changes only accept JSON bodies (no cross-site form posts, no CORS), strict
CSP, no Referer leaks, and no access log (login URLs carry tokens).

Configuration (.env):
    WEB_HOST        interface to listen on (default 127.0.0.1)
    WEB_PORT        port (default 8080)
    WEB_PUBLIC_URL  URL users reach the panel at (default http://localhost:PORT)
    WEB_SECRET      signing secret (default: generated into db/web_secret)
"""

import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from os import getenv
from pathlib import Path

import discord
from aiohttp import web

from megling.web import auth

logger = logging.getLogger(__name__)
audit = logging.getLogger("megling.audit")

STATIC = Path(__file__).parent / "static"
COOKIE = "megling_session"

SECURITY_HEADERS = {
    "Content-Security-Policy": (
        "default-src 'self'; img-src 'self' https: data:; frame-ancestors 'none';"
        " base-uri 'none'; form-action 'none'"
    ),
    "Referrer-Policy": "no-referrer",
    "X-Content-Type-Options": "nosniff",
}

EXPIRED_PAGE = """<!doctype html><meta charset="utf-8"><title>Link expired</title>
<link rel="stylesheet" href="/static/style.css"><main class="center"><h1>Link expired</h1>
<p>Run <code>/raid panel</code> in Discord to get a new one.</p></main>"""


class ApiError(Exception):
    """Raised by handlers; becomes a JSON ``{"error": message}`` response."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class Viewer:
    """Who is using the panel, resolved fresh from the bot cache on each request."""

    member: discord.Member

    @property
    def guild(self) -> discord.Guild:
        return self.member.guild

    @property
    def is_staff(self) -> bool:
        return self.member.guild_permissions.manage_guild


class WebPanel:
    def __init__(self, bot: discord.Bot, authorize: Callable[[discord.Member], Awaitable[bool]]):
        """`authorize` decides, on every request, whether a member may use the panel."""
        self.bot = bot
        self.authorize = authorize
        self.secret = auth.load_secret()
        self.host = getenv("WEB_HOST", "127.0.0.1")
        self.port = int(getenv("WEB_PORT", "8080"))
        self.public_url = getenv("WEB_PUBLIC_URL", f"http://localhost:{self.port}").rstrip("/")
        self.runner: web.AppRunner | None = None

        self.app = web.Application(middlewares=[self._middleware])
        self.app.router.add_get("/", self._index)
        self.app.router.add_get("/login", self._login)
        self.app.router.add_get("/api/me", self._me)
        self.app.router.add_static("/static", STATIC)

    def add_routes(self, routes: list[web.RouteDef]) -> None:
        self.app.router.add_routes(routes)

    def login_url(self, member: discord.Member, page: str = "") -> str:
        """A personal magic link; `page` is the panel location to open (e.g. raid/3)."""
        token = auth.sign(self.secret, auth.LOGIN, member.id, member.guild.id, auth.LOGIN_TTL)
        return f"{self.public_url}/login?t={token}" + (f"&p={page}" if page else "")

    # -- Lifecycle -------------------------------------------------------------------

    async def start(self) -> None:
        # After a hot reload the previous server may still hold the port.
        previous = getattr(self.bot, "_megling_web_stopping", None)
        if previous is not None:
            await previous
        self.runner = web.AppRunner(self.app, access_log=None)
        await self.runner.setup()
        await web.TCPSite(self.runner, self.host, self.port).start()
        logger.info(
            "Web panel listening on %s:%s (public URL %s)", self.host, self.port, self.public_url
        )

    def stop(self) -> None:
        """Schedule the shutdown (cog_unload is synchronous)."""
        if self.runner is not None:
            self.bot._megling_web_stopping = asyncio.get_running_loop().create_task(
                self.runner.cleanup()
            )

    # -- Auth --------------------------------------------------------------------------

    async def resolve_viewer(self, request: web.Request) -> Viewer:
        claims = auth.verify(self.secret, request.cookies.get(COOKIE), auth.SESSION)
        if claims is None:
            raise ApiError(401, "Your session expired — run /raid panel in Discord")
        user_id, guild_id = claims
        guild = self.bot.get_guild(guild_id)
        member = guild.get_member(user_id) if guild else None
        if member is None or not await self.authorize(member):
            raise ApiError(403, "You are not allowed to use this panel anymore")
        return Viewer(member)

    @web.middleware
    async def _middleware(self, request: web.Request, handler):
        try:
            if request.path.startswith("/api/"):
                if request.method != "GET" and request.content_type != "application/json":
                    raise ApiError(415, "Expected a JSON body")
                request["viewer"] = await self.resolve_viewer(request)
            response = await handler(request)
        except ApiError as error:
            response = web.json_response({"error": error.message}, status=error.status)
        except web.HTTPException as error:  # 404s and friends from the router
            error.headers.update(SECURITY_HEADERS)
            raise
        except Exception:
            logger.exception("Web panel error on %s %s", request.method, request.path)
            response = web.json_response({"error": "Unexpected error, it was logged"}, status=500)
        response.headers.update(SECURITY_HEADERS)
        if request.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        else:  # page and static files: revalidate (cheap 304) so updates show up at once
            response.headers["Cache-Control"] = "no-cache"
        return response

    async def _login(self, request: web.Request) -> web.StreamResponse:
        claims = auth.verify(self.secret, request.query.get("t"), auth.LOGIN)
        if claims is None:
            return web.Response(text=EXPIRED_PAGE, content_type="text/html", status=401)
        user_id, guild_id = claims
        page = request.query.get("p", "")
        location = "/#" + page if page.replace("/", "").isalnum() else "/"
        response = web.Response(status=302, headers={"Location": location})
        response.set_cookie(
            COOKIE,
            auth.sign(self.secret, auth.SESSION, user_id, guild_id, auth.SESSION_TTL),
            max_age=auth.SESSION_TTL,
            httponly=True,
            samesite="Strict",
            secure=self.public_url.startswith("https://"),
        )
        audit.info("Web panel login by user %s for guild %s", user_id, guild_id)
        return response

    # -- Pages -------------------------------------------------------------------------

    async def _index(self, request: web.Request) -> web.StreamResponse:
        return web.FileResponse(STATIC / "index.html")

    async def _me(self, request: web.Request) -> web.Response:
        viewer: Viewer = request["viewer"]
        return web.json_response(
            {
                "name": viewer.member.display_name,
                "avatar": viewer.member.display_avatar.url,
                "guild": viewer.guild.name,
                "staff": viewer.is_staff,
            }
        )
