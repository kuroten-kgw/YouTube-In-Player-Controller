// MIDI で割り当てられる操作の一覧 (content.js と popup.js の両方で使う)
//   種類  btn: ボタン (押した時に1回)  abs: フェーダー/つまみの位置  rel: ジョグ/エンコーダー (回した量)
(() => {
  const ACTIONS = [
    { group: '再生', items: [
      ['play', '再生 / 一時停止', 'btn'],
      ['start', '最初に戻る', 'btn'],
      ['seek-5', '-5秒', 'btn'], ['seek+5', '+5秒', 'btn'],
      ['seek-1', '-1秒', 'btn'], ['seek+1', '+1秒', 'btn'],
      ['nudge-', '-0.1秒', 'btn'], ['nudge+', '+0.1秒', 'btn'],
      ['jog', 'ジョグ (回してシーク)', 'rel'],
      ['volume', '音量', 'abs'],
    ] },
    { group: '速度', items: [
      ['speed-', '速度 -0.01', 'btn'], ['speed+', '速度 +0.01', 'btn'],
      ['speedReset', '速度を 1.00 に戻す', 'btn'],
      ['speedFader', '速度フェーダー', 'abs'],
    ] },
    { group: 'ループ / HOT CUE', items: [
      ['loop', '全体ループ ON/OFF', 'btn'],
      ['abIn', 'A-B Loop In', 'btn'], ['abOut', 'A-B Loop Out', 'btn'],
      ['abQuick', '即時ループ (+◯s)', 'btn'], ['abClear', 'A-B Loop 解除', 'btn'],
      ['cue1', 'HOT CUE 1', 'btn'], ['cue2', 'HOT CUE 2', 'btn'], ['cue3', 'HOT CUE 3', 'btn'],
    ] },
    { group: 'LipSync', sync: true, items: [
      ['sync', 'Sync ON/OFF', 'btn'],
      ['syncSrc', 'Audio / ProLink 切替', 'btn'],
      ['syncTap', 'Tap 合わせ', 'btn'],
      ['syncOfs-', '補正値 -0.02秒', 'btn'], ['syncOfs+', '補正値 +0.02秒', 'btn'],
      ['syncOfsJog', '補正値つまみ (回して調整)', 'rel'],
      ['relock', '照合を探し直す', 'btn'],
    ] },
  ];
  const KIND = {};
  for (const g of ACTIONS) for (const [id, , kind] of g.items) KIND[id] = kind;

  // 'n:0:36' → 'Note 36 (ch1)'
  const keyLabel = (k) => {
    const [t, ch, n] = String(k).split(':');
    const c = `ch${+ch + 1}`;
    return t === 'n' ? `Note ${n} (${c})` : t === 'c' ? `CC ${n} (${c})` : `Pitch Bend (${c})`;
  };

  globalThis.YpcMidi = { ACTIONS, KIND, keyLabel, MAP_KEY: 'ypcMidiMap', LEARN_KEY: 'ypcMidiLearn',
                         STATUS_KEY: 'ypcMidiStatus', OWNER_KEY: 'ypcMidiOwner' };
})();
