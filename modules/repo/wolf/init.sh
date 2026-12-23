# Called with the immutable seed and a private writable configuration directory.
set -eu
umask 077
config=$2/config.toml
if [ -e "$config" ] || [ -L "$config" ]; then
    if [ -L "$config" ] || [ ! -f "$config" ] || [ ! -s "$config" ]; then
        echo "Refusing to replace invalid $config; restore your backup" >&2
        exit 1
    fi
    exit 0
fi
if [ -e "$2/key.pem" ] || [ -e "$2/cert.pem" ]; then
    echo "Existing identity but no config; restore your backup" >&2
    exit 1
fi
temp=$(mktemp "$2/.seed.XXXXXX")
trap 'rm -f "$temp"' EXIT
read -r uuid < /proc/sys/kernel/random/uuid
printf 'uuid = "%s"\n' "$uuid" > "$temp"
cat "$1" >> "$temp"
ln "$temp" "$config"
