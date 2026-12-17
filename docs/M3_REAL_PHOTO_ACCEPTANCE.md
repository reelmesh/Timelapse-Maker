# M3 real-photo browsing and recovery acceptance

This continuation checks the supplied local catalog against the shared GUI, CLI and MCP implementation. It keeps original media read-only and performs moved/partial/ambiguous recovery on three copied photos. It does not change the schema, native renderer or installed application.

## Coverage

| Check | Scope |
| --- | --- |
| Metadata | All 11,023 original photos in 19 sequences; unchanged full stat inventories before/after; 57 first/middle/last header comparisons against the independent Pillow reader |
| Browsing | Cancelled import cannot populate a replacement workspace; scroll the entire catalog; first/middle/last in every sequence must reach GTK render submission; rapid slider traversal covers every source index while intermediate decode requests may be cancelled/coalesced |
| Stale display state | Record superseded completions and compare loaded-source provenance with the texture submitted by the source viewer; callback failures are checked outside GLib callbacks |
| Viewer/workspace | Actual normal, compact and maximized screens with real metadata; brief playback on a 115-photo real sequence; 1:1 source tiles, pan/Fit, crop/history invariance and save/reopen |
| Recovery | Three copied photos: offline continuation, partial rejection, explicit ambiguous choice, changed-candidate/stale-revision rejection, Undo/Redo and save/reopen through actual GUI, CLI subprocess and real stdio MCP |
| Parity | Recovered documents/UUIDs/edits/inclusion/output mode match; GUI preview pixels match before/after; CLI/MCP source-region PNG bytes and metadata match |

The supplied files are all **4592×2584, 8-bit MPO/JPEG**, with two embedded images and Panasonic DMC-G7 capture metadata. MPO counts are metadata only; this does not add multi-image editing. Full-catalog header inspection read at most **835 bytes per file**, with no parse failures or source changes. Its measured p99 header latency was **1.154 ms**. The independent check compares selected capture fields, dimensions, format and MPO image counts; the original raw report's `capture_tags_checked` field counts available EXIF entries, not every independently asserted tag.

## Fixes found during acceptance

Shared relinking previously retained the broad candidate-search folder as the import root. On reopening a recovered project, rejected sibling copies could therefore become new clips. The root now follows explicit chosen directories and the original relative layout. It is cleared when the layout splits/changes, when its scan scope would include rejected candidate references, or when inference would leave the explicitly chosen search folder. With no common import root, registered source folders remain available. A partially recovered root is retained until its own clips move; an external clip intentionally left offline does not prevent updating a fully recovered root.

The actual 1:1 screenshot also exposed disappearing Source controls. The geometry helper changed a status label while GTK was snapshotting its parent, invalidating the controls' render nodes. Geometry is now read-only, and status labels update before redraw or when detail results arrive. The regression checks both the pure helper boundary and an actual rendered controls row.

## Safeguards and evidence

The qualification reuses the existing CPU native candidate and guarded Flatpak/Wayland environment. Media work is sequential. App limits remain 1,280 MiB soft / 2,048 MiB hard, zero swap, 1,536 MiB early stop, with AC power, host/GPU headroom, a 5 GiB disk reserve and bounded deadlines. Original media is explicitly mounted read-only. Source/test hashes are frozen during each run.

The evidence record is `benchmarks/engine/m3-real-photo-validation-2026-11-28.json`. Raw reports, source hashes, logs, copied fixtures and screenshots are under ignored `build-native-m3-real/qualification/`. The first successful browsing/recovery runs are retained alongside final checks after the discovered fixes.

## Results

**251 focused regressions and seven distinct guarded checks pass:** two metadata checks, catalog browsing, real playback/workspace, real GUI/CLI/MCP recovery and two existing synthetic viewer regressions. The final catalog run imports in 1.108 s, verifies 57 distinct source images across 84 render submissions, and rejects 598 stale completions. Slider submission p99 is 0.84 ms; normal-phase heartbeat maximum is 66.42 ms. These measure navigation submission and event-loop responsiveness, not full-resolution decode latency or playback cadence.

Final browsing peaks at **384.391 MiB** charged memory. The campaign maximum is **1,280.5 MiB** during full-catalog metadata inspection, with expected soft reclaim and no hard-limit/OOM/swap event or guard stop. Host-level cleanup finds no media/MCP workers or nonempty private scratch. Final source hashes and the unchanged native candidate/installed commit are recorded.

The combined `final-gui` attempt contains four passing checks and one catalog screenshot failure because GTK had not finished allocating after a scroll. The capture helper now waits up to two seconds for readiness; that failed case passes separately in `final-browsing`. Both attempts are retained; the failed combined attempt is not represented as an all-green run. Actual compact framing, maximized scrolled metadata and the corrected 1:1 Source controls were inspected against the existing composition; user visual acceptance remains separate.

## Remaining boundaries

This is local Linux/CPU acceptance of the supplied MPO/JPEG catalog. It is **not** a fresh pixel decode/export of all 11,023 files: all headers and navigation indices are covered, with representative settled/render-submitted frames and brief real playback. Earlier complete headless pixel/export qualification remains separate evidence in [Larger workloads](LARGER_WORKLOADS.md).

The subsequent [format/local-storage/session continuation](M3_FORMAT_STORAGE_SESSION.md) covers photo-derived alternate formats, local failure/recovery and ten minutes of GUI/MCP lifecycle checks. User visual acceptance, sustained cadence/longer durations, camera-native alternate source families and physical removable/network storage remain open. No GPU, other operating system, installed package, GUI-attached MCP or release qualification is claimed. Follow the implementation plan: retain these explicit M3 limits and the shared operation approach when proceeding to M4 framing, M5 timelines and M6 delivery/Preferences/full automation.
