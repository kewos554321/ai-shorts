"""
Video composer — assembles Kling clips + TTS audio + subtitles into final Short.

Pipeline per segment:
  1. Trim/loop Kling clip to match TTS audio duration
  2. Merge video + audio

Final assembly:
  3. Concatenate all segments
  4. Burn subtitles
  5. (Optional) Mix in background music at low volume

All done via ffmpeg subprocess — no moviepy dependency needed for basic assembly.
"""

import subprocess
from pathlib import Path

from src import config_loader
from src.logger import get_logger

log = get_logger(__name__)


def _ffmpeg(args: list, label: str = "") -> None:
    cmd = ["ffmpeg", "-y"] + args
    log.debug("ffmpeg%s: %s", f" [{label}]" if label else "", " ".join(cmd))
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        log.error("ffmpeg error [%s]:\n%s", label, result.stderr[-2000:])
        raise RuntimeError(f"ffmpeg failed [{label}]: {result.stderr[-500:]}")


def compose_video(assets) -> Path:
    """
    Full composition pipeline.
    Returns path to the final output mp4.
    """
    cfg = config_loader.load()
    w = cfg["video"]["width"]
    h = cfg["video"]["height"]
    fps = cfg["video"]["fps"]
    tmp = assets.tmp_dir
    output = assets.output_path
    output.parent.mkdir(parents=True, exist_ok=True)

    # Step 1: Per-segment — trim clip to TTS duration, merge audio
    merged_segments = []
    for clip, tts_path, seg in zip(assets.clips, assets.tts_files, assets.script.segments):
        merged_path = tmp / f"{seg.id}_merged.mp4"
        _merge_segment(clip.local_path, tts_path, merged_path, w, h, fps)
        merged_segments.append(merged_path)
        log.info("Segment merged: %s", merged_path.name)

    # Step 2: Concatenate all segments
    concat_path = tmp / "concat.mp4"
    _concatenate(merged_segments, concat_path)
    log.info("Segments concatenated → %s", concat_path.name)

    # Step 3: Generate and burn subtitles
    srt_path = tmp / "subtitles.srt"
    from src.assembly.subtitle_generator import generate_srt
    generate_srt(assets, srt_path)

    subtitled_path = tmp / "subtitled.mp4"
    _burn_subtitles(concat_path, srt_path, subtitled_path, w, h)
    log.info("Subtitles burned → %s", subtitled_path.name)

    # Step 4: Optional background music mix
    music_dir = Path("assets/music")
    music_files = list(music_dir.glob("*.mp3")) + list(music_dir.glob("*.m4a"))

    if music_files:
        import random
        music_path = random.choice(music_files)
        _mix_background_music(subtitled_path, music_path, output)
        log.info("Background music mixed → %s", output.name)
    else:
        # No music — just copy to output
        _ffmpeg(["-i", str(subtitled_path), "-c", "copy", str(output)], "copy-output")
        log.info("No background music, output: %s", output.name)

    assets.final_video = output
    log.info("Composition complete: %s (%.1f MB)", output, output.stat().st_size / 1024 / 1024)
    return output


# ── ffmpeg helpers ────────────────────────────────────────────────────────────

def _merge_segment(
    video_path: Path,
    audio_path: Path,
    output_path: Path,
    w: int,
    h: int,
    fps: int,
) -> None:
    """
    Scale video to target resolution, trim/loop to match audio duration, merge audio.
    """
    # Get audio duration
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(audio_path)],
        capture_output=True, text=True, check=True,
    )
    audio_dur = float(result.stdout.strip())

    # Get video duration
    result = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(video_path)],
        capture_output=True, text=True, check=True,
    )
    video_dur = float(result.stdout.strip())

    # Build video filter: scale + pad to target resolution
    vf = f"scale={w}:{h}:force_original_aspect_ratio=decrease,pad={w}:{h}:(ow-iw)/2:(oh-ih)/2"

    if video_dur >= audio_dur:
        # Trim video to audio duration
        _ffmpeg([
            "-i", str(video_path),
            "-i", str(audio_path),
            "-t", str(audio_dur),
            "-vf", vf,
            "-r", str(fps),
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(output_path),
        ], f"merge-{output_path.stem}")
    else:
        # Loop video to cover audio duration
        loops = int(audio_dur / video_dur) + 1
        _ffmpeg([
            "-stream_loop", str(loops),
            "-i", str(video_path),
            "-i", str(audio_path),
            "-t", str(audio_dur),
            "-vf", vf,
            "-r", str(fps),
            "-map", "0:v:0",
            "-map", "1:a:0",
            "-c:v", "libx264", "-preset", "fast", "-crf", "23",
            "-c:a", "aac", "-b:a", "192k",
            "-shortest",
            str(output_path),
        ], f"merge-loop-{output_path.stem}")


def _concatenate(segment_paths: list[Path], output_path: Path) -> None:
    """Concatenate segments using ffmpeg concat demuxer."""
    concat_list = output_path.parent / "concat_list.txt"
    concat_list.write_text(
        "\n".join(f"file '{p.resolve()}'" for p in segment_paths),
        encoding="utf-8",
    )
    _ffmpeg([
        "-f", "concat", "-safe", "0",
        "-i", str(concat_list),
        "-c", "copy",
        str(output_path),
    ], "concat")


def _burn_subtitles(
    video_path: Path,
    srt_path: Path,
    output_path: Path,
    w: int,
    h: int,
) -> None:
    """Burn SRT subtitles into video with clean styling for Shorts."""
    font_size = max(14, h // 90)  # ~21px at 1920p
    margin_v = int(h * 0.03)     # 3% from bottom ~58px at 1920p
    # Shorts style: small font, bottom-center, close to edge
    subtitle_filter = (
        f"subtitles={srt_path.resolve()}"
        f":force_style='FontSize={font_size},"
        f"PrimaryColour=&H00FFFFFF,"
        f"OutlineColour=&H00000000,"
        f"BackColour=&H00000000,"
        f"Outline=2,Shadow=1,"
        f"Alignment=2,"
        f"MarginV={margin_v},"
        f"Bold=1'"
    )
    _ffmpeg([
        "-i", str(video_path),
        "-vf", subtitle_filter,
        "-c:v", "libx264", "-preset", "fast", "-crf", "23",
        "-c:a", "copy",
        str(output_path),
    ], "subtitles")


def _mix_background_music(
    video_path: Path,
    music_path: Path,
    output_path: Path,
    music_volume: float = 0.08,
) -> None:
    """Mix background music at low volume under narration."""
    _ffmpeg([
        "-i", str(video_path),
        "-stream_loop", "-1", "-i", str(music_path),
        "-filter_complex",
        f"[1:a]volume={music_volume}[music];[0:a][music]amix=inputs=2:duration=first[aout]",
        "-map", "0:v",
        "-map", "[aout]",
        "-c:v", "copy",
        "-c:a", "aac", "-b:a", "192k",
        "-shortest",
        str(output_path),
    ], "mix-music")
