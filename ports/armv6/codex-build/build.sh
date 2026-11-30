#!/bin/sh
set -eu

if [ "$#" -ne 1 ] || [ -e "$1" ] || [ -L "$1" ]; then
    echo "用法：sh build.sh 新的輸出檔路徑" >&2
    exit 2
fi
case "$(uname -sm)" in
    "Darwin arm64") ;;
    *) echo "此建置程序使用 Apple Silicon macOS。" >&2; exit 1 ;;
esac
rustc --version | grep -q '^rustc 1\.95\.0 ' || { echo "需要 Rust 1.95.0。" >&2; exit 1; }
host_toolchain=$(rustc --print sysroot)
recipe=$(cd "$(dirname "$0")" && pwd)
output=$(cd "$(dirname "$1")" && pwd)/$(basename "$1")
work=$(mktemp -d /private/tmp/quota-codex-build.XXXXXXXX)
trap 'rm -rf "$work"' EXIT
umask 077
cd "$work"
export QUOTA_CROSS_ROOT="$work"
export TMPDIR="$work/tmp" CARGO_HOME="$work/cargo" RUSTUP_HOME="$work/rustup"
export ZIG_GLOBAL_CACHE_DIR="$work/zig-cache" ZIG_LOCAL_CACHE_DIR="$work/zig-cache"
export XDG_CACHE_HOME="$work/cache" CARGO_TARGET_DIR="$work/target"
mkdir -p tools tmp sysroot cargo rustup

fetch() {
    curl -fLsS --retry 2 -o "$1" "$2"
    printf '%s  %s\n' "$3" "$1" | shasum -a 256 -c -
}
fetch codex.tar.gz https://codeload.github.com/openai/codex/tar.gz/refs/tags/rust-v0.160.0 e9ba182239bb984f1d24a57c8b3abb3da127e0a108e5f17d7a9038688cf4369c
fetch rust-std.tar.xz https://static.rust-lang.org/dist/rust-std-1.95.0-arm-unknown-linux-gnueabihf.tar.xz fda8408ea17881c6529e27e58672d6c628f786cad557fac92856077e7a610239
fetch zig.whl https://files.pythonhosted.org/packages/16/a8/6989b2d0f61f6b33ec7f711b48089fc9d1a53787ce657e81b0b941d22f59/ziglang-0.14.1-py3-none-macosx_12_0_arm64.whl eae7d46746b8e80a4d1a8369b09f7a6aace973ee39207b1b63cfb6bb086e84dc
fetch pkgconf.tar.xz https://distfiles.ariadne.space/pkgconf/pkgconf-2.5.1.tar.xz cd05c9589b9f86ecf044c10a2269822bc9eb001eced2582cfffd658b0a50c243
fetch pagable.crate https://static.crates.io/crates/pagable/pagable-0.4.1.crate 3658968938a4d1eaa1987e69dcd84b01fb067c5b3416dccc8d71373b6ded6821
tar -xf codex.tar.gz
tar -xf rust-std.tar.xz
tar -xf pkgconf.tar.xz
tar -xf pagable.crate
unzip -q zig.whl -d zig-wheel
cp -cR "$host_toolchain" toolchain
target=arm-unknown-linux-gnueabihf
cp -cR rust-std-1.95.0-"$target"/rust-std-"$target"/lib/rustlib/"$target" toolchain/lib/rustlib/
export PATH="$work/toolchain/bin:$work/tools:$PATH"
export RUSTC="$work/toolchain/bin/rustc" RUSTDOC="$work/toolchain/bin/rustdoc"
export SDKROOT="${QUOTA_MACOS_SDK:-/Library/Developer/CommandLineTools/SDKs/MacOSX26.5.sdk}"
test -d "$SDKROOT" || { echo "請用 QUOTA_MACOS_SDK 指定相容的 macOS SDK。" >&2; exit 1; }
(cd pkgconf-2.5.1 && ./configure --prefix="$work/pkgconf-local" && make -j3 && make install)
ln -s "$work/pkgconf-local/bin/pkgconf" tools/pkg-config
for name in gcc g++ ar ranlib; do ln -s "$recipe/tools.py" "tools/arm-linux-gnueabihf-$name"; done
ln -s "$recipe/tools.py" tools/rustc-host-map
export RUSTC_WRAPPER="$work/tools/rustc-host-map"
export CC_arm_unknown_linux_gnueabihf="$work/tools/arm-linux-gnueabihf-gcc"
export CXX_arm_unknown_linux_gnueabihf="$work/tools/arm-linux-gnueabihf-g++"
export AR_arm_unknown_linux_gnueabihf="$work/tools/arm-linux-gnueabihf-ar"
export CARGO_TARGET_ARM_UNKNOWN_LINUX_GNUEABIHF_LINKER="$CC_arm_unknown_linux_gnueabihf"
export PKG_CONFIG_ALLOW_CROSS_arm_unknown_linux_gnueabihf=1
export PKG_CONFIG_SYSROOT_DIR_arm_unknown_linux_gnueabihf="$work/sysroot"
export PKG_CONFIG_LIBDIR_arm_unknown_linux_gnueabihf="$work/sysroot/usr/lib/arm-linux-gnueabihf/pkgconfig:$work/sysroot/usr/share/pkgconfig"
export ARM_UNKNOWN_LINUX_GNUEABIHF_OPENSSL_LIB_DIR="$work/sysroot/usr/lib/arm-linux-gnueabihf"
export ARM_UNKNOWN_LINUX_GNUEABIHF_OPENSSL_INCLUDE_DIR="$work/sysroot/usr/include"
export CFLAGS_arm_unknown_linux_gnueabihf="-I$work/sysroot/usr/include/arm-linux-gnueabihf"
export CARGO_INCREMENTAL=0 CARGO_PROFILE_DEV_DEBUG=0 CARGO_PROFILE_DEV_SPLIT_DEBUGINFO=off CARGO_BUILD_JOBS=5
export CARGO_NET_GIT_FETCH_WITH_CLI=true GIT_TERMINAL_PROMPT=0 GIT_CONFIG_GLOBAL=/dev/null GIT_CONFIG_NOSYSTEM=1
export GIT_CONFIG_COUNT=1 GIT_CONFIG_KEY_0=credential.helper GIT_CONFIG_VALUE_0=""

(cd codex-rust-v0.160.0 && patch -p1 < "$recipe/codex-0.160.0-arm-linux.patch")
(cd pagable-0.4.1 && patch -p1 < "$recipe/pagable-0.4.1-arm-linux.patch")
/usr/bin/python3 -B "$recipe/tools.py"
cd codex-rust-v0.160.0/codex-rs
cargo build --locked --config "patch.crates-io.pagable.path=\"$work/pagable-0.4.1\"" \
    -p codex-app-server --bin codex-app-server --target "$target"
"$work/toolchain/lib/rustlib/aarch64-apple-darwin/bin/rust-objcopy" --strip-all \
    "$CARGO_TARGET_DIR/$target/debug/codex-app-server" "$output"
chmod 755 "$output"
file "$output"
shasum -a 256 "$output"
