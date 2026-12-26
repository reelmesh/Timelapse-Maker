"""Guarded format 24 migration check for two separate CPU renderer installations.

Run `baseline OLD` under the frozen format 24 application, `upgrade NEW` under
the candidate, `rollback NEW` under the frozen application, then `compare OLD NEW`
on the host with ffmpeg and ffprobe. Use fresh directories visible to both builds.
Only the first two commands create files. No native work runs during pytest.
"""
import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import struct
import subprocess
import zlib


SIZE = (128, 72)
COUNT = 12
# TimingMap.source_index for every output frame, recorded by the format 24 reader.
EXPECTED = {"Dawn_": [1, 2, 3, 6, 7, 8, 9, 10, 10, 10, 10], "Lock_": list(range(COUNT))}


def _chunk(tag, data):
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data))


def _photo(shift):
    """RGB16 ramps and textured colour patches. Scroll only the Dawn take."""
    w, h = SIZE
    header = struct.pack(">IIBBBBB", w, h, 16, 2, 0, 0, 0)
    rows = bytearray()
    for y in range(h):
        rows.append(0)
        for i in range(w):
            x = (i + shift) % w
            patch = ((x // 16 + y // 12) % 3) * 16000
            rows.extend(struct.pack(">HHH", 4096 + 400 * x, 5000 + 720 * y,
                                    5000 + patch + ((x * 947 ^ y * 371) % 12000)))
    # One stored deflate block gives the same source fingerprint on all zlib versions.
    block = b"\x78\x01\x01" + struct.pack("<HH", len(rows), 65535 - len(rows)) + rows
    data = block + struct.pack(">I", zlib.adler32(rows))
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header) + _chunk(b"IDAT", data) + _chunk(b"IEND", b"")


def materialize(root):
    """Bind the frozen serialized_project_text fixture to a new local shoot."""
    photos, output = root / "photos", root / "output"
    photos.mkdir()
    output.mkdir()
    template = Path(__file__).with_name("legacy.tlmaker").read_text(encoding="utf-8")
    data = json.loads(template.replace('"@photos@"', json.dumps(str(photos)))
                      .replace('"@output@"', json.dumps(str(output))))
    static = _photo(0)
    for clip in data["clips"]:
        prefix = clip["reference"]["prefix"]
        frames, samples = [], []
        for i in range(COUNT):
            name = f"{prefix}{i + 1:04}.png"
            raw = static if prefix == "Lock_" else _photo(5 * i)
            (photos / name).write_bytes(raw)
            frames.append([name, len(raw)])
            if i in (0, COUNT // 2, COUNT - 1):
                samples.append([name, sha256(raw).hexdigest()])
        clip["source"] = {"frames": frames, "samples": samples}
    path = root / "shoot.tlmaker"
    with path.open("x", encoding="utf-8") as handle:
        json.dump(data, handle, indent=2)
    return path


def clock(project, sequences):
    from timelapse_maker.engine import TimingMap
    from timelapse_maker.project import SequenceRef

    frames = {}
    for seq in project.ordered_sequences(sequences):
        timing = TimingMap(project.settings_for(SequenceRef.of(seq)), seq.frame_count)
        frames[seq.prefix] = [timing.source_index(i) for i in range(timing.output_frames)]
    return frames


def _open(path):
    from timelapse_maker.operations import ProjectSession, scan_project

    session = ProjectSession.open(path)
    session.set_catalog(scan_project(session.current))
    if list(clock(session.current, session.sequences).items()) != list(EXPECTED.items()):
        raise ValueError("Selection order or source frame clock changed.")
    return session


def _run(command, root):
    os.environ["TIMELAPSE_BACKEND"] = "cpu"
    from timelapse_maker.project import PROJECT_VERSION
    from timelapse_maker.rendering import render_project
    from timelapse_maker.runner import FFmpegRunner

    if (command == "upgrade" and PROJECT_VERSION < 26) or (command != "upgrade" and PROJECT_VERSION != 24):
        raise ValueError(f"Wrong reader for {command}, imported format {PROJECT_VERSION}.")
    if command == "rollback":
        backup, = root.glob("shoot.v24-*.tlmaker")
        _open(backup)
        print(f"Format 24 reader reopened {backup.name} with the original timeline.")
        return
    root.mkdir()
    path = materialize(root)
    original = path.read_bytes()
    session = _open(path)
    options = {}
    if command == "upgrade":
        session.save(allow_upgrade=True)
        if session.file.backup_path.read_bytes() != original:
            raise ValueError("Pre-upgrade backup changed.")
        session = _open(path)
        options["full_verification"] = True
    result = render_project(session.current, session.sequences, root / "output", FFmpegRunner(),
                            root / "cache", name_template="{sequence}", log=print, **options)
    if not result.success or len(result.completed) != len(EXPECTED):
        raise ValueError(result.message)
    if command == "baseline" and path.read_bytes() != original:
        raise ValueError("Reference render changed the format 24 project.")
    print(f"Reader format {PROJECT_VERSION} exported {[p.name for p in result.completed]}")


def _decoded(movie, count):
    info = subprocess.check_output([
        "ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
        "stream=codec_name,pix_fmt,width,height,avg_frame_rate,time_base:frame=pts", "-of", "json", movie,
    ], timeout=30)
    probe = json.loads(info)
    stream, = probe["streams"]
    if (stream["codec_name"] != "ffv1" or stream["pix_fmt"] != "gbrp16le"
            or stream["avg_frame_rate"] != "24/1" or len(probe["frames"]) != count
            or (stream["width"], stream["height"]) not in (SIZE, (96, 54))):
        raise ValueError(f"Unexpected stream or duration for {movie.name}: {probe}")
    raw = subprocess.check_output([
        "ffmpeg", "-nostdin", "-v", "error", "-threads", "1", "-i", movie, "-map", "0:v:0",
        "-frames:v", str(count + 1), "-fps_mode", "passthrough", "-pix_fmt", "rgb48le", "-f", "rawvideo", "-",
    ], timeout=30)
    step = stream["width"] * stream["height"] * 6
    if len(raw) != count * step:
        raise ValueError(f"Wrong decoded frame count for {movie.name}.")
    return probe, [raw[i:i+step] for i in range(0, len(raw), step)]


def _compare(old, new):
    # Keep the decoders outside both installations so the same binary sees both exports.
    for prefix, frames in EXPECTED.items():
        before, = (old / "output").glob(prefix + "*.mkv")
        after = new / "output" / before.name
        meta_a, rgb_a = _decoded(before, len(frames))
        meta_b, rgb_b = _decoded(after, len(frames))
        if meta_a != meta_b:
            raise ValueError(f"Stream parameters or timestamps changed for {before.name}.")
        changed = [i for i, (a, b) in enumerate(zip(rgb_a, rgb_b)) if a != b]
        if changed:
            raise ValueError(f"RGB16 samples changed for {before.name} at output ticks {changed}.")
        print(f"{before.name} · {len(frames)} identical RGB16 frames and timestamps · "
              f"SHA256 {sha256(b''.join(rgb_b)).hexdigest()}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("baseline", "upgrade", "rollback", "compare"))
    parser.add_argument("root", type=Path)
    parser.add_argument("candidate", type=Path, nargs="?")
    args = parser.parse_args()
    if (args.command == "compare") != bool(args.candidate):
        parser.error("Provide two run directories for compare and one for any other command.")
    if args.command == "compare":
        _compare(args.root.absolute(), args.candidate.absolute())
    else:
        _run(args.command, args.root.absolute())
