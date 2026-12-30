import re
import shutil
import zipfile
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, List, Optional, Tuple


AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".ogg", ".aac", ".flac"}


@dataclass
class SrtSegment:
    index: int
    start: float
    end: float
    text: str


def parse_ts(ts: str) -> float:
    ts = ts.strip().replace(",", ".")
    parts = ts.split(":")
    h, m, s = float(parts[0]), float(parts[1]), float(parts[2])
    return h * 3600.0 + m * 60.0 + s


def fmt_ts(sec: float) -> str:
    sec = max(0.0, sec)
    h = int(sec // 3600)
    m = int((sec % 3600) // 60)
    s = sec % 60
    return f"{h:02d}:{m:02d}:{s:05.2f}"


def parse_srt(srt_path: str) -> List[SrtSegment]:
    raw = Path(srt_path).read_text(encoding="utf-8-sig", errors="replace").strip()
    blocks = re.split(r"\r?\n\s*\r?\n", raw)
    segments: List[SrtSegment] = []
    idx = 1
    for b in blocks:
        lines = [ln.strip() for ln in b.splitlines() if ln.strip()]
        if len(lines) < 2:
            continue
        ts_i = 0
        if "-->" not in lines[0] and "-->" in lines[1]:
            ts_i = 1
        elif "-->" not in lines[0]:
            continue
        m = re.match(r"([\d:,.]+)\s*-->\s*([\d:,.]+)", lines[ts_i])
        if not m:
            continue
        start = parse_ts(m.group(1))
        end = parse_ts(m.group(2))
        if end <= start:
            continue
        text = " ".join(lines[ts_i + 1 :]).strip()
        text = re.sub(r"<[^>]+>", "", text)
        segments.append(SrtSegment(index=idx, start=start, end=end, text=text))
        idx += 1
    return segments


def get_media_duration(path: str) -> float:
    cmd = [
        "ffprobe",
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        path,
    ]
    out = subprocess.check_output(cmd, stderr=subprocess.STDOUT).decode().strip()
    return float(out)


def natural_key(path: Path):
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path.name)]


def extract_audio_clips(zip_path: str, extract_dir: Path) -> List[Path]:
    if extract_dir.exists():
        shutil.rmtree(extract_dir)
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as z:
        z.extractall(extract_dir)

    clips = [
        p for p in extract_dir.rglob("*")
        if p.is_file()
        and p.suffix.lower() in AUDIO_EXTS
        and "__MACOSX" not in p.parts
        and not p.name.startswith(".")
    ]
    clips.sort(key=natural_key)
    return clips


def render_from_zip(
    video_path: str,
    srt_path: str,
    zip_path: str,
    output_path: str,
    work_dir: str,
    max_slow_factor: float = 4.0,
    max_fast_factor: float = 3.0,
    keep_gaps: bool = False,
    orig_audio_volume: float = 0.0,
    fps: int = 30,
    crf: int = 23,
    preset: str = "fast",
    on_progress: Optional[Callable[[int, str], None]] = None,
) -> Tuple[str, List[dict]]:
    def report_progress(pct: int, msg: str):
        if on_progress:
            on_progress(pct, msg)

    work = Path(work_dir)
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True, exist_ok=True)

    report_progress(5, "Reading Hindi SRT timestamps...")
    segments = parse_srt(srt_path)
    if not segments:
        raise ValueError("SRT file mein koi valid timestamp segment nahi mila.")

    report_progress(10, "Extracting Hindi audio clips from ZIP...")
    extract_dir = work / "extracted_audio"
    audio_files = extract_audio_clips(zip_path, extract_dir)
    if not audio_files:
        raise ValueError("ZIP file mein koi valid audio file (.mp3/.wav/.m4a) nahi mili.")

    if len(audio_files) != len(segments):
        raise ValueError(
            f"Count mismatch: SRT mein {len(segments)} lines hain, lekin ZIP mein {len(audio_files)} audio files mili."
        )

    video_dur = get_media_duration(video_path)
    clip_files: List[Path] = []
    report: List[dict] = []

    def make_gap_clip(t0: float, t1: float, label: str):
        dur = t1 - t0
        if dur < 0.08:
            return
        out_c = work / f"{label}.mp4"
        cmd = [
            "ffmpeg", "-y", "-ss", f"{t0:.3f}", "-to", f"{t1:.3f}", "-i", video_path,
            "-f", "lavfi", "-t", f"{dur:.3f}", "-i", "anullsrc=channel_layout=stereo:sample_rate=44100",
            "-map", "0:v:0", "-map", "1:a:0",
            "-r", str(fps), "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
            "-pix_fmt", "yuv420p",
            "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
            "-shortest", str(out_c),
        ]
        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        clip_files.append(out_c)

    total = len(segments)
    prev_end = 0.0
    min_pts = 1.0 / max(1.0, float(max_fast_factor))
    max_pts = max(1.0, float(max_slow_factor))

    for i, (s, ap) in enumerate(zip(segments, audio_files), 1):
        pct = 15 + int((i - 1) / total * 75)
        report_progress(pct, f"Syncing clip {i}/{total} ({ap.name})...")

        v0 = max(0.0, min(s.start, video_dur))
        v1 = max(v0 + 0.05, min(s.end, video_dur))
        orig_dur = v1 - v0

        if keep_gaps and v0 - prev_end > 0.12:
            make_gap_clip(prev_end, v0, f"clip_{i:04d}_gap")

        hi_dur = max(0.15, get_media_duration(str(ap)))
        raw_pts = hi_dur / orig_dur
        pts = max(min_pts, min(max_pts, raw_pts))

        out_c = work / f"clip_{i:04d}_seg.mp4"
        if orig_audio_volume > 0.0:
            fc = (
                f"[0:v]setpts={pts:.6f}*PTS,fps={fps}[v];"
                f"[0:a]volume={orig_audio_volume:.3f},apad[bg];"
                f"[1:a][bg]amix=inputs=2:duration=first:dropout_transition=0[a]"
            )
            cmd = [
                "ffmpeg", "-y", "-ss", f"{v0:.3f}", "-to", f"{v1:.3f}", "-i", video_path,
                "-i", str(ap),
                "-filter_complex", fc,
                "-map", "[v]", "-map", "[a]",
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-shortest", str(out_c),
            ]
        else:
            cmd = [
                "ffmpeg", "-y", "-ss", f"{v0:.3f}", "-to", f"{v1:.3f}", "-i", video_path,
                "-i", str(ap),
                "-vf", f"setpts={pts:.6f}*PTS,fps={fps}",
                "-map", "0:v:0", "-map", "1:a:0",
                "-c:v", "libx264", "-preset", preset, "-crf", str(crf),
                "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "192k", "-ar", "44100", "-ac", "2",
                "-shortest", str(out_c),
            ]

        subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        clip_files.append(out_c)
        prev_end = v1

        action = "SLOW" if pts > 1.02 else ("FAST" if pts < 0.98 else "NORMAL")
        report.append({
            "index": i,
            "audio": ap.name,
            "video_range": f"{fmt_ts(v0)}–{fmt_ts(v1)}",
            "orig_sec": round(orig_dur, 2),
            "hindi_sec": round(hi_dur, 2),
            "action": action,
            "speed": f"{1.0 / pts:.2f}x",
        })

    if keep_gaps and video_dur - prev_end > 0.25:
        make_gap_clip(prev_end, min(video_dur, prev_end + 10.0), "clip_9999_tail")

    report_progress(92, "Joining all clips into final MP4...")
    concat_txt = work / "concat.txt"
    concat_txt.write_text("\n".join(f"file '{p.as_posix()}'" for p in clip_files), encoding="utf-8")

    Path(output_path).parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", str(concat_txt),
            "-c", "copy", "-movflags", "+faststart", output_path,
        ],
        check=True,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )

    report_progress(100, "Done! Video ready to download.")
    return output_path, report
