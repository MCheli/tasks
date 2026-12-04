"""Cross-user isolation: anyone with a verified Google account can sign up, so every route that
touches lists, tasks, cycles, notes or API keys must keep one user's data invisible and
untouchable to another.

Alice gets a full set of data (both lists, Mark-style and agent items, a notes log, a closed
cycle with historical rows, an API key). Bob then tries every authenticated REST route against
it, with a session cookie and with his own API key, and every MCP tool with his API key as the
bearer token. Afterwards Alice's data must be exactly as she left it.

`test_every_api_route_is_classified` fails when a route is added to the app without being
listed here, so a new endpoint can't skip this check.
"""

from __future__ import annotations

import pytest

from app.main import app

SECRET = "ALICE-SECRET"  # in every title/note/source of Alice's, never in a response to Bob

MCP_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
}

# Routes that don't read or write per-user data (or only the caller's own session).
PUBLIC_ROUTES = {
    ("GET", "/api/health"),
    ("GET", "/api/health/db"),
    ("POST", "/api/auth/login"),
    ("POST", "/api/auth/demo"),
    ("GET", "/api/auth/config"),
    ("POST", "/api/auth/logout"),
    ("GET", "/api/auth/google/login"),
    ("GET", "/api/auth/google/callback"),
    ("GET", "/api/auth/google/status"),
}

# Routes Bob attacks below. Keep in sync with `_attack_rest`.
ATTACKED_ROUTES = {
    ("GET", "/api/auth/me"),
    ("GET", "/api/cycles/current"),
    ("GET", "/api/cycles"),
    ("GET", "/api/cycles/{cycle_id}"),
    ("POST", "/api/cycles/{cycle_id}/transition"),
    ("POST", "/api/tasks"),
    ("GET", "/api/tasks"),
    ("GET", "/api/tasks/overview"),
    ("GET", "/api/tasks/{task_id}"),
    ("PATCH", "/api/tasks/{task_id}"),
    ("DELETE", "/api/tasks/{task_id}"),
    ("POST", "/api/tasks/{task_id}/reorder"),
    ("POST", "/api/tasks/{task_id}/notes"),
    ("GET", "/api/history"),
    ("GET", "/api/api-keys"),
    ("POST", "/api/api-keys"),
    ("DELETE", "/api/api-keys/{key_id}"),
}

MCP_TOOLS = {
    "list_tasks",
    "get_task",
    "create_task",
    "update_task",
    "complete_task",
    "reopen_task",
    "add_note",
}


def test_every_api_route_is_classified():
    paths = app.openapi()["paths"]
    routes = {(m.upper(), p) for p, ops in paths.items() for m in ops}
    unclassified = routes - PUBLIC_ROUTES - ATTACKED_ROUTES
    assert not unclassified, f"add these to test_isolation.py: {sorted(unclassified)}"
    stale = (PUBLIC_ROUTES | ATTACKED_ROUTES) - routes
    assert not stale, f"routes no longer exist: {sorted(stale)}"


# ---------------------------------------------------------------------------
# Fixtures: Alice's data, Bob's credentials
# ---------------------------------------------------------------------------


async def _login(client, email: str) -> None:
    client.cookies.clear()
    r = await client.post("/api/auth/login", json={"email": email, "password": "secret"})
    assert r.status_code == 200, r.text


async def _alice_snapshot(client, key: str) -> dict:
    """Everything Alice can see, to compare before and after Bob's attempts."""
    h = {"X-API-Key": key}
    snap = {}
    for category in ("personal", "professional"):
        r = await client.get(f"/api/history?category={category}&owner=all", headers=h)
        assert r.status_code == 200
        body = r.json()
        for lineage in body.get("lineages", []):
            lineage.pop("last_seen_at", None)  # "now" while the cycle is open
        snap[f"history:{category}"] = body
    r = await client.get("/api/tasks?owner=all&include_done=true", headers=h)
    snap["tasks"] = r.json()
    for t in r.json()["tasks"]:
        d = await client.get(f"/api/tasks/{t['id']}", headers=h)
        assert d.status_code == 200
        snap[f"task:{t['id']}"] = d.json()
    r = await client.get("/api/api-keys", headers=h)
    snap["keys"] = [{k: v for k, v in row.items() if k != "last_used_at"} for row in r.json()]
    return snap


@pytest.fixture
async def alice(client, test_user):
    """Alice's data. Returns ids of everything Bob will go after."""
    await _login(client, test_user.email)

    async def create(category, title, **extra):
        r = await client.post(
            "/api/tasks", json={"category": category, "title": f"{SECRET} {title}", **extra}
        )
        assert r.status_code == 201, r.text
        return r.json()["task"]

    forwarded = await create("personal", "forwarded")
    finished = await create("personal", "finished")
    agent = await create(
        "personal", "agent item", owner="agent", source=f"{SECRET}-src", link="https://x.test/1"
    )
    pro = await create("professional", "pro item")
    r = await client.post(f"/api/tasks/{agent['id']}/notes", json={"body": f"{SECRET} note"})
    assert r.status_code == 201

    # Close the personal cycle so Alice also has a historical cycle and historical rows.
    old_cycle = (await client.get("/api/cycles/current?category=personal")).json()["cycle"]["id"]
    r = await client.post(
        f"/api/cycles/{old_cycle}/transition",
        json={
            "actions": [
                {"persistent_task_id": forwarded["persistent_task_id"], "action": "forward"},
                {"persistent_task_id": finished["persistent_task_id"], "action": "complete"},
            ]
        },
    )
    assert r.status_code == 201, r.text
    new_cycle = r.json()["new_cycle"]["id"]
    pro_cycle = (await client.get("/api/cycles/current?category=professional")).json()["cycle"][
        "id"
    ]

    r = await client.post("/api/api-keys", json={"name": f"{SECRET}-key"})
    assert r.status_code == 201
    key = r.json()
    client.cookies.clear()

    current = (
        await client.get(
            "/api/tasks?owner=all&include_done=true", headers={"X-API-Key": key["key"]}
        )
    ).json()["tasks"]
    task_ids = {t["id"] for t in current} | {
        forwarded["id"],
        finished["id"],
        agent["id"],
        pro["id"],
    }
    return {
        "task_ids": sorted(task_ids),  # current rows and the closed cycle's rows
        "pids": sorted({t["persistent_task_id"] for t in current}),
        "numbers": sorted({t["display_id"] for t in current}),
        "cycle_ids": [old_cycle, new_cycle, pro_cycle],
        "key_id": key["id"],
        "key": key["key"],
    }


@pytest.fixture
async def bob(client, other_user):
    """Bob's own API key and one task of his own (so his #1 exists too)."""
    await _login(client, other_user.email)
    r = await client.post("/api/tasks", json={"category": "personal", "title": "Bob's task"})
    assert r.status_code == 201
    r = await client.post("/api/api-keys", json={"name": "bob-key"})
    assert r.status_code == 201
    client.cookies.clear()
    return {"key": r.json()["key"]}


def _clean(r) -> None:
    """A response to Bob carries nothing of Alice's."""
    assert SECRET not in r.text, r.text


# ---------------------------------------------------------------------------
# REST
# ---------------------------------------------------------------------------


async def _attack_rest(client, headers: dict, alice: dict) -> None:
    async def expect(method, url, code, **kw):
        r = await client.request(method, url, headers=headers, **kw)
        assert r.status_code == code, f"{method} {url}: {r.status_code} {r.text}"
        _clean(r)
        return r

    # Direct access to Alice's tasks by id: read, update, complete, reorder, note, delete.
    for tid in alice["task_ids"]:
        await expect("GET", f"/api/tasks/{tid}", 404)
        await expect("PATCH", f"/api/tasks/{tid}", 404, json={"title": "pwned"})
        await expect("PATCH", f"/api/tasks/{tid}", 404, json={"status": "completed"})
        await expect("PATCH", f"/api/tasks/{tid}", 404, json={"agent_status": "done"})
        await expect("POST", f"/api/tasks/{tid}/reorder", 404, json={"new_position": 0})
        await expect("POST", f"/api/tasks/{tid}/notes", 404, json={"body": "pwned"})
        await expect("DELETE", f"/api/tasks/{tid}", 404)

    # Alice's cycles: read, close.
    for cid in alice["cycle_ids"]:
        await expect("GET", f"/api/cycles/{cid}?owner=all", 404)
        await expect("POST", f"/api/cycles/{cid}/transition", 404, json={"actions": []})

    # Alice's API key: revoke.
    await expect("DELETE", f"/api/api-keys/{alice['key_id']}", 404)

    # Listings only ever show Bob's own data.
    me = await expect("GET", "/api/auth/me", 200)
    assert me.json()["email"] == "bob@example.com"
    await expect("GET", "/api/tasks?owner=all&include_done=true&limit=500", 200)
    await expect("GET", f"/api/tasks?q={SECRET}&include_done=true", 200)
    await expect("GET", "/api/tasks/overview", 200)
    for category in ("personal", "professional"):
        await expect("GET", f"/api/cycles/current?category={category}&owner=all", 200)
        await expect("GET", f"/api/cycles?category={category}&owner=all", 200)
        await expect("GET", f"/api/history?category={category}&owner=all", 200)
    keys = await expect("GET", "/api/api-keys", 200)
    assert alice["key_id"] not in keys.text

    # Creating lands in Bob's own lists, and Bob's transition can't name Alice's tasks.
    await expect("POST", "/api/tasks", 201, json={"category": "personal", "title": "mine"})
    await expect("POST", "/api/api-keys", 201, json={"name": "another"})
    bob_cycle = (await expect("GET", "/api/cycles/current?category=professional", 200)).json()[
        "cycle"
    ]["id"]
    await expect(
        "POST",
        f"/api/cycles/{bob_cycle}/transition",
        400,
        json={
            "actions": [{"persistent_task_id": pid, "action": "complete"} for pid in alice["pids"]]
        },
    )


@pytest.mark.parametrize("auth", ["session", "api_key"])
async def test_rest_routes_keep_users_apart(client, alice, bob, other_user, auth):
    before = await _alice_snapshot(client, alice["key"])

    if auth == "session":
        await _login(client, other_user.email)
        headers = {}
    else:
        headers = {"X-API-Key": bob["key"]}
    await _attack_rest(client, headers, alice)
    client.cookies.clear()

    after = await _alice_snapshot(client, alice["key"])
    assert after == before
    # Alice's key still works (Bob couldn't revoke it).
    r = await client.get("/api/auth/me", headers={"X-API-Key": alice["key"]})
    assert r.json()["email"] == "alice@example.com"


async def test_api_key_and_session_never_mix(client, alice, bob, test_user):
    """Alice's session cookie plus Bob's key acts as Bob alone: nothing of Alice's leaks in."""
    await _login(client, test_user.email)
    r = await client.get("/api/auth/me", headers={"X-API-Key": bob["key"]})
    assert r.json()["email"] == "bob@example.com"
    r = await client.get(
        "/api/tasks?owner=all&include_done=true", headers={"X-API-Key": bob["key"]}
    )
    assert r.status_code == 200
    _clean(r)
    client.cookies.clear()


# ---------------------------------------------------------------------------
# MCP connector (bearer token = the user's API key or an OAuth token; both carry one user)
# ---------------------------------------------------------------------------


async def _tool(client, token: str, name: str, arguments: dict) -> dict:
    r = await client.post(
        "/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": name, "arguments": arguments},
        },
        headers={**MCP_HEADERS, "Authorization": f"Bearer {token}"},
    )
    assert r.status_code == 200, r.text
    _clean(r)
    return r.json()["result"]


async def test_mcp_tools_keep_users_apart(mcp_client, alice, bob):
    client = mcp_client
    before = await _alice_snapshot(client, alice["key"])
    key = bob["key"]
    seen_tools = set()

    async def denied(name, arguments):
        seen_tools.add(name)
        result = await _tool(client, key, name, arguments)
        assert result.get("isError") is True, (name, arguments, result)

    async def allowed(name, arguments):
        seen_tools.add(name)
        result = await _tool(client, key, name, arguments)
        assert not result.get("isError"), (name, arguments, result)
        return result["structuredContent"]

    for tid in alice["task_ids"]:
        await denied("get_task", {"task": tid})
        await denied("update_task", {"task": tid, "title": "pwned", "status": "done"})
        await denied("complete_task", {"task": tid, "note": "pwned"})
        await denied("reopen_task", {"task": tid})
        await denied("add_note", {"task": tid, "body": "pwned"})

    # #numbers are per user: Alice's numbers name Bob's own tasks or nothing at all.
    for n in alice["numbers"]:
        result = await _tool(client, key, "get_task", {"task": f"#{n}"})
        if not result.get("isError"):
            assert result["structuredContent"]["id"] not in alice["task_ids"]

    listed = await allowed("list_tasks", {"owner": "all", "include_done": True, "limit": 200})
    assert {t["id"] for t in listed["tasks"]}.isdisjoint(alice["task_ids"])
    found = await allowed("list_tasks", {"query": SECRET, "include_done": True})
    assert found["count"] == 0
    await allowed("create_task", {"title": "Bob's agent item", "list": "personal"})

    assert seen_tools == MCP_TOOLS
    assert await _alice_snapshot(client, alice["key"]) == before
