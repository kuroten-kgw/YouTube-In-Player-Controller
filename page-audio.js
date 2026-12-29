// ニコニコ動画 / BiliBili の音声を、開いているページの中で取得する (LipSync の照合用)。
// プレイヤーと同じ手順・同じログイン状態で音声だけを取り、LipSync Bridge へ渡す (yt-dlp を起動するより速くて軽い)。
// YouTube はページから音声を取り出せない配信方式なので、Bridge 側の yt-dlp で取得する。
// ログイン情報(Cookie)はブラウザの外に出さない。Bridge に頼まれた時だけ動く。
(function (g) {
  'use strict';
  const get = async (url, init) => {
    const r = await fetch(url, { credentials: 'include', ...init });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r;
  };

  // ページ内の情報から条件に合うものを探す (サイト側で入れ子の形が変わっても動くように)
  function find(o, test, depth = 0) {
    if (!o || typeof o !== 'object' || depth > 7) return undefined;
    const hit = test(o);
    if (hit) return hit;
    for (const v of Object.values(o)) {
      const r = find(v, test, depth + 1);
      if (r) return r;
    }
    return undefined;
  }
  const lowest = (list) => list.filter(x => x.isAvailable && x.id).sort((a, b) => (a.bitRate || 0) - (b.bitRate || 0))[0]?.id;
  const hex = (s) => new Uint8Array(s.match(/../g).map(x => parseInt(x, 16)));

  // m3u8 → [{url, key: {url, iv} | null}]  (先頭は初期化データ)
  function parsePlaylist(text, base) {
    const out = [];
    let key = null, seq = 0;
    const attr = (line, name) => (line.match(new RegExp(`${name}="([^"]*)"`)) || line.match(new RegExp(`${name}=([^,]*)`)) || [])[1];
    const abs = (u) => new URL(u, base).href;
    for (const line of text.split(/\r?\n/)) {
      if (line.startsWith('#EXT-X-MEDIA-SEQUENCE:')) seq = parseInt(line.slice(22), 10);
      else if (line.startsWith('#EXT-X-KEY:')) {
        const method = attr(line, 'METHOD');
        if (method === 'NONE') key = null;
        else if (method === 'AES-128') key = { url: abs(attr(line, 'URI')), iv: attr(line, 'IV') };
        else throw new Error('未対応の形式: ' + method);
      } else if (line.startsWith('#EXT-X-MAP:')) out.push({ url: abs(attr(line, 'URI')), key: null });
      else if (line && line[0] !== '#') {
        let k = null;
        if (key) k = { url: key.url, iv: key.iv ? hex(key.iv.slice(2).padStart(32, '0')) : hex(seq.toString(16).padStart(32, '0')) };
        out.push({ url: abs(line), key: k });
        seq++;
      }
    }
    return out;
  }

  // n 個の断片を par 本ずつ並行して取り、届いた分から順番どおりに onPart へ渡す
  async function inOrder(n, par, load, onPart, stop) {
    const ready = new Map();
    let next = 0, sent = 0, failed = false;
    const worker = async () => {
      while (next < n) {
        stop();
        const i = next++;
        let data;
        try { data = await load(i); } catch (e) { failed = true; next = n; throw e; }   // 1つでも駄目なら残りも取らない
        if (failed) return;
        ready.set(i, data);
        while (ready.has(sent)) { stop(); onPart(ready.get(sent)); ready.delete(sent); sent++; }
      }
    };
    await Promise.all(Array.from({ length: Math.min(par, n) }, worker));
  }

  // ---------------- ニコニコ動画 (HLS) ----------------
  async function nico(id, onPart, stop) {
    const html = await (await get(`https://www.nicovideo.jp/watch/${id}`)).text();
    const meta = new DOMParser().parseFromString(html, 'text/html').querySelector('meta[name="server-response"]');
    if (!meta) throw new Error('動画の情報がありません');
    const info = JSON.parse(meta.content);
    const media = find(info, o => Array.isArray(o.videos) && Array.isArray(o.audios) && o.audios.some(a => a && a.bitRate) && o);
    const accessKey = find(info, o => typeof o.accessRightKey === 'string' && o.accessRightKey);
    const track = find(info, o => typeof o.watchTrackId === 'string' && o.watchTrackId);
    const video = media && lowest(media.videos), audio = media && lowest(media.audios);
    if (!video || !audio || !accessKey || !track) throw new Error('この動画を視聴できる状態ではありません');
    stop();

    const rights = await (await get(`https://nvapi.nicovideo.jp/v1/watch/${id}/access-rights/hls?actionTrackId=${encodeURIComponent(track)}`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json', 'X-Access-Right-Key': accessKey,
        'X-Request-With': 'https://www.nicovideo.jp', 'X-Frontend-Id': '6', 'X-Frontend-Version': '0',
      },
      body: JSON.stringify({ outputs: [[video, audio]] }),
    })).json();
    const masterUrl = rights.data.contentUrl;
    const master = await (await get(masterUrl)).text();
    const line = master.split(/\r?\n/).find(l => l.startsWith('#EXT-X-MEDIA:') && /TYPE=AUDIO/.test(l));
    const listUrl = new URL(line.match(/URI="([^"]+)"/)[1], masterUrl).href;
    const segs = parsePlaylist(await (await get(listUrl)).text(), listUrl);
    stop();

    const keys = new Map();
    const loadKey = (url) => {
      if (!keys.has(url)) {
        keys.set(url, get(url).then(r => r.arrayBuffer()).then(b => crypto.subtle.importKey('raw', b, 'AES-CBC', false, ['decrypt'])));
      }
      return keys.get(url);
    };
    const load = async ({ url, key }) => {
      for (let tries = 0; ; tries++) {
        try {
          const [data, k] = await Promise.all([get(url).then(r => r.arrayBuffer()), key && loadKey(key.url)]);
          return new Uint8Array(k ? await crypto.subtle.decrypt({ name: 'AES-CBC', iv: key.iv }, k, data) : data);
        } catch (e) { if (tries >= 1) throw e; }
      }
    };
    await inOrder(segs.length, 6, (i) => load(segs[i]), onPart, stop);
  }

  // ---------------- BiliBili (DASH) ----------------
  // id: BV1xx411c79H / av123 (複数パートの動画は末尾に _2 など)
  const BILI_CHUNK = 262144;   // 丸ごとの取得は配信サーバーに断られるので、プレイヤーと同じく分割して取る
  async function bili(id, onPart, stop) {
    const [vid, part] = id.split('_');
    const q = vid.startsWith('av') ? `aid=${vid.slice(2)}` : `bvid=${vid}`;
    const api = async (path) => {
      const j = await (await get('https://api.bilibili.com' + path)).json();
      if (j.code !== 0) throw new Error(`BiliBili ${j.code} ${j.message || ''}`);
      return j.data;
    };
    const page = (await api(`/x/web-interface/view?${q}`)).pages[(parseInt(part, 10) || 1) - 1];
    if (!page) throw new Error('動画のパートが見つかりません');
    stop();
    const play = await api(`/x/player/playurl?${q}&cid=${page.cid}&fnval=16&fnver=0&fourk=0`);
    const audio = (play.dash && play.dash.audio || []).filter(a => /^mp4a/.test(a.codecs)).sort((a, b) => a.bandwidth - b.bandwidth)[0];
    if (!audio) throw new Error('音声がありません');
    let urls = [audio.baseUrl, ...(audio.backupUrl || [])].filter(Boolean);
    stop();

    const range = async (from, to) => {
      let err;
      for (const u of urls) {   // 断られたら予備の配信サーバーへ
        try {
          const r = await fetch(u, { headers: { Range: `bytes=${from}-${to}` } });
          if (r.status !== 206) throw new Error(`HTTP ${r.status}`);
          const total = parseInt((r.headers.get('content-range') || '').split('/')[1], 10);
          const data = new Uint8Array(await r.arrayBuffer());
          if (u !== urls[0]) urls = [u, ...urls.filter(x => x !== u)];
          return { data, total };
        } catch (e) { err = e; }
      }
      throw err;
    };
    const first = await range(0, BILI_CHUNK - 1);
    if (!first.total) throw new Error('音声の大きさが分かりません');
    onPart(first.data);
    const rest = Math.ceil(first.total / BILI_CHUNK) - 1;
    await inOrder(rest, 4, async (i) => {
      const from = (i + 1) * BILI_CHUNK;
      return (await range(from, Math.min(first.total, from + BILI_CHUNK) - 1)).data;
    }, onPart, stop);
  }

  const SITES = { nc: nico, bl: bili };
  // id ("nc:sm9" / "bl:BV…") の音声を取得し、先頭から順に onPart(Uint8Array) へ渡す。cancelled() が true になったら中止
  async function fetchAudio(id, onPart, cancelled = () => false) {
    const stop = () => { if (cancelled()) throw new Error('aborted'); };
    await SITES[id.slice(0, 2)](id.slice(3), onPart, stop);
    stop();
  }

  g.YpcPageAudio = { fetchAudio, parsePlaylist };
})(typeof globalThis !== 'undefined' ? globalThis : this);
