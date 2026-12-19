"""音声照合のオフライン検証。
合成した「MV音声」(イントロ+Aメロ+サビ x2 の繰り返し構造)に対して、
DJ側 = 別尺(イントロ無し) / テンポ+4%→-3% / ノイズ / 途中で別曲が混ざる / ホットキューで戻る
をシミュレートし、推定した MV 位置の誤差を測る。
"""
import sys, os, time
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import numpy as np
from features import FeatureExtractor, extract
from audiosync import AudioMatcher, Reference

rng = np.random.default_rng(1)
SR_REF, SR_LIVE = 16000, 48000


def section(sec, seed, sr):
    r = np.random.default_rng(seed)
    n = int(sec * sr); y = np.zeros(n, np.float32); t = np.arange(n) / sr
    beat = 60 / 150
    for b in np.arange(0, sec, beat / 2):
        i = int(b * sr)
        if r.random() < 0.8:  # ドラム
            L = int(0.08 * sr); env = np.exp(-np.arange(L) / (0.015 * sr))
            y[i:i + L] += (r.standard_normal(L) * env * (0.6 if r.random() < 0.5 else 0.3))[: n - i]
        if r.random() < 0.6:  # メロディ
            f = 220 * 2 ** (r.integers(0, 24) / 12); L = int(beat / 2 * sr)
            seg = np.sin(2 * np.pi * f * np.arange(L) / sr) * np.exp(-np.arange(L) / (0.2 * sr)) * 0.3
            y[i:i + L] += seg[: n - i]
    return y


def song(sr, intro=True):
    A, S, B = section(16, 10, sr), section(16, 11, sr), section(12, 12, sr)
    A2 = A + section(16, 13, sr) * 0.5       # 2番Aメロ: オケ同じで歌が違う
    S3 = S + section(16, 14, sr) * 0.3       # ラスサビ: 少しアレンジ違い
    parts = ([section(12, 9, sr)] if intro else []) + [A, S, B, A2, S, S3]  # 1,2番サビは完全コピペ
    return np.concatenate(parts)


# MV音声(イントロ12秒付き) と DJ音源(イントロ無し = 尺違い)
mv = song(SR_REF, intro=True)
_dj16 = song(SR_REF, intro=False)
dj = np.interp(np.arange(int(len(_dj16) * 3)) / 3, np.arange(len(_dj16)), _dj16).astype(np.float32)
INTRO = 12.0
ref = Reference('test', extract(mv, SR_REF))

# DJ再生計画: dj音源位置(秒) を時間ごとに。テンポ変化+ホットキュー
dt = 0.01
plan_pos, p, r = [], 2.0, 1.04
for k in range(int(60 / dt)):
    t = k * dt
    if 30 <= t < 30 + dt: r = 0.97
    if 45 <= t < 45 + dt: p -= 16.0      # ホットキューで16秒戻る
    plan_pos.append(p); p += r * dt
plan_pos = np.array(plan_pos)

# ライブ音声生成(テンポ変化はリサンプルで近似=ピッチも変わる厳しめ条件)
idx = plan_pos * SR_LIVE
live = np.interp(np.arange(len(plan_pos) * int(SR_LIVE * dt)) / (SR_LIVE * dt) , np.arange(len(plan_pos)), idx)
live = np.interp(live, np.arange(len(dj)), dj).astype(np.float32)
live += rng.standard_normal(len(live)).astype(np.float32) * 0.05           # 会場ノイズ
other = section(60, 99, SR_LIVE)[: len(live)]
mix = np.clip((np.arange(len(live)) / SR_LIVE - 20) / 5, 0, 1) * np.clip((28 - np.arange(len(live)) / SR_LIVE) / 3, 0, 1)
live += other * mix.astype(np.float32) * 0.8                               # 20-28秒で別曲が被る

sim_t = [0.0]
m = AudioMatcher(now=lambda: sim_t[0])
m.set_ref(ref)
fe = FeatureExtractor(SR_LIVE)
blk = 480
errs, first_lock, cpu = [], None, 0.0
next_step = 0.0
for i in range(0, len(live) - blk, blk):
    t = (i + blk) / SR_LIVE
    sim_t[0] = t
    x = live[i:i + blk]
    f = fe.push(x)
    m.push(f, t - fe.lag, float(np.sqrt(np.mean(x * x))))
    if t >= next_step:
        next_step += 0.25
        c0 = time.perf_counter(); m.step(); cpu += time.perf_counter() - c0
        pos, rate, playing, conf, st = m.clock(t)
        truth = plan_pos[min(len(plan_pos) - 1, int(t / dt))] + INTRO
        if playing and first_lock is None: first_lock = t
        if playing: errs.append((t, pos - truth, rate, conf))
        if abs(t - round(t)) < 0.01 and int(round(t)) % 5 == 0:
            print(f't={t:5.1f} truthMV={truth:6.2f} est={pos:6.2f} err={(pos - truth) * 1000:+7.0f}ms rate={rate:.3f} conf={conf:.2f} {st}')

rec = [x[0] for x in errs if x[0] >= 45 and abs(x[1]) < 0.1]
print(f'ホットキュー後の復帰: {rec[0] - 45:.2f}s' if rec else '復帰せず')
e = np.array([abs(x[1]) for x in errs if not (45 <= x[0] < (rec[0] if rec else 99)) and not (x[0] < first_lock + 1)])
print(f'\n初回ロック {first_lock:.2f}s / 誤差 median={np.median(e) * 1000:.0f}ms p95={np.percentile(e, 95) * 1000:.0f}ms max={e.max() * 1000:.0f}ms')
print(f'再ロック(ジャンプ)回数 {m.jumped} (期待値 1)')
print(f'照合CPU合計 {cpu:.2f}s / 実時間 {len(live) / SR_LIVE:.0f}s')
