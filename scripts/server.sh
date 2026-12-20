#!/usr/bin/env bash
# Old name, kept so earlier instructions still work. Everything lives in scripts/deploy.sh now:
#   bash scripts/server.sh status | logs | trail | restart | stop | start | ssh | deploy
DIR="$(cd "$(dirname "$0")" && pwd)"
case "${1:-status}" in
  deploy) shift; exec bash "$DIR/deploy.sh" update "$@" ;;
  poweroff) exec bash "$DIR/deploy.sh" ssh <<< 'sudo systemctl poweroff' ;;
  *) exec bash "$DIR/deploy.sh" "$@" ;;
esac
