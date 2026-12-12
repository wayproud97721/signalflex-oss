import React, { useSyncExternalStore } from "react";
import Icon from "./Icons.jsx";

function subscribe(update) {
  window.addEventListener("appearancechange", update);
  return () => window.removeEventListener("appearancechange", update);
}
const theme = () => document.documentElement.dataset.theme;
const preference = () => document.documentElement.dataset.appearance;

export default function Appearance({ menu = false }) {
  const dark = useSyncExternalStore(subscribe, theme) === "dark";
  const next = dark ? "light" : "dark";
  const label = "Switch to " + next + " mode";
  return (
    <button
      type="button"
      className={menu ? undefined : "sf-theme"}
      role={menu ? "menuitem" : undefined}
      title={label}
      aria-label={label}
      onClick={() => window.setSignalFlexAppearance(next)}
    >
      {dark ? (
        <Icon name="Theme" size={22} />
      ) : (
        <svg
          width="21"
          height="21"
          viewBox="0 0 24 24"
          aria-hidden="true"
          fill="none"
          stroke="currentColor"
          strokeWidth="1.8"
          strokeLinejoin="round"
        >
          <path d="M21 13.2A9.1 9.1 0 0 1 10.8 3 9.1 9.1 0 1 0 21 13.2Z" />
        </svg>
      )}
      {menu && label}
    </button>
  );
}

export function SystemTheme({ menu = false }) {
  const active = useSyncExternalStore(subscribe, preference) === "system";
  return (
    <button
      type="button"
      className={menu ? undefined : "sf-system"}
      role={menu ? "menuitemcheckbox" : undefined}
      aria-checked={menu ? active : undefined}
      aria-pressed={menu ? undefined : active}
      onClick={() => window.setSignalFlexAppearance("system")}
    >
      <svg
        width="17"
        height="17"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        aria-hidden="true"
      >
        <rect x="2" y="4" width="20" height="13" rx="2" />
        <path d="M12 17v4m-5 0h10" />
      </svg>
      Use system theme {active && <span aria-hidden="true">✓</span>}
    </button>
  );
}
