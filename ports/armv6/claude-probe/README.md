# 在自己的 Pi 單次查詢 Claude 訂閱用量

機主可透過官方 Claude Code 查詢同一個 Claude Pro／Max 帳號的 5 小時及全模型每週剩餘百分比，平常可以繼續在手機、瀏覽器或桌面版使用 Claude。下列兩種實驗各自輸出 JSON。[Claude 訂閱用量](https://support.claude.com/en/articles/11145838-use-claude-code-with-your-pro-max-or-ultra-plan)

## 在原版 Zero W 執行官方 `/usage`

這台 Pi 可用 Raspbian 的 Node.js 20.19.2 執行官方 JavaScript 版 Claude Code 2.1.112。`pty_usage.py` 在虛擬終端開啟官方 CLI，確認畫面中的指令是 `/usage` 才按 Enter。它用 `python3-pyte` 解讀終端重繪，讀取「Current session」和「Current week (all models)」。

先用官方 CLI 的專用目錄登入。若首次啟動要求選擇主題或信任工作目錄，在該專用目錄的 `work/` 完成一次設定。登入工作階段到期時需要再授權。下列路徑對應這台 Pi 的實驗安裝。

2.1.112 的機主登入實驗已在這台 Pi 產生官方自動回呼網址，並驗證 Mac 本機的暫時 SSH 轉送能將瀏覽器導向原廠。這條轉送只供授權回呼，查詢額度時不需要 Mac。此次登入視窗逾時，真人帳號的額度與續期仍待驗證。

```sh
lab="$HOME/.local/share/quota-claude-probe"
QUOTA_CLAUDE_PREFER_IPV4=1 python3 -B "$lab/pty_usage.py" "$lab/2.1.112/package/cli.js" "$lab/profile"
```

成功時有 `five_hour` 和 `seven_day` 兩項剩餘百分比。需要互動、顯示快取或額度視窗不完整時，程式會傳回狀態，不會自行填入百分比。兩筆上游公開終端錄影已在這台 ARMv6 Pi 的 pyte 0.8.0 通過回播驗證。[CodexBar 的原版探測器](https://github.com/steipete/CodexBar/blob/v0.84.0/Sources/CodexBarCore/Providers/Claude/ClaudeStatusProbe.swift#L149-L184) · [官方遠端登入說明](https://code.claude.com/docs/en/troubleshoot-install#oauth-login-fails-in-wsl2-ssh-or-containers)

此機的 IPv6 路由回報 `ENETUNREACH`。以 Node 的 IPv4 優先設定測試，兩個官方連線預檢皆取得 HTTP 200，空帳號也進入首次設定。其他網路可省略 `QUOTA_CLAUDE_PREFER_IPV4`，沿用 Node 的雙協定選擇。

### 將自己的查詢結果顯示在電子紙

在自己的 Pi 執行主安裝程式後，`quota-desk-claude.service` 預設停用。先執行上方單次查詢，與 Claude 官網核對兩個視窗。確認後可在 Pi 啟用排程。

```sh
sudo systemctl enable --now quota-desk-claude.service
```

既有收集排程會依管理頁的更新頻率，在 Pi 上執行獨立查詢。首次成功後，管理頁與電子紙標示自動來源。之後查詢失敗會保留上次成功的時間與數字，並標示過期。要停止可執行 `sudo systemctl disable --now quota-desk-claude.service`。若切換 Claude 帳號，請先停用，再完成官方登入及單次核對後重新啟用。

## 透過新版 Claude Agent SDK 查詢

準備 Node.js 18.14 以上、可在這台 Pi 啟動的官方 Claude Code 2.1.332，以及僅自己可讀寫的專用登入目錄。原版 Pi Zero W 是 32 位元 ARMv6，Anthropic 提供的 Linux 執行檔是 x64 和 arm64；若使用模擬器，請讓啟動腳本以絕對路徑執行原版 CLI，完整轉交參數及標準輸入輸出。實驗尚未在已登入的實體 Pi 驗證。[SDK 安裝說明](https://code.claude.com/docs/en/agent-sdk/typescript#installation) · [0.3.332 發行檔](https://registry.npmjs.org/@anthropic-ai/claude-agent-sdk/0.3.332)

將本目錄放到 Pi，在該目錄執行。請將 `cli` 換成自己的絕對路徑。準備登入資料時，請直接使用官方 CLI 的登入畫面。

```sh
npm install --omit=optional --legacy-peer-deps --ignore-scripts --no-audit --no-fund --package-lock=false
cli=/absolute/path/to/claude
profile="$HOME/.local/share/claude-probe-personal"
install -d -m 700 "$profile"
env -i HOME="$profile" CLAUDE_CONFIG_DIR="$profile" PATH=/usr/local/bin:/usr/bin:/bin "$cli" auth login
node probe.mjs "$cli" "$profile"
```

每次查詢只送一次 SDK 的 `usage_EXPERIMENTAL_MAY_CHANGE_DO_NOT_RELY_ON_THIS_API_YET({skipBehaviors: true})`。它開啟空的訊息串流，跳過本機對話行為掃描，只讀取 `rate_limits.five_hour` 與 `seven_day`。預設限時 240 秒，可在最後加上 1 到 900 的秒數。輸出範例如下。

```json
{"five_hour":{"status":"ok","remaining_pct":100},"seven_day":{"status":"ok","remaining_pct":0}}
```

`remaining_pct` 為剩餘百分比，`0` 表示已用完。`unavailable` 表示官方回應未提供該項數字，`stale` 表示 Pi 目前時間已超過該視窗的重設時刻，`invalid` 表示資料格式錯誤。`unknown_reset` 會保留百分比，表示官方未給重設時間。SDK 可能回傳快取，回應沒有統一的資料擷取時間；請先確認 Pi 的時鐘已校準。`setup_error` 可檢查路徑、檔案權限與參數，`query_error` 表示 SDK 或 CLI 查詢失敗，`timeout` 表示逾時，`interrupted` 表示收到終止訊號。至少一個視窗有百分比時結束碼為 0。

## 驗證

在已取得 SDK 的這個目錄執行 `node --test probe.test.mjs`。測試使用合成資料與假 CLI，會檢查 SDK 僅送出 `initialize`、`get_usage`，並驗證逾時會終止假 CLI。這個實驗固定使用 SDK 0.3.332；Anthropic 將這個用量方法列為可隨時變動的實驗介面。

Anthropic 說明，第三方若要在產品提供 Claude.ai 登入或訂閱額度，需要事先取得核准。此處僅供本人手動使用自己的官方 CLI。[Agent SDK 使用說明](https://code.claude.com/docs/en/agent-sdk/overview)
