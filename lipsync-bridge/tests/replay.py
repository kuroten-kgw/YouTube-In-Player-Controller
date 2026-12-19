"""診断: --record で録った入力音を、照合エンジンにそのまま通して何が起きているかを見る。

  python -B tests\replay.py 録音.wav VIDEO_ID

出力:
  1) 10秒ごとの「全区間探索」: その10秒の音が MV のどこに一番似ているか(score)と、2番目との差(margin)
     → score が 0.12 未満 / margin が 0.04 未満ばかりなら「入力音がMVの音と照合できていない」
  2) 実際の追従の経過 (ブリッジと同じ処理)
"""
import os
import sys
sys.dont_write_bytecode = True
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
import numpy as np
from audiosync import AudioMatcher, Reference
from bridge import RefLoader
from features import FPS, FeatureExtractor, extract


def read_wav(path):
    """ヘッダの長さが未確定(強制終了した録音)でも読めるように自前で読む"""
    b = open(path, 'rb').read()
    sr = int.from_bytes(b[24:28], 'little')
    ch = int.from_bytes(b[22:24], 'little')
    i = b.find(b'data') + 8
    x = np.frombuffer(b[i: i + (len(b) - i) // 2 * 2], '<i2').astype(np.float32) / 32768
    return x.reshape(-1, ch).mean(axis=1) if ch > 1 else x, sr


def main():
    wav, vid = sys.argv[1], sys.argv[2]
    x, sr = read_wav(wav)
    ref = Reference(vid, RefLoader.features(vid))
    print(f'入力: {len(x) / sr:.1f}s @ {sr}Hz  レベル {20 * np.log10(np.sqrt(np.mean(x * x)) + 1e-9):.1f}dBFS  /  MV: {ref.N / FPS:.1f}s')

    print('\n== 1) 10秒ごとの全区間探索 ==')
    probe = AudioMatcher()
    probe.ref = ref
    F = extract(x, sr)
    for s in range(0, max(1, len(F) - 3 * FPS), 10 * FPS):
        seg = F[s: s + 10 * FPS]
        probe.search_info = None
        probe.state, probe.cand, probe.misses = 'search', None, 0
        probe._search(ref, seg, 0.0, 10)
        si = probe.search_info
        lvl = 20 * np.log10(np.sqrt(np.mean(x[s * sr // FPS: (s + 10 * FPS) * sr // FPS] ** 2)) + 1e-9)
        if si:
            sc, mg, pos, r = si
            ok = 'OK ' if sc > 0.12 and mg > 0.04 else 'NG '
            print(f'  入力 {s / FPS:6.1f}s〜  {lvl:6.1f}dBFS  {ok} MV {pos - len(seg) / FPS * r:7.2f}s付近  x{r:.2f}  score={sc:.2f} margin={mg:.2f}')

    print('\n== 2) 追従の経過 (ブリッジと同じ処理) ==')
    t_now = [0.0]
    m = AudioMatcher(now=lambda: t_now[0])
    m.on_event = lambda msg: print(f'  t={t_now[0]:6.2f}  [match] {msg}')
    m.set_ref(ref)
    fe = FeatureExtractor(sr)
    blk = sr // 100
    nxt, nprint = 0.0, 0.0
    for i in range(0, len(x) - blk, blk):
        t = (i + blk) / sr
        t_now[0] = t
        xb = x[i: i + blk]
        m.push(fe.push(xb), t - fe.lag, float(np.sqrt(np.mean(xb * xb))))
        if t >= nxt:
            nxt += 0.25
            m.step()
        if t >= nprint:
            nprint += 2.0
            pos, rate, playing, conf, st = m.clock(t)
            print(f'  t={t:6.2f}  state={st:6s} MV={pos:7.2f}s x{rate:.3f} conf={conf:.2f} track_score={m.cur_score:.2f}')


if __name__ == '__main__':
    main()
