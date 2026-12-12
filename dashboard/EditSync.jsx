import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useEffect, useState } from "react";
import { request, time, label, seconds } from "./api.js";
import { AdminList, Badge, Properties } from "./AdminList.jsx";
import { Drawer, PageMeta } from "./WorkspaceKit.jsx";
import { receiptIds, canReconcile } from "./ui-model.mjs";
export default function EditSync({ token, principal }) {
  const owner = canReconcile(principal?.role);
  const [rows, S] = useState(null),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [selected, C] = useState(null),
    [ids, I] = useState(""),
    [reason, R] = useState(""),
    [bot, Q] = useState(null),
    [refresh, V] = useState(0);
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    async function load() {
      try {
        const [data, identity] = await Promise.all([
          request(token, "edits", "GET", undefined, controller.signal),
          owner
            ? request(
                token,
                "setup/delivery-bot",
                "GET",
                undefined,
                controller.signal,
              )
            : Promise.resolve(null),
        ]);
        if (active) {
          S(data);
          Q(identity);
          E("");
        }
      } catch (e) {
        if (active && e.name !== "AbortError") E(e.message);
      }
    }
    load();
    const timer = setInterval(load, 15000);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [token, refresh, owner]);
  async function mutate(item, kind) {
    B(true);
    E("");
    N("");
    try {
      let body;
      if (kind === "reconcile") {
        if (!bot?.id) throw new Error("A configured delivery bot is required.");
        const confirmed = receiptIds(ids);
        if (
          !item.expected_message_count ||
          !item.planned_sender_id ||
          !item.planned_destination_peer_id ||
          !item.operation
        )
          throw new Error(
            "This edit has no complete receipt plan. Do not guess its destination mapping.",
          );
        if (bot.id !== item.planned_sender_id)
          throw new Error("The configured bot differs from this edit plan.");
        if (confirmed.length !== item.expected_message_count)
          throw new Error(
            "Enter all " +
              item.expected_message_count +
              " destination message IDs in order.",
          );
        if (
          (item.destination_message_ids ?? []).some(
            (id, index) => confirmed[index] !== id,
          )
        )
          throw new Error(
            "Preserve the known receipt IDs in their original order.",
          );
        body = {
          destination_message_ids: confirmed,
          sender_id: item.planned_sender_id,
          reason: reason.trim(),
        };
      }
      await request(token, "edits/" + item.id + "/" + kind, "POST", body);
      C(null);
      N(
        kind === "retry"
          ? "Edit queued for a safe retry."
          : "Edit receipts reconciled.",
      );
      V((v) => v + 1);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  function actions(r) {
    return (
      <>
        {owner && ["failed", "incomplete"].includes(r.status) && (
          <button
            disabled={busy}
            onClick={() => {
              C({ ...r, action: "retry" });
              E("");
            }}
          >
            Retry eligible edit
          </button>
        )}
        {owner && r.status === "uncertain" && (
          <button
            disabled={busy}
            onClick={() => {
              C({ ...r, action: "reconcile" });
              I(r.destination_message_ids?.join(", ") || "");
              R("");
              E("");
            }}
          >
            Reconcile known receipts
          </button>
        )}
      </>
    );
  }
  return (
    <>
      <PageMeta>Dhaka time · Every 15 s</PageMeta>
      {error && !selected && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      <section>
        <AdminList
          title="Edits"
          rows={rows}
          loadError={error}
          search={(r) => [r.title, r.source_id, r.delivery_id, r.id].join(" ")}
          columns={[
            "Source",
            "Status",
            "Revision",
            "Edited",
            "Synced",
            "Latency",
          ]}
          widths="1.45fr 114px 72px 136px 136px 74px"
          status={(r) => r.status}
          options={[
            "pending",
            "sending",
            "synced",
            "failed",
            "uncertain",
            "superseded",
            "incomplete",
          ]}
          date={(r) => r.source_edited_at}
          secondary={(r) => r.title}
          empty="No matching edits"
          cells={(r) => [
            r.title || "Source " + r.source_id,
            <Badge
              tone={
                r.status === "synced"
                  ? "good"
                  : ["failed", "uncertain", "incomplete"].includes(r.status)
                    ? "warn"
                    : ""
              }
            >
              {label(r.status)}
            </Badge>,
            r.revision,
            time(r.source_edited_at),
            time(r.synced_at),
            seconds(r.latency_seconds),
          ]}
          menu={actions}
          detail={(r, close) => (
            <>
              <Properties
                items={[
                  ["Source", r.title ?? r.source_id],
                  ["Edit", r.id],
                  ["Delivery", r.delivery_id],
                  ["Revision", r.revision],
                  ["Status", r.status],
                  ["Source edited", time(r.source_edited_at)],
                  ["Synced", time(r.synced_at)],
                  ["Attempts", r.attempt_count],
                  ["Latency", seconds(r.latency_seconds)],
                  [
                    "Destination IDs",
                    r.destination_message_ids?.join(", ") || "Not confirmed",
                  ],
                ]}
              />
              {r.last_error && <p className="error">{r.last_error}</p>}
              {r.correction_reason && <p>{r.correction_reason}</p>}
              <div
                className="button-row"
                onClick={(e) => {
                  if (e.target.closest("button")) close();
                }}
              >
                {actions(r)}
              </div>
            </>
          )}
        />
      </section>
      {selected && (
        <Drawer
          title={
            selected.action === "retry"
              ? "Retry this edit?"
              : "Confirm bot edit receipts"
          }
          busy={busy}
          onClose={() => C(null)}
        >
          {selected.action === "retry" ? (
            <>
              <p>
                The server checks that this is the latest revision and its
                routing is unchanged before retrying.
              </p>
              <div className="modal-footer">
                <button disabled={busy} onClick={() => C(null)}>
                  Cancel
                </button>
                <button
                  disabled={busy}
                  className="primary"
                  onClick={() => mutate(selected, "retry")}
                >
                  Queue retry
                </button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                mutate(selected, "reconcile");
              }}
            >
              <p>
                Verify these messages in the private destination first. This
                records known bot receipts; it does not resend the edit.
              </p>
              <p>
                Configured bot:{" "}
                {bot?.username
                  ? "@" + bot.username
                  : bot?.name || "Not configured"}{" "}
                · {bot?.id ?? "—"}
              </p>
              <dl className="edit-metadata">
                <div>
                  <dt>Planned operation</dt>
                  <dd>{selected.operation ?? "Missing plan"}</dd>
                </div>
                <div>
                  <dt>Required receipt count</dt>
                  <dd>{selected.expected_message_count ?? "Unknown"}</dd>
                </div>
                <div>
                  <dt>Planned bot ID</dt>
                  <dd>{selected.planned_sender_id ?? "Unknown"}</dd>
                </div>
                <div>
                  <dt>Planned destination peer</dt>
                  <dd>{selected.planned_destination_peer_id ?? "Unknown"}</dd>
                </div>
              </dl>
              <p>
                Inspect this exact destination manually and enter the complete
                ordered message-ID list. Preserve every known receipt prefix;
                for an in-place edit, preserve the full existing message
                mapping. Configuration metadata alone is not fresh bot or
                destination verification.
              </p>
              {(!selected.expected_message_count ||
                !selected.planned_sender_id ||
                !selected.planned_destination_peer_id ||
                !selected.operation) && (
                <p className="error" role="alert">
                  Receipt plan is missing. Confirmation is blocked rather than
                  guessing.
                </p>
              )}
              {bot?.id &&
                selected.planned_sender_id &&
                bot.id !== selected.planned_sender_id && (
                  <p className="error" role="alert">
                    The configured bot differs from the planned sender.
                    Confirmation is blocked.
                  </p>
                )}
              <label>
                All destination message IDs · original order
                <input
                  required
                  disabled={busy}
                  value={ids}
                  onChange={(e) => I(e.target.value)}
                  placeholder="123, 124"
                />
              </label>
              <label>
                Verification reason
                <textarea
                  required
                  minLength="5"
                  maxLength="500"
                  disabled={busy}
                  value={reason}
                  onChange={(e) => R(e.target.value)}
                />
              </label>
              <div className="modal-footer">
                <button type="button" disabled={busy} onClick={() => C(null)}>
                  Cancel
                </button>
                <button
                  className="primary"
                  disabled={
                    busy ||
                    !bot?.id ||
                    !selected.expected_message_count ||
                    !selected.planned_sender_id ||
                    !selected.planned_destination_peer_id ||
                    !selected.operation ||
                    bot.id !== selected.planned_sender_id
                  }
                >
                  Confirm known receipts
                </button>
              </div>
            </form>
          )}
          {error && <Feedback error>{error}</Feedback>}
        </Drawer>
      )}
    </>
  );
}
