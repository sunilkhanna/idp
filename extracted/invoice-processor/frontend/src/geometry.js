// Pure geometry helpers. Boxes are [x, y, w, h] in page-image pixels.

export const rectFromPoints = (a, b) => [Math.min(a.x, b.x), Math.min(a.y, b.y), Math.abs(a.x - b.x), Math.abs(a.y - b.y)];

export const center = (box) => ({ x: box[0] + box[2] / 2, y: box[1] + box[3] / 2 });

export const pointInBox = (p, box, tol = 0) =>
  p.x >= box[0] - tol && p.x <= box[0] + box[2] + tol && p.y >= box[1] - tol && p.y <= box[1] + box[3] + tol;

/** Ray-casting point-in-polygon. poly = [{x,y}, ...] */
export function pointInPolygon(p, poly) {
  let inside = false;
  for (let i = 0, j = poly.length - 1; i < poly.length; j = i++) {
    const a = poly[i], b = poly[j];
    if (a.y > p.y !== b.y > p.y && p.x < ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x) inside = !inside;
  }
  return inside;
}

export const wordsInRect = (words, rect) => words.filter((w) => pointInBox(center(w.bbox), rect));
export const wordsInPolygon = (words, poly) => (poly.length < 3 ? [] : words.filter((w) => pointInPolygon(center(w.bbox), poly)));

export function unionBox(boxes) {
  if (!boxes.length) return null;
  const x0 = Math.min(...boxes.map((b) => b[0])), y0 = Math.min(...boxes.map((b) => b[1]));
  const x1 = Math.max(...boxes.map((b) => b[0] + b[2])), y1 = Math.max(...boxes.map((b) => b[1] + b[3]));
  return [Math.round(x0), Math.round(y0), Math.round(x1 - x0), Math.round(y1 - y0)];
}

/** Reading-order text: group by line, join lines with ", " (matches the backend). */
export function textFromWords(words) {
  if (!words.length) return "";
  const ws = [...words].sort((a, b) => center(a.bbox).y - center(b.bbox).y);
  const lines = [];
  for (const w of ws) {
    const cy = center(w.bbox).y;
    const ln = lines.find((l) => Math.abs(cy - l.cy) < 0.55 * Math.max(l.h, w.bbox[3]));
    if (ln) { ln.words.push(w); ln.cy = (ln.cy * (ln.words.length - 1) + cy) / ln.words.length; ln.h = Math.max(ln.h, w.bbox[3]); }
    else lines.push({ words: [w], cy, h: w.bbox[3] });
  }
  lines.sort((a, b) => a.cy - b.cy);
  return lines.map((l) => l.words.sort((a, b) => a.bbox[0] - b.bbox[0]).map((w) => w.text).join(" ")).join(", ");
}

export const HANDLES = ["nw", "n", "ne", "e", "se", "s", "sw", "w"];

export function handlePoint(box, h) {
  const [x, y, w, hh] = box;
  const cx = x + w / 2, cy = y + hh / 2;
  return { nw: [x, y], n: [cx, y], ne: [x + w, y], e: [x + w, cy], se: [x + w, y + hh], s: [cx, y + hh], sw: [x, y + hh], w: [x, cy] }[h];
}

export function hitHandle(box, p, tol) {
  for (const h of HANDLES) {
    const [hx, hy] = handlePoint(box, h);
    if (Math.abs(p.x - hx) <= tol && Math.abs(p.y - hy) <= tol) return h;
  }
  return null;
}

/** Resize `box` by dragging handle `h` to point p. Keeps a minimum size. */
export function resizeBox(box, h, p, min = 4) {
  let [x0, y0, x1, y1] = [box[0], box[1], box[0] + box[2], box[1] + box[3]];
  if (h.includes("w")) x0 = Math.min(p.x, x1 - min);
  if (h.includes("e")) x1 = Math.max(p.x, x0 + min);
  if (h.includes("n")) y0 = Math.min(p.y, y1 - min);
  if (h.includes("s")) y1 = Math.max(p.y, y0 + min);
  return [x0, y0, x1 - x0, y1 - y0].map(Math.round);
}

export const moveBox = (box, dx, dy) => [Math.round(box[0] + dx), Math.round(box[1] + dy), box[2], box[3]];

export const clampBox = (box, W, H) => {
  const x = Math.max(0, Math.min(box[0], W - box[2])), y = Math.max(0, Math.min(box[1], H - box[3]));
  return [x, y, box[2], box[3]];
};

const DATE_RE = /^(\d{1,4}[-/.]\d{1,2}[-/.]\d{1,4}|\d{1,2}[ -](jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*[ -,]*\d{2,4}|(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*\.? \d{1,2},? \d{2,4})$/i;
const AMOUNT_RE = /^[-(]?[$€£₹]?\s?[A-Z]{0,3}\s?[$€£₹]?\s?\d[\d,]*(\.\d{1,2})?\)?%?$/;

export function inferType(text) {
  const t = (text || "").trim();
  if (DATE_RE.test(t)) return "date";
  if (/^[\w.+-]+@[\w-]+\.[\w.]+$/.test(t)) return "email";
  if (AMOUNT_RE.test(t) && /\d/.test(t)) return "amount";
  if (/\d/.test(t) && /[A-Za-z]/.test(t) && t.length < 30 && !t.includes(" ")) return "id";
  return "text";
}

/** Index (1..n-1) of the interior column divider near point p, or -1. edges = [x0, e1, ..., xn] */
export function hitDivider(edges, bbox, p, tol) {
  if (p.y < bbox[1] - tol || p.y > bbox[1] + bbox[3] + tol) return -1;
  for (let i = 1; i < edges.length - 1; i++) if (Math.abs(p.x - edges[i]) <= tol) return i;
  return -1;
}

/** Move divider i to x, keeping order and a minimum column width. */
export function moveDivider(edges, i, x, min = 8) {
  const out = [...edges];
  out[i] = Math.round(Math.max(out[i - 1] + min, Math.min(x, out[i + 1] - min)));
  return out;
}
