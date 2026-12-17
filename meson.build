project('timelapse-maker', version: '0.5.1', meson_version: '>=0.62.0')

python = import('python').find_installation('python3')
gnome = import('gnome')
prefix = get_option('prefix')
datadir = prefix / get_option('datadir')

python.install_sources(
  'timelapse_maker/__init__.py',
  'timelapse_maker/_storage.py',
  'timelapse_maker/_scratch.py',
  'timelapse_maker/app.py',
  'timelapse_maker/__main__.py',
  'timelapse_maker/cli.py',
  'timelapse_maker/operations.py',
  'timelapse_maker/relink.py',
  'timelapse_maker/relink_ui.py',
  'timelapse_maker/rendering.py',
  'timelapse_maker/access.py',
  'timelapse_maker/automation.py',
  'timelapse_maker/jobs.py',
  'timelapse_maker/preview.py',
  'timelapse_maker/metadata.py',
  'timelapse_maker/viewer.py',
  'timelapse_maker/gui_bridge.py',
  'timelapse_maker/gui_control.py',
  'timelapse_maker/mcp_server.py',
  'timelapse_maker/export_ui.py',
  'timelapse_maker/combined.py',
  'timelapse_maker/engine.py',
  'timelapse_maker/deflicker.py',
  'timelapse_maker/deflicker_ui.py',
  'timelapse_maker/framing.py',
  'timelapse_maker/framing_pipeline.py',
  'timelapse_maker/framing_transfer.py',
  'timelapse_maker/framing_transfer_ui.py',
  'timelapse_maker/crop_presets.py',
  'timelapse_maker/pan_zoom.py',
  'timelapse_maker/pan_zoom_ui.py',
  'timelapse_maker/straighten.py',
  'timelapse_maker/straighten_ui.py',
  'timelapse_maker/warp.py',
  'timelapse_maker/warp_ui.py',
  'timelapse_maker/warp_preview.py',
  'timelapse_maker/lens.py',
  'timelapse_maker/lens_ui.py',
  'timelapse_maker/timeline.py',
  'timelapse_maker/timeline_ui.py',
  'timelapse_maker/sequence_order_ui.py',
  'timelapse_maker/monitoring.py',
  'timelapse_maker/native.py',
  'timelapse_maker/playback.py',
  'timelapse_maker/presets.py',
  'timelapse_maker/project.py',
  'timelapse_maker/runner.py',
  'timelapse_maker/timing_ui.py',
  'timelapse_maker/preferences.py',
  'timelapse_maker/preferences_ui.py',
  'timelapse_maker/ui_scale.py',
  'timelapse_maker/palette.py',
  'timelapse_maker/inspector_ui.py',
  'timelapse_maker/folder_tree_ui.py',
  'timelapse_maker/sequence_facts.py',
  'timelapse_maker/size_estimate.py',
  'timelapse_maker/scrub_cache.py',
  'timelapse_maker/retime.py',
  'timelapse_maker/retime_ui.py',
  subdir: 'timelapse_maker',
)

install_subdir('timelapse_maker/data', install_dir: python.get_install_dir() / 'timelapse_maker')
install_subdir('timelapse_maker/icons', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('timelapse_maker/workspace.css', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('data/branding/timelapse-maker-mark.svg', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('data/io.github.reelmesh.PyTimelapseMaker.desktop', install_dir: datadir / 'applications')
install_data('data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml', install_dir: datadir / 'metainfo')
install_data('data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml', install_dir: datadir / 'glib-2.0/schemas')
gnome.post_install(glib_compile_schemas: true)
install_data('data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png', install_dir: datadir / 'icons/hicolor/256x256/apps')

install_data('packaging/timelapse-maker', install_dir: prefix / 'bin', install_mode: 'rwxr-xr-x')
install_data('LICENSE', install_dir: datadir / 'licenses/timelapse-maker/app')

subdir('native')
