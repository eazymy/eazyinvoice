<?php defined('EZ_ROOT') || exit; ?>
<!doctype html>
<html lang="<?= $lang ?>"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title><?= esc($t['title']) ?></title>
<style>
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:28px 18px;background:#fff;color:#0f172a;font:15px/1.55 "Segoe UI",system-ui,-apple-system,"PingFang SC","Microsoft YaHei",sans-serif}
main{width:100%;max-width:440px}
.top{display:flex;align-items:center;justify-content:space-between;margin-bottom:30px}
.top svg{width:46px;height:46px;display:block}
.langs{display:flex;gap:2px;padding:3px;border-radius:10px;background:#f1f3f8}
.langs a{padding:6px 11px;border-radius:8px;color:#475569;text-decoration:none;font-size:13px}
.langs a.on{background:#fff;color:#035e57;font-weight:600;box-shadow:0 1px 2px rgba(15,23,42,.12)}
h1{margin:0 0 6px;font-size:27px;line-height:1.2;letter-spacing:-.02em}
.lead{margin:0 0 26px;color:#64748b}
label.l,.legend{display:block;margin:0 0 7px;font-weight:600;font-size:13.5px}
.in{width:100%;height:48px;padding:0 14px;border:1px solid #d5dae5;border-radius:12px;font:inherit;font-size:16px;background:#fff;color:inherit}
.in:focus{outline:0;border-color:#035e57;box-shadow:0 0 0 4px rgba(3,94,87,.12)}
.pw{position:relative}.pw .in{padding-right:84px}
.pw button{position:absolute;right:6px;top:6px;height:36px;padding:0 12px;border:0;border-radius:8px;background:none;color:#035e57;font:inherit;font-size:13.5px;font-weight:600;cursor:pointer}
.hint{margin:7px 0 0;color:#64748b;font-size:13px}
fieldset{border:0;margin:26px 0 0;padding:0}
.opt{display:flex;gap:12px;align-items:flex-start;padding:13px 14px;border:1px solid #e2e6ef;border-radius:12px;cursor:pointer;margin-bottom:8px}
.opt:has(:checked){border-color:#035e57;background:#f3f9f8}
.opt:has(:disabled){opacity:.5;cursor:not-allowed}
.opt input{accent-color:#035e57;width:18px;height:18px;margin:2px 0 0;flex-shrink:0}
.legend{padding:0}.opt b{display:block;font-size:14.5px;color:#0f172a}.opt span{color:#64748b;font-size:13px}
.opt em{font-style:normal;font-size:11.5px;font-weight:600;color:#035e57;background:#dff1ee;border-radius:6px;padding:2px 7px;margin-left:6px}
.my{display:none;grid-template-columns:1fr 1fr;gap:14px;padding:14px 2px 0}
form:has([value=mysql]:checked) .my{display:grid}
.my .w{grid-column:1/-1}.my .in{height:44px}
.go{width:100%;height:50px;margin-top:22px;border:0;border-radius:12px;background:#035e57;color:#fff;font:inherit;font-weight:600;cursor:pointer;display:grid;place-items:center;text-decoration:none}
.go:hover{background:#024c46}.go:disabled{opacity:.6}
.msg{padding:12px 14px;border-radius:12px;margin:0 0 20px;font-size:14px;overflow-wrap:anywhere}
.err{background:#fdecf0;color:#9f1239}.warn{background:#fdf3e2;color:#8a4b07}
.msg ul{margin:6px 0 0;padding-left:18px}.msg li+li{margin-top:4px}
@media(max-width:480px){body{place-items:start center}.my{grid-template-columns:1fr}}
</style></head><body><main>
<div class="top"><?= EZ['logo'] ?><nav class="langs"><?php foreach (['en' => 'EN', 'ms' => 'BM', 'zh' => '中文'] as $k => $n): ?><a href="?lang=<?= $k ?>"<?= $k === $lang ? ' class="on"' : '' ?>><?= $n ?></a><?php endforeach ?></nav></div>
<h1><?= esc($t['title']) ?></h1>
<p class="lead"><?= esc($t['lead']) ?></p>
<?php if ($problems): ?>
<div class="msg err"><b><?= esc($t['fix']) ?></b><ul><?php foreach ($problems as $p): ?><li><?= esc($p) ?></li><?php endforeach ?></ul></div>
<a class="go" href="?lang=<?= $lang ?>"><?= esc($t['again']) ?></a>
<?php else: ?>
<?php if ($error): ?><div class="msg err" role="alert"><?= esc($error) ?></div><?php endif ?>
<?php if (!is_https() && !in_array($_SERVER['REMOTE_ADDR'] ?? '', ['127.0.0.1', '::1'], true)): ?><div class="msg warn"><?= esc($t['http']) ?></div><?php endif ?>
<form method="post" action="?">
<input type="hidden" name="lang" value="<?= $lang ?>"><input type="hidden" name="tz" id="tz">
<label class="l" for="un"><?= esc($t['un']) ?></label>
<input class="in" id="un" name="username" value="<?= $v('username', 'admin') ?>" maxlength="60" required autocomplete="username" autocapitalize="off" spellcheck="false">
<p class="hint" style="margin-bottom:20px"><?= esc($t['un_hint']) ?></p>
<label class="l" for="pw"><?= esc($t['pw']) ?></label>
<div class="pw"><input class="in" type="password" id="pw" name="password" minlength="<?= MIN_PASSWORD ?>" required autocomplete="new-password" autofocus><button type="button" id="sh"><?= esc($t['show']) ?></button></div>
<p class="hint"><?= esc($t['pw_hint']) ?></p>
<fieldset><legend class="legend"><?= esc($t['adv']) ?></legend>
<label class="opt"><input type="radio" name="driver" value="sqlite"<?= $noSqlite ? ' disabled' : '' ?><?= $isMysql ? '' : ' checked' ?>><span><b><?= esc($t['sqlite']) ?> <em><?= esc($t['rec']) ?></em></b><?= esc($t['sqlite_d']) ?></span></label>
<label class="opt"><input type="radio" name="driver" value="mysql"<?= $noMysql ? ' disabled' : '' ?><?= $isMysql ? ' checked' : '' ?>><span><b><?= esc($t['mysql']) ?></b><?= esc($t['mysql_d']) ?></span></label>
<div class="my">
<p class="hint w" style="margin:0"><?= esc($t['db_hint']) ?></p>
<div class="w"><label class="l" for="d1"><?= esc($t['name']) ?></label><input class="in" id="d1" name="name" value="<?= $v('name') ?>" autocomplete="off"></div>
<div><label class="l" for="d2"><?= esc($t['user']) ?></label><input class="in" id="d2" name="user" value="<?= $v('user') ?>" autocomplete="off"></div>
<div><label class="l" for="d3"><?= esc($t['pass']) ?></label><input class="in" id="d3" type="password" name="pass" autocomplete="off"></div>
<div><label class="l" for="d4"><?= esc($t['host']) ?></label><input class="in" id="d4" name="host" value="<?= $v('host', 'localhost') ?>"></div>
<div><label class="l" for="d5"><?= esc($t['prefix']) ?></label><input class="in" id="d5" name="prefix" value="<?= $v('prefix', 'ez_') ?>"></div>
</div></fieldset>
<button class="go" id="go"><?= esc($t['go']) ?></button>
</form>
<script>
try{document.getElementById('tz').value=Intl.DateTimeFormat().resolvedOptions().timeZone||''}catch(e){}
const p=document.getElementById('pw'),s=document.getElementById('sh');
s.onclick=()=>{const h=p.type==='password';p.type=h?'text':'password';s.textContent=h?<?= json_encode($t['hide']) ?>:<?= json_encode($t['show']) ?>};
document.querySelector('form').onsubmit=()=>{const g=document.getElementById('go');g.disabled=true;g.textContent=<?= json_encode($t['wait']) ?>};
</script>
<?php endif ?>
</main></body></html>
