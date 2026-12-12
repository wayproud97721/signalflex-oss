import React, { useState, useRef } from "react";
import { request } from "./api.js";
import {
  discover,
  visiblePeers,
  validPeer,
  saveSelection,
} from "./peer-model.mjs";
import "./peer-picker.css";

export function usePeerBatch(kind, account) {
  const [rows, R] = useState(null),
    [selected, S] = useState(new Map()),
    [saved, A] = useState([]),
    [progress, P] = useState("");
  const saving = useRef(false);
  const [revision, V] = useState(0);
  const dirty = selected.size > 0,
    failed = [...selected.values()].some((r) => r.error);
  const ready =
    dirty && [...selected.values()].every((r) => validPeer(r, account, kind));
  function reset() {
    R(null);
    S(new Map());
    A([]);
    P("");
    V((v) => v + 1);
  }
  function discard() {
    return (
      !dirty ||
      window.confirm("Discard the current selection and unsaved changes?")
    );
  }
  function load(values, exclude) {
    reset();
    R(discover(values, kind, exclude));
  }
  function patch(peer, changes) {
    S((current) => {
      if (!current.has(peer)) return current;
      const result = new Map(current);
      result.set(peer, { ...current.get(peer), ...changes });
      return result;
    });
  }
  function choose(items, on) {
    S((current) => {
      const next = new Map(current);
      for (const item of items) {
        if (!on) next.delete(item.peer_id);
        else if (!next.has(item.peer_id))
          next.set(item.peer_id, {
            ...item,
            account,
            label: (item.title || item.peer_id).slice(
              0,
              kind === "groups" ? 100 : 200,
            ),
            topic_id: "",
          });
      }
      return next;
    });
  }
  async function save(write) {
    if (!ready || saving.current) return null;
    saving.current = true;
    try {
      const result = await saveSelection(selected, write, (n, total) =>
        P("Saving " + n + " of " + total),
      );
      A((old) => [...old, ...result.saved]);
      S(result.failed);
      if (result.failed.size) {
        R((old) => old.filter((row) => result.failed.has(row.peer_id)));
        V((v) => v + 1);
      }
      return {
        count: saved.length + result.saved.length,
        failed: result.failed.size,
      };
    } finally {
      saving.current = false;
      P("");
    }
  }
  return {
    kind,
    rows,
    selected,
    saved,
    progress,
    dirty,
    failed,
    ready,
    revision,
    discard,
    reset,
    load,
    choose,
    patch,
    save,
  };
}

export default function PeerPicker({
  batch,
  token,
  disabledReason = () => "",
  setBusy,
  disabled,
}) {
  const { rows, selected, kind, saved, choose, patch } = batch;
  const [filters, F] = useState({});
  const [error, E] = useState("");
  const groups = kind === "groups";
  const set = (key, value) => F((previous) => ({ ...previous, [key]: value }));
  if (!rows) return null;
  const allFolders = [
    ...new Map(
      rows.flatMap((r) => r.folders ?? []).map((f) => [String(f.id), f]),
    ).values(),
  ];
  const visible = visiblePeers(rows, filters, selected);
  const allowed = visible.filter((row) => !disabledReason(row));
  const all =
    allowed.length > 0 && allowed.every((row) => selected.has(row.peer_id));
  async function getTopics(item) {
    setBusy(true);
    E("");
    try {
      const result = await request(
        token,
        "accounts/" +
          item.account +
          "/topics?peer_id=" +
          encodeURIComponent(item.peer_id),
      );
      patch(item.peer_id, { topics: result, topic_id: "" });
    } catch (e) {
      E(item.title + ": " + e.message);
    } finally {
      setBusy(false);
    }
  }
  return (
    <fieldset disabled={disabled} className="peer-picker">
      <legend>{groups ? "Private groups" : "Channels and groups"}</legend>
      <div className="peer-filter">
        <input
          type="search"
          placeholder="Search name or ID"
          aria-label="Search name or ID"
          value={filters.search ?? ""}
          onKeyDown={(e) => {
            if (e.key === "Enter") e.preventDefault();
          }}
          onChange={(e) => set("search", e.target.value)}
        />
        {!groups && (
          <select
            aria-label="Dialog type"
            value={filters.type ?? ""}
            onChange={(e) => set("type", e.target.value)}
          >
            <option value="">All types</option>
            <option value="channels">Channels</option>
            <option value="groups">Groups</option>
          </select>
        )}
        {allFolders.length > 0 && (
          <select
            aria-label="Folder"
            value={filters.folder ?? ""}
            onChange={(e) => set("folder", e.target.value)}
          >
            <option value="">All folders</option>
            {allFolders.map((f) => (
              <option key={f.id} value={f.id}>
                {f.title ?? f.name}
              </option>
            ))}
          </select>
        )}
      </div>
      <div className="peer-tools">
        <button
          type="button"
          aria-pressed={!filters.selected}
          onClick={() => set("selected", false)}
        >
          All ({rows.length})
        </button>
        <button
          type="button"
          aria-pressed={!!filters.selected}
          onClick={() => set("selected", true)}
        >
          Selected ({selected.size})
        </button>
        <button
          type="button"
          disabled={!allowed.length}
          onClick={() => choose(allowed, !all)}
        >
          {all ? "Clear visible" : "Select visible"}
        </button>
      </div>
      {saved.length > 0 && (
        <small role="status">
          {saved.length} saved. Only unsaved entries remain.
        </small>
      )}
      {batch.failed && (
        <div role="alert">
          {[...selected.values()]
            .filter((r) => r.error)
            .map((item) => (
              <p className="error" key={item.peer_id}>
                {item.title}: {item.error}
              </p>
            ))}
        </div>
      )}
      {error && (
        <p role="alert" className="error">
          {error}
        </p>
      )}
      <div className="peer-rows">
        {!visible.length && <small>No matching {kind}.</small>}
        {visible.map((row) => {
          const item = selected.get(row.peer_id),
            reason = disabledReason(row);
          return (
            <div key={row.peer_id}>
              <label className="peer-option">
                <input
                  type="checkbox"
                  checked={!!item}
                  disabled={!!reason && !item}
                  onChange={(e) => choose([row], e.target.checked)}
                />
                <span>
                  <strong>{row.title}</strong>
                  <small>
                    {row.peer_id}
                    {row.is_forum ? " · Forum" : ""}
                    {row.restricted && !groups
                      ? " · Restricted, metadata only"
                      : ""}
                    {reason ? " · " + reason : ""}
                  </small>
                </span>
              </label>
            </div>
          );
        })}
      </div>
      {groups &&
        [...selected.values()].map((item) => (
          <div className="peer-settings" key={item.peer_id}>
            <label>
              Display name · {item.title}
              <input
                required
                maxLength={100}
                value={item.label}
                onChange={(e) => patch(item.peer_id, { label: e.target.value })}
              />
            </label>
            {item.is_forum && (
              <>
                <button type="button" onClick={() => getTopics(item)}>
                  {item.topics ? "Reload topics" : "Load topics"} · {item.title}
                </button>
                {item.topics && (
                  <label>
                    Signals topic · {item.title}
                    <select
                      required
                      value={item.topic_id}
                      onChange={(e) =>
                        patch(item.peer_id, { topic_id: e.target.value })
                      }
                    >
                      <option value="">
                        {item.topics.length
                          ? "Choose topic"
                          : "No topics available"}
                      </option>
                      {item.topics.map((t) => (
                        <option key={t.id} value={t.id}>
                          {t.title}
                          {t.closed ? " · closed" : ""}
                        </option>
                      ))}
                    </select>
                  </label>
                )}
              </>
            )}
          </div>
        ))}
      {batch.progress && <small role="status">{batch.progress}</small>}
    </fieldset>
  );
}
