"""Zoho Books: each approved invoice becomes a vendor Bill (accounts payable), with the original file attached.

Setup (once): in the Zoho API Console (api-console.zoho.<dc>) create a "Server-based Application", set its
redirect URI to the one shown in the app, then paste the Client ID and secret here and press Connect.

Mapping:
  vendor      -> found by name in Zoho contacts (vendors), created if missing (configurable)
  invoice no. -> bill_number          date / due date -> date / due_date (YYYY-MM-DD)
  PO number   -> reference_number     line-item table -> line_items (one row each; else a single line)
  tax         -> a "Tax" line, or a Zoho tax applied to each line, or nothing
  any rounding/discount difference to the invoice total -> the bill's adjustment, so totals match
A bill with the same number for the same vendor is never created twice.
API: https://www.zoho.com/books/api/v3/
"""
from __future__ import annotations

import time
import urllib.parse
from pathlib import Path

from .. import store
from .base import Integration, IntegrationError, field
from .mapping import today
from .registry import register

DATA_CENTERS = [("in", "India (zoho.in)"), ("com", "United States (zoho.com)"), ("eu", "Europe (zoho.eu)"),
                ("uk", "United Kingdom (zoho.uk)"), ("com.au", "Australia (zoho.com.au)"), ("jp", "Japan (zoho.jp)"),
                ("ca", "Canada (zohocloud.ca)"), ("sa", "Saudi Arabia (zoho.sa)"), ("com.cn", "China (zoho.com.cn)")]
SCOPE = "ZohoBooks.fullaccess.all"
EXPENSE_TYPES = {"expense", "cost_of_goods_sold", "other_expense"}


def _accounts_host(dc):
    return "https://accounts.zohocloud.ca" if dc == "ca" else f"https://accounts.zoho.{dc}"


def _api_host(dc):
    return "https://www.zohoapis.ca" if dc == "ca" else f"https://www.zohoapis.{dc}"


def _web_host(dc):
    return "https://books.zohocloud.ca" if dc == "ca" else f"https://books.zoho.{dc}"


@register
class ZohoBooks(Integration):
    id = "zoho_books"
    label = "Zoho Books"
    vendor = "Zoho"
    category = "accounting"
    description = "Create a vendor bill in Zoho Books for each approved invoice, with the original file attached."
    docs_url = "https://www.zoho.com/books/api/v3/"
    oauth = True
    fields = [
        field("data_center", "Zoho data center", "select", default="in", options=[{"value": v, "label": l} for v, l in DATA_CENTERS],
              help="Where your Zoho account lives: the domain you sign in at."),
        field("client_id", "Client ID", required=True, help="From api-console.zoho.<your domain> → Server-based Application."),
        field("client_secret", "Client secret", "password", required=True),
        field("organization_id", "Organization", "select", dynamic=True, required=True),
        field("expense_account_id", "Expense account for bill lines", "select", dynamic=True, required=True,
              help="Every line is booked to this account. You can recategorise in Zoho afterwards."),
        field("vendor_mode", "Vendor", "select", default="create", options=[
            {"value": "create", "label": "Find by name, create the vendor if missing"},
            {"value": "find", "label": "Find by name only (fail if missing)"},
            {"value": "default", "label": "Always use one vendor"}]),
        field("default_vendor_id", "Vendor to use", "select", dynamic=True, show_if={"vendor_mode": "default"}),
        field("tax_mode", "Tax", "select", default="line", options=[
            {"value": "line", "label": "Add the invoice's tax as a separate line"},
            {"value": "tax_id", "label": "Apply a Zoho tax to every line"},
            {"value": "none", "label": "Ignore tax"}]),
        field("tax_id", "Zoho tax", "select", dynamic=True, show_if={"tax_mode": "tax_id"}),
        field("date_order", "Dates like 03/04/2026 mean", "select", default="dmy", options=[
            {"value": "dmy", "label": "3 April (day first)"}, {"value": "mdy", "label": "March 4 (month first)"}]),
        field("attach_original", "Attach the original PDF / image to the bill", "bool", default=True),
    ]

    # ---- auth --------------------------------------------------------------------------------------
    @property
    def dc(self):
        return self.ctx.config.get("data_center") or "in"

    def authorize_url(self, redirect_uri, state):
        self.require("client_id", "client_secret")
        q = {"scope": SCOPE, "client_id": self.ctx.config["client_id"].strip(), "response_type": "code",
             "access_type": "offline", "prompt": "consent", "redirect_uri": redirect_uri, "state": state}
        return _accounts_host(self.dc) + "/oauth/v2/auth?" + urllib.parse.urlencode(q)

    def finish_authorize(self, params, redirect_uri):
        if params.get("error"):
            raise IntegrationError(f"Zoho said: {params['error']}")
        code = params.get("code")
        if not code:
            raise IntegrationError("Zoho did not return an authorization code.")
        accounts = params.get("accounts-server") or _accounts_host(self.dc)
        if not accounts.startswith("https://accounts.zoho"):
            raise IntegrationError("Unexpected Zoho accounts server.")
        _, r = self.ctx.http("POST", accounts.rstrip("/") + "/oauth/v2/token", form={
            "grant_type": "authorization_code", "client_id": self.ctx.config["client_id"].strip(),
            "client_secret": self.ctx.config["client_secret"].strip(), "redirect_uri": redirect_uri, "code": code})
        if not isinstance(r, dict) or not r.get("access_token"):
            raise IntegrationError(f"Zoho did not issue a token: {(r or {}).get('error') if isinstance(r, dict) else r}")
        if not r.get("refresh_token"):
            raise IntegrationError("Zoho did not return a refresh token. Remove the app's access in Zoho and connect again.")
        s = self.ctx.secrets
        s.update(access_token=r["access_token"], refresh_token=r["refresh_token"], accounts_server=accounts.rstrip("/"),
                 api_domain=r.get("api_domain") or _api_host(self.dc), expires_at=time.time() + int(r.get("expires_in", 3600)))
        self.ctx.state["connected_at"] = store.now()
        self.ctx.save()
        orgs = self._organizations()
        if len(orgs) == 1 and not self.ctx.config.get("organization_id"):
            self.ctx.config["organization_id"] = orgs[0]["organization_id"]
        self._remember_org(orgs)
        self.ctx.save()

    def _remember_org(self, orgs):
        oid = self.ctx.config.get("organization_id")
        o = next((x for x in orgs if str(x.get("organization_id")) == str(oid)), None)
        if o:
            self.ctx.state.update(org_name=o.get("name"), currency=o.get("currency_code"))

    def _token(self):
        s = self.ctx.secrets
        if not s.get("refresh_token"):
            raise IntegrationError("Zoho Books is not connected. Press Connect.")
        if s.get("access_token") and time.time() < float(s.get("expires_at", 0)) - 60:
            return s["access_token"]
        _, r = self.ctx.http("POST", (s.get("accounts_server") or _accounts_host(self.dc)) + "/oauth/v2/token", form={
            "grant_type": "refresh_token", "client_id": self.ctx.config.get("client_id", "").strip(),
            "client_secret": self.ctx.config.get("client_secret", "").strip(), "refresh_token": s["refresh_token"]})
        if not isinstance(r, dict) or not r.get("access_token"):
            err = r.get("error") if isinstance(r, dict) else r
            raise IntegrationError(f"Could not refresh the Zoho sign-in ({err}). Press Connect again.")
        s.update(access_token=r["access_token"], expires_at=time.time() + int(r.get("expires_in", 3600)))
        if r.get("api_domain"):
            s["api_domain"] = r["api_domain"]
        self.ctx.save()
        return s["access_token"]

    def _api(self, method, path, *, params=None, body=None, files=None, org=True, retry=True):
        params = dict(params or {})
        if org:
            self.require("organization_id")
            params["organization_id"] = self.ctx.config["organization_id"]
        url = (self.ctx.secrets.get("api_domain") or _api_host(self.dc)).rstrip("/") + "/books/v3" + path
        status, r = self.ctx.http(method, url, headers={"Authorization": "Zoho-oauthtoken " + self._token()},
                                  params=params, json_body=body, files=files)
        if status == 401 and retry:
            self.ctx.secrets["expires_at"] = 0
            return self._api(method, path, params=params if not org else {k: v for k, v in params.items() if k != "organization_id"},
                             body=body, files=files, org=org, retry=False)
        if not isinstance(r, dict):
            raise IntegrationError(f"Zoho Books returned an unexpected reply (HTTP {status}).")
        if status >= 400 or r.get("code") not in (0, None):
            raise IntegrationError(f"Zoho Books: {r.get('message') or 'request failed'} (code {r.get('code')}, HTTP {status})")
        return r

    # ---- status / options / test ---------------------------------------------------------------------
    def status(self):
        s, st = self.ctx.secrets, self.ctx.state
        if not s.get("refresh_token"):
            return {"connected": False, "account": "", "detail": "Not connected."}
        org = st.get("org_name")
        return {"connected": True, "account": org or "", "detail": ("Organization: " + org) if org else "Connected. Pick an organization."}

    def _organizations(self):
        return self._api("GET", "/organizations", org=False).get("organizations", [])

    def options(self):
        orgs = self._organizations()
        self._remember_org(orgs)
        self.ctx.save()
        out = {"organization_id": [{"value": str(o["organization_id"]), "label": f"{o.get('name')} ({o.get('currency_code', '')})"} for o in orgs]}
        if self.ctx.config.get("organization_id"):
            accts = self._api("GET", "/chartofaccounts").get("chartofaccounts", [])
            out["expense_account_id"] = [{"value": str(a["account_id"]), "label": a.get("account_name")}
                                         for a in accts if a.get("account_type") in EXPENSE_TYPES and a.get("is_active", True)]
            try:
                taxes = self._api("GET", "/settings/taxes").get("taxes", [])
                out["tax_id"] = [{"value": str(t["tax_id"]), "label": f"{t.get('tax_name')} ({t.get('tax_percentage')}%)"} for t in taxes]
            except IntegrationError:
                out["tax_id"] = []
            vendors = self._api("GET", "/contacts", params={"contact_type": "vendor", "per_page": 200}).get("contacts", [])
            out["default_vendor_id"] = [{"value": str(v["contact_id"]), "label": v.get("contact_name")} for v in vendors]
        return out

    def test(self):
        orgs = self._organizations()
        oid = str(self.ctx.config.get("organization_id") or "")
        o = next((x for x in orgs if str(x.get("organization_id")) == oid), None)
        if not o:
            return {"ok": False, "detail": "Connected, but pick an organization." if orgs else "Connected, but this account has no Zoho Books organization."}
        self._remember_org(orgs)
        self.ctx.save()
        return {"ok": True, "detail": f"Connected to {o.get('name')} ({o.get('currency_code')})."}

    # ---- push --------------------------------------------------------------------------------------
    def _vendor(self, inv):
        cfg = self.ctx.config
        if cfg.get("vendor_mode") == "default":
            if not cfg.get("default_vendor_id"):
                raise IntegrationError("Pick the vendor to use in Zoho Books settings.")
            return cfg["default_vendor_id"], None
        name = inv.get("vendor")
        if not name:
            raise IntegrationError("No vendor name on this invoice. Add a 'Vendor' field, or set Vendor to 'Always use one vendor'.")
        cache = self.ctx.state.setdefault("vendors", {})
        key = name.casefold().strip()
        if key in cache:
            return cache[key], name
        found = self._api("GET", "/contacts", params={"contact_type": "vendor", "contact_name_contains": name[:100]}).get("contacts", [])
        hit = next((c for c in found if key in ((c.get("contact_name") or "").casefold().strip(), (c.get("company_name") or "").casefold().strip())), None)
        if hit:
            vid = str(hit["contact_id"])
        elif cfg.get("vendor_mode") == "find":
            raise IntegrationError(f"Vendor '{name}' is not in Zoho Books. Add it there, or let the app create vendors.")
        else:
            vid = str(self._api("POST", "/contacts", body={"contact_name": name[:200], "contact_type": "vendor"})["contact"]["contact_id"])
        cache[key] = vid
        self.ctx.save()
        return vid, name

    def _lines(self, inv):
        cfg, acct = self.ctx.config, self.ctx.config["expense_account_id"]
        items = [{"account_id": acct, "description": l["description"][:2000], "quantity": l["quantity"], "rate": l["rate"]}
                 for l in inv.get("lines") or []]
        tax = inv.get("tax") if cfg.get("tax_mode") == "line" else None
        if not items:
            base = inv.get("subtotal") if inv.get("subtotal") is not None and (tax or cfg.get("tax_mode") == "tax_id") else inv.get("total")
            if base is None:
                raise IntegrationError("No total or line items on this invoice, so there is nothing to put on the bill.")
            items = [{"account_id": acct, "description": f"Invoice {inv.get('number')}", "quantity": 1, "rate": round(base, 2)}]
        if inv.get("shipping") and inv.get("lines"):
            items.append({"account_id": acct, "description": "Shipping", "quantity": 1, "rate": inv["shipping"]})
        if tax:
            items.append({"account_id": acct, "description": "Tax", "quantity": 1, "rate": tax})
        if cfg.get("tax_mode") == "tax_id" and cfg.get("tax_id"):
            for it in items:
                it["tax_id"] = cfg["tax_id"]
        adjustment = None
        if inv.get("total") is not None and cfg.get("tax_mode") != "tax_id":
            diff = round(inv["total"] - sum(i["quantity"] * i["rate"] for i in items), 2)
            if abs(diff) >= 0.01:
                adjustment = diff
        return items, adjustment

    def push(self, doc, inv):
        self.require("organization_id", "expense_account_id")
        if not inv.get("number"):
            why = next((w for w in inv.get("warnings", []) if "invoice number" in w), "")
            raise IntegrationError((why + " " if why and "No invoice" not in why else "") +
                                   "No usable invoice number on this document. Correct the 'Invoice Number' field and send again.")
        vendor_id, vendor_name = self._vendor(inv)
        existing = self._api("GET", "/bills", params={"bill_number": inv["number"], "vendor_id": vendor_id}).get("bills", [])
        same = next((b for b in existing if str(b.get("bill_number")) == str(inv["number"])), None)
        org, web = self.ctx.config["organization_id"], _web_host(self.dc)
        if same:
            return {"id": same["bill_id"], "ref": same.get("bill_number"), "url": f"{web}/app/{org}#/bills/{same['bill_id']}",
                    "message": f"Bill {same.get('bill_number')} is already in Zoho Books; nothing new was created."}
        items, adjustment = self._lines(inv)
        body = {"vendor_id": vendor_id, "bill_number": inv["number"][:100], "date": inv.get("date") or today(),
                "line_items": items, "notes": f"Created by Invoice Processor from {doc.get('filename')}"[:1000]}
        if inv.get("due_date"):
            body["due_date"] = inv["due_date"]
        if inv.get("po_number"):
            body["reference_number"] = str(inv["po_number"])[:100]
        if adjustment is not None:
            body.update(adjustment=adjustment, adjustment_description="Difference to invoice total")
        bill = self._api("POST", "/bills", body=body)["bill"]
        note = ""
        if self.ctx.config.get("attach_original", True):
            note = self._attach(doc, bill["bill_id"])
        total = bill.get("total", inv.get("total"))
        return {"id": bill["bill_id"], "ref": bill.get("bill_number"), "url": f"{web}/app/{org}#/bills/{bill['bill_id']}",
                "message": f"Bill {bill.get('bill_number')} created" + (f" for {vendor_name}" if vendor_name else "") +
                           (f", total {total}" if total is not None else "") + "." + note}

    def _attach(self, doc, bill_id):
        try:
            d = store.doc_dir(doc["id"])
            src = next(iter(sorted(d.glob("original.*"))), None)
        except KeyError:
            src = None
        if not src:
            return " (original file not found, nothing attached)"
        if src.stat().st_size > 10 * 1024 * 1024:
            return " (original over 10 MB, not attached)"
        try:
            self._api("POST", f"/bills/{bill_id}/attachment", files={"attachment": (Path(doc["filename"]).name or src.name, src.read_bytes())})
            return " Original attached."
        except IntegrationError as e:
            return f" The bill was created but the attachment failed: {e}"
