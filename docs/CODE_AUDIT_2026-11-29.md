# Code audit: 29 November 2026

Remediation status: findings 1–3 were subsequently fixed and validated; see [must-fix remediation](AUDIT_MUST_FIXES.md). The original review below is retained unchanged.

Branch `codex/shared-operations`, uncommitted working tree on top of `e0c8296`. This is a read-only review. Nothing was built, rendered or run.

**What this repo does:** Timelapse Maker turns folders of numbered photos into timelapse videos. A GTK desktop app, a command-line tool (CLI) and a local MCP server for AI agents all share one Python layer that holds the project state (crop, timing, framing edits), saves it to `.tlmaker` files, and hands rendering to a C++ worker built on the FFmpeg libraries.

**Load assumed:** one person on one Linux desktop. The GUI, the CLI and an MCP agent may touch the same project at the same time. A catalog can be large (the test catalog has 11,023 photos in 19 sequences).

**How it was reviewed:** The handoff doc was read first. Three review agents then each took one area: project saving and storage, the native renderer and job runner, and the CLI/MCP/GUI bridge. The engine, timing, retime, deflicker and crop math were reviewed directly. Every Must-fix and the top Should-fix findings were checked against the source.

## Must fix

**1. Exports and new project saves fail on SD cards and USB drives** (`native/renderer.cpp:674-679`, `_storage.py:29-32`, `rendering.py:134-137`)
- **What this is:** When you are not overwriting a file, the app publishes the finished file with a *hard link* (a second directory entry for the same file) and then deletes the temporary file.
- **Problem:** exFAT and FAT32, the usual formats for SD cards and USB drives, do not support hard links. The link fails after the whole video has been encoded, and the temporary file is then deleted. A first Save As of a project fails the same way. The pre-render storage check only tests writing and free space, so it does not catch this.
- **Fix:** In C++, publish with `renameat2(..., RENAME_NOREPLACE)` and fall back to the link only on `EINVAL`. In Python, catch `EPERM`/`ENOTSUP` from `os.link` and fall back to `os.open(path, O_CREAT|O_EXCL|O_WRONLY)`. Add one test that mocks `os.link` raising `EPERM`.
- **If we skip it:** Users lose hours of rendering when they export straight to a card, and saving a new project there fails.

**2. A `%` in a folder or file name breaks export and playback** (`engine.py:37-38`, used by `native.py` `--input`)
- **What this is:** `Sequence.pattern` builds an FFmpeg input pattern such as `folder/IMG_%04d.jpg`.
- **Problem:** FFmpeg reads every `%` in the whole path as a placeholder. A folder called `Sunset 100%` fails to open, and `a%%b` quietly points at a different path. Still previews work because they turn pattern parsing off, so the problem only shows up when you export or play.
- **Fix:** Escape the fixed parts: `str(directory / prefix).replace('%', '%%')` and the same for the suffix. Add one test with a `%` in the folder name.
- **If we skip it:** Any project in such a folder can be previewed but never exported.

**3. GUI-bridge Save can overwrite an exported video with project data** (`gui_control.py:227-239`; also `cli.py:339`)
- **What this is:** The MCP/automation `gui_file save` action saves the project to a path.
- **Problem:** It does not check for the `.tlmaker` extension. The MCP `project_save` does (`automation.py:234`). An agent calling `save path=/out/clip.mp4 overwrite=true` replaces the finished video with JSON. CLI `create` has the same gap.
- **Fix:** Put the `.tlmaker` check once in `ProjectFile.save` in `operations.py`, so every adapter gets it, and delete the per-adapter copy.
- **If we skip it:** One wrong agent call destroys an export.

## Should fix

**4. A legacy preset folder can stop the app starting or break all presets** (`presets.py:210-219`, called from `app.py:114`)
- **What this is:** On every GUI start, the app copies `./timelapse_presets/*.json` from the *current working directory* into the preset library.
- **Problem:** It skips all the checks the library uses (names, case collisions, size, UTF-8). A file named `4K (fast).json` makes every later preset listing fail in the GUI, CLI and MCP. A non-UTF-8 file raises an exception before the window is created, so the app does not open.
- **Fix:** Copy through `restore_export_preset(path.stem, contents)` and catch `(OSError, ValueError)` for each file. Better still, delete the import if nobody still needs it.
- **If we skip it:** Launching from the wrong folder can quietly break presets or the app.

**5. Every save makes the file private (mode 0600)** (`_storage.py:21-30`)
- **What this is:** Saves write to a temporary file, then rename it into place.
- **Problem:** Python creates temporary files as 0600, so a shared 0644 project becomes owner-only after one save. The persistence review confirmed this by running it.
- **Fix:** Before the rename, `os.fchmod(fd, stat.S_IMODE(old.st_mode))` when the target exists, or `0o666 & ~umask` when it does not.
- **If we skip it:** Shared or group projects stop being readable by others.

**6. Saves can be lost on power failure** (`_storage.py:28-32`)
- **What this is:** The save flushes the temporary file to disk, then renames it.
- **Problem:** The folder is never flushed, so the rename itself may not reach the disk. After a crash, the old project (or nothing) can come back although the app said "Saved".
- **Fix:** After the rename or link, `fd = os.open(parent, os.O_RDONLY | os.O_DIRECTORY); os.fsync(fd); os.close(fd)`.
- **If we skip it:** Rare, but a confirmed save can silently roll back.

**7. The GUI bridge trusts file limits sent by the connecting client** (`gui_bridge.py:146-153`, `gui_control.py:99`)
- **What this is:** The GUI's socket (only when `TIMELAPSE_GUI_SOCKET` is set) accepts requests from processes running as the same user.
- **Problem:** Each request carries its own `read_roots`/`write_roots` (the folders it may touch), and the GUI accepts them. A client can send `write_roots:["/home/u"]` and save over any file the GUI can reach. `docs/MCP.md` says the server's roots are enforced. Inside the Flatpak this hands home-folder write access to whatever can reach the socket.
- **Fix:** Have the GUI read its own maximum roots at startup and accept only client roots that fall inside them. If you keep the current behavior, correct the doc.
- **If we skip it:** The bridge is a way around the sandbox.

**8. A leftover socket file stops the next GUI launch** (`app.py:220-224`, `gui_bridge.py:206-223`)
- **What this is:** The bridge starts inside the window constructor, with no error handling.
- **Problem:** After a crash or kill, the socket file stays on disk. The next launch with the same variable fails with "address in use" inside `MainWindow.__init__`, so no window appears.
- **Fix:** Catch `OSError`/`ValueError` around `start()` and show a toast. Optionally, if connecting gets "connection refused" on a socket you own, delete it as stale.
- **If we skip it:** After one crash, the app will not open until someone deletes the file by hand.

**9. A cancelled scan can leave the bridge permanently "busy"** (`app.py:1288-1300`, `gui_control.py:46-50`)
- **What this is:** A bridged open/import/relink waits in `_scan_pending`.
- **Problem:** `_cancel_scan` drops the pending request without calling its completion. The bridge's operation stays "running", so every later `gui_edit`/`gui_file` call fails with "GUI is busy" until a restart. This was found by reading; the timing needed to trigger it was not reproduced.
- **Fix:** In `_cancel_scan`, call `completion(None, "File operation was cancelled.")` before dropping the request.
- **If we skip it:** Agent automation of the GUI stops working until the app restarts.

**10. One bad byte in worker output can hang or fail an export** (`runner.py:93-100`)
- **What this is:** `FFmpegRunner` runs every native export, analysis and still. It decodes the worker's output as strict UTF-8.
- **Problem:** A non-UTF-8 byte, for example from a Latin-1 folder name in a log line, raises an error in the reader thread. The thread stops reading stderr. Once the pipe fills, the worker blocks and the export hangs. `PreviewWorkerRunner` already avoids this.
- **Fix:** Add `errors="replace"` to that `Popen`. One word.
- **If we skip it:** Rare folder names freeze exports.

**11. Scratch folders are never cleaned up after a crash** (`runner.py:62-85`, `native.py:69`, `combined.py:55`)
- **What this is:** Exports write to a hidden `.ptm-job-<uuid>` folder next to the output, and combined exports copy curves into `combined-*` folders.
- **Problem:** Cleanup only runs in `finally` blocks. If the app is killed or runs out of memory mid-export, a partial video stays hidden in the user's output folder, plus up to 5 GiB of curves in the cache. Nothing ever sweeps them.
- **Fix:** Hold a file lock (`flock`) inside each job folder while it runs. At export start, delete sibling job folders whose lock can be taken. Playback already does exactly this for its sessions.
- **If we skip it:** Disk space slowly disappears in hidden folders.

**12. A deleted project file cannot be saved again, and old files accept duplicate entries** (`operations.py:354-356`, `project.py:426-447`)
- **What this is:** Save compares the file on disk with a fingerprint taken at load time.
- **Problem:** If the file was deleted outside the app, every save to that path raises a "changed on disk" conflict, even a Save As the user confirmed. Separately, duplicate `crops`/`timings` entries load silently (last one wins), while duplicate entries in the other four sections are rejected.
- **Fix:** Allow the save when the file is gone or `overwrite` is true. Reject duplicate crop/timing references the same way the other sections do, and add one test.
- **If we skip it:** Users get stuck with an unsaveable project after tidying files.

**13. Crop presets move to the current folder when `XDG_CONFIG_HOME` is empty** (`crop_presets.py:28`)
- **What this is:** It looks up the config folder with `os.environ.get(..., default)`.
- **Problem:** An empty `XDG_CONFIG_HOME=` gives `''`, so crop presets resolve relative to wherever the app was launched. Export presets (`presets.py:36`) handle this correctly.
- **Fix:** `os.environ.get('XDG_CONFIG_HOME') or Path.home() / '.config'`.
- **If we skip it:** Crop presets appear and disappear depending on the launch folder.

**14. Dead code, including a second relink rule that skips identity checks** (`operations.py:503-534, 555-578`, `project.py:301-304, 559-576`, `presets.py:222-232, 281-291`, `proxy.py`, `playback.py:153`)
- **What this is:** These were found by searching the whole tree, tests and meson included:
  - `ProjectSession.relink` and `project.relink_path`: an old relink with no source-identity check. Production uses `relink.apply_relink`.
  - `ProjectSession.set_straighten/set_warp/set_lens/set_timing`: copies of `apply_edit` without its normalisation.
  - `presets.save_preset/load_preset/find_preset/list_presets`: `save_preset` writes with no lock or name rules.
  - `proxy.py`: still installed by `meson.build:50`.
  - `PlaybackSession.building`.
- **Problem:** Tests only exercise the old paths, so they pass while the real paths go untested. Anyone reusing them gets weaker checks.
- **Fix:** Delete them and point their tests at `apply_relink`/`apply_edit`.
- **If we skip it:** Roughly 350 lines to keep in sync, two of which bypass safety checks.

## Nice to have

**15. Edits and saves get slow with many clips** (`operations.py:66-67, 305-308, 590-593`)
- **What this is:** Every edit, save and scan validates each clip.
- **Problem:** Each validation searches lists linearly and rebuilds override dicts. At about 1,000 clips that is roughly 10⁷ steps per edit. 19 sequences are fine.
- **Fix:** Build a set of references and a reference-to-sequence dict once per call and pass them in.
- **If we skip it:** Only very large catalogs feel it.

**16. The same preview-target code is in two adapters** (`cli.py:386-400`, `automation.py:363-376`)
- **What this is:** Both files work out which clip and frame to preview with identical code.
- **Problem:** The copies agree today, but this breaks the project's rule that all adapters share one operations layer.
- **Fix:** Move it into one `operations.preview_target(...)` function.
- **If we skip it:** The CLI and MCP will drift apart over time.

**17. The bridge client can report failure after the GUI succeeded** (`gui_bridge.py:176` vs `:230`)
- **What this is:** The client and the server each allow 5 seconds per request.
- **Problem:** The server's 5 seconds start later than the client's. An action taking about 4.9 s is applied, but the client reports a timeout.
- **Fix:** Give the client `REQUEST_TIMEOUT + 1`.
- **If we skip it:** Confusing errors on slow actions.

**18. The socket path is rejected on Fedora Atomic desktops** (`gui_bridge.py:25-27`)
- **What this is:** The bridge refuses any socket path with a symlink above it.
- **Problem:** On Silverblue, Kinoite or Bazzite, `/home` is itself a symlink, so the documented home-folder socket path always fails. This comes from platform knowledge; it was not tested on such a machine.
- **Fix:** Check owner and 0700 mode on `path.parent.resolve()`, and keep the symlink checks on the socket file itself.
- **If we skip it:** The bridge cannot be used on those systems.

**19. Very long frame numbers fail with an unclear "stoi" error** (`engine.py:250`, `renderer.cpp:1012`)
- **What this is:** Scanning accepts any length of trailing digits as the frame number.
- **Problem:** Names like `IMG_20231105123045.jpg` give numbers above the C++ `int` limit. The scan accepts them and the export fails with "stoi".
- **Fix:** Reject numbers above 2147483647 in `split_name_number` with a clear message.
- **If we skip it:** A rare, confusing failure.

**20. Closing playback during an export waits for the whole export** (`playback.py:115-117, 245-249`)
- **What this is:** A queued prefetch waits on the shared decode lock before it checks for cancel.
- **Problem:** If an export holds the lock, `close()` blocks until the export ends, and the playback lease stays held.
- **Fix:** Check for cancel before taking the lock, or use a timed acquire in a loop that re-checks it.
- **If we skip it:** Playback can hang behind an export.

Three smaller findings were left out: lock files left next to projects, a stale `errno` in `Output::write`, and two unused imports.

**Verdict:** The core is solid. Atomic publishing, the memory limits, the MCP file scope and the timing math all held up. Fix 1 first, because exporting to an SD card is common and loses the whole render, then 2 and 3.

**Lean:** about −350 lines possible (plus their now-pointless tests), no dependencies to remove.

**Not checked:** Most of `app.py` (3,500 lines) outside the bridge, scan, save, crop and export snippets. The HIP backend. The GTK editors beyond the crop/deflicker drag code. Whether the filter-graph output frame counts match `TimingMap`. Nothing was built or run: no tests, renders or GUI. Findings 9, 11, 18 and 20 come from reading and were not reproduced. The exFAT failure in finding 1 is standard filesystem behavior, but it has not been tried on real hardware.

## Remediation update — 29 November 2026

Findings **1–3** are covered by [must-fix remediation](AUDIT_MUST_FIXES.md). Findings **4–14** are addressed by [should-fix remediation](AUDIT_SHOULD_FIXES.md), with 159 guarded checks passing. That record includes the conservative persistent-preview scratch exception and remaining filesystem/durability limits. Original findings above are retained as the audit record. Findings **15–20** are addressed by [final numbered remediation](AUDIT_FINAL_FINDINGS.md), with 120 guarded checks passing. All 20 numbered findings have source remediation records with their documented qualification limits; the [development build now includes these updates](AUDIT_INSTALLED_BUILD.md), with ten installed smoke checks passing; foundation remains unchanged/default.
