"""
Script generator — produces a structured Short script via Claude API.
Supports:
  1. AI-generated scripts (default, picks a random category/topic)
  2. Custom script injection from custom_scripts/ directory

Output schema (ScriptResult):
  title          str   — YT title (zh-TW, SEO optimised)
  description    str   — YT description (with hashtags)
  tags           list  — YT tags
  segments       list  — ordered video segments
    Each segment:
      id         str   — unique segment id (s1, s2, ...)
      type       str   — hook | wrong_way | explanation | example | cta
      narration  str   — spoken text (zh-TW unless English example)
      kling_prompt str — English visual prompt for Kling text-to-video
      duration   int   — target clip duration in seconds (5 or 10)
      is_english bool  — True if narration is the English phrase being taught
"""

import json
import random
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

import httpx

from src import config_loader
from src.logger import get_logger

log = get_logger(__name__)

SegmentType = Literal["hook", "wrong_way", "explanation", "example", "cta"]


@dataclass
class Segment:
    id: str
    type: SegmentType
    narration: str
    kling_prompt: str
    duration: int
    is_english: bool = False

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "type": self.type,
            "narration": self.narration,
            "kling_prompt": self.kling_prompt,
            "duration": self.duration,
            "is_english": self.is_english,
        }

    @classmethod
    def from_dict(cls, d: dict) -> "Segment":
        return cls(**d)


@dataclass
class ScriptResult:
    title: str
    description: str
    tags: list[str]
    category: str
    topic: str
    segments: list[Segment]

    @property
    def total_duration(self) -> int:
        return sum(s.duration for s in self.segments)

    def to_dict(self) -> dict:
        return {
            "title": self.title,
            "description": self.description,
            "tags": self.tags,
            "category": self.category,
            "topic": self.topic,
            "segments": [s.to_dict() for s in self.segments],
        }

    @classmethod
    def from_dict(cls, d: dict) -> "ScriptResult":
        segments = [Segment.from_dict(s) for s in d.pop("segments")]
        return cls(**d, segments=segments)


# ── Topic banks per category ──────────────────────────────────────────────────

TOPIC_BANKS: dict[str, list[str]] = {
    "psychology": [
        "Why your brain can't tell the difference between real and imagined experiences",
        "The bystander effect — why people don't help when others are watching",
        "Why you remember the last thing in a list, not the most important",
        "The Dunning-Kruger effect — why incompetent people think they're experts",
        "Why making a decision exhausts your brain (decision fatigue)",
        "The spotlight effect — why you think everyone notices your mistakes",
        "Why rejection hurts the same brain regions as physical pain",
        "How social media is engineered to be more addictive than slot machines",
        "Why your brain creates false memories without you realizing it",
        "The anchoring bias — why the first number you hear controls your decisions",
        "Why people in cults don't know they're in one",
        "The sunk cost fallacy — why you keep watching a bad movie",
        "Why sleep deprivation makes you as impaired as being drunk",
        "How loneliness physically damages your body at the cellular level",
        "The paradox of choice — why more options make you less happy",
        "Why trauma gets stored in your body, not just your mind",
        "How your gut bacteria secretly control your mood",
        "Why humans are the only animals that delay sleep on purpose",
        "The dark triad — the 3 personality traits that predict manipulation",
        "Why we fall in love with people who are similar to our parents",
    ],
    "dark_facts": [
        "The most dangerous animal on Earth isn't what you think",
        "What happens to your body in the first 24 hours after you die",
        "The forgotten serial killer who had more victims than Ted Bundy",
        "Why the ocean is more terrifying than space",
        "The real reason solitary confinement is considered torture",
        "What scientists found when they studied near-death experiences",
        "The parasite that lives in 1 in 3 people and changes their behavior",
        "Why the Black Death was far stranger and more terrifying than taught in school",
        "The disturbing truth about what happens when humans go without sleep for 11 days",
        "The experiment that proved ordinary people can become monsters (Stanford Prison)",
        "Why certain sounds can kill you — the science of infrasound",
        "The island where the government buried something it wants you to forget",
        "What NASA found in the Mariana Trench that they won't fully explain",
        "The psychological reason why some people feel no fear",
        "How 'normal' people become radicalized — the exact psychological steps",
        "The true story of the Dyatlov Pass — what actually happened",
        "Why doctors are statistically more dangerous than guns in America",
        "The disease that makes you unable to sleep — until you die",
        "What happens to your mind when you spend 6 months alone in darkness",
        "The reason some mass graves are still being discovered in Europe today",
    ],
}


# ── Custom script loader ──────────────────────────────────────────────────────

def _load_custom_script(scripts_dir: Path) -> ScriptResult | None:
    """
    Pick an unprocessed custom script from custom_scripts/.
    Supports:
      - .json  — must match ScriptResult schema
      - .txt   — plain narration text, AI will build the rest
    Returns None if no custom scripts pending.
    """
    if not scripts_dir.exists():
        return None

    pending = sorted(scripts_dir.glob("*.json")) + sorted(scripts_dir.glob("*.txt"))
    if not pending:
        return None

    path = pending[0]
    log.info("Custom script found: %s", path.name)

    if path.suffix == ".json":
        data = json.loads(path.read_text(encoding="utf-8"))
        segments = [Segment(**s) for s in data.pop("segments")]
        return ScriptResult(**data, segments=segments)

    # .txt — return raw text for AI to wrap (handled in generate())
    return path.read_text(encoding="utf-8")


# ── AI script generation ──────────────────────────────────────────────────────

_SYSTEM_PROMPT = """\
You are a viral YouTube Shorts scriptwriter. You create dark, mind-blowing short videos
about psychology facts and disturbing/shocking real-world facts.

Your target: English-speaking global audience aged 18-35 who love mind-bending content.

Your scripts:
- Open with a shocking statement that makes people STOP scrolling (first 3 seconds are everything)
- Build tension and curiosity — make the viewer NEED to know more
- Deliver the payoff — the disturbing or mind-blowing truth
- End with a lingering thought that makes them want to share
- Tone: calm, authoritative narrator voice — like a documentary. Not sensationalist.
- Kling prompts: dark, cinematic, atmospheric — shadows, close-ups, dramatic lighting

Always respond in valid JSON matching the exact schema provided.
"""

_USER_PROMPT_TEMPLATE = """\
Create a YouTube Shorts script for this topic:

Category: {category}
Topic: {topic}

Output a JSON object with this exact schema:
{{
  "title": "Shocking English title under 60 chars. Use power words. E.g. 'The Parasite That Controls Your Mind'",
  "description": "2-3 intriguing sentences in English + hashtags: #Psychology #DarkFacts #MindBlown #Shorts #Facts",
  "tags": ["psychology", "dark facts", "mind blowing", "scary facts", "did you know", "shorts", "facts"],
  "category": "{category}",
  "topic": "{topic}",
  "segments": [
    {{
      "id": "s1",
      "type": "hook",
      "narration": "1-2 sentences MAX. Drop the most shocking element immediately. No intro, no warm-up. Fits within 5 seconds of speech. E.g. 'Right now, a parasite is living inside one third of all humans — and it's changing their behavior.'",
      "kling_prompt": "Extreme close-up of a human eye with subtle distortion, dark atmospheric background, cold blue lighting, cinematic vertical shot 9:16, photorealistic",
      "duration": 5,
      "is_english": true
    }},
    {{
      "id": "s2",
      "type": "explanation",
      "narration": "Build the story. Give context. Increase unease. 2-3 sentences. Fits within 10 seconds of speech.",
      "kling_prompt": "...",
      "duration": 10,
      "is_english": true
    }},
    {{
      "id": "s3",
      "type": "example",
      "narration": "The disturbing detail or twist that makes it real. 2-3 sentences. Fits within 10 seconds of speech.",
      "kling_prompt": "...",
      "duration": 10,
      "is_english": true
    }},
    {{
      "id": "s4",
      "type": "cta",
      "narration": "Leave them unsettled and wanting more. 1-2 sentences MAX. Fits within 5 seconds of speech. E.g. 'The scariest part? Scientists still don't know how to remove it.'",
      "kling_prompt": "...",
      "duration": 5,
      "is_english": true
    }}
  ]
}}

Rules:
- ALL narration in English only
- CRITICAL: duration MUST be exactly 5 or 10 — no other values. These map directly to Kling AI video generation costs.
- Calibrate narration length to fit the duration: ~12-15 words for 5s, ~25-30 words for 10s
- Total duration = 30 seconds (5+10+10+5)
- Each kling_prompt: dark, cinematic, atmospheric, include "vertical 9:16"
- Hook must be so shocking the viewer physically cannot scroll past
- No filler words, no "In this video..." — start with the fact
- Narrator tone: calm, slow, authoritative — like a true crime documentary
"""


def _call_llm(cfg: dict, user_prompt: str) -> str:
    """
    Call the configured LLM provider and return raw text response.
    Supports: deepseek | claude
    DeepSeek is OpenAI-compatible, so we use httpx directly (no extra SDK needed).
    """
    provider = cfg.get("llm", {}).get("provider", "deepseek")

    if provider == "deepseek":
        pcfg = cfg["deepseek"]
        resp = httpx.post(
            f"{pcfg['base_url']}/chat/completions",
            headers={
                "Authorization": f"Bearer {pcfg['api_key']}",
                "Content-Type": "application/json",
            },
            json={
                "model": pcfg["model"],
                "messages": [
                    {"role": "system", "content": _SYSTEM_PROMPT},
                    {"role": "user", "content": user_prompt},
                ],
                "max_tokens": 2048,
                "temperature": 0.8,
            },
            timeout=60,
        )
        resp.raise_for_status()
        return resp.json()["choices"][0]["message"]["content"].strip()

    if provider == "claude":
        import anthropic
        pcfg = cfg["claude"]
        client = anthropic.Anthropic(api_key=pcfg["api_key"])
        message = client.messages.create(
            model=pcfg["model"],
            max_tokens=2048,
            system=_SYSTEM_PROMPT,
            messages=[{"role": "user", "content": user_prompt}],
        )
        return message.content[0].text.strip()

    raise ValueError(f"Unknown LLM provider: {provider}. Use 'deepseek' or 'claude'.")


def generate(
    category: str | None = None,
    topic: str | None = None,
    custom_scripts_dir: str | None = None,
) -> ScriptResult:
    """
    Generate a script. Priority:
      1. Custom script file (if present in custom_scripts_dir)
      2. Specific category/topic override
      3. Random from topic banks
    """
    cfg = config_loader.load()
    log_file = cfg["paths"]["log_file"]
    log = get_logger(__name__, log_file)

    # 1. Check for custom scripts
    scripts_dir = Path(custom_scripts_dir or cfg["content"].get("custom_scripts_dir", "custom_scripts"))
    custom = _load_custom_script(scripts_dir)
    if isinstance(custom, ScriptResult):
        log.info("Using custom JSON script: %s / %s", custom.category, custom.topic)
        return custom
    raw_custom_text = custom if isinstance(custom, str) else None

    # 2. Pick category and topic
    if not category:
        enabled = cfg["content"].get("categories", list(TOPIC_BANKS.keys()))
        category = random.choice(enabled)
    if not topic:
        if raw_custom_text:
            topic = "(custom text provided)"
        else:
            topic = random.choice(TOPIC_BANKS.get(category, ["general English tip"]))

    log.info("Generating script — category: %s | topic: %s", category, topic)

    # 3. Call LLM (DeepSeek or Claude)
    user_prompt = _USER_PROMPT_TEMPLATE.format(category=category, topic=topic)
    if raw_custom_text:
        user_prompt += f"\n\nAdditional context provided by user:\n{raw_custom_text}"

    raw = _call_llm(cfg, user_prompt)
    # Strip markdown code fences if present
    if raw.startswith("```"):
        raw = raw.split("```")[1]
        if raw.startswith("json"):
            raw = raw[4:]
    raw = raw.strip()

    data = json.loads(raw)
    segments = [Segment(**s) for s in data.pop("segments")]
    result = ScriptResult(**data, segments=segments)

    log.info(
        "Script generated: '%s' | %d segments | %ds total",
        result.title,
        len(result.segments),
        result.total_duration,
    )

    # Mark custom .txt as processed (rename to .done)
    if raw_custom_text:
        txt_files = sorted(scripts_dir.glob("*.txt"))
        if txt_files:
            txt_files[0].rename(txt_files[0].with_suffix(".done"))

    return result
