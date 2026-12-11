import React, { useCallback, useEffect, useRef, useState } from "react";
import { formsApi } from "../../api.js";
import TemplateEditor from "./TemplateEditor.jsx";
import FormReview from "./FormReview.jsx";

export default function FormsView({ notify }) {
  const [screen, setScreen] = useState({ name: "list" });
  const [templates, setTemplates] = useState(null);
  const [subs, setSubs] = useState([]);
  const [engine, setEngine] = useState(null);
  const [busy, setBusy] = useState(null);       // text shown while something is running
  const [newName, setNewName] = useState("");
  const blankInput = useRef(null);
  const filledInput = useRef(null);
  const target = useRef(null);

  const load = useCallback(() => {
    formsApi.templates().then(setTemplates).catch((e) => notify(e.message, "error"));
    formsApi.submissions().then(setSubs).catch(() => {});
    formsApi.engines().then(setEngine).catch(() => {});
  }, [notify]);
  useEffect(() => { if (screen.name === "list") load(); }, [screen.name, load]);

  if (screen.name === "editor") return <TemplateEditor id={screen.id} notify={notify} onBack={() => setScreen({ name: "list" })} />;
  if (screen.name === "review") return <FormReview id={screen.id} notify={notify} onBack={() => setScreen({ name: "list" })} />;

  async function createTemplate(file) {
    if (!file) return;
    setBusy(`Preparing ${file.name}…`);
    try {
      const t = await formsApi.createTemplate(file, newName.trim());
      setNewName("");
      setScreen({ name: "editor", id: t.id });
      notify("Blank form uploaded. Auto-detect the fields or draw them.", "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(null); }
  }

  async function processFilled(file) {
    if (!file || !target.current) return;
    setBusy(`Reading ${file.name}: aligning, isolating handwriting, recognising…`);
    try {
      const s = await formsApi.process(target.current, file);
      const n = s.values.filter((v) => v.status === "review").length;
      setScreen({ name: "review", id: s.id });
      notify(n ? `${n} field${n === 1 ? "" : "s"} need a quick check.` : "All fields read with good confidence.", n ? "warn" : "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(null); }
  }

  return (
    <main className="pad-page">
      <h1>Handwritten &amp; filled forms</h1>
      <p className="muted">Teach the app a blank form once (where the answers go), then drop in scans or photos of filled copies. It straightens them, removes the printed form, reads each answer, and flags what to double-check.</p>

      {engine && (
        <div className={`banner ${engine.degraded ? "warn" : "ok"}`}>
          <b>Handwriting engine: {engine.handwriting_engine === "trocr" ? "TrOCR (neural)" : "Tesseract (fallback)"}.</b>{" "}
          {engine.hint || "Handwriting is read with a neural model."}
        </div>
      )}

      {busy && <div className="banner info"><span className="spinner small" /> {busy}</div>}

      <input ref={blankInput} type="file" hidden accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp"
        onChange={(e) => { createTemplate(e.target.files[0]); e.target.value = ""; }} />
      <input ref={filledInput} type="file" hidden accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp"
        onChange={(e) => { processFilled(e.target.files[0]); e.target.value = ""; }} />

      <section className="newtpl">
        <div>
          <h3>New form template</h3>
          <p className="muted small">Upload an <b>empty</b> copy of the form (PDF or image). A blank copy lets the app subtract the printed text and lines from every filled scan.</p>
        </div>
        <input className="name-in" placeholder="Template name (optional)" value={newName} onChange={(e) => setNewName(e.target.value)} />
        <button className="btn primary" disabled={!!busy} onClick={() => blankInput.current.click()}>⇪ Upload blank form</button>
      </section>

      <h2 className="sect">Templates</h2>
      {templates === null ? <p className="empty">Loading…</p> : templates.length === 0 ? (
        <p className="empty">No templates yet. Upload a blank form above to create one.</p>
      ) : (
        <div className="cards">
          {templates.map((t) => (
            <div className="card" key={t.id}>
              <img className="thumb" src={formsApi.templateImage(t.id)} alt="" loading="lazy" />
              <h3>{t.name}</h3>
              <p className="muted small">{t.fields} field{t.fields === 1 ? "" : "s"}</p>
              <div className="row-actions">
                <button className="btn small" onClick={() => setScreen({ name: "editor", id: t.id })}>Edit fields</button>
                <button className="btn small primary" disabled={!t.fields || !!busy} title={t.fields ? "" : "Add fields first"}
                  onClick={() => { target.current = t.id; filledInput.current.click(); }}>Process filled form</button>
                <button className="btn small danger" onClick={() => confirm(`Delete template "${t.name}"?`) && formsApi.deleteTemplate(t.id).then(load)}>Delete</button>
              </div>
            </div>
          ))}
        </div>
      )}

      <div className="sect-row">
        <h2 className="sect">Processed forms</h2>
        <a className="btn small" href={formsApi.samplesUrl} title="Corrected handwriting crops + text, ready for fine-tuning a recognizer">⬇ Training samples (.zip)</a>
      </div>
      {subs.length === 0 ? <p className="empty">Nothing processed yet.</p> : (
        <table className="table">
          <thead><tr><th>File</th><th>Template</th><th>Processed</th><th>Status</th><th /></tr></thead>
          <tbody>
            {subs.map((s) => (
              <tr key={s.id}>
                <td><button className="link" onClick={() => setScreen({ name: "review", id: s.id })}>{s.filename}</button></td>
                <td>{s.template_name}</td>
                <td>{new Date(s.created).toLocaleString()}</td>
                <td>{s.status === "reviewed" ? <span className="tag st-reviewed">confirmed</span> : s.review ? <span className="tag warn">{s.review} to check</span> : <span className="tag">read</span>}</td>
                <td className="right">
                  <a className="btn small" href={formsApi.exportUrl(s.id, "csv")}>CSV</a>{" "}
                  <a className="btn small" href={formsApi.exportUrl(s.id, "json")}>JSON</a>{" "}
                  <button className="btn small danger" onClick={() => confirm(`Delete ${s.filename}?`) && formsApi.deleteSubmission(s.id).then(load)}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </main>
  );
}
