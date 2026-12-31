"""Apply only requested fields to a private copy, preserving unrelated patch data."""

from copy import deepcopy
from pathlib import Path

from serum_mcp.preset import schema
from serum_mcp.preset.packer import SerumPreset, unpack_file
from serum_mcp.preset.safety import scan_wire_types
from serum_mcp.preset.validator import validate_params
from serum_mcp.tools.generate_preset import INIT_PRESET_PATH

SYNTH = {
    "unison": ("Oscillator0", "kParamUnison", schema.OSCILLATOR_PARAMS),
    "detune": ("Oscillator0", "kParamDetune", schema.OSCILLATOR_PARAMS),
    "octave": ("Oscillator0", "kParamOctave", schema.OSCILLATOR_PARAMS),
    "cutoff": ("VoiceFilter0", "kParamFreq", schema.VOICE_FILTER_PARAMS),
    **{
        name: ("Env0", "kParam" + name.title(), schema.ENV_PARAMS)
        for name in ("attack", "decay", "sustain", "release")
    },
    **{f"macro{i + 1}": (f"Macro{i}", "kParamValue", schema.MACRO_PARAMS) for i in range(8)},
}
FX = {"drive_db": 24, "delay_mix": 1, "reverb_mix": 1}


def read_patch(base: str) -> SerumPreset:
    path = INIT_PRESET_PATH if base == "init" else Path(base).expanduser()
    if path.suffix.lower() != ".serumpreset" or not path.is_file():
        raise ValueError("Use an existing local Serum 2 .SerumPreset file or init")
    if path.stat().st_size > 8_000_000:
        raise ValueError("preset exceeds 8 MB")
    patch = unpack_file(path)
    if patch.metadata.get("product") != "Serum2" or "Oscillator0" not in patch.data:
        raise ValueError("Expected a Serum 2 instrument preset")
    issues = scan_wire_types(patch.data)
    if issues:
        raise ValueError(f"Unsafe preset: {issues[0]}")
    return patch


def modify(base: SerumPreset, params: dict[str, float]) -> SerumPreset:
    patch = deepcopy(base)
    for name, value in params.items():
        if name in ("unison", "octave") and value != int(value):
            raise ValueError(f"{name} must be a whole number")
        module, key, table = SYNTH[name]
        update = {key: float(value)}
        if name == "cutoff":
            update["kParamEnable"] = 1.0
        validate_params(module, update, table)
        block = patch.data[module]
        if block.get("plainParams") == "default":
            block["plainParams"] = {}
        block.setdefault("plainParams", {}).update(update)
    return patch
