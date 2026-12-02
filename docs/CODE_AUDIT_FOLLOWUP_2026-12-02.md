# Code audit follow-up: 2 December 2026

This checks the fixes for the 20 findings in [the first audit](CODE_AUDIT_2026-11-29.md), as described in `AUDIT_MUST_FIXES.md`, `AUDIT_SHOULD_FIXES.md`, `AUDIT_FINAL_FINDINGS.md` and `AUDIT_STORAGE_RECOVERY.md`. It is a read-only review of the current working tree on `codex/shared-operations`. Nothing was built, rendered or run, apart from two pure-Python test files (`test_storage_recovery.py`, `test_preset_audit.py`: 23 passed).

**What this repo does:** Timelapse Maker turns folders of numbered photos into timelapse videos. A GTK app, a CLI and a local MCP server share one Python operations layer and a C++ FFmpeg-library renderer. Assumed load: one desktop user. The GUI, the CLI and an MCP agent may share a project, and the GUI bridge may face a sandboxed client.

## Status of the 20 original findings

| # | Finding | Status |
|---|---|---|
| 1 | Hard-link-only publish | **Fixed.** Python and C++ both use `renameat2(RENAME_NOREPLACE)`, with a link fallback only on ENOSYS/EINVAL/EOPNOTSUPP; the storage probe now fails before encoding. The C++ half has no test in a default run (new 4). |
| 2 | `%` in paths | **Fixed.** Every consumer of `.pattern` checked; still previews stay literal. One native check is now bypassed (new 12). |
| 3 | Project save over a video | **Fixed** in `ProjectFile.save`. It causes a GUI regression (new 3). |
| 4 | Legacy preset import | **Fixed.** Validated, per-file errors caught. |
| 5 | 0600 mode | **Fixed.** Existing mode kept; new files follow umask. |
| 6 | No directory fsync | **Fixed** for project/preset saves. Native export publish still does not sync the folder (documented). |
| 7 | Bridge trusts client roots | **Fixed, but can be bypassed** (new 1). |
| 8 | Stale socket blocks launch | **Fixed.** |
| 9 | Cancelled scan wedges bridge | **Fixed.** Completed exactly once. |
| 10 | Strict UTF-8 worker output | **Fixed.** |
| 11 | Scratch never swept | **Fixed** and safe on one machine. Two edge cases remain (new 9, 10). |
| 12 | Deleted project unsaveable; duplicate entries | **Fixed.** A changed file still conflicts even with overwrite, which is a deliberate choice (see the end). |
| 13 | Empty `XDG_CONFIG_HOME` | **Fixed.** |
| 14 | Dead code | **Fixed in code.** The docs still describe `proxy.py` (new 11). |
| 15 | Repeated catalog lookups | **Fixed.** Per-call maps with no stale caches. |
| 16 | Duplicated preview target | **Fixed.** One `operations.preview_target`. |
| 17 | Client deadline | **Fixed.** |
| 18 | Symlinked socket ancestors | **Fixed.** |
| 19 | Frame numbers above `int` | **Fixed**, but it causes a regression (new 2). |
| 20 | Playback close waits for export | **Fixed.** |

**Result: 20 of 20 are addressed in code.** Two fixes introduced regressions (findings 2 and 3 below). The bridge ceiling from finding 7 can still be bypassed (finding 1 below).

## New findings

### Must fix

**1. The bridge's file ceiling can be bypassed with a symlink swap** (`gui_bridge.py:303-309` → `gui_control.py:100`)
- **What this is:** The bridge thread checks the client's roots against the GUI's ceiling, then passes them on as *strings*. The GTK thread rebuilds `FileScope` from those strings later, which resolves the paths a second time.
- **Problem:** A client that can create entries inside a write root `W` sends `write_roots=[W/d]`, where `W/d` is a real folder. After the check, before the GTK idle callback runs, it replaces `W/d` with a symlink to `$HOME`. The rebuilt scope now treats `$HOME` as writable, and `file save path=$HOME/x overwrite=true` writes there. That is exactly the sandboxed client the ceiling exists to stop.
- **Fix:** Pass the already-checked `FileScope` object through the envelope (`"scope": requested`) and use it at `gui_control.py:100` instead of rebuilding it. Add a test that swaps the folder for a symlink inside a patched scheduler and expects `PermissionError`.
- **If we skip it:** The documented sandbox ceiling does not hold.

**2. One oddly named photo now fails the whole scan** (`engine.py:261-262`, raised inside `find_sequences` and `scan_tree`)
- **What this is:** The finding-19 fix raises `ValueError` in `split_name_number` when a frame number is above 2147483647.
- **Problem:** The error propagates out of the scan. A folder with `IMG_0001…0500.jpg` and one stray `1699181445123.jpg` (an epoch-milliseconds name) used to give the 500-frame sequence. Now the whole import or project scan fails, and nothing can be created from that tree. The test only covers a folder containing just the bad file.
- **Fix:** In `find_sequences`, catch that `ValueError` per file, skip the file and collect a warning for the scan result. Add a test with one good sequence plus one oversized name.
- **If we skip it:** Real photo folders with mixed naming stop importing.

**3. Projects without the `.tlmaker` extension can be opened but never saved** (`app.py:2200-2208` with `operations.py:416`)
- **What this is:** The finding-3 fix makes save require `.tlmaker`, case-sensitively.
- **Problem:** Version 0.5.1 did not enforce the extension, so users may have files like `sunset` or `Sunset.TLMAKER`. Open has no filter, so they still open. Ctrl+S then always fails. Save As pre-fills the same bad name and fails again, and a typed name without an extension also fails because nothing appends one. "Save before closing" never completes.
- **Fix:** In `_project_saved`, use `path.with_suffix('.tlmaker')` when the suffix isn't `.tlmaker`. In `_save_as`, pre-fill `stem + '.tlmaker'`. Keep the core check strict.
- **If we skip it:** Users get stuck with unsaveable projects and a confusing error.

### Should fix

**4. The native publish fix has no test in a normal run** (`tests/test_atomic_publication.py:93-96`)
- **What this is:** The C++ test needs `PTM_NO_LINKS_LIBRARY`, an `LD_PRELOAD` shim.
- **Problem:** The shim exists only in an ignored build folder (`build-native-audit-mustfix/qualification/`). Reverting `renderer.cpp:695-709` to link-only would still pass every default run.
- **Fix:** Commit the shim source under `tests/native/`, build it in Meson, and set the variable in the guarded native test launcher.
- **If we skip it:** The most important fix (finding 1) can silently regress.

**5. Bridge paths are checked, then used by path later** (`access.py:24-28`; save at `app.py:2238-2240`, open at `app.py:1521-1526`, listings in `access.py:45-62`)
- **What this is:** The scope check returns a resolved path, and the worker writes to or lists it later.
- **Problem:** The same symlink swap as finding 1, done between the check and the write, redirects a project save or a folder listing outside the ceiling. The window is small, but the client can retry. Frames and export temporaries are caught by later checks or fail safely.
- **Fix:** Check the parent's resolved path again right before publishing, inside `_atomic_write` through a `check_path` hook. A complete fix needs `O_NOFOLLOW`/`dirfd`-based opens.
- **If we skip it:** A narrower version of finding 1 stays open.

**6. A remembered output folder outside the ceiling locks every bridge request** (`app.py:385` with `gui_control.py:103-104`)
- **What this is:** The GUI starts with `last-output-folder` from preferences, and the bridge checks the whole project before every action, `inspect` included.
- **Problem:** If the user last exported to `~/Videos` and the bridge ceiling is `/srv/tl`, every request fails with "outside the configured file roots". The client cannot fix it with `edit output_folder` or `file new`, because those are refused by the same check. It fails closed, so nothing leaks.
- **Fix:** Let `inspect` and `edit output_folder` through when the output folder is the only violation, or skip applying `last-output-folder` when `TIMELAPSE_GUI_SOCKET` is set.
- **If we skip it:** The bridge is unusable until someone changes preferences by hand.

**7. A symlink anywhere above the config folder disables presets** (`presets.py:47-51`, `crop_presets.py:40-44`)
- **What this is:** `_guard` rejects a symlink in any parent of the preset folder. This was there before the fixes, but finding 4 now routes the legacy import through it.
- **Problem:** On Fedora Atomic (`/home` → `/var/home`), or with a dotfiles manager that symlinks `~/.config`, listing presets shows "Could not read presets", saving fails, and the legacy import silently skips everything. This is the same class of bug as finding 18.
- **Fix:** Check for symlinks only below the resolved config root.
- **If we skip it:** Presets break on a common class of Linux desktops.

**8. EPERM from `renameat2` does not fall back** (`renderer.cpp:704`, `_storage.py:27`)
- **What this is:** The fallback runs only for ENOSYS, EINVAL and EOPNOTSUPP.
- **Problem:** Some seccomp profiles deny unknown syscalls with EPERM (older Docker defaults, systemd `SystemCallFilter=`), so publishing fails without trying the link. Flatpak is not affected, and the storage probe catches most other cases before a render starts.
- **Fix:** Fall back on any errno except EEXIST. The link fallback also refuses to replace, so this is safe.
- **If we skip it:** Rare failures outside the Flatpak.

**9. On shared network folders, one machine can delete another machine's live export folder** (`_scratch.py:65`)
- **What this is:** The sweep deletes job folders whose `flock` it can take.
- **Problem:** On sshfs, SMB through FUSE, or NFS with `nolock`/`local_lock=flock`, `flock` only works within one machine. Two machines exporting into one shared folder can delete each other's in-progress job.
- **Fix:** Write the hostname or boot ID into the marker, and sweep only matching markers.
- **If we skip it:** Uncommon, but it destroys a running export.

**10. A cleanup error can mark a successful export as failed** (`runner.py:87`, `_scratch.py` `_remove_directory`)
- **What this is:** Scratch removal runs in `finally` and re-raises errors other than file-not-found.
- **Problem:** If removal hits EACCES or EIO after the worker has already published, the export is reported as failed although the file is complete.
- **Fix:** In that `finally`, log removal errors instead of raising them.
- **If we skip it:** Misleading failures and needless re-renders.

**11. The docs still describe the deleted `proxy.py`** (`docs/ARCHITECTURE.md:24`, `docs/DEVELOPMENT_HANDOFF.md:174, 227`, `docs/LLM_SUMMARY.md:209`)
- **What this is:** Finding 14 deleted `proxy.py`.
- **Problem:** The handoff, which AGENTS.md says to read first, still links to the file and says the proxy paths "still exist".
- **Fix:** Delete those lines or mark them as removed.
- **If we skip it:** The next agent will look for code that is gone.

### Nice to have

**12. The "cache must not be in the source folder" check is skipped for `%` folders** (`renderer.cpp:1102-1104`)
- **What this is:** The check compares the cache folder with the parent folder of the escaped `--input` pattern.
- **Problem:** For `/p/Sun 100%`, that parent is `/p/Sun 100%%`, which never matches the real folder, so the check is bypassed. The app chooses the cache root itself, so the impact is low.
- **Fix:** Undo the `%%` escape before comparing, or do the check in Python with `sequence.directory`.

**13. A second `complete()` call overwrites the first error** (`gui_control.py:173-183`, `285-287`)
- **What this is:** `complete()` only checks the operation ID before recording the result.
- **Problem:** `_export` can replace a specific failure message with "GUI export was not admitted". This is mostly unreachable today.
- **Fix:** Return early when `operation['state'] != 'running'`.

**14. Early returns can leave a bridge operation running forever** (`app.py:2215-2218`, `1496-1498`)
- **What this is:** `_write_project` and `_request_scan` sometimes return without calling `completion`.
- **Problem:** The bridge would stay busy until restart. Current busy checks appear to make this unreachable.
- **Fix:** Call `completion(None, "...")` on each early return.

**15. `errno` is read after other calls** (`renderer.cpp:704-706`)
- **What this is:** The error code is built while two `fs::path` values are copied, in an unspecified order.
- **Problem:** Those allocations may change `errno`, so the wrong error could be reported. Unlikely with glibc.
- **Fix:** Save `int error = errno;` right after the syscall.

**16. Frame numbers just below the cap may still break FFmpeg** (`engine.py:261`)
- **What this is:** The scan accepts numbers up to 2147483647.
- **Problem:** FFmpeg's image2 range search adds offsets to the start number as `int`, which can overflow near the maximum. This has not been run.
- **Fix:** Use a lower cap, or add one guarded native test at the boundary.

**17. A relative `XDG_CONFIG_HOME` still depends on the launch folder** (`presets.py:36`, `crop_presets.py:28`)
- **What this is:** Any non-empty value is used as the config root.
- **Problem:** The XDG spec says to ignore relative values. A relative one moves the presets with the launch folder.
- **Fix:** Use the value only when `Path(v).is_absolute()`.

## Note: a deliberate difference from the first audit

Finding 12 of the first audit suggested allowing a save when `overwrite` is true. The team kept the conflict for a bound file that changed on disk, even after the user confirms Save As onto the same path. That is a reasonable, documented choice (`AUDIT_SHOULD_FIXES.md`), so it is not listed as a finding. If users hit it with sync clients, create a fresh `ProjectFile(path)` at `app.py:2225` when `overwrite` is true.

**Verdict:** The remediation is real and well tested. Fix new 1–3 next, since 2 and 3 are regressions the fixes introduced, then add the native test shim (4).

**Lean:** nothing new to delete.

**Not checked:** Nothing was built or run except the two pure test files. The native rename, `%` render and scratch tests were read, not executed. The symlink-swap timing (new 1 and 5) and the cross-machine `flock` behavior (new 9) come from reading and kernel semantics, not reproduction. The other work since the first audit (M7 packaging scripts, UI revisions, framing transfer) was out of scope and not reviewed.
