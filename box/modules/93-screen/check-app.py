import sys

import gi

gi.require_version("Gtk", "3.0")
from gi.repository import GLib

GLib.set_prgname("tourikos-check-screen")
from gi.repository import Gtk

Gtk.Settings.get_default().props.gtk_cursor_blink = False
window = Gtk.Window(title=sys.argv[1])
window.set_default_size(480, 300)
window.connect("destroy", Gtk.main_quit)
entry = Gtk.Entry()
entry.get_accessible().set_name("Name")
button = Gtk.Button(label="Greet")
label = Gtk.Label(label="Waiting")
button.connect("clicked", lambda _button: label.set_text(f"Hello, {entry.get_text()}"))
box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12, margin=24)
for widget in (entry, button, label):
    box.pack_start(widget, False, False, 0)
if sys.argv[2:] == ["move"]:
    area = Gtk.DrawingArea()
    area.set_size_request(-1, 100)
    step = [0]

    def draw(_area, context):
        context.set_source_rgb(0.1, 0.4, 0.8)
        context.rectangle(step[0] * 7 % 400, 10, 40, 80)
        context.fill()

    def tick():
        step[0] += 1
        area.queue_draw()
        return True

    area.connect("draw", draw)
    GLib.timeout_add(16, tick)
    box.pack_start(area, True, True, 0)
window.add(box)
window.show_all()
entry.grab_focus()
Gtk.main()
