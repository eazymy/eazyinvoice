# Changelog

Each version's notes are shown to users in the update dialog and on the GitHub release.
To release: raise `APP_VERSION` in `eazy_invoice.py`, add a section here with the same number, and push to `main`.

Write English first. Optionally add `### 中文` and/or `### Bahasa Melayu` parts under it: users see the notes in
their app language, and English when there is none for it.

## 2.7.0

- **Automatic reminders.** Customers who have not paid get a friendly e-mail with the invoice attached: before the due date, on the day, and when it is overdue. You choose the days. They are off until you turn them on in Settings, nothing is sent about reminder dates that have already passed, and they stop when you record the payment. You can switch them off for a single invoice.
- **Recurring invoices.** For rent, monthly fees and maintenance: set it up once and the invoice is made on its date, as a draft or sent by e-mail right away. "Repeat this invoice" in the menu of an invoice fills everything in. Write {month} and every invoice names its own month.
- **Online invoice page (web version).** Send a link in any chat: the customer sees the invoice on the phone, downloads the PDF and copies your payment details. You can see when it was opened. The link can be replaced, or switched off in Settings.
- On your own server, Settings shows one command that keeps reminders and recurring invoices on time, even when nobody opens the site. In the Windows app they run while the app is open.
- If an automatic e-mail cannot be sent, the dashboard tells you.

### 中文

- **自动催款。** 客户还没付款，系统会自动发一封礼貌的提醒电邮，并附上发票：到期前、到期当天、逾期后，天数由您决定。默认是关闭的，到设置里开启才会发；已经过去的提醒日期不会补发，登记收款后就自动停止。也可以只关掉某一张发票的提醒。
- **定期发票。** 适合租金、月费和保养费：设置一次，到日子就自动开票，可以先存草稿，也可以直接用电邮发出。在发票菜单里点「设为定期发票」就会自动填好内容。写上 {month}，每张发票会自动填当月。
- **在线发票页面（网页版）。** 把链接发到任何聊天软件，客户用手机就能看发票、下载 PDF、复制您的收款资料，您也看得到客户几时打开过。链接可以更换，也可以在设置里关闭。
- 用自己的服务器时，设置里有一条命令，运行一次之后，没人打开网站也会准时催款和开票。Windows 版要在程序打开时才会运行。
- 自动电邮发不出去时，首页会提醒您。

### Bahasa Melayu

- **Peringatan automatik.** Pelanggan yang belum membayar menerima e-mel mesra dengan invois dilampirkan: sebelum tarikh akhir, pada harinya, dan apabila lewat. Anda pilih bilangan hari. Ia dimatikan sehingga anda menghidupkannya di Tetapan, tarikh peringatan yang sudah lepas tidak dihantar, dan ia berhenti apabila anda merekod bayaran. Anda boleh mematikannya untuk satu invois sahaja.
- **Invois berulang.** Untuk sewa, yuran bulanan dan penyelenggaraan: tetapkan sekali dan invois dibuat pada tarikhnya, sebagai draf atau terus dihantar melalui e-mel. "Ulang invois ini" dalam menu invois mengisi semuanya. Tulis {month} dan setiap invois menyebut bulannya sendiri.
- **Halaman invois dalam talian (versi web).** Hantar pautan dalam mana-mana sembang: pelanggan melihat invois di telefon, memuat turun PDF dan menyalin butiran bayaran anda. Anda boleh lihat bila ia dibuka. Pautan boleh diganti, atau dimatikan di Tetapan.
- Pada pelayan sendiri, Tetapan menunjukkan satu arahan supaya peringatan dan invois berulang berjalan tepat pada masanya walaupun tiada sesiapa membuka laman. Dalam aplikasi Windows, ia berjalan semasa aplikasi dibuka.
- Jika e-mel automatik tidak dapat dihantar, papan pemuka akan memberitahu anda.

## 2.6.0

- Connecting your e-mail is now a few clicks: choose Zoho Mail, Gmail, Microsoft 365, Yahoo, iCloud, Hostinger, Titan or your own hosting, paste the password, and press Connect. The right mail server is found for you, a test e-mail is sent, and nothing is saved unless it works.
- For Zoho, Gmail, Yahoo and iCloud there is a button to the page where the app password is made.
- When connecting fails, the message says why: wrong password, blocked port, or sending switched off by Microsoft.
- An e-mail that was sent is no longer reported as failed when the mail server ends the connection in an unusual way (Windows app).

### 中文

- 连接邮箱现在只要点几下：选择 Zoho Mail、Gmail、Microsoft 365、Yahoo、iCloud、Hostinger、Titan 或自己的主机邮箱，粘贴密码，再点「连接」。系统会自动找到正确的服务器，并发一封测试电邮，成功了才会保存。
- Zoho、Gmail、Yahoo 和 iCloud 都有按钮，可以直接打开生成应用专用密码的页面。
- 连接失败时会说明原因：密码不对、端口被封锁，或 Microsoft 关闭了发信功能。
- 有些邮件服务器结束连接的方式比较特别，电邮明明已经发出却显示失败，这个问题修好了（Windows 版）。

### Bahasa Melayu

- Menyambung e-mel kini hanya beberapa klik: pilih Zoho Mail, Gmail, Microsoft 365, Yahoo, iCloud, Hostinger, Titan atau hosting sendiri, tampal kata laluan, dan tekan Sambung. Pelayan mel yang betul dicari untuk anda, e-mel ujian dihantar, dan tiada apa disimpan jika tidak berjaya.
- Untuk Zoho, Gmail, Yahoo dan iCloud ada butang ke halaman untuk mencipta kata laluan aplikasi.
- Apabila sambungan gagal, sebabnya dinyatakan: kata laluan salah, port disekat, atau penghantaran dimatikan oleh Microsoft.
- E-mel yang sudah dihantar tidak lagi dilaporkan gagal apabila pelayan mel menamatkan sambungan dengan cara luar biasa (aplikasi Windows).

## 2.5.2

- Long lists now come in pages of 25: invoices, quotations, customers, items and the invoices in a report. You can jump to any page, and going back from an invoice returns to the same page, filter and search.
- On a phone the page can no longer be zoomed by accident, which pushed the bottom bar partly off the screen. To look at an invoice up close, open its PDF.
- The bottom bar leaves room for the phone's own gesture bar.
- A customer name without spaces, such as an e-mail address, no longer makes the invoice page wider than the phone.

### 中文

- 长列表现在分页显示，每页 25 条：发票、报价单、客户、商品，还有报表里的发票。可以直接跳到任何一页；从发票返回时，会回到原来的页数、分类和搜索。
- 手机上不会再不小心放大页面，之前放大会把底部导航推出屏幕一截。想看清楚发票细节，可以打开 PDF。
- 底部导航会避开手机自己的手势条。
- 客户名是一长串没有空格的字（例如 e-mail）时，发票页不会再比手机屏幕宽。

### Bahasa Melayu

- Senarai panjang kini dibahagi kepada halaman, 25 setiap halaman: invois, sebut harga, pelanggan, item dan invois dalam laporan. Anda boleh terus ke mana-mana halaman, dan apabila kembali dari invois, anda berada di halaman, tapisan dan carian yang sama.
- Di telefon, halaman tidak lagi boleh dizum secara tidak sengaja, yang sebelum ini menolak bar bawah keluar dari skrin. Untuk melihat invois dengan lebih dekat, buka PDFnya.
- Bar bawah memberi ruang untuk bar gerak isyarat telefon.
- Nama pelanggan tanpa ruang, seperti alamat e-mel, tidak lagi menjadikan halaman invois lebih lebar daripada telefon.

## 2.5.1

- The web version now fits a phone. The main pages are in a bar at the bottom, and "More" opens the rest, including switching company, logging out and checking for updates, which could not be reached on a phone before.
- Invoices, quotations, customers and items show as cards on a phone, so there is no sideways scrolling. The invoice editor, reports, windows and menus no longer run off the screen.
- On a computer, a very long customer name no longer pushes the status out of the invoice list.
- A new version now pops up within minutes of opening the app, not up to 6 hours later.
- Two lines in the reports that were still in English are now translated.

### 中文

- 网页版现在适合手机使用。主要页面放在底部，其余的在"更多"里，包括之前手机上找不到的切换公司、登出和检查更新。
- 发票、报价单、客户和商品在手机上改成卡片显示，不用左右滑。开发票、报表、弹窗和菜单不会再超出屏幕。
- 电脑上，客户名字很长时，发票列表的状态栏不会再被挤出去。
- 有新版本时，打开后几分钟内就会弹窗提醒，不用再等最多 6 小时。
- 报表里两句还是英文的文字已翻译。

### Bahasa Melayu

- Versi web kini sesuai untuk telefon. Halaman utama ada di bar bawah, dan "Lagi" membuka yang lain, termasuk tukar syarikat, log keluar dan semak kemas kini yang sebelum ini tidak dapat dicapai di telefon.
- Invois, sebut harga, pelanggan dan item dipaparkan sebagai kad di telefon, tanpa perlu tatal ke sisi. Borang invois, laporan, tetingkap dan menu tidak lagi terkeluar dari skrin.
- Di komputer, nama pelanggan yang sangat panjang tidak lagi menolak status keluar dari senarai invois.
- Versi baharu kini dipaparkan dalam beberapa minit selepas aplikasi dibuka, bukan sehingga 6 jam kemudian.
- Dua baris dalam laporan yang masih dalam bahasa Inggeris telah diterjemahkan.

## 2.5.0

- New in the web version: **import from Crater**. Customers, items, invoices, payments and estimates come over with the same numbers and the same totals. Crater is only read, nothing in it changes. (Settings → Data & export, needs Crater 5 or 6)
- The web version now asks for a username and a password. On a site that is already installed the username is `admin` until you change it in Settings; your password stays the same.
- New: install or update the web version with one command in your server's terminal.

### 中文

- 网页版新增**从 Crater 导入**：客户、产品、发票、收款和报价单全部搬过来，号码和总额都不变。只读取 Crater，不会改动里面的资料。（设置 → 资料与导出，需要 Crater 第 5 或第 6 版）
- 网页版登录改成**用户名 + 密码**。已经装好的网站，用户名是 `admin`，密码不变，可以在设置里更改。
- 新增：在服务器 Terminal 用一条命令就能安装或更新网页版。

### Bahasa Melayu

- Baharu dalam versi web: **import dari Crater**. Pelanggan, item, invois, bayaran dan sebut harga dibawa masuk dengan nombor dan jumlah yang sama. Crater hanya dibaca, tiada apa-apa di dalamnya berubah. (Tetapan → Data & eksport, perlu Crater 5 atau 6)
- Versi web kini meminta nama pengguna dan kata laluan. Untuk laman yang sudah dipasang, nama pengguna ialah `admin` sehingga anda menukarnya di Tetapan; kata laluan kekal sama.
- Baharu: pasang atau kemas kini versi web dengan satu arahan di terminal pelayan anda.

## 2.4.0

- New: **web version**. Upload it to your own website (cPanel, aaPanel or any hosting with PHP 8.1+), open the page and choose a password. No commands and no database to create. Works on your phone too.
- The web version keeps its data in SQLite, or in MySQL / MariaDB if you prefer.
- Backups move both ways between the Windows app and the web version.
- `INV-1` and `inv-1` now count as the same number, so an invoice or quotation number cannot be used twice by accident.

### 中文

- 新增**网页版**：上传到自己的网站（cPanel、aaPanel 或任何支持 PHP 8.1 以上的主机），打开网址设一个密码就能用。不用打命令，不用建数据库，手机也能开发票。
- 网页版默认用 SQLite，也可以选择 MySQL / MariaDB。
- Windows 版和网页版的备份可以互相恢复。
- `INV-1` 和 `inv-1` 现在当成同一个号码，发票和报价单不会不小心重复编号。

### Bahasa Melayu

- Baharu: **versi web**. Muat naik ke laman web anda sendiri (cPanel, aaPanel atau mana-mana hosting dengan PHP 8.1+), buka halaman dan pilih kata laluan. Tiada arahan, tiada pangkalan data perlu dicipta. Boleh digunakan di telefon juga.
- Versi web menyimpan data dalam SQLite, atau MySQL / MariaDB jika anda mahu.
- Sandaran boleh dipindahkan antara aplikasi Windows dan versi web.
- `INV-1` dan `inv-1` kini dikira nombor yang sama, jadi nombor invois atau sebut harga tidak akan berulang secara tidak sengaja.

## 2.3.2

- Three invoice styles: Classic, Minimal and Bold. Pick one when you set up, or any time in Settings → Appearance.
  Invoices, quotations, receipts, delivery orders and statements all follow it
- First-time set-up now asks for your address, phone and e-mail (optional), plus the style and colour, with a live preview
- The set-up screen now fills the whole window

### 中文

- 新增三种单据风格：经典、简约、醒目。首次设置时可以选，之后也能在"设置 → 外观"里换。发票、报价单、收据、送货单和对账单都会跟着变
- 首次设置会直接填写地址、电话和电邮（可不填），还能选风格和颜色，旁边有实时预览
- 首次设置画面改为占满整个窗口

## 2.3.1

- Fixed: Export to Excel (CSV) in Settings showed "is not a valid file filter" and saved nothing

### 中文

- 修正：在设置里"导出到 Excel（CSV）"时出现 "is not a valid file filter"，文件没有保存

## 2.3.0

- Quotations: send a price before the work (QT-0001…). When the customer agrees, "Convert to invoice" copies it
  into a new draft invoice in one click. Each quotation shows its status: waiting for reply, accepted, declined,
  expired or invoiced
- "To do today" on the dashboard: overdue invoices, invoices due in the next 3 days, quotations about to expire and
  drafts not sent yet, each with a Remind / Follow up / Send button
- Statement of account: from Customers, send a customer one PDF with all their unpaid invoices and the total owed
- Sending is now by e-mail only (the WhatsApp option is removed: WhatsApp cannot attach the PDF by itself). Set up
  e-mail in Settings to send with the PDF attached automatically
- Feedback button (bottom-left): report a problem or suggest an idea, by e-mail to support@eazy.my or on GitHub. Only your message and the app version are sent
- Under the logo it now says "Made by eazy.my": click it to e-mail support@eazy.my
- Fixed: the bottom-left version line now fits on one line; the table headings on the invoice preview line up

### 中文

- 报价单：开工前先把价格发给客户（QT-0001…）。客户同意后，点"转成发票"，一键生成草稿发票。每张报价单都显示状态：等待回复、已接受、已拒绝、已过期、已开发票
- 首页新增"今天要做的事"：逾期的发票、3 天内到期的发票、快过期的报价单、还没发送的草稿，每一项都有"提醒 / 跟进 / 发送"按钮
- 客户对账单：在"客户"页面，把某位客户所有未付的发票和总欠款整理成一张 PDF 发给他
- 发送改为只用电邮（拿掉了 WhatsApp：WhatsApp 无法自动附上 PDF）。在设置里设好电邮，发送时会自动附上 PDF
- 左下角新增"意见反馈"：用电邮（support@eazy.my）或 GitHub 报告问题、提建议。只会发送你写的内容和软件版本
- Logo 下面改成"Made by eazy.my"，点一下就能发电邮到 support@eazy.my
- 修正：左下角的版本信息一行就能显示完；发票预览的表头对齐了

## 2.2.0

- Every company now has a Delete button (Settings > Companies), including the one you are using and your only one
- Reset Eazy Invoice (Settings): start again like a new install. Nothing is erased: on the set-up screen the app
  finds the earlier data and offers to bring each company back
- Add a desktop shortcut after setting up, or for any company in Settings > Companies. A company's shortcut opens
  that company directly
- Fixed: an error message when adding a company from the Settings page
- Fixed: after updating from this version on, Windows no longer shows "Failed to remove temporary directory"

### 中文

- 每家公司都有"删除"按钮（设置 → 公司），包括正在使用的公司和唯一的一家公司
- 重置 Eazy Invoice（设置）：像刚安装时一样重新开始。资料不会被删掉，设置页面会找到以前的资料，并询问要不要导入回来
- 完成设置后可以在桌面添加快捷方式，也可以在"设置 → 公司"为任何一家公司添加。公司的快捷方式会直接打开那家公司
- 修正：在设置页面添加公司时出现的错误提示
- 修正：从这个版本以后的更新，Windows 不会再弹出 "Failed to remove temporary directory"

## 2.1.0

- Several companies in one app: switch from the bottom-left corner. Each company has its own invoices, customers,
  numbering, settings and password
- Add a company, or delete one (confirm, then type its name). A deleted company's data is kept in the
  deleted-companies folder
- "Check for updates" is now in the bottom-left corner
- Fixed: after an update, Windows could show "Failed to remove temporary directory" (from this version on)

### 中文

- 一个软件可以管理多家公司：在左下角切换。每家公司有自己的发票、客户、编号、设置和密码
- 可以添加公司，也可以删除公司（先确认，再输入公司名称）。删除的公司资料会保留在 deleted-companies 文件夹
- "检查更新"移到了左下角，更容易找到
- 修正：更新后 Windows 可能弹出 "Failed to remove temporary directory" 的提示（从这个版本以后不会再出现）

## 2.0.1

- New app icon and logo
- When a new version is out, the update window now pops up by itself: one click and the app updates and restarts
- Keeps checking for updates while the app stays open in the tray

### 中文

- 全新的软件图标和 LOGO
- 有新版本时会自动弹出更新窗口，点一下就会自己更新并重新打开
- 软件缩在托盘里时，也会定时检查有没有新版本

## 2.0.0

First open-source release of Eazy Invoice — simple invoicing for Malaysian small businesses.

- English, Bahasa Melayu and 中文 (app and documents)
- Invoices, automatic receipts and delivery orders
- Send by WhatsApp or e-mail; reminders for overdue invoices
- SST, DuitNow and LHDN e-Invoice preparation
- Get-started checklist for new users
- Export to Excel (CSV), daily automatic backup
- Native window that stays in the tray; updates install themselves
- Tommy Invoice data is moved over automatically
