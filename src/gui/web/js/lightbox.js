import { $, api, errorText, formatBytes, notice } from './api.js';
import { catalogFor } from './games/catalogs.mjs';
import { state } from './state.js';
import { canExport } from './formats.mjs';

let mediaRevision = 0;
let mediaViewer = null;

function closeMediaViewer() {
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
      $('lightbox-meta').textContent = `${tex.kind} · ${img.naturalWidth} × ${img.naturalHeight} · ${formatBytes(tex.bytes)}`;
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
