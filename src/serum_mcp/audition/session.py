"""Render once per patch/phrase, blind and review by opaque run ID."""

import hashlib
import json
import os
import re
import secrets
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from random import SystemRandom
from tempfile import TemporaryDirectory

from serum_mcp.config import get_presets_dir
from serum_mcp.preset.packer import pack_bytes
from serum_mcp.tools.find_reference_presets import find_reference_presets

from . import audio
from .patch import FX, modify, read_patch
from .plan import MAX_TRIALS, RATE, Batch, Review, Variant

_rng = SystemRandom()


def store():
    root = Path(os.getenv("SERUM_AUDITION_DIR", "~/.cache/serum-mcp/auditions")).expanduser()
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    return root.resolve()


def load_run(run_id):
    return json.loads((store() / run_id / "manifest.json").read_text("utf-8"))


def source(base):
    if match := re.fullmatch(r"([a-f0-9]{16}):([A-I])", base):
        run, slot = match.groups()
        trial = load_run(run)["slots"][slot]
        return read_patch(str(store() / run / f"{slot}.SerumPreset")), trial["external_fx"]
    return read_patch(base), {}


def prepare(plan, messages, duration):
    sources = {}
    jobs = {}
    trials = {}
    # Include the actual preset bytes, not just a mutable filename.
    snapshots = {}
    performance = json.dumps([messages, duration, RATE]).encode()
    for v in plan.expand():
        if v.base not in sources:
            sources[v.base] = source(v.base)
        patch, inherited = sources[v.base]
        params = inherited | v.params
        fx = {k: v for k, v in params.items() if k in FX and v}
        synth = {k: v for k, v in params.items() if k not in FX}
        identity = (v.base, tuple(sorted(synth.items())))
        for name, value in fx.items():
            if not 0 <= value <= FX[name]:
                raise ValueError(f"{name} must be 0..{FX[name]}")
        if identity not in snapshots:
            raw = pack_bytes(modify(patch, synth))
            key = hashlib.sha256(performance + raw).hexdigest()
            jobs.setdefault(key, (raw, messages, duration))
            snapshots[identity] = key
        key = snapshots[identity]
        trials.setdefault(
            (key, tuple(sorted(fx.items()))),
            {"base": v.base, "params": synth, "external_fx": fx, "patch_key": key},
        )
    return jobs, list(trials.values())


def render(plan: Batch, pool):
    start = time.monotonic()
    if plan.query:
        count = min(plan.limit, MAX_TRIALS // plan.trial_count)
        found = json.loads(find_reference_presets(plan.query, limit=count))["results"]
        if not found:
            raise ValueError("No local presets matched the query")
        plan = plan.model_copy(
            update={"query": None, "variants": [Variant(base=row["path"]) for row in found]}
        )
    messages, duration = plan.performance()
    jobs, trials = prepare(plan, messages, duration)
    frames = round(duration * RATE)
    bed = audio.read_audio(plan.bed, plan.offset_s, frames) if plan.bed else None
    if bed is not None:
        bed *= 10 ** (plan.bed_db / 20)
    ref = audio.read_audio(plan.reference, plan.offset_s, frames) if plan.reference else None
    dry, stats = pool.render(jobs, fresh=plan.fresh)

    def finish(trial):
        take = dry[trial["patch_key"]]
        return audio.process(take, trial["external_fx"], plan.bpm)

    with ThreadPoolExecutor(max_workers=4) as workers:
        processed = list(workers.map(finish, trials))
    distinct = {}
    for i, (take, _, metrics) in enumerate(processed):
        trials[i]["metrics"] = metrics
        distinct.setdefault(hashlib.sha256(take.tobytes()).digest(), i)
    indices = list(distinct.values())
    selection = audio.shortlist([processed[i][1] for i in indices], plan.limit)
    chosen = [indices[i] for i in selection]
    if plan.repeat:
        chosen.append(_rng.choice(chosen))
    if plan.blind:
        _rng.shuffle(chosen)
    mapping = {chr(65 + i): j for i, j in enumerate(chosen)}
    items = [("reference", ref)] if ref is not None else []
    items.extend((label, processed[j][0]) for label, j in mapping.items())
    timeline, master, preview = audio.reel(items, bed)
    slots = {label: trials[j] for label, j in mapping.items()}
    run_id = secrets.token_hex(8)
    folder = store() / run_id
    manifest = {
        "plan": plan.model_dump(exclude_none=True),
        "timeline": timeline,
        "slots": slots,
        "indices": mapping,
        "trials": trials,
        "stats": stats,
    }
    with TemporaryDirectory(dir=folder.parent) as tmp:
        path = Path(tmp)
        for label, trial in slots.items():
            (path / f"{label}.SerumPreset").write_bytes(jobs[trial["patch_key"]][0])
        (path / "reel.wav").write_bytes(master)
        (path / "manifest.json").write_text(json.dumps(manifest, indent=2), "utf-8")
        path.rename(folder)
    response = {
        "run_id": run_id,
        "reel": str(folder / "reel.wav"),
        "timeline": timeline,
        "stats": stats
        | {
            "requested": plan.trial_count,
            "distinct": len(indices),
            "elapsed_s": round(time.monotonic() - start, 2),
        },
    }
    if not plan.blind:
        response["slots"] = _visible(slots)
    return response, preview if plan.inline else None


def _visible(slots):
    return {
        label: {k: v for k, v in trial.items() if k != "patch_key"}
        for label, trial in slots.items()
    }


def review(request: Review):
    record = load_run(request.run_id)
    slots = _visible(record["slots"])
    result = {"slots": slots, "manifest": str(store() / request.run_id / "manifest.json")}
    if request.ratings is not None:
        if request.ratings.keys() != slots.keys():
            raise ValueError("Provide a 0..10 rating for each letter, excluding reference")
        for a, i in record["indices"].items():
            for b, j in record["indices"].items():
                if a < b and i == j:
                    result["consistency"] = {
                        "pair": [a, b],
                        "rating_gap": abs(request.ratings[a] - request.ratings[b]),
                    }
    if request.winner:
        if request.winner not in slots:
            raise ValueError("Unknown winner")
        result["next_base"] = f"{request.run_id}:{request.winner}"
    if request.save_as:
        if not request.winner:
            raise ValueError("Specify a winner before saving")
        patch, fx = source(result["next_base"])
        name = request.save_as.strip()
        if not name:
            raise ValueError("Provide a nonempty name")
        patch.metadata["presetName"] = patch.data["presetName"] = name
        if any(not (ch.isalnum() or ch in " _-") for ch in name):
            raise ValueError("Use letters, digits, spaces, underscores or hyphens in save_as")
        dest = get_presets_dir() / f"{name}.SerumPreset"
        raw = pack_bytes(patch)
        with dest.open("xb") as f:
            f.write(raw)
        result["saved"] = str(dest)
        if fx:
            result["external_fx_excluded"] = fx
    if request.ratings or request.winner:
        path = store() / request.run_id / f"review-{secrets.token_hex(6)}.json"
        path.write_text(request.model_dump_json(), "utf-8")
    return result
