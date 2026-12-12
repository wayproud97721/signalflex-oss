import React, { createContext, useContext, useEffect, useState } from "react";

export function Skeleton({ children }) {
  return (
    <div role="status" className="skeleton">
      <span>{children}</span>
      <i />
      <i />
      <i />
    </div>
  );
}

const ShowToast = createContext(null);

export function FeedbackProvider({ children }) {
  const [toast, show] = useState(null);
  useEffect(() => {
    if (!toast) return;
    const timeout = setTimeout(() => show(null), 5500);
    return () => clearTimeout(timeout);
  }, [toast]);
  return (
    <ShowToast.Provider value={show}>
      {children}
      {toast && (
        <div aria-hidden="true" className={"workspace-toast " + toast.kind}>
          {toast.message}
        </div>
      )}
    </ShowToast.Provider>
  );
}

// Keep the inline live region available after the temporary visual cue fades.
export function Feedback({ error = false, inlineOnly = false, children }) {
  const show = useContext(ShowToast);
  const kind = error ? "error" : "notice";
  useEffect(() => {
    if (inlineOnly || !show || typeof children !== "string") return;
    const item = { kind, message: children };
    show(item);
    return () => show((current) => (current === item ? null : current));
  }, [children, kind, show, inlineOnly]);
  return (
    <p className={kind} role={error ? "alert" : "status"}>
      {children}
    </p>
  );
}
