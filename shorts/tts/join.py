"""Join per-scene voice parts into one narration WAV with a small pause between scenes."""
import wave
from pathlib import Path
from typing import Sequence

PAUSE_S = 0.35

# A short window whose RMS is below this (fraction of full scale) is silence
# when trimming a part's head and tail. -38 dBFS (~0.0126): the TTS dead air
# on padded parts measures about -45 dB RMS, real speech about -18 dB, so this
# sits well between them. Judged on windowed energy, not single samples, so a
# quiet region with occasional small peaks (TTS breath/artefacts) still trims.
SILENCE_RMS_FLOOR = 0.0126
# RMS window length for the silence test.
WINDOW_S = 0.05
# Keep this much audio either side of the detected speech so trimming never
# clips a soft word onset or a breath tail.
KEEP_PAD_S = 0.05


class JoinError(Exception):
    """The voice parts cannot be joined into one WAV."""


def _samples_16bit(frames: bytes, channels: int) -> list[int]:
    """Per-frame peak-abs 16-bit sample (max across channels)."""
    frame_bytes = 2 * channels
    out = []
    for i in range(len(frames) // frame_bytes):
        base = i * frame_bytes
        peak = 0
        for c in range(channels):
            off = base + c * 2
            s = frames[off] | (frames[off + 1] << 8)
            if s >= 32768:
                s -= 65536
            if abs(s) > peak:
                peak = abs(s)
        out.append(peak)
    return out


def _speech_bounds(samples: list[int], window: int, floor_abs: float):
    """First and last frame belonging to a window whose RMS >= floor_abs.

    Returns (first, last_inclusive) or None when every window is below floor.
    """
    n = len(samples)
    if n == 0:
        return None
    window = max(1, window)
    # Prefix sum of squares for O(1) window energy.
    sq = [0.0] * (n + 1)
    for i, s in enumerate(samples):
        sq[i + 1] = sq[i] + float(s) * float(s)
    thresh_energy = (floor_abs * floor_abs) * window
    first = None
    last = None
    for start in range(0, n - window + 1):
        energy = sq[start + window] - sq[start]
        if energy >= thresh_energy:
            if first is None:
                first = start
            last = start + window - 1
    # Tail window shorter than `window` at the very end: check it too.
    if n < window:
        energy = sq[n] - sq[0]
        if energy >= (floor_abs * floor_abs) * n:
            return 0, n - 1
        return None
    return (first, last) if first is not None else None


def trim_silence(frames: bytes, sampwidth: int, channels: int,
                 rate: int = 0, floor: float = SILENCE_RMS_FLOOR,
                 window_s: float = WINDOW_S, keep_pad_s: float = KEEP_PAD_S) -> bytes:
    """Drop leading and trailing silence from one part's PCM frames.

    Silence is judged on a sliding RMS window (``window_s``): a part's head and
    tail are cut back to the first/last window whose RMS reaches ``floor``
    (fraction of full scale). keep_pad_s of audio is kept either side when
    ``rate`` is given, so soft onsets and breath tails survive. Only 16-bit PCM
    is trimmed (all our TTS output); other widths pass through untouched.
    Returns b"" when the whole part is below floor.
    """
    frame_bytes = sampwidth * channels
    if frame_bytes == 0 or not frames or sampwidth != 2:
        return frames
    samples = _samples_16bit(frames, channels)
    window = int(round(rate * window_s)) if rate else max(1, len(samples) // 20)
    bounds = _speech_bounds(samples, window, floor * 32768.0)
    if bounds is None:
        return b""
    first, last = bounds
    pad = int(round(rate * keep_pad_s)) if rate else 0
    total = len(samples)
    start = max(0, first - pad)
    stop = min(total, last + 1 + pad)
    return frames[start * frame_bytes:stop * frame_bytes]


def join_parts(parts: Sequence[Path], out_wav: Path, pause_s: float = PAUSE_S) -> float:
    """Concatenate WAV parts, inserting pause_s of silence between them.

    All parts must share sample rate, sample width and channels; otherwise
    JoinError is raised. Returns the joined duration in seconds.
    """
    parts = [Path(p) for p in parts]
    if not parts:
        raise JoinError("no voice parts to join")
    out_wav = Path(out_wav)

    data: list[bytes] = []
    rate = sampwidth = channels = 0
    first = None
    for part in parts:
        with wave.open(str(part), "rb") as w:
            p_rate, p_width, p_channels = w.getframerate(), w.getsampwidth(), w.getnchannels()
            frames = w.readframes(w.getnframes())
        if first is None:
            first, rate, sampwidth, channels = part, p_rate, p_width, p_channels
        elif (p_rate, p_width, p_channels) != (rate, sampwidth, channels):
            raise JoinError(
                f"WAV formats do not match: {part.name} is {p_rate} Hz / {p_width} bytes/sample / "
                f"{p_channels} channel(s) but {first.name} is "
                f"{rate} Hz / {sampwidth} bytes/sample / {channels} channel(s)")
        data.append(trim_silence(frames, sampwidth, channels, rate=p_rate))

    pause_frames = int(round(rate * pause_s))
    silence = b"\x00" * (pause_frames * channels * sampwidth)
    tmp = out_wav.with_suffix(out_wav.suffix + ".part")
    with wave.open(str(tmp), "wb") as out:
        out.setnchannels(channels)
        out.setsampwidth(sampwidth)
        out.setframerate(rate)
        for i, frames in enumerate(data):
            if i:
                out.writeframes(silence)
            out.writeframes(frames)
    tmp.replace(out_wav)
    total_frames = sum(len(frames) // (channels * sampwidth) for frames in data) \
        + pause_frames * (len(data) - 1)
    return total_frames / rate
