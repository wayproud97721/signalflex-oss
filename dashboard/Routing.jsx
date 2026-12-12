import { Choice, Sources } from "./DestinationSources.jsx";
import { discoveryAccount } from "./delivery-summary.mjs";
import PeerPicker, { usePeerBatch } from "./PeerPicker.jsx";
import { targetFields } from "./peer-model.mjs";
import More from "./More.jsx";
import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useState, useEffect, useMemo } from "react";
import MediaFilter, { FilterButton } from "./MediaFilter.jsx";
import { mediaIndex, mediaTarget } from "./media-policy.mjs";
import { request, time } from "./api.js";
import RouteMonitor, { useRoutes } from "./RouteMonitor.jsx";
import { Drawer, PageAction, PageMeta } from "./WorkspaceKit.jsx";
import Icon from "./Icons.jsx";
import "./destinations.css";

function Strip({ data, name, onNavigate }) {
  const { bot, ai, routes } = data;
  const aiState = !ai
    ? "Unknown"
    : !ai.enabled
      ? "Off"
      : Date.parse(ai.state?.paused_until) > Date.now()
        ? "Paused"
        : !ai.connection_ready
          ? "Needs connection"
          : !ai.destination_ready
            ? "Needs verification"
            : "Enabled";
  return (
    <div className="dest-strip">
      <strong>{name}</strong>
      <span className={"dest-tag " + (bot.configured ? "ok" : "warn")}>
        Bot ·{" "}
        {bot.configured
          ? bot.username
            ? "@" + bot.username
            : bot.name || "Configured"
          : "Not configured"}
      </span>
      <span
        tabIndex={0}
        title={
          "Only the main group receives AI output. Extra groups receive direct copies. " +
          (!ai
            ? "Verification unknown"
            : ai.destination_ready
              ? "Main group verified"
              : "Needs verification")
        }
        className={
          "dest-tag " +
          (aiState === "Enabled" ? "ok" : aiState === "Off" ? "" : "warn")
        }
      >
        AI · {aiState} ⓘ
      </span>
      <small>
        Extra groups {routes.filter((r) => r.enabled).length}/{routes.length}
      </small>
      <button className="dest-link" onClick={() => onNavigate("Settings")}>
        Manage setup <Icon name="Arrow" />
      </button>
    </div>
  );
}

const blank = {
  account_id: "",
  peer_id: "",
  thread_id: "",
  label: "",
  enabled: false,
  all_sources: false,
  full_content: true,
  source_ids: [],
};
function same(a, b) {
  return (
    [
      "account_id",
      "peer_id",
      "thread_id",
      "label",
      "enabled",
      "full_content",
      "all_sources",
    ].every((k) => a[k] === b[k]) &&
    (a.all_sources ||
      (a.source_ids.length === b.source_ids.length &&
        a.source_ids.every((id) => b.source_ids.includes(id))))
  );
}

export default function Routing({ token, onNavigate, revision }) {
  const [draft, D] = useState(blank),
    [start, setStart] = useState(blank),
    [mode, setMode] = useState(""),
    [tab, setTab] = useState("Groups");
  const [groups, G] = useState([]),
    [topics, T] = useState([]),
    [busy, B] = useState(false),
    [error, E] = useState(""),
    [notice, N] = useState("");
  const {
    data,
    refresh,
    applyFilter,
    error: readError,
    loading,
  } = useRoutes(token, revision);
  const batch = usePeerBatch("groups", draft.account_id);
  const inline = mode === "inline",
    drawer = mode === "drawer",
    dirty = !!mode && (!same(draft, start) || batch.dirty);
  useEffect(() => {
    if (!dirty) return;
    const warn = (e) => {
      e.preventDefault();
      e.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const [editing, setEditing] = useState(null);
  const policies = useMemo(() => mediaIndex(data?.media_policies), [data]);
  const target = (source, route) =>
    mediaTarget(source, route, data?.settings, policies);
  function filterFor(source, route) {
    return (
      <FilterButton
        disabled={busy}
        target={target(source, route)}
        onEdit={(target) => {
          E("");
          N("");
          setEditing(target);
        }}
      />
    );
  }
  function currentTarget() {
    const source = data.sources.find((s) => s.id === editing.source.id);
    const route = data.routes.find((r) => r.id === editing.route?.id);
    if (editing.route && !route) return null;
    return target(source, route);
  }
  async function saveFilter(body) {
    const saved = await request(token, "routing/media-policy", "PUT", body);
    applyFilter(saved);
    setEditing(null);
    N(
      `Filter ${body.allowed == null ? "reset" : "saved"} for ${editing.source.title} → ${editing.destination}.`,
    );
    await refresh();
  }
  function reset() {
    batch.reset();
    D(blank);
    setStart(blank);
    G([]);
    T([]);
    setMode("");
    E("");
    N("");
  }
  function close() {
    if (busy || (dirty && !window.confirm("Discard unsaved changes?")))
      return false;
    reset();
    return true;
  }
  function navigate(...args) {
    if (close()) onNavigate(...args);
  }
  function open(r, next = "drawer", enable = false) {
    if (!close()) return;
    const initial = r
      ? {
          ...blank,
          ...r,
          all_sources: !!r.all_sources,
          full_content: !!r.full_content,
          peer_id: String(r.peer_id),
          thread_id: r.thread_id ? String(r.thread_id) : "",
          account_id:
            discoveryAccount(r, data.accounts) ||
            (next === "inline" ? String(data.accounts[0]?.id ?? "") : ""),
        }
      : blank;
    setStart(initial);
    D(enable ? { ...initial, enabled: true } : initial);
    if (r) {
      G([
        { peer_id: initial.peer_id, title: r.label, is_forum: !!r.thread_id },
      ]);
      T(
        r.thread_id ? [{ id: r.thread_id, title: "Topic " + r.thread_id }] : [],
      );
    }
    setMode(next);
  }
  function change(patch) {
    D((d) => ({ ...d, ...patch }));
    E("");
  }
  async function act(fn) {
    B(true);
    E("");
    N("");
    try {
      await fn();
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  function loadGroups() {
    if (!batch.discard()) return;
    act(async () => {
      const rows = await request(
        token,
        "accounts/" + draft.account_id + "/dialogs",
      );
      batch.load(rows, [
        ...data.routes.map((r) => r.peer_id),
        data.settings?.destination,
        ...data.sources.map((s) => s.peer_id ?? s.telegram_peer_id),
      ]);
    });
  }
  function save(e) {
    e.preventDefault();
    if (!canSave) return;
    const removed = data.media_policies?.some(
      (p) =>
        p.route_id === draft.id &&
        !draft.all_sources &&
        !draft.source_ids.includes(p.source_id),
    );
    if (
      removed &&
      !window.confirm(
        "Removing mapped sources deletes their custom media filters for this group. Continue?",
      )
    )
      return;
    act(async () => {
      const mapping = {
        enabled: draft.enabled,
        full_content: draft.full_content,
        all_sources: draft.all_sources,
        source_ids: draft.all_sources ? [] : draft.source_ids,
      };
      if (!draft.id) {
        const result = await batch.save((item) =>
          request(token, "routing/destinations", "PUT", {
            ...mapping,
            ...targetFields(item),
            create_only: true,
          }),
        );
        if (!result) return;
        if (!result.failed) {
          reset();
          N(
            result.count +
              (result.count === 1
                ? " destination verified and saved."
                : " destinations verified and saved.") +
              " No history was sent.",
          );
        }
      } else {
        await request(token, "routing/destinations", "PUT", {
          ...mapping,
          account_id: Number(draft.account_id),
          peer_id: Number(draft.peer_id),
          thread_id: draft.thread_id ? Number(draft.thread_id) : null,
          label: draft.label.trim(),
          expected_updated_at: draft.updated_at,
          create_only: false,
          preserve_discovery_account: inline,
        });
        reset();
        N("Destination verified and saved. No history was sent.");
      }
      await refresh();
    });
  }
  function stop(r) {
    if (!close()) return;
    if (
      !window.confirm(
        r.enabled
          ? "Disable " +
              r.label +
              " and stop its unsent copies? Main delivery stays unchanged."
          : "Delete " +
              r.label +
              " and its filters? History stays. This cannot be undone.",
      )
    )
      return;
    act(async () => {
      await request(
        token,
        "routing/destinations/" + r.id + (r.enabled ? "/disable" : ""),
        r.enabled ? "POST" : "DELETE",
      );
      N(r.enabled ? "Destination disabled." : "Destination deleted.");
      await refresh();
    });
  }
  if (!data)
    return readError ? (
      <Feedback error>
        {readError} <button onClick={() => refresh()}>Retry</button>
      </Feedback>
    ) : (
      <Skeleton>Loading destinations…</Skeleton>
    );
  const { settings, bot, sources, accounts, routes } = data;
  const mainReady = settings?.destination_configured;
  const mainInfo =
    mainReady &&
    String(data.main?.peer) === String(settings.destination) &&
    (data.main?.topic ?? null) === (settings.destination_thread_id ?? null)
      ? data.main
      : null;
  const main = {
    label: mainInfo?.title || "Main group",
    peer_id: settings?.destination,
    thread_id: settings?.destination_thread_id,
    last_delivery: mainInfo?.last_delivery,
    full_content: true,
    all_sources: true,
  };
  const mainState = !settings
    ? "Unavailable"
    : !mainReady
      ? "Not configured"
      : !bot.configured || data.ai?.destination_ready === false
        ? "Needs verification"
        : !settings.telegram_enabled
          ? "Paused"
          : "Enabled";
  const current = routes.find((r) => r.id === draft.id);
  const stale =
    draft.id && (!current || current.updated_at !== draft.updated_at);
  const invalid =
    !draft.all_sources &&
    ((draft.enabled && !draft.source_ids.length) ||
      draft.source_ids.some(
        (id) => !sources.some((s) => s.id === id && !s.copying_restricted),
      ));
  const selected = groups.find((g) => String(g.peer_id) === draft.peer_id);
  const availableAccount = accounts.some(
    (a) => String(a.id) === draft.account_id,
  );
  const canSave =
    !busy &&
    bot.configured &&
    !invalid &&
    !stale &&
    availableAccount &&
    (draft.id
      ? draft.label.trim() &&
        draft.peer_id &&
        (!selected?.is_forum || draft.thread_id)
      : batch.ready) &&
    (!inline || dirty);
  const account = (
    <select
      aria-label="Discovery account"
      required
      value={availableAccount ? draft.account_id : ""}
      onChange={(e) => {
        if (!draft.id) {
          if (!batch.discard()) return;
          batch.reset();
          G([]);
          T([]);
        }
        change({
          account_id: e.target.value,
          ...(!draft.id ? { peer_id: "", thread_id: "", label: "" } : {}),
        });
      }}
    >
      <option value="">Choose account</option>
      {accounts.map((a) => (
        <option key={a.id} value={a.id}>
          {a.label}
        </option>
      ))}
    </select>
  );
  const picker = (
    <Sources
      inline={inline}
      route={current}
      draft={draft}
      change={change}
      sources={sources}
      filterFor={filterFor}
    />
  );
  const problem = !bot.configured ? (
    <Feedback error>
      Configure a sending bot first.{" "}
      <button type="button" onClick={() => navigate("Settings")}>
        Open Settings
      </button>
    </Feedback>
  ) : !accounts.length ? (
    <Feedback error>
      No connected account.{" "}
      <button type="button" onClick={() => navigate("Accounts")}>
        Open accounts
      </button>
    </Feedback>
  ) : stale ? (
    <Feedback error>Destination changed. Reopen to edit.</Feedback>
  ) : error ? (
    <Feedback error>{error}</Feedback>
  ) : null;
  const unsaved = dirty && (
    <span role="status" className="dest-tag warn">
      Unsaved changes
    </span>
  );
  return (
    <div className="destinations dest-root" aria-busy={busy}>
      <PageMeta>
        Updated {time(data.updated)} · Dhaka · Refreshes every 30 s
      </PageMeta>
      <PageAction>
        <button
          className={inline ? "" : "primary"}
          disabled={busy}
          onClick={() => open(null)}
        >
          <Icon name="Destinations" />
          Add destination
        </button>
      </PageAction>
      {readError && (
        <Feedback error>
          {readError} <button onClick={() => refresh()}>Retry</button>
        </Feedback>
      )}
      {!mode && error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      {editing && (
        <MediaFilter
          target={editing}
          current={currentTarget()}
          onSave={saveFilter}
          onClose={() => setEditing(null)}
        />
      )}
      <section className="dest-panel">
        <Strip data={data} name={main.label} onNavigate={navigate} />
        <div className="dest-tabs" role="group" aria-label="Destination views">
          {["Groups", "Source routing"].map((t) => (
            <button
              key={t}
              aria-pressed={tab === t}
              onClick={() => {
                if (t !== tab && close()) setTab(t);
              }}
            >
              {t}
            </button>
          ))}
        </div>
        {tab === "Source routing" ? (
          <RouteMonitor
            data={data}
            onNavigate={navigate}
            filterFor={filterFor}
          />
        ) : (
          <>
            <div className="dest-row dest-head" aria-hidden="true">
              <span>Name</span>
              <span>Sources</span>
              <span>Content</span>
              <span>Status</span>
              <span>Last delivery</span>
            </div>
            {[main, ...routes].map((r) => {
              const locked = r === main,
                expanded = inline && draft.id === r.id && !locked;
              const count = locked
                ? sources.filter((s) => !s.copying_restricted || s.ai_analysis)
                    .length
                : sources.filter(
                    (s) =>
                      !s.copying_restricted &&
                      (r.all_sources || r.source_ids.includes(s.id)),
                  ).length;
              const status = locked
                ? mainState
                : r.enabled
                  ? "Enabled"
                  : "Disabled";
              const title = [
                r.peer_id,
                r.thread_id ? "Topic " + r.thread_id : "No topic",
                r.verified_at ? "Verified " + time(r.verified_at) : null,
              ]
                .filter(Boolean)
                .join(" · ");
              const toggle = () =>
                locked
                  ? close() && setTab("Source routing")
                  : expanded
                    ? close()
                    : open(r, "inline");
              return (
                <React.Fragment key={r.id ?? "main"}>
                  <div
                    className="dest-row"
                    onClick={(e) => {
                      if (!e.target.closest("details,button")) toggle();
                    }}
                  >
                    <button
                      className="dest-name"
                      title={title}
                      aria-expanded={locked ? undefined : expanded}
                      onClick={toggle}
                    >
                      <Icon name={locked ? "Lock" : "Chevron"} />
                      <span>{r.label}</span>
                      {locked && <small className="dest-tag">Main · AI</small>}
                    </button>
                    <span>
                      {r.all_sources
                        ? "All (" + count + ")"
                        : count + " selected"}
                    </span>
                    <span title="Default content. Source filters take precedence.">
                      {r.full_content ? "Full" : "Text only"}
                    </span>
                    <span
                      className={
                        "dest-tag " +
                        (status === "Enabled"
                          ? "ok"
                          : status === "Disabled"
                            ? ""
                            : "warn")
                      }
                    >
                      {status}
                    </span>
                    <small
                      title={
                        r.last_delivery
                          ? time(r.last_delivery) + " Dhaka"
                          : "No successful delivery recorded"
                      }
                    >
                      {r.last_delivery ? time(r.last_delivery) : "—"}
                    </small>
                    <More label={"Actions for " + r.label}>
                      {locked ? (
                        <button onClick={() => navigate("Settings")}>
                          Manage setup
                        </button>
                      ) : (
                        <>
                          <button
                            onClick={() => !expanded && open(r, "inline")}
                          >
                            Edit sources
                          </button>
                          <button onClick={() => open(r)}>Edit settings</button>
                          <button
                            onClick={() =>
                              r.enabled ? stop(r) : open(r, "drawer", true)
                            }
                          >
                            {r.enabled ? "Disable" : "Enable"}
                          </button>
                          {!r.enabled && (
                            <button className="danger" onClick={() => stop(r)}>
                              Delete
                            </button>
                          )}
                        </>
                      )}
                      <button
                        disabled={!r.peer_id}
                        onClick={() =>
                          navigate("Delivery", {
                            destination: r.peer_id,
                            thread: r.thread_id,
                          })
                        }
                      >
                        View deliveries
                      </button>
                    </More>
                  </div>
                  {expanded && (
                    <form className="dest-inline" onSubmit={save}>
                      {problem}
                      <fieldset disabled={busy || !bot.configured}>
                        {picker}
                        <div className="dest-line">
                          <label>Verify with {account}</label>
                          {unsaved}
                          <button
                            type="button"
                            className="dest-link"
                            onClick={close}
                          >
                            Cancel
                          </button>
                          <button className="primary" disabled={!canSave}>
                            {busy ? "Saving…" : "Save"}
                          </button>
                        </div>
                      </fieldset>
                    </form>
                  )}
                </React.Fragment>
              );
            })}
            {stale && !current && inline && (
              <div>
                {problem}
                <button onClick={close}>Close</button>
              </div>
            )}
          </>
        )}
      </section>
      {drawer && (
        <Drawer
          title={draft.id ? "Edit destination" : "Add destination"}
          busy={busy}
          onClose={close}
          className="dest-drawer"
          footer={
            <>
              {unsaved}
              <button
                type="button"
                className="dest-link"
                onClick={close}
                disabled={busy}
              >
                Cancel
              </button>
              <button
                type="submit"
                form="destination-form"
                className="primary"
                disabled={!canSave}
              >
                {busy
                  ? "Verifying..."
                  : batch.failed
                    ? "Retry failed (" + batch.selected.size + ")"
                    : batch.selected.size > 1
                      ? "Save destinations (" + batch.selected.size + ")"
                      : "Save destination"}
              </button>
            </>
          }
        >
          {problem}
          <form id="destination-form" onSubmit={save}>
            <fieldset disabled={busy || !bot.configured}>
              {draft.id && !availableAccount && accounts.length > 0 && (
                <small role="status">
                  {draft.discovery_account_id
                    ? "Saved account unavailable."
                    : "No discovery account recorded."}{" "}
                  Choose an account to verify and save.
                </small>
              )}
              <div className="dest-line">
                <label>Account {account}</label>
                {!draft.id && (
                  <button
                    type="button"
                    title="Load groups"
                    aria-label="Load groups"
                    disabled={!draft.account_id}
                    onClick={loadGroups}
                  >
                    <Icon name="Refresh" />
                  </button>
                )}
              </div>
              {!draft.id ? (
                <>
                  <PeerPicker
                    key={batch.revision}
                    batch={batch}
                    token={token}
                    disabled={busy}
                    setBusy={B}
                  />
                  <small title="The bot must have permission to send messages and media. Saving verifies access without sending a test.">
                    Mapping and send settings apply to every selected group.
                    &#9432;
                  </small>
                </>
              ) : (
                <>
                  <label>
                    <span>
                      Group{" "}
                      <span
                        tabIndex={0}
                        title="The bot must have permission to send messages and media. Saving verifies access without sending a test. Wait until this group’s queue drains before editing."
                      >
                        ⓘ
                      </span>
                    </span>
                    <select
                      required
                      disabled={!!draft.id}
                      value={draft.peer_id}
                    >
                      <option value="">Choose private group</option>
                      {groups.map((g) => (
                        <option key={g.peer_id} value={g.peer_id}>
                          {g.title}
                        </option>
                      ))}
                    </select>
                  </label>
                  {selected?.is_forum && (
                    <label>
                      Signals topic
                      <select
                        required
                        disabled={!!draft.id}
                        value={draft.thread_id}
                        onChange={(e) => change({ thread_id: e.target.value })}
                      >
                        <option value="">Choose topic</option>
                        {topics.map((t) => (
                          <option key={t.id} value={t.id}>
                            {t.title}
                            {t.closed ? " · closed" : ""}
                          </option>
                        ))}
                      </select>
                    </label>
                  )}
                  {draft.id && (
                    <small>
                      {draft.peer_id} · Verified {time(draft.verified_at)}
                    </small>
                  )}
                  <label>
                    Display name
                    <input
                      required
                      maxLength={100}
                      value={draft.label}
                      onChange={(e) => change({ label: e.target.value })}
                    />
                  </label>
                </>
              )}
              {picker}
              <div className="dest-line">
                <span title="Full messages include images, albums and stickers. Source filters override the group default.">
                  Send ⓘ
                </span>
                <Choice
                  label="Send"
                  options={[
                    [true, "Full messages"],
                    [false, "Text only"],
                  ]}
                  value={draft.full_content}
                  onChange={(full_content) => change({ full_content })}
                />
              </div>
              <label className="dest-switch">
                Enabled
                <input
                  type="checkbox"
                  role="switch"
                  checked={draft.enabled}
                  onChange={(e) => change({ enabled: e.target.checked })}
                />
              </label>
              <button
                className="dest-link"
                type="button"
                onClick={() => {
                  batch.reset();
                  D(start);
                  E("");
                  if (!start.id) {
                    G([]);
                    T([]);
                  }
                }}
              >
                Reset form
              </button>
            </fieldset>
          </form>
        </Drawer>
      )}
    </div>
  );
}
