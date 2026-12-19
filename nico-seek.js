// ニコニコ動画: 再生位置の移動を、サイトのプレイヤー自身の機能で行う (ページ側の世界で動く小さな橋渡し)。
// video.currentTime を直接書き換えると、プレイヤーは「自分が覚えている位置」と「動画の位置」の大きい方を
// 現在位置とみなすため、巻き戻した時にシークバーとコメントが進んだまま固まり、終了の判定も狂う。
// content.js からの合図 (ypc-nico-seek) を受けて移動し、できた時だけ preventDefault で知らせる。
(() => {
  'use strict';
  function playerSeek() {
    const video = document.querySelector('video[data-name="video-content"]');
    const from = [video && video.closest('.PlayerPresenter'), ...document.querySelectorAll('[role="slider"]')];
    for (const el of from) {
      const key = el && Object.keys(el).find(k => k.startsWith('__reactFiber$'));
      for (let f = key && el[key], i = 0; f && i < 60; f = f.return, i++) {
        const op = f.memoizedProps && f.memoizedProps.playerOperation;
        if (op && op.currentTime && typeof op.currentTime.set === 'function') return op.currentTime.set;
      }
    }
    return null;
  }
  document.addEventListener('ypc-nico-seek', (e) => {
    const t = Number(e.detail);
    if (!Number.isFinite(t)) return;
    try {
      const set = playerSeek();
      if (!set) return;
      const end = () => document.dispatchEvent(new CustomEvent('ypc-nico-seeked'));
      Promise.resolve(set(Math.max(0, t))).then(end, end);
      e.preventDefault();
    } catch { /* 合図を返さない → content.js が従来の方法で移動する */ }
  });
})();
