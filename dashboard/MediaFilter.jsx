import React, { useEffect, useRef, useState } from "react";
import Icon from "./Icons.jsx";
import Modal from "./Modal.jsx";
import {
  allTypes,
  contentTypes,
  defaultTypes,
  policyLabel,
  staleTarget,
  samePolicy,
} from "./media-policy.mjs";

export function FilterButton({ target, onEdit, disabled }) {
  if (!target) return null;
  const { allowed, source, destination, route } = target;
  const summary = policyLabel(allowed, route);
  const names = (allowed ?? defaultTypes(route)).map((k) => contentTypes[k]);
  return (
    <button
      type="button"
      className="media-trigger"
      data-filter={
        allowed == null ? "default" : allowed.length ? "custom" : "blocked"
      }
      aria-haspopup="dialog"
      aria-label={`Filter · ${summary} for ${source.title} to ${destination}. ${names.join(", ")}`}
      title={names.join(", ") || "Nothing will be sent"}
      disabled={disabled}
      onClick={() => onEdit(target)}
    >
      <Icon name="Sources" size={15} />
      Filter · {summary}
    </button>
  );
}

export default function MediaFilter({ target, current, onSave, onClose }) {
  const { source, route, destination, allowed } = target;
  const [draft, setDraft] = useState(allowed);
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState("");
  const defaults = defaultTypes(route);
  const checked = draft ?? defaults;
  const changed = !samePolicy(draft, allowed);
  const stale = staleTarget(target, current);
  const textOnly = defaults.length === 1;
  const blocked = !checked.length;
  const cancel = useRef(null);
  useEffect(() => {
    if (error || stale) cancel.current?.focus();
  }, [error, stale]);

  function change(next) {
    setDraft(next);
    setError("");
  }

  async function save() {
    if (!changed || stale || saving) return;
    if (
      blocked &&
      !window.confirm(
        `Block all direct copies from “${source.title}” to “${destination}”? Other destinations will keep their current filters.`,
      )
    )
      return;
    if (
      textOnly &&
      checked.some((k) => k !== "text") &&
      !window.confirm(
        `Allow selected media from “${source.title}” in “${destination}” despite its text-only default?`,
      )
    )
      return;
    setSaving(true);
    setError("");
    try {
      await onSave({
        source_id: source.id,
        route_id: route?.id ?? null,
        allowed: draft,
      });
    } catch (err) {
      setError(err.message);
      setSaving(false);
    }
  }

  return (
    <Modal title="Filter direct copies" busy={saving} onClose={onClose}>
      <div className="media-filter" aria-busy={saving}>
        <div className="media-direction">
          <div>
            <small>Source</small>
            <strong>{source.title}</strong>
          </div>
          <Icon name="Arrow" />
          <div>
            <small>Destination</small>
            <strong>{destination}</strong>
          </div>
        </div>
        <p>
          Only checked types go to this group. Turn off text to remove captions
          too.
          {!route && " This filter follows the main group if you change it."}
        </p>
        <fieldset disabled={saving || stale}>
          <legend>Allowed content</legend>
          <div className="media-presets">
            <button type="button" onClick={() => change(["text"])}>
              Text only
            </button>
            <button type="button" onClick={() => change(allTypes)}>
              All supported
            </button>
            <button type="button" onClick={() => change(null)}>
              Use default
            </button>
          </div>
          <div className="media-options">
            {allTypes.map((k) => (
              <label key={k}>
                <input
                  type="checkbox"
                  checked={checked.includes(k)}
                  onChange={(event) =>
                    change(
                      event.target.checked
                        ? [...checked, k]
                        : checked.filter((v) => v !== k),
                    )
                  }
                />
                <span>{contentTypes[k]}</span>
              </label>
            ))}
          </div>
        </fieldset>
        <p className="media-help">
          Images include albums and image files. Polls copy the question and
          options without votes. Other copies dice results. Attachments up to 20
          MB each. Protected media stays excluded.
        </p>
        <p className={blocked ? "notice" : "media-summary"} role="status">
          {blocked
            ? "All direct copies to this group will stop for this source."
            : draft == null
              ? textOnly
                ? "Using the group default · Text and captions only"
                : "Using the default · Text, images and stickers"
              : `Custom filter · ${checked.length} of ${allTypes.length} selected` +
                (textOnly ? " · Overrides the text-only default" : "")}
        </p>
        {stale && (
          <p className="error" role="alert">
            This mapping changed. Close the dialog and reopen the filter to
            review the latest settings.
          </p>
        )}
        {error && (
          <p className="error" role="alert">
            {error}
          </p>
        )}
        <div className="modal-footer">
          <button ref={cancel} type="button" disabled={saving} onClick={onClose}>
            Cancel
          </button>
          <button
            type="button"
            className={blocked ? "danger" : "primary"}
            disabled={saving || !changed || stale}
            onClick={save}
          >
            {saving ? "Saving…" : blocked ? "Block all" : "Save filter"}
          </button>
        </div>
      </div>
    </Modal>
  );
}
