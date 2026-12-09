# -*- coding: utf-8 -*-
"""宠物全局状态。

被前端通过 GET /state 轮询。维护当前动作状态、token 用量、轮次、模型等。
拆分自原 bridge_server.py 的 PetState 类，逻辑未改动。
"""

import time


class PetState:
    """宠物全局状态，会被前端轮询"""

    def __init__(self):
        self.reset()

    def reset(self):
        self.status = "idle"          # idle | thinking | reading | writing | running | speaking
        self.action_text = "等待指令..."
        self.tool_name = None
        self.tool_detail = None
        self.model = None
        self.session_id = None
        self.turn = 0
        self.tokens = {"input": 0, "output": 0}
        self.session_started_at = None
        self.last_updated = time.time()

    def to_dict(self):
        return {
            "status": self.status,
            "action_text": self.action_text,
            "tool_name": self.tool_name,
            "tool_detail": self.tool_detail,
            "model": self.model,
            "session_id": self.session_id,
            "turn": self.turn,
            "tokens": self.tokens,
            "session_started_at": self.session_started_at,
            "last_updated": self.last_updated,
        }
