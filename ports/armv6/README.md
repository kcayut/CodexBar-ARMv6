# Quota Desk · Raspberry Pi Zero W

在區域網路用瀏覽器連到 Pi，管理 AI 憑證及查看額度。Pi 預設每五分鐘自行查詢，Waveshare 2.13 吋黑白電子紙每頁顯示一至三個服務商，預設為 Codex、Gemini / Antigravity 與 DeepSeek。Mac 或手機在設定完可以關機。

本目錄是 CodexBar v0.84.0 的 ARMv6 移植分支。用 Raspberry Pi OS Lite 32 位元內建的 Python、SQLite、OpenSSL 和 systemd 執行服務。電子紙另用 Pillow 及 Waveshare SPI 驅動。上游的授權見 [MIT License](../../LICENSE)。

## 首次登入

1. 將 Pi 接到可信任的區域網路。瀏覽器開啟 `https://<Pi 主機名>.local:8443/`，或使用 Pi 的區網 IP。電子紙的首次設定畫面會顯示網址。
2. Pi 會產生自己的 HTTPS 憑證。第一次連線，先在瀏覽器的憑證詳細資料比對 SHA-256 開頭 32 個十六進位字元，與電子紙相符再繼續。可另用已配對的金鑰 SSH 核對完整指紋。
3. 輸入電子紙上的八位數配對碼，設定至少 12 個字元的管理密碼。配對碼十分鐘有效，過期可重開設定頁，待電子紙完成刷新。平日只需管理密碼。單一管理者登入新瀏覽器後，原瀏覽器需要重新登入。
4. 在「訂閱管理」的同一份列表選擇服務。在詳情頁可查看最近一次查詢是否成功、登入或設定權杖，也可按「撤銷此 Pi 的存取權」。撤銷會中止這台 Pi 的查詢並清除該憑證。要讓其他裝置上的同一把金鑰也失效，請到服務商帳號撤銷。

管理密碼使用 Argon2id。升級既有 Pi 後，第一次成功登入會用原有密碼完成一次轉換，後續登入使用新格式。安裝器會在 Pi 安裝所需的系統套件 `python3-argon2`。

登入後開啟「本機設定」，可選擇管理頁和電子紙使用的時區、繁體中文或英文，以及每 1、3、5、10、15、30 或 60 分鐘查詢一次用量。預設為台北時區、繁體中文、每 5 分鐘。儲存後無需重開機，電子紙在下次刷新時套用設定。這些設定只作用於 Quota Desk。

開啟「本機設定 → 電子紙顯示」，加入要顯示的服務商並調整順序。超過三家會按順序平均分頁，例如四家分成兩頁，每頁兩家；七家分成三頁，依序顯示三、二、二家。可先逐頁預覽 250 × 122 的實際排版，再按「儲存至電子紙」套用。選單提供已連結且啟用的帳號，也會保留先前已選的項目。

電子紙每隔一個設定的更新週期翻一頁，最後一頁結束後回到第一頁。翻頁讀取 Pi 已收集的摘要；瀏覽器預覽哪一頁不會影響實體面板。

電子紙頂端的「現在」顯示 Pi 在所選時區的時間，依設定的更新頻率前進。即使所有服務都暫時無法取得用量，時鐘仍會走。每一列右側的「最後更新」顯示 Pi 最近一次取得該服務用量的時間。

黑白 V4 開機時先全刷，之後只局部刷新有變動的數字、時間或狀態。連續局部刷新五次後，下一次內容變動時會全刷清除殘影。即使畫面持續相同，每 24 小時也會全刷一次。黑白 V1、V2、V3 維持原有的全刷模式。[Waveshare V4 面板規格，第 9 頁](https://files.waveshare.com/upload/4/4e/2.13inch_e-Paper_V4_Specification.pdf#page=9)

| 服務 | 額度來源與限制 |
|---|---|
| Codex | Pi 上有相容的 Codex App Server 時，在管理頁選「使用 ChatGPT 連結 Codex」，在官方頁面輸入裝置碼。Pi 自行查詢 5 小時與每週剩餘額度，並由 Codex 管理續期。也可沿用單一存取權杖，到期時須手動更換。缺少的時窗顯示 `--`。|
| Claude Pro／Max | 管理頁提供官方入口。使用 Claude 帳號登入官網即可查看 5 小時與每週用量，這些數字只在官網顯示。舊版在 Pi 儲存的百分比保留原始記錄時間，管理頁會標示為「歷史手動記錄（剩餘額度）」。[Claude 官方用量頁](https://claude.ai/settings/usage) |
| Gemini / Antigravity | 在 Pi 管理頁開始 Google 登入，由 Pi 上的官方 Antigravity CLI 保存授權、查詢 Gemini 的剩餘百分比。已有手動存取權杖的帳號可繼續使用，直到新登入成功讀到配額。 |
| DeepSeek | 使用 DeepSeek Platform 官方 API 金鑰，顯示 API 帳戶各幣別的總餘額。|
| OpenRouter | 在 Pi 的設定頁開始登入，到 OpenRouter 核對新金鑰的預算與到期日，再將 10 分鐘內有效的一次性授權碼填回 Pi。要追蹤既有金鑰，可展開備用欄位。管理頁顯示所選金鑰的美元預算或未設上限。[官方授權說明](https://openrouter.ai/docs/guides/overview/auth/oauth#headless-apps-ssh-servers-containers) |

「訂閱管理」列出上游 v0.84.0 的 113 個服務項目，可依名稱或別名搜尋。已連結帳號排最前，其餘優先顯示常用服務。每頁列出帳號種類、設定步驟和官方連結。Pi 能取值的服務會提供對應憑證欄位或裝置登入；限官方後台查看的服務會說明原因。各服務可讀到的數字不同，可能是訂閱剩餘百分比、預付餘額、已用點數或指定期間的費用。[原版服務 ID](https://github.com/steipete/CodexBar/blob/v0.84.0/docs/provider-ids.md)

Codex 裝置登入會在 Pi 建立專用的私人目錄，由官方程式保存及更新授權。Pi 查到新帳號的額度後才會啟用它。手動提供的金鑰存於 Pi 的 SQLite 檔案。資料目錄權限為 0700，憑證檔權限為 0600。持有 SD 卡或 Pi 管理權限的人仍可讀取。[Codex 裝置登入](https://learn.chatgpt.com/docs/auth) · [Claude 個人帳號授權說明](https://code.claude.com/docs/en/legal-and-compliance#authentication-and-credential-use)

## 安裝到 Pi

前提為已設定 SSH 金鑰、連網並校時的 Raspberry Pi OS Lite 32 位元。以下在 Pi 上、以具有 sudo 權限的一般使用者執行。已經有 Quota Desk 電子紙服務可跳過第一行。請先核對黑白面板版本，此實作的實機驗證型號是 **Waveshare 2.13inch e-Paper HAT 黑白 V4**。

```sh
sh install.sh bw-v4
sh install_native.sh
```

已安裝管理頁與電子紙的 Pi，可由原登入帳號在新版目錄執行 `sh install_native.sh` 升級。安裝器會把既有摘要、收件時間與顯示偏好帶進專用讀取目錄，並將電子紙服務切換到無法登入的 `quota-desk-panel` 帳號。可用 `systemctl show quota-desk-display -p User -p MainPID` 核對。電子紙在自己的服務環境中，只讀掛載 `/run/quota-desk-display/feed`。首次配對期間會額外取得短效配對碼、到期時間與公開憑證指紋，完成後就撤除。

首次啟用 SPI 後按安裝訊息重新開機。這台 Pi 如已設定 SSH 別名 `quota-pi`，在 Mac 可用內建的 SSH 查完整憑證指紋。

```sh
ssh quota-pi 'python3 /usr/local/lib/quota-desk-native/web.py fingerprint'
```

無法看面板時，可用同一指令將 `fingerprint` 改為 `setup-code`，取得十分鐘有效的一次性碼。已有管理密碼後，設定碼不能用來重設密碼。自簽憑證預設一年，重新執行安裝器可在即將到期時續發；憑證更換後再次核對指紋。服務用於區域網路，遠端跨網可經自己的 VPN。

## 服務與驗證

在原版 Pi Zero W 啟用 Google 瀏覽器登入時，在 Pi 專案目錄依序執行以下兩行。第一行安裝固定版本的官方 Antigravity CLI 與 QEMU，並核對下載檔及執行檔的 SHA-256。第二行啟用 Pi 的私人登入服務。

```sh
sudo sh install_agy_runtime.sh
sh install_native.sh
```

首次在原版 Pi Zero W 安裝 Codex 瀏覽器登入時，請先建置並安裝 ARMv6 版官方元件。平常使用管理頁時，只有 Pi 需要這個程式。[Codex ARMv6 建置與安裝](codex-build/README.md)

Claude Code 的官方安裝程式在這台 Pi 回報 `Unsupported architecture: armv6l`。在暫存環境使用 Raspbian Node.js 20.19.2 執行未修改的 Claude Code 2.1.112，`claude auth login` 約 72 秒後顯示指向 `claude.com` 的登入連結。另以 QEMU 測試官方 ARM64 版 2.1.332，`--version` 成功，`auth login` 在 160 秒內未顯示可確認的授權連結。兩次測試皆未登入帳號。[Claude Code 系統需求](https://code.claude.com/docs/en/setup#system-requirements)

CodexBar v0.84.0 的 Claude 探測器可在虛擬終端主動執行官方 Claude Code 的 `/usage`，重播終端畫面並讀取五小時與每週用量。這是帳號共用的額度，使用者平常可在其他裝置使用 Claude。上游另有 OAuth 及網頁工作階段兩種資料來源。Pi 曾成功執行的 2.1.112 早於 2.1.121 對 `/usage` 在授權過期時續期失敗的修正。[CodexBar 原始碼](https://github.com/steipete/CodexBar/blob/v0.84.0/Sources/CodexBarCore/Providers/Claude/ClaudeStatusProbe.swift#L149-L184) · [Claude 訂閱共用額度](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan) · [Claude Code 2.1.121](https://github.com/anthropics/claude-code/releases/tag/v2.1.121)

新版 Claude Agent SDK 提供實驗性的結構化用量查詢。2.1.332 在空帳號測試回報兩個視窗皆無資料，2.1.112 的控制介面則明確回報不支援 `get_usage`。Pi 管理頁目前提供 Claude 官網入口。Anthropic 要求第三方產品在提供 claude.ai 登入或訂閱額度前取得核准。[單次查詢實驗](claude-probe/README.md) · [SDK 發行紀錄](https://github.com/anthropics/claude-agent-sdk-typescript/releases/tag/v0.3.169) · [Agent SDK 授權說明](https://code.claude.com/docs/en/agent-sdk/overview#get-started)

原版 Claude Code 支援在另一台裝置的瀏覽器登入。遠端登入頁可能顯示一次性授權碼，由使用者交回發起登入的 CLI。短期授權由 CLI 管理，整個登入工作階段到期時仍需回到瀏覽器重新登入。[遠端登入步驟](https://code.claude.com/docs/en/troubleshoot-install#oauth-login-fails-in-wsl2-ssh-or-containers) · [登入效期](https://code.claude.com/docs/en/authentication#check-when-a-stored-login-ends)

在「訂閱管理 → Antigravity」選擇 Google 登入。原版 Zero W 以 QEMU 執行官方 ARM64 CLI 1.5.18，產生連結需數分鐘。連結出現後，Pi 會等候輸入 10 分鐘。在 Google 完成頁按「Copy」，回到原來的 Pi 管理頁貼上一次性授權碼。也可貼上仍含 `code` 的 Google 完成頁網址。格式有誤時可在輸入框直接改貼。若官方程式回報授權碼交換失敗，請保留原分頁，等它補發連結後再取得新碼。每輪最多自動補發兩次。

若畫面顯示「TLS 安全連線逾時」，Pi 尚未收到 Google 對授權碼的判定。這台 Zero W 曾在載入系統預設信任庫時重現此問題。Antigravity 會從 Debian 目前信任的憑證中選取可用的 Google Trust Services 根憑證，供官方 CLI 登入及查詢時使用。系統信任庫與其他服務維持原設定。

若已進到「第二步 · Gemini 配額查詢」，代表官方 CLI 已完成 Google 登入。首次查詢失敗時，可在登入完成後 30 分鐘內按「重新查詢配額」。登出、取消、重啟登入服務或逾時，都會清除尚未連結的候選帳戶。登入與後續的 `/usage` 指令均由 Pi 的專用系統帳號執行。Pi 取得有效配額後才會切換帳號。管理頁的撤銷按鈕可移除 Pi 上的登入資料。若也要撤回 Google 帳戶的授權，可在 Google 的「第三方連結」管理。[Google 遠端登入說明](https://antigravity.google/docs/install/#remote-ssh-oauth-flow) · [Antigravity 用量說明](https://antigravity.google/docs/cli/commands/usage/) · [Google 第三方連結](https://myaccount.google.com/connections)

| Pi 的 systemd 單元 | 作用 |
|---|---|
| `quota-desk-web.service` | 開機提供 HTTPS 管理頁，監聽 TCP 8443。|
| `quota-desk-collect.timer` | 開機後每分鐘檢查設定的查詢間隔，到期才向 AI 服務讀取用量。|
| `quota-desk-claude-revoke.path` | 監看本機撤銷請求，喚起隔離的 Claude 服務清除專用憑證檔。 |
| `quota-desk-agy.socket`、`quota-desk-agy.service` | 安裝官方 CLI 與模擬器後，由管理頁或定時收集器透過 Pi 本機的 Unix socket 喚起。專用服務負責 Google 授權、憑證續期與配額查詢。 |
| `quota-desk-display.service` | 開機驅動電子紙，依面板版本更新畫面。 |

```sh
systemctl is-active quota-desk-web quota-desk-collect.timer quota-desk-display
systemctl list-timers quota-desk-collect
sudo systemctl start quota-desk-collect
systemctl show quota-desk-collect -p Result
python3 -B -m unittest discover -s .
```

收集與管理頁位於 `/usr/local/lib/quota-desk-native`。用量、設定、TLS 金鑰位於登入帳號的 `~/.local/share/quota-desk/`。畫面沿用最後一次成功讀值，查詢失敗或中斷會顯示過期。更換帳號時會清除前一帳號的數字。初次從舊版升級時，會保留 SD 卡上的舊摘要並標記過期，直到 Pi 用你新設定的憑證查到新值。

實際驗收可先從瀏覽器登入、加入 DeepSeek、比對管理頁及電子紙的幣別／餘額／時間，然後關閉管理頁並重啟 Pi。確認計時器已啟動，且電子紙上 DeepSeek 的「最後更新」時間前進，代表 Pi 能獨立更新。
