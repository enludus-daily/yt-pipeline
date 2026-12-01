# 2 つのチャンネルに投稿する（2026-11-30 から）

同じ Google アカウントの下に 2 つのチャンネルがある。どのコマンドも `--channel <key>` で投稿先を選ぶ。**付けないときは今までどおり `enludus-apps`**。

| key | チャンネル | 言語 | 待ち行列 | 予約の枠 | トークン |
|---|---|---|---|---|---|
| `enludus-apps`（既定） | Enludus（AI ships an app a day・アプリ紹介） | 英語 | `publish/queue/` | 12:00 ET（day*）・16:00 ET | `.cache/tokens/enludus-apps.json`（無ければ旧 `.cache/youtube-token.json`） |
| `iceland` | アイスランドのふしぎ帖（ブランドアカウント） | 日本語 | `publish/queue/iceland/` | 19:00 JST | `.cache/tokens/iceland.json` |

設定はチャンネルごとに `config/channels/<key>.json`：スコープ、待ち行列、予約の規則（タイムゾーンと時刻）、既定値（カテゴリ・言語・タグ・公開設定・AI 申告）、概要欄のテンプレートとその変数（`vars`）、字幕の言語。

## トークン

- 1 チャンネル 1 ファイル（`.cache/tokens/<key>.json`、git に入らない）。`--auth --channel <key>` は必ずそのチャンネルのファイルに書くので、別のチャンネルのトークンを上書きしない（`--auth` は `--channel` 必須）
- 移行：`python tools/migrate_tokens.py` が旧トークンを `.cache/backup/youtube-token.<日時>.json` に控え、`.cache/tokens/enludus-apps.json` へコピーする（旧ファイルは消さない）。移行前でも既定チャンネルは旧ファイルを読むので、コードを pull しただけでは投稿は止まらない
- スコープ：`enludus-apps` は今までどおり `youtube.upload` だけ（審査の申請で書いた範囲）。`iceland` は字幕（captions.insert）とテストの削除のために `youtube.force-ssl` も持つ
- 確認：`python common/upload.py --whoami --channel <key>`。`iceland` は channels.list（mine=true）。`enludus-apps` は upload だけのトークンなので channels.list を呼べず、最後に上げた公開動画のチャンネルを oEmbed で調べる

## コマンド

```bash
# Enludus（今までと同じ。--channel enludus-apps を付けても同じ）
python publish/schedule.py
python publish/upload_queue.py

# アイスランドのふしぎ帖
python common/upload.py --auth --channel iceland            # 最初の 1 回。Google の画面でブランドアカウントを選ぶ
python tools/test_upload.py --channel iceland               # 非公開のダミーを上げ、チャンネルを確かめて削除
python iceland/make_post.py "<Drive の回フォルダ>"            # publish/queue/iceland/ に入れる
python publish/schedule.py --channel iceland
python publish/upload_queue.py --channel iceland            # .srt は字幕、.jpg はサムネイルとして一緒に上げる
python common/upload.py --attach <動画ID> --channel iceland --thumbnail x.jpg   # サムネイル・字幕のやり直し
```

字幕とサムネイルは「おまけ」扱い：失敗しても投稿は止めず、警告と `output/uploads.jsonl` への記録だけ。新しいチャンネルは電話番号の確認（https://www.youtube.com/verify ）が済むまでカスタムサムネイルが 403 になる。

## アイスランドの回フォルダ（Google Drive `Iceland Channel/010_公開順v4_第01〜20回/<NNN>_<題>__<コード>/`）

`iceland/make_post.py` が読むもの（2026-11-30 決定。ファイル名は本人が「任せる」、出典は `出典.txt`、予約は 19:00 JST）:

| ファイル | 中身 | 必須 |
|---|---|---|
| `<コード>_本編.mp4` | 完成した動画（例 `R01_本編.mp4`） | ○ |
| `概要欄.txt` | 回の説明（台本から 1〜3 段落で要約したもの） | ○ |
| `タイトル.txt` | YouTube のタイトル 1 行。無ければフォルダ名から | |
| `出典.txt` | 出典（概要欄にそのまま載る。写真を使った回は、作者・ライセンスもここに書く。例：Wikimedia Commons の CC BY-SA は表示が必要） | ○（無いときだけ `出典と編集メモ.txt` から「名前: URL」の行を拾い、警告を出す） |
| `<コード>_字幕.srt` | 完成した字幕。`仮字幕.srt` は上げない | |
| `サムネイル.jpg` | サムネイル | |

概要欄は `config/channels/iceland/description.txt`：回の説明 → AI 映像の注記 → 出典 → チャンネル紹介。ナレーションは本人の声（AivisSpeech、`tools/voice_clone/`）なので音声のクレジットは書かない（2026-12-01 から。VOICEVOX は使わない）。BGM・効果音も自作（Stable Audio）なのでクレジットは書かない。

## 割り当て（クォータ）

1 つの Cloud プロジェクトを 2 チャンネルで共有する。1 日 10,000 ユニット。videos.insert は専用の枠（新しい計算で 1 回およそ 100 以下）、captions.insert 400、thumbnails.set 50、channels.list 1、videos.delete 50。今の本数（Enludus 1 本＋アイスランド 1〜2 本）なら足りる。

## AI 生成コンテンツの申告（2026-11-30 本人の判断）

写実的な映像は実物の素材（写真など）を使い、AI で作る背景は写実的ではない、とのことなので、`containsSyntheticMedia` は既定で `false`。
写実的な AI 映像（実在の場所・出来事・人物に見えるもの）を使う回だけ、その回の `.json` で `true` にする。
ナレーションの本人の声のクローン（AivisSpeech）は申告の対象外：YouTube ヘルプ「Disclosing use of GenAI content」（https://support.google.com/youtube/answer/14328491）の「開示が不要な例 → 軽微な編集」に、自分の声をクローニングしたナレーション・吹き替えが含まれる（2026-12-01 本人が確認）。
