"""VST3 component state bridge. Only called in a disposable child process."""

import math
import struct

import numpy as np

from serum_mcp.preset.packer import SerumPreset, pack_bytes, unpack_bytes

from .patch import SYNTH
from .plan import RATE


def processor(state: bytes):
    if state[:4] != b"VST3":
        raise ValueError("Expected VST3 state")
    offset = struct.unpack_from("<Q", state, 40)[0]
    marker, count = struct.unpack_from("<4sI", state, offset)
    if marker != b"List" or count > 32:
        raise ValueError("Invalid VST3 chunk list")
    for i in range(count):
        name, start, length = struct.unpack_from("<4sQQ", state, offset + 8 + 20 * i)
        if name == b"Comp":
            return unpack_bytes(state[start : start + length])
    raise ValueError("Missing Serum processor")


def vst_state(header, defaults, patch):
    # Serum's preset files can omit unused modulation slots. Fill these from
    # the pristine instance, never from the preceding variant.
    data = defaults | patch.data
    parts = []
    for role in ("processor", "controller"):
        part = SerumPreset(patch.metadata | {"component": role}, data | {"component": role})
        part.metadata.pop("fileType", None)
        part.data.pop("fileType", None)
        parts.append(pack_bytes(part))
    comp, ctrl = parts
    index = struct.pack(
        "<4sI4sQQ4sQQ", b"List", 2, b"Comp", 48, len(comp), b"Cont", 48 + len(comp), len(ctrl)
    )
    return header + struct.pack("<Q", 48 + len(comp) + len(ctrl)) + comp + ctrl + index


def _value(data, module, key, table):
    params = data[module]["plainParams"]
    return params[key] if isinstance(params, dict) and key in params else table[key].default


def verify(expected, actual):
    for name, spec in SYNTH.items():
        wanted, observed = _value(expected, *spec), _value(actual, *spec)
        if not math.isclose(wanted, observed, rel_tol=1e-4, abs_tol=1e-5):
            raise RuntimeError(f"Serum readback mismatch: {name} {wanted} vs {observed}")
    for i in range(3):
        rack = f"FXRack{i}"
        if [f["type"] for f in expected[rack]["FX"]] != [f["type"] for f in actual[rack]["FX"]]:
            raise RuntimeError(f"Serum readback mismatch: {rack}")


class Instrument:
    def __init__(self, path):
        from pedalboard import load_plugin

        self.plugin = load_plugin(path, plugin_name="Serum 2")
        self.initial = self.plugin.raw_state
        state = self.plugin.preset_data
        self.header = state[:40]
        self.defaults = processor(state).data

    def render(self, raw, messages, duration):
        patch = unpack_bytes(raw)
        # Reset BEFORE setting state. Pedalboard's default reset at process()
        # can restore stale controller parameters, especially on empty FX racks.
        # Restore clean controller values too. Avoid enumerating thousands of
        # automation parameters via Pedalboard's generic __setattr__.
        type(self.plugin).raw_state.__set__(self.plugin, self.initial)
        self.plugin.reset()
        type(self.plugin).preset_data.__set__(
            self.plugin, vst_state(self.header, self.defaults, patch)
        )
        take = self.plugin(
            messages, duration=duration, sample_rate=RATE, num_channels=2, reset=False
        )
        verify(patch.data, processor(self.plugin.preset_data).data)
        # Host and Python can round half-frames differently. Keep bed and
        # synth exactly aligned for non-integral beat lengths.
        delta = round(duration * RATE) - take.shape[1]
        if abs(delta) > 1:
            raise RuntimeError("Unexpected frame count from Serum")
        if delta > 0:
            return np.pad(take, ((0, 0), (0, delta)))
        return take[:, : round(duration * RATE)]
