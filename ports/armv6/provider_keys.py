"""Read-only account APIs ported from the CodexBar v0.84.0 provider descriptors."""

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from decimal import Decimal, ROUND_HALF_UP
from urllib.request import Request


# Credentials go only to these built-in destinations. A scope is an ID or a regional
# choice, never a host. The web layer saves the key and scope together.
SETUP_GUIDES = {}
PROVIDERS = {}
_ENDPOINTS = {}


def register(
    provider,
    name,
    endpoint,
    portal,
    hint,
    *,
    key="API 金鑰",
    doc=None,
    scope=None,
    header="Authorization",
    prefix="Bearer ",
):
    info = {"name": name, "credential": key, "hint": hint}
    if scope:
        info.update(scope_label=scope[0], scope_hint=scope[1])
    PROVIDERS[provider] = info
    instruction = f"在官方帳號後台建立或選擇「{key}」。"
    steps = [f"開啟 {name} 官方入口並登入要查詢的帳號。", instruction]
    if scope:
        steps.append(scope[1])
    steps.append("把金鑰填入這台 Pi 的憑證欄並儲存。")
    guide_id = {"commandcode": "command-code", "ibmbob": "ibm-bob", "alibaba": "alibaba-coding-plan"}.get(
        provider, provider
    )
    docs = [
        ("CodexBar 連結與額度來源", "https://github.com/steipete/CodexBar/blob/v0.84.0/docs/" + guide_id + ".md")
    ]
    if doc:
        docs.insert(0, ("官方文件", doc))
    SETUP_GUIDES[provider] = {
        "entry": (f"開啟 {name} 官方入口", portal),
        "steps": tuple(steps),
        "docs": tuple(docs),
    }
    _ENDPOINTS[provider] = (endpoint, header, prefix)


_REGION = ("金鑰區域", "填入發行這把金鑰的區域 intl（國際）或 cn（中國大陸）。")
register(
    "moonshot",
    "Moonshot",
    "https://api.moonshot.ai/v1/users/me/balance",
    "https://platform.moonshot.ai/",
    "國際平台顯示 USD，中國大陸平台顯示 CNY 可用餘額。",
    scope=_REGION,
)
register(
    "siliconflow",
    "SiliconFlow",
    "https://api.siliconflow.com/v1/user/info",
    "https://cloud.siliconflow.com/",
    "顯示帳號可用總餘額（國際 USD，中國大陸 CNY）。",
    scope=_REGION,
    doc="https://docs.siliconflow.com/en/api-reference/userinfo/get-user-info",
)
register(
    "xai",
    "xAI",
    "https://management-api.x.ai/v1/billing/teams/{scope}/prepaid/balance",
    "https://console.x.ai/",
    "顯示團隊已入帳的預付 USD 餘額。",
    key="可讀取帳單的 Management API Key",
    scope=("Team ID", "從 xAI Console 複製同一團隊的 Team ID。"),
    doc="https://docs.x.ai/developers/rest-api-reference/management/billing",
)
register(
    "elevenlabs",
    "ElevenLabs",
    "https://api.elevenlabs.io/v1/user/subscription",
    "https://elevenlabs.io/app/settings/api-keys",
    "顯示目前訂閱週期的剩餘字元額度。",
    key="具 user_read 權限的 API 金鑰",
    header="xi-api-key",
    prefix="",
)
register(
    "poe",
    "Poe",
    "https://api.poe.com/usage/current_balance",
    "https://poe.com/api/keys",
    "顯示目前剩餘 Poe points。",
)
register(
    "ollama",
    "Ollama",
    "https://ollama.com/api/balance",
    "https://ollama.com/settings/keys",
    "分開顯示 Ollama Cloud 月訂閱包含的美元額度及另購餘額。",
)
register(
    "vercel",
    "Vercel AI Gateway",
    "https://ai-gateway.vercel.sh/v1/credits",
    "https://vercel.com/dashboard",
    "顯示 AI Gateway 團隊的 USD 餘額。",
    key="AI Gateway API 金鑰",
    doc="https://vercel.com/docs/ai-gateway/sdks-and-apis/rest-api#check-credit-balance",
)
register(
    "fal",
    "fal",
    "https://api.fal.ai/v1/account/billing?expand=credits",
    "https://fal.ai/dashboard/keys",
    "顯示帳戶目前餘額及幣別。",
    key="具 billing:usage:read 權限的金鑰",
    prefix="Key ",
    doc="https://fal.ai/docs/platform-apis/v1/account/billing",
)
register(
    "tripo",
    "Tripo",
    "https://openapi.tripo3d.ai/v3/account/balance",
    "https://developers.tripo3d.ai/en/keys",
    "分別顯示可用及已保留點數。",
    doc="https://developers.tripo3d.ai/en/docs/account",
)
register(
    "linkup",
    "Linkup",
    "https://api.linkup.so/v1/credits/balance",
    "https://app.linkup.so/",
    "顯示即時預付餘額（USD）。",
    doc="https://docs.linkup.so/pages/documentation/endpoints/account/balance",
)
register(
    "atlascloud",
    "Atlas Cloud",
    "https://api.atlascloud.ai/public/v1/balance",
    "https://www.atlascloud.ai/",
    "顯示帳戶可用餘額（USD）。",
    doc="https://www.atlascloud.ai/docs/public-api/balance",
)
register(
    "tavily",
    "Tavily",
    "https://api.tavily.com/usage",
    "https://app.tavily.com/",
    "顯示本週期方案剩餘點數，以及這把金鑰有設定上限時的剩餘點數。",
    doc="https://docs.tavily.com/documentation/api-reference/endpoint/usage",
)
register(
    "soniox",
    "Soniox",
    "https://api.soniox.com/v1/organization/balance",
    "https://console.soniox.com/",
    "預付組織顯示帳戶 USD 餘額，後付費組織顯示當月支出。",
    key="組織 API 金鑰",
    doc="https://soniox.com/docs/api-reference/organization/get_organization_balance",
)
register(
    "deepinfra",
    "DeepInfra",
    "https://api.deepinfra.com/payment/checklist?compute_owed=true",
    "https://deepinfra.com/dash",
    "顯示扣除近期用量後的 USD 餘額；負值表示欠款。",
)
register(
    "sailresearch",
    "Sail Research",
    "https://api.sailresearch.com/v2/usage/summary?range=30d",
    "https://www.sailresearch.com/",
    "顯示組織可用的 USD 餘額。",
    doc="https://docs.sailresearch.com/usage-endpoints",
)
register(
    "sofya",
    "Sofya",
    "https://sofya.co/v1/auth/me",
    "https://sofya.co/",
    "顯示目前可用點數；若僅回報方案／另購點數，則分開顯示。",
    doc="https://sofya.co/docs",
)
register(
    "abliteration",
    "abliteration.ai",
    "https://api.abliteration.ai/v1/credits",
    "https://abliteration.ai/",
    "顯示扣除累計用量後的預付 USD 餘額。",
)
register(
    "hyper",
    "Charm Hyper",
    "https://hyper.charm.land/v1/credits",
    "https://hyper.charm.land/",
    "顯示可用 Hypercredits。",
    doc="https://hyper.charm.land/docs/api/credits.html",
)
register(
    "neuralwatt",
    "Neuralwatt",
    "https://api.neuralwatt.com/v1/quota",
    "https://portal.neuralwatt.com/dashboard",
    "顯示平台回報的剩餘 USD 點數。",
)
register(
    "venice",
    "Venice",
    "https://api.venice.ai/api/v1/billing/balance",
    "https://venice.ai/settings/api",
    "分別顯示 API 帳戶回報的 USD／DIEM 餘額。",
)
register(
    "xkiro",
    "xKiro",
    "https://api.xkiro.com/v1/usage",
    "https://xkiro.com/",
    "顯示今天剩餘的免費 token，UTC 午夜重設。",
    doc="https://docs.xkiro.com/api/usage/",
)
register(
    "clinepass",
    "ClinePass",
    "https://api.cline.bot/api/v1/users/me/plan/usage-limits",
    "https://app.cline.bot/",
    "顯示 ClinePass 已回報的五小時、每週或每月剩餘百分比。",
    key="Cline API 金鑰",
)
register(
    "zenmux",
    "ZenMux",
    "https://zenmux.ai/api/v1/management/subscription/detail",
    "https://zenmux.ai/platform/management",
    "顯示訂閱五小時及七天的剩餘百分比。",
    key="Management API 金鑰",
)
register(
    "gitkraken",
    "GitKraken AI",
    "https://api.gitkraken.dev/v1/ai-tasks/usage",
    "https://gitkraken.dev/account#ai-usage",
    "個人本週 AI 任務點數與回報的組織共用池。原版使用帳號的短效工作階段權杖，須自行更新。官方公開組織金鑰的權限清單未列此端點。",
    key="已授權的 GitKraken 帳號存取權杖",
    doc="https://help.gitkraken.com/gk-dev/gk-dev-account/",
)
register(
    "huggingface",
    "Hugging Face",
    "https://huggingface.co/api/settings/billing/usage-v2",
    "https://huggingface.co/settings/tokens",
    "顯示 UTC 本月 Inference Providers 應付金額及有設定時的預算餘額。",
    key="具 Billing read 權限的使用者權杖",
)
register(
    "cosmic",
    "Cosmic AI",
    "https://dapi.cosmicjs.com/v3/projects/usage?project_id={scope}",
    "https://app.cosmicjs.com/account/api-tokens",
    "分開顯示專案本期剩餘輸入與輸出 token。",
    key="Personal Access Token",
    scope=("Project ID", "填入可讀取帳單的 Cosmic 專案 ID。"),
    doc="https://www.cosmicjs.com/docs/cli",
)
register(
    "flora",
    "FLORA",
    "https://app.flora.ai/api/v1/workspaces/{scope}/usage",
    "https://app.flora.ai/",
    "顯示這把金鑰可用的工作區餘額或個人分配額度。",
    key="具 billing 權限的 API 金鑰",
    scope=("Workspace ID", "填入同一個工作區以 ws_ 開頭的 ID。"),
    doc="https://developer.flora.ai/reference/operations/getworkspaceusage/",
)
register(
    "devpass",
    "DevPass",
    "https://api.llmgateway.io/v1/key",
    "https://llmgateway.io/",
    "顯示 DevPass 週期剩餘美元額度；一般金鑰顯示設定的預算餘額或累計支出。",
    doc="https://docs.llmgateway.io/developers/devpass-usage",
)


register(
    "kimi",
    "Kimi Code",
    "https://api.kimi.ai/coding/v1/usages",
    "https://www.kimi.ai/code/console",
    "顯示 Kimi Code 訂閱提供的時段、每週及每月額度。",
    key="Kimi Code API 金鑰",
    scope=_REGION,
)
register(
    "zai",
    "z.ai / GLM",
    "https://api.z.ai/api/monitor/usage/quota/limit",
    "https://z.ai/manage-apikey/coding-plan/personal/my-plan",
    "顯示個人 GLM Coding Plan token 視窗剩餘額度。",
    key="個人 Coding Plan API 金鑰",
    scope=_REGION,
)
register(
    "minimax",
    "MiniMax",
    "https://api.minimax.io/v1/token_plan/remains",
    "https://platform.minimax.io/",
    "顯示方案回報的主要模型五小時及每週剩餘用量比例。",
    key="Token Plan / Coding Plan API 金鑰",
    scope=_REGION,
)
register(
    "synthetic",
    "Synthetic",
    "https://api.synthetic.new/v2/quotas",
    "https://synthetic.new/rate-limits",
    "顯示目前方案的每週額度及可用的五小時或搜尋視窗。",
    doc="https://dev.synthetic.new/docs/synthetic/quotas",
)
register(
    "chutes",
    "Chutes",
    "https://api.chutes.ai/users/me/subscription_usage",
    "https://chutes.ai/",
    "顯示訂閱的每月及滾動視窗剩餘比例。",
    doc="https://chutes.ai/docs/getting-started/authentication",
)
register(
    "kilo",
    "Kilo",
    "https://app.kilo.ai/api/trpc/user.getCreditBlocks?batch=1&input=%7B%220%22%3A%7B%22json%22%3Anull%7D%7D",
    "https://app.kilo.ai/",
    "顯示個人可用的 USD 點數餘額。",
    key="Kilo API token",
)
register(
    "codebuff",
    "Codebuff",
    "https://www.codebuff.com/api/v1/usage",
    "https://www.codebuff.com/",
    "顯示帳號的可用 Codebuff 點數。",
    key="Codebuff API token",
)
register(
    "factory",
    "Droid / Factory",
    "https://api.factory.ai/api/billing/limits",
    "https://app.factory.ai/",
    "顯示使用新版費率方案帳號的五小時、每週及每月 Standard token 剩餘百分比。",
    key="Factory API 金鑰",
)
register(
    "fireworks",
    "Fireworks",
    "https://api.fireworks.ai/v1/accounts/{scope}/billing/summary",
    "https://app.fireworks.ai/",
    "顯示最近 30 天實際計價支出。",
    scope=("Account slug", "從 Fireworks 帳號選擇器填入要查詢的 account slug。"),
)
register(
    "chatbox",
    "Chatbox AI",
    "https://api.chatboxai.app/api/license/detail/realtime",
    "https://chatboxai.app/",
    "顯示授權帳號回報的剩餘 token 與圖片額度。",
    key="Chatbox License Key",
    prefix="",
)
register(
    "munito",
    "Munito",
    "https://api.munito.ai/admin/v1/limits",
    "https://console.munito.ai/keys",
    "顯示當日及當月帳單期間的預算餘額，未設定上限時顯示實際支出。",
    key="具 Read account data 權限的 Admin API 金鑰",
)
register(
    "v0",
    "v0",
    "https://api.v0.dev/v1/user/billing",
    "https://v0.app/settings/keys",
    "顯示個人平台方案本期額度的剩餘百分比。",
    key="v0 Platform API 金鑰",
    doc="https://v0.app/docs/api/v1/reference/user/get-billing",
)

register(
    "deepgram",
    "Deepgram",
    "https://api.deepgram.com/v1/projects/{scope}/balances",
    "https://console.deepgram.com/",
    "顯示專案各幣別的預付餘額，同幣別的餘額會加總。",
    key="可讀取專案帳單的 API 金鑰",
    prefix="Token ",
    scope=("Project ID", "從 Deepgram Console 複製相同專案的 Project ID。"),
    doc="https://developers.deepgram.com/reference/manage/billing/list",
)
register(
    "commandcode",
    "Command Code",
    "https://api.commandcode.ai/alpha/billing/credits",
    "https://commandcode.ai/",
    "分別顯示本期剩餘的 USD 訂閱額度與另購點數。",
    key="以 user_ 開頭的 Command Code API 金鑰",
)
register(
    "aerostack",
    "Aerostack",
    "https://api.aerostack.dev/api/billing/usage",
    "https://app.aerostack.dev/settings/billing",
    "顯示帳號本月剩餘的 AI token。帳號權杖到期後需更換。",
    key="帳號 JWT",
    doc="https://docs.aerostack.dev/billing/",
)
register(
    "clawrouter",
    "ClawRouter",
    "https://clawrouter.openclaw.ai/v1/usage",
    "https://clawrouter.openclaw.ai/dashboard/access",
    "顯示託管版策略的每月預算餘額或本月支出。",
)
register(
    "exa",
    "Exa",
    "https://admin-api.exa.ai/team-management/credits",
    "https://dashboard.exa.ai/api-keys",
    "顯示團隊的預付 USD 餘額。請先向 Exa 開通 Team Management，然後從 Service keys 建立金鑰。",
    key="Team Management service key",
    header="x-api-key",
    prefix="",
    doc="https://exa.ai/docs/reference/team-management/get-team-credits",
)
register(
    "aixy",
    "Aixy",
    "https://api.aixy-gateway.com/v1/usage",
    "https://aixy-gateway.com/",
    "顯示此金鑰過去七天的請求數與 token 數。若所有強制預算都有可用餘額，也顯示其中最低的 USD 餘額。",
    key="Aixy 託管版專案金鑰",
    doc="https://docs.aixy-gateway.com/observe/usage",
)
register(
    "ibmbob",
    "IBM Bob",
    "https://api.us-east.bob.ibm.com/admin/v1/profile",
    "https://bob.ibm.com/",
    "顯示各團隊本月已用 Bobcoin 總數。所有團隊均設有上限時，同時顯示總預算的剩餘百分比。",
    key="IBM Bob API 金鑰",
    prefix="Apikey ",
)
register(
    "futureagi",
    "Future AGI",
    "https://api.futureagi.com/usage/v2/usage-overview/",
    "https://app.futureagi.com/dashboard/settings/usage-summary",
    "顯示本帳單週期免費額度剩餘的 AI 點數與閘道請求數。用完免費額度後仍可能繼續計費。",
    scope=("Secret key", "在帳號的金鑰設定找到配對的 Secret key，填入第二個遮罩欄位。"),
    header="X-Api-Key",
    prefix="",
    doc="https://docs.futureagi.com/docs/billing/guides/control-spend",
)
PROVIDERS["futureagi"]["scope_secret"] = True
register(
    "aiand",
    "ai&",
    "https://api.aiand.com/analytics/summary?range=30days",
    "https://console.aiand.com/",
    "顯示組織過去 30 天已用的請求數、輸入與輸出 token。",
    doc="https://docs.aiand.com/analytics/summary/",
)
register(
    "warp",
    "Warp",
    "https://app.warp.dev/api/v1/enterprises/analytics/summary",
    "https://app.warp.dev/",
    "顯示企業團隊過去 24 小時的用量點數。管理員須在 Admin Panel → Privacy 開啟 Enterprise Usage Reporting，再從 Settings → Cloud platform 建立個人金鑰。",
    key="Enterprise 管理員個人金鑰",
    doc="https://docs.warp.dev/enterprise/enterprise-features/analytics-api/",
)
register(
    "devin",
    "Devin",
    "https://api.devin.ai/v3/enterprise/consumption/daily",
    "https://app.devin.ai/",
    "顯示企業最近 30 個完整帳單日的已用 ACU。帳單日界線為 UTC 08:00。",
    key="具 ViewAccountConsumption 權限的 Enterprise service user 金鑰",
    doc="https://docs.devin.ai/api-reference/v3/consumption/consumption-daily",
)
register(
    "groq",
    "Groq",
    "https://api.groq.com/v1/metrics/prometheus/api/v1/query",
    "https://console.groq.com/keys",
    "顯示過去五分鐘組織平均每分鐘已用請求數。此監控 API 限 Enterprise 方案。",
    key="Groq Enterprise API 金鑰",
    doc="https://console.groq.com/docs/prometheus-metrics",
)
register(
    "alibaba",
    "Alibaba Coding Plan",
    "https://modelstudio.console.alibabacloud.com/data/api.json",
    "https://modelstudio.console.alibabacloud.com/ap-southeast-1/?tab=coding-plan#/efm/coding_plan",
    "查詢 Coding Plan 的五小時、每週、每月餘額。部分帳號的控制台只接受網頁工作階段，會拒絕金鑰查詢。",
    key="Coding Plan API 金鑰",
    scope=_REGION,
    doc="https://www.alibabacloud.com/help/en/model-studio/coding-plan",
)

for provider, url in {
    "alibaba": "https://bailian.console.aliyun.com/cn-beijing/?tab=model#/efm/coding_plan",
    "moonshot": "https://platform.moonshot.cn/console/account",
    "siliconflow": "https://cloud.siliconflow.cn/",
    "kimi": "https://www.kimi.com/code/console",
    "zai": "https://bigmodel.cn/coding-plan/personal/usage",
    "minimax": "https://platform.minimax.cn/console/usage",
}.items():
    guide = SETUP_GUIDES[provider]
    guide["docs"] = (("中國大陸帳號入口", url),) + guide["docs"]

ENGLISH = {
    "已授權的 GitKraken 帳號存取權杖": "Authorized GitKraken account access token",
    "Enterprise 管理員個人金鑰": "Enterprise admin's personal API key",
    "具 ViewAccountConsumption 權限的 Enterprise service user 金鑰": "Enterprise service user key with ViewAccountConsumption access",
    "Groq Enterprise API 金鑰": "Groq Enterprise API key",
    "Coding Plan API 金鑰": "Coding Plan API key",
    "API 金鑰": "API key",
    "金鑰區域": "Key region",
    _REGION[1]: "Enter the region that issued the key, intl (international) or cn (mainland China).",
    "官方文件": "Official documentation",
    "中國大陸帳號入口": "Mainland China account portal",
    "CodexBar 連結與額度來源": "CodexBar setup and data source",
    "把金鑰填入這台 Pi 的憑證欄並儲存。": "Enter the credential on this Pi and save.",
    "可讀取帳單的 Management API Key": "Management API key with billing read access",
    "從 xAI Console 複製同一團隊的 Team ID。": "Copy the matching Team ID from the xAI Console.",
    "具 user_read 權限的 API 金鑰": "API key with user_read permission",
    "AI Gateway API 金鑰": "AI Gateway API key",
    "具 billing:usage:read 權限的金鑰": "Key with billing:usage:read access",
    "組織 API 金鑰": "Organization API key",
    "Cline API 金鑰": "Cline API key",
    "Management API 金鑰": "Management API key",
    "具 Billing read 權限的使用者權杖": "User token with billing read access",
    "填入可讀取帳單的 Cosmic 專案 ID。": "Enter a Cosmic project ID for which the token can read billing.",
    "具 billing 權限的 API 金鑰": "API key with billing access",
    "填入同一個工作區以 ws_ 開頭的 ID。": "Enter the matching workspace ID beginning with ws_.",
    "Kimi Code API 金鑰": "Kimi Code API key",
    "個人 Coding Plan API 金鑰": "Personal Coding Plan API key",
    "Token Plan / Coding Plan API 金鑰": "Token Plan / Coding Plan API key",
    "Factory API 金鑰": "Factory API key",
    "從 Fireworks 帳號選擇器填入要查詢的 account slug。": "Enter the account slug shown in the Fireworks account switcher.",
    "具 Read account data 權限的 Admin API 金鑰": "Admin API key with Read account data permission",
    "v0 Platform API 金鑰": "v0 Platform API key",
    "可讀取專案帳單的 API 金鑰": "API key with project billing read access",
    "從 Deepgram Console 複製相同專案的 Project ID。": "Copy the matching Project ID from the Deepgram Console.",
    "以 user_ 開頭的 Command Code API 金鑰": "Command Code API key beginning with user_",
    "帳號 JWT": "Account JWT",
    "Aixy 託管版專案金鑰": "Hosted Aixy project API key",
    "IBM Bob API 金鑰": "IBM Bob API key",
    "在帳號的金鑰設定找到配對的 Secret key，填入第二個遮罩欄位。": "Enter the matching Secret key from account settings in the second masked field.",
}

for provider, hint_en in {
    "aiand": "Organization usage over the past 30 days: requests, input tokens and output tokens.",
    "warp": "Enterprise team credits used in the last 24 hours. An admin must enable Enterprise Usage Reporting under Admin Panel → Privacy and create a personal key under Settings → Cloud platform.",
    "devin": "Enterprise ACUs consumed over the last 30 complete billing days, ending at 08:00 UTC.",
    "groq": "Requests per minute across the organization, averaged over five minutes. The metrics API requires an Enterprise plan.",
    "alibaba": "Five-hour, weekly and monthly Coding Plan allowance remaining. Some accounts require a web session and will reject this API key query.",
    "moonshot": "Available balance in USD on the international platform or CNY in mainland China.",
    "siliconflow": "Total available account balance in USD (international) or CNY (mainland China).",
    "xai": "Posted prepaid USD balance for the selected team.",
    "elevenlabs": "Characters remaining in the current subscription cycle.",
    "poe": "Remaining Poe points.",
    "ollama": "Monthly included and purchased Ollama Cloud balances, in USD.",
    "vercel": "The team's AI Gateway credit balance in USD.",
    "fal": "Current account credit balance in the reported currency.",
    "tripo": "Available and reserved credits.",
    "linkup": "Current prepaid USD balance.",
    "atlascloud": "Available USD account balance.",
    "tavily": "Remaining credits in the current plan cycle and for this key when a key limit is set.",
    "soniox": "Prepaid organizations see the USD balance. Invoiced organizations see month-to-date spend.",
    "deepinfra": "USD balance after recent usage charges. A negative value is an amount owed.",
    "sailresearch": "Available USD balance for the organization.",
    "sofya": "Available credits, or separate included and purchased credits when only these are reported.",
    "abliteration": "Prepaid USD balance after cumulative usage.",
    "hyper": "Available Hypercredits.",
    "neuralwatt": "Remaining USD credits reported by the platform.",
    "venice": "USD and DIEM balances reported by the API account.",
    "xkiro": "Free tokens remaining today. The daily allowance resets at midnight UTC.",
    "clinepass": "Remaining percentage for each reported five-hour, weekly and monthly ClinePass window.",
    "zenmux": "Remaining percentages in the five-hour and seven-day subscription windows.",
    "gitkraken": "Personal weekly AI task credits and the reported shared organization pool. Upstream uses a short-lived account session access token that needs manual replacement. This endpoint is outside the documented public organization key surface.",
    "huggingface": "UTC month-to-date Inference Providers charges and remaining budget when a cap is set.",
    "cosmic": "Input and output tokens remaining in this project's current cycle.",
    "flora": "Workspace balance or individual allocation accessible with this key.",
    "devpass": "Remaining DevPass cycle credits in USD. Standard keys show remaining budget or cumulative spend.",
    "kimi": "Five-hour, weekly and monthly limits reported for this Kimi Code subscription.",
    "zai": "Remaining token quota windows for a personal GLM Coding Plan.",
    "minimax": "Five-hour and weekly percentages remaining on the plan's primary model.",
    "synthetic": "Weekly plan allowance and available five-hour or search windows.",
    "chutes": "Remaining percentages for monthly and rolling subscription windows.",
    "kilo": "Available personal USD credit balance.",
    "codebuff": "Available Codebuff account credits.",
    "factory": "Five-hour, weekly and monthly Standard token percentages remaining on token rate-limit billing plans.",
    "fireworks": "Billed spend over the past 30 days.",
    "chatbox": "Remaining token and image allowances reported for this license.",
    "munito": "Daily and monthly remaining budgets, or actual spend when limits are unset.",
    "v0": "Remaining percentage of the personal platform plan allowance for this cycle.",
    "deepgram": "Project prepaid balances, summed separately for each currency.",
    "commandcode": "Remaining monthly USD subscription grant and purchased credits.",
    "aerostack": "Account AI tokens remaining this month. Replace the account JWT when it expires.",
    "clawrouter": "Monthly budget remaining or month-to-date spend for the hosted policy.",
    "exa": "Team prepaid USD balance. Ask Exa to enable Team Management, then create a key under Service keys.",
    "aixy": "Requests and tokens for this key over seven days. When every hard budget has a known balance, the smallest remaining USD budget is also shown.",
    "ibmbob": "Monthly Bobcoins used across visible teams. The percentage of the total budget remaining is shown when every team has a cap.",
    "futureagi": "Free AI credits and gateway requests remaining this billing period. Paid usage may continue after the free allowance runs out.",
}.items():
    info, guide = PROVIDERS[provider], SETUP_GUIDES[provider]
    name, key = info["name"], info["credential"]
    ENGLISH[info["hint"]] = hint_en
    ENGLISH[guide["entry"][0]] = f"Open {name}"
    ENGLISH[guide["steps"][0]] = f"Open {name} and sign in to the account you want to monitor."
    ENGLISH[guide["steps"][1]] = f"In account settings, create or select the {ENGLISH.get(key, key)}."

# Some credentials are issued outside the normal API-key page. Keep the actual
# prerequisite visible in the numbered instructions as well as the card summary.
for provider, instruction, instruction_en in (
    (
        "gitkraken",
        "若已獲授權使用該帳號的短效 access token，可將它填入 Pi。僅有一般組織 API 金鑰時，可在官方 AI usage 頁面核對個人點數。",
        "Enter an authorized short-lived account access token if available. If you have only a public organization API key, review your credits on the official AI usage page.",
    ),
    (
        "aerostack",
        "若已有可讀取帳號帳單的 account JWT，請將它填入 Pi。Agent Endpoint 的 aek_ 金鑰只有執行權限。",
        "Enter an existing account JWT authorized to read billing. Agent Endpoint keys beginning with aek_ are for running agents.",
    ),
    (
        "soniox",
        "以組織管理員身分在 Settings → Organization API keys 建立金鑰，勾選 Balance and spend 與 Usage and limits。",
        "As an organization admin, open Settings → Organization API keys. Create a key with Balance and spend and Usage and limits access.",
    ),
    (
        "exa",
        "確認團隊已獲准使用 Team Management，在 API keys → Service keys 建立服務金鑰。",
        "With Team Management enabled for your team, open API keys → Service keys and create a service key.",
    ),
    (
        "codebuff",
        "登入 Codebuff 的帳號頁，建立或選擇要用來查詢該帳號點數的 API key。",
        "Sign in to the Codebuff account page and create or select an API key for that account's credit balance.",
    ),
):
    guide = SETUP_GUIDES[provider]
    guide["steps"] = (guide["steps"][0], instruction, *guide["steps"][2:])
    ENGLISH[instruction] = instruction_en


def number(value):
    if type(value) not in (str, int, Decimal) or not re.fullmatch(
        r"-?[0-9]{1,24}(?:\.[0-9]{1,24})?(?:[eE][+-]?[0-9]{1,2})?", str(value)
    ):
        raise ValueError
    result = Decimal(value)
    if not result.is_finite() or abs(result) >= 10**18:
        raise ValueError
    return result


def row(label, value, *, money=False):
    amount = number(value)
    if money or amount.as_tuple().exponent < -9:
        amount = amount.quantize(Decimal(".01" if money else ".000000001"), rounding=ROUND_HALF_UP)
    if abs(amount) >= 10**18:
        raise ValueError
    text = format(amount if money else amount.normalize(), "f")
    return {"label": label, "value": text}


def cash(value, currency="USD"):
    if not isinstance(currency, str) or not re.fullmatch("[A-Z]{3}", currency):
        raise ValueError
    return row(currency, value, money=True)


def left(limit, used):
    limit, used = number(limit), number(used)
    if min(limit, used) < 0:
        raise ValueError
    return max(0, limit - used)


def percent(label, used):
    used = number(used)
    if not 0 <= used <= 100:
        raise ValueError
    return {"label": label, "value": str((100 - used).quantize(Decimal("1"), rounding=ROUND_HALF_UP)) + "%"}


def quota_size(raw):
    if isinstance(raw, str) and re.fullmatch(r"[0-9]+(?:\.[0-9]+)?[kKmM]", raw):
        return number(raw[:-1]) * (1000 if raw[-1].lower() == "k" else 1000000)
    return number(raw)


def _amount_percent(label, quota):
    total = number(quota["limit"])
    if total <= 0:
        raise ValueError
    if quota.get("remaining") is not None:
        used = left(total, quota["remaining"])
    else:
        used = number(quota["used"])
    return percent(label, min(100, used * 100 / total))


def fetch(provider, secret, read_json_response, scope=None):
    if not isinstance(secret, str) or not re.fullmatch(r"[!-~]{1,16384}", secret):
        raise ValueError
    url, header, prefix = _ENDPOINTS[provider]
    headers = {header: prefix + secret, "Accept": "application/json", "User-Agent": "QuotaDesk/1"}
    now = datetime.now(timezone.utc)
    currency = "USD"
    body = None
    if provider in ("moonshot", "siliconflow", "kimi", "minimax", "zai", "alibaba"):
        if scope not in ("intl", "cn"):
            raise ValueError
        if scope == "cn":
            currency = "CNY"
            url = {
                "alibaba": "https://bailian.console.aliyun.com/data/api.json",
                "moonshot": "https://api.moonshot.cn/v1/users/me/balance",
                "siliconflow": "https://api.siliconflow.cn/v1/user/info",
                "kimi": "https://api.kimi.com/coding/v1/usages",
                "minimax": "https://api.minimaxi.com/v1/token_plan/remains",
                "zai": "https://open.bigmodel.cn/api/monitor/usage/quota/limit",
            }[provider]
    elif "{scope}" in url:
        if not isinstance(scope, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,100}", scope):
            raise ValueError
        if provider == "flora" and not re.fullmatch(r"ws_[A-Za-z0-9]+", scope):
            raise ValueError
        url = url.replace("{scope}", scope)
    elif provider == "futureagi":
        if not isinstance(scope, str) or not re.fullmatch(r"[!-~]{1,16384}", scope):
            raise ValueError
        headers["X-Secret-Key"] = scope
    elif scope not in (None, ""):
        raise ValueError
    if provider == "codebuff":
        headers["Content-Type"] = "application/json"
        body = b'{"fingerprintId":"quota-desk-usage"}'
    elif provider == "gitkraken":
        headers.update({"Client-Name": "QuotaDesk", "Client-Version": "1"})
    elif provider == "chatbox":
        headers["Cache-Control"] = "no-store"
    elif provider == "devin":
        day_end = now.replace(hour=8, minute=0, second=0, microsecond=0)
        if day_end > now:
            day_end -= timedelta(days=1)
        url += "?" + urlencode(
            {
                "time_after": int((day_end - timedelta(days=30)).timestamp()),
                "time_before": int(day_end.timestamp()),
            }
        )
    elif provider == "groq":
        url += "?" + urlencode({"query": "sum(model_project_id_status_code:requests:rate5m)"})
    elif provider == "alibaba":
        region = "ap-southeast-1" if scope == "intl" else "cn-beijing"
        method = "queryCodingPlanInstanceInfoV2"
        url += "?" + urlencode(
            {
                "action": "zeldaEasy.broadscope-bailian.codingPlan." + method,
                "product": "broadscope-bailian",
                "api": method,
                "currentRegionId": region,
            }
        )
        headers.update({"x-api-key": secret, "X-DashScope-API-Key": secret, "Content-Type": "application/json"})
        body = json.dumps(
            {"queryCodingPlanInstanceInfoRequest": {"commodityCode": "sfm_codingplan_public_" + scope}}
        ).encode("utf-8")
    elif provider == "cosmic":
        headers["Origin"] = "https://app.cosmicjs.com"
    elif provider == "huggingface":
        start = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        url += f"?startDate={int(start.timestamp())}&endDate={int(now.timestamp())}"
    elif provider == "flora":
        url += f"?start_date={now:%Y-%m}-01&end_date={now:%Y-%m-%d}"
    elif provider == "fireworks":
        fmt = "%Y-%m-%dT%H:%M:%SZ"
        url += "?" + urlencode(
            {"startTime": (now - timedelta(days=30)).strftime(fmt), "endTime": now.strftime(fmt)}
        )
    data = read_json_response(Request(url, headers=headers, data=body))
    if provider == "kilo":
        if not isinstance(data, list) or len(data) != 1:
            raise ValueError
        data = data[0]
    if not isinstance(data, dict) or data.get("error"):
        raise ValueError
    if provider == "ibmbob":
        metrics = _ibm_bob(data, secret, read_json_response)
    else:
        metrics = _metrics(provider, data, currency)
    if provider == "soniox" and data["invoice_billing_enabled"] is True:
        monthly = read_json_response(
            Request("https://api.soniox.com/v1/organization/usage/monthly", headers=headers)
        )
        metrics = [row("MTD USD", monthly["usage_usd"], money=True)]
    if not metrics or len({item["label"] for item in metrics}) != len(metrics):
        raise ValueError
    return metrics[:3]


def _ibm_bob(profile, secret, read):
    used = Decimal(0)
    limit = Decimal(0)
    unlimited = False
    teams = set()
    for instance in profile["instances"]:
        user = instance.get("user_id")
        if not user:
            continue
        region = instance.get("region_domain") or "us-east.bob.ibm.com"
        if not re.fullmatch(r"(?:api\.)?(?:[a-z0-9-]{1,63}\.)*bob\.ibm\.com", region):
            raise ValueError
        host = region if region.startswith("api.") else "api." + region
        for team in instance["teams"]:
            team_id = team["id"]
            instance_id = instance["instance_id"]
            if not all(
                isinstance(x, str) and re.fullmatch(r"[A-Za-z0-9_-]{1,100}", x)
                for x in (user, instance_id, team_id)
            ):
                raise ValueError
            team_key = (host, instance_id, team_id)
            if team_key in teams or len(teams) >= 32:
                raise ValueError
            teams.add(team_key)
            path = f"https://{host}/admin/v1/teams/{team_id}/users/{user}"
            data = read(
                Request(
                    path,
                    headers={
                        "Authorization": "Apikey " + secret,
                        "Accept": "application/json",
                        "x-instance-id": instance_id,
                        "x-team-id": team_id,
                    },
                )
            )
            used += nonnegative(data["usage"])
            cap = data.get("budget_limit")
            if cap is None:
                cap = team.get("budget_limit")
            if cap is None or number(cap) < 0:
                unlimited = True
            else:
                limit += number(cap)
    if not teams:
        raise ValueError
    rows = [row("Used", used)]
    if not unlimited and limit > 0:
        rows.insert(0, _amount_percent("Month", {"limit": limit, "used": used}))
    return rows


def nonnegative(value):
    amount = number(value)
    if amount < 0:
        raise ValueError
    return amount


def _metrics(p, d, currency):
    if p == "aiand":
        usage = d["current"]
        return [
            row(label, nonnegative(usage[field]))
            for label, field in (("Req 30d", "requests"), ("Input", "input_tokens"), ("Output", "output_tokens"))
        ]
    if p == "warp":
        used = sum(nonnegative(d["data"][source]["total_credits_spent"]) for source in ("local", "cloud"))
        return [row("Used cr 1d", used)]
    if p == "devin":
        return [row("Used ACU 30d", nonnegative(d["total_acus"]))]
    if p == "groq" and d.get("status") == "success" and d["data"].get("resultType") == "vector":
        series = d["data"]["result"]
        if not isinstance(series, list) or len(series) > 1:
            raise ValueError
        if not series:
            return [row("Used RPM", 0)]
        timestamp, rate = series[0]["value"]
        nonnegative(timestamp)
        return [row("Used RPM", nonnegative(rate) * 60)]
    if p == "alibaba":
        if d.get("success") is False or d.get("status_code") not in (None, 0):
            raise ValueError
        data = d["data"]
        quota = data.get("codingPlanQuotaInfo")
        if quota is None:
            active = [
                x["codingPlanQuotaInfo"]
                for x in data["codingPlanInstanceInfos"]
                if x.get("status") in ("VALID", "ACTIVE") and x.get("codingPlanQuotaInfo")
            ]
            if len(active) != 1:
                raise ValueError
            quota = active[0]
        return [
            _amount_percent(label, {"limit": quota[key + "TotalQuota"], "used": quota[key + "UsedQuota"]})
            for key, label in (("per5Hour", "5h"), ("perWeek", "7d"), ("perBillMonth", "Month"))
            if quota.get(key + "TotalQuota") is not None and number(quota[key + "TotalQuota"]) > 0
        ]
    if p == "futureagi" and d.get("status") is True:
        result = d["result"]
        start = datetime.fromisoformat(result["billing_period_start"].replace("Z", "+00:00"))
        end = datetime.fromisoformat(result["billing_period_end"].replace("Z", "+00:00"))
        if end <= start:
            raise ValueError
        labels = {"ai_credits": "Credits", "gateway_requests": "Requests"}
        return [
            row(labels[dim["key"]], left(dim["free_allowance"], dim["current_usage"]))
            for dim in result["dimensions"]
            if dim["key"] in labels
        ]
    if p == "deepgram":
        totals = {}
        ids = set()
        for balance in d["balances"]:
            ident, unit = balance["balance_id"], balance["units"].upper()
            if not ident or ident in ids or not re.fullmatch("[A-Z]{3}", unit):
                raise ValueError
            ids.add(ident)
            totals[unit] = totals.get(unit, 0) + number(balance["amount"])
        return [cash(value, unit) for unit, value in sorted(totals.items())]
    if p == "commandcode":
        credits = d["credits"]
        rows = [row("Plan USD", credits["monthlyCredits"], money=True)]
        if credits.get("purchasedCredits") is not None:
            rows.append(row("Extra USD", credits["purchasedCredits"], money=True))
        return rows
    if p == "aerostack":
        tokens = d["usage"]["ai_tokens"]
        return [row("Tokens", left(tokens["limit"], tokens["used"]))]
    if p == "clawrouter":
        budget = d["budget"]
        if budget["configured"] is True:
            if budget.get("remainingMicros") is not None:
                remainder = number(budget["remainingMicros"])
            else:
                remainder = left(budget["limitMicros"], budget["spentMicros"])
            return [row("Cap USD", remainder / 1000000, money=True)]
        if budget["configured"] is False:
            return [row("MTD USD", nonnegative(d["usage"]["summary"]["actualCostMicros"]) / 1000000, money=True)]
        raise ValueError
    if p == "exa":
        return [cash(d["credits_usd"])]
    if p == "aixy" and (d.get("object"), d.get("currency")) == ("key.usage", "USD"):
        rows = []
        hard = []
        for b in d["budgets"]:
            if b["enforcement"] == "hard":
                if not b["applies_to"] or any(
                    (a["api_key_id"], a["project_id"]) != (d["key"]["id"], d["key"]["project_id"])
                    for a in b["applies_to"]
                ):
                    raise ValueError
                available = b["availability"]
                hard.append(
                    nonnegative(available["remaining_usd"]) if available["status"] == "available" else None
                )
        if hard and None not in hard:
            rows.append(row("Cap USD", min(hard), money=True))
        usage = d.get("usage")
        if usage is not None and usage["window"] == "7d":
            rows.extend(
                (
                    row("Requests", nonnegative(usage["requests"])),
                    row("Tokens", nonnegative(usage["total_tokens"])),
                )
            )
        return rows
    if p == "moonshot" and type(d.get("code")) is int and d["code"] == 0 and d.get("status") is True:
        return [cash(d["data"]["available_balance"], currency)]
    if p == "siliconflow" and d.get("code") == 20000 and d.get("status") is True:
        return [cash(d["data"]["totalBalance"], currency)]
    if p == "xai":
        return [cash(-number(d["total"]["val"]) / 100)]
    if p == "elevenlabs":
        return [row("Chars", left(d["character_limit"], d["character_count"]))]
    if p == "poe":
        return [row("Points", d["current_point_balance"])]
    if p == "ollama":
        return [
            row(label, d[k]["balance_usd"], money=True)
            for k, label in (("included", "Plan USD"), ("purchased", "Extra USD"))
            if d.get(k) is not None
        ]
    if p == "vercel":
        return [cash(d["balance"])]
    if p == "fal":
        c = d["credits"]
        return [cash(c["current_balance"], c.get("currency", "USD"))]
    if p == "tripo" and type(d.get("code")) is int and d["code"] == 0:
        return [row("Credits", d["data"]["balance"]), row("Reserved", d["data"]["frozen"])]
    if p == "linkup":
        return [cash(d["balance"])]
    if (
        p == "atlascloud"
        and (d.get("object"), d.get("scope")) == ("balance", "account")
        and d["available"]["currency"] == "usd"
    ):
        return [cash(d["available"]["value"])]
    if p == "tavily":
        a, k = d["account"], d["key"]
        result = [row("Plan cr", left(a["plan_limit"], a["plan_usage"]))]
        if k.get("limit") is not None:
            result.append(row("Key cr", left(k["limit"], k["usage"])))
        return result
    if p == "soniox" and isinstance(d.get("invoice_billing_enabled"), bool):
        return [] if d["invoice_billing_enabled"] else [cash(d["available_balance_usd"])]
    if p == "deepinfra":
        return [cash(-(number(d["stripe_balance"]) + max(0, number(d["recent"]))))]
    if (
        p == "sailresearch"
        and d.get("object") == "usage.summary"
        and d.get("available") is True
        and d.get("has_metronome_customer") is True
        and d.get("balance_unavailable") is False
    ):
        return [cash(number(d["balance"]) / 100)]
    if p == "sofya":
        if d.get("credits") is not None:
            return [row("Credits", d["credits"])]
        return [
            row(label, d[k])
            for k, label in (("plan_credits", "Plan cr"), ("purchased_credits", "Extra cr"))
            if d.get(k) is not None
        ]
    if p == "abliteration":
        return [cash(left(d["total_credits"], d["total_usage"]))]
    if p == "hyper":
        return [row("HC", d["balance"])]
    if p == "neuralwatt":
        return [cash(d["balance"]["credits_remaining_usd"])]
    if p == "venice" and type(d.get("canConsume")) is bool:
        return [
            row(unit.upper(), d["balances"][unit], money=unit == "usd")
            for unit in ("usd", "diem")
            if d["balances"].get(unit) is not None
        ]
    if p == "xkiro" and d.get("object") == "usage":
        f = d["free_tokens"]
        if f.get("remaining") is not None:
            return [row("Tokens", f["remaining"])]
        return [row("Tokens", left(f["limit_per_day"], f["used_today"]))]
    if p == "clinepass" and d.get("success") is True:
        windows = {"five_hour": "5h", "weekly": "7d", "monthly": "Month"}
        return [
            percent(windows[w["type"]], w["percentUsed"]) for w in d["data"]["limits"] if w["type"] in windows
        ][:3]
    if p == "zenmux" and d.get("success") is True:
        return [
            percent(label, number(d["data"][key]["usage_percentage"]) * 100)
            for label, key in (("5h", "quota_5_hour"), ("7d", "quota_7_day"))
        ]
    if p == "gitkraken":
        a = d["data"]
        pools = [("Week cr", a)]
        if a.get("organization") is not None:
            pools.append(("Org cr", a["organization"]))
        return [
            row(label, left(pool["limit"], pool["used"])) for label, pool in pools if number(pool["limit"]) >= 0
        ]
    if p == "huggingface":
        a = d["usage"]["inferenceProviders"]
        spent = left(a["usedNanoUsd"], a["includedNanoUsd"]) / 10**9
        result = [row("MTD USD", spent, money=True)]
        if a.get("limitNanoUsd") is not None and number(a["limitNanoUsd"]) > 0:
            result.append(row("Cap USD", left(number(a["limitNanoUsd"]) / 10**9, spent), money=True))
        return result
    if p == "cosmic":
        a, l = d["usage"]["ai"], d["plan_info"]["ai_tokens"]
        return [
            row(label, left(quota_size(l[k]), a[u]))
            for label, k, u in (("Input", "max_input", "input_tokens"), ("Output", "max_output", "output_tokens"))
            if a.get(u) is not None and l.get(k) is not None and l[k] != "unlimited"
        ]
    if p == "flora":
        return [cash(d["available_cost"], d.get("currency", "USD"))]
    if p == "devpass":
        a = d["data"]
        if a["devPlan"] != "none":
            return [cash(a["devPlanCreditsRemaining"])]
        if a.get("limit") is not None:
            return [row("Cap USD", left(a["limit"], a["usage"]), money=True)]
        return [row("Used USD", a["usage"], money=True)]
    if p == "kimi":
        ratios = d.get("usages") or {}
        current = [
            percent(label, min(1, number(ratios[k]["used_ratio"])) * 100)
            for k, label in (("limit_5h", "5h"), ("limit_7d", "7d"), ("limit_month_total", "Month"))
            if ratios.get(k) and ratios[k].get("used_ratio") is not None
        ]
        if current:
            return current
        amounts = []
        for item in d.get("limits", []):
            window = item["window"]
            minutes = (
                number(window["duration"])
                * {"TIME_UNIT_HOUR": 60, "TIME_UNIT_MINUTE": 1, "TIME_UNIT_DAY": 1440}[window["timeUnit"]]
            )
            if minutes == 300:
                amounts.append(("5h", item["detail"]))
        if d.get("usage"):
            amounts.append(("7d", d["usage"]))
        return [_amount_percent(label, item) for label, item in amounts]
    if p == "zai" and d.get("code") == 200 and d.get("success") is True:
        windows = {}
        for item in d["data"]["limits"]:
            if item["type"] != "TOKENS_LIMIT":
                continue
            minutes = number(item["number"]) * {1: 1440, 3: 60, 5: 1, 6: 10080}.get(item["unit"], 0)
            label = {300: "5h", 1440: "Daily", 10080: "7d", 43200: "Month"}.get(minutes)
            if label and label not in windows:
                if (
                    item.get("usage") is not None
                    and number(item["usage"]) > 0
                    and (item.get("currentValue") is not None or item.get("remaining") is not None)
                ):
                    used = max(
                        number(item.get("currentValue") or 0),
                        left(item["usage"], item["remaining"]) if item.get("remaining") is not None else 0,
                    )
                    windows[label] = percent(label, min(100, used * 100 / number(item["usage"])))
                else:
                    windows[label] = percent(label, item["percentage"])
        return list(windows.values())[:3]
    if p == "minimax" and (d.get("base_resp") or {}).get("status_code") == 0:
        models = d.get("model_remains") or (d.get("data") or {}).get("model_remains")
        if not isinstance(models, list) or not models:
            raise ValueError
        item = next((m for m in models if str(m.get("model_name")).lower() == "general"), models[0])
        result = []
        for scope, label in (("current_interval", "5h"), ("current_weekly", "7d")):
            used = item.get(scope + "_used_percent")
            total = item.get(scope + "_total_percent")
            left_pct = item.get(scope + "_remaining_percent")
            if item.get(scope + "_status") == 3:
                continue
            if used is not None and total is not None:
                used, total = number(str(used).removesuffix("%")), number(str(total).removesuffix("%"))
                if total > 0:
                    result.append(percent(label, min(100, 100 * used / total)))
            elif left_pct is not None:
                result.append(percent(label, 100 - number(str(left_pct).removesuffix("%"))))
            elif item.get(scope + "_total_count") is not None and number(item[scope + "_total_count"]) > 0:
                # MiniMax's API calls the quantity remaining "usage_count".
                result.append(
                    _amount_percent(
                        label, {"limit": item[scope + "_total_count"], "remaining": item[scope + "_usage_count"]}
                    )
                )
        return result
    if p == "synthetic":
        d = d.get("data", d)
        windows = []
        for k, label in (("rollingFiveHourLimit", "5h"), ("planWeeklyLimit", "7d")):
            entry = d.get(k)
            if entry is None:
                continue
            remaining = number(entry["percentRemaining"])
            # The current plan returns percentage points even below 1. The retired lane returns a fraction.
            if k == "rollingFiveHourLimit" and 0 <= remaining <= 1:
                remaining *= 100
            windows.append(percent(label, 100 - remaining))
        if d.get("weeklyTokenLimit") is not None and "planWeeklyLimit" not in d:
            remaining = number(d["weeklyTokenLimit"]["percentRemaining"])
            windows.append(percent("7d", 100 - (remaining * 100 if 0 <= remaining <= 1 else remaining)))
        search = (d.get("search") or {}).get("hourly")
        if search is not None:
            windows.append(_amount_percent("Search 1h", {"limit": search["limit"], "used": search["requests"]}))
        return windows
    if p == "chutes":
        windows = []
        for k, label in (("rolling_window", "Window"), ("monthly", "Month")):
            if d.get(k):
                entry = d[k]
                windows.append(
                    _amount_percent(
                        label, {"limit": entry["limit"], "used": entry.get("used", entry.get("requests"))}
                    )
                )
        return windows
    if p == "kilo":
        result = d["result"]["data"]["json"]
        blocks = result.get("creditBlocks")
        if blocks:
            return [cash(sum(number(b["balance_mUsd"]) for b in blocks) / 1000000)]
        return [cash(number(result["totalBalance_mUsd"]) / 1000000)]
    if p == "codebuff":
        if d.get("remainingBalance", d.get("remaining")) is not None:
            return [row("Credits", d.get("remainingBalance", d.get("remaining")))]
        return [row("Credits", left(d.get("quota", d.get("limit")), d.get("usage", d.get("used"))))]
    if p == "factory" and d.get("usesTokenRateLimitsBilling") is True:
        limits = d["limits"]["standard"]
        rows = []
        for k, label in (("fiveHour", "5h"), ("weekly", "7d"), ("monthly", "Month")):
            window = limits.get(k)
            if window is not None:
                used = number(window["usedPercent"])
                end = window.get("windowEnd")
                if end is not None and window.get("secondsRemaining") is None:
                    if not isinstance(end, str):
                        raise ValueError
                    date = datetime.fromisoformat(end.replace("Z", "+00:00"))
                    if date.tzinfo is None:
                        raise ValueError
                    if date <= datetime.now(timezone.utc):
                        used = 0
                rows.append(percent(label, used))
        return rows
    if p == "fireworks":
        totals = {}
        for item in d["lineItems"]:
            cost = item.get("totalCost")
            if cost is not None:
                unit = cost["currencyCode"]
                if not isinstance(unit, str) or not re.fullmatch("[A-Z]{3}", unit):
                    raise ValueError
                totals[unit] = totals.get(unit, 0) + number(cost["units"]) + number(cost["nanos"]) / 10**9
        return [row("30d " + unit, value, money=True) for unit, value in totals.items()][:3]
    if p == "chatbox":
        data = d["data"]
        return [
            row(label, left(data[k + "_limit"], data[k + "_usage"]))
            for k, label in (("unified_token", "Tokens"), ("expansion_pack", "Extra"))
            if data.get(k + "_limit") is not None
        ] + (
            [row("Images", left(data["image_total_quota"], data["image_used_count"]))]
            if data.get("image_total_quota") is not None
            else []
        )
    if p == "munito":
        rows = []
        for item in d["periods"]:
            if item["period"] in ("day", "month"):
                daily = item["period"] == "day"
                if item.get("limit_usd") is not None:
                    rows.append(
                        row(
                            "Day USD" if daily else "Mo USD",
                            left(item["limit_usd"], item["spent_usd"]),
                            money=True,
                        )
                    )
                else:
                    rows.append(row("Used D USD" if daily else "MTD USD", item["spent_usd"], money=True))
        return rows[:2]
    if p == "v0":
        if d["billingType"] == "token":
            pool = d["data"]["balance"]
            return [_amount_percent("Plan", {"remaining": pool["remaining"], "limit": pool["total"]})]
        if d["billingType"] == "legacy":
            return [_amount_percent("Plan", d["data"])]
    raise ValueError
