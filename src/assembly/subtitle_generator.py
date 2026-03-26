"""
Subtitle generator — builds an SRT file from script segments + TTS audio durations.
Since we already have the narration text, no Whisper transcription needed.
"""

from pathlib import Path

from src.logger import get_logger
from src.media.tts_client import _get_audio_duration

log = get_logger(__name__)


def _srt_timestamp(seconds: float) -> str:
    h = int(seconds // 3600)
    m = int((seconds % 3600) // 60)
    s = int(seconds % 60)
    ms = int((seconds % 1) * 1000)
    return f"{h:02d}:{m:02d}:{s:02d},{ms:03d}"


_MAX_CHARS_PER_LINE = 38
_MAX_LINES_PER_ENTRY = 1


def _wrap_text(text: str) -> str:
    """Wrap text to at most MAX_LINES_PER_ENTRY lines of MAX_CHARS_PER_LINE chars."""
    words = text.split()
    lines = []
    current = ""
    for word in words:
        candidate = f"{current} {word}".strip() if current else word
        if len(candidate) <= _MAX_CHARS_PER_LINE:
            current = candidate
        else:
            if current:
                lines.append(current)
            current = word
    if current:
        lines.append(current)
    # Merge into at most MAX_LINES_PER_ENTRY per subtitle entry
    return "\n".join(lines[:_MAX_LINES_PER_ENTRY]), lines[_MAX_LINES_PER_ENTRY:]


def _split_into_chunks(text: str) -> list[str]:
    """Split narration into subtitle chunks of at most MAX_LINES_PER_ENTRY lines each."""
    words = text.split()
    chunks = []
    current_lines = []
    current_line = ""

    for word in words:
        candidate = f"{current_line} {word}".strip() if current_line else word
        if len(candidate) <= _MAX_CHARS_PER_LINE:
            current_line = candidate
        else:
            current_lines.append(current_line)
            if len(current_lines) >= _MAX_LINES_PER_ENTRY:
                chunks.append("\n".join(current_lines))
                current_lines = []
            current_line = word

    if current_line:
        current_lines.append(current_line)
    if current_lines:
        chunks.append("\n".join(current_lines))

    return chunks or [text]


def generate_srt(assets, output_path: Path) -> Path:
    """
    Generate SRT file using actual TTS audio durations for accurate timing.
    Each segment's narration is split into multiple entries proportional to chunk size.
    Returns path to the .srt file.
    """
    entries = []
    current_time = 0.0

    for seg, tts_path in zip(assets.script.segments, assets.tts_files):
        seg_duration = _get_audio_duration(tts_path)
        chunks = _split_into_chunks(seg.narration)
        total_chars = sum(len(c) for c in chunks)

        for chunk in chunks:
            # Allocate time proportional to chunk length
            chunk_duration = seg_duration * (len(chunk) / total_chars) if total_chars > 0 else seg_duration
            entries.append((current_time, current_time + chunk_duration, chunk))
            current_time += chunk_duration

    srt_content = ""
    for i, (start, end, text) in enumerate(entries, 1):
        srt_content += f"{i}\n{_srt_timestamp(start)} --> {_srt_timestamp(end)}\n{text}\n\n"

    output_path.write_text(srt_content, encoding="utf-8")
    log.info("SRT generated: %s (%d entries)", output_path.name, len(entries))
    return output_path
