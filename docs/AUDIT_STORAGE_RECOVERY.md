# Storage and project recovery audit fixes

Audit findings **5, 6 and 12** are fixed in the shared persistence layer.

- Replacing a project or preset preserves its existing permission bits. New files
  receive mode `0666` filtered by the process umask, without changing or reading
  that process-global setting. Staging remains inside a private temporary folder.
- Atomic text/byte saves flush file contents before publication and flush the
  destination directory afterwards. A directory-sync failure, including an
  unsupported directory sync, raises `PublishedFileError` with an explicit
  **published, crash durability unconfirmed** message. The published file is
  retained; there is no rollback or automatic retry. Project bindings track the
  published bytes even when this error is raised, so a deliberate retry can
  proceed while subsequent external edits still trigger a conflict.
- Saving a bound project deleted externally recreates it using atomic no-replace
  publication. A file that reappears during this save is preserved. Explicit
  overwrite never bypasses stale-save detection for an existing bound file.
- Both legacy and current projects reject duplicate crop and timing references,
  matching the other per-sequence override sections.

These changes preserve the existing atomic publication primitive and cooperating
Linux writer lock. Non-cooperating writers can still race an ordinary replacement
after its fingerprint check. This change does not qualify physical removable
filesystems, power-loss recovery, ACL/ownership preservation or other platforms,
and does not add directory syncing to native/media export publication.

Validation: **159 passed, 1 native test deselected**, using
`tests/test_storage_recovery.py`, `tests/test_operations.py`,
`tests/test_project.py`, `tests/test_presets.py` and
`tests/test_atomic_publication.py -k 'not native_publication'`.
No builds, native/media tests or full suite were run.
