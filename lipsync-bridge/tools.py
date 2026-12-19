"""外部ツールの管理: MV 音声の取得 (yt-dlp) とデコード。

exe 版では yt-dlp を中に固めない (YouTube の仕様変更ですぐ古くなるため)。
公式の yt-dlp.exe を初回に自動ダウンロードし、「yt-dlpを更新」で最新にできるようにする。
YouTube の取得には JavaScript 実行環境が必要: PC に deno / Node.js があればそれを使い、
無ければ小さい QuickJS (約2MB) を自動ダウンロードする。

スクリプト版 (start-lipsync-bridge.bat) では、pip で入れた yt-dlp をそのまま使う。
"""
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request

import numpy as np

APPDIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'YouTubeInPlayerController')
TOOLS = os.path.join(APPDIR, 'tools')
# 拡張から届く動画ID: YouTube はそのまま / ニコニコ動画は "nc:sm9" / BiliBili は "bl:BV…" の形
YT_ID = re.compile(r'[\w-]{6,20}', re.ASCII)
NICO_ID = re.compile(r'nc:((?:sm|nm|so)?\d{1,20})', re.ASCII)
BILI_ID = re.compile(r'bl:((?:BV[0-9A-Za-z]{10}|av\d{1,16})(?:_\d{1,4})?)', re.ASCII)
YTDLP_URL = 'https://github.com/yt-dlp/yt-dlp/releases/latest/download/yt-dlp.exe'
QJS_URL = 'https://github.com/quickjs-ng/quickjs/releases/download/v0.18.0/qjs-windows-x86_64.exe'
FROZEN = getattr(sys, 'frozen', False)
NOWINDOW = getattr(subprocess, 'CREATE_NO_WINDOW', 0)   # exe 版で黒い窓を出さない
_dl_lock = threading.Lock()   # 2本の MV を同時に取得してもツールのダウンロードは1回だけ


def _ensure(url, dst, log):
    with _dl_lock:
        if not os.path.exists(dst):
            _download(url, dst, log)
    return dst


def _download(url, dst, log):
    os.makedirs(os.path.dirname(dst), exist_ok=True)
    log(f'[tools] ダウンロード中: {url}')
    tmp = dst + '.part'
    with urllib.request.urlopen(url, timeout=60) as r, open(tmp, 'wb') as f:
        shutil.copyfileobj(r, f)
    os.replace(tmp, dst)
    log(f'[tools] 保存: {dst} ({os.path.getsize(dst) // 1024} KB)')


def _use_pip_ytdlp():
    if FROZEN:
        return False
    try:
        import yt_dlp  # noqa: F401
        return True
    except ImportError:
        return False


def ytdlp_cmd(log=print):
    """yt-dlp の起動コマンド (無ければ公式 exe をダウンロード)"""
    if _use_pip_ytdlp():
        return [sys.executable, '-m', 'yt_dlp']
    return [_ensure(YTDLP_URL, os.path.join(TOOLS, 'yt-dlp.exe'), log)]


def js_runtime_args(log=print):
    """YouTube 取得用の JavaScript 実行環境の指定"""
    home_deno = os.path.join(os.path.expanduser('~'), '.deno', 'bin', 'deno.exe')
    if shutil.which('deno') or os.path.exists(home_deno):
        return ['--js-runtimes', 'deno' + (':' + home_deno if not shutil.which('deno') else '')]
    if shutil.which('node'):
        return ['--js-runtimes', 'node']
    return ['--js-runtimes', 'quickjs:' + _ensure(QJS_URL, os.path.join(TOOLS, 'qjs.exe'), log)]


def update_ytdlp(log=print):
    """yt-dlp を最新に (exe 版: yt-dlp.exe -U / スクリプト版: pip)"""
    if _use_pip_ytdlp():
        cmd = [sys.executable, '-m', 'pip', 'install', '-U', 'yt-dlp[default]']
    else:
        cmd = ytdlp_cmd(log) + ['-U']
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NOWINDOW)
    out = (r.stdout + r.stderr).strip().splitlines()
    for line in out[-4:]:
        log('[tools] ' + line)
    return r.returncode == 0


def site(vid):
    """'nc' (ニコニコ動画) / 'bl' (BiliBili) / 'yt'"""
    return vid[:2] if vid[:3] in ('nc:', 'bl:') else 'yt'


def valid_id(vid):
    """ファイル名や yt-dlp の引数に使うので、決まった形の ID だけを通す"""
    return isinstance(vid, str) and bool({'nc': NICO_ID, 'bl': BILI_ID, 'yt': YT_ID}[site(vid)].fullmatch(vid))


def file_key(vid):
    """動画ID → ファイル名 (":" は使えない。"@" は YouTube の ID に出てこないので重ならない)"""
    return vid if site(vid) == 'yt' else vid.replace(':', '@', 1)


def parse_id(s):
    """URL または ID → 動画ID"""
    s = s.strip()
    m = re.search(r'(?:nicovideo\.jp/watch/|nico\.ms/)(\w+)', s)
    if m:
        return 'nc:' + m[1]
    if re.fullmatch(r'(?:sm|nm|so)\d+', s):
        return 'nc:' + s
    m = re.search(r'(?:^|bilibili\.com/.*?(?:video/|bvid=))(BV[0-9A-Za-z]{10}|av\d+)', s)
    if m:
        p = re.search(r'[?&]p=(\d+)', s)
        return f'bl:{m[1]}' + (f'_{p[1]}' if p and int(p[1]) > 1 else '')
    return s if site(s) != 'yt' else s.split('v=')[-1].split('&')[0].split('?')[0].split('/')[-1]


def fetch_audio(vid, out_dir, log=print):
    """MV の音声だけをダウンロードしてファイルパスを返す"""
    key = file_key(vid)
    if site(vid) == 'bl':   # 分割して取らないと配信サーバーに断られる
        args = ['-f', 'worstaudio[ext=m4a]/worstaudio/worst', '--http-chunk-size', '512K', '--fixup', 'never']
        base, _, part = vid[3:].partition('_')
        url = f'https://www.bilibili.com/video/{base}/' + (f'?p={part}' if part else '')
    elif site(vid) == 'nc':   # 照合には低音質(64kbps)で十分。細切れの配信なので4本ずつ並行して取る
        args = ['-f', 'worstaudio/worst', '-N', '4', '--fixup', 'never']
        url = 'https://www.nicovideo.jp/watch/' + vid[3:]
    else:
        args = js_runtime_args(log) + ['-f', 'bestaudio[acodec=opus]/bestaudio/best']
        url = f'https://www.youtube.com/watch?v={vid}'
    cmd = ytdlp_cmd(log) + ['-q', '--no-warnings', '--no-playlist', *args,
                            '-o', os.path.join(out_dir, key + '.%(ext)s'), url]
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NOWINDOW)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(err[-1] if err else f'yt-dlp exit {r.returncode}')
    return next(os.path.join(out_dir, f) for f in os.listdir(out_dir)
                if f.startswith(key + '.') and not f.endswith(('.npy', '.part')))


def decode_mono(path, sr):
    """音声ファイル → モノラル float32 (WebM/Opus は libopus で直接。それ以外は PyAV → Windows 標準 → ffmpeg)"""
    import webmopus
    if path.endswith('.webm') and webmopus.available():
        return webmopus.decode_file(path, sr)
    try:
        import av
    except ImportError:
        import mfaudio
        err = ''
        if mfaudio.available():
            try:
                return mfaudio.decode_file(path, sr)
            except OSError as e:
                err = f': {e}'
        if not shutil.which('ffmpeg'):
            raise RuntimeError(f'{os.path.basename(path)} をデコードできません{err}')
        pcm = subprocess.run(['ffmpeg', '-v', 'error', '-i', path, '-ac', '1', '-ar', str(sr), '-f', 'f32le', '-'],
                             check=True, capture_output=True, creationflags=NOWINDOW).stdout
        return np.frombuffer(pcm, np.float32)
    chunks = []
    with av.open(path) as c:
        rs = av.AudioResampler(format='flt', layout='mono', rate=sr)
        for fr in c.decode(audio=0):
            for o in rs.resample(fr):
                chunks.append(o.to_ndarray().reshape(-1))
        for o in rs.resample(None):
            chunks.append(o.to_ndarray().reshape(-1))
    return np.concatenate(chunks).astype(np.float32) if chunks else np.zeros(0, np.float32)
