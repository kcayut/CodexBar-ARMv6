#!/bin/sh
# On Raspberry Pi OS, run: sudo sh install_agy_runtime.sh
# Offline: sudo sh install_agy_runtime.sh /path/to/qemu-aarch64-static /path/to/antigravity
set -eu
umask 077
case $# in 0|2) ;; *) echo "Usage: $0 [QEMU-BINARY AGY-BINARY]" >&2; exit 2 ;; esac
[ "$(id -u)" = 0 ] || { echo 'Run this installer as root.' >&2; exit 1; }
case "$(uname -m)" in armv6l) ;; *) echo 'This runtime is for ARMv6 Linux.' >&2; exit 1 ;; esac
here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
base=/usr/local/lib/quota-desk-agy
release=$base/1.5.18-qemu7.2.22
test ! -L "$base" && test ! -L "$release"
install -d -o root -g root -m 0755 "$base"
stage=$(mktemp -d "$base/.install.XXXXXXXX")
trap 'rm -rf -- "$stage"' EXIT
trap 'exit 1' HUP INT TERM

check() {
    printf '%s  %s\n' "$1" "$2" | sha256sum --check --status
}
validate_binaries() {
    check 561215591d9395bcf7507dcd36964a0ad29ab1c34bacdd4b03c6c4c7cee30409 "$1/qemu-aarch64-static" &&
    check 07f8eef6018b9063b5e499583e3b617251f86dc3eeaec51abb2533afa3110a76 "$1/antigravity"
}
if [ -d "$release" ]; then
    validate_binaries "$release" || { echo 'Installed runtime failed its SHA-256 check.' >&2; exit 1; }
else
    mkdir "$stage/bin"
    if [ "$#" = 2 ]; then
        install -m 0755 -- "$1" "$stage/bin/qemu-aarch64-static"
        install -m 0755 -- "$2" "$stage/bin/antigravity"
    else
        curl -fsSL --proto '=https' --proto-redir '=https' -o "$stage/qemu.deb" \
            'https://archive.raspbian.org/raspbian/pool/main/q/qemu/qemu-user-static_7.2+dfsg-7+deb12u18_armhf.deb'
        check 7c21fe105c0696a1b7d55d66c8fb492073297f2021348cea164cc8ac1bdd7b5d "$stage/qemu.deb"
        dpkg-deb --fsys-tarfile "$stage/qemu.deb" | tar -xO ./usr/bin/qemu-aarch64-static > "$stage/bin/qemu-aarch64-static"
        curl -fsSL --proto '=https' --proto-redir '=https' -o "$stage/agy.tar.gz" \
            'https://github.com/google-antigravity/antigravity-cli/releases/download/1.5.18/agy_cli_linux_arm64_musl.tar.gz'
        check e423fd2ae8bfddee31d0c06e0ecc45b3e7fd0f8a4f0c97278ead1a00678882e0 "$stage/agy.tar.gz"
        tar -xzOf "$stage/agy.tar.gz" antigravity > "$stage/bin/antigravity"
    fi
    validate_binaries "$stage/bin" || { echo 'New runtime failed its SHA-256 check.' >&2; exit 1; }
    chmod 0755 "$stage/bin" "$stage/bin/antigravity" "$stage/bin/qemu-aarch64-static"
    mv -T -- "$stage/bin" "$release"
fi
install -o root -g root -m 0755 "$here/run-agy" "$stage/run-agy"
mv -T -- "$stage/run-agy" "$base/run-agy"
echo 'Installed Antigravity CLI 1.5.18 (ARM64) and QEMU 7.2.22 (ARMv6).'
