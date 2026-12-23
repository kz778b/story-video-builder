"""Assemble job video: images in job/images (serial order) + narration, fade transitions.
Image durations come from voice_job/status.json chunk seconds (+0.2s pause).
If image count != chunk count, total narration time is split evenly."""
import json, subprocess, sys, zipfile
from pathlib import Path

job = Path(sys.argv[1])
voice = job / "voice_job"
images_dir = job / "images"
images_dir.mkdir(parents=True, exist_ok=True)
EXTS = {".png", ".jpg", ".jpeg", ".webp"}

images = sorted(p for p in images_dir.glob("*") if p.suffix.lower() in EXTS)
if not images:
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
    images = sorted(p for p in images_dir.glob("*") if p.suffix.lower() in EXTS)
assert images, "no images in job/images or Downloads zip"

audio = voice / "narration.mp3"
assert audio.exists(), "narration.mp3 missing"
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
print(f"{len(images)} images, total {sum(durations):.1f}s")

FADE = 0.5
cmd = ["ffmpeg", "-y", "-loglevel", "error"]
for img, dur in zip(images, durations):
    cmd += ["-loop", "1", "-t", f"{dur + FADE:.3f}", "-i", str(img)]
cmd += ["-i", str(audio)]
filters = []
for i in range(len(images)):
    filters.append(f"[{i}:v]scale=1280:720:force_original_aspect_ratio=decrease,"
                   f"pad=1280:720:(ow-iw)/2:(oh-ih)/2,fps=30,format=yuv420p[v{i}]")
label = "v0"
offset = durations[0]
for i in range(1, len(images)):
    out = f"x{i}"
    filters.append(f"[{label}][v{i}]xfade=transition=fade:duration={FADE}:offset={offset:.3f}[{out}]")
    label = out
    offset += durations[i]
cmd += ["-filter_complex", ";".join(filters), "-map", f"[{label}]", "-map", f"{len(images)}:a",
        "-c:v", "libx264", "-preset", "medium", "-crf", "20", "-c:a", "aac", "-b:a", "160k",
        "-movflags", "+faststart", str(job / "video.mp4")]
subprocess.run(cmd, check=True)
print("done:", job / "video.mp4")
