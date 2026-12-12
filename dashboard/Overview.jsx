import React, { useEffect, useState } from "react";
import { Feedback, Skeleton } from "./Feedback.jsx";
import { actionSummary } from "./activity.mjs";
import { Properties } from "./AdminList.jsx";
import { PageMeta, Drawer } from "./WorkspaceKit.jsx";
import ClearHistory from "./ClearHistory.jsx";
import Icon from "./Icons.jsx";
import More from "./More.jsx";
import { time, seconds, label, request } from "./api.js";

const axis = new Intl.NumberFormat("en-US", {
  notation: "compact",
  maximumFractionDigits: 1,
});
const count = (n) => (n == null ? "—" : Number(n).toLocaleString("en-US"));
const percent = (n) => (n == null ? "—" : Number(n.toFixed(1)) + "%");
const dhakaClock = new Intl.DateTimeFormat("en-GB", {
  timeZone: "Asia/Dhaka",
  hour: "2-digit",
  minute: "2-digit",
  hourCycle: "h23",
});
const sentence = (action) => actionSummary(action).replaceAll(".", " ");
const series = ["messages", "deliveries"];

export function change(current, prior, suffix = "") {
  if (
    !Number.isFinite(current) ||
    !Number.isFinite(prior) ||
    (!suffix && prior === 0)
  )
    return null;
  const delta = Number(
    (suffix ? current - prior : (current / prior - 1) * 100).toFixed(1),
  );
  return (delta > 0 ? "+" : "") + delta + (suffix || "%");
}

function line(values, limit) {
  return values
    .map((value, index) =>
      [(100 * index) / (values.length - 1), 100 - (100 * value) / limit].join(
        ",",
      ),
    )
    .join(" ");
}

function Spark({ values }) {
  if (
    !values ||
    values.length < 3 ||
    values.some((v) => v == null) ||
    values.filter((n) => n > 0).length < 3
  )
    return null;
  return (
    <svg
      viewBox="-2 -6 104 112"
      className="kpi-spark"
      aria-hidden="true"
      preserveAspectRatio="none"
    >
      <polyline
        points={line(values, Math.max(...values))}
        vectorEffect="non-scaling-stroke"
        fill="none"
        stroke="currentColor"
        strokeWidth="2"
      />
    </svg>
  );
}

function Traffic({ metrics, onNavigate }) {
  const [week, setWeek] = useState(false);
  const [point, select] = useState(null);
  const rows = week ? metrics?.daily : metrics?.hourly;
  const high = Math.max(
    0,
    ...(rows ?? []).flatMap((r) => series.map((k) => r[k])),
  );
  const step = Math.max(1, Math.ceil(high / 4));
  const ticks = week ? [0, 1, 2, 3, 4, 5, 6] : [0, 6, 12, 18, 23];
  const active = rows?.[point];
  return (
    <section className="kpi-traffic">
      <div className="kpi-head">
        <h2>
          <button className="kpi-link" onClick={() => onNavigate("History")}>
            Message traffic <Icon name="Arrow" size={15} />
          </button>
        </h2>
        <div className="kpi-range" role="group" aria-label="Chart period">
          {["24 hours", "7 days"].map((text, i) => (
            <button
              key={text}
              aria-pressed={Boolean(i) === week}
              onClick={() => {
                select(null);
                setWeek(Boolean(i));
              }}
            >
              {text}
            </button>
          ))}
        </div>
      </div>
      {!metrics ? (
        <Skeleton>Loading traffic…</Skeleton>
      ) : metrics.error ? (
        <p role="status">Traffic data unavailable.</p>
      ) : !high ? (
        <p className="subtle">No messages or deliveries in this period.</p>
      ) : (
        <>
          <div className="kpi-legend">
            {series.map((k) => (
              <span key={k}>
                {k === "messages" ? "Messages" : "Deliveries"}{" "}
                <b>{count(rows.reduce((n, r) => n + r[k], 0))}</b>
              </span>
            ))}
          </div>
          <div className="kpi-chart" onPointerLeave={() => select(null)}>
            {[4, 3, 2, 1, 0].map((n) => (
              <div
                key={n}
                className="kpi-gridline"
                style={{ top: (4 - n) * 25 + "%" }}
              >
                <span>{axis.format(step * n)}</span>
              </div>
            ))}
            <svg
              viewBox="0 0 100 100"
              preserveAspectRatio="none"
              aria-hidden="true"
            >
              <defs>
                <linearGradient id="traffic-fill" x2="0" y2="1">
                  <stop stopColor="currentColor" stopOpacity=".17" />
                  <stop offset="1" stopColor="currentColor" stopOpacity=".01" />
                </linearGradient>
              </defs>
              {series.map((k) => {
                const points = line(
                  rows.map((r) => r[k]),
                  step * 4,
                );
                return (
                  <g key={k}>
                    {k === "messages" && (
                      <polygon
                        fill="url(#traffic-fill)"
                        points={"0,100 " + points + " 100,100"}
                      />
                    )}
                    <polyline
                      points={points}
                      fill="none"
                      vectorEffect="non-scaling-stroke"
                      strokeLinejoin="round"
                      strokeWidth="2.5"
                      strokeDasharray={k === "deliveries" ? "6 4" : undefined}
                      stroke={
                        k === "deliveries" ? "var(--ink)" : "currentColor"
                      }
                    />
                  </g>
                );
              })}
            </svg>
            {rows.map((r, i) => (
              <button
                key={i}
                tabIndex={i === (point ?? 0) ? 0 : -1}
                onKeyDown={(e) => {
                  if (e.key === "Escape") {
                    select(null);
                    return;
                  }
                  if (
                    !["ArrowLeft", "ArrowRight", "Home", "End"].includes(e.key)
                  )
                    return;
                  e.preventDefault();
                  const next =
                    e.key === "Home"
                      ? 0
                      : e.key === "End"
                        ? rows.length - 1
                        : i + (e.key === "ArrowLeft" ? -1 : 1);
                  e.currentTarget.parentElement
                    .querySelectorAll(".kpi-target")
                    [next]?.focus();
                }}
                className="kpi-target"
                style={{
                  left: (i * 100) / (rows.length - 1) + "%",
                  width: 100 / (rows.length - 1) + "%",
                }}
                aria-label={
                  r.label +
                  ", " +
                  r.messages +
                  " messages, " +
                  r.deliveries +
                  " deliveries"
                }
                onPointerEnter={() => select(i)}
                onFocus={() => select(i)}
                onBlur={() => select(null)}
                onClick={() => select(i)}
              />
            ))}
            {ticks.map((i, index) => (
              <span
                key={i}
                className={index % 2 ? "kpi-tick kpi-minor" : "kpi-tick"}
                style={{ left: (100 * i) / (rows.length - 1) + "%" }}
              >
                {rows[i]?.label}
              </span>
            ))}
            {active && (
              <span
                className="kpi-tooltip"
                style={{
                  left:
                    "clamp(64px," +
                    (100 * point) / (rows.length - 1) +
                    "%,100% - 64px)",
                }}
              >
                {active.label}
                <br />
                {count(active.messages)} messages
                <br />
                {count(active.deliveries)} deliveries
              </span>
            )}
          </div>
        </>
      )}
    </section>
  );
}

export default function Overview({
  data,
  updated,
  error,
  onNavigate,
  token,
  owner,
  onRefresh,
  revision,
}) {
  const [showAll, setShowAll] = useState(false);
  const [activity, setActivity] = useState(null);
  const [clearing, setClearing] = useState(false);
  const [notice, setNotice] = useState("");
  const [metrics, setMetrics] = useState(null);
  useEffect(() => {
    if (!owner) return;
    const controller = new AbortController();
    let running = false;
    async function load() {
      if (running) return;
      running = true;
      try {
        const next = await request(
          token,
          "overview/metrics",
          "GET",
          undefined,
          controller.signal,
        );
        if (!controller.signal.aborted) setMetrics(next);
      } catch (e) {
        if (!controller.signal.aborted) setMetrics({ error: true });
      } finally {
        running = false;
      }
    }
    load();
    const timer = setInterval(load, 60000);
    return () => {
      controller.abort();
      clearInterval(timer);
    };
  }, [token, owner, revision]);
  if (!data && !error)
    return (
      <section>
        <Skeleton>Loading overview…</Skeleton>
      </section>
    );
  if (!data)
    return (
      <section>
        <h2>Overview unavailable</h2>
        <button onClick={onRefresh}>Try again</button>
      </section>
    );
  const states = data.deliveries ?? {};
  const total = Object.values(states).reduce((n, v) => n + Number(v), 0);
  const stats = [
    [
      "Messages today",
      count(data.today_messages),
      "Since midnight",
      "History",
      change(metrics?.daily?.at(-1)?.messages, metrics?.yesterday),
      metrics?.daily?.map((r) => r.messages),
    ],
    [
      "Delivery success",
      percent(metrics?.rate),
      "Completed outcomes · 24h",
      "Delivery",
      change(metrics?.rate, metrics?.prior_rate, " pp"),
      metrics?.daily?.map((r) => r.rate),
    ],
    [
      "P95 delivery time",
      seconds(data.latency?.p95),
      "95th percentile · 24h",
      "Delivery",
      change(data.latency?.p95, metrics?.prior_p95, "s"),
      metrics?.daily?.map((r) => r.p95),
    ],
    [
      "Open alerts",
      count(data.unresolved_alerts),
      data.unresolved_alerts == null
        ? "Checking"
        : data.unresolved_alerts
          ? "Needs attention"
          : "No open incidents",
      "Alerts",
    ],
  ];
  const edits = data.edit_counts;
  const sum = (...keys) =>
    edits ? keys.reduce((n, k) => n + Number(edits[k] ?? 0), 0) : null;
  const bot = data.bot;
  const uptime = data.uptime_seconds;
  const link = (title, page) => (
    <h2>
      <button className="kpi-link" onClick={() => onNavigate(page)}>
        {title}
        <Icon name="Arrow" size={15} />
      </button>
    </h2>
  );
  const details = (items) => (
    <dl className="kpi-list">
      {items.map(([k, v, page]) => (
        <div key={k}>
          <dt>{k}</dt>
          <dd>
            {page ? (
              <button className="kpi-detail" onClick={() => onNavigate(page)}>
                {v}
              </button>
            ) : (
              v
            )}
          </dd>
        </div>
      ))}
    </dl>
  );
  return (
    <div className="overview-home">
      {updated && <PageMeta>Updated {dhakaClock.format(updated)} · Dhaka</PageMeta>}
      {metrics?.error && (
        <Feedback error>
          Trend data unavailable. Retrying in one minute.
        </Feedback>
      )}
      <div className="kpi-row">
        {stats.map(([name, value, note, page, diff, values], i) => (
          <button
            className="kpi-tile"
            key={name}
            title={
              i === 0
                ? "Since midnight compared with the same time yesterday in Dhaka"
                : i === 2
                  ? "95th percentile over the past 24 hours compared with the preceding 24 hours"
                  : undefined
            }
            onClick={() => onNavigate(page)}
          >
            <span className="kpi-label">
              {name}
              <i>
                <Icon name={i === 2 ? "Recovery" : page} size={18} />
              </i>
            </span>
            <span className="kpi-value">
              <strong>{value}</strong>
              <Spark values={values} />
            </span>
            <small
              title={
                i === 1
                  ? "Confirmed deliveries among attempted outcomes for messages captured in the last 24 hours. Excludes pending, sending and skipped."
                  : undefined
              }
            >
              {diff != null ? (
                <>
                  <b>{diff}</b> vs yesterday
                </>
              ) : (
                note
              )}
            </small>
          </button>
        ))}
      </div>
      <div className="kpi-main">
        <Traffic metrics={metrics} onNavigate={onNavigate} />
        <section className="kpi-pipeline">
          {link("Delivery pipeline", "Delivery")}
          <small>{count(total)} total deliveries</small>
          <div className="kpi-bars">
            {[
              "pending",
              "sending",
              "delivered",
              "uncertain",
              "failed",
              "incomplete",
              "skipped",
            ]
              .filter((s, i) => i < 5 || states[s] > 0)
              .map((s) => (
                <div key={s} className={"kpi-bar kpi-" + s}>
                  <span>{label(s)}</span>
                  <i>
                    <b
                      style={{
                        width: total
                          ? ((states[s] ?? 0) / total) * 100 + "%"
                          : "0%",
                      }}
                    />
                  </i>
                  <strong>{count(states[s] ?? 0)}</strong>
                </div>
              ))}
          </div>
        </section>
      </div>
      <div className="kpi-info">
        <section>
          {link("Delivery latency", "Delivery")}
          {details([
            ["95th percentile", seconds(data.latency?.p95)],
            ["Average", seconds(data.latency?.average)],
            ["Median", seconds(data.latency?.p50)],
          ])}
          <small>Posted to delivered · 24h · Target p95 &lt; 60s</small>
        </section>
        <section>
          {link("Media & revisions", "Edits")}
          {details([
            [
              "Media delivered",
              count(data.media_counts?.delivered ?? 0),
              "Delivery",
            ],
            ["Edits synced", count(edits?.synced ?? 0)],
            ["Edits pending", count(sum("pending", "sending"))],
            ["For review", count(sum("failed", "uncertain", "incomplete"))],
          ])}
        </section>
        <section>
          {link("System health", "Infrastructure")}
          {details([
            [
              "Delivery bot",
              bot?.configured
                ? bot.username
                  ? "@" + bot.username
                  : bot.name || "Configured"
                : "Not configured",
              "Bot",
            ],
            ["Accounts", count(data.enabled_accounts) + " enabled", "Accounts"],
            [
              "Forwarding",
              data.runtime === "configuration_ready"
                ? "Paused"
                : label(data.runtime),
              "Settings",
            ],
          ])}
        </section>
      </div>
      <div className="kpi-last">
        <section>
          {link("Most active sources", "Sources")}
          <small>
            {count(data.enabled_sources)} enabled · Messages captured in 24
            hours
          </small>
          {metrics?.sources?.length ? (
            <ol className="kpi-sources">
              {metrics.sources.map((s, i) => (
                <li key={i}>
                  <span>{s.title}</span>
                  <b>{count(s.messages)}</b>
                </li>
              ))}
            </ol>
          ) : (
            <p className="subtle">
              {metrics?.error
                ? "Source totals unavailable."
                : metrics
                  ? "No recent messages."
                  : "Checking activity…"}
            </p>
          )}
          {owner && (
            <button
              className="kpi-detail"
              onClick={() => onNavigate("Destinations")}
            >
              View source routing
            </button>
          )}
        </section>
        <section>
          <div className="kpi-head">
            {link("Recent activity", "Audit")}
            {owner && (
              <More label="Activity actions">
                <button
                  className="danger"
                  onClick={() => {
                    setNotice("");
                    setClearing(true);
                  }}
                >
                  Clear history
                </button>
              </More>
            )}
          </div>
          {notice && <Feedback>{notice}</Feedback>}
          {data.activity?.length ? (
            <ul className="activity-lines">
              {data.activity
                .slice(0, showAll ? undefined : 5)
                .map((item, i) => (
                  <li key={item.id ?? i}>
                    <button
                      className="activity-action"
                      title={sentence(item.action)}
                      onClick={() => setActivity(item)}
                    >
                      {sentence(item.action)}
                    </button>
                    <span>{item.actor ?? "Workspace"}</span>
                    <small>{time(item.created_at ?? item.date)}</small>
                  </li>
                ))}
            </ul>
          ) : (
            <p className="subtle">No recent activity.</p>
          )}
          {data.activity?.length > 5 && (
            <button
              className="kpi-detail"
              aria-expanded={showAll}
              onClick={() => setShowAll(!showAll)}
            >
              {showAll ? "Show fewer events" : "Show all recent events"}
            </button>
          )}
        </section>
      </div>
      <small>
        Runtime uptime{" "}
        {uptime != null
          ? Math.floor(uptime / 3600) +
            "h " +
            Math.floor((uptime % 3600) / 60) +
            "m"
          : "—"}{" "}
        · {count(data.messages)} captured messages
      </small>
      {activity && (
        <Drawer title="Activity details" onClose={() => setActivity(null)}>
          <Properties
            items={[
              ["Action", sentence(activity.action)],
              ["Time", time(activity.created_at ?? activity.date)],
              ["Actor", activity.actor ?? "Workspace"],
              ["Raw action", activity.action],
            ]}
          />
        </Drawer>
      )}
      {clearing && (
        <ClearHistory
          token={token}
          onClose={() => setClearing(false)}
          onCleared={(message) => {
            setClearing(false);
            setNotice(message);
            onRefresh?.();
          }}
        />
      )}
    </div>
  );
}
