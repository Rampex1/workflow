#!/bin/sh
# Stop hook (asyncRewake): messages "Claude finished" to your phone through a Telegram bot,
# with a Continue button (when Claude paused with more to do). Tapping it, or replying to the
# message in Telegram, wakes this session with "continue" or your reply as the prompt (exit 2 = rewake).
# Credentials live in ~/.claude/telegram.env (TELEGRAM_TOKEN, TELEGRAM_CHAT_ID). Needs jq.
# Per session, off by default: the bell on a Workspace app session creates ~/.claude/notify-phone.d/ws-<key>, holding
# the title; the app gives that session WORKSPACE_SESSION=<key>. (A file named after the Claude session id also counts.)
# ponytail: flag files of ended sessions are never cleaned up; they're tiny, delete the folder anytime.
# ponytail: without the listener, a tap or reply is only seen while its own session polls (up to 1h after stop).
# With the listener (`orchestrate phone`, orchestrator/orchestrator/phone.py) running, it alone reads the bot:
# this hook leaves the message's route in $d/routes and waits for $d/<session id>.reply; a reply after
# the hour is typed into the session's Rex pane instead. Also a Notification hook: permission prompts.
in=$(cat)
sid=$(printf '%s' "$in" | jq -r '.session_id // empty')
d="$HOME/.claude/notify-phone.d"
flag="$d/$sid"
[ -n "$sid" ] && [ -f "$flag" ] || { flag="$d/ws-$WORKSPACE_SESSION"; [ -n "$WORKSPACE_SESSION" ] && [ -f "$flag" ]; } || exit 0
. "$HOME/.claude/telegram.env" 2>/dev/null || exit 0
bridge=false
[ -f "$d/bridge.pid" ] && kill -0 "$(cat "$d/bridge.pid")" 2>/dev/null && bridge=true
route() { mkdir -p "$d/routes"; echo "$1" > "$d/routes/$2"; }
# "📍 Rex session › tab · folder" heads every message, so you can tell where it's from (as in phone.py).
where() {
  place=""
  if [ -n "$REX_BLOCK" ]; then
    w=$(rex block inspect "$REX_BLOCK" --json 2>/dev/null | jq -r '.block.window_id // empty')
    t=$(rex do com.superlogical.terminal.title -b "$REX_BLOCK" --json 2>/dev/null | jq -r '.title // ""')
    place=$(rex api call -s "$REX_BLOCK" session.view 2>/dev/null | jq -r --arg w "$w" --arg t "$t" '[.label,
      (.windows[]? | select(.window_id == $w) | .label // "" | if test("^Window [0-9a-f]+$") or . == "" then $t else . end)]
      | map(select(. != null and . != "")) | join(" › ")' 2>/dev/null)
  fi
  folder=$(basename "${CLAUDE_PROJECT_DIR:-$PWD}")
  if [ -n "$place" ]; then echo "📍 $place · $folder"; else echo "📍 $folder"; fi
}

# Claude is waiting on a permission prompt: show it, and a reply (the option's number) is typed into the pane.
if [ "$(printf '%s' "$in" | jq -r .hook_event_name)" = Notification ]; then
  [ "$bridge" = true ] && [ -n "$REX_BLOCK" ] || exit 0
  printf '%s' "$in" | jq -r '.message // ""' | grep -qi permission || exit 0
  title=$(cat "$flag"); [ -n "$title" ] || title=$(basename "${CLAUDE_PROJECT_DIR:-$PWD}")
  sleep 1  # let the prompt draw
  screen=$(rex capture -b "$REX_BLOCK" --trim 2>/dev/null | tail -n 14)
  msg=$(curl -s -m 10 "https://api.telegram.org/bot$TELEGRAM_TOKEN/sendMessage" --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
    --data-urlencode "text=$(where)
🔐 $title: $(printf '%s' "$in" | jq -r .message)

$screen

Reply with the option's number." | jq -r '.result.message_id // empty')
  [ -n "$msg" ] && route "pane $REX_BLOCK" "$msg"
  exit 0
fi

# Claude stops while waiting on a background subagent and is woken when it reports back (a
# <task-notification> naming the launch's tool_use_id). Stay quiet until no agent is pending.
# ponytail: background shells (run_in_background) aren't counted: a dev server never "finishes".
tp=$(printf '%s' "$in" | jq -r '.transcript_path // empty')
if [ -f "$tp" ]; then
  for id in $(jq -r 'select(.type=="user") | .message.content | arrays | .[]
      | select(.type=="tool_result" and ((.content|tostring)|test("Async agent launched"))) | .tool_use_id' "$tp"); do
    grep -q "<tool-use-id>$id</tool-use-id>" "$tp" || exit 0
  done
fi
api="https://api.telegram.org/bot$TELEGRAM_TOKEN"

# Only the latest notification per session keeps listening.
[ -f "$d/$sid.pid" ] && kill "$(cat "$d/$sid.pid")" 2>/dev/null
echo $$ > "$d/$sid.pid"

# HTML escaping for Telegram's parse_mode=HTML.
esc() { sed 's/&/\&amp;/g; s/</\&lt;/g; s/>/\&gt;/g'; }
title=$(cat "$flag")  # from the bell: "<Project> · <session>"
[ -n "$title" ] || title=$(basename "${CLAUDE_PROJECT_DIR:-$PWD}")
title=$(printf '%s' "$title" | esc)
here=$(where | esc)
# A reply ending in "⏭ more to do" means Claude paused with work left.
paused=$(printf '%s' "$in" | jq -r '.last_assistant_message // "" | test("⏭ more to do\\s*$")')
# Excerpt: marker dropped, last ~400 chars starting at a line (or word) boundary.
excerpt=$(printf '%s' "$in" | jq -r '.last_assistant_message // ""
  | sub("\\s*⏭ more to do\\s*$"; "") | sub("\\s+$"; "")
  | if length > 400 then .[-400:] | (if test("\n") then sub("^[^\n]*\n"; "") else sub("^\\S*\\s+"; "") end) | "…" + . else . end
  | gsub("&"; "&amp;") | gsub("<"; "&lt;") | gsub(">"; "&gt;")')
send() { t=$1; shift; curl -s -m 10 "$api/sendMessage" --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
  --data-urlencode "parse_mode=HTML" --data-urlencode "text=$t" "$@"; }
if [ "$paused" = true ]; then
  usage=$(cat "$d/usage.txt" 2>/dev/null)
  msg=$(send "$here
⏸ <b>$title</b>${usage:+
📊 $usage}

$excerpt" --data-urlencode 'reply_markup={"inline_keyboard":[[{"text":"▶ Continue","callback_data":"go"}]]}' \
    | jq -r '.result.message_id // empty')
else  # Continue on every message: nothing asks Claude for the marker now that the bell replaced /notify
  msg=$(send "$here
✅ <b>$title</b>

$excerpt" --data-urlencode 'reply_markup={"inline_keyboard":[[{"text":"▶ Continue","callback_data":"go"}]]}' \
    | jq -r '.result.message_id // empty')
fi
[ -n "$msg" ] || { rm -f "$d/$sid.pid"; exit 0; }

if [ "$bridge" = true ]; then  # the listener reads the bot and leaves the reply in a file
  route "session $sid $REX_BLOCK" "$msg"
  rm -f "$d/$sid.reply"
  end=$(( $(date +%s) + 3600 ))
  while [ "$(date +%s)" -lt "$end" ]; do
    if [ -f "$d/$sid.reply" ]; then
      kind=$(head -n 1 "$d/$sid.reply"); body=$(tail -n +2 "$d/$sid.reply")
      rm -f "$d/$sid.reply" "$d/$sid.pid"
      if [ "$kind" = go ]; then
        echo "The user tapped Continue on their phone: continue working on the task." >&2
      else
        printf 'The user replied from their phone. Treat this as their next prompt:\n%s\n' "$body" >&2
      fi
      exit 2
    fi
    sleep 2
  done
  rm -f "$d/$sid.pid"
  exit 0
fi

# Wait up to 1h for a Continue tap, or a Telegram reply to this message (sent to Claude as the prompt).
# Only updates from your own chat count: a reply becomes a prompt with this session's tool access.
end=$(( $(date +%s) + 3600 ))
while [ "$(date +%s)" -lt "$end" ]; do
  hit=$(curl -s -m 10 "$api/getUpdates?allowed_updates=%5B%22callback_query%22%2C%22message%22%5D" \
    | jq -c --argjson m "$msg" --arg c "$TELEGRAM_CHAT_ID" '[.result[]? | select(
        (.callback_query.message.message_id == $m and (.callback_query.message.chat.id | tostring) == $c)
        or (.message.reply_to_message.message_id == $m and (.message.chat.id | tostring) == $c and .message.text))][0] // empty')
  if [ -n "$hit" ]; then
    curl -s -m 5 "$api/getUpdates?offset=$(( $(printf '%s' "$hit" | jq .update_id) + 1 ))&timeout=0" >/dev/null
    curl -s -m 5 "$api/editMessageReplyMarkup" --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
      --data-urlencode "message_id=$msg" >/dev/null
    rm -f "$d/$sid.pid"
    cq=$(printf '%s' "$hit" | jq -r '.callback_query.id // empty')
    if [ -n "$cq" ]; then
      curl -s -m 5 "$api/answerCallbackQuery" --data-urlencode "callback_query_id=$cq" \
        --data-urlencode "text=Continuing" >/dev/null
      echo "The user tapped Continue on their phone: continue working on the task." >&2
    else
      curl -s -m 5 "$api/setMessageReaction" --data-urlencode "chat_id=$TELEGRAM_CHAT_ID" \
        --data-urlencode "message_id=$(printf '%s' "$hit" | jq .message.message_id)" \
        --data-urlencode 'reaction=[{"type":"emoji","emoji":"👍"}]' >/dev/null
      printf 'The user replied from their phone. Treat this as their next prompt:\n%s\n' \
        "$(printf '%s' "$hit" | jq -r .message.text)" >&2
    fi
    exit 2
  fi
  sleep 3
done
rm -f "$d/$sid.pid"
exit 0
