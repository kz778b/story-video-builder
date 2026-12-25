"""Assemble job video: images in job/images (serial order) + narration, fade transitions.
Image durations come from voice_job/status.json chunk seconds (+0.2s pause).
If image count != chunk count, total narration time is split evenly."""
import json, subprocess, sys, zipfile
from pathlib import Path

EXTS = {".png", ".jpg", ".jpeg", ".webp"}
SHIFT = 1.0
FADE = 0.5
WINDOWS_COMMAND_LIMIT = 32767


def extract_download_zip(images_dir: Path) -> list[Path]:
    downloads = Path.home() / "Downloads"
    zips = sorted(downloads.glob("*.zip"), key=lambda p: p.stat().st_mtime, reverse=True)
    for z in zips[:5]:
        try:
            # Zip entry order is Flow's generation order; never sort by
            # filename (descriptive names sort into the wrong scene order).
            names = [n for n in zipfile.ZipFile(z).namelist()
                     if Path(n).suffix.lower() in EXTS]
        except zipfile.BadZipFile:
            continue
        if names:
            with zipfile.ZipFile(z) as zf:
                for i, name in enumerate(names, 1):
                    target = images_dir / f"{i:03d}{Path(name).suffix.lower()}"
                    target.write_bytes(zf.read(name))
            print("extracted", z.name, len(names), "images")
            break
    return sorted(p for p in images_dir.glob("*") if p.suffix.lower() in EXTS)


def compute_durations(job: Path, voice: Path, images: list[Path]) -> list[float]:
    status_path = voice / "status.json"
    if not status_path.exists():
        status_path = voice / "status_colab.json"
    status = json.loads(status_path.read_text(encoding="utf-8"))
    chunk_durs = [float(c.get("seconds", c.get("duration_seconds", 4))) + 0.2
                  for c in status["chunks"]]
    vp_path = job / "visual_prompts.json"
    beat_durs = []
    if vp_path.exists():
        beat_durs = [float(it.get("seconds", 4)) for it in
                     json.loads(vp_path.read_text(encoding="utf-8"))]
    if len(images) == len(beat_durs) and beat_durs:
        durations = beat_durs
        print("beat durations", durations)
    elif len(images) == len(chunk_durs):
        durations = chunk_durs
    else:
        total = sum(chunk_durs)
        durations = [total / len(images)] * len(images)
        print(f"note: {len(images)} images vs {len(chunk_durs)} chunks, even split")
    # Owner ear test 2026-12-24: images entered ~1s early on both
    # transitions, so shift every internal boundary 1s later while
    # keeping total duration unchanged (last image gets shorter).
    if len(durations) > 1:
        durations[0] += SHIFT
        durations[-1] = max(0.5, durations[-1] - SHIFT)
    print(f"{len(images)} images, total {sum(durations):.1f}s")
    return durations


def build_filter_graph(count: int, durations: list[float]) -> str:
    if count <= 0:
        raise ValueError("no images to assemble")
    if len(durations) != count:
        raise ValueError("duration count must match image count")
    filters = []
    for i in range(count):
        filters.append(f"[{i}:v]scale=1280:720:force_original_aspect_ratio=decrease,"
                       f"pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p[v{i}]")
    label = "v0"
    offset = durations[0]
    for i in range(1, count):
        out = f"x{i}"
        filters.append(f"[{label}][v{i}]xfade=transition=fade:duration={FADE}:offset={offset:.3f}[{out}]")
        label = out
        offset += durations[i]
    return ";".join(filters)


def build_assemble_command(job: Path, images: list[Path], durations: list[float],
                           audio: Path, out_path: Path,
                           filter_script_path: Path | None = None) -> tuple[list[str], Path]:
    """Write the filter graph to a file so long image lists fit Windows limits."""
    count = len(images)
    filter_path = filter_script_path or (job / "assemble_filter.txt")
    filter_graph = build_filter_graph(count, durations)
    filter_path.write_text(filter_graph, encoding="utf-8")

    cmd = ["ffmpeg", "-y", "-loglevel", "error"]
    for img, dur in zip(images, durations):
        cmd += ["-loop", "1", "-t", f"{dur + FADE:.3f}", "-i", str(img)]
    cmd += ["-i", str(audio)]
    label = "v0" if count == 1 else f"x{count - 1}"
    # ffmpeg 9.x: -/filter_complex loads the graph from a file instead of
    # putting the huge graph (143 images -> ~27k chars) on the command line.
    cmd += ["-/filter_complex", str(filter_path), "-map", f"[{label}]", "-map", f"{count}:a",
            "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
            "-movflags", "+faststart", str(out_path)]
    return cmd, filter_path


def assemble(job: Path) -> Path:
    job = Path(job)
    voice = job / "voice_job"
    images_dir = job / "images"
    images_dir.mkdir(parents=True, exist_ok=True)

    images = sorted(p for p in images_dir.glob("*") if p.suffix.lower() in EXTS)
    if not images:
        images = extract_download_zip(images_dir)
    assert images, "no images in job/images or Downloads zip"

    audio = voice / "narration.mp3"
    assert audio.exists(), "narration.mp3 missing"
    durations = compute_durations(job, voice, images)
    out_path = job / "video.mp4"
    cmd, filter_path = build_assemble_command(job, images, durations, audio, out_path)
    command_length = len(subprocess.list2cmdline(cmd))
    if command_length > WINDOWS_COMMAND_LIMIT:
        raise RuntimeError(
            f"ffmpeg command still too long for Windows ({command_length} chars > "
            f"{WINDOWS_COMMAND_LIMIT}); filter graph is in {filter_path}"
        )
    print(f"ffmpeg command {command_length} chars, filter graph {filter_path}", flush=True)
    subprocess.run(cmd, check=True)
    print("done:", out_path)
    return out_path


if __name__ == "__main__":
    assemble(Path(sys.argv[1]))
