"""The experiment planner and worker supervisor do not require a VST install."""

import os
import time

import numpy as np
import pytest

from serum_mcp.audition.patch import modify, read_patch
from serum_mcp.audition.plan import Batch, Review
from serum_mcp.audition.pool import Host, Pool
from serum_mcp.audition.vst import processor, verify, vst_state
from serum_mcp.preset.safety import scan_wire_types


def test_expand_and_notes():
    plan = Batch(
        variants=[{}, {"params": {"unison": 3}}],
        grid={"detune": [0.1, 0.2], "delay_mix": [0, 0.5]},
        notes=[(60, 1, 1, 110), (60, 0, 1, 80)],
        bpm=120,
    )
    rows = list(plan.expand())
    assert len(rows) == plan.trial_count == 8
    assert rows[-1].params == {"unison": 3, "delay_mix": 0.5, "detune": 0.2}
    messages, length = plan.performance()
    assert messages == [
        ([144, 60, 80], 0),
        ([128, 60, 0], 0.5),
        ([144, 60, 110], 0.5),
        ([128, 60, 0], 1),
    ]
    assert length == 1.6


@pytest.mark.parametrize(
    "request_data",
    [
        {"variants": []},
        {"grid": {"detune": [float("nan")]}},
        {"grid": {"foo": [0]}},
        {"grid": {"unison": [1] * 7, "cutoff": [0.5] * 7}},
        {"grid": {"attack": [0.5]}, "variants": [{"params": {"attack": 0.2}}]},
        {"query": "bass", "variants": [{}]},
        {"blind": False, "repeat": True},
        {"grid": {"attack": [True]}},
        {"notes": [[60, 0, 2, 0]]},
        {"notes": [[128, 0, 1, 50]]},
        {"notes": [[40, 0, 48, 110]]},
        {"phrase": "pad", "bpm": 60, "grid": {"octave": [0] * 8}},
    ],
)
def test_invalid_batch(request_data):
    with pytest.raises(ValueError):
        Batch(**request_data).performance()


def test_reject_invalid_review():
    for run, ratings in [("../folder", {}), ("a" * 16, {"A": 11}), ("f" * 16, {"../B": 1})]:
        with pytest.raises(ValueError):
            Review(action="review", run_id=run, ratings=ratings)


def test_private_copy_and_vst3_round_trip():
    base = read_patch("init")
    patch = modify(base, {"octave": -1, "unison": 5, "cutoff": 0.65, "macro3": 35})
    assert base.data["Oscillator0"]["plainParams"] == "default"
    assert patch.data["VoiceFilter0"]["plainParams"]["kParamEnable"] == 1.0
    assert patch.data["Macro2"]["plainParams"]["kParamValue"] == 35.0
    assert not scan_wire_types(patch.data)
    data = vst_state(b"VST3" + bytes(36), {"ModSlot55": {"plainParams": "default"}}, patch)
    restored = processor(data)
    assert restored.metadata["component"] == "processor"
    assert restored.data["ModSlot55"] == {"plainParams": "default"}
    verify(patch.data, restored.data)
    with pytest.raises(RuntimeError, match="readback"):
        verify(patch.data, base.data)
    with pytest.raises(ValueError, match="VST3"):
        processor(b"wrong")


@pytest.mark.parametrize(
    "params", [{"unison": 1.5}, {"detune": 1.1}, {"octave": -7}, {"macro8": 110}]
)
def test_param_bounds(params):
    with pytest.raises(ValueError):
        modify(read_patch("init"), params)


def fake_worker(channel, plugin):
    channel.send((True, None))
    while True:
        try:
            command = channel.recv()
        except EOFError:
            return
        if command == "crash":
            os._exit(4)
        if command == "sleep":
            time.sleep(30)
        channel.send((True, np.array([os.getpid()])))


def test_crash_timeout_and_restart():
    host = Host("", target=fake_worker, timeout=15)
    try:
        first = host.render("ok")
        assert first == host.render("ok")
        with pytest.raises(RuntimeError, match="exited"):
            host.render("crash")
        assert host.render("ok") != first
        host.timeout = 0.1
        with pytest.raises(TimeoutError):
            host.render("sleep")
        assert host.process is None
    finally:
        host.close()


def test_two_warm_hosts_and_cache():
    pool = Pool([Host("", target=fake_worker) for _ in range(2)])
    try:
        jobs = {"a": "ok", "b": "ok", "c": "ok"}
        results, stats = pool.render(jobs)
        assert results["a"] == results["c"] and results["b"] != results["a"]
        assert stats == {"renders": 3, "cache_hits": 0, "workers_used": 2}
        assert pool.render(jobs)[1]["cache_hits"] == 3
        assert pool.render(jobs, fresh=True)[1]["cache_hits"] == 0
    finally:
        pool.close()
