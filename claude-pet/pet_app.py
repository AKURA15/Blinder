# -*- coding: utf-8 -*-
"""桌宠前端 —— 兼容入口（shim）。

真正的实现已拆分到 ui/ 包（constants / widgets / pet_window）。
本文件仅为保持旧命令 `python pet_app.py` 和旧 import 路径可用。

新代码请直接从 ui 包导入：
    from ui import PetWindow
"""

import sys
import traceback

from ui import PetWindow  # noqa: F401


if __name__ == '__main__':
    from PyQt5.QtWidgets import QApplication

    # 全局异常钩子：捕获未处理异常，打印 traceback 而不是静默崩溃
    def _excepthook(exc_type, exc_value, exc_tb):
        print('=' * 60)
        print('[PET] UNCAUGHT EXCEPTION:')
        traceback.print_exception(exc_type, exc_value, exc_tb)
        print('=' * 60)
        sys.__excepthook__(exc_type, exc_value, exc_tb)
    sys.excepthook = _excepthook

    app = QApplication(sys.argv)
    w = PetWindow()
    w.show()
    sys.exit(app.exec_())
