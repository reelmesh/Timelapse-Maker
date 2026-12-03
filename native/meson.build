avcodec = dependency('libavcodec', version: '>=62', required: get_option('native_renderer'))
avformat = dependency('libavformat', version: '>=62', required: get_option('native_renderer'))
avfilter = dependency('libavfilter', version: '>=11', required: get_option('native_renderer'))
avutil = dependency('libavutil', version: '>=60', required: get_option('native_renderer'))
if avcodec.found() and avformat.found() and avfilter.found() and avutil.found()
  swscale = dependency('libswscale', version: '>=9')
  lcms = dependency('lcms2', version: '>=2.16')
  add_languages('cpp', native: false, required: true)
  cpp = meson.get_compiler('cpp')
  threads = dependency('threads')
  core_check = executable('core-check', '../tests/native/core_check.cpp',
    cpp_args: ['-ffp-contract=off'], override_options: ['cpp_std=c++17'])
  foreach check : ['identity', 'resampling', 'invalid']
    test('portable-' + check, core_check, args: [check])
  endforeach
  color_check = executable('color-check', '../tests/native/color_check.cpp',
    dependencies: [avutil, swscale, lcms, threads], override_options: ['cpp_std=c++17'])
  test('EXIF color declarations', color_check)
  memory_probe = executable('memory-probe', '../tests/native/memory_probe.cpp',
    dependencies: threads, override_options: ['cpp_std=c++17', 'b_sanitize=none'])
  test('CPU address-space enforcement', memory_probe, args: ['cpu'])
  test('GPU data-allocation enforcement', memory_probe, args: ['data'])
  test('RSS watchdog forced stop', python,
    args: ['-c', 'import subprocess, sys; p = subprocess.run([sys.argv[1], "rss"], timeout=8); assert p.returncode == 137', memory_probe])
  dl = cpp.find_library('dl', required: host_machine.system() == 'linux')
  gpu_dir = get_option('libdir') / 'timelapse-maker'
  memory_flags = get_option('b_sanitize') == 'none' ? [] : ['-DPTM_SANITIZED']
  executable('timelapse-render', 'renderer.cpp', dependencies: [avcodec, avformat, avfilter, avutil, swscale, lcms, threads, dl],
    cpp_args: ['-ffp-contract=off'] + memory_flags, override_options: ['cpp_std=c++17'], install: true,
    build_rpath: avcodec.get_variable(pkgconfig: 'libdir'),
    install_rpath: '$ORIGIN/../' + gpu_dir / 'ffmpeg',
    link_args: host_machine.system() == 'linux' ? ['-Wl,--disable-new-dtags'] : [])
  nvcc = find_program('nvcc', required: get_option('cuda'))
  if nvcc.found() and not get_option('cuda').disabled()
    cuda_driver = cpp.find_library('cuda', required: get_option('cuda'))
    if cuda_driver.found()
      shared_module('timelapse-cuda', 'cuda_backend.cpp', name_prefix: '', dependencies: cuda_driver,
        override_options: ['cpp_std=c++17'], install: true, install_dir: gpu_dir)
      custom_target('timelapse-kernels', input: 'kernels.cu', output: 'timelapse-kernels.ptx',
        command: [nvcc, '-ptx', '-O3', '--fmad=false', '-arch=' + get_option('gpu_cuda_arch'), '@INPUT@', '-o', '@OUTPUT@'],
        install: true, install_dir: gpu_dir)
      custom_target('timelapse-spatial', input: 'spatial.cu', output: 'timelapse-spatial.ptx', depend_files: 'resample.hpp',
        command: [nvcc, '-ptx', '-O3', '--fmad=false', '-arch=' + get_option('gpu_cuda_arch'), '@INPUT@', '-o', '@OUTPUT@'],
        install: true, install_dir: gpu_dir)
    endif
  endif
  hipcc = find_program('hipcc', required: get_option('hip'))
  if hipcc.found() and not get_option('hip').disabled()
    custom_target('timelapse-hip', input: ['hip_backend.cpp', 'resample.hpp', 'kernels.cu'], output: 'timelapse-hip.so',
      command: [hipcc, '-x', 'hip', '-O3', '-std=c++17', '-ffp-contract=off', '--offload-arch=' + get_option('gpu_hip_arch'),
                '-fPIC', '-shared', '@INPUT0@', '-o', '@OUTPUT@'],
      install: true, install_dir: gpu_dir)
  endif
endif
