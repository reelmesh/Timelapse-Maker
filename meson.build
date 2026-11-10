project('timelapse-maker', version: '0.5.0', meson_version: '>=0.62.0')

python = import('python').find_installation('python3')
gnome = import('gnome')
prefix = get_option('prefix')
datadir = prefix / get_option('datadir')

python.install_sources(
  'timelapse_maker/__init__.py',
  'timelapse_maker/_storage.py',
  'timelapse_maker/app.py',
  'timelapse_maker/engine.py',
  'timelapse_maker/monitoring.py',
  'timelapse_maker/presets.py',
  'timelapse_maker/project.py',
  'timelapse_maker/proxy.py',
  'timelapse_maker/runner.py',
  subdir: 'timelapse_maker',
)

install_data('data/io.github.reelmesh.PyTimelapseMaker.desktop', install_dir: datadir / 'applications')
install_data('data/metainfo/io.github.reelmesh.PyTimelapseMaker.metainfo.xml', install_dir: datadir / 'metainfo')
install_data('data/schemas/io.github.reelmesh.PyTimelapseMaker.gschema.xml', install_dir: datadir / 'glib-2.0/schemas')
gnome.compile_schemas()
install_data('data/icons/hicolor/256x256/apps/io.github.reelmesh.PyTimelapseMaker.png', install_dir: datadir / 'icons/hicolor/256x256/apps')

install_data('packaging/timelapse-maker', install_dir: prefix / 'bin', install_mode: 'rwxr-xr-x')
