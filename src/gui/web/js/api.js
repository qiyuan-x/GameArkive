/** pywebview 接口封装与通用 DOM/提示工具。 */

import { state } from './state.js';

export const $ = id => document.getElementById(id);

export function modalOpen() {
  return ['library-modal', 'lightbox'].some(id => $(id)?.hidden === false);
}

export function ignoreShortcut(event) {
  return event.defaultPrevented || event.isComposing || event.repeat || event.target?.isContentEditable
    || event.target?.closest?.('[role="button"]')
    || /^(input|textarea|select|button|a)$/i.test(event.target?.tagName || '');
}

export function el(tag, className = '', text = null) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text != null) node.textContent = text;
  return node;
}

export function btn(label, onClick, className = '') {
  const node = el('button', className, label);
  node.type = 'button';
  node.addEventListener('click', onClick);
  return node;
}

const kernelTasks = new Set([
  'switch_library', 'remove_library', 'section_items', 'search_indexed', 'overview_sections', 'entity_detail',
  'preview', 'preview_animation', 'preview_companion_idle', 'model_textures', 'preview_media', 'save_thumb',
  'invalidate_thumb', 'invalidate_section_thumbs', 'export_model', 'export_fbx', 'export_textures', 'export_media',
  'sync_directory', 'prune_stale_cache', 'clear_cache',
]);

export function api(method, ...args) {
  const generation = state.config?.kernel?.generation;
  const call = window.pywebview.api[method];
  if (generation == null || !kernelTasks.has(method)) return call(...args);
  return call({ kernel_generation: generation }, ...args).then(result => {
    if (generation !== state.config?.kernel?.generation) throw new Error('提取内核已切换，请重试。');
    return result;
  });
}

export function errorText(err) {
  return err?.message || String(err) || '操作失败';
}

export function formatBytes(bytes) {
  if (!bytes || bytes <= 0) return '0 B';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${(bytes / 1024).toFixed(1)} KB`;
  if (bytes < 1024 ** 3) return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
  return `${(bytes / (1024 ** 3)).toFixed(2)} GB`;
}

export function formatEta(seconds) {
  if (!seconds || seconds <= 0) return '';
  if (seconds < 60) return `预计剩余 ${seconds} 秒`;
  return `预计剩余 ${Math.floor(seconds / 60)} 分 ${seconds % 60} 秒`;
}

export function stableHue(text) {
  let hash = 0;
  for (const ch of String(text || 'A')) hash = ((hash << 5) - hash + ch.charCodeAt(0)) | 0;
  return Math.abs(hash) % 360;
}

let toastTimer = null;

/**
 * 底部消息提示，支持附带操作按钮（例如导出完成后的「打开位置」）。
 */
export function notice(message, options = {}) {
  const isError = typeof options === 'boolean' ? options : Boolean(options.error);
  const actionLabel = typeof options === 'object' ? options.actionLabel : null;
  const onAction = typeof options === 'object' ? options.onAction : null;

  const toast = $('toast');
  toast.replaceChildren();
  toast.append(el('span', 'toast-text', message));
  if (actionLabel && onAction) {
    const act = btn(actionLabel, () => {
      onAction();
      toast.hidden = true;
    }, 'toast-action');
    toast.append(act);
  }
  toast.classList.toggle('error', isError);
  toast.hidden = false;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toast.hidden = true; }, isError ? 6000 : (actionLabel ? 5500 : 3200));
}

export function libraryVersion(version) {
  if (!version) return '';
  return version === '独立快照' ? version : 'v' + version;
}

export function makeGameBadge(lib) {
  const letter = (lib?.name || 'G').slice(0, 1).toUpperCase();
  if (lib?.icon_url) {
    const img = el('img', 'game-icon');
    img.src = lib.icon_url;
    img.alt = '';
    img.addEventListener('error', () => {
      img.replaceWith(el('span', 'game-dot', letter));
    }, { once: true });
    return img;
  }
  return el('span', 'game-dot', letter);
}
