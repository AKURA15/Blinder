# -*- coding: utf-8 -*-
"""后端包：桥接服务器。

拆分自原 bridge_server.py，按职责分为：
  - state.py         宠物全局状态（status / token / 轮次）
  - text_utils.py    文本清洗、emoji 过滤、切成 ≤50 字片段（纯函数，可复用）
  - message_queue.py 消息累积、去重、片段游标
  - http_handler.py  HTTP 路由 + 各 hook 事件处理 + 服务器启动
"""

from .http_handler import start_server, HookHandler, state, queue

__all__ = ['start_server', 'HookHandler', 'state', 'queue']
