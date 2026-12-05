"""The MCP harness: an external agent (Claude Code, any MCP client) answers the model calls.

A provider of type ``harness`` makes no API call. Each call of the pipeline (analysis,
translation, review, doubts, manga OCR) becomes a request in the ``bridge``; the
harness takes it (``POST /api/harness/next``, through the MCP server in ``mcp-server/``),
answers it as the model would, and the pipeline goes on with the answer. Everything else
(checkpoints, glossary, compendium, the site's live view, the output file) is unchanged.
"""

from app.harness.bridge import HarnessAnswerError, HarnessRejected, bridge, current_book

__all__ = ["HarnessAnswerError", "HarnessRejected", "bridge", "current_book"]
