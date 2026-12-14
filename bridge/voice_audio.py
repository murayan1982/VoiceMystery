"""Validate captured WAV data and own its temporary handoff."""

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import struct
from tempfile import mkdtemp
from threading import Lock
from uuid import UUID

SAMPLE_RATE = 16_000
MAX_FRAMES = 30 * SAMPLE_RATE
MAX_MP3_BYTES = MAX_FRAMES * 2 + 4096


_PCM_FORMAT = (1, SAMPLE_RATE, SAMPLE_RATE * 2, 2, 16)
_PCM_SUBFORMAT = UUID("00000001-0000-0010-8000-00aa00389b71").bytes_le


def valid_mp3(data: bytes) -> bool:
    """Bound playback input and recognize an ID3 header or MPEG frame sync."""
    return (isinstance(data, bytes) and 10 <= len(data) <= MAX_MP3_BYTES
            and (data.startswith(b"ID3") or (data[0] == 0xff and data[1] & 0xe0 == 0xe0)))


def _is_pcm_format(wav: bytes, start: int, size: int) -> bool:
    if size < 16:
        return False
    tag, *parameters = struct.unpack_from("<HHIIHH", wav, start)
    if tuple(parameters) != _PCM_FORMAT:
        return False
    if tag == 1:
        return size == 16 or (size == 18 and struct.unpack_from("<H", wav, start + 16)[0] == 0)
    if tag != 0xFFFE or size < 40:
        return False
    extension_size, valid_bits = struct.unpack_from("<HH", wav, start + 16)
    return (22 <= extension_size <= size - 18 and valid_bits == 16
            and wav[start + 24:start + 40] == _PCM_SUBFORMAT)


def validate_recording(wav: bytes) -> int:
    """Return the frame count for nonempty 16 kHz mono PCM16 RIFF/WAV."""
    if (not isinstance(wav, bytes) or len(wav) < 12 or wav[:4] != b"RIFF"
            or wav[8:12] != b"WAVE" or struct.unpack_from("<I", wav, 4)[0] != len(wav) - 8):
        raise ValueError("Invalid WAV recording.")
    offset = 12
    have_format = False
    frames = 0
    while offset < len(wav):
        if len(wav) - offset < 8:
            raise ValueError("Invalid WAV recording.")
        chunk, size = struct.unpack_from("<4sI", wav, offset)
        start = offset + 8
        offset = start + size + (size & 1)
        if offset > len(wav):
            raise ValueError("Invalid WAV recording.")
        if chunk == b"fmt ":
            if have_format or not _is_pcm_format(wav, start, size):
                raise ValueError("Unsupported WAV format.")
            have_format = True
        elif chunk == b"data":
            if not have_format or frames or size % 2 or not 0 < size <= MAX_FRAMES * 2:
                raise ValueError("Invalid WAV duration or sample alignment.")
            frames = size // 2
    if not frames:
        raise ValueError("Missing WAV samples.")
    return frames


class RecordingStore:
    """Keep opaque input references valid only for the duration of a provider call."""

    def __init__(self, *, temp_root: Path | None = None) -> None:
        self._temp_root = temp_root
        self._paths: dict[str, Path] = {}
        self._lock = Lock()

    @contextmanager
    def stage(self, audio_ref: str, wav: bytes) -> Iterator[None]:
        validate_recording(wav)
        directory = Path(mkdtemp(prefix="voice-mystery-", dir=self._temp_root))
        path = directory / "capture.wav"
        try:
            path.write_bytes(wav)
            with self._lock:
                if audio_ref in self._paths:
                    raise ValueError("Audio reference is already in use.")
                self._paths[audio_ref] = path
            try:
                yield
            finally:
                with self._lock:
                    del self._paths[audio_ref]
        finally:
            path.unlink(missing_ok=True)
            directory.rmdir()

    def path_for(self, audio_ref: str) -> Path | None:
        """Resolve a scoped reference inside a trusted STT adapter."""
        with self._lock:
            return self._paths.get(audio_ref)
