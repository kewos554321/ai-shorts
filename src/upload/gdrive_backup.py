"""
Google Drive backup via rclone.
Backs up final video + metadata JSON to gdrive:/auto-shorts/{job_id}/
Then deletes all local tmp and output files.

Requires rclone with 'gdrive:' remote configured (already set up).
"""

import json
import subprocess
from datetime import datetime
from pathlib import Path

from src import config_loader
from src.logger import get_logger

log = get_logger(__name__)

GDRIVE_REMOTE = "gdrive:"
GDRIVE_BASE_DIR = "auto-shorts"


def backup_and_cleanup(assets) -> str:
    """
    1. Write metadata JSON
    2. Copy final video + metadata to GDrive
    3. Delete local tmp/ and output files
    Returns the GDrive destination path.
    """
    cfg = config_loader.load()

    # Build GDrive destination: gdrive:/auto-shorts/{job_id}/
    dest = f"{GDRIVE_REMOTE}{GDRIVE_BASE_DIR}/{assets.job_id}"

    # Write metadata
    metadata_path = assets.tmp_dir / "metadata.json"
    _write_metadata(assets, metadata_path)

    # Upload final video
    log.info("Uploading to GDrive: %s → %s", assets.final_video.name, dest)
    _rclone_copy(assets.final_video, dest)

    # Upload metadata
    _rclone_copy(metadata_path, dest)

    log.info("GDrive backup complete: %s", dest)

    # Cleanup local files
    if cfg["upload"].get("cleanup_after_backup", True):
        assets.cleanup_local()

    return dest


def _write_metadata(assets, path: Path) -> None:
    script = assets.script
    data = {
        "job_id": assets.job_id,
        "created_at": datetime.now().isoformat(),
        "title": script.title,
        "category": script.category,
        "topic": script.topic,
        "description": script.description,
        "tags": script.tags,
        "total_duration": script.total_duration,
        "youtube_video_id": getattr(assets, "youtube_video_id", None),
        "youtube_url": getattr(assets, "youtube_url", None),
        "segments": [
            {
                "id": s.id,
                "type": s.type,
                "narration": s.narration,
                "duration": s.duration,
            }
            for s in script.segments
        ],
    }
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
    log.debug("Metadata written: %s", path.name)


def _rclone_copy(src: Path, dest: str) -> None:
    cmd = ["rclone", "copy", str(src), dest, "--progress"]
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        raise RuntimeError(f"rclone copy failed: {result.stderr}")
    log.debug("rclone copy done: %s → %s", src.name, dest)
