import React, { useRef, useState } from "react";
import { HANDLES, clampBox, handlePoint, hitHandle, moveBox, pointInBox, rectFromPoints, resizeBox } from "../../geometry.js";

/**
 * Image with an SVG overlay of labelled boxes (page-pixel coordinates).
 *   editable  -> select / move / resize boxes
 *   drawMode  -> drag a new rectangle (onCreate)
 */
export default function BoxCanvas({ imageUrl, width, height, zoom, boxes, selectedId, onSelect, editable, drawMode, onChange, onCreate }) {
  const ref = useRef(null);
  const drag = useRef(null);
  const [draft, setDraft] = useState(null);
  const hs = 5 / zoom;

  const toPt = (e) => {
    const r = ref.current.getBoundingClientRect();
    return { x: ((e.clientX - r.left) * width) / r.width, y: ((e.clientY - r.top) * height) / r.height };
  };
  const boxOf = (b) => (draft?.kind === "box" && draft.id === b.id ? draft.box : b.bbox);
  const selected = boxes.find((b) => b.id === selectedId);
  const selBox = selected ? boxOf(selected) : null;

  const down = (e) => {
    if (e.button !== 0) return;
    const pt = toPt(e);
    ref.current.setPointerCapture(e.pointerId);
    if (drawMode) { drag.current = { type: "draw", start: pt }; setDraft({ kind: "rect", box: [pt.x, pt.y, 0, 0] }); return; }
    if (editable && selBox) {
      const h = hitHandle(selBox, pt, hs * 1.5);
      if (h) { drag.current = { type: "resize", id: selectedId, handle: h, orig: selBox }; return; }
    }
    const hit = [...boxes].filter((b) => pointInBox(pt, b.bbox, 2 / zoom)).sort((a, b) => a.bbox[2] * a.bbox[3] - b.bbox[2] * b.bbox[3])[0];
    if (hit) {
      onSelect(hit.id);
      if (editable) drag.current = { type: "move", id: hit.id, start: pt, orig: hit.bbox, moved: false };
    } else onSelect(null);
  };
  const move = (e) => {
    const d = drag.current;
    if (!d) return;
    const pt = toPt(e);
    if (d.type === "draw") setDraft({ kind: "rect", box: rectFromPoints(d.start, pt) });
    else if (d.type === "move") {
      const dx = pt.x - d.start.x, dy = pt.y - d.start.y;
      if (!d.moved && Math.hypot(dx, dy) * zoom < 3) return;
      d.moved = true;
      setDraft({ kind: "box", id: d.id, box: clampBox(moveBox(d.orig, dx, dy), width, height) });
    } else if (d.type === "resize") setDraft({ kind: "box", id: d.id, box: resizeBox(d.orig, d.handle, pt, 8) });
  };
  const up = () => {
    const d = drag.current, dr = draft;
    drag.current = null; setDraft(null);
    if (!d || !dr) return;
    if (d.type === "draw" && dr.box[2] > 8 && dr.box[3] > 8) onCreate(dr.box.map(Math.round));
    else if ((d.type === "move" || d.type === "resize") && dr.kind === "box") onChange(d.id, dr.box);
  };

  return (
    <div className="stage" style={{ width: width * zoom, height: height * zoom }}>
      <img src={imageUrl} width={width * zoom} height={height * zoom} alt="Form page" draggable={false} />
      <svg ref={ref} viewBox={`0 0 ${width} ${height}`} width={width * zoom} height={height * zoom}
        style={{ cursor: drawMode ? "crosshair" : "default", touchAction: "none" }}
        onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}>
        {boxes.map((b) => {
          const bb = boxOf(b), sel = b.id === selectedId;
          return (
            <g key={b.id}>
              <rect x={bb[0]} y={bb[1]} width={bb[2]} height={bb[3]} rx={3} fill={b.color} fillOpacity={sel ? 0.25 : 0.13}
                stroke={sel ? "#f59e0b" : b.color} strokeWidth={sel ? 2.5 : 1.5} strokeDasharray={b.dashed ? "6 3" : undefined}
                vectorEffect="non-scaling-stroke" />
              {b.label && <text x={bb[0]} y={bb[1] - 4 / zoom} fontSize={12 / zoom} fill={b.color} fontWeight="600" pointerEvents="none">{b.label}</text>}
            </g>
          );
        })}
        {editable && !drawMode && selBox && HANDLES.map((h) => {
          const [hx, hy] = handlePoint(selBox, h);
          return <rect key={h} x={hx - hs} y={hy - hs} width={hs * 2} height={hs * 2} fill="#fff" stroke="#f59e0b" strokeWidth={1.5}
            vectorEffect="non-scaling-stroke" style={{ cursor: `${h}-resize` }} />;
        })}
        {draft?.kind === "rect" && <rect x={draft.box[0]} y={draft.box[1]} width={draft.box[2]} height={draft.box[3]} className="draft" vectorEffect="non-scaling-stroke" />}
      </svg>
    </div>
  );
}
