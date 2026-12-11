import React, { useEffect, useState } from "react";
import { emailApi } from "../api.js";
import { EngineSelect } from "./Upload.jsx";
import { bucket } from "./Inbox.jsx";

const FILTERS = [
  ["needs_review", "Needs review"], ["processing", "Reading…"], ["approved", "Approved"],
  ["rejected", "Rejected"], ["failed", "Failed"], ["all", "All"],
];
const AFTER_LABEL = { markRead: "Mark the message as read", archive: "Mark as read and archive it", none: "Leave the message alone" };

const fmtTime = (iso) => { try { return new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" }); } catch { return ""; } };
const kb = (n) => (n >= 1048576 ? `${(n / 1048576).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1024))} KB`);
const redirectUri = () => `${window.location.origin}/api/email/oauth/callback`;

function Copy({ value }) {
  const [done, setDone] = useState(false);
  return (
    <button type="button" className="btn small" onClick={async () => {
      try { await navigator.clipboard.writeText(value); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* clipboard unavailable */ }
    }}>{done ? "Copied" : "Copy"}</button>
  );
}

function Setup({ info }) {
  return (
    <div className="watch-form" style={{ marginTop: 0, paddingTop: 0, borderTop: 0 }}>
      <div className="muted small">
        <b>Before connecting:</b> in {info.label.split(" / ")[0]}'s developer console, register an app and copy its <b>Client ID</b> here.
        <div className="setup-steps">{info.console}</div>
        When it asks for a redirect URI, use exactly this (the app runs on a local port, so it must match):
      </div>
      <div className="redirect-row"><code>{redirectUri()}</code><Copy value={redirectUri()} /></div>
    </div>
  );
}

function AddAccount({ providers, onCreate, onCancel, notify }) {
  const [provider, setProvider] = useState("gmail");
  const [label, setLabel] = useState("");
  const [clientId, setClientId] = useState("");
  const [clientSecret, setClientSecret] = useState("");
  const [busy, setBusy] = useState(false);
  const info = providers[provider];

  async function submit(e) {
    e.preventDefault();
    setBusy(true);
    try {
      await onCreate({ provider, label: label.trim() || info.label, clientId: clientId.trim(), clientSecret: clientSecret.trim() || undefined });
      notify(`${info.label} account added. Press Connect to sign in.`, "ok");
    } catch (e2) { notify(e2.message, "error"); }
    finally { setBusy(false); }
  }

  return (
    <form className="watch-form account-add" onSubmit={submit}>
      <label>Mail provider
        <select value={provider} onChange={(e) => setProvider(e.target.value)}>
          {Object.entries(providers).map(([k, p]) => <option key={k} value={k}>{p.label}</option>)}
        </select>
      </label>
      <Setup info={info} />
      <label>Name for this account <span className="muted">(optional)</span>
        <input value={label} onChange={(e) => setLabel(e.target.value)} placeholder={info.label} />
      </label>
      <label>Client ID
        <input value={clientId} onChange={(e) => setClientId(e.target.value)} placeholder="xxxxxxxx.apps.googleusercontent.com" spellCheck={false} required />
      </label>
      <label>Client secret <span className="muted">(only if your app registration requires one)</span>
        <input type="password" value={clientSecret} onChange={(e) => setClientSecret(e.target.value)} spellCheck={false} />
      </label>
      <div className="watch-actions">
        <button className="btn primary" disabled={busy || !clientId.trim()}>Add account</button>
        <button type="button" className="btn small" onClick={onCancel}>Cancel</button>
      </div>
    </form>
  );
}

function AccountCard({ a, providers, engines, onUpdate, onRemove, onDisconnect, onConnect, notify, mode = "config", onConfigure }) {
  const info = providers[a.provider];
  const [open, setOpen] = useState(false);
  const [f, setF] = useState(a);
  const [folders, setFolders] = useState(null);
  const [busy, setBusy] = useState(false);
  useEffect(() => { if (!open) setF(a); }, [a, open]);
  useEffect(() => {
    if (open && a.connected && !folders) {
      emailApi.folders(a.id).then((r) => setFolders(r.folders)).catch(() => setFolders([]));
    }
  }, [open, a.connected, a.id]); // eslint-disable-line react-hooks/exhaustive-deps
  const set = (k, v) => setF((x) => ({ ...x, [k]: v }));

  async function save() {
    setBusy(true);
    try {
      await onUpdate(a.id, { label: f.label, folder: f.folder, folderName: folders?.find((x) => x.id === f.folder)?.name,
        engine: f.engine, after: f.after, interval: f.interval, clientId: f.clientId, clientSecret: f.clientSecret || undefined });
      notify("Settings saved.", "ok"); setOpen(false);
    } catch (e) { notify(e.message, "error"); } finally { setBusy(false); }
  }
  async function toggle() {
    setBusy(true);
    try { await onUpdate(a.id, { enabled: !a.enabled }); }
    catch (e) { notify(e.message, "error"); } finally { setBusy(false); }
  }
  async function remove() {
    if (!confirm(`Remove "${a.label}"? Already-processed documents are kept.`)) return;
    try { await onRemove(a.id); } catch (e) { notify(e.message, "error"); }
  }

  const status = a.lastError ? <span className="err-text">{a.lastError}</span>
    : !a.connected ? "Not connected yet."
    : a.enabled ? `Checked ${a.lastChecked ? fmtTime(a.lastChecked) : "…"} · every ${Math.round(a.interval / 60) || 1} min`
    : "Paused.";

  return (
    <section className="watch-card">
      <div className="watch-head">
        <span className={`dot ${a.lastError ? "bad" : a.enabled && a.connected ? "live" : "off"}`} aria-hidden />
        <div className="watch-title">
          <b>{a.label}</b> <span className="tag">{info.label}</span>
          {a.connectedEmail && <> · <code>{a.connectedEmail}</code></>}
          <div className="muted small">{status}</div>
        </div>
        <span className="spacer" />
        {mode === "monitor" ? (
          <>
            {a.connected && <button className="btn small" onClick={toggle} disabled={busy}>{a.enabled ? "Pause" : "Resume"}</button>}
            <button className="btn small" onClick={onConfigure}>Configure</button>
          </>
        ) : (
          <>
            {!a.connected
              ? <button className="btn small primary" onClick={() => onConnect(a)}>Connect</button>
              : <>
                  <button className="btn small" onClick={() => onConnect(a)}>Reconnect</button>
                  <button className="btn small" onClick={toggle} disabled={busy}>{a.enabled ? "Pause" : "Resume"}</button>
                </>}
            <button className="btn small" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? "Close" : "Settings"}</button>
          </>
        )}
      </div>
      {open && (
        <div className="watch-form">
          <label>Name <input value={f.label} onChange={(e) => set("label", e.target.value)} /></label>
          <label>Folder / label to watch
            {folders && folders.length ? (
              <select value={f.folder} onChange={(e) => set("folder", e.target.value)}>
                {folders.map((fl) => <option key={fl.id} value={fl.id}>{fl.name}</option>)}
              </select>
            ) : (
              <input value={f.folder} onChange={(e) => set("folder", e.target.value)} placeholder={info.default_folder}
                title={a.connected ? "Loading folders…" : "Connect the account to pick from a list"} />
            )}
          </label>
          <label>OCR engine <EngineSelect engines={engines} value={f.engine} onChange={(v) => set("engine", v)} /></label>
          <label>Check every
            <select value={f.interval} onChange={(e) => set("interval", Number(e.target.value))}>
              {[60, 120, 300, 600, 1800, 3600].map((s) => <option key={s} value={s}>{s < 60 ? `${s}s` : `${s / 60} min`}</option>)}
            </select>
          </label>
          <label>When a message is processed
            <select value={f.after} onChange={(e) => set("after", e.target.value)}>
              {Object.entries(AFTER_LABEL).map(([k, l]) => <option key={k} value={k}>{l}</option>)}
            </select>
          </label>
          <Setup info={info} />
          <label>Client ID <input value={f.clientId} onChange={(e) => set("clientId", e.target.value)} spellCheck={false} /></label>
          <label>Client secret <span className="muted">(leave blank to keep the current one)</span>
            <input type="password" value={f.clientSecret || ""} onChange={(e) => set("clientSecret", e.target.value)} spellCheck={false} /></label>
          <div className="watch-actions">
            <button className="btn primary" disabled={busy} onClick={save}>Save settings</button>
            {a.connected && <button className="btn small" onClick={() => onDisconnect(a.id).catch((e) => notify(e.message, "error"))}>Disconnect</button>}
            <span className="spacer" />
            <button className="btn small danger" onClick={remove}>Remove account</button>
          </div>
        </div>
      )}
    </section>
  );
}

export default function Email({ engines, onOpen, onReviewNext, notify, mode = "monitor", onConfigure, onMonitor }) {
  const [data, setData] = useState(null);
  const [adding, setAdding] = useState(false);
  const [filter, setFilter] = useState("needs_review");

  const refresh = () => emailApi.overview().then(setData).catch(() => {});
  useEffect(() => { refresh(); const t = setInterval(refresh, 4000); return () => clearInterval(t); }, []);

  if (!data) return <p className="empty pad">Loading…</p>;
  const { status, items, providers } = data;

  async function connect(a) {
    try {
      const { authUrl } = await emailApi.connect(a.id);
      const w = window.open(authUrl, "ip-oauth", "width=480,height=680");
      if (!w) notify("Your browser blocked the sign-in window. Allow pop-ups for this page and try Connect again.", "error");
      else notify("Finish signing in in the new window, then come back here.", "ok");
    } catch (e) { notify(e.message, "error"); }
  }
  const act = (fn) => fn().then(setData).catch((e) => notify(e.message, "error"));

  const counts = { all: items.length };
  items.forEach((it) => { const b = bucket(it); counts[b] = (counts[b] || 0) + 1; });
  const shown = items.filter((it) => filter === "all" || bucket(it) === filter);

  const monitorList = (
        <>
          <div className="inbox-bar" style={{ marginTop: 18 }}>
            <div className="seg" role="tablist" aria-label="Filter">
              {FILTERS.map(([k, l]) => (
                <button key={k} role="tab" aria-selected={filter === k} className={filter === k ? "on" : ""} onClick={() => setFilter(k)}>
                  {l}{counts[k] ? <span className="count">{counts[k]}</span> : null}
                </button>
              ))}
            </div>
            <span className="spacer" />
            <button className="btn small" onClick={() => act(() => emailApi.scanNow().then(refresh))} title="Check every connected mailbox right now">Check now</button>
            <button className="btn primary" disabled={!counts.needs_review} onClick={onReviewNext}>
              Review next{counts.needs_review ? ` (${counts.needs_review})` : ""} →
            </button>
          </div>

          {!shown.length ? (
            <p className="empty pad">{filter === "needs_review" ? "Nothing waiting for review. New mail with an invoice attached shows up here once it's read." : "Nothing here."}</p>
          ) : (
            <table className="table inbox-table">
              <thead><tr><th>From</th><th>Subject / file</th><th>Received</th><th>Found</th><th>State</th><th /></tr></thead>
              <tbody>
                {shown.map((it) => {
                  const b = bucket(it);
                  return (
                    <tr key={it.id}>
                      <td>{it.from}<div className="muted small">{it.label}</div></td>
                      <td>{it.subject}<div className="muted small">{it.name} · {kb(it.size)}</div></td>
                      <td className="nowrap">{fmtTime(it.received || it.added)}</td>
                      <td>
                        {it.fields != null ? (
                          <>{it.fields} field{it.fields === 1 ? "" : "s"}{it.tables ? ` · ${it.tables} table${it.tables === 1 ? "" : "s"}` : ""}
                            {it.low > 0 && <span className="tag warn" title="Fields the app is unsure about"> {it.low} unsure</span>}</>
                        ) : <span className="muted">—</span>}
                      </td>
                      <td>
                        {b === "processing" && <span className="tag"><span className="spin" aria-hidden /> {it.state === "queued" ? "queued" : "reading"}</span>}
                        {b === "needs_review" && <span className="tag warn">needs review</span>}
                        {b === "approved" && <span className="tag st-reviewed">approved</span>}
                        {b === "rejected" && <span className="tag danger-tag">rejected</span>}
                        {b === "failed" && <span className="tag danger-tag" title={it.error}>failed</span>}
                        {b === "failed" && <div className="muted small err-line">{it.error}</div>}
                      </td>
                      <td className="right nowrap">
                        {it.doc_id && b !== "failed" && b !== "processing" && (
                          <button className={`btn small ${b === "needs_review" ? "primary" : ""}`} onClick={() => onOpen(it)}>
                            {b === "needs_review" ? "Review" : "Open"}
                          </button>
                        )}{" "}
                        {b !== "processing" && <button className="btn small" title="Remove from this list (the document itself is kept)" onClick={() => act(() => emailApi.forget(it.id))}>✕</button>}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
        </>
  );

  const cards = (m) => status.accounts.map((a) => (
    <AccountCard key={a.id} a={a} providers={providers} engines={engines} mode={m} onConfigure={onConfigure}
      onUpdate={(id, body) => emailApi.updateAccount(id, body).then(setData)}
      onRemove={(id) => emailApi.removeAccount(id).then(setData)}
      onDisconnect={(id) => emailApi.disconnect(id).then(setData)}
      onConnect={connect} notify={notify} />
  ));

  if (mode === "monitor") {
    const live = status.accounts.filter((a) => a.connected && a.enabled && !a.lastError).length;
    if (!status.accounts.length) {
      return (
        <div className="inbox">
          <p className="empty pad">No mailbox is connected yet.</p>
          <button className="btn primary" onClick={onConfigure}>Connect a mailbox →</button>
        </div>
      );
    }
    return (
      <div className="inbox">
        <div className="accounts">{cards("monitor")}</div>
        <div className="stat-strip">
          <div><b>{live}/{status.accounts.length}</b><span>mailboxes live</span></div>
          <div><b>{status.queued || 0}</b><span>in queue</span></div>
          <div><b>{counts.needs_review || 0}</b><span>needs review</span></div>
          <div><b>{counts.approved || 0}</b><span>approved</span></div>
          <div><b>{counts.failed || 0}</b><span>failed</span></div>
        </div>
        {monitorList}
      </div>
    );
  }

  return (
    <div className="inbox">
      <p className="muted page-lead">Connect Gmail or Outlook mailboxes. New messages with a PDF or image attached are downloaded, read, checked by the workflow rules and queued for review.</p>
      <div className="accounts">
        {status.accounts.map((a) => (
          <AccountCard key={a.id} a={a} providers={providers} engines={engines} mode="config"
            onUpdate={(id, body) => emailApi.updateAccount(id, body).then(setData)}
            onRemove={(id) => emailApi.removeAccount(id).then(setData)}
            onDisconnect={(id) => emailApi.disconnect(id).then(setData)}
            onConnect={connect} notify={notify} />
        ))}
        {adding ? (
          <section className="watch-card">
            <AddAccount providers={providers} notify={notify}
              onCreate={(body) => emailApi.addAccount(body).then((d) => { setData(d); setAdding(false); })}
              onCancel={() => setAdding(false)} />
          </section>
        ) : (
          <button className="btn" onClick={() => setAdding(true)}>+ Connect a mailbox</button>
        )}
      </div>

      {status.accounts.length > 0 && (
        <p style={{ marginTop: 18 }}><button className="btn" onClick={onMonitor}>Open email monitor →</button></p>
      )}
    </div>
  );
}
