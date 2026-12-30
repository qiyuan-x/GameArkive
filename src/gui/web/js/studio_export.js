import { api, errorText, notice } from './api.js';
import { state } from './state.js';

/* ==================== 导出（用户自选本地文件夹） ==================== */

function notifyExportDone(message, revealPath) {
  notice(message, {
    actionLabel: '打开位置',
    onAction: () => api('reveal_file', revealPath).catch(err => notice(errorText(err), { error: true })),
  });
}

export async function exportFbx(drawTransport, animOnly) {
  if (!state.entity || !state.model || state.exporting || state.changing) return;
  if (animOnly && !state.shownActionId) return;
  state.exporting = true;
  drawTransport();
  try {
    const actionId = animOnly ? state.shownActionId : (state.shownActionId || null);
    const res = await api('export_fbx', state.entity.id, state.model.id, actionId, null, true, Boolean(animOnly));
    if (res?.cancelled) return;
    const count = (res.textures || 0) + (res.reused_textures || 0);
    const note = animOnly ? '（纯骨骼动画）' : (count ? `（含 ${count} 张贴图）` : '');
    notifyExportDone(`已导出 ${res.name}${note}`, res.path);
  } catch (err) {
    notice(errorText(err), { error: true });
  } finally {
    state.exporting = false;
    drawTransport();
  }
}

export async function exportTextures(drawTransport, filename = null) {
  if (!state.entity || !state.model || state.exporting || state.changing) return;
  state.exporting = true;
  drawTransport();
  try {
    const res = await api('export_textures', state.entity.id, state.model.id, filename, null, true);
    if (res?.cancelled) return;
    notifyExportDone(`已导出 ${res.count} 张贴图`, res.path || res.folder);
  } catch (err) {
    notice(errorText(err), { error: true });
  } finally {
    state.exporting = false;
    drawTransport();
  }
}

export async function exportMedia(mediaId, libraryId = null) {
  try {
    const res = await api('export_media', mediaId, null, true, libraryId || null);
    if (res?.cancelled) return;
    notifyExportDone(`已导出 ${res.name}`, res.path);
  } catch (err) {
    notice(errorText(err), { error: true });
  }
}
