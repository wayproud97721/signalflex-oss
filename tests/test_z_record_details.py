"""Record filters and explicit owner-only previews on the isolated test database."""

import os
import uuid

import pytest

from signalflex.api import app
from signalflex.management import _captured_text
from test_z_api_privacy import workspace  # noqa: F401


def test_preview_only_extracts_captions():
    album = '{"kind":"album","members":[{"text":"one","id":3},{"text":"two"}]}'
    assert _captured_text("base", album) == "one\n\ntwo"
    assert _captured_text("base", "malformed") == "base"
    assert _captured_text(None, None) is None


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Dedicated migrated PostgreSQL required")
def test_filtered_lists_and_explicit_preview(workspace):
    client, owner, people, accounts = workspace
    member = people["member"][0]

    async def seed():
        pool = app.state.pool
        source_id = await pool.fetchval(
            "INSERT INTO sources(telegram_peer_id,title,enabled) VALUES($1,'Demo',false) RETURNING id",
            -int(uuid.uuid4().int % 100000000 + 1000000),
        )
        message_id = await pool.fetchval(
            """INSERT INTO messages(source_id,telegram_message_id,posted_at,captured_at,text,
               entities_json,captured_by_account_id,revision)
               VALUES($1,1,now(),now(),'Demo revision','[]',$2,2) RETURNING id""",
            source_id, accounts["owner"],
        )
        await pool.execute(
            """INSERT INTO message_revisions(message_id,revision,text,entities_json,content_hash)
               VALUES($1,1,'Demo original','[]','demo')""",
            message_id,
        )
        delivery_id = await pool.fetchval(
            """INSERT INTO deliveries(message_id,destination_peer_id,status,attempt_count,next_attempt_at)
               VALUES($1,-999,'uncertain',1,now()) RETURNING id""",
            message_id,
        )
        return source_id, message_id, delivery_id

    sid, mid, did = client.portal.call(seed)
    query = dict(source=sid, account=accounts["owner"], status="uncertain", destination=-999, media_kind="text")
    for endpoint, cursor in (("/api/history", mid), ("/api/deliveries", did)):
        response = client.get(endpoint, headers=owner, params=query)
        assert response.status_code == 200, response.text
        assert "Demo original" not in response.text and "Demo revision" not in response.text
        assert [r["id"] for r in response.json()] == [cursor]
        for change in (dict(destination=-998), dict(before=cursor), dict(media_kind="album"),
                       dict(posted_before="2020-01-01T00:00:00Z")):
            assert client.get(endpoint, headers=owner, params={**query, **change}).json() == []
        assert client.get(endpoint, headers=member, params=query).json() == []
        assert client.get(endpoint, headers=owner, params={"posted_from": "invalid"}).status_code == 422

    path = f"/api/deliveries/{did}"
    assert client.get(path).status_code == 401
    for role in ("member", "manager"):
        assert client.get(path, headers=people[role][0]).status_code == 403
    preview = client.get(path, headers=owner).json()
    assert preview["original_text"] == "Demo original"
    assert preview["actions"] == ["reconcile", "skip"]
    assert "media_reference" not in preview

    async def add_target():
        pool = app.state.pool
        peer = -int(uuid.uuid4().int % 100000000 + 1000000)
        group = await pool.fetchval(
            """INSERT INTO destination_routes(label,peer_id,verified_bot_id)
               VALUES('Sample group',$1,1) RETURNING id""", peer,
        )
        await pool.execute(
            """INSERT INTO deliveries(message_id,destination_peer_id,destination_thread_id,
               routing_id,status,last_error)
               VALUES($1,$2,27,$3,'skipped','Filtered by source')""", mid, peer, group,
        )
        return group

    group = client.portal.call(add_target)
    options = "/api/record-destinations"
    assert group in [g["id"] for g in client.get(options, headers=owner).json()]
    for role in ("manager", "member"):
        headers = people[role][0]
        assert group not in [g["id"] for g in client.get(options, headers=headers).json()]
        assert client.post("/api/history/previews", headers=headers, json={"message_ids": [mid]}).status_code == 403
    response = client.post("/api/history/previews", headers=owner, json={"message_ids": [mid]})
    assert response.json() == [{"id": mid, "preview": "Demo revision"}]
    for endpoint in ("/api/history", "/api/deliveries"):
        params = dict(group=group, search="SAMPLE", source=sid, thread=27, with_outcomes=True)
        result = client.get(endpoint, headers=owner, params=params)
        assert result.status_code == 200, result.text
        assert "Demo revision" not in result.text
        row, = result.json()
        assert row["destination_label"] == "Sample group"
        assert [target["status"] for target in row["outcomes"]] == ["uncertain", "skipped"]
        assert row["outcomes"][1]["last_error"] == "Filtered by source"
        assert {"latency_seconds","queue_seconds","send_seconds","expected_message_count"} <= row["outcomes"][0].keys()
        for mismatch in (dict(group="main"), dict(search="no match"), dict(thread=28)):
            assert client.get(endpoint, headers=owner, params={**params, **mismatch}).json() == []
        assert client.get(endpoint, headers=member, params=params).json() == []
