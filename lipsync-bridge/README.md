# LipSync (YouTube In-Player Controller v1.5〜)

DJが流している曲に YouTube / ニコニコ動画 / BiliBili の MV を自動追従させる機能です。

- 普段は再生速度の微調整だけで寄せ、大きく離れた時（既定 0.6秒以上）だけジャンプ
- **DJ曲の再生時間は MV の時間として使わない**。位置は「DJの出音」と「MVそのものの音声」の照合で決める
- 機能OFF（ポップアップのチェックを外す）の時は WebSocket もタイマーも動かず、v1.5 統合前と同じ負荷

## ブリッジの起動

### exe 版（おすすめ・Python 不要）

`LipSyncBridge.exe` を起動 → 入力デバイスを選んで **開始**。Audio / ProLink の切替、入力レベル、照合状態も画面で確認できます。
MV 音声の取得に使う yt-dlp.exe（と、PC に Deno / Node.js が無ければ QuickJS）は初回に自動でダウンロードされ、`%LOCALAPPDATA%\YouTubeInPlayerController\tools` に置かれます。
サイト側の変更で取得に失敗するようになったら **yt-dlpを更新** を押してください。

exe の作り直し（出力は拡張フォルダの外。既定はデスクトップ\LipSyncBridge-dist）:

```powershell
python -m pip install pyinstaller av
```
```powershell
python -B lipsync-bridge\build_exe.py
```

### スクリプト版

Python 3.11 以上を入れてから（ffmpeg は不要）:

```powershell
python -m pip install -r lipsync-bridge\requirements.txt
```

入力デバイス番号は `--list-devices` で確認:

```powershell
.\start-lipsync-bridge.bat --device 1 --source audio
```

`python -B lipsync-bridge\app.py` で exe 版と同じ画面でも起動できます。

## 使い方

1. ブリッジを起動（上記）
2. 拡張のポップアップで「🎤 リップシンク機能を使う」にチェック
3. YouTube / ニコニコ動画 / BiliBili（後の2つは「〜でもUIを表示」も ON）で MV を開く → コントローラー4段目の **Sync** を押す（または Alt+Y）

MV を開いた時点で（Sync OFF でも）ブリッジが MV 音声の取得・解析を始めます。本番前にまとめて解析しておくこともできます:

```powershell
.\start-lipsync-bridge.bat --prefetch VIDEO_ID1 sm9 https://www.nicovideo.jp/watch/sm9
```

解析結果は `%LOCALAPPDATA%\YouTubeInPlayerController\lipsync-cache` に保存されます（MV 1本あたり約1〜3MB。合計 500MB を超えると、長く開いていない MV から自動で削除。上限は画面の「解析キャッシュ上限」、スクリプト版は `--cache-max MB` で変更、0 で無制限）。

## モード

| モード | MVのどこか | 速度・停止・ホットキュー |
|---|---|---|
| Audio | 音声照合 | 音声照合（ホットキュー後の復帰は約3秒） |
| ProLink | 音声照合で学習 | CDJ から即時 |

音声がまだ合っていない間は動画に触りません（状態表示「音声を照合中」）。音声が使えない現場では **Tap**（Alt+C）で手動で合わせられます。

## 操作との関係

- Sync 中の Z/X・±0.1s ボタン → 補正値 ±0.1s（Shift+Z/X で ±0.02s）
- 再生/一時停止・シーク・速度・A-B ループ（Out / +10s）・HOT CUE のジャンプ → Sync が自動で OFF になり手動演出へ（DJ のテンポで再生を続ける）
- HOT CUE の登録（空きに記憶）と In だけなら Sync は切れない
- 広告中は動画に触らない

## サイトごとの音声の取り方

| サイト | 動画ID | 取り方 |
|---|---|---|
| YouTube | `jNQXAC9IVRw` | Bridge が yt-dlp で取得（ページからは音声を取り出せない配信方式のため） |
| ニコニコ動画 | `nc:sm9` | 拡張機能（`page-audio.js`）がページ内で取得 → WebSocket で Bridge へ。だめなら yt-dlp |
| BiliBili | `bl:BV1xx411c79H`（2つ目以降のパートは `_2`） | 同上 |

- ページ内で取るので、ブラウザでログインして見られる動画ならそのまま使える。Cookie は Bridge に渡さない。yt-dlp を起動しない分だけ速い
- 受け渡し: Bridge → `{"type":"need-audio","id"}`、拡張 → `audio-begin` / バイナリ（256KB 前後ずつ） / `audio-end`（失敗は `audio-fail`）。解析済みの動画では頼まない
- AAC は、exe 版では Windows 標準の Media Foundation でデコード（`mfaudio.py`。Windows の N エディションは Media Feature Pack が必要）
- ニコニコのプレイヤーは再生速度を約0.25秒ごとに戻すため、Sync 中は戻された直後に入れ直す。Sync を切ると速度は 1.0 倍に戻る

### Bridge が必要な理由

- YouTube の音声はページの中から取り出せない
- Pro DJ Link は UDP 通信で、Chrome 拡張からは受信できない

## 注意

- **実機（CDJ・本物の動画サイト・マイク入力）では未検証です**。ProLink のパケット位置は公開仕様（dysentery）に基づきます
- 同じPCで rekordbox を起動していると ProLink のポート（50000〜50002）が衝突することがあります
- ProLink は初めて ProLink モードに切り替えた時に起動します（Audio だけなら通信もスレッドも動きません）
- 仮想CDJ番号は既定 7（`--prolink-device`）
- 同じPCの別ソフトが DJ Link を受信している場合は、そのソフトから生パケットを `127.0.0.1:PORT` に転送してもらい、`--prolink-relay PORT`（exe 版は settings.json の `"prolink_relay_port"`）で受け取れます。この時ブリッジは自分では DJ Link に参加しません
- Chrome のウィンドウが他のウィンドウに隠れると動画が間引かれます。キャプチャする場合は Chrome を `--disable-backgrounding-occluded-windows` 付きで起動
- youtube.com / nicovideo.jp / bilibili.com から localhost への接続で「ローカルネットワークへのアクセス」の許可を求められたら許可してください
- このフォルダで `python` を直接実行する時は `-B` を付けてください（`__pycache__` ができると Chrome が拡張を読み込めなくなります。bridge.py 自体は作らないようにしてあります）

## 位置が合わない時の診断

```powershell
.\start-lipsync-bridge.bat --device 1 --source audio --debug --record $env:USERPROFILE\Desktop\lipsync_rec.wav
```

- `[match] LOCK MV 99.07s x1.030 score=0.61 margin=0.21` … 音声照合が合った位置。score 0.12以上・margin 0.04以上で採用
- `[debug] in=-30.0dBFS ... state=track MV=...` … 2秒ごとの状態。in が -60dBFS 付近なら入力が小さすぎる
- 録った音は後から照合を再現できます（MVの10秒ごとに一致度を表示）:
  ```powershell
  python -B lipsync-bridge\tests\replay.py $env:USERPROFILE\Desktop\lipsync_rec.wav VIDEO_ID
  ```

よくある原因:
- **YouTube の音が鳴っている**: マイクが MV 自身の音を拾って自分に合わせてしまう → YouTube はミュート
- **ノートPC内蔵マイク**: 雑音除去・エコー除去で音楽が崩れる → ライン入力か、Windowsのサウンド設定で「音声の強化」をOFF
- **同じPCでDJソフトを鳴らしている**: マイクより「ステレオミキサー」等のループバック入力の方が確実

## テスト

```powershell
node lipsync-bridge\tests\sim_controller.js
```
```powershell
python -B lipsync-bridge\tests\sim_audio.py
```
```powershell
python -B lipsync-bridge\tests\sim_prolink.py
```
