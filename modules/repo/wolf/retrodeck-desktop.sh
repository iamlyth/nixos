# Keep the lock in the parent: Flatpak closes inherited descriptors.
set -eu
# No saves tree exists during initial desktop setup. Wolf cannot register a
# shared profile until it does. Once initialized, a missing lock target is fatal.
if [[ -d $HOME/retrodeck/saves || -e $HOME/.var/app/net.retrodeck.retrodeck/config/retrodeck/.lock ]]; then
    exec 9<"$HOME/retrodeck/saves"
    if ! flock -n 9; then
        message='RetroDECK is already running. Quit the game and end the Wolf lobby first.'
        printf '%s\n' "$message" >&2
        if [[ -n ${DBUS_SESSION_BUS_ADDRESS:-} ]]; then notify-send RetroDECK "$message" || true; fi
        exit 75
    fi
fi
args=()
if [[ ${1:-} == --configurator ]]; then
    args+=(--command=configurator)
    shift
fi
flatpak run --system "${args[@]}" net.retrodeck.retrodeck "$@"
exit $?
