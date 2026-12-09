# -*- coding: utf-8 -*-
"""前端界面常量。

所有界面尺寸、颜色、动画间隔、端口配置集中在此。
★ 以后要调整桌宠外观（窗口大小、气泡宽度、动画速度等），改这里即可。
拆分自原 pet_app.py 顶部常量区。
"""

import os

# ── 路径 ──────────────────────────────────────────────
# 本文件位于 claude-pet/ui/，资源在 claude-pet/assets/，需往上一层
_UI_DIR = os.path.dirname(os.path.abspath(__file__))
PKG_DIR = os.path.dirname(_UI_DIR)              # claude-pet/

# ── 窗口尺寸 ──────────────────────────────────────────
FRAME_SIZE = 180        # 老鼠显示尺寸（宽=高）
WINDOW_W = 320
WINDOW_H = 620          # 加高：老鼠在底部，上方留白用于堆叠历史面板（透明不可见）
BUBBLE_W = 260
BUBBLE_MAX_CHARS = 50

# ── 轮询 / 动画间隔（ms）──────────────────────────────
POLL_INTERVAL = 400     # 轮询后端间隔
TYPEWRITER_MS = 50      # 打字机每字间隔

# ── 历史面板（悬停展开）相关 ──────────────────────────
PANEL_GAP = 8           # 堆叠气泡之间的竖向间距
HOVER_GRACE_MS = 180    # 光标在 老鼠↔面板 间移动时的宽限期，防误收回

# ── 后端地址 ──────────────────────────────────────────
_PORT = int(os.environ.get('PET_PORT', 9876))
# ⚠️ 必须写 127.0.0.1，不能写 localhost：Windows 解析 localhost 先给 IPv6 的 ::1，
#   而后端只监听 IPv4 的 127.0.0.1 → 每次请求都先连 ::1 失败、等约 2 秒再退回 IPv4。
#   轮询在主线程里跑，于是整个界面（gif/拖动/朗读衔接）都跟着卡（2026-09-29 踩过）。
SERVER = f'http://127.0.0.1:{_PORT}'

# ── 阅读器窗口（第四阶段，仿 macOS「图书」App）──────────
READER_W = 900          # 默认窗口宽
READER_H = 640          # 默认窗口高
READER_MIN_W = 480      # 最小宽（不让缩成一个点）
READER_MIN_H = 360      # 最小高
READER_BOTTOM_H = 40    # 底部页码栏高度
READER_PAGE_MARGIN = 72 # 书页正文左右留白
READER_PAGE_MARGIN_TOP = 36  # 书页正文上下留白

# 单页强制阈值：窗口宽 < 屏幕宽 * 该比例时强制单页
READER_SINGLE_PAGE_RATIO = 0.70

# 文字主题（背景色, 正文色, 标题/页码淡色, 高亮背景色）
# 高亮背景 = 正在朗读的句子底色
READER_THEMES = {
    'original': {'bg': (255, 255, 255), 'text': (31, 31, 32),
                 'faint': (104, 104, 110), 'hl': (255, 228, 154)},
    'paper': {'bg': (234, 232, 235), 'text': (40, 38, 44),
              'faint': (105, 101, 112), 'hl': (243, 214, 151)},
    'bold': {'bg': (255, 255, 255), 'text': (20, 20, 22),
             'faint': (97, 97, 104), 'hl': (255, 228, 154), 'weight': 700},
    'calm': {'bg': (239, 221, 190), 'text': (58, 44, 28),
             'faint': (117, 93, 65), 'hl': (251, 200, 115)},
    'light': {
        'bg': (250, 247, 235),     # 米黄（仿图书默认）
        'text': (40, 38, 34),
        'faint': (160, 155, 145),
        'hl': (255, 226, 150),     # 朗读高亮：暖黄
    },
    'dark': {
        'bg': (32, 32, 34),
        'text': (220, 218, 212),
        'faint': (120, 118, 112),
        'hl': (90, 80, 40),
    },
    'yellow': {                    # 高对比：黄底黑字
        'bg': (250, 232, 150),
        'text': (20, 20, 20),
        'faint': (130, 120, 70),
        'hl': (255, 200, 80),
    },
    'blue': {                      # 高对比：蓝底白字
        'bg': (30, 50, 90),
        'text': (245, 245, 250),
        'faint': (150, 165, 195),
        'hl': (70, 100, 160),
    },
}
READER_DEFAULT_THEME = 'light'
READER_FONT_SIZE = 22          # 正文字号（pt），可在文字设置面板调
READER_FONT_FAMILY = 'Microsoft YaHei'

# ── 书页排版（PageView 逐句排版用）──────────────────────
READER_LINE_SPACING = 1.6      # 行距系数（× 字体 lineSpacing）
READER_COLUMN_GAP = 48         # 双页时左右两栏中缝宽
READER_PARA_INDENT = 2         # 句首缩进字数（× 一个汉字宽）
