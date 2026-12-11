import React, { useRef, useState } from "react";
import { api } from "../api.js";

const KEY = "ocrEngine";
const remembered = () => { try { return localStorage.getItem(KEY) || "default"; } catch { return "default"; } };
const remember = (v) => { try { localStorage.setItem(KEY, v); } catch { /* storage may be unavailable */ } };

/** Engine <select>, shared by upload and the re-read panel. Uninstalled engines are shown but disabled. */
export function EngineSelect({ engines, value, onChange, disabled, id }) {
  if (!engines) return null;
  const def = engines.engines.find((e) => e.id === engines.default);
  return (
    <select id={id} value={value} onChange={(e) => onChange(e.target.value)} disabled={disabled} aria-label="OCR engine">
      <option value="default">Default ({def?.label || "Tesseract"})</option>
      <option value="auto">Auto — try all installed, keep the best</option>
      {engines.engines.map((e) => (
        <option key={e.id} value={e.id} disabled={!e.installed}>
          {e.label}{e.installed ? "" : " — not installed"}
        </option>
      ))}
    </select>
  );
}

export function EngineHelp({ engines, value }) {
  if (!engines) return null;
  const id = value === "default" ? engines.default : value;
  const e = engines.engines.find((x) => x.id === id);
  const missing = engines.engines.filter((x) => !x.installed);
  return (
    <div className="engine-help">
      {value === "auto" ? (
        <p>Reads the first page with every installed engine, compares what each finds, and keeps the best. Slower, but handy when you are not sure which engine suits a document.</p>
      ) : e && (
        <p><b>{e.label}</b> · {e.speed} — {e.description} <span className="muted">Best for: {e.best_for}</span></p>
      )}
      {missing.length > 0 && (
        <details>
          <summary>{missing.length} more engine{missing.length === 1 ? "" : "s"} available to install</summary>
          <ul>
            {missing.map((m) => (
              <li key={m.id}><b>{m.label}</b> <span className="muted">— {m.best_for}</span><br /><code>{m.install}</code></li>
            ))}
          </ul>
          <p className="muted small">Install into the backend’s Python environment, then restart the backend.</p>
        </details>
      )}
    </div>
  );
}

export default function Upload({ onDone, onError, engines }) {
  const input = useRef(null);
  const [over, setOver] = useState(false);
  const [busy, setBusy] = useState(null);
  const [engine, setEngine] = useState(remembered);
  const usable = engines && (engine === "default" || engine === "auto" || engines.engines.find((e) => e.id === engine)?.installed)
    ? engine : "default";

  async function handle(file) {
    if (!file) return;
    setBusy(file.name);
    try { onDone(await api.upload(file, usable)); }
    catch (e) { onError(e.message); }
    finally { setBusy(null); }
  }

  return (
    <div className="upload-wrap">
      {engines && (
        <div className="engine-row">
          <label htmlFor="engine-sel">OCR engine</label>
          <EngineSelect id="engine-sel" engines={engines} value={usable} disabled={!!busy}
            onChange={(v) => { setEngine(v); remember(v); }} />
        </div>
      )}
      <div
        className={`dropzone ${over ? "over" : ""} ${busy ? "busy" : ""}`}
        onClick={() => !busy && input.current.click()}
        onDragOver={(e) => { e.preventDefault(); setOver(true); }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); if (!busy) handle(e.dataTransfer.files[0]); }}
        role="button" tabIndex={0}
        onKeyDown={(e) => (e.key === "Enter" || e.key === " ") && !busy && input.current.click()}
      >
        <input ref={input} type="file" hidden accept=".pdf,.png,.jpg,.jpeg,.tif,.tiff,.bmp,.webp"
          onChange={(e) => { handle(e.target.files[0]); e.target.value = ""; }} />
        {busy ? (
          <>
            <div className="spinner" />
            <h2>Reading {busy}…</h2>
            <p>Running OCR and detecting keys &amp; values. {usable === "auto" ? "Auto mode tries several engines, so this takes longer." : "This usually takes a few seconds."}</p>
          </>
        ) : (
          <>
            <div className="drop-icon">⇪</div>
            <h2>Drop an invoice here</h2>
            <p>or click to browse · PDF, PNG, JPG, TIFF · up to 15 MB</p>
          </>
        )}
      </div>
      <EngineHelp engines={engines} value={usable} />
      <ul className="how">
        <li><b>1 · Detect</b> OCR finds every word; heuristics pair labels with values and find tables.</li>
        <li><b>2 · Correct</b> Move, resize, lasso or redraw boxes, and edit the text. Not happy with the OCR? Re-read with another engine.</li>
        <li><b>3 · Learn</b> “Save &amp; learn” teaches the app this vendor’s layout for next time.</li>
      </ul>
    </div>
  );
}
