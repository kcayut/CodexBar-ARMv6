#!/bin/sh
set -eu

src=$(CDPATH='' cd -- "$(dirname -- "$0")" && pwd)
if [ "$(id -u)" != 0 ]; then
    exec sudo /bin/sh "$src/install_native.sh"
fi
case "$(tr -d '\000' < /proc/device-tree/model)" in
    'Raspberry Pi Zero '*) ;;
    *) echo '需要在 Raspberry Pi Zero 系列上執行。' >&2; exit 1 ;;
esac
account=${SUDO_USER:-desk}
case "$account" in
    ''|root|-*|*[!a-zA-Z0-9_-]*) echo '請指定一般登入帳號（SUDO_USER）。' >&2; exit 1 ;;
esac
account_home=$(getent passwd "$account" | cut -d: -f6)
case "$account_home" in
    /home/*) ;;
    *) echo '找不到此登入帳號在 /home 下的家目錄。' >&2; exit 1 ;;
esac
case "$account_home" in
    *[!a-zA-Z0-9_./-]*) echo '家目錄含 systemd 範本不支援的字元。' >&2; exit 1 ;;
esac
if [ "$(id -u "$account")" -eq 0 ] || [ ! -d "$account_home" ]; then
    echo '請指定已有家目錄的一般登入帳號。' >&2
    exit 1
fi
umask 077
exec 9>/run/lock/quota-desk-native-install.lock
flock -x 9

dest=/usr/local/lib/quota-desk-native
data=$account_home/.local/share/quota-desk
display=/usr/local/lib/quota-desk-display/display.py
display_installed=no
if [ -f "$display" ] && systemctl cat quota-desk-display.service >/dev/null 2>&1; then
    display_installed=yes
    case "$(systemctl show -p User --value quota-desk-display.service)" in
        "$account") ;;
        quota-desk-panel)
            grep -Fxq "BindReadOnlyPaths=$data/panel:/run/quota-desk-display/feed" \
                /etc/systemd/system/quota-desk-display.service.d/20-panel-isolation.conf || {
                echo '電子紙摘要目錄屬於另一個帳號。' >&2; exit 1;
            } ;;
        *) echo '電子紙服務使用另一個帳號。' >&2; exit 1 ;;
    esac
fi
staging=$(mktemp -d)
trap 'rm -rf -- "$staging"' EXIT
for name in provider_catalog.py provider_guides.py provider_keys.py provider_accounts.py provider_teams.py provider_azure.py provider_doubao.py provider_grok.py provider_org_usage.py provider_node_usage.py provider_gateways.py copilot_login.py web.py web_text.py web.css state.py providers.py agy_cli.py agy_service.py codex_rpc.py claude_local.py panel_feed.py receive.py device_settings.py display.py native_tls.py install_panel.sh quota-desk-display.conf quota-desk-web.service quota-desk-collect.service quota-desk-collect.timer quota-desk-claude.service quota-desk-claude-revoke.path quota-desk-agy.socket quota-desk-agy.service; do
    install -m 644 "$src/$name" "$staging/$name"
done
install -d -m 755 "$staging/claude-probe"
install -m 644 "$src/claude-probe/pty_usage.py" "$staging/claude-probe/pty_usage.py"
/usr/bin/python3 - "$staging" <<'PY'
from pathlib import Path
import sys
for path in Path(sys.argv[1]).rglob("*.py"):
    compile(path.read_bytes(), path.name, "exec")
PY

# Use the OS-maintained ARMv6 password hashing module for the management server.
if ! /usr/bin/python3 -B -c 'from argon2.low_level import Type, hash_secret_raw' 2>/dev/null; then
    apt-get install -y --no-install-recommends python3-argon2
fi
if ! /usr/bin/python3 -B -c 'from PIL import Image, ImageDraw, ImageFont' 2>/dev/null || \
   [ ! -r /usr/share/fonts/truetype/wqy/wqy-microhei.ttc ]; then
    apt-get install -y --no-install-recommends python3-pil fonts-wqy-microhei
fi

# Create private state as its eventual owner.
runuser -u "$account" -- /usr/bin/python3 - "$data" < "$staging/native_tls.py"
install -d -m 755 "$dest"
install -d -m 755 "$dest/claude-probe"
for name in provider_catalog.py provider_guides.py provider_keys.py provider_accounts.py provider_teams.py provider_azure.py provider_doubao.py provider_grok.py provider_org_usage.py provider_node_usage.py provider_gateways.py copilot_login.py display.py panel_feed.py device_settings.py web_text.py web.css receive.py providers.py agy_cli.py agy_service.py codex_rpc.py claude_local.py state.py web.py; do
    install -m 644 "$staging/$name" "$dest/.$name.new"
    mv -f "$dest/.$name.new" "$dest/$name"
done
install -m 644 "$staging/claude-probe/pty_usage.py" "$dest/claude-probe/.pty_usage.py.new"
mv -f "$dest/claude-probe/.pty_usage.py.new" "$dest/claude-probe/pty_usage.py"
for name in quota-desk-web.service quota-desk-collect.service quota-desk-collect.timer quota-desk-claude.service quota-desk-claude-revoke.path quota-desk-agy.socket quota-desk-agy.service; do
    sed -e "s|@ACCOUNT@|$account|g" -e "s|@HOME@|$account_home|g" "$staging/$name" > "$staging/$name.ready"
    install -m 644 "$staging/$name.ready" "/etc/systemd/system/.$name.new"
    mv -f "/etc/systemd/system/.$name.new" "/etc/systemd/system/$name"
done
display_changed=no
if [ "$display_installed" = yes ]; then
    drop=/etc/systemd/system/quota-desk-display.service.d/20-panel-isolation.conf
    if [ -f "$drop" ]; then cp -- "$drop" "$staging/previous-panel.conf"; fi
    /bin/sh "$staging/install_panel.sh" "$account" "$account_home"
    if ! cmp -s "$drop" "$staging/previous-panel.conf"; then display_changed=yes; fi
    for name in provider_catalog.py panel_feed.py device_settings.py receive.py display.py; do
        target=$(dirname "$display")/$name
        if ! cmp -s "$staging/$name" "$target"; then
            install -m 644 "$staging/$name" "$target.new"
            mv -f "$target.new" "$target"
            display_changed=yes
        fi
    done
    runuser -u "$account" -- /usr/bin/python3 -B "$dest/panel_feed.py" "$data"
    panel_pid=$(systemctl show -p MainPID --value quota-desk-display.service)
    if [ "$panel_pid" != 0 ] && [ "$(stat -c %u "/proc/$panel_pid" 2>/dev/null || :)" != "$(id -u quota-desk-panel)" ]; then
        display_changed=yes
    fi
fi
systemctl daemon-reload
if [ -x /usr/local/lib/quota-desk-agy/run-agy ]; then
    systemd-sysusers "$src/agy-user.conf"
    test "$(getent passwd quota-desk-agy | cut -d: -f5-)" = 'Quota Desk Antigravity:/nonexistent:/usr/sbin/nologin'
    test "$(id -Gn quota-desk-agy)" = quota-desk-agy
    test ! -L /var/lib/quota-desk-agy
    install -d -o quota-desk-agy -g quota-desk-agy -m 700 /var/lib/quota-desk-agy
    systemctl enable --now quota-desk-agy.socket
    systemctl try-restart quota-desk-agy.service
fi
if [ "$display_changed" = yes ]; then
    systemctl restart quota-desk-display.service
fi
systemctl enable --now quota-desk-claude-revoke.path
systemctl enable quota-desk-web.service quota-desk-collect.timer
systemctl restart quota-desk-web.service quota-desk-collect.timer

# Check the local HTTPS endpoint with the generated certificate, including its localhost SAN.
i=0
until curl --noproxy '*' --cacert "$data/tls.crt" --fail --silent --max-time 4 --output /dev/null https://localhost:8443/; do
    i=$((i + 1))
    if [ "$i" -ge 15 ]; then
        echo 'HTTPS 尚未就緒，請檢查 systemctl status quota-desk-web.service。' >&2
        exit 1
    fi
    sleep 1
done
systemctl is-active --quiet quota-desk-web.service
systemctl is-active --quiet quota-desk-collect.timer
printf '管理頁：https://%s.local:8443/\n' "$(hostname -s)"
openssl x509 -in "$data/tls.crt" -noout -sha256 -fingerprint
