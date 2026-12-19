r"""LipSyncBridge.exe (ウィンドウ版) を作る。

  python -m pip install pyinstaller av
  python -B lipsync-bridge\build_exe.py [出力先フォルダ]

出力は拡張フォルダの外 (既定: デスクトップ\LipSyncBridge-dist)。
PyInstaller の出力には "_internal" フォルダがあり、拡張フォルダ内にあると Chrome が拡張を読み込めないため。
exe には FFmpeg を入れず、YouTube の Opus 音声用に libopus (約0.5MB) だけを入れる (PyAV 同梱のものを使う)。
"""
import sys
sys.dont_write_bytecode = True

import glob
import os
import shutil
import subprocess
import tempfile

HERE = os.path.dirname(os.path.abspath(__file__))
out = os.path.abspath(sys.argv[1]) if len(sys.argv) > 1 else os.path.join(os.path.expanduser('~'), 'Desktop', 'LipSyncBridge-dist')
ext_dir = os.path.dirname(HERE)
if os.path.splitdrive(out)[0].lower() == os.path.splitdrive(ext_dir)[0].lower()         and os.path.commonpath([out, ext_dir]) == ext_dir:
    sys.exit('出力先は拡張フォルダの外にしてください')

import av  # noqa: E402
opus = glob.glob(os.path.join(os.path.dirname(os.path.dirname(av.__file__)), 'av.libs', 'libopus*.dll'))
if not opus:
    sys.exit('libopus が見つかりません (pip install av)')

work = tempfile.mkdtemp(prefix='lipsync-build-')
try:
    shutil.copy(opus[0], os.path.join(work, 'libopus-0.dll'))
    cmd = [sys.executable, '-B', '-m', 'PyInstaller', '--noconfirm', '--clean', '--windowed', '--onedir',
           '--name', 'LipSyncBridge', '--distpath', out, '--workpath', os.path.join(work, 'work'),
           '--specpath', work, '--add-binary', os.path.join(work, 'libopus-0.dll') + os.pathsep + '.']
    for m in ('yt_dlp', 'av', 'PIL', 'matplotlib', 'scipy', 'pytest', 'IPython', 'psutil', 'charset_normalizer'):
        cmd += ['--exclude-module', m]
    cmd.append(os.path.join(HERE, 'app.py'))
    subprocess.run(cmd, check=True, cwd=HERE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE='1'))
    dist = os.path.join(out, 'LipSyncBridge')
    for f in ('README.txt', 'LICENSES.txt'):
        src = os.path.join(HERE, 'dist-files', f)
        if os.path.exists(src):
            shutil.copy(src, dist)
    print('完成:', dist)
finally:
    shutil.rmtree(work, ignore_errors=True)
