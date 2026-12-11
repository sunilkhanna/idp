import React, { useEffect, useState } from "react";
import { integrationsApi } from "../api.js";

const fmtTime = (iso) => { try { return new Date(iso).toLocaleString([], { dateStyle: "short", timeStyle: "short" }); } catch { return ""; } };
const initials = (s) => s.split(/\s+/).map((w) => w[0]).join("").slice(0, 2).toUpperCase();
const zohoConsole = (dc) => (dc === "ca" ? "https://api-console.zohocloud.ca" : `https://api-console.zoho.${dc || "in"}`);
const SETUP = {
  zoho_books: (cfg) => ({ url: zohoConsole(cfg.data_center), where: "the Zoho API Console for your region", what: "a Server-based Application" }),
  sharepoint: () => ({ url: "https://portal.azure.com/#view/Microsoft_AAD_RegisteredApps/ApplicationsListBlade", where: "Azure Portal → App registrations", what: "a Web app with a client secret (delegated: offline_access, User.Read, Files.ReadWrite.All, Sites.Read.All)" }),
  gdrive: () => ({ url: "https://console.cloud.google.com/apis/credentials", where: "Google Cloud Console → Credentials (enable the Drive API)", what: "an OAuth client ID of type Web application" }),
};
const GROUPS = [["accounting", "Accounting"], ["messaging", "Messaging"], ["storage", "Files & storage"]];
const ago = (sec) => { if (!sec) return "never"; const s = Math.max(0, Date.now() / 1000 - sec); return s < 60 ? "just now" : s < 3600 ? `${Math.round(s / 60)} min ago` : `${Math.round(s / 3600)} h ago`; };

function Copy({ value }) {
  const [done, setDone] = useState(false);
  return <button type="button" className="btn small" onClick={async () => {
    try { await navigator.clipboard.writeText(value); setDone(true); setTimeout(() => setDone(false), 1500); } catch { /* no clipboard */ }
  }}>{done ? "Copied" : "Copy"}</button>;
}

/** One setting, rendered from the connector's field schema. */
function Field({ f, value, set, options, isSet }) {
  const choices = f.dynamic ? options[f.key] : f.options;
  if (f.type === "bool") {
    return <label className="check int-bool"><input type="checkbox" checked={!!value} onChange={(e) => set(f.key, e.target.checked)} /> {f.label}
      {f.help && <span className="muted small"> · {f.help}</span>}</label>;
  }
  return (
    <label><span>{f.label}{f.required && <span className="muted"> *</span>}</span>
      {f.type === "select" ? (
        <select value={value ?? ""} onChange={(e) => set(f.key, e.target.value)} disabled={f.dynamic && !choices}>
          {f.dynamic && !choices && <option value="">{value ? `Saved (${value})` : "Connect first, then refresh lists"}</option>}
          {choices && <option value="">Choose…</option>}
          {(choices || []).map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
        </select>
      ) : f.type === "textarea" ? (
        <textarea rows={4} value={value ?? ""} spellCheck={false} onChange={(e) => set(f.key, e.target.value)}
          placeholder={f.secret && isSet ? "•••••••• (saved, leave blank to keep)" : ""} style={{ fontFamily: "ui-monospace, monospace", fontSize: 12 }} />
      ) : (
        <input type={f.type === "password" ? "password" : f.type === "number" ? "number" : "text"} value={value ?? ""} spellCheck={false}
          placeholder={f.secret && isSet ? "•••••••• (saved, leave blank to keep)" : ""} onChange={(e) => set(f.key, e.target.value)} />
      )}
      {f.help && <span className="muted small">{f.help}</span>}
    </label>
  );
}

function Card({ it, redirectUri, onChange, notify }) {
  const [cfg, setCfg] = useState(it.config);
  const [dirty, setDirty] = useState(false);
  const [options, setOptions] = useState({});
  const [busy, setBusy] = useState(null);
  const [log, setLog] = useState([]);
  const [jobs, setJobs] = useState([]);
  const receives = it.capabilities.includes("intake"), sends = it.capabilities.includes("push");
  const [open, setOpen] = useState(false);
  useEffect(() => { if (!dirty) setCfg(it.config); }, [it, dirty]);
  const set = (k, v) => { setCfg((c) => ({ ...c, [k]: v })); setDirty(true); };
  const st = it.status;

  const loadLog = () => {
    if (sends) integrationsApi.log(it.id).then((r) => setLog(r.log)).catch(() => {});
    if (receives) integrationsApi.intake(it.id).then((r) => setJobs(r.jobs)).catch(() => {});
  };
  async function pollNow() {
    if (dirty && !(await save())) return;
    setBusy("poll");
    try {
      const r = await integrationsApi.poll(it.id);
      notify(r.error ? r.error : r.found ? `${r.found} new file(s) found. They are being read now.` : "No new files.", r.error ? "error" : "ok");
      setTimeout(loadLog, 1500); onChange((await integrationsApi.list()).integrations.find((x) => x.id === it.id));
    } catch (e) { notify(e.message, "error"); } finally { setBusy(null); }
  }
  const loadOptions = async (quiet) => {
    if (!st.connected) return;
    setBusy("options");
    try { setOptions((await integrationsApi.options(it.id)).options); }
    catch (e) { if (!quiet) notify(e.message, "error"); }
    finally { setBusy(null); }
  };
  useEffect(() => { loadLog(); loadOptions(true); }, [it.id, st.connected, cfg.organization_id]); // eslint-disable-line react-hooks/exhaustive-deps

  async function save(extra = {}) {
    setBusy("save");
    try {
      const body = { config: {}, ...extra };
      it.fields.forEach((f) => { if (cfg[f.key] !== undefined) body.config[f.key] = cfg[f.key]; });
      const r = await integrationsApi.save(it.id, body);
      setDirty(false); onChange(r);
      if (!extra.enabledOnly) notify(`${it.label} settings saved.`, "ok");
      return r;
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(null); }
  }
  async function connect() {
    if (dirty && !(await save())) return;
    try {
      const { authUrl } = await integrationsApi.connect(it.id);
      const w = window.open(authUrl, "ip-int-oauth", "width=520,height=720");
      if (!w) return notify("Your browser blocked the sign-in window. Allow pop-ups and press Connect again.", "error");
      notify(`Finish signing in to ${it.vendor || it.label} in the new window.`, "ok");
      const t = setInterval(async () => {
        if (!w.closed) return;
        clearInterval(t);
        const r = await integrationsApi.list();
        const me = r.integrations.find((x) => x.id === it.id);
        if (me) onChange(me);
      }, 800);
    } catch (e) { notify(e.message, "error"); }
  }
  async function test() {
    setBusy("test");
    try { const r = await integrationsApi.test(it.id); notify(r.detail, r.ok ? "ok" : "warn"); onChange((await integrationsApi.list()).integrations.find((x) => x.id === it.id)); }
    catch (e) { notify(e.message, "error"); } finally { setBusy(null); }
  }
  async function disconnect() {
    if (!confirm(`Disconnect ${it.label}? Settings are kept; you can connect again any time.`)) return;
    onChange(await integrationsApi.disconnect(it.id));
  }

  const visible = it.fields.filter((f) => !f.show_if || Object.entries(f.show_if).every(([k, v]) => cfg[k] === v));
  const COMMON = ["push_on_approve", "skip_if_sent", "intake_enabled", "poll_interval"];
  const own = visible.filter((f) => !COMMON.includes(f.key));
  const common = visible.filter((f) => COMMON.includes(f.key));
  const setup = SETUP[it.id] && SETUP[it.id](cfg);
  const hookUrl = it.webhook_path ? window.location.origin + it.webhook_path : null;
  const ist = it.intake;

  return (
    <section className="int-card">
      <div className="int-head">
        <span className="int-logo" aria-hidden>{initials(it.label)}</span>
        <div className="int-title">
          <div><b>{it.label}</b> {receives && <span className="tag brand-tag">receives invoices</span>} {sends && <span className="tag">sends approved</span>}</div>
          <div className="muted small">{it.description}</div>
        </div>
        <span className="spacer" />
        <span className={`dot ${st.connected && it.enabled ? "live" : st.detail && !st.connected && it.config.client_id ? "bad" : "off"}`} aria-hidden />
        <span className="small">{st.connected ? (it.enabled ? (it.oauth ? "Connected" : "Ready") : (it.oauth ? "Connected · off" : "Ready · off")) : (it.oauth ? "Not connected" : "Not set up")}{st.account ? ` · ${st.account}` : ""}</span>
        <label className="switch"><input type="checkbox" checked={it.enabled} onChange={(e) => save({ enabled: e.target.checked, enabledOnly: true })} /> On</label>
        <button className="btn small" onClick={() => setOpen(!open)} aria-expanded={open}>{open ? "Close" : "Settings"}</button>
      </div>

      {open && (
        <div className="int-body">
          {!it.available && <div className="banner warn">This connector needs an extra package on the server: <code>{it.install}</code>, then restart the backend.</div>}
          {it.oauth && setup && (
            <div className="int-setup">
              <b>One-time setup</b>
              <ol>
                <li>In <a href={setup.url} target="_blank" rel="noreferrer">{setup.where}</a>, add {setup.what}.</li>
                <li>Use this exact redirect URI: <span className="redirect-row"><code>{redirectUri}</code><Copy value={redirectUri} /></span></li>
                <li>Paste the client ID and secret below, save, then press <b>Connect</b> and sign in.</li>
              </ol>
            </div>
          )}
          {hookUrl && (
            <div className="int-setup">
              <b>Webhook setup</b> (in your Meta app → WhatsApp → Configuration)
              <ol>
                <li>Callback URL: <span className="redirect-row"><code>{hookUrl}</code><Copy value={hookUrl} /></span> It must be reachable from the internet over HTTPS (reverse proxy, Cloudflare Tunnel, ngrok…).</li>
                <li>Verify token: <span className="redirect-row"><code>{cfg.verify_token || "(save once to create one)"}</code>{cfg.verify_token && <Copy value={cfg.verify_token} />}</span> then subscribe to the <b>messages</b> field.</li>
              </ol>
            </div>
          )}
          <div className="watch-form flat-form int-form">
            {own.map((f) => <Field key={f.key} f={f} value={cfg[f.key]} set={set} options={options} isSet={cfg[f.key + "__set"]} />)}
          </div>
          <div className="int-common">{common.map((f) => <Field key={f.key} f={f} value={cfg[f.key]} set={set} options={options} />)}</div>
          <div className="int-actions">
            <button className="btn primary" disabled={!!busy || !dirty} onClick={() => save()}>Save settings</button>
            {it.oauth && <button className="btn" disabled={!!busy} onClick={connect}>{st.connected ? "Reconnect" : "Connect"}</button>}
            <button className="btn" disabled={!!busy || !st.connected || !it.available} onClick={test}>{busy === "test" ? "Testing…" : "Test connection"}</button>
            {receives && it.intake_mode === "poll" && <button className="btn" disabled={!!busy || !st.connected || !it.enabled || !cfg.intake_enabled} onClick={pollNow}
              title={!cfg.intake_enabled ? "Turn on 'Read new invoices' first" : ""}>{busy === "poll" ? "Checking…" : "Check for new files"}</button>}
            {it.fields.some((f) => f.dynamic) && <button className="btn small" disabled={!!busy || !st.connected} onClick={() => loadOptions(false)}>{busy === "options" ? "Loading…" : "↻ Refresh lists"}</button>}
            <span className="spacer" />
            {st.connected && <button className="btn small danger" onClick={disconnect}>Disconnect</button>}
          </div>
          {st.detail && <p className="muted small" style={{ margin: "8px 0 0" }}>{st.detail}</p>}
        </div>
      )}

      {receives && (it.enabled || jobs.length > 0) && (
        <div className="int-log">
          <div className="panel-head"><h2>Recent arrivals</h2>
            <span className="muted small">{ist?.received || 0} received{it.intake_mode === "poll" && cfg.intake_enabled ? ` · checked ${ago(ist?.last_poll)}` : ""}</span></div>
          {ist?.last_error && <p className="small err-text" style={{ margin: "0 0 8px" }}>Last check failed: {ist.last_error}</p>}
          {!jobs.length ? <p className="empty">Nothing received yet.</p> : (
            <table className="table flat">
              <thead><tr><th>When</th><th>File</th><th>From</th><th>State</th></tr></thead>
              <tbody>{jobs.slice(0, 8).map((j) => (
                <tr key={j.id}>
                  <td className="nowrap">{fmtTime(j.added)}</td>
                  <td>{j.name}</td>
                  <td className="muted small">{j.meta?.sender_name || j.meta?.from || j.meta?.remote || ""}</td>
                  <td>{j.state === "ready" ? <span className="tag st-reviewed">read · in review</span> : j.state === "failed" ? <span className="tag danger-tag" title={j.error}>failed</span>
                    : j.state === "duplicate" ? <span className="tag">duplicate</span> : <span className="tag">{j.state}</span>}
                    {j.error && <div className="small err-text">{j.error}</div>}</td>
                </tr>))}</tbody>
            </table>
          )}
        </div>
      )}
      {sends && (it.enabled || log.length > 0) && (
        <div className="int-log">
          <div className="panel-head"><h2>Recent sends</h2><span className="muted small">{it.sent} document{it.sent === 1 ? "" : "s"} sent so far</span></div>
          {!log.length ? <p className="empty">Nothing sent yet. Turn on “Send automatically”, or press “Send to {it.label}” in the editor.</p> : (
            <table className="table flat">
              <thead><tr><th>When</th><th>Document</th><th>Result</th><th>How</th></tr></thead>
              <tbody>{log.slice(0, 8).map((r, i) => (
                <tr key={i}>
                  <td className="nowrap">{fmtTime(r.at)}</td>
                  <td>{r.filename}</td>
                  <td>{r.ok ? <span className="tag st-reviewed">✓ {r.ref || "sent"}</span> : <span className="tag danger-tag">✕ failed</span>}
                    <div className={`small ${r.ok ? "muted" : "err-text"}`}>{r.message} {r.url && <a href={r.url} target="_blank" rel="noreferrer">Open</a>}</div></td>
                  <td className="muted small">{r.trigger}</td>
                </tr>))}</tbody>
            </table>
          )}
        </div>
      )}
    </section>
  );
}

export default function Integrations({ notify }) {
  const [data, setData] = useState(null);
  const load = () => integrationsApi.list().then(setData).catch((e) => notify(e.message, "error"));
  useEffect(() => { load(); }, []); // eslint-disable-line react-hooks/exhaustive-deps
  if (!data) return <p className="empty pad">Loading…</p>;
  const replace = (it) => it && setData((d) => ({ ...d, integrations: d.integrations.map((x) => (x.id === it.id ? it : x)) }));
  return (
    <div className="integrations">
      <p className="muted page-lead">Bring invoices in from WhatsApp and file stores, and send approved ones to your accounting system or storage. Arrivals go through OCR, the workflow rules and the review queue like any upload; sending can happen automatically on approval or by hand from the editor.</p>
      {GROUPS.map(([cat, title]) => {
        const list = data.integrations.filter((x) => x.category === cat);
        return list.length ? (
          <div key={cat}>
            <h2 className="sect">{title}</h2>
            {list.map((it) => <Card key={it.id} it={it} redirectUri={data.redirect_uri} onChange={replace} notify={notify} />)}
          </div>
        ) : null;
      })}
      <p className="muted small">More connectors (QuickBooks, Xero, Tally, Dropbox…) plug in the same way: one backend file each.</p>
    </div>
  );
}

/** Editor side panel: "Send to …" for each connected, enabled connector, with the last result. */
export function IntegrationActions({ doc, dirty, notify }) {
  const [list, setList] = useState([]);
  const [sent, setSent] = useState({});
  const [busy, setBusy] = useState(null);
  useEffect(() => {
    let live = true;
    integrationsApi.list().then((r) => live && setList(r.integrations.filter((x) => x.enabled && x.status.connected && x.capabilities.includes("push")))).catch(() => {});
    integrationsApi.forDoc(doc.id).then((r) => live && setSent(r.sent)).catch(() => {});
    return () => { live = false; };
  }, [doc.id, doc.status]);
  if (!list.length) return null;

  async function send(it, force) {
    setBusy(it.id);
    try {
      const r = await integrationsApi.push(it.id, doc.id, force);
      setSent((s) => ({ ...s, [it.id]: r }));
      notify(r.message || (r.ok ? "Sent." : "Could not send."), r.ok ? (r.skipped ? "info" : "ok") : "error");
      if (r.ok && r.warnings?.length) setTimeout(() => notify("Check: " + r.warnings.join(" "), "warn"), 1200);
    } catch (e) { notify(e.message, "error"); }
    finally { setBusy(null); }
  }

  return (
    <div className="int-actions-bar">
      {list.map((it) => {
        const s = sent[it.id];
        return (
          <div key={it.id} className="int-send">
            <button className="btn small" disabled={!!busy || dirty} title={dirty ? "Save your edits first" : ""} onClick={() => send(it, !!s?.ok)}>
              {busy === it.id ? "Sending…" : s?.ok ? `↻ Send to ${it.label} again` : `→ Send to ${it.label}`}
            </button>
            {s && (s.ok
              ? <span className="small muted">✓ {s.ref || "sent"} {s.url && <a href={s.url} target="_blank" rel="noreferrer">open</a>}</span>
              : <span className="small err-text" title={s.message}>✕ {s.message}</span>)}
          </div>
        );
      })}
    </div>
  );
}
