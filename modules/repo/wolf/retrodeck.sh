#!/bin/bash
# Sourced by the Fedora GoW startup script as retro, not by the host.
set -e

link_content() {
    if [[ -L $2 && $(readlink "$2") == "$1" ]]; then return; fi
    # Never overwrite a pre-existing private folder, even if empty.
    ln -sT "$1" "$2"
}

prepare_content() {
    local data="$HOME/retrodeck" stage
    mkdir -p "$data/ES-DE"
    link_content "$1" "$data/roms"
    # A previous run without desktop artwork may have its own media folder.
    local media="$data/ES-DE/downloaded_media"
    if [[ -d $3 && ! -e $media && ! -L $media ]]; then
        link_content "$3" "$media"
    elif [[ ! -d $3 && -L $media && $(readlink "$media") == "$3" ]]; then
        unlink "$media"
    fi
    # RetroDECK component setup writes support files into bios. Never direct
    # those writes to the original; publish the private copy only once complete.
    if [[ ! -e $data/bios && ! -L $data/bios ]]; then
        stage=$(mktemp -d "$data/.bios.XXXXXX")
        cp -R --reflink=auto "$2/." "$stage/"
        chmod -R u+rwX "$stage"
        mv -T "$stage" "$data/bios"
    fi
}

lock_profile() {
    # Both launchers lock the same directory inode, even across the bind mount.
    if [[ -n ${WOLF_RD_LIBRARY:-} ]]; then
        exec 9<"$WOLF_RD_LIBRARY/saves"
    else
        exec 9>"$HOME/.wolf-retrodeck.lock"
    fi
    flock -n 9 || { echo 'RetroDECK is already running; quit or join its lobby' >&2; exit 1; }
}

launcher() {
    # Docker's procfs submounts are absent. Fail closed if GoW did not drop
    # privileges before handing the session to us.
    local status="/proc/$$/status"
    if (( EUID == 0 )) || [[ -w /proc/sysrq-trigger ]] ||
        ! grep -Eq '^CapEff:[[:space:]]+0+$' "$status" ||
        ! grep -Eq '^NoNewPrivs:[[:space:]]+1$' "$status"; then
        echo 'wolf-retrodeck: unsafe session privileges; refusing to start' >&2
        exit 1
    fi
    umask 077
    lock_profile
    test -S "${XDG_RUNTIME_DIR:?}/${WAYLAND_DISPLAY:?}"
    test -S "${PULSE_SERVER:?}"
    flatpak info --system --show-runtime net.retrodeck.retrodeck
    if [[ -n ${WOLF_RD_LIBRARY:-} ]]; then
        python3 -I -B /opt/gow/retrodeck-profile.py /mnt/desktop "$WOLF_RD_LIBRARY"
    else
        prepare_content /mnt/roms /mnt/bios /mnt/media
    fi
    # No desktop session or DRM fallback. Use only Wolf's Wayland backend.
    export WLR_BACKENDS=wayland XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland
    local config="$XDG_RUNTIME_DIR/retrodeck.sway"
    cat > "$config" <<EOF
xwayland enable
default_border none
output * resolution ${GAMESCOPE_WIDTH:?}x${GAMESCOPE_HEIGHT:?} position 0,0
exec bash /opt/gow/launch-comp.sh
EOF
    dbus-run-session -- sway --unsupported-gpu -c "$config"
}

# The nested compositor invokes this file rather than sourcing it. End the
# session even on a failed Flatpak launch; there is no secondary app to show.
if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    trap 'swaymsg exit >/dev/null || true' EXIT
    test -n "${DISPLAY:?}"
    if [[ -n ${WOLF_RD_LIBRARY:-} ]]; then
        # Explicitly export the target of the private ~/retrodeck link. The
        # desktop config source is for the refresh only, never for Flatpak.
        extra=("--filesystem=$WOLF_RD_LIBRARY" '--filesystem=~/retrodeck')
    else
        extra=('--filesystem=~/retrodeck' --filesystem=/mnt/roms:ro)
        if [[ -d /mnt/media ]]; then extra+=(--filesystem=/mnt/media:ro); fi
    fi
    flatpak run --system --nofilesystem=host:reset --filesystem=/run/udev:ro "${extra[@]}" \
        --socket=x11 --nosocket=wayland --env=QT_QPA_PLATFORM=xcb \
        --socket=pulseaudio --env=PULSE_SINK="${PULSE_SINK:?}" --env=PULSE_SOURCE="${PULSE_SOURCE:?}" \
        net.retrodeck.retrodeck
fi
