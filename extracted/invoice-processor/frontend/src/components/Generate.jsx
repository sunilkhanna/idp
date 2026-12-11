import React, { useEffect, useState } from "react";
import { insightsApi } from "../api.js";

const FORMATS = [
  ["summary_csv", "Summary CSV", "One row per invoice, one column per field (invoice number, date, total…). Best for spreadsheets and ERP import."],
  ["lines_csv", "Line items CSV", "Every table row from every invoice, with the invoice it came from."],
  ["fields_csv", "Fields CSV (long)", "One row per extracted field, with label, type and confidence."],
  ["json", "JSON", "Everything: fields and tables for each invoice, for integrations."],
];

export default function Generate({ notify }) {
  const [o, setO] = useState({ format: "summary_csv", status: "approved", source: "all", from: "", to: "", q: "" });
  const [prev, setPrev] = useState(null);
  const [loading, setLoading] = useState(false);
  const [sources, setSources] = useState({ upload: "Manual upload", watch: "Directory", email: "Email" });
  useEffect(() => { insightsApi.workflow().then((w) => setSources(w.sources)).catch(() => {}); }, []);
  const set = (k, v) => setO((x) => ({ ...x, [k]: v }));

  useEffect(() => {
    let live = true;
    setLoading(true);
    const t = setTimeout(() => insightsApi.preview(o)
      .then((p) => live && setPrev(p)).catch((e) => live && (setPrev(null), notify(e.message, "error")))
      .finally(() => live && setLoading(false)), 250);
    return () => { live = false; clearTimeout(t); };
  }, [o]); // eslint-disable-line react-hooks/exhaustive-deps

  const cols = prev?.columns?.length ? prev.columns : prev?.sample?.[0] ? Object.keys(prev.sample[0]) : [];
  const shownCols = cols.slice(0, 9);

  return (
    <div className="generate">
      <p className="muted page-lead">Build one export file from many documents. Pick what to include, check the preview, then generate.</p>
      <div className="gen-grid">
        <section className="panel">
          <div className="panel-head"><h2>Output</h2></div>
          <div className="formats" role="radiogroup" aria-label="Format">
            {FORMATS.map(([k, l, d]) => (
              <label key={k} className={`fmt${o.format === k ? " on" : ""}`}>
                <input type="radio" name="fmt" checked={o.format === k} onChange={() => set("format", k)} />
                <span><b>{l}</b><span className="muted small">{d}</span></span>
              </label>
            ))}
          </div>
        </section>

        <section className="panel">
          <div className="panel-head"><h2>Include</h2></div>
          <div className="watch-form flat-form">
            <div className="two">
              <label>Status
                <select value={o.status} onChange={(e) => set("status", e.target.value)}>
                  <option value="approved">Approved</option>
                  <option value="needs_review">Needs review</option>
                  <option value="rejected">Rejected</option>
                  <option value="all">All</option>
                </select>
              </label>
              <label>Source
                <select value={o.source} onChange={(e) => set("source", e.target.value)}>
                  <option value="all">All sources</option>
                  {Object.entries(sources).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
                </select>
              </label>
            </div>
            <div className="two">
              <label>From <input type="date" value={o.from} onChange={(e) => set("from", e.target.value)} /></label>
              <label>To <input type="date" value={o.to} onChange={(e) => set("to", e.target.value)} /></label>
            </div>
            <label>File or layout name contains
              <input value={o.q} onChange={(e) => set("q", e.target.value)} placeholder="e.g. acme" />
            </label>
          </div>
          <div className="gen-go">
            <div>
              <div className="tile-value">{prev ? prev.documents : "…"}</div>
              <div className="muted small">document{prev?.documents === 1 ? "" : "s"} · {prev ? prev.rows : "…"} row{prev?.rows === 1 ? "" : "s"}{loading ? " · updating…" : ""}</div>
            </div>
            <a className={`btn primary${!prev?.documents ? " disabled" : ""}`} aria-disabled={!prev?.documents}
              href={prev?.documents ? insightsApi.generateUrl(o) : undefined}
              onClick={(e) => { if (!prev?.documents) e.preventDefault(); else notify("Generating your file…", "ok"); }}>
              ⇩ Generate {FORMATS.find((f) => f[0] === o.format)[1]}
            </a>
          </div>
        </section>
      </div>

      <section className="panel" style={{ marginTop: 18 }}>
        <div className="panel-head"><h2>Preview</h2><span className="muted small">first {prev?.sample?.length || 0} row(s){cols.length > shownCols.length ? ` · ${cols.length} columns, showing ${shownCols.length}` : ""}</span></div>
        {!prev ? <p className="empty">Loading…</p> : !prev.sample.length ? (
          <p className="empty">Nothing matches. Try another status (most documents start as “Needs review”) or widen the dates.</p>
        ) : o.format === "json" ? (
          <pre className="json-prev">{JSON.stringify(prev.sample.slice(0, 2), null, 2)}</pre>
        ) : (
          <div className="grid-wrap" style={{ maxHeight: 360 }}>
            <table className="table flat preview-table">
              <thead><tr>{shownCols.map((c) => <th key={c}>{c}</th>)}</tr></thead>
              <tbody>{prev.sample.map((r, i) => <tr key={i}>{shownCols.map((c) => <td key={c}>{String(r[c] ?? "")}</td>)}</tr>)}</tbody>
            </table>
          </div>
        )}
      </section>
    </div>
  );
}
