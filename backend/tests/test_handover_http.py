"""HTTP surface for the handover workflow: roles, idempotent keys, readback."""
import os

from fastapi.testclient import TestClient

from src.database import pool


PASSWORD = os.environ.get("DEMO_PASSWORD", "Local-paddle-2026!")


def _client():
    from src.app import app
    return TestClient(app)


def _token(client, username):
    response = client.post("/api/auth/login", json={"username": username, "password": PASSWORD})
    assert response.status_code == 200, response.text
    return response.json()["access_token"]


def _header(token, key=None):
    headers = {"Authorization": f"Bearer {token}", "Content-Type": "application/json"}
    if key:
        headers["Idempotency-Key"] = key
    return headers


def test_handover_http_flow(seeded):
    # The lifespan opens the pool; TestClient without context still uses the module pool.
    if pool.closed:
        pool.open(wait=True)
    client = _client()
    analyst = _token(client, "analyst")
    reviewer = _token(client, "reviewer")

    with pool.connection() as conn:
        dataset_id = str(conn.execute(
            "SELECT id FROM datasets WHERE name='paddle-trim-H5.csv'").fetchone()["id"])

    created = client.post("/api/runs", json={"dataset_id": dataset_id}, headers=_header(analyst, "http-base"))
    assert created.status_code == 202, created.text
    run_id = created.json()["id"]
    from src.services.compute import process_one
    while process_one():
        pass

    review = client.put(f"/api/runs/{run_id}/review", headers=_header(reviewer),
                        json={"verdict": "approve", "note": "approved for handover"})
    assert review.status_code == 200, review.text

    batch = client.get(f"/api/runs/{run_id}/batch", headers=_header(reviewer))
    assert batch.status_code == 200, batch.text
    body = batch.json()
    assert body["state"] == "open" and body["counts"]["issued"] == 180

    orders = client.get(f"/api/runs/{run_id}/orders?state=issued&limit=1", headers=_header(reviewer)).json()
    order = orders["items"][0]
    paddle = order["paddle_id"]

    # A reader cannot sign; an analyst can.
    reader = _token(client, "reader")
    denied = client.post(f"/api/runs/{run_id}/orders/{order['id']}/sign",
                         headers=_header(reader, "reader-sign"), json={})
    assert denied.status_code == 403, denied.text

    signed = client.post(f"/api/runs/{run_id}/orders/{order['id']}/sign",
                         headers=_header(analyst, "analyst-sign"), json={})
    assert signed.status_code == 200, signed.text
    assert signed.json()["replayed"] is False
    replayed = client.post(f"/api/runs/{run_id}/orders/{order['id']}/sign",
                           headers=_header(analyst, "analyst-sign"), json={})
    assert replayed.json()["replayed"] is True
    assert replayed.json()["receipt"]["id"] == signed.json()["receipt"]["id"]

    correction = client.post(f"/api/runs/{run_id}/corrections", headers=_header(reviewer, "http-corr"),
                             json={"paddle_id": paddle, "reason": "baseline paddle deformed"})
    assert correction.status_code == 202, correction.text
    assert correction.json()["correction"]["generation"] == 1

    paused = client.get(f"/api/runs/{run_id}/batch", headers=_header(reviewer)).json()
    assert paused["state"] == "suspended"

    readback = client.get(f"/api/runs/{run_id}/paddles/{paddle}", headers=_header(reader))
    assert readback.status_code == 200, readback.text
    view = readback.json()
    assert view["paddle_id"] == paddle
    assert any(receipt["paddle_id"] == paddle for receipt in view["receipts"])
    assert {entry["generation"] for entry in view["judgments"]} >= {0, 1}
