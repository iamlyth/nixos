#!/bin/bash
# GoW sources launcher as its session user. Sway re-enters this file to run the app.
set -eu
launcher() {
    if (( EUID == 0 )) || ! grep -Eq '^CapEff:[[:space:]]+0+$' /proc/$$/status ||
        ! grep -Eq '^NoNewPrivs:[[:space:]]+1$' /proc/$$/status; then
        echo 'Retrobox requires an unprivileged session' >&2
        exit 1
    fi
    test -S "${XDG_RUNTIME_DIR:?}/${WAYLAND_DISPLAY:?}"
    test -S "${PULSE_SERVER:?}"
    export WLR_BACKENDS=wayland XDG_CURRENT_DESKTOP=sway XDG_SESSION_TYPE=wayland
    config="$XDG_RUNTIME_DIR/retrobox.sway"
    cat > "$config" <<EOF
xwayland enable
default_border none
output * resolution ${GAMESCOPE_WIDTH:?}x${GAMESCOPE_HEIGHT:?} position 0,0
exec bash /opt/gow/launch-comp.sh
EOF
    dbus-run-session -- sway --unsupported-gpu -c "$config"
}

if [[ ${BASH_SOURCE[0]} == "$0" ]]; then
    trap 'swaymsg exit >/dev/null || true' EXIT
    test -n "${DISPLAY:?}"
    export SSL_CERT_FILE=@ca@/etc/ssl/certs/ca-bundle.crt
    export LIBGL_DRIVERS_PATH=@mesa@/lib/dri
    export __EGL_VENDOR_LIBRARY_DIRS=@mesa@/share/glvnd/egl_vendor.d
    export LD_LIBRARY_PATH=@mesa@/lib
    @package@/bin/retrobox --wolf
fi
