"""The permission of the operator to act as them through the App, kept in the data folder."""

import asyncio
import fcntl
import os
import tempfile
from collections.abc import AsyncGenerator, Callable
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from pydantic import AwareDatetime, BaseModel, Field, ValidationError

from mandor.plugins.github.settings import no_actor
from mandor.sdk import MandorError, Secret

_AGAIN = "run `mandor github login`"
_ENDS_SOON = timedelta(minutes=5)
_GRANT_TYPE = "urn:ietf:params:oauth:grant-type:device_code"


class _Code(BaseModel):
    device_code: str = Field(default="", repr=False)
    user_code: str = ""
    verification_uri: str = ""
    expires_in: int = 0
    interval: int = 0
    error: str | None = None


class _Answer(BaseModel):
    access_token: str | None = Field(default=None, repr=False)
    refresh_token: str | None = Field(default=None, repr=False)
    expires_in: int | None = None
    interval: int | None = None
    error: str | None = None


class _Login(BaseModel):
    client_id: str
    access_token: str = Field(repr=False)
    refresh_token: str | None = Field(repr=False)
    expires_at: AwareDatetime | None
    """Missing when the App gives out tokens that do not expire."""

    @property
    def ends_soon(self) -> bool:
        return self.expires_at is not None and self.expires_at - datetime.now(UTC) < _ENDS_SOON


class UserLogin:
    """Gets the tokens of a person for one App, and renews them.

    A token lasts for 8 hours. What renews it works only once, and ends the token before it. So
    all processes of mandor share one file, and only one at a time may renew.
    """

    def __init__(self, folder: Path, client_id: str) -> None:
        self._file = folder / "github-user.json"
        self._client_id = client_id

    async def token(self) -> Secret:
        # shortcut: a command that got the old token in the very moment another one renews it is
        # refused by GitHub; read the file again after that once it turns out to happen.
        login = self._read()
        if login.ends_soon:
            async with self._alone():
                # Another process may have been faster.
                login = self._read()
                if login.ends_soon:
                    login = await self._renew(login)
        return Secret(login.access_token)

    async def start(self, show: Callable[[str, str], None]) -> None:
        """Wait until the operator has entered a code on GitHub, and keep what comes back."""
        from mandor.plugins.github.api import ask_to_sign_in

        code = await ask_to_sign_in("device/code", {"client_id": self._client_id}, _Code)
        if code.error:
            raise _refused(code.error)
        show(code.verification_uri, code.user_code)
        ends_at = datetime.now(UTC) + timedelta(seconds=code.expires_in)
        body = {
            "client_id": self._client_id,
            "device_code": code.device_code,
            "grant_type": _GRANT_TYPE,
        }
        interval = code.interval
        while datetime.now(UTC) < ends_at:
            await asyncio.sleep(interval)
            answer = await ask_to_sign_in("oauth/access_token", body, _Answer)
            if answer.access_token:
                async with self._alone():
                    self._write(answer)
                return
            if answer.error == "slow_down":
                interval = interval + 5 if answer.interval is None else answer.interval
            elif answer.error != "authorization_pending":
                raise _refused(answer.error)
        raise _refused("expired_token")

    async def end(self) -> bool:
        async with self._alone():
            was_there = self._file.exists()
            self._file.unlink(missing_ok=True)
        return was_there

    async def _renew(self, login: _Login) -> _Login:
        from mandor.plugins.github.api import ask_to_sign_in

        body = {
            "client_id": self._client_id,
            "grant_type": "refresh_token",
            "refresh_token": login.refresh_token or "",
        }
        answer = await ask_to_sign_in("oauth/access_token", body, _Answer)
        if not answer.access_token:
            # Whatever the reason is, such as half a year without use, only this helps.
            raise no_actor(f"GitHub did not renew the login of user-bot ({answer.error}); {_AGAIN}")
        return self._write(answer)

    def _read(self) -> _Login:
        try:
            login = _Login.model_validate_json(self._file.read_bytes())
        except FileNotFoundError:
            raise no_actor(f"nobody is logged in for user-bot; {_AGAIN}") from None
        except OSError as error:
            raise no_actor(f"cannot read {self._file}: {error.strerror}") from error
        except ValidationError:
            raise no_actor(f"{self._file} is damaged; {_AGAIN}") from None
        if login.client_id != self._client_id:
            raise no_actor(f"the login of user-bot is for another GitHub App; {_AGAIN}")
        return login

    def _write(self, answer: _Answer) -> _Login:
        lifetime = answer.expires_in and timedelta(seconds=answer.expires_in)
        login = _Login(
            client_id=self._client_id,
            access_token=answer.access_token or "",
            refresh_token=answer.refresh_token,
            expires_at=datetime.now(UTC) + lifetime if lifetime else None,
        )
        # Replaced as a whole, so nobody reads half of it. Only the owner can read the new file.
        descriptor, name = tempfile.mkstemp(dir=self._file.parent, prefix=self._file.name)
        with os.fdopen(descriptor, "w", encoding="utf-8") as file:
            file.write(login.model_dump_json())
        os.replace(name, self._file)
        return login

    @asynccontextmanager
    async def _alone(self) -> AsyncGenerator[None]:
        descriptor = os.open(self._file.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        try:
            await asyncio.to_thread(fcntl.flock, descriptor, fcntl.LOCK_EX)
            yield
        finally:
            os.close(descriptor)


def _refused(error: str | None) -> MandorError:
    known = {
        "Not Found": "there is no GitHub App with this client_id",
        "access_denied": "you cancelled it on GitHub; nothing was changed",
        "device_flow_disabled": "the GitHub App does not allow it; in its settings, under "
        '"Identifying and authorizing users", select "Enable Device Flow"',
        "expired_token": f"the code was not entered in time; {_AGAIN} again",
    }
    return no_actor(f"cannot log in: {known.get(error or '', f'GitHub answered {error}')}")
