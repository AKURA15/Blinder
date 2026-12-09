"""只供屏幕 OCR 流程使用的翻译服务。"""

import json
from html import unescape
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


ENGINES = {
    'google': '谷歌翻译', 'deepl': 'DeepL', 'azure': '微软 Azure 翻译',
    'volcengine': '火山翻译（免密钥）',
}
LANGUAGES = {
    'zh-CN': '简体中文', 'zh-TW': '繁体中文', 'ja': '日语', 'en': '英语',
    'ko': '韩语', 'fr': '法语', 'de': '德语', 'es': '西班牙语', 'ru': '俄语',
}
OCR_SOURCE_LANGUAGES = {'auto': '自动识别', **{
    code: LANGUAGES[code] for code in ('zh-CN', 'zh-TW', 'ja', 'en')
}}


def validate_settings(settings):
    engine, source, target = (settings[key] for key in ('engine', 'source', 'target'))
    if engine not in ENGINES:
        raise ValueError('请在 OCR 设置中选择翻译引擎。')
    if source not in OCR_SOURCE_LANGUAGES or target not in LANGUAGES:
        raise ValueError('请在 OCR 设置中选择有效的原文语言和译文语言。')
    if engine in ('deepl', 'azure') and not settings[f'{engine}_key'].strip():
        raise ValueError(f'请在 OCR 设置中填写 {ENGINES[engine]} 的 API 密钥。')


def translate(text, settings):
    validate_settings(settings)
    engine, source, target = (settings[key] for key in ('engine', 'source', 'target'))
    label = ENGINES[engine]
    if engine == 'google':
        url = 'https://translate.google.com/translate_a/single?' + urlencode({
            'client': 'gtx', 'sl': source, 'tl': target, 'dt': 't', 'q': text,
        })
        request = Request(url, headers={'User-Agent': 'Mozilla/5.0'})
    elif engine == 'volcengine':
        codes = {'zh-CN': 'zh', 'zh-TW': 'zh-Hant'}
        payload = {
            'text': text, 'target_language': codes.get(target, target),
            'enable_user_glossary': False, 'glossary_list': [], 'category': '',
        }
        if source != 'auto':
            payload['source_language'] = codes.get(source, source)
        request = Request('https://translate.volcengine.com/crx/translate/v1/',
                          json.dumps(payload).encode(), {'Content-Type': 'application/json'})
    elif engine == 'deepl':
        key = settings['deepl_key'].strip()
        host = 'api-free.deepl.com' if key.endswith(':fx') else 'api.deepl.com'
        payload = {'text': [text], 'target_lang': {
            'zh-CN': 'ZH-HANS', 'zh-TW': 'ZH-HANT', 'en': 'EN-US',
        }.get(target, target.upper())}
        if source != 'auto':
            payload['source_lang'] = source.split('-')[0].upper()
        request = Request(f'https://{host}/v2/translate', json.dumps(payload).encode(),
                          {'Content-Type': 'application/json', 'Authorization': f'DeepL-Auth-Key {key}'})
    else:
        codes = {'zh-CN': 'zh-Hans', 'zh-TW': 'zh-Hant'}
        params = {'api-version': '3.0', 'to': codes.get(target, target)}
        if source != 'auto':
            params['from'] = codes.get(source, source)
        headers = {'Content-Type': 'application/json',
                   'Ocp-Apim-Subscription-Key': settings['azure_key'].strip()}
        if settings['azure_region'].strip():
            headers['Ocp-Apim-Subscription-Region'] = settings['azure_region'].strip()
        url = 'https://api.cognitive.microsofttranslator.com/translate?' + urlencode(params)
        request = Request(url, json.dumps([{'text': text}]).encode(), headers)

    try:
        with urlopen(request, timeout=15) as response:
            result = json.load(response)
        if engine == 'google':
            translated = unescape(''.join(part[0] or '' for part in result[0]))
        elif engine == 'volcengine':
            translated = result['translation']
        elif engine == 'deepl':
            translated = result['translations'][0]['text']
        else:
            translated = result[0]['translations'][0]['text']
    except HTTPError as exc:
        hint = {
            401: '请检查 API 密钥。', 403: '请检查服务权限或尝试其他翻译引擎。',
            414: '请缩小框选范围后重试。', 429: '请求过多，请稍后再试。',
            456: '翻译额度已用完。',
        }.get(exc.code, '请检查设置，或稍后重试。')
        raise ValueError(f'{label}请求失败（{exc.code}）。{hint}') from exc
    except (URLError, TimeoutError, OSError) as exc:
        raise ValueError(f'无法连接{label}，请检查网络或换用其他引擎。') from exc
    except (ValueError, TypeError, KeyError, IndexError) as exc:
        raise ValueError(f'{label}返回了无法读取的结果。') from exc

    if not isinstance(translated, str) or not translated.strip():
        raise ValueError(f'{label}没有返回译文。')
    return translated.strip()
