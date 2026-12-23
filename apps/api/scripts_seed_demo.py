"""Create a small demo workspace in a running dev stack (standard library only).

Signs in as the demo users from the bundled Keycloak realm (development only), then:
alice creates "Northwind Demo" and invites kim (knowledge manager), emma (employee) and
audrey (auditor); kim uploads the evaluation corpus. Three files are shared with everyone in the
workspace, one with emma only, and the salary file stays private to kim. Running it again only
uploads files that are missing. Usage: python scripts_seed_demo.py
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
SHARE_ALL = ("hr-leave-policy.md", "it-security-handbook.md", "finance-expenses.md")
SHARE_EMMA = ("eng-oncall-runbook.md",)
PRIVATE = ("finance-board-compensation.md",)


def main() -> None:
    alice, kim, emma, audrey = (token(u) for u in ("alice", "kim", "emma", "audrey"))
    existing = [
        m for m in call(alice, "GET", "/me")["memberships"] if m["name"] == "Northwind Demo"
    ]
    if existing:
        tenant = existing[0]["tenant_id"]
    else:
        ws = call(alice, "POST", "/workspaces", body={"name": "Northwind Demo"})
        tenant = ws.get("id") or ws["tenant_id"]
        for email, role in (
            ("kim@atlas.demo", "knowledge_manager"),
            ("emma@atlas.demo", "employee"),
            ("audrey@atlas.demo", "auditor"),
        ):
            call(alice, "POST", "/invitations", tenant, {"email": email, "role": role})
        for tok in (kim, emma, audrey):
            call(tok, "GET", "/me")  # signing in claims the invitation
    emma_id = call(emma, "GET", "/me")["user_id"]
    have = {d["title"] for d in call(kim, "GET", "/documents?limit=100", tenant)["items"]}
    for name in (*SHARE_ALL, *SHARE_EMMA, *PRIVATE):
        title = Path(name).stem
        if title in have:
            continue
        up = call(
            kim, "POST", "/documents/upload", tenant, file=(name, (CORPUS / name).read_bytes())
        )
        grants: list[dict[str, object]] = []
        if name in SHARE_ALL:
            grants = [{"principal_type": "workspace", "principal_id": None, "permission": "read"}]
        elif name in SHARE_EMMA:
            grants = [{"principal_type": "user", "principal_id": emma_id, "permission": "read"}]
        if grants:
            call(kim, "PUT", f"/documents/{up['document_id']}/acl", tenant, {"grants": grants})
    print(f"Seeded workspace {tenant}.")
    print("Sign in as alice, kim, emma or audrey. The password is demo-password.")


if __name__ == "__main__":
    main()
