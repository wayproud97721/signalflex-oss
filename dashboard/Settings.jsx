import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useEffect, useState } from "react";
import More from "./More.jsx";
import { PageAction } from "./WorkspaceKit.jsx";
import Setup from "./Setup.jsx";
import Routing from "./Routing.jsx";
import DailySummary from "./DailySummary.jsx";
import StorageCleanup from "./StorageCleanup.jsx";
import { request } from "./api.js";
export default function Settings({
  token,
  onNavigate,
  principal,
  focusSection,
  botOnly = false,
}) {
  const [tab, T] = useState("setup"),
    [botVersion, BV] = useState(0),
    [operationsVersion, OV] = useState(0);
  if (botOnly) {
    return principal?.role === "owner" ? (
      <Setup
        key="delivery-bot"
        botOnly
        token={token}
        principal={principal}
        onNavigate={onNavigate}
      />
    ) : null;
  }
  return (
    <>
      <div
        className="settings-tabs"
        role="tablist"
        aria-label="Settings sections"
      >
        <button
          role="tab"
          aria-selected={tab === "setup"}
          onClick={() => T("setup")}
        >
          Telegram setup
        </button>
        {principal?.role === "owner" && (
          <button
            role="tab"
            aria-selected={tab === "routing"}
            onClick={() => T("routing")}
          >
            Destinations & sources
          </button>
        )}
        {principal?.role === "owner" && (
          <button
            role="tab"
            aria-selected={tab === "operations"}
            onClick={() => T("operations")}
          >
            Notifications & recovery
          </button>
        )}
        {principal?.role === "owner" && (
          <button
            role="tab"
            aria-selected={tab === "data"}
            onClick={() => T("data")}
          >
            Storage & cleanup
          </button>
        )}
      </div>
      <div hidden={tab !== "setup"}>
        <Setup
          active={tab === "setup"}
          focusSection={focusSection}
          token={token}
          onNavigate={onNavigate}
          principal={principal}
        />
      </div>
      {principal?.role === "owner" && tab === "operations" && (
        <>
          <BotManagement
            token={token}
            version={botVersion}
            onMutation={() => OV((v) => v + 1)}
          />
          <DailySummary token={token} />
          <Operations
            token={token}
            version={operationsVersion}
            onMutation={() => BV((v) => v + 1)}
          />
        </>
      )}
      {principal?.role === "owner" && tab === "routing" && (
        <Routing token={token} onNavigate={onNavigate} />
      )}{" "}
      {principal?.role === "owner" && tab === "data" && (
        <StorageCleanup token={token} />
      )}
    </>
  );
}
function Operations({ token, version, onMutation }) {
  const [data, S] = useState(null),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false);
  function accept(value) {
    S({
      ...value,
      policy: {
        edit_reconciliation_window_hours: 24,
        edit_reconciliation_interval_seconds: 30,
        delay_threshold_seconds: 30,
        chatter_cleanup_minutes: 360,
        ...value.policy,
      },
      telegram: { ...value.telegram, bot_token: "" },
      email: { ...value.email, password: "" },
      heartbeat: { ...value.heartbeat, url: "" },
    });
  }
  useEffect(() => {
    let active = true;
    S(null);
    E("");
    request(token, "operational-settings")
      .then((value) => {
        if (active) accept(value);
      })
      .catch((e) => {
        if (active) E(e.message);
      });
    return () => {
      active = false;
    };
  }, [token, version]);
  async function probe(path, message) {
    B(true);
    E("");
    N("");
    try {
      await request(token, path, "POST");
      N(message);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  function change(section, key, value) {
    S((old) => ({ ...old, [section]: { ...old[section], [key]: value } }));
    N("");
  }
  async function save(event) {
    event.preventDefault();
    B(true);
    E("");
    N("");
    try {
      const { telegram: t, email: e, heartbeat: h, policy: p } = data;
      await request(token, "operational-settings", "PUT", {
        telegram: {
          enabled: t.enabled,
          chat_id: t.chat_id,
          bot_token: t.bot_token,
        },
        email: {
          enabled: e.enabled,
          host: e.host,
          port: Number(e.port),
          username: e.username,
          password: e.password,
          from_address: e.from_address,
        },
        heartbeat: { enabled: h.enabled, url: h.url },
        policy: {
          retry_limit: Number(p.retry_limit),
          recovery_interval_seconds: Number(p.recovery_interval_seconds),
          backlog_threshold_seconds: Number(p.backlog_threshold_seconds),
          delay_threshold_seconds: Number(p.delay_threshold_seconds ?? 30),
          edit_reconciliation_window_hours: Number(
            p.edit_reconciliation_window_hours ?? 24,
          ),
          edit_reconciliation_interval_seconds: Number(
            p.edit_reconciliation_interval_seconds ?? 30,
          ),
          chatter_cleanup_minutes: Number(p.chatter_cleanup_minutes ?? 360),
        },
      });
      accept(await request(token, "operational-settings"));
      onMutation();
      N(
        "Operational settings saved. Notification delivery is confirmed separately in operational alerts.",
      );
    } catch (e) {
      E(e.message);
    } finally {
      S((old) =>
        old
          ? {
              ...old,
              telegram: { ...old.telegram, bot_token: "" },
              email: { ...old.email, password: "" },
              heartbeat: { ...old.heartbeat, url: "" },
            }
          : old,
      );
      B(false);
    }
  }
  function field(section, key, title, type = "text", props = {}) {
    return (
      <label>
        {title}
        <input
          type={type}
          value={data[section][key] ?? ""}
          onChange={(e) => change(section, key, e.target.value)}
          {...props}
        />
      </label>
    );
  }
  function toggle(section, title) {
    return (
      <label className="settings-switch">
        <input
          type="checkbox"
          checked={!!data[section].enabled}
          onChange={(e) => change(section, "enabled", e.target.checked)}
        />
        <span>{title}</span>
      </label>
    );
  }
  return (
    <div className="operational-settings setup-operations" aria-busy={busy}>
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      {!data ? (
        error ? (
          <div className="empty">
            Settings could not be loaded. Reopen this tab to retry.
          </div>
        ) : (
          <Skeleton>Loading operational settings…</Skeleton>
        )
      ) : (
        <form onSubmit={save}>
          <fieldset disabled={busy}>
            <section className="settings-policy">
              <div className="policy-row">
                <div className="section-heading">
                  <div>
                    <h2>Telegram alerts</h2>
                    <p>
                      Send operational alerts through your own bot. Message
                      bodies are not included.
                    </p>
                  </div>
                </div>
                {toggle("telegram", "Enable Telegram notifications")}
                <div className="settings-fields">
                  {field("telegram", "chat_id", "Destination chat ID", "text", {
                    required: data.telegram.enabled,
                    placeholder: "Private chat or group ID",
                  })}
                  {field("telegram", "bot_token", "Bot token", "password", {
                    autoComplete: "new-password",
                    required:
                      data.telegram.enabled && !data.telegram.token_configured,
                    placeholder: data.telegram.token_configured
                      ? "Saved securely · leave blank to keep"
                      : "Enter bot token",
                  })}
                </div>
              </div>
              <div className="policy-row">
                <div className="section-heading">
                  <div>
                    <h2>Email alerts</h2>
                    <p>
                      Critical alerts and recovery go to the owner via SMTP over
                      TLS.
                    </p>
                  </div>
                </div>
                {toggle("email", "Enable email notifications")}
                <div className="settings-fields">
                  {field("email", "host", "SMTP host", "text", {
                    required: data.email.enabled,
                    placeholder: "smtp.example.com",
                  })}
                  {field("email", "port", "TLS port", "number", {
                    required: true,
                    min: 1,
                    max: 65535,
                  })}
                  {field("email", "username", "SMTP username", "text", {
                    required: data.email.enabled,
                    autoComplete: "off",
                  })}
                  {field("email", "password", "SMTP password", "password", {
                    autoComplete: "new-password",
                    required:
                      data.email.enabled && !data.email.password_configured,
                    placeholder: data.email.password_configured
                      ? "Saved securely · leave blank to keep"
                      : "Enter SMTP password",
                  })}
                  {field(
                    "email",
                    "from_address",
                    "Sender email address",
                    "email",
                    { required: data.email.enabled },
                  )}
                </div>
                <div className="button-row">
                  <button
                    type="button"
                    disabled={busy || !data.email.password_configured}
                    onClick={() =>
                      probe(
                        "operational/email/test",
                        "Test email sent to " +
                          (data.email.recipient || "the owner email") +
                          ".",
                      )
                    }
                  >
                    Send test email
                  </button>
                </div>
              </div>
              <div className="policy-row">
                <div className="section-heading">
                  <div>
                    <h2>External heartbeat</h2>
                    <p>
                      Notify an independent uptime monitor while SignalFlex is
                      healthy.
                    </p>
                  </div>
                </div>
                {toggle("heartbeat", "Enable heartbeat")}
                {field("heartbeat", "url", "HTTPS heartbeat URL", "password", {
                  autoComplete: "new-password",
                  required:
                    data.heartbeat.enabled && !data.heartbeat.url_configured,
                  placeholder: data.heartbeat.url_configured
                    ? "Saved securely · leave blank to keep"
                    : "https://your-monitor.example/…",
                })}
                <div className="button-row">
                  <button
                    type="button"
                    disabled={busy || !data.heartbeat.url_configured}
                    onClick={() =>
                      probe(
                        "operational/heartbeat/test",
                        "Test ping reached the monitor.",
                      )
                    }
                  >
                    Send test ping
                  </button>
                </div>
              </div>
              <div className="policy-row">
                <div className="section-heading">
                  <div>
                    <h2>Retry & recovery policy</h2>
                    <p>
                      Uncertain deliveries require manual review regardless of
                      retry limits.
                    </p>
                  </div>
                </div>
                <div className="settings-fields">
                  {field(
                    "policy",
                    "edit_reconciliation_window_hours",
                    "Edit reconciliation window · hours",
                    "number",
                    { required: true, min: 1, max: 168, step: 1 },
                  )}
                  {field(
                    "policy",
                    "edit_reconciliation_interval_seconds",
                    "Edit reconciliation interval · seconds",
                    "number",
                    { required: true, min: 5, max: 3600, step: 1 },
                  )}
                  {field(
                    "policy",
                    "retry_limit",
                    "Maximum retry attempts",
                    "number",
                    { required: true, min: 1, max: 50, step: 1 },
                  )}
                  {field(
                    "policy",
                    "recovery_interval_seconds",
                    "Recovery interval · seconds",
                    "number",
                    { required: true, min: 2, max: 300, step: 1 },
                  )}
                  {field(
                    "policy",
                    "backlog_threshold_seconds",
                    "Backlog alert threshold · seconds",
                    "number",
                    { required: true, min: 30, max: 3600, step: 1 },
                  )}
                  {field(
                    "policy",
                    "delay_threshold_seconds",
                    "Slow delivery alert · seconds (p95, last 10 min)",
                    "number",
                    { required: true, min: 5, max: 3600, step: 1 },
                  )}
                  {field(
                    "policy",
                    "chatter_cleanup_minutes",
                    "Main group cleanup age · minutes (0 = off, max 1440)",
                    "number",
                    { required: true, min: 0, max: 1440, step: 1 },
                  )}
                </div>
              </div>
            </section>
            <div className="settings-save">
              <span className="subtle">
                Blank secret fields preserve saved values. Disable a channel to
                stop its notifications.
              </span>
              <button className="primary" disabled={busy}>
                {busy ? "Saving…" : "Save operational settings"}
              </button>
            </div>
          </fieldset>
        </form>
      )}
    </div>
  );
}

function BotManagement({ token, version, onMutation }) {
  const [bot, S] = useState(null),
    [name, N] = useState(""),
    [busy, B] = useState(false),
    [error, E] = useState(""),
    [notice, M] = useState("");
  useEffect(() => {
    let active = true;
    S(null);
    E("");
    request(token, "operational/bot")
      .then((value) => {
        if (active) S(value);
      })
      .catch((e) => {
        if (active) E(e.message);
      });
    return () => {
      active = false;
    };
  }, [token, version]);
  const [chats, CH] = useState(null);
  async function findChat() {
    B(true);
    E("");
    M("");
    try {
      CH((await request(token, "operational/bot/find-chat", "POST")).chats);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  async function useChat(id) {
    B(true);
    E("");
    M("");
    try {
      await request(token, "operational-settings", "PUT", {
        telegram: { enabled: true, chat_id: id },
      });
      CH(null);
      onMutation();
      S(await request(token, "operational/bot"));
      M(
        "Alert chat saved and Telegram alerts turned on. Press Send test alert to check.",
      );
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  async function act(method, path = "", body) {
    B(true);
    E("");
    M("");
    try {
      const result = await request(
        token,
        "operational/bot" + path,
        method,
        body,
      );
      if (method === "PATCH" || method === "DELETE") onMutation();
      if (result.sent) M("Test notification sent.");
      else {
        S(
          method === "DELETE"
            ? await request(token, "operational/bot")
            : result,
        );
        N(result.name ?? "");
        M(
          method === "DELETE"
            ? "Bot disconnected. Operational settings refreshed."
            : "Bot identity verified.",
        );
      }
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  return (
    <section className="alert-bot-settings" aria-busy={busy}>
      <h2>Alert bot identity</h2>
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      <p>
        {bot?.verified
          ? `${bot.name} (@${bot.username ?? "no username"}) · ID ${bot.id}`
          : bot?.configured
            ? "Token configured; identity not yet verified."
            : "No saved bot token. Save one in Telegram alerts below."}
      </p>
      <PageAction>
        <More label="Alert bot actions">
          <button
            disabled={busy || !bot?.configured}
            onClick={() => act("POST", "/verify")}
          >
            Verify saved bot
          </button>
          <button
            disabled={busy || !bot?.configured || !bot?.chat_configured}
            onClick={() => {
              if (
                window.confirm(
                  "Send a test notification to the configured alert chat now?",
                )
              )
                act("POST", "/test");
            }}
          >
            Send test alert
          </button>
          <button disabled={busy || !bot?.configured} onClick={findChat}>
            Find my chat ID
          </button>
          <button
            disabled={busy || !bot?.configured}
            onClick={() => {
              if (
                window.confirm(
                  "Remove saved bot token and alert chat, and disable Telegram notifications?",
                )
              )
                act("DELETE");
            }}
          >
            Disconnect bot
          </button>
        </More>
      </PageAction>
      {chats &&
        (chats.length ? (
          <div className="button-row">
            <span className="subtle">
              Tap your name to use it as the alert chat:
            </span>
            {chats.map((c) => (
              <button key={c.id} disabled={busy} onClick={() => useChat(c.id)}>
                {c.name || "Chat"}
                {c.username ? " @" + c.username : ""} · {c.id}
              </button>
            ))}
          </div>
        ) : (
          <p className="subtle">
            No private message found. Open your alert bot in Telegram, press
            Start or send “hi”, then press Find my chat ID again.
          </p>
        ))}
      <details>
        <summary>Edit alert bot name</summary>
        <form
          onSubmit={(e) => {
            e.preventDefault();
            if (window.confirm("Change this Telegram bot’s display name?"))
              act("PATCH", "", { name });
          }}
        >
          <label>
            Bot display name
            <input
              required
              minLength="1"
              maxLength="64"
              value={name}
              onChange={(e) => N(e.target.value)}
            />
          </label>
          <button disabled={busy || !bot?.configured}>Save bot name</button>
        </form>
      </details>
    </section>
  );
}
