<p align="center"><img src="eazy-invoice-logo.png" width="96" alt="Eazy Invoice logo"></p>

<h1 align="center">Eazy Invoice</h1>

<p align="center"><b>Simple invoicing for small businesses. 🇲🇾 Made for Malaysia.</b><br>
English · Bahasa Melayu · 中文 &nbsp;|&nbsp; Free &amp; open source (MIT) &nbsp;|&nbsp; Works offline, no account needed</p>

---

Most invoicing apps are built for accountants. Eazy Invoice is built for the shop owner, the freelancer and the
small trading company who just need to bill a customer and get paid. A new user only types a business name and is
making the first invoice a minute later. A short checklist on the dashboard shows what to do next.

## Made for Malaysia

- **RM, SST and local formats** by default (RM 1,234.56, `012-345 6789` phone numbers)
- **DuitNow / bank details** printed on every invoice and added to every message
- **LHDN e-Invoice preparation.** An optional switch adds the fields MyInvois asks for (TIN, BRN / MyKad, SST no.,
  MSIC, classification codes) and shows a checklist of what is still missing. *Eazy Invoice does not submit to MyInvois.*
- **Three languages.** The app screens and your documents each have their own language setting, so you can use the
  app in 中文 and send English invoices

## Features

| | |
|---|---|
| **Invoices** | Discounts, SST/tax, payment terms, notes, duplicate, void, PAID stamp |
| **Quotations** | QT-0001…, sent as a PDF like invoices. "Convert to invoice" turns an accepted quotation into a draft invoice |
| **Receipts** | Created automatically for every payment (RCT-0001…), ready to send as a PDF |
| **Delivery orders** | One click from any invoice: no prices, with signature boxes |
| **Send** | By e-mail: sent directly with the PDF attached, or through your e-mail app |
| **To do today** | Dashboard list of overdue and due-soon invoices, expiring quotations and unsent drafts, with one-click reminders |
| **Statements** | One PDF per customer with all their unpaid invoices and the total owed |
| **Reminders** | Overdue and part-paid invoices get a polite reminder message instead |
| **Automatic reminders** | Off until you turn them on: an e-mail with the invoice before, on and after the due date. They stop when the payment is recorded |
| **Recurring invoices** | Rent, monthly fees, maintenance: made on their date, as a draft or sent by e-mail right away |
| **Online invoice page** | Web version: a private link where the customer sees the invoice on the phone, downloads the PDF and copies your payment details |
| **Dashboard & reports** | Outstanding, overdue, received, top customers and items, payments by method |
| **Export** | Invoices, invoice lines, payments and customers to Excel (CSV) |
| **Several companies** | Switch from the bottom-left corner. Each company has its own invoices, customers, numbering, settings and password |
| **Safe data** | One SQLite file per company in your user folder, a daily automatic backup, plus backup and restore |
| **Updates** | Checks GitHub for new versions; installs and restarts by itself (data is backed up first) |
| **Feedback** | Bottom-left button: opens a pre-filled GitHub issue (or e-mail to support@eazy.my, set in `FEEDBACK_EMAIL`) |
| **Privacy** | Runs only on your computer. Optional password lock |
| **Tray** | Closing the window keeps it ready next to the clock; right-click → Quit |

## Two ways to use it

| | Windows app | Web version |
|---|---|---|
| **For** | One computer | Phone, tablet and any computer, from your own website |
| **Needs** | Windows 10/11 | Any hosting with PHP 8.1+ (cPanel, aaPanel, …) |
| **Install** | Download, double-click | Upload a zip, open the page, choose a password. No commands |
| **Data** | On your computer | On your own hosting (SQLite, or MySQL / MariaDB) |

Both have the same screens and features, and a backup made in one can be restored in the other.

**Web version:** download `eazy-invoice-web.zip` from the [latest release](https://github.com/eazymy/eazyinvoice/releases/latest)
(or use one command on your own server)
and follow the [installation guide](docs/web-install.md) ([中文安装说明](docs/web-install.zh.md)).

## Get started with the Windows app

**Windows:** download `Eazy-Invoice.exe` from the [latest release](https://github.com/eazymy/eazyinvoice/releases/latest) and double-click it.

**From source (any OS):**

```bash
pip install fpdf2 pillow pywebview pystray   # all optional: PDFs, native window, tray icon
python eazy_invoice.py
```

The app opens in its own window (pywebview + Microsoft Edge WebView2, built into Windows 10/11). Closing the window
keeps it running in the system tray next to the clock; right-click the tray icon and choose **Quit** to close it
(this can be switched off in Settings). Without pywebview it opens in the browser instead, at `http://127.0.0.1:8765`.
Your data is saved in `%APPDATA%\EazyInvoice` (Windows) or `~/.eazy-invoice`. Moving or replacing the app never touches it.
The first company is `eazy_invoice.db` there; companies added later are in `companies\<id>\`. Deleting a company
(confirm, then type its name, plus its password if it has one) moves its files to `deleted-companies\`; nothing is erased.
**Settings > Reset Eazy Invoice** (confirm, then type RESET) moves every company there and starts like a new install;
the set-up screen then lists that data and can bring each company back. On Windows, a desktop shortcut can be added
for each company (it starts the app with `--company <id>`).

Options: `--port 8799` · `--data-dir <folder>` (or `EAZY_DATA_DIR`) · `--browser` (use the browser instead of the window) · `--no-browser` (server only)

> Coming from **Tommy Invoice**? Your data is copied over automatically the first time Eazy Invoice starts.

## Building the web version

```bash
python build-tools/build_web.py    # makes dist/eazy-invoice-web.zip
python build-tools/test_web.py     # sends the same requests to the desktop app and the web version and compares the answers
```

The PHP side is in `web/`. The screens, translations, document texts and table layout come from `eazy_invoice.py`, so they are
written once. A change to a rule or calculation has to be made in both; the test shows where the two differ.

## Building the Windows app

```powershell
python -m pip install pyinstaller pillow fpdf2 pywebview pystray
powershell -ExecutionPolicy Bypass -File build-tools\build.ps1
```

The result is `dist\Eazy Invoice.exe`, a single file.

## Releasing an update

Releases are built by GitHub Actions (`.github/workflows/release.yml`) on a Windows machine, so nothing has to be
built locally. Every push to `main` also builds the app and opens it once as a check; the exe is attached to the
workflow run as an artifact.

1. Raise `APP_VERSION` at the top of `eazy_invoice.py` (for example `2.0.1`).
2. Add a `## 2.0.1` section to `CHANGELOG.md`. It becomes the "What's new" text users see in the update dialog.
   Write it in English; a `### 中文` and/or `### Bahasa Melayu` part under it is shown to users of that language.
3. Push to `main`. The workflow sees that `v2.0.1` has no release yet, builds `Eazy-Invoice.exe`, checks it,
   writes `latest.json` (version, download link, SHA-256) and publishes the release with the tag `v2.0.1`.

(Pushing a `v2.0.1` tag works too; the tag message is then used as the notes.)

Every installed copy checks `releases/latest/download/latest.json`. When it finds a newer version it offers to update,
downloads the new exe, verifies the SHA-256, backs up the data, swaps the file and restarts.

To release by hand instead: run `build.ps1`, then `python build-tools\make_release.py "notes"`, and upload
`dist\release\Eazy-Invoice.exe` and `dist\release\latest.json` to a release tagged `vX.Y.Z`.

Forks: change `UPDATE_REPO` in `eazy_invoice.py`, or set `EAZY_UPDATE_URL` to your own `latest.json`
(set it to an empty value to turn updates off).

## Translations

All screen text is written in English inside `eazy_invoice.py`. Malay and Chinese come from the tables at the end of
the script (`TR.ms`, `TR.zh`, plus patterns for text with numbers). Document wording is in `DOC_TEXT`, and messages to
customers are in `SHARE_TEXT`. Improvements from native speakers are very welcome.

## Project layout

```
eazy_invoice.py            the whole app (server, PDFs, interface), Python standard library + fpdf2 + pywebview
.github/workflows/         Windows build check on every push; publishes a release when APP_VERSION is new
CHANGELOG.md               release notes, one section per version
eazy-invoice-logo.svg/png  logo
build-tools/               icon, version file, PyInstaller build, release script
```

## License

[MIT](LICENSE). Free to use, change and share, including for commercial work.

---

### 中文简介

Eazy Invoice 是专为马来西亚小商家设计的免费开源发票软件，支持中文、英文和马来文。只要输入商家名称就能开始开发票，
支持收据、送货单、电邮发送、SST，以及 LHDN 电子发票所需资料的整理。资料只保存在您自己的电脑，不需要注册账号。

### Ringkasan Bahasa Melayu

Eazy Invoice ialah perisian invois percuma dan sumber terbuka untuk perniagaan kecil di Malaysia, dalam Bahasa Melayu,
English dan 中文. Masukkan nama perniagaan dan terus buat invois. Ia menyokong resit, nota penghantaran, penghantaran
melalui e-mel, SST, dan penyediaan butiran e-Invois LHDN. Data disimpan dalam komputer anda sahaja, tanpa akaun.
