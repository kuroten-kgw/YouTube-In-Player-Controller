// 同期コアのシミュレーション: YouTube の <video> を模擬して追従性能を見る
const { SyncController } = require('../../sync-core.js');

function mulberry(a) { return () => { a |= 0; a = a + 0x6D2B79F5 | 0; let t = Math.imul(a ^ a >>> 15, 1 | a); t = t + Math.imul(t ^ t >>> 7, 61 | t) ^ t; return ((t ^ t >>> 14) >>> 0) / 4294967296; }; }
const rnd = mulberry(42);

class FakeVideo {
  constructor() { this.t = 0; this.playbackRate = 1; this.paused = true; this.seeking = false; this._seekEnd = 0; this._seekTo = 0; this.readyState = 4; }
  get currentTime() { return this.t; }
  set currentTime(v) { this.seeking = true; this._seekTo = v; this._seekEnd = simNow + 0.08 + rnd() * 0.15; this.t = v; }
  play() { this.paused = false; }
  pause() { this.paused = true; }
  step(dt) {
    if (this.seeking) { if (simNow >= this._seekEnd) { this.seeking = false; } return; }
    if (!this.paused) this.t += this.playbackRate * dt;
  }
}

let simNow = 0;
function run(name, scenario, opts) {
  simNow = 0;
  const v = new FakeVideo(), c = new SyncController(opts);
  let master = { pos: 30, rate: 1, playing: true };
  const dt = 0.005; let nextClock = 0, nextTick = 0;
  let sumAbs = 0, n = 0, maxAbs = 0, rateChanges = 0, lastRate = 1;
  const log = [];
  for (; simNow < scenario.dur; simNow += dt) {
    scenario.event(simNow, master);
    if (master.playing) master.pos += master.rate * dt;
    v.step(dt);
    if (simNow >= nextClock) {  // 30Hz + ジッタ
      nextClock += 1 / 30;
      c.onClock({ pos: master.pos + (rnd() - 0.5) * 2 * scenario.jitter, rate: master.rate, playing: master.playing }, simNow + rnd() * 0.004);
    }
    if (simNow >= nextTick) {
      nextTick += 0.02;
      const r = c.tick(v, simNow, 0);
      if (Math.abs(v.playbackRate - lastRate) > 1e-9) { rateChanges++; lastRate = v.playbackRate; }
      if (r.state === 'jump') log.push(`  t=${simNow.toFixed(2)} JUMP err=${(r.err * 1000).toFixed(0)}ms`);
    }
    if (simNow > 1.5 && !v.seeking && master.playing) {
      const e = Math.abs(v.t - master.pos); sumAbs += e; n++; if (e > maxAbs && simNow > scenario.settle) maxAbs = e;
    }
  }
  console.log(`${name}: mean|err|=${(sumAbs / n * 1000).toFixed(1)}ms  max(after settle)=${(maxAbs * 1000).toFixed(0)}ms  jumps=${c.seeks}  seekLead=${c.seekLead.toFixed(3)}`);
  log.forEach((l) => console.log(l));
}

run('初回(30秒地点へ頭出し)', { dur: 20, jitter: 0.0, settle: 3, event() {} });
run('ピッチ+6%→-4%(ジッタ±40ms)', {
  dur: 40, jitter: 0.04, settle: 3,
  event(t, m) { if (t > 5 && t < 5.01) m.rate = 1.06; if (t > 20 && t < 20.01) m.rate = 0.96; },
});
run('ピッチベンド(ナッジ±0.3s相当)', {
  dur: 30, jitter: 0.02, settle: 3,
  event(t, m) { m.rate = (t > 10 && t < 11) ? 1.15 : (t > 15 && t < 16) ? 0.85 : 1.0; },
});
run('ホットキューで20秒戻る', {
  dur: 20, jitter: 0.02, settle: 13,
  event(t, m) { if (t > 10 && t < 10.005) m.pos -= 20; },
});
run('一時停止→再開', {
  dur: 20, jitter: 0.02, settle: 3,
  event(t, m) { m.playing = !(t > 8 && t < 11); },
});
