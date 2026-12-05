"""Nodum as an MCP server, driven the way a client drives it: raw JSON-RPC
over Streamable HTTP with a bearer token.

What must hold: no token → 401; a revoked token stops working; the tools do
real work in the vault through the same rules as the app; and nothing crosses
between users.
"""

import asyncio
import base64
import json
import uuid
from typing import Any

import pytest
from httpx import AsyncClient

MCP = "/api/v1/mcp"
ACCEPT = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}


async def _signup(client: AsyncClient, prefix: str) -> dict:
    creds = {
        "email": f"{prefix}-{uuid.uuid4().hex[:12]}@nodumtest.dev",
        "password": "s3cure-Password!",
        "name": "MCP Tester",
    }
    resp = await client.post("/api/v1/auth/signup", json=creds)
    assert resp.status_code == 201, resp.text
    client.cookies.clear()
    return {"Authorization": f"Bearer {resp.json()['data']['access_token']}"}


@pytest.fixture
async def account(client: AsyncClient) -> dict:
    session = await _signup(client, "mcp")
    minted = await client.post("/api/v1/mcp-tokens", json={"name": "test client"}, headers=session)
    assert minted.status_code == 201, minted.text
    data = minted.json()["data"]
    vaults = (await client.get("/api/v1/vaults", headers=session)).json()["data"]
    return {
        "session": session,
        "token": data["token"],
        "token_id": data["id"],
        "mcp": {**ACCEPT, "Authorization": f"Bearer {data['token']}"},
        "vault_id": vaults[0]["id"],
    }


def sse_messages(text: str) -> list[dict]:
    """Every JSON-RPC message in an SSE body (the server answers each POST as a
    short event stream: notifications first, the response last)."""
    out: list[dict] = []
    for block in text.replace("\r\n", "\n").split("\n\n"):
        data = "\n".join(line[5:].lstrip() for line in block.split("\n") if line.startswith("data:"))
        if data:
            out.append(json.loads(data))
    return out


async def rpc_all(
    client: AsyncClient, headers: dict, method: str, params: dict | None = None, id_: int = 1
) -> list[dict]:
    """The response AND any notifications that came before it."""
    body: dict[str, Any] = {"jsonrpc": "2.0", "id": id_, "method": method}
    if params is not None:
        body["params"] = params
    resp = await client.post(MCP, json=body, headers=headers)
    assert resp.status_code == 200, f"{method}: {resp.status_code} {resp.text[:300]}"
    if resp.headers.get("content-type", "").startswith("text/event-stream"):
        return sse_messages(resp.text)
    return [resp.json()]


async def rpc(client: AsyncClient, headers: dict, method: str, params: dict | None = None, id_: int = 1) -> Any:
    messages = await rpc_all(client, headers, method, params, id_)
    replies = [m for m in messages if m.get("id") == id_]
    assert replies, f"{method}: no response in {messages!r}"
    return replies[-1]


async def call(client: AsyncClient, headers: dict, tool: str, **arguments: Any) -> Any:
    """tools/call → structured result (or raise with the tool's message)."""
    out = await rpc(client, headers, "tools/call", {"name": tool, "arguments": arguments})
    result = out["result"]
    if result.get("isError"):
        raise AssertionError(f"{tool} failed: {result['content'][0]['text']}")
    if "structuredContent" in result:
        sc = result["structuredContent"]
        return sc.get("result", sc)
    return result["content"]


async def test_no_token_is_401_with_a_bearer_challenge(client: AsyncClient) -> None:
    resp = await client.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=ACCEPT)
    assert resp.status_code == 401
    assert "bearer" in resp.headers.get("www-authenticate", "").lower()
    bad = await client.post(
        MCP,
        json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
        headers={**ACCEPT, "Authorization": "Bearer nodum_mcp_nope"},
    )
    assert bad.status_code == 401


async def test_initialize_and_tools_list(client: AsyncClient, account: dict) -> None:
    init = await rpc(
        client,
        account["mcp"],
        "initialize",
        {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "pytest", "version": "0"}},
    )
    assert init["result"]["serverInfo"]["name"] == "nodum"
    assert "vault" in init["result"]["instructions"].lower()
    tools = (await rpc(client, account["mcp"], "tools/list"))["result"]["tools"]
    names = {t["name"] for t in tools}
    for expected in (
        "list_vaults",
        "create_vault",
        "get_tree",
        "create_folder",
        "list_notes",
        "search_notes",
        "read_note",
        "create_note",
        "update_note",
        "rename_note",
        "move_note",
        "delete_note",
        "link_notes",
        "get_backlinks",
        "get_graph",
        "set_item_color",
        "set_graph_groups",
        "import_markdown",
        "import_attachment",
        "export_vault",
        "set_note_tags",
        "daily_note",
    ):
        assert expected in names, expected
    assert len(tools) >= 30


async def test_a_full_session_of_vault_work(client: AsyncClient, account: dict) -> None:
    h = account["mcp"]
    vaults = await call(client, h, "list_vaults")
    assert vaults[0]["id"] == account["vault_id"]

    # A new vault, notes in a folder, links between them.
    vault = await call(client, h, "create_vault", name="Research")
    vid = vault["id"]
    folder = await call(client, h, "create_folder", vault_id=vid, path="Papers/2026")
    assert folder["path"] == "Papers/2026"

    a = await call(
        client,
        h,
        "create_note",
        vault_id=vid,
        title="Attention",
        content="Transformers attend. See [[Scaling]].",
        folder="Papers/2026",
    )
    b = await call(
        client,
        h,
        "create_note",
        vault_id=vid,
        title="Scaling",
        content="Bigger is better, up to a point.",
        folder="Papers/2026",
    )
    assert a["path"] == "Papers/2026/Attention" and b["path"] == "Papers/2026/Scaling"

    # The link in `a` resolved to `b`: backlinks on b, outgoing on a, an edge in the graph.
    back = await call(client, h, "get_backlinks", vault_id=vid, note="Scaling")
    assert [x["title"] for x in back["backlinks"]] == ["Attention"]
    graph = await call(client, h, "get_graph", vault_id=vid)
    assert len(graph["edges"]) == 1
    assert all(not n["unresolved"] for n in graph["nodes"])

    # link_notes appends a wikilink; update_note appends text; read_note sees both.
    await call(client, h, "link_notes", vault_id=vid, from_note="Scaling", to_note="Attention")
    await call(
        client,
        h,
        "update_note",
        vault_id=vid,
        note="Papers/2026/Scaling",
        content="Also: [[Attention]] is all you need.",
        mode="append",
    )
    read = await call(client, h, "read_note", vault_id=vid, note="Scaling")
    assert "[[Attention]]" in read["content"] and "Bigger is better" in read["content"]

    # Search, tags, colours, groups.
    hits = await call(client, h, "search_notes", vault_id=vid, query="transformers")
    assert hits[0]["title"] == "Attention"
    tagged = await call(client, h, "set_note_tags", vault_id=vid, note="Attention", add=["ml", "reading"])
    assert set(tagged["tags"]) >= {"ml", "reading"}
    tags = await call(client, h, "list_tags", vault_id=vid)
    assert {t["name"] for t in tags} >= {"ml", "reading"}
    colour = await call(client, h, "set_item_color", vault_id=vid, path="Papers", color="#4c8dff")
    assert colour["kind"] == "folder"
    colours = await call(client, h, "list_item_colors", vault_id=vid)
    assert colours[0]["path"] == "Papers" and colours[0]["color"] == "#4c8dff"
    groups = await call(client, h, "set_graph_groups", vault_id=vid, groups=[{"query": "tag:#ml", "color": "#eb3b5a"}])
    assert groups["groups"][0]["query"] == "tag:#ml"

    # Rename and move; the tree reflects it; export sees the files.
    await call(client, h, "rename_note", vault_id=vid, note="Scaling", new_title="Scaling laws")
    moved = await call(client, h, "move_note", vault_id=vid, note="Scaling laws", folder="Archive")
    assert moved["path"] == "Archive/Scaling laws"
    tree = await call(client, h, "get_tree", vault_id=vid)
    top = {i["name"] for i in tree["items"] if i["type"] == "folder"}
    assert {"Papers", "Archive"} <= top
    exported = await call(client, h, "export_vault", vault_id=vid)
    assert {f["path"] for f in exported["files"]} == {"Papers/2026/Attention.md", "Archive/Scaling laws.md"}
    zipped = await call(client, h, "export_vault", vault_id=vid, as_zip=True)
    assert base64.b64decode(zipped["zip_base64"])[:2] == b"PK"

    # Import several files at once — links between them resolve in one pass.
    imported = await call(
        client,
        h,
        "import_markdown",
        vault_id=vid,
        files=[
            {"path": "Ideas/One.md", "content": "Leads to [[Two]]."},
            {"path": "Ideas/Two.md", "content": "Came from [[One]]."},
        ],
    )
    assert imported["imported"] == 2
    # The paths given are the paths kept — no "wrapper folder" unwrapping here.
    listed = await call(client, h, "list_notes", vault_id=vid, folder="Ideas")
    assert sorted(n["path"] for n in listed) == ["Ideas/One", "Ideas/Two"], listed
    graph = await call(client, h, "get_graph", vault_id=vid)
    ghosts = {n["title"].lower() for n in graph["nodes"] if n["unresolved"]}
    assert not ghosts & {"one", "two"}, ghosts
    # (The rename above left [[Scaling]] in "Attention" pointing at the OLD
    # name — a ghost, exactly as the app shows it, so the person can see it.)

    # An attachment, embeddable.
    png = base64.b64encode(
        bytes.fromhex(
            "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4890000000d4944415478da6360000002000154a24f5f0000000049454e44ae426082"
        )
    ).decode()
    att = await call(client, h, "import_attachment", vault_id=vid, filename="dot.png", content_base64=png)
    assert att["embed"] == "![[dot.png]]"

    # Bookmarks, daily note, delete.
    await call(client, h, "bookmark_note", vault_id=vid, note="Attention")
    assert [b["title"] for b in await call(client, h, "list_bookmarks", vault_id=vid)] == ["Attention"]
    daily = await call(client, h, "daily_note", vault_id=vid)
    assert daily["title"]
    gone = await call(client, h, "delete_note", vault_id=vid, note="Ideas/Two")
    assert gone["deleted"] is True

    # delete_vault demands confirmation and never deletes the last vault.
    with pytest.raises(AssertionError, match="confirm=true"):
        await call(client, h, "delete_vault", vault_id=vid)
    assert (await call(client, h, "delete_vault", vault_id=vid, confirm=True))["deleted"] is True


async def test_tools_never_cross_users(client: AsyncClient, account: dict) -> None:
    h = account["mcp"]
    vid = account["vault_id"]
    secret = await call(client, h, "create_note", vault_id=vid, title="Salary review", content="TOP SECRET BODY")
    await call(client, h, "create_folder", vault_id=vid, path="Private")

    other_session = await _signup(client, "mcp-other")
    other_token = (await client.post("/api/v1/mcp-tokens", json={"name": "x"}, headers=other_session)).json()["data"][
        "token"
    ]
    other = {**ACCEPT, "Authorization": f"Bearer {other_token}"}
    # The other user's token cannot see or touch this account's vault…
    with pytest.raises(AssertionError, match=r"not found|No note"):
        await call(client, other, "list_notes", vault_id=vid)
    with pytest.raises(AssertionError):
        await call(client, other, "create_note", vault_id=vid, title="Intruder", content="x")
    # …not by title, not by id, not by path, not by pattern, and the error never
    # says whether the note or folder exists ("Vault not found." every time).
    for ref in ("Salary review", secret["id"], "Salary review", "%", "S%", "salary REVIEW"):
        with pytest.raises(AssertionError, match=r"Vault not found") as exc:
            await call(client, other, "read_note", vault_id=vid, note=ref)
        assert "TOP SECRET" not in str(exc.value) and "Salary" not in str(exc.value)
    for tool, extra in (
        ("bookmark_note", {"note": "Salary review"}),
        ("get_backlinks", {"note": "Salary review"}),
        ("update_note", {"note": "Salary review", "content": "x"}),
        ("delete_note", {"note": "Salary review"}),
        ("rename_folder", {"path": "Private", "new_name": "P"}),
        ("rename_folder", {"path": "Nope", "new_name": "P"}),
        ("delete_folder", {"path": "Private", "confirm": True}),
        ("list_item_colors", {}),
        ("export_vault", {}),
    ):
        with pytest.raises(AssertionError, match=r"Vault not found"):
            await call(client, other, tool, vault_id=vid, **extra)
    # The resource, too.
    res = await rpc(client, other, "resources/read", {"uri": f"nodum://vault/{vid}/note/Salary review"})
    assert "error" in res and "TOP SECRET" not in str(res)
    # And nothing was written into this account's vault along the way.
    assert await call(client, h, "list_bookmarks", vault_id=vid) == []
    assert (await call(client, h, "read_note", vault_id=vid, note="Salary review"))["content"] == "TOP SECRET BODY"


async def test_item_colors_only_resolve_ids_in_this_vault(client: AsyncClient, account: dict) -> None:
    """A vault's itemColors keys are client-controlled; a foreign note id in
    there must not come back with the foreign note's path."""
    h = account["mcp"]
    other_session = await _signup(client, "mcp-other2")
    other_vaults = (await client.get("/api/v1/vaults", headers=other_session)).json()["data"]
    foreign = await client.post(
        f"/api/v1/vaults/{other_vaults[0]['id']}/notes",
        json={"title": "Their private note", "content": "x"},
        headers=other_session,
    )
    foreign_id = foreign.json()["data"]["id"]
    mine = await call(client, h, "create_note", vault_id=account["vault_id"], title="Mine", content="y")
    patched = await client.patch(
        f"/api/v1/vaults/{account['vault_id']}",
        json={"settings": {"itemColors": {foreign_id: "#ffffff", mine["id"]: "#000000", "not-a-uuid": "#123"}}},
        headers=account["session"],
    )
    assert patched.status_code == 200, patched.text
    colours = await call(client, h, "list_item_colors", vault_id=account["vault_id"])
    assert [c["path"] for c in colours] == ["Mine"], colours


async def test_bad_folder_names_are_errors_not_silent_root(client: AsyncClient, account: dict) -> None:
    h = account["mcp"]
    vid = account["vault_id"]
    with pytest.raises(AssertionError, match=r"Folder name 'Bad\|Name'"):
        await call(client, h, "create_note", vault_id=vid, title="Filed", content="", folder="Bad|Name")
    assert all(n["title"] != "Filed" for n in await call(client, h, "list_notes", vault_id=vid))
    with pytest.raises(AssertionError, match=r"Bad:Name"):
        await call(client, h, "create_folder", vault_id=vid, path="Ok/Bad:Name")
    tree = await call(client, h, "get_tree", vault_id=vid)
    folders = [i["name"] for i in tree["items"] if i["type"] == "folder"]
    assert "Ok" not in folders, "nothing is created when a later segment is invalid"
    note = await call(client, h, "create_note", vault_id=vid, title="Movee", content="", folder="Keep")
    with pytest.raises(AssertionError, match=r"Q\?A"):
        await call(client, h, "move_note", vault_id=vid, note=note["id"], folder="Q?A")
    assert (await call(client, h, "read_note", vault_id=vid, note=note["id"]))["path"] == "Keep/Movee"
    # move_folder never creates its destination.
    with pytest.raises(AssertionError, match=r"No folder at 'Keep/Zed'"):
        await call(client, h, "move_folder", vault_id=vid, path="Keep", new_parent="Keep/Zed")
    tree = await call(client, h, "get_tree", vault_id=vid)
    assert [i["name"] for i in tree["items"] if i["type"] == "folder"] == ["Keep"]


async def test_nested_note_resource_and_body_limits(client: AsyncClient, account: dict) -> None:
    h = account["mcp"]
    vid = account["vault_id"]
    await call(client, h, "create_note", vault_id=vid, title="Deep", content="down here", folder="A/B")
    res = await rpc(client, h, "resources/read", {"uri": f"nodum://vault/{vid}/note/A/B/Deep"})
    assert res["result"]["contents"][0]["text"] == "down here", res
    # A 3 MB attachment (4 MB as base64) goes through; the old 4 MiB transport cap
    # answered it with a bare HTTP 413.
    png_header = bytes.fromhex("89504e470d0a1a0a")
    big = base64.b64encode(png_header + b"\0" * (3 * 1024 * 1024)).decode()
    att = await call(client, h, "import_attachment", vault_id=vid, filename="big.png", content_base64=big)
    assert att["embed"] == "![[big.png]]"
    # Over the app's own attachment limit: a sentence for the model, not a 413.
    huge = base64.b64encode(png_header + b"\0" * (5 * 1024 * 1024)).decode()
    with pytest.raises(AssertionError, match=r"limited to 5 MB"):
        await call(client, h, "import_attachment", vault_id=vid, filename="huge.png", content_base64=huge)


async def test_rate_limit_keys_mcp_traffic_per_verified_token(client: AsyncClient, account: dict) -> None:
    """A verified MCP token gets its own rate-limit bucket; a made-up nodum_
    string does not (it stays on the per-IP bucket, so rotating junk tokens
    buys no extra budget)."""
    from app.core.middlewares.rate_limit_middleware import _authenticated_user

    class R:
        def __init__(self, auth: str) -> None:
            self.headers = {"Authorization": auth}

    assert await _authenticated_user(R("Bearer nodum_mcp_someoneelse")) is None
    assert await _authenticated_user(R("Bearer not-a-token")) is None
    # Before any MCP call the real token is unverified too …
    fresh = await _authenticated_user(R(f"Bearer {account['token']}"))
    # … one call through the gate later it has its own bucket, keyed by hash.
    assert (await rpc(client, account["mcp"], "tools/list"))["result"]["tools"]
    keyed = await _authenticated_user(R(f"Bearer {account['token']}"))
    assert keyed and keyed.startswith("tok:") and account["token"] not in keyed, (fresh, keyed)


async def test_password_change_and_reset_revoke_mcp_tokens(client: AsyncClient) -> None:
    from app.settings import get_settings

    email = f"mcp-pw-{uuid.uuid4().hex[:12]}@nodumtest.dev"
    signed = await client.post(
        "/api/v1/auth/signup", json={"email": email, "password": "s3cure-Password!", "name": "PW"}
    )
    assert signed.status_code == 201, signed.text
    client.cookies.clear()
    session = {"Authorization": f"Bearer {signed.json()['data']['access_token']}"}
    minted = (await client.post("/api/v1/mcp-tokens", json={"name": "laptop"}, headers=session)).json()["data"]
    mcp = {**ACCEPT, "Authorization": f"Bearer {minted['token']}"}
    assert (await rpc(client, mcp, "tools/list"))["result"]["tools"]

    changed = await client.post(
        "/api/v1/auth/change-password",
        json={"current_password": "s3cure-Password!", "new_password": "new-Password-123"},
        headers=session,
    )
    assert changed.status_code == 200, changed.text
    gone = await client.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=mcp)
    assert gone.status_code == 401, "a password change must cut every MCP token"

    # Log in again, mint another, reset the password by code: same outcome.
    # (The change-password revocation marker is second-granular: a session
    # minted in the same second would be revoked too, so wait one out.)
    await asyncio.sleep(1.1)
    client.cookies.clear()
    login = await client.post("/api/v1/auth/login", json={"email": email, "password": "new-Password-123"})
    assert login.status_code == 200, login.text
    session2 = {"Authorization": f"Bearer {login.json()['data']['access_token']}"}
    minted2 = (await client.post("/api/v1/mcp-tokens", json={"name": "phone"}, headers=session2)).json()["data"]
    mcp2 = {**ACCEPT, "Authorization": f"Bearer {minted2['token']}"}
    assert (await rpc(client, mcp2, "tools/list"))["result"]["tools"]
    assert (await client.post("/api/v1/auth/forgot-password", json={"email": email})).status_code == 200
    reset = await client.post(
        "/api/v1/auth/reset-password",
        json={"email": email, "code": get_settings().EMAIL_OTP_DEV_CODE, "new_password": "reset-Password-456"},
    )
    assert reset.status_code == 200, reset.text
    gone2 = await client.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=mcp2)
    assert gone2.status_code == 401, "a password reset must cut every MCP token"
    # The token list shows them revoked rather than silently gone.
    session3 = {"Authorization": f"Bearer {reset.json()['data']['access_token']}"}
    listed = (await client.get("/api/v1/mcp-tokens", headers=session3)).json()["data"]["tokens"]
    assert listed and all(t["revoked_at"] for t in listed), listed


async def test_prepend_keeps_frontmatter_link_notes_is_idempotent_and_attachments_list(
    client: AsyncClient, account: dict
) -> None:
    h = account["mcp"]
    vid = account["vault_id"]
    fm = "---\ntags: [alpha, beta]\naliases: [zz]\n---\nbody"
    note = await call(client, h, "create_note", vault_id=vid, title="Props", content=fm)
    assert (await call(client, h, "read_note", vault_id=vid, note=note["id"]))["properties"]["tags"] == [
        "alpha",
        "beta",
    ]
    await call(client, h, "update_note", vault_id=vid, note=note["id"], content="PRE", mode="prepend")
    read = await call(client, h, "read_note", vault_id=vid, note=note["id"])
    assert read["content"].startswith("---\ntags: [alpha, beta]"), read["content"]
    assert "PRE\n\nbody" in read["content"]
    assert read["properties"]["tags"] == ["alpha", "beta"], "prepend must not bury the frontmatter"

    other = await call(client, h, "create_note", vault_id=vid, title="Other", content="hello")
    first = await call(client, h, "link_notes", vault_id=vid, from_note="Other", to_note="Props")
    assert first["inserted"] == "- [[Props]]" and first["already_linked"] is False
    again = await call(client, h, "link_notes", vault_id=vid, from_note="Other", to_note="Props")
    assert again["already_linked"] is True and again["inserted"] is None
    assert (await call(client, h, "read_note", vault_id=vid, note=other["id"]))["content"].count("[[Props]]") == 1
    with pytest.raises(AssertionError, match="cannot link to itself"):
        await call(client, h, "link_notes", vault_id=vid, from_note="Other", to_note="Other")

    png = base64.b64encode(bytes.fromhex("89504e470d0a1a0a") + b"\0" * 1000).decode()
    await call(client, h, "import_attachment", vault_id=vid, filename="tiny.png", content_base64=png)
    listed = await call(client, h, "list_attachments", vault_id=vid)
    assert [(a["filename"], a["size"]) for a in listed] == [("tiny.png", 1008)], listed

    # A missing note as a resource: a sentence, not a bare "Error creating resource".
    res = await rpc(client, h, "resources/read", {"uri": f"nodum://vault/{vid}/note/Nope"})
    assert "No note called" in res["error"]["message"], res


async def test_token_cap_holds_under_concurrent_creates(client: AsyncClient, account: dict) -> None:
    from app.services.api_token_service import MAX_TOKENS_PER_USER

    results = await asyncio.gather(
        *[client.post("/api/v1/mcp-tokens", json={"name": f"t{i}"}, headers=account["session"]) for i in range(20)]
    )
    codes = sorted(r.status_code for r in results)
    live = [
        t
        for t in (await client.get("/api/v1/mcp-tokens", headers=account["session"])).json()["data"]["tokens"]
        if not t["revoked_at"]
    ]
    assert len(live) == MAX_TOKENS_PER_USER, (len(live), codes)
    assert codes.count(201) == MAX_TOKENS_PER_USER - 1  # the fixture minted one already


async def test_a_deactivated_accounts_tokens_stop_working(client: AsyncClient, account: dict) -> None:
    from sqlalchemy import select, update

    from app.core.db import async_session_factory
    from app.models.auth import ApiToken, User

    assert (await rpc(client, account["mcp"], "tools/list"))["result"]["tools"]
    async with async_session_factory() as db:
        owner = await db.scalar(select(ApiToken.user_id).where(ApiToken.id == account["token_id"]))
        await db.execute(update(User).where(User.id == owner).values(is_active=False))
        await db.commit()
    try:
        resp = await client.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=account["mcp"])
        assert resp.status_code == 401
    finally:
        async with async_session_factory() as db:
            await db.execute(update(User).where(User.id == owner).values(is_active=True))
            await db.commit()


async def test_each_call_is_an_event_stream_and_a_long_import_reports_progress(
    client: AsyncClient, account: dict
) -> None:
    """Streamable HTTP: the answer arrives as SSE, and a client that sent a
    progress token sees the import's progress notifications before the result."""
    h = account["mcp"]
    vid = account["vault_id"]
    resp = await client.post(MCP, json={"jsonrpc": "2.0", "id": 7, "method": "tools/list"}, headers=h)
    assert resp.headers["content-type"].startswith("text/event-stream"), resp.headers
    files = [{"path": f"Bulk/Note {i}.md", "content": f"Note {i} links [[Note {(i + 1) % 25}]]."} for i in range(25)]
    messages = await rpc_all(
        client,
        h,
        "tools/call",
        {"name": "import_markdown", "arguments": {"vault_id": vid, "files": files}, "_meta": {"progressToken": "p1"}},
        id_=8,
    )
    progress = [m for m in messages if m.get("method") == "notifications/progress"]
    assert progress, messages
    assert all(m["params"]["progressToken"] == "p1" for m in progress)
    assert progress[0]["params"]["progress"] == 0 and "Importing 25" in progress[0]["params"].get("message", "")
    assert progress[-1]["params"]["progress"] == 25 and progress[-1]["params"]["total"] == 25
    assert any("Resolving links" in (m["params"].get("message") or "") for m in progress)
    final = [m for m in messages if m.get("id") == 8][-1]
    assert final["result"]["structuredContent"]["imported"] == 25
    # The protocol requires clients to accept both JSON and SSE; one that
    # only accepts JSON is told so rather than served a stream it cannot read.
    plain = await client.post(
        MCP,
        json={"jsonrpc": "2.0", "id": 9, "method": "tools/list"},
        headers={**h, "Accept": "application/json"},
    )
    assert plain.status_code == 406


async def test_semantic_search_is_opt_in_shared_and_invalidated(
    client: AsyncClient, account: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from sqlalchemy import text as sql_text
    from sqlalchemy.ext.asyncio import AsyncSession

    from app.core.db import async_session_factory
    from app.services import search_service, semantic_search_service
    from app.settings import get_settings

    calls = []

    async def embed(_client, api_key, inputs):
        assert api_key == "sk-test-semantic"
        calls.extend(inputs)
        return [[1.0] + [0.0] * 383 for _ in inputs]

    settings = get_settings()
    monkeypatch.setattr(settings, "OPENAI_SEMANTIC_SEARCH", True)
    monkeypatch.setattr(settings, "AI_ENCRYPTION_KEY", "test-semantic-encryption-key")
    monkeypatch.setattr(semantic_search_service, "openai_embeddings", embed)
    monkeypatch.setattr(search_service, "openai_embeddings", embed)

    base = f"/api/v1/vaults/{account['vault_id']}"
    auth = account["session"]
    credentials = await client.put(
        "/api/v1/ai/credentials", headers=auth, json={"provider": "openai", "api_key": "sk-test-semantic"}
    )
    assert credentials.status_code == 200
    created = await client.post(
        f"{base}/notes", headers=auth, json={"title": "Transport collectif", "content": "Prendre le train."}
    )
    assert created.status_code == 201
    note_id = created.json()["data"]["id"]

    async def set_enabled(enabled: bool) -> dict:
        response = await client.patch(base, headers=auth, json={"semantic_search_enabled": enabled})
        assert response.status_code == 200
        assert response.json()["data"]["semantic_search_enabled"] is enabled
        return response.json()["data"]

    async def rest_ids(query: str) -> list[str]:
        response = await client.get(f"{base}/search", headers=auth, params={"q": query})
        assert response.status_code == 200
        return [result["id"] for result in response.json()["data"]["results"]]

    async def mcp_results(query: str) -> list[dict]:
        return await call(client, account["mcp"], "search_notes", vault_id=account["vault_id"], query=query)

    # Imported or otherwise generic settings cannot opt the vault in.
    patch = await client.patch(base, headers=auth, json={"settings": {"semantic_search_enabled": True}})
    assert patch.status_code == 200
    assert patch.json()["data"]["semantic_search_enabled"] is False

    # A stored key and an administrator flag are insufficient without vault opt-in.
    assert await rest_ids("train") == [note_id]
    assert [item["id"] for item in await mcp_results("train")] == [note_id]
    async with async_session_factory() as db:
        assert await semantic_search_service.index_pending(db, limit=1) == 0
    assert calls == []

    assert (await set_enabled(True))["semantic_search_available"]
    monkeypatch.setattr(settings, "OPENAI_SEMANTIC_SEARCH", False)
    assert await rest_ids("train") == [note_id]
    assert [item["id"] for item in await mcp_results("train")] == [note_id]
    async with async_session_factory() as db:
        assert await semantic_search_service.index_pending(db, limit=1) == 0
    assert calls == []

    monkeypatch.setattr(settings, "OPENAI_SEMANTIC_SEARCH", True)
    async with async_session_factory() as db:
        assert await semantic_search_service.index_pending(db, limit=1) == 1
    assert calls == ["Transport collectif\nPrendre le train."]
    assert await rest_ids("commute") == [note_id]
    assert [(item["id"], item["snippet"]) for item in await mcp_results("commute")] == [(note_id, "Prendre le train.")]
    assert await rest_ids("commute file:absent") == []
    assert await rest_ids('"commute"') == []

    async def openai_unavailable(*_args):
        raise httpx.ConnectError("Provider unavailable")

    with monkeypatch.context() as unavailable:
        unavailable.setattr(search_service, "openai_embeddings", openai_unavailable)
        assert await rest_ids("train") == [note_id]

    execute = AsyncSession.execute

    async def slower_scan(db, statement, *args, **kwargs):
        if "JOIN LATERAL" in str(statement):
            await execute(db, sql_text("SELECT pg_sleep(0.05)"))
        return await execute(db, statement, *args, **kwargs)

    with monkeypatch.context() as slow_scan:
        slow_scan.setattr(AsyncSession, "execute", slower_scan)
        slow_scan.setattr(search_service, "SEMANTIC_SEARCH_TIMEOUT_MS", 10)
        assert await rest_ids("commute") == []
        assert await rest_ids("train") == [note_id]

    # The off switch ignores even vectors that were already stored.
    await set_enabled(False)
    calls.clear()
    assert await rest_ids("commute") == []
    assert [item["id"] for item in await mcp_results("train")] == [note_id]
    assert calls == []

    await set_enabled(True)
    updated = await client.put(f"{base}/notes/{note_id}/content", headers=auth, json={"content": "Autre contenu."})
    assert updated.status_code == 200
    assert await rest_ids("commute") == []
    await set_enabled(False)


async def test_a_failed_vault_does_not_block_the_index_queue(
    client: AsyncClient, account: dict, monkeypatch: pytest.MonkeyPatch
) -> None:
    import httpx
    from sqlalchemy import select

    from app.core.db import async_session_factory
    from app.models.vaults.note import NoteSearchPassage
    from app.services import semantic_search_service
    from app.settings import get_settings

    monkeypatch.setattr(get_settings(), "OPENAI_SEMANTIC_SEARCH", True)
    monkeypatch.setattr(get_settings(), "AI_ENCRYPTION_KEY", "test-semantic-encryption-key")
    auth = account["session"]
    other = await client.post("/api/v1/vaults", headers=auth, json={"name": "Other search vault"})
    assert other.status_code == 201
    first_vault, failing_vault = account["vault_id"], other.json()["data"]["id"]
    good_note = None
    for vault_id, key in ((first_vault, "healthy-key"), (failing_vault, "expired-key")):
        credentials = await client.put(
            "/api/v1/ai/credentials", headers=auth, json={"provider": "openai", "api_key": key, "vault_id": vault_id}
        )
        assert credentials.status_code == 200
        base = f"/api/v1/vaults/{vault_id}"
        enabled = await client.patch(base, headers=auth, json={"semantic_search_enabled": True})
        assert enabled.status_code == 200
        note = await client.post(f"{base}/notes", headers=auth, json={"title": key, "content": "Some note text"})
        assert note.status_code == 201
        if vault_id == first_vault:
            good_note = note.json()["data"]["id"]

    keys_used = []

    async def embed(_client, key, inputs):
        keys_used.append(key)
        if key == "expired-key":
            request = httpx.Request("POST", "https://api.openai.com/v1/embeddings")
            raise httpx.HTTPStatusError("Expired key", request=request, response=httpx.Response(401))
        return [[1.0] + [0.0] * 383 for _ in inputs]

    monkeypatch.setattr(semantic_search_service, "openai_embeddings", embed)
    async with async_session_factory() as db:
        assert await semantic_search_service.index_pending(db, limit=1) == 0
        assert await semantic_search_service.index_pending(db, limit=1) == 1
        indexed = await db.scalar(
            select(NoteSearchPassage.note_id).where(NoteSearchPassage.note_id == uuid.UUID(good_note))
        )
    assert str(indexed) == good_note
    assert keys_used == ["expired-key", "healthy-key"]


@pytest.mark.parametrize("auth_method", ["none", "client_secret_post"])
async def test_oauth_mcp_requires_consent_and_rotates_credentials(
    client: AsyncClient, account: dict, monkeypatch: pytest.MonkeyPatch, auth_method: str
) -> None:
    from hashlib import sha256
    from urllib.parse import parse_qs, urlsplit

    from app.mcp.oauth import ISSUER_METADATA_PATH, OAUTH_PATH, RESOURCE_METADATA_PATH
    from app.settings import get_settings

    settings = get_settings()
    monkeypatch.setattr(settings, "FRONTEND_BASE_URL", "https://nodum.example.test")
    resource = "https://nodum.example.test/api/v1/mcp"

    async def set_mode(enabled: bool) -> None:
        response = await client.patch(
            "/api/v1/mcp-tokens/settings", headers=account["session"], json={"oauth_enabled": enabled}
        )
        assert response.status_code == 200, response.text
        assert response.json()["data"]["oauth_enabled"] is enabled

    with monkeypatch.context() as insecure_server:
        insecure_server.setattr(settings, "FRONTEND_BASE_URL", "http://nodum.example.test")
        modes = (await client.get("/api/v1/mcp-tokens", headers=account["session"])).json()["data"]
        assert not modes["oauth_available"]
        assert (
            await client.patch("/api/v1/mcp-tokens/settings", headers=account["session"], json={"oauth_enabled": True})
        ).status_code == 400
        assert (await client.get(RESOURCE_METADATA_PATH)).status_code == 404
        assert await call(client, account["mcp"], "list_vaults")

    modes = (await client.get("/api/v1/mcp-tokens", headers=account["session"])).json()["data"]
    assert not modes["oauth_enabled"] and modes["oauth_available"]
    assert await call(client, account["mcp"], "list_vaults")
    assert (await client.patch("/api/v1/mcp-tokens/settings", json={"oauth_enabled": True})).status_code == 401
    assert (
        await client.patch("/api/v1/mcp-tokens/settings", headers=account["session"], json={"oauth_enabled": "true"})
    ).status_code == 422

    other = await _signup(client, "mcp-other-mode")
    minted = await client.post("/api/v1/mcp-tokens", headers=other, json={"name": "Other account"})
    assert minted.status_code == 201
    other_bearer = {**ACCEPT, "Authorization": f"Bearer {minted.json()['data']['token']}"}
    await set_mode(True)
    other_vaults = await call(client, other_bearer, "list_vaults")
    assert [vault["id"] for vault in other_vaults] != [account["vault_id"]]

    refused = await client.post(MCP, json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"}, headers=account["mcp"])
    assert refused.status_code == 401
    assert (
        f'resource_metadata="https://nodum.example.test{RESOURCE_METADATA_PATH}"' in refused.headers["www-authenticate"]
    )
    metadata = (await client.get(RESOURCE_METADATA_PATH)).json()
    assert metadata["resource"] == resource
    issuer = (await client.get(ISSUER_METADATA_PATH)).json()
    assert metadata["authorization_servers"] == [issuer["issuer"]]
    assert issuer["code_challenge_methods_supported"] == ["S256"]

    legacy_token = await client.post("/api/v1/mcp-tokens", headers=account["session"], json={"name": "Manual"})
    assert legacy_token.status_code == 403
    api_key = await client.post(
        "/api/v1/api-keys", headers=account["session"], json={"name": "API", "scopes": ["read"]}
    )
    assert api_key.status_code == 201
    public = await client.get(
        "/api/public/v1/vaults", headers={"Authorization": f"Bearer {api_key.json()['data']['token']}"}
    )
    assert public.status_code == 200

    metadata = {
        "client_name": "MCP test client",
        "redirect_uris": ["https://client.example.test/callback"],
        "grant_types": ["authorization_code", "refresh_token"],
        "response_types": ["code"],
        "token_endpoint_auth_method": auth_method,
    }
    insecure = await client.post(
        f"{OAUTH_PATH}/register", json={**metadata, "redirect_uris": ["http://client.example.test/callback"]}
    )
    assert insecure.status_code == 400
    registered = await client.post(f"{OAUTH_PATH}/register", json=metadata)
    assert registered.status_code == 201, registered.text
    registration = registered.json()
    credentials = {"client_id": registration["client_id"]}
    if auth_method == "client_secret_post":
        credentials["client_secret"] = registration["client_secret"]

    verifier = "a" * 43
    challenge = base64.urlsafe_b64encode(sha256(verifier.encode()).digest()).decode().rstrip("=")
    params = {
        "client_id": registration["client_id"],
        "redirect_uri": metadata["redirect_uris"][0],
        "response_type": "code",
        "code_challenge": challenge,
        "code_challenge_method": "S256",
        "scope": "mcp",
        "state": "test-state",
        "resource": resource,
    }
    unregistered = await client.get(
        f"{OAUTH_PATH}/authorize",
        params={**params, "redirect_uri": "https://client.example.test/other"},
    )
    assert unregistered.status_code == 400
    assert "location" not in unregistered.headers

    async def start() -> str:
        response = await client.get(f"{OAUTH_PATH}/authorize", params=params)
        assert response.status_code == 302, response.text
        url = urlsplit(response.headers["location"])
        assert url.path == "/mcp/authorize"
        request_id = parse_qs(url.query)["request_id"][0]
        return f"{OAUTH_PATH}/requests/{request_id}"

    consent = await start()
    assert (await client.post(consent, json={"decision": "allow"})).status_code == 401
    declined = await client.post(consent, headers=account["session"], json={"decision": "deny"})
    assert parse_qs(urlsplit(declined.json()["data"]["redirect_uri"]).query) == {
        "error": ["access_denied"],
        "state": ["test-state"],
    }

    consent = await start()
    details = await client.get(consent, headers=account["session"])
    assert details.json()["data"]["redirect_host"] == "client.example.test"
    assert details.json()["data"]["oauth_enabled"]
    assert (await client.post(consent, headers=other, json={"decision": "allow"})).status_code == 403
    approved = await client.post(consent, headers=account["session"], json={"decision": "allow"})
    callback = urlsplit(approved.json()["data"]["redirect_uri"])
    assert callback.netloc == "client.example.test"
    result = parse_qs(callback.query)
    assert result["state"] == ["test-state"]
    assert (await client.post(consent, headers=account["session"], json={"decision": "allow"})).status_code == 404

    form = {
        **credentials,
        "grant_type": "authorization_code",
        "redirect_uri": params["redirect_uri"],
        "code": result["code"][0],
        "code_verifier": verifier,
        "resource": resource,
    }
    wrong_target = await client.post(f"{OAUTH_PATH}/token", data={**form, "resource": "https://other.example.test/mcp"})
    assert wrong_target.json()["error"] == "invalid_target"
    wrong_pkce = await client.post(f"{OAUTH_PATH}/token", data={**form, "code_verifier": "b" * 43})
    assert wrong_pkce.json()["error"] == "invalid_grant"
    exchange = await client.post(f"{OAUTH_PATH}/token", data=form)
    assert exchange.status_code == 200, exchange.text
    assert exchange.headers["cache-control"] == "no-store"
    tokens = exchange.json()
    assert 0 < tokens["expires_in"] <= 900
    assert (await client.post(f"{OAUTH_PATH}/token", data=form)).json()["error"] == "invalid_grant"

    headers = {**ACCEPT, "Authorization": f"Bearer {tokens['access_token']}"}
    vaults = await call(client, headers, "list_vaults")
    assert [vault["id"] for vault in vaults] == [account["vault_id"]]
    wrong_api = await client.get("/api/public/v1/vaults", headers=headers)
    assert wrong_api.status_code == 401

    refresh = {
        **credentials,
        "grant_type": "refresh_token",
        "refresh_token": tokens["refresh_token"],
        "resource": resource,
    }
    renewed = await client.post(f"{OAUTH_PATH}/token", data=refresh)
    assert renewed.status_code == 200, renewed.text
    assert (await client.post(f"{OAUTH_PATH}/token", data=refresh)).json()["error"] == "invalid_grant"
    assert (await client.post(MCP, headers=headers)).status_code == 401
    new_tokens = renewed.json()
    new_headers = {**ACCEPT, "Authorization": f"Bearer {new_tokens['access_token']}"}
    assert await call(client, new_headers, "list_vaults") == vaults

    # Switching modes pauses existing credentials without affecting another account.
    await set_mode(False)
    assert (await client.post(MCP, headers=new_headers)).status_code == 401
    assert (
        await client.post(f"{OAUTH_PATH}/token", data={**refresh, "refresh_token": new_tokens["refresh_token"]})
    ).json()["error"] == "invalid_grant"
    assert await call(client, account["mcp"], "list_vaults") == vaults
    assert await call(client, other_bearer, "list_vaults") == other_vaults
    assert (await client.get(RESOURCE_METADATA_PATH)).status_code == 200
    await set_mode(True)
    assert await call(client, new_headers, "list_vaults") == vaults

    connections = (await client.get("/api/v1/mcp-tokens", headers=account["session"])).json()["data"]
    assert connections["oauth_enabled"]
    assert len(connections["tokens"]) == 1
    grant_id = connections["tokens"][0]["id"]
    revoked = await client.delete(f"/api/v1/mcp-tokens/{grant_id}", headers=account["session"])
    assert revoked.status_code == 200
    assert (await client.post(MCP, headers=new_headers)).status_code == 401
    assert (
        await client.post(f"{OAUTH_PATH}/token", data={**refresh, "refresh_token": new_tokens["refresh_token"]})
    ).json()["error"] == "invalid_grant"

    await set_mode(False)
    assert await call(client, account["mcp"], "list_vaults") == vaults
    assert (
        await client.get(
            "/api/public/v1/vaults", headers={"Authorization": f"Bearer {api_key.json()['data']['token']}"}
        )
    ).status_code == 200
