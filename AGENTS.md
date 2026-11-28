# Timelapse Maker: development instructions

## Start here

Read `docs/DEVELOPMENT_HANDOFF.md` before substantial work. It separates implemented behavior, approved designs, validated artifacts, unfinished features and historical documentation. Verify the current branch/status and relevant source before acting; do not reconstruct the application from an older release bundle or stale roadmap paragraph.

## Agent delegation is an explicit user requirement

**Use agents proactively to accelerate development. Delegate implementation, not only reviews.** The user specifically requested this working method after development became too sequential.

- For a task with independent workstreams, assign substantive, bounded tasks to available agents early. Examples: shared operations, a CLI adapter, a Preferences module, focused tests, or native reference logic after its interface is agreed.
- The primary agent owns integration and completion. It should keep a concrete workstream of its own while agents implement other parts. Spawning agents only to summarize code while the primary writes every feature does not satisfy this requirement.
- Give every agent an objective, owned files, interface assumptions, acceptance checks and forbidden overlaps. Require a report of changed files, checks run, failures and remaining limits.
- Agree shared interfaces before parallel implementation. Give each shared file one writer at a time, especially `timelapse_maker/app.py`, `project.py`, `engine.py` and `native/renderer.cpp`. Transfer ownership explicitly when necessary.
- Use independent review on consequential changes after implementation. Integrate completed work promptly instead of leaving it as disconnected proposals.
- If meaningful work cannot be split, or agent tools are unavailable, say why briefly and continue. Do not fabricate agent activity or create pointless subtasks for a one-line change.
- Use the available concurrency slots sensibly. A useful pattern is primary/integrator plus two implementation agents and one test/review agent; adjust to actual availability and dependencies.

## Heavy workloads remain sequential

**Only one resource-intensive workload may run at a time across the whole team.** This includes substantial builds, native/media integration suites, FFmpeg rendering/decoding, CUDA/HIP tests, GUI performance tests and long soaks.

- The primary owns this queue and runs the job or explicitly grants one agent the execution slot. Agents must not independently start broad tests, builds, renders or benchmarks.
- During a heavy run, other agents may inspect code, author tests/docs or implement unrelated work in assigned files. Freeze the source, payload, inputs and diagnostic scripts under qualification; do not edit them underneath a running test.
- Preserve the established memory, swap, disk, power and GPU safeguards. Never raise limits, disable a guard, deliberately exhaust memory, flush global caches or modify original photos to make a check pass.
- Do not blindly execute `packaging/check-native.sh`, a force-clean build or a full test suite: build-time Meson tests and some pytest cases deliberately exercise memory failure. Follow the handoff's safe testing guidance.
- Repeat expensive qualification when a change, failure, user request or release gate justifies it. Do not substitute another unchanged soak for implementing the remaining approved product features.

## Shared workspace and product rules

- Inspect `git status` first. Preserve user work; no reset/clean, old-archive restore, force-push or implicit release. Commit/push only within the user's authorization.
- Agents normally share one working tree. Do not assume their edits are isolated, stage another agent's unfinished work, or launch conflicting jobs in separate worktrees.
- Follow the approved designs in `docs/design/README.md` and later interaction decisions in `docs/WORKFLOW_ROADMAP.md`. Compare actual UI with designs; an approved mock-up is not implemented functionality.
- Preserve image precision and bounded processing. Reuse the existing immutable project model, validation, atomic storage, timing map and native worker instead of introducing parallel implementations.
- GUI, user-facing CLI and MCP must consume the same application operations. The internal native-worker protocol is not a completed user-facing CLI/MCP layer.
- Separate files remain the default; Sequences owns combined mode and ordering. Export pauses/releases playback, disables Play while preparing/rendering and never automatically restarts playback.
- Keep the application focused on timelapse work. Linux GUI is Wayland-only; AMD, Windows/macOS and other unqualified capabilities must not be advertised as tested.

## Completion

Deliver a complete, reviewable slice: behavior, appropriate tests, persistence/history, failure handling, documentation and actual-screen comparison when visible UI changes. State what changed, what was verified, and what remains unqualified. Update the handoff when its current-state or next-step guidance materially changes.
