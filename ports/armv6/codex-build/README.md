# 在 Apple Silicon 重建 Pi Zero 的 Codex app-server

這份程序供維護者製作 32 位元 ARMv6 執行檔。日常使用者可在瀏覽器開啟 Pi 管理頁。裝置登入、續期與訂閱額度查詢由 Pi 執行官方 Codex app-server。

## 建置

在本目錄執行以下指令，輸出位置須尚未存在。

```sh
sh build.sh ./codex-app-server
```

已驗證的建置環境為 Apple Silicon macOS、Rust 1.95.0、Apple Command Line Tools 的 macOS 26.5 SDK、CMake 與 zstd。另需 Git、curl、Python 3.9 以上、make、ar、patch、tar 及 unzip。腳本會在 macOS 暫存目錄建立工具鏈複本，下載 Rust ARMv6 標準函式庫、Zig 0.14.1 和建置相依項。請預留約 15 GiB 空間。結束時會清理暫存目錄並印出執行檔 SHA-256。如果相容 SDK 在其他位置，可用 `QUOTA_MACOS_SDK` 指定路徑。

Rust 目標為 `arm-unknown-linux-gnueabihf`，C 編譯器指定 `arm1176jzf_s`。套件使用與實機相同的 Raspbian armhf 函式庫。隨附的套件清單記錄了 Raspberry Pi OS Trixie APT 已驗證索引所列的大小及 SHA-256 或 SHA-512。腳本逐檔核對，並在獨立 sysroot 解開。

## 版本、修正與鎖檔

上游版本為 `rust-v0.160.0`，commit 為 `a956835d020762cb2b570053af06f643a11c0ecc`。建置使用完整的 `codex-app-server`。裝置授權和額度方法可在該版協定說明查看。[OpenAI Codex 原始碼](https://github.com/openai/codex/tree/a956835d020762cb2b570053af06f643a11c0ecc) · [App Server 協定](https://github.com/openai/codex/blob/rust-v0.160.0/codex-rs/app-server/README.md)

- `codex-0.160.0-arm-linux.patch` 將 Linux 系統呼叫編號從該平台的 `libc::c_long` 轉成 seccomp 規則要求的 `i64`。此版上游只提供 x86-64 與 AArch64 的網路沙箱實作，ARMv6 用途限於此顯示器使用的帳號 RPC。
- `pagable-0.4.1-arm-linux.patch` 保留編譯期大小檢查，將 Linux 32 位元 ARM 的 `PagableArcInner<[usize; 4]>` 設為實測的 40 bytes。其他 32 位元平台沿用原先的 48 bytes。[上游 pagable 0.4.1](https://crates.io/crates/pagable/0.4.1)
- 發行版的 workspace manifest 已標為 `0.160.0`，原始 `Cargo.lock` 中的 159 個內部套件仍標為 `0.0.0`。腳本只更新這 159 個內部版本，並為已核對原始 crate 雜湊的 `pagable` 使用已套修正的本機路徑。原始 crate 的 SHA-256 為 `3658968938a4d1eaa1987e69dcd84b01fb067c5b3416dccc8d71373b6ded6821`。該筆改為 path dependency 後由 Cargo 省略 registry 來源及 checksum，其餘第三方版本與雜湊由 `cargo build --locked` 驗證。

Codex 與 pagable 的授權均為 Apache-2.0。重新散布 Codex 時請隨附上游的 LICENSE、NOTICE，以及適用的第三方授權聲明。[Codex 授權](https://github.com/openai/codex/blob/rust-v0.160.0/LICENSE) · [Codex NOTICE](https://github.com/openai/codex/blob/rust-v0.160.0/NOTICE) · [pagable 授權資訊](https://crates.io/crates/pagable/0.4.1)

## 安裝到 Pi

將執行檔傳到 Pi 的暫存目錄後，在 Pi 以 `sha256sum` 對照建置端剛印出的雜湊。再從執行檔所在目錄安裝。

```sh
sudo install -m 755 -o root -g root ./codex-app-server /usr/local/lib/quota-desk-native/codex-app-server
```

實機為 Raspberry Pi Zero 的 ARMv6、32 位元 Raspberry Pi OS Trixie，載入器為 `/lib/ld-linux-armhf.so.3`，已驗證 glibc 2.41 與 OpenSSL 3。首次驗收使用空白設定，從啟動到 `initialize` 回應耗時約 34 秒，再呼叫 `account/rateLimits/read` 約 0.7 秒收到預期的未登入錯誤。該次實機驗收檔案的 SHA-256 為 `530e2f94e591d5c71a1c4152061a410f1d566e64a34b055a5894b1e1810825c6`。Rust 編譯路徑等建置細節會影響二進位雜湊，每次傳檔以該次產物的雜湊為準。
