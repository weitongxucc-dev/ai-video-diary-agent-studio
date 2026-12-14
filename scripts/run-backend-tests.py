#!/usr/bin/env python3
"""Run complete platform suites in deterministic, balanced shards."""

import argparse
import fnmatch
import json
import os
from pathlib import Path
import subprocess
import sys


API = Path(__file__).resolve().parents[1] / "apps" / "api"
# These files include real Darwin CPU admission or memory-pressure monitoring.
DARWIN_FILES = frozenset({
    "tests/test_host_resource_probes.py",
    "tests/test_creation_audio_mix.py",
    "tests/test_source_task_render.py",
    "tests/test_visual_preview_application.py",
    "tests/test_compound_preview_application.py",
    "tests/test_command_preview_application.py",
    "tests/test_exact_preview_application.py",
    "tests/test_render_stage_application.py",
    "tests/test_task_media_grants.py",
    "tests/test_member_permits.py",
    "tests/test_material_probe.py",
    "tests/test_material_scene.py",
    "tests/test_narration_stage_application.py",
    "tests/test_device_resource_preparation.py",
})
# CI401/402 showed these complete media suites dominate file-count sharding.
# Keep their ownership stable; all other portable files remain automatic.
PORTABLE_HEAVY_SHARDS = (
    ("tests/test_creation_execution.py",),
    ("tests/test_montage_pipeline.py", "tests/test_twenty_two_cut_delivery.py"),
)
# JUnit reports from CI runs 49237752273, 49238155774 and 49242066625
# put the longest portable shard at 13.8–18.2 minutes. Run these measured
# files after the established heavy suites, leaving other files in their
# existing round-robin positions and preserving their relative order.
PORTABLE_REDISTRIBUTED_FILES = (
    (
        "tests/test_audio_edit_application.py",
        "tests/test_final_delivery_adoption.py",
        "tests/test_media_script_api.py",
        "tests/test_media_script_tool_api.py",
        "tests/test_packet_copy_assembly.py",
        "tests/test_picture_fragment_assembly.py",
        "tests/test_storyboard_regeneration.py",
        "tests/test_task_clip_preview.py",
        "tests/test_task_media_cut_application.py",
    ),
    (
        "tests/test_assembly_manifest.py",
        "tests/test_assistant_edit_chain.py",
        "tests/test_assistant_goal_api.py",
        "tests/test_audio_delivery_assembly.py",
        "tests/test_creation_task_script_grounding.py",
        "tests/test_task_recording.py",
        "tests/test_typed_assistant_edits_api.py",
    ),
)
IGNORED_DIRECTORIES = ("*.egg", ".*", "_darcs", "build", "CVS", "dist", "node_modules", "venv", "{arch}", "__pycache__")


def test_files():
    files = []
    for directory, dirs, names in os.walk(API / "tests"):
        dirs[:] = [name for name in dirs if not any(fnmatch.fnmatchcase(name, pattern) for pattern in IGNORED_DIRECTORIES)]
        files.extend((Path(directory) / name).relative_to(API).as_posix() for name in names
                     if fnmatch.fnmatchcase(name, "test_*.py") or fnmatch.fnmatchcase(name, "*_test.py"))
    return sorted(files)


def partition_files(files, *, suite, total):
    if suite == "darwin":
        return [files[index::total] for index in range(total)]
    if total != 4:
        raise ValueError("portable suite requires four shards")
    heavy = {path for shard in PORTABLE_HEAVY_SHARDS for path in shard}
    missing = heavy.difference(files)
    if missing:
        raise ValueError(f"Heavy portable suite files not found: {sorted(missing)}")
    remaining = sorted(path for path in files if path not in heavy)
    shards = [list(shard) for shard in PORTABLE_HEAVY_SHARDS] + [[], []]
    destinations = {path: index for index, group in enumerate(PORTABLE_REDISTRIBUTED_FILES) for path in group}
    for index, path in enumerate(remaining):
        shards[destinations.get(path, 2 + index % 2)].append(path)
    return shards


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--suite", choices=("portable", "darwin"), default="portable")
    parser.add_argument("--shard", type=int, required=True)
    parser.add_argument("--total", type=int, default=4)
    parser.add_argument("--junitxml", type=Path, required=True)
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.total < 1 or not 1 <= args.shard <= args.total:
        parser.error("shard must be between 1 and total, and total must be positive")
    all_files = test_files()
    missing = DARWIN_FILES.difference(all_files)
    if missing:
        parser.error(f"Darwin suite files not found: {sorted(missing)}")
    files = [path for path in all_files if (path in DARWIN_FILES) == (args.suite == "darwin")]
    if args.suite == "darwin" and sys.platform != "darwin" and not args.dry_run:
        parser.error("Darwin native tests require a real macOS runner")
    try:
        shards = partition_files(files, suite=args.suite, total=args.total)
    except ValueError as exc:
        parser.error(str(exc))
    if any(not shard for shard in shards):
        parser.error("each shard must contain test files")
    selected = shards[args.shard - 1]
    argv = [sys.executable, "-m", "pytest", "-v", "-ra", "--tb=short", "--durations=20",
            f"--junitxml={args.junitxml}", *selected]
    print(json.dumps({"suite": args.suite, "discovered_files": len(all_files), "shard": args.shard, "total": args.total, "total_files": len(files),
                      "shard_counts": [len(shard) for shard in shards], "files": selected,
                      "cwd": str(API), "argv": argv}, indent=2), flush=True)
    if args.dry_run:
        return 0
    args.junitxml.parent.mkdir(parents=True, exist_ok=True)
    result = subprocess.run(argv, cwd=API)
    return result.returncode if result.returncode >= 0 else 128 - result.returncode


if __name__ == "__main__":
    sys.exit(main())
