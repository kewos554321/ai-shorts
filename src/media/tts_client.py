"""
TTS client — converts narration text to audio files.
Default provider: edge_tts (free, no API key needed).
Each segment gets its own audio file: tmp/{job_id}/{seg_id}_audio.mp3
"""

import asyncio
import subprocess
from pathlib import Path

from src import config_loader
from src.logger import get_logger

log = get_logger(__name__)


def generate_segment_audio(narration: str, is_english: bool, output_path: Path) -> float:
    """
    Generate TTS audio for one segment.
    Returns actual audio duration in seconds.
    """
    cfg = config_loader.load()
    provider = cfg["tts"]["provider"]

    if provider == "edge_tts":
        # All narration is now English — always use the English voice
        voice = cfg["tts"]["edge_tts"]["voice_en"]
        _edge_tts_generate(narration, voice, output_path)
    else:
        raise ValueError(f"Unsupported TTS provider: {provider}")

    duration = _get_audio_duration(output_path)
    log.debug("TTS generated: %s (%.1fs) — %s", output_path.name, duration, narration[:40])
    return duration


def generate_all_audio(assets) -> "JobAssets":
    """Generate TTS audio for every segment in the script."""
    from src.media.asset_manager import JobAssets

    assets.tmp_dir.mkdir(parents=True, exist_ok=True)

    tts_files = []
    for seg in assets.script.segments:
        out_path = assets.tmp_dir / f"{seg.id}_audio.mp3"
        if out_path.exists():
            log.info("TTS already exists, skipping: %s", out_path.name)
        else:
            generate_segment_audio(seg.narration, seg.is_english, out_path)
            log.info("TTS ready: %s", out_path.name)
        tts_files.append(out_path)

    assets.tts_files = tts_files
    log.info("All TTS generated: %d files", len(tts_files))
    return assets


# ── edge-tts ──────────────────────────────────────────────────────────────────

def _edge_tts_generate(text: str, voice: str, output_path: Path) -> None:
    import edge_tts

    async def _run():
        communicate = edge_tts.Communicate(text, voice)
        await communicate.save(str(output_path))

    asyncio.run(_run())


# ── ffprobe duration helper ───────────────────────────────────────────────────

def _get_audio_duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe", "-v", "error",
            "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return float(result.stdout.strip())
