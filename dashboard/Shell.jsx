import ProfileSecurity from './ProfileSecurity.jsx';
import { FeedbackProvider } from "./Feedback.jsx";
import Appearance, { SystemTheme } from "./Appearance.jsx";
import React, { useEffect, useRef, useState } from "react";
import Icon from "./Icons.jsx";
import { request } from "./api.js";
import "./sidebar.css";

import {workspaceSections} from './ui-model.mjs';

const labels = {Accounts:'Accounts', Sources:'Sources', Bot:'Delivery bot', Settings:'General',
  Delivery:'Queue', Edits:'Edit sync', Team:'Team', Audit:'Audit'};
const href = page => page === 'Overview' ? '/dashboard' : '/dashboard/' + page.toLowerCase();

function usePreference(key, initial) {
  const [value, set] = useState(() => {
    try {
      return JSON.parse(localStorage.getItem(key)) ?? initial;
    } catch {
      return initial;
    }
  });
  useEffect(() => {
    try {
      localStorage.setItem(key, JSON.stringify(value));
    } catch {
      /* Storage may be disabled. */
    }
  }, [key, value]);
  return [value, set];
}

function usePending(token, owner) {
  const [count, setCount] = useState(0);
  useEffect(() => {
    if (!owner) return;
    const controller = new AbortController();
    async function refresh() {
      try {
        const team = await request(
          token,
          "team",
          "GET",
          undefined,
          controller.signal,
        );
        setCount(
          team.users.filter((user) => user.approval === "pending").length,
        );
      } catch {
        /* Keep the last count until the next poll. */
      }
    }
    refresh();
    const timer = setInterval(refresh, 60000);
    return () => {
      clearInterval(timer);
      controller.abort();
    };
  }, [token, owner]);
  return owner ? count : 0;
}
export const pageNames = {
  Bot: "Delivery bot",
  Destinations: "Destinations",
  Accounts: "Telegram accounts",
  Sources: "Source channels",
  Delivery: "Delivery queue",
  Edits: "Edit synchronization",
  History: "Message history",
  Recovery: "Recovery center",
  Team: "Team management",
  Audit: "System audit",
  AI: "AI engine",
};
export default function Shell({
  alerts = 0,
  passwordMode,
  token,
  principal,
  page,
  onNavigate,
  visiblePages,
  onLogout,
  status,
  healthy,
  onRefresh,
  children,
}) {
  const [security, setSecurity] = useState(null);
  const openSecurity = (mode) => {
    M(false);
    P(false);
    setSecurity(mode);
  };
  const pending = usePending(
    token,
    principal?.role === "owner" && visiblePages.includes("Team"),
  );
  const [collapsed, C] = usePreference("signalflex.collapsed", false),
    [mobile, M] = useState(false),
    [profile, P] = useState(false);
  const profileRef = useRef(null),
    profileTrigger = useRef(null),
    drawerRef = useRef(null),
    menuRef = useRef(null);
  function moveProfileFocus(e) {
    if (!["ArrowDown", "ArrowUp", "Home", "End"].includes(e.key)) return;
    const items = [...e.currentTarget.querySelectorAll("button:not(:disabled)")];
    const index = items.indexOf(e.target);
    const next = e.key === "Home" ? 0 : e.key === "End" ? items.length - 1 :
      (index + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length;
    e.preventDefault();
    items[next]?.focus();
  }
  useEffect(() => {
    function close(e) {
      if (e.key !== "Escape") return;
      if (profile) {
        P(false);
        profileTrigger.current?.focus();
      } else if (mobile) {
        M(false);
        menuRef.current?.focus();
      }
    }
    function outside(e) {
      if (profileRef.current && !profileRef.current.contains(e.target))
        P(false);
    }
    document.addEventListener("keydown", close);
    document.addEventListener("pointerdown", outside);
    return () => {
      document.removeEventListener("keydown", close);
      document.removeEventListener("pointerdown", outside);
    };
  }, [mobile, profile]);
  useEffect(() => {
    if (!mobile) return;
    const before = document.body.style.overflow;
    document.body.style.overflow = "hidden";
    drawerRef.current?.querySelector("button")?.focus();
    return () => {
      document.body.style.overflow = before;
    };
  }, [mobile]);
  function navigate(value) {
    onNavigate(value);
    M(false);
    P(false);
  }
  const sections = workspaceSections(visiblePages);
  const current = sections.find(section => section.pages.includes(page));
  function follow(event, target) {
    if (event.button || event.metaKey || event.ctrlKey || event.altKey || event.shiftKey) return;
    event.preventDefault();
    navigate(target);
  }
  const email = principal?.email ?? "Account",
    name = principal?.display_name || email.split("@")[0],
    initials = name.slice(0, 2).toUpperCase();
  return (
    <div
      className={
        "shell v2-shell " +
        (collapsed ? "sidebar-collapsed " : "") +
        (mobile ? "drawer-open" : "")
      }
    >
      {mobile && (
        <button
          className="drawer-backdrop"
          aria-label="Close navigation"
          onClick={() => M(false)}
        />
      )}
      <aside
        ref={drawerRef}
        aria-label="Workspace navigation"
        onKeyDown={(e) => {
          if (!mobile || e.key !== "Tab") return;
          const controls = [
            ...drawerRef.current.querySelectorAll(
              "a[href],select,button:not(:disabled)",
            ),
          ].filter((node) => node.getClientRects().length);
          const first = controls[0],
            last = controls.at(-1);
          if (e.shiftKey && document.activeElement === first) {
            e.preventDefault();
            last.focus();
          } else if (!e.shiftKey && document.activeElement === last) {
            e.preventDefault();
            first.focus();
          }
        }}
      >
        <div className="brand-row">
          <button
            className="brand brand-link"
            onClick={() =>
              navigate(
                visiblePages.includes("Overview") ? "Overview" : "Accounts",
              )
            }
            aria-label="SignalFlex home"
          >
            <img
              className="brand-logo"
              src="/signalflex-logo.png"
              alt=""
              width="40"
              height="40"
            />
            <span className="brand-word">SignalFlex</span>
          </button>
          <button
            className="collapse-button"
            onClick={() => C(!collapsed)}
            aria-label={collapsed ? "Expand navigation" : "Collapse navigation"}
            title={collapsed ? "Expand navigation" : "Collapse navigation"}
            aria-controls="workspace-links"
            aria-expanded={!collapsed}
          >
            <Icon name={collapsed ? "Arrow" : "Collapse"} />
          </button>
          <button
            className="icon-button drawer-close"
            aria-label="Close navigation"
            onClick={() => M(false)}
          >
            <Icon name="Close" />
          </button>
        </div>
        <div className="drawer-appearance">
          <Appearance />
          <SystemTheme />
        </div>
        <nav id="workspace-links">
          <div className="nav-group">
            {sections.map(({name, pages}) => {
              const first = pages[0];
              const requests = pages.includes('Team') ? pending : 0;
              const warnings = pages.includes('Alerts') ? alerts : 0;
              const title = [name, requests && requests+' pending sign-ups', warnings && warnings+' open alerts'].filter(Boolean).join(' · ');
              const active = pages.includes(page);
              return <a key={name} href={href(first)} title={title} aria-label={title}
                aria-current={active ? 'location' : undefined} className={active ? 'selected' : ''}
                onClick={event=>follow(event, first)}>
                <Icon name={first} size={16}/><span>{name}</span>
                {requests > 0 && <b aria-hidden="true" title="Pending sign-ups">{requests}</b>}
                {warnings > 0 && <b className="alert-count" aria-hidden="true" title="Open alerts">{warnings}</b>}
              </a>;
            })}
          </div>
        </nav>
        <div className="sidebar-bottom">
          <div className="profile-area" ref={profileRef}
            onBlur={e => {
              if (e.relatedTarget && !e.currentTarget.contains(e.relatedTarget)) P(false);
            }}>
            {profile && (
              <div className="profile-menu" role="menu" aria-label="Profile" onKeyDown={moveProfileFocus}>
                <div className="profile-menu-heading">
                  <strong>{name}</strong>
                  <span title={email}>{email}</span>
                  <small>{principal?.role} workspace access</small>
                </div>
                <button autoFocus role="menuitem" onClick={() => navigate("Settings")}>
                  <Icon name="Settings" /> Account settings
                </button>
                <button role="menuitem" onClick={() => navigate("Team")}>
                  <Icon name="Team" />{" "}
                  {principal?.role === "owner"
                    ? "Manage team"
                    : "My membership"}
                </button>
                {passwordMode && <>
                  <button role="menuitem" onClick={()=>openSecurity('change')}><Icon name="Lock"/>Change password</button>
                  <button role="menuitem" onClick={()=>openSecurity('devices')}><Icon name="Logout"/>Sign out other devices</button>
                </>}
                <Appearance menu />
                <SystemTheme menu />
                <button role="menuitem" onClick={onLogout}>
                  <Icon name="Logout" /> Sign out
                </button>
              </div>
            )}
            <button
              ref={profileTrigger}
              className="profile-trigger"
              aria-label={"Profile: " + email}
              aria-expanded={profile}
              aria-haspopup="menu"
              onClick={() => P(!profile)}
            >
              <span className="avatar">{initials}</span>
              <span className="profile-copy">
                <strong>{name}</strong>
                <small>{principal?.role}</small>
              </span>
              <Icon name="Chevron" size={16} />
            </button>
          </div>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="header-left">
            <button
              ref={menuRef}
              className="icon-button mobile-menu"
              aria-label="Open navigation"
              aria-expanded={mobile}
              onClick={() => M(true)}
            >
              <Icon name="Menu" />
            </button>
            <img
              className="mobile-brand-logo"
              src="/signalflex-logo.png"
              alt="SignalFlex"
              width="28"
              height="28"
            />
            <span className="breadcrumb">
              <span>{current?.name}</span><span aria-hidden="true">/</span>
              <strong>{pageNames[page] ?? page}</strong>
            </span>
          </div>
          <div className="header-actions">
            <span className={"pill " + (healthy ? "success" : "neutral")}>
              <span
                className={"status-dot " + (healthy ? "delivered" : "muted")}
              />
              {status}
            </span>
            <button
              className="icon-button"
              aria-label="Refresh workspace"
              onClick={onRefresh}
            >
              <Icon name="Refresh" />
            </button>
            <Appearance />
            <button
              className="icon-button mobile-signout"
              aria-label="Sign out"
              onClick={onLogout}
            >
              <Icon name="Logout" />
            </button>
          </div>
        </header>
        <main>
          {current?.pages.length > 1 && <nav className="workspace-tabs" aria-label={current.name}>
            {current.pages.map(target=><a key={target} href={href(target)}
              aria-current={page===target?'page':undefined} onClick={event=>follow(event,target)}>
              {labels[target] || target}
              {target==='Team' && pending>0 && ' ('+pending+')'}
              {target==='Alerts' && alerts>0 && ' ('+alerts+')'}
            </a>)}
          </nav>}
          <FeedbackProvider>{children}
            {security && <ProfileSecurity key={security} token={token} change={security==='change'} onClose={()=>{
              setSecurity(null);
              const trigger = profileRef.current?.querySelector('.profile-trigger');
              (trigger?.getClientRects().length ? trigger : menuRef.current)?.focus();
            }}/>}
          </FeedbackProvider>
        </main>
      </div>
    </div>
  );
}
