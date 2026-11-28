project('timelapse-portable-core-checks', 'cpp', meson_version: '>=1.1.0',
  default_options: ['cpp_std=c++17', 'warning_level=3', 'werror=true'])
cpp = meson.get_compiler('cpp')
fp_flags = cpp.get_argument_syntax() == 'msvc' ? ['/fp:strict'] : ['-ffp-contract=off']
core_check = executable('core-check', '../core_check.cpp', cpp_args: fp_flags)
foreach check : ['identity', 'resampling', 'invalid']
  test('portable-' + check, core_check, args: [check])
endforeach
