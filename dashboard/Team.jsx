import PasswordField from './PasswordField.jsx';
import { AdminList, Badge, Properties } from "./AdminList.jsx";
import { PageAction, PageMeta, Drawer } from "./WorkspaceKit.jsx";
import { Feedback, Skeleton } from "./Feedback.jsx";
import React, { useState, useEffect } from "react";
import { request, time } from "./api.js";
import {
  invitationPayload,
  invitationState,
  membershipAction,
} from "./ui-model.mjs";
export default function Team({ token, principal }) {
  const [data, S] = useState(null),
    [accounts, A] = useState([]),
    [error, E] = useState(""),
    [notice, N] = useState(""),
    [busy, B] = useState(false),
    [form, F] = useState(null),
    [invite, I] = useState(null),
    [confirm, C] = useState(null),
    [tab, T] = useState("members"),
    [removing, RM] = useState(null),
    [typed, TY] = useState("");
  async function load() {
    const [d, a] = await Promise.all([
      request(token, "team"),
      request(token, "accounts"),
    ]);
    S(d);
    A(a);
  }
  useEffect(() => {
    if (principal?.role === "owner") load().catch((e) => E(e.message));
  }, [token, principal?.role]);
  async function act(path, method, body, message) {
    B(true);
    E("");
    N("");
    try {
      const result = await request(token, path, method, body);
      if (result.token) I(result);
      await load();
      N(message);
      C(null);
      F(null);
    } catch (e) {
      E(e.message);
    } finally {
      B(false);
    }
  }
  function newInvite(item = {}) {
    I(null);
    F({
      name: item.display_name ?? "",
      email: item.email ?? "",
      role: item.role ?? "member",
      hours: 24,
      accounts: item.account_ids ?? [],
    });
  }
  if (principal?.role !== "owner")
    return (
      <section>
        <h2>Your membership</h2>
        <div className="team-person">
          <span className="avatar">
            {principal?.email?.slice(0, 2).toUpperCase()}
          </span>
          <div>
            <strong>{principal?.display_name || principal?.email}</strong>
            <small>{principal?.email}</small>
            <span className="pill">{principal?.role}</span>
          </div>
        </div>
        <p>
          Access is limited to your own accounts
          {principal?.role === "manager"
            ? " and accounts assigned by the owner"
            : ""}
          . Contact the owner to change your role.
        </p>
      </section>
    );

  const pending = data?.users.filter((u) => u.approval === "pending") ?? [];
  const members = data?.users.filter((u) => u.approval !== "pending");
  const userStatus = (user) =>
    user.approval === "rejected"
      ? "Rejected"
      : user.active
        ? "Active"
        : user.suspended
          ? "Suspended"
          : "Revoked";
  const search = (r) => [r.display_name, r.email, r.phone].join(" ");
  function actions(user) {
    return user.role === "owner" ? null : (
      <>
        {membershipAction(user) !== "invite" ? (
          <button
            disabled={busy}
            onClick={() =>
              C({
                path: "team/users/" + user.id + "/status",
                method: "PATCH",
                body: { active: !user.active },
                text: user.active
                  ? "Suspend this member? Their accounts pause; saved credentials remain."
                  : "Restore membership? Their accounts remain paused until explicitly enabled.",
                message: user.active ? "Member suspended." : "Member restored.",
              })
            }
          >
            {user.active ? "Suspend" : "Restore"}
          </button>
        ) : (
          <button disabled={busy} onClick={() => newInvite(user)}>
            Invite again
          </button>
        )}
        <button
          disabled={busy || !user.active}
          onClick={() =>
            C({
              path: "team/users/" + user.id,
              method: "PATCH",
              body: { role: user.role === "member" ? "manager" : "member" },
              text:
                "Change this member to " +
                (user.role === "member" ? "manager" : "member") +
                "?",
              message: "Role updated.",
            })
          }
        >
          Change role
        </button>
        <button
          className="danger"
          disabled={busy}
          onClick={() =>
            C({
              path: "team/users/" + user.id,
              method: "DELETE",
              text: "Revoke membership and remove saved Telegram authorization? Owned accounts pause and assignments are removed. Captured history remains.",
              message: "Membership revoked and authorization removed.",
            })
          }
        >
          Revoke
        </button>
        <button
          className="danger"
          disabled={busy}
          onClick={() => {
            TY("");
            E("");
            RM(user);
          }}
        >
          Delete permanently
        </button>
      </>
    );
  }
  function inviteActions(item) {
    const state = invitationState(item);
    return (
      <>
        {state !== "Accepted" && (
          <button disabled={busy} onClick={() => newInvite(item)}>
            Resend invitation link
          </button>
        )}
        {state === "Pending" && (
          <button
            disabled={busy}
            onClick={() =>
              C({
                path: "team/invites/" + item.id,
                method: "DELETE",
                text: "Revoke this invitation?",
                message: "Invitation revoked.",
              })
            }
          >
            Revoke
          </button>
        )}
      </>
    );
  }
  return (
    <div aria-busy={busy}>
      <PageMeta>Dhaka time</PageMeta>
      <PageAction>
        <button
          className={pending.length ? "" : "primary"}
          disabled={busy}
          onClick={() => newInvite()}
        >
          Invite teammate
        </button>
      </PageAction>
      {error && <Feedback error>{error}</Feedback>}
      {notice && <Feedback>{notice}</Feedback>}
      {pending.length > 0 && (
        <section className="admin-approvals">
          <h2>Waiting for approval ({pending.length})</h2>
          {pending.map((user) => (
            <div className="admin-inline" key={user.id}>
              <div>
                <strong>{user.display_name || user.email}</strong>
                <small>
                  {user.email} · {user.phone} · {time(user.created_at)}
                </small>
              </div>
              <button
                className="approve"
                disabled={busy}
                onClick={() =>
                  act(
                    "team/users/" + user.id + "/approval",
                    "POST",
                    { approve: true },
                    "Approved. They can now use their dashboard.",
                  )
                }
              >
                Approve
              </button>
              <button
                className="admin-link"
                disabled={busy}
                onClick={() =>
                  C({
                    path: "team/users/" + user.id + "/approval",
                    method: "POST",
                    body: { approve: false },
                    text: "Reject this sign-up? They will not be able to use the workspace.",
                    message: "Sign-up rejected.",
                  })
                }
              >
                Reject
              </button>
            </div>
          ))}
        </section>
      )}
      <section>
        <div className="admin-inline">
          <button aria-pressed={tab === "members"} onClick={() => T("members")}>
            Members {members?.length}
          </button>
          <button aria-pressed={tab === "invites"} onClick={() => T("invites")}>
            Invitations {data?.invites.length}
          </button>
        </div>
        {tab === "members" ? (
          <AdminList
            key="members"
            title="Members"
            columns={["Member", "Role", "Status", "Last seen", "Joined"]}
            widths="1.5fr .8fr 100px 136px 136px"
            rows={members}
            loadError={error}
            search={search}
            status={userStatus}
            secondary={(r) => r.role}
            secondaryLabel="Role"
            date={(r) => r.created_at}
            cells={(r) => [
              r.display_name || r.email,
              r.role,
              <Badge tone={r.active ? "good" : "warn"}>{userStatus(r)}</Badge>,
              time(r.last_active_at),
              time(r.created_at),
            ]}
            menu={actions}
            detail={(user, close) => (
              <>
                <Properties
                  items={[
                    ["Member", user.display_name],
                    ["Email", user.email],
                    ["Mobile", user.phone],
                    ["Role", user.role],
                    ["Status", userStatus(user)],
                    ["Last seen", time(user.last_active_at)],
                    ["Joined", time(user.created_at)],
                  ]}
                />
                <div onChange={close}>
                  {user.role === "manager" && user.active && (
                    <details>
                      <summary>Assigned accounts</summary>
                      <div className="resource-picker">
                        {accounts.length === 0 ? (
                          <p>No accounts available.</p>
                        ) : (
                          accounts.map((account) => {
                            const assigned = data.assignments.some(
                              (a) =>
                                a.user_id === user.id &&
                                a.account_id === account.id,
                            );
                            return (
                              <label
                                className="checkbox-label"
                                key={account.id}
                              >
                                <input
                                  type="checkbox"
                                  checked={assigned}
                                  disabled={busy}
                                  onChange={() =>
                                    C({
                                      path:
                                        "team/users/" +
                                        user.id +
                                        "/accounts/" +
                                        account.id,
                                      method: assigned ? "DELETE" : "PUT",
                                      text:
                                        (assigned ? "Remove" : "Grant") +
                                        " access to " +
                                        account.label +
                                        "?",
                                      message: "Account assignment updated.",
                                    })
                                  }
                                />
                                {account.label}
                              </label>
                            );
                          })
                        )}
                      </div>
                    </details>
                  )}
                </div>
                <div
                  className="button-row"
                  onClick={(e) => {
                    if (e.target.closest("button")) close();
                  }}
                >
                  {actions(user)}
                </div>
              </>
            )}
          />
        ) : (
          <AdminList
            key="invites"
            title="Invitations"
            columns={["Recipient", "Role", "Status", "Expires"]}
            widths="1.5fr 1fr 1fr 145px"
            rows={data?.invites}
            loadError={error}
            search={search}
            status={invitationState}
            secondary={(r) => r.role}
            secondaryLabel="Role"
            date={(r) => r.expires_at}
            empty="No invitations"
            cells={(r) => [
              r.display_name || r.email,
              r.role,
              <Badge>{invitationState(r)}</Badge>,
              time(r.expires_at),
            ]}
            menu={inviteActions}
            detail={(r, close) => (
              <>
                <Properties
                  items={[
                    ["Name", r.display_name],
                    ["Email", r.email],
                    ["Role", r.role],
                    ["Status", invitationState(r)],
                    ["Expires", time(r.expires_at)],
                  ]}
                />
                <div
                  className="button-row"
                  onClick={(e) => {
                    if (e.target.closest("button")) close();
                  }}
                >
                  {inviteActions(r)}
                </div>
              </>
            )}
          />
        )}
      </section>
      {form && (
        <Drawer title="Invite a teammate" busy={busy} onClose={() => F(null)}>
          <p>Share the private link yourself. Resending replaces it.</p>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              act(
                "team/invites",
                "POST",
                invitationPayload(form),
                "Invitation created. Share its private link with the recipient.",
              );
            }}
          >
            <fieldset disabled={busy} style={{ border: 0, padding: 0 }}>
              <label>
                Name
                <input
                  required
                  maxLength="100"
                  value={form.name}
                  onChange={(e) => F({ ...form, name: e.target.value })}
                />
              </label>
              <label>
                Email
                <input
                  required
                  type="email"
                  maxLength="254"
                  value={form.email}
                  onChange={(e) => F({ ...form, email: e.target.value })}
                />
              </label>
              <div className="form-grid">
                <label>
                  Role
                  <select
                    value={form.role}
                    onChange={(e) => F({ ...form, role: e.target.value })}
                  >
                    <option value="member">Member · own accounts</option>
                    <option value="manager">Manager · assigned accounts</option>
                  </select>
                </label>
                <label>
                  Expires in hours
                  <input
                    required
                    type="number"
                    min="1"
                    max="168"
                    value={form.hours}
                    onChange={(e) => F({ ...form, hours: e.target.value })}
                  />
                </label>
              </div>
              {form.role === "manager" && (
                <div className="resource-picker">
                  <strong>Account access on acceptance</strong>
                  {accounts.length === 0 ? (
                    <p>No accounts available. Assign accounts later.</p>
                  ) : (
                    accounts.map((a) => (
                      <label className="checkbox-label" key={a.id}>
                        <input
                          type="checkbox"
                          checked={form.accounts.includes(a.id)}
                          onChange={(e) =>
                            F({
                              ...form,
                              accounts: e.target.checked
                                ? [...form.accounts, a.id]
                                : form.accounts.filter((id) => id !== a.id),
                            })
                          }
                        />
                        {a.label}
                      </label>
                    ))
                  )}
                </div>
              )}
              <p className="subtle">
                The email must also be allowed by the workspace sign-in policy.
                A replacement invalidates the previous pending invitation.
              </p>
              {error && <Feedback error>{error}</Feedback>}
              <div className="modal-footer">
                <button type="button" onClick={() => F(null)}>
                  Cancel
                </button>
                <button className="primary">
                  {busy ? "Creating…" : "Create invitation"}
                </button>
              </div>
            </fieldset>
          </form>
        </Drawer>
      )}
      {invite && (
        <Drawer title="Invitation ready" onClose={() => I(null)}>
          <p>
            For {invite.email} · expires {time(invite.expires_at)} Dhaka. This
            link is shown once.
          </p>
          <label>
            Private invitation link
            <input
              readOnly
              value={
                location.origin + "/#invite=" + encodeURIComponent(invite.token)
              }
              onFocus={(e) => e.target.select()}
              autoComplete="off"
            />
          </label>
          <p>
            Share privately with this recipient. No invitation email has been
            sent.
          </p>
          <button className="primary" onClick={() => I(null)}>
            Done
          </button>
        </Drawer>
      )}
      {removing && (
        <Drawer
          title="Delete member permanently?"
          busy={busy}
          onClose={() => RM(null)}
        >
          <form
            onSubmit={async (e) => {
              e.preventDefault();
              if (typed.trim().toLowerCase() !== removing.email) return;
              B(true);
              E("");
              N("");
              try {
                const r = await request(
                  token,
                  "team/users/" + removing.id + "/delete",
                  "POST",
                  { confirm: true },
                );
                RM(null);
                await load();
                N(
                  (removing.display_name || removing.email) +
                    " was deleted permanently." +
                    (r.accounts_archived
                      ? " " +
                        r.accounts_archived +
                        " of their Telegram accounts moved to Archive, paused."
                      : ""),
                );
              } catch (e) {
                E(e.message);
              } finally {
                B(false);
              }
            }}
          >
            <p>
              <strong style={{ overflowWrap: "anywhere" }}>
                {removing.display_name || removing.email}
              </strong>{" "}
              is removed from the database for good. This cannot be undone.
            </p>
            <p className="subtle">
              Their access ends now and their saved Telegram logins are removed.
              Their Telegram accounts move to Archive, paused, where you can
              restore or delete them. Their invitations are deleted. Captured
              messages and the audit log stay. You can invite this email again
              later as a new member.
            </p>
            <label>
              Type <strong>{removing.email}</strong> to confirm
              <input
                autoFocus
                required
                disabled={busy}
                value={typed}
                onChange={(e) => TY(e.target.value)}
                autoComplete="off"
              />
            </label>
            {error && <Feedback error>{error}</Feedback>}
            <div className="modal-footer">
              <button type="button" disabled={busy} onClick={() => RM(null)}>
                Cancel
              </button>
              <button
                className="danger"
                disabled={busy || typed.trim().toLowerCase() !== removing.email}
              >
                {busy ? "Deleting…" : "Delete permanently"}
              </button>
            </div>
          </form>
        </Drawer>
      )}
      {confirm && (
        <Drawer
          title="Confirm access change"
          busy={busy}
          onClose={() => C(null)}
        >
          <p>{confirm.text}</p>
          {error && <Feedback error>{error}</Feedback>}
          <div className="modal-footer">
            <button disabled={busy} onClick={() => C(null)}>
              Cancel
            </button>
            <button
              className="primary"
              disabled={busy}
              onClick={() =>
                act(confirm.path, confirm.method, confirm.body, confirm.message)
              }
            >
              {busy ? "Saving…" : "Confirm change"}
            </button>
          </div>
        </Drawer>
      )}
    </div>
  );
}
export function AcceptInvite({ token, onAccepted }) {
  const [code, S] = useState(
      () => new URLSearchParams(location.hash.slice(1)).get("invite") ?? "",
    ),
    [error, E] = useState(""),
    [busy, B] = useState(false),
    [accepted, A] = useState(false);
  useEffect(() => {
    if (new URLSearchParams(location.hash.slice(1)).has("invite"))
      history.replaceState(null, "", location.pathname + location.search);
  }, []);
  async function complete() {
    B(true);
    E("");
    try {
      await onAccepted();
    } catch (e) {
      E(
        "Your invitation was accepted, but the workspace could not be loaded: " +
          e.message,
      );
    } finally {
      B(false);
    }
  }
  return (
    <form
      onSubmit={async (e) => {
        e.preventDefault();
        if (accepted) {
          await complete();
          return;
        }
        B(true);
        E("");
        try {
          await request(token, "team/accept", "POST", { token: code.trim() });
          S("");
          A(true);
          try {
            await onAccepted();
          } catch (e) {
            E(
              "Your invitation was accepted, but the workspace could not be loaded: " +
                e.message,
            );
          }
        } catch (e) {
          E(
            e.status === 403
              ? "This invitation is invalid, expired, revoked, already used, or belongs to a different email. Ask the owner for a new link and sign in with the invited email."
              : e.message,
          );
        } finally {
          B(false);
        }
      }}
    >
      <h3>{accepted ? "Invitation accepted" : "Accept your invitation"}</h3>
      <p>
        {accepted
          ? "Your membership is active. Continue to load your workspace."
          : "Sign in with the email the owner invited, then enter your one-time invitation code."}
      </p>
      {error && <Feedback error>{error}</Feedback>}
      {!accepted && (
        <label>
          Invitation code
          <PasswordField
            required
            minLength="32"
            maxLength="200"
            field="invitation token"
            autoComplete="off"
            value={code}
            onChange={(e) => {
              S(e.target.value);
              E("");
            }}
            disabled={busy}
          />
        </label>
      )}
      <div className="button-row">
        <button className="primary" disabled={busy}>
          {busy
            ? "Checking…"
            : accepted
              ? "Retry opening workspace"
              : "Accept invitation"}
        </button>
        {!accepted && (
          <button
            type="button"
            disabled={busy}
            onClick={() => {
              S("");
              E("");
            }}
          >
            Clear code
          </button>
        )}
        <button
          type="button"
          disabled={busy}
          onClick={() => location.assign("/cdn-cgi/access/logout")}
        >
          Use a different email
        </button>
      </div>
    </form>
  );
}
