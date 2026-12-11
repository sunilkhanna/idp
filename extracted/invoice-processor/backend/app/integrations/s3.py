"""Amazon S3 (and S3-compatible storage: MinIO, Wasabi, Cloudflare R2, DigitalOcean Spaces...): read invoices put
under one prefix, upload approved documents under another. Needs `pip install boto3`."""
from __future__ import annotations

from .base import IntegrationError, field
from .registry import register
from .storage import FileStoreConnector, storage_fields


def _client(cfg):
    try:
        import boto3
        from botocore.config import Config
    except ImportError:
        raise IntegrationError("S3 needs boto3: pip install boto3")
    kw = {"region_name": cfg.get("region") or None, "config": Config(retries={"max_attempts": 3}, connect_timeout=15, read_timeout=60)}
    if cfg.get("endpoint_url"):
        kw["endpoint_url"] = cfg["endpoint_url"].strip()
    if cfg.get("access_key_id"):
        kw.update(aws_access_key_id=cfg["access_key_id"].strip(), aws_secret_access_key=(cfg.get("secret_access_key") or "").strip())
    return boto3.client("s3", **kw)


def _err(e):
    code = getattr(e, "response", {}).get("Error", {}).get("Code") if hasattr(e, "response") else None
    return IntegrationError(f"S3: {code or e}")


def _prefix(p):
    p = (p or "").strip().lstrip("/")
    return p if not p or p.endswith("/") else p + "/"


@register
class S3(FileStoreConnector):
    id = "s3"
    label = "Amazon S3"
    vendor = "AWS / S3-compatible"
    description = "Read invoices from an S3 bucket prefix, and upload approved documents to another prefix."
    requires = (("boto3", "boto3"),)
    fields = [
        field("bucket", "Bucket", required=True),
        field("region", "Region", default="ap-south-1"),
        field("access_key_id", "Access key ID", help="Blank: use the server's own AWS credentials (IAM role, ~/.aws, env)."),
        field("secret_access_key", "Secret access key", "password"),
        field("endpoint_url", "Endpoint URL (S3-compatible only)", help="e.g. https://<account>.r2.cloudflarestorage.com. Blank for AWS."),
    ] + storage_fields("Inbox prefix", "invoices/inbox/", "invoices/approved/", "invoices/processed/")

    client_factory = staticmethod(_client)

    def _s3(self):
        self.require("bucket")
        return self.client_factory(self.ctx.config)

    @property
    def bucket(self):
        return self.ctx.config["bucket"].strip()

    def status(self):
        b = self.ctx.config.get("bucket")
        return {"connected": bool(b), "account": f"s3://{b}" if b else "", "detail": "" if b else "Add the bucket name."}

    def test(self):
        try:
            self._s3().list_objects_v2(Bucket=self.bucket, Prefix=_prefix(self.ctx.config.get("inbox")), MaxKeys=1)
        except IntegrationError:
            raise
        except Exception as e:  # noqa: BLE001
            raise _err(e)
        return {"ok": True, "detail": f"Can list s3://{self.bucket}/{_prefix(self.ctx.config.get('inbox'))}"}

    def location(self):
        return f"s3://{self.ctx.config.get('bucket')}/{_prefix(self.ctx.config.get('outbox'))}"

    def list_inbox(self):
        pre = _prefix(self.ctx.config.get("inbox"))
        try:
            r = self._s3().list_objects_v2(Bucket=self.bucket, Prefix=pre, MaxKeys=200)
        except Exception as e:  # noqa: BLE001
            raise _err(e)
        out = []
        for o in r.get("Contents", []):
            key = o["Key"]
            rest = key[len(pre):]
            if not rest or "/" in rest:                 # the prefix itself, or a sub-folder
                continue
            mod = o.get("LastModified")
            out.append({"key": f"{key}:{o.get('ETag', '')}", "name": rest, "size": o.get("Size"),
                        "modified": mod.timestamp() if hasattr(mod, "timestamp") else None, "s3key": key})
        return sorted(out, key=lambda e: e["modified"] or 0)

    def read(self, e):
        try:
            return self._s3().get_object(Bucket=self.bucket, Key=e["s3key"])["Body"].read()
        except Exception as ex:  # noqa: BLE001
            raise _err(ex)

    def finish(self, e, action):
        s3 = self._s3()
        try:
            if action == "move":
                dest = _prefix(self.ctx.config.get("processed") or "processed/") + e["name"]
                s3.copy_object(Bucket=self.bucket, Key=dest, CopySource={"Bucket": self.bucket, "Key": e["s3key"]})
            s3.delete_object(Bucket=self.bucket, Key=e["s3key"])
        except Exception as ex:  # noqa: BLE001
            raise _err(ex)

    def put(self, name, data):
        import mimetypes
        try:
            self._s3().put_object(Bucket=self.bucket, Key=_prefix(self.ctx.config.get("outbox")) + name, Body=data,
                                  ContentType=mimetypes.guess_type(name)[0] or "application/octet-stream")
        except Exception as e:  # noqa: BLE001
            raise _err(e)
