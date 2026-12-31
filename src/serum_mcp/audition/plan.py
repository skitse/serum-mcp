"""Bounded, declarative experiments. All times in beats except tails and offsets."""

from itertools import product
from math import prod
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

RATE = 44100
MAX_TRIALS = 48
Key = Literal[
    "unison",
    "detune",
    "octave",
    "attack",
    "decay",
    "sustain",
    "release",
    "cutoff",
    "macro1",
    "macro2",
    "macro3",
    "macro4",
    "macro5",
    "macro6",
    "macro7",
    "macro8",
    "delay_mix",
    "reverb_mix",
    "drive_db",
]
Number = Annotated[float, Field(strict=True, allow_inf_nan=False)]
Slot = Annotated[str, Field(pattern="^[A-I]$")]
Job = Annotated[str, Field(pattern="^[a-f0-9]{16}$")]


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid", allow_inf_nan=False)


class Variant(Request):
    base: str = Field(
        "init",
        min_length=1,
        max_length=2048,
        description="init, local .SerumPreset path or run_id:slot",
    )
    params: dict[Key, Number] = Field(default_factory=dict)


class Batch(Request):
    action: Literal["render"] = "render"
    query: str | None = Field(
        None,
        min_length=1,
        max_length=120,
        description="Search local banks and audition first matches instead of variants",
    )
    fresh: bool = Field(
        False, description="Bypass cached synthesis after changing sample dependencies"
    )
    variants: list[Variant] = Field(
        default_factory=lambda: [Variant()], min_length=1, max_length=MAX_TRIALS
    )
    grid: dict[Key, Annotated[list[Number], Field(min_length=1, max_length=MAX_TRIALS)]] = Field(
        default_factory=dict
    )
    phrase: Literal["lead", "bass", "chord", "pad", "note"] = "lead"
    notes: list[tuple[int, Number, Number, int]] | None = Field(
        None,
        min_length=1,
        max_length=128,
        description="[MIDI pitch, start beat, length beats, velocity], overrides phrase",
    )
    bpm: float = Field(150, ge=40, le=260)
    tail: float = Field(0.6, ge=0.05, le=3)
    bed: str | None = Field(None, description="Aligned backing audio to mix under every take")
    bed_db: float = Field(-6, ge=-24, le=6, description="Backing LU relative to matched synth")
    reference: str | None = Field(
        None, description="Standalone audio anchor at the head of the reel"
    )
    offset_s: float = Field(0, ge=0, le=3600)
    limit: int = Field(
        8, ge=1, le=8, description="Maximum distinct takes to hear after diversity selection"
    )
    blind: bool = True
    repeat: bool = False
    inline: bool = True

    @model_validator(mode="after")
    def check_size(self):
        if self.query is not None and "variants" in self.model_fields_set:
            raise ValueError("use query or variants, not both")
        size = self.trial_count
        if size > MAX_TRIALS:
            raise ValueError(f"{size} trials would exceed {MAX_TRIALS}")
        if self.repeat and not self.blind:
            raise ValueError("repeat requires blind=true")
        if any(self.grid.keys() & v.params.keys() for v in self.variants):
            raise ValueError("move conflicting variant parameters into grid")
        return self

    @property
    def trial_count(self):
        return len(self.variants) * prod(len(v) for v in self.grid.values())

    def expand(self):
        for v in self.variants:
            for row in product(*self.grid.values()):
                yield Variant(base=v.base, params=v.params | dict(zip(self.grid, row, strict=True)))

    def performance(self):
        notes = self.notes or phrase(self.phrase)
        messages = []
        for pitch, beat, length, velocity in notes:
            if not (0 <= pitch <= 127 and 1 <= velocity <= 127 and beat >= 0 and length > 0):
                raise ValueError("invalid MIDI note or timing")
            start = beat * 60 / self.bpm
            end = (beat + length) * 60 / self.bpm
            if end - start < 0.005 or end > 8:
                raise ValueError("notes must last >=5ms and end within 8s")
            messages.extend([([144, pitch, velocity], start), ([128, pitch, 0], end)])
        messages.sort(key=lambda e: (e[1], e[0][0]))
        duration = max(0.5, messages[-1][1] + self.tail)
        count = min(self.limit, self.trial_count) + int(self.repeat) + int(bool(self.reference))
        if (duration + 0.25) * count > 48:
            raise ValueError("reel exceeds 48s. Reduce limit, tail or phrase length")
        return messages, duration


def phrase(name):
    if name == "note":
        return [(60, 0, 1, 96)]
    if name in {"pad", "chord"}:
        return [(n, 0, 6 if name == "pad" else 2, 88) for n in [53, 60, 63, 68]]
    pitches = [36, 36, 43, 39, 36, 46] if name == "bass" else [65, 72, 75, 72, 77, 68]
    return [(n, i * 0.5, 0.35, 100 if i % 2 == 0 else 83) for i, n in enumerate(pitches)]


class Review(Request):
    action: Literal["review"]
    run_id: Job
    ratings: dict[Slot, Annotated[Number, Field(ge=0, le=10)]] | None = None
    winner: Slot | None = None
    save_as: str | None = Field(
        None, min_length=1, max_length=80, description="Explicit new preset name. Requires winner"
    )
