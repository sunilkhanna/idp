import React, { useEffect, useState } from "react";
import { api } from "../api.js";

function Cell({ value, onCommit, onFocusBox, bbox, header, flag }) {
  const [v, setV] = useState(value);
  useEffect(() => setV(value), [value]);
  return (
    <input
      className={`${header ? "hdr" : ""} ${flag || ""}`} value={v} title={flag === "recovered" ? `${v} (read again from the image: please check)` : flag === "empty" ? "Nothing was read here. Type the value, or use Re-read." : v}
      onChange={(e) => setV(e.target.value)}
      onFocus={() => onFocusBox(bbox)}
      onBlur={() => { onFocusBox(null); if (v !== value) onCommit(v); }}
      onKeyDown={(e) => { if (e.key === "Enter") e.currentTarget.blur(); e.stopPropagation(); }}
    />
  );
}

const emptyCount = (t) => t.rows.reduce((n, r) => n + r.cells.filter((c) => !c.text.trim()).length, 0)
  + (t.has_header ? t.header.cells.filter((c) => !c.text.trim()).length : 0);

/** Second-chance reading of ONE table: enhanced Tesseract, or any installed engine. */
function RereadControl({ table, engines, busy, onReread }) {
  const [eng, setEng] = useState("enhanced");
  const installed = (engines?.engines || []).filter((e) => e.installed && e.id !== "tesseract" && e.id !== "tesseract-fast");
  return (
    <span className="reread" onClick={(e) => e.stopPropagation()}>
      <select value={eng} onChange={(e) => setEng(e.target.value)} aria-label="Engine for re-reading this table" disabled={busy}>
        <option value="enhanced">Enhanced Tesseract (dark headers, small text)</option>
        {installed.map((e) => <option key={e.id} value={e.id}>{e.label}</option>)}
      </select>
      <button className="btn tiny" disabled={busy} onClick={() => onReread(table.id, eng)}
        title="Read just this table again; it replaces what was read here">{busy ? "Reading…" : "↻ Re-read"}</button>
    </span>
  );
}

export default function TablesPanel({
  docId, tables, allTables, selectedId, onSelect, onCell, onAddRow, onDeleteRow, onDeleteCol,
  onDelete, onRedetect, onAdd, onFocusBox, engines, onReread, rereading,
}) {
  return (
    <div className="fields tables">
      <div className="fields-head">
        <h2>Tables <span className="count">{tables.length}</span></h2>
        <button className="btn small" onClick={onAdd}>+ Add table</button>
      </div>
      {tables.length === 0 && (
        <p className="empty">
          No table found on this page. Press <b>+ Add table</b> and drag a rectangle around the table’s header and rows;
          columns are detected automatically and can be adjusted by dragging the dividers.
        </p>
      )}
      {tables.map((t) => {
        const idx = allTables.indexOf(t) + 1;
        const sel = selectedId === t.id;
        return (
          <section key={t.id} className={`tbl ${sel ? "sel" : ""}`} onClick={() => onSelect({ id: t.id, part: "table" })}>
            <div className="row meta">
              <b>Table {idx}</b>
              <span className="tag">{t.rows.length} rows × {t.edges.length - 1} cols</span>
              <span className={`tag src-${t.source}`}>{t.source}</span>
              {t.headerless && !t.has_header && <span className="tag warn" title="No heading could be read for this table. Type the column names, or Re-read.">no header read</span>}
              {emptyCount(t) > 0 && <span className="tag warn" title="Cells where nothing could be read">{emptyCount(t)} empty</span>}
              <span className="spacer" />
              <a className="btn tiny" href={api.tableCsvUrl(docId, t.id)} onClick={(e) => e.stopPropagation()} title="Download this table as CSV">CSV</a>
              <button className="icon" title="Delete table" onClick={(e) => { e.stopPropagation(); onDelete(t.id); }}>✕</button>
            </div>
            <div className="grid-wrap">
              <table className="grid">
                <thead>
                  <tr>
                    <th className="rn">#</th>
                    {t.header.cells.map((c, ci) => (
                      <th key={ci}>
                        <Cell header flag={c.recovered ? "recovered" : !c.text.trim() ? "empty" : ""} value={c.text} bbox={c.bbox} onFocusBox={onFocusBox} onCommit={(v) => onCell(t.id, "header", 0, ci, v)} />
                        <button className="x" title="Delete column" onClick={(e) => { e.stopPropagation(); onDeleteCol(t.id, ci); }}>×</button>
                      </th>
                    ))}
                  </tr>
                </thead>
                <tbody>
                  {t.rows.map((r, ri) => (
                    <tr key={ri}>
                      <td className="rn">
                        {ri + 1}
                        <button className="x" title="Delete row" onClick={(e) => { e.stopPropagation(); onDeleteRow(t.id, ri); }}>×</button>
                      </td>
                      {r.cells.map((c, ci) => (
                        <td key={ci} className={t.columns[ci]?.type === "amount" || t.columns[ci]?.type === "number" ? "num" : ""}>
                          <Cell flag={c.recovered ? "recovered" : !c.text.trim() ? "empty" : ""} value={c.text} bbox={c.bbox} onFocusBox={onFocusBox} onCommit={(v) => onCell(t.id, "rows", ri, ci, v)} />
                        </td>
                      ))}
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <div className="row tbl-actions">
              <button className="btn tiny" onClick={(e) => { e.stopPropagation(); onAddRow(t.id); }}>+ Row</button>
              <button className="btn tiny" onClick={(e) => { e.stopPropagation(); onRedetect(t.id); }}
                title="Forget column edits and detect the columns again">↻ Re-detect columns</button>
              <RereadControl table={t} engines={engines} busy={rereading === t.id} onReread={onReread} />
            </div>
          </section>
        );
      })}
    </div>
  );
}
