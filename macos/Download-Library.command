#!/bin/zsh
set -u
export PATH="/Users/matthewstanbro/Documents/tiddl/.venv/bin:/opt/homebrew/bin:/Users/matthewstanbro/.local/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"
export TIDDL_PATH="/Users/matthewstanbro/.tiddl"
export TIDDL_LOG_DIR="/Users/matthewstanbro/Documents/tiddl/logs"
umask 077
cd /Users/matthewstanbro/Documents/tiddl || exit 1
/usr/bin/caffeinate -i /Users/matthewstanbro/Documents/tiddl/.venv/bin/python /Users/matthewstanbro/Documents/tiddl/run_library.py "$@"
result=$?
print ""
print "Launcher ended with status $result."
if [[ -t 0 ]]; then
  read -r "reply?Press Return to close this launcher. "
fi
exit "$result"
