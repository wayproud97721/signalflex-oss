import More from "./More.jsx";
import {Drawer} from "./WorkspaceKit.jsx";
import React, { useEffect, useState } from "react";
import { request, time } from "./api.js";
import { Feedback, Skeleton } from "./Feedback.jsx";


function ExampleForm({ token, draft, jobId, correct, onCancel, onSaved, busy, setBusy }) {
  const [input, setInput] = useState(draft.input_text);
  const [output, setOutput] = useState(draft.approved_output);
  const [notes, setNotes] = useState(draft.notes);
  const [approved, setApproved] = useState(false);
  const [error, setError] = useState("");
  const scoped = draft.source_id != null;
  const valid = input.trim() && output.trim() && input.length <= 1200 && output.length <= 1200;

  async function submit(event) {
    event.preventDefault();
    if (!approved || !valid || busy) return;
    setBusy(true);
    setError("");
    try {
      const path = jobId ? "ai/jobs/" + jobId + "/examples" : "ai/examples/" + draft.id;
      const result = await request(token, path, jobId ? "POST" : "PUT", {
        input_text: input, approved_output: output, notes, approved,
      });
      onSaved(result.id);
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <form onSubmit={submit} className="ai-form" aria-busy={busy}>
      <fieldset disabled={busy} style={{ minWidth: 0 }}>
        <legend>{correct ? "Correct the example" : "Review this example"}</legend>
        <p className="subtle">
          {scoped
            ? "Only for this source. The preview keeps trading labels and replaces prices with P1, P2 and so on. Use the same placeholder for matching prices. No image or original post is saved."
            : "For all AI sources. Remove private information and shorten long posts. For an image, describe the relevant labels in your own words."}
        </p>
        <label>Example input
          <textarea rows="4" required maxLength={1200} value={input}
            onChange={e => { setInput(e.target.value); setApproved(false); }} />
        </label>
        <label>Approved output
          <textarea rows="6" required maxLength={1200} value={output} autoFocus={correct}
            onChange={e => { setOutput(e.target.value); setApproved(false); }} />
        </label>
        {!scoped && <label>Optional notes for extraction
          <input maxLength={240} value={notes} onChange={e => { setNotes(e.target.value); setApproved(false); }} />
        </label>}
        {!valid && <p className="subtle">Enter 1 to 1,200 characters in each text box.</p>}
        <label className="checkbox-label">
          <input type="checkbox" required checked={approved} onChange={e => setApproved(e.target.checked)} />
          <span>I approve saving this pair and sharing it with configured AI providers for future extraction.</span>
        </label>
        <p className="subtle">Saving does not send a Telegram post or change the original job.</p>
        {error && <Feedback error>{error}</Feedback>}
        <div className="modal-footer">
          <button type="button" onClick={onCancel}>Cancel</button>
          <button className="primary" disabled={!approved || !valid}>{busy ? "Saving…" : "Save example"}</button>
        </div>
      </fieldset>
    </form>
  );
}

export function ExampleActions({ token, job, busy, setBusy }) {
  const [mode, setMode] = useState(null);
  const [saved, setSaved] = useState(null);
  if (!job.example_draft) return null;
  if (saved) return <Feedback>Example #{saved} saved. Manage it in Examples.</Feedback>;
  if (mode) return (
    <ExampleForm token={token} jobId={job.id} draft={job.example_draft}
      correct={mode === "correct"} busy={busy} setBusy={setBusy}
      onCancel={() => setMode(null)} onSaved={setSaved} />
  );
  return (
    <div className="button-row">
      <button type="button" disabled={busy} onClick={() => setMode("save")}>Save as good example</button>
      <button type="button" disabled={busy} onClick={() => setMode("correct")}>Correct and save</button>
    </div>
  );
}

export default function Examples({ token, onReview }) {
  const [rows, setRows] = useState(null);
  const [sources, setSources] = useState([]);
  const [filter, setFilter] = useState("");
  const [cursor, setCursor] = useState(null);
  const [next, setNext] = useState(null);
  const [revision, setRevision] = useState(0);
  const [editing, setEditing] = useState(null);
  const [busy, setBusy] = useState(false);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");

  useEffect(() => {
    const controller = new AbortController();
    const query = new URLSearchParams();
    if (filter) query.set("source_id", filter);
    if (cursor) query.set("before", cursor);
    setLoading(true);
    setError("");
    request(token, "ai/examples?" + query, "GET", undefined, controller.signal)
      .then(data => {
        if (controller.signal.aborted) return;
        setRows(previous => cursor ? [...previous, ...data.examples] : data.examples);
        setSources(data.sources);
        setNext(data.next);
        if (filter && filter !== "0" && !data.sources.some(s => String(s.id) === filter)) setFilter("");
      })
      .catch(e => { if (!controller.signal.aborted) setError(e.message); })
      .finally(() => { if (!controller.signal.aborted) setLoading(false); });
    return () => controller.abort();
  }, [token, filter, cursor, revision]);

  function refresh() {
    setEditing(null);
    setCursor(null);
    setRows(null);
    setNext(null);
    setRevision(v => v + 1);
  }

  async function change(row, remove = false) {
    if (remove && !window.confirm("Permanently delete example #" + row.id + "? Past call records retain only the ID.")) return;
    setBusy(true);
    setError("");
    try {
      await request(token, "ai/examples/" + row.id, remove ? "DELETE" : "PATCH",
        remove ? undefined : { enabled: !row.enabled });
      refresh();
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-busy={busy || loading}>
      <div className="section-heading">
        <div>
          <h2>Examples</h2>
          <p>Up to three approved pairs guide extraction, source matches first.</p>
        </div>
        <label>Source
          <select disabled={busy} value={filter} onChange={e => { setFilter(e.target.value); refresh(); }}>
            <option value="">All examples</option>
            <option value="0">Global only</option>
            {sources.map(s => <option key={s.id} value={s.id}>{s.title}</option>)}
          </select>
        </label>
      </div>
      {error && <Feedback error>{error} <button onClick={refresh}>Retry</button></Feedback>}
      {!rows && loading && <Skeleton>Loading examples…</Skeleton>}
      {!error && !loading && !rows?.length && <div className="empty"><h3>No examples here</h3>
        <button onClick={onReview}>Review a job</button></div>}
      <div className="ai-list">
        {rows?.map(row => <article key={row.id} className="ai-entry">
          <div className="record-head">
            <div style={{ overflowWrap: "anywhere" }}>
              <h3>#{row.id} · {row.source_id == null ? "All sources" : sources.find(s => s.id === row.source_id)?.title || "Source #" + row.source_id}</h3>
              <small>Updated {time(row.updated_at)}</small>
            </div>
            <span className={"pill " + (row.enabled && !row.unreadable ? "success" : "neutral")}>
              {row.unreadable ? "Unavailable" : row.enabled ? "Enabled" : "Disabled"}
            </span>
          </div>
          {row.unreadable ? <p>Could not decrypt this pair. Check the application encryption key.</p> :
            <details><summary>View input and approved output</summary>
              {["input_text", "approved_output", "notes"].map((key, index) => row[key] &&
                <div key={key}><strong>{["Input", "Approved output", "Notes"][index]}</strong>
                  <pre style={{ whiteSpace: "pre-wrap", overflowWrap: "anywhere" }}>{row[key]}</pre></div>)}
            </details>}
          <More label={"Actions for example "+row.id}>
            <button disabled={busy || loading || row.unreadable} onClick={() => setEditing(row)}>Edit</button>
            <button disabled={busy || loading || (row.unreadable && !row.enabled)} onClick={() => change(row)}>{row.enabled ? "Disable" : "Enable"}</button>
            <button disabled={busy || loading} className="danger" onClick={() => change(row, true)}>Delete</button>
          </More>
        </article>)}
      </div>
      {next && <button disabled={busy || loading} onClick={() => setCursor(next)}>Load more</button>}
      {editing && <Drawer title={"Edit example #" + editing.id} busy={busy} onClose={() => setEditing(null)}>
        <ExampleForm token={token} correct draft={editing} onSaved={refresh} onCancel={() => setEditing(null)}
          busy={busy} setBusy={setBusy} />
      </Drawer>}
    </section>
  );
}
