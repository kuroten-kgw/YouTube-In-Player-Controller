"""Pro DJ Link 受信(最小実装)。

ここで得る「DJ曲上の位置」は MV の位置としては使わない(曲とMVは尺が違うため)。
使うのは:
  - 速度(ピッチ)              … 遅延なしで MV の再生速度に反映
  - 再生/一時停止
  - 位置の不連続(ホットキュー/ループ/頭出し) … MV 側も同じ量だけ即座に動かす
MV 上のどこに対応するかは音声照合で決める(bridge.py 参照)。

パケット仕様は dysentery (Deep Symmetry) のドキュメントに基づく。
  50000: keep-alive (CDJ発見 + 自分を仮想CDJとして名乗る → ステータスを送ってもらう)
  50001: beat パケット(拍の頭で届く) / CDJ-3000 の絶対位置パケット(~30ms毎)
  50002: CDJ ステータス(~200ms毎, 拍番号/BPM/ピッチ/再生状態)
"""
import socket
import struct
import threading
import time
import uuid

MAGIC = b'Qspt1WmJOL'


class Deck:
    def __init__(self, n):
        self.n = n
        self.bpm = None          # 曲の元BPM
        self.rate = 1.0          # ピッチ倍率
        self.playing = False
        self.master = False
        self.on_air = False
        self.track = None
        self.anchor = None       # (拍番号, 時刻)
        self.abs = None          # (再生位置秒, 時刻) CDJ-3000
        self.last_seen = 0.0
        self.last_play = 0.0

    def _beats_at(self, now):
        b, t = self.anchor
        return b + ((now - t) * self.rate * self.bpm / 60.0 if self.playing else 0.0)

    def pos(self, now):
        """DJ曲上の位置[秒](近似)。MV位置との対応は外で音声照合して決める"""
        if self.abs and now - self.abs[1] < 0.25:
            p, t = self.abs
            return p + ((now - t) * self.rate if self.playing else 0.0)
        if self.anchor and self.bpm:
            return (self._beats_at(now) - 1.0) * 60.0 / self.bpm
        return None

    def on_status(self, now, playing, master, on_air, rate, bpm, beat, track):
        if track != self.track:
            self.track, self.anchor, self.abs = track, None, None
        if bpm:
            self.bpm = bpm
        if self.anchor and self.bpm:            # 一時停止の瞬間は位置を凍結
            if self.playing and not playing:
                self.anchor = (self._beats_at(now), now)
            elif not self.playing and playing:
                self.anchor = (self.anchor[0], now)
        self.playing, self.master, self.on_air, self.rate = playing, master, on_air, rate
        self.last_seen = now
        if playing:
            self.last_play = now
        if beat is None or not self.bpm:
            return
        if self.anchor is None:
            self.anchor = (float(beat), now)
            return
        pred = self._beats_at(now)
        if not (beat - 0.3 <= pred <= beat + 1.3):   # キュー/ホットキュー/サーチ
            self.anchor = (float(beat), now)

    def on_beat(self, now, rate, bpm):
        self.rate = rate
        if bpm:
            self.bpm = bpm
        if self.anchor and self.bpm:
            self.anchor = (float(round(self._beats_at(now))), now)  # 拍の頭で位相を合わせる

    def on_abs(self, now, pos, rate):
        self.abs = (pos, now)
        self.rate = rate


def _u16(b, o): return struct.unpack_from('>H', b, o)[0]
def _u32(b, o): return struct.unpack_from('>I', b, o)[0]
def _i32(b, o): return struct.unpack_from('>i', b, o)[0]


def parse_status(b):
    if len(b) < 0xa8 or b[:10] != MAGIC or b[0x0a] != 0x0a:
        return None
    flags = b[0x89]
    bpm = _u16(b, 0x92)
    beat = _u32(b, 0xa0)
    return dict(
        dev=b[0x21], track=_u32(b, 0x2c),
        playing=bool(flags & 0x40), master=bool(flags & 0x20), on_air=bool(flags & 0x08),
        rate=_u32(b, 0x8c) / 0x100000,
        bpm=None if bpm == 0xffff or bpm == 0 else bpm / 100.0,
        beat=None if beat == 0xffffffff else beat,
    )


def parse_beat(b):
    if len(b) < 0x5d or b[:10] != MAGIC or b[0x0a] != 0x28:
        return None
    bpm = _u16(b, 0x5a)
    return dict(dev=b[0x21], rate=_u32(b, 0x54) / 0x100000, bpm=None if bpm == 0xffff else bpm / 100.0)


def parse_abs(b):
    if len(b) < 0x3c or b[:10] != MAGIC or b[0x0a] != 0x0b:
        return None
    return dict(dev=b[0x21], pos=_u32(b, 0x28) / 1000.0, rate=1.0 + _i32(b, 0x2c) / 10000.0)


def keepalive(dev, ip, mac, name=b'yt-lipsync'):
    p = bytearray(MAGIC + bytes([0x06, 0x00]) + name.ljust(20, b'\0')[:20] + bytes([0x01, 0x02, 0x00, 0x36, dev, 0x01]))
    p += mac + socket.inet_aton(ip) + bytes([0x01, 0x00, 0x00, 0x00, 0x01, 0x00])
    return bytes(p)


class ProLink:
    def __init__(self, device_number=7, iface_ip=None, bcast=None, log=print, relay_port=0):
        self.decks: dict[int, Deck] = {}
        self.lock = threading.Lock()
        self.dev = device_number
        self.ip, self.bcast = iface_ip, bcast
        self.log = log
        self.pinned = 0          # 0 = マスターデッキに追従
        self.ok = False
        self.error = None
        self.running = False
        self.socks = []
        # relay_port > 0: 自分では DJ Link に参加せず、他のソフトが 127.0.0.1:relay_port に転送してくる
        # パケットを受け取る (同じ PC の別ソフトとポート 50000〜50002 を取り合わないため)
        self.relay = relay_port

    def start(self):
        if self.relay:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            try:
                s.bind(('127.0.0.1', self.relay))
            except OSError as e:
                self.error = f'転送受信ポート {self.relay} を開けません ({e})'
                self.log('[prolink] ' + self.error)
                s.close()
                return False
            self.socks, self.running, self.ok = [s], True, True
            threading.Thread(target=self._rx, args=(s,), daemon=True).start()
            self.log(f'[prolink] 他のソフトからの転送を受信します (127.0.0.1:{self.relay})')
            return True
        socks = []
        for port in (50000, 50001, 50002):
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            try:
                s.bind(('0.0.0.0', port))
            except OSError as e:
                self.error = f'port {port} を開けません ({e})。同じPCで rekordbox 等が使っていないか確認'
                self.log('[prolink] ' + self.error)
                s.close()
                for o in socks:
                    o.close()
                return False
            socks.append(s)
        self.socks = socks
        self.running = True
        self.s0 = socks[0]
        for s in socks:
            threading.Thread(target=self._rx, args=(s,), daemon=True).start()
        threading.Thread(target=self._announce, daemon=True).start()
        self.ok = True
        return True

    def stop(self):
        self.running = False
        for s in self.socks:
            s.close()
        self.socks = []

    def _deck(self, n):
        d = self.decks.get(n)
        if d is None:
            d = self.decks[n] = Deck(n)
        return d

    def _rx(self, s):
        while self.running:
            try:
                b, addr = s.recvfrom(2048)
            except OSError:
                continue
            now = time.perf_counter()
            if b[:10] != MAGIC or len(b) < 0x0b:
                continue
            kind = b[0x0a]
            with self.lock:
                if kind == 0x06 and not self.relay and self.ip is None and len(b) >= 0x25 and b[0x24] != self.dev:
                    self._pick_iface(addr[0])
                elif kind == 0x0a and (st := parse_status(b)):
                    self._deck(st['dev']).on_status(now, st['playing'], st['master'], st['on_air'],
                                                    st['rate'], st['bpm'], st['beat'], st['track'])
                elif kind == 0x28 and (bt := parse_beat(b)):
                    self._deck(bt['dev']).on_beat(now, bt['rate'], bt['bpm'])
                elif kind == 0x0b and (ab := parse_abs(b)):
                    self._deck(ab['dev']).on_abs(now, ab['pos'], ab['rate'])

    def _pick_iface(self, peer_ip):
        t = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        try:
            t.connect((peer_ip, 50000))
            self.ip = t.getsockname()[0]
        finally:
            t.close()
        if self.bcast is None:
            self.bcast = '.'.join(self.ip.split('.')[:3] + ['255'])
        self.log(f'[prolink] CDJ {peer_ip} を発見。 {self.ip} から仮想CDJ #{self.dev} として参加')

    def _announce(self):
        mac = uuid.getnode().to_bytes(6, 'big')
        while self.running:
            if self.ip:
                try:
                    self.s0.sendto(keepalive(self.dev, self.ip, mac), (self.bcast, 50000))
                except OSError as e:
                    self.log(f'[prolink] keep-alive 送信失敗: {e}')
            time.sleep(1.5)

    def current(self, now):
        """追従対象のデッキ (固定 or マスター or 再生中でオンエア)"""
        with self.lock:
            live = [d for d in self.decks.values() if now - d.last_seen < 3.0]
            if self.pinned:
                return self.decks.get(self.pinned)
            for pick in (lambda d: d.master, lambda d: d.playing and d.on_air, lambda d: d.playing):
                c = [d for d in live if pick(d)]
                if c:
                    return max(c, key=lambda d: d.last_play)
            return max(live, key=lambda d: d.last_play) if live else None
