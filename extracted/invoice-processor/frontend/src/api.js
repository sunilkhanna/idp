// Backend API configuration.
//
// Local development:
//   VITE_API_BASE_URL is unset, so requests use relative /api URLs.
//   Vite proxies /api to http://localhost:8000 (see vite.config.js).
//
// Render / production:
//   Set VITE_API_BASE_URL to the deployed Python backend URL,
//   for example: https://idp-backend.onrender.com

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || "").replace(/\/$/, "");

const apiUrl = (path) => `${API_BASE_URL}${path}`;
const apiFetch = (path, options) => fetch(apiUrl(path), options);

async function j(res) {
  const data = await res.json().catch(() => ({}));
  if (!res.ok) {
    throw new Error(data.error || `Request failed (${res.status})`);
  }
  return data;
}

export const api = {
  upload(file, engine) {
    const fd = new FormData();
    fd.append("file", file);
    if (engine) fd.append("engine", engine);

    return apiFetch("/api/documents", {
      method: "POST",
      body: fd,
    }).then(j);
  },

  engines: () => apiFetch("/api/ocr/engines").then(j),

  reocr: (id, engine) =>
    apiFetch(`/api/documents/${id}/reocr`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engine }),
    }).then(j),

  compare: (id, engines, page = 0) =>
    apiFetch(`/api/documents/${id}/compare`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ engines, page }),
    }).then(j),

  list: () => apiFetch("/api/documents").then(j),

  get: (id) => apiFetch(`/api/documents/${id}`).then(j),

  remove: (id) =>
    apiFetch(`/api/documents/${id}`, { method: "DELETE" }).then(j),

  save: (id, fields, learn, tables) =>
    apiFetch(`/api/documents/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ fields, learn, tables }),
    }).then(j),

  rebuildTable: (id, body) =>
    apiFetch(`/api/documents/${id}/table`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(j),

  tableCsvUrl: (id, tableId) =>
    apiUrl(`/api/documents/${id}/export?format=csv&table=${tableId}`),

  reextract: (id) =>
    apiFetch(`/api/documents/${id}/reextract`, { method: "POST" }).then(j),

  pageUrl: (id, n) => apiUrl(`/api/documents/${id}/pages/${n}.png`),

  exportUrl: (id, fmt) =>
    apiUrl(`/api/documents/${id}/export?format=${fmt}`),

  templates: () => apiFetch("/api/templates").then(j),

  batch: () => apiFetch("/api/batch").then(j),

  batchConfig: (cfg) =>
    apiFetch("/api/batch/config", {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(cfg),
    }).then(j),

  batchScan: () =>
    apiFetch("/api/batch/scan", { method: "POST" }).then(j),

  batchRetry: (id) =>
    apiFetch(`/api/batch/jobs/${id}/retry`, { method: "POST" }).then(j),

  batchForget: (id) =>
    apiFetch(`/api/batch/jobs/${id}`, { method: "DELETE" }).then(j),

  batchExportUrl: (fmt, status = "approved") =>
    apiUrl(`/api/batch/export?format=${fmt}&status=${status}`),

  setReview: (id, review) =>
    apiFetch(`/api/documents/${id}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ review }),
    }).then(j),

  removeTemplate: (id) =>
    apiFetch(`/api/templates/${id}`, { method: "DELETE" }).then(j),
};

export const emailApi = {
  overview: () => apiFetch("/api/email").then(j),

  addAccount: (body) =>
    apiFetch("/api/email/accounts", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(j),

  updateAccount: (id, body) =>
    apiFetch(`/api/email/accounts/${id}`, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    }).then(j),

  removeAccount: (id) =>
    apiFetch(`/api/email/accounts/${id}`, { method: "DELETE" }).then(j),

  disconnect: (id) =>
    apiFetch(`/api/email/accounts/${id}/disconnect`, { method: "POST" }).then(j),

  connect: (id) =>
    apiFetch(`/api/email/accounts/${id}/connect`, { method: "POST" }).then(j),

  folders: (id) => apiFetch(`/api/email/accounts/${id}/folders`).then(j),

  scanNow: () =>
    apiFetch("/api/email/scan", { method: "POST" }).then(j),

  retry: (id) =>
    apiFetch(`/api/email/jobs/${id}/retry`, { method: "POST" }).then(j),

  forget: (id) =>
    apiFetch(`/api/email/jobs/${id}`, { method: "DELETE" }).then(j),
};

/** Handwritten / filled-forms module */
const json = (method, body) => ({
  method,
  headers: { "Content-Type": "application/json" },
  body: JSON.stringify(body),
});

const upload = (file, extra = {}) => {
  const fd = new FormData();
  fd.append("file", file);
  Object.entries(extra).forEach(([k, v]) => fd.append(k, v));
  return { method: "POST", body: fd };
};

export const formsApi = {
  engines: () => apiFetch("/api/forms/engines").then(j),

  templates: () => apiFetch("/api/forms/templates").then(j),

  createTemplate: (file, name) =>
    apiFetch(
      "/api/forms/templates",
      upload(file, name ? { name } : {}),
    ).then(j),

  getTemplate: (id) =>
    apiFetch(`/api/forms/templates/${id}`).then(j),

  saveTemplate: (id, body) =>
    apiFetch(`/api/forms/templates/${id}`, json("PUT", body)).then(j),

  deleteTemplate: (id) =>
    apiFetch(`/api/forms/templates/${id}`, { method: "DELETE" }).then(j),

  suggest: (id) =>
    apiFetch(`/api/forms/templates/${id}/suggest`, { method: "POST" }).then(j),

  templateImage: (id) =>
    apiUrl(`/api/forms/templates/${id}/image.png`),

  process: (id, file) =>
    apiFetch(`/api/forms/templates/${id}/process`, upload(file)).then(j),

  submissions: () => apiFetch("/api/forms/submissions").then(j),

  getSubmission: (id) =>
    apiFetch(`/api/forms/submissions/${id}`).then(j),

  saveSubmission: (id, values, confirm) =>
    apiFetch(
      `/api/forms/submissions/${id}`,
      json("PUT", { values, confirm }),
    ).then(j),

  deleteSubmission: (id) =>
    apiFetch(`/api/forms/submissions/${id}`, { method: "DELETE" }).then(j),

  alignedUrl: (id) =>
    apiUrl(`/api/forms/submissions/${id}/aligned.png`),

  cropUrl: (sid, fid) =>
    apiUrl(`/api/forms/submissions/${sid}/crops/${fid}.png`),

  exportUrl: (id, fmt) =>
    apiUrl(`/api/forms/submissions/${id}/export?format=${fmt}`),

  samplesUrl: apiUrl("/api/forms/samples.zip"),
};

/** Dashboard, workflow rules and bulk "generate" exports */
const qs = (o) =>
  new URLSearchParams(
    Object.entries(o).filter(([, v]) => v !== "" && v != null),
  ).toString();

export const insightsApi = {
  dashboard: () => apiFetch("/api/dashboard").then(j),

  documents: () => apiFetch("/api/documents-summary").then(j),

  workflow: () => apiFetch("/api/workflow").then(j),

  saveWorkflow: (cfg) =>
    apiFetch("/api/workflow", json("PUT", cfg)).then(j),

  revalidate: () =>
    apiFetch("/api/workflow/revalidate", { method: "POST" }).then(j),

  evaluate: (id) =>
    apiFetch(`/api/workflow/evaluate/${id}`).then(j),

  preview: (opts) =>
    apiFetch(`/api/generate?${qs({ ...opts, preview: 1 })}`).then(j),

  generateUrl: (opts) =>
    apiUrl(`/api/generate?${qs(opts)}`),
};

/** Connectors (Zoho Books, ...). Generic: the same calls work for every integration id. */
export const integrationsApi = {
  list: () => apiFetch("/api/integrations").then(j),

  save: (id, body) =>
    apiFetch(`/api/integrations/${id}`, json("PUT", body)).then(j),

  connect: (id) =>
    apiFetch(`/api/integrations/${id}/connect`, { method: "POST" }).then(j),

  disconnect: (id) =>
    apiFetch(`/api/integrations/${id}/disconnect`, { method: "POST" }).then(j),

  options: (id) =>
    apiFetch(`/api/integrations/${id}/options`).then(j),

  test: (id) =>
    apiFetch(`/api/integrations/${id}/test`, { method: "POST" }).then(j),

  log: (id, limit = 20) =>
    apiFetch(`/api/integrations/${id}/log?limit=${limit}`).then(j),

  push: (id, docId, force = false) =>
    apiFetch(
      `/api/integrations/${id}/push/${docId}`,
      json("POST", { force }),
    ).then(async (r) => r.json()),

  preview: (id, docId) =>
    apiFetch(`/api/integrations/${id}/preview/${docId}`).then(j),

  forDoc: (docId) =>
    apiFetch(`/api/documents/${docId}/integrations`).then(j),

  poll: (id) =>
    apiFetch(`/api/integrations/${id}/poll`, { method: "POST" }).then(j),

  intake: (id) =>
    apiFetch(`/api/integrations/${id}/intake`).then(j),
};

/** Review queue: one list across every source, exceptions first, side-by-side compare, bulk actions. */
export const reviewApi = {
  queue: (filter = "all", light = false) =>
    apiFetch(`/api/review/queue?filter=${filter}${light ? "&light=1" : ""}`).then(j),

  compare: (id) =>
    apiFetch(`/api/review/${id}/compare`).then(j),

  bulk: (ids, action, learn = false) =>
    apiFetch("/api/review/bulk", json("POST", { ids, action, learn })).then(j),
};