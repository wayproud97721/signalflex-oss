import { AdminList, Badge, Properties } from "./AdminList.jsx";
import { PageAction, PageMeta, Drawer } from "./WorkspaceKit.jsx";
import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useEffect, useState } from "react";
import { request, time } from "./api.js";
import Icon from "./Icons.jsx";

// Archived accounts and sources: restore, or delete permanently after typed confirmation. Owner only.
export default function Archive({ token, onNavigate }) {
  const [data, D] = useState(null),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [purge, PG] = useState(null),
    [typed, T] = useState(""),
    [purgeError, PE] = useState("");
  const api = (path, method = "GET", body) =>
    request(token, path, method, body);
  async function load() {
    D(await api("archive"));
  }
  useEffect(() => {
    load().catch((e) => E(e.message));
  }, [token]);
  async function act(fn, message) {
    B(true);
    E("");
    N("");
    try {
      await fn();
      await load();
      N(message);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  const canPurge = !busy && typed.trim() !== "" && typed.trim() === purge?.name;
  async function purgeConfirmed(e) {
    e.preventDefault();
    if (!canPurge) return;
    B(true);
    PE("");
    E("");
    N("");
    try {
      await api("archive/" + purge.kind + "/" + purge.id + "/purge", "POST", {
        confirm: true,
      });
      const name = purge.name;
      PG(null);
      await load();
      N(name + " was deleted permanently.");
    } catch (e) {
      PE(e.message);
    } finally {
      B(false);
    }
  }
  const restore = (kind, item, name) =>
    act(
      () => api("archive/" + kind + "/" + item.id + "/restore", "POST"),
      kind === "accounts"
        ? name +
            " restored and paused. Log in again from Settings before enabling it."
        : name +
            " restored and paused. Choose its collector in Source channels before enabling it.",
    );
  const items = data
    ? [
        ...data.accounts.map((item) => ({
          ...item,
          kind: "accounts",
          name: item.label,
          count: item.captured_messages ?? 0,
          isAccount: true,
        })),
        ...data.sources.map((item) => ({
          ...item,
          kind: "sources",
          name: item.title?.trim() || String(item.peer_id ?? item.id),
          count: item.stored_messages ?? 0,
          isAccount: false,
        })),
      ].sort((a, b) => Date.parse(b.archived_at) - Date.parse(a.archived_at))
    : null;
  if (!data && error) {
    return (
      <section>
        <Feedback error>{error}</Feedback>
        <button onClick={() => {
          E("");
          load().catch((e) => E(e.message));
        }}>Retry</button>
      </section>
    );
  }
  function actions(r) {
    return (
      <>
        <button disabled={busy} onClick={() => restore(r.kind, r, r.name)}>
          Restore
        </button>
        <button
          disabled={busy}
          onClick={() => {
            PE("");
            T("");
            PG(r);
          }}
        >
          Delete permanently
        </button>
      </>
    );
  }
  return (
    <>
      {purge && (
        <Drawer
          title={
            "Delete " +
            (purge.isAccount ? "account" : "source") +
            " permanently?"
          }
          busy={busy}
          onClose={() => PG(null)}
        >
          <form onSubmit={purgeConfirmed}>
            <p>
              <strong style={{ overflowWrap: "anywhere" }}>{purge.name}</strong>{" "}
              will be removed for good. This cannot be undone.
            </p>
            {purge.isAccount ? (
              <p className="subtle">
                Its checkpoints and recovery records are deleted. The{" "}
                {purge.count} messages it captured stay in Message history
                without an account name. Its Telegram login was already signed
                out when it was archived.
              </p>
            ) : (
              <p className="danger-note">
                Its {purge.count} stored messages, their delivery records and
                edit history are deleted too. Messages already posted in your
                Telegram group are not touched.
              </p>
            )}
            <label>
              Type <strong>{purge.name}</strong> to confirm
              <input
                autoFocus
                required
                disabled={busy}
                value={typed}
                onChange={(e) => T(e.target.value)}
                autoComplete="off"
              />
            </label>
            {purgeError && <Feedback error>{purgeError}</Feedback>}
            <div className="modal-footer">
              <button type="button" disabled={busy} onClick={() => PG(null)}>
                Cancel
              </button>
              <button
                className="danger"
                disabled={!canPurge}
              >
                {busy ? "Deleting…" : "Delete permanently"}
              </button>
            </div>
          </form>
        </Drawer>
      )}

      <PageAction>
        <button onClick={() => onNavigate("Sources")}>Source channels</button>
      </PageAction>
      <PageMeta>Dhaka time. Restored items start paused.</PageMeta>
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      <section>
        <AdminList
          title="Archive"
          rows={items}
          columns={["Name", "Type", "Archived", "Messages"]}
          widths="1.5fr 1fr 1fr .8fr"
          keyOf={(r) => r.kind + r.id}
          search={(r) => [r.name, r.owner_email, r.peer_id].join(" ")}
          status={(r) => (r.isAccount ? "Account" : "Source")}
          filterLabel="Type"
          date={(r) => r.archived_at}
          empty="No archived items"
          emptyAction={
            <button onClick={() => onNavigate("Sources")}>View sources</button>
          }
          cells={(r) => [
            r.name,
            <Badge>{r.isAccount ? "Account" : "Source"}</Badge>,
            time(r.archived_at),
            r.count,
          ]}
          menu={actions}
          detail={(r, close) => (
            <>
              <Properties
                items={[
                  ["Name", r.name],
                  r.isAccount
                    ? ["Owner", r.owner_email]
                    : ["Peer ID", r.peer_id],
                  ["Archived", time(r.archived_at)],
                  [
                    r.isAccount ? "Captured messages" : "Stored messages",
                    r.count,
                  ],
                ]}
              />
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
    </>
  );
}
