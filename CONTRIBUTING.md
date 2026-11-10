# Contributing

Thanks for helping improve Timelapse Maker.

## Setup

Install GTK 4, libadwaita, PyGObject, FFmpeg, and pytest through your system package manager. Optional monitoring support uses `psutil`.

Run the app from source:

```bash
python -m timelapse_maker.app
```

Run checks:

```bash
python -m compileall timelapse_maker
pytest
```

## Code Guidelines

- Keep application changes in `timelapse_maker/`.
- Keep engine behavior testable without launching GTK.
- Keep FFmpeg command construction in `timelapse_maker.engine`.
- Keep subprocess progress and cancellation in `timelapse_maker.runner`.
- Avoid adding dependencies unless they remove more complexity than they add.

## Docs Guidelines

Update the [user guide](docs/USER_GUIDE.md) when user-visible behavior changes and the [packaging guide](docs/PACKAGING.md) when build or release steps change. Track proposed features in the [workflow roadmap](docs/WORKFLOW_ROADMAP.md).

## Pull Request Checklist

- Tests pass.
- The app still launches from source.
- New sequence detection or FFmpeg behavior has a small test.
- README or docs are updated for user-visible changes.
