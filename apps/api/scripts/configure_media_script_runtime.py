"""Inspect or explicitly publish the trusted macOS media script runtime descriptor."""
import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

from app.media_script import MediaScriptError, MediaScriptRuntimeError, ScriptToolchain
from app.media_script_jobs import read_script_toolchain


def main() -> int:
    command = argparse.ArgumentParser(description=__doc__)
    command.add_argument("--model-root", type=Path, required=True)
    actions = command.add_subparsers(dest="action", required=True)
    actions.add_parser("check")
    calibrate = actions.add_parser("calibrate")
    for field in ("python", "stdlib", "python-library", "pillow"):
        calibrate.add_argument(f"--{field}", type=Path, required=True)
    calibrate.add_argument("--version", required=True)
    args = command.parse_args()
    try:
        if sys.platform != "darwin":
            raise MediaScriptError("仅当前 macOS 隔离运行时支持媒体脚本")
        root = args.model_root.resolve(strict=True)
        if args.action == "check":
            toolchain = read_script_toolchain(root)
        else:
            if not 1 <= len(args.version) <= 128:
                raise MediaScriptError("运行时版本须为 1–128 字符")
            toolchain = ScriptToolchain.from_paths(python=args.python, stdlib=args.stdlib,
                python_library=args.python_library, pillow=args.pillow, version=args.version)
            target = root / "media-script-runtime.json"
            with NamedTemporaryFile(mode="w", encoding="utf-8", dir=root, delete=False) as file:
                temporary = Path(file.name)
                try:
                    json.dump(asdict(toolchain), file, default=str)
                    file.flush()
                    os.fsync(file.fileno())
                    temporary.replace(target)
                finally:
                    temporary.unlink(missing_ok=True)
    except MediaScriptRuntimeError as exc:
        print(json.dumps(exc.public_detail(admitted=False), ensure_ascii=False), file=sys.stderr)
        return 1
    except (OSError, RuntimeError, MediaScriptError):
        print("媒体脚本运行时不可核验。请检查本机运行时、模型目录及标定后文件是否变化。", file=sys.stderr)
        return 1
    print(json.dumps({"version": toolchain.version, "digest": toolchain.digest}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
