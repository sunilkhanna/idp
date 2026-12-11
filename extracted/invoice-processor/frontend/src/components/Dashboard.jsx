import React, { useEffect, useState } from "react";
import { insightsApi } from "../api.js";

const SOURCE_LABEL = { upload: "Manual upload", watch: "Directory", email: "Email" };
const pct = (x) => (x == null ? "—" : `${Math.round(x * 100)}%`);
const ago = (iso) => {
  if (!iso) return "never";
  const s = Math.max(0, (Date.now() - new Date(typeof iso === "number" ? iso * 1000 : iso).getTime()) / 1000);
  if (s < 60) return "just now";
  if (s < 3600) return `${Math.round(s / 60)} min ago`;
  if (s < 86400) return `${Math.round(s / 3600)} h ago`;
  return `${Math.round(s / 86400)} d ago`;
};
export const EVENT_LABEL = {
  processed: "Read", needs_review: "To review", auto_approved: "Auto-approved", approved: "Approved",
  rejected: "Rejected", exported: "Exported", export_failed: "Export failed", generated: "Generated",
  config: "Settings", revalidated: "Re-checked",
};
export const eventTone = (k) => ({ auto_approved: "ok", approved: "ok", exported: "ok", rejected: "bad", export_failed: "bad", needs_review: "warn" }[k] || "");

function Tile({ label, value, sub, tone, onClick }) {
  const Tag = onClick ? "button" : "div";
  return (
    <Tag className={`tile${onClick ? " clickable" : ""}`} onClick={onClick}>
      <span className="tile-label">{label}</span>
      <span className="tile-value">{value}</span>
      {sub && <span className={`tile-sub ${tone || ""}`}>{sub}</span>}
    </Tag>
  );
}

/** Single-series column chart: documents received per day, hover for the exact numbers. */
function Throughput({ daily }) {
  const [hover, setHover] = useState(null);
  const W = 640, H = 180, pad = { l: 28, r: 8, t: 10, b: 24 };
  const max = Math.max(1, ...daily.map((d) => d.received));
  const step = Math.ceil(max / 4) || 1;
  const top = step * 4;
  const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
  const bw = iw / daily.length;
  const y = (v) => pad.t + ih - (v / top) * ih;
  const label = (iso) => new Date(iso + "T00:00:00").toLocaleDateString([], { day: "numeric", month: "short" });
  return (
    <div className="viz-root chart-wrap">
      <svg viewBox={`0 0 ${W} ${H}`} className="chart" role="img" aria-label="Documents received per day, last 14 days">
        {[0, 1, 2, 3, 4].map((i) => (
          <g key={i}>
            <line x1={pad.l} x2={W - pad.r} y1={y(i * step)} y2={y(i * step)} className="grid-line" />
            <text x={pad.l - 6} y={y(i * step) + 4} className="axis-text" textAnchor="end">{i * step}</text>
          </g>
        ))}
        {daily.map((d, i) => {
          const x = pad.l + i * bw + 3, w = Math.max(2, bw - 6), h = (d.received / top) * ih;
          return (
            <g key={d.date} onMouseEnter={() => setHover(i)} onMouseLeave={() => setHover(null)}>
              <rect x={pad.l + i * bw} y={pad.t} width={bw} height={ih} fill="transparent" />
              {h > 0 && <path className={`bar${hover === i ? " hot" : ""}`}
                d={`M${x},${y(0)} V${y(d.received) + Math.min(4, h)} q0,-${Math.min(4, h)} ${Math.min(4, w / 2)},-${Math.min(4, h)} H${x + w - Math.min(4, w / 2)} q${Math.min(4, w / 2)},0 ${Math.min(4, w / 2)},${Math.min(4, h)} V${y(0)} Z`} />}
              {(i % 2 === 1 || daily.length <= 7) && <text x={pad.l + i * bw + bw / 2} y={H - 6} className="axis-text" textAnchor="middle">{label(d.date)}</text>}
            </g>
          );
        })}
        <line x1={pad.l} x2={W - pad.r} y1={y(0)} y2={y(0)} className="base-line" />
      </svg>
      {hover != null && (
        <div className="chart-tip" style={{ left: `${((pad.l + hover * bw + bw / 2) / W) * 100}%` }}>
          <b>{label(daily[hover].date)}</b>
          <div>{daily[hover].received} received</div>
          <div className="muted">{daily[hover].approved} approved</div>
        </div>
      )}
    </div>
  );
}

function StatusBar({ t }) {
  const parts = [
    ["needs_review", "Needs review", t.needs_review, "st-warning", "●"],
    ["approved", "Approved", t.approved, "st-good", "✓"],
    ["rejected", "Rejected", t.rejected, "st-critical", "✕"],
  ];
  const total = parts.reduce((n, p) => n + p[2], 0);
  return (
    <div className="viz-root">
      <div className="seg-bar" role="img" aria-label={parts.map((p) => `${p[1]} ${p[2]}`).join(", ")}>
        {total === 0 ? <span className="seg-empty" /> : parts.filter((p) => p[2]).map((p) => (
          <span key={p[0]} className={p[3]} style={{ flexGrow: p[2] }} title={`${p[1]}: ${p[2]}`} />
        ))}
      </div>
      <ul className="legend">
        {parts.map((p) => (
          <li key={p[0]}><span className={`sw ${p[3]}`} aria-hidden>{p[4]}</span>{p[1]} <b>{p[2]}</b>
            <span className="muted"> {total ? Math.round((p[2] / total) * 100) : 0}%</span></li>
        ))}
      </ul>
    </div>
  );
}

function Sources({ by, labels }) {
  const max = Math.max(1, ...Object.values(by));
  return (
    <ul className="hbars viz-root">
      {Object.keys(by).map((k) => [k, labels[k] || SOURCE_LABEL[k] || k]).map(([k, l]) => (
        <li key={k} title={`${l}: ${by[k] || 0}`}>
          <span className="hb-label">{l}</span>
          <span className="hb-track"><span className="hb-fill" style={{ width: `${((by[k] || 0) / max) * 100}%` }} /></span>
          <b className="hb-val">{by[k] || 0}</b>
        </li>
      ))}
    </ul>
  );
}

export default function Dashboard({ go, onOpenDoc, onReviewNext, notify }) {
  const [d, setD] = useState(null);
  useEffect(() => {
    let live = true;
    const load = () => insightsApi.dashboard().then((x) => live && setD(x)).catch((e) => live && notify(e.message, "error"));
    load();
    const t = setInterval(load, 5000);
    return () => { live = false; clearInterval(t); };
  }, []); // eslint-disable-line react-hooks/exhaustive-deps

  if (!d) return <p className="empty pad">Loading…</p>;
  const t = d.totals, dir = d.monitors.directory, wf = d.workflow;
  const reviewed = t.approved + t.rejected;

  return (
    <div className="dash">
      <div className="dash-actions">
        <button className="btn primary" onClick={() => go("workspace")}>+ Process an invoice</button>
        <button className="btn" disabled={!t.needs_review} onClick={onReviewNext}>Review next ({t.needs_review})</button>
        <button className="btn" onClick={() => go("generate")}>Generate export</button>
      </div>

      <div className="tiles">
        <Tile label="Documents" value={t.documents} sub={`${t.pages} page${t.pages === 1 ? "" : "s"} read`} onClick={() => go("documents")} />
        <Tile label="Waiting for review" value={t.needs_review} sub={t.reading ? `${t.reading} being read now` : "queue"} tone={t.needs_review ? "warn" : ""} onClick={onReviewNext} />
        <Tile label="Approved" value={t.approved} sub={`${t.auto_approved} automatically`} tone="ok" />
        <Tile label="Avg. confidence" value={pct(t.avg_confidence)} sub={`${t.low_fields} unsure field${t.low_fields === 1 ? "" : "s"}`} />
        <Tile label="Failed reads" value={t.failed} sub="directory + email" tone={t.failed ? "bad" : ""} />
        <Tile label="Learned layouts" value={t.templates} sub={reviewed ? `${reviewed} reviewed so far` : "none reviewed yet"} onClick={() => go("templates")} />
      </div>

      <div className="dash-grid">
        <section className="panel span-2">
          <div className="panel-head"><h2>Documents received</h2><span className="muted small">last 14 days</span></div>
          <Throughput daily={d.daily} />
        </section>

        <section className="panel">
          <div className="panel-head"><h2>Review status</h2></div>
          <StatusBar t={t} />
          <div className="panel-head" style={{ marginTop: 18 }}><h2>By source</h2></div>
          <Sources by={d.by_source} labels={d.source_labels || SOURCE_LABEL} />
        </section>

        <section className="panel span-2">
          <div className="panel-head"><h2>Recent documents</h2><button className="link small" onClick={() => go("documents")}>All documents</button></div>
          {!d.recent.length ? <p className="empty">No documents yet. Upload one, or set up a directory or mailbox to read them automatically.</p> : (
            <table className="table flat">
              <thead><tr><th>File</th><th>Source</th><th>Found</th><th>Confidence</th><th>Status</th></tr></thead>
              <tbody>
                {d.recent.map((r) => (
                  <tr key={r.id}>
                    <td><button className="link" onClick={() => onOpenDoc(r.id)}>{r.filename}</button><div className="muted small">{ago(r.created)}</div></td>
                    <td>{(d.source_labels || SOURCE_LABEL)[r.source] || r.source}</td>
                    <td>{r.fields} fields{r.tables ? ` · ${r.tables} table${r.tables === 1 ? "" : "s"}` : ""}</td>
                    <td>{pct(r.confidence)}{r.low > 0 && <span className="tag warn"> {r.low} unsure</span>}</td>
                    <td><ReviewTag r={r} /></td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </section>

        <div className="dash-col">
        <section className="panel">
          <div className="panel-head"><h2>Monitors</h2></div>
          <ul className="monitors">
            <li>
              <span className={`dot ${dir.error ? "bad" : dir.enabled ? "live" : "off"}`} aria-hidden />
              <div>
                <b>Directory</b> {dir.path ? <code>{dir.path}</code> : <span className="muted">not set up</span>}
                <div className="muted small">{dir.error ? <span className="err-text">{dir.error}</span> : dir.enabled ? `Watching · checked ${ago(dir.last_scan)}${dir.queued ? ` · ${dir.queued} queued` : ""}` : "Off"}</div>
              </div>
              <button className="btn small" onClick={() => go(dir.path ? "dir-monitor" : "dir-config")}>{dir.path ? "Monitor" : "Set up"}</button>
            </li>
            {d.monitors.email.map((a) => (
              <li key={a.id}>
                <span className={`dot ${a.lastError ? "bad" : a.enabled && a.connected ? "live" : "off"}`} aria-hidden />
                <div>
                  <b>{a.label}</b> {a.connectedEmail && <code>{a.connectedEmail}</code>}
                  <div className="muted small">{a.lastError ? <span className="err-text">{a.lastError}</span> : !a.connected ? "Not connected" : a.enabled ? `Checked ${ago(a.lastChecked)}` : "Paused"}</div>
                </div>
                <button className="btn small" onClick={() => go("email-monitor")}>Monitor</button>
              </li>
            ))}
            {!d.monitors.email.length && (
              <li>
                <span className="dot off" aria-hidden />
                <div><b>Email</b> <span className="muted">no mailbox connected</span></div>
                <button className="btn small" onClick={() => go("email-config")}>Set up</button>
              </li>
            )}
          </ul>
          <div className="wf-summary">
            <span className={`tag ${wf.auto_approve.enabled ? "st-reviewed" : ""}`}>Auto-approve {wf.auto_approve.enabled ? "on" : "off"}</span>
            <span className={`tag ${wf.export_on_approve.enabled ? "st-reviewed" : ""}`}>Export on approve {wf.export_on_approve.enabled ? "on" : "off"}</span>
            <button className="link small" onClick={() => go("workflow")}>Workflow settings</button>
          </div>
        </section>

        <section className="panel">
          <div className="panel-head"><h2>Activity</h2><button className="link small" onClick={() => go("workflow")}>Full log</button></div>
          {!d.events.length ? <p className="empty">Nothing yet.</p> : (
            <ul className="events">
              {d.events.slice(0, 8).map((e, i) => (
                <li key={i}>
                  <span className={`ev-kind ${eventTone(e.kind)}`}>{EVENT_LABEL[e.kind] || e.kind}</span>
                  <div><div className="ev-msg">{e.filename ? <b>{e.filename}</b> : null} {e.message}</div>
                    <div className="muted small">{ago(e.at)}</div></div>
                </li>
              ))}
            </ul>
          )}
        </section>
        </div>
      </div>
    </div>
  );
}

export function ReviewTag({ r }) {
  if (r.review === "approved") return <span className="tag st-reviewed">✓ {r.workflow?.auto_approved ? "auto-approved" : "approved"}</span>;
  if (r.review === "rejected") return <span className="tag danger-tag">✕ rejected</span>;
  return <span className="tag warn" title={r.workflow?.failed?.length ? `Failed: ${r.workflow.failed.join(", ")}` : undefined}>● needs review</span>;
}
