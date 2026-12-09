# -*- coding: utf-8 -*-
"""安装和移除 MeguriTTS 的用户级 Agent 钩子。也可作为 Codex 钩子运行。"""

import base64
import json
import os
from pathlib import Path
import re
import shlex
import sys
from tempfile import NamedTemporaryFile
from urllib.error import URLError
from urllib.request import ProxyHandler, Request, build_opener


_ROOT = Path(__file__).resolve().parents[2]
_CLAUDE_EVENTS = {
    'MessageDisplay': 5, 'Stop': 5, 'SessionStart': 5, 'SessionEnd': 5,
    'Notification': 5, 'PreToolUse': 3, 'PostToolUse': 3, 'PostToolUseFailure': 3,
}
_TOKEN = 'meguritts-agent-reading'
_PI_MARKER = b'// Managed by MeguriTTS'


def _read(path):
    return path.read_bytes() if path.exists() else None


def _write(path, before, after):
    if _read(path) != before:
        raise OSError(f'设置同时被其他程序修改，请重试：{path}')
    if after is None:
        path.unlink()
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(after)
        if _read(path) != before:
            raise OSError(f'设置同时被其他程序修改，请重试：{path}')
        temp_path.replace(path)
    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)


def _update_json(path, before, owned, additions):
    try:
        data = json.loads(before.decode('utf-8-sig')) if before is not None else {}
        if not isinstance(data, dict) or not isinstance(data.get('hooks', {}), dict):
            raise ValueError('hooks 格式有误')
        original = data.get('hooks', {})
        hooks = {}
        for event, groups in original.items():
            if not isinstance(groups, list):
                raise ValueError(f'{event} 不是列表')
            remaining = []
            for group in groups:
                if not isinstance(group, dict) or not isinstance(group.get('hooks'), list):
                    raise ValueError(f'{event} 的钩子组格式有误')
                kept = [hook for hook in group['hooks'] if not owned(event, hook)]
                if kept == group['hooks']:
                    remaining.append(group)
                elif kept:
                    remaining.append({**group, 'hooks': kept})
            if remaining or not groups:
                hooks[event] = remaining
        for event, hook in additions.items():
            hooks.setdefault(event, []).append({'hooks': [hook]})
        if hooks == original:
            return before
        if hooks:
            data['hooks'] = hooks
        else:
            data.pop('hooks', None)
        return (json.dumps(data, ensure_ascii=False, indent=2) + '\n').encode('utf-8')
    except (ValueError, AttributeError, TypeError) as exc:
        raise ValueError(f'无法读取 {path}：{exc}') from exc


def _own_claude_hook(event, hook):
    return (
        event in _CLAUDE_EVENTS and hook.get('type') == 'http'
        and re.fullmatch(r'http://127\.0\.0\.1:\d+/hook/meguritts', hook.get('url', ''))
    )


def _old_project_hook(event, hook):
    return (
        event in _CLAUDE_EVENTS and hook.get('type') == 'http'
        and hook.get('url') == 'http://localhost:9876/hook'
    )


_FROZEN_FORWARD = (
    "# " + _TOKEN + " __PORT__\n"
    "$ErrorActionPreference = 'Stop'\n"
    "try {\n"
    "  [Console]::InputEncoding = [Text.Encoding]::UTF8\n"
    "  $p = [Console]::In.ReadToEnd() | ConvertFrom-Json\n"
    "  $t = $p.last_assistant_message\n"
    "  if ($p.hook_event_name -eq 'Stop' -and $t -is [string] -and $t.Trim()) {\n"
    "    $b = @{ hook_event_name = 'AgentReply'; content = $t } | ConvertTo-Json -Compress\n"
    "    $w = New-Object Net.WebClient\n"
    "    $w.Proxy = $null\n"
    "    $w.Headers['Content-Type'] = 'application/json; charset=utf-8'\n"
    "    [void]$w.UploadData('http://127.0.0.1:__PORT__/hook/meguritts', 'POST', "
    "[Text.Encoding]::UTF8.GetBytes($b))\n"
    "  }\n"
    "} catch {}\n"
)


def _codex_command(port):
    if getattr(sys, 'frozen', False):
        # 打包版的 exe 是窗口程序，PowerShell 既不等它结束，也传不进标准输入，
        # 所以由 PowerShell 直接把回复转发给桥接服务。
        script = _FROZEN_FORWARD.replace('__PORT__', str(port))
        payload = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        return f'powershell.exe -NoProfile -NonInteractive -EncodedCommand {payload}'
    args = [sys.executable, str(Path(__file__).resolve()), _TOKEN, str(port)]
    if os.name == 'nt':
        literals = ["'" + arg.replace("'", "''") + "'" for arg in args]
        script = (
            "[Console]::InputEncoding = [Text.Encoding]::UTF8; "
            "$OutputEncoding = [Text.UTF8Encoding]::new($false); "
            "[Console]::In.ReadToEnd() | & " + ' '.join(literals)
        )
        payload = base64.b64encode(script.encode('utf-16-le')).decode('ascii')
        return f'powershell.exe -NoProfile -NonInteractive -EncodedCommand {payload}'
    return shlex.join(args)


def _own_codex_hook(event, hook):
    if event != 'Stop' or hook.get('type') != 'command':
        return False
    command = hook.get('command', '')
    prefix = 'powershell.exe -NoProfile -NonInteractive -EncodedCommand '
    if command.startswith(prefix):
        try:
            command = base64.b64decode(command[len(prefix):], validate=True).decode('utf-16-le')
        except ValueError:
            return False
    source_pattern = r"agent_hooks\.py['\"]? ['\"]?" + _TOKEN + r"['\"]? ['\"]?\d+"
    frozen_pattern = r"^# " + _TOKEN + r" \d+$"
    return bool(re.search(f'(?m:{source_pattern}|{frozen_pattern})', command))


def configure(enabled, port):
    """合并钩子设置。若任何文件写入失败，撤回本次已完成的写入。"""
    from .app_config import set_agent_reading

    home = Path.home()
    claude = Path(os.environ.get('CLAUDE_CONFIG_DIR') or home / '.claude') / 'settings.json'
    codex = Path(os.environ.get('CODEX_HOME') or home / '.codex') / 'hooks.json'
    pi_dir = Path(os.environ.get('PI_CODING_AGENT_DIR') or home / '.pi' / 'agent')
    pi = pi_dir / 'extensions' / 'meguritts-agent-reading.js'
    legacy = _ROOT / '.claude' / 'settings.local.json'

    claude_hooks = {
        name: {'type': 'http', 'url': f'http://127.0.0.1:{port}/hook/meguritts', 'timeout': timeout}
        for name, timeout in _CLAUDE_EVENTS.items()
    } if enabled else {}
    codex_hooks = {
        'Stop': {'type': 'command', 'command': _codex_command(port), 'timeout': 5},
    } if enabled else {}
    changes = []
    for path, owned, additions in (
        (claude, _own_claude_hook, claude_hooks),
        (codex, _own_codex_hook, codex_hooks),
        (legacy, _old_project_hook, {}),
    ):
        before = _read(path)
        after = _update_json(path, before, owned, additions)
        if after != before:
            changes.append((path, before, after))

    before = _read(pi)
    if before is not None and before.splitlines()[:1] != [_PI_MARKER]:
        if enabled:
            raise ValueError(f'已有同名 Pi 扩展：{pi}')
    else:
        after = None
        if enabled:
            template = Path(__file__).with_name('pi_agent_hook.js').read_bytes()
            after = template.replace(b'__MEGURITTS_PORT__', str(port).encode('ascii'))
        if after != before:
            changes.append((pi, before, after))

    written = []
    try:
        for change in changes:
            _write(*change)
            written.append(change)
        set_agent_reading(enabled)
    except OSError as exc:
        rollback_errors = []
        for path, before, after in reversed(written):
            try:
                _write(path, after, before)
            except OSError as rollback_error:
                rollback_errors.append(str(rollback_error))
        if rollback_errors:
            raise OSError(f"{exc}\n还原设置失败：{'、'.join(rollback_errors)}") from exc
        raise


def _forward_codex_reply(port):
    """转发当前轮的最终回复。桌宠退出时钩子静默结束。"""
    try:
        payload = json.load(sys.stdin.buffer)
        text = payload.get('last_assistant_message')
        if payload.get('hook_event_name') != 'Stop' or not isinstance(text, str) or not text.strip():
            return
        body = json.dumps({'hook_event_name': 'AgentReply', 'content': text}).encode('utf-8')
        request = Request(
            f'http://127.0.0.1:{port}/hook/meguritts',
            data=body,
            headers={'Content-Type': 'application/json'},
        )
        with build_opener(ProxyHandler({})).open(request, timeout=1):
            pass
    except (URLError, OSError, ValueError, AttributeError):
        pass


if __name__ == '__main__' and len(sys.argv) == 3 and sys.argv[1] == _TOKEN:
    _forward_codex_reply(int(sys.argv[2]))
