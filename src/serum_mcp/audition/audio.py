"""Stereo comparisons at matched integrated loudness, with one shared peak trim."""

import io
import wave
from pathlib import Path

import numpy as np
import pyloudnorm
from pedalboard import Delay, Distortion, Pedalboard, Reverb
from pedalboard.io import AudioFile
from scipy.signal import resample_poly

from .plan import RATE

TARGET = -20.0


def match(audio):
    if not np.isfinite(audio).all():
        raise ValueError("non-finite samples in audio")
    level = pyloudnorm.Meter(RATE).integrated_loudness(audio.T)
    if not np.isfinite(level) or level < -65:
        raise ValueError("silent or very quiet audio. Check patch, notes and offset")
    return (audio * float(10 ** ((TARGET - level) / 20))).astype(np.float32), round(float(level), 2)


def read_audio(path, offset, frames):
    p = Path(path).expanduser()
    if not p.is_file() or p.suffix.lower() not in (".wav", ".flac", ".aif", ".aiff", ".mp3"):
        raise ValueError("Expected a local WAV, FLAC, AIFF or MP3")
    with AudioFile(str(p)) as f:
        if f.num_channels > 2 or not 8000 <= f.samplerate <= 192000:
            raise ValueError("Expected mono or stereo audio at 8..192 kHz")
        with f.resampled_to(RATE) as source:
            source.seek(round(offset * RATE))
            a = source.read(frames)
    if a.shape[1] < frames:
        raise ValueError("Reference or bed is shorter than the take. Adjust offset/length")
    if a.shape[0] == 1:
        a = np.repeat(a, 2, axis=0)
    fade = round(0.005 * RATE)
    a[:, :fade] *= np.linspace(0, 1, fade)
    a[:, -fade:] *= np.linspace(1, 0, fade)
    return match(a)[0]


def process(audio, fx, bpm):
    chain = []
    if db := fx.get("drive_db"):
        chain.append(Distortion(drive_db=db))
    if delay := fx.get("delay_mix"):
        chain.append(Delay(delay_seconds=45 / bpm, feedback=0.3, mix=delay))
    if wet := fx.get("reverb_mix"):
        chain.append(Reverb(room_size=0.52, wet_level=wet, dry_level=1 - wet))
    out = Pedalboard(chain)(audio, RATE) if chain else audio.copy()
    out[:, -882:] *= np.linspace(1, 0, 882)
    out[:, :44] *= np.linspace(0, 1, 44)
    out, level = match(out)
    # Short-time energy: no phase cancellation when comparing wide stereo sounds.
    windows = out[:, : out.shape[1] // 2048 * 2048].reshape(-1, 2048)
    power = (np.abs(np.fft.rfft(windows * np.hanning(2048))) ** 2).sum(axis=0)
    hz = np.fft.rfftfreq(2048, 1 / RATE)
    bands = np.bincount(
        np.digitize(hz, [80, 250, 600, 1600, 4000, 9000]), weights=power, minlength=7
    )
    width = float(np.mean((out[0] - out[1]) ** 2) / (4 * np.mean(out**2)))
    envelope = np.array([np.mean(part**2) for part in np.array_split(out, 8, axis=1)])
    features = np.r_[np.sqrt(bands / bands.sum()), np.sqrt(envelope / envelope.sum()), width]
    metrics = {
        "raw_lufs": level,
        "centroid_hz": round(float(hz @ power / power.sum())),
        "side_fraction": round(width, 3),
    }
    return out, features, metrics


def shortlist(features, limit):
    # The first variant is the baseline. Farthest-first covers different timbres
    # without pretending to know which one sounds best.
    chosen = [0]
    if len(features) <= limit:
        return list(range(len(features)))
    features = np.stack(features)
    distance = np.full(len(features), np.inf)
    while len(chosen) < limit:
        distance = np.minimum(distance, np.linalg.norm(features - features[chosen[-1]], axis=1))
        distance[chosen] = -1
        chosen.append(int(distance.argmax()))
    return chosen


def wav(audio, rate=RATE):
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setparams((2, 2, rate, 0, "NONE", "NONE"))
        w.writeframes((audio.T.clip(-1, 1) * 32767).round().astype("<i2").tobytes())
    return buf.getvalue()


def reel(items, bed):
    timeline = []
    parts = []
    start = 0
    gap = np.zeros((2, RATE // 4), dtype="float32")
    for label, take in items:
        if bed is not None and label != "reference":
            take = take + bed
        if parts:
            parts.append(gap)
            start += gap.shape[1]
        end = start + take.shape[1]
        timeline.append(
            {"slot": label, "start_s": round(start / RATE, 3), "end_s": round(end / RATE, 3)}
        )
        start = end
        parts.append(take)
    audio = np.concatenate(parts, axis=1)
    preview = resample_poly(audio, 80, 147, axis=1)
    gain = 0.89 / max(0.89, float(np.abs(audio).max()), float(np.abs(preview).max()))
    return timeline, wav(audio * gain), wav(preview * gain, 24000)
