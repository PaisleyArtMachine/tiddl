#!/bin/zsh
set -u
launcher_dir="${0:A:h}"
export PATH="$launcher_dir/.venv/bin:/opt/homebrew/bin:$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export TIDDL_PATH="${TIDDL_PATH:-$HOME/.tiddl}"
export TIDDL_LOG_DIR="$launcher_dir/logs"
umask 077
cd "$launcher_dir" || exit 1
/usr/bin/caffeinate -i ./.venv/bin/python ./run_library.py "$@"
result=$?
print ""
print "Launcher ended with status $result."
if [[ -t 0 ]]; then
  read -r "reply?Press Return to close this launcher. "
fi
exit "$result"
