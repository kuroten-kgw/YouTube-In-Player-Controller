"""Windows 標準の Media Foundation で AAC/MP4 などの音声をデコードする (ニコニコ動画の音声用)。

exe に FFmpeg を同梱しないための実装。ctypes だけで動き、追加ファイルは不要。
"""
import ctypes
import os
import struct
import sys
import uuid
from ctypes import POINTER, byref, c_int64, c_uint32, c_ulong, c_void_p

import numpy as np

MF_VERSION = 0x00020070
FIRST_AUDIO = 0xFFFFFFFD
ALL_STREAMS = 0xFFFFFFFE
FLAG_ERROR, FLAG_EOS = 0x1, 0x2


def _guid(s):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(s).bytes_le)


MT_MAJOR = _guid('48eba18e-f8c9-4687-bf11-0a74c9f96a8f')
MT_SUB = _guid('f7e34c9a-42e8-4714-b74b-cb29d72c35e5')
MT_CHANNELS = _guid('37e48bf5-645e-4c5b-89de-ada9e29b696a')
MT_RATE = _guid('5faeeae7-0290-4c31-9e8a-c534f68d9dba')
AUDIO = _guid('73647561-0000-0010-8000-00aa00389b71')
FLOAT = _guid('00000003-0000-0010-8000-00aa00389b71')


_protos = {}   # 関数の型は使い回す (1曲で数万回呼ぶので、毎回作ると遅い)


def _proto(restype, *types):
    key = (restype, *types)
    if key not in _protos:
        _protos[key] = ctypes.WINFUNCTYPE(restype, c_void_p, *types)
    return _protos[key]


def _method(obj, index):
    table = ctypes.cast(obj, _PTABLE)[0]
    return table[index]


_PTABLE = POINTER(POINTER(c_void_p))


def _call(obj, index, types, *args):
    """COM の仮想関数表を番号で呼ぶ。失敗したら OSError"""
    hr = _proto(ctypes.c_long, *types)(_method(obj, index))(obj, *args)
    if hr < 0:
        raise OSError(f'Media Foundation 0x{hr & 0xFFFFFFFF:08X}')
    return hr


def _release(obj):
    if obj:
        _proto(c_ulong)(_method(obj, 2))(obj)


def _check(hr):
    if hr < 0:
        raise OSError(f'Media Foundation 0x{hr & 0xFFFFFFFF:08X}')


def available():
    if sys.platform != 'win32':
        return False
    try:   # Windows の N エディションには入っていない
        ctypes.WinDLL('mfplat')
        ctypes.WinDLL('mfreadwrite')
        return True
    except OSError:
        return False


def _boxes(d, pos, end):
    while pos + 8 <= end:
        size, kind, head = struct.unpack_from('>I', d, pos)[0], d[pos + 4:pos + 8], 8
        if size == 1 and pos + 16 <= end:
            size, head = struct.unpack_from('>Q', d, pos + 8)[0], 16
        elif size == 0:
            size = end - pos
        if size < head or pos + size > end:
            return
        yield kind, pos + head, pos + size
        pos += size


def _child(d, box, *names):
    for name in names:
        box = next(((a, b) for k, a, b in _boxes(d, *box) if k == name), None) if box else None
    return box


def priming_sec(path):
    """分割 MP4 の編集リスト(elst)が指す、先頭の余白 [秒]。

    AAC はエンコード時に先頭へ余白が入る (例: 2048 サンプル = 46ms)。ブラウザはこれを除いた時刻で
    再生するが、Media Foundation は分割 MP4 の編集リストを無視するので自分で除く。
    """
    with open(path, 'rb') as f:
        d = f.read(1 << 20)   # moov は先頭にある
    moov = _child(d, (0, len(d)), b'moov')
    if not moov or not _child(d, moov, b'mvex'):
        return 0.0
    for kind, a, b in _boxes(d, *moov):
        if kind != b'trak':
            continue
        hdlr = _child(d, (a, b), b'mdia', b'hdlr')
        if not hdlr or d[hdlr[0] + 8:hdlr[0] + 12] != b'soun':
            continue
        elst, mdhd = _child(d, (a, b), b'edts', b'elst'), _child(d, (a, b), b'mdia', b'mdhd')
        if not elst or not mdhd or not struct.unpack_from('>I', d, elst[0] + 4)[0]:
            return 0.0
        media = struct.unpack_from('>q', d, elst[0] + 16)[0] if d[elst[0]] else struct.unpack_from('>i', d, elst[0] + 12)[0]
        scale = struct.unpack_from('>I', d, mdhd[0] + (20 if d[mdhd[0]] else 12))[0]
        return media / scale if media > 0 and scale else 0.0
    return 0.0


def decode_file(path, sr):
    """音声ファイル → モノラル float32 (sr Hz)。先頭 = ブラウザでの再生位置 0 秒"""
    pcm = _decode(path, sr)
    return pcm[int(round(priming_sec(path) * sr)):]


def _decode(path, sr):
    ole, plat, rw = ctypes.WinDLL('ole32'), ctypes.WinDLL('mfplat'), ctypes.WinDLL('mfreadwrite')
    com = ole.CoInitializeEx(None, 0)
    reader, mtype = c_void_p(), c_void_p()
    started = False
    try:
        _check(plat.MFStartup(MF_VERSION, 1))
        started = True
        _check(rw.MFCreateSourceReaderFromURL(ctypes.c_wchar_p(os.path.abspath(path)), None, byref(reader)))
        _call(reader, 4, [c_uint32, ctypes.c_int], ALL_STREAMS, 0)
        _call(reader, 4, [c_uint32, ctypes.c_int], FIRST_AUDIO, 1)
        _check(plat.MFCreateMediaType(byref(mtype)))
        _call(mtype, 24, [c_void_p, c_void_p], MT_MAJOR, AUDIO)
        _call(mtype, 24, [c_void_p, c_void_p], MT_SUB, FLOAT)
        _call(mtype, 21, [c_void_p, c_uint32], MT_CHANNELS, 1)   # モノラル化と
        _call(mtype, 21, [c_void_p, c_uint32], MT_RATE, sr)      # サンプリング周波数の変換も任せる
        _call(reader, 7, [c_uint32, c_void_p, c_void_p], FIRST_AUDIO, None, mtype)
        chunks, n = [], 0
        while True:
            flags, ts, sample = c_uint32(), c_int64(), c_void_p()
            _call(reader, 9, [c_uint32, c_uint32, c_void_p, c_void_p, c_void_p, c_void_p],
                  FIRST_AUDIO, 0, None, byref(flags), byref(ts), byref(sample))
            if sample:
                try:
                    x = _samples(sample)
                finally:
                    _release(sample)
                if not chunks and ts.value > 0:   # 音声が途中から始まるファイルは無音で埋める
                    chunks.append(np.zeros(int(ts.value * sr / 1e7), np.float32))
                chunks.append(x)
                n += len(x)
            if flags.value & FLAG_ERROR:
                raise OSError('Media Foundation: 読み込みエラー')
            if flags.value & FLAG_EOS:
                break
        return np.concatenate(chunks) if n else np.zeros(0, np.float32)
    finally:
        _release(mtype)
        _release(reader)
        if started:
            plat.MFShutdown()
        if com >= 0:
            ole.CoUninitialize()


def _samples(sample):
    buf, data, size = c_void_p(), c_void_p(), c_uint32()
    _call(sample, 41, [c_void_p], byref(buf))
    try:
        _call(buf, 3, [c_void_p, c_void_p, c_void_p], byref(data), None, byref(size))
        try:
            return np.frombuffer(ctypes.string_at(data, size.value), np.float32).copy()
        finally:
            _call(buf, 4, [])
    finally:
        _release(buf)
