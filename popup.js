document.addEventListener('DOMContentLoaded', () => {
  const GITHUB_REPO = "kuroten-kgw/YouTube-In-Player-Controller"; 

  const masterEnableCb = document.getElementById('master-enable');
  const posSlider = document.getElementById('pos-slider');
  const posVal = document.getElementById('pos-val');
  const opacitySlider = document.getElementById('opacity-slider');
  const opacityVal = document.getElementById('opacity-val');
  
  const thirdRowEnableCb = document.getElementById('third-row-enable');
  const quickLoopSlider = document.getElementById('quick-loop-slider');
  const quickLoopVal = document.getElementById('quick-loop-val');
  
  const nicoEnableCb = document.getElementById('nico-enable');
  const biliEnableCb = document.getElementById('bili-enable');
  const syncEnableCb = document.getElementById('sync-enable');
  const syncJumpSlider = document.getElementById('sync-jump-slider');
  const syncJumpVal = document.getElementById('sync-jump-val');
  const syncCorrSlider = document.getElementById('sync-corr-slider');
  const syncCorrVal = document.getElementById('sync-corr-val');
  const syncOfsSlider = document.getElementById('sync-ofs-slider');
  const syncOfsVal = document.getElementById('sync-ofs-val');
  const fmtOfs = (x) => (x >= 0 ? '+' : '') + x.toFixed(2);
  const showSyncParts = () => {
    const on = syncEnableCb.checked;
    document.getElementById('sync-settings').style.display = on ? 'block' : 'none';
    document.querySelectorAll('.sync-only').forEach(el => { el.style.display = on ? '' : 'none'; });
  };
  const closeBtn = document.getElementById('close-btn');
  const updateBtn = document.getElementById('update-btn');
  const updateStatus = document.getElementById('update-status');

  const saveSettingsInstantly = () => {
    chrome.storage.local.set({
      masterEnable: masterEnableCb.checked,
      uiPosition: parseInt(posSlider.value, 10), 
      uiOpacity: parseFloat(opacitySlider.value),
      enableThirdRow: thirdRowEnableCb.checked,
      quickLoopTime: parseInt(quickLoopSlider.value, 10),
      enableNico: nicoEnableCb.checked,
      enableBili: biliEnableCb.checked,
      enableSync: syncEnableCb.checked,
      syncJump: parseFloat(syncJumpSlider.value),
      syncMaxCorr: parseInt(syncCorrSlider.value, 10) / 100,
      syncOffsetDefault: parseFloat(syncOfsSlider.value)
    });
  };

  chrome.storage.local.get({ 
    masterEnable: true, 
    uiPosition: 15, 
    uiOpacity: 1.0, 
    enableThirdRow: true,
    quickLoopTime: 10,
    enableNico: false,
    enableBili: false,
    enableSync: false,
    syncJump: 0.6,
    syncMaxCorr: 0.08,
    syncOffsetDefault: 0
  }, (items) => {
    masterEnableCb.checked = items.masterEnable;
    posSlider.value = items.uiPosition;
    posVal.textContent = items.uiPosition;
    opacitySlider.value = items.uiOpacity;
    opacityVal.textContent = items.uiOpacity.toFixed(1);
    
    thirdRowEnableCb.checked = items.enableThirdRow;
    quickLoopSlider.value = items.quickLoopTime;
    quickLoopVal.textContent = items.quickLoopTime;
    
    nicoEnableCb.checked = items.enableNico;
    biliEnableCb.checked = items.enableBili;

    syncEnableCb.checked = items.enableSync;
    syncJumpSlider.value = items.syncJump;
    syncJumpVal.textContent = items.syncJump.toFixed(1);
    syncCorrSlider.value = Math.round(items.syncMaxCorr * 100);
    syncCorrVal.textContent = Math.round(items.syncMaxCorr * 100);
    syncOfsSlider.value = items.syncOffsetDefault;
    syncOfsVal.textContent = fmtOfs(items.syncOffsetDefault);
    showSyncParts();
  });

  masterEnableCb.addEventListener('change', saveSettingsInstantly);
  nicoEnableCb.addEventListener('change', saveSettingsInstantly);
  biliEnableCb.addEventListener('change', saveSettingsInstantly);
  thirdRowEnableCb.addEventListener('change', saveSettingsInstantly);
  syncEnableCb.addEventListener('change', () => { showSyncParts(); saveSettingsInstantly(); });
  syncJumpSlider.addEventListener('input', () => { syncJumpVal.textContent = parseFloat(syncJumpSlider.value).toFixed(1); saveSettingsInstantly(); });
  syncCorrSlider.addEventListener('input', () => { syncCorrVal.textContent = syncCorrSlider.value; saveSettingsInstantly(); });
  
  syncOfsSlider.addEventListener('input', () => { syncOfsVal.textContent = fmtOfs(parseFloat(syncOfsSlider.value)); saveSettingsInstantly(); });
  posSlider.addEventListener('input', () => { posVal.textContent = posSlider.value; saveSettingsInstantly(); });
  opacitySlider.addEventListener('input', () => { opacityVal.textContent = opacitySlider.value; saveSettingsInstantly(); });
  quickLoopSlider.addEventListener('input', () => { quickLoopVal.textContent = quickLoopSlider.value; saveSettingsInstantly(); });

  const enableWheelOnSlider = (slider, step) => {
    slider.addEventListener('wheel', (e) => {
      e.preventDefault(); 
      const currentVal = parseFloat(slider.value);
      if (e.deltaY < 0) slider.value = Math.min(parseFloat(slider.max), currentVal + step);
      else slider.value = Math.max(parseFloat(slider.min), currentVal - step);
      slider.dispatchEvent(new Event('input')); 
    });
  };
  enableWheelOnSlider(posSlider, 1);
  enableWheelOnSlider(opacitySlider, 0.1);
  enableWheelOnSlider(quickLoopSlider, 1);
  enableWheelOnSlider(syncJumpSlider, 0.1);
  enableWheelOnSlider(syncCorrSlider, 1);
  enableWheelOnSlider(syncOfsSlider, 0.01);

  closeBtn.addEventListener('click', () => window.close());

  updateBtn.addEventListener('click', async () => {
    updateBtn.disabled = true;
    updateStatus.textContent = "確認中...";
    updateStatus.style.color = "#333";
    try {
      const res = await fetch(`https://api.github.com/repos/${GITHUB_REPO}/releases/latest`);
      if (!res.ok) throw new Error('取得失敗');
      const data = await res.json();
      const latestVersion = data.tag_name.replace(/^v/, ''); 
      const currentVersion = chrome.runtime.getManifest().version;

      if (latestVersion.localeCompare(currentVersion, undefined, { numeric: true, sensitivity: 'base' }) > 0) {
        updateStatus.textContent = `🎉 新バージョン (v${latestVersion}) があります！`;
        if (/^https:\/\/github\.com\//.test(data.html_url || '')) {
          const a = document.createElement('a');
          a.href = data.html_url;
          a.target = '_blank';
          a.textContent = 'ダウンロードを開く';
          a.style.cssText = 'color: #1976d2; font-weight: bold; text-decoration: underline;';
          updateStatus.append(document.createElement('br'), a);
        }
      } else {
        updateStatus.textContent = "最新バージョンをご利用中です。";
      }
    } catch (err) {
      updateStatus.textContent = "確認に失敗しました。";
      updateStatus.style.color = "red";
    } finally {
      updateBtn.disabled = false;
    }
  });

  // ---------- MIDI コントローラー (v1.6) ----------
  const M = window.YpcMidi;
  const midiEnableCb = document.getElementById('midi-enable');
  const midiRange = document.getElementById('midi-range');
  const midiInvert = document.getElementById('midi-invert');
  const midiStatusEl = document.getElementById('midi-status');
  const midiTable = document.getElementById('midi-table');
  let midiMap = {}, midiLearn = null, learnTimer = null;
  const KIND_TEXT = { abs: 'フェーダー/つまみ', rel: 'ジョグ/エンコーダー' };

  const showMidiParts = () => {
    document.getElementById('midi-settings').style.display = midiEnableCb.checked ? 'block' : 'none';
  };
  const saveMidi = () => chrome.storage.local.set({
    midiEnable: midiEnableCb.checked,
    midiSpeedRange: parseFloat(midiRange.value),
    midiSpeedInvert: midiInvert.checked,
  });
  const showMidiStatus = (st) => {
    midiStatusEl.classList.toggle('err', !!st && !st.ok);
    if (!st) midiStatusEl.textContent = '動画ページを開くと接続状態が表示されます';
    else if (!st.ok) midiStatusEl.textContent = st.err;
    else if (!st.inputs.length) midiStatusEl.textContent = 'MIDI 機器が見つかりません (接続してからページを再読み込み)';
    else midiStatusEl.textContent = '接続中: ' + st.inputs.join(', ');
  };

  const renderMidi = () => {
    midiTable.textContent = '';
    for (const g of M.ACTIONS) {
      if (g.sync && !syncEnableCb.checked) continue;
      const hr = midiTable.insertRow();
      const th = document.createElement('th');
      th.colSpan = 4; th.textContent = g.group;
      hr.appendChild(th);
      for (const [id, name, kind] of g.items) {
        const r = midiTable.insertRow();
        const c0 = r.insertCell();
        c0.textContent = name;
        if (KIND_TEXT[kind]) {
          const k = document.createElement('div');
          k.className = 'kind'; k.textContent = KIND_TEXT[kind];
          c0.appendChild(k);
        }
        const c1 = r.insertCell();
        const learning = midiLearn && midiLearn.action === id;
        c1.className = 'as' + (learning ? ' wait' : midiMap[id] ? '' : ' none');
        c1.textContent = learning ? '操作してください…' : midiMap[id] ? M.keyLabel(midiMap[id]) : '未割り当て';
        const b = document.createElement('button');
        b.className = 'mbtn' + (learning ? ' learn' : '');
        b.textContent = learning ? '中止' : '割当';
        b.addEventListener('click', () => startLearn(learning ? null : id));
        r.insertCell().appendChild(b);
        const x = document.createElement('button');
        x.className = 'mbtn'; x.textContent = '×'; x.title = '割り当てを解除';
        x.disabled = !midiMap[id];
        x.style.visibility = midiMap[id] ? 'visible' : 'hidden';
        x.addEventListener('click', () => {
          const map = { ...midiMap }; delete map[id];
          chrome.storage.local.set({ [M.MAP_KEY]: map });
        });
        r.insertCell().appendChild(x);
      }
    }
  };

  const startLearn = (id) => {
    clearTimeout(learnTimer);
    chrome.storage.local.set({ [M.LEARN_KEY]: id ? { action: id, t: Date.now() } : null });
    if (id) learnTimer = setTimeout(() => {   // 反応が無い時
      chrome.storage.local.get({ [M.LEARN_KEY]: null }, (it) => {
        if (it[M.LEARN_KEY] && it[M.LEARN_KEY].action === id) {
          chrome.storage.local.set({ [M.LEARN_KEY]: null });
          midiStatusEl.classList.add('err');
          midiStatusEl.textContent = '反応がありませんでした。動画ページを表示した状態で、MIDI が「接続中」になっているか確認してください。';
        }
      });
    }, 20000);
  };

  chrome.storage.local.get({ midiEnable: false, midiSpeedRange: 0.08, midiSpeedInvert: false,
                             [M.MAP_KEY]: {}, [M.STATUS_KEY]: null }, (it) => {
    midiEnableCb.checked = it.midiEnable;
    midiRange.value = String(it.midiSpeedRange);
    if (midiRange.value === '') midiRange.value = '0.08';
    midiInvert.checked = it.midiSpeedInvert;
    midiMap = it[M.MAP_KEY] || {};
    showMidiStatus(it[M.STATUS_KEY]);
    showMidiParts();
    renderMidi();
  });
  chrome.storage.onChanged.addListener((ch, area) => {
    if (area !== 'local') return;
    if (ch[M.MAP_KEY]) midiMap = ch[M.MAP_KEY].newValue || {};
    if (ch[M.LEARN_KEY]) { midiLearn = ch[M.LEARN_KEY].newValue || null; if (!midiLearn) clearTimeout(learnTimer); }
    if (ch[M.STATUS_KEY]) showMidiStatus(ch[M.STATUS_KEY].newValue);
    if (ch[M.MAP_KEY] || ch[M.LEARN_KEY]) renderMidi();
  });
  midiEnableCb.addEventListener('change', () => { showMidiParts(); saveMidi(); });
  midiRange.addEventListener('change', saveMidi);
  midiInvert.addEventListener('change', saveMidi);
  syncEnableCb.addEventListener('change', renderMidi);
  document.getElementById('midi-clear-all').addEventListener('click', () => {
    if (confirm('すべての MIDI 割り当てを解除しますか？')) chrome.storage.local.set({ [M.MAP_KEY]: {} });
  });
  window.addEventListener('unload', () => { if (midiLearn) chrome.storage.local.set({ [M.LEARN_KEY]: null }); });
});
