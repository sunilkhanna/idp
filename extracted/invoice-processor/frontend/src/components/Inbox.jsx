import React, { useEffect, useState } from "react";
import { api } from "../api.js";
import { EngineSelect } from "./Upload.jsx";

const FILTERS = [
  ["needs_review", "Needs review"], ["processing", "Reading…"], ["approved", "Approved"],
  ["rejected", "Rejected"], ["failed", "Failed"], ["all", "All"],
];

/** Which filter bucket an inbox item belongs to. */
export const bucket = (it) =>
  it.state === "queued" || it.state === "processing" ? "processing"
    : it.state === "failed" ? "failed"
    : it.state === "duplicate" ? "duplicate"
    : it.review || "needs_review";

const fmtTime = (iso) => { try { return new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" }); } catch { return ""; } };
const kb = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);

function Settings({ status, engines, onSaved, notify, mode = "config", onConfigure }) {
  const cfg = status.config;
  const [f, setF] = useState(cfg);
  const [open, setOpen] = useState(mode === "config");
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (!open) setF(cfg); }, [cfg, open]);
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));

  async function save(enabled) {
    setBusy(true);
    try {
      onSaved(await api.batchConfig({ ...f, enabled }));
      notify(enabled ? `Watching ${f.path}. Drop invoices into it.` : "Folder watching paused.", "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }

  const ago = status.last_scan ? Math.max(0, Math.round(Date.now() / 1000 - status.last_scan)) : null;
  return (
    <section className="watch-card">
      <div className="watch-head">
        <span className={`dot ${status.error ? "bad" : cfg.enabled ? "live" : "off"}`} aria-hidden />
        <div className="watch-title">
          {cfg.enabled
            ? <><b>Watching</b> <code>{cfg.path}</code></>
            : <><b>Folder watching is off</b>{cfg.path && <> · <code>{cfg.path}</code></>}</>}
          <div className="muted small">
            {status.error ? <span className="err-text">{status.error}</span>
              : cfg.enabled ? `Checked ${ago == null ? "…" : ago <= 1 ? "just now" : `${ago}s ago`}${status.queued ? ` · ${status.queued} in queue` : ""}`
              : "Turn it on to read new files automatically."}
          </div>
        </div>
        <span className="spacer" />
        {cfg.enabled && <button className="btn small" onClick={() => api.batchScan()} title="Scan the folder right now">Scan now</button>}
        {cfg.path && <button className="btn small" onClick={() => save(!cfg.enabled)} disabled={busy}>{cfg.enabled ? "Pause" : "Resume"}</button>}
        {mode === "monitor"
          ? <button className="btn small" onClick={onConfigure}>Configure</button>
          : !open && <button className="btn small" onClick={() => setOpen(true)}>Edit settings</button>}
      </div>
      {open && (
        <form className="watch-form" onSubmit={(e) => { e.preventDefault(); save(true); }}>
          <label>Folder to watch
            <input value={f.path} onChange={(e) => set("path", e.target.value)} placeholder="C:\Invoices\Inbox   or   /data/inbox" spellCheck={false} />
          </label>
          <label>OCR engine
            <EngineSelect engines={engines} value={f.engine} onChange={(v) => set("engine", v)} />
          </label>
          <label>When a file is done
            <select value={f.after} onChange={(e) => set("after", e.target.value)}>
              <option value="move">Move it to a “processed” subfolder (failed ones go to “failed”)</option>
              <option value="keep">Leave it where it is</option>
              <option value="delete">Delete it (failed files are kept)</option>
            </select>
          </label>
          <div className="watch-checks">
            <label className="check"><input type="checkbox" checked={f.recursive} onChange={(e) => set("recursive", e.target.checked)} /> Include subfolders</label>
            <label className="check"><input type="checkbox" checked={f.skip_duplicates} onChange={(e) => set("skip_duplicates", e.target.checked)} /> Skip files identical to one already read</label>
          </div>
          <div className="watch-actions">
            <button className="btn primary" disabled={busy || !f.path.trim()}>{cfg.enabled ? "Save settings" : "Start watching"}</button>
            <span className="muted small">Files are read only after they stop changing, so half-copied files are safe. The folder must be visible to the machine running the backend.</span>
          </div>
        </form>
      )}
    </section>
  );
}

export default function Inbox({ batch, engines, onBatch, onOpen, onReviewNext, notify, mode = "monitor", onConfigure, onMonitor }) {
  const [filter, setFilter] = useState("needs_review");
  if (!batch) return <p className="empty pad">Loading…</p>;
  const { status, items } = batch;
  const counts = { all: items.length };
  items.forEach((it) => { const b = bucket(it); counts[b] = (counts[b] || 0) + 1; });
  const shown = items.filter((it) => filter === "all" || bucket(it) === filter);
  const act = (fn) => fn().then(onBatch).catch((e) => notify(e.message, "error"));

  if (mode === "config") {
    return (
      <div className="inbox">
        <p className="muted page-lead">Point the app at a folder. Every PDF or image that lands in it is read automatically, checked by the workflow rules, and queued for review.</p>
        <Settings status={status} engines={engines} onSaved={onBatch} notify={notify} mode="config" />
        <div className="cards how-cards">
          <div className="card"><h3>Safe intake</h3><p className="muted">A file is only taken once its size and timestamp stop changing. Temp files (<code>~$x</code>, <code>.part</code>, <code>.crdownload</code>, hidden) are ignored.</p></div>
          <div className="card"><h3>After reading</h3><p className="muted">Files move to <code>processed/</code> (failures to <code>failed/</code>), stay in place, or are deleted. Failed files are never deleted.</p></div>
          <div className="card"><h3>Docker</h3><p className="muted">The folder must be visible to the backend. <code>docker-compose.yml</code> maps <code>./inbox</code> to <code>/inbox</code>.</p></div>
        </div>
        <p><button className="btn" onClick={onMonitor}>Open directory monitor →</button></p>
      </div>
    );
  }

  const sc = status.counts || {};
  return (
    <div className="inbox">
      <Settings status={status} engines={engines} onSaved={onBatch} notify={notify} mode="monitor" onConfigure={onConfigure} />
      <div className="stat-strip">
        <div><b>{status.queued || 0}</b><span>in queue</span></div>
        <div><b>{counts.needs_review || 0}</b><span>needs review</span></div>
        <div><b>{counts.approved || 0}</b><span>approved</span></div>
        <div><b>{counts.failed || 0}</b><span>failed</span></div>
        <div><b>{sc.duplicate || 0}</b><span>duplicates skipped</span></div>
      </div>

      <div className="inbox-bar">
        <div className="seg" role="tablist" aria-label="Filter">
          {FILTERS.map(([k, l]) => (
            <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>
              {l}{counts[k] ? <span className="count">{counts[k]}</span> : null}
            </button>
          ))}
        </div>
        <span className="spacer" />
        {(counts.approved || 0) > 0 && (
          <>
            <a className="btn small" href={api.batchExportUrl("csv")} title="All approved documents in one CSV">⇩ Approved CSV</a>
            <a className="btn small" href={api.batchExportUrl("json")}>JSON</a>
          </>
        )}
        <button className="btn primary" disabled={!counts.needs_review} onClick={onReviewNext}>
          Review next{counts.needs_review ? ` (${counts.needs_review})` : ""} →
        </button>
      </div>

      {!shown.length ? (
        <p className="empty pad">
          {filter === "needs_review"
            ? (status.config.enabled ? "Nothing waiting for review. New files dropped into the folder appear here once they are read." : "Nothing waiting for review.")
            : "Nothing here."}
        </p>
      ) : (
        <table className="table inbox-table">
          <thead><tr><th>File</th><th>Arrived</th><th>Found</th><th>Layout</th><th>State</th><th /></tr></thead>
          <tbody>
            {shown.map((it) => {
              const b = bucket(it);
              return (
                <tr key={it.id}>
                  <td>
                    {it.doc_id && b !== "failed"
                      ? <button className="link" onClick={() => onOpen(it)}>{it.name}</button> : it.name}
                    <div className="muted small">{kb(it.size)}{it.engine_used ? ` · ${it.engine_used}` : ""}</div>
                  </td>
                  <td className="nowrap">{fmtTime(it.added)}</td>
                  <td>
                    {it.fields != null ? (
                      <>{it.fields} field{it.fields === 1 ? "" : "s"}{it.tables ? ` · ${it.tables} table${it.tables === 1 ? "" : "s"}` : ""}
                        {it.low > 0 && <span className="tag warn" title="Fields the app is unsure about"> {it.low} unsure</span>}</>
                    ) : <span className="muted">—</span>}
                  </td>
                  <td>{it.template || (it.fields != null ? <span className="muted">new</span> : "")}</td>
                  <td>
                    {b === "processing" && <span className="tag"><span className="spin" aria-hidden /> {it.state === "queued" ? "queued" : "reading"}</span>}
                    {b === "needs_review" && <span className="tag warn">needs review</span>}
                    {b === "approved" && <span className="tag st-reviewed">approved</span>}
                    {b === "rejected" && <span className="tag danger-tag">rejected</span>}
                    {b === "failed" && <span className="tag danger-tag" title={it.error}>failed</span>}
                    {b === "duplicate" && <span className="tag" title={it.note}>duplicate</span>}
                    {(b === "failed" || it.note) && <div className="muted small err-line">{b === "failed" ? it.error : it.note}</div>}
                  </td>
                  <td className="right nowrap">
                    {it.doc_id && b !== "failed" && b !== "processing" && (
                      <button className={`btn small ${b === "needs_review" ? "primary" : ""}`} onClick={() => onOpen(it)}>
                        {b === "needs_review" ? "Review" : "Open"}
                      </button>
                    )}{" "}
                    {(b === "failed" || b === "duplicate") && <button className="btn small" onClick={() => act(() => api.batchRetry(it.id))}>{b === "failed" ? "Retry" : "Read anyway"}</button>}{" "}
                    {b !== "processing" && b !== "needs_review" && <button className="btn small" title="Remove from this list (the document itself is kept)" onClick={() => act(() => api.batchForget(it.id))}>✕</button>}
                  </td>
                </tr>
              );
            })}
          </tbody>
        </table>
      )}
    </div>
  );
}
