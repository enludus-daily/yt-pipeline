# 自分の声のナレーションモデル（Style-Bert-VITS2 → AivisSpeech）

録音（Google Drive `Iceland Channel/000_共通素材/voice/recordings/`）から、自分の声の読み上げモデルを作って AivisSpeech Engine に登録する仕組み。

**このリポジトリは公開。録音・切り分けた音声・学習したモデルは絶対にここに入れない。**
データはすべて `%USERPROFILE%\voice-clone\`（リポジトリの外）と、Drive の `voice/`（誰とも共有しない）にだけ置く。
`.gitignore` にも `*.aivmx` `*.safetensors` `*.onnx` `*.npy` `**/recordings/` などを入れてあるが、push の前には `git status` で音声・モデルが含まれていないかを必ず確認する。

## 構成

| もの | 場所 | 版 |
|---|---|---|
| Style-Bert-VITS2（学習, JP-Extra） | `%USERPROFILE%\voice-clone\Style-Bert-VITS2`（venv: Python 3.10, torch 2.3.1+cu118） | 2.7.0 |
| AivisSpeech Engine（読み上げ） | `%USERPROFILE%\voice-clone\AivisSpeech-Engine\Windows-x64\run.exe`、ポート **10101** | 1.3.0 |
| aivmlib（AIVMX 変換、PC 内で完結） | 上の venv | 1.2.2 |
| VOICEVOX Engine（比較用） | `%LOCALAPPDATA%\voicevox_engine`、ポート 50021 | 0.26.2 |

依存の固定（SBV2 2.7.0 + torch<2.4 で動かすため）：`faster-whisper>=1.1,<2`、`transformers<4.50`、`setuptools<81`、`soxr`（`%USERPROFILE%\voice-clone\sbv2_overrides.txt`）。

## 録音を足したとき

1. **自分でやること**：`recordings/` に `rec_part06.wav`（または `.m4a`）を置く。
   台本（`voice/声の録音台本_30分.md`）にないパート（新しい回の台本を読んだもの）は、読んだ文を同じ名前の `.txt`（例 `rec_part15.txt`、段落の間は空行）で横に置く。置かなければ書き起こしだけで判定する（精度は下がる）。
2. Enludus の画像生成をしていない時間に、次を実行：
   ```powershell
   powershell -ExecutionPolicy Bypass -File tools\voice_clone\run_voice_pipeline.ps1
   ```
3. 生成されたサンプル（`voice/samples/`）を聞いて、一番良い途中モデルを採用：
   ```powershell
   & "$env:USERPROFILE\voice-clone\Style-Bert-VITS2\venv\Scripts\python.exe" -X utf8 tools\voice_clone\voice_pipeline.py adopt <ステップ数>
   ```
   採用したモデルは AivisSpeech に「自分の声」という名前で入り、**style id は学習し直しても変わらない**（台本処理などはこの id を使えばよい）。

## スクリプトが自動でやること

1. **GPU の確認**：自分の TTS エンジン以外が GPU で計算していたら止まる（Enludus と同時に走らせない）。学習中は VOICEVOX エンジンを一時停止して VRAM を空け、終わったら再起動。
2. **変換**：44.1kHz・モノラル・16bit、80Hz ハイパス（元の録音は読むだけ）。
3. **切り分け**：0.18 秒以上の無音で区切る。
4. **書き起こし**：faster-whisper large-v3 で録音全体を一度に（文脈があるほうが正確）。単語の時刻を区切りに割り当てる。
5. **台本と照合**：かなに直して台本の文（1〜3 文のまとまり）と照合。書き起こしではなく**台本の文**を学習に使う（読み方ヒントの括弧はその読みに置き換え）。
   - 噛んで段落の頭から読み直した所は、**後の読み直しを採用**し、前の分は捨てる。
   - 除くもの：台本と合わない所（噛み・言い直し・雑音）、音割れ、話す速さが他と大きく違う所、切り出した音声だけをもう一度書き起こして端に余計な語や欠けた語がある所。
   - 結果：`%USERPROFILE%\voice-clone\work\dataset_report.json`（採用・除外とその理由）。
6. **学習**：JP-Extra の事前学習モデルから、毎回最初から学習し直す（データが増えるたび）。約 6 個の途中モデルを残す。前回の分は `model_assets\myvoice_rNN` に退避。
7. **変換・登録**：途中モデルを ONNX → AIVMX にして AivisSpeech に「自分の声 rNN sSTEP」として登録（前回の候補は外す。採用した「自分の声」は残る）。
8. **サンプル**：VOICEVOX のサンプルと同じ 2 文（シーン01・03）と、録音に入っていない文を、各途中モデルで `voice/samples/` に作る。
   ファイル名：`r01_8min_e050_s01800_scene01.wav` ＝ 学習 1 回目・録音 8 分・50 エポック・1800 ステップ。

## 他の仕組みからの使い方

AivisSpeech Engine は VOICEVOX ENGINE と同じ API。URL を `http://127.0.0.1:10101` にし、speaker に「自分の声」の style id を渡す。
`GET /speakers` で確認できる。辞書は `/user_dict_word` など VOICEVOX と同じ。

## ナレーションを作る（回ごと）

採用中の声：「自分の声」style id **1602557792**（2026-12-01 から v2_A s6944。`voice_pipeline.py --variant v2_A adopt <step>` で入れ替えても id は同じ）。

```powershell
$py = "$env:USERPROFILE\voice-clone\Style-Bert-VITS2\venv\Scripts\python.exe"
& $py -X utf8 tools\voice_clone\make_narration.py R01 --check            # 全シーン → <回>/narration/myvoice/
& $py -X utf8 tools\voice_clone\make_narration.py R01 --scenes 05,21 --check --takes 5   # 怪しいシーンだけ作り直す
```

- シーンは回フォルダの `ナレーション台本.txt` の「NN｜」見出しごと。台本は漢字のまま。
- 出力：`scene_NN.wav`（48kHz / 24bit / モノラル）、`manifest.json`（テキスト・style id・パラメータ・長さ・Whisper の照合結果）、`<回>_narration_full.wav`（確認用、シーン間 0.5 秒）。
- 読みは AivisSpeech のユーザー辞書で直す：`dictionary.py add` / `check "文"` / `export`（Drive `voice/dictionary.json` に書き出し）。
- Þ・Ð などエンジンが読まずに捨てる文字は、Drive `voice/text_rules.json` の置き換えで読ませる（台本ファイルは変えない）。
- `--check` は Whisper で書き起こして台本と照らす。英字（F、SON など）に書き起こされた文字名は一致が低く出るが、読み間違いとは限らない。
