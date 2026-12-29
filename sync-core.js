// 同期コア: マスタークロック(DJの再生位置)に <video> を追従させる。
// 方針: 普段は playbackRate の微調整だけで寄せる(ジャンプしない)。
//       大きく離れた時(=曲頭出し/ホットキュー/別の箇所)だけシークする。
// DOMに依存しないので Node でシミュレーションテスト可能。
(function (g) {
  'use strict';

  const clamp = (x, lo, hi) => (x < lo ? lo : x > hi ? hi : x);

  const DEFAULTS = {
    jump: 0.6,        // [s] これ以上ずれたらシーク
    kp: 0.6,          // 比例ゲイン: ずれ1秒あたりの速度補正率
    maxCorr: 0.08,    // 速度補正の上限 (±8%)
    dead: 0.012,      // [s] これ以下のずれは補正しない(速度を揺らさない)
    seekCooldown: 0.6,// [s] シーク連打防止
    smooth: 0.25,     // 受信クロックの平滑化係数(ジッタ吸収)
    snap: 0.25,       // [s] 受信クロックがこれ以上飛んだら平滑化せず即採用
    endHold: 0.3,     // [s] MV の終端の手前で止める余裕 (終端に着くと、広告や次の動画へ進んでしまう)
    minRate: 0.0625,
    maxRate: 4,
  };

  class SyncController {
    constructor(opts) {
      this.o = Object.assign({}, DEFAULTS, opts || {});
      this.busy = this.o.busy || (() => false);
      this.seek = this.o.seek || ((video, t) => { video.currentTime = t; });
      this.m = null;            // {pos, rate, t, playing}
      this.seekLead = 0.08;     // [s] シーク遅延の学習値(先回りしてシークする量)
      this.lastSeekAt = -1e9;
      this.learnAt = 0;         // シーク後に着地誤差を測る時刻
      this.seeks = 0;
      this.lastErr = 0;
    }

    // msg: {pos, rate, playing}  now: 秒(単調増加)
    onClock(msg, now) {
      const m = this.m;
      if (!m || !msg.playing || !m.playing || msg.rate !== msg.rate) {
        this.m = { pos: msg.pos, rate: msg.rate, t: now, playing: !!msg.playing };
        return;
      }
      const pred = m.pos + m.rate * (now - m.t);
      const d = msg.pos - pred;
      const pos = Math.abs(d) > this.o.snap ? msg.pos : pred + this.o.smooth * d;
      this.m = { pos, rate: msg.rate, t: now, playing: true };
    }

    masterAt(now) {
      const m = this.m;
      if (!m) return null;
      return m.playing ? m.pos + m.rate * (now - m.t) : m.pos;
    }

    // video: HTMLMediaElement 互換 (currentTime, playbackRate, paused, seeking, play(), pause())
    tick(video, now, offset) {
      const o = this.o, m = this.m;
      if (!m || !video) return { state: 'idle' };
      if (this.busy()) return { state: 'seeking' };   // 前の移動がまだ終わっていない
      const target = this.masterAt(now) + (offset || 0);
      const end = video.duration > 1 && isFinite(video.duration) ? video.duration - o.endHold : Infinity;

      if (!m.playing) {
        if (!video.paused) video.pause();
        const to = clamp(target, 0, end);
        if (!video.seeking && Math.abs(video.currentTime - to) > 0.04) this.seek(video, to);
        this.lastErr = video.currentTime - target;
        return { state: 'paused', err: this.lastErr, target };
      }
      // DJ の曲の方がイントロが長い等で、MV がまだ始まっていない: 先頭で止めて待つ
      if (target < 0) {
        if (!video.paused) video.pause();
        if (!video.seeking && video.currentTime > 0.04) this.seek(video, 0);
        this.learnAt = 0;
        return { state: 'start', target };
      }
      // DJ の曲の方が長い: MV を終端の手前で止めて待つ。DJ 側が戻れば、また追従する
      if (target >= end || (video.currentTime >= end && target > end - o.jump)) {
        if (!video.paused) video.pause();
        if (!video.seeking && Math.abs(video.currentTime - end) > 0.5) this.seek(video, end);
        this.learnAt = 0;
        return { state: 'end', target };
      }

      const play = () => { if (video.paused) { const p = video.play(); if (p && p.catch) p.catch(() => {}); } };
      const far = Math.abs(video.currentTime - target) > o.jump && now - this.lastSeekAt > o.seekCooldown;
      if (!far || video.seeking) play();   // 離れている時は、先に移動してから再生する (終端で再生を押すと次へ進むため)
      if (video.seeking) return { state: 'seeking', target };

      const err = video.currentTime - target; // +: 動画が進みすぎ
      this.lastErr = err;

      // シーク後の着地誤差からシーク遅延を学習
      if (this.learnAt && now >= this.learnAt) {
        this.learnAt = 0;
        if (Math.abs(err) < o.jump) this.seekLead = clamp(this.seekLead - err * 0.7, 0, 1.5);
      }

      if (far) {
        this.seek(video, clamp(target + this.seekLead * m.rate, 0, end));
        if (!this.busy()) play();
        if (m.rate > 0) video.playbackRate = clamp(m.rate, o.minRate, o.maxRate);
        this.lastSeekAt = now;
        this.learnAt = now + 0.25 + this.seekLead;
        this.seeks++;
        return { state: 'jump', err, target };
      }

      let corr = 0;
      if (Math.abs(err) > o.dead) corr = clamp(-(err - Math.sign(err) * o.dead) * o.kp, -o.maxCorr, o.maxCorr);
      const rate = clamp(m.rate * (1 + corr), o.minRate, o.maxRate);
      if (Math.abs(rate - video.playbackRate) > 0.0015) video.playbackRate = rate;
      return { state: Math.abs(err) > o.dead ? 'chase' : 'lock', err, rate, target };
    }
  }

  const api = { SyncController, DEFAULTS };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  g.LipSyncCore = api;
})(typeof globalThis !== 'undefined' ? globalThis : this);
