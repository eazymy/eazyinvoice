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

3. Open your domain, choose a password, fill in your business details. Done.

Running the same command again updates the program; your data is not touched. If the folder holds another website, it stops and changes nothing.

No terminal? Upload it like this:

## cPanel

1. Open **File Manager** and go to `public_html` (or the folder of your subdomain).
2. Click **Upload**, choose the zip, go back to the folder, right-click the zip → **Extract**.
3. There is now an `eazy-invoice` folder. You can rename it, for example to `invoice`.
4. Open `https://your-site/invoice/`, choose a password, fill in your business details. Done.

If the page says PHP is too old: cPanel → **MultiPHP Manager** or **Select PHP Version**, choose 8.1 or newer.

## aaPanel

1. **Website → Add site**: enter the domain, choose PHP 8.1 or newer, no database.
2. Click the site's folder, **Upload** the zip, then right-click → **Unzip**.
3. Open the `eazy-invoice` folder, select everything in it, **Cut**, go back to the site folder and **Paste**. The old `index.html` can be deleted.
4. Site settings → **SSL**: install a certificate.
5. Open your domain, choose a password, fill in your business details. Done.

If the page says the folder cannot be written to: select the site folder in the file manager → **Permission**, `755`, owner `www`, include subfolders.

Extra protection (optional): site settings → **Config**, add this line before the last `}` of `server { … }`:

```nginx
location ^~ /data/ { deny all; }
```

If you installed in a subfolder, use `/subfolder/data/`. It is safe without this line too: the data is in a folder with a random name that nobody can guess.

## Which database?

**Simple (SQLite)** is right for almost everyone; there is nothing to fill in. For MySQL / MariaDB, create an empty database and user in your
hosting control panel first, then enter the details on the set-up page.

## Later

- **Updates**: "Check for updates" at the bottom left. Your data is backed up first. You can also extract a newer zip over the old files:
  your data is in the `data` folder, which is not in the zip.
- **Backups**: Settings → Data & export → Download backup, once for each company. The server also keeps a daily copy for the last 14 days.
- **Forgot your password**: create an empty file `reset-password.txt` in the `data` folder with the file manager, then reload the login page
  within an hour and set a new password.
- **Moving from the Windows app**: download a backup there and restore it in the web version's Settings. The other way round works too.
- **Never delete the `data` folder.** All your invoices are in it.
