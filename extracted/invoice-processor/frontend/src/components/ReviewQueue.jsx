import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { api, reviewApi } from "../api.js";

const FILTERS = [["exceptions", "Exceptions"], ["clean", "Clean"], ["all", "All waiting"]];
const ago = (iso) => { try { const s = (Date.now() - new Date(iso).getTime()) / 1000; return s < 3600 ? `${Math.max(1, Math.round(s / 60))} min` : s < 86400 ? `${Math.round(s / 3600)} h` : `${Math.round(s / 86400)} d`; } catch { return ""; } };
const pct = (x) => (x == null ? "—" : `${Math.round(x * 100)}%`);
const pretty = (n) => n.replace(/_/g, " ").replace(/^\w/, (c) => c.toUpperCase());

/** The page image with the extracted boxes drawn on it; unsure values are dashed amber. */
function PagePreview({ doc, focus }) {
  const wrap = useRef(null);
  const [w, setW] = useState(520);
  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    const ro = new ResizeObserver(() => setW(el.clientWidth));
    ro.observe(el); setW(el.clientWidth);
    return () => ro.disconnect();
  }, []);
  const page = doc.pages?.[0];
  if (!page) return <div ref={wrap} className="rq-page empty pad">No page image.</div>;
  const k = w / page.width;
  const box = (b, cls, key) => b && <div key={key} className={cls} style={{ left: b[0] * k, top: b[1] * k, width: b[2] * k, height: b[3] * k }} />;
  return (
    <div ref={wrap} className="rq-page">
      <div style={{ position: "relative", width: w, height: page.height * k }}>
        <img src={api.pageUrl(doc.id, 0)} alt={`Page 1 of ${doc.filename}`} style={{ width: w, display: "block" }} />
        {(doc.fields || []).filter((f) => (f.page ?? 0) === 0).map((f) => (
          <React.Fragment key={f.id}>
            {box(f.key.bbox, "rq-k", "k")}
            {box(f.value.bbox, `rq-v${(f.confidence ?? 1) < 0.6 ? " low" : ""}${focus === f.id ? " focus" : ""}`, "v")}
          </React.Fragment>
        ))}
      </div>
    </div>
  );
}

export default function ReviewQueue({ notify, onOpenInEditor }) {
  const [filter, setFilter] = useState("exceptions");
  const [data, setData] = useState(null);
  const [cur, setCur] = useState(null);           // doc id shown on the right
  const [doc, setDoc] = useState(null);
  const [cmp, setCmp] = useState(null);
  const [sel, setSel] = useState(new Set());
  const [busy, setBusy] = useState(false);
  const listRef = useRef(null);

  const load = useCallback(async (keepCur) => {
    try {
      const d = await reviewApi.queue(filter);
      setData(d);
      setSel((s) => new Set([...s].filter((id) => d.items.some((i) => i.id === id))));
      setCur((c) => (keepCur && c && d.items.some((i) => i.id === c) ? c : d.items[0]?.id || null));
      return d;
    } catch (e) { notify(e.message, "error"); }
  }, [filter, notify]);
  useEffect(() => { load(false); }, [filter]); // eslint-disable-line react-hooks/exhaustive-deps
  useEffect(() => { const t = setInterval(() => load(true), 8000); return () => clearInterval(t); }, [load]);

  useEffect(() => {
    if (!cur) { setDoc(null); setCmp(null); return; }
    let live = true;
    setDoc(null); setCmp(null);
    api.get(cur).then((d) => live && setDoc(d)).catch(() => {});
    reviewApi.compare(cur).then((c) => live && setCmp(c)).catch(() => {});
    return () => { live = false; };
  }, [cur]);
  useEffect(() => { listRef.current?.querySelector(".rq-item.on")?.scrollIntoView({ block: "nearest" }); }, [cur]);

  const items = data?.items || [];
  const idx = items.findIndex((i) => i.id === cur);
  const item = items[idx];
  const move = (d) => { if (!items.length) return; setCur(items[Math.max(0, Math.min(items.length - 1, (idx < 0 ? 0 : idx) + d))].id); };
  const nextException = useCallback(async () => {
    const after = items.slice(idx + 1).find((i) => i.exception) || items.slice(0, Math.max(0, idx)).find((i) => i.exception);
    if (after) return setCur(after.id);
    if (filter !== "exceptions") {
      const d = await reviewApi.queue("exceptions");
      if (d.items.length) { setFilter("exceptions"); return; }
    }
    notify("No exceptions left in the queue.", "ok");
  }, [items, idx, filter, notify]);

  async function act(ids, action) {
    if (!ids.length) return;
    if (ids.length > 1 && !confirm(`${action === "approve" ? "Approve" : "Reject"} ${ids.length} documents?`)) return;
    setBusy(true);
    try {
      const r = await reviewApi.bulk(ids, action);
      notify(`${action === "approve" ? "Approved" : "Rejected"} ${r.done}${r.failed ? `, ${r.failed} skipped` : ""}.`, r.failed ? "warn" : "ok");
      const nextId = items.slice(idx + 1).find((i) => !ids.includes(i.id))?.id || items.find((i) => !ids.includes(i.id))?.id || null;
      setSel(new Set());
      const d = await load(true);
      if (d) setCur(d.items.some((i) => i.id === nextId) ? nextId : d.items[0]?.id || null);
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }
  const toggle = (id) => setSel((s) => { const n = new Set(s); n.has(id) ? n.delete(id) : n.add(id); return n; });

  // keyboard: J/K or ↓/↑ move · A approve · X reject · E next exception · Space select · Enter open in editor
  useEffect(() => {
    const on = (e) => {
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName) || e.ctrlKey || e.metaKey || busy) return;
      const k = e.key.toLowerCase();
      if (k === "j" || e.key === "ArrowDown") { e.preventDefault(); move(1); }
      else if (k === "k" || e.key === "ArrowUp") { e.preventDefault(); move(-1); }
      else if (k === "a" && item) act(sel.size ? [...sel] : [item.id], "approve");
      else if (k === "x" && item) act(sel.size ? [...sel] : [item.id], "reject");
      else if (k === "e") nextException();
      else if (e.key === " " && item) { e.preventDefault(); toggle(item.id); }
      else if (e.key === "Enter" && item) onOpenInEditor(item);
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  });

  const lowField = useMemo(() => (doc?.fields || []).find((f) => (f.confidence ?? 1) < 0.6)?.id, [doc]);
  if (!data) return <p className="empty pad">Loading…</p>;
  const c = data.counts;
  const cleanIds = items.filter((i) => !i.exception).map((i) => i.id);

  return (
    <div className="rq">
      <div className="inbox-bar rq-bar">
        <div className="seg" role="tablist" aria-label="Filter">
          {FILTERS.map(([k, l]) => (
            <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>
              {l}<span className="count">{c[k === "all" ? "all" : k]}</span>
            </button>
          ))}
        </div>
        <span className="spacer" />
        <button className="btn" disabled={busy || !c.exceptions} onClick={nextException} title="Jump to the next document that needs attention (E)">⚑ Next exception</button>
        <button className="btn" disabled={busy || !sel.size} onClick={() => act([...sel], "reject")}>✕ Reject {sel.size || ""}</button>
        <button className="btn primary" disabled={busy || !sel.size} onClick={() => act([...sel], "approve")}>✓ Approve {sel.size || ""} selected</button>
      </div>

      {!items.length ? (
        <p className="empty pad">{filter === "exceptions" ? "No exceptions. Everything waiting passed the checks." : "Nothing is waiting for review."}</p>
      ) : (
        <div className="rq-split">
          <div className="rq-list" ref={listRef}>
            <div className="rq-listhead">
              <label className="check"><input type="checkbox" checked={sel.size === items.length} onChange={(e) => setSel(e.target.checked ? new Set(items.map((i) => i.id)) : new Set())} /> All</label>
              {cleanIds.length > 0 && <button className="link small" onClick={() => setSel(new Set(cleanIds))}>Select {cleanIds.length} clean</button>}
              <span className="spacer" />
              <span className="muted small">oldest first</span>
            </div>
            {items.map((i) => (
              <div key={i.id} className={`rq-item${i.id === cur ? " on" : ""}`} onClick={() => setCur(i.id)}>
                <input type="checkbox" checked={sel.has(i.id)} onClick={(e) => e.stopPropagation()} onChange={() => toggle(i.id)} aria-label={`Select ${i.filename}`} />
                <div className="rq-main">
                  <div className="rq-name">{i.filename}</div>
                  <div className="muted small">{i.source_info?.integration || ({ upload: "Upload", watch: "Directory", email: "Email" }[i.source] || i.source)} · {ago(i.created)} ago · {pct(i.confidence)}</div>
                  {i.exception ? <div className="rq-reasons">{i.exceptions.slice(0, 2).map((r) => <span key={r} className="tag warn">⚑ {r}</span>)}</div>
                    : <div className="rq-reasons"><span className="tag st-reviewed">✓ passed checks</span></div>}
                </div>
              </div>
            ))}
          </div>

          <div className="rq-detail">
            {item && (
              <>
                <div className="rq-dhead">
                  <div><b>{item.filename}</b><div className="muted small">{item.template ? `layout ${item.template.name}` : "new layout"} · {item.fields} fields · {item.tables} table(s)</div></div>
                  <span className="spacer" />
                  <button className="btn small" onClick={() => move(-1)} disabled={idx <= 0} title="Previous (K)">↑</button>
                  <button className="btn small" onClick={() => move(1)} disabled={idx >= items.length - 1} title="Next (J)">↓</button>
                  <button className="btn small" onClick={() => onOpenInEditor(item)} title="Open in the editor to fix fields (Enter)">Open in editor</button>
                  <button className="btn small danger" disabled={busy} onClick={() => act([item.id], "reject")} title="Reject (X)">✕ Reject</button>
                  <button className="btn primary" disabled={busy} onClick={() => act([item.id], "approve")} title="Approve as is (A)">✓ Approve</button>
                </div>
                {item.exception && <div className="banner warn rq-why">{item.exceptions.map((r) => <div key={r}>⚑ {r}</div>)}</div>}
                <div className="rq-sbs">
                  {doc ? <PagePreview doc={doc} focus={lowField} /> : <div className="rq-page empty pad">Loading…</div>}
                  <div className="rq-fields">
                    <table className="table flat rq-cmp">
                      <thead><tr><th>Field</th><th>This invoice</th><th>{cmp?.previous ? "Last approved from this vendor" : "Last time"}</th></tr></thead>
                      <tbody>
                        {(cmp?.rows || []).map((r) => (
                          <tr key={r.name} className={r.changed ? "chg" : ""}>
                            <td>{pretty(r.name)}</td>
                            <td className={r.confidence != null && r.confidence < 0.6 ? "low" : ""}>{r.current || <span className="muted">missing</span>}
                              {r.confidence != null && r.confidence < 0.6 && <span className="tag warn"> {pct(r.confidence)}</span>}</td>
                            <td className="muted">{cmp.previous ? (r.previous || "—") : ""}{r.changed && <span className="tag warn" title="Different from last time"> changed</span>}</td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                    {cmp && !cmp.previous && <p className="muted small">No earlier approved invoice from this vendor to compare with.</p>}
                    {cmp?.previous && <p className="muted small">Compared with {cmp.previous.filename}. Details that normally stay the same (bank account, tax ID, address, terms) are marked when they differ, so a changed bank account stands out.</p>}
                  </div>
                </div>
              </>
            )}
            <p className="muted small rq-keys">Keys: <kbd>J</kbd>/<kbd>K</kbd> next/previous · <kbd>A</kbd> approve · <kbd>X</kbd> reject · <kbd>E</kbd> next exception · <kbd>Space</kbd> select · <kbd>Enter</kbd> open in editor</p>
          </div>
        </div>
      )}
    </div>
  );
}
