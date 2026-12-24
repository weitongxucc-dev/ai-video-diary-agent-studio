import json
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
    bundle = runtime_bundle(extension)
    (bundle / 'skills/editing-videos/SKILL.md').unlink()
    assert runtime_bundle_readable(extension)
    (bundle / 'pi-model-catalog.mjs').unlink()
    assert not runtime_bundle_readable(extension)
    shutil.copyfile(source / 'agent_runtime/pi-model-catalog.mjs', bundle / 'pi-model-catalog.mjs')
    core = bundle / 'skills/local-edit/SKILL.md'
    document = core.read_text(encoding='utf-8')
    core.write_text(document.split('\n---\n', 1)[0] + '\n---\n', encoding='utf-8')
    assert not runtime_bundle_readable(extension)
    core.unlink()
    (bundle / 'skills/required-methods.json').write_text(
        '["source-speech", "narration-materials", "visual-template", "ffmpeg-skill"]', encoding='utf-8',
    )
    assert not runtime_bundle_readable(extension)


@pytest.mark.parametrize('configured', [None, '', 'dev/agent_tools/diary_tools.ts'])
def test_extension_path_preserves_source_default_and_relative_override(monkeypatch, configured):
    from app.assistant.runtime_paths import extension_path

    if configured is None:
        monkeypatch.delenv('AI_VIDEO_DIARY_PI_EXTENSION', raising=False)
    else:
        monkeypatch.setenv('AI_VIDEO_DIARY_PI_EXTENSION', configured)
    expected = Path(configured) if configured else Path(__file__).parents[1] / 'agent_tools/diary_tools.ts'
    assert extension_path() == expected
    if not configured:
        assert runtime_bundle_readable(expected)


def test_api_catalog_and_node_reader_agree_on_packaged_methods(tmp_path, monkeypatch):
    from app import editing_resource_catalog as catalog
    from app.assistant import runtime_paths
    from app.assistant.references import AssistantReferenceConflict
    from app.assistant.skill_references import validate_skill_reference

    node = shutil.which('node')
    if node is None:
        pytest.skip('Node.js is required to compare the shipped method readers')
    source = Path(__file__).parents[1]
    internal = tmp_path / 'backend/_internal'
    internal_skills = internal / 'agent_runtime/skills'
    shutil.copytree(source / 'agent_runtime/skills', internal_skills)
    monkeypatch.setattr(catalog, '__file__', str(internal / 'app/editing_resource_catalog.py'))
    monkeypatch.setattr(runtime_paths, '__file__', str(internal / 'app/assistant/runtime_paths.py'))
    monkeypatch.delenv('AI_VIDEO_DIARY_PI_EXTENSION', raising=False)
    assert len([item for item in catalog.packaged_skill_resources() if item.status == 'connected']) == 7
    resources = tmp_path / 'resources'
    extension = resources / 'agent-tools/diary_tools.ts'
    shutil.copytree(source / 'agent_tools', extension.parent)
    bundle = runtime_bundle(extension)
    shutil.copytree(source / 'agent_runtime', bundle)
    monkeypatch.setenv('AI_VIDEO_DIARY_PI_EXTENSION', str(extension))
    skills = bundle / 'skills'
    manifest_path = skills / 'editing-videos/manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
    external_version = f"{manifest['version']}-external-fixture"
    manifest_path.write_text(json.dumps({**manifest, 'version': external_version}), encoding='utf-8')
    optional = {'kind': 'skill', 'skill_name': 'editing-videos', 'version': external_version}
    assert runtime_bundle_readable(extension)
    pinned = validate_skill_reference(optional)
    with pytest.raises(AssistantReferenceConflict):
        validate_skill_reference({**optional, 'version': manifest['version']})

    script = '''
        import assert from 'node:assert/strict';
        const {CORE_CREATION_METHODS, discoverPackagedCreationSkills, readPackagedCreationSkill} = await import(process.argv[1]);
        const {paths, manifests} = await discoverPackagedCreationSkills(process.argv[2]);
        const reference = JSON.parse(process.argv[3]);
        const skills = Array.from(paths, ([name, filePath]) => ({name, filePath}));
        const read = name => readPackagedCreationSkill({skills, manifests, references: [reference]}, name);
        const versions = {};
        for (const {name} of skills) versions[name] = (await read(name)).details.skill_version;
        if (!paths.has(reference.skill_name)) await assert.rejects(read(reference.skill_name), /未随当前版本发布/);
        console.log(JSON.stringify({core: CORE_CREATION_METHODS, versions}));
    '''
    for state, expected in [('healthy', 7), ('missing-document', 6), ('damaged-imports', 5)]:
        if state == 'missing-document':
            manifest_path.with_name('SKILL.md').unlink()
            with pytest.raises(AssistantReferenceConflict):
                validate_skill_reference(optional)
        elif state == 'damaged-imports':
            manifest_path.write_text('{', encoding='utf-8')
            document = skills / 'openfilm-replicate/SKILL.md'
            document.write_text(document.read_text(encoding='utf-8').replace('name: openfilm-replicate', 'name: local-edit'), encoding='utf-8')
        result = json.loads(subprocess.check_output(
            [node, '--input-type=module', '-e', script,
             (skills / 'read-packaged-skill.mjs').as_uri(), str(skills), json.dumps(pinned)],
            text=True, timeout=10,
        ))
        versions = {item.name: item.runtime_requirements['skill_version']
                    for item in catalog.packaged_skill_resources() if item.status == 'connected'}
        assert result['core'] == list(catalog.PACKAGED_CORE_METHODS)
        assert result['versions'] == versions
        assert len(versions) == expected
        assert runtime_bundle_readable(extension)

    (skills / 'local-edit/SKILL.md').write_text('damaged core', encoding='utf-8')
    assert not runtime_bundle_readable(extension)
    bundle.rename(resources / 'unavailable-runtime')
    extension.unlink()
    assert runtime_paths.extension_path() == extension
    assert not runtime_bundle_readable(extension)
    assert all(item.status != 'connected' for item in catalog.packaged_skill_resources())
    assert (internal_skills / 'editing-videos/SKILL.md').is_file()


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
