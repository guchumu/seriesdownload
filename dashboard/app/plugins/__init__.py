from __future__ import annotations

from .atresplayer import AtresplayerPlugin
from .dashdrm import DashDrmPlugin
from .base import BasePlugin, EpisodeInfo, PluginError, SeriesInfo
from .tvmaze import TvmazePlugin
from .ytdlp import YtdlpPlugin

_CLASSES = {
    "atresplayer": AtresplayerPlugin,
    "dashdrm": DashDrmPlugin,
    "ytdlp": YtdlpPlugin,
    "tvmaze": TvmazePlugin,
}

__all__ = ["get", "BasePlugin", "EpisodeInfo", "PluginError", "SeriesInfo"]


def get(platform: dict) -> BasePlugin:
    cls = _CLASSES.get(platform.get("plugin") or "")
    if not cls:
        raise PluginError(f"Plugin desconocido: {platform.get('plugin')}")
    return cls(platform)
