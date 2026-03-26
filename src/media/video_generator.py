"""
Abstract base for video generation backends.
Swap Kling for any other provider by subclassing VideoGeneratorBase.
"""
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class GeneratedClip:
    segment_id: str
    local_path: Path          # downloaded mp4 path
    duration: float           # actual duration in seconds
    width: int
    height: int


class VideoGeneratorBase(ABC):
    """
    Subclass this to add a new video generation backend.
    The orchestrator only calls generate_clip() and is provider-agnostic.
    """

    @abstractmethod
    def generate_clip(
        self,
        prompt: str,
        duration: int,          # requested duration (5 or 10)
        output_path: Path,
        negative_prompt: str = "",
        aspect_ratio: str = "9:16",
    ) -> GeneratedClip:
        """
        Submit a generation request, wait for completion, download the clip.
        Raises RuntimeError on failure.
        """
        ...

    @property
    @abstractmethod
    def name(self) -> str:
        """Provider name for logging."""
        ...
