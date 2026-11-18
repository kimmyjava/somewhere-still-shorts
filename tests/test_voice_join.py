"""Fast tests for joining per-scene voice parts (stdlib wave only, no TTS, no Voicebox)."""
import wave

import pytest

from shorts.tts.join import JoinError, join_parts, trim_silence

RATE = 8000


LOUD = b"\x00\x40"  # 0x4000 = 0.5 full scale (~ -6 dBFS), clearly speech
QUIET = b"\x00\x00"  # true digital silence


def test_trim_silence_removes_quiet_head_and_tail():
    # 1600 silent + 3200 loud + 4000 silent frames at 8 kHz (0.2s / 0.4s / 0.5s).
    frames = QUIET * 1600 + LOUD * 3200 + QUIET * 4000
    trimmed = trim_silence(frames, sampwidth=2, channels=1, rate=RATE)
    # The loud body survives in full; detection+pad may keep up to one RMS
    # window plus one pad of silence either side, but the multi-second tails go.
    window = int(round(RATE * 0.05))
    pad = int(round(RATE * 0.05))
    n = len(trimmed) // 2
    assert 3200 <= n <= 3200 + 2 * (window + pad)
    assert LOUD * 3200 in trimmed
    # The full 0.5s tail (4000 frames) must not survive.
    assert n < 3200 + 4000


def test_trim_silence_keeps_all_loud_frames():
    frames = LOUD * 4000
    assert trim_silence(frames, sampwidth=2, channels=1, rate=RATE) == frames


def test_trim_silence_all_quiet_returns_empty():
    frames = QUIET * 4000
    assert trim_silence(frames, sampwidth=2, channels=1, rate=RATE) == b""


def test_trim_silence_tolerates_sparse_peaks_in_quiet_tail():
    # A low-energy tail with the odd small blip (TTS breath/artefact) must still
    # be trimmed: silence is judged on windowed RMS, not single samples.
    blip = b"\x00\x10"  # 0x1000 = 0.125 full scale, an isolated peak
    tail = (QUIET * 400 + blip + QUIET * 400) * 5  # mostly silent, sparse blips
    frames = LOUD * 3200 + tail
    trimmed = trim_silence(frames, sampwidth=2, channels=1, rate=RATE)
    n = len(trimmed) // 2
    window = int(round(RATE * 0.05))
    pad = int(round(RATE * 0.05))
    assert n <= 3200 + 2 * (window + pad)  # most of the tail did not survive
    assert n < 3200 + len(tail) // 2  # clearly shorter than body+full tail


def test_non_16bit_part_passes_through_untrimmed():
    frames = b"\x00\x00\x00\x00" * 100  # 32-bit samples
    assert trim_silence(frames, sampwidth=4, channels=1, rate=RATE) == frames


def test_padded_part_tail_trimmed_before_join(tmp_path):
    # A loud body with a long silent tail: the tail must not survive the join.
    body = LOUD * 3200
    tail = QUIET * 4000
    p1 = tmp_path / "s01.wav"
    write_wav(p1, body + tail)
    out = tmp_path / "vo.wav"

    seconds = join_parts([p1], out)

    _rate, _width, _channels, frames = read_wav(out)
    n = len(frames) // 2
    window = int(round(RATE * 0.05))
    pad = int(round(RATE * 0.05))
    assert 3200 <= n <= 3200 + 2 * (window + pad)
    assert n < 3200 + 4000  # the silent tail is gone
    assert seconds == pytest.approx(n / RATE)


def write_wav(path, frames, rate=RATE, width=2, channels=1):
    with wave.open(str(path), "wb") as w:
        w.setnchannels(channels)
        w.setsampwidth(width)
        w.setframerate(rate)
        w.writeframes(frames)


def read_wav(path):
    with wave.open(str(path), "rb") as w:
        return w.getframerate(), w.getsampwidth(), w.getnchannels(), w.readframes(w.getnframes())


def test_parts_joined_in_order_with_pause_between(tmp_path):
    p1 = tmp_path / "s01-places.wav"
    p2 = tmp_path / "s02-memories.wav"
    p3 = tmp_path / "s03-back.wav"
    write_wav(p1, b"\x01\x02" * 100)
    write_wav(p2, b"\x03\x04" * 50)
    write_wav(p3, b"\x05\x06" * 25)
    out = tmp_path / "vo.wav"

    seconds = join_parts([p1, p2, p3], out)

    rate, width, channels, frames = read_wav(out)
    silence = b"\x00" * (int(round(RATE * 0.35)) * 2)
    assert (rate, width, channels) == (RATE, 2, 1)
    assert frames == b"\x01\x02" * 100 + silence + b"\x03\x04" * 50 + silence + b"\x05\x06" * 25
    assert not out.with_suffix(out.suffix + ".part").exists()
    expected_frames = 175 + int(round(RATE * 0.35)) * 2
    assert seconds == pytest.approx(expected_frames / RATE)


def test_single_part_gets_no_pause(tmp_path):
    p1 = tmp_path / "s01.wav"
    write_wav(p1, b"\x01\x02" * 100)
    out = tmp_path / "vo.wav"

    seconds = join_parts([p1], out)

    _rate, _width, _channels, frames = read_wav(out)
    assert frames == b"\x01\x02" * 100
    assert seconds == pytest.approx(100 / RATE)


def test_custom_pause_length(tmp_path):
    p1 = tmp_path / "a.wav"
    p2 = tmp_path / "b.wav"
    # Samples above the silence floor so trimming leaves them intact; this test
    # is about pause length between parts, not silence trimming.
    a = b"\x00\x40" * 100
    b = b"\x00\x20" * 100
    write_wav(p1, a)
    write_wav(p2, b)
    out = tmp_path / "vo.wav"

    join_parts([p1, p2], out, pause_s=0.5)

    _rate, _width, _channels, frames = read_wav(out)
    assert frames == a + b"\x00" * (int(round(RATE * 0.5)) * 2) + b


def test_sample_rate_mismatch_raises(tmp_path):
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    write_wav(a, b"\x00" * 100, rate=24000)
    write_wav(b, b"\x00" * 100, rate=48000)

    with pytest.raises(JoinError, match=r"48000 Hz.*24000 Hz"):
        join_parts([a, b], tmp_path / "vo.wav")


def test_width_and_channel_mismatches_raise(tmp_path):
    a = tmp_path / "a.wav"
    b = tmp_path / "b.wav"
    write_wav(a, b"\x00\x00" * 50)
    write_wav(b, b"\x00\x00\x00\x00" * 50, width=4)

    with pytest.raises(JoinError, match="4 bytes/sample"):
        join_parts([a, b], tmp_path / "vo.wav")

    write_wav(b, b"\x00\x00\x00\x00" * 50, channels=2)

    with pytest.raises(JoinError, match="2 channel"):
        join_parts([a, b], tmp_path / "vo.wav")


def test_no_parts_raises(tmp_path):
    with pytest.raises(JoinError, match="no voice parts"):
        join_parts([], tmp_path / "vo.wav")
