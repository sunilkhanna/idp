import React, { useEffect, useState } from "react";

/** Text input that only commits on blur / Enter, so undo history isn't one entry per keystroke. */
function CommitInput({ value, onCommit, ...rest }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  const commit = () => v !== value && onCommit(v);
  return (
    <input value={v} onChange={(e) => setV(e.target.value)} onBlur={commit}
      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); e.stopPropagation(); }} {...rest} />
  );
}

export default function FieldsPanel({ fields, selected, pending, onSelect, onUpdate, onDelete, onAdd, onRedraw }) {
  return (
    <div className="fields">
      <div className="fields-head">
        <h2>Extracted fields <span className="count">{fields.length}</span></h2>
        <button className="btn small" onClick={onAdd}>+ Add field</button>
      </div>
      {fields.length === 0 && (
        <p className="empty">Nothing detected on this page. Use <b>+ Add field</b>, then draw a box or lasso around a label and its value.</p>
      )}
      <ul>
        {fields.map((f) => {
          const sel = selected?.id === f.id;
          const low = f.confidence < 0.7;
          const waiting = pending?.id === f.id ? pending.part : null;
          return (
            <li key={f.id} className={`field ${sel ? "sel" : ""}`} onClick={() => onSelect({ id: f.id, part: selected?.id === f.id ? selected.part : "value" })}>
              <div className="row meta">
                <span className={`tag src-${f.source}`}>{f.source}</span>
                <span className="tag type">{f.type}</span>
                <span className={`conf ${low ? "low" : ""}`} title="Detection confidence">{Math.round(f.confidence * 100)}%</span>
                <span className="spacer" />
                <button className="icon" title="Delete field" onClick={(e) => { e.stopPropagation(); onDelete(f.id); }}>✕</button>
              </div>
              <label className="lab key">
                <span><i className="dot key" /> Key</span>
                <CommitInput value={f.key.text} placeholder="Label (e.g. Invoice No)"
                  onCommit={(t) => onUpdate(f.id, { key: { ...f.key, text: t } })} />
                <button className={`btn tiny ${waiting === "key" ? "on" : ""}`} title="Redraw key area on the document"
                  onClick={(e) => { e.stopPropagation(); onRedraw(f.id, "key"); }}>⬚</button>
              </label>
              <label className="lab val">
                <span><i className="dot val" /> Value</span>
                <CommitInput value={f.value.text} placeholder="Value"
                  onCommit={(t) => onUpdate(f.id, { value: { ...f.value, text: t }, type: undefined })} />
                <button className={`btn tiny ${waiting === "value" ? "on" : ""}`} title="Redraw value area on the document"
                  onClick={(e) => { e.stopPropagation(); onRedraw(f.id, "value"); }}>⬚</button>
              </label>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
