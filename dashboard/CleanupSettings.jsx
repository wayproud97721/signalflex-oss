import React, { useState } from "react";
import { request, time } from "./api.js";
import { Feedback } from "./Feedback.jsx";

export default function CleanupSettings({ token, policy, group, onSaved }) {
  const [draft, setDraft] = useState(policy);
  const [preview, setPreview] = useState(null);
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const report = preview || group;
  const change = (key, value) => setDraft((old) => ({ ...old, [key]: value }));

  async function run(save) {
    setBusy(true);
    setError("");
    try {
      if (save) {
        const confirmServer = !draft.server_dry_run;
        const confirmMain = draft.group_enabled && !draft.group_dry_run;
        if (confirmServer && !window.confirm(
          "Enable scheduled server cleanup? Finished history older than " + draft.age_hours +
          " hours and expired ledger facts will be permanently removed. Reports and cost totals stay."
        )) return;
        if (confirmMain && !window.confirm(
          "Enable scheduled Main cleanup? Eligible bot messages will be permanently deleted from Main. Uncaptioned photos may be checked by the free vision model. Extra groups are excluded."
        )) return;
        await request(token, "history/cleanup-policy", "PUT", {
          age_hours: draft.age_hours,
          interval_hours: draft.interval_hours,
          group_enabled: draft.group_enabled,
          group_dry_run: !confirmMain,
          server_dry_run: !confirmServer,
          confirm_server: confirmServer,
          confirm_main: confirmMain
        });
        setPreview(null);
        onSaved();
      } else {
        setPreview(await request(token, "history/group-preview", "POST"));
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <details>
      <summary>Cleanup rules · Server {policy.server_dry_run ? "dry run" : "active"} · Main {!policy.group_enabled ? "off" : policy.group_dry_run ? "dry run" : "active"}</summary>
      <form onSubmit={(e) => { e.preventDefault(); run(true); }}>
        <fieldset disabled={busy} style={{ minWidth: 0 }}>
          <legend>Server history</legend>
          <div style={{display:"grid",gridTemplateColumns:"repeat(auto-fit,minmax(min(100%,12rem),1fr))",gap:"0.75rem"}}>
            <label>Check every
              <select value={draft.interval_hours} onChange={(e) => change("interval_hours", Number(e.target.value))}>
                <option value={6}>6 hours</option><option value={12}>12 hours</option>
              </select>
            </label>
            <label>Minimum age in hours
              <input type="number" required min="12" max="168" step="1" value={draft.age_hours}
                onChange={(e) => change("age_hours", e.target.value === "" ? "" : Number(e.target.value))} />
            </label>
          </div>
          <label className="settings-switch"><input type="checkbox" checked={draft.server_dry_run}
            onChange={(e) => change("server_dry_run", e.target.checked)} /> Server dry run</label>
          <p className="subtle">Dry run counts finished messages, receipts, AI history and temporary files only. The ledger has a 30-day window. Reports and costs stay permanently.</p>
          <h3>Group messages</h3>
          <label className="settings-switch"><input type="checkbox" checked={draft.group_enabled}
            onChange={(e) => setDraft({ ...draft, group_enabled: e.target.checked, group_dry_run: true })} /> Check Main every 6 hours</label>
          <label className="settings-switch"><input type="checkbox" checked={draft.group_dry_run} disabled={!draft.group_enabled}
            onChange={(e) => change("group_dry_run", e.target.checked)} /> Main dry run</label>
          <p className="subtle">Dry runs leave messages untouched. Extra destinations are excluded. Only verified bot receipts qualify. Photos needing vision stay pending during dry runs.</p>
          <div className="actions">
            <button type="submit" disabled={busy}>Save cleanup rules</button>
            <button type="button" disabled={busy} onClick={() => run(false)}>Preview saved Main rules</button>
          </div>
        </fieldset>
      </form>
      {error && <Feedback error>{error}</Feedback>}
      {report && <>
        <p>{report.dry_run ? "Main preview" : "Main cleanup"} · {time(new Date(report.at * 1000).toISOString())} · {report.minutes} min</p>
        <p>{report.disabled ? "Main checks are off." : report.suspended || report.unavailable ?
          "Unavailable. Verify the destination and bot." :
          report.candidates.length + " candidates · " + report.vision_pending + " awaiting vision · " +
          report.unverified + " unverified · " + report.protected + " protected · " + report.deleted + " removed"}</p>
        {report.candidates.length > 0 && <details>
          <summary>Receipt details</summary>
          <ul style={{maxHeight:"14rem", overflowY:"auto"}}>
            {report.candidates.map((row) => <li key={row.id}>#{row.id} · {row.kind} · {row.reason}</li>)}
          </ul>
        </details>}
      </>}
    </details>
  );
}
