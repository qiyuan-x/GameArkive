import { $, api, errorText, notice } from './api.js';
import { canExport } from './formats.mjs';
import { state } from './state.js';

/* ==================== 导出（用户自选本地文件夹） ==================== */

function notifyExportDone(message, revealPath) {
  notice(message, {
    actionLabel: '打开位置',
    onAction: () => api('reveal_file', revealPath).catch(err => notice(errorText(err), { error: true })),
  });
}

export function drawExportMenu(activeMotion) {
  const formats = state.entity?.supported_formats;
  const busy = state.changing || state.exporting;
  let available = false;
  function option(id, format, ready) {
    const button = $(id);
    button.hidden = !canExport(formats, format);
    button.disabled = button.hidden || busy || !ready;
    available ||= !button.hidden;
  }
  option('export-model-fbx', 'fbx', state.model);
  option('export-model-glb', 'glb', state.model);
  option('export-action-fbx', 'fbx-animation', activeMotion && state.action?.clip_index == null);
  option('export-all-tex', 'png', state.loadedModelId);
  $('studio-export-btn').disabled = !available;
  if (!available) $('studio-export-menu').hidden = true;
}

export async function exportModel(drawTransport, format) {
  if (!state.entity || !state.model || state.exporting || state.changing) return;
  if (!canExport(state.entity.supported_formats, format)) return;
  const animOnly = format === 'fbx-animation';
  const actionId = state.action?.clip_index == null ? state.shownActionId || null : null;
  if (animOnly && !actionId) return;
  state.exporting = true;
  drawTransport();
  try {
    const res = await api('export_model', state.entity.id, state.model.id, format, actionId);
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
  if (!canExport(state.entity.supported_formats, 'png')) return;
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
