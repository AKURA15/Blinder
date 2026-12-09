# -*- coding: utf-8 -*-
"""共享播放核心包。

桌宠（ui/pet_window.py）与阅读器（ui/reader_window.py，后续阶段）
共用同一套朗读逻辑：片段列表、待播队列、TTS 排队推进、暂停/续播、重播。

核心类 PlaybackEngine 见 playback_engine.py。
"""

__all__ = ['PlaybackEngine']


def __getattr__(name):
    if name == 'PlaybackEngine':
        from .playback_engine import PlaybackEngine
        return PlaybackEngine
    raise AttributeError(name)
