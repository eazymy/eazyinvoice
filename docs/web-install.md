# Installing the web version

[中文](web-install.zh.md)

You need web hosting with **PHP 8.1 or newer**. No database to create and no commands. It takes about 5 minutes.

First download [eazy-invoice-web.zip](https://github.com/eazymy/eazyinvoice/releases/latest).

## With a server terminal: one command

1. In aaPanel, **Website → Add site**: make an empty site (PHP 8.1 or newer, no database) and install **SSL**.
2. Paste this in aaPanel's **Terminal**, with your own website folder at the end:

```bash
curl -fsSL https://raw.githubusercontent.com/eazymy/eazyinvoice/main/install-web.sh | bash -s -- /www/wwwroot/your-domain
```

3. Open your domain, choose a username and password, fill in your business details. Done.

Running the same command again updates the program; your data is not touched. If the folder holds another website, it stops and changes nothing.

No terminal? Upload it like this:

## cPanel

1. Open **File Manager** and go to `public_html` (or the folder of your subdomain).
2. Click **Upload**, choose the zip, go back to the folder, right-click the zip → **Extract**.
3. There is now an `eazy-invoice` folder. You can rename it, for example to `invoice`.
4. Open `https://your-site/invoice/`, choose a username and password, fill in your business details. Done.

If the page says PHP is too old: cPanel → **MultiPHP Manager** or **Select PHP Version**, choose 8.1 or newer.

## aaPanel

1. **Website → Add site**: enter the domain, choose PHP 8.1 or newer, no database.
2. Click the site's folder, **Upload** the zip, then right-click → **Unzip**.
3. Open the `eazy-invoice` folder, select everything in it, **Cut**, go back to the site folder and **Paste**. The old `index.html` can be deleted.
4. Site settings → **SSL**: install a certificate.
5. Open your domain, choose a username and password, fill in your business details. Done.

If the page says the folder cannot be written to: select the site folder in the file manager → **Permission**, `755`, owner `www`, include subfolders.

Extra protection (optional): site settings → **Config**, add this line before the last `}` of `server { … }`:

```nginx
location ^~ /data/ { deny all; }
```

If you installed in a subfolder, use `/subfolder/data/`. It is safe without this line too: the data is in a folder with a random name that nobody can guess.

## Which database?

**Simple (SQLite)** is right for almost everyone; there is nothing to fill in. For MySQL / MariaDB, create an empty database and user in your
hosting control panel first, then enter the details on the set-up page.

## Moving from Crater

Needs Crater 5 or 6 on the same hosting (or a Crater database that Eazy Invoice can reach).

1. Open the `.env` file in Crater's folder and copy everything in it.
2. In Eazy Invoice, open **Settings → Data & export → Import from Crater…**, paste it and press **Check**.
3. Compare the number of invoices and the totals, then press **Import all**.

- Customers, items, invoices, payments and estimates come over with the same numbers and totals, and numbering goes on where Crater stopped.
- Crater is only read. You can try it first and import again on the day you switch: each import is added as a new company, and you can delete the old one in Settings.
- Each currency used in Crater becomes its own company, because a company in Eazy Invoice has one currency.
- Not copied: the logo, expenses and recurring invoice schedules. Set the schedules up again under **Recurring**.

## Later

- **Updates**: "Check for updates" at the bottom left. Your data is backed up first. You can also extract a newer zip over the old files:
  your data is in the `data` folder, which is not in the zip.
- **Reminders and recurring invoices on time**: Settings → Automatic reminders shows one command for the terminal of your server (or an address for a cron job
  in your hosting panel, every 15 minutes). Without it they wait until somebody opens the site.
- **Backups**: Settings → Data & export → Download backup, once for each company. The server also keeps a daily copy for the last 14 days.
- **Forgot your username or password**: create an empty file `reset-password.txt` in the `data` folder with the file manager, then reload the login page
  within an hour: it shows your username and lets you set a new password.
- **Moving from the Windows app**: download a backup there and restore it in the web version's Settings. The other way round works too.
- **Never delete the `data` folder.** All your invoices are in it.
