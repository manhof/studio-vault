"""Pure-Python RIFF/WAVE and FORM/AIFF/AIFC 800-bin waveform peak extractor."""

from __future__ import annotations

import array
import math
import os
import struct
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

PCM_EXTENSIONS: frozenset[str] = frozenset({".wav", ".wave", ".aif", ".aiff", ".aifc"})
MAX_BIN_BYTES: int = 65536
MIN_VISIBLE_PEAK: int = 4
_INT32_CODE: str = "i" if array.array("i").itemsize == 4 else "l"


@dataclass(frozen=True)
class _AudioStreamSpec:
    encoding: str  # uint8 | int | float
    bits_per_sample: int
    channels: int
    little_endian: bool
    data_offset: int
    data_size: int
    declared_data_size: int

    @property
    def frame_size(self) -> int:
        return self.channels * (self.bits_per_sample // 8)


def is_pcm_format(filepath: str | Path) -> bool:
    """Return True if filepath has an uncompressed WAV or AIFF/AIFC extension."""
    return Path(filepath).suffix.lower() in PCM_EXTENSIONS


def _parse_wav_fmt(fmt_bytes: bytes) -> tuple[str, int, int]:
    if len(fmt_bytes) < 16:
        raise ValueError("Truncated WAV fmt chunk")
    fmt_tag, channels, sample_rate, _rate, _align, bits = struct.unpack("<HHIIHH", fmt_bytes[:16])
    if channels < 1 or sample_rate < 1:
        raise ValueError("Invalid WAV channel count or sample rate")
    if fmt_tag == 0xFFFE:
        if len(fmt_bytes) < 40:
            raise ValueError("Truncated WAVE_FORMAT_EXTENSIBLE fmt chunk")
        fmt_tag = struct.unpack("<H", fmt_bytes[24:26])[0]
    if fmt_tag == 1 and bits in (8, 16, 24, 32):
        return ("uint8" if bits == 8 else "int"), bits, channels
    if fmt_tag == 3 and bits in (32, 64):
        return "float", bits, channels
    raise ValueError(f"Unsupported WAV format tag=0x{fmt_tag:04x} bits={bits}")


def _parse_wav_stream(handle: BinaryIO, file_size: int) -> _AudioStreamSpec:
    fmt_info: tuple[str, int, int] | None = None
    data_offset: int | None = None
    declared_data_size: int = 0

    while handle.tell() + 8 <= file_size:
        hdr = handle.read(8)
        if len(hdr) < 8:
            break
        sub_id, sub_size = struct.unpack("<4sI", hdr)
        chunk_start = handle.tell()
        if sub_id == b"fmt ":
            raw_fmt = handle.read(min(sub_size, 128))
            if len(raw_fmt) < min(sub_size, 16):
                raise ValueError("Truncated WAV fmt payload")
            fmt_info = _parse_wav_fmt(raw_fmt)
        elif sub_id == b"data":
            data_offset, declared_data_size = chunk_start, sub_size
            if fmt_info is not None:
                break
        next_pos = chunk_start + sub_size + (sub_size & 1)
        if next_pos <= chunk_start or next_pos > file_size:
            break
        handle.seek(next_pos, os.SEEK_SET)

    if fmt_info is None or data_offset is None:
        raise ValueError("Missing WAV fmt or data chunk")
    encoding, bits, channels = fmt_info
    avail = max(0, file_size - data_offset)
    return _AudioStreamSpec(
        encoding, bits, channels, True, data_offset, min(declared_data_size, avail), declared_data_size
    )


def _parse_aiff_comm(comm_bytes: bytes, is_aifc: bool) -> tuple[str, int, int, bool, int]:
    if len(comm_bytes) < (22 if is_aifc else 18):
        raise ValueError("Truncated AIFF COMM chunk")
    channels, num_frames, sample_size = struct.unpack(">hIh", comm_bytes[:8])
    if channels < 1:
        raise ValueError("Invalid AIFF channel count")
    comp = comm_bytes[18:22] if is_aifc else b"NONE"

    if comp in (b"NONE", b"twos") and sample_size in (8, 16, 24, 32):
        return "int", sample_size, channels, False, num_frames
    if comp == b"sowt" and sample_size in (8, 16, 24, 32):
        return "int", sample_size, channels, True, num_frames
    if comp in (b"fl32", b"FL32"):
        return "float", 32, channels, False, num_frames
    if comp in (b"fl64", b"FL64"):
        return "float", 64, channels, False, num_frames
    if comp == b"raw ":
        return "uint8", 8, channels, False, num_frames
    raise ValueError(f"Unsupported AIFF/AIFC format: comp={comp!r} bits={sample_size}")


def _parse_aiff_stream(handle: BinaryIO, file_size: int, is_aifc: bool) -> _AudioStreamSpec:
    comm_info: tuple[str, int, int, bool, int] | None = None
    data_offset: int | None = None
    ssnd_audio_bytes: int = 0

    while handle.tell() + 8 <= file_size:
        hdr = handle.read(8)
        if len(hdr) < 8:
            break
        sub_id, sub_size = struct.unpack(">4sI", hdr)
        chunk_start = handle.tell()
        if sub_id == b"COMM":
            comm_info = _parse_aiff_comm(handle.read(min(sub_size, 64)), is_aifc=is_aifc)
        elif sub_id == b"SSND":
            ssnd_hdr = handle.read(8) if sub_size >= 8 else b""
            if len(ssnd_hdr) < 8:
                raise ValueError("Truncated AIFF SSND chunk")
            ssnd_offset, _block = struct.unpack(">II", ssnd_hdr)
            data_offset = chunk_start + 8 + ssnd_offset
            ssnd_audio_bytes = max(0, sub_size - 8 - ssnd_offset)
            if comm_info is not None:
                break
        next_pos = chunk_start + sub_size + (sub_size & 1)
        if next_pos <= chunk_start or next_pos > file_size:
            break
        handle.seek(next_pos, os.SEEK_SET)

    if comm_info is None:
        raise ValueError("Missing AIFF COMM chunk")
    encoding, bits, channels, little_endian, num_frames = comm_info
    frame_size = channels * (bits // 8)
    if num_frames == 0 and data_offset is None:
        return _AudioStreamSpec(encoding, bits, channels, little_endian, file_size, 0, 0)
    if data_offset is None or data_offset > file_size:
        raise ValueError("Missing or out-of-bounds AIFF SSND chunk")
    declared = min(num_frames * frame_size, ssnd_audio_bytes) if num_frames > 0 else 0
    avail = max(0, file_size - data_offset)
    return _AudioStreamSpec(
        encoding, bits, channels, little_endian, data_offset, min(declared, avail), declared
    )


def _peak_signed_array(
    typecode: str, step: int, scale: float, chunk: bytes, little_endian: bool
) -> float:
    usable = chunk[: (len(chunk) // step) * step]
    if not usable:
        return 0.0
    arr = array.array(typecode)
    arr.frombytes(usable)
    if step > 1 and little_endian != (sys.byteorder == "little"):
        arr.byteswap()
    return min(1.0, max(-min(arr), max(arr)) / scale)


def _chunk_peak_unit(chunk: bytes, spec: _AudioStreamSpec) -> float:
    """Compute peak sample amplitude in [0.0, 1.0] for raw interleaved PCM/float bytes."""
    if not chunk:
        return 0.0
    bits = spec.bits_per_sample
    native_le = sys.byteorder == "little"

    if spec.encoding == "uint8":
        lo, hi = min(chunk), max(chunk)
        return min(1.0, max(abs(lo - 128), abs(hi - 128)) / 128.0)

    if spec.encoding == "int":
        if bits == 8:
            return _peak_signed_array("b", 1, 128.0, chunk, spec.little_endian)
        if bits == 16:
            return _peak_signed_array("h", 2, 32768.0, chunk, spec.little_endian)
        if bits == 32:
            return _peak_signed_array(_INT32_CODE, 4, 2147483648.0, chunk, spec.little_endian)
        if bits == 24:
            n_samples = len(chunk) // 3
            if n_samples == 0:
                return 0.0
            view = memoryview(chunk)[: n_samples * 3]
            lsb, mid, msb = (
                (view[0::3], view[1::3], view[2::3])
                if spec.little_endian
                else (view[2::3], view[1::3], view[0::3])
            )
            buf32 = bytearray(n_samples * 4)
            if native_le:
                buf32[1::4], buf32[2::4], buf32[3::4] = lsb, mid, msb
            else:
                buf32[0::4], buf32[1::4], buf32[2::4] = msb, mid, lsb
            arr24 = array.array(_INT32_CODE)
            arr24.frombytes(buf32)
            return min(1.0, max(-min(arr24), max(arr24)) / 2147483648.0)

    if spec.encoding == "float":
        step = bits // 8
        usable = chunk[: (len(chunk) // step) * step]
        if not usable:
            return 0.0
        arr_f = array.array("f" if bits == 32 else "d")
        arr_f.frombytes(usable)
        if spec.little_endian != native_le:
            arr_f.byteswap()
        lo_f, hi_f = min(arr_f), max(arr_f)
        if math.isfinite(lo_f) and math.isfinite(hi_f):
            return min(1.0, max(abs(lo_f), abs(hi_f)))
        finite = [min(1.0, abs(val)) for val in arr_f if math.isfinite(val)]
        return max(finite) if finite else 0.0

    raise ValueError(f"Unsupported sample encoding: {spec.encoding}/{bits}")


def extract_pcm_peaks(filepath: str | Path, bins: int = 800) -> bytes:
    """Extract normalized 0..255 peak amplitudes across `bins` intervals for WAV/AIFF/AIFC."""
    if bins <= 0:
        raise ValueError("bins must be a positive integer")
    path = Path(filepath)
    try:
        file_size = path.stat().st_size
    except OSError as exc:
        raise ValueError(f"Cannot stat audio file: {exc}") from exc
    if file_size < 12:
        raise ValueError("Truncated audio container header")

    with open(path, "rb") as handle:
        top = handle.read(12)
        if len(top) < 12:
            raise ValueError("Truncated audio container header")
        magic, form_type = top[:4], top[8:12]
        if magic == b"RIFF" and form_type == b"WAVE":
            spec = _parse_wav_stream(handle, file_size)
        elif magic == b"FORM" and form_type in (b"AIFF", b"AIFC"):
            spec = _parse_aiff_stream(handle, file_size, is_aifc=(form_type == b"AIFC"))
        else:
            raise ValueError(f"Unsupported audio container: {magic!r}/{form_type!r}")

        frame_size = spec.frame_size
        if frame_size < 1:
            raise ValueError("Invalid audio frame size")
        if spec.declared_data_size == 0:
            return bytes(bins)
        total_frames = spec.data_size // frame_size
        if total_frames == 0:
            raise ValueError("Truncated audio data chunk")

        max_frames = max(1, MAX_BIN_BYTES // frame_size)
        raw_peaks: list[float] = [0.0] * bins
        for idx in range(bins):
            start_f = (idx * total_frames) // bins
            end_f = ((idx + 1) * total_frames) // bins
            if end_f <= start_f:
                start_f, count_f = min(start_f, total_frames - 1), 1
            else:
                count_f = min(end_f - start_f, max_frames)
            handle.seek(spec.data_offset + start_f * frame_size, os.SEEK_SET)
            raw_peaks[idx] = _chunk_peak_unit(handle.read(count_f * frame_size), spec)

    max_peak = max(raw_peaks)
    if max_peak <= 0.0:
        return bytes(bins)
    out = bytearray(bins)
    for idx, val in enumerate(raw_peaks):
        if val > 0.0:
            out[idx] = max(MIN_VISIBLE_PEAK, min(255, int(round((val / max_peak) * 255.0))))
    return bytes(out)


__all__ = ["MAX_BIN_BYTES", "MIN_VISIBLE_PEAK", "PCM_EXTENSIONS", "extract_pcm_peaks", "is_pcm_format"]
