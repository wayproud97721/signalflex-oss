import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useEffect, useState } from "react";
import { request, time } from "./api.js";
import More from "./More.jsx";
import CleanupSettings from "./CleanupSettings.jsx";
import { PageAction } from "./WorkspaceKit.jsx";
import ClearHistory from "./ClearHistory.jsx";

// Owner-only: storage, automatic cleanup status and manual clearing.
const mb = (b) =>
  b == null
    ? "—"
    : b < 1048576
      ? (b / 1024).toFixed(0) + " KB"
      : (b / 1048576).toFixed(1) + " MB";
const ALL = [
  "messages",
  "ai",
  "ai_inputs",
  "ai_costs",
  "ai_events",
  "alerts",
  "recovery",
  "temp_files",
];

export default function StorageCleanup({ token }) {
  return <Storage token={token} />;
}

function Storage({ token }) {
  const [data, S] = useState(null),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [clearing, C] = useState(null),
    [v, V] = useState(0);
  useEffect(() => {
    request(token, "history/summary")
      .then(S)
      .catch((e) => E(e.message));
  }, [token, v]);
  async function runNow() {
    if (
      !window.confirm(
        "Count expired server records and files? Nothing will be deleted.",
      )
    )
      return;
    B(true);
    E("");
    N("");
    try {
      const r = await request(token, "history/cleanup-now", "POST");
      const n = Object.values(r.counts || {}).reduce(
        (a, b) => a + (+b || 0),
        0,
      );
      N(n + " records or files eligible. Nothing removed.");
      V((x) => x + 1);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  const st = data?.storage,
    last = st?.last_cleanup,
    p = st?.policy;
  return (
    <section aria-busy={busy}>
      <div className="section-heading">
        <div>
          <h2>Storage & cleanup</h2>
          <p>Automatic cleanup follows your retention limits.</p>
        </div>
      </div>
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      {!st || !p ? (
        error ? (
          <button
            onClick={() => {
              E("");
              V((x) => x + 1);
            }}
          >
            Retry
          </button>
        ) : data ? (
          <p>Storage details unavailable.</p>
        ) : (
          <Skeleton>Loading…</Skeleton>
        )
      ) : (
        <>
          <p>
            Database size: <strong>{mb(st.database_bytes)}</strong> · Leftover
            temp files: <strong>{data.temp_files}</strong> ({mb(st.temp_bytes)})
          </p>
          <details>
            <summary>Largest tables</summary>
            <p className="subtle">
              {" "}
              {st.tables.map((t) => t.name + " " + mb(t.bytes)).join(" · ")}
            </p>
          </details>
          <p>
            Last automatic cleanup:{" "}
            {last ? (
              <>
                <strong>{time(new Date(last.at * 1000).toISOString())}</strong>{" "}
                · {last.ok ? "OK" : "Failed (" + last.error + ")"}
                {last.manual ? " · run by hand" : ""} · {last.dry_run ? "dry run · eligible" : "removed"}{" "}
                {Object.entries(last.counts || last.removed || {})
                  .map(([k, n]) => k.replaceAll("_", " ") + " " + n)
                  .join(", ") || "nothing"}
              </>
            ) : (
              "not run yet (first check is 30 seconds after start, then every " +
              p.interval_hours +
              " hours)"
            )}
          </p>
          <CleanupSettings key={v} token={token} policy={p} group={st.last_group_cleanup}
            onSaved={() => { N("Cleanup rules saved."); V((x) => x + 1); }} />
          <PageAction>
            <More label="Storage actions">
              <button disabled={busy} onClick={runNow}>
                Preview server cleanup
              </button>
              <button disabled={busy} onClick={() => C(["messages"])}>
                Clear bot data…
              </button>
              <button
                disabled={busy}
                onClick={() => C(["ai", "ai_inputs", "ai_costs", "ai_events"])}
              >
                Clear AI engine data…
              </button>
              <button disabled={busy} onClick={() => C(["temp_files"])}>
                Clear leftover files…
              </button>
              <button className="danger" disabled={busy} onClick={() => C(ALL)}>
                Clear everything…
              </button>
            </More>
          </PageAction>
        </>
      )}
      {clearing && (
        <ClearHistory
          token={token}
          initial={clearing}
          onClose={() => C(null)}
          onCleared={(m) => {
            C(null);
            N(m);
            V((x) => x + 1);
          }}
        />
      )}
    </section>
  );
}
