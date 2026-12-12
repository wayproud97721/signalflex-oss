import React, {useEffect, useState} from "react";
import {request} from "./api.js";

export default function DailySummary({token}) {
  const [data, setData] = useState(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [preview, setPreview] = useState(null);

  useEffect(() => {
    const controller = new AbortController();
    request(token, "daily-summary", "GET", undefined, controller.signal)
      .then(setData)
      .catch(e => { if (!controller.signal.aborted) setError(e.message); });
    return () => controller.abort();
  }, [token]);

  async function update(action) {
    setError("");
    setBusy(true);
    try {
      if (action === "toggle") {
        const saved = await request(token, "daily-summary", "PUT", {enabled: !data.enabled});
        setData({...data, ...saved});
      } else if (preview) {
        setPreview(null);
      } else {
        setPreview(await request(token, "daily-summary/preview"));
      }
    } catch (e) {
      setError(e.message);
    } finally {
      setBusy(false);
    }
  }

  return (
    <section aria-busy={busy} aria-label="Daily summary">
      <div className="section-heading">
        <div>
          <h2>Daily summary</h2>
          <p>Main group only · Bangla · 11:59 PM Dhaka</p>
        </div>
        <button type="button" aria-expanded={!!preview} disabled={busy || !data}
                onClick={() => update("preview")}>
          {preview ? "Hide preview" : "Preview today"}
        </button>
      </div>
      {data && <label className="settings-switch">
        <input type="checkbox" checked={data.enabled} disabled={busy}
               onChange={() => update("toggle")}/>
        <span>Send daily summary</span>
      </label>}
      {!data && !error && <small role="status">Loading summary settings…</small>}
      {data?.latest && <p className="subtle">
        {data.latest.report_date} · {data.latest.status} · {data.latest.receipts}/{data.latest.part_count} confirmed
      </p>}
      {error && <p className="error" role="alert">{error}</p>}
      {preview && <div>
        <p className="subtle">Preview only. Nothing was sent.</p>
        <pre lang="bn" style={{whiteSpace: "pre-wrap", overflowWrap: "anywhere", fontFamily: "inherit",
          maxHeight: "45dvh", overflow: "auto"}} tabIndex={0}>{preview.parts.join("\n")}</pre>
      </div>}
    </section>
  );
}
