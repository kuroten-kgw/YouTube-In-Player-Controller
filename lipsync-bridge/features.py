"""音声特徴量: 100fps / 24帯域の「ハイパス済み対数エネルギー」。

- オンセット(フラックス)だけだとビートグリッドが支配的で「どの小節か」を区別できないため、
  メロディ・音色の変化を含む帯域エネルギーの時間変化を使う
- 約0.5秒のハイパスで、DJのEQ/ゲイン操作や会場の周波数特性(定常的な差)を打ち消す
- サンプリングレートが違っても同じ時間/周波数スケールになる
  (リファレンス=16kHzデコード, ライブ=オーディオIFのネイティブレート)
- 音量の急変に強くする (v2):
  * パワーを窓長で正規化し、-80dB 付近に下限 → 無音〜小音量で値が暴れない
  * フレームごとに全帯域の平均を引く → マイクの自動ゲイン/ノイズゲートによる「音量だけの変化」を無視
  * 値をクリップ → 鳴り始め等の一瞬が照合全体を支配しない
"""
import numpy as np

FPS = 100
NB = 24
EDGES = np.geomspace(100.0, 6000.0, NB + 1)
HP_ALPHA = 1.0 / 50.0     # ハイパスの時定数 ≒ 0.5秒
FEAT_VERSION = 2          # 特徴量の仕様を変えたら上げる (キャッシュの作り直し)
POWER_FLOOR = 1e-8        # 正規化パワーの下限 (≒ -80dB)
CLIP = 2.5                # ハイパス後の値の上限 (自然対数で ≒ ±22dB)


class FeatureExtractor:
    def __init__(self, sr: int):
        self.sr = sr
        self.hop = sr / FPS                     # 非整数でもOK(累積位置で管理)
        self.n = int(round(sr * 0.064))
        self.win = np.hanning(self.n).astype(np.float32)
        self.pnorm = 1.0 / float(self.win.sum()) ** 2   # フルスケールの正弦波 ≒ 0.25 になる
        freqs = np.fft.rfftfreq(self.n, 1.0 / sr)
        m = np.zeros((len(freqs), NB), np.float32)
        for b in range(NB):
            sel = (freqs >= EDGES[b]) & (freqs < EDGES[b + 1])
            if not sel.any():                   # 低域で bin が無い帯域は最寄り bin
                sel = np.abs(freqs - np.sqrt(EDGES[b] * EDGES[b + 1])) == np.abs(freqs - np.sqrt(EDGES[b] * EDGES[b + 1])).min()
            m[sel, b] = 1.0 / sel.sum()
        self.M = m
        self.buf = np.zeros(0, np.float32)
        self.next = 0.0          # buf 内の次フレーム開始位置
        self.ema = None
        self.lag = 0.0           # 最後に返したフレームの「中心」が、入力末尾から何秒前か

    def push(self, x: np.ndarray) -> np.ndarray:
        """モノラル float32 を追加し、確定したフレーム (k, NB) を返す"""
        self.buf = np.concatenate([self.buf, x.astype(np.float32, copy=False)])
        starts = []
        p = self.next
        while int(p) + self.n <= len(self.buf):
            starts.append(int(p))
            p += self.hop
        if not starts:
            return np.zeros((0, NB), np.float32)
        idx = np.asarray(starts)[:, None] + np.arange(self.n)[None, :]
        frames = self.buf[idx] * self.win
        spec = np.abs(np.fft.rfft(frames, axis=1)).astype(np.float32) ** 2
        loge = np.log((spec @ self.M) * self.pnorm + POWER_FLOOR)
        loge -= loge.mean(axis=1, keepdims=True)          # 全体の音量(ゲイン)を取り除き、音色の形だけ残す
        out = np.empty_like(loge)
        ema = loge[0].copy() if self.ema is None else self.ema
        for i in range(len(loge)):
            out[i] = loge[i] - ema
            ema += HP_ALPHA * (loge[i] - ema)
        self.ema = ema
        np.clip(out, -CLIP, CLIP, out=out)
        self.lag = (len(self.buf) - starts[-1] - self.n / 2) / self.sr
        cut = int(p)
        self.buf = self.buf[cut:]
        self.next = p - cut
        return out.astype(np.float32)


def extract(x: np.ndarray, sr: int) -> np.ndarray:
    """オフライン抽出。フレーム k の中心 = k/FPS + 0.032s (ライブ側も同じ規約)"""
    fe = FeatureExtractor(sr)
    out = [fe.push(x[i:i + sr * 10]) for i in range(0, len(x), sr * 10)]
    return np.vstack(out) if out else np.zeros((0, NB), np.float32)


def znorm(f: np.ndarray) -> np.ndarray:
    f = f - f.mean(axis=0, keepdims=True)
    s = f.std(axis=0, keepdims=True)
    return (f / np.maximum(s, 1e-6)).astype(np.float32)
