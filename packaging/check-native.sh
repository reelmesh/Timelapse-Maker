#!/bin/sh
set -eu
root=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
cd "$root"
build="$root/build-native-foundation"
manifest=io.github.reelmesh.TimelapseMaker.yml

flatpak-builder --user --disable-rofiles-fuse --force-clean --jobs=4 \
    --state-dir="$build/flatpak-state" "$build/app" "$manifest"
flatpak run --share=network --filesystem="$root" --command=sh org.gnome.Sdk//51 -c '
    python3 -m venv --system-site-packages "$1/test-env"
    "$1/test-env/bin/pip" install --ignore-installed -r "$2/packaging/test-requirements.txt"
' sh "$build" "$root"
# An absent native worker is a build failure, never a reason to skip the integration suite.
# The worker must load the FFmpeg the app bundles (pinned, GPL source collected), never the runtime's codecs-extra.
flatpak build --readonly "$build/app" sh -c '
    readelf -d /app/bin/timelapse-render | grep -iE "rpath|runpath"; ls /app/lib/timelapse-maker/ffmpeg | head -3
    /app/bin/timelapse-render --capabilities | tee /dev/stderr | grep -q "\"configuration\":\"--prefix=/app "
'
flatpak build --readonly --nosocket=wayland "$build/app" python3 -c '
import gi
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk, Adw
gtk = (Gtk.get_major_version(), Gtk.get_minor_version(), Gtk.get_micro_version())
adw = (Adw.get_major_version(), Adw.get_minor_version(), Adw.get_micro_version())
assert gtk >= (4, 24, 2), gtk
assert adw >= (1, 10, 0), adw
print("Loaded GTK", gtk, "and libadwaita", adw)
'
flatpak build --readonly --filesystem="$root" --env=PTM_TEST_RENDERER=/app/bin/timelapse-render \
    --env=TIMELAPSE_RENDERER=/app/bin/timelapse-render --env=GDK_BACKEND=wayland --nosocket=wayland \
    --env=GSETTINGS_SCHEMA_DIR=/app/share/glib-2.0/schemas \
    "$build/app" "$build/test-env/bin/python" -m pytest -q
