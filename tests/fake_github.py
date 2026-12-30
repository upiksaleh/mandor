"""GitHub the way its documentation describes it. The answers are the examples from there."""

import json
import re
import sys
from collections.abc import Callable, Mapping
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import unquote

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives.serialization import (
    Encoding,
    NoEncryption,
    PrivateFormat,
    PublicFormat,
)

EXAMPLES = Path(__file__).parent / "fixtures" / "github"
CLIENT_ID = "Iv23liExample"
TOKEN = "github_pat_of_octocat"


def example(name: str) -> Any:
    return json.loads((EXAMPLES / f"{name}.json").read_text())


@cache
def _key_pair() -> tuple[str, str]:
    """Return a private key as GitHub hands it out, and its public half."""
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    private = key.private_bytes(Encoding.PEM, PrivateFormat.TraditionalOpenSSL, NoEncryption())
    public = key.public_key().public_bytes(Encoding.PEM, PublicFormat.SubjectPublicKeyInfo)
    return private.decode(), public.decode()


@dataclass(frozen=True)
class Request:
    method: str
    path: str
    body: Any
    authorization: str


@dataclass(frozen=True)
class Answer(Exception):
    status: int
    body: Any
    headers: Mapping[str, str]


def _refuse(status: int, message: str, *errors: Mapping[str, str]) -> Answer:
    body = {"message": message, "documentation_url": "https://docs.github.com/rest"}
    return Answer(status, {**body, "errors": errors} if errors else body, {})


def _checked(body: Mapping[str, Any]) -> dict[str, Any]:
    """Return the fields of a label as GitHub keeps them, or refuse them."""
    for field, pattern in (("color", "[0-9a-fA-F]{6}"), ("description", ".{0,100}")):
        if field in body and not re.fullmatch(pattern, body[field]):
            error = {"resource": "Label", "code": "invalid", "field": field}
            raise _refuse(422, "Validation Failed", error)
    # GitHub tidies up texts, but keeps the capitals of a color.
    fields = {
        name: value.replace("\n", " ").strip() for name, value in body.items() if name != "archived"
    }
    if "archived" in body:
        fields |= archived(body["archived"])
    return fields


def archived(is_archived: bool) -> dict[str, Any]:
    names = ("archived_at", "archived_by")
    return {name: example("archived-label")[name] if is_archived else None for name in names}


class FakeGitHub:
    """An App that is installed on some repositories, and the token of a user who sees the same."""

    def __init__(self) -> None:
        self.private_key, self._public_key = _key_pair()
        self.repositories = ["owner/app"]
        self.may_write = True
        self.labels: dict[str, dict[str, dict[str, Any]]] = {}
        """By repository, and by name in lowercase."""
        self.requests: list[Request] = []
        self.answers: dict[tuple[str, str], Answer] = {}
        """What to answer instead, by method and path."""
        self.before: dict[tuple[str, str], Callable[[], None]] = {}
        """What happens just before a request arrives."""
        self._ids = count(208045946)
        self._tokens: dict[str, list[str]] = {}
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_port}/"
        # Closing it takes as long as the interval.
        Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def command(self, *arguments: str) -> list[str]:
        """Return what starts mandor as a process of its own that talks to this GitHub."""
        source = (
            f"import mandor.plugins.github.api as api; api.BASE_URL = {self.url!r}; "
            "from mandor.cli.main import app; app()"
        )
        return [sys.executable, "-c", source, *arguments]

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()

    @property
    def changes(self) -> list[tuple[str, str, Any]]:
        """Every request that was meant to change a label."""
        return [
            (found.method, found.path, found.body)
            for found in self.requests
            if found.method != "GET" and "/labels" in found.path
        ]

    def answer(self, method: str, path: str, status: int, body: Any = None, **headers: str) -> None:
        given = {name.replace("_", "-"): value for name, value in headers.items()}
        self.answers[method, path] = Answer(status, body or {"message": "no"}, given)

    def make(self, repository: str, name: str, **fields: Any) -> dict[str, Any]:
        """Make a label the way somebody would on the website."""
        label = {
            **example("label"),
            "id": next(self._ids),
            "url": f"https://api.github.com/repos/{repository}/labels/{name}",
            "name": name,
            "color": "ededed",
            "description": None,
            "default": False,
            **fields,
        }
        self.labels.setdefault(repository, {})[name.lower()] = label
        return label

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        github = self

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length)) if length else None
                # Only an encoded slash belongs to a name.
                parts = [unquote(part) for part in self.path.partition("?")[0].split("/")[1:]]
                path = "/" + "/".join(parts)
                authorization = self.headers.get("Authorization", "")
                github.requests.append(Request(self.command, path, body, authorization))
                github.before.pop((self.command, path), lambda: None)()
                try:
                    if (self.command, path) in github.answers:
                        raise github.answers[self.command, path]
                    status, result = github.route(self.command, parts, body, authorization)
                    answer = Answer(status, result, {})
                except Answer as refusal:
                    answer = refusal
                is_page = isinstance(answer.body, str)
                content = answer.body.encode() if is_page else json.dumps(answer.body).encode()
                self.send_response(answer.status)
                self.send_header("Content-Type", "text/html" if is_page else "application/json")
                self.send_header("Content-Length", str(len(content)))
                for name, value in answer.headers.items():
                    self.send_header(name, value)
                self.end_headers()
                with suppress(BrokenPipeError):
                    self.wfile.write(content)

            do_GET = do_POST = do_PATCH = do_DELETE = handle_request

            def log_message(self, format: str, *args: object) -> None:
                pass

        return Handler

    def route(
        self, method: str, parts: list[str], body: Any, authorization: str
    ) -> tuple[int, Any]:
        match method, parts:
            case "GET", ["app"]:
                self._require_app(authorization)
                return 200, example("app")
            case "GET", ["user"]:
                if authorization != f"token {TOKEN}":
                    raise _refuse(401, "Bad credentials")
                return 200, example("user")
            case "GET", ["repos", owner, name, "installation"]:
                self._require_app(authorization)
                if f"{owner}/{name}" not in self.repositories:
                    raise _refuse(404, "Not Found")
                return 200, example("installation")
            case "POST", ["app", "installations", _, "access_tokens"]:
                self._require_app(authorization)
                return 201, self._new_token(body)
            case "GET", ["repos", owner, name]:
                self._require_access(authorization, f"{owner}/{name}")
                return 200, {"id": 1296269, "full_name": f"{owner}/{name}"}
            case _, ["repos", owner, name, "labels", *label] if len(label) < 2:
                repository = f"{owner}/{name}"
                self._require_access(authorization, repository)
                if method != "GET" and not self.may_write:
                    raise _refuse(403, "Resource not accessible by personal access token")
                return self._label(method, repository, label, body)
            case _:
                raise _refuse(404, "Not Found")

    def _label(self, method: str, repository: str, path: list[str], body: Any) -> tuple[int, Any]:
        labels = self.labels.setdefault(repository, {})
        fields = _checked(body or {})
        if method == "POST" and not path:
            if fields["name"].lower() in labels:
                error = {"resource": "Label", "code": "already_exists", "field": "name"}
                raise _refuse(422, "Validation Failed", error)
            return 201, self.make(repository, **fields)
        found = labels.get(path[0].lower()) if path else None
        if found is None:
            raise _refuse(404, "Not Found")
        if method == "PATCH":
            found.update(fields)
        return 200, found

    def _new_token(self, body: Any) -> dict[str, Any]:
        wanted = [f"owner/{name}" for name in body["repositories"]]
        if not set(wanted) <= set(self.repositories):
            raise _refuse(422, "There is at least one repository that does not exist")
        if not self.may_write and "write" in body["permissions"].values():
            raise _refuse(422, "The permissions requested are not granted to this installation.")
        token = f"ghs_{len(self._tokens)}_of_the_app"
        self._tokens[token] = wanted
        expires_at = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {**example("installation-token"), "token": token, "expires_at": expires_at}

    def _require_app(self, authorization: str) -> None:
        try:
            claims = ["iss", "iat", "exp"]
            token = authorization.removeprefix("Bearer ")
            options: Any = {"require": claims}
            jwt.decode(
                token, self._public_key, algorithms=["RS256"], issuer=CLIENT_ID, options=options
            )
        except jwt.PyJWTError:
            raise _refuse(401, "A JSON web token could not be decoded") from None

    def _require_access(self, authorization: str, repository: str) -> None:
        token = authorization.removeprefix("token ")
        if token != TOKEN and token not in self._tokens:
            raise _refuse(401, "Bad credentials")
        if repository not in self._tokens.get(token, self.repositories):
            raise _refuse(404, "Not Found")
