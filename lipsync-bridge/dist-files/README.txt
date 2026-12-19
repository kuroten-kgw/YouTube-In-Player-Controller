LipSync Bridge (YouTube In-Player Controller v1.5 以降用)
====================================================

DJ の出音 (ライン/マイク入力) や CDJ (Pro DJ Link) に合わせて、
YouTube / ニコニコ動画 / BiliBili の MV を自動で追従させるための常駐ソフトです。
Chrome 拡張「YouTube In-Player Controller v1.5 以降」と一緒に使います (ニコニコ動画 / BiliBili は v1.6 以降)。
Python や ffmpeg のインストールは不要です。

■ 使い方
1. LipSyncBridge.exe を起動
2. 「入力デバイス」で DJ の音が入ってくるデバイスを選び、[開始]
   (「起動時に開始」にチェックすると次回から自動で開始)
3. Chrome 拡張のポップアップで「リップシンク機能を使う」にチェック
4. YouTube で MV を開き、コントローラー4段目の Sync を押す (Alt+Y)
   (ニコニコ動画 / BiliBili は、ポップアップの「〜でもUIを表示」も ON にする)

■ 画面の見方
- 拡張機能 : 接続中のタブ数 / Sync ON のタブ数
- MV       : 開いている MV と音声の解析状態 (初回は取得・解析に十数秒)
- 照合     : ● LOCK のとき MV 上の位置と速度に追従中
- 入力レベル: 音が来ているか。ほぼ振り切れている/全く動かない時は入力を見直す

■ うまく合わない時
- 動画の音はミュート (マイクが MV 自身の音を拾うため)
- 同じ PC で DJ ソフトを鳴らしている時は「ステレオ ミキサー」等のループバック入力が確実
- 「取得失敗」と出たら [yt-dlpを更新] を押してから、動画のページで Alt+R
- ニコニコ動画 / BiliBili のログインが必要な動画は、Chrome でログインして見られる状態なら使えます
- 詳しく調べたい時は「診断ログ」にチェック (2秒ごとに状態をログに表示)

■ 初回に自動でダウンロードするもの
MV の音声を取得するため、初めて MV を開いた時に次の公式配布物を
%LOCALAPPDATA%\YouTubeInPlayerController\tools に保存します。
- yt-dlp.exe (https://github.com/yt-dlp/yt-dlp)
- qjs.exe   (QuickJS-ng。PC に Deno / Node.js があればそちらを使うので不要)
解析結果は %LOCALAPPDATA%\YouTubeInPlayerController\lipsync-cache に保存されます。
(MV 1本あたり約1〜3MB。合計が「解析キャッシュ上限」(初期値500MB) を超えると、
 長く開いていないMVから自動で削除します。0 にすると無制限。「今すぐ整理」ですぐ削除)
アンインストールはこのフォルダと上記フォルダを削除するだけです。

■ 注意
- ProLink は同じ PC で rekordbox を起動しているとポートが衝突することがあります
- Windows のファイアウォールの確認が出たら「プライベート ネットワーク」を許可してください (ProLink 使用時)
