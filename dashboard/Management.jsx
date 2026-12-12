import PeerPicker, { usePeerBatch } from "./PeerPicker.jsx";
import { AdminList, Badge, Properties } from "./AdminList.jsx";
import { PageAction, PageMeta, Drawer } from "./WorkspaceKit.jsx";
import { accountLabelPattern } from "./ui-model.mjs";
import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useEffect, useState, useRef } from "react";
import { request, time, seconds, label } from "./api.js";
import Icon from "./Icons.jsx";

// Accounts and Source channels, shown as compact lists. Each source is collected by exactly one account.
export default function Management({ token, page, onNavigate, principal }) {
  const [accounts, A] = useState([]),
    [sources, S] = useState([]),
    [maps, M] = useState([]),
    [error, E] = useState(""),
    [busy, B] = useState(false),
    [loading, G] = useState(true),
    [name, L] = useState(""),
    [peer, P] = useState(""),
    [sourceAccount, SA] = useState(""),
    [notice, N] = useState(""),
    [removal, RM] = useState(null),
    [removeError, RE] = useState(""),
    [rename, RN] = useState(null),
    [renameValue, RV] = useState(""),
    [dragId, DG] = useState(null);
  const [adding, add] = useState(false);
  const [manual, setManual] = useState(false);
  const batch = usePeerBatch("sources", sourceAccount);
  function resetPicker() {
    batch.reset();
    setManual(false);
    SA("");
    P("");
    L("");
    E("");
  }
  function closePicker() {
    if (busy || !batch.discard()) return;
    resetPicker();
    add(false);
  }
  function existing(row) {
    return sources.find(
      (r) => String(r.peer_id ?? r.telegram_peer_id) === row.peer_id,
    );
  }
  function disabledReason(row) {
    const current = existing(row);
    if (!current) return "";
    const collector = collectorOf(current.id);
    return collector == null
      ? ""
      : String(collector) === sourceAccount
        ? "Already mapped"
        : "Has another collector";
  }
  async function loadChannels() {
    if (!sourceAccount || busy || !batch.discard()) return;
    B(true);
    E("");
    try {
      batch.load(await api("accounts/" + sourceAccount + "/dialogs"));
    } catch (error) {
      E(error.message);
    } finally {
      B(false);
    }
  }
  async function saveChannels() {
    if (!batch.ready || busy) return;
    B(true);
    E("");
    N("");
    try {
      const result = await batch.save(async (row) => {
        const source =
          existing(row) ??
          (await api("sources", "POST", {
            title: row.label,
            peer_id: row.peer_id,
            account_id: Number(row.account),
          }));
        // Confirm the single collector. Never replace another account's mapping.
        await api("accounts/" + row.account + "/sources/" + source.id, "PUT");
      });
      if (!result) return;
      if (!result.failed) {
        resetPicker();
        add(false);
        N(
          result.count +
            (result.count === 1 ? " source mapped." : " sources mapped.") +
            " New sources start paused. Restricted sources store metadata only.",
        );
      }
      await load();
    } catch (error) {
      E(error.message);
    } finally {
      B(false);
    }
  }
  const confirmation = useRef(null);
  const owner = principal?.role === "owner";
  useEffect(() => {
    if (removal && !confirmation.current?.open)
      confirmation.current?.showModal();
    else if (!removal && confirmation.current?.open)
      confirmation.current.close();
  }, [removal]);
  const api = (path, method = "GET", body) =>
    request(token, path, method, body);
  async function load() {
    const [a, s, m] = await Promise.all([
      api("accounts"),
      api("sources"),
      api("mappings"),
    ]);
    A(a);
    S(s);
    M(m);
    G(false);
  }
  useEffect(() => {
    let active = true;
    load().catch((e) => {
      if (active) E(e.message);
    });
    return () => {
      active = false;
    };
  }, [token]);
  async function act(fn, message = "Configuration updated.") {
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
  async function removeConfirmed() {
    if (busy || !removal) return;
    B(true);
    RE("");
    E("");
    N("");
    try {
      await api(removal.kind + "/" + removal.id, "DELETE");
      RM(null);
      N("Moved " + removal.name + " to Archive. History retained.");
      try {
        await load();
      } catch (e) {
        E("Archive succeeded, but refreshing the list failed: " + e.message);
      }
    } catch (e) {
      RE(e.message);
    } finally {
      B(false);
    }
  }
  const isAccount = page === "Accounts",
    items = isAccount ? accounts : sources,
    kind = isAccount ? "accounts" : "sources";
  const accountById = Object.fromEntries(accounts.map((a) => [a.id, a]));
  const collectorOf = (sourceId) =>
    maps.find((m) => m.source_id === sourceId)?.account_id;
  function changeCollector(item, value) {
    const current = collectorOf(item.id);
    if (value === "") {
      if (current != null)
        act(
          () => api("accounts/" + current + "/sources/" + item.id, "DELETE"),
          item.title + " no longer has a collector.",
        );
      return;
    }
    const next = Number(value);
    if (next === current) return;
    act(
      () =>
        api(
          "accounts/" + next + "/sources/" + item.id + "?replace=true",
          "PUT",
        ),
      item.title +
        " is now collected by " +
        (accountById[next]?.label ?? "the selected account") +
        " only.",
    );
  }
  const renameForm = rename && (
    <Drawer
      title={isAccount ? "Rename account" : "Rename source"}
      busy={busy}
      onClose={() => RN(null)}
    >
      <form
        onSubmit={async (e) => {
          e.preventDefault();
          B(true);
          E("");
          try {
            await api(
              kind + "/" + rename.id,
              "PATCH",
              isAccount
                ? { label: renameValue.trim() }
                : { title: renameValue.trim() },
            );
            RN(null);
            await load();
            N("Name updated.");
          } catch (e) {
            E(e.message);
          } finally {
            B(false);
          }
        }}
      >
        <label>
          {isAccount ? "Account label" : "Source title"}
          <input
            required
            disabled={busy}
            maxLength={isAccount ? 64 : 200}
            pattern={isAccount ? accountLabelPattern : undefined}
            value={renameValue}
            onChange={(e) => RV(e.target.value)}
          />
        </label>
        {isAccount && (
          <p className="subtle">
            Letters, numbers, underscores and hyphens only. No spaces.
          </p>
        )}
        {error && <Feedback error>{error}</Feedback>}
        <div className="modal-footer">
          <button type="button" disabled={busy} onClick={() => RN(null)}>
            Cancel
          </button>
          <button className="primary" disabled={busy}>
            Save name
          </button>
        </div>
      </form>
    </Drawer>
  );
  const archiveDialog = (
    <dialog
      ref={confirmation}
      className="confirm-dialog"
      aria-labelledby="archive-title"
      aria-describedby="archive-description"
      onCancel={(e) => {
        e.preventDefault();
        if (!busy) RM(null);
      }}
    >
      <h2 id="archive-title">
        Archive {removal?.isAccount ? "account" : "source"}?
      </h2>
      <p id="archive-description">
        <strong style={{ overflowWrap: "anywhere" }}>{removal?.name}</strong>{" "}
        will be disabled and moved to Archive.{" "}
        {removal?.isAccount
          ? "Its Telegram login is signed out here and its sources lose this collector. "
          : ""}
        Message history is retained, and you can restore it from Archive.
      </p>
      {removeError && (
        <p className="error" role="alert">
          {removeError}
        </p>
      )}
      <div className="button-row" style={{ flexWrap: "wrap" }}>
        <button autoFocus disabled={busy} onClick={() => RM(null)}>
          Cancel
        </button>
        <button className="primary" disabled={busy} onClick={removeConfirmed}>
          {busy ? "Archiving..." : "Move to Archive"}
        </button>
      </div>
    </dialog>
  );
  const askArchive = (item) => {
    RE("");
    RM({ id: item.id, name: item.label ?? item.title, kind, isAccount });
  };
  const askRename = (item) => {
    RN(item);
    RV(item.label ?? item.title);
    E("");
  };
  const authorized = accounts.filter((a) => a.authorized);
  function dropOn(target, from = dragId) {
    DG(null);
    if (from == null || from === target) return;
    const list = [...sources];
    const i = list.findIndex((s) => s.id === from),
      j = list.findIndex((s) => s.id === target);
    if (i < 0 || j < 0) return;
    const [moved] = list.splice(i, 1);
    list.splice(j, 0, moved);
    act(
      () => api("sources/order", "PUT", { ids: list.map((s) => s.id) }),
      "Source order saved. The top source has the highest priority.",
    );
  }
  function collector(item) {
    const current = collectorOf(item.id),
      currentAccount = accountById[current],
      options =
        authorized.some((a) => a.id === current) || current == null
          ? authorized
          : [...authorized, currentAccount].filter(Boolean);
    return (
      <label
        title={
          current == null
            ? "Choose an account to start collecting"
            : !currentAccount?.authorized
              ? "Account needs login"
              : undefined
        }
      >
        <span className="visually-hidden">Collect {item.title} using</span>
        <select
          disabled={busy || accounts.length === 0}
          value={current ?? ""}
          onChange={(e) => changeCollector(item, e.target.value)}
        >
          <option value="">
            {current == null ? "Choose account…" : "No collector"}
          </option>
          {options.map((a) => (
            <option key={a.id} value={a.id}>
              {a.label}
              {a.authorized ? "" : " (not authorized)"}
            </option>
          ))}
        </select>
      </label>
    );
  }
  const mapped = (r) => maps.filter((m) => m.account_id === r.id).length;
  const state = (r) =>
    r.copying_restricted ? "Restricted" : r.enabled ? "Enabled" : "Paused";
  const seen = (r) =>
    isAccount
      ? r.last_scan_age_seconds == null
        ? "Not scanned"
        : seconds(r.last_scan_age_seconds) + " ago"
      : time(r.last_sync);
  const status = (r) => (
    <Badge tone={r.copying_restricted ? "warn" : r.enabled ? "good" : ""}>
      {state(r)}
    </Badge>
  );
  function actions(r) {
    const mine = r.owner_user_id === principal?.id;
    return (
      <>
        {isAccount && mine && (
          <button onClick={() => onNavigate("Settings", "accounts")}>
            {r.authorized ? "Reconnect / manage session" : "Authorize"}
          </button>
        )}
        {!isAccount && r.copying_restricted ? (
          <button
            disabled={busy}
            title="Use after the owner disables Restrict saving content"
            onClick={() =>
              act(async () => {
                const result = await api(
                  "sources/" + r.id + "/recheck",
                  "POST",
                );
                if (result.copying_restricted)
                  throw Error("Telegram still restricts copying.");
              })
            }
          >
            Check restriction again
          </button>
        ) : (
          <button
            disabled={busy || (isAccount && !r.authorized && !r.enabled)}
            onClick={() =>
              act(() =>
                api(kind + "/" + r.id, "PATCH", { enabled: !r.enabled }),
              )
            }
          >
            {r.enabled ? "Pause" : "Enable"}
          </button>
        )}
        {!isAccount && owner && (
          <>
            <button
              disabled={busy || sources.indexOf(r) <= 0}
              onClick={() => dropOn(sources[sources.indexOf(r) - 1].id, r.id)}
            >
              Move up
            </button>
            <button
              disabled={busy || sources.indexOf(r) >= sources.length - 1}
              onClick={() => dropOn(sources[sources.indexOf(r) + 1].id, r.id)}
            >
              Move down
            </button>
          </>
        )}
        <button disabled={busy} onClick={() => askRename(r)}>
          Rename
        </button>
        {(!isAccount || owner || mine) && (
          <button disabled={busy} onClick={() => askArchive(r)}>
            Archive {isAccount ? "account" : "source"}
          </button>
        )}
      </>
    );
  }
  const actionName = isAccount ? "Add Telegram account" : "Add source";
  if (loading && error) {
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
  const start = () => {
    E("");
    add(true);
  };
  return (
    <>
      {renameForm}
      {archiveDialog}
      <PageAction>
        {owner && (
          <button disabled={busy} onClick={() => onNavigate("Archive")}>
            Archive
          </button>
        )}
        <button className="primary" disabled={busy || loading} onClick={start}>
          {actionName}
        </button>
      </PageAction>
      {!isAccount && (
        <PageMeta>
          Dhaka time
          {sources.some((r) => collectorOf(r.id) == null)
            ? " | " +
              sources.filter((r) => collectorOf(r.id) == null).length +
              " without a collector"
            : ""}
        </PageMeta>
      )}
      <section>
        {error && !rename && !adding && <Feedback error>{error}</Feedback>}
        {notice && <Feedback>{notice}</Feedback>}
        <AdminList
          title={isAccount ? "Accounts" : "Sources"}
          rows={loading ? null : items}
          columns={
            isAccount
              ? ["Account", "Status", "Connection", "Sources", "Last seen"]
              : [
                  "Source",
                  "Status",
                  "Collector",
                  "Received / sent",
                  "Last sync",
                ]
          }
          widths="1.55fr 108px 1.3fr 110px 142px"
          search={(r) =>
            [
              r.label,
              r.title,
              r.peer_id,
              accountById[collectorOf(r.id)]?.label,
            ].join(" ")
          }
          status={state}
          empty={isAccount ? "No matching accounts" : "No matching sources"}
          emptyAction={<button onClick={start}>{actionName}</button>}
          rowProps={(r) =>
            isAccount
              ? {}
              : {
                  draggable: owner && !busy,
                  style: dragId === r.id ? { opacity: 0.5 } : undefined,
                  onDragStart: (e) => {
                    DG(r.id);
                    e.dataTransfer.effectAllowed = "move";
                    e.dataTransfer.setData("text/plain", String(r.id));
                  },
                  onDragEnd: () => DG(null),
                  onDragOver: (e) => {
                    if (dragId != null) e.preventDefault();
                  },
                  onDrop: (e) => {
                    e.preventDefault();
                    dropOn(r.id);
                  },
                }
          }
          cells={(r) =>
            isAccount
              ? [
                  r.label,
                  status(r),
                  label(
                    r.connection_status ??
                      (r.authorized ? "waiting" : "authorization_required"),
                  ),
                  mapped(r),
                  seen(r),
                ]
              : [
                  <span title={r.title}>
                    {owner && (
                      <span
                        className="drag-grip"
                        title="Drag to change priority"
                        aria-hidden="true"
                      >
                        &#10239;
                      </span>
                    )}
                    {r.title}
                  </span>,
                  status(r),
                  collector(r),
                  (r.received_messages ?? 0) +
                    " / " +
                    (r.delivered_messages ?? 0),
                  seen(r),
                ]
          }
          menu={actions}
          detail={(r, close) => (
            <>
              <Properties
                items={
                  isAccount
                    ? [
                        ["Account", r.label],
                        ["Connection", label(r.connection_status)],
                        ["Status", status(r)],
                        ["Last scan", seen(r)],
                        ["Sources", mapped(r)],
                      ]
                    : [
                        ["Source", r.title],
                        ["Peer ID", r.peer_id ?? r.telegram_peer_id],
                        [
                          "Status",
                          r.copying_restricted
                            ? "Restricted, metadata only"
                            : status(r),
                        ],
                        ["Collector", collector(r)],
                        ["Received", r.received_messages ?? 0],
                        ["Delivered", r.delivered_messages ?? 0],
                        ["Last sync", seen(r)],
                      ]
                }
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
      {adding && (
        <Drawer title={actionName} busy={busy} onClose={closePicker}>
          {error && <Feedback error>{error}</Feedback>}

          {!isAccount && (
            <div className="admin-form">
              <div className="peer-tools">
                <button
                  type="button"
                  disabled={busy}
                  aria-pressed={!manual}
                  onClick={() => {
                    E("");
                    setManual(false);
                  }}
                >
                  Choose channels
                </button>
                <button
                  type="button"
                  disabled={busy}
                  aria-pressed={manual}
                  onClick={() => {
                    if (batch.discard()) {
                      batch.reset();
                      E("");
                      setManual(true);
                    }
                  }}
                >
                  Add manually
                </button>
              </div>
              {!manual && (
                <>
                  <label>
                    Discovery account
                    <select
                      disabled={busy}
                      value={sourceAccount}
                      onChange={(e) => {
                        if (batch.discard()) {
                          batch.reset();
                          SA(e.target.value);
                          E("");
                        }
                      }}
                    >
                      <option value="">Select authorized account</option>
                      {authorized.map((a) => (
                        <option key={a.id} value={a.id}>
                          {a.label}
                        </option>
                      ))}
                    </select>
                  </label>
                  <button
                    type="button"
                    disabled={!sourceAccount || busy}
                    onClick={loadChannels}
                  >
                    Load channels
                  </button>
                  <PeerPicker
                    key={batch.revision}
                    batch={batch}
                    token={token}
                    disabledReason={disabledReason}
                    disabled={busy}
                    setBusy={B}
                  />
                  {batch.dirty && (
                    <small>Unsaved changes. New sources start paused.</small>
                  )}
                  <button
                    type="button"
                    className="primary"
                    disabled={busy || !batch.ready}
                    onClick={saveChannels}
                  >
                    {batch.failed ? "Retry failed" : "Save sources"} (
                    {batch.selected.size})
                  </button>
                </>
              )}
            </div>
          )}
          <button
            className="admin-link"
            disabled={busy}
            onClick={() => {
              if (batch.discard())
                onNavigate("Settings", isAccount ? "accounts" : "sources");
            }}
          >
            {isAccount
              ? "Connect an existing account"
              : authorized.length
                ? "Open channel setup"
                : "Connect an account"}
          </button>
          {(manual || isAccount) && (
            <>
              <h3>{isAccount ? "Create a new label" : "Add manually"}</h3>
              <form
                className="admin-form"
                onSubmit={(e) => {
                  e.preventDefault();
                  act(async () => {
                    await api(
                      kind,
                      "POST",
                      isAccount
                        ? { label: name.trim() }
                        : {
                            title: name.trim(),
                            peer_id: peer,
                            account_id: Number(sourceAccount),
                          },
                    );
                    L("");
                    P("");
                    resetPicker();
                    add(false);
                  });
                }}
              >
                <div className="admin-form">
                  <label>
                    {isAccount ? "Account label" : "Channel title"}
                    <input
                      required
                      maxLength={isAccount ? 64 : 200}
                      pattern={isAccount ? accountLabelPattern : ".*\\S.*"}
                      title={
                        isAccount
                          ? "1–64 letters, numbers, underscores or hyphens; no spaces"
                          : "Enter a channel title with at least one non-space character"
                      }
                      value={name}
                      onChange={(e) => L(e.target.value)}
                      placeholder={
                        isAccount
                          ? "e.g. setup-verification"
                          : "e.g. Market updates"
                      }
                    />
                    {isAccount && (
                      <small>
                        1–64 letters, numbers, underscores or hyphens. No
                        spaces.
                      </small>
                    )}
                  </label>
                  {!isAccount && (
                    <>
                      <label>
                        Collect using account
                        <select
                          required
                          value={sourceAccount}
                          onChange={(e) => SA(e.target.value)}
                        >
                          <option value="">Select authorized account</option>
                          {authorized.map((a) => (
                            <option key={a.id} value={a.id}>
                              {a.label}
                            </option>
                          ))}
                        </select>
                      </label>
                      <label>
                        Telegram peer ID
                        <input
                          required
                          pattern="-[1-9][0-9]{0,17}"
                          value={peer}
                          onChange={(e) => P(e.target.value)}
                          placeholder="-100…"
                        />
                      </label>
                    </>
                  )}
                </div>
                <button className="primary" disabled={busy}>
                  Add {isAccount ? "account" : "source"}
                </button>
              </form>
            </>
          )}
        </Drawer>
      )}
    </>
  );
}
