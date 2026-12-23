"""FFmpeg video encoding options shared across export hosts."""

from collections.abc import Callable
from dataclasses import dataclass
import sys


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
