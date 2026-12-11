async function j(res) {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(data.error || `Request failed (${res.status})`);
  return data;
}

export const api = {
  upload(file, engine) {
    const fd = new FormData();
    fd.append("file", file);
    if (engine) fd.append("engine", engine);
    return fetch("/api/documents", { method: "POST", body: fd }).then(j);
  },
  engines: () => fetch("/api/ocr/engines").then(j),
  reocr: (id, engine) =>
    fetch(`/api/documents/${id}/reocr`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ engine }),
    }).then(j),
  compare: (id, engines, page = 0) =>
    fetch(`/api/documents/${id}/compare`, {
      method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ engines, page }),
    }).then(j),
  list: () => fetch("/api/documents").then(j),
  get: (id) => fetch(`/api/documents/${id}`).then(j),
  remove: (id) => fetch(`/api/documents/${id}`, { method: "DELETE" }).then(j),
  save: (id, fields, learn, tables) =>
    fetch(`/api/documents/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fields, learn, tables }),
    }).then(j),
  rebuildTable: (id, body) =>
    fetch(`/api/documents/${id}/table`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(j),
  tableCsvUrl: (id, tableId) => `/api/documents/${id}/export?format=csv&table=${tableId}`,
  reextract: (id) => fetch(`/api/documents/${id}/reextract`, { method: "POST" }).then(j),
  pageUrl: (id, n) => `/api/documents/${id}/pages/${n}.png`,
  exportUrl: (id, fmt) => `/api/documents/${id}/export?format=${fmt}`,
  templates: () => fetch("/api/templates").then(j),
  batch: () => fetch("/api/batch").then(j),
  batchConfig: (cfg) =>
    fetch("/api/batch/config", { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(cfg) }).then(j),
  batchScan: () => fetch("/api/batch/scan", { method: "POST" }).then(j),
  batchRetry: (id) => fetch(`/api/batch/jobs/${id}/retry`, { method: "POST" }).then(j),
  batchForget: (id) => fetch(`/api/batch/jobs/${id}`, { method: "DELETE" }).then(j),
  batchExportUrl: (fmt, status = "approved") => `/api/batch/export?format=${fmt}&status=${status}`,
  setReview: (id, review) =>
    fetch(`/api/documents/${id}/review`, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ review }) }).then(j),
  removeTemplate: (id) => fetch(`/api/templates/${id}`, { method: "DELETE" }).then(j),
};

export const emailApi = {
  overview: () => fetch("/api/email").then(j),
  addAccount: (body) =>
    fetch("/api/email/accounts", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(j),
  updateAccount: (id, body) =>
    fetch(`/api/email/accounts/${id}`, { method: "PUT", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) }).then(j),
  removeAccount: (id) => fetch(`/api/email/accounts/${id}`, { method: "DELETE" }).then(j),
  disconnect: (id) => fetch(`/api/email/accounts/${id}/disconnect`, { method: "POST" }).then(j),
  connect: (id) => fetch(`/api/email/accounts/${id}/connect`, { method: "POST" }).then(j),
  folders: (id) => fetch(`/api/email/accounts/${id}/folders`).then(j),
  scanNow: () => fetch("/api/email/scan", { method: "POST" }).then(j),
  retry: (id) => fetch(`/api/email/jobs/${id}/retry`, { method: "POST" }).then(j),
  forget: (id) => fetch(`/api/email/jobs/${id}`, { method: "DELETE" }).then(j),
};

/** Handwritten / filled-forms module */
const json = (method, body) => ({ method, headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
const upload = (file, extra = {}) => {
  const fd = new FormData();
  fd.append("file", file);
  Object.entries(extra).forEach(([k, v]) => fd.append(k, v));
  return { method: "POST", body: fd };
};
export const formsApi = {
  engines: () => fetch("/api/forms/engines").then(j),
  templates: () => fetch("/api/forms/templates").then(j),
  createTemplate: (file, name) => fetch("/api/forms/templates", upload(file, name ? { name } : {})).then(j),
  getTemplate: (id) => fetch(`/api/forms/templates/${id}`).then(j),
  saveTemplate: (id, body) => fetch(`/api/forms/templates/${id}`, json("PUT", body)).then(j),
  deleteTemplate: (id) => fetch(`/api/forms/templates/${id}`, { method: "DELETE" }).then(j),
  suggest: (id) => fetch(`/api/forms/templates/${id}/suggest`, { method: "POST" }).then(j),
  templateImage: (id) => `/api/forms/templates/${id}/image.png`,
  process: (id, file) => fetch(`/api/forms/templates/${id}/process`, upload(file)).then(j),
  submissions: () => fetch("/api/forms/submissions").then(j),
  getSubmission: (id) => fetch(`/api/forms/submissions/${id}`).then(j),
  saveSubmission: (id, values, confirm) => fetch(`/api/forms/submissions/${id}`, json("PUT", { values, confirm })).then(j),
  deleteSubmission: (id) => fetch(`/api/forms/submissions/${id}`, { method: "DELETE" }).then(j),
  alignedUrl: (id) => `/api/forms/submissions/${id}/aligned.png`,
  cropUrl: (sid, fid) => `/api/forms/submissions/${sid}/crops/${fid}.png`,
  exportUrl: (id, fmt) => `/api/forms/submissions/${id}/export?format=${fmt}`,
  samplesUrl: "/api/forms/samples.zip",
};


/** Dashboard, workflow rules and bulk "generate" exports */
const qs = (o) => new URLSearchParams(Object.entries(o).filter(([, v]) => v !== "" && v != null)).toString();
export const insightsApi = {
  dashboard: () => fetch("/api/dashboard").then(j),
  documents: () => fetch("/api/documents-summary").then(j),
  workflow: () => fetch("/api/workflow").then(j),
  saveWorkflow: (cfg) => fetch("/api/workflow", json("PUT", cfg)).then(j),
  revalidate: () => fetch("/api/workflow/revalidate", { method: "POST" }).then(j),
  evaluate: (id) => fetch(`/api/workflow/evaluate/${id}`).then(j),
  preview: (opts) => fetch(`/api/generate?${qs({ ...opts, preview: 1 })}`).then(j),
  generateUrl: (opts) => `/api/generate?${qs(opts)}`,
};

/** Connectors (Zoho Books, ...). Generic: the same calls work for every integration id. */
export const integrationsApi = {
  list: () => fetch("/api/integrations").then(j),
  save: (id, body) => fetch(`/api/integrations/${id}`, json("PUT", body)).then(j),
  connect: (id) => fetch(`/api/integrations/${id}/connect`, { method: "POST" }).then(j),
  disconnect: (id) => fetch(`/api/integrations/${id}/disconnect`, { method: "POST" }).then(j),
  options: (id) => fetch(`/api/integrations/${id}/options`).then(j),
  test: (id) => fetch(`/api/integrations/${id}/test`, { method: "POST" }).then(j),
  log: (id, limit = 20) => fetch(`/api/integrations/${id}/log?limit=${limit}`).then(j),
  push: (id, docId, force = false) => fetch(`/api/integrations/${id}/push/${docId}`, json("POST", { force })).then(async (r) => r.json()),
  preview: (id, docId) => fetch(`/api/integrations/${id}/preview/${docId}`).then(j),
  forDoc: (docId) => fetch(`/api/documents/${docId}/integrations`).then(j),
  poll: (id) => fetch(`/api/integrations/${id}/poll`, { method: "POST" }).then(j),
  intake: (id) => fetch(`/api/integrations/${id}/intake`).then(j),
};

/** Review queue: one list across every source, exceptions first, side-by-side compare, bulk actions. */
export const reviewApi = {
  queue: (filter = "all", light = false) => fetch(`/api/review/queue?filter=${filter}${light ? "&light=1" : ""}`).then(j),
  compare: (id) => fetch(`/api/review/${id}/compare`).then(j),
  bulk: (ids, action, learn = false) => fetch("/api/review/bulk", json("POST", { ids, action, learn })).then(j),
};
