import React, { useEffect, useState } from "react";
import { api, insightsApi } from "../api.js";
import { ReviewTag } from "./Dashboard.jsx";

const SOURCE_LABEL = { upload: "Manual upload", watch: "Directory", email: "Email" };

export function DocumentsList({ onOpen, onError }) {
  const [docs, setDocs] = useState(null);
  const [q, setQ] = useState("");
  const [status, setStatus] = useState("all");
  const [source, setSource] = useState("all");
  const load = () => insightsApi.documents().then(setDocs).catch((e) => onError(e.message));
  useEffect(() => { load(); }, []); // eslint-disable-line

  if (!docs) return <p className="empty pad">Loading…</p>;
  if (!docs.length) return <p className="empty pad">No documents yet. Upload one to get started.</p>;
  const counts = { all: docs.length };
  docs.forEach((d) => { counts[d.review] = (counts[d.review] || 0) + 1; });
  const term = q.trim().toLowerCase();
  const shown = docs.filter((d) => (status === "all" || d.review === status) && (source === "all" || d.source === source)
    && (!term || d.filename.toLowerCase().includes(term) || (d.template?.name || "").toLowerCase().includes(term)));
  return (
    <>
      <div className="inbox-bar">
        <div className="seg" role="tablist" aria-label="Status">
          {[["all", "All"], ["needs_review", "Needs review"], ["approved", "Approved"], ["rejected", "Rejected"]].map(([k, l]) => (
            <button key={k} role="tab" aria-selected={status === k} className={status === k ? "on" : ""} onClick={() => setStatus(k)}>
              {l}{counts[k] ? <span className="count">{counts[k]}</span> : null}
            </button>
          ))}
        </div>
        <select className="filter-select" value={source} onChange={(e) => setSource(e.target.value)} aria-label="Source">
          <option value="all">All sources</option>
          {[...new Set([...Object.keys(SOURCE_LABEL), ...docs.map((d) => d.source)])].map((k) => <option key={k} value={k}>{SOURCE_LABEL[k] || docs.find((d) => d.source === k)?.source_info?.integration || k}</option>)}
        </select>
        <span className="spacer" />
        <input className="search" value={q} onChange={(e) => setQ(e.target.value)} placeholder="Search file or layout…" />
      </div>
      {!shown.length ? <p className="empty pad">Nothing matches.</p> : (
        <table className="table">
          <thead><tr><th>File</th><th>Uploaded</th><th>Source</th><th>Fields</th><th>Layout</th><th>Checks</th><th>Status</th><th>Sent to</th><th /></tr></thead>
          <tbody>
            {shown.map((d) => (
              <tr key={d.id}>
                <td><button className="link" onClick={() => api.get(d.id).then(onOpen).catch((e) => onError(e.message))}>{d.filename}</button>
                  <div className="muted small">{d.pages} page{d.pages === 1 ? "" : "s"}{d.engine ? ` · ${d.engine}` : ""}</div></td>
                <td className="nowrap">{new Date(d.created).toLocaleString([], { dateStyle: "short", timeStyle: "short" })}</td>
                <td>{SOURCE_LABEL[d.source] || d.source_info?.integration || d.source}</td>
                <td>{d.fields}{d.tables ? ` · ${d.tables} tbl` : ""}{d.low > 0 && <span className="tag warn"> {d.low} unsure</span>}</td>
                <td>{d.template ? d.template.name : <span className="muted">new</span>}</td>
                <td>{d.workflow.passed == null ? <span className="muted">—</span>
                  : d.workflow.passed ? <span className="tag st-reviewed">✓ passed</span>
                  : <span className="tag warn" title={d.workflow.failed.join(", ")}>! {d.workflow.failed.length} failed</span>}</td>
                <td><ReviewTag r={d} /></td>
                <td>{Object.entries(d.sent || {}).map(([k, v]) => (
                  <div key={k} className="small">{v.ok ? <span className="tag st-reviewed" title={v.ref}>✓ {k.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase())}</span>
                    : <span className="tag danger-tag">✕ {k.replace(/_/g, " ")}</span>}</div>))}
                  {!Object.keys(d.sent || {}).length && <span className="muted">—</span>}</td>
                <td className="right nowrap">
                  <a className="btn small" href={api.exportUrl(d.id, "csv")}>CSV</a>{" "}
                  <a className="btn small" href={api.exportUrl(d.id, "json")}>JSON</a>{" "}
                  <button className="btn small danger" onClick={() => confirm(`Delete ${d.filename}?`) && api.remove(d.id).then(load)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </>
  );
}

export function TemplatesList({ onError }) {
  const [t, setT] = useState(null);
  const load = () => api.templates().then(setT).catch((e) => onError(e.message));
  useEffect(() => { load(); }, []); // eslint-disable-line

  if (!t) return <p className="empty pad">Loading…</p>;
  if (!t.length) return <p className="empty pad">Nothing learned yet. Review a document and press <b>Save &amp; learn</b>.</p>;
  return (
    <div className="cards">
      {t.map((x) => (
        <div className="card" key={x.id}>
          <h3>{x.name}</h3>
          <p className="muted">Learned from {x.samples} document{x.samples === 1 ? "" : "s"} · {x.fields} fields</p>
          <div className="chips">{x.labels.map((l) => <span className="tag" key={l}>{l}</span>)}</div>
          {x.negatives.length > 0 && (
            <p className="muted small">Ignores: {x.negatives.join(", ")}</p>
          )}
          <button className="btn small danger" onClick={() => confirm(`Forget "${x.name}"?`) && api.removeTemplate(x.id).then(load)}>Forget layout</button>
        </div>
      ))}
    </div>
  );
}
