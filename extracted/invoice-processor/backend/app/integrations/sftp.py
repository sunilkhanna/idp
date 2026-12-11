"""SFTP: read invoices that land in a remote folder (a vendor portal, a scanner, an EDI drop) and upload approved
documents to another. Needs `pip install paramiko`."""
from __future__ import annotations

import io
import posixpath
import stat

from .base import IntegrationError, field
from .registry import register
from .storage import FileStoreConnector, storage_fields


def _connect(cfg):
    try:
        import paramiko
    except ImportError:
        raise IntegrationError("SFTP needs paramiko: pip install paramiko")
    try:
        t = paramiko.Transport((cfg["host"].strip(), int(cfg.get("port") or 22)))
        t.banner_timeout = t.auth_timeout = 20
        key = None
        if (cfg.get("private_key") or "").strip():
            text = cfg["private_key"].strip().replace("\\n", "\n")
            for kc in (paramiko.Ed25519Key, paramiko.RSAKey, paramiko.ECDSAKey):
                try:
                    key = kc.from_private_key(io.StringIO(text), password=cfg.get("password") or None)
                    break
                except Exception:  # noqa: BLE001
                    continue
            if key is None:
                raise IntegrationError("The private key could not be read (RSA, ECDSA or Ed25519, OpenSSH/PEM format).")
        t.start_client(timeout=20)                       # handshake first: check who we are talking to
        if cfg.get("host_key"):                          # ...before any password or key is sent
            got = t.get_remote_server_key().get_base64()
            if got != cfg["host_key"].split()[-1].strip():
                t.close()
                raise IntegrationError("The server's host key does not match the one in settings.")
        if key:
            t.auth_publickey(cfg["username"].strip(), key)
        else:
            t.auth_password(cfg["username"].strip(), cfg.get("password") or "")
        if not t.is_authenticated():
            t.close()
            raise IntegrationError("SFTP sign-in was refused.")
        return paramiko.SFTPClient.from_transport(t)
    except IntegrationError:
        raise
    except Exception as e:  # noqa: BLE001
        raise IntegrationError(f"SFTP connection failed: {e}")


@register
class SFTP(FileStoreConnector):
    id = "sftp"
    label = "SFTP"
    vendor = "SFTP server"
    description = "Read invoices from a folder on an SFTP server, and upload approved documents to another."
    requires = (("paramiko", "paramiko"),)
    fields = [
        field("host", "Host", required=True, help="e.g. sftp.example.com"),
        field("port", "Port", "number", default=22),
        field("username", "Username", required=True),
        field("password", "Password (or key passphrase)", "password"),
        field("private_key", "Private key", "textarea", secret=True, help="Optional. Paste an OpenSSH / PEM private key to sign in with a key."),
        field("host_key", "Server host key (optional)", help="Base64 key to pin, from ssh-keyscan. Blank: any key is accepted."),
    ] + storage_fields("Inbox folder", "/invoices/inbox", "/invoices/approved", "/invoices/processed")

    client_factory = staticmethod(_connect)      # tests swap this

    def _sftp(self):
        self.require("host", "username")
        return self.client_factory(self.ctx.config)

    def status(self):
        cfg = self.ctx.config
        ok = bool(cfg.get("host") and cfg.get("username") and (cfg.get("password") or cfg.get("private_key")))
        return {"connected": ok, "account": f"{cfg.get('username', '')}@{cfg.get('host', '')}" if ok else "",
                "detail": "" if ok else "Add host, username and a password or key."}

    def test(self):
        s = self._sftp()
        try:
            notes = []
            for k in ("inbox", "outbox"):
                p = self.ctx.config.get(k)
                if p:
                    try:
                        s.stat(p)
                        notes.append(f"{p} ✓")
                    except IOError:
                        notes.append(f"{p} missing" + (" (will be created)" if k == "outbox" else ""))
            return {"ok": True, "detail": "Signed in. " + ", ".join(notes)}
        finally:
            s.close()

    def location(self):
        return f"sftp://{self.ctx.config.get('host')}{self.ctx.config.get('outbox', '')}"

    def list_inbox(self):
        inbox = self.ctx.config.get("inbox") or "/"
        s = self._sftp()
        try:
            out = []
            for a in s.listdir_attr(inbox):
                if stat.S_ISDIR(a.st_mode or 0):
                    continue
                out.append({"key": f"{a.filename}:{a.st_size}:{int(a.st_mtime or 0)}", "name": a.filename, "size": a.st_size,
                            "modified": a.st_mtime, "path": posixpath.join(inbox, a.filename)})
            return sorted(out, key=lambda e: e["modified"] or 0)
        finally:
            s.close()

    def read(self, e):
        s = self._sftp()
        try:
            buf = io.BytesIO()
            s.getfo(e["path"], buf)
            return buf.getvalue()
        finally:
            s.close()

    def _mkdirs(self, s, path):
        cur = ""
        for part in [p for p in path.split("/") if p]:
            cur += "/" + part
            try:
                s.stat(cur)
            except IOError:
                s.mkdir(cur)

    def finish(self, e, action):
        s = self._sftp()
        try:
            if action == "delete":
                s.remove(e["path"])
            elif action == "move":
                dest = self.ctx.config.get("processed") or "/processed"
                self._mkdirs(s, dest)
                target = posixpath.join(dest, e["name"])
                try:
                    s.remove(target)
                except IOError:
                    pass
                s.rename(e["path"], target)
        finally:
            s.close()

    def put(self, name, data):
        out = self.ctx.config.get("outbox") or "/"
        s = self._sftp()
        try:
            self._mkdirs(s, out)
            s.putfo(io.BytesIO(data), posixpath.join(out, name))
        finally:
            s.close()
