import React, { useState } from "react";
import { api } from "../api.js";
import { EngineSelect } from "./Upload.jsx";

/** Shows which OCR engine read the document and lets the user re-read it with another one. */
export default function EnginePanel({ doc, engines, dirty, onReread, onError }) {
  const [open, setOpen] = useState(false);
  const [choice, setChoice] = useState("default");
  const [busy, setBusy] = useState(null);       // "reread" | "compare"
  const [cmp, setCmp] = useState(null);
  const eng = doc.engine || { label: "OCR", used: "tesseract" };
  const hasWork = dirty || doc.status === "reviewed";

  async function reread(id) {
    if (hasWork && !confirm("Re-reading replaces the current fields and tables (including saved corrections) with fresh results. Continue?")) return;
    setBusy("reread");
    try { onReread(await api.reocr(doc.id, id)); setCmp(null); setOpen(false); }
    catch (e) { onError(e.message); }
    finally { setBusy(null); }
  }

  async function compare() {
    setBusy("compare"); setCmp(null);
    try { setCmp(await api.compare(doc.id, engines.engines.filter((e) => e.installed).map((e) => e.id), 0)); }
    catch (e) { onError(e.message); }
    finally { setBusy(null); }
  }

  const installed = engines?.engines.filter((e) => e.installed).length || 0;

  return (
    <div className="engine-panel">
      <div className="engine-chip">
        <span>OCR: <b>{eng.label}</b>{eng.requested === "auto" ? " (auto)" : ""} <span className="muted">· {eng.seconds}s</span></span>
        <button className="btn tiny" onClick={() => setOpen(!open)} aria-expanded={open}>
          {open ? "Close" : "Re-read ▾"}
        </button>
      </div>
      {open && (
        <div className="engine-body">
          <p className="muted small">
            If words are missing or misread, read this document again with a different OCR engine.
            {doc.pages[0].method === "text-layer" && " This PDF has an embedded text layer, so the text is exact; pick an engine to force OCR instead."}
          </p>
          <div className="engine-row tight">
            <EngineSelect engines={engines} value={choice} onChange={setChoice} disabled={!!busy} />
            <button className="btn small primary" disabled={!!busy} onClick={() => reread(choice)}>
              {busy === "reread" ? "Reading…" : "Re-read"}
            </button>
          </div>
          <button className="btn small" disabled={!!busy || installed < 2} onClick={compare}
            title={installed < 2 ? "Install another OCR engine to compare" : "Run every installed engine on page 1 and compare"}>
            {busy === "compare" ? "Comparing…" : `Compare ${installed} installed engines`}
          </button>
          {installed < 2 && <p className="muted small">Only one engine is installed. See the install list on the upload page.</p>}
          {cmp && (
            <ul className="cmp">
              {cmp.reports.map((r) => (
                <li key={r.id} className={r.id === cmp.best ? "best" : ""}>
                  <div className="cmp-head">
                    <b>{r.label}</b>
                    {r.id === cmp.best && <span className="tag src-template">best match</span>}
                    {r.id === cmp.current && <span className="tag">in use</span>}
                  </div>
                  {r.error ? <p className="err small">{r.error}</p> : (
                    <>
                      <p className="muted small">{r.words} words · {r.fields} key/values · {Math.round(r.conf)}% conf · {r.seconds}s</p>
                      {r.preview.length > 0 && <ul className="prev">{r.preview.slice(0, 4).map((p, i) => <li key={i}>{p}</li>)}</ul>}
                      {r.id !== cmp.current && <button className="btn tiny" disabled={!!busy} onClick={() => reread(r.id)}>Use this engine</button>}
                    </>
                  )}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </div>
  );
}
