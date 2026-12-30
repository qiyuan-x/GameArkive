import { $, el } from '../../api.js';

const PATH_ICON_SVG = {
  毁灭: '<svg viewBox="0 0 24 24"><path d="M12 3 7 9l5 12 5-12-5-6Z"/><path d="M8.5 14h7"/></svg>',
  巡猎: '<svg viewBox="0 0 24 24"><path d="M5 19 19 5M19 5h-6M19 5v6"/><path d="M7 10c2.5-3 6.5-3 9 0"/></svg>',
  智识: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="7"/><circle cx="12" cy="12" r="2.2"/><path d="M12 2.5v2.5M12 19v2.5M2.5 12H5M19 12h2.5"/></svg>',
  同谐: '<svg viewBox="0 0 24 24"><circle cx="9" cy="12" r="5"/><circle cx="15" cy="12" r="5"/></svg>',
  虚无: '<svg viewBox="0 0 24 24"><circle cx="12" cy="12" r="7.5"/><path d="M5.5 15.5c4.5-6 8.5-6 13-3"/></svg>',
  存护: '<svg viewBox="0 0 24 24"><path d="M12 3 5 6.8v5c0 4.6 3 7.8 7 9.2 4-1.4 7-4.6 7-9.2v-5Z"/><path d="M12 7.5v8"/></svg>',
  丰饶: '<svg viewBox="0 0 24 24"><path d="M12 20c4.5-3 6-7 6-11-3.5 0-6 2.5-6 6 0-3.5-2.5-6-6-6 0 4 1.5 8 6 11Z"/></svg>',
  记忆: '<svg viewBox="0 0 24 24"><path d="M12 3.5 18 12l-6 8.5L6 12Z"/><circle cx="12" cy="12" r="2.2"/></svg>',
  欢愉: '<svg viewBox="0 0 24 24"><path d="M3 5q9 4 18 0v5c0 6-5 10-9 11-4-1-9-5-9-11Z"/><path d="m6.5 10 3 1m8-1-3 1M8 14q4 5 8 0"/></svg>',
};
const DEFAULT_PATH_SVG = '<svg viewBox="0 0 24 24"><path d="m12 4 2.4 5.6L20 12l-5.6 2.4L12 20l-2.4-5.6L4 12l5.6-2.4Z"/></svg>';
const FOUR_POINT_STAR = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M12 1.5 14.6 9.4 22.5 12 14.6 14.6 12 22.5 9.4 14.6 1.5 12 9.4 9.4Z"/></svg>';

const DEFAULT_ROT_X = 4;
const DEFAULT_ROT_Y = -14;
const DEFAULT_ROT_Z = -4;

let coneTiltState = null;

function applyConeTransform(rotX, rotY, scale, glareX = 32, glareY = 28) {
  const card = $('cone-card');
  if (!card?.style?.setProperty) return;
  card.style.setProperty('--rx', `${rotX.toFixed(2)}deg`);
  card.style.setProperty('--ry', `${rotY.toFixed(2)}deg`);
  card.style.setProperty('--rz', `${DEFAULT_ROT_Z}deg`);
  card.style.setProperty('--sc', scale.toFixed(3));
  card.style.setProperty('--gx', `${glareX.toFixed(1)}%`);
  card.style.setProperty('--gy', `${glareY.toFixed(1)}%`);
}

function detachConeInteractions() {
  if (!coneTiltState) return;
  const { stage, resetBtn, onDown, onMove, onUp, onWheel, onDblClick, onReset } = coneTiltState;
  stage.removeEventListener?.('pointerdown', onDown);
  window.removeEventListener?.('pointermove', onMove);
  window.removeEventListener?.('pointerup', onUp);
  window.removeEventListener?.('pointercancel', onUp);
  stage.removeEventListener?.('wheel', onWheel);
  stage.removeEventListener?.('dblclick', onDblClick);
  resetBtn?.removeEventListener?.('click', onReset);
  stage.classList?.remove('dragging');
  coneTiltState = null;
}

function attachConeInteractions() {
  const stage = $('cone-stage');
  const resetBtn = $('cone-reset-view');
  if (!stage?.addEventListener) return;
  if (coneTiltState && coneTiltState.stage === stage) return;
  detachConeInteractions();

  const view = {
    rotX: DEFAULT_ROT_X,
    rotY: DEFAULT_ROT_Y,
    scale: 1,
    dragging: false,
    startX: 0,
    startY: 0,
    baseRotX: DEFAULT_ROT_X,
    baseRotY: DEFAULT_ROT_Y,
  };
  const sync = () => {
    const gx = 34 + (view.rotY - DEFAULT_ROT_Y) * 0.7;
    const gy = 30 - (view.rotX - DEFAULT_ROT_X) * 0.9;
    applyConeTransform(view.rotX, view.rotY, view.scale, Math.max(8, Math.min(92, gx)), Math.max(8, Math.min(92, gy)));
  };
  const resetView = () => {
    view.rotX = DEFAULT_ROT_X;
    view.rotY = DEFAULT_ROT_Y;
    view.scale = 1;
    sync();
  };
  const onDown = ev => {
    if (ev.button != null && ev.button !== 0) return;
    view.dragging = true;
    view.startX = ev.clientX || 0;
    view.startY = ev.clientY || 0;
    view.baseRotX = view.rotX;
    view.baseRotY = view.rotY;
    stage.classList?.add('dragging');
    stage.setPointerCapture?.(ev.pointerId);
  };
  const onMove = ev => {
    if (!view.dragging) return;
    const dx = (ev.clientX || 0) - view.startX;
    const dy = (ev.clientY || 0) - view.startY;
    view.rotY = Math.max(-58, Math.min(58, view.baseRotY + dx * 0.24));
    view.rotX = Math.max(-24, Math.min(24, view.baseRotX - dy * 0.16));
    sync();
  };
  const onUp = ev => {
    if (!view.dragging) return;
    view.dragging = false;
    stage.classList?.remove('dragging');
    stage.releasePointerCapture?.(ev.pointerId);
  };
  const onWheel = ev => {
    ev.preventDefault?.();
    const delta = (ev.deltaY || 0) > 0 ? -0.08 : 0.08;
    view.scale = Math.max(0.75, Math.min(1.75, view.scale + delta));
    sync();
  };

  stage.addEventListener('pointerdown', onDown);
  window.addEventListener?.('pointermove', onMove);
  window.addEventListener?.('pointerup', onUp);
  window.addEventListener?.('pointercancel', onUp);
  stage.addEventListener('wheel', onWheel, { passive: false });
  stage.addEventListener('dblclick', resetView);
  resetBtn?.addEventListener?.('click', resetView);

  coneTiltState = { stage, resetBtn, onDown, onMove, onUp, onWheel, onDblClick: resetView, onReset: resetView, resetView };
  resetView();
}

// 首次查看光锥时挂载静态卡面，复用通用图片节点及其导出、加载逻辑。
function mountCone() {
  if ($('cone-stage')) return;
  const img = $('lightbox-img');
  const body = img.parentElement;
  img.insertAdjacentHTML('beforebegin', `
    <div id="cone-stage" class="cone-stage">
      <div id="cone-card" class="cone-card-3d">
        <div class="cone-back-plate" aria-hidden="true"></div>
        <div class="cone-front-plate">
          <div class="cone-gold-frame" aria-hidden="true"></div>
          <div class="cone-glare" aria-hidden="true"></div>
        </div>
        <div id="cone-badge-layer" class="cone-badge-layer" aria-hidden="true" hidden>
          <span id="cone-card-path-icon" class="cone-card-path-icon"></span>
          <span id="cone-card-stars" class="cone-card-stars"></span>
        </div>
      </div>
      <div id="cone-prism-glow" class="cone-prism-glow" aria-hidden="true" hidden></div>
    </div>
    <div id="cone-caption" hidden>
      <div id="cone-path"></div>
      <div id="cone-title"></div>
      <div id="cone-stars"></div>
      <div id="cone-number"></div>
    </div>
  `);
  $('cone-card').querySelector('.cone-front-plate').prepend(img);
  body.insertAdjacentHTML('afterend', `
    <div id="cone-tools" hidden>
      <button type="button" id="cone-prev" class="btn small ghost" title="上一张光锥（←）">上一张</button>
      <select id="cone-layer" aria-label="展示模式或原图图层"></select>
      <button type="button" id="cone-reset-view" class="btn small ghost" title="还原默认斜角" hidden>重置视角</button>
      <button type="button" id="cone-next" class="btn small ghost" title="下一张光锥（→）">下一张</button>
    </div>
  `);
}

export function handleKey(event) {
  if (!['ArrowLeft', 'ArrowRight'].includes(event.key)) return false;
  event.preventDefault();
  $(event.key === 'ArrowLeft' ? 'cone-prev' : 'cone-next').click();
  return true;
}

// 浏览范围来自当前搜索和星级筛选，卡面展示与原图共用同一个导出 ID。
export function openCone(items, index, loadImage) {
  mountCone();
  const item = items[index];
  const layers = [item, ...(item.parts || [])];
  const selector = $('cone-layer');
  const options = ['光锥展示', ...layers.map(layer => (layer.part_label || '卡面') + ' · 原图')];
  selector.replaceChildren(...options.map(label => el('option', '', label)));
  $('cone-tools').hidden = false;
  $('cone-path').textContent = item.path_name || '光锥';
  $('cone-title').textContent = item.name;
  $('cone-stars').textContent = '★'.repeat(item.rarity || 0);
  $('cone-number').textContent = '光锥  /  ' + item.number;
  const pathIconEl = $('cone-card-path-icon');
  if (pathIconEl) pathIconEl.innerHTML = PATH_ICON_SVG[item.path_name] || DEFAULT_PATH_SVG;
  const cardStarsEl = $('cone-card-stars');
  if (cardStarsEl) cardStarsEl.innerHTML = FOUR_POINT_STAR.repeat(Math.max(0, Number(item.rarity) || 0));

  $('lightbox').dataset.rarity = item.rarity;
  $('cone-prev').disabled = index === 0;
  $('cone-next').disabled = index === items.length - 1;
  $('cone-prev').onclick = () => openCone(items, index - 1, loadImage);
  $('cone-next').onclick = () => openCone(items, index + 1, loadImage);
  const select = layer => {
    const display = layer === 0;
    const asset = layers[display ? 0 : layer - 1];
    $('lightbox').classList.toggle('cone-display', display);
    $('cone-caption').hidden = !display;
    const badgeLayer = $('cone-badge-layer');
    const prismGlow = $('cone-prism-glow');
    const resetBtn = $('cone-reset-view');
    if (badgeLayer) badgeLayer.hidden = !display;
    if (prismGlow) prismGlow.hidden = !display;
    if (resetBtn) resetBtn.hidden = !display;
    if (display) {
      attachConeInteractions();
      coneTiltState?.resetView?.();
    } else {
      detachConeInteractions();
    }
    $('lightbox-title').textContent = display ? '光锥展示' : asset.name;
    return loadImage(asset.id, display ? item.group : asset.part_label, item.library_id || null);
  };
  selector.onchange = () => select(selector.selectedIndex);
  return select(0);
}

export function closeCone() {
  detachConeInteractions();
  $('cone-prev').onclick = $('cone-next').onclick = $('cone-layer').onchange = null;
  $('cone-tools').hidden = $('cone-caption').hidden = true;
  if ($('cone-badge-layer')) $('cone-badge-layer').hidden = true;
  if ($('cone-prism-glow')) $('cone-prism-glow').hidden = true;
  if ($('cone-reset-view')) $('cone-reset-view').hidden = true;
  $('lightbox').classList.remove('cone-display');
}
