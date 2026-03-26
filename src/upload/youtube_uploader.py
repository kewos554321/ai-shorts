"""
YouTube uploader — uploads final mp4 to YouTube using Data API v3.

Auth flow:
  First time: run setup_youtube_auth.py to do browser OAuth → saves token.json
  Cron runs:  token auto-refreshes from saved token.json (no browser needed)

Thumbnail: auto-extracted from video at 2s via ffmpeg.
"""

import subprocess
from pathlib import Path

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaFileUpload

from src import config_loader
from src.logger import get_logger

log = get_logger(__name__)

SCOPES = ["https://www.googleapis.com/auth/youtube.upload"]


def _get_credentials() -> Credentials:
    cfg = config_loader.load()
    token_file = Path(cfg["youtube"]["token_file"])
    secrets_file = Path(cfg["youtube"]["client_secrets_file"])

    creds = None
    if token_file.exists():
        creds = Credentials.from_authorized_user_file(str(token_file), SCOPES)

    if creds and creds.expired and creds.refresh_token:
        creds.refresh(Request())
        token_file.write_text(creds.to_json(), encoding="utf-8")
        log.info("YouTube token refreshed")
        return creds

    if creds and creds.valid:
        return creds

    # Token missing or invalid — need interactive auth (run setup_youtube_auth.py)
    raise RuntimeError(
        "YouTube token not found or invalid. "
        "Run: python setup_youtube_auth.py"
    )


def _extract_thumbnail(video_path: Path, output_path: Path) -> Path:
    """Extract frame at 2s as thumbnail."""
    subprocess.run([
        "ffmpeg", "-y",
        "-ss", "2",
        "-i", str(video_path),
        "-frames:v", "1",
        "-q:v", "2",
        str(output_path),
    ], capture_output=True, check=True)
    return output_path


def upload(assets) -> str:
    """
    Upload final video to YouTube.
    Returns the YouTube video ID.
    """
    cfg = config_loader.load()
    script = assets.script
    video_path = assets.final_video

    if not video_path or not video_path.exists():
        raise FileNotFoundError(f"Final video not found: {video_path}")

    creds = _get_credentials()
    youtube = build("youtube", "v3", credentials=creds)

    # Extract thumbnail
    thumb_path = assets.tmp_dir / "thumbnail.jpg"
    _extract_thumbnail(video_path, thumb_path)
    log.info("Thumbnail extracted: %s", thumb_path.name)

    # Build request body
    body = {
        "snippet": {
            "title": script.title,
            "description": script.description,
            "tags": script.tags,
            "categoryId": cfg["upload"]["category_id"],
            "defaultLanguage": "zh-TW",
        },
        "status": {
            "privacyStatus": cfg["upload"]["privacy"],
            "madeForKids": cfg["upload"]["made_for_kids"],
            "selfDeclaredMadeForKids": cfg["upload"]["made_for_kids"],
        },
    }

    # Resumable upload (handles large files + retries)
    media = MediaFileUpload(
        str(video_path),
        mimetype="video/mp4",
        resumable=True,
        chunksize=10 * 1024 * 1024,  # 10MB chunks
    )

    log.info("Uploading to YouTube: '%s' (%s)", script.title, cfg["upload"]["privacy"])
    request = youtube.videos().insert(
        part=",".join(body.keys()),
        body=body,
        media_body=media,
    )

    response = None
    while response is None:
        status, response = request.next_chunk()
        if status:
            pct = int(status.progress() * 100)
            log.info("Upload progress: %d%%", pct)

    video_id = response["id"]
    video_url = f"https://www.youtube.com/watch?v={video_id}"
    log.info("Upload complete: %s", video_url)

    # Upload thumbnail
    youtube.thumbnails().set(
        videoId=video_id,
        media_body=MediaFileUpload(str(thumb_path), mimetype="image/jpeg"),
    ).execute()
    log.info("Thumbnail uploaded for video %s", video_id)

    assets.youtube_video_id = video_id
    assets.youtube_url = video_url
    return video_id
