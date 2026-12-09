# -*- coding: utf-8 -*-
"""前端包：PyQt5 透明桌宠界面。

拆分自原 pet_app.py，按职责分为：
  - constants.py   界面常量（尺寸 / 颜色 / 动画间隔 / 端口）
  - widgets.py     6 个界面控件（气泡 / 设置按钮 / 信息浮层 / 容器 / 老鼠标签）
  - pet_window.py  主窗口 PetWindow（核心交互逻辑）
"""

from .pet_window import PetWindow
from .reader_window import ReaderWindow

__all__ = ['PetWindow', 'ReaderWindow']
