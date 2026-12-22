"""Bounded ffprobe result parsing for one permitted material probe unit."""

from __future__ import annotations

import json
import hashlib
import re
import math
from dataclasses import asdict, dataclass
from fractions import Fraction
from typing import Literal


MAX_PROBE_OUTPUT_BYTES = 256 * 1024
MAX_PROBE_STREAMS = 32


@dataclass(frozen=True)
class MaterialMediaStream:
    index: int
    kind: Literal["video", "audio"]
    codec: str
    width: int | None = None
    height: int | None = None
    sample_rate: int | None = None
    avg_frame_rate_fps: float | None = None
    r_frame_rate_fps: float | None = None
    rotation_degrees: int | None = None
    sample_aspect_ratio: tuple[int, int] | None = None

    @property
    def display_size(self) -> tuple[Fraction, Fraction] | None:
        if (self.width is None or self.height is None or self.rotation_degrees is None
                or self.sample_aspect_ratio is None):
            return None
        numerator, denominator = self.sample_aspect_ratio
        width = Fraction(self.width * numerator, denominator)
        height = Fraction(self.height)
        return (height, width) if self.rotation_degrees in {90, 270} else (width, height)


@dataclass(frozen=True)
class MaterialProbeFacts:
    duration_seconds: float
    format_name: str
    streams: tuple[MaterialMediaStream, ...]

    def checkpoint_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True, separators=(",", ":"))

    @classmethod
    def from_checkpoint_json(cls, value: str) -> MaterialProbeFacts:
        if len(value.encode("utf-8")) > MAX_PROBE_OUTPUT_BYTES:
            raise ValueError("媒体检查点超出上限")
        try:
            payload = json.loads(value)
        except json.JSONDecodeError as exc:
            raise ValueError("媒体检查点 JSON 无效") from exc
        if not isinstance(payload, dict) or set(payload) != {
            "duration_seconds", "format_name", "streams",
        }:
            raise ValueError("媒体检查点结构无效")
        duration = _positive_duration(payload["duration_seconds"])
        format_name = _bounded_text(payload["format_name"])
        raw_streams = payload["streams"]
        if (duration is None or not format_name or not isinstance(raw_streams, list)
                or len(raw_streams) > MAX_PROBE_STREAMS):
            raise ValueError("媒体检查点事实无效")
        streams: list[MaterialMediaStream] = []
        indices: set[int] = set()
        base_fields = {"index", "kind", "codec", "width", "height", "sample_rate"}
        rate_fields = {"avg_frame_rate_fps", "r_frame_rate_fps"}
        display_fields = {"rotation_degrees", "sample_aspect_ratio"}
        stream_shapes = (base_fields, base_fields | rate_fields, base_fields | rate_fields | display_fields)
        fields: set[str] = set()
        for item in raw_streams:
            if not isinstance(item, dict) or set(item) not in stream_shapes:
                raise ValueError("媒体检查点流结构无效")
            if fields and fields != set(item):
                raise ValueError("媒体检查点流版本混用")
            fields = set(item)
            item = {**dict.fromkeys(rate_fields | display_fields), **item}
            index, kind = item["index"], item["kind"]
            if (isinstance(index, bool) or not isinstance(index, int) or index < 0
                    or index in indices or not isinstance(kind, str)
                    or kind not in {"video", "audio"}
                    or not _bounded_text(item["codec"])):
                raise ValueError("媒体检查点流事实无效")
            indices.add(index)
            rotation, raw_sar = item["rotation_degrees"], item["sample_aspect_ratio"]
            sar = _sample_aspect_ratio(*raw_sar) if isinstance(raw_sar, list) and len(raw_sar) == 2 else None
            if kind == "video":
                if (_positive_int(item["width"]) != item["width"]
                        or _positive_int(item["height"]) != item["height"]
                        or item["sample_rate"] is not None
                        or any(rate is not None and _frame_rate(rate) != rate for rate in (
                            item["avg_frame_rate_fps"], item["r_frame_rate_fps"]
                        )) or (rotation is not None and (
                            type(rotation) is not int or rotation not in {0, 90, 180, 270}
                        )) or (raw_sar is not None and sar is None)):
                    raise ValueError("媒体检查点视频流无效")
                item["sample_aspect_ratio"] = sar
            elif (item["width"] is not None or item["height"] is not None
                  or item["avg_frame_rate_fps"] is not None
                  or item["r_frame_rate_fps"] is not None
                  or rotation is not None or raw_sar is not None
                  or (item["sample_rate"] is not None
                      and _positive_int(item["sample_rate"]) != item["sample_rate"])):
                raise ValueError("媒体检查点音频流无效")
            streams.append(MaterialMediaStream(**item))
        if not any(stream.kind == "video" for stream in streams):
            raise ValueError("媒体检查点缺少视频流")
        facts = cls(duration, format_name, tuple(streams))
        canonical = asdict(facts)
        for stream in canonical["streams"]:
            for absent in (rate_fields | display_fields) - fields:
                stream.pop(absent)
        if json.dumps(canonical, sort_keys=True, separators=(",", ":")) != value:
            raise ValueError("媒体检查点不是规范编码")
        return facts


def probe_checkpoint_needs_rate_refresh(value: str) -> bool:
    """Only historical checkpoints missing rate fields need a new probe grant."""
    MaterialProbeFacts.from_checkpoint_json(value)
    payload = json.loads(value)
    return "avg_frame_rate_fps" not in payload["streams"][0]


def _positive_duration(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        duration = float(value)
    except ValueError:
        return None
    rounded = round(duration, 3)
    return rounded if math.isfinite(duration) and 0 < rounded <= 7 * 86400 else None


def _bounded_text(value: object) -> str:
    return value if isinstance(value, str) and 0 < len(value) <= 128 else ""


def _positive_int(value: object) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        number = int(value)
    except (TypeError, ValueError):
        return None
    return number if 0 < number <= 1_000_000 else None


def _frame_rate(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        if isinstance(value, str) and "/" in value:
            numerator, denominator = value.split("/", 1)
            rate = float(numerator) / float(denominator)
        else:
            rate = float(value)
    except (ValueError, ZeroDivisionError):
        return None
    return round(rate, 3) if math.isfinite(rate) and 0 < rate <= 240 else None


def _sample_aspect_ratio(numerator: object, denominator: object) -> tuple[int, int] | None:
    if (type(numerator) is not int or type(denominator) is not int
            or not 0 < numerator <= 2**31 - 1 or not 0 < denominator <= 2**31 - 1):
        return None
    divisor = math.gcd(numerator, denominator)
    return numerator // divisor, denominator // divisor


def _read_sample_aspect_ratio(value: object) -> tuple[int, int] | None:
    if not isinstance(value, str) or not re.fullmatch(r"[0-9]{1,10}:[0-9]{1,10}", value):
        return None
    numerator, denominator = map(int, value.split(":"))
    return _sample_aspect_ratio(numerator, denominator)


def _display_rotation(stream: dict) -> int | None:
    side_data = stream.get("side_data_list", [])
    if not isinstance(side_data, list) or any(not isinstance(item, dict) for item in side_data):
        return None
    matrices = [item for item in side_data if item.get("side_data_type") == "Display Matrix"]
    if not matrices:
        tags = stream.get("tags", {})
        # Legacy rotate tags alone do not establish the player's display transform.
        return 0 if isinstance(tags, dict) and not any(key.lower() == "rotate" for key in tags) else None
    if len(matrices) != 1:
        return None
    matrix = matrices[0]
    rotation = matrix.get("rotation")
    raw = matrix.get("displaymatrix")
    if type(rotation) is not int or rotation % 90 != 0 or not isinstance(raw, str):
        return None
    # A reported angle alone loses scale, skew and perspective from the matrix.
    match = re.fullmatch(
        r"\s*00000000:\s+(-?\d{1,10})\s+(-?\d{1,10})\s+0\s+"
        r"00000001:\s+(-?\d{1,10})\s+(-?\d{1,10})\s+0\s+"
        r"00000002:\s+-?\d{1,10}\s+-?\d{1,10}\s+1073741824\s*", raw,
    )
    if match is None:
        return None
    a, b, c, d = map(int, match.groups())
    rotation %= 360
    expected = (0, 65536, 65536, 0) if rotation in {90, 270} else (65536, 0, 0, 65536)
    return rotation if (abs(a), abs(b), abs(c), abs(d)) == expected else None


def parse_ffprobe_output(output: bytes) -> MaterialProbeFacts:
    """Keep only bounded, typed material stream facts."""
    if not output or len(output) > MAX_PROBE_OUTPUT_BYTES:
        raise ValueError("媒体探测输出为空或超出上限")
    try:
        payload = json.loads(output.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError("媒体探测结果不是有效 JSON") from exc
    if not isinstance(payload, dict):
        raise ValueError("媒体探测结果缺少对象")
    media_format = payload.get("format")
    raw_streams = payload.get("streams")
    if not isinstance(media_format, dict) or not isinstance(raw_streams, list):
        raise ValueError("媒体探测结果缺少格式或流")
    if len(raw_streams) > MAX_PROBE_STREAMS:
        raise ValueError("媒体流数量超出上限")
    format_name = _bounded_text(media_format.get("format_name"))
    if not format_name:
        raise ValueError("媒体容器格式未知")
    streams: list[MaterialMediaStream] = []
    seen_indices: set[int] = set()
    durations: list[float] = []
    for item in raw_streams:
        if not isinstance(item, dict):
            raise ValueError("媒体流结构无效")
        kind = item.get("codec_type")
        if not isinstance(kind, str) or kind not in {"video", "audio"}:
            continue
        index = item.get("index")
        if isinstance(index, bool) or not isinstance(index, int) or index < 0 or index in seen_indices:
            raise ValueError("媒体流索引无效")
        seen_indices.add(index)
        codec = _bounded_text(item.get("codec_name"))
        if not codec:
            raise ValueError("媒体流编码未知")
        duration = _positive_duration(item.get("duration"))
        if duration is not None:
            durations.append(duration)
        if kind == "video":
            disposition = item.get("disposition")
            if isinstance(disposition, dict) and disposition.get("attached_pic") == 1:
                continue
            width, height = _positive_int(item.get("width")), _positive_int(item.get("height"))
            if width is None or height is None:
                raise ValueError("视频流尺寸无效")
            streams.append(MaterialMediaStream(
                index, "video", codec, width=width, height=height,
                avg_frame_rate_fps=_frame_rate(item.get("avg_frame_rate")),
                r_frame_rate_fps=_frame_rate(item.get("r_frame_rate")),
                rotation_degrees=_display_rotation(item),
                sample_aspect_ratio=_read_sample_aspect_ratio(item.get("sample_aspect_ratio")),
            ))
        else:
            sample_rate = _positive_int(item.get("sample_rate"))
            streams.append(MaterialMediaStream(index, "audio", codec, sample_rate=sample_rate))
    if not any(stream.kind == "video" for stream in streams):
        raise ValueError("素材缺少可用视频流")
    duration = _positive_duration(media_format.get("duration")) or (max(durations) if durations else None)
    if duration is None:
        raise ValueError("媒体时长无效")
    return MaterialProbeFacts(duration, format_name, tuple(streams))

@dataclass(frozen=True)
class MaterialProbeDependency:
    workspace_id: str
    asset_id: str
    source_sha256: str
    provisional_revision: str


@dataclass(frozen=True)
class MaterialProbeCandidate:
    workspace_id: str
    asset_id: str
    file_path: str
    source_sha256: str
    provisional_revision: str
    unit_key: str


def material_probe_unit_key(source_sha256: str, *, version: int = 1) -> str:
    """Identity for bounded ffprobe metadata only; scene analysis is separate."""
    if not re.fullmatch(r"[0-9a-f]{64}", source_sha256):
        raise ValueError("素材源哈希无效")
    if version not in {1, 2}:
        raise ValueError("素材探测契约版本无效")
    stage_input = hashlib.sha256(json.dumps(
        {"stage": f"probe-meta:v{version}", "source_sha256": source_sha256,
         "probe_contract": ("ffprobe-metadata:v1" if version == 1
                            else "ffprobe-metadata-rates:v2")},
        sort_keys=True, separators=(",", ":"),
    ).encode()).hexdigest()
    return f"probe-meta:v{version}:{stage_input}"
