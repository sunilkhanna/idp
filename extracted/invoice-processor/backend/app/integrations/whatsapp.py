"""WhatsApp (Meta WhatsApp Business Cloud API): vendors or staff send an invoice photo or PDF to your business
number, and it lands in the review queue like any other upload. Optionally the sender gets a short reply.

Setup: in developers.facebook.com create an app with the WhatsApp product, note the phone number ID, create a
permanent access token (System User with whatsapp_business_messaging), and subscribe the webhook to "messages"
with the callback URL and verify token shown in the app. The callback must be public HTTPS (reverse proxy,
Cloudflare Tunnel, ngrok...). Requests are checked against your App Secret (X-Hub-Signature-256).
"""
from __future__ import annotations

import hashlib
import hmac
import json
import mimetypes
import secrets

from .base import Integration, IntegrationError, field
from .registry import register

GRAPH = "https://graph.facebook.com"
EXT = {"application/pdf": ".pdf", "image/jpeg": ".jpg", "image/png": ".png", "image/webp": ".webp", "image/tiff": ".tif"}


@register
class WhatsApp(Integration):
    id = "whatsapp"
    label = "WhatsApp"
    vendor = "Meta"
    category = "messaging"
    description = "Receive invoices sent as photos or PDFs to your WhatsApp Business number."
    docs_url = "https://developers.facebook.com/docs/whatsapp/cloud-api"
    capabilities = ("intake",)
    intake_mode = "webhook"
    fields = [
        field("phone_number_id", "Phone number ID", required=True, help="WhatsApp → API Setup in your Meta app."),
        field("access_token", "Access token", "password", required=True, help="A permanent System User token with whatsapp_business_messaging."),
        field("app_secret", "App secret", "password", help="App settings → Basic. Used to check that webhook calls really come from Meta."),
        field("verify_token", "Webhook verify token", default="", help="Any text; paste the same into the Meta webhook settings. Left blank, one is made for you."),
        field("allowed_senders", "Only accept from these numbers", help="Comma separated, with country code (e.g. 919812345678). Blank: anyone."),
        field("reply", "Reply to the sender", "bool", default=True),
        field("reply_text", "Reply text", default="Thanks, we received your invoice {file}. We'll process it shortly.", show_if={"reply": True},
              help="{file} is replaced by the file name."),
        field("graph_version", "Graph API version", default="v21.0"),
    ]

    def _v(self):
        return (self.ctx.config.get("graph_version") or "v21.0").strip()

    def _auth(self):
        tok = (self.ctx.config.get("access_token") or "").strip()
        if not tok:
            raise IntegrationError("Add the WhatsApp access token first.")
        return {"Authorization": "Bearer " + tok}

    def _graph(self, method, path, **kw):
        status, r = self.ctx.http(method, f"{GRAPH}/{self._v()}/{path.lstrip('/')}", headers=self._auth(), **kw)
        if status >= 400:
            msg = (r.get("error") or {}).get("message") if isinstance(r, dict) else r
            raise IntegrationError(f"WhatsApp: {msg} (HTTP {status})")
        return r

    def _verify_token(self):
        cfg = self.ctx.config
        if not cfg.get("verify_token"):
            cfg["verify_token"] = secrets.token_urlsafe(16)
            self.ctx.save()
        return cfg["verify_token"]

    def status(self):
        cfg = self.ctx.config
        if not (cfg.get("phone_number_id") and cfg.get("access_token")):
            return {"connected": False, "account": "", "detail": "Add the phone number ID and access token."}
        self._verify_token()
        num = self.ctx.state.get("number")
        return {"connected": True, "account": num or "", "detail": f"Verify token: {cfg['verify_token']}"}

    def test(self):
        self.require("phone_number_id", "access_token")
        r = self._graph("GET", self.ctx.config["phone_number_id"], params={"fields": "display_phone_number,verified_name"})
        self.ctx.state["number"] = f"{r.get('verified_name', '')} {r.get('display_phone_number', '')}".strip()
        self.ctx.save()
        return {"ok": True, "detail": f"Connected to {self.ctx.state['number'] or 'your number'}."}

    # ---- webhook -----------------------------------------------------------------------------------
    def webhook_verify(self, q):
        if q.get("hub.mode") == "subscribe" and q.get("hub.verify_token") and hmac.compare_digest(q["hub.verify_token"], self._verify_token()):
            return q.get("hub.challenge", "")
        return None

    def webhook(self, headers, body):
        secret = (self.ctx.config.get("app_secret") or "").strip()
        sig = {k.lower(): v for k, v in headers.items()}.get("x-hub-signature-256", "")
        if secret:
            good = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
            if not hmac.compare_digest(sig, good):
                raise IntegrationError("Bad webhook signature.")
        try:
            payload = json.loads(body.decode() or "{}")
        except ValueError:
            raise IntegrationError("Webhook body is not JSON.")
        allowed = {x.strip().lstrip("+") for x in (self.ctx.config.get("allowed_senders") or "").split(",") if x.strip()}
        items = []
        for entry in payload.get("entry", []):
            for ch in entry.get("changes", []):
                v = ch.get("value", {})
                names = {c.get("wa_id"): (c.get("profile") or {}).get("name") for c in v.get("contacts", [])}
                for m in v.get("messages", []):
                    kind = m.get("type")
                    if kind not in ("document", "image"):
                        continue
                    sender = m.get("from", "")
                    if allowed and sender not in allowed:
                        continue
                    media = m.get(kind) or {}
                    info = self._graph("GET", media["id"])
                    status, data = self.ctx.http("GET", info["url"], headers=self._auth(), raw=True)
                    if status >= 400 or not isinstance(data, (bytes, bytearray)):
                        raise IntegrationError(f"Could not download the WhatsApp media (HTTP {status}).")
                    mime = media.get("mime_type") or info.get("mime_type") or "application/octet-stream"
                    ext = EXT.get(mime.split(";")[0]) or mimetypes.guess_extension(mime) or ""
                    name = media.get("filename") or f"whatsapp-{sender}-{m.get('timestamp', '')}{ext}"
                    if not name.lower().endswith(tuple(EXT.values())) and ext:
                        name += ext
                    items.append({"key": m.get("id") or media["id"], "name": name, "data": bytes(data),
                                  "meta": {"from": sender, "sender_name": names.get(sender), "caption": media.get("caption"), "message_id": m.get("id")}})
        return items

    def after_received(self, item, doc, error):
        cfg = self.ctx.config
        to = (item.get("meta") or {}).get("from")
        if not (cfg.get("reply") and to and cfg.get("phone_number_id")):
            return
        text = (cfg.get("reply_text") or "Thanks, we received your invoice {file}.").replace("{file}", item.get("name", ""))
        if error:
            text = f"Sorry, we could not read {item.get('name', 'your file')}: {error} Please send a clear photo or the PDF."
        self._graph("POST", f"{cfg['phone_number_id']}/messages",
                    json_body={"messaging_product": "whatsapp", "to": to, "type": "text", "text": {"body": text[:1000]}})
