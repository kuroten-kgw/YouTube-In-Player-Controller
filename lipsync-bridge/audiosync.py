"""音声照合: ライブ入力(DJの出音)と MV 自体の音声を照合して「MV上の現在位置」と「速度」を推定する。

再生時間やメタデータは使わない。MV の音声トラック(イントロ/台詞/尺違い込み)そのものが照合相手。

状態:
  search : 全区間 x 速度候補 を FFT 相互相関で探索(ロック取得 / 見失い時)
           軽量化のため 25fps x 12帯域 の粗い特徴で探し、細かい位置は track に任せる
  track  : 予測位置の近傍だけを細かく照合して alpha-beta フィルタで位置と速度を更新(軽い)
"""
import threading
import time

import numpy as np

from features import FPS, NB, znorm

C0 = 0.032   # フレーム k の中心時刻 = k/FPS + C0 (features.extract の規約)
DT = 4       # 全体探索の時間間引き (100fps -> 25fps)
CF = FPS // DT
SILENT = 1e-4     # これ以下の音量は無音とみなす (-80dB)
BREAK_SEC = 2.0  # これより長い無音は「DJが止めた」、短ければ「曲の中の空白」とまず仮定する
SCORE_MIN, MARGIN_MIN, MARGIN_STRONG = 0.12, 0.04, 0.12   # 全体探索の採用基準


def coarse(f: np.ndarray) -> np.ndarray:
    """全体探索用の粗い特徴: 4フレーム平均 x 隣り合う2帯域平均 (24 -> 12)"""
    L = len(f) // DT * DT
    g = f[len(f) - L:].reshape(-1, DT, NB).mean(axis=1)
    return g.reshape(len(g), NB // 2, 2).mean(axis=2)


def fast_len(n: int) -> int:
    """n 以上で FFT が速い長さ (素因数が 2,3,5 だけ)"""
    best = 1 << int(np.ceil(np.log2(n)))
    p5 = 1
    while p5 < best:
        p35 = p5
        while p35 < best:
            q = p35
            while q < n:
                q *= 2
            best = min(best, q)
            p35 *= 3
        p5 *= 5
    return best


class Reference:
    def __init__(self, vid: str, feats: np.ndarray):
        self.vid = vid
        self.f = znorm(feats)
        self.N = len(self.f)
        self.fc = znorm(coarse(self.f))              # 末尾側にそろえて間引く
        self.off = self.N - len(self.fc) * DT        # 粗いフレーム j は細かいフレーム off+DT*j から
        self.Nc = len(self.fc)
        self.P = fast_len(self.Nc + 16 * CF)
        self.Rf = np.fft.rfft(self.fc, n=self.P, axis=0)


def _resample(x: np.ndarray, r: float) -> np.ndarray:
    """live フレーム列を ref の時間軸へ (ref は live 1フレームあたり r フレーム進む)"""
    L = len(x)
    Lr = int(L * r)
    t = np.arange(Lr) / r
    i0 = np.minimum(t.astype(int), L - 2)
    w = (t - i0)[:, None]
    return x[i0] * (1 - w) + x[i0 + 1] * w


class AudioMatcher:
    SEARCH_RATES = np.round(np.arange(0.90, 1.1001, 0.01), 3)

    def __init__(self, max_sec=12.0, now=time.perf_counter):
        self.now = now
        self.on_event = None      # 診断用: ロック/再ロック/見失い を通知 (msg: str)
        self.search_info = None   # 直近の全体探索の結果 (score, margin, pos, rate)
        self.lock = threading.Lock()
        self.ref: Reference | None = None
        self.maxL = int(max_sec * FPS)
        self.live = np.zeros((0, NB), np.float32)
        self.live_t = 0.0        # live 末尾フレームに対応する時刻(perf_counter)
        self.rms = 0.0
        self.sound_t = 0.0       # 最後に音が鳴っていた時刻
        self.silent = False      # 無音が続いている (DJが止めた or 曲の中の空白)
        self.stop_pos = 0.0      # 音が止んだ瞬間の MV 位置
        self.reset()

    def reset(self):
        self.state = 'search'
        self.pos = 0.0            # MV上の位置 [s] @ self.t
        self.rate = 1.0
        self.t = self.now()
        self.conf = 0.0
        self.misses = 0
        self.lock_score = 0.0
        self.cand = None          # 再ロック候補(2回連続一致で採用)
        self.last_search = 0.0
        self.jumped = 0
        self.cur_score = 0.0
        self.lost_at = None
        self.tail_lock = 0.0
        self.alt = None           # 無音明けの、もう一つの可能性 (位置, 時刻)
        self.fresh = False        # ロック直後 (最初の track で基準スコアを決める)
        self.search_fails = 0     # 探索が空振りした回数 (多いほど探索間隔を空ける)

    def set_ref(self, ref: Reference | None):
        with self.lock:
            self.ref = ref
            self.reset()

    def hint(self, pos: float, rate: float, t: float):
        """外部(ProLink)が「MVはここに飛んだはず」と教える。音声の再探索を待たずに追従を続ける"""
        with self.lock:
            if self.state != 'track':
                return
            self.pos, self.rate, self.t = pos, rate, t
            self.stop_pos, self.alt = pos, None
            self.misses, self.cand = 0, None

    # ---- 入力 ----
    def push(self, flux: np.ndarray, t_end: float, rms: float):
        """t_end: 最後のフレーム中心に対応する時刻 (= ブロック到着時刻 - FeatureExtractor.lag)"""
        with self.lock:
            self.live = np.vstack([self.live, flux])[-self.maxL:]
            self.live_t = t_end
            self.rms = 0.9 * self.rms + 0.1 * rms
            if rms > SILENT:
                if self.silent:
                    self._resume(flux, t_end)
                self.sound_t = t_end
            elif not self.silent and self.rms <= SILENT:
                self.silent = True
                self.stop_pos = self.pos + self.rate * (self.sound_t - self.t)

    def _resume(self, flux, t):
        """無音が明けた。DJ が止めていたなら「止めた位置」から、曲の中の空白なら「進んだ位置」から続く。
        長さで仮に決め、もう片方も覚えておいて、音が届いてから _track で確かめる (lock 中に呼ぶ)"""
        self.silent = False
        self.live = self.live[len(self.live) - len(flux):]   # 無音の部分は照合に使わない
        if self.state != 'track':
            return
        going = (self.pos + self.rate * (t - self.t), t)
        stopped = (self.stop_pos, t)
        (self.pos, self.t), self.alt = (stopped, going) if t - self.sound_t >= BREAK_SEC else (going, stopped)
        self.misses, self.cand = 0, None

    # ---- 出力 ----
    def clock(self, now: float):
        with self.lock:
            playing = self.state == 'track' and not self.silent
            pos = self.pos + self.rate * (now - self.t) if playing else self.stop_pos if self.state == 'track' else self.pos
            # numpy の型が混ざると JSON にできないので Python の型にそろえる
            return float(pos), float(self.rate), playing, float(self.conf), self.state

    # ---- 照合本体(ワーカースレッドから定期的に呼ぶ) ----
    def step(self):
        with self.lock:
            ref, live, t_end, silent = self.ref, self.live.copy(), self.live_t, self.silent
        if ref is None or silent or self.rms < SILENT:   # 無音: 止めておく
            return
        if self.state == 'track' and len(live) >= 1.5 * FPS:
            self._track(ref, live, t_end)
        # 無音明けは、別の場所から再開したことに早く気づけるよう 2秒分から探す (採用には複数回の一致が必要)
        if len(live) < (2 if self.state == 'track' else 3) * FPS:
            return
        now = self.now()
        if self.state != 'track' or self.misses >= 2:
            # 合わない(別の曲が流れている等)間は探索間隔を 0.5秒 → 最大1秒 まで空けて CPU を節約
            if now - self.last_search > min(1.0, 0.5 * 1.5 ** self.search_fails):
                self.last_search = now
                # 見失った直後は飛ぶ前の音を含めないよう短い窓で、時間が経つほど長い窓で
                lost_for = now - self.lost_at if self.lost_at else 99.0
                self._search(ref, live, t_end, float(np.clip(lost_for + 2.0, 3.0, 10.0)))
        elif now - self.last_search > 1.0:
            # ロック中も裏で全体探索(2秒窓・現在テンポのみ=軽い): ホットキュー/ループで飛んだのを検出
            self.last_search = now
            self._search(ref, live, t_end, 2, rates=(self.rate,))

    def _search(self, ref, live, t_end, win_sec, rates=None):
        n = min(len(live), int(win_sec * FPS)) // DT * DT
        x = znorm(coarse(live[-n:]))
        nb = x.shape[1]
        best = (-1e9, 0, 1.0, None, 0)
        for r in (self.SEARCH_RATES if rates is None else rates):
            xr = znorm(_resample(x, r))
            Lr = len(xr)
            if Lr >= ref.Nc:
                continue
            Xf = np.fft.rfft(xr, n=ref.P, axis=0)
            c = np.fft.irfft((ref.Rf * np.conj(Xf)).sum(axis=1), n=ref.P)[: ref.Nc - Lr] / (Lr * nb)
            k = int(np.argmax(c))
            if c[k] > best[0]:
                best = (float(c[k]), k, float(r), c, Lr)
        score, k, r, c, Lr = best
        if c is None:
            return
        c2 = c.copy()
        c2[max(0, k - CF): k + CF] = -1e9      # 2番目のピーク(サビの繰り返し等)との差
        margin = score - float(c2.max()) if len(c2) > 2 * CF else score
        # 粗いフレームの中心は 4フレーム束の真ん中(1.5フレーム目)。live 側の末尾ずれ分も r 倍して足す
        to_pos = lambda kk: (ref.off + DT * (kk + Lr - 1) + 1.5 + 1.5 * r) / FPS + C0  # noqa: E731
        end_pos = to_pos(k)
        self.search_info = (score, margin, end_pos, r)
        ok = score > SCORE_MIN and margin > MARGIN_MIN
        if not ok:
            self.search_fails += 1
            return
        self.search_fails = 0
        if self.state == 'track' and self.misses < 2:
            pred = self.pos + self.rate * (t_end - self.t)
            kp = int(round(((pred - C0) * FPS - 1.5 - 1.5 * r - ref.off) / DT)) - Lr + 1
            here = float(c[max(0, kp - 2): kp + 3].max()) if 0 <= kp < len(c) else -1.0
            if abs(pred - end_pos) < 0.5 or score < here + 0.15:
                self.cand = None   # 今のロックと一致 or 決定的に良くはない
                return
        # 連続で同じ場所(経過時間込み)を指したら採用 = 誤ロック防止
        #   はっきりした一致(margin>=0.12)は2回、弱い一致は3回
        need = 2 if margin >= MARGIN_STRONG else 3
        if self.cand:
            cp, cr, ct, cnt = self.cand
            if abs((cp + cr * (t_end - ct)) - end_pos) < 0.15 and cnt + 1 < need:
                self.cand = (end_pos, r, t_end, cnt + 1)
                return
            if abs((cp + cr * (t_end - ct)) - end_pos) < 0.15:
                with self.lock:
                    jumped = self.state == 'track' and abs(self.pos + self.rate * (t_end - self.t) - end_pos) > 1.0
                    self.pos, self.rate, self.t = end_pos, r, t_end
                    self.state, self.misses = 'track', 0
                    self.fresh = True        # 基準スコアは最初の track で(細かい特徴で)決める
                    self.lost_at = None
                    self.conf = min(1.0, margin * 5)
                    self.jumped += int(jumped)
                self.cand = None
                self._event(f"{'RELOCK' if jumped else 'LOCK'} MV {end_pos:.2f}s x{r:.3f} score={score:.2f} margin={margin:.2f}")
                return
        self.cand = (end_pos, r, t_end, 1)

    def _event(self, msg):
        if self.on_event:
            try:
                self.on_event(msg)
            except Exception:  # noqa: BLE001
                pass

    def _match(self, ref, x, pred):
        """予測位置の近傍だけを細かく照合する → (スコア, 位置, 速度, 直近1秒の一致度)"""
        best = (-1e9, 0.0, self.rate, 0.0)
        for dr in (-0.01, -0.005, 0.0, 0.005, 0.01):
            r = self.rate + dr
            xr = znorm(_resample(x, r))
            Lr = len(xr)
            k0 = int(round((pred - C0) * FPS)) - Lr + 1
            lo, hi = max(0, k0 - 30), min(ref.N - Lr, k0 + 30)
            if hi <= lo:
                continue
            seg = ref.f[lo: hi + Lr]
            win = np.lib.stride_tricks.sliding_window_view(seg, (Lr, NB))[:, 0]
            c = np.einsum('kln,ln->k', win, xr) / (Lr * NB)
            i = int(np.argmax(c))
            frac = 0.0
            if 0 < i < len(c) - 1:      # 放物線補間で 10ms 以下の精度に
                a, b, d = c[i - 1], c[i], c[i + 1]
                den = a - 2 * b + d
                frac = 0.5 * (a - d) / den if den < 0 else 0.0
            if c[i] > best[0]:
                T = min(FPS, Lr)  # 直近1秒だけの一致度(飛んだ直後を素早く検出するため)
                tail = float((ref.f[lo + i + Lr - T: lo + i + Lr] * xr[-T:]).sum()) / (T * NB)
                best = (float(c[i]), (lo + i + frac + Lr - 1) / FPS + C0, r, tail)
        return best

    def _track(self, ref, live, t_end):
        x = live[-4 * FPS:]
        pred = self.pos + self.rate * (t_end - self.t)
        best = self._match(ref, x, pred)
        resumed = self.alt is not None
        if resumed:                     # 無音明け: もう一つの可能性の方が合っていれば、そちらに移る
            p2 = self.alt[0] + self.rate * (t_end - self.alt[1])
            other = self._match(ref, x, p2)
            with self.lock:
                if other[0] > best[0]:
                    best, pred = other, p2
                    (self.pos, self.t) = self.alt
                self.alt = None
        score, meas, r, tail = best
        self.cur_score = score
        if self.fresh:
            self.fresh = False
            self.lock_score, self.tail_lock = score, tail
        if score < max(0.08, 0.45 * self.lock_score) or tail < max(0.05, 0.35 * self.tail_lock):
            self.misses += 1
            self.conf *= 0.8
            if self.misses == 2:
                self.lost_at = self.now() - 0.5
            if self.misses > 12:           # 約3秒見失ったら探索からやり直し
                with self.lock:
                    self.state = 'search'
                self._event(f'LOST (score={score:.2f} / lock={self.lock_score:.2f})')
            return
        with self.lock:
            dt = max(1e-3, t_end - self.t)
            e = meas - pred
            if abs(e) > 0.5:
                self.misses += 1
                return
            if resumed:                 # 無音明けのずれは位置の誤差。テンポが変わったとはみなさない
                self.pos = meas
            else:
                self.pos = pred + 0.5 * e
                self.rate = float(np.clip(self.rate + 0.08 * e / dt + 0.1 * (r - self.rate), 0.5, 2.0))
            self.t = t_end
            self.misses = 0
            self.lock_score = 0.95 * self.lock_score + 0.05 * score
            self.tail_lock = 0.9 * self.tail_lock + 0.1 * tail
            self.conf = min(1.0, 0.8 * self.conf + 0.2 * min(1.0, score / max(1e-6, self.lock_score)))
