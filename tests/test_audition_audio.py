"""Rendered-audio behavior with a synthetic instrument, plus opt-in live VST3 test."""

import asyncio
import base64
import io
import json
import os
import wave
from pathlib import Path

import numpy as np
import pytest
from mcp.server.fastmcp import FastMCP

from serum_mcp.audition import tool
from serum_mcp.audition.plan import RATE, Batch, Review
from serum_mcp.audition.pool import Pool, make_pool
from serum_mcp.preset.packer import unpack_bytes, unpack_file

pytest.importorskip("pedalboard")
pytest.importorskip("pyloudnorm")
from serum_mcp.audition import audio, session  # noqa: E402


def tone(hz=220, seconds=1):
    x = np.arange(round(RATE * seconds)) / RATE
    return np.array([0.2 * np.sin(2 * np.pi * hz * x)] * 2, dtype=np.float32)


class Synth:
    def render(self, job):
        raw, _, duration = job
        params = unpack_bytes(raw).data["Oscillator0"]["plainParams"]
        octave = 0 if params == "default" else params.get("kParamOctave", 0)
        return tone(220 * 2**octave, duration)


@pytest.fixture
def pool(tmp_path, monkeypatch):
    monkeypatch.setenv("SERUM_AUDITION_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("SERUM_PRESETS_PATH", str(tmp_path))
    return Pool([Synth()])


def test_blind_reuse_save_and_refine(pool):
    plan = Batch(grid={"octave": [0, 1], "delay_mix": [0, 0.2]}, repeat=True)
    result, preview = session.render(plan, pool)
    assert result["stats"]["renders"] == 2
    assert result["stats"]["requested"] == 4
    assert "slots" not in result and "octave" not in json.dumps(result)
    assert "patch_key" not in json.dumps(result)
    run = result["run_id"]
    assert len(result["timeline"]) == 5
    with wave.open(io.BytesIO(preview)) as f:
        assert f.getframerate() == 24000 and f.getnchannels() == 2
    assert session.render(plan, pool)[0]["stats"]["cache_hits"] == 2
    with pytest.raises(ValueError, match="each letter"):
        session.review(Review(action="review", run_id=run, ratings={"A": 5}))
    ratings = {k: i for i, k in enumerate("ABCDE")}
    revealed = session.review(Review(action="review", run_id=run, ratings=ratings))
    a, b = revealed["consistency"]["pair"]
    assert revealed["consistency"]["rating_gap"] == ratings[b] - ratings[a]
    with wave.open(result["reel"]) as f:
        parts = []
        for label in (a, b):
            entry = result["timeline"][ratings[label]]
            f.setpos(round(entry["start_s"] * RATE))
            parts.append(f.readframes(round(1.74 * RATE)))
        assert parts[0] == parts[1]
    wet = next(k for k, v in revealed["slots"].items() if v["external_fx"])
    save = Review(action="review", run_id=run, winner=wet, save_as="试听 1")
    saved = session.review(save)
    assert saved["external_fx_excluded"] == {"delay_mix": 0.2}
    assert unpack_file(saved["saved"]).name == "试听 1"
    with pytest.raises(FileExistsError):
        session.review(save)
    with pytest.raises(ValueError):
        session.review(save.model_copy(update={"save_as": "../unsafe"}))
    follow = Batch(variants=[{"base": saved["next_base"]}], blind=False)
    take = session.render(follow, pool)[0]
    assert take["stats"]["cache_hits"] == 1
    assert take["slots"]["A"]["external_fx"] == {"delay_mix": 0.2}


def test_full_grid_and_dedup(pool):
    plan = Batch(
        grid={"octave": [0, 1, 2, 3], "delay_mix": [0, 0.2, 0.4], "reverb_mix": [0, 0.1, 0.3]},
        limit=5,
        blind=False,
        inline=False,
    )
    out, data = session.render(plan, pool)
    assert data is None and len(out["timeline"]) == 5
    assert out["stats"]["renders"] == 4 and out["stats"]["distinct"] == 36
    assert out["slots"]["A"]["params"] == {"octave": 0}
    # Test synth ignores detune, so even different patches can sound identical.
    out, _ = session.render(Batch(grid={"detune": [0, 0, 0.25]}), pool)
    assert out["stats"]["renders"] == 2 and out["stats"]["distinct"] == 1
    assert session.render(Batch(bpm=130, grid={"detune": [0]}), pool)[0]["stats"]["renders"] == 1
    with pytest.raises(ValueError, match="drive_db"):
        session.render(Batch(grid={"drive_db": [100]}), pool)


def test_reference_and_bed_at_fractional_frame_boundary(tmp_path, pool):
    bed = tmp_path / "backing.wav"
    bed.write_bytes(audio.wav(tone(123, 2)))
    plan = Batch(bed=str(bed), reference=str(bed), offset_s=0.05)
    result, _ = session.render(plan, pool)
    assert [t["slot"] for t in result["timeline"]] == ["reference", "A"]
    assert result["timeline"][1]["start_s"] == 1.99
    assert Path(result["reel"]).exists()
    with pytest.raises(ValueError, match="shorter"):
        session.render(plan.model_copy(update={"offset_s": 1}), pool)


def test_gain_silence_stereo_and_diversity():
    a = tone()
    a[1] *= -1
    x, _, m = audio.process(a, {}, 150)
    y, _, _ = audio.process(a * 0.01, {}, 150)
    assert abs(m["centroid_hz"] - 220) < 2 and m["side_fraction"] == 1
    np.testing.assert_allclose(x, y, atol=1e-5)
    assert abs(audio.match(x)[1] - audio.TARGET) < 0.05
    assert audio.shortlist([[0], [0.1], [10], [3]], 2) == [0, 2]
    for bad in [0, np.nan, np.inf]:
        with pytest.raises(ValueError):
            audio.match(np.full_like(a, bad))


def test_real_mcp_blocks_and_query(monkeypatch, pool):
    monkeypatch.setattr(tool, "_pool", lambda: pool)
    monkeypatch.setattr(
        session,
        "find_reference_presets",
        lambda *a, **kw: json.dumps({"results": [{"path": "init"}]}),
    )
    server = FastMCP("test")
    tool.register(server)
    blocks = asyncio.run(server.call_tool("audition", {"request": {"query": "pluck", "limit": 1}}))
    assert [b.type for b in blocks] == ["text", "audio"]
    assert base64.b64decode(blocks[1].data).startswith(b"RIFF")
    result = json.loads(blocks[0].text)
    request = {"action": "review", "run_id": result["run_id"]}
    blocks = asyncio.run(server.call_tool("audition", {"request": request}))
    assert list(json.loads(blocks[0].text)["slots"]) == ["A"]


@pytest.mark.skipif(os.getenv("SERUM_LIVE_TEST") != "1", reason="needs licensed Serum 2")
def test_live_octaves_and_restore(pool):
    real = make_pool()
    try:
        peaks = []
        for octave in [0, -1, 0]:
            plan = Batch(phrase="note", grid={"octave": [octave]}, fresh=True)
            result, _ = session.render(plan, real)
            assert result["stats"]["renders"] == 1
            with wave.open(result["reel"]) as f:
                values = np.frombuffer(f.readframes(14000), dtype="<i2")[::2]
            peaks.append(np.argmax(abs(np.fft.rfft(values))) * RATE / len(values))
        assert peaks == pytest.approx([262, 131, 262], abs=4)
    finally:
        real.close()
