#!/usr/bin/env bash
# Give the running Wolf RetroDECK session a temporary configuration layout.
set -euo pipefail

c=$(sudo docker ps -q --filter name=WolfRetroDECKShared)
if [[ -z $c ]]; then
  echo 'Open RetroDECK in Wolf and wait for ES-DE, then run this again.' >&2
  exit 1
elif [[ $c == *$'\n'* ]]; then
  echo 'Multiple Wolf RetroDECK sessions found. Refusing to pick one.' >&2
  exit 1
fi

# Expand the runtime path inside the runner, not in the desktop session.
# shellcheck disable=SC2016
sudo docker exec -u retro "$c" sh -c '
  rules=$*
  set -- "${XDG_RUNTIME_DIR:?}"/sway-ipc.*.sock
  if [ "$#" -ne 1 ] || [ ! -S "$1" ]; then
    echo "Expected one Sway socket in Wolf. Is ES-DE ready?" >&2
    exit 1
  fi
  exec swaymsg -s "$1" "$rules"
' sh \
  'floating_modifier Mod1;' \
  'focus_follows_mouse no;' \
  '[title="^ES-DE$"] fullscreen disable, layout tabbed;' \
  'for_window [class="^Zenity$" title="^RetroDECK Configurator$"] focus;' \
  'for_window [floating] border normal;' \
  'bindsym Ctrl+Shift+space floating toggle'
