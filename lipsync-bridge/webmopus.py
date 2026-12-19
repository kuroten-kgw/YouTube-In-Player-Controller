"""YouTube の音声 (WebM/Opus) を libopus だけでデコードする。

exe 版で FFmpeg 一式 (約65MB) を同梱しないための最小実装。
WebM(Matroska) から Opus のフレームを取り出し、libopus (約0.5MB) で 48kHz モノラルに
デコード、ローパス後に間引いて目的のサンプルレートにする。
"""
import ctypes
import glob
import os
import sys

import numpy as np

MASTER = {0x18538067, 0x1654AE6B, 0xAE, 0x1F43B675, 0xA0}   # Segment, Tracks, TrackEntry, Cluster, BlockGroup


def _vint(b, p, keep_marker):
    first = b[p]
    n = 1
    while n <= 8 and not first & (0x80 >> (n - 1)):
        n += 1
    if n > 8:
        raise ValueError('WebM の解析に失敗')
    v = first if keep_marker else first & ((0x80 >> (n - 1)) - 1)
    for i in range(1, n):
        v = (v << 8) | b[p + i]
    unknown = not keep_marker and v == (1 << (7 * n)) - 1
    return v, p + n, unknown


def _laced(b, p, end, lacing):
    """Block のレーシングを解いてフレームの一覧を返す"""
    if lacing == 0:
        return [b[p:end]]
    count = b[p] + 1
    p += 1
    sizes = []
    if lacing == 1:          # Xiph
        for _ in range(count - 1):
            s = 0
            while True:
                s += b[p]; p += 1
                if b[p - 1] != 255:
                    break
            sizes.append(s)
    elif lacing == 3:        # EBML
        s, p, _ = _vint(b, p, False)
        sizes.append(s)
        for _ in range(count - 2):
            start = p
            d, p, _ = _vint(b, p, False)
            n = p - start
            s += d - ((1 << (7 * n - 1)) - 1)
            sizes.append(s)
    else:                    # 固定長
        sizes = [(end - p) // count] * (count - 1)
    sizes.append(end - p - sum(sizes))
    out = []
    for s in sizes:
        out.append(b[p:p + s]); p += s
    return out


def opus_frames(data):
    """WebM のバイト列 → (Opus パケットのリスト, pre_skip)"""
    b = memoryview(data)
    p, n = 0, len(b)
    tracks, cur, audio = [], None, None
    frames = []
    while p < n:
        eid, p, _ = _vint(b, p, True)
        size, p, unknown = _vint(b, p, False)
        if eid in MASTER:
            if eid == 0xAE:
                cur = {}
                tracks.append(cur)
            elif eid == 0x1F43B675 and audio is None:
                a = [t for t in tracks if t.get('type') == 2 and t.get('codec') == 'A_OPUS']
                if not a:
                    raise ValueError('Opus の音声トラックがありません')
                audio = a[0]
            continue                       # 中に入る (サイズ不明でも可)
        end = n if unknown else min(n, p + size)
        if cur is not None and audio is None:
            if eid == 0xD7:
                cur['num'] = int.from_bytes(b[p:end], 'big')
            elif eid == 0x83:
                cur['type'] = int.from_bytes(b[p:end], 'big')
            elif eid == 0x86:
                cur['codec'] = bytes(b[p:end]).decode('ascii', 'replace')
            elif eid == 0x63A2:
                cur['priv'] = bytes(b[p:end])
        if eid in (0xA3, 0xA1) and audio is not None:   # SimpleBlock / Block
            tn, q, _ = _vint(b, p, False)
            if tn == audio.get('num'):
                frames += _laced(b, q + 3, end, (b[q + 2] >> 1) & 3)
        p = end
    if audio is None:
        raise ValueError('音声データがありません')
    priv = audio.get('priv', b'')
    pre_skip = int.from_bytes(priv[10:12], 'little') if priv[:8] == b'OpusHead' else 0
    return frames, pre_skip


_lib = None


def _find_lib():
    names = ['libopus-0.dll', 'libopus.dll', 'opus.dll']
    dirs = [getattr(sys, '_MEIPASS', ''), os.path.dirname(os.path.abspath(__file__))]
    for d in dirs:
        for nm in names:
            if d and os.path.exists(os.path.join(d, nm)):
                return os.path.join(d, nm)
    try:   # スクリプト版: PyAV 同梱の libopus を借りる
        import importlib.util
        spec = importlib.util.find_spec('av')
        if spec and spec.origin:
            hits = glob.glob(os.path.join(os.path.dirname(os.path.dirname(spec.origin)), 'av.libs', 'libopus*.dll'))
            if hits:
                return hits[0]
    except Exception:  # noqa: BLE001
        pass
    return None


def available():
    global _lib
    if _lib is None:
        path = _find_lib()
        if not path:
            return False
        lib = ctypes.CDLL(path)
        lib.opus_decoder_create.restype = ctypes.c_void_p
        lib.opus_decoder_create.argtypes = [ctypes.c_int32, ctypes.c_int, ctypes.POINTER(ctypes.c_int)]
        lib.opus_decode_float.restype = ctypes.c_int
        lib.opus_decode_float.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int32,
                                          ctypes.c_void_p, ctypes.c_int, ctypes.c_int]
        lib.opus_decoder_destroy.argtypes = [ctypes.c_void_p]
        _lib = lib
    return True


def decode_file(path, sr):
    """WebM/Opus ファイル → モノラル float32 (sr は 48000 の約数)"""
    if not available():
        raise RuntimeError('libopus が見つかりません')
    with open(path, 'rb') as f:
        frames, pre_skip = opus_frames(f.read())
    err = ctypes.c_int(0)
    dec = _lib.opus_decoder_create(48000, 1, ctypes.byref(err))   # ステレオでも 1ch に混ぜて出す
    if err.value != 0 or not dec:
        raise RuntimeError(f'opus_decoder_create error {err.value}')
    buf = np.zeros(5760, np.float32)
    out = []
    try:
        for fr in frames:
            data = bytes(fr)
            k = _lib.opus_decode_float(dec, data, len(data), buf.ctypes.data, 5760, 0)
            if k > 0:
                out.append(buf[:k].copy())
    finally:
        _lib.opus_decoder_destroy(dec)
    x = np.concatenate(out)[pre_skip:] if out else np.zeros(0, np.float32)
    f = 48000 // sr
    if f > 1:   # ローパス (窓付き sinc) → 間引き
        m = 48
        t = np.arange(-m, m + 1)
        h = np.sinc(t * 0.9 / f) * np.blackman(2 * m + 1)
        h = (h / h.sum()).astype(np.float32)
        x = np.convolve(x, h)[m:m + len(x)][::f]
    return x.astype(np.float32)
