# -*- coding: utf-8 -*-
"""桥接服务器 —— 兼容入口（shim）。

真正的实现已拆分到 server/ 包（state / text_utils / message_queue / http_handler）。
本文件仅为保持旧命令 `python bridge_server.py` 和旧 import 路径可用。

新代码请直接从 server 包导入：
    from server import start_server
"""

from server import start_server, HookHandler, state, queue  # noqa: F401

if __name__ == '__main__':
    import os
    port = int(os.environ.get('PET_PORT', 9876))
    start_server(port)
