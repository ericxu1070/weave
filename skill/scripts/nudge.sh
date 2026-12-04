#!/usr/bin/env bash
# PreToolUse hook (Grep|Glob|Bash): the first vault search of a session gets a one-time reminder that the
# weave graph answers "which notes are about X / how do X and Y connect" better than grep. Never blocks.
# A session that has already run `weave.py query` is not reminded.
set -uo pipefail
input=$(cat)
field() { jq -r "$1 // empty" <<<"$input"; }
sid=$(field .session_id)
[[ -n $sid ]] || exit 0
mark="${XDG_RUNTIME_DIR:-${TMPDIR:-/tmp}}/weave-nudge/$sid"
[[ -e $mark ]] && exit 0

tool=$(field .tool_name)
if [[ $tool == Bash ]]; then
  cmd=$(field .tool_input.command)
  if [[ $cmd == *weave.py\ query* ]]; then
    mkdir -p "${mark%/*}" && touch "$mark"
    exit 0
  fi
  grep -qE '(^|[;&|(]|[[:space:]])(grep|rg|find)[[:space:]]' <<<"$cmd" || exit 0
fi

# Only searches of the notes themselves: skip tooling folders.
where=$(field .tool_input.path)
case "$where" in */.claude*|.claude*|*/logs*|logs*|*/.git*) exit 0 ;; esac

mkdir -p "${mark%/*}" && touch "$mark"
msg='Vault graph (weave), shown once per session: to find notes and PDFs about a topic, `python3 .claude/skills/weave/scripts/weave.py query search "topic"` ranks them by meaning and lists their typed links; `query node "Name"` gives one note'"'"'s links and concepts; `query path "A" "B"` shows how two notes connect. Grep is still right for exact strings.'
jq -nc --arg m "$msg" '{hookSpecificOutput:{hookEventName:"PreToolUse",additionalContext:$m}}'
exit 0
