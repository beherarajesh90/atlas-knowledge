"""Create a small demo workspace in a running dev stack (standard library only).

Signs in as the demo users from the bundled Keycloak realm (development only), then:
alice creates "Northwind Demo", invites kim (knowledge manager), emma, finn and eve (employees)
and audrey (auditor), and makes an Engineering group of emma and finn. kim uploads the evaluation
corpus: the leave policy and expenses are shared with everyone, the security handbook with the
Engineering group, the on-call runbook with emma only, and the board compensation file stays
private to kim. Running it again only adds what is missing. Usage: python scripts_seed_demo.py
"""

import json
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

KEYCLOAK = "http://127.0.0.1:8081/realms/atlas/protocol/openid-connect/token"
API = "http://127.0.0.1:8000/api/v1"


def token(user: str) -> str:
    body = urllib.parse.urlencode(
        {
            "grant_type": "password",
            "client_id": "atlas-dev-cli",
            "username": user,
            "password": "demo-password",
        }
    ).encode()
    # Keycloak issues tokens for the host name it is addressed by, and the API expects localhost.
    req = urllib.request.Request(KEYCLOAK, body, headers={"Host": "localhost:8081"})
    with urllib.request.urlopen(req) as resp:  # noqa: S310
        return str(json.load(resp)["access_token"])


def call(
    tok: str,
    method: str,
    path: str,
    tenant: str | None = None,
    body: object = None,
    file: tuple[str, bytes] | None = None,
) -> Any:
    headers = {"Authorization": f"Bearer {tok}", "Content-Type": "application/json"}
    if tenant:
        headers["X-Tenant-ID"] = tenant
    data = json.dumps(body).encode() if body is not None else None
    if file is not None:  # (filename, bytes) sent as multipart form data
        boundary = uuid.uuid4().hex
        head = (
            f'--{boundary}\r\nContent-Disposition: form-data; name="file"; filename="{file[0]}"\r\n'
            "Content-Type: application/octet-stream\r\n\r\n"
        ).encode()
        data = head + file[1] + f"\r\n--{boundary}--\r\n".encode()
        headers["Content-Type"] = f"multipart/form-data; boundary={boundary}"
    req = urllib.request.Request(f"{API}{path}", data, headers, method=method)  # noqa: S310
    try:
        with urllib.request.urlopen(req) as resp:  # noqa: S310
            raw = resp.read()
            return json.loads(raw) if raw else None
    except urllib.error.HTTPError as exc:
        raise SystemExit(f"{method} {path} failed: {exc.code} {exc.read().decode()}") from exc


CORPUS = Path(__file__).resolve().parents[2] / "evals" / "datasets" / "v1" / "corpus"
PEOPLE = (
    ("kim", "knowledge_manager"),
    ("emma", "employee"),
    ("finn", "employee"),
    ("eve", "employee"),
    ("audrey", "auditor"),
)
GROUPS = {"Engineering": ("emma", "finn")}
# file -> who may read it (the uploader, kim, always can)
SHARING: dict[str, tuple[str, str | None]] = {
    "hr-leave-policy.md": ("workspace", None),
    "finance-expenses.md": ("workspace", None),
    "it-security-handbook.md": ("group", "Engineering"),
    "eng-oncall-runbook.md": ("user", "emma"),
    "finance-board-compensation.md": ("private", None),
}


def main() -> None:
    tokens = {u: token(u) for u in ("alice", *(name for name, _ in PEOPLE))}
    alice = tokens["alice"]
    existing = [
        m for m in call(alice, "GET", "/me")["memberships"] if m["name"] == "Northwind Demo"
    ]
    if existing:
        tenant = existing[0]["tenant_id"]
    else:
        ws = call(alice, "POST", "/workspaces", body={"name": "Northwind Demo"})
        tenant = ws.get("id") or ws["tenant_id"]
    members = {m["email"] for m in call(alice, "GET", "/members", tenant)}
    for name, role in PEOPLE:
        if f"{name}@atlas.demo" not in members:
            call(
                alice, "POST", "/invitations", tenant, {"email": f"{name}@atlas.demo", "role": role}
            )
        call(tokens[name], "GET", "/me")  # signing in claims the invitation
    ids = {name: call(tokens[name], "GET", "/me")["user_id"] for name, _ in PEOPLE}

    groups = {g["name"]: g["id"] for g in call(alice, "GET", "/groups", tenant)}
    for gname, users in GROUPS.items():
        if gname not in groups:
            groups[gname] = call(alice, "POST", "/groups", tenant, {"name": gname})["id"]
        for u in users:
            call(alice, "PUT", f"/groups/{groups[gname]}/members/{ids[u]}", tenant)

    kim = tokens["kim"]
    have = {d["title"] for d in call(kim, "GET", "/documents?limit=100", tenant)["items"]}
    for name, (kind, who) in SHARING.items():
        if Path(name).stem in have:
            continue
        up = call(
            kim, "POST", "/documents/upload", tenant, file=(name, (CORPUS / name).read_bytes())
        )
        grants: list[dict[str, object]] = []
        if kind == "workspace":
            grants = [{"principal_type": "workspace", "principal_id": None, "permission": "read"}]
        elif kind == "group" and who:
            grants = [
                {"principal_type": "group", "principal_id": groups[who], "permission": "read"}
            ]
        elif kind == "user" and who:
            grants = [{"principal_type": "user", "principal_id": ids[who], "permission": "read"}]
        if grants:
            call(kim, "PUT", f"/documents/{up['document_id']}/acl", tenant, {"grants": grants})
    print(f"Seeded workspace {tenant}.")
    print("Sign in as alice, kim, emma, finn, eve or audrey. The password is demo-password.")


if __name__ == "__main__":
    main()
