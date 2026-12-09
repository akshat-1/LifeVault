"""Stateful fakes of the Google Drive v3 and Microsoft Graph endpoints LifeVault uses."""

from __future__ import annotations

import hashlib
import itertools
import json
import re
from urllib.parse import parse_qs

import httpx
import keyring.backend
from keyring.errors import PasswordDeleteError


class MemoryKeyring(keyring.backend.KeyringBackend):
    priority = 10  # type: ignore[assignment]

    def __init__(self) -> None:
        super().__init__()
        self.store: dict[tuple[str, str], str] = {}

    def get_password(self, service, username):
        return self.store.get((service, username))

    def set_password(self, service, username, password):
        self.store[(service, username)] = password

    def delete_password(self, service, username):
        if (service, username) not in self.store:
            raise PasswordDeleteError("missing")
        del self.store[(service, username)]


class TokenServer:
    """OAuth token endpoint: issues access tokens, optionally rotates refresh tokens."""

    def __init__(self, rotate: bool = False) -> None:
        self.rotate = rotate
        self.counter = itertools.count(1)
        self.valid_access: set[str] = set()
        self.requests: list[dict[str, list[str]]] = []
        self.current_refresh = "refresh-0"

    def __call__(self, request: httpx.Request) -> httpx.Response:
        form = parse_qs(request.content.decode())
        self.requests.append(form)
        grant = form["grant_type"][0]
        if grant == "authorization_code":
            if "code_verifier" not in form or form["code"][0] != "good-code":
                return httpx.Response(400, json={"error": "invalid_grant"})
        elif form["refresh_token"][0] != self.current_refresh:
            return httpx.Response(400, json={"error": "invalid_grant"})
        n = next(self.counter)
        access = f"access-{n}"
        self.valid_access.add(access)
        body = {"access_token": access, "expires_in": 3600, "token_type": "Bearer"}
        if grant == "authorization_code" or self.rotate:
            self.current_refresh = f"refresh-{n}"
            body["refresh_token"] = self.current_refresh
        return httpx.Response(200, json=body)

    def authorized(self, request: httpx.Request) -> bool:
        auth = request.headers.get("Authorization", "")
        return auth.startswith("Bearer ") and auth[7:] in self.valid_access


class FakeDrive:
    def __init__(self, tokens: TokenServer) -> None:
        self.tokens = tokens
        self.files: dict[str, dict] = {}  # id -> {name, parents, revisions: {rev: bytes}, head}
        self.ids = itertools.count(1)
        self.revs = itertools.count(1)
        self.log: list[httpx.Request] = []
        self.fail_next_with: int | None = None

    def _meta(self, fid: str) -> dict:
        f = self.files[fid]
        data = f["revisions"][f["head"]]
        return {
            "id": fid,
            "name": f["name"],
            "headRevisionId": f["head"],
            "size": str(len(data)),
            "md5Checksum": hashlib.md5(data).hexdigest(),
            "modifiedTime": "2026-12-09T00:00:00Z",
        }

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.log.append(request)
        if not self.tokens.authorized(request):
            return httpx.Response(401, json={"error": {"code": 401}})
        if self.fail_next_with:
            code, self.fail_next_with = self.fail_next_with, None
            return httpx.Response(code)
        path, q = request.url.path, dict(request.url.params)
        if request.method == "GET" and path == "/drive/v3/files":
            assert q.get("spaces") == "appDataFolder"
            m = re.search(r"name = '([^']+)'", q.get("q", ""))
            hits = [fid for fid, f in self.files.items() if not m or f["name"] == m.group(1)]
            return httpx.Response(200, json={"files": [self._meta(fid) for fid in hits]})
        if request.method == "POST" and path == "/upload/drive/v3/files":
            assert q["uploadType"] == "multipart"
            boundary = request.headers["Content-Type"].split("boundary=")[1]
            parts = request.content.split(f"--{boundary}".encode())
            meta = json.loads(parts[1].split(b"\r\n\r\n", 1)[1].rstrip(b"\r\n"))
            data = parts[2].split(b"\r\n\r\n", 1)[1][:-2]
            assert meta["parents"] == ["appDataFolder"]
            fid, rev = f"file{next(self.ids)}", f"rev{next(self.revs)}"
            self.files[fid] = {"name": meta["name"], "revisions": {rev: data}, "head": rev}
            return httpx.Response(200, json=self._meta(fid))
        if m := re.fullmatch(r"/upload/drive/v3/files/(\w+)", path):
            assert request.method == "PATCH" and q["uploadType"] == "media"
            f = self.files[m.group(1)]
            rev = f"rev{next(self.revs)}"
            f["revisions"][rev] = request.content
            f["head"] = rev
            return httpx.Response(200, json=self._meta(m.group(1)))
        if m := re.fullmatch(r"/drive/v3/files/(\w+)/revisions/(\w+)", path):
            assert q.get("alt") == "media"
            return httpx.Response(200, content=self.files[m.group(1)]["revisions"][m.group(2)])
        if request.method == "DELETE" and (m := re.fullmatch(r"/drive/v3/files/(\w+)", path)):
            self.files.pop(m.group(1), None)
            return httpx.Response(204)
        return httpx.Response(404)


class FakeGraph:
    UPLOAD_HOST = "upload.graph.example"

    def __init__(self, tokens: TokenServer) -> None:
        self.tokens = tokens
        self.files: dict[str, tuple[bytes, str]] = {}  # name -> (bytes, eTag)
        self.versions = itertools.count(1)
        self.sessions: dict[str, dict] = {}
        self.log: list[httpx.Request] = []

    def _etag(self) -> str:
        return f'"{{4A6C-ETAG}},{next(self.versions)}"'

    def _item(self, name: str) -> dict:
        data, etag = self.files[name]
        return {
            "name": name,
            "eTag": etag,
            "size": len(data),
            "lastModifiedDateTime": "2026-12-09T00:00:00Z",
        }

    def _precondition(
        self, request: httpx.Request, name: str, conflict_fail: bool
    ) -> httpx.Response | None:
        if_match = request.headers.get("If-Match")
        if conflict_fail and name in self.files:
            return httpx.Response(409, json={"error": {"code": "nameAlreadyExists"}})
        if if_match is not None and (name not in self.files or self.files[name][1] != if_match):
            return httpx.Response(412, json={"error": {"code": "preconditionFailed"}})
        return None

    def handler(self, request: httpx.Request) -> httpx.Response:
        self.log.append(request)
        if request.url.host == self.UPLOAD_HOST:
            assert "Authorization" not in request.headers, "bearer token leaked to upload URL"
            sess = self.sessions[request.url.path]
            start, rest = request.headers["Content-Range"][6:].split("-")
            end, total = rest.split("/")
            assert int(start) == len(sess["buf"])
            sess["buf"] += request.content
            if int(end) + 1 < int(total):
                return httpx.Response(202, json={"nextExpectedRanges": [f"{int(end) + 1}-"]})
            self.files[sess["name"]] = (bytes(sess["buf"]), self._etag())
            return httpx.Response(201, json=self._item(sess["name"]))
        if not self.tokens.authorized(request):
            return httpx.Response(401)
        path = request.url.path
        m = re.fullmatch(
            r"/v1\.0/me/drive/special/approot:/(.+?):(/content|/createUploadSession)?", path
        )
        if path == "/v1.0/me/drive/special/approot/children":
            return httpx.Response(200, json={"value": [{"name": n} for n in self.files]})
        if not m:
            return httpx.Response(404)
        name, action = m.group(1), m.group(2)
        conflict_fail = request.url.params.get("@microsoft.graph.conflictBehavior") == "fail"
        if action is None and request.method == "GET":
            return (
                httpx.Response(200, json=self._item(name))
                if name in self.files
                else httpx.Response(404)
            )
        if action is None and request.method == "DELETE":
            return httpx.Response(204) if self.files.pop(name, None) else httpx.Response(404)
        if action == "/content" and request.method == "GET":
            return (
                httpx.Response(200, content=self.files[name][0])
                if name in self.files
                else httpx.Response(404)
            )
        if action == "/content" and request.method == "PUT":
            if err := self._precondition(request, name, conflict_fail):
                return err
            self.files[name] = (request.content, self._etag())
            return httpx.Response(200, json=self._item(name))
        if action == "/createUploadSession":
            behavior = json.loads(request.content)["item"]["@microsoft.graph.conflictBehavior"]
            if err := self._precondition(request, name, behavior == "fail"):
                return err
            sid = f"/session/{len(self.sessions) + 1}"
            self.sessions[sid] = {"name": name, "buf": bytearray()}
            return httpx.Response(200, json={"uploadUrl": f"https://{self.UPLOAD_HOST}{sid}"})
        return httpx.Response(405)
