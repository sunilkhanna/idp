import React, { useCallback, useEffect, useRef, useState } from "react";
import { formsApi } from "../../api.js";
import BoxCanvas from "./BoxCanvas.jsx";

export const TYPE_COLORS = { text: "#2563eb", number: "#0d9488", date: "#7c3aed", choice: "#ea580c", checkbox: "#16a34a", signature: "#db2777" };
const TYPES = [["text", "Text"], ["number", "Number"], ["date", "Date"], ["choice", "Choice list"], ["checkbox", "Checkbox"], ["signature", "Signature"]];
const uid = () => Math.random().toString(36).slice(2, 10);

export default function TemplateEditor({ id, onBack, notify }) {
  const [tpl, setTpl] = useState(null);
  const [fields, setFields] = useState([]);
  const [name, setName] = useState("");
  const [sel, setSel] = useState(null);
  const [draw, setDraw] = useState(false);
  const [zoom, setZoom] = useState(0.5);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const scroller = useRef(null);

  useEffect(() => {
    formsApi.getTemplate(id).then((t) => { setTpl(t); setFields(t.fields); setName(t.name); }).catch((e) => notify(e.message, "error"));
  }, [id, notify]);

  const fit = useCallback(() => {
    if (tpl && scroller.current) setZoom(Math.max(0.2, Math.min(1.2, (scroller.current.clientWidth - 32) / tpl.width)));
  }, [tpl]);
  useEffect(() => { const t = setTimeout(fit, 0); return () => clearTimeout(t); }, [fit]);

  useEffect(() => {
    const onKey = (e) => {
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
      if (e.key === "Escape") { setDraw(false); setSel(null); }
      if ((e.key === "Delete" || e.key === "Backspace") && sel) { e.preventDefault(); remove(sel); }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });

  const edit = (fn) => { setFields(fn); setDirty(true); };
  const patch = (fid, p) => edit((fs) => fs.map((f) => (f.id === fid ? { ...f, ...p } : f)));
  const remove = (fid) => { edit((fs) => fs.filter((f) => f.id !== fid)); setSel(null); };

  function create(bbox) {
    const f = { id: uid(), name: `field_${fields.length + 1}`, label: "", type: "text", bbox, handwritten: true, multiline: bbox[3] > 80, choices: [], date_order: "DMY" };
    edit((fs) => [...fs, f]); setSel(f.id); setDraw(false);
  }

  async function autoDetect() {
    if (fields.length && !confirm("Add detected fields to the ones you already have?")) return;
    setBusy(true);
    try {
      const { fields: found } = await formsApi.suggest(id);
      const overlaps = (a, b) => {
        const x = Math.max(0, Math.min(a[0] + a[2], b[0] + b[2]) - Math.max(a[0], b[0]));
        const y = Math.max(0, Math.min(a[1] + a[3], b[1] + b[3]) - Math.max(a[1], b[1]));
        return (x * y) / Math.min(a[2] * a[3], b[2] * b[3]) > 0.5;
      };
      const fresh = found.filter((n) => !fields.some((f) => overlaps(f.bbox, n.bbox)));
      edit((fs) => [...fs, ...fresh]);
      notify(fresh.length ? `Found ${fresh.length} fill-in areas. Check the labels and types, then save.` : "No new fill-in areas found.", fresh.length ? "ok" : "info");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }

  async function save() {
    setBusy(true);
    try {
      const t = await formsApi.saveTemplate(id, { name, fields });
      setTpl(t); setFields(t.fields); setDirty(false);
      notify("Template saved.", "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }

  if (!tpl) return <main className="pad-page"><p className="empty">Loading…</p></main>;
  const cur = fields.find((f) => f.id === sel);

  return (
    <main className="workspace">
      <section className="canvas-col">
        <div className="toolbar">
          <button className="btn small" onClick={() => (!dirty || confirm("Discard unsaved changes?")) && onBack()}>← Templates</button>
          <div className="seg">
            <button className={!draw ? "on" : ""} onClick={() => setDraw(false)}>↖ Select</button>
            <button className={draw ? "on" : ""} onClick={() => { setDraw(true); setSel(null); }}>▭ Draw field</button>
          </div>
          <button className="btn small" onClick={autoDetect} disabled={busy}>✨ Auto-detect fields</button>
          <span className="spacer" />
          <div className="seg">
            <button onClick={() => setZoom((z) => Math.max(0.2, z / 1.2))}>−</button>
            <button onClick={fit}>{Math.round(zoom * 100)}%</button>
            <button onClick={() => setZoom((z) => Math.min(3, z * 1.2))}>+</button>
          </div>
        </div>
        <div className="canvas-scroll" ref={scroller}>
          <BoxCanvas imageUrl={formsApi.templateImage(id)} width={tpl.width} height={tpl.height} zoom={zoom}
            boxes={fields.map((f) => ({ id: f.id, bbox: f.bbox, color: TYPE_COLORS[f.type], label: f.label || f.name }))}
            selectedId={sel} onSelect={setSel} editable drawMode={draw}
            onChange={(fid, bbox) => patch(fid, { bbox: bbox.map(Math.round) })} onCreate={create} />
        </div>
        {draw && <div className="hint">Drag a rectangle where the person writes · Esc to cancel</div>}
      </section>

      <aside className="side">
        <div className="doc-head">
          <div style={{ flex: 1 }}>
            <input className="title-input" value={name} onChange={(e) => { setName(e.target.value); setDirty(true); }} aria-label="Template name" />
            <p className="muted small">{fields.length} field{fields.length === 1 ? "" : "s"} · draw once, reuse for every filled copy</p>
          </div>
          {dirty && <span className="tag warn">unsaved</span>}
        </div>

        <div className="fields">
          {fields.length === 0 && <p className="empty">No fields yet. Press <b>✨ Auto-detect fields</b>, or choose <b>▭ Draw field</b> and drag over each place that gets filled in.</p>}
          <ul>
            {fields.map((f) => (
              <li key={f.id} className={`field ${sel === f.id ? "sel" : ""}`} onClick={() => { setSel(f.id); setDraw(false); }}>
                <div className="row meta">
                  <i className="dot" style={{ background: TYPE_COLORS[f.type] }} />
                  <b className="fname">{f.label || f.name}</b>
                  <span className="tag">{f.type}</span>
                  <span className="spacer" />
                  <button className="icon" title="Delete field" onClick={(e) => { e.stopPropagation(); remove(f.id); }}>✕</button>
                </div>
                {sel === f.id && cur && (
                  <div className="fform" onClick={(e) => e.stopPropagation()}>
                    <label>Label (as printed)<input value={cur.label} onChange={(e) => patch(cur.id, { label: e.target.value })} /></label>
                    <label>Output name<input value={cur.name} onChange={(e) => patch(cur.id, { name: e.target.value })} /></label>
                    <label>Type
                      <select value={cur.type} onChange={(e) => patch(cur.id, { type: e.target.value })}>
                        {TYPES.map(([v, l]) => <option key={v} value={v}>{l}</option>)}
                      </select>
                    </label>
                    {cur.type === "choice" && (
                      <label>Allowed values (comma separated)
                        <input value={cur.choices.join(", ")} placeholder="Male, Female, Other"
                          onChange={(e) => patch(cur.id, { choices: e.target.value.split(",").map((s) => s.trim()).filter(Boolean) })} />
                        <small className="muted">The recognised text is snapped to the closest value, which fixes most handwriting slips.</small>
                      </label>
                    )}
                    {cur.type === "date" && (
                      <label>Date order
                        <select value={cur.date_order} onChange={(e) => patch(cur.id, { date_order: e.target.value })}>
                          <option value="DMY">Day / Month / Year</option><option value="MDY">Month / Day / Year</option>
                        </select>
                      </label>
                    )}
                    {!["checkbox", "signature"].includes(cur.type) && (
                      <div className="checks">
                        <label className="check"><input type="checkbox" checked={cur.handwritten} onChange={(e) => patch(cur.id, { handwritten: e.target.checked })} /> Handwritten</label>
                        <label className="check"><input type="checkbox" checked={cur.multiline} onChange={(e) => patch(cur.id, { multiline: e.target.checked })} /> Multiple lines</label>
                      </div>
                    )}
                  </div>
                )}
              </li>
            ))}
          </ul>
        </div>
        <div className="actions">
          <button className="btn primary" disabled={busy || !dirty} onClick={save}>Save template</button>
        </div>
      </aside>
    </main>
  );
}
