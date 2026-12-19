"""LipSync Bridge (ウィンドウ版)。bridge.py と同じ処理を簡単な画面から操作する。

  python -B app.py      (exe 版は LipSyncBridge.exe)
"""
import sys
sys.dont_write_bytecode = True

import os
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')   # bridge.py と同じ (numpy より先に設定)

import json
import queue
import threading
import time
import tkinter as tk
from tkinter import messagebox, ttk

import bridge
import tools

SETTINGS = os.path.join(tools.APPDIR, 'settings.json')
DEFAULT_DEV = '(既定の入力デバイス)'
SRC_TEXT = {'audio': 'Audio', 'prolink': 'ProLink'}


def load_settings():
    try:
        with open(SETTINGS, encoding='utf8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def input_devices():
    """入力デバイス名の一覧 (MME。名前の重複は除く)"""
    import sounddevice as sd
    names = []
    for d in sd.query_devices():
        if d['hostapi'] == 0 and d['max_input_channels'] > 0 and d['name'] not in names:
            names.append(d['name'])
    if names and ('マッパー' in names[0] or 'Mapper' in names[0]):   # 「サウンド マッパー」= 既定と同じ
        names = names[1:]
    return names


def device_index(name):
    import sounddevice as sd
    for i, d in enumerate(sd.query_devices()):
        if d['hostapi'] == 0 and d['max_input_channels'] > 0 and d['name'] == name:
            return i
    return None


class App:
    def __init__(self, root):
        self.root = root
        self.cfg = load_settings()
        self.b = None
        self.thread = None
        self.logq = queue.Queue()
        bridge.LOG_HOOKS.append(self.logq.put)

        root.title('LipSync Bridge')
        root.resizable(True, True)
        root.minsize(420, 380)
        f = ttk.Frame(root, padding=10)
        f.pack(fill='both', expand=True)
        f.columnconfigure(1, weight=1)

        ttk.Label(f, text='入力デバイス:').grid(row=0, column=0, sticky='w')
        self.dev = tk.StringVar(value=self.cfg.get('device') or DEFAULT_DEV)
        self.dev_box = ttk.Combobox(f, textvariable=self.dev, state='readonly')
        self.dev_box.grid(row=0, column=1, columnspan=2, sticky='ew', pady=2)
        self.refresh_devices()

        ttk.Label(f, text='モード:').grid(row=1, column=0, sticky='w')
        self.src = tk.StringVar(value=self.cfg.get('source', 'audio'))
        rf = ttk.Frame(f)
        rf.grid(row=1, column=1, columnspan=2, sticky='w', pady=2)
        for v in ('audio', 'prolink'):
            ttk.Radiobutton(rf, text=SRC_TEXT[v], value=v, variable=self.src,
                            command=self.on_source).pack(side='left', padx=(0, 12))

        bf = ttk.Frame(f)
        bf.grid(row=2, column=0, columnspan=3, sticky='w', pady=(6, 8))
        self.start_btn = ttk.Button(bf, text='開始', command=self.start)
        self.start_btn.pack(side='left')
        self.stop_btn = ttk.Button(bf, text='停止', command=self.stop, state='disabled')
        self.stop_btn.pack(side='left', padx=6)

        sf = ttk.LabelFrame(f, text='状態', padding=(8, 4))
        sf.grid(row=3, column=0, columnspan=3, sticky='ew')
        sf.columnconfigure(1, weight=1)
        self.st = {}
        for i, (k, label) in enumerate((('ext', '拡張機能:'), ('mv', 'MV:'), ('match', '照合:'))):
            ttk.Label(sf, text=label).grid(row=i, column=0, sticky='w')
            self.st[k] = tk.StringVar(value='-')
            ttk.Label(sf, textvariable=self.st[k]).grid(row=i, column=1, columnspan=2, sticky='w')
        ttk.Label(sf, text='入力レベル:').grid(row=3, column=0, sticky='w')
        self.level = ttk.Progressbar(sf, maximum=60, length=180)
        self.level.grid(row=3, column=1, sticky='ew', pady=2)
        self.level_txt = tk.StringVar(value='')
        ttk.Label(sf, textvariable=self.level_txt, width=9).grid(row=3, column=2, sticky='e')

        of = ttk.Frame(f)
        of.grid(row=4, column=0, columnspan=3, sticky='ew', pady=(8, 4))
        self.upd_btn = ttk.Button(of, text='yt-dlpを更新', command=self.update_ytdlp)
        self.upd_btn.pack(side='left')
        self.debug = tk.BooleanVar(value=self.cfg.get('debug', False))
        ttk.Checkbutton(of, text='診断ログ', variable=self.debug, command=self.on_debug).pack(side='right')
        self.auto = tk.BooleanVar(value=self.cfg.get('autostart', False))
        ttk.Checkbutton(of, text='起動時に開始', variable=self.auto).pack(side='right', padx=10)

        cf = ttk.Frame(f)
        cf.grid(row=5, column=0, columnspan=3, sticky='ew', pady=(0, 6))
        self.cache_max = tk.StringVar(value=str(int(self.cfg.get('cache_max_mb', bridge.CACHE_MAX_MB))))
        bridge.CACHE_MAX_MB = self.cache_limit()
        ttk.Label(cf, text='解析キャッシュ上限:').pack(side='left')
        sp = ttk.Spinbox(cf, from_=0, to=100000, increment=100, width=7, textvariable=self.cache_max)
        sp.pack(side='left', padx=4)
        ttk.Label(cf, text='MB (0 = 無制限)').pack(side='left')
        self.cache_max.trace_add('write', lambda *_: self.on_cache_max())
        ttk.Button(cf, text='今すぐ整理', command=self.prune_now).pack(side='right')
        self.cache_use = tk.StringVar(value='')
        ttk.Label(cf, textvariable=self.cache_use).pack(side='right', padx=8)
        self.next_cache_check = 0.0

        ttk.Label(f, text='ログ').grid(row=6, column=0, sticky='w')
        lf = ttk.Frame(f)
        lf.grid(row=7, column=0, columnspan=3, sticky='nsew')
        f.rowconfigure(7, weight=1)
        self.log = tk.Text(lf, height=9, width=60, state='disabled', wrap='none', font=('Consolas', 9))
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side='right', fill='y')
        self.log.pack(side='left', fill='both', expand=True)

        root.protocol('WM_DELETE_WINDOW', self.close)
        self.tick()
        if self.auto.get():
            root.after(300, self.start)

    # ---------- 設定 ----------
    def refresh_devices(self):
        try:
            names = input_devices()
        except Exception as e:  # noqa: BLE001
            names = []
            bridge.log(f'[audio] デバイス一覧を取得できません: {e}')
        self.dev_box['values'] = [DEFAULT_DEV] + names
        if self.dev.get() not in self.dev_box['values']:
            self.dev.set(DEFAULT_DEV)

    def save(self):
        self.cfg.update(device=None if self.dev.get() == DEFAULT_DEV else self.dev.get(),
                        source=self.src.get(), debug=self.debug.get(), autostart=self.auto.get(),
                        cache_max_mb=self.cache_limit())
        try:
            os.makedirs(tools.APPDIR, exist_ok=True)
            with open(SETTINGS, 'w', encoding='utf8') as f:
                json.dump(self.cfg, f, ensure_ascii=False, indent=1)
        except OSError:
            pass

    # ---------- 開始/停止 ----------
    def running(self):
        return self.thread is not None and self.thread.is_alive()

    def start(self):
        if self.running():
            return
        a = bridge.make_parser().parse_args([])
        a.source = self.src.get()
        a.debug = self.debug.get()
        a.prolink_relay = int(self.cfg.get('prolink_relay_port') or 0)   # settings.json のみ (画面には出さない)
        b = bridge.Bridge(a)
        try:
            name = self.dev.get()
            idx = None if name == DEFAULT_DEV else device_index(name)
            if name != DEFAULT_DEV and idx is None:
                raise RuntimeError(f'「{name}」が見つかりません')
            b.audio = bridge.AudioInput(b.matcher, idx)
            b.audio.start()
        except Exception as e:  # noqa: BLE001
            bridge.log(f'[audio] 入力を開けません: {e}')
            messagebox.showerror('LipSync Bridge', f'入力デバイスを開けません。\n{e}')
            if b.audio:
                b.audio.stop()
            return
        if a.source == 'prolink':
            b.ensure_prolink()
        self.b = b
        self.thread = threading.Thread(target=self._serve, args=(b,), daemon=True)
        self.thread.start()
        self.dev_box.configure(state='disabled')
        self.start_btn.configure(state='disabled')
        self.stop_btn.configure(state='normal')
        self.save()

    def _serve(self, b):
        import asyncio
        try:
            asyncio.run(b.serve())
        except Exception as e:  # noqa: BLE001
            bridge.log(f'[ws] エラー: {type(e).__name__}: {e}')
        finally:
            b.request_stop()

    def stop(self):
        if self.b:
            self.b.request_stop()
        if self.thread:
            self.thread.join(timeout=2)
        self.b = self.thread = None
        self.dev_box.configure(state='readonly')
        self.start_btn.configure(state='normal')
        self.stop_btn.configure(state='disabled')

    def on_source(self):
        if self.b:
            self.b.set_source(self.src.get())
        self.save()

    def cache_limit(self):
        try:
            return max(0, int(float(self.cache_max.get())))
        except ValueError:
            return int(bridge.CACHE_MAX_MB)

    def on_cache_max(self):
        # 入力中 (例: 1000 と打つ途中の 1) に消さないよう、ここでは値の更新だけ。
        # 実際の削除は「今すぐ整理」か、次に新しい MV を解析した時
        bridge.CACHE_MAX_MB = self.cache_limit()
        self.save()

    def prune_now(self):
        lim = self.cache_limit()
        if lim and bridge.cache_size_mb() > lim and not messagebox.askokcancel(
                'LipSync Bridge', f'解析キャッシュを {lim}MB 以下になるまで、長く使っていない MV から削除します。'):
            return
        threading.Thread(target=bridge.prune_cache, daemon=True).start()
        self.next_cache_check = time.time() + 1.0

    def on_debug(self):
        if self.b:
            self.b.args.debug = self.debug.get()
        self.save()

    def update_ytdlp(self):
        self.upd_btn.configure(state='disabled')

        def work():
            try:
                bridge.log('[tools] yt-dlp を更新中...')
                tools.update_ytdlp(bridge.log)
            except Exception as e:  # noqa: BLE001
                bridge.log(f'[tools] 更新に失敗: {e}')
            self.root.after(0, lambda: self.upd_btn.configure(state='normal'))
        threading.Thread(target=work, daemon=True).start()

    def close(self):
        self.save()
        self.stop()
        self.root.destroy()

    # ---------- 画面更新 (250ms ごと) ----------
    def tick(self):
        self.drain_log()
        if time.time() >= self.next_cache_check:   # 使用量の表示は5秒ごと
            self.next_cache_check = time.time() + 5.0
            self.cache_use.set(f'使用中 {bridge.cache_size_mb():.0f}MB')
        b = self.b
        if b and not self.running():   # ポートが使用中などで止まった
            self.stop()
            self.st['ext'].set('停止 (ログを確認してください)')
            b = None
        if b:
            s = b.status()
            self.st['ext'].set(f"接続中 ({s['tabs']}タブ, Sync {s['syncing']})" if s['tabs'] else '待機中 (拡張の接続待ち)')
            ref = s['ref'] or ''
            mv = {'loading': '解析中...', 'ready': '解析済み'}.get(ref, '取得失敗 (ログ参照)' if ref.startswith('error') else ref)
            self.st['mv'].set(f"{s['vid']}  {mv}" if s['vid'] else '(YouTube などで MV を開いてください)')
            if s['state'] == 'track':
                m = f"● LOCK  MV {s['pos']:.1f}s  x{s['rate']:.3f}"
            elif s['ref'] == 'ready':
                m = '照合中...'
            else:
                m = '-'
            if s['source'] == 'prolink':
                c = s.get('clock') or {}
                m += '  / ProLink: ' + (f"CDJ{c['deck']}" if c.get('deck') else 'CDJ待ち')
            self.st['match'].set(m)
            lv = s['level'] if s['level'] is not None else -120
            self.level['value'] = max(0.0, min(60.0, lv + 60))
            self.level_txt.set(f'{lv:5.1f} dB' if lv > -119 else '')
        else:
            if not self.running() and self.st['ext'].get() != '停止 (ログを確認してください)':
                self.st['ext'].set('停止中')
            self.st['mv'].set('-'); self.st['match'].set('-')
            self.level['value'] = 0; self.level_txt.set('')
        self.root.after(250, self.tick)

    def drain_log(self):
        lines = []
        try:
            while True:
                lines.append(self.logq.get_nowait())
        except queue.Empty:
            pass
        if not lines:
            return
        t = self.log
        at_end = t.yview()[1] > 0.999
        t.configure(state='normal')
        t.insert('end', '\n'.join(lines) + '\n')
        n = int(t.index('end-1c').split('.')[0])
        if n > 500:
            t.delete('1.0', f'{n - 500}.0')
        t.configure(state='disabled')
        if at_end:
            t.see('end')


def main():
    try:   # 高DPIでも文字をくっきり表示
        import ctypes
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        pass
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == '__main__':
    main()
