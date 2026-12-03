(() => {
  if (window.__ypcLoaded) return;
  window.__ypcLoaded = true;

  // ==========================================================
  //  設定
  // ==========================================================
  const DEFAULTS = {
    masterEnable: true, uiPosition: 15, uiOpacity: 1.0,
    enableThirdRow: true, quickLoopTime: 10, enableNico: false, autoLoop: false,
    enableSync: false, syncJump: 0.6, syncMaxCorr: 0.08, syncPort: 8765
  };
  let settings = { ...DEFAULTS };
  let settingsLoaded = false;

  const isYouTube = location.hostname.includes('youtube.com');
  const isNiconico = location.hostname.includes('nicovideo.jp');

  const CUE_STORE_KEY = 'ypcCues';   // 動画ごとのホットキュー保存先
  const CUE_STORE_MAX = 300;         // 保存する動画数の上限 (古いものから削除)
  const SYNC_OFS_KEY = 'ypcSyncOffsets';  // 動画ごとのリップシンク補正値

  // ==========================================================
  //  状態
  // ==========================================================
  let loopA = null, loopB = null;
  let hotCues = { 1: null, 2: null, 3: null };
  let currentVideoKey = null, lastHref = null;

  let ui = null;                       // { container, player, resizeObs }
  const boundVideos = new WeakSet();   // イベント登録済みの <video>
  let adObserver = null, adObservedPlayer = null, lastAdState = false;
  let rvfcActive = false;

  // ±0.1s のスムーズシーク (速度を一瞬変えてずらす)
  let originalSpeed = null, smoothDir = 0, smoothVideo = null, smoothTimer = null, smoothEndTime = 0;

  // 拡張機能が更新/再読み込みされた後に、古いスクリプトがエラーを出し続けないように
  const alive = () => { try { return !!chrome.runtime?.id; } catch { return false; } };
  const storageSet = (obj) => { if (alive()) try { chrome.storage.local.set(obj); } catch {} };

  // ==========================================================
  //  プレイヤー / 動画 の取得
  //  (<video> はキャッシュし、外れた時と ensureUI(1秒毎) でだけ探し直す)
  // ==========================================================
  const isShorts = () => location.pathname.startsWith('/shorts/');

  function isPlayerPage() {
    if (!isYouTube) return true;
    return /^\/(watch|shorts\/|embed\/|live\/)/.test(location.pathname);
  }

  function getPlayer() {
    if (isYouTube) return document.getElementById(isShorts() ? 'shorts-player' : 'movie_player');
    const v = getVideo();
    return v ? v.parentElement : null;
  }

  function findVideo() {
    if (isYouTube) {
      const p = getPlayer();
      return p ? (p.querySelector('video.html5-main-video') || p.querySelector('video')) : null;
    }
    // ニコニコ等: 画面上で一番大きい <video>
    let best = null, bestArea = 0;
    for (const v of document.querySelectorAll('video')) {
      const area = v.offsetWidth * v.offsetHeight;
      if (area > bestArea) { best = v; bestArea = area; }
    }
    return best;
  }

  let cachedVideo = null, cachedShorts = false;
  function getVideo() {
    if (cachedVideo && cachedVideo.isConnected && cachedShorts === isShorts()) return cachedVideo;
    return refreshVideo();
  }
  function refreshVideo() {
    cachedVideo = findVideo();
    cachedShorts = isShorts();
    return cachedVideo;
  }

  function isAd() {
    if (!isYouTube) return false;
    // 広告状態は MutationObserver が追跡済み。監視中のプレイヤーが生きていればそれを使う
    if (adObservedPlayer && adObservedPlayer.isConnected) return lastAdState;
    const p = getPlayer();
    return !!p && (p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting'));
  }
  const playerIsAd = (p) => p.classList.contains('ad-showing') || p.classList.contains('ad-interrupting');

  function videoKey() {
    if (isYouTube) {
      const v = new URL(location.href).searchParams.get('v');
      if (v) return 'yt:' + v;
      const m = location.pathname.match(/^\/(?:shorts|embed|live)\/([\w-]+)/);
      return m ? 'yt:' + m[1] : null;
    }
    const m = location.pathname.match(/\/watch\/(\w+)/);
    return m ? 'nc:' + m[1] : 'url:' + location.pathname;
  }

  // ==========================================================
  //  ループ (全体ループ) — 広告中は掛けない
  // ==========================================================
  function applyLoopState() {
    const v = getVideo();
    if (!v || !settings.autoLoop) return;  // OFF の時は YouTube 標準のループ設定を邪魔しない
    const want = !isAd();
    if (v.loop !== want) v.loop = want;
  }

  // 保険: YouTube 側が loop を外して動画が終端に達しても、
  // 「次の動画へ」の処理より先に ended を握りつぶして先頭へ戻す。
  // (イベント駆動なので、タブが裏にあっても確実に動く)
  window.addEventListener('ended', (e) => {
    if (!settingsLoaded || !settings.masterEnable || !settings.autoLoop) return;
    const v = getVideo();
    if (e.target !== v || isAd()) return;
    e.stopImmediatePropagation();
    v.currentTime = 0;
    v.play().catch(() => {});
  }, true);

  // 広告の開始/終了を検知
  function observeAd(player) {
    if (!isYouTube || adObservedPlayer === player) return;
    if (adObserver) adObserver.disconnect();
    adObservedPlayer = player;
    lastAdState = playerIsAd(player);
    adObserver = new MutationObserver(() => {
      const ad = playerIsAd(player);
      if (ad !== lastAdState) { lastAdState = ad; applyLoopState(); }
    });
    adObserver.observe(player, { attributes: true, attributeFilter: ['class'] });
  }

  // ==========================================================
  //  A-B ループ
  // ==========================================================
  function checkAB(video, t) {
    if (loopA === null || loopB === null || video.seeking || isAd()) return;
    if (t >= loopB) video.currentTime = loopA;
  }

  // フレーム単位で B を監視 (timeupdate は 0.25 秒間隔なので精度が悪い)
  function startFrameWatch() {
    const v = getVideo();
    if (!v || rvfcActive || !v.requestVideoFrameCallback) return;
    rvfcActive = true;
    const cb = (now, meta) => {
      if (loopA === null || loopB === null || getVideo() !== v) { rvfcActive = false; return; }
      checkAB(v, meta.mediaTime);
      v.requestVideoFrameCallback(cb);
    };
    v.requestVideoFrameCallback(cb);
  }

  function setIn() {
    const v = getVideo(); if (!v || isAd()) return;
    loopA = v.currentTime;
    if (loopB !== null && loopB <= loopA) loopB = null;
    updateLoopUI(); startFrameWatch();
  }

  function setOut() {
    const v = getVideo(); if (!v || isAd()) return;
    syncManual();
    const t = v.currentTime;
    if (loopA !== null && t <= loopA) { loopB = loopA; loopA = t; }  // 逆順に押しても破綻しない
    else loopB = t;
    updateLoopUI(); startFrameWatch();
  }

  function setQuickLoop() {
    const v = getVideo(); if (!v || isAd()) return;
    syncManual();
    loopA = v.currentTime;
    let b = loopA + settings.quickLoopTime;
    if (isFinite(v.duration) && v.duration > 0) b = Math.min(b, v.duration - 0.05);  // 終端を越えない
    loopB = b > loopA ? b : null;
    updateLoopUI(); startFrameWatch();
  }

  function clearLoop() { loopA = null; loopB = null; updateLoopUI(); }

  // ==========================================================
  //  ホットキュー (動画ごとに保存)
  // ==========================================================
  function loadCues(key) {
    hotCues = { 1: null, 2: null, 3: null };
    updateAllCueUI();
    if (!key || !alive()) return;
    try {
      chrome.storage.local.get({ [CUE_STORE_KEY]: {} }, (r) => {
        if (currentVideoKey !== key) return;
        const c = r[CUE_STORE_KEY][key];
        if (c) hotCues = { 1: c[1] ?? null, 2: c[2] ?? null, 3: c[3] ?? null };
        updateAllCueUI();
      });
    } catch {}
  }

  function saveCues() {
    const key = currentVideoKey;
    if (!key || !alive()) return;
    const snap = { ...hotCues };
    try {
      chrome.storage.local.get({ [CUE_STORE_KEY]: {} }, (r) => {
        const all = r[CUE_STORE_KEY];
        delete all[key];
        if (Object.values(snap).some(x => x !== null)) all[key] = snap;  // 最新を末尾へ
        const keys = Object.keys(all);
        while (keys.length > CUE_STORE_MAX) delete all[keys.shift()];
        storageSet({ [CUE_STORE_KEY]: all });
      });
    } catch {}
  }

  function triggerCue(n) {
    const v = getVideo(); if (!v || isAd()) return;
    if (hotCues[n] !== null) { syncManual(); v.currentTime = hotCues[n]; }
    else { hotCues[n] = v.currentTime; updateCueUI(n); saveCues(); }
  }

  function clearCue(n) { hotCues[n] = null; updateCueUI(n); saveCues(); }

  // 動画が変わったら A-B / キューを切り替える (広告の読み込みでは消えない)
  function checkVideoChange() {
    if (location.href === lastHref) return;   // URL が変わっていなければ何もしない
    lastHref = location.href;
    const key = videoKey();
    if (key === currentVideoKey) return;
    currentVideoKey = key;
    finishSmoothSeek();
    clearLoop();
    loadCues(key);
    syncVideoChanged();
  }

  // ==========================================================
  //  ±0.1s スムーズシーク
  // ==========================================================
  function finishSmoothSeek() {
    clearTimeout(smoothTimer); smoothTimer = null;
    if (originalSpeed !== null && smoothVideo) smoothVideo.playbackRate = originalSpeed;
    originalSpeed = null; smoothDir = 0; smoothVideo = null; smoothEndTime = 0;
  }

  function nudge(amount) {
    // リップシンク中は「ずらす」= 同期の補正値を動かす (速度は同期が管理しているため)
    if (Sync.on) { syncAddOffset(amount); return; }
    const v = getVideo(); if (!v || isAd()) return;
    // 一時停止中・裏タブ・読み込み中は直接シーク
    if (v.paused || document.hidden || v.readyState < 2) {
      finishSmoothSeek();
      v.currentTime = Math.max(0, v.currentTime + amount);
      return;
    }
    const dir = Math.sign(amount);
    if (originalSpeed !== null && (dir !== smoothDir || smoothVideo !== v)) finishSmoothSeek(); // 逆方向は一旦リセット
    if (originalSpeed === null) originalSpeed = v.playbackRate;

    const temp = dir > 0 ? Math.min(originalSpeed + 3.0, 16.0) : 0.1;
    const diff = temp - originalSpeed;
    if ((dir > 0 && diff <= 0) || (dir < 0 && diff >= 0)) {
      finishSmoothSeek();
      v.currentTime += amount;
      return;
    }
    const ms = (amount / diff) * 1000;
    smoothDir = dir; smoothVideo = v;
    v.playbackRate = temp;
    const now = Date.now();
    smoothEndTime = Math.max(now, smoothEndTime) + ms;
    clearTimeout(smoothTimer);
    smoothTimer = setTimeout(finishSmoothSeek, smoothEndTime - now);
  }

  document.addEventListener('visibilitychange', () => { if (document.hidden) finishSmoothSeek(); });

  // ==========================================================
  //  リップシンク: DJ の出音 / Pro DJ Link に MV を自動追従させる
  //   位置は bridge(Python) が「DJの出音」と「MVの音声」を照合して決める。
  //   普段は速度の微調整で寄せ、大きく離れた時だけジャンプする (sync-core.js)。
  //   機能OFF の時は WebSocket もタイマーも動かさない。
  // ==========================================================
  const Sync = {
    ws: null, connected: false, on: false, clock: null, ctl: null,
    timer: null, retryTimer: null,
    last: { state: 'off' }, note: '', src: null, offsets: {}, offsetsLoaded: false, subscribed: false,
  };
  const syncNow = () => performance.now() / 1000;
  const syncAvailable = () => isYouTube && settingsLoaded && settings.masterEnable && settings.enableSync;
  const syncVideoId = () => (currentVideoKey && currentVideoKey.startsWith('yt:') ? currentVideoKey.slice(3) : null);
  const syncSrc = () => Sync.src || 'audio';
  const syncOfsKey = () => syncSrc() + ':' + currentVideoKey;
  const syncGetOffset = () => Sync.offsets[syncOfsKey()] || 0;
  const syncSend = (o) => { if (Sync.ws && Sync.ws.readyState === 1) Sync.ws.send(JSON.stringify(o)); };

  function syncSetOffset(v) {
    const key = syncOfsKey();
    if (!currentVideoKey) return;
    delete Sync.offsets[key];
    Sync.offsets[key] = Math.round(v * 1000) / 1000;   // 最新を末尾へ
    const keys = Object.keys(Sync.offsets);
    while (keys.length > CUE_STORE_MAX) delete Sync.offsets[keys.shift()];
    storageSet({ [SYNC_OFS_KEY]: Sync.offsets });
    updateSyncUI(true);
  }
  const syncAddOffset = (d) => syncSetOffset(syncGetOffset() + d);

  function syncConnect() {
    if (Sync.ws || !syncAvailable()) return;
    clearTimeout(Sync.retryTimer); Sync.retryTimer = null;
    let ws;
    try { ws = new WebSocket(`ws://127.0.0.1:${settings.syncPort}`); } catch { syncScheduleRetry(); return; }
    Sync.ws = ws;
    ws.onopen = () => {
      Sync.connected = true; Sync.subscribed = false;
      syncSend({ type: 'video', id: syncVideoId() });   // OFF でも MV 音声の解析は先に始めてもらう
      syncSubscribe();
      updateSyncUI(true);
    };
    ws.onclose = () => {
      if (Sync.ws === ws) { Sync.ws = null; Sync.connected = false; Sync.clock = null; if (Sync.ctl) Sync.ctl.m = null; }
      updateSyncUI(true);
      syncScheduleRetry();
    };
    ws.onerror = () => {};
    ws.onmessage = (e) => {
      let m; try { m = JSON.parse(e.data); } catch { return; }
      if (m.type === 'state') { Sync.src = m.src; updateSyncUI(true); }
      else if (m.type === 'clock' && Sync.on) { Sync.clock = m; Sync.src = m.src; Sync.ctl.onClock(m, syncNow()); }
    };
  }
  function syncScheduleRetry() {
    if (Sync.retryTimer || !syncAvailable()) return;
    Sync.retryTimer = setTimeout(() => { Sync.retryTimer = null; syncConnect(); }, 2000);
  }
  function syncDisconnect() {
    clearTimeout(Sync.retryTimer); Sync.retryTimer = null;
    if (Sync.ws) { const ws = Sync.ws; Sync.ws = null; ws.onclose = null; ws.close(); }
    Sync.connected = false; Sync.clock = null;
  }
  // 同期 ON の時だけクロック(30回/秒)を送ってもらう
  function syncSubscribe() {
    if (Sync.subscribed === Sync.on) return;
    Sync.subscribed = Sync.on;
    syncSend({ type: 'subscribe', value: Sync.on });
  }

  function syncVideoChanged() {
    if (Sync.ctl) { Sync.ctl.lastSeekAt = -1e9; Sync.ctl.learnAt = 0; }
    syncSend({ type: 'video', id: syncVideoId() });
    updateSyncUI(true);
  }

  function setSyncOn(on, note) {
    on = !!on && syncAvailable();
    Sync.note = note || '';
    if (on === Sync.on) { updateSyncUI(true); return; }
    Sync.on = on;
    if (on) {
      finishSmoothSeek();
      clearLoop();
      Sync.ctl = new LipSyncCore.SyncController({ jump: settings.syncJump, maxCorr: settings.syncMaxCorr });
      Sync.clock = null;
      syncConnect();
      clearInterval(Sync.timer);
      Sync.timer = setInterval(syncTick, 20);
    } else {
      clearInterval(Sync.timer); Sync.timer = null;
      // 止めた時は「DJ のテンポ(0.01刻み)」で再生を続ける
      const v = getVideo();
      const r = Sync.ctl && Sync.ctl.m ? Sync.ctl.m.rate : null;
      if (v && r > 0) v.playbackRate = Math.min(4, Math.max(0.1, Math.round(r * 100) / 100));
      Sync.clock = null; Sync.last = { state: 'off' };
    }
    syncSubscribe();
    updateSyncUI(true);
  }

  // 手動でシーク/再生操作をした = 同期を止めて手動演出に切り替え
  function syncManual() { if (Sync.on) setSyncOn(false, '手動操作でOFF'); }

  function syncTick() {
    const c = Sync.clock;
    if (!c || !currentVideoKey) return;
    const v = getVideo();
    if (!v || v.readyState < 1) return;
    if (isAd()) { Sync.last = { state: 'ad' }; return; }
    // hold: 音声がまだ合っていない → 動画には触らない
    // ProLink で未対応付けの時も、手動合わせ(Tap)をしていない限り DJ 曲の時間では動かさない
    if (c.hold || (c.mapped === false && !(syncOfsKey() in Sync.offsets))) { Sync.last = { state: 'hold' }; return; }
    Sync.last = Sync.ctl.tick(v, syncNow(), syncGetOffset());
  }

  // タップ合わせ: 動画を合わせたいフレームで止めておき、DJ 側がそこに来た瞬間に押す
  function syncTap() {
    if (!Sync.on) setSyncOn(true);
    const v = getVideo(), mp = Sync.ctl && Sync.ctl.masterAt(syncNow());
    if (v && mp != null) syncSetOffset(v.currentTime - mp);
  }

  function syncApplySettings() {
    if (Sync.ctl) { Sync.ctl.o.jump = settings.syncJump; Sync.ctl.o.maxCorr = settings.syncMaxCorr; }
    if (syncAvailable()) syncConnect();
    else { setSyncOn(false); syncDisconnect(); }
    const row = $('.ypc-row-sync');
    if (row) row.style.display = syncAvailable() ? 'flex' : 'none';
  }

  // ==========================================================
  //  <video> へのイベント登録
  // ==========================================================
  function bindVideo(v) {
    if (boundVideos.has(v)) return;
    boundVideos.add(v);

    v.addEventListener('loadedmetadata', () => { checkVideoChange(); applyLoopState(); });
    v.addEventListener('play', () => { applyLoopState(); updatePlayUI(); if (loopA !== null && loopB !== null) startFrameWatch(); });
    v.addEventListener('pause', updatePlayUI);
    v.addEventListener('timeupdate', () => {
      if (v !== cachedVideo) return;
      if (loopA !== null && loopB !== null) checkAB(v, v.currentTime);  // 裏タブなど rVFC が止まる時の保険
      if (settings.autoLoop && !v.loop && !isAd()) v.loop = true;     // YouTube に外されたら戻す
    });
    v.addEventListener('ratechange', () => { if (originalSpeed === null) updateSpeedUI(); });
    applyLoopState();
  }

  // ==========================================================
  //  UI
  // ==========================================================
  const $ = (sel) => ui ? ui.container.querySelector(sel) : null;

  function updateLoopUI() {
    $('#ypc-loop-a')?.classList.toggle('active-loop-ab', loopA !== null);
    $('#ypc-loop-b')?.classList.toggle('active-loop-ab', loopB !== null);
  }
  function updateCueUI(n) { $(`.ypc-cue[data-cue="${n}"]`)?.classList.toggle('active-cue', hotCues[n] !== null); }
  function updateAllCueUI() { updateCueUI(1); updateCueUI(2); updateCueUI(3); }
  function updatePlayUI() { const b = $('#ypc-play-pause'), v = getVideo(); if (b && v) b.textContent = v.paused ? '▶' : '⏸'; }

  // 表示が変わる時だけ DOM を書き換える (同期中は速度が毎秒何十回も変わるため)
  let shownSpeed = null;
  function updateSpeedUI() {
    if (!ui || !ui.speedDisplay) return;
    const v = getVideo(); if (!v) return;
    const txt = v.playbackRate.toFixed(2);
    if (txt === shownSpeed) return;
    shownSpeed = txt;
    ui.speedDisplay.textContent = txt + 'x';
    ui.speedSlider.value = v.playbackRate;
  }
  function updateLoopBtnUI() {
    const b = $('#ypc-loop-toggle'); if (!b) return;
    b.textContent = settings.autoLoop ? 'Loop: ON' : 'Loop: OFF';
    b.classList.toggle('active-loop', settings.autoLoop);
  }

  const fmtOfs = (x) => (x >= 0 ? '+' : '') + x.toFixed(2) + 's';
  let shownSyncStatus = null;
  function updateSyncUI(force) {
    if (!ui || !ui.syncStatus) return;
    // コントローラーが見えていない時は書き換えない
    if (!force && !ui.player.matches(':hover')) return;
    const btn = ui.syncBtn, c = Sync.clock, L = Sync.last;
    btn.textContent = Sync.on ? 'Sync: ON' : 'Sync: OFF';
    btn.classList.toggle('active-sync', Sync.on);
    ui.syncSrcBtn.textContent = syncSrc() === 'prolink' ? 'ProLink' : 'Audio';
    ui.syncOfs.textContent = fmtOfs(syncGetOffset());
    let s;
    if (!Sync.connected) s = 'bridge 未接続';
    else if (!Sync.on) s = Sync.note || '待機中';
    else if (!c) s = '受信待ち';
    else if (/ref:[^ ]*:error/.test(c.info || '')) s = 'MV音声の取得に失敗 (Alt+R で再試行)';
    else if (L.state === 'hold') s = c.src === 'prolink' && c.mapped === false ? '音声で対応付け中' : (/ref:[^ ]*:loading/.test(c.info || '') ? 'MV音声を解析中' : '音声を照合中');
    else if (L.state === 'ad') s = '広告中';
    else s = `${L.state === 'lock' ? '● LOCK' : L.state === 'jump' ? '↷ JUMP' : L.state === 'paused' ? '❚❚' : '◐ 追従'} ${L.err != null ? Math.round(L.err * 1000) + 'ms' : ''} x${(c.rate || 0).toFixed(3)}${c.deck ? ' D' + c.deck : ''}`;
    if (s !== shownSyncStatus) { shownSyncStatus = s; ui.syncStatus.textContent = s; }
  }

  function updateUIPosition() {
    if (!ui) return;
    const { container, player } = ui;
    const playerHeight = player.clientHeight;
    const uiHeight = container.getBoundingClientRect().height || (settings.enableThirdRow ? 140 : 90);
    const minBottom = 60;
    const maxBottom = Math.max(minBottom, playerHeight - uiHeight - 10);
    const pos = Math.max(0, Math.min(100, settings.uiPosition));
    container.style.bottom = `${minBottom + (maxBottom - minBottom) * (pos / 100)}px`;
  }
  window.addEventListener('resize', updateUIPosition);

  function injectStyles() {
    if (document.getElementById('ypc-styles')) return;
    const style = document.createElement('style');
    style.id = 'ypc-styles';
    // backdrop-filter は表示中だけ掛ける (透明でも動画の毎フレーム再描画で GPU を使うため)
    style.textContent = `
      #ypc-container {
        position: absolute; bottom: 60px; left: 50%;
        transform: translateX(-50%); transform-origin: bottom center;
        z-index: 9999; background: rgba(28, 28, 28, 0.85);
        color: #eee; padding: 12px 20px; border-radius: 8px;
        display: flex; flex-direction: column; gap: 12px; align-items: center;
        font-family: "YouTube Noto", Roboto, sans-serif; font-size: 15px;
        opacity: 0; transition: opacity 0.2s ease-in-out;
        box-shadow: 0 4px 10px rgba(0,0,0,0.5); border: 1px solid rgba(255,255,255,0.1);
        width: max-content;
      }
      .ypc-host:hover #ypc-container, #ypc-container:hover { opacity: var(--ypc-hover-opacity, 1.0); backdrop-filter: blur(4px); }
      .ypc-row { display: flex; align-items: center; justify-content: flex-start; gap: 20px; width: 100%; }
      .ypc-group { display: flex; align-items: center; gap: 6px; }
      .ypc-label { font-weight: 500; margin-right: 4px; color: #aaa; }
      .ypc-btn {
        background: rgba(255, 255, 255, 0.15); border: none; color: white;
        padding: 8px 12px; font-size: 15px; border-radius: 4px; cursor: pointer;
        font-weight: bold; transition: background 0.1s;
      }
      .ypc-btn:hover { background: rgba(255, 255, 255, 0.25); }
      .ypc-btn:active { background: rgba(255, 255, 255, 0.4); }
      .ypc-btn.active-loop { background: rgba(204, 0, 0, 0.8); }
      .ypc-btn.active-loop-ab { background: rgba(0, 150, 136, 0.9); }
      .ypc-btn.active-cue { background: rgba(255, 160, 0, 0.9); color: #fff; }
      .ypc-btn.active-sync { background: rgba(30, 136, 229, 0.95); }
      #ypc-speed-slider { cursor: pointer; width: 100px; accent-color: #f00; }
      .ypc-loop-group-yt { margin-left: auto; border-left: 1px solid #555; padding-left: 20px; }
      #ypc-sync-ofs { width: 58px; text-align: center; font-variant-numeric: tabular-nums; font-weight: bold; }
      #ypc-sync-status { min-width: 170px; color: #9fd3ff; font-variant-numeric: tabular-nums; font-size: 14px; }
      #ypc-container.ypc-compact { width: 90%; padding: 10px 15px; gap: 10px; }
      #ypc-container.ypc-compact .ypc-row { flex-wrap: wrap; justify-content: center; gap: 8px; }
      #ypc-container.ypc-compact .ypc-group { flex-wrap: wrap; justify-content: center; width: 100%; }
      #ypc-container.ypc-compact .ypc-btn { flex: 1 1 auto; padding: 12px 5px; text-align: center; }
      #ypc-container.ypc-compact .ypc-loop-group-yt { margin-left: 0; border-left: none; padding-left: 0; }
    `;
    (document.head || document.documentElement).appendChild(style);
  }

  function removeUI() {
    if (!ui) { document.getElementById('ypc-container')?.remove(); return; }
    ui.resizeObs.disconnect();
    clearInterval(ui.syncStatusTimer);
    ui.player.classList.remove('ypc-host');
    ui.container.remove();
    ui = null;
    shownSpeed = null; shownSyncStatus = null;
  }

  function buildUI(player) {
    injectStyles();
    const container = document.createElement('div');
    container.id = 'ypc-container';
    ['click', 'mousedown', 'dblclick', 'touchstart', 'contextmenu', 'wheel'].forEach(t =>
      container.addEventListener(t, (e) => e.stopPropagation()));

    const speedUI = isYouTube ? `
      <div class="ypc-group">
        <span class="ypc-label">Speed:</span>
        <button class="ypc-btn" id="ypc-speed-down">-0.01</button>
        <span id="ypc-speed-display" style="width: 48px; text-align: center; font-variant-numeric: tabular-nums; font-size: 15px; font-weight: bold;">1.00x</span>
        <button class="ypc-btn" id="ypc-speed-up">+0.01</button>
        <input type="range" id="ypc-speed-slider" min="0.1" max="4.0" step="0.01" value="1.0" style="margin-left: 8px; flex: 1;">
        <button class="ypc-btn" id="ypc-speed-reset">Reset</button>
      </div>` : '';

    const syncUI = isYouTube ? `
      <div class="ypc-row ypc-row-sync" style="border-top: 1px solid rgba(255,255,255,0.1); padding-top: 10px; margin-top: -5px;">
        <div class="ypc-group">
          <span class="ypc-label" title="DJの出音 / Pro DJ Link にMVを自動追従&#10;Alt+Y: ON/OFF">LipSync:</span>
          <button class="ypc-btn" id="ypc-sync-toggle" style="min-width: 100px;">Sync: OFF</button>
          <button class="ypc-btn" id="ypc-sync-src" title="Alt+S: Audio / ProLink 切替" style="min-width: 84px;">Audio</button>
        </div>
        <div class="ypc-group">
          <span class="ypc-label" title="動画ごとに保存&#10;Sync中は Z/X で ±0.1s、Shift+Z/X で ±0.02s">Offset:</span>
          <button class="ypc-btn" id="ypc-sync-ofs-down">-</button>
          <span id="ypc-sync-ofs">+0.00s</span>
          <button class="ypc-btn" id="ypc-sync-ofs-up">+</button>
          <button class="ypc-btn" id="ypc-sync-tap" title="Alt+C: 動画を合わせたいフレームで止めておき、DJ側がそこに来た瞬間に押す&#10;右クリック: 補正値を0に戻す">Tap</button>
        </div>
        <span id="ypc-sync-status">bridge 未接続</span>
      </div>` : '';

    container.innerHTML = `
      <div class="ypc-row">
        <button class="ypc-btn" id="ypc-play-pause" style="min-width: 40px; flex: 0 0 auto;">▶</button>
        <div class="ypc-group" style="flex: 1;">
          <span class="ypc-label">Adjust:</span>
          <button class="ypc-btn" id="ypc-seek-start" title="最初に戻る">|◀</button>
          <button class="ypc-btn ypc-seek" data-val="-5">-5s</button>
          <button class="ypc-btn ypc-seek" data-val="5">+5s</button>
          <button class="ypc-btn ypc-seek" data-val="-1">-1s</button>
          <button class="ypc-btn ypc-seek" data-val="1">+1s</button>
          <button class="ypc-btn ypc-seek" data-val="-0.1" title="Z キー (Sync中は補正値)">-0.1s</button>
          <button class="ypc-btn ypc-seek" data-val="0.1" title="X キー (Sync中は補正値)">+0.1s</button>
        </div>
      </div>
      <div class="ypc-row">
        ${speedUI}
        <div class="${isYouTube ? 'ypc-group ypc-loop-group-yt' : 'ypc-group'}">
          <button class="ypc-btn" id="ypc-loop-toggle" style="min-width: 90px;">Loop: OFF</button>
        </div>
      </div>
      <div class="ypc-row ypc-row-3" style="border-top: 1px solid rgba(255,255,255,0.1); padding-top: 10px; margin-top: -5px;">
        <div class="ypc-group">
          <span class="ypc-label" title="In: A / Out: S / Clear: D">A-B Loop:</span>
          <button class="ypc-btn" id="ypc-loop-a" title="A キー">In</button>
          <button class="ypc-btn" id="ypc-loop-b" title="S キー">Out</button>
          <button class="ypc-btn" id="ypc-loop-quick">+${settings.quickLoopTime}s</button>
          <button class="ypc-btn" id="ypc-loop-clear" title="D キー">Clear</button>
        </div>
        <div class="ypc-group" style="margin-left: auto; border-left: 1px solid #555; padding-left: 15px;">
          <span class="ypc-label" title="未登録時に押すと現在地を記憶&#10;右クリック / Shift+キー で削除&#10;キューは動画ごとに保存されます">HOT CUE (Q/W/E):</span>
          <button class="ypc-btn ypc-cue" data-cue="1">1</button>
          <button class="ypc-btn ypc-cue" data-cue="2">2</button>
          <button class="ypc-btn ypc-cue" data-cue="3">3</button>
        </div>
      </div>
      ${syncUI}`;
    container.querySelector('.ypc-row-3').style.display = settings.enableThirdRow ? 'flex' : 'none';
    const syncRow = container.querySelector('.ypc-row-sync');
    if (syncRow) syncRow.style.display = syncAvailable() ? 'flex' : 'none';

    player.classList.add('ypc-host');
    player.appendChild(container);

    const resizeObs = new ResizeObserver((entries) => {
      for (const entry of entries) {
        const { width, height } = entry.contentRect;
        const rows = 2 + (settings.enableThirdRow ? 1 : 0) + (syncAvailable() ? 1 : 0);
        let scale;
        if (width < 650) {
          container.classList.add('ypc-compact');
          scale = rows <= 2 ? 1.0 : height < 250 ? 0.6 : height < 350 ? 0.75 : 0.9;
        } else {
          container.classList.remove('ypc-compact');
          scale = Math.max(0.6, Math.min(1.0, width / 800));
        }
        container.style.transform = `translateX(-50%) scale(${scale})`;
        updateUIPosition();
      }
    });
    resizeObs.observe(player);
    ui = {
      container, player, resizeObs,
      speedDisplay: container.querySelector('#ypc-speed-display'),
      speedSlider: container.querySelector('#ypc-speed-slider'),
      syncBtn: container.querySelector('#ypc-sync-toggle'),
      syncSrcBtn: container.querySelector('#ypc-sync-src'),
      syncOfs: container.querySelector('#ypc-sync-ofs'),
      syncStatus: container.querySelector('#ypc-sync-status'),
      syncStatusTimer: null,
    };

    // --- ボタン (押した時点の動画を毎回取得する) ---
    const on = (sel, fn) => container.querySelector(sel)?.addEventListener('click', fn);
    on('#ypc-play-pause', () => { const v = getVideo(); if (v) { syncManual(); v.paused ? v.play() : v.pause(); } });
    on('#ypc-seek-start', () => { const v = getVideo(); if (v) { syncManual(); v.currentTime = 0; } });
    container.querySelectorAll('.ypc-seek').forEach(btn => btn.addEventListener('click', () => {
      const val = parseFloat(btn.dataset.val);
      if (Math.abs(val) <= 0.2) nudge(val);
      else { const v = getVideo(); if (v) { syncManual(); v.currentTime = Math.max(0, v.currentTime + val); } }
    }));
    on('#ypc-loop-a', setIn);
    on('#ypc-loop-b', setOut);
    on('#ypc-loop-quick', setQuickLoop);
    on('#ypc-loop-clear', clearLoop);
    container.querySelectorAll('.ypc-cue').forEach(btn => {
      const n = parseInt(btn.dataset.cue, 10);
      btn.addEventListener('click', () => triggerCue(n));
      btn.addEventListener('contextmenu', (e) => { e.preventDefault(); clearCue(n); });
    });
    on('#ypc-loop-toggle', () => {
      settings.autoLoop = !settings.autoLoop;
      storageSet({ autoLoop: settings.autoLoop });
      const v = getVideo();
      if (v) v.loop = settings.autoLoop && !isAd();
      updateLoopBtnUI();
    });

    if (isYouTube) {
      const slider = ui.speedSlider, display = ui.speedDisplay;
      const current = () => originalSpeed !== null ? originalSpeed : (getVideo()?.playbackRate ?? 1);
      const setSpeed = (s) => {
        syncManual();
        s = Math.min(4.0, Math.max(0.1, Math.round(s * 100) / 100));
        const v = getVideo(); if (!v) return;
        if (originalSpeed !== null) originalSpeed = s; else v.playbackRate = s;
        shownSpeed = s.toFixed(2);
        display.textContent = shownSpeed + 'x';
        slider.value = s;
      };
      slider.addEventListener('input', (e) => setSpeed(parseFloat(e.target.value)));
      on('#ypc-speed-reset', () => setSpeed(1.0));
      on('#ypc-speed-down', () => setSpeed(current() - 0.01));
      on('#ypc-speed-up', () => setSpeed(current() + 0.01));
      slider.addEventListener('wheel', (e) => { e.preventDefault(); setSpeed(current() + (e.deltaY < 0 ? 0.01 : -0.01)); }, { passive: false });

      on('#ypc-sync-toggle', () => setSyncOn(!Sync.on));
      on('#ypc-sync-src', () => syncSend({ type: 'source', value: syncSrc() === 'audio' ? 'prolink' : 'audio' }));
      on('#ypc-sync-ofs-down', () => syncAddOffset(-0.02));
      on('#ypc-sync-ofs-up', () => syncAddOffset(0.02));
      on('#ypc-sync-tap', syncTap);
      container.querySelector('#ypc-sync-tap').addEventListener('contextmenu', (e) => { e.preventDefault(); syncSetOffset(0); });
      // 状態表示: 4回/秒、コントローラーが見えている時だけ
      ui.syncStatusTimer = setInterval(() => { if (Sync.on || Sync.connected) updateSyncUI(false); }, 250);
    }

    updatePlayUI(); updateSpeedUI(); updateLoopUI(); updateAllCueUI(); updateLoopBtnUI(); updateSyncUI(true);
    setTimeout(updateUIPosition, 50);
  }

  // ==========================================================
  //  UI の設置/維持 (1秒ごと + YouTube のページ遷移時)
  // ==========================================================
  let tickTimer = null;
  function ensureUI() {
    if (!alive()) {   // 拡張機能が再読み込みされた古いスクリプト
      clearInterval(tickTimer); clearInterval(Sync.timer); syncDisconnect();
      return;
    }
    if (!settingsLoaded) return;

    const enabled = settings.masterEnable && isPlayerPage() && !(isNiconico && !settings.enableNico);
    if (!enabled) { removeUI(); return; }

    const player = getPlayer(), video = refreshVideo();
    if (!player || !video) return;

    bindVideo(video);
    observeAd(player);
    checkVideoChange();

    if (ui && ui.player === player && ui.container.isConnected) return;
    removeUI();
    buildUI(player);
  }

  tickTimer = setInterval(ensureUI, 1000);
  document.addEventListener('yt-navigate-finish', () => setTimeout(ensureUI, 0));

  // ==========================================================
  //  キーボードショートカット
  //   Q/W/E: ホットキュー (Shift で削除)  A/S/D: In/Out/Clear  Z/X: ∓0.1s
  //   LipSync: Alt+Y ON/OFF  Alt+C Tap  Alt+S 入力切替  Alt+←/→ 補正値  Alt+R 探し直し
  //            Alt+1〜6 デッキ固定  Alt+` マスターデッキ追従
  // ==========================================================
  function handleSyncKey(e) {
    const step = e.shiftKey ? 0.25 : 0.02;
    switch (e.code) {
      case 'KeyY': setSyncOn(!Sync.on); return true;
      case 'KeyC': syncTap(); return true;
      case 'KeyS': syncSend({ type: 'source', value: syncSrc() === 'audio' ? 'prolink' : 'audio' }); return true;
      case 'KeyR': syncSend({ type: 'relock' }); return true;
      case 'ArrowRight': syncAddOffset(step); return true;
      case 'ArrowLeft': syncAddOffset(-step); return true;
      case 'Backquote': syncSend({ type: 'deck', value: 0 }); return true;
      case 'Digit1': case 'Digit2': case 'Digit3': case 'Digit4': case 'Digit5': case 'Digit6':
        syncSend({ type: 'deck', value: +e.code.slice(5) }); return true;
    }
    return false;
  }

  document.addEventListener('keydown', (e) => {
    if (!settingsLoaded || !settings.masterEnable || !ui) return;
    if (e.ctrlKey || e.metaKey) return;
    const t = e.target;
    if (t && (['INPUT', 'TEXTAREA', 'SELECT'].includes(t.tagName) || t.isContentEditable)) return;

    if (e.altKey) {
      if (syncAvailable() && !e.repeat && handleSyncKey(e)) { e.preventDefault(); e.stopPropagation(); }
      return;
    }

    const row3 = settings.enableThirdRow;
    let handled = true;
    switch (e.code) {
      case 'KeyQ': case 'KeyW': case 'KeyE': {
        if (!row3) { handled = false; break; }
        if (e.repeat) break;
        const n = { KeyQ: 1, KeyW: 2, KeyE: 3 }[e.code];
        e.shiftKey ? clearCue(n) : triggerCue(n);
        break;
      }
      case 'KeyA': if (!row3 || e.shiftKey) { handled = false; break; } if (!e.repeat) setIn(); break;
      case 'KeyS': if (!row3 || e.shiftKey) { handled = false; break; } if (!e.repeat) setOut(); break;
      case 'KeyD': if (!row3 || e.shiftKey) { handled = false; break; } if (!e.repeat) clearLoop(); break;
      case 'KeyZ': case 'KeyX': {
        const dir = e.code === 'KeyZ' ? -1 : 1;
        if (e.shiftKey) {                          // Shift+Z/X は Sync 中だけ: 補正値 ±0.02s
          if (!Sync.on) { handled = false; break; }
          syncAddOffset(dir * 0.02);
        } else nudge(dir * 0.1);
        break;
      }
      default: handled = false;
    }
    if (handled) { e.preventDefault(); e.stopPropagation(); }
  }, { capture: true });

  // ==========================================================
  //  設定の読み込み / 変更反映
  // ==========================================================
  chrome.storage.local.get({ ...DEFAULTS, [SYNC_OFS_KEY]: {} }, (items) => {
    Sync.offsets = items[SYNC_OFS_KEY] || {};
    delete items[SYNC_OFS_KEY];
    settings = items;
    // 旧バージョン (サイトの localStorage) のループ設定を引き継ぐ
    try {
      const legacy = localStorage.getItem('ypc-auto-loop');
      if (legacy !== null) {
        if (legacy === 'true') { settings.autoLoop = true; storageSet({ autoLoop: true }); }
        localStorage.removeItem('ypc-auto-loop');
      }
    } catch {}
    settingsLoaded = true;
    document.documentElement.style.setProperty('--ypc-hover-opacity', settings.uiOpacity);
    ensureUI();
    if (syncAvailable()) syncConnect();
  });

  chrome.storage.onChanged.addListener((changes, area) => {
    if (area !== 'local') return;
    for (const k of Object.keys(DEFAULTS)) if (changes[k]) settings[k] = changes[k].newValue;

    if (changes.uiOpacity) document.documentElement.style.setProperty('--ypc-hover-opacity', settings.uiOpacity);
    if (changes.masterEnable || changes.enableNico) ensureUI();
    if (changes.uiPosition) updateUIPosition();
    if (changes.enableThirdRow || changes.quickLoopTime) {
      const row3 = $('.ypc-row-3');
      if (row3) row3.style.display = settings.enableThirdRow ? 'flex' : 'none';
      const q = $('#ypc-loop-quick');
      if (q) q.textContent = `+${settings.quickLoopTime}s`;
      updateUIPosition();
    }
    if (changes.autoLoop) {
      const v = getVideo();
      if (v) v.loop = settings.autoLoop && !isAd();
      updateLoopBtnUI();
    }
    if (changes.masterEnable || changes.enableSync || changes.syncJump || changes.syncMaxCorr || changes.syncPort) {
      if (changes.syncPort) syncDisconnect();
      syncApplySettings();
      updateUIPosition();
    }
  });
})();
