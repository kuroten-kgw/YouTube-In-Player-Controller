"""YT LipSync ブリッジ: DJ側の情報 → 「MV上の現在位置/速度」を Chrome 拡張へ WebSocket で配信する。

  source=audio   : ライン/マイク入力の音 と MV自体の音声 を照合して MV 位置を決める
  source=prolink : MV 位置の対応付けは音声照合で決め、ProLink で速度・停止・ジャンプを即時反映
                   (DJ曲の再生時間を MV の時間としては使わない)

起動例:
  python bridge.py --list-devices
  python bridge.py --device 1 --source audio
  python bridge.py --device 1 --source prolink
"""
import sys
sys.dont_write_bytecode = True   # __pycache__ を作らない (拡張フォルダ内に "_" 始まりがあると Chrome が読み込めない)

import os
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')   # numpy の行列演算スレッドが待機中も CPU とメモリを食うのを防ぐ

import argparse
import asyncio
import json
import queue
import threading
import time

import numpy as np

from audiosync import AudioMatcher, Reference
from features import FEAT_VERSION, NB, FeatureExtractor, extract
import tools

HERE = os.path.dirname(os.path.abspath(__file__))
# MV 音声の解析結果キャッシュは拡張フォルダの外に置く
CACHE = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'YouTubeInPlayerController', 'lipsync-cache')
REF_SR = 16000
CACHE_MAX_MB = 500   # 解析キャッシュの上限 (0 = 無制限)。超えたら長く使っていない MV から消す
BLOCK_SEC = 0.01    # 入力ブロック長 (10ms)


def _jsonable(o):
    """numpy の数値などを JSON に入れられる型へ"""
    if hasattr(o, 'item'):
        return o.item()
    raise TypeError(f'{type(o).__name__} is not JSON serializable')


LOG_HOOKS = []   # GUI がログを受け取るためのフック


def log(*a):
    line = time.strftime('%H:%M:%S') + ' ' + ' '.join(str(x) for x in a)
    if sys.stdout:   # exe(ウィンドウ版)には標準出力が無い
        try:
            print(line, flush=True)
        except (OSError, ValueError):
            pass
    for h in LOG_HOOKS:
        try:
            h(line)
        except Exception:  # noqa: BLE001
            pass


# ---------------- MV 音声の取得と特徴量キャッシュ ----------------
class Cancelled(Exception):
    """取得中に動画が切り替わった / タブが閉じられた"""


class RefLoader:
    def __init__(self, on_ready, ask_page=None):
        self.on_ready = on_ready
        self.ask_page = ask_page   # ニコニコ / BiliBili: 開いているページから音声をもらう (vid -> bytes | None)
        self.state = {}          # vid -> 'loading' | 'ready' | 'error: ...'
        self.lock = threading.Lock()
        os.makedirs(CACHE, exist_ok=True)
        for f in os.listdir(CACHE):   # 途中で終了した時のダウンロード残り
            if not f.endswith('.npy'):
                try:
                    os.remove(os.path.join(CACHE, f))
                except OSError:
                    pass
        prune_cache()

    def request(self, vid, deliver=False):
        """deliver=False: 解析だけ (済んでいれば何もしない) / True: 解析後に照合へ渡す"""
        with self.lock:
            st = self.state.get(vid)
            if st == 'loading' or (st == 'ready' and not deliver):
                return
            self.state[vid] = 'loading'
        threading.Thread(target=self._load, args=(vid,), daemon=True).start()

    def _load(self, vid):
        try:
            feats = self.features(vid, self.ask_page)
            self.state[vid] = 'ready'
            self.on_ready(Reference(vid, feats))
        except Cancelled:
            self.state.pop(vid, None)   # 次に開いた時にもう一度取得する
            log(f'[ref] {vid} は動画が切り替わったため中止しました')
        except Exception as e:  # noqa: BLE001
            self.state[vid] = f'error: {e}'
            log(f'[ref] {vid} 失敗: {e}')
            if tools.site(vid) != 'yt':
                log('[ref] ログインが必要な動画は、ログインした Chrome で開き直してください (拡張機能も v1.6 以降が必要)')
            log('[ref] サイト側の仕様変更で yt-dlp が古くなっている可能性があります。'
                '「yt-dlpを更新」(スクリプト版は pip install -U "yt-dlp[default]") の後、Alt+R で再取得')

    @staticmethod
    def features(vid, ask_page=None):
        npy = os.path.join(CACHE, f'{tools.file_key(vid)}.v{FEAT_VERSION}.npy')   # 特徴量の仕様が変わったら作り直す
        if os.path.exists(npy):
            try:
                os.utime(npy)   # 最終使用日時 (上限を超えた時、古い順に消すため)
            except OSError:
                pass
            try:
                feats = np.load(npy)
                if feats.ndim == 2 and feats.shape[1] == NB:
                    return feats
            except (OSError, ValueError, EOFError):
                pass
            log(f'[ref] {vid} の解析データが壊れているため、作り直します')
        t0 = time.time()
        log(f'[ref] {vid} の音声を取得中...')
        data = ask_page(vid) if ask_page and tools.site(vid) != 'yt' else None
        if data:
            src = os.path.join(CACHE, tools.file_key(vid) + '.mp4')
            with open(src, 'wb') as f:
                f.write(data)
            del data
        else:
            src = tools.fetch_audio(vid, CACHE, log)
        try:
            pcm = tools.decode_mono(src, REF_SR)
        finally:
            os.remove(src)
        feats = extract(pcm, REF_SR)
        tmp = npy + '.part'          # 書き込みの途中で終了しても、壊れたファイルを残さない
        with open(tmp, 'wb') as f:
            np.save(f, feats)
        os.replace(tmp, npy)
        log(f'[ref] {vid} 準備完了 ({len(feats) / 100:.0f}s, {time.time() - t0:.1f}s)')
        prune_cache(keep=npy)
        return feats


def cache_size_mb():
    try:
        return sum(e.stat().st_size for e in os.scandir(CACHE) if e.name.endswith('.npy')) / 1048576
    except OSError:
        return 0.0


def prune_cache(keep=None, limit_mb=None):
    """解析キャッシュを上限以下にする (古い仕様のファイルは常に消す / それ以外は使っていない順)"""
    if limit_mb is None:
        limit_mb = CACHE_MAX_MB
    if not os.path.isdir(CACHE):
        return
    suffix = f'.v{FEAT_VERSION}.npy'
    files = []
    for f in os.listdir(CACHE):
        p = os.path.join(CACHE, f)
        if not f.endswith('.npy') or p == keep:
            continue
        try:
            if not f.endswith(suffix):
                os.remove(p)
                continue
            st = os.stat(p)
            files.append((st.st_mtime, st.st_size, p))
        except OSError:
            pass
    if not limit_mb or limit_mb <= 0:   # 無制限
        return
    total = sum(sz for _, sz, _ in files) + (os.path.getsize(keep) if keep and os.path.exists(keep) else 0)
    limit = limit_mb * 1024 * 1024
    removed = 0
    for _, sz, p in sorted(files):
        if total <= limit:
            break
        try:
            os.remove(p)
            total -= sz
            removed += 1
        except OSError:
            pass
    if removed:
        log(f'[cache] 上限 {limit_mb}MB を超えたため、古い解析データを {removed} 件削除しました')


class PageAudio:
    """ブラウザのページから送られてくる音声の受け皿 (受信はイベントループ、待つのは解析スレッド)"""
    IDLE_SEC = 15               # これだけ何も届かなければ諦める
    MAX_BYTES = 512 * 1048576

    def __init__(self, vid, ws):
        self.vid, self.ws = vid, ws
        self.parts, self.size = [], 0
        self.done = threading.Event()
        self.error = None
        self.last = time.monotonic()

    def add(self, data):
        self.last = time.monotonic()
        if self.done.is_set():
            return
        self.size += len(data)
        if self.size > self.MAX_BYTES:
            self.finish('音声が大きすぎます')
        else:
            self.parts.append(data)

    def finish(self, error=None):
        if not self.done.is_set():
            self.error = error
            self.done.set()

    def wait(self):
        while not self.done.wait(0.25):
            if time.monotonic() - self.last > self.IDLE_SEC:
                self.finish('応答がありません')
        parts, self.parts = self.parts, []
        return None if self.error else b''.join(parts)


# ---------------- 音声入力 ----------------
class AudioInput:
    def __init__(self, matcher: AudioMatcher, device=None, channel=None, record=None, record_max=600.0):
        import sounddevice as sd
        self.sd = sd
        self.m = matcher
        self.q = queue.Queue(maxsize=500)
        info = sd.query_devices(device, 'input')
        self.sr = int(info['default_samplerate'])
        self.ch = min(2, int(info['max_input_channels']))
        self.channel = channel
        self.name = info['name']
        self.level_db = -120.0
        self.rec = None
        if record:   # 診断用: 入力音をそのまま WAV に保存 (照合を後から再現するため)
            import wave
            self.rec = wave.open(record, 'wb')
            self.rec.setnchannels(1); self.rec.setsampwidth(2); self.rec.setframerate(self.sr)
            self.rec_left = int(record_max * self.sr)
            self.rec_path = record
        self.stream = sd.InputStream(device=device, channels=self.ch, samplerate=self.sr,
                                     blocksize=int(self.sr * BLOCK_SEC), latency='low', dtype='float32',
                                     callback=self._cb)

    def _cb(self, indata, frames, tinfo, status):
        try:
            self.q.put_nowait((time.perf_counter(), indata.copy()))
        except queue.Full:
            pass

    def start(self):
        self.running = True
        self.stream.start()
        threading.Thread(target=self._work, daemon=True).start()
        log(f'[audio] {self.name} @ {self.sr}Hz (入力遅延 {self.stream.latency * 1000:.0f}ms)')

    def stop(self):
        self.running = False
        try:
            self.stream.stop(); self.stream.close()
        except Exception:  # noqa: BLE001
            pass
        if self.rec:
            self.rec.close(); self.rec = None
            log(f'[record] 保存しました: {self.rec_path}')

    def _work(self):
        fe = FeatureExtractor(self.sr)
        next_step = 0.0
        while self.running:
            try:
                t, x = self.q.get(timeout=0.5)
            except queue.Empty:
                continue
            mono = x[:, self.channel] if self.channel is not None else x.mean(axis=1)
            f = fe.push(mono)
            rms = float(np.sqrt(np.mean(mono * mono)))
            self.level_db = 0.9 * self.level_db + 0.1 * (20 * np.log10(rms + 1e-9))
            if self.rec:
                pcm = (np.clip(mono[: self.rec_left], -1, 1) * 32767).astype('<i2').tobytes()
                self.rec.writeframes(pcm)
                self.rec_left -= len(mono)
                if self.rec_left <= 0:
                    self.rec.close(); self.rec = None
                    log(f'[record] 保存しました: {self.rec_path}')
            # 最後のフレーム中心が鳴った時刻 = コールバック時刻 - 入力遅延 - フレーム末尾からの距離
            self.m.push(f, t - self.stream.latency - fe.lag, rms)
            if t >= next_step and self.q.qsize() < 5:
                next_step = t + 0.25
                self.m.step()


# ---------------- 統合 ----------------
class Bridge:
    def __init__(self, args):
        self.args = args
        self.source = args.source
        self.matcher = AudioMatcher()
        self.vid = None
        self.loader = RefLoader(self._ref_ready, self._ask_page)
        self.tab_vid = {}        # タブ(接続)ごとに開いている動画
        self.push_tabs = set()   # 音声をページから渡せるタブ
        self.page_audio = {}     # vid -> PageAudio (受け取り中)
        self.pl = None
        self.map_off = None      # MV位置 - DJ曲位置 (音声照合で学習)
        self.prev_dj = None      # (deck番号, 位置, 時刻) ジャンプ検出用
        self.jump_hold = 0.0
        self._last_err = 0.0
        self.audio = None
        self.matcher.on_event = lambda msg: log('[match] ' + msg)
        self.conns = set()
        self.subs = {}           # Sync ON のタブ (dict = ONにした順。末尾が最後)
        self.loop = None
        self.stop_event = None
        self.last_clock = None

    def set_source(self, src):
        """Audio / ProLink 切替 (GUI のスレッドからも呼べる)"""
        if src not in ('audio', 'prolink') or src == self.source:
            return
        self.source = src
        if src == 'prolink':
            self.ensure_prolink()
        log(f'[src] {src}')
        if self.loop:
            from websockets.asyncio.server import broadcast
            msg = json.dumps({'type': 'state', 'src': src})
            try:
                self.loop.call_soon_threadsafe(lambda: broadcast(self.conns, msg))
            except RuntimeError:
                pass

    def status(self):
        """GUI 表示用の状態"""
        pos, rate, playing, conf, st = self.matcher.clock(time.perf_counter())
        return dict(tabs=len(self.conns), syncing=len(self.subs), vid=self.vid,
                    ref=self.loader.state.get(self.vid) if self.vid else None,
                    state=st, pos=pos, rate=rate, conf=conf,
                    level=self.audio.level_db if self.audio else None, source=self.source,
                    clock=self.last_clock if self.subs else None)

    def request_stop(self):
        if self.loop and self.stop_event:
            try:
                self.loop.call_soon_threadsafe(self.stop_event.set)
            except RuntimeError:   # 既にループが終わっている
                pass
        if self.audio:
            self.audio.stop()
        if self.pl:
            self.pl.stop()

    def _ref_ready(self, ref):
        if ref.vid == self.vid:
            self.matcher.set_ref(ref)
            self.map_off = None

    def _ask_page(self, vid):
        """その動画を開いているタブに音声を頼む (解析スレッドから呼ぶ)。もらえなければ None → yt-dlp で取得"""
        ws = next((w for w in list(self.push_tabs) if self.tab_vid.get(w) == vid), None)
        if ws is None or not self.loop:
            return None
        job = self.page_audio[vid] = PageAudio(vid, ws)

        async def ask():
            try:
                await ws.send(json.dumps({'type': 'need-audio', 'id': vid}))
            except Exception:  # noqa: BLE001  タブが閉じられた
                job.finish('接続が切れました')
        try:
            asyncio.run_coroutine_threadsafe(ask(), self.loop)
            data = job.wait()
        except RuntimeError:   # 停止処理中
            return None
        finally:
            self.page_audio.pop(vid, None)
        if job.error == 'aborted' or ws not in self.conns:
            raise Cancelled
        if job.error:
            log(f'[ref] {vid} ページからの取得に失敗 ({job.error}) → yt-dlp で取得します')
        return data

    def set_video(self, vid):
        if vid == self.vid:
            return
        self.vid = vid
        self.matcher.set_ref(None)
        self.map_off = None
        if vid:
            self.loader.request(vid, deliver=True)

    def ensure_prolink(self):
        """ProLink は初めて使う時に起動する (audio だけなら通信もスレッドも動かさない)"""
        if self.pl is None and not self.args.no_prolink:
            from prolink import ProLink
            self.pl = ProLink(self.args.prolink_device, self.args.prolink_ip, log=log,
                              relay_port=getattr(self.args, 'prolink_relay', 0) or 0)
            self.pl.start()

    def clock(self, now):
        a = self.args
        ref_state = f"{self.vid}:{self.loader.state.get(self.vid, 'none')}" if self.vid else 'no video'
        mpos, mrate, mplay, mconf, mstate = self.matcher.clock(now)
        if self.source == 'audio' or self.pl is None:
            # ロック前/見失い中は hold: 拡張は動画に触らない(推測で動かさない)
            return dict(src='audio', pos=mpos + a.audio_latency / 1000.0 * mrate, rate=mrate, playing=mplay,
                        hold=mstate != 'track', conf=mconf, state=mstate, info=f'ref:{ref_state}')

        d = self.pl.current(now)
        if d is None or d.pos(now) is None:
            return dict(src='prolink', pos=mpos, rate=mrate, playing=False, hold=True, conf=0.0, state='no deck',
                        info=f'ref:{ref_state} ' + (self.pl.error or 'CDJ待ち'))
        dj = d.pos(now)
        # 不連続(ホットキュー等)を検出 → 対応付け(map_off)はそのまま、MV も同じだけ動かす
        if self.prev_dj and self.prev_dj[0] == d.n:
            _, p0, t0 = self.prev_dj
            if abs(dj - (p0 + (d.rate if d.playing else 0) * (now - t0))) > 0.5:
                self.jump_hold = now + 1.5
                if self.map_off is not None:
                    self.matcher.hint(dj + self.map_off, d.rate, now)
        elif self.prev_dj:
            self.map_off = None      # デッキが変わった = 別の曲
        self.prev_dj = (d.n, dj, now)
        # 音声でロックしている間は、DJ曲位置→MV位置 の対応を学習し続ける
        if mplay and d.playing and mconf > 0.4 and now > self.jump_hold:
            off = mpos - dj
            if self.map_off is None or abs(off - self.map_off) > 1.0:
                self.map_off = off
            else:
                self.map_off += 0.05 * (off - self.map_off)
        known = self.map_off is not None
        # 未対応付け(unmapped)の間は DJ 曲の時間をそのまま使わない。拡張側は手動オフセット(Alt+C)が無ければ hold
        return dict(src='prolink', deck=d.n, pos=dj + (self.map_off or 0.0), rate=d.rate, playing=d.playing,
                    hold=False, mapped=known,
                    conf=mconf if known else 0.0, state='mapped' if known else 'unmapped(音声待ち)',
                    info=f'ref:{ref_state} audio:{mstate} dj:{dj:.2f}s bpm:{d.bpm} off:{self.map_off if known else "-"}')

    def debug_line(self, now):
        m = self.matcher
        pos, rate, playing, conf, st = m.clock(now)
        si = m.search_info
        lvl = f'{self.audio.level_db:5.1f}dBFS' if self.audio else '-'
        log(f'[debug] in={lvl} vid={self.vid} ref={self.loader.state.get(self.vid, "-") if self.vid else "-"} '
            f'state={st} MV={pos:7.2f}s x{rate:.3f} conf={conf:.2f} track_score={m.cur_score:.2f} '
            + (f'search(score={si[0]:.2f} margin={si[1]:.2f} at {si[2]:.1f}s x{si[3]:.2f})' if si else 'search(-)'))

    async def serve(self):
        from websockets.asyncio.server import broadcast, serve
        self.loop = asyncio.get_running_loop()
        self.stop_event = asyncio.Event()
        conns = self.conns
        subs = self.subs   # 同期ON のタブだけにクロックを送る
        tab_vid, push_tabs = self.tab_vid, self.push_tabs

        def pick_video(prefer=None):
            # 追従する動画 = Sync ON のタブの動画 (最後に操作したタブ優先)。無ければ最後に開かれた動画
            if prefer in subs or not subs:
                vid = tab_vid.get(prefer) if prefer is not None else None
            else:
                vid = tab_vid.get(next(reversed(subs)))
            if vid is not None or prefer is not None:
                self.set_video(vid)

        async def handler(ws):
            conns.add(ws)
            receiving = None   # このタブから受け取り中の音声
            log('[ws] 拡張が接続')
            await ws.send(json.dumps({'type': 'state', 'src': self.source}))
            try:
                async for raw in ws:
                    if isinstance(raw, bytes):
                        if receiving:
                            receiving.add(raw)
                        continue
                    try:
                        m = json.loads(raw)
                    except ValueError:
                        continue
                    t = m.get('type')
                    if t == 'video':
                        vid = m.get('id')
                        tab_vid[ws] = vid if vid and tools.valid_id(vid) else None
                        (push_tabs.add if m.get('push') else push_tabs.discard)(ws)
                        if tab_vid[ws]:
                            self.loader.request(tab_vid[ws])   # どのタブの動画も先に解析だけはしておく
                        pick_video(ws)
                    elif t == 'audio-begin':
                        job = self.page_audio.get(m.get('id'))
                        receiving = job if job and job.ws is ws else None
                        if receiving:
                            receiving.last = time.monotonic()
                    elif t in ('audio-end', 'audio-fail'):
                        if receiving and receiving.vid == m.get('id'):
                            receiving.finish(str(m.get('reason') or '不明なエラー') if t == 'audio-fail' else None)
                            receiving = None
                    elif t == 'subscribe':
                        if m.get('value'):
                            subs.pop(ws, None)
                            subs[ws] = True         # 末尾 = 最後に Sync ON にしたタブ
                            pick_video(ws)
                        else:
                            subs.pop(ws, None)
                            pick_video()            # まだ Sync ON のタブがあれば、その動画に戻る
                    elif t == 'source':
                        self.set_source(m.get('value'))
                    elif t == 'deck' and self.pl:
                        self.pl.pinned = int(m.get('value') or 0)
                        self.prev_dj = None
                    elif t == 'relock':
                        if self.vid and str(self.loader.state.get(self.vid, '')).startswith('error'):
                            self.loader.request(self.vid, deliver=True)   # 取得に失敗していた MV をもう一度
                        self.matcher.reset()
                        self.map_off = None
            finally:
                conns.discard(ws)
                subs.pop(ws, None)
                tab_vid.pop(ws, None)
                push_tabs.discard(ws)
                pick_video()
                for job in list(self.page_audio.values()):
                    if job.ws is ws:
                        job.finish('接続が切れました')

        try:
            server = await serve(handler, '127.0.0.1', self.args.port)
        except OSError:
            log(f'[ws] ポート {self.args.port} を開けません。ブリッジが既に起動していないか確認してください')
            return
        async with server:
            log(f'[ws] ws://127.0.0.1:{self.args.port} で待機中 (source={self.source})')
            last_dbg = 0.0
            while not self.stop_event.is_set():
                if self.args.debug and time.perf_counter() - last_dbg > 2.0:
                    last_dbg = time.perf_counter()
                    self.debug_line(last_dbg)
                if subs:
                    try:
                        c = self.clock(time.perf_counter())
                        c['type'] = 'clock'
                        self.last_clock = c
                        # 照合している動画と違う動画のタブには「触らない」(hold) を送る
                        mine = [w for w in subs if tab_vid.get(w) == self.vid]
                        broadcast(mine, json.dumps(c, default=_jsonable))
                        if len(mine) < len(subs):
                            broadcast([w for w in subs if tab_vid.get(w) != self.vid],
                                      json.dumps({**c, 'hold': True}, default=_jsonable))
                    except Exception as e:  # noqa: BLE001  1回の失敗でブリッジ全体を止めない
                        now = time.time()
                        if now - self._last_err > 5:
                            self._last_err = now
                            log(f'[clock] エラー (続行します): {type(e).__name__}: {e}')
                try:
                    await asyncio.wait_for(self.stop_event.wait(), 1 / 30)
                except asyncio.TimeoutError:
                    pass
        log('[ws] 停止しました')


def make_parser():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument('--source', choices=['audio', 'prolink'], default='audio')
    ap.add_argument('--device', help='音声入力デバイス番号 or 名前の一部 (--list-devices で確認)')
    ap.add_argument('--channel', type=int, help='使う入力チャンネル(0始まり)。省略時はL+R')
    ap.add_argument('--audio-latency', type=float, default=0.0, help='音声経路の追加遅延補正[ms]')
    ap.add_argument('--no-audio', action='store_true')
    ap.add_argument('--no-prolink', action='store_true')
    ap.add_argument('--prolink-device', type=int, default=7, help='名乗る仮想CDJ番号(実機と被らない番号)')
    ap.add_argument('--prolink-ip', help='DJ Link 側NICのIP (自動検出できない時)')
    ap.add_argument('--prolink-relay', type=int, default=0, metavar='PORT',
                    help='DJ Link に自分では参加せず、他のソフトが 127.0.0.1:PORT に転送するパケットを使う')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--debug', action='store_true', help='照合の状態を2秒ごとに表示')
    ap.add_argument('--record', metavar='WAV', help='診断用: 入力音をWAVに保存 (最大 --record-max 秒)')
    ap.add_argument('--record-max', type=float, default=600.0)
    ap.add_argument('--list-devices', action='store_true')
    ap.add_argument('--cache-max', type=float, default=CACHE_MAX_MB, metavar='MB',
                    help='MV 解析キャッシュの上限 (既定 500MB, 0 = 無制限)')
    ap.add_argument('--prefetch', nargs='+', metavar='VIDEO_ID', help='本番前にMV音声を取得・解析しておく (YouTube / ニコニコ動画 / BiliBili の ID か URL)')
    return ap


def main():
    a = make_parser().parse_args()
    global CACHE_MAX_MB
    CACHE_MAX_MB = a.cache_max

    if a.list_devices:
        import sounddevice as sd
        print(sd.query_devices())
        return
    if a.prefetch:
        for v in a.prefetch:
            v = tools.parse_id(v)
            if not tools.valid_id(v):
                log(f'[ref] 動画IDとして読めません: {v}')
                continue
            RefLoader.features(v)
        return

    b = Bridge(a)
    if not a.no_audio:
        dev = int(a.device) if a.device and a.device.isdigit() else a.device
        b.audio = AudioInput(b.matcher, dev, a.channel, a.record, a.record_max)
        b.audio.start()
    if a.source == 'prolink':
        b.ensure_prolink()
    try:
        asyncio.run(b.serve())
    except KeyboardInterrupt:
        pass
    finally:
        b.request_stop()


if __name__ == '__main__':
    main()
