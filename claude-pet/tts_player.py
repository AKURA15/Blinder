"""
TTS 播放器（持久缓存 + 单飞抓取 + 切换防抖）
================================================
支持 EdgeTTS（默认）、GPT-SoVITS、TT3301 在线服务和自定义网址。
合成和缓存按引擎及声音设置区分，其余播放流程共用。
拿到音频文件后用 QMediaPlayer 播放（按后缀选解码器，WAV/MP3 通吃）。

第四阶段重写（§5 音频缓存，重点）：
  1. 持久磁盘缓存：每个气泡(=文本)对应一个音频文件，播完不删，本地保留 5 分钟。
     再次播放同一段（重播 / 切歌 / 翻页回到）时直接命中缓存，零等待。
     过期清理见 _sweep_cache / _sweep_disk：既清内存表，也扫缓存目录删过期文件
     （含上次运行残留的孤儿文件——软件一关内存表就没了，只靠内存表清不掉它们）。
  2. 单飞抓取（single-flight）：后台只有一个工作线程在向 TTS 后端发请求，
     任意时刻最多一个在途请求——后端永远不会排队。worker 处理完一个
     （HTTP 返回）才取下一个，既不让后端排队，也不让后端空闲。
  3. 切换防抖：当用户连续切换气泡（方向键/历史/翻页）且目标无缓存时，
     等 200ms 再向后端发请求；200ms 内又切换则重置计时——避免上个阶段
     "连按方向键把后端队列塞满"的问题（详见 REVERT_LOG.md）。

对外播放接口：
  play(text, debounce=True)  播放指定文本，可为自动朗读跳过 200ms 切换等待
  prefetch(text)  把文本排进预抓取链，worker 单飞依次抓好
  pause()/resume()暂停 / 续播（文件已缓存，可安全续播）
  stop()          停止播放（不清缓存）
  finished 信号   一段播放结束（True=正常/跳过，False=失败）
"""

import os
import sys
import time
import hashlib
import tempfile
import threading
import urllib.error
import urllib.parse
import urllib.request
from uuid import uuid4
from PyQt5.QtCore import QObject, pyqtSignal, QTimer, QUrl
from PyQt5.QtMultimedia import QMediaPlayer, QMediaContent

# ★ app_config / edge_backend 在方法内局部 import（不在模块顶层）：
#   core/__init__.py 会 import playback_engine → import 本模块 tts_player，
#   若这里顶层 from core import ... 会与之成环（core 尚未初始化完）。
#   局部 import 时 core 早已就绪，且 Python 缓存模块、开销可忽略。


# ── 缓存参数 ──────────────────────────────────────────
CACHE_TTL = 300            # 每个音频文件本地保留秒数（5 分钟）
SWITCH_DEBOUNCE_MS = 200   # 无缓存切换时，延迟发请求的防抖间隔
CACHE_SWEEP_MS = 60000     # 过期清理扫描间隔

# ── 句末提前切（只对在线引擎 edge/tt3301）────────────────
# EdgeTTS 把每个小片段当成一句完整的话来合成，会在结尾烤进一段「句末收尾停顿」
# （放慢+收尾+静默）。整段自然放到底再切下一句，这段停顿每句都听得到（一顿一顿）；
# 手动切句时用户在这段停顿前就跳走了，故流畅。这里模仿手动切：播放进度快到句末
# （剩 TAIL_TRIM_MS）就当作念完、提前切下一句，把句末停顿跳过去。
# GPT-SoVITS（WAV）不做此处理——它结尾干净、用户已满意，trim 反而会咔掉尾字。
TAIL_TRIM_MS = 500         # 提前切量：剩这么多毫秒就切下一句（调大=更紧凑但可能咔尾字）
MIN_TRIM_DURATION_MS = 700 # 句子短于此不 trim（短句 trim 会把结尾的字咔掉）
NOTIFY_INTERVAL_MS = 40    # 播放进度通知间隔（决定提前切的精度；默认 1000ms 太粗）
_CACHE_DIR = os.path.join(
    os.environ.get('TEMP') or os.environ.get('TMP') or '/tmp',
    'meguri_tts_cache'
)
_ENGINE_SOUND_KEYS = {
    'tt3301': ('tt3301_url', 'tt3301_voice', 'tt3301_speed'),
    'gpt_sovits': ('gpt_sovits_url', 'gpt_sovits_character', 'gpt_sovits_speed'),
    'custom_url': ('custom_url_template',),
}


def _cache_filename(text, sig, ext):
    """按引擎设置和句子生成固定文件名，后缀按音频格式选取。"""
    digest = hashlib.sha1(repr((sig, text)).encode('utf-8')).hexdigest()[:16]
    return f'tts_{digest}{ext}'


class SynthesisError(Exception):
    """适合在试听窗口显示的合成错误。"""


def _http_url(url):
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme in ('http', 'https') and parts.hostname:
            return parts
    except ValueError:
        pass
    raise SynthesisError('请填写有效的 HTTP 或 HTTPS 网址。')


def _audio_extension(data):
    if data.startswith(b'RIFF'):
        return '.wav'
    if data.startswith(b'ID3'):
        return '.mp3'
    if len(data) >= 4:
        sync, version_layer, bitrate_rate, _ = data[:4]
        if (sync == 0xff and version_layer & 0xe0 == 0xe0
                and version_layer & 0x18 != 0x08 and version_layer & 0x06 == 0x02
                and bitrate_rate & 0xf0 != 0xf0 and bitrate_rate & 0x0c != 0x0c):
            return '.mp3'
    return None


def _synthesize(text, settings):
    engine = settings['tts_engine']
    if engine == 'edge':
        from core import app_config, edge_backend
        voice = app_config.edge_voice(settings['tt3301_voice'])
        return edge_backend.synthesize(text, voice, settings['tt3301_speed'])
    if engine == 'tt3301':
        from core import tt3301_backend
        server_url = settings['tt3301_url'].strip()
        if not server_url:
            raise SynthesisError('未填写服务器地址。')
        _http_url(server_url)
        return tt3301_backend.synthesize(
            text, server_url, settings['tt3301_voice'], settings['tt3301_speed']
        )
    if engine == 'gpt_sovits':
        address = settings['gpt_sovits_url'].strip()
        if not address:
            raise SynthesisError('未填写 GPT-SoVITS 地址。')
        parts = _http_url(address)
        params = urllib.parse.urlencode({
            'character': settings['gpt_sovits_character'],
            'speed': settings['gpt_sovits_speed'],
            'text': text,
        })
        query = f'{parts.query}&{params}' if parts.query else params
        url = parts._replace(query=query, fragment='').geturl()
    else:
        template = settings['custom_url_template'].strip()
        if '{text}' not in template:
            raise SynthesisError('请填写包含 {text} 的网址模板。')
        url = template.replace('{text}', urllib.parse.quote(text, safe=''))
        _http_url(url)
    with urllib.request.urlopen(url, timeout=30) as response:
        return response.read()


class TTSPlayer(QObject):
    """TTS 播放器：持久缓存 + 单飞抓取 + 轮询式 QMediaPlayer 播放"""

    finished = pyqtSignal(bool)
    _ready = pyqtSignal(int, object, str)
    preview_ready = pyqtSignal(str, str, str)

    def __init__(self, character=None, speed=None, parent=None):
        super().__init__(parent)
        from core import app_config
        self._settings = app_config.get_tts_settings()
        if character is not None:
            self._settings['gpt_sovits_character'] = character
        if speed is not None:
            self._settings['gpt_sovits_speed'] = float(speed)
        self.character = self._settings['gpt_sovits_character']
        self.speed = self._settings['gpt_sovits_speed']
        self._player = QMediaPlayer()
        self._player.setNotifyInterval(NOTIFY_INTERVAL_MS)  # 进度通知调密，供句末提前切
        self._started = False
        self._paused = False
        self._trim_tail = False
        self._trimmed = False       # 当前句是否已因句末提前切而触发过完成（防重复）
        self._play_token = 0        # 自增令牌：标识"最新一次播放请求"，旧的回来直接丢弃
        self._playing_text = None   # 当前要播 / 正在播的文本

        os.makedirs(_CACHE_DIR, exist_ok=True)
        self._temp_file = None      # 当前在播的缓存文件（清理时要跳过它）
        # ★ 启动即扫一遍缓存目录：上次运行留下的 WAV 会一直躺在临时目录里
        #   （内存表 _cache 随进程消失，_sweep_cache 只清内存表里的条目，
        #   清不到上次的残留），不清会随每次运行慢慢堆积。
        self._sweep_disk()

        # 轮询检测播放完成
        self._poll = QTimer()
        self._poll.setInterval(200)
        self._poll.timeout.connect(self._check_done)
        # ★ 播放到结尾立刻切下一句（EndOfMedia 信号，比 200ms 轮询快）：
        #   去掉句间最多 200ms 的检测滞后。轮询 _check_done 保留做兜底
        #   （万一某些平台没发 EndOfMedia），_finish_ok 里用 _started 去重防重复切。
        self._player.mediaStatusChanged.connect(self._on_media_status)
        # ★ 句末提前切（只在线引擎）：盯播放进度，剩 TAIL_TRIM_MS 就当念完切下一句，
        #   跳过 EdgeTTS 烤进每句尾巴的句末收尾停顿（自动播才吃得到，手动切本就跳过）。
        self._player.positionChanged.connect(self._on_position)

        # 超时保护
        self._watchdog = QTimer()
        self._watchdog.setSingleShot(True)
        self._watchdog.timeout.connect(self._force_done)

        # 切换防抖计时器
        self._debounce = QTimer()
        self._debounce.setSingleShot(True)
        self._debounce.timeout.connect(self._fire_pending)
        self._pending = None        # 等防抖到点后抓取的文本

        # 过期缓存清理
        self._sweep = QTimer()
        self._sweep.setInterval(CACHE_SWEEP_MS)
        self._sweep.timeout.connect(self._sweep_cache)
        self._sweep.start()

        # ── 单飞抓取（一个 worker，最多一个在途请求）──
        self._cond = threading.Condition()
        self._cache = {}            # (engine, text) -> (path, created_at)
        self._prefetch_q = []       # 预抓取链（有序，worker 依次单飞抓取）
        self._preview_request = None
        self._want = None           # 用户当前急需播放的目标文本（最高优先）
        self._stop_worker = False
        self._worker = threading.Thread(target=self._worker_loop, daemon=True)
        self._worker.start()

        # 后台抓取完成 → 主线程播放
        self._ready.connect(self._on_download_ready)

    # ═══════════════════════════════════════════════════
    #  缓存读写
    # ═══════════════════════════════════════════════════

    @property
    def engine(self):
        return self._settings['tts_engine']

    def _engine_sig(self, settings=None):
        if settings is None:
            settings = self._settings
        engine = settings['tts_engine']
        if engine == 'edge':
            from core import app_config
            return (engine, app_config.edge_voice(settings['tt3301_voice']), settings['tt3301_speed'])
        return (engine, *(settings[key] for key in _ENGINE_SOUND_KEYS[engine]))

    def _ckey(self, text):
        """内存缓存 key = (引擎签名, 文本)。带签名隔离，切引擎/音色/语速都不串味。"""
        return (self._engine_sig(), text)

    def _cache_path(self, text):
        """返回有效缓存文件路径；不存在 / 已过期则返回 None"""
        with self._cond:
            entry = self._cache.get(self._ckey(text))
        if not entry:
            return None
        path, ts = entry
        if (time.time() - ts) > CACHE_TTL or not os.path.exists(path):
            with self._cond:
                self._cache.pop(self._ckey(text), None)
            return None
        return path

    def _sweep_cache(self):
        """清理过期缓存文件（保留 5 分钟）：先清内存表，再扫目录。"""
        now = time.time()
        expired = []
        with self._cond:
            for key, (path, ts) in list(self._cache.items()):  # key=(engine,text)
                if (now - ts) > CACHE_TTL:
                    expired.append(path)
                    self._cache.pop(key, None)
        for path in expired:
            if path == getattr(self, '_temp_file', None):
                continue  # 正在播的不删
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass
        self._sweep_disk(now)

    def _sweep_disk(self, now=None):
        """扫缓存目录，删掉 mtime 超过 TTL 的缓存音频（.wav/.mp3，含上次运行的残留）。

        为什么要单独扫目录：文件名是文本的哈希、不可逆推，重启后拿着磁盘上的
        文件也认不出它对应哪句话（故本来就命不中），内存表又已清空 → 这些文件
        再没人管。只按 mtime 删，判据与内存表一致。

        ★ 只删「超过 TTL」的：万一同时开了第二个实例（--port 换端口），它仍在用
        的文件必然是新的（超 TTL 的它自己也会判失效），故不会误删别人在用的文件。
        正在播的那个文件（_temp_file）额外跳过——暂停超过 5 分钟时它虽已过期，
        但删了会让续播断掉。"""
        now = now or time.time()
        cur = self._temp_file
        try:
            names = os.listdir(_CACHE_DIR)
        except OSError:
            return
        removed = 0
        for name in names:
            if not (name.startswith('tts_') and name.endswith(('.wav', '.mp3'))):
                continue   # 不是本程序的缓存文件，不碰（.wav=GPT-SoVITS / .mp3=EdgeTTS）
            path = os.path.join(_CACHE_DIR, name)
            if path == cur:
                continue
            try:
                if (now - os.path.getmtime(path)) > CACHE_TTL:
                    os.remove(path)
                    removed += 1
            except OSError:
                pass       # 被别的进程占用/已删 → 下一轮再说
        if removed:
            print(f'[TTS] swept {removed} expired cache file(s)')

    # ═══════════════════════════════════════════════════
    #  单飞抓取 worker
    # ═══════════════════════════════════════════════════

    def _pick_target_locked(self):
        """当前句优先。手动切句还在等防抖时，暂缓抓后续句。"""
        if self._want:
            return self._want
        if self._pending:
            return None
        for t in self._prefetch_q:
            if self._ckey(t) not in self._cache:
                return t
        return None

    def _worker_loop(self):
        """后台单飞 worker：任意时刻最多一个在途 HTTP 请求。
        处理完一个（后端返回）才取下一个，后端永不排队、也不空闲。"""
        while not self._stop_worker:
            with self._cond:
                while not self._stop_worker:
                    preview = self._preview_request if not (self._want or self._pending) else None
                    text = self._pick_target_locked()
                    if preview or text is not None:
                        break
                    self._cond.wait()
                if self._stop_worker:
                    return
                if preview:
                    self._preview_request = None
                settings = self._settings

            if preview:
                request_id, preview_text, preview_settings = preview
                path, error = self._download(preview_text, preview_settings, request_id)
                self.preview_ready.emit(request_id, path, error)
                continue

            sig = self._engine_sig(settings)
            key = (sig, text)
            path, _ = self._download(text, settings)
            with self._cond:
                if key != self._ckey(text):
                    continue
                if path:
                    self._cache[key] = (path, time.time())
                if text in self._prefetch_q:
                    self._prefetch_q.remove(text)
                if self._want == text:
                    self._want = None
                    token = self._play_token
                else:
                    continue
            self._ready.emit(token, sig, path)

    def _download(self, text, settings, preview_id=''):
        """抓取音频，返回 (文件路径, 错误提示)。"""
        engine = settings['tts_engine']
        try:
            data = _synthesize(text, settings)
            ext = _audio_extension(data)
            expected = '.wav' if engine == 'gpt_sovits' else '.mp3'
            if not ext or (engine != 'custom_url' and ext != expected):
                raise SynthesisError('服务返回的内容不是所需的音频格式。')
        except SynthesisError as exc:
            error = str(exc)
        except urllib.error.HTTPError as exc:
            error = f'服务请求失败（HTTP {exc.code}）。'
        except urllib.error.URLError:
            error = '连接语音服务失败。'
        except TimeoutError:
            error = '语音服务请求超时。'
        except ImportError:
            error = '缺少 edge-tts 组件。'
        except Exception as exc:
            error = f'无法从语音服务取得音频（{type(exc).__name__}）。'
        else:
            name = (f'tts_preview_{preview_id}{ext}' if preview_id else
                    _cache_filename(text, self._engine_sig(settings), ext))
            path = os.path.join(_CACHE_DIR, name)
            temp_path = None
            try:
                with tempfile.NamedTemporaryFile(dir=_CACHE_DIR, delete=False) as temp:
                    temp_path = temp.name
                    temp.write(data)
                os.replace(temp_path, path)
                return path, ''
            except OSError:
                error = '无法保存音频文件。'
                if temp_path and os.path.exists(temp_path):
                    try:
                        os.remove(temp_path)
                    except OSError:
                        pass
        print(f'[TTS] {engine}: {error}')
        return '', error

    def request_preview(self, text, settings):
        request_id = uuid4().hex
        with self._cond:
            self._preview_request = (request_id, text, settings.copy())
            self._cond.notify()
        return request_id

    def cancel_preview(self, request_id):
        with self._cond:
            if self._preview_request and self._preview_request[0] == request_id:
                self._preview_request = None

    # ═══════════════════════════════════════════════════
    #  预抓取（排进单飞链）
    # ═══════════════════════════════════════════════════

    def prefetch(self, text):
        """把文本排进预抓取链。worker 单飞依次抓好；已缓存则跳过。
        §5：抓好"下一句"后（仍在播当前句）继续抓"下下句"——由调用方
        逐段 prefetch + worker 串行抓取共同实现，后端始终只有一个请求。"""
        if not text or not text.strip():
            return
        with self._cond:
            if self._ckey(text) in self._cache:
                return
            if text not in self._prefetch_q:
                self._prefetch_q.append(text)
            self._cond.notify()

    # ═══════════════════════════════════════════════════
    #  播放
    # ═══════════════════════════════════════════════════

    def play(self, text, *, debounce=True):
        """播放指定文本。命中缓存即时播，自动朗读可立即请求音频。"""
        self._debounce.stop()
        self._paused = False
        with self._cond:
            self._play_token += 1
            self._want = None
            self._pending = None
            self._playing_text = text if text and text.strip() else None
            cached = self._cache_path(text) if self._playing_text else None
            if self._playing_text and not cached:
                if debounce:
                    self._pending = text
                else:
                    self._want = text
            self._cond.notify()

        if not self._playing_text:
            self.finished.emit(True)
        elif cached:
            print(f'[TTS] cache hit: {text[:20]}...')
            self._start_playback(cached)
        elif debounce:
            print(f'[TTS] cache miss, debounce {SWITCH_DEBOUNCE_MS}ms: {text[:20]}...')
            self._debounce.start(SWITCH_DEBOUNCE_MS)

    def _fire_pending(self):
        """防抖到点后复查缓存，再把当前句交给后台。"""
        with self._cond:
            text = self._pending
            if text is None:
                return
            self._pending = None
            cached = self._cache_path(text)
            if not cached:
                self._want = text
            self._cond.notify()
        if cached:
            self._start_playback(cached)

    def _on_download_ready(self, token, sig, path):
        """只处理当前请求的合成结果。"""
        if token != self._play_token:
            return
        if sig != self._engine_sig():
            with self._cond:
                self._want = self._playing_text
                self._cond.notify()
            return
        if path:
            self._start_playback(path)
        else:
            self._playing_text = None
            self.finished.emit(False)

    def _start_playback(self, path):
        """用 QMediaPlayer 播放音频文件。"""
        self._temp_file = path
        self._trim_tail = self.engine in ('edge', 'tt3301')
        self._started = False
        self._paused = False
        self._trimmed = False       # 新句开播，复位句末提前切标志
        self._player.setMedia(QMediaContent(QUrl.fromLocalFile(path)))
        self._player.play()
        token = self._play_token
        QTimer.singleShot(300, lambda: self._verify_playing(token))

    def _verify_playing(self, token):
        if token != self._play_token or self._paused:
            return
        st = self._player.state()
        if st != QMediaPlayer.PlayingState:
            print(f'[TTS] decode failed (state={st}), skip')
            self._player.stop()
            self._poll.stop()
            self._watchdog.stop()
            self.finished.emit(True)
            return
        self._started = True
        self._poll.start()
        self._watchdog.start(30000)

    def _on_media_status(self, status):
        """播放状态变化：一到结尾(EndOfMedia)立刻当作念完，切下一句。
        比 200ms 轮询快，去掉句间检测滞后。_finish_ok 用 _started 去重，
        与轮询 _check_done 不会重复触发。"""
        if status == QMediaPlayer.EndOfMedia:
            self._finish_ok()

    def _on_position(self, pos):
        """句末提前切（只在线引擎 edge/tt3301）：播放进度剩 ≤TAIL_TRIM_MS 就当念完，
        提前切下一句，跳过 EdgeTTS 每句尾巴那段句末收尾停顿。
        GPT-SoVITS 不 trim（结尾干净，trim 会咔尾字）。"""
        if not self._trim_tail or not self._started or self._paused or self._trimmed:
            return
        dur = self._player.duration()
        # 时长未知（0/-1）或句子太短 → 不 trim，交给正常 EndOfMedia
        if dur < MIN_TRIM_DURATION_MS:
            return
        if pos >= dur - TAIL_TRIM_MS:
            self._trimmed = True    # 标记，防同一句多次触发
            self._finish_ok()

    def _check_done(self):
        """轮询兜底：万一某平台没发 EndOfMedia，仍能靠这里发现播放停止。"""
        if not self._started or self._paused:
            return
        if self._player.state() == QMediaPlayer.StoppedState:
            self._finish_ok()

    def _finish_ok(self):
        """一句正常念完：停轮询/看门狗、清状态、发 finished。
        用 _started 当闸门去重——EndOfMedia 与轮询谁先到都只切一次，
        后到的那个进来时 _started 已为 False，直接返回。"""
        if not self._started or self._paused:
            return
        self._started = False
        self._poll.stop()
        self._watchdog.stop()
        self._playing_text = None
        self.finished.emit(True)

    def _force_done(self):
        print('[TTS] watchdog timeout')
        self._poll.stop()
        self._player.stop()
        self._playing_text = None
        self.finished.emit(False)

    # ═══════════════════════════════════════════════════
    #  暂停 / 续播
    # ═══════════════════════════════════════════════════
    #  缓存文件不再播完即删，QMediaPlayer 可安全续播（解决 REVERT_LOG
    #  中"暂停后从头播"的根因：旧实现 stop() 删了文件被迫重新下载）。

    def pause(self):
        """暂停当前句（保留播放位置）"""
        if self._started and self._player.state() == QMediaPlayer.PlayingState:
            self._player.pause()
            self._paused = True
            self._watchdog.stop()

    def resume(self):
        """从暂停位置续播"""
        if self._paused:
            self._paused = False
            self._player.play()
            self._watchdog.start(30000)

    def is_paused(self):
        return self._paused

    # ═══════════════════════════════════════════════════
    #  停止（不清缓存）
    # ═══════════════════════════════════════════════════

    def stop(self):
        self._debounce.stop()
        with self._cond:
            self._play_token += 1
            self._pending = None
            self._want = None
            self._prefetch_q.clear()
        self._started = False
        self._poll.stop()
        self._watchdog.stop()
        self._player.stop()
        self._paused = False
        self._playing_text = None

    # ═══════════════════════════════════════════════════
    #  引擎切换
    # ═══════════════════════════════════════════════════

    def tts_settings(self):
        return self._settings.copy()

    @property
    def tt3301_voice(self):
        return self._settings['tt3301_voice']

    @tt3301_voice.setter
    def tt3301_voice(self, value):
        self._settings['tt3301_voice'] = value

    @property
    def tt3301_speed(self):
        return self._settings['tt3301_speed']

    @tt3301_speed.setter
    def tt3301_speed(self, value):
        self._settings['tt3301_speed'] = float(value)

    def set_engine(self, name):
        settings = self.tts_settings()
        settings['tts_engine'] = name
        self.apply_tts_settings(settings)

    def set_tt3301_voice(self, voice):
        settings = self.tts_settings()
        settings['tt3301_voice'] = voice
        self.apply_tts_settings(settings)

    def set_tt3301_speed(self, speed):
        settings = self.tts_settings()
        settings['tt3301_speed'] = float(speed)
        self.apply_tts_settings(settings)

    def apply_tts_settings(self, settings):
        """存盘后更换合成设置，已经出声的句子继续播完。"""
        from core import app_config
        app_config.set_tts_settings(settings)
        with self._cond:
            self._settings = settings.copy()
            self._cond.notify()

    def shutdown(self):
        """退出前停掉 worker 线程"""
        self._stop_worker = True
        with self._cond:
            self._cond.notify_all()


# ── 独立测试 ──

if __name__ == '__main__':
    from PyQt5.QtWidgets import QApplication
    app = QApplication(sys.argv)
    player = TTSPlayer()

    seq = ['你好，我是桌宠助手，第一句缓存测试。',
           '这是第二句，应该已经被预抓取好了。',
           '第三句，验证零间隙衔接。']
    idx = {'i': 0}

    def done(ok):
        print(f'--- 第{idx["i"]+1}句 {"完成" if ok else "失败"} ---')
        idx['i'] += 1
        if idx['i'] < len(seq):
            if idx['i'] + 1 < len(seq):
                player.prefetch(seq[idx['i'] + 1])   # 预抓下下句
            player.play(seq[idx['i']])
        else:
            print('全部播放完毕')
            player.shutdown()
            app.quit()

    player.finished.connect(done)
    player.prefetch(seq[1])      # 播第一句时预抓第二句
    player.play(seq[0])
    print('Playing test sequence...')
    sys.exit(app.exec_())
