# -*- coding: utf-8 -*-
"""HTTP 请求处理器 + 服务器启动。

拆分自原 bridge_server.py 的 HookHandler 类与 start_server()，逻辑未改动。
依赖 state.py / message_queue.py / text_utils.py 中的全局单例与工具函数。

接收 Agent 钩子的 HTTP 事件，维护宠物状态和消息队列，
提供状态查询和消息获取接口给前端窗口。

启动方式：python bridge_server.py（项目根目录的兼容入口）
默认端口：9876（可通过环境变量 PET_PORT 修改）
"""

import json
import time
import logging
from http.server import HTTPServer, BaseHTTPRequestHandler
from threading import Lock
from urllib.parse import urlparse, parse_qs

from core import agent_hooks
from core.app_config import get_agent_reading
from .state import PetState
from .message_queue import MessageQueue
from .text_utils import looks_like_metadata

# ── 日志 ──────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format='%(asctime)s [%(levelname)s] %(message)s',
    datefmt='%H:%M:%S'
)
log = logging.getLogger(__name__)


# 全局单例
state = PetState()
queue = MessageQueue()
_agent_reading = get_agent_reading()
_agent_lock = Lock()

start_time = time.time()


def configure_agent_reading(enabled, port):
    global _agent_reading
    with _agent_lock:
        agent_hooks.configure(enabled, port)
        if enabled != _agent_reading:
            queue.clear()
            state.reset()
            _agent_reading = enabled


class HookHandler(BaseHTTPRequestHandler):
    """处理来自 Agent 钩子的 HTTP 请求和前端轮询。"""

    # 不打印每次请求的日志（太吵了）
    def log_message(self, format, *args):
        pass

    # ── 路由分发 ────────────────────────────────────

    def do_POST(self):
        """接收 Agent 钩子事件。"""
        path = urlparse(self.path).path

        if path in ('/hook', '/hook/meguritts'):
            with _agent_lock:
                self._handle_hook()
        else:
            self._send_json({"error": "not found"}, 404)

    def do_GET(self):
        """前端轮询接口"""
        with _agent_lock:
            self._handle_get()

    def _handle_get(self):
        path = urlparse(self.path).path
        query = parse_qs(urlparse(self.path).query)

        if path == '/state':
            self._handle_get_state()
        elif path == '/messages':
            self._handle_get_messages(query)
        elif path == '/tts-queue':
            self._handle_get_tts_queue()
        elif path == '/segments':
            self._handle_get_segments(query)
        elif path == '/health':
            self._send_json({"ok": True, "uptime": time.time() - start_time})
        else:
            self._send_json({"error": "not found"}, 404)

    # ── POST /hook ─────────────────────────────────

    def _handle_hook(self):
        try:
            content_length = int(self.headers.get('Content-Length', 0))
            body = self.rfile.read(content_length)
            event = json.loads(body)
            if not isinstance(event, dict):
                raise ValueError('事件必须是 JSON 对象')
        except Exception as e:
            log.error(f"无法解析 hook 请求: {e}")
            self._send_json({"error": str(e)}, 400)
            return

        if not _agent_reading:
            self._send_json({})
            return

        event_name = event.get('hook_event_name', 'unknown')
        log.info(f"收到事件: {event_name}")

        # 调试：把完整事件打印到控制台（方便了解字段结构）
        if event_name not in ('MessageDisplay',):
            log.debug(f"  完整事件: {json.dumps(event, ensure_ascii=False, indent=2)[:500]}")

        try:
            if event_name == 'MessageDisplay':
                self._on_message_display(event)
            elif event_name == 'AgentReply':
                queue.mark_turn_complete(('agent_reply',), fallback=event.get('content'))
            elif event_name == 'PreToolUse':
                self._on_pre_tool(event)
            elif event_name == 'PostToolUse':
                self._on_post_tool(event)
            elif event_name == 'PostToolUseFailure':
                self._on_tool_failure(event)
            elif event_name == 'Stop':
                self._on_stop(event)
            elif event_name == 'Notification':
                self._on_notification(event)
            elif event_name == 'SessionStart':
                self._on_session_start(event)
            elif event_name == 'SessionEnd':
                self._on_session_end(event)
            elif event_name == 'SubagentStart':
                self._on_subagent_start(event)
            elif event_name == 'SubagentStop':
                self._on_subagent_stop(event)
            else:
                log.debug(f"  未处理的事件类型: {event_name}")
        except Exception as e:
            log.error(f"处理事件 {event_name} 时出错: {e}")

        # 总是返回 200，不阻塞 CC
        self._send_json({"received": True})

    # ── 事件处理方法 ───────────────────────────────

    def _on_message_display(self, event):
        """
        MessageDisplay: CC 的回复文字正在显示时触发（流式）。
        这是捕获回复文本的核心 hook。
        """
        # 已知的元数据字段（不是消息文本）
        META_KEYS = {
            'hook_event_name', 'session_id', 'transcript_path', 'cwd',
            'permission_mode', 'effort', 'stop_hook_active', 'source',
            'model', 'tool_name', 'tool_input', 'notification_type',
            'agent_type', 'exit_reason', 'hook_specific_output',
        }

        text = ''

        # 第一步：尝试已知的文本字段名
        for field in ('content', 'text', 'message', 'display_content',
                      'delta', 'delta_text', 'stream_text', 'chunk'):
            val = event.get(field)
            if isinstance(val, str) and len(val) > 0:
                text = val
                break

        # 第二步：如果还没找到，在所有字符串字段中找最长且非元数据的
        if not text:
            candidates = []
            for k, v in event.items():
                if k in META_KEYS:
                    continue
                if isinstance(v, str) and len(v) > 1 and not looks_like_metadata(v):
                    candidates.append((len(v), k, v))
                elif isinstance(v, dict):
                    # 递归一层查找嵌套文本
                    for dk, dv in v.items():
                        if isinstance(dv, str) and len(dv) > 20 and not looks_like_metadata(dv):
                            candidates.append((len(dv), f'{k}.{dk}', dv))

            if candidates:
                candidates.sort(reverse=True)
                _, field_name, text = candidates[0]
                log.info(f"  [DETECT] MessageDisplay text field={field_name}, len={len(text)}")
            else:
                # 彻底没找到：打印所有字段帮助调试
                log.info(f"  [MISS] MessageDisplay no text found, fields: {list(event.keys())}")
                for k, v in event.items():
                    if isinstance(v, str):
                        log.info(f"     [{k}] = {v[:150]}")
                    elif isinstance(v, dict):
                        log.info(f"     [{k}] (dict): {json.dumps(v, ensure_ascii=False)[:200]}")
                    else:
                        log.info(f"     [{k}] ({type(v).__name__}): {str(v)[:150]}")
                return

        # 过滤元数据
        if looks_like_metadata(text):
            log.info(f"  [SKIP] skip metadata: {text[:80]}")
            return

        # 交给消息队列
        if text and text.strip():
            changed = queue.feed_display_text(text, event.get('session_id'))
            if changed:
                state.status = "speaking"
                state.action_text = "正在回复..."
                state.last_updated = time.time()

    def _on_pre_tool(self, event):
        """PreToolUse: 工具调用前"""
        tool_name = event.get('tool_name', '')
        tool_input = event.get('tool_input', {})

        state.tool_name = tool_name

        # 根据工具类型设置状态
        if tool_name in ('Read', 'Grep', 'Glob'):
            state.status = "reading"
            file_path = tool_input.get('file_path', '') if isinstance(tool_input, dict) else ''
            if file_path:
                fname = file_path.split('/')[-1].split('\\')[-1]
                state.action_text = f"📖 读取 {fname}"
                state.tool_detail = file_path
            else:
                state.action_text = f"🔍 搜索中..."
        elif tool_name in ('Write', 'Edit'):
            state.status = "writing"
            file_path = tool_input.get('file_path', '') if isinstance(tool_input, dict) else ''
            if file_path:
                fname = file_path.split('/')[-1].split('\\')[-1]
                state.action_text = f"✏️ 编辑 {fname}"
                state.tool_detail = file_path
            else:
                state.action_text = "✏️ 写入文件..."
        elif tool_name == 'Bash':
            state.status = "running"
            command = tool_input.get('command', '') if isinstance(tool_input, dict) else str(tool_input)
            short_cmd = command[:60] + ('...' if len(command) > 60 else '')
            state.action_text = f"⚡ {short_cmd}"
            state.tool_detail = command
        elif tool_name == 'Task':
            state.status = "thinking"
            state.action_text = "🤔 规划任务..."
        elif tool_name == 'Agent':
            state.status = "thinking"
            state.action_text = "🤖 启动子 Agent..."
        elif tool_name and tool_name.startswith('mcp__'):
            state.status = "running"
            mcp_name = tool_name.replace('mcp__', '')
            state.action_text = f"🔌 MCP: {mcp_name}"
        else:
            state.status = "thinking"
            state.action_text = f"🛠️ {tool_name}..." if tool_name else "思考中..."

        state.last_updated = time.time()

    def _on_post_tool(self, event):
        """PostToolUse: 工具调用成功"""
        state.last_updated = time.time()
        # 如果当前不在 speaking 状态，恢复为 idle
        if state.status != "speaking":
            state.status = "idle"
            state.action_text = "处理完成"

    def _on_tool_failure(self, event):
        """PostToolUseFailure: 工具调用失败"""
        state.status = "idle"
        state.action_text = "⚠️ 操作失败，正在重试..."
        state.last_updated = time.time()

    def _on_stop(self, event):
        """Stop: CC 完成一轮回复"""
        # 标记当前消息为完整
        queue.mark_turn_complete(event.get('session_id'), event.get('last_assistant_message'))

        # 更新 token 用量
        usage = event.get('usage', {})
        if usage:
            state.tokens["input"] += usage.get('input_tokens', 0)
            state.tokens["output"] += usage.get('output_tokens', 0)

        # 更新轮次
        state.turn += 1

        # 更新模型信息
        model_info = event.get('model', {})
        if isinstance(model_info, dict):
            state.model = model_info.get('display_name') or model_info.get('id', state.model)
        elif isinstance(model_info, str):
            state.model = model_info

        state.status = "idle"
        state.action_text = "✅ 等待指令..."
        state.last_updated = time.time()
        log.info(f"  第 {state.turn} 轮完成, tokens: {state.tokens}")

    def _on_notification(self, event):
        """Notification: CC 发出通知"""
        notif_type = event.get('notification_type', '')
        message = event.get('message', '')
        log.info(f"  通知 [{notif_type}]: {message}")
        # 通知不改变状态，但更新动作文字
        if message:
            state.action_text = f"🔔 {message[:80]}"
            state.last_updated = time.time()

    def _on_session_start(self, event):
        """SessionStart: 会话开始"""
        state.reset()
        state.session_id = event.get('session_id', '')
        state.session_started_at = time.time()

        model_info = event.get('model', {})
        if isinstance(model_info, dict):
            state.model = model_info.get('display_name') or model_info.get('id', '')
        elif isinstance(model_info, str):
            state.model = model_info

        state.action_text = "🚀 会话开始..."
        log.info(f"  会话开始: {state.session_id}, 模型: {state.model}")

    def _on_session_end(self, event):
        """SessionEnd: 会话结束"""
        queue.mark_turn_complete(event.get('session_id'))
        state.status = "idle"
        state.action_text = "👋 会话结束"
        state.last_updated = time.time()
        log.info(f"  会话结束")

    def _on_subagent_start(self, event):
        """SubagentStart: 子 Agent 启动"""
        agent_type = event.get('agent_type', 'unknown')
        state.action_text = f"🤖 子Agent: {agent_type}"
        state.last_updated = time.time()

    def _on_subagent_stop(self, event):
        """SubagentStop: 子 Agent 完成"""
        state.last_updated = time.time()

    # ── GET /state ─────────────────────────────────

    def _handle_get_state(self):
        self._send_json(state.to_dict())

    # ── GET /messages?since=<id> ────────────────────

    def _handle_get_messages(self, query):
        since_id = query.get('since', [None])[0]
        messages = queue.get_new_messages(since_id)
        self._send_json({
            "messages": [m.to_dict() for m in messages],
            "count": len(messages),
        })

    # ── GET /tts-queue ──────────────────────────────

    def _handle_get_tts_queue(self):
        """返回立即可朗读的 TTS 文本块（实时的）"""
        chunks = queue.get_new_tts_chunks()
        self._send_json({
            "chunks": chunks,
            "count": len(chunks),
        })

    # ── GET /segments?since=<seq> ────────────────────

    def _handle_get_segments(self, query):
        """返回新的对话框片段（≤50字，有序号），前端按序显示+朗读"""
        since = query.get('since', [None])[0]
        if since is not None:
            try:
                since = int(since)
            except (ValueError, TypeError):
                since = None
        records = {}
        segments = queue.get_new_segments(since, records)
        rec = queue.get_current_record()
        self._send_json({
            "segments": segments,
            "count": len(segments),
            "records": records,
            # 原文（含 markdown 格式）随片段一起下发，供阅读器富文本渲染。
            # 桌宠不读这个字段，向后兼容。后端切句逻辑不变。
            "display_md": queue.get_current_display(),
            # 当前记录元信息（record_id/source）：流式中途即使本轮没新句子
            # （只有原文在增长），前端也能据此定位「正在产出的是哪条记录」。
            "record_id": rec["record_id"],
            "source": rec["source"],
        })

    # ── 工具方法 ───────────────────────────────────

    def _send_json(self, data, code=200):
        body = json.dumps(data, ensure_ascii=False).encode('utf-8')
        self.send_response(code)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Content-Length', len(body))
        self.send_header('Access-Control-Allow-Origin', '*')
        self.end_headers()
        self.wfile.write(body)

    def do_OPTIONS(self):
        """处理 CORS 预检请求"""
        self.send_response(200)
        self.send_header('Access-Control-Allow-Origin', '*')
        self.send_header('Access-Control-Allow-Methods', 'GET, POST, OPTIONS')
        self.send_header('Access-Control-Allow-Headers', 'Content-Type')
        self.end_headers()


# ╔══════════════════════════════════════════════════════╗
# ║              服务器启动                               ║
# ╚══════════════════════════════════════════════════════╝

def start_server(port=9876):
    """启动 HTTP 服务器（在后台线程中运行）"""
    server = HTTPServer(('127.0.0.1', port), HookHandler)
    log.info(f"MeguriTTS 桥接服务已启动：http://localhost:{port}")
    log.info(f"   - 状态查询: GET  http://localhost:{port}/state")
    log.info(f"   - 消息获取: GET  http://localhost:{port}/messages")
    log.info(f"   - TTS 队列: GET  http://localhost:{port}/tts-queue")
    log.info(f"   - Hook 入口: POST http://localhost:{port}/hook")
    log.info(f"   - 健康检查: GET  http://localhost:{port}/health")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        log.info("服务器已关闭")
