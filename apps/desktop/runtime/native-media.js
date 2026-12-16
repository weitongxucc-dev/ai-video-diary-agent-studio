const fs = require('fs');
const path = require('path');
const crypto = require('crypto');
const { downloadCreationTaskOutput: defaultDownloadOutput, downloadSelectedSubtitles: defaultDownloadSubtitles, SUBTITLE_RESPONSE_TIMEOUT_MS } = require('./media-downloads');
const { createTrustedWindowContext } = require('./trusted-window-context');

function createNativeMedia({ showSaveDialog, getWindow, webOrigin, getMediaDirectory, getApiEndpoint, importMaterials, pickMaterialSources, recordLifecycle, downloadCreationTaskOutput = defaultDownloadOutput, downloadSelectedSubtitles = defaultDownloadSubtitles }) {
  const saveSourceError = '保存来源已失效，请返回当前应用窗口后重试。';
  const trustedWindow = createTrustedWindowContext({ getWindow, webOrigin, getApiEndpoint });

  function captureSaveContext() {
    const context = trustedWindow.capture({ errorMessage: saveSourceError });
    if (!context) return null;
    let status;
    return { ...context, readStatus: () => status, async fetchPath(...args) {
      const response = await context.fetchPath(...args);
      status = response.status;
      return response;
    } };
  }

  function saveFailure(error, status) {
    switch (error?.code) {
      case 'ENOENT':
      case 'ENOTDIR':
        return '保存位置已不可用，请选择其他文件夹。';
      case 'ENOSPC':
      case 'EDQUOT':
        return '保存位置空间不足，请释放空间或选择其他位置。';
      case 'EACCES':
      case 'EPERM':
      case 'EROFS':
      case 'EISDIR':
        return '无法写入所选位置，请选择可写的文件夹。';
    }
    if (error?.message === saveSourceError) return saveSourceError;
    if (status === 409) return '当前无法按原选择保存，请刷新作品后重新选择。';
    if (status !== undefined && status !== 200) return '暂时无法读取所选内容，请返回作品核对后重试。';
    return '请返回作品检查所选内容是否可用，再选择保存位置重试。';
  }

  function suggestedFile(directory, label, extension) {
    const now = new Date();
    const stamp = [now.getFullYear(), now.getMonth() + 1, now.getDate(), now.getHours(), now.getMinutes(), now.getSeconds()]
      .map(value => String(value).padStart(2, '0'));
    return path.join(getMediaDirectory(directory), `${label} ${stamp.slice(0, 3).join('-')} ${stamp.slice(3).join('-')}.${extension}`);
  }

  async function saveRenderedVideo(taskId, expectedVersionId) {
    if (typeof taskId !== 'string' || !/^task_[a-zA-Z0-9_-]{1,80}$/.test(taskId)) {
      return { saved: false, error: '创作任务标识无效。' };
    }
    if (typeof expectedVersionId !== 'string' || !/^[a-zA-Z0-9_-]{1,120}$/.test(expectedVersionId)) {
      return { saved: false, error: '当前成片时间线版本无效，请刷新任务后重新保存。' };
    }
    const context = captureSaveContext();
    if (!context) return { saved: false, error: saveSourceError };
    try {
      const result = await showSaveDialog({
        title: '保存成片',
        defaultPath: suggestedFile('videos', '成片', 'mp4'),
        filters: [{ name: 'MP4 视频', extensions: ['mp4'] }],
      });
      if (result.canceled || !result.filePath) return { saved: false, canceled: true };
      const temporaryPath = `${result.filePath}.partial-${crypto.randomUUID()}`;
      try {
        context.assertCurrent();
        await downloadCreationTaskOutput(context, taskId, temporaryPath, null, expectedVersionId);
        context.assertCurrent();
        await fs.promises.rename(temporaryPath, result.filePath);
        recordLifecycle('rendered-video-saved', { taskId, fileName: path.basename(result.filePath) });
        return { saved: true, fileName: path.basename(result.filePath) };
      } catch (error) {
        await fs.promises.unlink(temporaryPath).catch(() => undefined);
        recordLifecycle('rendered-video-save-failed', {
          taskId,
          errorCode: error.code || error.name || 'unknown',
        });
        return { saved: false, error: saveFailure(error, context.readStatus()) };
      }
    } finally { context.dispose(); }
  }

  async function saveCoverImage(taskId, coverId) {
    if (typeof taskId !== 'string' || !/^task_[a-zA-Z0-9_-]{1,80}$/.test(taskId)
        || typeof coverId !== 'string' || !/^cover_[a-zA-Z0-9_-]{1,80}$/.test(coverId)) {
      return { saved: false, error: '创作任务或封面标识无效。' };
    }
    const context = captureSaveContext();
    if (!context) return { saved: false, error: saveSourceError };
    try {
      const result = await showSaveDialog({
        title: '保存封面',
        defaultPath: suggestedFile('pictures', '封面', 'png'),
        filters: [{ name: 'PNG 图片', extensions: ['png'] }],
      });
      if (result.canceled || !result.filePath) return { saved: false, canceled: true };
      const temporaryPath = `${result.filePath}.partial-${crypto.randomUUID()}`;
      try {
        context.assertCurrent();
        await downloadCreationTaskOutput(context, taskId, temporaryPath, coverId);
        context.assertCurrent();
        await fs.promises.rename(temporaryPath, result.filePath);
        recordLifecycle('cover-image-saved', { taskId, coverId, fileName: path.basename(result.filePath) });
        return { saved: true, fileName: path.basename(result.filePath) };
      } catch (error) {
        await fs.promises.unlink(temporaryPath).catch(() => undefined);
        recordLifecycle('cover-image-save-failed', { taskId, coverId, errorCode: error.code || error.name || 'unknown' });
        return { saved: false, error: saveFailure(error, context.readStatus()) };
      }
    } finally { context.dispose(); }
  }

  async function saveSubtitleFile(selection) {
    const idPattern = /^[a-zA-Z0-9_-]{1,120}$/;
    const taskPattern = /^task_[a-zA-Z0-9_-]{1,80}$/;
    if (!selection || typeof selection !== 'object'
        || !taskPattern.test(selection.taskId)
        || typeof selection.expectedVersionId !== 'string' || !idPattern.test(selection.expectedVersionId)
        || !['zh', 'en', 'zh-en'].includes(selection.mode)
        || (selection.mode !== 'en' && (typeof selection.zhTrackId !== 'string' || !idPattern.test(selection.zhTrackId)))
        || (selection.mode !== 'zh' && (typeof selection.enTrackId !== 'string' || !idPattern.test(selection.enTrackId)))
        || (selection.mode === 'zh' && selection.enTrackId)
        || (selection.mode === 'en' && selection.zhTrackId)) {
      return { saved: false, error: '字幕保存选择无效，请重新选择语言和当前字幕轨。' };
    }
    const subtitleLabel = { zh: '中文字幕', en: '英文字幕', 'zh-en': '双语字幕' }[selection.mode];
    const context = captureSaveContext();
    if (!context) return { saved: false, error: saveSourceError };
    try {
      const result = await showSaveDialog({
        title: '保存字幕',
        defaultPath: suggestedFile('videos', subtitleLabel, 'srt'),
        filters: [{ name: 'SRT 字幕', extensions: ['srt'] }],
      });
      if (result.canceled || !result.filePath) return { saved: false, canceled: true };
      const temporaryPath = `${result.filePath}.partial-${crypto.randomUUID()}`;
      try {
        context.assertCurrent();
        await downloadSelectedSubtitles(context, selection, temporaryPath, SUBTITLE_RESPONSE_TIMEOUT_MS);
        context.assertCurrent();
        await fs.promises.rename(temporaryPath, result.filePath);
        recordLifecycle('subtitle-file-saved', { taskId: selection.taskId, mode: selection.mode, fileName: path.basename(result.filePath) });
        return { saved: true, fileName: path.basename(result.filePath) };
      } catch (error) {
        await fs.promises.unlink(temporaryPath).catch(() => undefined);
        recordLifecycle('subtitle-file-save-failed', { taskId: selection.taskId, mode: selection.mode, errorCode: error.code || error.name || 'unknown' });
        return { saved: false, error: saveFailure(error, context.readStatus()) };
      }
    } finally { context.dispose(); }
  }

  async function importSelectedMaterials(identity = {}) {
    const { port: apiPort, state } = getApiEndpoint();
    if (!Number.isInteger(apiPort) || apiPort <= 0 || state !== 'ready') {
      return { canceled: false, copied: [], skipped: [], failures: [], error: '本地视频服务尚未就绪，请等待服务恢复后重试。' };
    }
    try {
      const result = await importMaterials({ port: apiPort, pickSources: pickMaterialSources, identity });
      recordLifecycle('material-import-finished', {
        copied: result.copied.length,
        skipped: result.skipped.length,
        failed: result.failures.length,
        canceled: result.canceled,
        cleanupPending: Array.isArray(result.cleanup) ? result.cleanup.length : 0,
      });
      if (Array.isArray(result.cleanup) && result.cleanup.length > 0) {
        // A run where every file failed leaves cleanup residue too, and that
        // residue is still worth telling the user about — it is not hidden just
        // because nothing was imported. What the wording must not do is claim
        // the import succeeded, which would contradict the failure list beside
        // it, so it states only the residue and how to deal with it.
        result.warning = '部分临时文件未能自动清理，残留文件对素材接入不可见，可稍后重试导入或联系支持。';
      }
      return result;
    } catch (error) {
      recordLifecycle('material-import-failed', { errorCode: error.code || error.name || 'unknown' });
      return {
        canceled: false,
        copied: [],
        skipped: [],
        failures: [],
        error: error.message || '导入失败，源文件保持不变。',
      };
    }
  }

  return { saveRenderedVideo, saveCoverImage, saveSubtitleFile, checkSaveSender: trustedWindow.checkSender, importSelectedMaterials };
}

module.exports = { createNativeMedia };
