"""GitHub the way its documentation describes it. The answers are the examples from there."""

import base64
import json
import os
import re
import socket
import subprocess
import sys
from collections.abc import Callable, Mapping, Sequence
from contextlib import suppress
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from functools import cache
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
from pathlib import Path
from threading import Event, Thread
from typing import Any
from urllib.parse import parse_qsl, unquote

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
class Access:
    """Who GitHub sees behind a token, and what it is good for."""

    login: str
    app: str | None = None
    repositories: Sequence[str] | None = None
    """Everything the user can see, if missing."""
    permissions: Mapping[str, str] | None = None
    """Everything the user may do, if missing."""

    @property
    def signature(self) -> dict[str, Any]:
        """Return the fields of an issue or comment that tell who made it."""
        via = {**example("app"), "slug": self.app} if self.app else None
        return {"user": _account(self.login), "performed_via_github_app": via}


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


def _account(login: str) -> dict[str, Any]:
    is_bot = login.endswith("[bot]")
    fields = {"login": login, "id": BOT_ID if is_bot else 1, "type": "Bot" if is_bot else "User"}
    return {**example("user"), **fields}


BOT_ID = 4711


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
        self.after: dict[tuple[str, str], Callable[[], None]] = {}
        """What happens once a request was carried out, just before the answer."""
        self.lost: list[tuple[str, str]] = []
        """Requests that are carried out, but whose answer gets lost on the way."""
        self.permissions = {"issues": "write", "pull_requests": "write", "contents": "write"}
        """Those the owner of the App accepted."""
        self.items: dict[str, list[dict[str, Any]]] = {}
        """Issues and pull requests by repository. They share their numbers."""
        self.comments: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.reviews: dict[tuple[str, int], list[dict[str, Any]]] = {}
        self.check_runs: dict[tuple[str, str], list[dict[str, Any]]] = {}
        self.events: dict[str, list[dict[str, Any]]] = {}
        """What happened to the issues of a repository, oldest first."""
        self._time = datetime.now(UTC).replace(microsecond=0)
        self.has_device_flow = True
        self.polls = ["authorization_pending", "slow_down"]
        """What GitHub answers until the operator has entered the code."""
        self.repositories_folder: Path | None = None
        """Bare repositories, such as `owner/app.git`, for git over HTTP."""
        self._ids = count(208045946)
        self._tokens = {TOKEN: Access("octocat")}
        self._refresh_tokens: dict[str, str] = {}
        """The token each of them renews. Both end when it is used."""
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), self._handler())
        self.url = f"http://127.0.0.1:{self._server.server_port}/"
        # Closing it takes as long as the interval.
        Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def command(self, *arguments: str) -> list[str]:
        """Return what starts mandor as a process of its own that talks to this GitHub."""
        return [sys.executable, "-c", self.source, *arguments]

    @property
    def source(self) -> str:
        """Python that runs mandor with its own arguments, and lets it talk to this GitHub."""
        return (
            f"import mandor.plugins.github.api as api; api.BASE_URL = api.WEB_URL = {self.url!r}; "
            "import mandor.server.poller as poller; poller._PAUSE_SECONDS = 0.2; "
            "from mandor.cli.main import app; app()"
        )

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

    def add_issue(self, repository: str, access: Access, **fields: Any) -> dict[str, Any]:
        number = len(self.items.setdefault(repository, [])) + 1
        issue = {
            **example("issue"),
            "id": 10000 + number,
            "number": number,
            "html_url": f"https://github.com/{repository}/issues/{number}",
            "repository_url": f"https://api.github.com/repos/{repository}",
            "labels": [],
            "created_at": (at := self.next_second()),
            "updated_at": at,
            **access.signature,
            **fields,
        }
        issue.pop("pull_request", None)
        self.items[repository].append(issue)
        return issue

    def comment(self, repository: str, number: int, by: str, body: str) -> dict[str, Any]:
        return self._add(
            repository, "issues", [str(number), "comments"], {"body": body}, Access(by)
        )

    def label(self, repository: str, number: int, name: str, by: str = "maintainer") -> None:
        """Add a label to an issue or a pull request the way somebody would on the website."""
        self.items[repository][number - 1]["labels"].append({**example("label"), "name": name})
        self.add_event(repository, number, "labeled", name, by)

    def unlabel(self, repository: str, number: int, name: str, by: str = "maintainer") -> None:
        item = self.items[repository][number - 1]
        item["labels"] = [label for label in item["labels"] if label["name"] != name]
        self.add_event(repository, number, "unlabeled", name, by)

    def close_item(self, repository: str, number: int, by: str = "maintainer") -> None:
        """Close an issue or a pull request, merged or not."""
        self.items[repository][number - 1]["state"] = "closed"
        self.add_event(repository, number, "closed", None, by)

    def add_event(
        self, repository: str, number: int, event: str, label: str | None, by: str
    ) -> dict[str, Any]:
        at = self.next_second()
        self.items[repository][number - 1]["updated_at"] = at
        entry = {
            **example("issue-event"),
            "id": next(self._ids),
            "event": event,
            "created_at": at,
            "actor": _account(by),
            "number": number,
        }
        if label:
            entry["label"] = {"name": label, "color": "ededed"}
        self.events.setdefault(repository, []).append(entry)
        return entry

    def next_second(self) -> str:
        """Return a time after every other one, because GitHub leaves out the fractions."""
        now = datetime.now(UTC).replace(microsecond=0)
        self._time = max(now, self._time + timedelta(seconds=1))
        return self._time.strftime("%Y-%m-%dT%H:%M:%SZ")

    def add_review(
        self,
        repository: str,
        number: int,
        body: str,
        *comments: Mapping[str, Any],
        by: str = "maintainer",
        association: str = "COLLABORATOR",
        state: str = "CHANGES_REQUESTED",
    ) -> dict[str, Any]:
        at = self.next_second()
        self.items[repository][number - 1]["updated_at"] = at
        review = {
            **example("review"),
            "id": next(self._ids),
            "user": _account(by),
            "body": body,
            "state": state,
            "author_association": association,
            "submitted_at": at,
            "comments": [{**example("review-comment"), **comment} for comment in comments],
        }
        self.reviews.setdefault((repository, number), []).append(review)
        return review

    def end_logins(self) -> None:
        """Take back what the operator allowed the App, as they can on the website."""
        self._refresh_tokens.clear()
        self._tokens = {t: access for t, access in self._tokens.items() if t[:4] != "ghu_"}

    def _handler(self) -> type[BaseHTTPRequestHandler]:
        github = self

        class Handler(BaseHTTPRequestHandler):
            def handle_request(self) -> None:
                length = int(self.headers.get("Content-Length") or 0)
                content = self.rfile.read(length)
                # Only an encoded slash belongs to a name.
                place, _, query = self.path.partition("?")
                parts = [unquote(part) for part in place.split("/")[1:]]
                path = "/" + "/".join(parts)
                authorization = self.headers.get("Authorization", "")
                if ".git/" in path:
                    self._git(path, query, content, authorization)
                    return
                body = json.loads(content) if content else None
                github.requests.append(Request(self.command, path, body, authorization))
                github.before.pop((self.command, path), lambda: None)()
                try:
                    if (self.command, path) in github.answers:
                        raise github.answers[self.command, path]
                    status, result = github.route(
                        self.command, parts, dict(parse_qsl(query)), body, authorization
                    )
                    answer = Answer(status, result, {})
                except Answer as refusal:
                    answer = refusal
                github.after.pop((self.command, path), lambda: None)()
                if (self.command, path) in github.lost:
                    github.lost.remove((self.command, path))
                    self.close_connection = True
                    self.connection.shutdown(socket.SHUT_RDWR)
                    return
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

            do_GET = do_PUT = do_POST = do_PATCH = do_DELETE = handle_request

            def _git(self, path: str, query: str, content: bytes, authorization: str) -> None:
                """Let git answer itself, once the request has the right to push."""
                user, _, token = _basic(authorization).partition(":")
                repository = path[1:].partition(".git/")[0]
                github.requests.append(Request(self.command, path, None, authorization))
                access = github._tokens.get(token)
                if not access or user != "x-access-token":
                    self.send_response(401)
                    self.send_header("WWW-Authenticate", 'Basic realm="GitHub"')
                elif not github.allows(access, repository, "contents", "write"):
                    self.send_response(403)
                else:
                    done = subprocess.run(
                        ["git", "http-backend"],
                        input=content,
                        capture_output=True,
                        check=True,
                        env={
                            "PATH": os.environ["PATH"],
                            "GIT_PROJECT_ROOT": str(github.repositories_folder),
                            "GIT_HTTP_EXPORT_ALL": "1",
                            "REMOTE_USER": access.login,
                            "PATH_INFO": path,
                            "QUERY_STRING": query,
                            "REQUEST_METHOD": self.command,
                            "CONTENT_TYPE": self.headers.get("Content-Type", ""),
                            "CONTENT_LENGTH": str(len(content)),
                            "HTTP_CONTENT_ENCODING": self.headers.get("Content-Encoding", ""),
                        },
                    ).stdout
                    head, _, body = done.partition(b"\r\n\r\n")
                    self.send_response(200)
                    for line in head.decode().split("\r\n"):
                        self.send_header(*line.split(": ", 1))
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)
                    return
                self.send_header("Content-Length", "0")
                self.end_headers()

            def log_message(self, format: str, *args: object) -> None:
                pass

        return Handler

    def route(
        self,
        method: str,
        parts: list[str],
        query: Mapping[str, str],
        body: Any,
        authorization: str,
    ) -> tuple[int, Any]:
        match method, parts:
            case "GET", ["app"]:
                slug = self._require_app(authorization)
                return 200, {**example("app"), "slug": slug}
            case "GET", ["user"]:
                return 200, _account(self._access(authorization).login)
            case "GET", ["users", login]:
                self._access(authorization)
                return 200, _account(login)
            case "POST", ["login", "device", "code"]:
                if body["client_id"] != CLIENT_ID:
                    return 404, {"error": "Not Found"}
                if not self.has_device_flow:
                    return 400, {"error": "device_flow_disabled"}
                code = {"device_code": "3584d83530557fdd1f46af8289938c8ef79f9dc5"}
                place = {"user_code": "WDJB-MJHT", "verification_uri": f"{self.url}login/device"}
                return 200, {**code, **place, "expires_in": 900, "interval": 0}
            case "POST", ["login", "oauth", "access_token"]:
                return 200, self._user_token(body)
            case "GET", ["repos", owner, name, "installation"]:
                self._require_app(authorization)
                if f"{owner}/{name}" not in self.repositories:
                    raise _refuse(404, "Not Found")
                return 200, example("installation")
            case "POST", ["app", "installations", _, "access_tokens"]:
                return 201, self._new_token(body, self._require_app(authorization))
            case "GET", ["repos", owner, name]:
                self._require_access(authorization, f"{owner}/{name}")
                return 200, {"id": 1296269, "full_name": f"{owner}/{name}"}
            case "GET", ["repos", owner, name, "issues", number] if number.isdecimal():
                repository = f"{owner}/{name}"
                self._require_access(authorization, repository, "issues", "read")
                items = self.items.get(repository, [])
                if not 1 <= int(number) <= len(items):
                    raise _refuse(404, "Not Found")
                return 200, _as_issue(items[int(number) - 1])
            case "GET", ["repos", owner, name, "pulls", number] if number.isdecimal():
                repository = f"{owner}/{name}"
                self._require_access(authorization, repository, "pull_requests", "read")
                items = self.items.get(repository, [])
                if int(number) > len(items) or "head" not in items[int(number) - 1]:
                    raise _refuse(404, "Not Found")
                return 200, items[int(number) - 1]
            case "GET", ["repos", owner, name, "commits", sha, "check-runs"]:
                repository = f"{owner}/{name}"
                self._require_access(authorization, repository, "checks", "read")
                runs = self.check_runs.get((repository, sha), [])
                size = int(query.get("per_page", 30))
                start = (int(query.get("page", 1)) - 1) * size
                return 200, {"total_count": len(runs), "check_runs": runs[start : start + size]}
            case "PATCH", ["repos", owner, name, "issues", "comments", comment_id]:
                repository = f"{owner}/{name}"
                self._require_access(authorization, repository, "issues", "write")
                for comments in self.comments.values():
                    for comment in comments:
                        if str(comment["id"]) == comment_id:
                            comment.update(
                                body=body.get("body", comment["body"]),
                                updated_at=self.next_second(),
                            )
                            return 200, comment
                raise _refuse(404, "Not Found")
            case _, ["repos", owner, name, "issues", number, "labels"]:
                repository = f"{owner}/{name}"
                self._require_access(
                    authorization, repository, "issues", "write" if method == "POST" else "read"
                )
                if method == "POST":
                    for label in body["labels"]:
                        self.label(repository, int(number), label)
                return 200, self.items[repository][int(number) - 1]["labels"]
            case _, ["repos", owner, name, "labels", *label] if len(label) < 2:
                repository = f"{owner}/{name}"
                level = "read" if method == "GET" else "write"
                self._require_access(authorization, repository, "issues", level)
                return self._label(method, repository, label, body)
            case _, ["repos", owner, name, "issues" | "pulls" as kind, *rest]:
                level = "read" if method == "GET" else "write"
                repository = f"{owner}/{name}"
                permission = "issues" if kind == "issues" else "pull_requests"
                if rest[1:] == ["comments"] and self._is_pull(repository, rest[0]):
                    # Tried with an App in a private repository. The documentation does not tell.
                    permission = "pull_requests"
                access = self._require_access(authorization, repository, permission, level)
                if method == "POST":
                    return 201, self._add(repository, kind, rest, body, access)
                return 200, self._list(repository, kind, rest, query)
            case _:
                raise _refuse(404, "Not Found")

    def _add(
        self, repository: str, kind: str, rest: list[str], body: Any, access: Access
    ) -> dict[str, Any]:
        items = self.items.setdefault(repository, [])
        if len(body.get("body", "") or "") > 65536:
            raise _refuse(422, "Validation Failed", {"message": "body is too long"})
        match kind, rest:
            case "issues", []:
                labels = [{**example("label"), "name": name} for name in body["labels"]]
                return self.add_issue(
                    repository,
                    access,
                    author_association="NONE" if access.login.endswith("[bot]") else "COLLABORATOR",
                    **{**body, "labels": labels},
                )
            case "issues", [number, "comments"] if int(number) <= len(items):
                place = f"https://github.com/{repository}/issues/{number}"
                comment = {
                    **example("issue-comment"),
                    "id": (id := next(self._ids)),
                    "html_url": f"{place}#issuecomment-{id}",
                    "issue_url": f"https://api.github.com/repos/{repository}/issues/{number}",
                    "created_at": (at := self.next_second()),
                    "updated_at": at,
                    **access.signature,
                    **body,
                }
                self.comments.setdefault((repository, int(number)), []).append(comment)
                return comment
            case "pulls", []:
                return self._add_pull(repository, body, access)
            case "pulls", [number, "requested_reviewers"] if int(number) <= len(items):
                reviewers = body.get("reviewers", [])
                pull = items[int(number) - 1]
                pull["requested_reviewers"] = [_account(login) for login in reviewers]
                return pull
            case "pulls", [number, "reviews"] if int(number) <= len(items):
                return self._submit_review(repository, int(number), body, access)
            case _:
                raise _refuse(404, "Not Found")

    def _submit_review(
        self, repository: str, number: int, body: Mapping[str, Any], access: Access
    ) -> dict[str, Any]:
        pull = self.items[repository][number - 1]
        if pull["user"]["login"] == access.login and body["event"] in (
            "APPROVE",
            "REQUEST_CHANGES",
        ):
            raise _refuse(422, "Can not approve or request changes on your own pull request")
        review = {
            **example("review"),
            "id": next(self._ids),
            "user": _account(access.login),
            "body": body.get("body", ""),
            "state": {
                "APPROVE": "APPROVED",
                "REQUEST_CHANGES": "CHANGES_REQUESTED",
                "COMMENT": "COMMENTED",
            }[body["event"]],
            "submitted_at": self.next_second(),
            "comments": body.get("comments", []),
        }
        self.reviews.setdefault((repository, number), []).append(review)
        return review

    def add_pull(self, repository: str, branch: str, by: str = "octocat") -> dict[str, Any]:
        """Open a pull request the way somebody would on the website."""
        body = {"head": branch, "base": "main", "title": "Add it", "body": "", "draft": False}
        return self._add_pull(repository, body, Access(by))

    def _add_pull(self, repository: str, body: Any, access: Access) -> dict[str, Any]:
        head, items = body["head"], self.items.setdefault(repository, [])
        if self.repositories_folder and not self._has_branch(repository, head):
            error = {"resource": "PullRequest", "field": "head", "code": "invalid"}
            raise _refuse(422, "Validation Failed", error)
        if any(item["state"] == "open" and _branch(item) == head for item in items):
            message = f"A pull request already exists for {repository.split('/')[0]}:{head}."
            error = {"resource": "PullRequest", "code": "custom", "message": message}
            raise _refuse(422, "Validation Failed", error)
        number, pull = len(items) + 1, example("pull-request")
        for side in ("head", "base"):
            pull[side]["ref"] = body[side]
            pull[side]["repo"]["full_name"] = repository
        pull["head"]["sha"] = body.get("sha", "deadbeef")
        pull |= {
            "number": number,
            "html_url": f"https://github.com/{repository}/pull/{number}",
            "state": "open",
            "user": _account(access.login),
            "title": body["title"],
            "body": body["body"],
            "draft": body["draft"],
            "labels": [],
            "created_at": (at := self.next_second()),
            "updated_at": at,
        }
        items.append(pull)
        return pull

    def _is_pull(self, repository: str, number: str) -> bool:
        items = self.items.get(repository, [])
        return int(number) <= len(items) and "head" in items[int(number) - 1]

    def _has_branch(self, repository: str, name: str) -> bool:
        folder = f"{self.repositories_folder}/{repository}.git"
        look = ["git", "--git-dir", folder, "rev-parse", "--verify", f"refs/heads/{name}"]
        return subprocess.run(look, capture_output=True).returncode == 0

    def _list(
        self, repository: str, kind: str, rest: list[str], query: Mapping[str, str]
    ) -> list[dict[str, Any]]:
        items = self.items.get(repository, [])
        if rest and rest[0].isdigit() and int(rest[0]) > len(items):
            raise _refuse(404, "Not Found")
        match kind, rest:
            case "issues", ["events"]:
                # Each with the issue as it is now, and pull requests are issues as well.
                found = [
                    {**event, "issue": _as_issue(items[event["number"] - 1])}
                    for event in reversed(self.events.get(repository, []))
                ]
            case "issues", []:
                # GitHub starts with the newest, and also lists pull requests here.
                found = [
                    _as_issue(i) for i in reversed(items) if query["state"] in ("all", i["state"])
                ]
            case "issues", ["comments"]:
                found = [
                    comment
                    for (repo, _), comments in self.comments.items()
                    if repo == repository
                    for comment in comments
                ]
            case "issues", [number, "comments"]:
                found = self.comments.get((repository, int(number)), [])
            case "pulls", []:
                head = query.get("head", "").partition(":")[2]
                found = [i for i in items if "head" in i and i["state"] == query["state"]]
                found = [i for i in found if not head or _branch(i) == head]
                if query.get("sort") == "updated":
                    assert query["direction"] == "desc"
                    found.sort(key=lambda item: item["updated_at"], reverse=True)
            case "pulls", [number]:
                found = [items[int(number) - 1]]
            case "pulls", [number, "reviews"]:
                found = self.reviews.get((repository, int(number)), [])
            case "pulls", [number, "files"]:
                found = [{"filename": "a.py", "patch": "@@ -1,2 +1,2 @@\n old\n+new"}]
            case "pulls", [number, "reviews", id, "comments"]:
                reviews = self.reviews[repository, int(number)]
                [found] = [review["comments"] for review in reviews if review["id"] == int(id)]
            case _:
                raise _refuse(404, "Not Found")
        found = [item for item in found if item.get("updated_at", "") >= query.get("since", "")]
        size = int(query.get("per_page", 30))
        start = (int(query.get("page", 1)) - 1) * size
        return found[start : start + size]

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

    def _user_token(self, body: Any) -> dict[str, Any]:
        """Answer somebody who waits for a code to be entered, or renews a token."""
        if body["client_id"] != CLIENT_ID:
            return {"error": "incorrect_client_credentials"}
        if body["grant_type"] == "refresh_token":
            old = self._refresh_tokens.pop(body["refresh_token"], None)
            if old is None:
                # Without the secret of the App, GitHub says no more than this.
                return {"error": "incorrect_client_credentials"}
            self._tokens.pop(old, None)
        elif self.polls:
            answer: dict[str, Any] = {"error": self.polls.pop(0)}
            return {**answer, "interval": 0} if answer["error"] == "slow_down" else answer
        number = next(self._ids)
        token, refresh_token = f"ghu_{number}", f"ghr_{number}"
        self._tokens[token] = Access("octocat", "octoapp", self.repositories, self.permissions)
        self._refresh_tokens[refresh_token] = token
        return {
            "access_token": token,
            "expires_in": 28800,
            "refresh_token": refresh_token,
            "refresh_token_expires_in": 15897600,
            "scope": "",
            "token_type": "bearer",
        }

    def _new_token(self, body: Any, slug: str) -> dict[str, Any]:
        wanted = [f"owner/{name}" for name in body["repositories"]]
        if not set(wanted) <= set(self.repositories):
            raise _refuse(422, "There is at least one repository that does not exist")
        granted = self.permissions if self.may_write else dict.fromkeys(self.permissions, "read")
        if any(not _covers(granted.get(p), level) for p, level in body["permissions"].items()):
            raise _refuse(422, "The permissions requested are not granted to this installation.")
        token = f"ghs_{len(self._tokens)}_of_the_app"
        self._tokens[token] = Access(f"{slug}[bot]", slug, wanted, body["permissions"])
        expires_at = (datetime.now(UTC) + timedelta(hours=1)).strftime("%Y-%m-%dT%H:%M:%SZ")
        return {**example("installation-token"), "token": token, "expires_at": expires_at}

    def _require_app(self, authorization: str) -> str:
        try:
            claims = ["iss", "iat", "exp"]
            token = authorization.removeprefix("Bearer ")
            options: Any = {"require": claims}
            decoded = jwt.decode(
                token,
                self._public_key,
                algorithms=["RS256"],
                issuer=[CLIENT_ID, "Iv23liReviewer"],
                options=options,
            )
            return "octoapp" if decoded["iss"] == CLIENT_ID else "second"
        except jwt.PyJWTError:
            raise _refuse(401, "A JSON web token could not be decoded") from None

    def _access(self, authorization: str) -> Access:
        access = self._tokens.get(authorization.removeprefix("token "))
        if access is None:
            raise _refuse(401, "Bad credentials")
        return access

    def _require_access(
        self, authorization: str, repository: str, permission: str = "metadata", level: str = "read"
    ) -> Access:
        access = self._access(authorization)
        if repository not in (access.repositories or self.repositories):
            raise _refuse(404, "Not Found")
        if permission != "metadata" and not self.allows(access, repository, permission, level):
            kind = "integration" if access.app else "personal access token"
            raise _refuse(403, f"Resource not accessible by {kind}")
        return access

    def allows(self, access: Access, repository: str, permission: str, level: str) -> bool:
        if repository not in (access.repositories or self.repositories):
            return False
        if access.permissions is None:
            return self.may_write or level == "read"
        return _covers(access.permissions.get(permission), level)


def _as_issue(item: Mapping[str, Any]) -> dict[str, Any]:
    if "head" not in item:
        return dict(item)
    shown = {name: item.get(name, value) for name, value in example("issue").items()}
    place = "/".join(item["html_url"].split("/")[3:5])
    return {
        **shown,
        "repository_url": f"https://api.github.com/repos/{place}",
        "pull_request": {"html_url": item["html_url"]},
    }


def _covers(granted: str | None, level: str) -> bool:
    return granted == "write" or granted == level


def _branch(item: Mapping[str, Any]) -> str | None:
    """Return the branch of a pull request, which an issue does not have."""
    return item["head"]["ref"] if "head" in item else None


def _basic(authorization: str) -> str:
    return base64.b64decode(authorization.removeprefix("Basic ")).decode()


def _serve(folder: Path) -> None:
    """Stand in for GitHub until somebody stops this process, for scripts/check-wheel.sh.

    Leaves the key of the App and a `mandor` that talks to this GitHub in the folder.
    """
    github = FakeGitHub()
    github.repositories_folder = folder
    for _ in range(12):
        github.add_issue("owner/app", Access("reporter"))
    (folder / "github-app.pem").write_text(github.private_key)
    command = folder / "bin" / "mandor"
    command.parent.mkdir()
    command.write_text(f"#!{sys.executable}\n{github.source}\n")
    command.chmod(0o755)
    Event().wait()


if __name__ == "__main__":
    _serve(Path(sys.argv[1]))
