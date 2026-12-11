import React, { useMemo, useRef, useState } from "react";
import {
  HANDLES, handlePoint, hitDivider, hitHandle, moveBox, moveDivider, clampBox, pointInBox, rectFromPoints,
  resizeBox, wordsInPolygon, wordsInRect,
} from "../geometry.js";

const COLORS = { key: "#2563eb", value: "#16a34a" };
const TABLE_COLOR = "#7c3aed";

/**
 * SVG overlay on top of the page image. Everything is in page-image pixel space; the SVG viewBox
 * maps that to screen size, so zooming never changes coordinates.
 *
 * tool: "select" -> click / drag / resize existing boxes, drag table column dividers
 *       "rect" | "table" -> drag a rectangle (words for key/value, region for a table)
 *       "lasso"  -> draw a freehand loop around words
 */
export default function Viewer({
  page, imageUrl, fields, tables, selected, onSelect, tool, showWords, zoom, hint, highlight,
  onBoxChange, onDrawn, onTableBox, onTableEdges,
}) {
  const svgRef = useRef(null);
  const drag = useRef(null);
  const [draft, setDraft] = useState(null);
  const W = page.width, H = page.height;
  const hs = 5 / zoom; // handle half-size in page px
  const drawing = tool === "rect" || tool === "table";

  const toPt = (e) => {
    const r = svgRef.current.getBoundingClientRect();
    return { x: ((e.clientX - r.left) * W) / r.width, y: ((e.clientY - r.top) * H) / r.height };
  };

  const boxOf = (f, part) =>
    draft && draft.kind === "box" && draft.id === f.id && draft.part === part ? draft.box : f[part].bbox;
  const tableBox = (t) => (draft && draft.kind === "box" && draft.id === t.id && draft.part === "table" ? draft.box : t.bbox);
  const tableEdges = (t) => (draft && draft.kind === "edge" && draft.id === t.id ? draft.edges : t.edges);

  const selectedBox = useMemo(() => {
    if (!selected) return null;
    if (selected.part === "table") {
      const t = tables.find((x) => x.id === selected.id);
      return t ? tableBox(t) : null;
    }
    const f = fields.find((x) => x.id === selected.id);
    return f ? boxOf(f, selected.part) : null;
  }, [selected, fields, tables, draft]); // eslint-disable-line
  const selectedTable = selected?.part === "table" ? tables.find((t) => t.id === selected.id) : null;

  const hitBox = (pt) => {
    const hits = [];
    for (const f of fields) for (const part of ["key", "value"]) {
      const b = f[part].bbox;
      if (b && pointInBox(pt, b, 2 / zoom)) hits.push({ id: f.id, part, area: b[2] * b[3] });
    }
    hits.sort((a, b) => a.area - b.area); // smallest box wins when boxes overlap
    return hits[0] || null;
  };
  const hitTable = (pt) =>
    [...tables].filter((t) => pointInBox(pt, t.bbox, 3 / zoom)).sort((a, b) => a.bbox[2] * a.bbox[3] - b.bbox[2] * b.bbox[3])[0] || null;

  const down = (e) => {
    if (e.button !== 0) return;
    const pt = toPt(e);
    svgRef.current.setPointerCapture(e.pointerId);
    if (tool === "select") {
      if (selected && selectedBox) {
        const h = hitHandle(selectedBox, pt, hs * 1.4);
        if (h) { drag.current = { type: "resize", ...selected, handle: h, orig: selectedBox }; return; }
      }
      if (selectedTable) {
        const di = hitDivider(selectedTable.edges, selectedTable.bbox, pt, hs * 1.6);
        if (di > 0) { drag.current = { type: "edge", id: selectedTable.id, index: di, edges: selectedTable.edges }; return; }
      }
      const hit = hitBox(pt);
      if (hit) {
        onSelect({ id: hit.id, part: hit.part });
        const f = fields.find((x) => x.id === hit.id);
        drag.current = { type: "move", id: hit.id, part: hit.part, start: pt, orig: f[hit.part].bbox, moved: false };
        return;
      }
      const t = hitTable(pt);
      if (t) onSelect({ id: t.id, part: "table" });
      else onSelect(null);
    } else if (drawing) {
      drag.current = { type: "rect", start: pt };
      setDraft({ kind: "rect", box: [pt.x, pt.y, 0, 0] });
    } else if (tool === "lasso") {
      drag.current = { type: "lasso", pts: [pt] };
      setDraft({ kind: "lasso", pts: [pt] });
    }
  };

  const move = (e) => {
    const d = drag.current;
    if (!d) return;
    const pt = toPt(e);
    if (d.type === "move") {
      const dx = pt.x - d.start.x, dy = pt.y - d.start.y;
      if (!d.moved && Math.hypot(dx, dy) * zoom < 3) return;
      d.moved = true;
      setDraft({ kind: "box", id: d.id, part: d.part, box: clampBox(moveBox(d.orig, dx, dy), W, H) });
    } else if (d.type === "resize") {
      setDraft({ kind: "box", id: d.id, part: d.part, box: resizeBox(d.orig, d.handle, pt, d.part === "table" ? 30 : 4) });
    } else if (d.type === "edge") {
      setDraft({ kind: "edge", id: d.id, edges: moveDivider(d.edges, d.index, pt.x) });
    } else if (d.type === "rect") {
      setDraft({ kind: "rect", box: rectFromPoints(d.start, pt) });
    } else if (d.type === "lasso") {
      const last = d.pts[d.pts.length - 1];
      if (Math.hypot(pt.x - last.x, pt.y - last.y) * zoom > 3) { d.pts.push(pt); setDraft({ kind: "lasso", pts: [...d.pts] }); }
    }
  };

  const up = () => {
    const d = drag.current;
    drag.current = null;
    const dr = draft;
    setDraft(null);
    if (!d) return;
    if ((d.type === "move" || d.type === "resize") && dr?.kind === "box") {
      if (d.part === "table") onTableBox(d.id, dr.box);
      else onBoxChange(d.id, d.part, dr.box);
    } else if (d.type === "edge" && dr?.kind === "edge") {
      onTableEdges(d.id, dr.edges);
    } else if (d.type === "rect" && dr?.kind === "rect") {
      if (dr.box[2] < 4 && dr.box[3] < 4) return;
      onDrawn({ words: wordsInRect(page.words, dr.box), box: dr.box, tool: "rect" });
    } else if (d.type === "lasso" && dr?.kind === "lasso") {
      onDrawn({ words: wordsInPolygon(page.words, dr.pts), box: null, tool: "lasso" });
    }
  };

  // live preview of which words the current rect/lasso would capture
  const live = useMemo(() => {
    if (!draft) return new Set();
    if (draft.kind === "rect") return new Set(wordsInRect(page.words, draft.box).map((w) => w.id));
    if (draft.kind === "lasso") return new Set(wordsInPolygon(page.words, draft.pts).map((w) => w.id));
    return new Set();
  }, [draft, page.words]);

  const cursor = tool === "select" ? "default" : "crosshair";
  const isSel = (f, part) => selected && selected.id === f.id && selected.part === part;

  return (
    <div className="stage" style={{ width: W * zoom, height: H * zoom }}>
      <img src={imageUrl} width={W * zoom} height={H * zoom} alt="Document page" draggable={false} />
      <svg
        ref={svgRef} viewBox={`0 0 ${W} ${H}`} width={W * zoom} height={H * zoom}
        style={{ cursor, touchAction: "none" }}
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
      >
        {(showWords || live.size > 0 || tool !== "select") && page.words.map((w) => (
          <rect key={w.id} x={w.bbox[0]} y={w.bbox[1]} width={w.bbox[2]} height={w.bbox[3]}
            className={live.has(w.id) ? "word live" : "word"} />
        ))}

        {/* tables sit under key/value boxes */}
        {tables.map((t, ti) => {
          const b = tableBox(t), edges = tableEdges(t);
          const sel = selected?.part === "table" && selected.id === t.id;
          const rowsY = [t.header, ...t.rows].map((r) => r.y1);
          return (
            <g key={t.id} className="table-g">
              <rect x={b[0]} y={b[1]} width={b[2]} height={b[3]} fill={TABLE_COLOR} fillOpacity={sel ? 0.1 : 0.05}
                stroke={sel ? "#f59e0b" : TABLE_COLOR} strokeWidth={sel ? 2.5 : 1.5} vectorEffect="non-scaling-stroke" />
              {t.has_header && t.header.y1 > t.header.y0 && (
                <rect x={b[0]} y={b[1]} width={b[2]} height={Math.max(0, t.header.y1 + 3 - b[1])} fill={TABLE_COLOR} fillOpacity={0.12} />
              )}
              {rowsY.slice(0, -1).map((y, i) => (
                <line key={`r${i}`} x1={b[0]} x2={b[0] + b[2]} y1={y + 3} y2={y + 3}
                  stroke={TABLE_COLOR} strokeOpacity={0.35} strokeWidth={1} vectorEffect="non-scaling-stroke" />
              ))}
              {edges.slice(1, -1).map((x, i) => (
                <g key={`c${i}`}>
                  <line x1={x} x2={x} y1={b[1]} y2={b[1] + b[3]} stroke={TABLE_COLOR} strokeWidth={sel ? 2 : 1.25}
                    strokeDasharray={sel ? undefined : "4 3"} vectorEffect="non-scaling-stroke" />
                  {sel && <rect x={x - hs} y={b[1] - hs * 1.6} width={hs * 2} height={hs * 3.2} rx={hs * 0.6}
                    fill="#fff" stroke={TABLE_COLOR} strokeWidth={1.5} vectorEffect="non-scaling-stroke" style={{ cursor: "col-resize" }} />}
                </g>
              ))}
              <text x={b[0]} y={b[1] - 6 / zoom} fontSize={13 / zoom} fill={TABLE_COLOR} fontWeight="600" pointerEvents="none">
                Table {ti + 1}
              </text>
            </g>
          );
        })}

        {fields.map((f) => {
          const k = boxOf(f, "key"), v = boxOf(f, "value");
          if (!k || !v) return null;
          return <line key={`l${f.id}`} className="kv-link"
            x1={k[0] + k[2]} y1={k[1] + k[3] / 2} x2={v[0]} y2={v[1] + v[3] / 2} />;
        })}

        {fields.map((f) => ["value", "key"].map((part) => {
          const b = boxOf(f, part);
          if (!b) return null;
          const sel = isSel(f, part);
          const low = f.confidence < 0.7;
          return (
            <rect key={`${f.id}${part}`} x={b[0]} y={b[1]} width={b[2]} height={b[3]} rx={3}
              fill={COLORS[part]} fillOpacity={sel ? 0.22 : 0.1}
              stroke={sel ? "#f59e0b" : COLORS[part]} strokeWidth={sel ? 2.5 : 1.5}
              strokeDasharray={part === "value" && low ? "5 3" : undefined}
              vectorEffect="non-scaling-stroke">
              <title>{`${part === "key" ? "Key" : "Value"}: ${f[part].text || "(empty)"}`}</title>
            </rect>
          );
        }))}

        {highlight && (
          <rect x={highlight[0] - 2} y={highlight[1] - 2} width={highlight[2] + 4} height={highlight[3] + 4} rx={3}
            fill="#f59e0b" fillOpacity={0.25} stroke="#f59e0b" strokeWidth={2} vectorEffect="non-scaling-stroke" pointerEvents="none" />
        )}

        {tool === "select" && selectedBox && HANDLES.map((h) => {
          const [hx, hy] = handlePoint(selectedBox, h);
          return <rect key={h} x={hx - hs} y={hy - hs} width={hs * 2} height={hs * 2}
            fill="#fff" stroke="#f59e0b" strokeWidth={1.5} vectorEffect="non-scaling-stroke"
            style={{ cursor: `${h}-resize` }} />;
        })}

        {draft?.kind === "rect" && (
          <rect x={draft.box[0]} y={draft.box[1]} width={draft.box[2]} height={draft.box[3]}
            className={tool === "table" ? "draft table" : "draft"} vectorEffect="non-scaling-stroke" />
        )}
        {draft?.kind === "lasso" && (
          <polygon points={draft.pts.map((p) => `${p.x},${p.y}`).join(" ")}
            className="draft" vectorEffect="non-scaling-stroke" />
        )}
      </svg>
      {hint && <div className="hint">{hint}</div>}
    </div>
  );
}
