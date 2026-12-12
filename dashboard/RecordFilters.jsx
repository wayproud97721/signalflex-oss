import React, { useEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { Drawer } from "./WorkspaceKit.jsx";
import Icon from "./Icons.jsx";

// A portal keeps table actions and filters outside clipped table scroll areas.
export function Popup({
  caption,
  label = caption,
  children,
  active = false,
  small = false,
}) {
  const trigger = useRef(null),
    menu = useRef(null);
  const [position, open] = useState(null);
  function close() {
    open(null);
    trigger.current?.focus({ preventScroll: true });
  }
  const shown = Boolean(position);
  useEffect(() => {
    if (!shown) return;
    const panel = menu.current;
    panel.querySelector("button,input,select")?.focus({ preventScroll: true });
    function outside(e) {
      if (!panel.contains(e.target) && !trigger.current.contains(e.target))
        open(null);
    }
    function dismiss(e) {
      if (e.key === "Escape") {
        e.preventDefault();
        close();
      }
    }
    function scroll(e) {
      if (!panel.contains(e.target)) open(null);
    }
    document.addEventListener("pointerdown", outside);
    document.addEventListener("focusin", outside);
    document.addEventListener("keydown", dismiss);
    window.addEventListener("resize", scroll);
    document.addEventListener("scroll", scroll, true);
    return () => {
      document.removeEventListener("pointerdown", outside);
      document.removeEventListener("focusin", outside);
      document.removeEventListener("keydown", dismiss);
      window.removeEventListener("resize", scroll);
      document.removeEventListener("scroll", scroll, true);
    };
  }, [shown]);
  function toggle() {
    if (shown) return close();
    const rect = trigger.current.getBoundingClientRect(),
      w = Math.min(innerWidth - 24, small ? 176 : 280);
    const edge = rect.bottom > innerHeight / 2;
    open({
      width: w,
      left: Math.max(12, Math.min(innerWidth - w - 12, rect.right - w)),
      maxHeight: (edge ? rect.top : innerHeight - rect.bottom) - 16,
      ...(edge
        ? { bottom: innerHeight - rect.top + 4 }
        : { top: rect.bottom + 4 }),
    });
  }
  return (
    <>
      <button
        type="button"
        className={
          (small ? "ledger-ellipsis" : "filter-button") +
          (active ? " has-value" : "")
        }
        onClick={toggle}
        ref={trigger}
        aria-label={label}
        aria-expanded={shown}
      >
        {caption}
      </button>
      {shown &&
        createPortal(
          <div
            ref={menu}
            role="group"
            aria-label={label}
            style={position}
            className={"ledger-popup " + (small ? "actions" : "")}
          >
            {children(close)}
          </div>,
          document.body,
        )}
    </>
  );
}

export default function RecordFilters({
  filters,
  change,
  children,
  dates,
  advanced,
  count,
}) {
  const [sheet, show] = useState(false);
  const active = Object.values(filters).filter(Boolean).length;
  const hasDate = filters.posted_from || filters.posted_before;
  const more =
    filters.destination ||
    filters.thread ||
    filters.account ||
    filters.media_kind ||
    filters.edit_status;
  const clear = active > 0 && (
    <button className="filter-clear" onClick={() => change({})}>
      Clear
    </button>
  );
  return (
    <div className="ledger-filters">
      <input
        type="search"
        aria-label="Search source, group or ID"
        maxLength={100}
        placeholder="Search source or ID"
        value={filters.search || ""}
        onChange={(e) => change({ ...filters, search: e.target.value })}
      />
      <div className="ledger-desktop">
        {children}
        <Popup caption="Date" active={hasDate}>
          {(close) => (
            <>
              {dates}
              <button onClick={close}>Done</button>
            </>
          )}
        </Popup>
        <Popup caption="More" active={more}>
          {(close) => (
            <>
              {advanced}
              <button onClick={close}>Done</button>
            </>
          )}
        </Popup>
        {clear}
      </div>
      <button className="ledger-mobile" onClick={() => show(true)}>
        <Icon name="Menu" size={16} />
        Filters{active ? " (" + active + ")" : ""}
      </button>
      <span className="ledger-count" aria-live="polite">
        {count}
      </span>
      {sheet && (
        <Drawer
          title="Filters"
          className="ledger-filter-sheet"
          onClose={() => show(false)}
          footer={
            <>
              {clear}
              <button className="primary" onClick={() => show(false)}>
                Show results
              </button>
            </>
          }
        >
          <div className="ledger-fields">
            {children}
            {dates}
            {advanced}
          </div>
        </Drawer>
      )}
    </div>
  );
}
