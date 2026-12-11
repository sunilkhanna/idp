import React, { useCallback, useEffect, useRef, useState } from "react";
import { formsApi } from "../../api.js";
import BoxCanvas from "./BoxCanvas.jsx";

const STATUS_COLOR = { ok: "#16a34a", review: "#d97706", empty: "#94a3b8" };

export default function FormReview({ id, onBack, notify }) {
  const [sub, setSub] = useState(null);
  const [tpl, setTpl] = useState(null);
  const [edits, setEdits] = useState({});          // field_id -> text typed by the reviewer
  const [sel, setSel] = useState(null);
  const [onlyReview, setOnlyReview] = useState(false);
  const [zoom, setZoom] = useState(0.5);
  const [busy, setBusy] = useState(false);
  const scroller = useRef(null);
  const rowRefs = useRef({});

  useEffect(() => {
    formsApi.getSubmission(id).then((s) => { setSub(s); return formsApi.getTemplate(s.template_id).then(setTpl).catch(() => {}); })
      .catch((e) => notify(e.message, "error"));
  }, [id, notify]);

  const fit = useCallback(() => {
    if (sub && scroller.current) setZoom(Math.max(0.2, Math.min(1.2, (scroller.current.clientWidth - 32) / sub.width)));
  }, [sub]);
  useEffect(() => { const t = setTimeout(fit, 0); return () => clearTimeout(t); }, [fit]);

  const select = (fid) => {
    setSel(fid);
    if (fid && rowRefs.current[fid]) rowRefs.current[fid].scrollIntoView({ block: "nearest", behavior: "smooth" });
  };

  if (!sub) return <main className="pad-page"><p className="empty">Loading…</p></main>;
  const choicesOf = (fid) => tpl?.fields.find((f) => f.id === fid)?.choices || [];
  const textOf = (v) => (edits[v.field_id] !== undefined ? edits[v.field_id] : v.text);
  const reviewCount = sub.values.filter((v) => v.status === "review" && edits[v.field_id] === undefined).length;
  const shown = sub.values.filter((v) => !onlyReview || (v.status === "review" && edits[v.field_id] === undefined));
  const changed = Object.keys(edits).length;

  async function confirm_() {
    if (reviewCount > 0 && !confirm(`${reviewCount} field${reviewCount === 1 ? " is" : "s are"} still flagged "to check" and unedited. Confirm anyway?\n\nThey stay flagged in the export and are not used as training samples.`)) return;
    setBusy(true);
    try {
      const values = sub.values.filter((v) => edits[v.field_id] !== undefined).map((v) => ({ field_id: v.field_id, text: edits[v.field_id] }));
      const r = await formsApi.saveSubmission(id, values, true);
      setSub(r.submission); setEdits({});
      notify(`Confirmed. ${r.samples_saved} training sample${r.samples_saved === 1 ? "" : "s"} saved from this form.`, "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }

  const al = sub.alignment, eng = sub.engine;
  return (
    <main className="workspace">
      <section className="canvas-col">
        <div className="toolbar">
          <button className="btn small" onClick={() => (!changed || confirm("Discard your edits?")) && onBack()}>← Back</button>
          <span className="muted small">Boxes: <b style={{ color: STATUS_COLOR.ok }}>read</b> · <b style={{ color: STATUS_COLOR.review }}>needs review</b> · <b style={{ color: STATUS_COLOR.empty }}>empty</b></span>
          <span className="spacer" />
          <div className="seg">
            <button onClick={() => setZoom((z) => Math.max(0.2, z / 1.2))}>−</button>
            <button onClick={fit}>{Math.round(zoom * 100)}%</button>
            <button onClick={() => setZoom((z) => Math.min(3, z * 1.2))}>+</button>
          </div>
        </div>
        <div className="canvas-scroll" ref={scroller}>
          <BoxCanvas imageUrl={formsApi.alignedUrl(id)} width={sub.width} height={sub.height} zoom={zoom}
            boxes={sub.values.map((v) => ({ id: v.field_id, bbox: v.bbox, color: STATUS_COLOR[edits[v.field_id] !== undefined ? "ok" : v.status], dashed: v.status === "review" && edits[v.field_id] === undefined, label: v.label || v.name }))}
            selectedId={sel} onSelect={select} />
        </div>
      </section>

      <aside className="side">
        <div className="doc-head">
          <div style={{ minWidth: 0 }}>
            <h1 title={sub.filename}>{sub.filename}</h1>
            <p className="muted small">{sub.template_name} · {sub.status === "reviewed" ? "confirmed" : "awaiting review"}</p>
          </div>
          {reviewCount > 0 && <span className="tag warn">{reviewCount} to check</span>}
        </div>

        {!al.ok && (
          <div className="banner warn">
            <b>Alignment looks poor</b> (match {Math.round(al.score * 100)}%). Is this the right template, and is the whole page in the scan? Field positions may be off.
          </div>
        )}
        {eng.degraded && sub.values.some((v) => v.engine && v.degraded) && (
          <div className="banner warn"><b>Handwriting read with Tesseract.</b> {eng.hint}</div>
        )}

        <div className="tabs">
          <button className={!onlyReview ? "on" : ""} onClick={() => setOnlyReview(false)}>All fields <span className="count">{sub.values.length}</span></button>
          <button className={onlyReview ? "on" : ""} onClick={() => setOnlyReview(true)}>Needs review <span className="count">{reviewCount}</span></button>
        </div>

        <div className="fields">
          {shown.length === 0 && <p className="empty">{onlyReview ? "Nothing left to check." : "No fields."}</p>}
          <ul>
            {shown.map((v) => {
              const edited = edits[v.field_id] !== undefined;
              const status = edited ? "ok" : v.status;
              return (
                <li key={v.field_id} ref={(el) => (rowRefs.current[v.field_id] = el)}
                  className={`field rv ${sel === v.field_id ? "sel" : ""}`} onClick={() => setSel(v.field_id)}>
                  <div className="row meta">
                    <b className="fname">{v.label || v.name}</b>
                    <span className="tag">{v.type}</span>
                    <span className="spacer" />
                    <span className={`pill ${status}`}>{status === "ok" ? "read" : status}</span>
                    <span className={`conf ${v.confidence < 0.6 && !edited ? "low" : ""}`}>{edited ? "edited" : `${Math.round(v.confidence * 100)}%`}</span>
                  </div>
                  <img className="crop" src={formsApi.cropUrl(id, v.field_id)} alt={`Scan of ${v.label || v.name}`} loading="lazy" />
                  {v.type === "checkbox" ? (
                    <select value={textOf(v)} onChange={(e) => setEdits({ ...edits, [v.field_id]: e.target.value })}>
                      <option value="checked">checked</option><option value="unchecked">unchecked</option>
                    </select>
                  ) : v.type === "signature" ? (
                    <select value={textOf(v)} onChange={(e) => setEdits({ ...edits, [v.field_id]: e.target.value })}>
                      <option value="present">present</option><option value="absent">absent</option>
                    </select>
                  ) : v.multiline || /\n/.test(textOf(v)) ? (
                    <textarea rows={3} value={textOf(v)} onChange={(e) => setEdits({ ...edits, [v.field_id]: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
                  ) : (
                    <>
                      <input value={textOf(v)} list={`ch-${v.field_id}`} placeholder={v.status === "empty" ? "(empty)" : ""}
                        onChange={(e) => setEdits({ ...edits, [v.field_id]: e.target.value })} onKeyDown={(e) => e.stopPropagation()} />
                      {v.type === "choice" && <datalist id={`ch-${v.field_id}`}>{choicesOf(v.field_id).map((c) => <option key={c} value={c} />)}</datalist>}
                    </>
                  )}
                  {v.raw && v.raw !== v.text && !edited && <p className="muted small raw">Recognised as “{v.raw}”</p>}
                </li>
              );
            })}
          </ul>
        </div>

        <div className="actions">
          <button className="btn primary" disabled={busy} onClick={confirm_}
            title="Mark as reviewed and keep corrected crops as training samples">✔ Confirm &amp; save{changed ? ` (${changed} edit${changed === 1 ? "" : "s"})` : ""}</button>
          <a className="btn" href={formsApi.exportUrl(id, "json")}>JSON</a>
          <a className="btn" href={formsApi.exportUrl(id, "csv")}>CSV</a>
        </div>
      </aside>
    </main>
  );
}
