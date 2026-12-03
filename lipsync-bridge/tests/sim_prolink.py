"""ProLink パーサ + ハイブリッド対応付けの検証(合成パケット)。
DJ: 150BPM, ピッチ+3%, 10秒地点でホットキュー(32拍戻る), 20秒で一時停止→22秒再開
MV: 曲よりイントロが12.3秒長い(=尺違い)。対応付けは「音声照合」(ここでは模擬)で学習する。
"""
import os, sys, struct, types
sys.path.insert(0, os.path.join(os.path.dirname(__file__), '..'))
import numpy as np
from prolink import MAGIC, Deck, parse_status, parse_beat, keepalive
from bridge import Bridge

BPM, RATE, MV_INTRO = 150.0, 1.03, 12.3


def status_pkt(dev, playing, beat, master=True):
    b = bytearray(0xd4); b[:10] = MAGIC; b[0x0a] = 0x0a; b[0x21] = dev
    struct.pack_into('>I', b, 0x2c, 1234)
    b[0x89] = (0x40 if playing else 0) | (0x20 if master else 0) | 0x08
    struct.pack_into('>I', b, 0x8c, int(RATE * 0x100000))
    struct.pack_into('>H', b, 0x92, int(BPM * 100))
    struct.pack_into('>I', b, 0xa0, beat)
    return bytes(b)


def beat_pkt(dev):
    b = bytearray(0x60); b[:10] = MAGIC; b[0x0a] = 0x28; b[0x21] = dev
    struct.pack_into('>I', b, 0x54, int(RATE * 0x100000)); struct.pack_into('>H', b, 0x5a, int(BPM * 100))
    return bytes(b)


assert len(keepalive(7, '169.254.1.2', b'\x00' * 6)) == 0x36
st = parse_status(status_pkt(2, True, 17)); assert st['beat'] == 17 and st['master'] and abs(st['rate'] - RATE) < 1e-5

deck = Deck(2)
fake_pl = types.SimpleNamespace(current=lambda now: deck, error=None, pinned=0)


class FakeMatcher:   # 音声照合の模擬: ロック中は真のMV位置を±5ms の誤差で返す
    def __init__(self): self.truth = None; self.hints = []
    def clock(self, now):
        mv = self.truth(now)
        return mv + np.random.uniform(-0.005, 0.005), RATE, True, 0.9, 'track'
    def hint(self, pos, rate, t): self.hints.append((t, pos))
    def set_ref(self, r): pass


args = types.SimpleNamespace(source='prolink', audio_latency=0.0)
br = Bridge.__new__(Bridge)
br.args, br.source, br.pl = args, 'prolink', fake_pl
br.matcher = FakeMatcher(); br.vid = 'x'; br.loader = types.SimpleNamespace(state={'x': 'ready'})
br.map_off = None; br.prev_dj = None; br.jump_hold = 0.0

# DJ 曲上の真の位置(拍1 = 0秒)
spb = 60 / BPM


def dj_truth(t):
    p = 30.0 + min(t, 20) * RATE
    if t >= 10: p -= 32 * spb
    if t >= 22: p += (t - 22) * RATE
    return p


br.matcher.truth = lambda t: dj_truth(t) + MV_INTRO
dt = 0.001
errs, next_status, next_clock = [], 0.0, 0.0
prev_beat = int(dj_truth(0) / spb)
for k in range(int(30 / dt)):
    t = k * dt
    playing = not (20 <= t < 22)
    p = dj_truth(t)
    beat_idx = int(np.floor(p / spb + 1e-9))
    if beat_idx != prev_beat and playing and abs(beat_idx - prev_beat) == 1:
        b = parse_beat(beat_pkt(2)); deck.on_beat(t, b['rate'], b['bpm'])
    prev_beat = beat_idx
    if t >= next_status:
        next_status += 0.2
        s = parse_status(status_pkt(2, playing, beat_idx + 1))
        deck.on_status(t, s['playing'], s['master'], s['on_air'], s['rate'], s['bpm'], s['beat'], s['track'])
    if t >= next_clock:
        next_clock += 1 / 30
        c = br.clock(t)
        if c['mapped']:
            errs.append((t, c['pos'] - (p + MV_INTRO)))

e = np.array(errs)
for a, b, label in ((1, 9.9, '通常'), (10.0, 10.5, 'ホットキュー直後0.5秒'), (10.5, 20, 'ホットキュー後'), (22.0, 30, '一時停止から再開後')):
    sel = np.abs(e[(e[:, 0] >= a) & (e[:, 0] < b), 1])
    print(f'{label:16s} 誤差 mean={sel.mean() * 1000:5.1f}ms max={sel.max() * 1000:5.0f}ms')
print('ホットキュー時に音声照合へヒント:', [f't={t:.2f} mv={x:.2f}' for t, x in br.matcher.hints])
print('学習したオフセット(真値 12.3):', round(br.map_off, 3))
