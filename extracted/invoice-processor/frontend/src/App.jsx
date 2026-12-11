import React, { useCallback, useEffect, useRef, useState } from "react";
import { api, emailApi, reviewApi } from "./api.js";
import { inferType, textFromWords, unionBox, wordsInRect } from "./geometry.js";
import { useHistory } from "./useHistory.js";
import Upload from "./components/Upload.jsx";
import Viewer from "./components/Viewer.jsx";
import FieldsPanel from "./components/FieldsPanel.jsx";
import TablesPanel from "./components/TablesPanel.jsx";
import EnginePanel from "./components/EnginePanel.jsx";
import { bucket } from "./components/Inbox.jsx";
import { ICONS } from "./icons.jsx";
import { PAGES, NAV_GROUPS } from "./pages.jsx";
import { IntegrationActions } from "./components/Integrations.jsx";

const uid = () => Math.random().toString(36).slice(2, 12);
const clean = (t) => t.replace(/:\s*$/, "").trim();
const model = (d) => ({ fields: d.fields || [], tables: d.tables || [] });

export default function App() {
  const [view, setView] = useState("dashboard");
  const [doc, setDoc] = useState(null);
  const hist = useHistory({ fields: [], tables: [] });   // one undo stack for fields + tables
  const { fields, tables } = hist.value;
  const [tab, setTab] = useState("fields");
  const [pageIdx, setPageIdx] = useState(0);
  const [selected, setSelected] = useState(null);     // {id, part: key|value|table}
  const [pending, setPending] = useState(null);       // {id|null, part} or {table:true}: next drawing is assigned
  const [tool, setTool] = useState("select");
  const [drawTool, setDrawTool] = useState("rect");
  const [showWords, setShowWords] = useState(false);
  const [zoom, setZoom] = useState(1);
  const [dirty, setDirty] = useState(false);
  const [busy, setBusy] = useState(false);
  const [toast, setToast] = useState(null);
  const [engines, setEngines] = useState(null);
  const [highlight, setHighlight] = useState(null);
  const [rereading, setRereading] = useState(null);   // id of the table being read again
  const [batch, setBatch] = useState(null);           // {status, items} from the watched-folder inbox
  const [mail, setMail] = useState(null);             // {status, items, providers} from the email inboxes
  const [review, setReview] = useState(null);         // {itemId, skipped: [], origin: "inbox"|"email"} while stepping through a queue
  const scroller = useRef(null);

  const notify = useCallback((msg, kind = "info") => setToast({ msg, kind, n: Date.now() }), []);
  useEffect(() => {
    if (!toast) return;
    const t = setTimeout(() => setToast(null), toast.kind === "error" ? 6000 : 3500);
    return () => clearTimeout(t);
  }, [toast]);

  const page = doc?.pages[pageIdx];
  const pageFields = fields.filter((f) => (f.page ?? 0) === pageIdx);
  const pageTables = tables.filter((t) => (t.page ?? 0) === pageIdx);

  const fit = useCallback(() => {
    if (!page || !scroller.current) return;
    setZoom(Math.max(0.2, Math.min(1.5, (scroller.current.clientWidth - 32) / page.width)));
  }, [page]);
  useEffect(() => { const t = setTimeout(fit, 0); return () => clearTimeout(t); }, [fit, view]);
  useEffect(() => {
    window.addEventListener("resize", fit);
    return () => window.removeEventListener("resize", fit);
  }, [fit]);

  // Poll the inbox so new arrivals show up (and the nav badge stays right) without a refresh.
  useEffect(() => {
    let live = true;
    const tick = () => api.batch().then((b) => live && setBatch(b)).catch(() => {});
    tick();
    const t = setInterval(tick, 3000);
    return () => { live = false; clearInterval(t); };
  }, []);
  const waiting = (batch?.items || []).filter((i) => bucket(i) === "needs_review");

  // Poll the email inboxes too, so the nav badge and "Review next" queue stay current even off the Email tab.
  useEffect(() => {
    let live = true;
    const tick = () => emailApi.overview().then((d) => live && setMail(d)).catch(() => {});
    tick();
    const t = setInterval(tick, 4000);
    return () => { live = false; clearInterval(t); };
  }, []);
  const mailWaiting = (mail?.items || []).filter((i) => bucket(i) === "needs_review");

  // The unified review queue (every source): nav badge, and "Review next" / "Next exception" from the editor.
  const [queueItems, setQueueItems] = useState([]);
  const refreshReview = () => reviewApi.queue("all", true).then((d) => setQueueItems(d.items)).catch(() => {});
  useEffect(() => { refreshReview(); const t = setInterval(refreshReview, 5000); return () => clearInterval(t); }, []); // eslint-disable-line react-hooks/exhaustive-deps

  useEffect(() => { api.engines().then(setEngines).catch(() => setEngines(null)); }, []);

  function openDoc(d, rev = null) {
    setReview(rev);
    setDoc(d); hist.reset(model(d)); setPageIdx(0); setSelected(null);
    setPending(null); setTool("select"); setDirty(false); setView("workspace");
    setTab(d.tables?.length && !d.fields?.length ? "tables" : "fields");
  }

  const setFields = (u) => { hist.set((m) => ({ ...m, fields: typeof u === "function" ? u(m.fields) : u })); setDirty(true); };
  const setTables = (u) => { hist.set((m) => ({ ...m, tables: typeof u === "function" ? u(m.tables) : u })); setDirty(true); };

  // ---- field operations ---------------------------------------------------
  function updateField(id, patch) {
    setFields((fs) => fs.map((f) => {
      if (f.id !== id) return f;
      const n = { ...f, ...patch, source: f.source === "manual" ? "manual" : "edited", confidence: 1 };
      if (patch.value) n.type = inferType(n.value.text);
      return n;
    }));
  }
  const deleteField = (id) => {
    setFields((fs) => fs.filter((f) => f.id !== id));
    if (selected?.id === id) setSelected(null);
    if (pending?.id === id) setPending(null);
  };

  function boxChanged(id, part, box) {
    const f = fields.find((x) => x.id === id);
    const ws = wordsInRect(page.words, box);
    const text = ws.length ? textFromWords(ws) : f[part].text;
    updateField(id, { [part]: { text: part === "key" ? clean(text) : text, bbox: box } });
  }

  function startAdd() {
    setTab("fields"); setPending({ id: null, part: "key" });
    setTool(drawTool); setSelected(null);
  }
  function startRedraw(id, part) {
    setPending({ id, part }); setSelected({ id, part }); setTool(drawTool);
  }

  // ---- table operations ---------------------------------------------------
  function startAddTable() {
    setTab("tables"); setPending({ table: true }); setTool(drawTool === "lasso" ? "lasso" : "table"); setSelected(null);
  }

  async function rebuild(t, patch) {
    try {
      const nt = await api.rebuildTable(doc.id, {
        page: t.page ?? 0, bbox: patch.bbox ?? t.bbox, edges: patch.edges, id: t.id,
        header: t.has_header ? true : undefined, reread: patch.reread,
      });
      setTables((ts) => ts.map((x) => (x.id === t.id ? { ...nt, source: x.source === "manual" ? "manual" : "edited" } : x)));
      return nt;
    } catch (e) { notify(e.message, "error"); }
  }
  const tableBox = (id, box) => rebuild(tables.find((t) => t.id === id), { bbox: box, edges: tables.find((t) => t.id === id).edges });
  const tableEdges = (id, edges) => rebuild(tables.find((t) => t.id === id), { edges });
  async function rereadTable(id, engine) {
    const t = tables.find((x) => x.id === id);
    setRereading(id);
    try {
      const nt = await rebuild(t, { reread: engine, edges: t.edges });
      if (nt) {
        const miss = nt.rows.reduce((n, r) => n + r.cells.filter((c) => !c.text.trim()).length, 0);
        notify(`Table read again: ${nt.rows.length} rows${nt.recovered ? `, ${nt.recovered} cell(s) recovered` : ""}${miss ? `, ${miss} still empty` : ""}.`, miss ? "warn" : "ok");
        const d = await api.get(doc.id);               // the page's words were updated on the server
        setDoc((cur) => ({ ...cur, pages: d.pages }));
      }
    } finally { setRereading(null); }
  }
  const redetect = (id) => { const t = tables.find((x) => x.id === id); rebuild(t, {}); };

  async function createTable(box) {
    try {
      const nt = await api.rebuildTable(doc.id, { page: pageIdx, bbox: box });
      setTables((ts) => [...ts, nt]);
      setSelected({ id: nt.id, part: "table" });
      notify(`Table found: ${nt.rows.length} rows × ${nt.edges.length - 1} columns. Drag the dividers to adjust.`, "ok");
    } catch (e) { notify(e.message, "error"); }
    finally { setPending(null); setTool("select"); }
  }

  const mapTable = (id, fn) => setTables((ts) => ts.map((t) => (t.id === id ? { ...fn(t), source: t.source === "manual" ? "manual" : "edited" } : t)));
  const editCell = (id, section, ri, ci, text) => mapTable(id, (t) => {
    const setCell = (row) => ({ ...row, cells: row.cells.map((c, i) => (i === ci ? { ...c, text } : c)) });
    if (section === "header") return { ...t, header: setCell(t.header), has_header: true };
    return { ...t, rows: t.rows.map((r, i) => (i === ri ? setCell(r) : r)) };
  });
  const addRow = (id) => mapTable(id, (t) => {
    const last = t.rows[t.rows.length - 1];
    const y = last ? last.y1 : t.header.y1;
    return { ...t, rows: [...t.rows, { y0: y, y1: y, cells: t.edges.slice(1).map(() => ({ text: "", bbox: null })) }] };
  });
  const deleteRow = (id, ri) => mapTable(id, (t) => ({ ...t, rows: t.rows.filter((_, i) => i !== ri) }));
  const deleteCol = (id, ci) => mapTable(id, (t) => {
    const n = t.edges.length - 1;
    if (n <= 1) return t;
    const edges = [...t.edges];
    edges.splice(ci === n - 1 ? ci : ci + 1, 1);      // drop the divider beside the column (merges its area)
    const cut = (r) => ({ ...r, cells: r.cells.filter((_, i) => i !== ci) });
    return { ...t, edges, header: cut(t.header), rows: t.rows.map(cut), columns: t.columns.filter((_, i) => i !== ci) };
  });
  const deleteTable = (id) => {
    setTables((ts) => ts.filter((t) => t.id !== id));
    if (selected?.id === id) setSelected(null);
  };

  function drawn({ words, box, tool: usedTool }) {
    if (pending?.table) {
      const b = box || (words.length ? unionBox(words.map((w) => w.bbox)) : null);
      if (!b) { notify("The lasso didn’t enclose any text.", "warn"); return; }
      createTable(b);
      return;
    }
    if (!words.length && usedTool === "lasso") { notify("The lasso didn’t enclose any text.", "warn"); return; }
    const snapped = words.length ? unionBox(words.map((w) => w.bbox)) : box;
    const raw = textFromWords(words);
    const p = pending || { id: null, part: "key" };
    if (p.id == null) {
      const id = uid();
      setFields((fs) => [...fs, {
        id, page: pageIdx, key: { text: clean(raw), bbox: snapped }, value: { text: "", bbox: null },
        type: "text", confidence: 1, source: "manual",
      }]);
      setPending({ id, part: "value" }); setSelected({ id, part: "key" });
      notify("Now draw the value for that key.");
    } else {
      const text = p.part === "key" ? clean(raw) : raw;
      setFields((fs) => fs.map((f) => {
        if (f.id !== p.id) return f;
        const n = { ...f, page: pageIdx, [p.part]: { text: text || f[p.part].text, bbox: snapped },
          source: f.source === "manual" ? "manual" : "edited", confidence: 1 };
        if (p.part === "value") n.type = inferType(n.value.text);
        return n;
      }));
      setSelected({ id: p.id, part: p.part }); setPending(null); setTool("select");
    }
  }

  // ---- save / export -------------------------------------------------------
  async function save(learn, quiet = false) {
    const complete = fields.filter((f) => f.value.bbox);
    const dropped = fields.length - complete.length;
    setBusy(true);
    try {
      const r = await api.save(doc.id, complete, learn, tables);
      setDoc(r.doc); hist.reset(model(r.doc)); setDirty(false); setSelected(null);
      if (!quiet) notify(learn
        ? `Saved. Learned layout “${r.learned.name}” (${r.learned.samples} sample${r.learned.samples === 1 ? "" : "s"}).`
        : "Saved." + (dropped ? ` ${dropped} field(s) without a value were skipped.` : ""), "ok");
      return true;
    } catch (e) { notify(e.message, "error"); return false; }
    finally { setBusy(false); }
  }

  // ---- review queue (shared by the watched-folder Inbox and the Email tab) --------------
  const refreshBatch = () => api.batch().then(setBatch).catch(() => {});
  const refreshMail = () => emailApi.overview().then(setMail).catch(() => {});
  const QUEUE_LABEL = { inbox: "Directory monitor", email: "Email monitor", queue: "Review queue" };
  const QUEUE_VIEW = { inbox: "dir-monitor", email: "email-monitor", queue: "review" };
  const queueFor = (origin) => (origin === "email" ? mailWaiting : origin === "queue" ? queueItems : waiting);
  const refreshQueue = (origin) => (origin === "email" ? refreshMail() : origin === "queue" ? refreshReview() : refreshBatch());
  const isException = (i) => (i.exception != null ? i.exception : (i.low || 0) > 0);

  async function openFromQueue(item, origin, skipped = []) {
    try { openDoc(await api.get(item.doc_id), { itemId: item.id, skipped, origin }); }
    catch (e) { notify(e.message, "error"); }
  }
  const openFromInbox = (item, skipped = []) => openFromQueue(item, "inbox", skipped);
  const openFromEmail = (item, skipped = []) => openFromQueue(item, "email", skipped);
  const openFromReview = (item) => openFromQueue({ id: item.id, doc_id: item.id }, "queue", []);

  // Oldest first, so the queue is worked in arrival order. Skipped ones are left for later: when nothing else is waiting we return to the list, and “Review next” picks them up again.
  const nextWaiting = (origin, skipped, currentId, exceptionsOnly = false) =>
    [...queueFor(origin)].filter((i) => i.id !== currentId && !skipped.includes(i.id) && (!exceptionsOnly || isException(i)))
      .sort((a, b) => (a.added < b.added ? -1 : 1))[0];
  async function reviewNext(origin, skipped = [], currentId = null, exceptionsOnly = false) {
    const n = nextWaiting(origin, skipped, currentId, exceptionsOnly) || (exceptionsOnly ? null : undefined);
    if (n === null) { notify("No more exceptions waiting. The rest passed the checks.", "ok"); return; }
    if (!n) {
      setDoc(null); setReview(null); setDirty(false); setView(QUEUE_VIEW[origin]);
      notify(skipped.length ? `No more new ones. Skipped items are still in ${QUEUE_LABEL[origin]}.` : `${QUEUE_LABEL[origin]} cleared. Nothing left to review.`, "ok");
      return;
    }
    await openFromQueue(n, origin, skipped);
  }
  const leaveOk = () => !dirty || confirm("Discard unsaved edits on this document?");
  async function approveNext() {
    const origin = review.origin;
    if (!(await save(true, true))) return;
    await refreshQueue(origin);
    const left = queueFor(origin).filter((i) => i.id !== review.itemId).length;
    notify(left ? `Approved. ${left} more to review.` : "Approved. That was the last one.", "ok");
    await reviewNext(origin, review.skipped, review.itemId);
  }
  async function rejectNext() {
    const origin = review.origin;
    if (!confirm(`Reject ${doc.filename}? It stays in ${QUEUE_LABEL[origin]} under “Rejected”.`)) return;
    try { await api.setReview(doc.id, "rejected"); } catch (e) { notify(e.message, "error"); return; }
    await refreshQueue(origin); setDirty(false);
    await reviewNext(origin, review.skipped, review.itemId);
  }
  async function skipNext() {
    if (!leaveOk()) return;
    setDirty(false);
    await reviewNext(review.origin, [...review.skipped, review.itemId], review.itemId);
  }
  async function nextException() {
    if (!leaveOk()) return;
    if (!nextWaiting(review.origin, [], review.itemId, true)) { notify("No more exceptions waiting. The rest passed the checks.", "ok"); return; }
    setDirty(false);
    await reviewNext(review.origin, review.skipped, review.itemId, true);
  }
  // Jump to the next field the OCR was unsure about (or that has no value), across pages. Key: E.
  function nextUnsure() {
    const order = [...fields].sort((a, b) => (a.page ?? 0) - (b.page ?? 0) || (a.value.bbox?.[1] ?? a.key.bbox?.[1] ?? 0) - (b.value.bbox?.[1] ?? b.key.bbox?.[1] ?? 0));
    const bad = (f) => (f.confidence ?? 1) < 0.6 || !f.value.text?.trim();
    const at = order.findIndex((f) => f.id === selected?.id);
    const n = order.slice(at + 1).find(bad) || order.slice(0, Math.max(0, at)).find(bad);
    if (!n) { notify(order.some(bad) ? "That is the only unsure field." : "No unsure fields on this document.", "ok"); return; }
    setPageIdx(n.page ?? 0); setTab("fields"); setSelected({ id: n.id, part: "value" }); setTool("select");
  }
  const backToQueue = () => {
    if (!leaveOk()) return;
    const origin = review?.origin || "inbox";
    setDoc(null); setReview(null); setDirty(false); setView(QUEUE_VIEW[origin]);
    refreshQueue(origin);
  };

  async function reextract() {
    if (dirty && !confirm("Re-running detection discards your unsaved edits. Continue?")) return;
    setBusy(true);
    try { openDoc(await api.reextract(doc.id)); notify("Detection re-run with everything learned so far.", "ok"); }
    catch (e) { notify(e.message, "error"); }
    finally { setBusy(false); }
  }

  // ---- keyboard ------------------------------------------------------------
  useEffect(() => {
    const onKey = (e) => {
      if (["INPUT", "TEXTAREA", "SELECT"].includes(e.target.tagName)) return;
      const mod = e.ctrlKey || e.metaKey;
      if (e.key === "Escape") { setPending(null); setTool("select"); setSelected(null); }
      else if ((e.key === "Delete" || e.key === "Backspace") && selected) {
        e.preventDefault();
        selected.part === "table" ? deleteTable(selected.id) : deleteField(selected.id);
      }
      else if (mod && e.key.toLowerCase() === "z") { e.preventDefault(); e.shiftKey ? hist.redo() : hist.undo(); }
      else if (mod && e.key.toLowerCase() === "y") { e.preventDefault(); hist.redo(); }
      else if (!mod && e.key === "v") setTool("select");
      else if (!mod && e.key === "r") { setDrawTool("rect"); setTool("rect"); }
      else if (!mod && e.key === "l") { setDrawTool("lasso"); setTool("lasso"); }
      else if (!mod && e.key === "t") startAddTable();
      else if (!mod && e.key === "e") nextUnsure();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  });
  useEffect(() => {
    if (!dirty) return;
    const h = (e) => { e.preventDefault(); e.returnValue = ""; };
    window.addEventListener("beforeunload", h);
    return () => window.removeEventListener("beforeunload", h);
  }, [dirty]);

  const hint = pending?.table
    ? `Draw a ${tool === "lasso" ? "lasso" : "rectangle"} around the whole table (header + rows) · Esc to cancel`
    : pending
    ? `${pending.id == null ? "New field — " : ""}Draw the ${pending.part.toUpperCase()} with ${tool === "lasso" ? "the lasso" : "a rectangle"} · Esc to cancel`
    : null;

  const chooseTool = (t) => {
    if (t === "table") return startAddTable();
    setTool(t);
    if (t !== "select") { setDrawTool(t); if (pending?.table) setPending(null); } else setPending(null);
  };
  const selectAny = (s) => {
    setSelected(s);
    if (s?.part === "table") setTab("tables");
    else if (s) setTab("fields");
  };

  // Navigation and page titles come from the page registry (pages.jsx): add a page there, not here.
  const badgeFor = { "dir-monitor": waiting.length, "email-monitor": mailWaiting.length, review: queueItems.length };
  const go = (v) => setView(v);
  const navButton = ([k, l, icon], nested) => (
    <button key={k} className={`${view === k ? "active" : ""}${nested ? " nested" : ""}`} onClick={() => go(k)} aria-current={view === k ? "page" : undefined}>
      {icon}<span className="navlabel">{l}</span>
      {badgeFor[k] > 0 && <span className="badge" title="Waiting for review">{badgeFor[k]}</span>}
    </button>
  );
  async function openDocById(id) {
    try { openDoc(await api.get(id)); } catch (e) { notify(e.message, "error"); }
  }
  function reviewAny() {
    if (queueItems.length) return reviewNext("queue", [], null);
    go("review");
  }
  const installedEngines = engines?.engines.filter((e) => e.installed).length;

  return (
    <div className="app">
      <aside className="sidebar">
        <div className="brand"><span className="logo">▦</span><span>Invoice<b>Processor</b></span></div>
        <nav>
          {NAV_GROUPS.map((g) => (
            <div className="nav-group" key={g.group}>
              <div className="nav-head">{g.group}</div>
              {g.items.map((it) => it.sub ? (
                <div className="nav-sub" key={it.sub}>
                  <div className="nav-subhead">{it.icon}<span className="navlabel">{it.sub}</span></div>
                  {it.pages.map((p) => navButton([p.id, p.label, p.icon], true))}
                </div>
              ) : navButton([it.id, it.label, it.icon]))}
            </div>
          ))}
        </nav>
        <span className="spacer" />
        {view === "workspace" && doc && (
          <button className="btn sidebar-upload" onClick={() => { if (!dirty || confirm("Discard unsaved edits?")) { setDoc(null); setReview(null); setDirty(false); } }}>
            {ICONS.plus}<span className="navlabel">New upload</span>
          </button>
        )}
        {engines && (
          <div className="sidebar-foot">{installedEngines} of {engines.engines.length} OCR engines installed</div>
        )}
      </aside>

      <div className="content">
        {toast && <div className={`toast ${toast.kind}`} role="status">{toast.msg}</div>}

        {PAGES[view] && PAGES[view].render && (() => {
          const P = PAGES[view];
          const ctx = { go, notify, batch, setBatch, engines, openDoc, openDocById, reviewAny, reviewNext, openFromInbox, openFromEmail, openFromReview };
          return P.bare ? P.render(ctx) : (
            <main className="pad-page">
              <div className="page-head"><h1>{P.title || P.label}</h1></div>
              {P.render(ctx)}
            </main>
          );
        })()}

        {view === "workspace" && !doc && (
          <main className="pad-page"><Upload engines={engines} onDone={(d) => {
            openDoc(d);
            notify(`Found ${d.fields.length} fields and ${(d.tables || []).length} table${(d.tables || []).length === 1 ? "" : "s"}${d.template ? ` using learned layout “${d.template.name}”` : ""} (${d.engine?.label || "OCR"}).`, "ok");
          }} onError={(m) => notify(m, "error")} /></main>
        )}

        {view === "workspace" && doc && page && (
          <main className={`workspace${review ? " reviewing" : ""}`}>
            {review && (
              <div className="review-bar" role="region" aria-label={`${QUEUE_LABEL[review.origin]} review`}>
                <button className="btn small" onClick={backToQueue}>← {QUEUE_LABEL[review.origin]}</button>
                <span className="where">Reviewing {doc.filename} · {Math.max(0, queueFor(review.origin).filter((i) => i.id !== review.itemId).length)} more waiting</span>
                <button className="btn small" disabled={busy} onClick={nextException} title="Leave this one and open the next document that failed a check">⚑ Next exception</button>
                <button className="btn small" disabled={busy} onClick={skipNext} title="Leave it for later">Skip</button>
                <button className="btn small danger" disabled={busy} onClick={rejectNext}>Reject</button>
                <button className="btn primary" disabled={busy} onClick={approveNext}
                  title="Save your corrections, teach the app this layout, and open the next file">✓ Approve &amp; next</button>
              </div>
            )}
          <section className="canvas-col">
            <div className="toolbar">
              <div className="seg" role="group" aria-label="Tool">
                <button className={tool === "select" ? "on" : ""} onClick={() => chooseTool("select")} title="Select / move / resize (V)">↖ Select</button>
                <button className={tool === "rect" ? "on" : ""} onClick={() => chooseTool("rect")} title="Draw rectangle (R)">▭ Box</button>
                <button className={tool === "lasso" ? "on" : ""} onClick={() => chooseTool("lasso")} title="Lasso (L)">◌ Lasso</button>
                <button className={pending?.table ? "on" : ""} onClick={() => chooseTool("table")} title="Add a table (T)">▦ Table</button>
              </div>
              <label className="check"><input type="checkbox" checked={showWords} onChange={(e) => setShowWords(e.target.checked)} /> OCR words</label>
              <button className="btn small" onClick={nextUnsure} title="Select the next field the OCR was unsure about (E)">⚑ Next unsure field</button>
              <span className="spacer" />
              <button className="btn small" onClick={hist.undo} disabled={!hist.canUndo} title="Undo (Ctrl+Z)">↶</button>
              <button className="btn small" onClick={hist.redo} disabled={!hist.canRedo} title="Redo (Ctrl+Shift+Z)">↷</button>
              <div className="seg">
                <button onClick={() => setZoom((z) => Math.max(0.2, z / 1.2))}>−</button>
                <button onClick={fit} title="Fit width">{Math.round(zoom * 100)}%</button>
                <button onClick={() => setZoom((z) => Math.min(4, z * 1.2))}>+</button>
              </div>
              {doc.pages.length > 1 && (
                <div className="seg">
                  <button disabled={pageIdx === 0} onClick={() => setPageIdx(pageIdx - 1)}>‹</button>
                  <button disabled>Page {pageIdx + 1}/{doc.pages.length}</button>
                  <button disabled={pageIdx === doc.pages.length - 1} onClick={() => setPageIdx(pageIdx + 1)}>›</button>
                </div>
              )}
            </div>
            <div className="canvas-scroll" ref={scroller}>
              <Viewer
                page={page} imageUrl={api.pageUrl(doc.id, pageIdx)} fields={pageFields} tables={pageTables}
                selected={selected} onSelect={selectAny} tool={tool} showWords={showWords}
                zoom={zoom} hint={hint} highlight={highlight}
                onBoxChange={boxChanged} onDrawn={drawn} onTableBox={tableBox} onTableEdges={tableEdges}
              />
            </div>
          </section>

          <aside className="side">
            <div className="doc-head">
              <div>
                <h1 title={doc.filename}>{doc.filename}</h1>
                <p className="muted small">
                  {doc.template ? <>layout <b>{doc.template.name}</b> ({Math.round(doc.template.score * 100)}% match)</> : "new layout"}
                </p>
              </div>
              {dirty && <span className="tag warn">unsaved</span>}
            </div>
            {doc.workflow?.checks && (
              <div className={`banner ${doc.workflow.passed ? "ok" : "warn"} wf-banner`}>
                <b>{doc.workflow.auto_approved ? "Auto-approved by workflow" : doc.workflow.passed ? "Passed workflow checks" : "Workflow checks"}</b>
                <ul>{doc.workflow.checks.map((c) => <li key={c.id} className={c.ok ? "ok" : "bad"}>{c.ok ? "✓" : "✕"} {c.label} <span className="muted">· {c.detail}</span></li>)}</ul>
              </div>
            )}
            <EnginePanel doc={doc} engines={engines} dirty={dirty} onError={(m) => notify(m, "error")}
              onReread={(d) => { openDoc(d); notify(`Re-read with ${d.engine?.label}: ${d.fields.length} fields, ${(d.tables || []).length} table(s).`, "ok"); }} />
            <div className="tabs" role="tablist">
              <button role="tab" aria-selected={tab === "fields"} className={tab === "fields" ? "on" : ""} onClick={() => setTab("fields")}>
                Fields <span className="count">{pageFields.length}</span>
              </button>
              <button role="tab" aria-selected={tab === "tables"} className={tab === "tables" ? "on" : ""} onClick={() => setTab("tables")}>
                Tables <span className="count">{pageTables.length}</span>
              </button>
            </div>
            {tab === "fields" ? (
              <FieldsPanel
                fields={pageFields} selected={selected} pending={pending}
                onSelect={selectAny} onUpdate={updateField} onDelete={deleteField}
                onAdd={startAdd} onRedraw={startRedraw}
              />
            ) : (
              <TablesPanel
                docId={doc.id} tables={pageTables} allTables={tables}
                selectedId={selected?.part === "table" ? selected.id : null}
                onSelect={selectAny} onCell={editCell} onAddRow={addRow} onDeleteRow={deleteRow} onDeleteCol={deleteCol}
                onDelete={deleteTable} onRedetect={redetect} onAdd={startAddTable} onFocusBox={setHighlight}
                engines={engines} onReread={rereadTable} rereading={rereading}
              />
            )}
            <IntegrationActions doc={doc} dirty={dirty} notify={notify} />
            <div className="actions">
              <button className="btn primary" disabled={busy} onClick={() => save(true)}
                title="Save corrections and teach the app this layout">🎓 Save &amp; learn</button>
              <button className="btn" disabled={busy || !dirty} onClick={() => save(false)}>Save</button>
              <a className="btn" href={api.exportUrl(doc.id, "json")}>JSON</a>
              <a className="btn" href={api.exportUrl(doc.id, "csv")} title="Key/value fields as CSV">CSV</a>
              <button className="btn" disabled={busy} onClick={reextract} title="Run detection again using learned layouts">↻</button>
            </div>
          </aside>
        </main>
        )}
      </div>
    </div>
  );
}
