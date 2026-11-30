#!/usr/bin/python3 -B
import hashlib
import os
from pathlib import Path
import shlex
import subprocess
import sys


def prepare(root):
    # 這份名單來自實機已驗證簽章的 APT 套件索引。
    manifest = Path(__file__).with_name("raspbian-armhf-packages.lock")
    for line in manifest.read_text().splitlines():
        url, filename, size, checksum = shlex.split(line)
        package = root / filename
        subprocess.run(["curl", "-fLsS", "--retry", "2", "-o", package, url], check=True)
        algorithm, expected = checksum.lower().split(":")
        if package.stat().st_size != int(size) or hashlib.new(algorithm, package.read_bytes()).hexdigest() != expected:
            raise ValueError(f"套件驗證失敗：{filename}")
        members = subprocess.check_output(["ar", "t", package], text=True).splitlines()
        member = next(entry for entry in members if entry.startswith("data.tar."))
        data = subprocess.check_output(["ar", "p", package, member])
        if member.endswith(".zst"):
            data = subprocess.run(["zstd", "-dc"], input=data, stdout=subprocess.PIPE, check=True).stdout
        subprocess.run(["tar", "-xf", "-", "-C", root / "sysroot"], input=data, check=True)

    # 發行標籤已替工作區套件填入 0.160.0，該標籤所附的 lockfile 仍為 0.0.0。
    lockfile = root / "codex-rust-v0.160.0/codex-rs/Cargo.lock"
    packages = lockfile.read_text().split("[[package]]")
    replacements = 0
    for index, entry in enumerate(packages):
        if '\nversion = "0.0.0"\n' in entry and '\nsource = ' not in entry:
            packages[index] = entry.replace('\nversion = "0.0.0"\n', '\nversion = "0.160.0"\n')
            replacements += 1
        if '\nname = "pagable"\nversion = "0.4.1"\n' in entry:
            registry = 'source = "registry+https://github.com/rust-lang/crates.io-index"\n'
            checksum = 'checksum = "3658968938a4d1eaa1987e69dcd84b01fb067c5b3416dccc8d71373b6ded6821"\n'
            if registry not in entry or checksum not in entry:
                raise ValueError("pagable 原始來源與發行鎖檔不符")
            packages[index] = entry.replace(registry, "").replace(checksum, "")
    if replacements != 159:
        raise ValueError("工作區版本與 0.160.0 發行鎖檔不符")
    lockfile.write_text("[[package]]".join(packages))


def compiler(root, name, args):
    if name == "rustc-host-map":
        rustc, *args = args
        if "--target" not in args and "--crate-type" in args and args[args.index("--crate-type") + 1] == "proc-macro":
            linker = root / "toolchain/lib/rustlib/aarch64-apple-darwin/bin/gcc-ld/ld64.lld"
            args.extend(["-C", f"link-arg=-fuse-ld={linker}"])
        os.execv(rustc, [rustc, *args])

    zig = str(root / "zig-wheel/ziglang/zig")
    tool = name.removeprefix("arm-linux-gnueabihf-")
    if tool in ("ar", "ranlib"):
        os.execv(zig, [zig, tool, *args])
    if tool not in ("gcc", "g++"):
        raise ValueError(f"未知的編譯工具：{tool}")
    # Zig 使用三段目標名稱。以等效的 Clang 選項保留 Cargo 傳來的前處理設定。
    translated = []
    for arg in args:
        if arg != "--target=arm-unknown-linux-gnueabihf":
            translated.extend(arg.split(",")[1:] if arg.startswith("-Wp,") else [arg])
    mode = "cc" if tool == "gcc" else "c++"
    os.execv(zig, [zig, mode, "-target", "arm-linux-gnueabihf", "-mcpu=arm1176jzf_s", *translated])


if __name__ == "__main__":
    root = Path(os.environ["QUOTA_CROSS_ROOT"])
    name = Path(sys.argv[0]).name
    if name == "tools.py":
        prepare(root)
    else:
        compiler(root, name, sys.argv[1:])
