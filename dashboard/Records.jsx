import { actionSummary, alertContext } from "./activity.mjs";
import { Feedback, Skeleton } from "./Feedback.jsx";
import { canReconcile } from "./ui-model.mjs";
import MessageRecords from "./MessageRecords.jsx";
import { AdminList, Badge, Properties } from "./AdminList.jsx";
import { PageAction, PageMeta } from "./WorkspaceKit.jsx";
import { Popup } from "./RecordFilters.jsx";
import React, { useState, useEffect } from "react";
import { request, time, seconds, label } from "./api.js";
import Icon from "./Icons.jsx";
import ClearHistory from "./ClearHistory.jsx";
function details(value) {
  if (typeof value === "string") {
    try {
      return JSON.parse(value);
    } catch {
      return { details: value };
    }
  }
  return value ?? {};
}
export default function Records(props) {
  return ["History", "Delivery"].includes(props.page) ? (
    <MessageRecords {...props} />
  ) : (
    <OperationalRecords {...props} />
  );
}
function OperationalRecords({ page, token, principal }) {
  const [events, SE] = useState(null),
    [eventsError, EE] = useState(""),
    [eventBefore, EB] = useState(null),
    [eventPrevious, EP] = useState([]),
    [eventsUpdated, EU] = useState(null);

  const owner = canReconcile(principal?.role);
  const [clearing, CL] = useState(false);
  const [rows, S] = useState(null),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [refresh, R] = useState(0);
  useEffect(() => {
    if (page !== "Recovery") return;
    let active = true;
    const controller = new AbortController();
    SE(null);
    EE("");
    async function load() {
      try {
        const value = await request(
          token,
          "recovery/events" + (eventBefore ? "?before=" + eventBefore : ""),
          "GET",
          undefined,
          controller.signal,
        );
        if (active) {
          SE(value);
          EU(new Date());
          EE("");
        }
      } catch (e) {
        if (active && e.name !== "AbortError") EE(e.message);
      }
    }
    load();
    const timer = setInterval(load, 15000);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [page, token, eventBefore, refresh]);
  const endpoint = page.toLowerCase();
  useEffect(() => {
    let active = true;
    const controller = new AbortController();
    S(null);
    async function load() {
      try {
        const data = await request(
          token,
          endpoint,
          "GET",
          undefined,
          controller.signal,
        );
        if (active) {
          S(data);
          U(new Date());
          E("");
        }
      } catch (e) {
        if (active && e.name !== "AbortError") E(e.message);
      }
    }
    load();
    const timer = setInterval(load, 10000);
    return () => {
      active = false;
      controller.abort();
      clearInterval(timer);
    };
  }, [endpoint, token, refresh]);
  async function act(path, body, message) {
    B(true);
    E("");
    N("");
    try {
      await request(token, path, "POST", body);
      N(message);
      R((v) => v + 1);
    } catch (e) {
      if (
        page === "Recovery" &&
        e.status === 404 &&
        e.message === "Account not found"
      ) {
        E(
          "This checkpoint belongs to an unavailable account. If it was archived, ask the workspace owner to restore it before scanning.",
        );
      } else E(e.message);
    } finally {
      B(false);
    }
  }

  const [history, H] = useState(false);
  const [updated, U] = useState(null);
  const scan = (r) => (
    <button
      disabled={busy}
      onClick={() =>
        act(
          "recovery/" + encodeURIComponent(r.label),
          undefined,
          "Recovery scan requested for " + r.label + ".",
        )
      }
    >
      Scan now
    </button>
  );
  const resolve = (r) =>
    !r.resolved_at && (
      <button
        disabled={busy}
        onClick={() =>
          act(
            "alerts/" + r.id + "/resolve",
            undefined,
            "Alert marked as resolved.",
          )
        }
      >
        Mark resolved
      </button>
    );
  const checkpoint = (r) =>
    r.scan_phase ? label(r.scan_phase) : "State unavailable";
  const recovered = (r) =>
    r.recovered_count == null ? "Count not tracked" : r.recovered_count;
  const alertName = (r) => r.title ?? label(r.kind);
  const context = (r) => alertContext(r, details(r.details));
  const alertStatus = (r) => (r.resolved_at ? "Resolved" : "Open");
  return (
    <section>
      <PageMeta>
        Dhaka time · Updated {time(history ? eventsUpdated : updated)} ·{" "}
        {history ? "Every 15 s" : "Every 10 s"}
        {page !== "Recovery" || history ? " · Latest 100" : ""}
      </PageMeta>
      {page === "Audit" && owner && (
        <PageAction>
          <Popup small caption="&#8943;" label="Audit actions">
            {(close) => (
              <button
                disabled={busy}
                onClick={() => {
                  close();
                  N("");
                  CL(true);
                }}
              >
                Clear history
              </button>
            )}
          </Popup>
        </PageAction>
      )}
      {page === "Alerts" && owner && (
        <AlertChannels
          token={token}
          busy={busy}
          onResolveAll={() => {
            if (window.confirm("Mark every open alert as resolved?"))
              act(
                "alerts/resolve-all",
                undefined,
                "All open alerts marked as resolved.",
              );
          }}
        />
      )}
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}

      {page === "Recovery" ? (
        <>
          <div className="admin-inline">
            <button aria-pressed={!history} onClick={() => H(false)}>
              Checkpoints
            </button>
            <button aria-pressed={history} onClick={() => H(true)}>
              Recovery history
            </button>
          </div>
          {history ? (
            <>
              {eventsError && <Feedback error>{eventsError}</Feedback>}
              <AdminList
                key="events"
                title="Recovery history"
                rows={events}
                loadError={eventsError}
                columns={[
                  "Account",
                  "Source",
                  "Outcome",
                  "Started",
                  "Finished",
                  "Recovered",
                ]}
                widths="1fr 1fr 110px 135px 135px 78px"
                search={(r) => [r.label, r.title, r.error_type].join(" ")}
                status={(r) => label(r.phase)}
                secondary={(r) => r.title}
                date={(r) => r.started_at}
                empty="No recovery events recorded"
                cells={(r) => [
                  r.label,
                  r.title,
                  <Badge tone={r.error_type ? "bad" : ""}>
                    {label(r.phase)}
                  </Badge>,
                  time(r.started_at),
                  time(r.finished_at),
                  recovered(r),
                ]}
                detail={(r) => (
                  <Properties
                    items={[
                      ["Account", r.label],
                      ["Source", r.title],
                      ["Outcome", label(r.phase)],
                      ["Error", r.error_type && label(r.error_type)],
                      ["Started", time(r.started_at)],
                      ["Finished", time(r.finished_at)],
                      ["Checkpoint before", r.checkpoint_before],
                      ["Checkpoint after", r.checkpoint_after],
                      ["Recovered messages", recovered(r)],
                    ]}
                  />
                )}
              />
              <div className="pagination">
                <button
                  disabled={eventPrevious.length === 0}
                  onClick={() => {
                    EB(eventPrevious.at(-1));
                    EP(eventPrevious.slice(0, -1));
                  }}
                >
                  Newer events
                </button>
                <span>
                  {eventBefore
                    ? "Older recovery events"
                    : "Latest recovery events"}
                </span>
                <button
                  disabled={!events || events.length < 100}
                  onClick={() => {
                    EP([...eventPrevious, eventBefore].slice(-100));
                    EB(events.at(-1).id);
                  }}
                >
                  Older events
                </button>
              </div>
            </>
          ) : (
            <AdminList
              key="checkpoints"
              title="Checkpoints"
              rows={rows}
              loadError={error}
              columns={[
                "Account",
                "Source",
                "Message",
                "State",
                "Updated",
                "Recovered",
              ]}
              widths="1fr 1fr 90px 118px 135px 88px"
              keyOf={(r) =>
                JSON.stringify([
                  r.label,
                  r.source_peer ?? r.telegram_peer_id,
                  r.title,
                ])
              }
              search={(r) =>
                [r.label, r.title, r.source_peer, r.telegram_peer_id].join(" ")
              }
              status={checkpoint}
              date={(r) => r.updated_at}
              secondary={(r) => r.title}
              empty="No checkpoints yet"
              cells={(r) => [
                r.label,
                r.title,
                "#" + r.last_message_id,
                <Badge tone={r.error_type ? "bad" : ""}>{checkpoint(r)}</Badge>,
                time(r.updated_at),
                recovered(r),
              ]}
              menu={scan}
              detail={(r, close) => (
                <>
                  <Properties
                    items={[
                      ["Account", r.label],
                      ["Source", r.title],
                      ["Peer", r.source_peer ?? r.telegram_peer_id],
                      ["Message", r.last_message_id],
                      ["State", checkpoint(r)],
                      ["Error", r.error_type && label(r.error_type)],
                      ["Retry after", seconds(r.retry_after_seconds)],
                      ["Checkpoint updated", time(r.updated_at)],
                      ["Last recovery", time(r.last_recovery_at)],
                      ["Recovered", recovered(r)],
                      ...(r.progress_known === false
                        ? [["Progress", "Completion percentage unavailable"]]
                        : []),
                    ]}
                  />
                  <div onClick={close}>{scan(r)}</div>
                </>
              )}
            />
          )}
        </>
      ) : page === "Audit" ? (
        <AdminList
          title="Audit"
          rows={rows}
          loadError={error}
          columns={["Time", "Actor", "Action"]}
          widths="145px 1fr 2fr"
          search={(r) => [r.actor, r.action, actionSummary(r.action)].join(" ")}
          status={(r) => r.actor}
          filterLabel="Actor"
          date={(r) => r.created_at}
          empty="No activity recorded"
          cells={(r) => [time(r.created_at), r.actor, actionSummary(r.action)]}
          detail={(r) => (
            <Properties
              items={[
                ["Time", time(r.created_at)],
                ["Actor", r.actor],
                ["Action", actionSummary(r.action)],
                ["Raw action", r.action],
              ]}
            />
          )}
        />
      ) : (
        <AdminList
          title="Alerts"
          rows={rows}
          loadError={error}
          columns={["Alert", "Source", "Reason", "Severity", "Status", "Created"]}
          widths="1.2fr 1fr 1.6fr 78px 78px 140px"
          search={(r) =>
            [r.id, alertName(r), context(r).source, context(r).reason, JSON.stringify(r.details)].join(" ")
          }
          status={alertStatus}
          options={["Open", "Resolved"]}
          secondary={(r) => r.severity}
          secondaryLabel="Severity"
          date={(r) => r.created_at}
          empty="No alerts to review"
          cells={(r) => [
            alertName(r),
            context(r).source,
            context(r).reason,
            <Badge
              tone={
                r.severity === "critical"
                  ? "bad"
                  : r.severity === "warning"
                    ? "warn"
                    : ""
              }
            >
              {r.severity ?? "info"}
            </Badge>,
            alertStatus(r),
            time(r.created_at),
          ]}
          menu={resolve}
          detail={(r, close) => (
            <>
              <Properties
                items={[
                  ["Alert", alertName(r)],
                  ["Source", context(r).source],
                  ["ID", r.id],
                  ["Severity", r.severity],
                  ["Created", time(r.created_at)],
                  ["Resolved", time(r.resolved_at)],
                  ...Object.entries(details(r.details)).map(([k, v]) => [
                    label(k),
                    typeof v === "object" ? JSON.stringify(v) : String(v),
                  ]),
                ]}
              />
              <div onClick={close}>{resolve(r)}</div>
            </>
          )}
        />
      )}
      {clearing && (
        <ClearHistory
          token={token}
          onClose={() => CL(false)}
          onCleared={(message) => {
            CL(false);
            N(message);
            R((v) => v + 1);
          }}
        />
      )}
    </section>
  );
}

function AlertChannels({ token, busy, onResolveAll }) {
  const [data, S] = useState(null),
    [error, E] = useState("");
  useEffect(() => {
    let active = true;
    const load = () =>
      request(token, "alerts/channels")
        .then((v) => {
          if (active) {
            S(v);
            E("");
          }
        })
        .catch((e) => {
          if (active) E(e.message);
        });
    load();
    const timer = setInterval(load, 30000);
    return () => {
      active = false;
      clearInterval(timer);
    };
  }, [token, busy]);
  if (error) return <Feedback error>{error}</Feedback>;
  if (!data) return null;
  const card = (name, c, detail) => {
    const state = !c.enabled
      ? ["Off", "neutral"]
      : c.failing > 0 || c.last_error
        ? ["Failing", "danger"]
        : ["Working", "success"];
    return (
      <details key={name}>
        <summary>
          {name}{" "}
          <Badge
            tone={
              state[1] === "success"
                ? "good"
                : state[1] === "danger"
                  ? "bad"
                  : ""
            }
          >
            {state[0]}
          </Badge>
        </summary>
        <small>{detail}</small>
      </details>
    );
  };
  const hb = data.heartbeat;
  return (
    <div className="admin-channels">
      {card(
        "Telegram",
        data.telegram,
        data.telegram.enabled
          ? (data.telegram.last_sent_at
              ? "Last sent " + time(data.telegram.last_sent_at)
              : "Nothing sent yet") +
              (data.telegram.pending
                ? " · " + data.telegram.pending + " waiting"
                : "") +
              (data.telegram.last_error
                ? " · " + label(data.telegram.last_error)
                : "")
          : "Set up in Settings → Notifications & recovery",
      )}
      {card(
        "Email",
        data.email,
        data.email.enabled
          ? (data.email.last_sent_at
              ? "Last sent " + time(data.email.last_sent_at)
              : "Nothing sent yet") +
              " · critical only" +
              (data.email.last_error
                ? " · " + label(data.email.last_error)
                : "")
          : "Set up in Settings → Notifications & recovery",
      )}
      {card(
        "External monitor",
        { enabled: hb.enabled, failing: 0, last_error: hb.last_error },
        hb.enabled
          ? (hb.last_ok_at
              ? "Last ping " + time(hb.last_ok_at)
              : "No ping yet") + " · alerts even if the server is down"
          : "Add a Healthchecks.io ping URL in Settings",
      )}
      <div className="button-row">
        <span className="subtle">
          {data.open} open {data.open === 1 ? "alert" : "alerts"}
        </span>
        <button disabled={busy || !data.open} onClick={onResolveAll}>
          Resolve all open
        </button>
      </div>
    </div>
  );
}
