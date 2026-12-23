"""FFmpeg video encoding options shared across export hosts."""

from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
import shutil
import subprocess
import sys
import time


DIRECT_EXPORT = "ffmpeg-direct/v1"


@dataclass(frozen=True)
class VideoEncoder:
    encoder_name: str
    hardware_accelerated: bool
    options: tuple[str, ...] = ()

    @property
    def input_pixel_format(self) -> str:
        return "nv12" if self.hardware_accelerated else "yuv420p"

    def arguments(self) -> list[str]:
        return ["-c:v", self.encoder_name, *self.options]


STREAM_COPY = VideoEncoder("copy", False)
SOFTWARE_H264 = VideoEncoder("libx264", False, ("-preset", "veryfast", "-crf", "20"))
_HARDWARE = {
    "darwin": VideoEncoder("h264_videotoolbox", True, ("-allow_sw", "0", "-prio_speed", "1")),
    "win32": VideoEncoder("h264_nvenc", True, ("-preset", "p4", "-rc", "vbr")),
}


def hardware_encoder_name() -> str | None:
    candidate = _HARDWARE.get(sys.platform)
    return candidate.encoder_name if candidate is not None else None


def probe_export_hardware(width: int, height: int, threads: int) -> str | None:
    if hardware_encoder_name() is None:
        return None
    executable = shutil.which("ffmpeg")
    if executable is None:
        return None
    executable = Path(executable).resolve()
    try:
        revision = executable.stat()
    except OSError:
        return None
    return _probe_export_hardware(str(executable), revision.st_ino, revision.st_mtime_ns,
                                  width, height, threads, int(time.monotonic() // 30))


@lru_cache(maxsize=32)
def _probe_export_hardware(executable, inode, mtime_ns, width, height, threads, observation_window):
    def run(command):
        # No user media or output files are involved in this capability check.
        bounded = [executable, "-filter_threads", str(threads), "-filter_complex_threads", str(threads),
                   *command[1:-1], "-threads:v", str(threads), command[-1]]
        try:
            return subprocess.run(bounded, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                  timeout=3, check=False).returncode == 0
        except (OSError, subprocess.TimeoutExpired):
            return False

    encoder, _ = select_video_encoder((width, height), run_probe=run)
    return encoder.encoder_name if encoder.hardware_accelerated else None


def select_video_encoder(size: tuple[int, int], *, run_probe: Callable[[list[str]], bool],
                         can_copy: bool = False) -> tuple[VideoEncoder, str | None]:
    if can_copy:
        return STREAM_COPY, None
    candidate = _HARDWARE.get(sys.platform)
    if candidate is None:
        return SOFTWARE_H264, "hardware_encoder_platform_unsupported"
    width, height = size
    bitrate = max(2_000_000, round(width * height * 4))
    candidate = VideoEncoder(candidate.encoder_name, True,
                             (*candidate.options, "-b:v", str(bitrate)))
    # Trial encoding verifies both the FFmpeg build and the actual device.
    probe = ["ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=size={width}x{height}:rate=30",
             *candidate.arguments(), "-pix_fmt", candidate.input_pixel_format, "-frames:v", "1", "-f", "null", "-"]
    if not run_probe(probe):
        return SOFTWARE_H264, "hardware_encoder_probe_failed"
    return candidate, None


def hardware_initialization_failed(encoder: VideoEncoder, stderr: str) -> bool:
    details = stderr.lower()
    messages = ("cannot create compression session", "error creating compression session",
                "cannot load nvcuda", "no capable devices found", "cannot init cuda",
                "failed to open nvenc", "initializeencoder failed")
    return encoder.hardware_accelerated and any(message in details for message in messages)
