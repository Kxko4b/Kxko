"""Client for Kxko's staged multi-provider tool-use gateway.

Layout:
- ``transport``     SupabaseToolTransport session loop (__init__, __call__)
- ``compaction``    context-overflow detection and prompt compaction
- ``local_fallback`` local Ollama structured-decision fallback
- ``fallback``      multi-provider AI Assist structured-action fallback
"""

from __future__ import annotations

# Keep these package attributes so callers and tests can target
# ``kxko_runtime.agent_gateway.urllib.request.urlopen``.
import urllib.error
import urllib.request

from .transport import SupabaseToolTransport

__all__ = ["SupabaseToolTransport"]
