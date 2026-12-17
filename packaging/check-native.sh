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
# `flatpak build` puts the runtime's codecs-extra FFmpeg on LD_LIBRARY_PATH; test the FFmpeg the app ships.
flatpak build --readonly --env=LD_LIBRARY_PATH=/app/lib "$build/app" /app/bin/timelapse-render --capabilities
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
# glycin image loaders sandbox through flatpak-spawn, which cannot start inside `flatpak build`.
flatpak build --readonly --filesystem="$root" --env=PTM_TEST_RENDERER=/app/bin/timelapse-render \
    --env=TIMELAPSE_RENDERER=/app/bin/timelapse-render --env=GDK_BACKEND=wayland --nosocket=wayland \
    --env=GLYCIN_DISABLE_SANDBOX=1 \
    --env=LD_LIBRARY_PATH=/app/lib \
    --env=GSETTINGS_SCHEMA_DIR=/app/share/glib-2.0/schemas \
    "$build/app" "$build/test-env/bin/python" -m pytest -q
