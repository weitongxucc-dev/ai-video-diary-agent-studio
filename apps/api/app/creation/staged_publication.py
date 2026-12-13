"""Account for a same-volume output and its file manifest, when present."""
from contextlib import contextmanager
import os
from pathlib import Path
import stat
import time

from app.artifact_store import ArtifactStore, PublishedArtifact


def _same_file(info: os.stat_result, original: os.stat_result, *, changed_links_or_mode=False) -> bool:
    return (stat.S_ISREG(info.st_mode) and info.st_nlink == original.st_nlink == 1
            and os.path.samestat(info, original) and info.st_size == original.st_size
            and info.st_mtime_ns == original.st_mtime_ns
            and (changed_links_or_mode or info.st_ctime_ns == original.st_ctime_ns))


class StagedPublication:
    def __init__(self, files, target, *, with_manifest=True, probed: os.stat_result | None = None):
        self.manifest = Path(files['manifest']) if with_manifest else None
        self.staging = Path(files['staging'])
        self.copying = Path(files['published'])
        self.target = Path(target)
        self._manifest = self.manifest.lstat() if self.manifest is not None else None
        self._output = probed if probed is not None else self.staging.lstat()
        self._published: os.stat_result | None = None

    def publish(self, store: ArtifactStore, logical: str, context) -> PublishedArtifact:
        # Only the closed-file hash is read-only. Sample host pressure by time
        # during long reads, without sleeping for a CPU sample on every MiB.
        def check_boundary():
            nonlocal sampled_at
            context.check()
            context.check_execution_limits()
            sampled_at = time.monotonic()

        @contextmanager
        def digest_checks():
            with context.scheduler.stream_dependency_check(context.grant) as check_current:
                def check_block():
                    context.check_execution_limits()
                    check_current()
                    if time.monotonic() - sampled_at >= 0.1:
                        check_boundary()

                yield check_block

        sampled_at = time.monotonic()
        return store.publish_staged_file(logical, self.staging, check=check_boundary,
            digest_checks=digest_checks, on_sealed=self.record_seal, on_published=self.record_published)

    def record_seal(self, before: os.stat_result, sealed: os.stat_result) -> None:
        # chmod can advance ctime. It cannot replace the original output.
        if not _same_file(before, self._output) or not _same_file(sealed, before, changed_links_or_mode=True):
            raise OSError('暂存文件在封存前已变化')
        self._output = sealed

    def record_published(self, info: os.stat_result) -> None:
        if not _same_file(info, self._output, changed_links_or_mode=True):
            raise OSError('发布后的文件与暂存文件不一致')
        self._published = info

    def measured_bytes(self, published: PublishedArtifact | None) -> int | None:
        # A lost receipt, conflicting name or changed file requires reconciliation.
        # Never charge a different file that now occupies the old staging name.
        for unexpected in (self.copying, self.target if published is None else self.staging):
            try:
                unexpected.lstat()
            except FileNotFoundError:
                continue
            return None
        if self.manifest is not None and not _same_file(self.manifest.lstat(), self._manifest):
            return None
        if published is None:
            if self._published is not None or not _same_file(self.staging.lstat(), self._output):
                return None
        elif (self._published is None or published.size_bytes != self._output.st_size
              or not _same_file(self.target.lstat(), self._published)):
            return None
        return self._output.st_size + (self._manifest.st_size if self._manifest is not None else 0)
