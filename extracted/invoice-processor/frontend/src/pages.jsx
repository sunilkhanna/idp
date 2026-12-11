import React from "react";
import { ICONS } from "./icons.jsx";
import Dashboard from "./components/Dashboard.jsx";
import Workflow from "./components/Workflow.jsx";
import Generate from "./components/Generate.jsx";
import Integrations from "./components/Integrations.jsx";
import ReviewQueue from "./components/ReviewQueue.jsx";
import Inbox from "./components/Inbox.jsx";
import Email from "./components/Email.jsx";
import FormsView from "./components/forms/FormsView.jsx";
import { DocumentsList, TemplatesList } from "./components/Lists.jsx";

/**
 * Every page of the app, in sidebar order. To add a page: add one entry here.
 *   id      unique view id          group   sidebar section       sub   optional sub-heading inside a section
 *   label   sidebar label           title   page heading (defaults to label)
 *   render  (ctx) => element        bare    true if the page draws its own <main> (no heading/padding)
 *   (no render: the page is drawn by App itself, as "workspace" is, the editor)
 * ctx holds: go(view), notify(msg, kind), engines, batch, setBatch, openDoc(doc), openDocById(id),
 *            reviewAny(), reviewNext(origin), openFromInbox(item), openFromEmail(item), openFromReview(item)
 */
export const PAGE_LIST = [
  { id: "dashboard", group: "Overview", label: "Dashboard", icon: ICONS.dashboard,
    render: (c) => <Dashboard go={c.go} onOpenDoc={c.openDocById} onReviewNext={c.reviewAny} notify={c.notify} /> },

  { id: "review", group: "Documents", label: "Review queue", icon: ICONS.review,
    render: (c) => <ReviewQueue notify={c.notify} onOpenInEditor={c.openFromReview} /> },
  { id: "workspace", group: "Documents", label: "Process invoice", icon: ICONS.invoices },
  { id: "documents", group: "Documents", label: "All documents", icon: ICONS.documents,
    render: (c) => <DocumentsList onOpen={c.openDoc} onError={(m) => c.notify(m, "error")} notify={c.notify} /> },
  { id: "templates", group: "Documents", label: "Learned layouts", icon: ICONS.templates,
    render: (c) => <>
      <p className="muted">Each layout is a vendor format the app has learned from your corrections. New uploads that look the same are extracted using it.</p>
      <TemplatesList onError={(m) => c.notify(m, "error")} /></> },
  { id: "forms", group: "Documents", label: "Handwritten forms", icon: ICONS.forms, bare: true,
    render: (c) => <FormsView notify={c.notify} /> },

  { id: "email-config", group: "Configuration", sub: "Email", subIcon: ICONS.email, label: "Configuration", title: "Email · Configuration", icon: ICONS.settings,
    render: (c) => <Email engines={c.engines} notify={c.notify} mode="config" onConfigure={() => c.go("email-config")} onMonitor={() => c.go("email-monitor")}
      onOpen={c.openFromEmail} onReviewNext={() => c.reviewNext("email", [], null)} /> },
  { id: "email-monitor", group: "Configuration", sub: "Email", label: "Monitor", title: "Email · Monitor", icon: ICONS.monitor,
    render: (c) => <Email engines={c.engines} notify={c.notify} mode="monitor" onConfigure={() => c.go("email-config")} onMonitor={() => c.go("email-monitor")}
      onOpen={c.openFromEmail} onReviewNext={() => c.reviewNext("email", [], null)} /> },
  { id: "dir-config", group: "Configuration", sub: "Directory", subIcon: ICONS.inbox, label: "Configuration", title: "Directory · Configuration", icon: ICONS.settings,
    render: (c) => <Inbox batch={c.batch} engines={c.engines} notify={c.notify} mode="config" onConfigure={() => c.go("dir-config")} onMonitor={() => c.go("dir-monitor")}
      onBatch={(b) => b.status && c.setBatch(b)} onOpen={c.openFromInbox} onReviewNext={() => c.reviewNext("inbox", [], null)} /> },
  { id: "dir-monitor", group: "Configuration", sub: "Directory", label: "Monitor", title: "Directory · Monitor", icon: ICONS.monitor,
    render: (c) => <Inbox batch={c.batch} engines={c.engines} notify={c.notify} mode="monitor" onConfigure={() => c.go("dir-config")} onMonitor={() => c.go("dir-monitor")}
      onBatch={(b) => b.status && c.setBatch(b)} onOpen={c.openFromInbox} onReviewNext={() => c.reviewNext("inbox", [], null)} /> },
  { id: "integrations", group: "Configuration", label: "Integrations", icon: ICONS.plug,
    render: (c) => <Integrations notify={c.notify} go={c.go} /> },

  { id: "workflow", group: "Automation", label: "Workflow", icon: ICONS.workflow, render: (c) => <Workflow go={c.go} notify={c.notify} /> },
  { id: "generate", group: "Automation", label: "Generate", icon: ICONS.generate, render: (c) => <Generate notify={c.notify} /> },
];

export const PAGES = Object.fromEntries(PAGE_LIST.map((p) => [p.id, p]));

/** Sidebar structure derived from PAGE_LIST: [{group, items: [page | {sub, icon, pages: [page]}]}] */
export const NAV_GROUPS = PAGE_LIST.reduce((groups, p) => {
  let g = groups.find((x) => x.group === p.group);
  if (!g) groups.push((g = { group: p.group, items: [] }));
  if (!p.sub) g.items.push(p);
  else {
    let s = g.items.find((x) => x.sub === p.sub);
    if (!s) g.items.push((s = { sub: p.sub, icon: p.subIcon, pages: [] }));
    s.pages.push(p);
  }
  return groups;
}, []);
