"""Synthetic owner analytics, isolated from existing workspace history."""
import asyncio
import os

import asyncpg
import pytest

from signalflex.overview_metrics import overview_metrics


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="Dedicated PostgreSQL required")
def test_metrics_keep_fanout_separate_and_compare_only_completed_outcomes():
    async def scenario():
        conn = await asyncpg.connect(os.environ["TEST_DATABASE_URL"])
        try:
            async with conn.transaction():
                await conn.execute("""
                    CREATE TEMP TABLE sources(id int PRIMARY KEY, title text);
                    CREATE TEMP TABLE metric_messages(id int PRIMARY KEY, source_id int,
                        posted_at timestamptz, captured_at timestamptz);
                    CREATE TEMP TABLE main_deliveries(message_id int, status text, delivered_at timestamptz);
                """)
                empty = await overview_metrics(conn)
                assert empty["rate"] is None and empty["prior_p95"] is None
                assert len(empty["hourly"]) == 24 and len(empty["daily"]) == 7
                assert not empty["sources"]
                assert all(row["messages"] == row["deliveries"] == 0 for row in empty["daily"])
                await conn.execute("""
                    INSERT INTO sources VALUES(1,'Desk'),(2,'Archive');
                    INSERT INTO metric_messages VALUES
                      (1,1,now()-interval '15 minutes 3 seconds',now()-interval '15 minutes'),
                      (2,1,now()-interval '25 hours 5 seconds',now()-interval '25 hours'),
                      (3,2,now()-interval '8 days',now()-interval '8 days');
                    INSERT INTO main_deliveries VALUES
                      (1,'delivered',now()-interval '15 minutes'),
                      (1,'delivered',now()-interval '15 minutes'),
                      (1,'failed',NULL),(1,'uncertain',NULL),(1,'incomplete',NULL),
                      (1,'skipped',NULL),(1,'pending',NULL),(1,'sending',NULL),
                      (2,'delivered',now()-interval '25 hours'),
                      (3,'delivered',now()-interval '8 days');
                """)
                result = await overview_metrics(conn)
                assert result["rate"] == 40 and result["prior_rate"] == 100
                assert result["prior_p95"] == 5
                assert result["sources"] == [{"title": "Desk", "messages": 1}]
                assert sum(r["messages"] for r in result["daily"]) == 2
                assert sum(r["deliveries"] for r in result["daily"]) == 3
                assert result["hourly"][-1]["messages"] == 1
                assert result["hourly"][-1]["deliveries"] == 2
                assert sum(r["messages"] for r in result["hourly"]) == 1
        finally:
            await conn.close()

    asyncio.run(scenario())
