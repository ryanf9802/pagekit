# Serving pages

Serving is optional. Every command works with the server down, and a built page is a plain file. The server adds
an index of your pages, a **Download** button that saves a page as a PDF or as one HTML file, and links you can
open from elsewhere.

## The page index

```bash
pagekit serve               # runs on http://localhost:8766 until the terminal closes
pagekit install-service     # or always on, as a systemd user service
```

Set `PAGEKIT_PORT` or pass `--port` to use another port. The server listens on localhost only. Served pages show
an **All pages** icon in the header, back to the index. Packed and saved copies have no index, so they have no
link, and it does not print.

### What the index shows

The index is one list, ranked by when you last used each page: the later of when you last opened it and when it was
last built, newest first. Rows sit under quiet headings for **Today**, **Yesterday**, **This week**, and **Older**,
by your browser's local time. A **Jump back in** strip above the list shows the last five pages you opened. It is
hidden while you search or filter, and until you have opened something.

Each row is two lines: the title in full (up to two lines), then the summary, the profile when there is more than
one, and the session that made it. On the right are when it was opened or built ("opened 2 min ago", "built
yesterday", or a mm/dd/yyyy date for older pages) and, when a page has under 7 days left, how long (amber at three
days or fewer). A page you saved or pinned never expires and carries a **Saved** mark.

The chips above the list narrow it to **All**, **Saved**, or one profile (profile chips show only when there is
more than one). The search box looks at titles, names, summaries, and sessions. Press `/` to jump to it, Enter to
open the first match, and Escape to clear it.

Opening a page records the time in `.opened.json` in the pages root, keyed `profile/slug`. Only a browser loading a
page counts: a HEAD request, the rebuild check, and a page's own assets do not. It never changes a page's
`updated` time or its 30-day expiry, and pruning removes the entries of deleted pages. The file is only a ranking aid:
delete it and the index falls back to build times. The index needs nothing but the server: no browser.

## When a page is rebuilt

A page open from the server checks every few seconds whether it has been rebuilt, while its tab is in view. When it
has, a small notice appears with a **Reload** button. The page never reloads by itself. Answers you typed are kept in
the browser, so a rebuild with the same content loses nothing. If the content changed, answers you have not copied
belong to the old page, and the notice says reloading clears them. Downloaded and saved copies have no server and show
nothing.

## Starting at login

`install-service` needs systemd, which covers most Linux systems and WSL with systemd enabled. Elsewhere, have the
operating system run `pagekit serve` at login:

- **Windows:** create a scheduled task, using the full path that `where pagekit` prints:

  ```text
  schtasks /Create /TN pagekit /SC ONLOGON /TR "C:\path\to\pagekit.exe serve"
  ```

- **macOS:** add a launchd agent in `~/Library/LaunchAgents/` that runs `pagekit serve`, with `RunAtLoad` set.

## Over SSH

Forward the port from the machine you are connecting from, in its `~/.ssh/config`:

```text
LocalForward 8766 localhost:8766
```

If you use connection sharing, restart the shared master so the change applies: `ssh -O exit HOST`.

## From your other devices

To open pages from your other devices, put the server behind a private network address and tell pagekit. With
[Tailscale](https://tailscale.com), for example:

```bash
tailscale serve --bg 8766
pagekit install-service --public-url https://HOST.TAILNET.ts.net
```

The server then accepts that one extra name, and builds print that address as the page link. Keep the address
private: avoid anything that exposes it to the public internet, such as `tailscale funnel`. Each device needs
access to that network.

## On a phone

Pages are built for phones, and the index can be added to a home screen as an app, using the browser menu's
**Add to Home screen**. This needs the https address above.
