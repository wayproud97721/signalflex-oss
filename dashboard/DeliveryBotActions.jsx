import { Feedback } from "./Feedback.jsx";
import React, { useEffect, useState } from "react";
import { request, time } from "./api.js";
import More from "./More.jsx";
import { Drawer } from "./WorkspaceKit.jsx";
export default function DeliveryBotActions({
  token,
  configured,
  onChanged,
  bot,
  locked,
  onRemove,
  onReplace,
}) {
  const [data, S] = useState(null),
    [verified, V] = useState(null),
    [busy, B] = useState(false),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [action, A] = useState(null),
    [value, F] = useState("");
  async function load() {
    S(await request(token, "setup/delivery-bot/status"));
  }
  useEffect(() => {
    let active = true;
    request(token, "setup/delivery-bot/status")
      .then((d) => {
        if (active) S(d);
      })
      .catch((e) => {
        if (active) E(e.message);
      });
    return () => {
      active = false;
    };
  }, [token, configured]);
  async function run(kind) {
    B(true);
    E("");
    N("");
    try {
      const result = await request(
        token,
        "setup/delivery-bot/" + kind,
        ["name", "description"].includes(kind) ? "PATCH" : "POST",
        kind === "name"
          ? { name: value.trim() }
          : kind === "description"
            ? { description: value }
            : undefined,
      );
      if (kind === "verify") {
        V(result);
        N(
          "Bot identity verified. Destination permissions: " +
            result.destination_permission.replaceAll("_", " ") +
            ".",
        );
      } else if (kind === "test")
        N(
          "Test message confirmed in the saved destination route. Message ID " +
            result.message_id +
            ".",
        );
      else {
        N("Bot " + kind + " updated.");
        await onChanged?.();
      }
      A(null);
      F("");
      await load();
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  return (
    <div className="setup-bot" aria-busy={busy}>
      <div className="setup-bot-line">
        <strong>
          {bot?.name || "Delivery bot"}
          {bot?.username ? " (@" + bot.username + ")" : ""}
        </strong>
        <span className={"pill " + (configured ? "success" : "neutral")}>
          {configured ? "Configured" : "Required"}
        </span>
        <small>Last delivery · {time(data?.last_successful_delivery)}</small>
        <More label="Delivery bot actions">
          <button disabled={busy || !configured} onClick={() => run("verify")}>
            Verify bot & permissions
          </button>
          <button disabled={busy || !configured} onClick={() => A("test")}>
            Send destination test
          </button>
          <button
            disabled={busy || !configured}
            onClick={() => {
              F(data?.name ?? bot?.name ?? "");
              A("name");
            }}
          >
            Edit bot name
          </button>
          <button
            disabled={busy || !configured}
            onClick={() => {
              F("");
              A("description");
            }}
          >
            Set description
          </button>
          {configured && (
            <>
              <button disabled={busy || locked} onClick={onReplace}>
                Replace token
              </button>
              <button
                disabled={busy || locked}
                className="danger"
                onClick={onRemove}
              >
                Disconnect delivery bot
              </button>
            </>
          )}
        </More>
      </div>
      <details>
        <summary>Bot details & permissions</summary>
        <p>
          {bot?.id ? "ID " + bot.id + " · " : ""}Last edit ·{" "}
          {time(data?.last_successful_edit)} ·{" "}
          {verified?.checked_at
            ? "Verified " + time(verified.checked_at)
            : "Not checked in this visit"}
        </p>
        <p>
          Use BotFather to create a delivery bot. Allow it to send text and
          media in your private group. Alert notifications use a separate bot.
        </p>
      </details>
      {error && !action && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      {data?.last_error && (
        <p className="error">Latest delivery error: {data.last_error}</p>
      )}
      {data?.last_edit_error && (
        <p className="error">Latest edit error: {data.last_edit_error}</p>
      )}
      {action && (
        <Drawer
          title={
            action === "test"
              ? "Send a test message?"
              : action === "name"
                ? "Edit delivery bot name"
                : "Set delivery bot description"
          }
          busy={busy}
          onClose={() => A(null)}
        >
          {action === "test" ? (
            <>
              <p>
                A clearly labeled connection-test message will be sent only to
                the saved, verified private destination and its configured
                topic. No source content is included.
              </p>
              <p>
                If a result is uncertain, inspect that group/topic before trying
                again.
              </p>
              <div className="modal-footer">
                <button disabled={busy} onClick={() => A(null)}>
                  Cancel
                </button>
                <button
                  className="primary"
                  disabled={busy}
                  onClick={() => run("test")}
                >
                  Send test message
                </button>
              </div>
            </>
          ) : (
            <form
              onSubmit={(e) => {
                e.preventDefault();
                run(action);
              }}
            >
              <label>
                {action === "name" ? "Display name" : "Description"}
                {action === "name" ? (
                  <input
                    required
                    maxLength="64"
                    disabled={busy}
                    value={value}
                    onChange={(e) => F(e.target.value)}
                  />
                ) : (
                  <textarea
                    maxLength="512"
                    disabled={busy}
                    value={value}
                    onChange={(e) => F(e.target.value)}
                  />
                )}
              </label>
              {action === "description" && (
                <p className="subtle">
                  This replaces the bot’s Telegram description. Leave empty to
                  clear it.
                </p>
              )}
              <div className="modal-footer">
                <button type="button" disabled={busy} onClick={() => A(null)}>
                  Cancel
                </button>
                <button className="primary" disabled={busy}>
                  Save profile
                </button>
              </div>
            </form>
          )}
          {error && <Feedback error>{error}</Feedback>}
        </Drawer>
      )}
    </div>
  );
}
