"""
auto-shorts entry point
Runs: script generation → Kling clips → TTS audio → video assembly

Usage:
  python main.py                          # AI picks category/topic
  python main.py --category common_mistakes
  python main.py --category common_mistakes --topic "I very like it"
  python main.py --dry-run                # script only, saves to custom_scripts/ for review
  python main.py --dry-run --approve      # approve saved script and start production
  python main.py --tts-only               # script + TTS, skip Kling (for testing assembly)
  python main.py --resume JOB_ID          # resume a failed job
"""

import argparse
import sys
import uuid
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))

from src import config_loader
from src.content import script_generator
from src.logger import get_logger
from src.media.asset_manager import AssetManager, JobAssets
from src.media.kling_client import KlingClient


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="auto-shorts runner")
    p.add_argument("--category", default=None, help="Content category override")
    p.add_argument("--topic", default=None, help="Specific topic override")
    p.add_argument("--dry-run", action="store_true", help="Generate script, save to custom_scripts/ for review")
    p.add_argument("--approve", action="store_true", help="Use with --dry-run: immediately start production with saved script")
    p.add_argument("--tts-only", action="store_true", help="Script + TTS, skip Kling")
    p.add_argument("--resume", default=None, metavar="JOB_ID", help="Resume a failed job by job_id")
    return p.parse_args()


def main() -> None:
    args = parse_args()
    cfg = config_loader.load()
    log = get_logger("main", cfg["paths"]["log_file"])

    if args.resume:
        job_id = args.resume
        log.info("=" * 60)
        log.info("Resuming job: %s", job_id)
        try:
            assets = JobAssets.load_state(job_id)
        except FileNotFoundError as e:
            log.error("Resume failed: %s", e)
            sys.exit(1)
        script = assets.script
        log.info("Script loaded: '%s' | %d segments | %ds", script.title, len(script.segments), script.total_duration)
    else:
        job_id = datetime.now().strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6]
        log.info("=" * 60)
        log.info("Job started: %s", job_id)

        # ── Phase 1a: Script generation ───────────────────────────────────────────
        try:
            script = script_generator.generate(
                category=args.category,
                topic=args.topic,
            )
        except Exception as e:
            log.error("Script generation failed: %s", e, exc_info=True)
            sys.exit(1)

        log.info("Script: '%s' | %d segments | %ds", script.title, len(script.segments), script.total_duration)
        for seg in script.segments:
            log.info("  [%s] %s %ds | %s", seg.id, seg.type, seg.duration, seg.narration[:60])

        if args.dry_run:
            _print_script_summary(script)
            saved_path = _save_script_for_review(script, cfg)
            print(f"\nScript saved to: {saved_path}")
            if not args.approve:
                print("Review it, then run:  python main.py  (to use saved script)")
                print("Or delete it to skip: rm " + str(saved_path))
                return
            print("--approve: starting production with saved script...")

        assets = JobAssets(job_id=job_id, script=script)
        assets.save_state()

    # ── Phase 2a: TTS audio ───────────────────────────────────────────────────
    try:
        from src.media.tts_client import generate_all_audio
        assets = generate_all_audio(assets)
    except Exception as e:
        log.error("TTS generation failed: %s", e, exc_info=True)
        sys.exit(1)

    # ── Phase 1b: Kling video clips ───────────────────────────────────────────
    if not args.tts_only:
        try:
            generator = KlingClient()
            manager = AssetManager(generator)
            assets = manager.generate_all_clips(assets)
        except Exception as e:
            log.error("Clip generation failed: %s", e, exc_info=True)
            sys.exit(1)
    else:
        log.info("--tts-only: skipping Kling, using placeholder clips for assembly test")
        assets = _inject_placeholder_clips(assets)

    # ── Phase 2b: Video assembly ──────────────────────────────────────────────
    try:
        from src.assembly.video_composer import compose_video
        output_path = compose_video(assets)
    except Exception as e:
        log.error("Video composition failed: %s", e, exc_info=True)
        sys.exit(1)

    # ── Phase 3: YouTube upload ───────────────────────────────────────────────
    try:
        from src.upload.youtube_uploader import upload
        upload(assets)
        log.info("YouTube upload complete: %s", assets.youtube_url)
    except RuntimeError as e:
        if "setup_youtube_auth" in str(e):
            log.warning("YouTube auth not configured — skipping upload. Run setup_youtube_auth.py first.")
        else:
            log.error("YouTube upload failed: %s", e, exc_info=True)
            sys.exit(1)
    except Exception as e:
        log.error("YouTube upload failed: %s", e, exc_info=True)
        sys.exit(1)

    # ── Phase 4: GDrive backup + local cleanup ────────────────────────────────
    try:
        from src.upload.gdrive_backup import backup_and_cleanup
        gdrive_path = backup_and_cleanup(assets)
        log.info("GDrive backup complete: %s", gdrive_path)
    except Exception as e:
        log.error("GDrive backup failed: %s", e, exc_info=True)
        log.warning("Local files NOT deleted — backup failed, keeping for retry")
        sys.exit(1)

    log.info("=" * 60)
    log.info("Job complete: %s", job_id)
    if assets.youtube_url:
        log.info("YouTube: %s", assets.youtube_url)
    log.info("GDrive: gdrive:/auto-shorts/%s/", job_id)
    log.info("Local files cleaned up.")


def _inject_placeholder_clips(assets: "JobAssets") -> "JobAssets":
    """
    For --tts-only testing: generate a solid-color mp4 placeholder per segment
    using ffmpeg, so we can test the full assembly pipeline without Kling.
    """
    import subprocess
    from src.media.video_generator import GeneratedClip
    from src import config_loader

    cfg = config_loader.load()
    w, h, fps = cfg["video"]["width"], cfg["video"]["height"], cfg["video"]["fps"]
    assets.tmp_dir.mkdir(parents=True, exist_ok=True)

    clips = []
    colors = ["0x1a1a2e", "0x16213e", "0x0f3460", "0x533483", "0xe94560"]
    for i, seg in enumerate(assets.script.segments):
        out_path = assets.tmp_dir / f"{seg.id}.mp4"
        color = colors[i % len(colors)]
        subprocess.run([
            "ffmpeg", "-y",
            "-f", "lavfi", "-i", f"color=c={color}:size={w}x{h}:rate={fps}",
            "-t", str(seg.duration),
            "-c:v", "libx264", "-preset", "fast",
            str(out_path),
        ], capture_output=True, check=True)
        clips.append(GeneratedClip(
            segment_id=seg.id,
            local_path=out_path,
            duration=float(seg.duration),
            width=w,
            height=h,
        ))

    assets.clips = clips
    return assets


def _save_script_for_review(script, cfg) -> Path:
    """Save script as JSON to custom_scripts/ so the next run picks it up."""
    import json
    scripts_dir = Path(cfg["content"].get("custom_scripts_dir", "custom_scripts"))
    scripts_dir.mkdir(exist_ok=True)
    filename = scripts_dir / f"review_{datetime.now().strftime('%Y%m%d_%H%M%S')}.json"
    filename.write_text(
        json.dumps(script.to_dict(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    return filename


def _print_script_summary(script) -> None:
    print("\n" + "=" * 60)
    print(f"Title:    {script.title}")
    print(f"Category: {script.category}")
    print(f"Topic:    {script.topic}")
    print(f"Duration: {script.total_duration}s")
    print(f"Tags:     {', '.join(script.tags[:5])}...")
    print("\nSegments:")
    for s in script.segments:
        print(f"  [{s.id}] {s.type:12s} {s.duration}s | {s.narration[:70]}")
        print(f"           Kling: {s.kling_prompt[:70]}...")
    print("=" * 60)


if __name__ == "__main__":
    main()
