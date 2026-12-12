import React, { useState } from "react";

export function Choice({ label, options, value, onChange }) {
  return (
    <div className="dest-options" role="group" aria-label={label}>
      {options.map(([id, text]) => (
        <button
          type="button"
          key={String(id)}
          aria-pressed={value === id}
          onClick={() => onChange(id)}
        >
          {text}
        </button>
      ))}
    </div>
  );
}

export function Sources({ draft, change, sources, inline, filterFor, route }) {
  const [query, setQuery] = useState(""),
    [selectedOnly, setSelectedOnly] = useState(false);
  const eligible = sources
    .filter((s) => !s.copying_restricted)
    .map((s) => s.id);
  const selected = draft.all_sources ? eligible : draft.source_ids;
  const available = selected.filter((id) => eligible.includes(id));
  const shown = sources.filter(
    (s) =>
      (!selectedOnly || selected.includes(s.id)) &&
      s.title.toLowerCase().includes(query.trim().toLowerCase()),
  );
  function toggle(id) {
    change({
      all_sources: false,
      source_ids: selected.includes(id)
        ? selected.filter((i) => i !== id)
        : [...selected, id],
    });
  }
  return (
    <div className="dest-pick">
      <div className="dest-line">
        <span>
          Sources · {available.length}/{eligible.length}
        </span>
        <Choice
          label="Source mapping"
          options={[
            [true, "All sources"],
            [false, "Select"],
          ]}
          value={!!draft.all_sources}
          onChange={(all) =>
            change({ all_sources: all, source_ids: all ? [] : selected })
          }
        />
      </div>
      {(inline || !draft.all_sources) && (
        <>
          <div className="dest-line">
            <input
              type="search"
              placeholder="Search sources"
              aria-label="Search sources"
              value={query}
              onChange={(e) => setQuery(e.target.value)}
            />
            <Choice
              label="Show sources"
              options={[
                [false, "All"],
                [true, "Selected"],
              ]}
              value={selectedOnly}
              onChange={setSelectedOnly}
            />
          </div>
          <div
            className="dest-checks"
            role="group"
            aria-label="Sources for this destination"
          >
            {shown.map((s) => (
              <div key={s.id} className="dest-check">
                <label>
                  <input
                    type="checkbox"
                    checked={selected.includes(s.id)}
                    disabled={s.copying_restricted}
                    onChange={() => toggle(s.id)}
                  />
                  <span>{s.title}</span>
                </label>
                <small>
                  {s.copying_restricted
                    ? "Restricted · Excluded"
                    : !s.enabled
                      ? "Paused"
                      : "Direct"}
                </small>
                {inline && selected.includes(s.id) && filterFor(s, route)}
              </div>
            ))}
            {!shown.length && (
              <small>
                {!sources.length ? "No sources yet." : "No matching sources."}
              </small>
            )}
          </div>
        </>
      )}
      {selected.length !== available.length && (
        <button type="button" onClick={() => change({ source_ids: available })}>
          Remove unavailable selections ({selected.length - available.length})
        </button>
      )}
      {draft.enabled && !draft.all_sources && !available.length && (
        <small role="alert">
          Select at least one source or disable this group.
        </small>
      )}
    </div>
  );
}
