"""Everybody mandor can be on GitHub, and what each of them needs to sign in."""

import asyncio
from asyncio.subprocess import DEVNULL, PIPE
from collections.abc import Mapping
from typing import TYPE_CHECKING

from mandor.plugins.github.settings import SETTINGS, GitHubSettings, no_actor
from mandor.plugins.github.user_login import UserLogin
from mandor.sdk import PluginContext, Secret

if TYPE_CHECKING:
    from mandor.plugins.github.api import GitHubApi

_FOR_ISSUES = {"issues": "write"}


class Identities:
    """Signs in as the bot, as the operator, or as the operator through the App of the bot.

    Nothing is read or asked before there is a use for it.
    """

    def __init__(self, context: PluginContext, settings: GitHubSettings | None) -> None:
        self._context = context
        self._settings = settings
        self._bots: dict[tuple[str, tuple[tuple[str, str], ...]], GitHubApi] = {}
        """Kept by their permissions, because they renew their tokens by themselves."""

    async def sign_in(
        self, identity: str, permissions: Mapping[str, str] = _FOR_ISSUES
    ) -> "GitHubApi":
        """Return access for one purpose. Only the App can be limited to `permissions`."""
        # Imported here, because this alone takes longer than most commands.
        from mandor.plugins.github.api import GitHubApi

        if identity == "bot" or (self._settings and identity in self._settings.bots):
            key = (identity, tuple(permissions.items()))
            if key not in self._bots:
                client_id, credential_ref = self._app(identity)
                credential = self._context.secret(credential_ref)
                advice = f"check credential_ref and client_id under {SETTINGS}"
                self._bots[key] = GitHubApi(credential, client_id, permissions, advice)
            return self._bots[key]
        if identity == "user-bot":
            credential = await self.user_login().token()
            return GitHubApi(credential, None, permissions, "run `mandor github login`")
        if identity == "user":
            credential = await self._token_of_gh()
            return GitHubApi(credential, None, permissions, "run `gh auth login`")
        raise no_actor(f"there is no identity {identity}; choose bot, user-bot, or user")

    def forget(self) -> None:
        """Sign the bot in again the next time, with whatever its App allows then."""
        self._bots.clear()

    async def actor(self, identity: str) -> str:
        """Name who GitHub shows as the author."""
        login = await (await self.sign_in(identity)).login()
        if identity != "user-bot":
            return f"github:{login}"
        app = await (await self.sign_in("bot")).login()
        return f"github:{login} via {app.removesuffix('[bot]')}"

    def user_login(self) -> UserLogin:
        client_id, _ = self._app()
        if client_id is None:
            raise no_actor(f"user-bot needs a GitHub App; set client_id under {SETTINGS}")
        return UserLogin(self._context.data_path, client_id)

    def _app(self, identity: str = "bot") -> tuple[str | None, str]:
        if self._settings is None:
            raise no_actor(f"mandor cannot sign in to GitHub; set credential_ref under {SETTINGS}")
        if identity in self._settings.bots:
            bot = self._settings.bots[identity]
            return bot.client_id, bot.credential_ref
        if self._settings.credential_ref is None:
            raise no_actor(f"mandor cannot sign in to GitHub; set credential_ref under {SETTINGS}")
        return self._settings.client_id, self._settings.credential_ref

    async def _token_of_gh(self) -> Secret:
        try:
            # Asked each time, because gh renews it. Being stopped while it does would cost the
            # operator the login, so it gets no time limit, and no Ctrl-C that is meant for mandor.
            process = await asyncio.create_subprocess_exec(
                *("gh", "auth", "token", "--hostname", "github.com"),
                env=self._context.environment,
                stdin=DEVNULL,
                stdout=PIPE,
                stderr=DEVNULL,
                start_new_session=True,
            )
        except OSError as error:
            raise no_actor(
                f"cannot run gh, which the identity user needs: {error.strerror}; install the "
                "GitHub CLI and run `gh auth login`"
            ) from error
        output, _ = await process.communicate()
        token = output.decode(errors="replace").strip()
        if process.returncode != 0 or not token:
            raise no_actor(
                "gh is not signed in, which the identity user needs; run `gh auth login`"
            )
        return Secret(token)
