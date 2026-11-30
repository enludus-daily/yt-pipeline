#!/bin/zsh
# 生成用 Mac（m4-studio、画面が割れていて SSH で使う）を、電源が戻ったら人の手なしで元に戻るようにする。
# 2026-11-30 本人の判断：「完全自動化でいい」（FileVault をオフにして自動ログインする）。
#
#   1. FileVault をオフにする（自動ログインの前提。オフにすると盗まれたときに中身を読まれやすくなる）
#   2. 自動ログイン（起動したらパスワードなしでこのユーザーに入る）
#   3. ログインしたら tmux の中で `claude remote-control` を動かす（launchd。5 分ごとに確かめ、止まっていたら動かし直す）
#   4. 電源が切れて戻ったら自動で起動・スリープしない
#
# 使い方（SSH で）: zsh ~/src/yt-pipeline/tools/mac/setup_autostart.sh
# 何度実行してもよい。パスワードは画面に出ない入力で聞く（ファイルやログには残さない）。
set -u
ME=$(whoami)
REPO=$HOME/src/yt-pipeline
TMUX=/opt/homebrew/bin/tmux
CLAUDE=$HOME/.local/bin/claude
PLIST=$HOME/Library/LaunchAgents/com.enludus.claude-remote-control.plist

echo "== 1. FileVault"
fv=$(fdesetup status)
echo "   $fv"
if echo "$fv" | grep -q "FileVault is On"; then
  echo "   オフにします（Mac のログインのパスワードを聞かれます。復号は裏で進み、数十分かかることがあります）"
  sudo fdesetup disable -user "$ME" || echo "   !! FileVault をオフにできませんでした。上のメッセージを確かめてください"
fi

echo "== 2. 自動ログイン"
if fdesetup status | grep -q "FileVault is Off" && ! fdesetup status | grep -qi "progress"; then
  echo "   $ME のログインのパスワードを入力してください（自動ログイン用。表示されません）"
  read -rs "PW?   password: "; echo
  out=$(sudo sysadminctl -autologin set -userName "$ME" -password "$PW" 2>&1); unset PW
  # sysadminctl は失敗しても 0 で終わることがある（2026-11-30: "SACSetAutoLoginPassword error:22" で ok と表示した）ので、結果で確かめる
  if echo "$out" | grep -qi "error" || [ ! -f /etc/kcpassword ]; then
    echo "   !! 自動ログインを設定できませんでした: $out"
    echo "   FileVault の復号が終わってから（fdesetup status が 'FileVault is Off.' だけになってから）、もう一度このスクリプトを実行してください"
  else
    echo "   ok: 自動ログインを $(sudo defaults read /Library/Preferences/com.apple.loginwindow autoLoginUser 2>/dev/null) に設定"
  fi
else
  echo "   FileVault の復号がまだ終わっていません。終わってから（fdesetup status が Off になってから）もう一度このスクリプトを実行してください"
fi

echo "== 3. ログインしたら Remote Control を動かす（launchd）"
mkdir -p "$HOME/Library/LaunchAgents" "$HOME/Library/Logs"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.enludus.claude-remote-control</string>
  <key>ProgramArguments</key>
  <array>
    <string>/bin/zsh</string><string>-lc</string>
    <string>$TMUX has-session -t rc 2&gt;/dev/null || $TMUX new -d -s rc 'cd $REPO &amp;&amp; caffeinate -i $CLAUDE remote-control'</string>
  </array>
  <key>RunAtLoad</key><true/>
  <key>StartInterval</key><integer>300</integer>
  <key>StandardOutPath</key><string>$HOME/Library/Logs/claude-remote-control.log</string>
  <key>StandardErrorPath</key><string>$HOME/Library/Logs/claude-remote-control.log</string>
</dict>
</plist>
EOF
launchctl bootout "gui/$(id -u)" "$PLIST" 2>/dev/null
launchctl bootstrap "gui/$(id -u)" "$PLIST" && echo "   ok: 登録しました" || echo "   !! 登録に失敗（SSH からだと gui ドメインに入れないことがあります。そのときは次のログインで自動で読み込まれます）"
sleep 3
$TMUX has-session -t rc 2>/dev/null && echo "   ok: tmux の rc セッションが動いています" || echo "   tmux の rc はまだ動いていません（ログイン後に起動します）"

echo "== 4. 電源"
sudo pmset -a autorestart 1 2>/dev/null; sudo pmset -c sleep 0 displaysleep 10 disablesleep 1 2>/dev/null
pmset -g | grep -E "autorestart|^ sleep|disablesleep" | sed 's/^/   /'
pmset -g cap 2>/dev/null | grep -q autorestart || echo "   （この Mac は pmset の autorestart に対応していない。MacBook は、ふたを開けたまま充電器をつなぐと起動する）"
echo "   充電器は 30W 以上を推奨（20W だと Stable Audio の生成中に電池が減り、空になって電源が切れた。2026-11-30）"
echo "   電池:"; pmset -g batt | sed 's/^/   /'
system_profiler SPPowerDataType 2>/dev/null | grep -E "Cycle Count|Condition|Maximum Capacity|Connected|Wattage" | sed 's/^/   /'

echo
echo "終わり。確かめ方：sudo reboot → 2 分ほど待つ → claude.ai/code の環境一覧に m4-studio が出る（SSH も入れる）"
