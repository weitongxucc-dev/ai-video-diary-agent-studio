from pathlib import Path
import shutil
import subprocess
import pytest
from app.assistant.runtime_checks import PI_SDK_VERSION, _pi_executable, runtime_bundle, runtime_bundle_readable, runtime_checks, sdk_module


@pytest.mark.parametrize("directory", ["agent_tools", "agent-tools"])
def test_source_and_deployed_bundle_share_extension_parent(tmp_path, directory):
    source = Path(__file__).parents[1]
    extension = tmp_path / directory / "diary_tools.ts"
    shutil.copytree(source / "agent_tools", extension.parent)
    shutil.copytree(source / "agent_runtime", tmp_path / "agent_runtime")
    assert runtime_bundle(extension) == tmp_path / "agent_runtime"
    assert runtime_bundle_readable(extension)
    (tmp_path / "agent_runtime/skills/local-edit/SKILL.md").unlink()
    assert not runtime_bundle_readable(extension)


def test_pi_executable_alone_does_not_enable_sdk(tmp_path, monkeypatch):
    pi = tmp_path / "pi"
    pi.write_text("fixture")
    pi.chmod(0o755)
    monkeypatch.setattr("app.assistant.runtime_checks.shutil.which", lambda *args, **kwargs: "/fixture/node")
    monkeypatch.setattr("app.assistant.runtime_checks.subprocess.run", lambda cmd, **kwargs:
                        subprocess.CompletedProcess(cmd, 0, "1.10.0" if cmd[0] == str(pi) else "v24.16.0", ""))
    check = runtime_checks(Path(__file__).parents[1] / "agent_tools/diary_tools.ts", lambda: str(pi))[0]
    assert check["status"] == "missing"
    assert "SDK" in check["reason"]


def test_managed_launcher_uses_only_the_selected_release(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("PATH", "")
    monkeypatch.delenv("AI_VIDEO_DIARY_PI_EXECUTABLE", raising=False)
    agent_dir = tmp_path / ".pi/agent"
    launcher = agent_dir / "bin/pi"
    launcher.parent.mkdir(parents=True)
    launcher.touch(mode=0o755)
    module = agent_dir / "install/releases" / PI_SDK_VERSION / "node_modules/@earendil-works/pi-coding-agent/dist/index.js"
    module.parent.mkdir(parents=True)
    module.touch()
    marker = agent_dir / "install/current-version"
    marker.write_text(PI_SDK_VERSION + "\n")
    assert _pi_executable() == str(launcher)
    assert sdk_module(str(launcher)) == module
    marker.write_text("1.5.2\n")
    assert sdk_module(str(launcher)) is None
