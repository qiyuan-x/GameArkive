import { $, api, errorText, formatBytes, notice } from './api.js';
import { catalogFor } from './games/catalogs.mjs';
import { state } from './state.js';
import { canExport } from './formats.mjs';

let mediaRevision = 0;
let mediaViewer = null;

// PNG 的 A 也可能是效果遮罩。2D canvas 会预乘并丢失 A=0 的 RGB，
// 用同一个非预乘 WebGL2 上下文复制颜色；原图地址、授权和导出保持不变。
let rgbContext;
export function showTextureRgb(img, limit) {
  if (!img.isConnected || !img.naturalWidth || !img.naturalHeight) return false;
  const gl = rgbContext ??= document.createElement('canvas').getContext('webgl2', { alpha: false, antialias: false });
  if (!gl || gl.isContextLost()) return false;
  const w = img.naturalWidth, h = img.naturalHeight;
  const scale = Math.min(1, limit / Math.max(w, h));
  gl.canvas.width = Math.max(1, Math.round(w * scale));
  gl.canvas.height = Math.max(1, Math.round(h * scale));
  const texture = gl.createTexture(), frame = gl.createFramebuffer();
  try {
    gl.bindTexture(gl.TEXTURE_2D, texture);
    gl.texImage2D(gl.TEXTURE_2D, 0, gl.RGBA, gl.RGBA, gl.UNSIGNED_BYTE, img);
    gl.bindFramebuffer(gl.READ_FRAMEBUFFER, frame);
    gl.framebufferTexture2D(gl.READ_FRAMEBUFFER, gl.COLOR_ATTACHMENT0, gl.TEXTURE_2D, texture, 0);
    if (gl.checkFramebufferStatus(gl.READ_FRAMEBUFFER) !== gl.FRAMEBUFFER_COMPLETE) return false;
    gl.blitFramebuffer(0, h, w, 0, 0, 0, gl.canvas.width, gl.canvas.height, gl.COLOR_BUFFER_BIT, gl.LINEAR);
    if (gl.getError() !== gl.NO_ERROR) return false;
    const view = document.createElement('canvas');
    view.width = gl.canvas.width;
    view.height = gl.canvas.height;
    view.className = 'rgb-preview';
    view.setAttribute('aria-label', img.alt);
    view.getContext('2d').drawImage(gl.canvas, 0, 0);
    img.after(view);
    img.hidden = true;
    return true;
  } finally {
    gl.deleteFramebuffer(frame);
    gl.deleteTexture(texture);
  }
}

function closeMediaViewer() {
  $('lightbox-img')?.parentElement?.querySelector('.rgb-preview')?.remove();
  mediaViewer?.close();
  mediaViewer = null;
}

export async function openMediaLightbox(mediaId, items = state.items, libraryId = null,
                                        adapterId = state.config?.adapter, section = state.sectionId) {
  closeMediaViewer();
  const viewer = catalogFor(adapterId).media?.[section];
  const index = items?.findIndex(x => x.id === mediaId) ?? -1;
  if (viewer && index >= 0) {
    mediaViewer = viewer;
    return viewer.open(items, index, (id, label, lid) => loadMediaImage(id, label, lid ?? libraryId));
  }
  return loadMediaImage(mediaId, '', libraryId);
}

async function loadMediaImage(mediaId, partLabel = '', libraryId = null) {
  const version = ++mediaRevision;
  const section = state.sectionId;
  const current = () => version === mediaRevision && state.view === 'browser' && state.sectionId === section;
  try {
    const img = $('lightbox-img');
    state.lightboxData = null;
    img.hidden = true;
    $('lightbox-export').disabled = true;
    $('lightbox-meta').textContent = '正在载入…';
    const info = await api('preview_media', mediaId, libraryId || null);
    if (!current()) return;
    state.lightboxMode = 'media';
    state.lightboxData = info;
    if (!partLabel) $('lightbox-title').textContent = info.name;
    const original = info.raw_name !== info.name ? info.raw_name : '';
    const label = [original, partLabel || info.group].filter(Boolean).join(' · ');
    $('lightbox-meta').textContent = label + ' · ' + formatBytes(info.bytes);
    img.onload = () => {
      if (state.lightboxData === info) {
        $('lightbox-meta').textContent = [label, img.naturalWidth + ' × ' + img.naturalHeight, formatBytes(info.bytes)].join(' · ');
      }
    };
    img.alt = info.name;
    img.hidden = false;
    $('lightbox-export').disabled = !info.can_export;
    img.src = info.url;
    $('lightbox').hidden = false;
  } catch (err) {
    if (current()) {
      $('lightbox-meta').textContent = '载入失败，请切换图层或重试';
      notice(errorText(err), { error: true });
    }
  }
}

export function openTexLightbox(tex) {
  ++mediaRevision;
  closeMediaViewer();
  $('lightbox-img').hidden = false;
  $('lightbox-export').disabled = !canExport(state.entity?.supported_formats, 'png');
  state.lightboxMode = 'tex';
  state.lightboxData = tex;
  $('lightbox-title').textContent = tex.name;
  $('lightbox-meta').textContent = `${tex.kind} · ${formatBytes(tex.bytes)}`;
  const img = $('lightbox-img');
  img.onload = () => {
    if (state.lightboxData === tex) {
      const rgb = tex.previewRgb && showTextureRgb(img, 4096);
      const hint = rgb ? ' · RGB 预览，导出保留原图' : '';
      $('lightbox-meta').textContent = `${tex.kind} · ${img.naturalWidth} × ${img.naturalHeight} · ${formatBytes(tex.bytes)}${hint}`;
    }
  };
  img.src = tex.url;
  $('lightbox').hidden = false;
}

export function closeLightbox() {
  ++mediaRevision;
  closeMediaViewer();
  $('lightbox').hidden = true;
  const img = $('lightbox-img');
  img.onload = null;
  img.removeAttribute?.('src');
  state.lightboxMode = null;
  state.lightboxData = null;
}

export function handleLightboxKey(event) {
  return mediaViewer?.handleKey?.(event);
}
