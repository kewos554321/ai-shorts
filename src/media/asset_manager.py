"""
Asset manager — coordinates clip generation for a full script.
Calls the video generator for each segment and tracks local files.

All generated files live under tmp/{job_id}/.
After Phase 4 (backup + upload), this directory is deleted entirely.
"""

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path

from src import config_loader
from src.content.script_generator import ScriptResult
from src.logger import get_logger
from src.media.video_generator import GeneratedClip, VideoGeneratorBase

log = get_logger(__name__)


@dataclass
class JobAssets:
    job_id: str
    script: ScriptResult
    clips: list[GeneratedClip] = field(default_factory=list)
    tts_files: list[Path] = field(default_factory=list)
    final_video: Path | None = None
    youtube_video_id: str | None = None
    youtube_url: str | None = None

    @property
    def tmp_dir(self) -> Path:
        cfg = config_loader.load()
        return Path(cfg["paths"]["tmp_dir"]) / self.job_id

    @property
    def output_path(self) -> Path:
        cfg = config_loader.load()
        return Path(cfg["paths"]["output_dir"]) / f"{self.job_id}.mp4"

    def cleanup_local(self) -> None:
        """Delete all local temp and output files. Call after GDrive backup."""
        if self.tmp_dir.exists():
            shutil.rmtree(self.tmp_dir)
            log.info("Cleaned up tmp dir: %s", self.tmp_dir)
        if self.output_path.exists():
            self.output_path.unlink()
            log.info("Cleaned up output: %s", self.output_path)

    def save_state(self) -> None:
        """Persist script + job_id to tmp_dir/state.json for resume support."""
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        state = {
            "job_id": self.job_id,
            "script": self.script.to_dict(),
        }
        (self.tmp_dir / "state.json").write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    @classmethod
    def load_state(cls, job_id: str) -> "JobAssets":
        """Load a previously saved job state from tmp_dir/state.json."""
        from src.content.script_generator import ScriptResult
        cfg = config_loader.load()
        tmp_dir = Path(cfg["paths"]["tmp_dir"]) / job_id
        state_file = tmp_dir / "state.json"
        if not state_file.exists():
            raise FileNotFoundError(f"No state.json found for job {job_id} at {state_file}")
        data = json.loads(state_file.read_text(encoding="utf-8"))
        script = ScriptResult.from_dict(data["script"])
        return cls(job_id=job_id, script=script)


class AssetManager:

    def __init__(self, generator: VideoGeneratorBase):
        self._gen = generator

    # Kling only supports 5s or 10s clips
    _VALID_KLING_DURATIONS = (5, 10)

    def _kling_duration(self, seconds: int) -> int:
        """Map any duration to nearest valid Kling duration (5 or 10)."""
        return 5 if seconds <= 6 else 10

    def _generate_segment_clip(
        self,
        seg,
        out_path: Path,
        aspect: str,
        width: int,
        height: int,
    ) -> GeneratedClip:
        """
        Generate a single clip for a segment.
        If segment duration > 10s, generate multiple 10s clips and concatenate.
        The composer will then trim/loop to match TTS audio duration.
        """
        import subprocess

        kling_dur = self._kling_duration(seg.duration)
        num_clips = max(1, -(-seg.duration // 10))  # ceil division

        if num_clips == 1:
            return self._gen.generate_clip(
                prompt=seg.kling_prompt,
                duration=kling_dur,
                output_path=out_path,
                aspect_ratio=aspect,
            )

        # Generate multiple clips and concatenate
        part_paths = []
        for i in range(num_clips):
            part_path = out_path.parent / f"{out_path.stem}_part{i}.mp4"
            if not part_path.exists():
                log.info("Generating clip %s part %d/%d", seg.id, i + 1, num_clips)
                self._gen.generate_clip(
                    prompt=seg.kling_prompt,
                    duration=10,
                    output_path=part_path,
                    aspect_ratio=aspect,
                )
            part_paths.append(part_path)

        # Concatenate parts
        concat_list = out_path.parent / f"{out_path.stem}_concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.resolve()}'" for p in part_paths),
            encoding="utf-8",
        )
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", str(concat_list), "-c", "copy", str(out_path)],
            capture_output=True, check=True,
        )
        return GeneratedClip(
            segment_id=seg.id,
            local_path=out_path,
            duration=float(seg.duration),
            width=width,
            height=height,
        )

    def _concat_parts(self, seg, out_path, part_paths, width, height, subprocess) -> GeneratedClip:
        """Concatenate multi-part clips into one."""
        concat_list = out_path.parent / f"{out_path.stem}_concat.txt"
        concat_list.write_text(
            "\n".join(f"file '{p.resolve()}'" for p in part_paths),
            encoding="utf-8",
        )
        subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0",
             "-i", str(concat_list), "-c", "copy", str(out_path)],
            capture_output=True, check=True,
        )
        return GeneratedClip(
            segment_id=seg.id,
            local_path=out_path,
            duration=float(seg.duration),
            width=width,
            height=height,
        )

    def _task_id_file(self, assets: JobAssets) -> Path:
        return assets.tmp_dir / "kling_tasks.json"

    def _load_task_ids(self, assets: JobAssets) -> dict:
        f = self._task_id_file(assets)
        if f.exists():
            return json.loads(f.read_text(encoding="utf-8"))
        return {}

    def _save_task_id(self, assets: JobAssets, segment_id: str, task_id: str) -> None:
        tasks = self._load_task_ids(assets)
        tasks[segment_id] = task_id
        self._task_id_file(assets).write_text(
            json.dumps(tasks, indent=2), encoding="utf-8"
        )

    def generate_all_clips(self, assets: JobAssets) -> JobAssets:
        """
        Generate video clips for every segment in the script.
        Flow:
          1. Submit all pending Kling tasks (fast, serial)
          2. Poll + download concurrently (up to max_concurrent)
          3. Concat multi-part clips, assemble assets.clips in order
        """
        import subprocess as sp
        from concurrent.futures import ThreadPoolExecutor, as_completed

        assets.tmp_dir.mkdir(parents=True, exist_ok=True)
        cfg = config_loader.load()
        width = cfg["video"]["width"]
        height = cfg["video"]["height"]
        aspect = "9:16"
        max_concurrent = cfg["kling"].get("max_concurrent", 5)
        task_ids = self._load_task_ids(assets)

        # ── Phase A: Submit all pending tasks ────────────────────────────────
        # pending_polls: list of (label, out_path, task_id, duration)
        pending_polls = []

        for seg in assets.script.segments:
            out_path = assets.tmp_dir / f"{seg.id}.mp4"
            if out_path.exists():
                continue

            num_parts = max(1, -(-seg.duration // 10))
            saved = task_ids.get(seg.id)

            if num_parts == 1:
                if saved is None:
                    task_id = self._gen._submit(
                        prompt=seg.kling_prompt,
                        duration=self._kling_duration(seg.duration),
                        negative_prompt="",
                        aspect_ratio=aspect,
                    )
                    log.info("[kling] submitted %s: %s (%.60s...)", seg.id, task_id, seg.kling_prompt)
                    task_ids[seg.id] = task_id
                else:
                    task_id = saved
                pending_polls.append((seg.id, out_path, task_id, float(seg.duration)))
            else:
                if saved is None:
                    part_task_ids = []
                    for i in range(num_parts):
                        part_path = out_path.parent / f"{out_path.stem}_part{i}.mp4"
                        if not part_path.exists():
                            tid = self._gen._submit(
                                prompt=seg.kling_prompt,
                                duration=10,
                                negative_prompt="",
                                aspect_ratio=aspect,
                            )
                            log.info("[kling] submitted %s part%d: %s", seg.id, i, tid)
                            part_task_ids.append(tid)
                        else:
                            part_task_ids.append(None)
                    task_ids[seg.id] = part_task_ids
                else:
                    part_task_ids = saved

                for i, tid in enumerate(part_task_ids):
                    part_path = out_path.parent / f"{out_path.stem}_part{i}.mp4"
                    if not part_path.exists() and tid is not None:
                        pending_polls.append((f"{seg.id}_part{i}", part_path, tid, 10.0))

        # Persist all task_ids in one write
        self._task_id_file(assets).write_text(json.dumps(task_ids, indent=2), encoding="utf-8")

        # ── Phase B: Concurrent poll + download ───────────────────────────────
        def _poll_one(item):
            label, path, task_id, dur = item
            log.info("[kling] polling %s (%s)", label, task_id)
            self._gen.resume_clip(
                task_id=task_id,
                output_path=path,
                duration=dur,
                segment_id=label,
            )
            log.info("[kling] downloaded: %s", path.name)

        if pending_polls:
            with ThreadPoolExecutor(max_workers=max_concurrent) as ex:
                futures = {ex.submit(_poll_one, item): item for item in pending_polls}
                for fut in as_completed(futures):
                    fut.result()  # re-raise any exception

        # ── Phase C: Assemble clips in segment order ──────────────────────────
        for seg in assets.script.segments:
            out_path = assets.tmp_dir / f"{seg.id}.mp4"
            num_parts = max(1, -(-seg.duration // 10))

            if not out_path.exists() and num_parts > 1:
                part_paths = [
                    out_path.parent / f"{out_path.stem}_part{i}.mp4"
                    for i in range(num_parts)
                ]
                self._concat_parts(seg, out_path, part_paths, width, height, sp)

            assets.clips.append(GeneratedClip(
                segment_id=seg.id,
                local_path=out_path,
                duration=float(seg.duration),
                width=width,
                height=height,
            ))
            log.info("Clip ready: %s (%.1fs)", out_path.name, float(seg.duration))

        log.info("All clips generated: %d for job %s", len(assets.clips), assets.job_id)
        return assets
