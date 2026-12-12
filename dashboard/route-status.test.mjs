import {
  allTypes,
  defaultTypes,
  mediaIndex,
  mediaTarget,
  policyLabel,
  staleTarget,
} from "./media-policy.mjs";
import test from "node:test";
import assert from "node:assert/strict";
import { sourceRows, secondarySources } from "./route-status.mjs";

function fixture() {
  const sources = [
    { id: 1, enabled: true, copying_restricted: false, ai_analysis: true },
    { id: 2, enabled: false, copying_restricted: true, ai_analysis: true },
    { id: 3, enabled: true, copying_restricted: true, ai_analysis: false },
    { id: 4, enabled: false, copying_restricted: false },
  ];
  return {
    sources,
    routes: [
      { id: 1, all_sources: true },
      { id: 2, source_ids: [1, 2, 5] },
    ],
    ai: { enabled: true, destination_ready: true, connection_ready: true },
    bot: { configured: true },
    settings: {
      runtime: "running",
      telegram_enabled: true,
      destination_configured: true,
    },
    collectors: [
      {
        id: 42,
        enabled: true,
        authorized: true,
        connection_status: "connected",
      },
    ],
    mappings: sources.map((s) => ({ source_id: s.id, account_id: 42 })),
  };
}
test("only opted-in restricted sources use AI and never map to extra groups", () => {
  const data = fixture();
  const [direct, ai, off, paused] = sourceRows(data);
  assert.equal(direct.analysis, false);
  assert.equal(direct.extra.length, 2);
  assert.equal(ai.analysis, true);
  assert.equal(ai.reason, "");
  assert.deepEqual(ai.extra, []);
  assert.equal(off.reason, "AI switched off");
  assert.equal(paused.reason, "Collection paused");
  assert.deepEqual(
    secondarySources(data.routes[0], data.sources).map((s) => s.id),
    [1, 4],
  );
  assert.equal(
    secondarySources(data.routes[1], data.sources)[2].title,
    "Source #5",
  );
});
test("AI disabled, missing status and quota pause are distinct from direct collection", () => {
  const d = fixture();
  for (const [state, reason] of [
    [{ enabled: false }, "AI engine off"],
    [undefined, "AI status unknown"],
    [
      { ...d.ai, state: { paused_until: "2099-01-01" } },
      "AI temporarily paused",
    ],
  ]) {
    const rows = sourceRows({ ...d, ai: state });
    assert.equal(rows[0].reason, "");
    assert.equal(rows[1].reason, reason);
  }
});
test("collector and setup failures do not imply readiness", () => {
  const d = fixture();
  assert.equal(
    sourceRows({ ...d, mappings: [] })[1].reason,
    "Assign an account",
  );
  assert.equal(
    sourceRows({ ...d, collectors: undefined })[1].reason,
    "Status unavailable",
  );
  d.collectors[0].connection_status = "waiting";
  assert.equal(sourceRows(d)[1].reason, "Waiting for connection");
  d.settings.destination_configured = false;
  assert.equal(sourceRows(d)[0].reason, "Set main group");
});

test("direct policies stay separate for main and extras and exclude AI or unmapped sources", () => {
  const d = fixture();
  const [direct, restricted] = d.sources;
  const [extra, secondary] = d.routes;
  extra.full_content = true;
  secondary.full_content = false;
  const index = mediaIndex([
    { source_id: direct.id, route_id: null, allowed: ["text"] },
    { source_id: direct.id, route_id: extra.id, allowed: ["photo", "poll"] },
  ]);
  const target = (s, r) => mediaTarget(s, r, d.settings, index);
  assert.deepEqual(target(direct).allowed, ["text"]);
  assert.deepEqual(target(direct, extra).allowed, ["photo", "poll"]);
  assert.equal(target(direct, secondary).allowed, null);
  assert.equal(target(restricted, extra), null);
  assert.equal(target(restricted), null);
  assert.equal(target(d.sources[4], extra), null);
  assert.equal(target(d.sources[2], secondary), null);
  assert.equal(
    target(d.sources[3], { ...extra, all_sources: false, source_ids: [] }),
    null,
  );
  d.settings.destination_configured = false;
  assert.equal(target(direct), null);
  assert.equal(target(direct, secondary).route.id, secondary.id);
});

test("defaults, all types and blocking are distinct and server refresh protects drafts", () => {
  assert.deepEqual(defaultTypes(null), ["text", "photo", "sticker"]);
  assert.deepEqual(defaultTypes({ full_content: false }), ["text"]);
  assert.deepEqual(defaultTypes({ full_content: true }), [
    "text",
    "photo",
    "sticker",
  ]);
  assert.equal(policyLabel(allTypes), "All types");
  assert.equal(policyLabel(null), "Default");
  assert.equal(policyLabel(["text"]), "Text only");
  assert.equal(policyLabel([]), "Blocked");
  const target = { peer: -1, topic: 7, allowed: ["text", "poll"] };
  assert.equal(
    staleTarget(target, { ...target, allowed: ["poll", "text"] }),
    false,
  );
  assert.equal(staleTarget(target, { ...target, allowed: null }), true);
  assert.equal(staleTarget(target, { ...target, topic: 8 }), true);
  assert.equal(staleTarget(target, null), true);
});

test("all filtered direct sources never show Ready unless one enabled route allows content", () => {
  const d = fixture();
  d.routes[0].enabled = true;
  d.media_policies = [{ source_id: 1, route_id: null, allowed: [] }];
  assert.equal(sourceRows(d)[0].reason, "");
  d.media_policies.push({ source_id: 1, route_id: 1, allowed: [] });
  d.routes[1].enabled = false;
  assert.equal(sourceRows(d)[0].reason, "All groups filtered");
  d.routes[1].enabled = true;
  assert.equal(sourceRows(d)[0].reason, "");
});

import { historySummary, discoveryAccount } from "./delivery-summary.mjs";

test("history summarizes all destinations even if a skip is the only matched row", () => {
  const first = {
    status: "delivered",
    delivered_at: "2026-01-01T10:00:02Z",
    latency_seconds: 2,
  };
  const last = {
    status: "delivered",
    delivered_at: "2026-01-01T10:00:04Z",
    latency_seconds: 4,
  };
  const skip = { status: "skipped", delivered_at: null };
  for (const outcomes of [
    [last, first, skip],
    [skip, first, last],
  ]) {
    const summary = historySummary({ ...skip, outcomes });
    assert.equal(summary.delivered, 2);
    assert.equal(summary.total, 3);
    assert.equal(summary.other, "1 skipped");
    assert.equal(summary.first, first);
    assert.equal(summary.last, last);
  }
  assert.equal(historySummary(skip).first, undefined);
  assert.equal(historySummary({ status: "delivered" }).delivered, 1);
});

test("editing a destination never substitutes another discovery account", () => {
  const accounts = [{ id: 4 }, { id: 7 }];
  const destination = { discovery_account_id: 7 };
  assert.equal(discoveryAccount(destination, accounts), "7");
  assert.equal(discoveryAccount(destination, accounts.slice(0, 1)), "");
  assert.equal(discoveryAccount({ discovery_account_id: null }, accounts), "");
  assert.equal(discoveryAccount({}, accounts), "");
});
