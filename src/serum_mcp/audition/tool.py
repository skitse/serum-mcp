"""One MCP tool for rendering and post-listening decisions."""

import base64
import json
from functools import cache
from threading import Lock

import anyio
from mcp.server.fastmcp import FastMCP
from mcp.types import AudioContent, TextContent, ToolAnnotations

from .plan import Batch, Review
from .pool import make_pool

_pool = cache(make_pool)
_lock = Lock()


def _execute(request):
    from .session import render, review

    if isinstance(request, Review):
        result, preview = review(request), None
    else:
        with _lock:
            result, preview = render(request, _pool())
    blocks = [TextContent(type="text", text=json.dumps(result, ensure_ascii=False))]
    if preview:
        blocks.append(
            AudioContent(
                type="audio", mimeType="audio/wav", data=base64.b64encode(preview).decode()
            )
        )
    return blocks


async def audition(request: Batch | Review) -> list:
    """Compare Serum 2 patches in ONE call. Use request={"action":"render",
    "grid":{"unison":[2,7],"detune":[0.04,0.16],"reverb_mix":[0,0.25]},"repeat":true}.
    Or set query="reese" to search and hear local presets immediately. Alternatively,
    supply variants=[{"base":"...SerumPreset","params":{"macro1":50}},...].
    Every variant crosses the grid. First is retained when shortlisting. Up to 48 tests,
    8 distinct clips + optional hidden duplicate. Osc A unison 1..16, octave -4..4,
    detune/sustain/cutoff 0..1 (enables filter 1), Env 1 times in seconds, macros 0..100.
    External drive_db 0..24, delay_mix/reverb_mix 0..1 stay outside saved presets.
    BPM schedules MIDI & external delay. For a mix check set bed to a local audio path.
    Returns timed stereo WAV + path. Listen and rate by letter BEFORE revealing anything.
    Never infer listening impressions from text if your client drops audio.
    Then request={"action":"review","run_id":"...","ratings":{"A":7,"B":8},"winner":"B"}
    with ALL letters rated 0..10, or just run_id and action to reveal. Use next_base for
    follow-ups, including as an unchanged control. Add save_as only for explicit export.
    """
    return await anyio.to_thread.run_sync(_execute, request)


def register(server: FastMCP):
    server.tool(
        title="Audition Serum 2 variants",
        annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, openWorldHint=False),
        structured_output=False,
    )(audition)


def main():
    """Small tool catalog for listening-only sessions."""
    from importlib.util import find_spec

    if not all(find_spec(dep) for dep in ("pedalboard", "pyloudnorm", "scipy")):
        raise SystemExit("Install the audition extra: uv sync --extra audition")
    server = FastMCP("serum-listen")
    register(server)
    server.run()
