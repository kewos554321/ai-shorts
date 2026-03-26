"""
Kling AI video generation client.
Implements VideoGeneratorBase — swap provider by changing the import in main.py.

Auth: Kling uses JWT (HS256) signed with api_key + api_secret.
Docs: https://docs.qingque.cn/d/home/eZQDvXnr2qvfxb_R5MiXDkTfp

Flow:
  1. POST /v1/videos/text2video  → task_id
  2. Poll GET /v1/videos/text2video/{task_id} until status = "succeed"
  3. Download video URL to local file
"""

import time
import uuid
from pathlib import Path

import httpx
import jwt  # PyJWT

from src import config_loader
from src.logger import get_logger
from src.media.video_generator import GeneratedClip, VideoGeneratorBase

log = get_logger(__name__)


class KlingClient(VideoGeneratorBase):

    BASE_URL = "https://api.klingai.com"

    def __init__(self):
        cfg = config_loader.load()
        self._api_key: str = cfg["kling"]["api_key"]
        self._api_secret: str = cfg["kling"]["api_secret"]
        self._model: str = cfg["kling"].get("model", "kling-v1-6")
        self._mode: str = cfg["kling"].get("mode", "std")
        self._poll_interval: int = cfg["kling"].get("poll_interval", 10)
        self._poll_timeout: int = cfg["kling"].get("poll_timeout", 300)

    @property
    def name(self) -> str:
        return "kling"

    # ── JWT auth ──────────────────────────────────────────────────────────────

    def _auth_headers(self) -> dict:
        """Generate a short-lived JWT token as required by Kling API."""
        now = int(time.time())
        payload = {
            "iss": self._api_key,
            "exp": now + 1800,   # 30 min expiry
            "nbf": now - 5,
        }
        token = jwt.encode(payload, self._api_secret, algorithm="HS256")
        return {
            "Authorization": f"Bearer {token}",
            "Content-Type": "application/json",
        }

    # ── Public interface ──────────────────────────────────────────────────────

    def resume_clip(
        self,
        task_id: str,
        output_path: Path,
        duration: float,
        segment_id: str,
    ) -> GeneratedClip:
        """Resume a previously submitted Kling task by polling its existing task_id."""
        log.info("[kling] resuming task: %s", task_id)
        video_url = self._poll(task_id)
        log.info("[kling] task complete: %s → %s", task_id, video_url)
        self._download(video_url, output_path)
        log.info("[kling] downloaded: %s", output_path)
        return GeneratedClip(
            segment_id=segment_id,
            local_path=output_path,
            duration=duration,
            width=1080,
            height=1920,
        )

    def generate_clip(
        self,
        prompt: str,
        duration: int,
        output_path: Path,
        negative_prompt: str = "",
        aspect_ratio: str = "9:16",
    ) -> GeneratedClip:
        task_id = self._submit(prompt, duration, negative_prompt, aspect_ratio)
        log.info("[kling] task submitted: %s (prompt: %.60s...)", task_id, prompt)

        video_url = self._poll(task_id)
        log.info("[kling] task complete: %s → %s", task_id, video_url)

        self._download(video_url, output_path)
        log.info("[kling] downloaded: %s", output_path)

        return GeneratedClip(
            segment_id=output_path.stem,
            local_path=output_path,
            duration=float(duration),
            width=1080,
            height=1920,
        )

    # ── Internal helpers ──────────────────────────────────────────────────────

    def _submit(
        self,
        prompt: str,
        duration: int,
        negative_prompt: str,
        aspect_ratio: str,
    ) -> str:
        url = f"{self.BASE_URL}/v1/videos/text2video"
        payload = {
            "model_name": self._model,
            "prompt": prompt,
            "negative_prompt": negative_prompt,
            "cfg_scale": 0.5,
            "mode": self._mode,
            "aspect_ratio": aspect_ratio,
            "duration": str(duration),          # "5" or "10"
            "camera_control": None,
        }
        resp = httpx.post(url, json=payload, headers=self._auth_headers(), timeout=30)
        if not resp.is_success:
            log.error("[kling] submit failed %s: %s", resp.status_code, resp.text)
        resp.raise_for_status()
        data = resp.json()

        if data.get("code") != 0:
            raise RuntimeError(f"Kling submit error: {data}")

        return data["data"]["task_id"]

    def _poll(self, task_id: str) -> str:
        """Poll until task succeeds. Returns video URL."""
        url = f"{self.BASE_URL}/v1/videos/text2video/{task_id}"
        deadline = time.time() + self._poll_timeout

        while time.time() < deadline:
            resp = httpx.get(url, headers=self._auth_headers(), timeout=30)
            resp.raise_for_status()
            data = resp.json()

            if data.get("code") != 0:
                raise RuntimeError(f"Kling poll error: {data}")

            task_status = data["data"]["task_status"]
            log.debug("[kling] %s status: %s", task_id, task_status)

            if task_status == "succeed":
                videos = data["data"]["task_result"]["videos"]
                if not videos:
                    raise RuntimeError(f"Kling task {task_id} succeeded but no videos")
                return videos[0]["url"]

            if task_status == "failed":
                reason = data["data"].get("task_status_msg", "unknown")
                raise RuntimeError(f"Kling task {task_id} failed: {reason}")

            time.sleep(self._poll_interval)

        raise TimeoutError(f"Kling task {task_id} timed out after {self._poll_timeout}s")

    def _download(self, url: str, dest: Path) -> None:
        dest.parent.mkdir(parents=True, exist_ok=True)
        with httpx.stream("GET", url, follow_redirects=True, timeout=120) as resp:
            resp.raise_for_status()
            with open(dest, "wb") as f:
                for chunk in resp.iter_bytes(chunk_size=8192):
                    f.write(chunk)
