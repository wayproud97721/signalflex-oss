import React, {
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { request, time } from "./api.js";
import { Drawer } from "./WorkspaceKit.jsx";
import More from "./More.jsx";
import Icon from "./Icons.jsx";
import { sourceRows } from "./route-status.mjs";
import "./routes.css";

export function useRoutes(token, revision) {
  const [data, setData] = useState(null),
    [error, setError] = useState(""),
    [loading, setLoading] = useState(false);
  const pending = useRef(null);
  const refresh = useCallback(
    async (force = true) => {
      if (!force && (pending.current || document.hidden)) return;
      pending.current?.abort();
      const ctrl = new AbortController();
      pending.current = ctrl;
      setLoading(true);
      const read = (path) =>
        request(token, path, "GET", undefined, ctrl.signal);
      try {
        const [routing, ...extras] = await Promise.allSettled(
          [
            "routing",
            "settings",
            "ai/settings",
            "ai/sources",
            "accounts",
            "mappings",
          ].map(read),
        );
        if (ctrl.signal.aborted) return;
        if (routing.status === "rejected") throw routing.reason;
        const [settings, ai, activity, collectors, mappings] = extras.map(
          (r) => r.value,
        );
        setData({
          ...routing.value,
          settings,
          ai,
          activity,
          collectors,
          mappings,
          updated: new Date(),
        });
        setError(
          extras.some((r) => r.status === "rejected")
            ? "Some status checks failed. Refresh to retry."
            : "",
        );
      } catch (err) {
        if (!ctrl.signal.aborted) {
          if (err.status === 401 || err.status === 403) setData(null);
          setError(err.message + " Routing information may be out of date.");
        }
      } finally {
        if (pending.current === ctrl) {
          pending.current = null;
          setLoading(false);
        }
      }
    },
    [token],
  );
  useEffect(() => {
    refresh();
    const tick = () => refresh(false);
    const timer = setInterval(tick, 30000);
    document.addEventListener("visibilitychange", tick);
    return () => {
      clearInterval(timer);
      document.removeEventListener("visibilitychange", tick);
      pending.current?.abort();
    };
  }, [refresh, revision]);
  function applyFilter(saved) {
    setData((previous) => {
      if (!previous) return previous;
      const policies = (previous.media_policies ?? []).filter(
        (p) => p.route_id !== saved.route_id || p.source_id !== saved.source_id,
      );
      if (saved.allowed != null) policies.push(saved);
      return { ...previous, media_policies: policies };
    });
  }
  return { data, error, refresh, loading, applyFilter };
}

export default function RouteMonitor({ data, onNavigate, filterFor }) {
  const rows = useMemo(() => sourceRows(data), [data]);
  const [filter, setFilter] = useState("All"),
    [search, setSearch] = useState("");
  const [sheet, setSheet] = useState(false);
  const filters = {
    All: () => true,
    "AI on": (r) => r.analysis,
    "AI off": (r) => r.source.copying_restricted && !r.analysis,
    Direct: (r) => !r.source.copying_restricted,
    "Needs attention": (r) => !!r.reason,
  };
  const shown = rows
    .filter(filters[filter])
    .filter((r) =>
      [r.source.title, r.collector?.label, ...r.extra.map((g) => g.label)].some(
        (t) => t?.toLowerCase().includes(search.trim().toLowerCase()),
      ),
    );
  const chips = (
    <div className="route-tabs" role="group" aria-label="Filter sources">
      {Object.entries(filters).map(([key, match]) => (
        <button
          key={key}
          aria-pressed={filter === key}
          onClick={() => setFilter(key)}
        >
          {key} <span>{rows.filter(match).length}</span>
        </button>
      ))}
    </div>
  );
  return (
    <div className="dest-monitor">
      <div className="route-tools">
        <div className="dest-wide-filter">{chips}</div>
        <button className="dest-mobile-filter" onClick={() => setSheet(true)}>
          Filters{filter === "All" ? "" : " · " + filter}
        </button>
        {sheet && (
          <Drawer
            title="Filters"
            onClose={() => setSheet(false)}
            footer={
              <button className="primary" onClick={() => setSheet(false)}>
                Done
              </button>
            }
          >
            {chips}
            <button onClick={() => onNavigate("AI", "sources")}>
              Manage AI sources
            </button>
          </Drawer>
        )}
        <input
          type="search"
          aria-label="Search sources, accounts or groups"
          placeholder="Find a source or group"
          value={search}
          onChange={(e) => setSearch(e.target.value)}
        />
        <button
          className="dest-link"
          onClick={() => onNavigate("AI", "sources")}
        >
          Manage AI sources
        </button>
      </div>
      <div className="route-sheet">
        <div className="source-line route-labels" aria-hidden="true">
          <span>Source / account</span>
          <span>Processing</span>
          <span title="Readiness reflects configuration and connection status.">
            Readiness
          </span>
          <span>Groups &amp; filters</span>
        </div>
        {shown.map(
          ({ source: s, collector, analysis, extra, reason, activity }) => (
            <article className="source-line" key={s.id}>
              <div>
                <strong>{s.title}</strong>
                <small>
                  {collector?.label ??
                    (data.collectors && data.mappings
                      ? "No linked account"
                      : "Account unknown")}{" "}
                  · {s.copying_restricted ? "Restricted" : "Standard"}
                </small>
              </div>
              <div>
                <span className={"route-chip " + (analysis ? "analysis" : "")}>
                  {analysis
                    ? "AI on"
                    : s.copying_restricted
                      ? "AI off"
                      : "Direct · No AI"}
                </span>
                {analysis && (
                  <small>
                    {!data.activity
                      ? "History unavailable"
                      : activity?.last_checked
                        ? "Checked " + time(activity.last_checked)
                        : "No check recorded"}
                    {activity ? " · " + activity.delivered + " delivered" : ""}
                  </small>
                )}
              </div>
              <div>
                <span className={"route-state " + (reason ? "held" : "")}>
                  <i />
                  {reason || "Ready"}
                </span>
              </div>
              <div>
                <span>
                  {s.copying_restricted
                    ? analysis
                      ? "Main group only"
                      : "No output"
                    : "Main group"}
                </span>
                {!s.copying_restricted && filterFor(s)}
                {extra.map((r) => (
                  <div key={r.id} className="media-extra">
                    <span>
                      {r.label}
                      {r.enabled ? "" : " · Disabled"}
                    </span>
                    {filterFor(s, r)}
                  </div>
                ))}
              </div>
              <More label={"Actions for " + s.title}>
                <button
                  onClick={() => onNavigate("Delivery", { source: s.id })}
                >
                  View deliveries
                </button>
              </More>
            </article>
          ),
        )}
        {!shown.length && (
          <p className="subtle">
            <Icon name="Sources" />
            {!rows.length
              ? "No sources yet. Connect a channel to see its route."
              : "No matching sources."}{" "}
            {rows.length ? (
              <button
                onClick={() => {
                  setFilter("All");
                  setSearch("");
                }}
              >
                Clear filters
              </button>
            ) : (
              <button onClick={() => onNavigate("Sources")}>
                Source channels
              </button>
            )}
          </p>
        )}
      </div>
    </div>
  );
}
