---
name: human-preview
description: Give the human a URL for a port of your world with tourikos-preview, plus a QR code for their phone. Use it whenever you would tell the human to open a localhost URL. Their browser is not in your world, so your localhost opens nothing there.
---

# Human preview

Your world has a private `localhost`. The human's browser is on another machine, so
`http://localhost:3000` opens nothing there. A preview gives one port of your world a URL the
human can open on their laptop or phone.

## Open a preview

```bash
tourikos-preview 3000
```

```
https://box.tail1234.ts.net:14003/
qr: /home/you/.local/state/tourikos/evidence/20261120T091500Z-1f3a9c02/preview-3000.png
local: http://127.0.0.1:14003/
```

- The first line is the URL for the human. Put it in your reply instead of the `localhost` URL.
- `tourikos-preview 3000 '/admin?tab=2'` prints the URL with that path.
- The same call again prints the same URL, or a new one if the box's tunnel changed. When the
  human says the URL doesn't open, run it again. The preview ends with your world.
- The server doesn't have to be up yet. Until something listens on the port, the URL shows a page
  that says so and reloads itself.
- The page, its hot reload, and its redirects work as on `localhost`: the dev server sees
  `Host: localhost:3000`, so its config needs no allowed host.

## The lines after the URL

- `qr:` is a PNG with the URL as a QR code, for the human's phone. Show it in your reply with
  Markdown image syntax and the absolute path, exactly as printed:
  `![QR code of the preview](/home/you/.local/state/tourikos/evidence/20261120T091500Z-1f3a9c02/preview-3000.png)`
- `local:` is the same preview on the box's own loopback. In T3, `preview_open` with this address
  shows the page in the human's preview panel. Your own checks still use `localhost:3000` and
  `playwright-cli`.
- `note:` comes instead of both when the box has no tunnel to the human's devices, or the tunnel
  is down. The first line is then a `127.0.0.1` address that opens only on the box: use it with
  `preview_open`, and tell the human what the note says.

## More

```bash
tourikos-preview list          # this world's previews: <port> <URL>
tourikos-preview close 3000    # end one
tourikos-preview --qr 3000     # also draw the QR code in the terminal
```

Exit codes: 0 with a URL, 1 the gateway can't be reached or no preview port is free, 2 usage
error.

## A page that calls a second port

A preview changes no URL inside a page or a script. A page whose script calls
`http://localhost:8080` calls port 8080 of the human's device, not of your world. Preview that
port too, and start the app with the second URL as its API address:

```bash
tourikos-preview 8080          # prints https://box.tail1234.ts.net:14004/
NEXT_PUBLIC_API_URL=https://box.tail1234.ts.net:14004 tourikos-job start --name web -- pnpm dev
```

The API then sees the page's `Origin` as `http://localhost:3000`, so its CORS settings for
`localhost` keep working.
