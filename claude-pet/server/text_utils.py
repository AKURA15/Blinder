# -*- coding: utf-8 -*-
"""文本处理工具（纯函数，无状态）。

把任意文本 → 适合 TTS 朗读的纯净文本 → 切成 ≤50 字的气泡片段。
拆分自原 bridge_server.py 中的文本相关函数与正则，逻辑未改动。

★ 这是项目的「文本切分引擎」：将来文本无论来自 CC 回复、剪贴板、OCR、
  epub，都复用本模块的 clean_for_tts() + split_into_segments()，不要另写一份。
"""

import re


# ── 语言检测器（lingua-py）──────────────────────────
# 用于给「判为外文的段落」打上具体语种标签（翻译功能的接缝：现在删掉，
# 将来把「删」改成「按 lang 送翻译」即可）。删不删的决策主要靠下方透明的
# 字符规则（假名/谚文/汉字占比），lingua 只在最后补一个语种名。
# ★ 限定语种（CC 基本只会冒这几种）+ 低精度模式，省内存、够用；
#   装不上（ModuleNotFoundError）或初始化失败时，_LINGUA_OK=False，
#   自动退回纯字符规则，功能不受影响、不崩。
_LINGUA_OK = False
_lingua_detector = None
try:
    from lingua import Language, LanguageDetectorBuilder

    _LINGUA_LANGS = [
        Language.CHINESE, Language.ENGLISH, Language.JAPANESE, Language.KOREAN,
        Language.FRENCH, Language.GERMAN, Language.SPANISH, Language.RUSSIAN,
    ]
    _lingua_detector = (
        LanguageDetectorBuilder
        .from_languages(*_LINGUA_LANGS)
        .with_low_accuracy_mode()
        .build()
    )
    _LINGUA_OK = True
except Exception as _e:  # noqa: BLE001  库没装或初始化失败都退回字符规则
    print(f'[text_utils] lingua 不可用，退回纯字符规则外文检测: {_e}')


def _detect_lang(text):
    """用 lingua 认出主语种名（供翻译标签用）。不可用/失败返回 'foreign'。"""
    if not _LINGUA_OK:
        return 'foreign'
    try:
        r = _lingua_detector.detect_language_of(text)
        return r.name.title() if r else 'foreign'
    except Exception:
        return 'foreign'


# ── 外文剔除的阈值（以后调这两个数就能改松紧）──────────
_CN_RATIO_KEEP = 0.30      # 中文汉字占「汉字+外文字母」≥ 此比例 → 判中文为主，保留
_MIN_FOREIGN_LETTERS = 40  # 外文字母少于此值 → 不算大段外文（短英文缩写/符号行都留）
_MIN_KANA_HANGUL = 2       # 假名/谚文字符 ≥ 此数才判日/韩（滤掉「我の」这类中文夹单字梗）


# ── emoji 正则 ──────────────────────────────────────
_EMOJI_PAT = re.compile(
    '[\U0001F000-\U0001FAFF'
    '\U00002600-\U000027BF'
    '\U0001F1E6-\U0001F1FF'
    '\U00002300-\U000023FF'
    '\U00002500-\U000025FF'
    '\U00002190-\U000021FF'
    '\U00002900-\U000029FF'
    '\U00002B00-\U00002BFF'
    '\U0001F900-\U0001F9FF'
    ']',
    flags=re.UNICODE
)


def _classify_paragraph(text):
    """把一个段落分类为「保留」或「外文（附语种）」。

    返回 (is_foreign, lang)：
      - is_foreign=False → 保留（纯中文 / 中文夹外文短语 / 太短的符号行）；
      - is_foreign=True  → 判为外文，lang 是 lingua 认出的语种名（翻译用）。

    三层判定（从快到慢、从确定到模糊），全程无副作用的纯统计：
      1. 假名/谚文 ≥ 阈值 → 铁定日文/韩文（中文不用这些字符）→ 外文。
      2. 数「中文汉字」与「外文拉丁字母」：外文字母不够多（< 40）→ 不当大段外文，保留
         （短英文缩写、专名、符号行都留）。
      3. 外文字母够多时看中文汉字占比：≥30% → 判「中文为主夹术语」保留；
         < 30% → 判外文，调 lingua 补语种名。
    """
    if not text:
        return (False, None)

    han = 0        # 中日韩统一表意文字（中文汉字 / 日文汉字，二者同码位）
    latin = 0      # 拉丁字母（英/法/德/西等）
    kana = 0       # 日文平假名 + 片假名
    hangul = 0     # 韩文谚文
    cyrillic = 0   # 西里尔字母（俄）
    for ch in text:
        if ('぀' <= ch <= 'ゟ') or ('゠' <= ch <= 'ヿ'):
            kana += 1
        elif '가' <= ch <= '힣':
            hangul += 1
        elif ('一' <= ch <= '鿿') or ('㐀' <= ch <= '䶿'):
            han += 1
        elif ('a' <= ch <= 'z') or ('A' <= ch <= 'Z'):
            latin += 1
        elif 'Ѐ' <= ch <= 'ӿ':
            cyrillic += 1

    # 第 1 层：假名/谚文足够多 → 日文/韩文（汉字同码位骗不了这两种字符）
    if kana >= _MIN_KANA_HANGUL:
        return (True, 'Japanese')
    if hangul >= _MIN_KANA_HANGUL:
        return (True, 'Korean')

    foreign_letters = latin + cyrillic

    # 第 2 层：外文字母不够多 → 不算大段外文，保留（含纯中文段：foreign_letters=0）
    if foreign_letters < _MIN_FOREIGN_LETTERS:
        return (False, None)

    # 第 3 层：外文字母够多，看中文汉字占比决定「中文为主」还是「外文为主」
    ratio = han / (han + foreign_letters)
    if ratio >= _CN_RATIO_KEEP:
        return (False, None)          # 中文为主、夹了外文术语 → 保留
    return (True, _detect_lang(text))  # 外文为主 → 删，附 lingua 语种名


def is_bulk_foreign(text):
    """判断一段文本是否应作为「外文」剔除（不朗读、不显示、不进气泡）。

    ★ 第四阶段升级（2026-07-01）：从「无中文汉字 + 拉丁字母≥40」的二元判据，
      升级为三层分类器 `_classify_paragraph`——修两个实机 bug：
        ① 日文汉字与中文汉字同码位，老判据把日文当中文全部漏放；今按【假名/谚文】
           这些中文绝不使用的字符先行硬判日/韩。
        ② 老判据「含一个汉字就整段保留」，导致「英文夹一个中文字」漏放；今改为
           按【中文汉字占外文字母的比例】判定（默认 <30% 才删），中文为主的夹术语
           句子仍保留、外文为主的段落照删。
      具体语种由 lingua 认出（翻译功能接缝）。名字与调用点（clean_for_tts /
      reader_render）保持不变，两处 backstop 一起变准。
    """
    return _classify_paragraph(text)[0]


def strip_foreign(text):
    """按段落（空行分隔）剔除「外文」段落，返回净化后的原文（保留 markdown 格式）。

    ★ 翻译接缝（PHASE4 §10 / 3d）：这里现在的策略是「删掉外文段」；将来接翻译时，
      把删掉改为「用 _classify_paragraph 返回的 lang 送翻译、译文替换原段」即可，
      调用点（message_queue.feed_display_text）一处不用动。

    在接收处（存 display_text 前）统一调用一次 → 阅读器渲染与 TTS 清洗吃同一份
    净化文，无需两边各判一次。纯中文文本几乎零开销（不触发 lingua）。
    """
    if not text:
        return text
    paras = re.split(r'\n\s*\n', text)
    kept = [p for p in paras if not is_bulk_foreign(p)]
    return '\n\n'.join(kept)


def clean_for_tts(text):
    """
    清理文本，生成适合 TTS 朗读的版本：
    - 移除代码块 (```...```)
    - 移除行内代码 (`...`)
    - 移除 markdown 格式标记
    """
    if not text:
        return ""

    # 0. 移除 emoji 表情（避免 TTS 朗读乱码）
    text = _EMOJI_PAT.sub('', text)

    # 1. 移除围栏代码块（含语言标记）——整段删除，不留痕。
    #    阅读器内代码块也不显示（PHASE4 §6.5.3），前后端一致：哪儿都不出现。
    #    旧版替换成「。」会产生孤立的句号朗读碎块，故改为直接删。
    text = re.sub(r'```[\s\S]*?```', '', text)

    # 1a. 移除「未闭合」的围栏代码块（流式输出关键修复）。
    #     边流边洗时，代码块开头的 ``` 已到、结尾的 ``` 还没到，上面成对正则
    #     匹配不到 → 代码内容会被当普通文字切成句子朗读、并污染阅读器高亮对齐。
    #     成对块已在上一步删净，此处再有 ``` 必是未闭合的开头 → 连同其后内容删到结尾。
    #     等结尾 ``` 流到，整块由上一步成对正则删除，结果一致。
    text = re.sub(r'```[\s\S]*$', '', text)

    # 1b. 移除表格行（以竖线开头的整行）——表格不朗读、桌宠气泡不显示，
    #     仅在阅读器里渲染（用户决策：表格朗读体验差）。这是"洗文本"职责，
    #     与去代码块同类，不触碰 split_into_segments 的切分逻辑。
    #     行内竖线（如"他说|引用"）不以竖线开头，不会误伤。
    text = re.sub(r'^[ \t]*\|.*$', '', text, flags=re.MULTILINE)

    # 1c. 移除「整段纯外文」段落（大段英文）——与代码块/表格同等待遇：不朗读、
    #     桌宠气泡不显示、阅读器也不渲染（用户决策：看不懂、朗读体验差；翻译后
    #     朗读留作后续独立功能）。按段落（空行分隔）判定，整段纯英文才删，避免
    #     误伤中文里夹的英文短语/专有名词。reader_render 用同一个 is_bulk_foreign
    #     跳过对应段落，两边一致。
    _paras = re.split(r'\n\s*\n', text)
    text = '\n\n'.join(p for p in _paras if not is_bulk_foreign(p))

    # 2. 移除行内代码
    text = re.sub(r'`([^`]+)`', r'\1', text)

    # 3. 移除 markdown 标题标记（保留文字）
    text = re.sub(r'^#{1,6}\s+', '', text, flags=re.MULTILINE)

    # 4. 移除粗体/斜体标记
    #    ★ 下划线必须遵守 markdown「词内下划线不算强调」规则（CommonMark），
    #      否则 reader_page.py / test_reader2 这类标识符里的下划线会被当成
    #      斜体标记删掉。更要命的是 _([^_]+)_ 会【跨段配对】：整篇清洗时两段里
    #      各一个下划线被一起删，而 reader_render 是逐段清洗、单段里那个下划线
    #      配不成对就保留 → 两边文本对不上 → 高亮 find 失败、从那句起全失灵。
    #      解法：下划线两侧若紧贴字母/数字（=词内）就不当强调；并禁止跨行匹配。
    #      这与阅读器用的 markdown-it-py 行为一致，从根上消除两边不一致。
    text = re.sub(r'\*\*([^*\n]+)\*\*', r'\1', text)
    text = re.sub(r'\*([^*\n]+)\*', r'\1', text)
    text = re.sub(r'(?<![A-Za-z0-9])__([^_\n]+?)__(?![A-Za-z0-9])', r'\1', text)
    text = re.sub(r'(?<![A-Za-z0-9])_([^_\n]+?)_(?![A-Za-z0-9])', r'\1', text)

    # 5. 移除链接，保留文字
    text = re.sub(r'\[([^\]]+)\]\([^)]+\)', r'\1', text)

    # 6. 移除引用标记
    text = re.sub(r'^>\s?', '', text, flags=re.MULTILINE)

    # 7. 移除列表标记
    #    - 无序列表：行首 -/*/+ 空格（无序没有序号，删掉标记不损失信息）
    text = re.sub(r'^[\s]*[-*+]\s', '', text, flags=re.MULTILINE)
    #    - 有序列表序号（1. 2. …）【保留】：用户要求序号在气泡/朗读/阅读器都出现。
    #      阅读器侧由 reader_render 把序号作为正文文本渲染（不靠 <ol> 的 CSS 自动序号），
    #      与气泡文本一致，高亮对齐正常。故此处不删有序列表序号。

    # 8. 移除水平线
    text = re.sub(r'^[-*_]{3,}\s*$', '', text, flags=re.MULTILINE)

    # 9. 压缩多余空白
    # ⚠️ 换行【必须保留】：split_into_segments 第一步就按 \n+ 强制断句，靠它把
    #   「终端/邮件复制来的软换行」切成独立小句。若在此把 \n 压成空格，切句会
    #   跨段落粘连，而阅读器 render_reader 是按段落块逐块匹配的 → 跨块句子在任何
    #   单块里都找不到 → 大批句子丢高亮（2026-08-10 踩过，勿再改）。
    #   软换行两侧空格导致的「clean 是空格 / DOM 是换行」不一致，已由
    #   reader_render 的 softbreak/hardbreak 渲染规则统一成空格解决，不在这里处理。
    text = re.sub(r'\n{3,}', '\n\n', text)
    text = re.sub(r'[ \t]{2,}', ' ', text)   # emoji 移除后可能残留多余空格
    text = text.strip()

    return text


def looks_like_metadata(text):
    """
    判断文本是否看起来像是元数据（UUID、文件名等）而非真正的回复内容。
    返回 True 表示应该跳过，False 表示是正常文本。
    """
    if not text or not text.strip():
        return True

    text = text.strip()

    # UUID 格式: xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx
    if len(text) == 36 and text.count('-') == 4:
        return True

    # 纯数字 ID
    if text.isdigit() and len(text) >= 8:
        return True

    # 文件路径格式（以盘符或 / 开头，且没有中文/自然语言特征）
    if (text.startswith('/') or text.startswith('C:\\') or text.startswith('E:\\')):
        if len(text) < 200 and '\n' not in text:
            return True

    # 看起来像 JSON
    if text.startswith('{') and text.endswith('}'):
        return True

    return False


def text_overlap(shorter, longer):
    """
    计算两个文本的重叠度（0~1）。
    判断 shorter 是否是 longer 的前缀/子串。
    """
    if not shorter or not longer:
        return 0.0
    if shorter in longer:
        return len(shorter) / len(longer)
    # 检查前 80% 是否匹配
    check_len = min(len(shorter), len(longer))
    match_chars = sum(1 for i in range(check_len) if i < len(shorter) and i < len(longer) and shorter[i] == longer[i])
    return match_chars / max(len(shorter), len(longer))


def split_into_segments(text, max_len=50):
    """
    将文本按句子边界切成 ≤max_len 字的片段。

    策略（已优化）：
      0. 先按 \\n+ 切分段落（换行强制断句，每个段落独立处理）
      1. 每个段落内按句末标点 。！？ 切出完整句子
      2. 超长句子 → 从超过 max_len 处向后一直搜到第一个标点切断
      3. 累积短句直到接近 max_len，优先在句末标点处断
    返回片段列表。
    """
    if not text or not text.strip():
        return []

    # ── 第零步：按换行分段落（换行 = 强制断句） ──
    # 每个段落独立处理，不会把换行前后的文本累积到一起
    paragraphs = re.split(r'\n+', text)

    all_segments = []

    for para in paragraphs:
        para = para.strip()
        if not para:
            continue

        # ── 第一步：按句末标点切（。！？） ──
        raw = re.split(r'(?<=[。！？])', para)
        sentences = [s.strip() for s in raw if s.strip()]

        # ── 第二步：超长句子进一步切分 ──
        fine = []
        for s in sentences:
            if len(s) <= max_len:
                fine.append(s)
            else:
                pieces = _split_long_at_punct(s, max_len)
                fine.extend(pieces)

        # ── 第三步：累积短句，尽量接近 max_len ──
        result = []
        buf = ''
        for s in fine:
            if not buf:
                buf = s
            elif len(buf) + len(s) <= max_len:
                buf += s
            else:
                if buf.strip():
                    result.append(buf.strip())
                buf = s
        if buf.strip():
            result.append(buf.strip())

        all_segments.extend(result)

    return all_segments


def _split_long_at_punct(text, max_len):
    """
    把一段超过 max_len 且没有次要标点可切的文本，在「超过 max_len 之后
    遇到的第一个标点符号」处切断，避免硬切到词语中间。

    查找策略（已优化）：
      1. 从 max_len 位置开始，一直向后搜索到文本末尾，找第一个标点
      2. 找到了 → 在标点之后切断（标点留在当前段末尾）
      3. 整段都没标点 → 兜底硬切在 max_len（极少发生，中文文本基本都有标点）
    """
    pieces = []
    remaining = text

    while len(remaining) > max_len:
        # 从 max_len 处开始，一直搜到文本末尾，找第一个标点符号
        after_limit = remaining[max_len:]
        match = re.search(r'[，、；,;。！？\n]|——|…', after_limit)

        if match:
            # 在标点之后切断（保留标点在当前段末尾）
            cut = max_len + match.end()
            pieces.append(remaining[:cut])
            remaining = remaining[cut:].lstrip()
        else:
            # 整个剩余文本都没有标点 → 兜底硬切在 max_len
            # 这种情况极少见：中文文本几乎不可能连续 50+ 字没有任何标点
            pieces.append(remaining[:max_len])
            remaining = remaining[max_len:].lstrip()

    if remaining:
        pieces.append(remaining)

    return pieces
