"""外部ツールの管理: MV 音声の取得 (yt-dlp) とデコード。

exe 版では yt-dlp を中に固めない (YouTube の仕様変更ですぐ古くなるため)。
公式の yt-dlp.exe を初回に自動ダウンロードし、「yt-dlpを更新」で最新にできるようにする。
YouTube の取得には JavaScript 実行環境が必要: PC に deno / Node.js があればそれを使い、
無ければ小さい QuickJS (約2MB) を自動ダウンロードする。

スクリプト版 (start-lipsync-bridge.bat) では、pip で入れた yt-dlp をそのまま使う。
"""
import os
import shutil
import subprocess
import sys
import threading
import urllib.request

import numpy as np

APPDIR = os.path.join(os.environ.get('LOCALAPPDATA') or os.path.expanduser('~'), 'YouTubeInPlayerController')
TOOLS = os.path.join(APPDIR, 'tools')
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


def fetch_audio(vid, out_dir, log=print):
    """MV の音声だけをダウンロードしてファイルパスを返す"""
    out = os.path.join(out_dir, vid + '.%(ext)s')
    cmd = ytdlp_cmd(log) + js_runtime_args(log) + [
        '-q', '--no-warnings', '--no-playlist', '-f', 'bestaudio[acodec=opus]/bestaudio/best', '-o', out,
        f'https://www.youtube.com/watch?v={vid}']
    r = subprocess.run(cmd, capture_output=True, text=True, creationflags=NOWINDOW)
    if r.returncode != 0:
        err = (r.stderr or r.stdout).strip().splitlines()
        raise RuntimeError(err[-1] if err else f'yt-dlp exit {r.returncode}')
    return next(os.path.join(out_dir, f) for f in os.listdir(out_dir)
                if f.startswith(vid + '.') and not f.endswith(('.npy', '.part')))


def decode_mono(path, sr):
    """音声ファイル → モノラル float32 (WebM/Opus は libopus で直接。それ以外は PyAV → ffmpeg)"""
    import webmopus
    if path.endswith('.webm') and webmopus.available():
        return webmopus.decode_file(path, sr)
    try:
        import av
    except ImportError:
        if not shutil.which('ffmpeg'):
            raise RuntimeError(f'{os.path.basename(path)} をデコードできません (Opus 音声が無い MV)')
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
