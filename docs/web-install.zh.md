# 网页版安装说明

[English](web-install.md)

需要：一个支持 **PHP 8.1 以上** 的网站主机。不用建数据库，不用打命令，大约 5 分钟。

先下载 [eazy-invoice-web.zip](https://github.com/eazymy/eazyinvoice/releases/latest)。

## 有服务器 Terminal：一条命令

1. 先在 aaPanel 的 **Website → Add site** 建一个空网站（PHP 选 8.1 以上，数据库选不创建），并装好 **SSL**。
2. 在 aaPanel 的 **Terminal** 贴上这条命令，把最后的文件夹换成你的网站文件夹：

```bash
curl -fsSL https://raw.githubusercontent.com/eazymy/eazyinvoice/main/install-web.sh | bash -s -- /www/wwwroot/你的域名
```

3. 浏览器打开你的域名，设用户名和密码，填公司资料，完成。

以后再运行同一条命令就是更新，资料不会动。文件夹里如果已经有别的网站，它会停下来，不会覆盖。

没有 Terminal 的话，照下面的方法上传就好。

## cPanel

1. 打开 **File Manager**，进入 `public_html`（或你的子域名文件夹）。
2. 点 **Upload** 上传 zip，回到文件夹，右键 zip → **Extract**。
3. 会多出一个 `eazy-invoice` 文件夹，可以改名，例如 `invoice`。
4. 浏览器打开 `https://你的网站/invoice/`，设用户名和密码，填公司资料，完成。

如果页面说 PHP 太旧：cPanel → **MultiPHP Manager** 或 **Select PHP Version**，选 8.1 以上。

## aaPanel

1. **Website → Add site**：填域名，PHP 选 8.1 以上，数据库选不创建。
2. 点网站的文件夹路径，**Upload** 上传 zip，然后右键 **Unzip**。
3. 打开 `eazy-invoice` 文件夹，全选里面的文件，**Cut**，回到网站文件夹 **Paste**。原本的 `index.html` 可以删掉。
4. 网站设置 → **SSL**，装好证书。
5. 浏览器打开你的域名，设用户名和密码，填公司资料，完成。

如果页面说文件夹不能写入：在文件管理器选中网站文件夹 → **Permission**，权限 `755`，所有者 `www`，勾选包含子文件夹。

多一层保护（可以不做）：网站设置 → **Config**，在 `server { … }` 里最后一个 `}` 前面加一行：

```nginx
location ^~ /data/ { deny all; }
```

装在子文件夹的话，改成 `/子文件夹/data/`。不加也安全：资料放在随机名字的文件夹里，外人猜不到。

## 数据库要选哪个？

**简单（SQLite）** 适合绝大多数人，什么都不用填。想用 MySQL / MariaDB，先在主机后台建一个空的数据库和用户，再把资料填到安装页面。

## 从 Crater 搬过来

需要 Crater 第 5 或第 6 版，而且两边装在同一台主机（或 Eazy Invoice 连得到 Crater 的数据库）。

1. 打开 Crater 文件夹里的 `.env` 文件，复制全部内容。
2. 在 Eazy Invoice 的 **设置 → 资料与导出 → 从 Crater 导入…** 贴上，按 **检查**。
3. 看一看找到的发票数量和总额，没问题就按 **全部导入**。

- 客户、产品、发票、收款、报价单都会过来，号码和总额不变，下一张发票接着原来的号码。
- 只读取 Crater，不会改动里面的资料。可以先试，正式换的那天再导入一次：每次导入都会加成新的公司，旧的可以在设置里删除。
- Crater 里用了几种货币，就会分成几家公司，因为 Eazy Invoice 一家公司用一种货币。
- 不会过来的：Logo、支出记录、定期发票的设定。定期发票请到“定期发票”重新设置。

## 以后的事

- **更新**：左下角“检查更新”，点一下就好，更新前会自动备份。也可以下载新的 zip 解压覆盖，你的资料在 `data` 文件夹，不在 zip 里，不会被盖掉。
- **准时催款和开定期发票**：设置 → 自动催款里有一条命令，复制到服务器 Terminal 运行一次就好（也可以在主机面板加计划任务，每 15 分钟访问一次页面上的网址）。没设的话，要等有人打开网站才会运行。
- **备份**：设置 → 资料与导出 → 下载备份。每家公司各下载一次。服务器每天也会自动存一份，保留最近 14 天。
- **忘记用户名或密码**：用文件管理器在 `data` 文件夹新建一个空文件 `reset-password.txt`，一小时内刷新登录页，就会显示用户名，也能设新密码。
- **从 Windows 版搬过来**：Windows 版下载备份，网页版在设置里恢复。反过来也可以。
- **不要删除 `data` 文件夹**，所有发票都在里面。
