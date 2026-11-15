"""Pure-Python binary RIFF/WAVE and FORM/AIFF/AIFC 800-bin waveform peak tests."""

from __future__ import annotations

import math
import struct
from pathlib import Path

import pytest

from studio_vault.waveform import MIN_VISIBLE_PEAK, extract_pcm_peaks, is_pcm_format


def _ieee80(rate: int) -> bytes:
    exp = int(math.floor(math.log2(rate)))
    mant = int(round(rate * (1 << (63 - exp))))
    return struct.pack(">hQ", 16383 + exp, mant)


def _write_wav(
    path: Path,
    *,
    fmt_tag: int,
    bits: int,
    channels: int,
    sample_rate: int,
    pcm_payload: bytes,
    extra_fmt: bytes = b"",
    junk_chunk: bytes | None = None,
    declared_data_len: int | None = None,
) -> Path:
    byte_rate = sample_rate * channels * (bits // 8)
    block_align = channels * (bits // 8)
    fmt_body = struct.pack("<HHIIHH", fmt_tag, channels, sample_rate, byte_rate, block_align, bits) + extra_fmt
    chunks = bytearray()
    chunks.extend(struct.pack("<4sI", b"fmt ", len(fmt_body)) + fmt_body)
    if len(fmt_body) & 1:
        chunks.append(0)
    if junk_chunk is not None:
        chunks.extend(struct.pack("<4sI", b"JUNK", len(junk_chunk)) + junk_chunk)
        if len(junk_chunk) & 1:
            chunks.append(0)
    d_len = len(pcm_payload) if declared_data_len is None else declared_data_len
    chunks.extend(struct.pack("<4sI", b"data", d_len) + pcm_payload)
    riff = struct.pack("<4sI4s", b"RIFF", 4 + len(chunks), b"WAVE")
    path.write_bytes(riff + bytes(chunks))
    return path


def _write_aiff(
    path: Path,
    *,
    is_aifc: bool,
    channels: int,
    num_frames: int,
    bits: int,
    sample_rate: int,
    pcm_payload: bytes,
    comp_type: bytes = b"NONE",
    ssnd_offset: int = 0,
    include_ssnd: bool = True,
) -> Path:
    comm_body = struct.pack(">hIh", channels, num_frames, bits) + _ieee80(sample_rate)
    if is_aifc:
        comm_body += comp_type + b"\x00\x00"
    chunks = bytearray(struct.pack(">4sI", b"COMM", len(comm_body)) + comm_body)
    if len(comm_body) & 1:
        chunks.append(0)
    if include_ssnd:
        pad = b"\x00" * ssnd_offset
        ssnd_body = struct.pack(">II", ssnd_offset, 0) + pad + pcm_payload
        chunks.extend(struct.pack(">4sI", b"SSND", len(ssnd_body)) + ssnd_body)
    form_type = b"AIFC" if is_aifc else b"AIFF"
    path.write_bytes(struct.pack(">4sI4s", b"FORM", 4 + len(chunks), form_type) + bytes(chunks))
    return path


def _pack_i24_le(values: list[int]) -> bytes:
    out = bytearray(len(values) * 3)
    for idx, val in enumerate(values):
        uval = val & 0xFFFFFF
        out[idx * 3 : idx * 3 + 3] = uval.to_bytes(3, "little")
    return bytes(out)


def _pack_i24_be(values: list[int]) -> bytes:
    out = bytearray(len(values) * 3)
    for idx, val in enumerate(values):
        uval = val & 0xFFFFFF
        out[idx * 3 : idx * 3 + 3] = uval.to_bytes(3, "big")
    return bytes(out)


@pytest.mark.core
def test_is_pcm_format_extensions() -> None:
    for ext in ("track.wav", "track.WAV", "track.wave", "track.aif", "track.AIFF", "track.aifc"):
        assert is_pcm_format(ext) is True
    for ext in ("track.mp3", "track.flac", "track.m4a", "track.ogg", "track.als"):
        assert is_pcm_format(ext) is False


@pytest.mark.core
def test_wav_16bit_24bit_and_float32_exact_800_bin_peaks(tmp_path: Path) -> None:
    # 1) 16-bit stereo WAV: 800 frames (1 frame per bin):
    #    bins 0..199 = silence (0), bins 200..399 = tiny non-zero (1 -> MIN_VISIBLE_PEAK),
    #    bins 400..599 = 50% scale (16384 -> 128), bins 600..799 = 100% scale (-32768 -> 255)
    frames_16 = bytearray()
    for b_idx in range(800):
        if b_idx < 200:
            l_val, r_val = 0, 0
        elif b_idx < 400:
            l_val, r_val = 1, 0
        elif b_idx < 600:
            l_val, r_val = 16384, -8192
        else:
            l_val, r_val = 1000, -32768
        frames_16.extend(struct.pack("<hh", l_val, r_val))

    wav16 = _write_wav(
        tmp_path / "pcm16.wav",
        fmt_tag=1,
        bits=16,
        channels=2,
        sample_rate=44100,
        pcm_payload=bytes(frames_16),
        junk_chunk=b"PAD_METADATA_123",
    )
    peaks16 = extract_pcm_peaks(wav16, bins=800)
    assert len(peaks16) == 800
    assert list(peaks16[:200]) == [0] * 200
    assert list(peaks16[200:400]) == [MIN_VISIBLE_PEAK] * 200
    assert list(peaks16[400:600]) == [128] * 200
    assert list(peaks16[600:800]) == [255] * 200

    # 2) 24-bit mono WAV: first 400 bins at 25% scale (0x200000 -> 64), second 400 at full scale (-0x800000 -> 255)
    vals_24 = ([0x200000] * 400) + ([-0x800000] * 400)
    wav24 = _write_wav(
        tmp_path / "pcm24.wav",
        fmt_tag=1,
        bits=24,
        channels=1,
        sample_rate=48000,
        pcm_payload=_pack_i24_le(vals_24),
    )
    peaks24 = extract_pcm_peaks(wav24, bins=800)
    assert len(peaks24) == 800
    assert list(peaks24[:400]) == [64] * 400
    assert list(peaks24[400:]) == [255] * 400

    # 3) IEEE float32 WAV with NaN resilience: bins 0..399 = 0.25 (64), bin 400 has NaN + 0.5 (128), bins 401..799 = -1.0 (255)
    f32_samples: list[float] = []
    for b_idx in range(800):
        if b_idx < 400:
            f32_samples.extend([0.25, -0.1])
        elif b_idx == 400:
            f32_samples.extend([float("nan"), 0.5])
        else:
            f32_samples.extend([-1.0, 0.5])
    wav_f32 = _write_wav(
        tmp_path / "float32.wav",
        fmt_tag=3,
        bits=32,
        channels=2,
        sample_rate=48000,
        pcm_payload=struct.pack(f"<{len(f32_samples)}f", *f32_samples),
    )
    peaks_f32 = extract_pcm_peaks(wav_f32, bins=800)
    assert len(peaks_f32) == 800
    assert list(peaks_f32[:400]) == [64] * 400
    assert peaks_f32[400] == 128
    assert list(peaks_f32[401:]) == [255] * 399


@pytest.mark.core
def test_aiff_none_24bit_and_aifc_fl32_peaks(tmp_path: Path) -> None:
    # Big-endian AIFF 24-bit PCM with non-zero SSND offset=16
    be24_vals = ([0x400000] * 400) + ([-0x800000] * 400)
    aiff24 = _write_aiff(
        tmp_path / "master24.aiff",
        is_aifc=False,
        channels=1,
        num_frames=800,
        bits=24,
        sample_rate=48000,
        pcm_payload=_pack_i24_be(be24_vals),
        ssnd_offset=16,
    )
    peaks_aiff = extract_pcm_peaks(aiff24, bins=800)
    assert len(peaks_aiff) == 800
    assert list(peaks_aiff[:400]) == [128] * 400
    assert list(peaks_aiff[400:]) == [255] * 400

    # Big-endian AIFC fl32
    fl32_vals = ([0.5] * 400) + ([-1.0] * 400)
    aifc_fl32 = _write_aiff(
        tmp_path / "master_fl32.aifc",
        is_aifc=True,
        channels=1,
        num_frames=800,
        bits=32,
        sample_rate=96000,
        pcm_payload=struct.pack(f">{len(fl32_vals)}f", *fl32_vals),
        comp_type=b"fl32",
    )
    peaks_aifc = extract_pcm_peaks(aifc_fl32, bins=800)
    assert list(peaks_aifc[:400]) == [128] * 400
    assert list(peaks_aifc[400:]) == [255] * 400


@pytest.mark.core
def test_zero_frame_and_silent_audio_returns_zero_bytes(tmp_path: Path) -> None:
    empty_wav = _write_wav(
        tmp_path / "zero_frames.wav",
        fmt_tag=1,
        bits=16,
        channels=2,
        sample_rate=44100,
        pcm_payload=b"",
    )
    assert extract_pcm_peaks(empty_wav, bins=800) == bytes(800)

    empty_aiff = _write_aiff(
        tmp_path / "zero_frames.aiff",
        is_aifc=False,
        channels=2,
        num_frames=0,
        bits=16,
        sample_rate=44100,
        pcm_payload=b"",
        include_ssnd=False,
    )
    assert extract_pcm_peaks(empty_aiff, bins=800) == bytes(800)

    silent_wav = _write_wav(
        tmp_path / "digital_silence.wav",
        fmt_tag=1,
        bits=16,
        channels=2,
        sample_rate=44100,
        pcm_payload=b"\x00" * 3200,
    )
    assert extract_pcm_peaks(silent_wav, bins=800) == bytes(800)


@pytest.mark.core
def test_corrupt_and_truncated_headers_raise_value_error(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="positive integer"):
        extract_pcm_peaks(tmp_path / "any.wav", bins=0)

    with pytest.raises(ValueError, match="Cannot stat"):
        extract_pcm_peaks(tmp_path / "missing_file.wav")

    short_hdr = tmp_path / "short.wav"
    short_hdr.write_bytes(b"RIFF\x04\x00")
    with pytest.raises(ValueError, match="Truncated audio container"):
        extract_pcm_peaks(short_hdr)

    mp3_fake = tmp_path / "compressed.mp3"
    mp3_fake.write_bytes(b"ID3\x04\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00\x00")
    with pytest.raises(ValueError, match="Unsupported audio container"):
        extract_pcm_peaks(mp3_fake)

    bad_tag_wav = _write_wav(
        tmp_path / "adpcm.wav",
        fmt_tag=0x0011,
        bits=4,
        channels=2,
        sample_rate=44100,
        pcm_payload=b"\x00" * 64,
    )
    with pytest.raises(ValueError, match="Unsupported WAV format"):
        extract_pcm_peaks(bad_tag_wav)

    no_data_wav = tmp_path / "no_data.wav"
    fmt_only = struct.pack("<4sIHHIIHH", b"fmt ", 16, 1, 2, 44100, 176400, 4, 16)
    no_data_wav.write_bytes(struct.pack("<4sI4s", b"RIFF", 4 + len(fmt_only), b"WAVE") + fmt_only)
    with pytest.raises(ValueError, match="Missing WAV fmt or data chunk"):
        extract_pcm_peaks(no_data_wav)

    trunc_data_wav = _write_wav(
        tmp_path / "trunc_data.wav",
        fmt_tag=1,
        bits=16,
        channels=2,
        sample_rate=44100,
        pcm_payload=b"\x01\x02",  # Only 2 bytes for a 4-byte stereo frame
        declared_data_len=400,
    )
    with pytest.raises(ValueError, match="Truncated audio data chunk"):
        extract_pcm_peaks(trunc_data_wav)

    no_ssnd_aiff = _write_aiff(
        tmp_path / "no_ssnd.aiff",
        is_aifc=False,
        channels=2,
        num_frames=100,
        bits=16,
        sample_rate=44100,
        pcm_payload=b"",
        include_ssnd=False,
    )
    with pytest.raises(ValueError, match="Missing or out-of-bounds AIFF SSND"):
        extract_pcm_peaks(no_ssnd_aiff)
