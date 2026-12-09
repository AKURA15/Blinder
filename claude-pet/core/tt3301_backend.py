# -*- coding: utf-8 -*-
"""通过 TT3301 的 OpenAI 兼容接口合成 MP3，沿用直连和浏览器 User-Agent。"""

import json
import urllib.request

_DIRECT_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))
_UA = ('Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 '
       '(KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36')


def synthesize(text, server_url, voice, speed):
    body = json.dumps({'input': text, 'voice': voice, 'speed': speed}).encode('utf-8')
    request = urllib.request.Request(
        f"{server_url.rstrip('/')}/v1/audio/speech",
        data=body,
        headers={'Content-Type': 'application/json', 'User-Agent': _UA},
        method='POST',
    )
    with _DIRECT_OPENER.open(request, timeout=30) as response:
        return response.read()
