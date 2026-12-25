#!/usr/bin/env bash
# Install or update the Eazy Invoice web version with one command, on a server with a terminal (aaPanel, cPanel, any VPS):
#
#   curl -fsSL https://raw.githubusercontent.com/eazymy/eazyinvoice/main/install-web.sh | bash -s -- /path/to/website/folder
#
# It downloads the latest release, checks it, and puts it in the folder. Running it again updates the program files.
# The data folder is never touched, and a folder that holds another website is refused.
set -euo pipefail

say() { printf '%s\n' "$*"; }
stop() { printf '\nSTOPPED / 已停止: %s\n' "$1" >&2; [ -n "${2:-}" ] && printf '%s\n' "$2" >&2; exit 1; }

main() {
  local dir="${1:-}" base="${EAZY_BASE_URL:-https://github.com/eazymy/eazyinvoice/releases/latest/download}"
  [ -n "$dir" ] || stop "No folder given." "没有写网站文件夹，例如 /www/wwwroot/invoice.example.com"
  [ -d "$dir" ] || stop "Folder not found: $dir" "找不到这个文件夹。请先在 aaPanel 的 Website → Add site 建好网站，再运行一次。"
  dir="$(cd "$dir" && pwd -P)"
  case "$dir" in /|/root|/home|/www|/www/wwwroot|/www/server*|/var|/var/www|/usr*|/etc*) stop "$dir is not a website folder." "这不是网站文件夹。" ;; esac
  [ -w "$dir" ] || stop "No permission to write in $dir" "没有写入权限，请用 root 登录再运行。"
  command -v curl >/dev/null || stop "curl is not installed." "服务器没有 curl。"
  command -v sha256sum >/dev/null || stop "sha256sum is not installed." "服务器没有 sha256sum。"

  # Only an empty website (as aaPanel / cPanel makes it) or an earlier Eazy Invoice is accepted
  local mode=install other
  if [ -f "$dir/app/setup-page.php" ] && grep -q "Eazy Invoice" "$dir/index.php" 2>/dev/null; then
    mode=update
  else
    other="$(find "$dir" -mindepth 1 -maxdepth 1 ! -name index.html ! -name 404.html ! -name 502.html ! -name favicon.ico ! -name .user.ini \
      ! -name .htaccess ! -name .well-known ! -name cgi-bin -printf '%f ' | head -c 200)"
    [ -z "$other" ] || stop "$dir is not empty: $other" "这个文件夹里有别的东西（可能是另一个网站），为了安全没有动任何文件。请用一个新的空网站。"
  fi

  WORK="$(mktemp -d)"
  trap 'rm -rf "$WORK"' EXIT
  say "Downloading Eazy Invoice / 正在下载..."
  curl -fsSL --retry 3 "$base/latest.json" -o "$WORK/latest.json" && curl -fsSL --retry 3 "$base/eazy-invoice-web.zip" -o "$WORK/web.zip" \
    || stop "Download failed. Nothing was changed." "下载失败，没有动任何文件。请检查服务器能不能连到 github.com，再试一次。"
  local want got
  want="$(tr -d ' \n' < "$WORK/latest.json" | sed -n 's/.*"web":{[^}]*"sha256":"\([0-9a-f]\{64\}\)".*/\1/p')"
  got="$(sha256sum "$WORK/web.zip" | cut -d' ' -f1)"
  [ -n "$want" ] && [ "$want" = "$got" ] || stop "The download failed the safety check. Nothing was changed." "下载的文件没有通过安全检查，没有动任何文件。请再试一次。"

  mkdir "$WORK/x"
  if command -v unzip >/dev/null; then unzip -q "$WORK/web.zip" -d "$WORK/x"
  elif command -v python3 >/dev/null; then python3 -I -m zipfile -e "$WORK/web.zip" "$WORK/x"
  else stop "unzip is not installed." "服务器没有 unzip。"; fi
  local src="$WORK/x/eazy-invoice"
  [ -f "$src/index.php" ] && [ ! -e "$src/data" ] || stop "The package is not complete. Nothing was changed." "安装包不完整，没有动任何文件。"

  # The website's user (aaPanel: www) must own the files, so the app can save data and update itself
  local owner
  owner="$(stat -c %U "$dir")"
  if [ "$(id -u)" = 0 ]; then
    if [ "$owner" = root ] || [ "$owner" = UNKNOWN ]; then
      for owner in www www-data nginx apache root; do id "$owner" >/dev/null 2>&1 && break; done
    fi
    chown -R "$owner:$(id -gn "$owner")" "$src"
    chown "$owner:$(id -gn "$owner")" "$dir"
  fi
  find "$src" -type d -exec chmod 755 {} + ; find "$src" -type f -exec chmod 644 {} +
  cp -a "$src/app" "$src/LICENSE" "$dir/"
  cp -a "$src/index.php" "$dir/"  # last: from here on visitors get the new version

  local ver php best=""
  ver="$(sed -n "s/.*'version'=>'\([0-9.]*\)'.*/\1/p" "$dir/app/data.php" | head -n1)"
  say ""
  if [ "$mode" = update ]; then
    say "Done: updated to Eazy Invoice $ver. Your data was not touched."
    say "完成：已更新到 Eazy Invoice $ver，资料没有动过。"
  else
    say "Done: Eazy Invoice $ver is in $dir"
    say "Now open the website in your browser and choose a password."
    say "完成：Eazy Invoice $ver 已装好。现在用浏览器打开网址，设一个密码。"
  fi
  if [ -d /www/server/php ]; then  # aaPanel: tell the user if no suitable PHP is installed
    for php in /www/server/php/*/bin/php; do
      [ -x "$php" ] && [ "$("$php" -n -r 'echo PHP_VERSION_ID;' 2>/dev/null || echo 0)" -ge 80100 ] && best="$php"
    done
    if [ -z "$best" ]; then
      say ""
      say "PHP 8.1 or newer is not installed yet: aaPanel → App Store → PHP 8.1+, then choose it in the website's settings."
      say "注意：服务器还没有 PHP 8.1 以上。请到 aaPanel → App Store 安装，再到网站设置选用。"
    fi
  fi
}

main "$@"
