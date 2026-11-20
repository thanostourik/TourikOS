---
name: android-emulator
description: Start the box's Android emulator in your session and drive it with adb. Tap, type, read the UI tree with uiautomator, take screenshots, and record video. Use it to run or test an Android app, or to prove an Android flow works. Evidence goes to $TOURIKOS_EVIDENCE_DIR.
---

# Android emulator

Your session runs its own emulator, with private ports. The device is always `emulator-5554`, no
other session sees it, and it stops when your session ends.

## Start

```bash
setsid -f emulator -avd tourikos -read-only -no-window -no-audio -no-boot-anim -gpu swangle -feature -Vulkan \
  > "$TOURIKOS_WORLD_DIR/log/emulator" 2>&1 < /dev/null
timeout 120 adb wait-for-device
timeout 120 sh -c 'until [ "$(adb shell getprop sys.boot_completed | tr -d "\r")" = 1 ]; do sleep 1; done'
```

- `tourikos` is Android 16 (API 36) with Google APIs: x86_64, 2 GB of RAM, a 1080x1920 screen,
  animations off, no Play Store. It resumes a saved state instead of booting.
- `setsid -f` keeps the emulator running after the command that started it returns.
- Keep every flag. `-read-only` lets every session run `tourikos` at once, and it drops your changes
  when the emulator stops. With other GPU flags the saved state doesn't load, and the boot takes
  minutes.
- Changes that must outlive your session need your own AVD:
  `avdmanager create avd -n <name> -k 'system-images;android-36;google_apis;x86_64'`.
- The emulator takes about 3.5 GB of `$TOURIKOS_WORLD_MEMORY_MAX`. `adb emu kill` stops it. Its log
  is `$TOURIKOS_WORLD_DIR/log/emulator`.

## Drive

```bash
adb install -r app.apk
adb shell am start -W -n com.example.app/.MainActivity
adb exec-out uiautomator dump /dev/tty | sed -n 's|\(.*</hierarchy>\).*|\1|p' > "$TOURIKOS_EVIDENCE_DIR/ui.xml"
adb shell input tap 540 960
adb shell input text 'hello%sworld'
adb shell input keyevent KEYCODE_ENTER
adb shell input swipe 540 1500 540 500 300
```

- Each `node` of the dump has `text`, `resource-id`, `content-desc`, `checked`, and
  `bounds="[x1,y1][x2,y2]"`. Tap the middle of an element's bounds. Coordinates are screen pixels,
  the same as in a screenshot.
- `input text` can't type a space; write `%s`.
- Keys: `KEYCODE_BACK`, `KEYCODE_HOME`, `KEYCODE_ENTER`, `KEYCODE_TAB`, `KEYCODE_DEL`.

## Evidence

Write every file into `$TOURIKOS_EVIDENCE_DIR`. It's outside the repo, and it stays after your
session ends.

```bash
adb exec-out screencap -p > "$TOURIKOS_EVIDENCE_DIR/before.png"
setsid -f adb shell screenrecord --time-limit 180 /sdcard/flow.mp4 < /dev/null > /dev/null 2>&1
```

Drive the flow, then:

```bash
adb exec-out screencap -p > "$TOURIKOS_EVIDENCE_DIR/after.png"
adb shell pkill -INT screenrecord
timeout 10 sh -c 'while adb shell pidof screenrecord > /dev/null; do sleep 0.5; done'
adb pull /sdcard/flow.mp4 "$TOURIKOS_EVIDENCE_DIR/flow.mp4"
adb logcat -d > "$TOURIKOS_EVIDENCE_DIR/logcat.txt"
compare -metric AE -fuzz 1% "$TOURIKOS_EVIDENCE_DIR/before.png" "$TOURIKOS_EVIDENCE_DIR/after.png" "$TOURIKOS_EVIDENCE_DIR/diff.png"
```

- `screenrecord` stops by itself after 180 s, the longest it records.
- `compare` prints how many pixels changed, draws them red in `diff.png`, and exits 1 when the
  images differ.
- `gh pr create --attach <file>` uploads a screenshot or a video to the PR.

## Let the human watch

Once the emulator is up, `tourikos-screen android` prints a URL that shows only its screen, live,
at the phone's proportions. The human opens it on their laptop or phone. A click or a touch there
is a tap, a drag is a swipe, and keys type.

```bash
tourikos-screen android
```

- The output is `tourikos-preview`'s: the URL on the first line, then `qr:` and `local:` lines, or a
  `note:`. Hand them over as the `human-preview` skill says.
- The same call again prints the same URL. The stream is the job `screen-android`: it ends with
  the emulator or your world, or with `tourikos-job stop screen-android`.
- It mirrors the emulator in a window named `tourikos-screen`, at the top left corner of your
  display `:0`, always on top. Your `adb` commands work as before.
