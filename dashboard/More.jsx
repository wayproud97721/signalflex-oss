import React, { useEffect, useRef } from "react";

// Native disclosure keeps each action reachable by keyboard and touch.
export default function More({ label, children }) {
  const root = useRef(null);
  useEffect(() => {
    const node = root.current;
    const close = (e) => {
      if (node.open && !node.contains(e.target)) node.open = false;
    };
    document.addEventListener("pointerdown", close);
    return () => document.removeEventListener("pointerdown", close);
  }, []);
  return (
    <details
      className="more-actions"
      ref={root}
      onKeyDown={(e) => {
        if (e.key === "Escape" && root.current.open) {
          root.current.open = false;
          root.current.querySelector("summary").focus();
        }
      }}
      onBlur={(e) => {
        if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget))
          e.currentTarget.open = false;
      }}
    >
      <summary aria-label={label} title={label}>
        ⋯
      </summary>
      <div
        onClick={(e) => {
          if (e.target.closest("button")) {
            root.current.open = false;
            root.current.querySelector("summary").focus();
          }
        }}
      >
        {children}
      </div>
    </details>
  );
}
