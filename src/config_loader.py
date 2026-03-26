"""
Loads config.yaml and exposes typed accessors.
API keys can be overridden by environment variables for security.
Also loads .env file if present (python-dotenv).
"""
import os
from pathlib import Path

import yaml

try:
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent.parent / ".env")
except ImportError:
    pass  # dotenv optional, plain env vars still work


_config: dict | None = None
_CONFIG_FILE = Path(__file__).parent.parent / "config.yaml"


def load(path: str | Path | None = None) -> dict:
    global _config
    if _config is not None:
        return _config
    cfg_path = Path(path) if path else _CONFIG_FILE
    with open(cfg_path, encoding="utf-8") as f:
        _config = yaml.safe_load(f)
    _apply_env_overrides(_config)
    return _config


def _apply_env_overrides(cfg: dict) -> None:
    """Environment variables take precedence over config.yaml values."""
    _set_if_env(cfg, ["deepseek", "api_key"],          "DEEPSEEK_API_KEY")
    _set_if_env(cfg, ["claude", "api_key"],             "ANTHROPIC_API_KEY")
    _set_if_env(cfg, ["kling", "api_key"],              "KLING_API_KEY")
    _set_if_env(cfg, ["kling", "api_secret"],           "KLING_API_SECRET")
    _set_if_env(cfg, ["tts", "elevenlabs", "api_key"],  "ELEVENLABS_API_KEY")


def _set_if_env(cfg: dict, keys: list[str], env_var: str) -> None:
    val = os.environ.get(env_var)
    if not val:
        return
    node = cfg
    for k in keys[:-1]:
        node = node.setdefault(k, {})
    node[keys[-1]] = val


def get(path: str, default=None):
    """Dot-notation accessor. e.g. get('kling.model')"""
    cfg = load()
    parts = path.split(".")
    node = cfg
    for p in parts:
        if not isinstance(node, dict) or p not in node:
            return default
        node = node[p]
    return node
