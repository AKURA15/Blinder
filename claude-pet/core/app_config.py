# -*- coding: utf-8 -*-
"""应用配置读写（极简单键值持久化）。

存 TTS 引擎、音色与 Agent 朗读偏好，存到
%LOCALAPPDATA%\\MeguriTTS\\config.json。

★ 为什么照抄 message_queue.py 的 seq_counter 模式而不是用 QSettings：
  项目统一用「本地 AppData 目录 + JSON + os.replace 原子写」这套（seq_counter.json /
  records.json 都是），不在云同步盘（避开 OneDrive 冲突副本）。QSettings 会往
  注册表/别处写，与项目风格不一致，故不用。
"""

import os
import json
import sys

DEFAULT_ENGINE = 'edge'
TTS_ENGINE_NAMES = {
    'edge': 'Edge 免费语音',
    'gpt_sovits': 'GPT-SoVITS',
    'tt3301': '在线 Edge-TTS 服务',
    'custom_url': '自定义网址',
}
DEFAULT_TTS_SETTINGS = {
    'tts_engine': DEFAULT_ENGINE,
    'gpt_sovits_url': 'http://127.0.0.1:5000/tts',
    'gpt_sovits_character': '',
    'gpt_sovits_speed': 1.1,
    'tt3301_url': '',
    'tt3301_voice': 'zh-CN-XiaoxiaoNeural',
    'tt3301_speed': 1.0,
    'custom_url_template': '',
}
DEFAULT_TT3301_VOICE = DEFAULT_TTS_SETTINGS['tt3301_voice']
DEFAULT_TT3301_SPEED = DEFAULT_TTS_SETTINGS['tt3301_speed']
EDGE_VOICES = (
    ("晓晓 · 女 · 温暖", "zh-CN-XiaoxiaoNeural"),
    ("晓伊 · 女 · 童声", "zh-CN-XiaoyiNeural"),
    ("云健 · 男 · 沉稳", "zh-CN-YunjianNeural"),
    ("云希 · 男 · 阳光", "zh-CN-YunxiNeural"),
    ("云夏 · 男 · 少年", "zh-CN-YunxiaNeural"),
    ("云扬 · 男 · 专业", "zh-CN-YunyangNeural"),
    ("晓北 · 女 · 辽宁话", "zh-CN-liaoning-XiaobeiNeural"),
    ("晓妮 · 女 · 陕西话", "zh-CN-shaanxi-XiaoniNeural"),
)
TT3301_EXTRA_VOICES = {
    "zh-CN-XiaochenNeural": "晓辰 · 女 · 随性",
    "zh-CN-XiaohanNeural": "晓涵 · 女 · 亲切",
    "zh-CN-XiaomengNeural": "晓梦 · 女 · 温柔",
    "zh-CN-XiaomoNeural": "晓墨 · 女 · 甜美",
    "zh-CN-XiaoqiuNeural": "晓秋 · 女 · 知性",
    "zh-CN-XiaoruiNeural": "晓睿 · 女 · 成熟",
    "zh-CN-XiaoshuangNeural": "晓双 · 女 · 童声",
    "zh-CN-XiaoxuanNeural": "晓萱 · 女 · 干练",
    "zh-CN-XiaoyanNeural": "晓颜 · 女 · 柔和",
    "zh-CN-XiaoyouNeural": "晓悠 · 女 · 童声",
    "zh-CN-XiaozhenNeural": "晓甄 · 女 · 端庄",
    "zh-CN-YunfengNeural": "云枫 · 男 · 磁性",
    "zh-CN-YunhaoNeural": "云皓 · 男 · 温和",
    "zh-CN-YunjieNeural": "云杰 · 男 · 叙事",
    "zh-CN-YunyeNeural": "云野 · 男 · 洒脱",
    "zh-CN-YunzeNeural": "云泽 · 男 · 旁白",
}
DEFAULT_GLASS_TRANSPARENCY = 70
DEFAULT_GLASS_BLUR = 100
DEFAULT_BUBBLE_APPEARANCE = ('liquid', 100, 17, True)


def _config_path():
    """配置文件路径：%LOCALAPPDATA%\\MeguriTTS\\config.json。
    取不到 LOCALAPPDATA（极端情况）退回用户主目录。"""
    base = os.environ.get('LOCALAPPDATA') or os.path.expanduser('~')
    return os.path.join(base, 'MeguriTTS', 'config.json')


def _load():
    """读整个配置 dict；文件不存在/损坏则返回空 dict。"""
    try:
        with open(_config_path(), 'r', encoding='utf-8') as f:
            data = json.load(f)
            return data if isinstance(data, dict) else {}
    except (FileNotFoundError, json.JSONDecodeError, ValueError, TypeError):
        return {}


def _save(data, *, strict=False):
    """把配置 dict 存盘（原子替换，防写一半损坏）。"""
    try:
        path = _config_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        tmp = path + '.tmp'
        with open(tmp, 'w', encoding='utf-8') as f:
            json.dump(data, f, ensure_ascii=False)
        os.replace(tmp, path)
    except OSError as e:
        if strict:
            raise
        print(f'[CONFIG] save failed: {e}')


def get_agent_reading():
    """全局钩子由用户在设置里开启。"""
    return _load().get('agent_reading') is True


def set_agent_reading(enabled):
    data = _load()
    data['agent_reading'] = enabled
    _save(data, strict=True)


def get_engine():
    return get_tts_settings()['tts_engine']


def edge_voice(voice):
    return DEFAULT_TT3301_VOICE if voice in TT3301_EXTRA_VOICES else voice


def get_tts_settings():
    """读取 TTS 配置。Edge 和 TT3301 共用原有的音色及语速键。"""
    settings = DEFAULT_TTS_SETTINGS.copy()
    saved = _load()
    for key, default in DEFAULT_TTS_SETTINGS.items():
        value = saved.get(key)
        if isinstance(default, str):
            if isinstance(value, str):
                settings[key] = value
        elif type(value) in (int, float) and 0 < value <= sys.float_info.max:
            settings[key] = float(value)
    if settings['tts_engine'] not in TTS_ENGINE_NAMES:
        settings['tts_engine'] = DEFAULT_ENGINE
    if not 0.5 <= settings['tt3301_speed'] <= 2.0:
        settings['tt3301_speed'] = DEFAULT_TTS_SETTINGS['tt3301_speed']
    return settings


def set_tts_settings(settings):
    config = _load()
    config.update(settings)
    _save(config, strict=True)


def set_engine(name):
    settings = get_tts_settings()
    settings['tts_engine'] = name
    set_tts_settings(settings)


def get_tt3301_voice():
    return get_tts_settings()['tt3301_voice']


def set_tt3301_voice(voice):
    settings = get_tts_settings()
    settings['tt3301_voice'] = voice
    set_tts_settings(settings)


def get_tt3301_speed():
    return get_tts_settings()['tt3301_speed']


def set_tt3301_speed(speed):
    settings = get_tts_settings()
    settings['tt3301_speed'] = float(speed)
    set_tts_settings(settings)


def get_reader_glass():
    config = _load()
    values = []
    for key, default in (('glass_transparency', DEFAULT_GLASS_TRANSPARENCY),
                         ('glass_blur', DEFAULT_GLASS_BLUR)):
        value = config.get(key, default)
        values.append(max(0, min(100, value)) if type(value) is int else default)
    return tuple(values)


def get_reader_settings():
    settings = _load().get('reader_settings')
    return settings if isinstance(settings, dict) else {}


def set_reader_settings(settings):
    config = _load()
    config['reader_settings'] = settings
    _save(config)


def get_bubble_appearance():
    config = _load()
    default_style, default_scale, default_font, default_history_scroll = DEFAULT_BUBBLE_APPEARANCE
    style = config.get('bubble_frontend')
    scale = config.get('bubble_scale')
    font_size = config.get('bubble_font_size')
    return (
        style if style in ('liquid', 'classic') else default_style,
        max(70, min(150, scale)) if type(scale) is int else default_scale,
        max(12, min(32, font_size)) if type(font_size) is int else default_font,
        config.get('bubble_history_scroll', default_history_scroll) is True,
    )


def set_bubble_appearance(style, scale, font_size, history_scroll):
    config = _load()
    config.update(bubble_frontend=style, bubble_scale=scale,
                  bubble_font_size=font_size, bubble_history_scroll=history_scroll)
    _save(config)


def get_ocr_settings():
    defaults = {
        'engine': 'google', 'source': 'auto', 'target': 'zh-CN',
        'deepl_key': '', 'azure_key': '', 'azure_region': '',
    }
    saved = _load().get('ocr')
    if isinstance(saved, dict):
        for key in defaults:
            if isinstance(saved.get(key), str):
                defaults[key] = saved[key]
    return defaults


def set_ocr_settings(settings):
    config = _load()
    config['ocr'] = settings
    _save(config, strict=True)
