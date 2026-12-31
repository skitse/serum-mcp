# Batch listening with Serum 2

Use one `audition` call per listening decision. The host renders locally and never calls a model.
The MCP client receives a timeline, a path to a stereo WAV and, by default, inline stereo audio.
If the client drops audio, listen to the WAV before giving feedback.

## Setup

Install and activate **Serum 2 VST3** on the host. Tested with Serum 2.0.16 on Apple Silicon.
This optional extension uses Pedalboard, SciPy and pyloudnorm. The existing file editor runs without them.

```sh
uv sync --locked --extra audition
uv run --extra audition serum-mcp
```

For a dedicated listening session, use `uv run --extra audition serum-listen` instead.
It publishes just `audition`, avoiding the large preset editing schemas. For a persistent
MCP client point its stdio command at the absolute path to the installed executable
in `.venv/bin` (Windows: `.venv/Scripts`). Keep the extra enabled on subsequent syncs.
Configure these in the client's environment:

| Variable | Meaning |
|---|---|
| `SERUM_VST3_PATH` | Path to the trusted Serum 2 VST3. Defaults to `/Library/Audio/Plug-Ins/VST3/Serum2.vst3`. |
| `SERUM_PRESETS_PATH` | Real Presets/User directory for search and optional exports. |
| `SERUM_AUDITION_WORKERS` | 1 by default. Use 2–4 for lots of independent patches if memory permits. Each worker loads a separate instrument on demand. |
| `SERUM_AUDITION_DIR` | Run storage. Defaults to `~/.cache/serum-mcp/auditions`. |

A cold load can take seconds. Keep the MCP process alive. Start with one worker for
single-patch FX comparisons. Increase workers for many different patches. Worker processes
are isolated and replaced on the next call after a timeout, plugin rejection or crash.
The bridge reads Serum's undocumented processor/controller state. The host resets both
before each take and checks the supported sweep parameters and rack effect types after
rendering. Unsupported files, mismatches or silent output stop the batch. Try a known-good
preset in isolation. Load only trusted files. Serum 1 FXP, AU, live DAW control and
sample-accurate DAW tempo automation are outside this host's scope.

## Choose the smallest experiment that answers the question

**Browse** a local bank by ear. `query` uses the same keyword matching as
`find_reference_presets`. It tries up to `limit` matching instrument presets
(fewer if required to keep the grid within 48). Use either `query` or `variants`.

```json
{"request":{"query":"reese","phrase":"bass","limit":4}}
```

**Compare** two patches with matched notes or sweep parameters. This example renders
four synth states, reuses each for two FX settings, then inserts one hidden duplicate.
The duplicate is a copy of the finished take so oscillator randomness cannot affect it.

```json
{
  "request": {
    "action": "render",
    "phrase": "lead",
    "grid": {"unison":[2,7], "cutoff":[0.42,0.8], "reverb_mix":[0,0.25]},
    "repeat": true
  }
}
```

- `variants` defaults to one init patch. Each entry takes a `base` (`init`, a local
  `.SerumPreset` path or `run_id:slot`) and optional `params`. The grid crosses every
  variant. Avoid putting a key in both params and grid.
- Oscillator A supports `unison` 1–16, `detune` 0–1, `octave` −4 to 4. Env 1 accepts
  `attack`, `decay`, `release` in seconds and `sustain` 0–1. `cutoff` 0–1 enables
  filter 1. `macro1` through `macro8` take 0–100. Routing, envelopes and modulation in
  the base patch determine which settings are audible.
- Optional post-processing runs in order: distortion (`drive_db` 0–24), dotted eighth
  delay (`delay_mix` 0–1), reverb (`reverb_mix` 0–1). Use `tail` in seconds for decay.
  All three processors are external. Preset-internal FX are already in the synth render.
- `phrase` supports lead, bass, chord, pad and note. `notes` overrides it with up to 128
  [pitch, start beat, length in beats, velocity] rows. BPM controls note scheduling and
  external delay. Serum's internal tempo-synced LFO/arp uses the host's own timebase.
- The host groups identical patches and performances, caches up to 64 MiB of audio in
  memory, and post-processes with up to four threads. Set `fresh:true` after changing
  external sample files. Each take is matched to −20 LUFS integrated before adding a
  backing track. One common gain protects sample peaks across the whole comparison.
- Exact matching renders collapse. For larger sets the first distinct take stays as
  a control, then farthest-first selection covers different spectral bands, envelopes
  and stereo widths. These features measure variety, not musical quality.
- Maximum 48 combinations, 8 distinct audition slots, 1 repeat, 1 reference, 48 s
  total. A phrase must finish by 8 s before its tail. Reduce `limit` for longer sounds.
  WAV master is 44.1 kHz stereo. Use `inline:false` to omit the 24 kHz stereo preview.

**Refine without revealing.** Listen first. Use the preferred letter directly as a
base in the next call. Preserve the control unchanged and vary only one aspect for
a closer comparison. The patch and external effects carry over. Supply the same
performance settings to keep the comparison fair. Set an inherited FX amount to 0
to switch it off. Replace the example run ID and paths with actual values.

```json
{
  "request": {
    "variants": [
      {"base":"0123456789abcdef:B"},
      {"base":"0123456789abcdef:B","params":{"attack":0.03}},
      {"base":"/path/to/alternative.SerumPreset"}
    ],
    "notes":[[60,0,0.75,105],[67,1,0.5,95]],
    "bpm":140, "bed":"/path/to/backing.wav", "bed_db":-6,
    "reference":"/path/to/reference.wav", "offset_s":0
  }
}
```

The optional reference plays first. The same aligned bed plays under each letter
at a relative level in LU. Offset applies to both input files. Supply enough audio
for the phrase plus tail. Use a backing track without the part being compared.

**Review once** after deciding. The response reveals labels, metrics and the
rating gap for a hidden repeat. Provide ratings for all letters or omit ratings.
For blind listening leave `blind:true` (default) and avoid opening the run directory
before scoring. `blind:false` returns settings immediately in selection order.

```json
{"request":{"action":"review","run_id":"0123456789abcdef","ratings":{"A":6,"B":8,"C":7},"winner":"B"}}
```

Add `"save_as":"Lead 01"` to the review request only to export a new native preset.
Existing files are never overwritten. External effects are listed separately and stay
in the run recipe. The backing track and reference are never baked into the preset.
Each run keeps a local manifest, snapshots of the shortlisted presets, the master
reel and optional rating records. Remove a run directory to discard it. Linked
samples and wavetables must remain available for later rendering.

## Verification

```sh
uv run --locked --extra audition pytest -q
SERUM_LIVE_TEST=1 uv run --locked --extra audition pytest -q tests/test_audition_audio.py
```

The first command uses synthesized fixtures and a process test double. The second
also renders C4, C3 and C4 through the installed plugin, bypassing the cache, and
checks the actual dominant frequencies. A client round trip should return a text
block followed by an audio block. Inspect `stats.renders`, `cache_hits` and
`workers_used` to distinguish cold loads from cache hits.
