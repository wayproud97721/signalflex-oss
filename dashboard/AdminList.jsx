import React, { useState } from "react";
import { Drawer } from "./WorkspaceKit.jsx";
import { Popup } from "./RecordFilters.jsx";
import Icon from "./Icons.jsx";
import { Skeleton } from "./Feedback.jsx";
import "./ledger.css";
import "./admin-list.css";

export const Badge = ({ children, tone = "" }) => (
  <span className={"admin-badge " + tone}>{children}</span>
);
export function Properties({ items }) {
  return (
    <dl className="admin-properties">
      {items.map(([title, value]) => (
        <div key={title}>
          <dt>{title}</dt>
          <dd>{value ?? "—"}</dd>
        </div>
      ))}
    </dl>
  );
}
export function Actions({ name, children }) {
  return (
    <Popup caption="⋯" small label={"More actions for " + name}>
      {(close) => (
        <div
          className="admin-options"
          onClick={(e) => {
            if (e.target.closest("button")) close();
          }}
        >
          {children}
        </div>
      )}
    </Popup>
  );
}
export function AdminList({
  title,
  rows,
  loadError,
  columns,
  widths,
  cells,
  detail,
  onView,
  keyOf = (r) => r.id,
  search,
  status,
  options,
  filterLabel = "Status",
  date,
  secondary,
  secondaryLabel = "Source",
  empty = "No matching records",
  emptyAction,
  rowProps,
  menu,
  children,
}) {
  const [query, Q] = useState(""),
    [state, F] = useState(""),
    [source, S] = useState(""),
    [from, A] = useState(""),
    [before, B] = useState(""),
    [sheet, P] = useState(false),
    [selected, C] = useState(null);
  if (!rows && loadError) return null;
  const filtered = query || state || source || from || before;
  const list = rows ?? [];
  const results = list.filter((r) => {
    if (
      query.trim() &&
      !String(search(r)).toLowerCase().includes(query.trim().toLowerCase())
    )
      return false;
    if ((state && status(r) !== state) || (source && secondary(r) !== source))
      return false;
    if (from || before) {
      const t = Date.parse(date(r));
      if (
        !Number.isFinite(t) ||
        (from && t < Date.parse(from + "T00:00:00+06:00")) ||
        (before && t >= Date.parse(before + "T00:00:00+06:00"))
      )
        return false;
    }
    return true;
  });
  const distinct = (fn) => [...new Set(list.map(fn).filter(Boolean))].sort();
  const controls = (
    <>
      {status && (
        <select
          aria-label={filterLabel}
          value={state}
          onChange={(e) => F(e.target.value)}
        >
          <option value="">{filterLabel}</option>
          {(options ?? distinct(status)).map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select>
      )}
      {secondary && (
        <select
          aria-label={secondaryLabel}
          value={source}
          onChange={(e) => S(e.target.value)}
        >
          <option value="">{secondaryLabel}</option>
          {distinct(secondary).map((k) => (
            <option key={k}>{k}</option>
          ))}
        </select>
      )}
    </>
  );
  const dates = date && (
    <>
      <label>
        From
        <input type="date" value={from} onChange={(e) => A(e.target.value)} />
      </label>
      <label>
        Before
        <input type="date" value={before} onChange={(e) => B(e.target.value)} />
      </label>
    </>
  );
  const clear = filtered ? (
    <button
      className="admin-link"
      onClick={() => {
        Q("");
        F("");
        S("");
        A("");
        B("");
      }}
    >
      Clear
    </button>
  ) : null;
  const layout = { gridTemplateColumns: widths + " 32px" };
  const row = list.find((r) => keyOf(r) === selected);
  const view = (r) => (onView ? onView(r) : C(keyOf(r)));
  const rowName = (r) =>
    r.title ||
    r.label ||
    r.display_name ||
    r.email ||
    r.name ||
    r.actor ||
    title + " " + keyOf(r);
  return (
    <div className="admin-list">
      <div className="admin-bar">
        <input
          type="search"
          placeholder={"Search " + title.toLowerCase()}
          aria-label={"Search " + title.toLowerCase()}
          value={query}
          onChange={(e) => Q(e.target.value)}
        />
        <div className="admin-wide">
          {controls}
          {dates && (
            <Popup caption="Date" active={from || before}>
              {(close) => (
                <>
                  {dates}
                  <button onClick={close}>Done</button>
                </>
              )}
            </Popup>
          )}
          {clear}
        </div>
        <button className="admin-mobile" onClick={() => P(true)}>
          Filters{filtered ? " •" : ""}
        </button>
        <small>
          {results.length} {results.length === 1 ? "result" : "results"}
        </small>
      </div>
      {children}
      {sheet && (
        <Drawer
          title="Filters"
          onClose={() => P(false)}
          footer={
            <>
              {clear}
              <button className="primary" onClick={() => P(false)}>
                Show results
              </button>
            </>
          }
        >
          <div className="admin-form">
            {controls}
            {dates}
          </div>
        </Drawer>
      )}
      {!rows ? (
        <Skeleton>Loading {title.toLowerCase()}…</Skeleton>
      ) : !results.length ? (
        <div className="admin-empty">
          <Icon name="History" />
          {empty}
          {!filtered && emptyAction}
        </div>
      ) : (
        <div role="table" aria-label={title}>
          <div role="row" className="admin-line admin-labels" style={layout}>
            {columns.map((c) => (
              <span role="columnheader" key={c}>
                {c}
              </span>
            ))}
            <span role="columnheader" aria-label="Actions" />
          </div>
          {results.map((r) => {
            const { style, className, ...props } = rowProps?.(r) ?? {};
            return (
              <div
                role="row"
                key={keyOf(r)}
                {...props}
                className={["admin-line", className].filter(Boolean).join(" ")}
                style={{ ...layout, ...style }}
                onClick={(e) => {
                  if (
                    !e.target.closest("button,input,select,label,.ledger-popup")
                  )
                    view(r);
                }}
              >
                {cells(r).map((v, i) => (
                  <span
                    role="cell"
                    key={columns[i]}
                    data-label={columns[i]}
                    title={typeof v === "string" ? v : undefined}
                  >
                    {v ?? "—"}
                  </span>
                ))}
                <span role="cell">
                  <Actions name={rowName(r)}>
                    <button onClick={() => view(r)}>View details</button>
                    {menu?.(r)}
                  </Actions>
                </span>
              </div>
            );
          })}
        </div>
      )}
      {row && detail && (
        <Drawer title={title + " details"} onClose={() => C(null)}>
          {detail(row, () => C(null))}
        </Drawer>
      )}
    </div>
  );
}
