import { historySummary } from "./delivery-summary.mjs";
import React, { useEffect, useRef, useState } from "react";
import { Feedback, Skeleton } from "./Feedback.jsx";
import { request, time, seconds, label } from "./api.js";
import { deliveryDisplayStatus, receiptIds } from "./ui-model.mjs";
import Icon from "./Icons.jsx";
import { Drawer, PageAction, PageMeta } from "./WorkspaceKit.jsx";
import RecordFilters, { Popup } from "./RecordFilters.jsx";
import "./ledger.css";

import QueueCleanup from "./QueueCleanup.jsx";

const statuses = [
  "pending",
  "sending",
  "delivered",
  "uncertain",
  "failed",
  "incomplete",
  "skipped",
];
const content = [
  "text",
  "photo",
  "document",
  "poll",
  "dice",
  "album",
  "unsupported",
];
const edits = [
  "pending",
  "sending",
  "synced",
  "failed",
  "uncertain",
  "superseded",
  "incomplete",
];
const destination = (r) =>
  r.destination_label ||
  (r.is_main === false
    ? "Previous group " + r.destination_peer_id
    : r.routing_id
      ? "Secondary group"
      : "Main group");
const kind = (r) =>
  r.media_kind ? label(r.media_kind) : r.has_media ? "Media" : "Text";
const receipts = (r) =>
  r.destination_message_ids?.length
    ? r.destination_message_ids
    : r.destination_message_id
      ? [r.destination_message_id]
      : [];
const messages = {
  retry:
    "Eligible delivery returned to the queue. Check for a receipt before assuming delivery.",
  skip: "Skipped without resending. Any existing receipts are preserved.",
  reconcile: "Delivery marked received using your confirmation.",
  "restore-route":
    "Delivery restored to the original queue. Forwarding remains paused.",
};
const actions = {
  retry: "Retry",
  skip: "Skip",
  reconcile: "Reconcile",
  "restore-route": "Restore route",
};
const instructions = {
  retry:
    "Confirm that this post was never delivered. The server rechecks receipts and the original group before queuing a new attempt.",
  skip: "Close this uncertain delivery without resending or marking it delivered. The original messages and receipts stay intact.",
  reconcile:
    "Verify every received copy in the destination, then enter its message IDs in order. No message will be sent.",
  "restore-route":
    "Keep forwarding paused. Restore this unsent post only to its original verified destination and topic.",
};

function Status({ row }) {
  return (
    <span className={"pill delivery-badge " + row.status}>
      {deliveryDisplayStatus(row)}
    </span>
  );
}

function RecordDetails({ token, owner, queue, row, close, complete }) {
  const id = row.delivery_id ?? row.id;
  const [data, setData] = useState(null);
  const [failure, setFailure] = useState("");
  const [busy, setBusy] = useState(false);
  const [action, choose] = useState("");
  const [ids, setIds] = useState(receipts(row).join(", "));
  const [reason, setReason] = useState("");
  const [error, setError] = useState("");
  const [reload, setReload] = useState(0);
  const actionPanel = useRef(null);

  useEffect(() => {
    if (!owner) return;
    const ctrl = new AbortController();
    setFailure("");
    request(token, "deliveries/" + id, "GET", undefined, ctrl.signal)
      .then((value) => {
        if (!ctrl.signal.aborted) {
          setData(value);
          if (
            row.intent &&
            value.status === row.status &&
            value.actions.includes(row.intent)
          )
            choose(row.intent);
        }
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) setFailure(e.message);
      });
    return () => ctrl.abort();
  }, [id, token, owner, reload]);
  useEffect(() => {
    if (action) actionPanel.current?.focus();
  }, [action]);

  async function submit(e) {
    e.preventDefault();
    if (busy || !data?.actions?.includes(action)) return;
    setError("");
    try {
      let body;
      if (action === "reconcile" || action === "skip") {
        if (reason.trim().length < 5)
          throw new Error("Give a reason of at least five characters.");
        body = { reason: reason.trim() };
        if (action === "reconcile") {
          const values = receiptIds(ids);
          if (values.length !== data.expected_message_count)
            throw new Error(
              "Enter exactly " + data.expected_message_count + " IDs.",
            );
          if (receipts(row).some((value, i) => values[i] !== value))
            throw new Error("Keep known receipts in their original order.");
          body.destination_message_ids = values;
        } else body.confirm = true;
      } else if (action === "restore-route") body = { confirm: true };
      setBusy(true);
      await request(token, "deliveries/" + id + "/" + action, "POST", body);
      complete(messages[action]);
    } catch (e) {
      setBusy(false);
      setError(e.message);
    }
  }

  const summary = historySummary(row);
  const grouped = !queue && summary.total > 1;
  const metrics = (target) => [
    ["Delivered", time(target.delivered_at)],
    ["Total latency", seconds(target.latency_seconds)],
    ["Queue", seconds(target.queue_seconds)],
    ["Sending", seconds(target.send_seconds)],
    ["Attempts", target.attempt_count],
    [
      "Sender",
      target.sender_type &&
        label(target.sender_type) +
          (target.sender_id ? " #" + target.sender_id : ""),
    ],
    ["Edits", target.edit_count],
    ["Sync", target.edit_status && label(target.edit_status)],
    ["Last synchronized", time(target.last_synced_at)],
    ...(target.status === "pending"
      ? [["Next attempt", time(target.next_attempt_at)]]
      : []),
  ];
  const values = [
    ["Posted · Dhaka", time(row.posted_at)],
    ["Captured", time(row.captured_at)],
    ["Capture delay", seconds(row.capture_seconds)],
    ["Collector", row.captured_by_account_label],
    ["Source edited", time(row.source_edited_at)],
    ...(!grouped ? metrics(row) : []),
  ];
  const stale = data && data.status !== row.status;
  return (
    <Drawer
      className="ledger-drawer"
      title={
        queue ? "Delivery #" + id : "Message #" + (row.message_id ?? row.id)
      }
      busy={busy}
      onClose={close}
    >
      <div className="delivery-detail">
        <div className="record-head">
          <h3>{row.title}</h3>
          {grouped ? (
            <strong>
              {summary.delivered} of {summary.total} delivered
            </strong>
          ) : (
            <Status row={row} />
          )}
        </div>
        {grouped ? (
          <p>
            {kind(row)}
            {summary.other ? " · " + summary.other : ""}
          </p>
        ) : (
          <p>
            {kind(row)} · Message #{row.message_id ?? row.id} →{" "}
            {destination(row)} · {row.destination_peer_id}
            {row.destination_thread_id
              ? " · Topic #" + row.destination_thread_id
              : ""}
          </p>
        )}
        <p>Received {time(row.captured_at)} (Dhaka)</p>
        {grouped && summary.first && (
          <dl>
            <div>
              <dt>
                {summary.first === summary.last
                  ? "Delivered"
                  : "First delivery"}
              </dt>
              <dd>
                {time(summary.first.delivered_at)} ·{" "}
                {seconds(summary.first.latency_seconds)}
              </dd>
            </div>
            {summary.first !== summary.last && (
              <div>
                <dt>Last delivery</dt>
                <dd>
                  {time(summary.last.delivered_at)} ·{" "}
                  {seconds(summary.last.latency_seconds)}
                </dd>
              </div>
            )}
          </dl>
        )}
        <h3>Recorded destinations</h3>
        <ul className="ledger-outcomes">
          {summary.outcomes.map((o) => (
            <li key={o.delivery_id}>
              <div>
                <strong>
                  {destination(o)}
                  {o.destination_thread_id
                    ? " #" + o.destination_thread_id
                    : ""}
                </strong>
                <Status row={o} />
              </div>
              <small>
                {o.destination_peer_id} · {o.attempt_count} attempts
                {receipts(o).length
                  ? " · Receipts " + receipts(o).join(", ")
                  : ""}
                {grouped && o.expected_message_count
                  ? " · " + o.expected_message_count + " expected"
                  : ""}
                {o.delivered_at ? " · " + time(o.delivered_at) : ""}
              </small>
              {grouped && (
                <details>
                  <summary>Delivery #{o.delivery_id} details</summary>
                  <dl>
                    {metrics(o).map(([name, value]) => (
                      <div key={name}>
                        <dt>{name}</dt>
                        <dd>{value ?? "—"}</dd>
                      </div>
                    ))}
                  </dl>
                </details>
              )}
              {o.last_error && <p>{o.last_error}</p>}
              {nextStep(o, owner) && <p>{nextStep(o, owner)}</p>}
            </li>
          ))}
        </ul>
        <h3>Original text</h3>
        {!owner ? (
          <p>Source content is available to the owner only.</p>
        ) : failure ? (
          <p role="alert" className="error">
            {failure}{" "}
            <button onClick={() => setReload((v) => v + 1)}>Try again</button>
          </p>
        ) : !data ? (
          <Skeleton>Loading original…</Skeleton>
        ) : (
          <pre>
            {data.original_text ?? "Original revision unavailable."}
            {data.original_text === "" && "No text or caption."}
          </pre>
        )}
        {!grouped && (
          <>
            <h3>Receipts</h3>
            <p>
              {receipts(row)
                .map((id) => "#" + id)
                .join(", ") || "No confirmed receipt"}
              {row.expected_message_count
                ? " · " + row.expected_message_count + " expected"
                : ""}
            </p>
          </>
        )}
        <dl>
          {values.map(([key, value]) => (
            <div key={key}>
              <dt>{key}</dt>
              <dd>{value ?? "—"}</dd>
            </div>
          ))}
        </dl>
        {stale && (
          <p className="notice">
            Status changed. Close this window and refresh the list.
          </p>
        )}
        {owner && queue && data && !stale && (
          <>
            {data.blocked && <p className="notice">{data.blocked}</p>}
            {action ? (
              <form onSubmit={submit}>
                <h3 tabIndex={-1} ref={actionPanel}>
                  {actions[action]} delivery?
                </h3>
                <p>{instructions[action]}</p>
                {action === "reconcile" && (
                  <label>
                    Destination message IDs · {data.expected_message_count}{" "}
                    expected
                    <input
                      required
                      value={ids}
                      onChange={(e) => setIds(e.target.value)}
                      disabled={busy}
                      autoComplete="off"
                      placeholder="Comma-separated IDs"
                    />
                  </label>
                )}
                {(action === "reconcile" || action === "skip") && (
                  <label>
                    {action === "skip"
                      ? "Reason for skipping"
                      : "Verification note"}
                    <textarea
                      required
                      minLength={5}
                      maxLength={500}
                      disabled={busy}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                )}
                {error && <Feedback error>{error}</Feedback>}
                <div className="modal-footer">
                  <button
                    type="button"
                    disabled={busy}
                    onClick={() => {
                      choose("");
                      setError("");
                      setReason("");
                    }}
                  >
                    Cancel
                  </button>
                  <button
                    className={action === "skip" ? "danger" : "primary"}
                    disabled={busy}
                  >
                    {busy
                      ? "Saving…"
                      : "Confirm " + actions[action].toLowerCase()}
                  </button>
                </div>
              </form>
            ) : (
              data.actions?.length > 0 && (
                <div className="modal-footer">
                  {data.actions.map((key) => (
                    <button
                      key={key}
                      className={key === "skip" ? "danger" : "primary"}
                      onClick={() => choose(key)}
                    >
                      {actions[key]}
                    </button>
                  ))}
                </div>
              )
            )}
          </>
        )}
      </div>
    </Drawer>
  );
}

export default function MessageRecords({
  token,
  page,
  principal,
  initialFilter,
}) {
  const queue = page === "Delivery";
  const owner = principal?.role === "owner";
  const [filters, setFilters] = useState(initialFilter || {});
  const [options, setOptions] = useState({ sources: [], accounts: [] });
  const [cursors, setCursors] = useState([]);
  const [rows, setRows] = useState(null);
  const [updated, setUpdated] = useState(null);
  const [previews, setPreviews] = useState(new Map());
  const [previewError, setPreviewError] = useState(false);
  // The metadata view stays usable even while the optional owner preview
  // request is pending, or while a standby server refuses that request.
  useEffect(() => {
    if (queue || !owner || !rows?.length) return;
    const ctrl = new AbortController();
    const ids = [...new Set(rows.map((item) => item.message_id ?? item.id))];
    request(
      token,
      "history/previews",
      "POST",
      { message_ids: ids },
      ctrl.signal,
    )
      .then((preview) => {
        if (ctrl.signal.aborted) return;
        setPreviews(new Map(preview.map((item) => [item.id, item.preview])));
        setPreviewError(false);
      })
      .catch(() => {
        if (ctrl.signal.aborted) return;
        setPreviews(new Map());
        setPreviewError(true);
      });
    return () => ctrl.abort();
  }, [rows, queue, owner, token]);
  const [error, setError] = useState("");
  const [optionError, setOptionError] = useState("");
  const [notice, setNotice] = useState("");
  const [selected, setSelected] = useState(null);
  const [cleaning, setCleaning] = useState(false);
  const [refresh, setRefresh] = useState(0);
  const table = useRef(null);
  const reload = () => setRefresh((v) => v + 1);

  useEffect(() => {
    const ctrl = new AbortController();
    Promise.all(
      ["sources", "accounts", "record-destinations"].map((p) =>
        request(token, p, "GET", undefined, ctrl.signal),
      ),
    )
      .then(([sources, accounts, groups]) => {
        if (!ctrl.signal.aborted) {
          setOptions({
            sources,
            accounts,
            groups: Array.isArray(groups) ? groups : [],
          });
          setOptionError("");
        }
      })
      .catch((e) => {
        if (!ctrl.signal.aborted) setOptionError(e.message);
      });
    return () => ctrl.abort();
  }, [token, refresh]);

  useEffect(() => {
    const ctrl = new AbortController();
    let loading = false;
    const params = new URLSearchParams();
    for (const [key, value] of Object.entries(filters)) {
      if (value)
        params.set(
          key,
          key.startsWith("posted_")
            ? value + (value.length === 16 ? ":00" : "") + "+06:00"
            : value,
        );
    }
    params.set("with_outcomes", "true");
    if (cursors.length) params.set("before", cursors.at(-1));
    async function load() {
      if (loading) return;
      loading = true;
      try {
        const result = await request(
          token,
          (queue ? "deliveries" : "history") +
            (params.size ? "?" + params : ""),
          "GET",
          undefined,
          ctrl.signal,
        );
        if (!ctrl.signal.aborted) {
          const targets = new Map();
          for (const item of result)
            if (item.outcomes?.length)
              targets.set(item.message_id, item.outcomes);
          const attached = result.map((item) => ({
            ...item,
            outcomes: targets.get(item.message_id) || [item],
          }));
          setUpdated(new Date());
          setRows(attached);
          setError("");
        }
      } catch (e) {
        if (!ctrl.signal.aborted) {
          setError(e.message);
          if (e.status === 401 || e.status === 403) {
            setRows(null);
            setSelected(null);
          }
        }
      } finally {
        loading = false;
      }
    }
    const debounce = setTimeout(load, filters.search ? 250 : 0);
    const timer = setInterval(load, 10000);
    return () => {
      clearTimeout(debounce);
      clearInterval(timer);
      ctrl.abort();
    };
  }, [queue, token, filters, cursors, refresh, owner]);

  function change(next) {
    setRows(null);
    setError("");
    setCursors([]);
    setFilters(next);
  }
  function move(next) {
    setRows(null);
    setError("");
    setCursors(next);
    table.current?.scrollIntoView({ block: "start" });
  }
  function finish(message) {
    setCleaning(false);
    setSelected(null);
    setNotice(message);
    reload();
  }
  const bind = (key) => ({
    value: filters[key] || "",
    onChange: (e) =>
      change({
        ...filters,
        ...(key === "group"
          ? { destination: "", thread: "" }
          : key === "destination"
            ? { group: "" }
            : {}),
        [key]: e.target.value,
      }),
  });
  const opts = (keys) =>
    keys.map((k) => (
      <option key={k} value={k}>
        {k === "document" ? "Document or media file" : label(k)}
      </option>
    ));
  const displayed = queue
    ? rows
    : rows && [...new Map(rows.map((r) => [r.message_id ?? r.id, r])).values()];
  const filtered = Object.values(filters).some(Boolean);
  async function copy(row) {
    try {
      await navigator.clipboard.writeText(
        [
          "Message " + (row.message_id ?? row.id),
          "Source post " + (row.telegram_message_id ?? "-"),
          ...(queue ? [row] : row.outcomes).map(
            (o) =>
              "Delivery " +
              o.delivery_id +
              " / Group " +
              o.destination_peer_id +
              " / Receipts " +
              (receipts(o).join(", ") || "none"),
          ),
        ].join("\n"),
      );
      setNotice("IDs copied.");
    } catch {
      setNotice("Clipboard unavailable. Open the message to view IDs.");
    }
  }
  return (
    <section className="ledger" ref={table}>
      <PageMeta>
        {updated ? "Updated " + time(updated) + " Dhaka · " : ""}Every 10 s
        {previewError ? " · Preview unavailable" : ""}
      </PageMeta>
      {queue && owner && (
        <PageAction>
          <Popup caption="&#8943;" label="Queue actions" small>
            {(close) => (
              <button
                onClick={() => {
                  close();
                  setCleaning(true);
                }}
              >
                Clean up queue
              </button>
            )}
          </Popup>
        </PageAction>
      )}
      <RecordFilters
        filters={filters}
        change={change}
        count={
          displayed
            ? displayed.length +
              (displayed.length === 1 ? " result" : " results")
            : ""
        }
        dates={
          <>
            <label>
              From (Dhaka)
              <input type="datetime-local" {...bind("posted_from")} />
            </label>
            <label>
              Before (Dhaka)
              <input type="datetime-local" {...bind("posted_before")} />
            </label>
          </>
        }
        advanced={
          <>
            <label>
              Group ID
              <input type="number" {...bind("destination")} />
            </label>
            <label>
              Topic ID
              <input type="number" min="1" {...bind("thread")} />
            </label>
            <label>
              Captured by
              <select {...bind("account")}>
                <option value="">All accounts</option>
                {options.accounts.map((a) => (
                  <option key={a.id} value={a.id}>
                    {a.label}
                  </option>
                ))}
              </select>
            </label>
            <label>
              Content
              <select {...bind("media_kind")}>
                <option value="">All types</option>
                {opts(content)}
              </select>
            </label>
            <label>
              Edit status
              <select {...bind("edit_status")}>
                <option value="">All edit statuses</option>
                {opts(edits)}
              </select>
            </label>
          </>
        }
      >
        <select aria-label="Status" {...bind("status")}>
          <option value="">Status</option>
          {opts(statuses)}
        </select>
        <select aria-label="Source" {...bind("source")}>
          <option value="">Source</option>
          {options.sources.map((s) => (
            <option key={s.id} value={s.id}>
              {s.title}
            </option>
          ))}
        </select>
        <select aria-label="Destination" {...bind("group")}>
          <option value="">All groups</option>
          <option value="main">Main</option>
          {options.groups?.map((g) => (
            <option key={g.id} value={g.id}>
              {g.label}
            </option>
          ))}
        </select>
      </RecordFilters>
      {(error || optionError) && (
        <Feedback error inlineOnly>{error || optionError}</Feedback>
      )}
      {notice && <Feedback>{notice}</Feedback>}
      {!rows ? (
        !error && <Skeleton>Loading records...</Skeleton>
      ) : !rows.length ? (
        <div className="ledger-empty">
          <Icon name={page} />
          {queue ? "No matching deliveries" : "No matching messages"}
          {filtered ? (
            <button onClick={() => change({})}>Clear filters</button>
          ) : (
            !cursors.length && <button onClick={reload}>Check again</button>
          )}
        </div>
      ) : (
        <div
          className="ledger-list"
          role="table"
          aria-label={queue ? "Deliveries" : "Messages"}
        >
          <div
            className={
              "ledger-line ledger-labels " + (queue ? "sends" : "posts")
            }
            role="row"
          >
            {(queue
              ? [
                  "Time (Dhaka)",
                  "Source",
                  "Destination",
                  "Type",
                  "Status",
                  "Latency",
                  "",
                ]
              : [
                  "Posted (Dhaka)",
                  "Source",
                  "Preview",
                  "Deliveries",
                  "Edits",
                  "",
                ]
            ).map((k) => (
              <span key={k} role="columnheader">
                {k}
              </span>
            ))}
          </div>
          {displayed.map((r) => {
            const done = r.outcomes.filter(
              (o) => o.status === "delivered",
            ).length;
            const retry =
              owner &&
              queue &&
              ["incomplete", "failed"].includes(r.status) &&
              !receipts(r).length &&
              !r.delivered_at &&
              !r.last_error?.includes("replay prohibited");
            return (
              <div
                key={r.delivery_id ?? r.id}
                className={"ledger-line " + (queue ? "sends" : "posts")}
                role="row"
                onClick={(e) => {
                  if (!e.target.closest("button,.ledger-popup")) setSelected(r);
                }}
              >
                <span role="cell">
                  <button
                    className="ledger-open"
                    title={time(r.posted_at) + " Dhaka"}
                    aria-label={"Open " + r.title + " " + time(r.posted_at)}
                    onClick={() => setSelected(r)}
                  >
                    {queue ? relative(r.posted_at) : time(r.posted_at)}
                  </button>
                </span>
                <span role="cell" title={r.title}>
                  {r.title}
                </span>
                {queue ? (
                  <>
                    <span role="cell" title={destination(r)}>
                      {destination(r)}
                    </span>
                    <span role="cell">
                      <TypeIcon row={r} />
                    </span>
                    <span role="cell">
                      <Status row={r} />
                    </span>
                    <span role="cell">{seconds(r.latency_seconds)}</span>
                  </>
                ) : (
                  <>
                    <span role="cell" className="ledger-preview">
                      <TypeIcon row={r} />
                      {(owner && previews.get(r.message_id ?? r.id)) || kind(r)}
                    </span>
                    <span role="cell">
                      <span
                        className={
                          "delivery-badge " +
                          (done === r.outcomes.length ? "delivered" : "pending")
                        }
                      >
                        {done}/{r.outcomes.length}
                        {done === r.outcomes.length ? " \u2713" : ""}
                      </span>
                    </span>
                    <span
                      role="cell"
                      data-unit={r.edit_count === 1 ? " edit" : " edits"}
                    >
                      {r.edit_count ?? 0}
                    </span>
                  </>
                )}
                <span role="cell">
                  <Popup
                    small
                    caption="&#8943;"
                    label={"Actions for " + r.title + " #" + r.id}
                  >
                    {(close) => (
                      <>
                        {retry && (
                          <button
                            onClick={() => {
                              close();
                              setSelected({ ...r, intent: "retry" });
                            }}
                          >
                            Retry
                          </button>
                        )}
                        <button
                          onClick={() => {
                            close();
                            setSelected(r);
                          }}
                        >
                          View message
                        </button>
                        <button
                          onClick={() => {
                            close();
                            copy(r);
                          }}
                        >
                          Copy IDs
                        </button>
                      </>
                    )}
                  </Popup>
                </span>
              </div>
            );
          })}
        </div>
      )}
      {(rows?.length >= 100 || cursors.length > 0) && (
        <div className="pagination">
          <button
            disabled={!cursors.length}
            onClick={() => move(cursors.slice(0, -1))}
          >
            Newer
          </button>
          <span>Page {cursors.length + 1}</span>
          <button
            disabled={!rows || rows.length < 100}
            onClick={() => move([...cursors, rows.at(-1).id])}
          >
            Older
          </button>
        </div>
      )}
      {selected && (
        <RecordDetails
          key={selected.delivery_id ?? selected.id}
          token={token}
          owner={owner}
          queue={queue}
          row={selected}
          close={() => setSelected(null)}
          complete={finish}
        />
      )}
      {cleaning && (
        <QueueCleanup
          token={token}
          onClose={() => setCleaning(false)}
          onCleared={finish}
        />
      )}
    </section>
  );
}

function relative(timestamp) {
  const seconds = (Date.now() - Date.parse(timestamp)) / 1000;
  if (!Number.isFinite(seconds) || seconds < 0) return time(timestamp);
  if (seconds < 60) return "Just now";
  if (seconds < 3600) return Math.floor(seconds / 60) + "m ago";
  if (seconds < 86400) return Math.floor(seconds / 3600) + "h ago";
  return Math.floor(seconds / 86400) + "d ago";
}
function TypeIcon({ row }) {
  const paths = {
    text: "M4 5h16M4 10h16M4 15h11M4 20h7",
    photo: "M3 3h18v18H3z M3 16l6-6 7 7 3-3 2 2M15 8h2",
    album: "M7 3h14v14H7z M3 7v14h14 M7 14l5-5 5 5",
  };
  return (
    <svg
      width="16"
      height="16"
      viewBox="0 0 24 24"
      fill="none"
      stroke="currentColor"
      strokeWidth="1.6"
      role="img"
      aria-label={kind(row)}
    >
      <title>{kind(row)}</title>
      <path d={paths[row.media_kind] || "M5 3h10l4 4v14H5zM14 3v6h5"} />
    </svg>
  );
}
function nextStep(o, owner) {
  if (o.status === "skipped")
    return "No resend. Check source filters and routing for future posts.";
  if (o.status === "uncertain")
    return "Inspect the destination before the owner reconciles or skips this send.";
  if (!["incomplete", "failed"].includes(o.status)) return "";
  if (o.delivered_at || receipts(o).length)
    return "A receipt exists. Verify the delivered copy before taking action.";
  if (o.last_error?.startsWith("Fresh start"))
    return "Retired by fresh start. Check new posts only.";
  if (o.last_error?.startsWith("Configuration changed"))
    return "Verify the original destination, then pause forwarding to restore the route.";
  return (
    (o.last_error ? "" : "No reason was recorded. ") +
    (owner
      ? "Check the destination and bot permissions before retrying from the queue."
      : "Ask the owner to review this delivery.")
  );
}
