"""Connectors to other systems (accounting first).

Add a connector:
  1. Create `integrations/<name>.py` with a subclass of `base.Integration`, decorated with `@register`.
  2. Import it at the bottom of this file.
That's all: the API, the settings form in the UI, "send on approve" and the sync log pick it up.
"""
from .base import Integration, IntegrationError, field  # noqa: F401
from .registry import REGISTRY, get, register, instance, describe_all  # noqa: F401

# built-in connectors
from . import zoho_books, whatsapp, sftp, s3, msgraph, gdrive  # noqa: E402,F401
