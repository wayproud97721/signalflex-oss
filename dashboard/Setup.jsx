import PasswordField from "./PasswordField.jsx";
import { Feedback, Skeleton } from "./Feedback.jsx";
import "./settings-stepper.css";
import { PageMeta } from "./WorkspaceKit.jsx";
import Modal from "./Modal.jsx";

import React, { useEffect, useState } from "react";

import {
  accountLabelPattern,
  loginCodeInstruction,
  loginRetrySeconds,
  canResendLogin,
} from "./ui-model.mjs";

import { request, label } from "./api.js";
import Icon from "./Icons.jsx";
import DeliveryBotActions from "./DeliveryBotActions.jsx";

export function destinationPayload(account, dialog, topics, thread) {
  if (!dialog?.is_group) throw Error("Select an accessible private group.");

  const topic = dialog.is_forum
    ? topics.find((t) => String(t.id) === String(thread))
    : null;

  if (dialog.is_forum && !topic)
    throw Error("Load topics and select the Signals topic.");

  return {
    account_id: Number(account),
    peer_id: String(dialog.peer_id),
    thread_id: topic ? Number(topic.id) : null,
  };
}

export function FreshStartConfirmation({ busy, onCancel, onConfirm }) {
  return (
    <Modal
      title="Prepare a new-signals-only start?"
      busy={busy}
      onClose={onCancel}
    >
      <p>
        Old queued signals and history are preserved, but will not be replayed.
        The cutoff applies when you separately enable forwarding, at the next
        whole second; signals in that boundary second may be excluded.
      </p>
      <p>
        This preparation does not start forwarding. Normal resume without
        preparation continues checkpoint recovery.
      </p>
      <button disabled={busy} onClick={onCancel}>
        Cancel
      </button>
      <button disabled={busy} onClick={onConfirm}>
        Confirm new-signals-only preparation
      </button>
    </Modal>
  );
}

function Hint({ children }) {
  return (
    <span className="setup-tip" role="note" tabIndex={0} aria-label={children}>
      i<span aria-hidden="true">{children}</span>
    </span>
  );
}

function Step({
  id,
  title,
  done,
  active,
  onToggle,
  children,
  summary,
  disabled,
  botOnly,
}) {
  if (botOnly) {
    return id === "bot" ? (
      <div className="step-body" id="setup-bot" style={{ padding: 0 }}>
        {children}
      </div>
    ) : null;
  }
  const expanded = active === id;
  return (
    <div id={"setup-" + id} className="setup-step">
      <h2>
        <button
          type="button"
          disabled={disabled}
          className="step-toggle"
          aria-expanded={expanded}
          aria-controls={"panel-" + id}
          onClick={() => onToggle(expanded ? "" : id)}
        >
          <span
            className={done ? "step-marker complete" : "step-marker"}
            aria-label={done ? "Complete" : "Incomplete"}
          >
            {done ? "✓" : "○"}
          </span>
          <span>{title}</span>
          <span className="step-note">{summary}</span>
          <span className="step-edit">
            {expanded ? "Close" : done ? "Edit" : "Set up"}
          </span>
        </button>
      </h2>
      <div id={"panel-" + id} hidden={!expanded} className="step-body">
        {children}
      </div>
    </div>
  );
}

export default function Setup({
  token,
  onNavigate,
  principal,
  focusSection,
  active = true,
  botOnly = false,
}) {
  const [open, setOpen] = useState(focusSection || null),
    [showToken, setShowToken] = useState(false);
  const [codeDelivery, CD] = useState(null),
    [now, NOW] = useState(Date.now());

  useEffect(() => {
    if (!codeDelivery) return;
    const timer = setInterval(() => NOW(Date.now()), 1000);
    return () => clearInterval(timer);
  }, [codeDelivery]);

  const owner = principal?.role === "owner";

  const [fresh, FS] = useState({ prepared: false }),
    [freshConfirm, FC] = useState(false);

  const [initialRead, setInitialRead] = useState(false),
    [settings, S] = useState({}),
    [accounts, A] = useState([]),
    [account, I] = useState(""),
    [dialogs, D] = useState([]),
    [selected, Q] = useState(""),
    [search, H] = useState(""),
    [folder, F] = useState(""),
    [channelsOnly, CO] = useState(false),
    [loaded, LD] = useState(false),
    [loading, G] = useState(true),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [step, T] = useState("phone");

  const [topics, TOP] = useState([]),
    [thread, TH] = useState(""),
    [topicsLoaded, TL] = useState(false);

  useEffect(() => {
    TOP([]);
    TH("");
    TL(false);
  }, [account, selected]);

  const [deliveryBot, DB] = useState(null),
    [botToken, BT] = useState(""),
    [removeBot, RB] = useState(false),
    [replaceBot, CB] = useState(false);

  const [apiId, AI] = useState(""),
    [apiHash, AH] = useState(""),
    [phone, P] = useState(""),
    [code, C] = useState(""),
    [password, W] = useState(""),
    [newLabel, L] = useState("");

  const api = (path, method = "GET", body) =>
    request(token, path, method, body);

  async function refresh() {
    const [s, a, b, f] = await Promise.all([
      owner ? api("settings") : Promise.resolve({}),
      botOnly ? [] : api("accounts"),
      owner ? api("setup/delivery-bot") : Promise.resolve(null),
      owner && !botOnly ? api("setup/fresh-start") : { prepared: false },
    ]);
    setInitialRead(true);
    S(s);
    A(a);
    DB(b);
    FS(f);
    I((current) =>
      current && a.some((item) => String(item.id) === current)
        ? current
        : a.length
          ? String(a[0].id)
          : "",
    );
  }

  async function act(fn) {
    if (busy) return;
    B(true);
    E("");
    N("");
    try {
      if (fn) await fn();
      await refresh();
    } catch (e) {
      E(e.message);
      if (
        (e.status === 409 || e.status === 429) &&
        /expired|start again|restart login/i.test(e.message)
      ) {
        T("phone");
        C("");
        W("");
      }
    } finally {
      B(false);
    }
  }

  useEffect(() => {
    let active = true;
    refresh()
      .catch((e) => {
        if (active) E(e.message);
      })
      .finally(() => {
        if (active) G(false);
      });
    return () => {
      active = false;
    };
  }, [token, owner, botOnly]);

  async function checkLogin() {
    const state = await api("accounts/" + account + "/login/status");
    if (state.status !== "pending") {
      T("phone");
      CD(null);
      C("");
      W("");
      N(
        "No active login remains on the server. It expired, was cancelled, or the service restarted. No code was requested.",
      );
      return;
    }
    CD({
      ...state,
      retryDeadline: Date.now() + state.resend_after * 1000,
      expiresDeadline: Date.now() + state.expires_in * 1000,
    });
    NOW(Date.now());
    T(state.stage === "password" ? "password" : "code");
    N(
      "Server login active: " +
        state.age_seconds +
        " seconds old; " +
        state.expires_in +
        " seconds remaining. Delivery: " +
        label(state.delivery_method) +
        ". " +
        (state.can_resend
          ? "Telegram offers " +
            label(state.next_delivery_method) +
            " after the cooldown."
          : "Telegram offers no supported alternative delivery method.") +
        " No new code was requested.",
    );
  }
  async function resend() {
    try {
      const sent = await api("accounts/" + account + "/login/resend", "POST");
      CD((previous) => ({
        ...sent,
        retryDeadline:
          Date.now() + Math.max(0, Number(sent.resend_after) || 0) * 1000,
        expiresDeadline: Math.min(
          previous.expiresDeadline,
          Date.now() + Number(sent.expires_in ?? 0) * 1000,
        ),
      }));
      NOW(Date.now());
      C("");
      N(
        "Resend requested through Telegram. Follow the updated delivery instructions; the login expiry has not been extended.",
      );
    } catch (e) {
      if (e.status === 429) {
        CD((previous) => ({
          ...previous,
          retryDeadline:
            Date.now() + Math.max(1, Number(e.retryAfter) || 60) * 1000,
        }));
        NOW(Date.now());
      }
      throw e;
    }
  }

  async function finish() {
    try {
      const r = await api(
        "accounts/" + account + "/login/finish",
        "POST",
        step === "password" ? { password } : { code },
      );
      if (r.status === "password_required") {
        T("password");
        N("Telegram requires your two-step verification password.");
      } else {
        T("phone");
        setOpen(null);
        N(
          "Account authorized. Load its channels below to choose sources and a destination.",
        );
      }
    } finally {
      C("");
      W("");
    }
  }

  function changeAccount(value) {
    if (step !== "phone" || busy) return;
    I(value);
    D([]);
    Q("");
    H("");
    LD(false);
    P("");
    E("");
    N("");
  }

  const current = accounts.find((a) => String(a.id) === account),
    holder = !!current && current.owner_user_id === principal?.id,
    pending = step !== "phone",
    authorized = accounts.filter((a) => a.authorized).length;

  const folders = [
    ...new Map(
      dialogs.flatMap((d) => d.folders ?? []).map((f) => [String(f.id), f]),
    ).values(),
  ];

  const filtered = dialogs.filter(
    (d) =>
      (!folder || (d.folders ?? []).some((f) => String(f.id) === folder)) &&
      (!channelsOnly || (d.is_channel && !d.is_group)) &&
      (d.title + " " + d.peer_id)
        .toLowerCase()
        .includes(search.trim().toLowerCase()),
  );

  const selectedDialog = dialogs.find((d) => String(d.peer_id) === selected);

  const steps = [
    ["api", settings.api_configured],
    ["accounts", authorized > 0],
    ["bot", deliveryBot?.configured],
    ["sources", settings.destination_configured],
  ];
  const expanded = pending
    ? "accounts"
    : (open ?? (owner ? steps.find(([, done]) => !done)?.[0] : "accounts"));
  const toggle = (id) => {
    setOpen(id);
    N("");
    AH("");
    P("");
    BT("");
    CB(false);
    RB(false);
    setShowToken(false);
  };
  const props = {
    botOnly,
    active: expanded,
    onToggle: toggle,
    disabled: busy || pending,
  };
  useEffect(() => {
    if (!loading && focusSection && active) {
      setOpen(focusSection);
      document
        .getElementById("setup-" + focusSection)
        ?.scrollIntoView({ block: "nearest" });
    }
  }, [focusSection, loading, active]);
  if (loading) return <Skeleton>Loading Telegram setup…</Skeleton>;
  if (!initialRead || (botOnly && !deliveryBot)) {
    return (
      <div aria-busy={busy}>
        {error && <Feedback error>{error}</Feedback>}
        <button disabled={busy} onClick={() => act()}>
          Retry
        </button>
      </div>
    );
  }
  return (
    <div className="setup-page setup-flow" aria-busy={busy}>
      {owner && active && !botOnly && (
        <PageMeta>
          {steps.filter(([, done]) => done).length} of {steps.length} setup
          steps complete
        </PageMeta>
      )}
      {!owner && (
        <p className="subtle">
          Your workspace owner manages shared credentials, destinations and
          forwarding.
        </p>
      )}
      <div className="setup-feedback" aria-live="polite">
        {error && <Feedback error>{error}</Feedback>}
        {notice && <Feedback>{notice}</Feedback>}
        {busy && (
          <p className="setup-working">
            <span className="loading-indicator" /> Checking Telegram…
          </p>
        )}
      </div>
      <section
        className="setup-steps"
        aria-label={botOnly ? "Delivery bot" : "Telegram setup"}
      >
        {owner && (
          <Step
            {...props}
            id="api"
            title="API credentials"
            done={settings.api_configured}
            summary={settings.api_configured ? "Saved" : "Required"}
          >
            <form
              onSubmit={(e) => {
                e.preventDefault();
                act(async () => {
                  try {
                    await api("setup/telegram-api", "PUT", {
                      api_id: Number(apiId),
                      api_hash: apiHash,
                    });
                    AI("");
                    setOpen(null);
                    N(
                      "API credentials saved securely. Continue with account login.",
                    );
                  } finally {
                    AH("");
                  }
                });
              }}
            >
              <fieldset
                disabled={
                  busy || loading || pending || settings.telegram_enabled
                }
              >
                <div className="form-grid">
                  <label htmlFor="telegram-api-id">
                    API ID
                    <input
                      id="telegram-api-id"
                      required
                      type="number"
                      min="1"
                      inputMode="numeric"
                      value={apiId}
                      onChange={(e) => AI(e.target.value)}
                      placeholder="Your application ID"
                    />
                  </label>
                  <label htmlFor="telegram-api-hash">
                    API hash{" "}
                    <Hint>
                      Shared by connected accounts. Credentials are encrypted
                      and never shown again.
                    </Hint>
                    <PasswordField
                      id="telegram-api-hash"
                      required
                      field="API hash"
                      minLength="32"
                      maxLength="32"
                      pattern="[0-9a-fA-F]{32}"
                      autoComplete="off"
                      value={apiHash}
                      onChange={(e) => AH(e.target.value)}
                      placeholder="32-character application hash"
                    />
                  </label>
                </div>
                <button className="primary">Save credentials</button>
              </fieldset>
            </form>
            {(pending || settings.telegram_enabled) && (
              <p className="subtle">
                Pause forwarding and finish or cancel the active login before
                replacing credentials.
              </p>
            )}
          </Step>
        )}
        <Step
          {...props}
          id="accounts"
          title="Telegram accounts"
          done={authorized > 0}
          summary={authorized + " authorized"}
        >
          <details
            className="add-config setup-add"
            open={accounts.length === 0}
          >
            <summary>
              <span>+ Add another Telegram account</span>
            </summary>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                act(async () => {
                  const a = await api("accounts", "POST", {
                    label: newLabel.trim(),
                  });
                  I(String(a.id));
                  L("");
                  D([]);
                  Q("");
                  H("");
                  LD(false);
                  N(
                    "Account label created. Enter its phone number below to authorize it.",
                  );
                });
              }}
            >
              <fieldset disabled={busy || loading || pending}>
                <label htmlFor="new-account-label">
                  Account label
                  <input
                    id="new-account-label"
                    required
                    pattern={accountLabelPattern}
                    maxLength="64"
                    title="1–64 letters, numbers, underscores or hyphens; no spaces"
                    value={newLabel}
                    onChange={(e) => L(e.target.value)}
                    placeholder="e.g. personal"
                  />
                </label>
                <button>Create account & continue</button>
              </fieldset>
            </form>
          </details>

          <label htmlFor="setup-account">
            Choose an account
            <select
              id="setup-account"
              value={account}
              disabled={busy || loading || pending || accounts.length === 0}
              onChange={(e) => changeAccount(e.target.value)}
            >
              {accounts.length === 0 && (
                <option value="">Create an account label first</option>
              )}
              {accounts.map((a) => (
                <option key={a.id} value={String(a.id)}>
                  {a.label} — {a.authorized ? "authorized" : "login required"}
                </option>
              ))}
            </select>
          </label>

          {pending && codeDelivery && (
            <div className="notice" role="status">
              <strong>Where to find your login code</strong>
              <p>{loginCodeInstruction(codeDelivery.delivery_method)}</p>
              {codeDelivery.next_delivery_method &&
                codeDelivery.next_delivery_method !== "unknown" && (
                  <p>
                    Telegram reports the next available method:{" "}
                    {label(codeDelivery.next_delivery_method)}. No automatic
                    resend is performed.
                  </p>
                )}
              {loginRetrySeconds(codeDelivery.retryDeadline, now) > 0 ? (
                <p>
                  Telegram retry cooldown:{" "}
                  {loginRetrySeconds(codeDelivery.retryDeadline, now)} seconds
                  remaining.
                </p>
              ) : (
                <p>
                  {codeDelivery.can_resend
                    ? "Use Resend code below to request Telegram’s supported next method. The original login expiry still applies."
                    : "Telegram has not offered a supported resend method. Check the reported delivery channel; do not repeatedly request codes."}
                </p>
              )}
            </div>
          )}
          <div
            className="login-progress"
            aria-label="Account connection progress"
          >
            <span className={step === "phone" ? "current" : ""}>
              1 · Phone number
            </span>
            <span className={step === "code" ? "current" : ""}>
              2 · Telegram code
            </span>
            <span className={step === "password" ? "current" : ""}>
              3 · Password, if required
            </span>
          </div>
          {pending && (
            <p className="login-step-note">
              <Icon name="Lock" size={14} /> Completing login for{" "}
              <strong>{current?.label ?? "selected account"}</strong>. Finish or
              cancel this login before switching accounts.
            </p>
          )}

          <button
            type="button"
            disabled={busy || loading || !account || !holder}
            onClick={() => act(checkLogin)}
          >
            Check pending login
          </button>
          {step === "phone" ? (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                act(async () => {
                  const sent = await api(
                    "accounts/" + account + "/login/start",
                    "POST",
                    { phone },
                  );
                  CD({
                    ...sent,
                    retryDeadline:
                      Date.now() +
                      Math.max(0, Number(sent.resend_after) || 0) * 1000,
                    expiresDeadline:
                      Date.now() + Number(sent.expires_in ?? 300) * 1000,
                  });
                  NOW(Date.now());
                  P("");
                  T("code");
                  N(
                    "Login requested. Follow the delivery instructions below. This login expires after five minutes.",
                  );
                });
              }}
            >
              <fieldset
                disabled={
                  busy ||
                  loading ||
                  !account ||
                  (owner && !settings.api_configured) ||
                  !holder
                }
              >
                <label htmlFor="telegram-phone">
                  Phone number{" "}
                  <Hint>
                    Include the country code without spaces or a leading local
                    zero. Look for the code inside Telegram or by SMS.
                  </Hint>
                  <input
                    id="telegram-phone"
                    required
                    type="tel"
                    pattern="\+[1-9][0-9]{6,14}"
                    autoComplete="off"
                    placeholder="+8801XXXXXXXXX"
                    value={phone}
                    onChange={(e) => P(e.target.value)}
                  />
                </label>
                <div className="button-row">
                  <button className="primary">
                    {current?.authorized
                      ? "Reconnect account"
                      : "Send login code"}
                  </button>
                  <button
                    type="button"
                    onClick={() =>
                      act(async () => {
                        await api(
                          "accounts/" + account + "/login/cancel",
                          "POST",
                        );
                        C("");
                        W("");
                        N(
                          "Any pending login for this account has been cancelled. You can request a new code.",
                        );
                      })
                    }
                  >
                    Reset pending login
                  </button>
                </div>
              </fieldset>
              {owner && !settings.api_configured && (
                <p className="subtle">
                  Save API credentials in step 1 to begin.
                </p>
              )}
            </form>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                act(finish);
              }}
            >
              <fieldset disabled={busy || loading}>
                {step === "password" ? (
                  <label htmlFor="telegram-password">
                    Telegram two-step verification password
                    <PasswordField
                      id="telegram-password"
                      required
                      field="password"
                      autoComplete="off"
                      value={password}
                      onChange={(e) => W(e.target.value)}
                    />
                  </label>
                ) : (
                  <label htmlFor="telegram-code">
                    Telegram login code
                    <input
                      id="telegram-code"
                      required
                      inputMode="numeric"
                      autoComplete="one-time-code"
                      value={code}
                      onChange={(e) => C(e.target.value)}
                      placeholder="Enter the code from Telegram"
                    />
                  </label>
                )}
                <div className="button-row">
                  <button className="primary">
                    {step === "password" ? "Verify password" : "Verify code"}
                  </button>
                  {step === "code" && codeDelivery?.can_resend && (
                    <button
                      type="button"
                      disabled={
                        busy || !canResendLogin(codeDelivery, step, now)
                      }
                      onClick={() => act(resend)}
                    >
                      Resend code
                      {loginRetrySeconds(codeDelivery.retryDeadline, now) > 0
                        ? " · " +
                          loginRetrySeconds(codeDelivery.retryDeadline, now) +
                          "s"
                        : ""}
                    </button>
                  )}
                  <button
                    type="button"
                    onClick={() =>
                      act(async () => {
                        await api(
                          "accounts/" + account + "/login/cancel",
                          "POST",
                        );
                        T("phone");
                        CD(null);
                        C("");
                        W("");
                        N("Login cancelled. You can choose another account.");
                      })
                    }
                  >
                    Back / cancel login
                  </button>
                </div>
              </fieldset>
            </form>
          )}

          <div className="button-row">
            {current?.authorized && (holder || owner) && (
              <button
                disabled={busy || pending}
                onClick={() => {
                  if (
                    window.confirm(
                      "Disconnect this account and remove its saved session? If this account was used for destination discovery, the saved destination may also be cleared. Forwarding must be paused.",
                    )
                  )
                    act(async () => {
                      await api("accounts/" + account + "/disconnect", "POST");
                      D([]);
                      LD(false);
                      N("Account disconnected. Saved session removed.");
                    });
                }}
              >
                Disconnect account
              </button>
            )}
          </div>
          {!holder && current && (
            <p className="subtle">
              Only this account’s holder can authorize or reconnect its Telegram
              session.
            </p>
          )}

          <div className="setup-card-footer">
            <p className="subtle">
              Login codes and 2FA passwords are not stored.
            </p>
            {onNavigate && (
              <button
                className="text-button"
                disabled={busy || pending}
                onClick={() => onNavigate("Accounts")}
              >
                Manage account activation <Icon name="Arrow" />
              </button>
            )}
          </div>
        </Step>
        {owner && (
          <Step
            {...props}
            id="bot"
            title="Delivery bot"
            done={deliveryBot?.configured}
            summary={
              expanded === "bot"
                ? ""
                : deliveryBot?.configured
                  ? deliveryBot.name || "Configured"
                  : "Required"
            }
          >
            <DeliveryBotActions
              key={deliveryBot?.id ?? "none"}
              token={token}
              bot={deliveryBot}
              configured={!!deliveryBot?.configured}
              onChanged={refresh}
              locked={busy || pending || settings.telegram_enabled}
              onReplace={() => {
                setShowToken(true);
                RB(false);
              }}
              onRemove={() => {
                setShowToken(false);
                CB(false);
                BT("");
                RB(true);
              }}
            />
            {(!deliveryBot?.configured || showToken) && (
              <>
                <form
                  onSubmit={(e) => {
                    e.preventDefault();
                    if (deliveryBot?.configured && !replaceBot) {
                      CB(true);
                      return;
                    }
                    act(async () => {
                      try {
                        await api("setup/delivery-bot", "PUT", {
                          token: botToken,
                        });
                        setShowToken(false);
                        setOpen(null);
                        N(
                          "Delivery bot verified and saved. Select the destination again to validate its access.",
                        );
                      } catch (error) {
                        if (
                          error.status === 422 &&
                          error.message === "Invalid request fields"
                        ) {
                          throw new Error(
                            "Invalid delivery bot token. Paste the complete token from BotFather, including the colon.",
                          );
                        }
                        throw error;
                      } finally {
                        BT("");
                        CB(false);
                      }
                    });
                  }}
                >
                  <fieldset
                    disabled={
                      busy || loading || pending || settings.telegram_enabled
                    }
                  >
                    <label htmlFor="delivery-bot-token">
                      {deliveryBot?.configured
                        ? "Replace delivery bot token"
                        : "Delivery bot token"}
                      <PasswordField
                        id="delivery-bot-token"
                        required
                        field="bot token"
                        autoComplete="new-password"
                        value={botToken}
                        onChange={(e) => {
                          BT(e.target.value);
                          CB(false);
                        }}
                        placeholder="Paste the complete token from BotFather"
                      />
                    </label>
                    <button className="primary">
                      {replaceBot
                        ? "Confirm replacement and verify"
                        : deliveryBot?.configured
                          ? "Review bot replacement"
                          : "Verify and save delivery bot"}
                    </button>
                    {replaceBot && (
                      <div className="notice" role="alert">
                        <p>
                          Replacing this bot clears the destination and
                          preserves unsent jobs in a review-required state. Jobs
                          are not deleted. Sent history remains. Restoring an
                          eligible job requires pausing forwarding and
                          reselecting its original destination; it cannot be
                          replayed to a new group. You must select and validate
                          the destination again.
                        </p>
                        <button
                          type="button"
                          onClick={() => {
                            CB(false);
                            BT("");
                          }}
                        >
                          Cancel replacement
                        </button>
                      </div>
                    )}
                  </fieldset>
                </form>
                {showToken && !replaceBot && (
                  <button
                    onClick={() => {
                      BT("");
                      setShowToken(false);
                    }}
                  >
                    Cancel
                  </button>
                )}
              </>
            )}
            {settings.telegram_enabled && (
              <small>Pause forwarding to replace or disconnect this bot.</small>
            )}
            {botOnly && onNavigate && !removeBot && !showToken && (
              <button
                type="button"
                disabled={busy}
                onClick={() =>
                  onNavigate(
                    "Settings",
                    settings.telegram_enabled ? "" : "sources",
                  )
                }
              >
                {settings.telegram_enabled
                  ? "Forwarding settings"
                  : "Manage main destination"}{" "}
                <Icon name="Arrow" />
              </button>
            )}
            {removeBot && (
              <div
                className="notice"
                role="alertdialog"
                aria-label="Disconnect delivery bot"
              >
                <strong>Disconnect the destination delivery bot?</strong>
                <p>
                  This clears the destination and preserves unsent jobs in a
                  review-required state. Jobs are not deleted. Sent history
                  remains. Restoring an eligible job requires pausing forwarding
                  and reselecting its original destination; it cannot be
                  replayed to a new group. Configure a bot and validate its
                  group access again before delivery can run.
                </p>
                <div className="button-row">
                  <button
                    disabled={busy || settings.telegram_enabled}
                    onClick={() =>
                      act(async () => {
                        await api("setup/delivery-bot", "DELETE");
                        RB(false);
                        BT("");
                        N(
                          "Delivery bot disconnected. Configure a bot before enabling forwarding.",
                        );
                      })
                    }
                  >
                    Confirm disconnect
                  </button>
                  <button disabled={busy} onClick={() => RB(false)}>
                    Cancel
                  </button>
                </div>
              </div>
            )}
          </Step>
        )}
        <Step
          {...props}
          id="sources"
          title={owner ? "Sources & destination" : "Sources"}
          done={owner && settings.destination_configured}
          summary={
            owner && settings.destination_configured
              ? "Main group saved"
              : current?.label
          }
        >
          <label>
            Discovery account
            <select
              value={account}
              disabled={busy || pending || !accounts.length}
              onChange={(e) => changeAccount(e.target.value)}
            >
              {accounts.map((a) => (
                <option key={a.id} value={String(a.id)}>
                  {a.label}
                </option>
              ))}
            </select>
          </label>
          <fieldset disabled={busy || loading || pending}>
            <button
              disabled={!current?.authorized}
              onClick={() =>
                act(async () => {
                  const result = await api("accounts/" + account + "/dialogs");
                  D(result);
                  Q("");
                  H("");
                  LD(true);
                  N(result.length + " channels and groups loaded.");
                })
              }
            >
              <Icon name="Refresh" />{" "}
              {loaded ? "Refresh channels" : "Load account channels"}
            </button>
            {!current?.authorized && (
              <p className="subtle">
                Authorize the selected account before loading its channels.
              </p>
            )}

            {loaded && (
              <>
                <label>
                  Telegram folder
                  <select
                    value={folder}
                    onChange={(e) => {
                      F(e.target.value);
                      Q("");
                    }}
                  >
                    <option value="">All accessible folders</option>
                    {folders.map((f) => (
                      <option key={f.id} value={String(f.id)}>
                        {f.title}
                      </option>
                    ))}
                  </select>
                </label>
                <label>
                  <input
                    type="checkbox"
                    checked={channelsOnly}
                    onChange={(e) => {
                      CO(e.target.checked);
                      Q("");
                    }}
                  />{" "}
                  Channels only (exclude groups)
                </label>
                <div className="channel-search">
                  <label htmlFor="channel-search">
                    Search channels and groups
                    <input
                      id="channel-search"
                      type="search"
                      placeholder="Search by name or peer ID"
                      value={search}
                      onChange={(e) => {
                        H(e.target.value);
                        Q("");
                      }}
                    />
                  </label>
                  <span aria-live="polite">
                    {filtered.length} of {dialogs.length} channels
                  </span>
                </div>
                <label htmlFor="setup-channel">
                  Channel or group
                  <select
                    id="setup-channel"
                    value={selected}
                    onChange={(e) => Q(e.target.value)}
                  >
                    <option value="">Choose a channel or group</option>
                    {filtered.map((d) => (
                      <option key={d.peer_id} value={String(d.peer_id)}>
                        {d.title}
                        {d.restricted ? " · copying restricted" : ""}
                      </option>
                    ))}
                  </select>
                </label>
                {filtered.length === 0 && (
                  <p className="subtle">
                    {dialogs.length
                      ? "No channels match your search."
                      : "This account has no available channels or groups."}
                  </p>
                )}

                {selectedDialog && (
                  <div className="selected-channel">
                    <Icon name="Sources" />
                    <div>
                      <strong>{selectedDialog.title}</strong>
                      <small>{selectedDialog.peer_id}</small>
                    </div>
                    {selectedDialog.restricted && (
                      <span className="pill warning">Copying restricted</span>
                    )}
                  </div>
                )}

                <div className="channel-actions">
                  <div>
                    <h3>Collect from this source</h3>
                    <p>Enable it under Sources when ready.</p>
                    <button
                      disabled={!selected}
                      onClick={() =>
                        act(async () => {
                          if (!selectedDialog)
                            throw Error(
                              "Choose an accessible channel or group.",
                            );
                          const existing = await api("sources");
                          let source = existing.find(
                            (s) =>
                              String(s.peer_id ?? s.telegram_peer_id) ===
                              selected,
                          );
                          if (!source)
                            source = await api("sources", "POST", {
                              title: selectedDialog.title,
                              peer_id: selected,
                              account_id: Number(account),
                            });
                          await api(
                            "accounts/" + account + "/sources/" + source.id,
                            "PUT",
                          );
                          N(
                            selectedDialog.restricted
                              ? "Source metadata saved. Copying is restricted; collection and forwarding remain disabled."
                              : "Source mapped. Enable the account and source in their management pages before forwarding.",
                          );
                        })
                      }
                    >
                      Save source mapping
                    </button>
                  </div>
                  {owner && (
                    <div>
                      <h3>
                        Private group{" "}
                        <Hint>
                          Choose Signals in the existing private group. Closed
                          topics need a bot administrator with topic management
                          permission. Verify member posting permissions
                          separately.
                        </Hint>
                      </h3>
                      {selectedDialog?.is_forum && (
                        <div>
                          <button
                            type="button"
                            onClick={() =>
                              act(async () => {
                                const items = await api(
                                  "accounts/" +
                                    account +
                                    "/topics?peer_id=" +
                                    encodeURIComponent(selected),
                                );
                                TOP(items);
                                TH("");
                                TL(true);
                                N(
                                  items.length +
                                    " topics loaded. Select Signals explicitly.",
                                );
                              })
                            }
                          >
                            Load group topics
                          </button>
                          <label>
                            Destination topic
                            <select
                              value={thread}
                              onChange={(e) => TH(e.target.value)}
                            >
                              <option value="">Choose Signals topic</option>
                              {topics.map((t) => (
                                <option key={t.id} value={String(t.id)}>
                                  {t.title}
                                  {t.closed
                                    ? " · Closed (admin bot required)"
                                    : ""}
                                </option>
                              ))}
                            </select>
                          </label>
                          {topicsLoaded && !topics.length && (
                            <p className="subtle">
                              No accessible topics returned. Check this
                              account’s group access and forum setup.
                            </p>
                          )}
                        </div>
                      )}
                      {selectedDialog && !selectedDialog.is_forum && (
                        <p className="subtle">
                          This group does not report forum topics. Signals topic
                          routing requires an existing forum-enabled group.
                        </p>
                      )}
                      <button
                        disabled={
                          !selectedDialog?.is_group ||
                          settings.telegram_enabled ||
                          !deliveryBot?.configured ||
                          (selectedDialog?.is_forum &&
                            !topics.some((t) => String(t.id) === thread))
                        }
                        onClick={() =>
                          act(async () => {
                            await api(
                              "setup/destination",
                              "PUT",
                              destinationPayload(
                                account,
                                selectedDialog,
                                topics,
                                thread,
                              ),
                            );
                            setOpen(null);
                            N(
                              "Private destination route saved and delivery bot access validated.",
                            );
                          })
                        }
                      >
                        Set as destination
                      </button>
                      {settings.telegram_enabled && (
                        <small>
                          Pause forwarding before changing its destination.
                        </small>
                      )}
                    </div>
                  )}
                </div>
              </>
            )}
          </fieldset>
          <div className="setup-card-footer">
            <p className="subtle">
              Destination peer:{" "}
              <strong>
                {owner
                  ? (settings.destination ?? "Not selected") +
                    (settings.destination_thread_id
                      ? " · Topic #" + settings.destination_thread_id
                      : "")
                  : "Managed by owner"}
              </strong>
            </p>
            {owner && settings.destination_configured && (
              <button
                disabled={busy || pending}
                onClick={() => {
                  if (
                    window.confirm(
                      "Clear the destination? Forwarding must be paused.",
                    )
                  )
                    act(async () => {
                      await api("setup/destination", "DELETE");
                      N("Destination cleared.");
                    });
                }}
              >
                Clear destination
              </button>
            )}
            {onNavigate && (
              <button
                className="text-button"
                disabled={busy || pending}
                onClick={() => onNavigate("Sources")}
              >
                Manage selected sources <Icon name="Arrow" />
              </button>
            )}
          </div>
        </Step>
      </section>
      {owner && !botOnly && (
        <section className="forward-switch">
          <div>
            <h2>
              Forwarding{" "}
              <Hint>
                Resume recovers missed messages. Starting with new signals sets
                a cutoff after confirmation. Accounts, active sources and bot
                permissions are checked before delivery starts.
              </Hint>
            </h2>
            <small>
              {label(settings.runtime ?? "loading")} ·{" "}
              {settings.telegram_enabled
                ? "Enabled"
                : fresh.prepared
                  ? "Paused · New signals only prepared"
                  : "Paused"}
            </small>
          </div>
          <div className="button-row">
            <button
              role="switch"
              aria-label="Forwarding"
              aria-checked={!!settings.telegram_enabled}
              className={
                !settings.telegram_enabled && !expanded ? "primary" : ""
              }
              disabled={
                busy ||
                loading ||
                (!settings.telegram_enabled &&
                  (pending ||
                    !settings.destination_configured ||
                    !settings.api_configured ||
                    !deliveryBot?.configured ||
                    authorized === 0))
              }
              onClick={() =>
                act(async () => {
                  await api("setup/activation", "PUT", {
                    enabled: !settings.telegram_enabled,
                  });
                  N(
                    settings.telegram_enabled
                      ? "Forwarding paused."
                      : "Forwarding enabled. Check Overview for actual connection and delivery health.",
                  );
                })
              }
            >
              <span className="switch-track" aria-hidden="true" />
              {settings.telegram_enabled
                ? "Pause forwarding"
                : fresh.prepared
                  ? "Enable new signals only"
                  : "Resume"}
            </button>
            {!settings.telegram_enabled && (
              <button
                disabled={
                  busy ||
                  loading ||
                  pending ||
                  fresh.prepared ||
                  !settings.destination_configured ||
                  !settings.api_configured ||
                  !deliveryBot?.configured ||
                  authorized === 0
                }
                onClick={() => FC(true)}
              >
                Start with new signals only
              </button>
            )}
          </div>
          {freshConfirm && (
            <FreshStartConfirmation
              busy={busy}
              onCancel={() => FC(false)}
              onConfirm={() =>
                act(async () => {
                  await api("setup/fresh-start", "POST", { confirm: true });
                  FC(false);
                  N(
                    "New-signals-only start prepared. Forwarding remains paused; enable separately when ready.",
                  );
                })
              }
            />
          )}
        </section>
      )}
    </div>
  );
}
