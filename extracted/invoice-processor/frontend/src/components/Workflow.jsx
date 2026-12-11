import React, { useEffect, useState } from "react";
import { insightsApi } from "../api.js";
import { EVENT_LABEL, eventTone } from "./Dashboard.jsx";

const STAGE_LINK = { intake: "documents", review: "documents", approved: "documents", export: "generate" };
const fmtTime = (iso) => { try { return new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" }); } catch { return ""; } };

function Pipeline({ stages, go }) {
  return (
    <ol className="pipeline" aria-label="Processing pipeline">
      {stages.map((s, i) => (
        <li key={s.id} className={`stage-${s.id}`}>
          <button className="stage-card" onClick={() => STAGE_LINK[s.id] && go(STAGE_LINK[s.id])} disabled={!STAGE_LINK[s.id]}>
            <span className="stage-n">{i + 1}</span>
            <span className="stage-label">{s.label}</span>
            <span className="stage-count">{s.count}</span>
            <span className="muted small">{s.detail}</span>
          </button>
        </li>
      ))}
    </ol>
  );
}

export default function Workflow({ go, notify }) {
  const [data, setData] = useState(null);
  const [f, setF] = useState(null);
  const [busy, setBusy] = useState(false);
  const [dirty, setDirty] = useState(false);

  const load = (reset) => insightsApi.workflow().then((d) => {
    setData(d);
    if (reset) { setF({ ...d.config, required_fields: d.config.required_fields.join(", ") }); setDirty(false); }
  }).catch((e) => notify(e.message, "error"));
  useEffect(() => { load(true); const t = setInterval(() => load(false), 5000); return () => clearInterval(t); }, []); // eslint-disable-line

  if (!data || !f) return <p className="empty pad">Loading…</p>;
  const set = (k, v) => { setF((x) => ({ ...x, [k]: v })); setDirty(true); };
  const setIn = (g, k, v) => { setF((x) => ({ ...x, [g]: { ...x[g], [k]: v } })); setDirty(true); };
  const toggleSource = (s) => setIn("auto_approve", "sources",
    f.auto_approve.sources.includes(s) ? f.auto_approve.sources.filter((x) => x !== s) : [...f.auto_approve.sources, s]);

  async function save() {
    setBusy(true);
    try {
      const d = await insightsApi.saveWorkflow({ ...f, required_fields: f.required_fields.split(",").map((x) => x.trim()).filter(Boolean) });
      setData(d); setF({ ...d.config, required_fields: d.config.required_fields.join(", ") }); setDirty(false);
      notify("Workflow saved. New documents follow these rules.", "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }
  async function recheck() {
    try { const r = await insightsApi.revalidate(); notify(`Rules re-checked on ${r.checked} waiting document(s).`, "ok"); load(false); }
    catch (e) { notify(e.message, "error"); }
  }

  return (
    <div className="workflow">
      <p className="muted page-lead">Every document goes through the same steps, whichever way it arrives. Rules run straight after reading; approval (by a person or automatically) can export the result.</p>
      <Pipeline stages={data.stages} go={go} />

      <div className="wf-grid">
        <section className="panel">
          <div className="panel-head"><h2>1 · Validate</h2>
            <label className="switch"><input type="checkbox" checked={f.validate} onChange={(e) => set("validate", e.target.checked)} /> Run checks</label></div>
          <p className="muted small">Each new document is checked. The result shows on the document and decides whether it can skip review.</p>
          <div className="watch-form flat-form">
            <label>Required fields <span className="muted">(comma separated field names)</span>
              <input value={f.required_fields} onChange={(e) => set("required_fields", e.target.value)} placeholder="invoice_number, invoice_date, total" spellCheck={false} disabled={!f.validate} />
            </label>
            <div className="two">
              <label>A field is “unsure” below
                <select value={f.min_confidence} onChange={(e) => set("min_confidence", Number(e.target.value))} disabled={!f.validate}>
                  {[0.4, 0.5, 0.6, 0.7, 0.8, 0.9].map((v) => <option key={v} value={v}>{Math.round(v * 100)}% confidence</option>)}
                </select>
              </label>
              <label>Unsure fields allowed
                <input type="number" min="0" max="50" value={f.max_low_fields} onChange={(e) => set("max_low_fields", e.target.value)} disabled={!f.validate} />
              </label>
            </div>
          </div>
        </section>

        <section className="panel">
          <div className="panel-head"><h2>2 · Auto-approve</h2>
            <label className="switch"><input type="checkbox" checked={f.auto_approve.enabled} disabled={!f.validate} onChange={(e) => setIn("auto_approve", "enabled", e.target.checked)} /> On</label></div>
          <p className="muted small">When every check passes, approve without a person looking at it. Off by default; turn it on once your learned layouts are reliable.</p>
          <div className="watch-form flat-form">
            <div className="label-like">Apply to documents from</div>
            <div className="watch-checks">
              {Object.entries(data.sources).map(([k, l]) => (
                <label key={k} className="check"><input type="checkbox" checked={f.auto_approve.sources.includes(k)} onChange={() => toggleSource(k)} disabled={!f.auto_approve.enabled} /> {l}</label>
              ))}
            </div>
            <label className="check"><input type="checkbox" checked={f.auto_approve.require_template} onChange={(e) => setIn("auto_approve", "require_template", e.target.checked)} disabled={!f.auto_approve.enabled} /> Only when it matches a learned layout</label>
            <label>Minimum layout match
              <select value={f.auto_approve.min_template_score} onChange={(e) => setIn("auto_approve", "min_template_score", Number(e.target.value))} disabled={!f.auto_approve.enabled || !f.auto_approve.require_template}>
                {[0.6, 0.7, 0.8, 0.9, 0.95].map((v) => <option key={v} value={v}>{Math.round(v * 100)}%</option>)}
              </select>
            </label>
          </div>
        </section>

        <section className="panel">
          <div className="panel-head"><h2>3 · Export on approve</h2>
            <label className="switch"><input type="checkbox" checked={f.export_on_approve.enabled} onChange={(e) => setIn("export_on_approve", "enabled", e.target.checked)} /> On</label></div>
          <p className="muted small">Write each approved document to a folder, for an ERP or accounting import to pick up.</p>
          <div className="watch-form flat-form">
            <label>Output folder
              <input value={f.export_on_approve.dir} onChange={(e) => setIn("export_on_approve", "dir", e.target.value)} placeholder="C:\Invoices\Approved   or   /data/export" spellCheck={false} disabled={!f.export_on_approve.enabled} />
            </label>
            <label>Format
              <select value={f.export_on_approve.format} onChange={(e) => setIn("export_on_approve", "format", e.target.value)} disabled={!f.export_on_approve.enabled}>
                <option value="json">JSON (fields + tables)</option>
                <option value="csv">CSV (one row per field)</option>
                <option value="both">Both</option>
              </select>
            </label>
          </div>
        </section>
      </div>

      <div className="wf-save">
        <button className="btn primary" disabled={busy || !dirty} onClick={save}>Save workflow</button>
        <button className="btn" disabled={busy || !dirty} onClick={() => load(true)}>Discard changes</button>
        <span className="spacer" />
        <button className="btn small" onClick={recheck} title="Run the rules again on documents still waiting for review">Re-check waiting documents</button>
      </div>

      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-head"><h2>Activity log</h2><span className="muted small">latest {data.events.length}</span></div>
        {!data.events.length ? <p className="empty">Nothing has happened yet.</p> : (
          <table className="table flat">
            <thead><tr><th>When</th><th>Step</th><th>Document</th><th>Detail</th></tr></thead>
            <tbody>
              {data.events.map((e, i) => (
                <tr key={i}>
                  <td className="nowrap">{fmtTime(e.at)}</td>
                  <td><span className={`ev-kind ${eventTone(e.kind)}`}>{EVENT_LABEL[e.kind] || e.kind}</span></td>
                  <td>{e.filename || <span className="muted">—</span>}</td>
                  <td>{e.message}</td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </section>
    </div>
  );
}
