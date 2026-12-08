# Changelog

Each version's notes are shown to users in the update dialog and on the GitHub release.
To release: raise `APP_VERSION` in `eazy_invoice.py`, add a section here with the same number, and push to `main`.

Write English first. Optionally add `### 中文` and/or `### Bahasa Melayu` parts under it: users see the notes in
their app language, and English when there is none for it.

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
