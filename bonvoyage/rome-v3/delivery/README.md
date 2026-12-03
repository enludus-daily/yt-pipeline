# Bon Voyage Project ローマ旅 Crew 募集動画 v3 — 納品メモ

作成日: 2026-12-03 / 完成動画: `BonVoyage_Rome_v3.mp4`

## 1. 納品物

| ファイル | 内容 |
|---|---|
| `BonVoyage_Rome_v3.mp4` | 完成動画（縦 1080x1920 / 30fps / H.264 + AAC 48kHz / 55.8 秒） |
| `BonVoyage_Rome_v3.srt` | ナレーションの字幕（任意で使用。動画には焼き込んでいない） |
| `audio/mix.wav` | 完成ミックス（48kHz / 24bit） |
| `audio/voice_stem.wav` | ナレーションのみ（本人音声モデル） |
| `audio/music_stem.wav` | BGM のみ（ダッキング前） |
| `audio/ambience_stem.wav` | 環境音のみ |
| `BonVoyage_Rome_v3_project.zip` | 編集データ一式（下記 3） |
| `cover.jpg` | サムネイル候補（動画内のフレーム） |

## 2. 構成（ナレーション主導の編集）

冒頭3秒で「ローマに行って、何がしたい？」→「現地の人と、しゃべること！」と答えを先に出し、
そのあと観光（コロッセオ、パスタ）を一度見せてから「でも、僕がいちばんやりたいのは……」→ 現地の人に聞きたいことへ戻る構成。
画面の文字は 4 つだけ（「現地の人と、しゃべりたい。」「ガイドブックの外へ。」「まだ会っていない、3人へ。」「ローマで、一緒に話そう。」）。
カットはナレーションの言葉に合わせて切り替え、カメラは各カットでゆっくり 1 方向に動くだけ（ズームの繰り返しなし）。
数カットは紙の上に写真を置いた「雑誌のページ」風の見せ方にしている。

| 時間 (秒) | 画像 | 見せ方 |
|---|---|---|
| 0.00–2.85 | alley_lanterns | 全面 |
| 2.85–6.48 | shop_laugh | 全面 + 文字1 |
| 6.48–8.60 | colosseum_portrait | 全面 |
| 8.60–11.10 | pasta_tall | 全面 |
| 11.10–14.87 | side_street | 雑誌ページ |
| 14.87–17.22 | wave_barista | 全面 |
| 17.22–19.66 | table_four | 全面 |
| 19.66–23.13 | high_five | 雑誌ページ |
| 23.13–28.68 | cafe_street | 全面 + 文字2 |
| 28.68–33.86 | espresso | 全面 |
| 33.86–36.57 | side_street | 全面（別の切り取り） |
| 36.57–41.53 | group_tree | 雑誌ページ + 文字3 |
| 41.53–45.20 | sunset_tall | 全面 |
| 45.20–50.04 | high_five | 全面（別の切り取り） |
| 50.04–55.77 | sunset_wide | 雑誌ページ + CTA |

冒頭と最後に小さく「映像は AI で生成したイメージです」と表示。

## 3. 編集データ（`BonVoyage_Rome_v3_project.zip`）

- `edit.json` … カット・切り取り位置・動き・文字・音の配置をすべて記述した編集データ。これを書き換えて再書き出しできる。
- `build_edit.py` … ナレーションの実際の長さから `edit.json` を作るスクリプト（間の長さ・カット点はここで調整）。
- `render.py` … `edit.json` から映像を書き出す（Python + Pillow + numpy + ffmpeg）。
- `mix.py` … `edit.json` から音のステムとミックスを作る（ffmpeg）。
- `prep_images.py` … 元画像（グリッド画像）から各カットを切り出し、高解像度化した画像を作る。
- `images/` … 編集に使った画像 13 枚（元の AI 生成画像を切り出し、Real-ESRGAN x4plus で 4 倍にして 70%、通常拡大 30% で合成）。
- `voice/` … ナレーション 14 行の WAV と生成設定（`voice.json`, `lines.json`）。
- `music/` … BGM 候補 3 本（採用は `bgm_c.wav`）、環境音 2 本、生成記録 `music.json`。

再書き出し手順:

```
python build_edit.py > edit.json
python render.py edit.json picture.mp4
python mix.py edit.json audio
ffmpeg -i picture.mp4 -i audio/mix.wav -map 0:v -map 1:a -c:v copy -c:a aac -b:a 256k -shortest -movflags +faststart BonVoyage_Rome_v3.mp4
```

フォント: しっぽり明朝 Medium（Shippori Mincho, SIL Open Font License 1.1）。
指示どおりフォントの実体ファイルは同梱していない。再書き出しの際は Google Fonts から `ShipporiMincho-Medium.ttf` を入手して `fonts/` に置く。

## 4. 使ったツールと生成元

| 用途 | ツール / モデル | 実行場所 |
|---|---|---|
| ナレーション | AivisSpeech Engine 1.3.0、話者「自分の声」（style id 1602557792）。本人の録音（約 20.6 分 / 161 クリップ）で学習した Style-Bert-VITS2 2.7.0 JP-Extra モデル。Iceland チャンネルのナレーションと同じモデル | 本人の Windows PC |
| BGM | Audio Studio MCP 1.3.1（MIT）+ Stable Audio 3 Optimized（Stability AI Community License）。歌なし、mellow jazz-folk。候補 3 本から C を採用 | 本人の Mac |
| 環境音 | 同上（SFX、カフェ / 街の音） | 本人の Mac |
| 画像 | 事前に用意された AI 生成画像（handoff `source_images/`）のみ。新規の画像生成はしていない | — |
| 高解像度化 | Real-ESRGAN x4plus（BSD-3-Clause） | クラウド |
| 編集・書き出し・ミックス | 自作スクリプト（Python / Pillow / numpy / ffmpeg） | クラウド |

ナレーションの文言変更: 2 行目「コロッセオも見たいし」を「コロッセオだって見たいし」に変更（本人音声モデルが「コロッセオも」を毎回崩して読んだため）。

声の学習用原音声・アクセストークン類はこの納品物に含めていない。

## 5. QA 結果（実測）

- 長さ 55.77 秒（60 秒未満）、1080x1920、30fps、H.264 (yuv420p) + AAC 48kHz ステレオ、約 125MB（500MB 以下）
- ラウドネス −15.3 LUFS（統合）、トゥルーピーク −1.4 dBFS、音割れなし
- BGM は声が出ている間 約 8dB 下がる（サイドチェイン）
- 文字は画面下側の安全な範囲（左右 96px 以上内側、下端から約 70px 以上上）に配置。明るい背景の上では背景を少し暗くして読めるようにしている
- 確認はフレームの静止画と数値による。**スマートフォン実機での再生確認、耳での最終確認はまだ**

## 6. 権利・注意点

- 画像はすべて AI 生成のイメージ。実際の旅行・現地取材の映像ではない（動画内にも明記）。
- 実在の人物へのインタビューとして見せていない（声は本人のナレーションのみ）。
- Bon Voyage Project の公式ロゴは使っていない（文字で「Bon Voyage Project」と表記のみ）。
- Stable Audio 3（Stability AI Community License）: 年間売上 100 万ドル未満の個人・団体は無料で利用可。**商用目的での利用・配布には Stability AI への登録が必要**（https://stability.ai/community-license）。生成物の権利は利用者に帰属。本作は本人の確認により非商用（2026-12-03、本人談: 「商用目的じゃない」）。そのため登録は不要と判断。将来、商用で使う場合は登録が必要。テキスト条件付けに使われる T5Gemma は Gemma Terms of Use。
- Bon Voyage Project 側の応募規約（AI 生成素材・AI 音声の扱い）は未確認。提出前に応募画面で確認が必要。

## 7. 応募について

Google Drive への保存は応募完了ではない。Bon Voyage Project のサイトの提出画面からアップロードが必要（締切は説明会資料上 2026-12-09 21:00 JST。提出画面で再確認）。
