"""Config-driven wrapper API over upstream REST services."""

import logging as _logging

__version__ = "0.1.0"

# The HTTP libraries log every request URL at INFO level. URLs contain claim IDs and, in `query` auth mode,
# API keys / tokens, so those loggers are pinned to WARNING no matter how the application configures logging.
for _name in ("httpx", "httpcore"):
    _logging.getLogger(_name).setLevel(_logging.WARNING)
