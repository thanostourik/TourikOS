---
name: desktop
description: Drive and check desktop GUI apps (GTK, Qt, Electron) in this world's own X display. Read an app's accessibility tree with dogtail, type and click with xdotool, screenshot with import, record video with ffmpeg, and diff images with compare. Save the files in $TOURIKOS_EVIDENCE_DIR.
---

# Desktop apps in your world

Your world has its own X display, `DISPLAY=:0`, at 1280x800 with 24-bit color, and the openbox
window manager. It also has its own session bus, and accessibility is on for every app. No other
world sees your display or your apps.

A point (x, y) in a screenshot is the point (x, y) that xdotool clicks.

Save every screenshot, video, tree, and diff in `$TOURIKOS_EVIDENCE_DIR`. That folder is outside
the repo, so `git status` stays clean, and it stays after your world ends. Its paths are absolute,
so you can attach the files to a PR.

## Start an app

Start the app's own command with `setsid -f`, with its output in a file, so the tool call
returns and the app outlives it. A plain `&` doesn't: the harness ends the call's processes when
the call returns. The app still ends with your world. Then wait for its window and give it the
focus:

```bash
setsid -f mousepad > "$TMPDIR/mousepad.log" 2>&1
xdotool search --sync --onlyvisible --name 'Mousepad' windowactivate --sync
```

## Read the accessibility tree

List the apps, then print one app's tree. Each line is `[role | name]`, indented by depth:

```bash
python3 -c 'from dogtail.tree import root; print([app.name for app in root.applications()])'
python3 -c 'from dogtail.tree import root; root.application("mousepad").dump()' > "$TOURIKOS_EVIDENCE_DIR/tree.txt"
```

Find an element by its role and name, then read it or click it. `child()` waits up to 10 s for
the element:

```bash
python3 -c '
from dogtail.tree import root
app = root.application("mousepad")
print(app.child(roleName="text").text)
app.child(roleName="button", name="Save").click()
'
```

## Keys, text, and clicks

xdotool sends input to the window that has the focus, so activate the window first:

```bash
xdotool search --sync --onlyvisible --name 'Mousepad' windowactivate --sync
xdotool type 'hello'
xdotool key ctrl+s
xdotool mousemove 640 400 click 1
```

## Screenshots and diffs

Take a screenshot before and after the change:

```bash
import -window root "$TOURIKOS_EVIDENCE_DIR/before.png"
```

```bash
import -window root "$TOURIKOS_EVIDENCE_DIR/after.png"
compare -metric AE -fuzz 1% "$TOURIKOS_EVIDENCE_DIR/before.png" "$TOURIKOS_EVIDENCE_DIR/after.png" \
  "$TOURIKOS_EVIDENCE_DIR/diff.png"
```

`compare` prints the number of changed pixels and draws them in red in `diff.png`. It exits 0
when the images match, 1 when they differ, and 2 on an error.

## Video of the display

```bash
setsid -f sh -c 'echo $$ > "$TMPDIR/ffmpeg.pid"; exec ffmpeg -nostdin -f x11grab -framerate 15 \
  -video_size 1280x800 -i "$DISPLAY" -pix_fmt yuv420p "$TOURIKOS_EVIDENCE_DIR/flow.mp4"' \
  > "$TMPDIR/ffmpeg.log" 2>&1
```

Stop it with INT, which lets ffmpeg finish the file, and wait until it has exited:

```bash
pid=$(cat "$TMPDIR/ffmpeg.pid")
kill -INT "$pid"
while kill -0 "$pid" 2> /dev/null; do sleep 0.1; done
```

## Electron apps

An Electron app also speaks Chrome's DevTools protocol. Start it with a DevTools port, then drive
its window with `playwright-cli`, the way you drive a browser tab. Port 9222 is free in every
world. `--force-renderer-accessibility` puts its page into dogtail's tree too; without it, the tree
holds only empty windows.

```bash
setsid -f pnpm exec electron . --remote-debugging-port=9222 --force-renderer-accessibility \
  > "$TMPDIR/app.log" 2>&1
playwright-cli attach --cdp=http://127.0.0.1:9222
playwright-cli snapshot
```

If the app exits with a sandbox error, add `--no-sandbox`: your world is the sandbox.

## Let the human watch

`tourikos-screen` prints a URL that shows this display live in the human's browser, on their laptop
or phone, and a URL that opens the display in the AVNC app on their Android phone, with touchpad
controls. Their clicks, taps, and keys arrive in your apps.

```bash
tourikos-screen
```

- The output is `tourikos-preview`'s, twice: the browser's URL, then the AVNC URL, each followed by
  `qr:` and `local:` lines, or a `note:`. Hand both over as the `human-preview` skill says. On a
  phone, the AVNC QR code opens AVNC, connected; without AVNC, its page links to the Play Store.
- The same call again prints the same URLs. The stream is the job `screen`: it ends with your world,
  or with `tourikos-job stop screen`.
- The human shares your pointer and your keyboard focus. After they clicked, activate your window
  again before you type.
