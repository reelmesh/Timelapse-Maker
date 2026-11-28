project('timelapse-maker', version: '0.5.1', meson_version: '>=0.62.0')

python = import('python').find_installation('python3')
gnome = import('gnome')
prefix = get_option('prefix')
datadir = prefix / get_option('datadir')

python.install_sources(
  'timelapse_maker/__init__.py',
  'timelapse_maker/_storage.py',
  'timelapse_maker/app.py',
  'timelapse_maker/export_ui.py',
  'timelapse_maker/combined.py',
  'timelapse_maker/engine.py',
  'timelapse_maker/deflicker.py',
  'timelapse_maker/deflicker_ui.py',
  'timelapse_maker/framing.py',
  'timelapse_maker/monitoring.py',
  'timelapse_maker/native.py',
  'timelapse_maker/playback.py',
  'timelapse_maker/presets.py',
  'timelapse_maker/project.py',
  'timelapse_maker/proxy.py',
  'timelapse_maker/runner.py',
  'timelapse_maker/timing_ui.py',
  'timelapse_maker/retime.py',
  'timelapse_maker/retime_ui.py',
  subdir: 'timelapse_maker',
)

install_subdir('timelapse_maker/icons', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('timelapse_maker/workspace.css', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('data/branding/timelapse-maker-mark.svg', install_dir: python.get_install_dir() / 'timelapse_maker')
install_data('data/io.github.reelmesh.PyTimelapseMaker.desktop', install_dir: datadir / 'applications')
install_data('data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml', install_dir: datadir / 'metainfo')
install_data('data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml', install_dir: datadir / 'glib-2.0/schemas')
gnome.compile_schemas()
install_data('data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png', install_dir: datadir / 'icons/hicolor/256x256/apps')

install_data('packaging/timelapse-maker', install_dir: prefix / 'bin', install_mode: 'rwxr-xr-x')

subdir('native')
