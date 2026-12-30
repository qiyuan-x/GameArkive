/**
 * 3D 展示工作台：
 * - 首次打开自动加载角色 Idle 动作（无 Idle 则回退静姿）；
 * - 若该角色尚未生成封面，加载完成后自动截取 Idle + 3/4 侧面全身封面并原地刷新卡片；
 * - 返回列表时不重绘整页、保留滚动位置。
 */

import { $, api, btn, el, errorText, formatBytes, notice } from './api.js';
import { actionTitle, catalogFor } from './games/catalogs.mjs';
import { LAYER_ORDER, state } from './state.js';
import { degradedPreview, thumbRefresher } from './thumb_queue.js';

let viewer = null;
const renderModes = new Map();
const expandedCollections = new Set();
const expandedLayers = new Set();
let phaseIdleId = '';
let showcaseReturn = null;
let texFillTimer = null;
let texFillPending = false;
let degradedModel = false;
let captureAfterFill = null;
let texFillRevision = 0;
let mediaRevision = 0;
let mediaViewer = null;
const activeCatalog = () => catalogFor(state.config?.adapter);
let callbacks = {
  onBack: null,
  onThumbUpdated: null,
};

function stopTexFillPoll() {
  ++texFillRevision;
  captureAfterFill = null;
  if (texFillTimer) {
    clearTimeout(texFillTimer);
    texFillTimer = null;
  }
  texFillPending = false;
}

// 补图跟随模型，切换同一模型的动作不应中断轮询。
function scheduleTexFillPoll(entityId, modelId) {
  stopTexFillPoll();
  const version = texFillRevision;
  const current = () => version === texFillRevision && state.view === 'studio'
    && entityId === state.entity?.id && modelId === state.model?.id;
  texFillPending = true;
  drawTextures();
  const step = async () => {
    if (!current()) return;
    texFillTimer = null;
    try {
      const res = await api('model_textures', entityId, modelId);
      if (!current()) return;
      if (Array.isArray(res?.textures)) {
        state.textures = res.textures;
        if (state.loadedEntityId === entityId && state.loadedModelId === modelId) {
          await viewer?.updateMaterialMaps?.(state.textures);
          if (!current()) return;
        }
      }
      if (res?.error) throw new Error(res.error);
      texFillPending = !res?.complete && Boolean(res?.pending);
      if (!texFillPending && res?.status) {
        const degraded = degradedPreview(res);
        if (degraded && !degradedModel) reportExtraction(res);
        degradedModel = degraded;
      }
    } catch (err) {
      if (!current()) return;
      texFillPending = false;
      captureAfterFill = null;
      notice(`补全贴图失败：${errorText(err)}`, { error: true });
    }
    drawTextures();
    if (texFillPending) texFillTimer = setTimeout(step, 900);
    else if (captureAfterFill) {
      const capture = captureAfterFill;
      captureAfterFill = null;
      capture();
    }
  };
  texFillTimer = setTimeout(step, 900);
}

const EYE_ON_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M2 12s3.5-6 10-6 10 6 10 6-3.5 6-10 6-10-6-10-6Z"/><circle cx="12" cy="12" r="2.8"/></svg>';
const EYE_OFF_SVG = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M3 3l18 18"/><path d="M10.6 10.6a2.5 2.5 0 0 0 3.4 3.4"/><path d="M9.9 5.2A10.6 10.6 0 0 1 12 5c6.5 0 10 7 10 7a17.5 17.5 0 0 1-3.2 4.3"/><path d="M6.6 6.6A17.7 17.7 0 0 0 2 12s3.5 7 10 7a9.9 9.9 0 0 0 4.2-.9"/></svg>';

function makeEyeButton(visible, onClick, title) {
  const b = el('button', visible ? 'eye-icon-btn on' : 'eye-icon-btn off');
  b.type = 'button';
  b.title = title;
  b.setAttribute('aria-label', title);
  b.setAttribute('aria-pressed', String(visible));
  b.innerHTML = visible ? EYE_ON_SVG : EYE_OFF_SVG;
  b.addEventListener('click', ev => {
    ev.stopPropagation();
    onClick();
  });
  return b;
}

function hasTextSelection() {
  const sel = window.getSelection?.();
  return Boolean(sel && !sel.isCollapsed && sel.toString().trim());
}

function selectableCard(cls, onActivate) {
  const card = el('div', cls);
  card.role = 'button';
  card.tabIndex = 0;
  card.addEventListener('click', ev => {
    if (hasTextSelection()) return;
    onActivate(ev);
  });
  card.addEventListener('keydown', ev => {
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      onActivate(ev);
    }
  });
  return card;
}

function roleOf(action) {
  return action.action_role || (action.is_showcase ? 'showcase_transition' : 'common');
}

function isCommonAction(action) {
  return ['common', 'showcase_loop'].includes(roleOf(action));
}

function reportExtraction({ status = {}, diagnostics = {} }, motionOnly = false) {
  const notes = [];
  if (diagnostics.stale_index_sources?.length) notes.push('部分资源包已失效，请更新扫描');
  if (diagnostics.dependency_truncated) notes.push('依赖探测未完成');
  if (diagnostics.alignment_warning) notes.push('动画数据未对齐');
  if (status.binding === 'missing_base_clip') notes.push('基础动作缺失');
  if (status.binding === 'no_tracks') notes.push('动作没有可用轨道');
  if (!motionOnly) {
    if (status.material === 'none') notes.push('模型没有材质');
    else if (['partial', 'unresolved'].includes(status.material)) notes.push('材质引用不完整');
    else if (['missing', 'partial'].includes(status.texture)) notes.push('部分贴图缺失');
  }
  if (notes.length) notice(notes.join(' · '));
}

function formatActionDuration(sec) {
  const n = Number(sec);
  return Number.isFinite(n) && n > 0 ? `${n.toFixed(2)}s` : '';
}

function actionsForCurrentModel() {
  const all = (state.entity?.actions || []).filter(a => roleOf(a) !== 'showcase_transition');
  const model = state.model;
  if (!model) return all;
  if (model.static_only ?? model.is_weapon) return [];
  const variant = model.variant_key || '';
  const base = model.motion_base || '';
  const shared = all.filter(a => (a.variant_key || '') === base ||
    (!a.variant_key && a.motion_base === base));
  if (variant === base) return shared;

  const own = all.filter(a => a.variant_key === variant);
  return activeCatalog().variantActions({ model, own, shared });
}

function primaryModelsOf(entity = state.entity) {
  const all = entity?.models || [];
  const primary = all.filter(m => !m.is_scene_alt);
  return primary.length ? primary : all;
}

function modelById(id, entity = state.entity) {
  return (entity?.models || []).find(m => m.id === id) || null;
}

function primaryModelFor(model, entity = state.entity) {
  if (!model) return null;
  if (!model.is_scene_alt) return model;
  const primary = primaryModelsOf(entity);
  return primary.find(p => Object.values(p.scene_models || {}).includes(model.id))
    || primary.find(p => (p.variant_key || '') === (model.parent_variant_key || ''))
    || model;
}

function currentVariantShowcase() {
  return activeCatalog().showcase?.(state.entity, state.model) ?? null;
}

function syncShowcaseControls() {
  const sc = currentVariantShowcase();
  const toggleBtn = $('dock-btn-showcase');
  const bar = $('showcase-bar');
  const available = Boolean(sc && viewer?.model && state.loadedModelId === state.model.id && !state.changing);
  if (toggleBtn) {
    $('showcase-separator').hidden = !sc;
    toggleBtn.hidden = !sc;
    toggleBtn.textContent = sc?.label || '';
    toggleBtn.disabled = !available;
    toggleBtn.setAttribute('aria-pressed', String(Boolean(state.showcaseMode && sc)));
  }
  if (!bar) return;
  if (!state.showcaseMode || !sc) {
    bar.hidden = true;
    bar.replaceChildren();
    return;
  }
  bar.hidden = false;
  bar.replaceChildren(...sc.tabs.map(t => {
    const active = state.showcaseTab === t.id;
    const b = btn(t.label, () => switchShowcaseTab(t.id), active ? 'dock-btn active' : 'dock-btn');
    b.disabled = state.changing;
    b.title = state.entity.actions.find(a => a.id === sc.states[sc.poses?.[t.id] ?? t.id])?.name || t.label;
    b.setAttribute('role', 'tab');
    b.setAttribute('aria-selected', String(active));
    return b;
  }));
}

function pickIdleActionForModel(model) {
  if (!model || (model.static_only ?? model.is_weapon) || !state.entity) return null;
  const targetId = phaseIdleId || (model.idle_action_id ?? state.entity.idle_action_id);
  return state.entity.actions?.find(a => a.id === targetId) || null;
}

function resetLayerDetails() {
  expandedCollections.clear();
  expandedLayers.clear();
  phaseIdleId = '';
}

function refreshLayerSelection() {
  drawMeshes();
  if (!viewer || !state.model || state.loadedModelId !== state.model.id) return;
  const visible = viewer.getCollectionsSummary().filter(col => col.visible);
  const altIdle = activeCatalog().altIdle?.(visible, actionsForCurrentModel());
  const nextId = altIdle?.id || '';
  if (phaseIdleId === nextId || state.showcaseMode) {
    if (!state.changing && state.action && viewer.getCompanionActors().length) {
      syncLayerAnimations(state.revision, state.action, true);
    }
    return;
  }
  phaseIdleId = nextId;
  const idle = pickIdleActionForModel(state.model);
  if (idle) showPreview(idle, false);
}

export function initStudio(cbs) {
  callbacks = { ...callbacks, ...cbs };

  $('close-studio').addEventListener('click', () => leaveStudio());

  $('dock-btn-view').addEventListener('click', ev => {
    ev.stopPropagation();
    togglePopover('view');
  });
  $('dock-anim-picker').addEventListener('click', ev => {
    ev.stopPropagation();
    togglePopover('animations');
  });

  $('layers-drawer-tab').addEventListener('click', ev => {
    ev.stopPropagation();
    setLayersOpen(!state.layersOpen);
  });
  $('popover-layers-close').addEventListener('click', () => setLayersOpen(false));
  $('popover-view-close').addEventListener('click', () => setPopover(null));

  for (const tfBtn of document.querySelectorAll('[data-tf]')) {
    tfBtn.addEventListener('click', () => {
      viewer?.setTransformMode(tfBtn.dataset.tf);
      syncTransformBar();
    });
  }
  $('tf-undo-btn').addEventListener('click', () => {
    viewer?.undo();
    drawMeshes();
  });
  $('tf-reset-btn').addEventListener('click', () => {
    viewer?.resetMeshOffsets(null);
    drawMeshes();
  });

  $('tex-tab-base').addEventListener('click', () => {
    state.textureTab = 'basecolor';
    syncTextureTabs();
    drawTextures();
  });
  $('tex-tab-other').addEventListener('click', () => {
    state.textureTab = 'other';
    syncTextureTabs();
    drawTextures();
  });

  $('viewport').addEventListener('pointerdown', ev => {
    if (!state.activePopover) return;
    if (ev.target.closest('.stage-popover') || ev.target.closest('.dock-wrap') || ev.target.closest('.transform-bar')) return;
    setPopover(null);
  });

  for (const camBtn of document.querySelectorAll('[data-cam]')) {
    camBtn.addEventListener('click', () => viewer?.setCameraPreset(camBtn.dataset.cam));
  }
  for (const rBtn of document.querySelectorAll('[data-render]')) {
    rBtn.addEventListener('click', () => {
      renderModes.set(state.config?.adapter, rBtn.dataset.render);
      syncRenderButtons(rBtn.dataset.render);
      viewer?.setRenderMode(rBtn.dataset.render);
    });
  }
  for (const bgBtn of document.querySelectorAll('[data-backdrop]')) {
    bgBtn.addEventListener('click', () => {
      state.backdrop = bgBtn.dataset.backdrop;
      setStudioBackdrop(state.backdrop);
    });
  }

  $('toggle-outline').addEventListener('click', e => {
    const next = e.currentTarget.getAttribute('aria-pressed') !== 'true';
    e.currentTarget.setAttribute('aria-pressed', String(next));
    viewer?.setOutlineVisible(next);
  });
  $('toggle-inplace').addEventListener('click', e => {
    const next = e.currentTarget.getAttribute('aria-pressed') !== 'true';
    e.currentTarget.setAttribute('aria-pressed', String(next));
    viewer?.setLockInPlace(next);
  });
  $('toggle-skeleton').addEventListener('click', e => {
    const next = e.currentTarget.getAttribute('aria-pressed') !== 'true';
    e.currentTarget.setAttribute('aria-pressed', String(next));
    viewer?.setSkeletonVisible(next);
  });
  $('dock-btn-showcase')?.addEventListener('click', toggleShowcaseMode);

  $('play-toggle').addEventListener('click', () => viewer?.toggle());
  $('prev-frame').addEventListener('click', () => viewer?.stepFrame(-1));
  $('next-frame').addEventListener('click', () => viewer?.stepFrame(1));
  $('timeline').addEventListener('input', e => {
    if (viewer) {
      viewer.playing = false;
      viewer.seek(e.target.value);
    }
  });
  $('speed').addEventListener('change', e => { if (viewer) viewer.speed = Number(e.target.value); });

  $('action-search').addEventListener('input', drawActions);
  $('action-scope-common').addEventListener('click', () => {
    state.actionScope = 'common';
    syncActionScopeButtons();
    drawActionCategories();
    drawActions();
  });
  $('action-scope-all').addEventListener('click', () => {
    state.actionScope = 'all';
    syncActionScopeButtons();
    drawActionCategories();
    drawActions();
  });

  $('mesh-reset-pos').addEventListener('click', () => {
    viewer?.resetMeshOffsets(null);
    drawMeshes();
  });

  $('studio-export-btn').addEventListener('click', ev => {
    ev.stopPropagation();
    const menu = $('studio-export-menu');
    menu.hidden = !menu.hidden;
  });
  $('export-model-fbx').addEventListener('click', () => {
    $('studio-export-menu').hidden = true;
    exportFbx(false);
  });
  $('export-action-fbx').addEventListener('click', () => {
    $('studio-export-menu').hidden = true;
    exportFbx(true);
  });
  $('export-all-tex').addEventListener('click', () => {
    $('studio-export-menu').hidden = true;
    exportTextures(null);
  });

  document.addEventListener('click', ev => {
    const wrap = $('studio-export-wrap');
    if (wrap && !wrap.contains(ev.target)) $('studio-export-menu').hidden = true;
  });

  $('lightbox-close').addEventListener('click', closeLightbox);
  $('lightbox').addEventListener('click', e => { if (e.target === $('lightbox')) closeLightbox(); });
  $('lightbox-export').addEventListener('click', async () => {
    if (!state.lightboxData) return;
    if (state.lightboxMode === 'tex') await exportTextures(state.lightboxData.name);
    else if (state.lightboxMode === 'media') await exportMedia(state.lightboxData.id, state.lightboxData.library_id || null);
  });
  window.addEventListener('keydown', e => {
    const tag = (e.target?.tagName || '').toLowerCase();
    const typing = tag === 'input' || tag === 'textarea' || tag === 'select';
    if (!typing && !$('lightbox').hidden && mediaViewer?.handleKey?.(e)) return;
    if (!typing && state.view === 'studio') {
      if (e.code === 'Space' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        if ($('lightbox').hidden) {
          e.preventDefault();
          if (document.activeElement && document.activeElement.tagName === 'BUTTON') {
            document.activeElement.blur();
          }
          viewer?.toggle();
        }
        return;
      }
      if (e.key.toLowerCase() === 'n' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        setLayersOpen(!state.layersOpen);
        return;
      }
    }
    if (e.key === 'Escape') {
      if (!$('lightbox').hidden) closeLightbox();
      else if (viewer?.getMoveState?.().selected) {
        viewer.clearMoveSelection();
        drawMeshes();
      }
      else if (state.activePopover) setPopover(null);
      else if (state.layersOpen) setLayersOpen(false);
      else if (state.showcaseMode && !state.changing) restoreStudio();
      else if (state.view === 'studio') leaveStudio();
    }
  });
}

function syncActionScopeButtons() {
  $('action-scope-common')?.classList.toggle('active', state.actionScope === 'common');
  $('action-scope-all')?.classList.toggle('active', state.actionScope === 'all');
}

function syncTextureTabs() {
  $('tex-tab-base')?.classList.toggle('active', state.textureTab === 'basecolor');
  $('tex-tab-other')?.classList.toggle('active', state.textureTab === 'other');
}

function setLayersOpen(open) {
  state.layersOpen = Boolean(open);
  if (open) {
    if (state.activePopover === 'animations' || $('viewport').clientWidth < 610) setPopover(null);
    drawMeshes();
  }
  $('layers-drawer').hidden = !state.layersOpen;
  $('viewport').classList.toggle('layers-open', state.layersOpen);
  $('layers-drawer-tab').setAttribute('aria-expanded', String(state.layersOpen));
}

function syncTransformBar() {
  const moveState = viewer ? viewer.getMoveState() : { mode: 'translate', selected: null, hasMoved: false, canUndo: false };
  const bar = $('transform-bar');
  if (!bar) return;
  bar.hidden = !moveState.selected && !moveState.hasMoved && !moveState.canUndo;
  for (const b of document.querySelectorAll('[data-tf]')) {
    b.hidden = !moveState.selected;
    b.classList.toggle('active', b.dataset.tf === moveState.mode);
  }
  const undoBtn = $('tf-undo-btn');
  if (undoBtn) undoBtn.disabled = !moveState.canUndo;
  const rst = $('tf-reset-btn');
  if (rst) rst.disabled = !moveState.hasMoved;
}

export function setStudioBackdrop(backdrop) {
  syncBackdropButtons(backdrop);
  viewer?.setBackdrop(backdrop, state.config?.adapter || '');
}

function setPopover(name) {
  if (state.layersOpen && (name === 'animations' || (name === 'view' && $('viewport').clientWidth < 610))) {
    setLayersOpen(false);
  }
  state.activePopover = name;
  $('popover-animations').hidden = name !== 'animations';
  $('popover-view').hidden = name !== 'view';
  $('dock-anim-picker')?.classList.toggle('active', name === 'animations');
  $('dock-btn-view')?.classList.toggle('active', name === 'view');
}

function togglePopover(name) {
  setPopover(state.activePopover === name ? null : name);
}

function syncRenderButtons(mode) {
  for (const b of document.querySelectorAll('[data-render]')) {
    b.classList.toggle('active', b.dataset.render === mode);
  }
  $('outline-row').hidden = mode !== 'toon';
}

function syncBackdropButtons(bg) {
  for (const b of document.querySelectorAll('[data-backdrop]')) {
    b.classList.toggle('active', b.dataset.backdrop === bg);
  }
}

function setStageStatus(mode, text = '', isError = false, pct = null) {
  $('studio-page').dataset.mode = mode;
  const status = $('scene-status');
  const txtEl = $('scene-status-text');
  const pctEl = $('scene-status-pct');
  const progWrap = $('scene-progress-wrap');
  const progFill = $('scene-progress-fill');

  if (txtEl) txtEl.textContent = text;
  else status.textContent = text;

  const showPct = !isError && typeof pct === 'number' && pct >= 0;
  if (pctEl) {
    pctEl.hidden = !showPct;
    if (showPct) pctEl.textContent = `${Math.min(100, Math.max(0, Math.round(pct)))}%`;
  }
  if (progWrap && progFill) {
    progWrap.hidden = !showPct;
    if (showPct) progFill.style.width = `${Math.min(100, Math.max(0, Math.round(pct)))}%`;
  }

  status.hidden = !text;
  status.classList.toggle('error', isError);
}

function findCardItem(entityId) {
  const inItems = (state.items || []).find(x => x.id === entityId);
  if (inItems) return inItems;
  for (const blk of state.overviewBlocks || []) {
    const found = (blk.items || []).find(x => x.id === entityId);
    if (found) return found;
  }
  return null;
}

function disposeViewer() {
  if (!viewer) return;
  try {
    viewer.dispose();
  } catch { /* ignore */ }
  viewer = null;
}

export function leaveStudio() {
  setPopover(null);
  // 退出 3D 查看器立即停止渲染循环并彻底释放 WebGL 显存与场景几何/贴图，杜绝后台常驻高占用
  resetStudioCache();
  callbacks.onBack?.();
}

export function resetStudioCache() {
  closeLightbox();
  ++state.revision;
  stopTexFillPoll();
  state.entity = null;
  state.loadedEntityId = null;
  state.model = null;
  showcaseReturn = null;
  state.loadedModelId = null;
  state.action = null;
  state.shownActionId = null;
  state.showcaseMode = false;
  state.showcaseTab = null;
  state.showcasePose = null;
  state.textures = [];
  state.changing = false;
  syncShowcaseControls();
  disposeViewer();
}

function updateStudioMetaLine() {
  const detail = state.entity;
  if (!detail) return;
  const matchedCount = actionsForCurrentModel().length;
  $('studio-entity-meta').textContent = `${detail.model_count} 模型 · ${matchedCount} 动作${detail.version ? ' · ' + detail.version : ''}`;
}

export async function openEntity(entityId) {
  // 进入 3D 查看器时仅暂停后台封面队列并释放离屏上下文，退出查看器后自动无缝续跑
  thumbRefresher.pause();
  stopTexFillPoll();
  const version = ++state.revision;
  state.entity = null;
  state.loadedEntityId = null;
  state.model = null;
  showcaseReturn = null;
  state.loadedModelId = null;
  state.action = null;
  state.shownActionId = null;
  state.actionGroup = '全部';
  state.actionScope = 'common';
  state.showcaseMode = false;
  state.showcaseTab = null;
  state.showcasePose = null;
  state.textureTab = 'basecolor';
  state.textures = [];
  resetLayerDetails();
  syncActionScopeButtons();
  syncTextureTabs();
  syncShowcaseControls();
  setPopover(null);
  setLayersOpen(false);
  disposeViewer();

  $('browser-page').hidden = true;
  $('studio-page').hidden = false;
  state.view = 'studio';

  $('studio-crumb').textContent = state.config?.game_name || '';
  $('studio-entity-name').textContent = '载入中…';
  $('studio-entity-aka').textContent = '';
  $('studio-entity-meta').textContent = '';
  $('action-search').value = '';
  setStageStatus('loading-static', '读取模型…');
  drawTransport();

  try {
    const detail = await api('entity_detail', entityId);
    if (version !== state.revision) return;
    state.entity = detail;
    state.model = modelById(detail.default_model_id, detail) || primaryModelsOf(detail)[0] || null;

    const secLabel = (state.sections || []).find(s => s.id === detail.section)?.label || detail.section;
    $('studio-crumb').textContent = `${state.config?.game_name || ''} / ${secLabel}`;
    $('studio-entity-name').textContent = detail.name;
    $('studio-entity-name').title = [detail.english_name, detail.code].filter(Boolean).join(' · ');
    const original = detail.english_name || detail.code;
    $('studio-entity-aka').textContent = detail.has_cn && original !== detail.name ? original : '';
    state.actionGroup = defaultActionGroupForModel();
    updateStudioMetaLine();

    drawModels();
    drawActionCategories();
    drawActions();
    drawMeshes();
    drawTextures();
    syncShowcaseControls();

    if (!state.model) {
      setStageStatus('error', '该条目下没有可用模型', true);
      return;
    }

    // 默认优先加载该外观对应的原版 Idle 动作；若卡片尚无封面且未在后台刷新则静默保存左侧 3/4 封面
    const idleAction = pickIdleActionForModel(state.model);
    const card = findCardItem(detail.id);
    const needAutoThumb = !card?.thumb_ready && !card?.thumb_degraded && !thumbRefresher.isRefreshing(detail.id);
    await showPreview(idleAction, false, { autoCaptureThumb: needAutoThumb, forceReloadModel: true });
  } catch (err) {
    if (version !== state.revision) return;
    setStageStatus('error', errorText(err), true);
  }
}

function mappedHeading(extra = '') {
  const owner = state.entity?.has_cn ? state.entity.name : '';
  return [owner, extra !== owner ? extra : ''].filter(Boolean).join(' · ');
}

function drawModels() {
  const list = $('model-list');
  const models = primaryModelsOf(state.entity);
  const currentPrimary = primaryModelFor(state.model);
  $('model-count').textContent = models.length ? `${models.length}` : '';
  if (!models.length) {
    list.replaceChildren(el('p', 'muted', '暂无可切换的模型'));
    return;
  }

  list.replaceChildren(...models.map(m => {
    const active = m.id === currentPrimary?.id;
    const card = selectableCard(active ? 'variant-group active' : 'variant-group', () => selectModelVariant(m));
    card.setAttribute('aria-pressed', String(active));
    const title = state.entity.section === 'enemies' && m.form_name
      ? m.form_name : mappedHeading(m.skin_name || m.form_name);
    const head = el('div', 'variant-head');
    head.append(el('b', '', title || m.name));
    const kind = m.skin_name ? '时装' : ({ mech: '机甲', attachment: '部件', weapon: '武器' }[m.component_kind]);
    if (kind) head.append(el('span', 'art2d-tag', kind));
    else if (m.scene_key === 'render') head.append(el('span', 'art2d-tag', m.scene_label));
    else if (m.motion_base || m.form_name) head.append(el('span', 'art2d-tag', '形态'));
    else if (!m.variant_key && models.length > 1) head.append(el('span', 'art2d-tag', '默认'));
    card.title = m.name;
    card.append(head);
    if (title && title !== m.name) card.append(el('span', 'variant-native', m.name));
    return card;
  }));
}

function defaultActionGroupForModel() {
  const actions = scopedActions();
  const groups = state.entity?.action_groups?.length ? state.entity.action_groups : ['待机', '全部'];
  if (groups.includes('待机') && actions.some(a => a.group === '待机')) return '待机';
  return '全部';
}

async function selectModelVariant(model) {
  if (!model || model.id === primaryModelFor(state.model)?.id) return;
  if (state.showcaseMode) leaveShowcase();
  state.model = model;
  resetLayerDetails();
  $('action-search').value = '';
  state.action = null;
  state.shownActionId = null;
  state.actionGroup = defaultActionGroupForModel();
  updateStudioMetaLine();
  drawModels();
  drawActionCategories();
  drawActions();
  syncShowcaseControls();

  const idleAction = pickIdleActionForModel(model);
  await showPreview(idleAction, false, { forceReloadModel: true });
}

async function resolveCompanionUrlsForAction(action, { companionsOnly = false, nextClip = false } = {}) {
  if (!action || !viewer || !state.entity || !state.model) return [];
  const entityId = state.entity.id;
  const modelId = state.model.id;
  const requests = [];
  const overlay = !companionsOnly && activeCatalog().skinOverlay?.(action, state.model, state.entity);
  if (overlay) {
    requests.push(api('preview_animation', entityId, modelId, overlay.id)
      .then(res => ({ key: 'skin_overlay', url: res.url })));
  }
  for (const comp of viewer.getCompanionActors(nextClip)) {
    if (comp.actorCode === state.entity.code) continue;
    requests.push(api('preview_companion_idle', entityId, modelId, comp.actorCode, false, action.name)
      .then(res => res?.found && { key: comp.bipName, url: res.url }));
  }
  // 附加轨缺失不得阻断主体。
  const rows = await Promise.allSettled(requests);
  return rows.filter(r => r.status === 'fulfilled' && r.value?.url).map(r => r.value);
}

// 链接只在本次展示内复用。退出或更换外观时连同同行者的动作一起释放。
async function showcaseMotion(session, action) {
  const key = `${state.model.id}:${action.id}`;
  if (session.motions.has(key)) return session.motions.get(key);
  const [main, companions] = await Promise.all([
    api('preview_animation', state.entity.id, state.model.id, action.id, false, true),
    resolveCompanionUrlsForAction(action, { nextClip: true }),
  ]);
  const motion = { url: main.url, companions };
  session.motions.set(key, motion);
  return motion;
}

async function switchShowcaseTab(toTab, { immediate = false } = {}) {
  const sc = currentVariantShowcase();
  if (!sc || !state.entity || !state.model || !sc.tabs.some(t => t.id === toTab)) return false;

  if (state.changing || !state.showcaseMode || !showcaseReturn || !viewer?.model) return false;
  const prevPose = state.showcasePose;
  const session = showcaseReturn;
  const previousTab = state.showcaseTab;
  if (sc.mode === 'motion') {
    const action = state.entity.actions.find(a => a.id === sc.states[toTab]);
    if (!action || state.loadedModelId !== state.model.id) return false;
    state.showcaseTab = toTab;
    const loaded = await showPreview(action, false, { keepShowcase: true });
    if (session !== showcaseReturn) return false;
    if (!loaded) state.showcaseTab = previousTab;
    syncShowcaseControls();
    return loaded;
  }
  const { transAction, loopAction, targetPose, fromTab } = sc.transition(toTab, prevPose, state.entity.actions, state.showcaseTab);
  if (!loopAction) return false;

  const version = ++state.revision;
  state.showcaseTab = toTab;
  state.changing = true;
  setStageStatus('loading-motion', '切换展示视角…', false, 30);
  syncShowcaseControls();
  drawTransport();

  try {
    const needTrans = transAction && transAction.id !== loopAction.id;
    const [transRes, loopRes] = await Promise.all([
      needTrans ? showcaseMotion(session, transAction).catch(() => null) : null,
      showcaseMotion(session, loopAction),
    ]);
    if (version !== state.revision) return false;

    const result = await viewer.playShowcaseSequence({
      transUrl: transRes?.url || '',
      loopUrl: loopRes?.url || '',
      companionTransUrls: transRes?.companions || [],
      companionLoopUrls: loopRes.companions,
      fromTab, toTab, camera: sc.camera,
      immediate,
      isCurrent: () => version === state.revision,
      onLoopStart: () => {
        // 新动作还在读取时上一过渡也可能结束；按实际播放更新，不覆盖新页签。
        if (session !== showcaseReturn) return;
        state.action = loopAction;
        state.shownActionId = loopAction.id;
        drawMeshes();
        drawActions();
        syncShowcaseControls();
        drawTransport();
      },
    });
    if (version !== state.revision) return false;
    if (!result) throw new Error('展示动作未能加载。');
    state.showcasePose = targetPose;
    state.action = result.transitioning ? transAction : loopAction;
    state.shownActionId = state.action.id;
    drawMeshes();
    drawActions();
    state.changing = false;
    setStageStatus('motion');
    syncShowcaseControls();
    drawTransport();
    return true;
  } catch (err) {
    if (version !== state.revision) return false;
    state.changing = false;
    session.motions.clear();
    state.showcaseTab = previousTab;
    setStageStatus(state.shownActionId ? 'motion' : 'static');
    notice(`展示切换失败：${errorText(err)}`, { error: true });
    syncShowcaseControls();
    drawTransport();
    return false;
  }
}

function leaveShowcase() {
  const saved = showcaseReturn;
  showcaseReturn = null;
  state.showcaseMode = false;
  state.showcaseTab = null;
  state.showcasePose = null;
  if (saved) state.model = saved.model;
  if (saved?.mode !== 'motion') viewer?.exitShowcaseCamera(false);
  syncShowcaseControls();
  return saved;
}

async function restoreStudio() {
  const saved = leaveShowcase();
  if (!saved) return;
  const loading = showPreview(saved.action, false, { forceReloadModel: state.loadedModelId !== saved.model.id });
  const revision = state.revision;
  const ok = await loading;
  if (!ok || revision !== state.revision || saved.model !== state.model) return;
  viewer.restoreView(saved.view);
  drawMeshes();
  if (saved.action && viewer.getCompanionActors().length) {
    await syncLayerAnimations(revision, saved.action, true);
  }
}

async function toggleShowcaseMode() {
  if (!state.entity || !state.model || state.changing || !viewer?.model) return;
  if (state.showcaseMode) return restoreStudio();
  const sc = currentVariantShowcase();
  if (!sc) return;
  setPopover(null);
  const { initialTab } = sc;
  const saved = { mode: sc.mode, model: state.model, action: state.action, view: viewer.captureView(), motions: new Map() };
  showcaseReturn = saved;
  state.showcaseMode = true;
  state.showcaseTab = initialTab;
  if (sc.mode === 'motion') {
    const loaded = await switchShowcaseTab(initialTab);
    if (!loaded && saved === showcaseReturn) leaveShowcase();
    return;
  }
  const { loopAction, targetPose } = sc.transition(initialTab, null, state.entity.actions, null);
  if (!loopAction) return leaveShowcase();
  const primary = primaryModelFor(state.model);
  const ui = modelById(primary.scene_models?.ui);
  state.showcasePose = targetPose;
  // 只使用当前外观的展示模型。仅含道具或缺失网格时退回同外观常规模型。
  const candidates = sc.camera?.model !== 'primary' && ui && ui.id !== primary.id && ui.variant_key === primary.variant_key
    ? [ui, primary] : [primary];
  for (const model of candidates) {
    state.model = model;
    const loaded = state.loadedModelId === model.id
      ? await switchShowcaseTab(initialTab, { immediate: true })
      : await showPreview(loopAction, false, { forceReloadModel: true, keepShowcase: true });
    if (saved !== showcaseReturn || loaded) return;
  }
  await restoreStudio();
  notice('当前外观没有可用的展示模型或动作。', { error: true });
}

function scopedActions() {
  const all = actionsForCurrentModel();
  if (state.actionScope === 'all') return all;
  return all.filter(isCommonAction);
}

function drawActionCategories() {
  const wrap = $('action-categories');
  const allActions = actionsForCurrentModel();
  const actions = scopedActions();
  const commonBtn = $('action-scope-common');
  const allBtn = $('action-scope-all');
  if (commonBtn) commonBtn.textContent = `常用 (${allActions.filter(isCommonAction).length})`;
  if (allBtn) allBtn.textContent = `全部 (${allActions.length})`;

  const groups = state.entity?.action_groups?.length ? state.entity.action_groups : ['全部', '其他'];
  const counts = new Map();
  for (const a of actions) counts.set(a.group, (counts.get(a.group) || 0) + 1);

  wrap.replaceChildren(...groups
    .filter(g => g === '全部' || (counts.get(g) || 0) > 0)
    .map(g => {
      const label = g === '全部' ? `全部 (${actions.length})` : `${g} (${counts.get(g)})`;
      return btn(label, () => {
        state.actionGroup = g;
        drawActionCategories();
        drawActions();
      }, state.actionGroup === g ? 'active' : '');
    }));
}

function drawActions() {
  const list = $('action-list');
  const query = $('action-search').value.trim().toLowerCase();
  const actions = query ? actionsForCurrentModel() : scopedActions();
  const defaultIdle = pickIdleActionForModel(state.model);
  const visible = actions.filter(a => {
    if (state.actionGroup !== '全部' && a.group !== state.actionGroup) return false;
    if (!query) return true;
    const shortName = actionTitle(a);
    return `${shortName} ${a.name} ${a.group}`.toLowerCase().includes(query);
  });

  // 默认站立待机置顶，便于一键切回默认站姿
  if (defaultIdle) {
    const idx = visible.findIndex(a => a.id === defaultIdle.id);
    if (idx > 0) {
      const [picked] = visible.splice(idx, 1);
      visible.unshift(picked);
    } else if (idx < 0 && !query && state.actionGroup === '待机') {
      visible.unshift(defaultIdle);
    }
  }

  const nodes = [];
  if (!query && (state.actionGroup === '全部' || state.actionGroup === '待机')) {
    const stillBtn = selectableCard(!state.action ? 'anim-tile active' : 'anim-tile', () => {
      showPreview(null, false);
      setPopover(null);
    });
    stillBtn.append(el('span', 'anim-tile-title', '静姿'));
    nodes.push(stillBtn);
  }

  for (const a of visible) {
    const active = state.action?.id === a.id;
    const isDefaultIdle = Boolean(defaultIdle && a.id === defaultIdle.id);
    const tile = selectableCard(active ? 'anim-tile active' : 'anim-tile', () => {
      if (active) {
        showPreview(isDefaultIdle ? null : (defaultIdle || null), false);
      } else {
        showPreview(a, false);
      }
      setPopover(null);
    });
    tile.title = a.name;
    const displayTitle = actionTitle(a);
    const durTxt = formatActionDuration(a.duration);
    const phaseMatch = /_(P[12])_/i.exec(a.name || '');
    const tagTxt = isDefaultIdle ? '默认待机' : (phaseMatch ? `${a.group} · ${phaseMatch[1].toUpperCase()}` : a.group);
    const meta = el('span', 'anim-tile-meta');
    if (durTxt) meta.append(el('span', 'anim-tile-dur', durTxt));
    meta.append(el('span', 'anim-tile-tag', tagTxt));
    const head = el('span', 'variant-head');
    head.append(el('span', 'anim-tile-title', displayTitle), meta);
    tile.append(head);
    nodes.push(tile);
  }

  if (!nodes.length) {
    list.replaceChildren(el('p', 'muted', actions.length ? '无匹配动作' : '该模型暂无动作'));
    return;
  }
  list.replaceChildren(...nodes);
}

function drawMeshes() {
  const list = $('mesh-list');
  const summary = viewer ? viewer.getMeshSummary() : [];
  const collections = viewer ? viewer.getCollectionsSummary() : [];
  const moveState = viewer ? viewer.getMoveState() : { mode: 'translate', selected: null, hasMoved: false };

  syncTransformBar();
  $('mesh-count').textContent = summary.length ? `(${summary.length})` : '';
  const resetPosBtn = $('mesh-reset-pos');
  if (resetPosBtn) resetPosBtn.hidden = !moveState.hasMoved;

  if (!summary.length) {
    list.replaceChildren(el('p', 'muted', '模型载入后显示集合与部件'));
    return;
  }

  const colNodes = [];
  for (const col of collections) {
    const colMeshes = summary.filter(m => m.collectionId === col.id);
    if (!colMeshes.length) continue;

    const colCollapsed = !expandedCollections.has(col.id);
    const colCard = el('div', col.moving ? 'collection-card selected' : 'collection-card');
    const colHead = el('div', 'collection-head');
    colHead.addEventListener('click', () => {
      if (hasTextSelection()) return;
      viewer?.selectMoveCollection(col.id);
      drawMeshes();
    });

    const caret = btn(colCollapsed ? '▸' : '▾', () => {
      if (expandedCollections.has(col.id)) expandedCollections.delete(col.id);
      else expandedCollections.add(col.id);
      drawMeshes();
    }, 'fold-caret');
    caret.addEventListener('click', ev => ev.stopPropagation());
    caret.setAttribute('aria-expanded', String(!colCollapsed));
    caret.setAttribute('aria-label', (colCollapsed ? '展开' : '收起') + col.label);

    const title = el('div', 'collection-title');
    title.title = '选择移动：' + col.label;
    title.append(el('span', '', col.label));
    if (col.code && col.code !== col.label) title.append(el('span', 'variant-native', col.code));
    colHead.append(caret, title, el('span', 'collection-count', colMeshes.length));
    const colEye = makeEyeButton(col.visible, () => {
      viewer?.setCollectionVisible(col.id, !col.visible, col.kind === 'form' && !col.visible);
      refreshLayerSelection();
    }, (col.visible ? '隐藏' : '显示') + col.label);
    colEye.disabled = !col.available && !col.visible;
    colHead.append(colEye);
    colCard.append(colHead);

    if (!colCollapsed) {
      const body = el('div', 'collection-body');
      const byLayer = new Map();
      for (const mesh of colMeshes) {
        if (!byLayer.has(mesh.layer)) byLayer.set(mesh.layer, []);
        byLayer.get(mesh.layer).push(mesh);
      }

      for (const layerName of LAYER_ORDER) {
        const meshes = byLayer.get(layerName);
        if (!meshes || !meshes.length) continue;

        const layerKey = `${col.id}::${layerName}`;
        const collapsed = !expandedLayers.has(layerKey);
        const anyVis = meshes.some(m => m.visible);
        const card = el('div', 'layer-group');
        const head = el('div', 'layer-head');

        const foldBtn = btn(`${collapsed ? '▸' : '▾'} ${layerName} · ${meshes.length}`, () => {
          if (expandedLayers.has(layerKey)) expandedLayers.delete(layerKey);
          else expandedLayers.add(layerKey);
          drawMeshes();
        }, 'layer-fold-btn');
        foldBtn.setAttribute('aria-expanded', String(!collapsed));

        const eyeBtn = makeEyeButton(anyVis, () => {
          viewer?.setLayerVisible(layerName, !anyVis, col.id);
          refreshLayerSelection();
        }, anyVis ? '隐藏分组' : '显示分组');

        head.append(foldBtn, eyeBtn);
        card.append(head);

        if (!collapsed) {
          const itemsWrap = el('div', 'layer-items');
          for (const mesh of meshes) {
            const cls = [
              'mesh-row',
              mesh.isHelper ? 'helper' : '',
              mesh.moving ? 'selected' : '',
              !mesh.visible ? 'hidden-item' : '',
            ].filter(Boolean).join(' ');
            const row = el('div', cls);
            row.title = mesh.name;
            row.addEventListener('click', () => {
              if (hasTextSelection()) return;
              viewer?.selectMoveMesh(mesh.index);
              drawMeshes();
            });

            const nameSpan = el('span', 'mesh-name', mesh.name);
            const meta = el('div', 'mesh-meta');
            const eye = makeEyeButton(mesh.visible, () => {
              viewer?.setMeshVisible(mesh.index, !mesh.visible);
              refreshLayerSelection();
            }, mesh.visible ? '隐藏部件' : '显示部件');

            meta.append(el('span', 'mesh-tri', `${mesh.triangles}`), eye);
            row.append(nameSpan, meta);
            itemsWrap.append(row);
          }
          card.append(itemsWrap);
        }
        body.append(card);
      }
      colCard.append(body);
    }
    colNodes.push(colCard);
  }
  list.replaceChildren(...colNodes);
}

function drawTextures() {
  const grid = $('texture-grid');
  const allItems = state.textures || [];
  const baseItems = allItems.filter(t => t.category === 'basecolor' || t.is_diffuse);
  const otherItems = allItems.filter(t => !(t.category === 'basecolor' || t.is_diffuse));

  $('texture-count').textContent = allItems.length ? `${allItems.length}` : '';
  const baseBtn = $('tex-tab-base');
  const otherBtn = $('tex-tab-other');
  if (baseBtn) baseBtn.textContent = `BaseColor (${baseItems.length})`;
  if (otherBtn) otherBtn.textContent = texFillPending ? `其他 (${otherItems.length}…)` : `其他 (${otherItems.length})`;

  const items = state.textureTab === 'other'
    ? otherItems
    : (baseItems.length ? baseItems : allItems);

  if (!items.length) {
    const emptyMsg = state.textureTab === 'other' && texFillPending
      ? '后台补全法线与遮罩贴图中…'
      : (allItems.length ? '该分类暂无贴图' : '暂无贴图');
    grid.replaceChildren(el('p', 'muted', emptyMsg));
    return;
  }

  grid.replaceChildren(...items.map(tex => {
    const card = selectableCard('tex-card', () => openTexLightbox(tex));
    card.title = `${tex.name} · ${tex.kind || ''} · ${formatBytes(tex.bytes)}`;
    const thumb = el('div', 'tex-thumb');
    const img = el('img');
    img.src = tex.url;
    img.alt = tex.name;
    img.loading = 'lazy';
    thumb.append(img);
    card.append(thumb, el('div', 'tex-caption', tex.name));
    return card;
  }));
}

function drawTransport(status) {
  const hasActions = (state.entity?.actions?.length || 0) > 0 && !(state.model?.static_only ?? state.model?.is_weapon);
  const activeMotion = !state.changing && state.shownActionId && state.shownActionId === state.action?.id && viewer?.mode === 'motion';
  const current = activeMotion ? (status || viewer) : null;

  $('dock-anim').hidden = !hasActions;
  const original = state.action?.name || '';
  const shortLabel = state.action ? actionTitle(state.action) : '';
  const picker = $('dock-anim-picker');
  picker.textContent = shortLabel ? `${shortLabel} ▾` : '静姿 ▾';
  picker.title = original;
  $('play-toggle').disabled = !activeMotion;
  $('prev-frame').disabled = !activeMotion;
  $('next-frame').disabled = !activeMotion;
  $('timeline').disabled = !activeMotion;
  $('speed').disabled = !activeMotion;
  $('toggle-inplace').disabled = !activeMotion || state.showcaseMode;
  $('export-action-fbx').disabled = !activeMotion || state.exporting;
  $('export-model-fbx').disabled = state.changing || state.exporting || !state.model;
  $('export-all-tex').disabled = state.changing || state.exporting || !state.loadedModelId;

  const timeline = $('timeline');
  timeline.max = current?.duration || 0;
  timeline.value = current?.time || 0;
  $('time-value').textContent = current
    ? `${current.time.toFixed(2)} / ${current.duration.toFixed(2)}s`
    : '0.00 / 0.00s';
  $('play-toggle').textContent = current?.playing ? '暂停' : '播放';

  const vp = $('viewport');
  vp.dataset.mode = viewer?.mode || 'empty';
  vp.dataset.duration = String(current?.duration || 0);
  vp.dataset.time = String(current?.time || 0);
  vp.dataset.playing = String(Boolean(current?.playing));
  vp.dataset.meshes = String(status?.meshes ?? viewer?.meshItems?.length ?? 0);
  vp.dataset.triangles = String(status?.triangles ?? viewer?.renderer?.info?.render?.triangles ?? 0);
}

async function syncLayerAnimations(version, action, companionsOnly = false) {
  const layers = await resolveCompanionUrlsForAction(action, { companionsOnly });
  for (const { url, key } of layers) {
    if (version !== state.revision) return;
    try {
      await viewer.applyCompanionAnimation(url, key, () => version === state.revision);
    } catch {
      // 附加轨无法解析时保留主动作。
    }
  }
}

async function showPreview(action, allTextures = false, { autoCaptureThumb = false, forceReloadModel = false, keepShowcase = false } = {}) {
  if (!state.entity || !state.model) return false;
  if (!keepShowcase && state.showcaseMode) {
    const saved = leaveShowcase();
    if (saved?.mode !== 'motion') forceReloadModel = true;
  }
  const version = ++state.revision;
  const reuseLoadedModel = !forceReloadModel
    && !allTextures
    && Boolean(viewer?.model)
    && state.loadedModelId === state.model.id;

  // 同皮肤切回静姿：直接停止动画，零后端请求
  if (reuseLoadedModel && !action) {
    state.changing = false;
    state.action = null;
    state.shownActionId = null;
    viewer.clearAnimation();
    drawMeshes();
    syncShowcaseControls();
    setStageStatus('static');
    drawActions();
    drawTransport();
    return true;
  }

  const prevShownId = state.shownActionId;
  const prevAction = state.entity.actions?.find(a => a.id === prevShownId) || null;
  state.changing = true;
  state.action = action;
  syncShowcaseControls();

  // 同外观复用当前场景。常规动作使用轻量骨骼文件，待机和展示动作保留表情。
  if (reuseLoadedModel && action) {
    setStageStatus('loading-motion', '加载动作…', false, 35);
    drawActions();
    drawTransport();
    try {
      const withExpressions = keepShowcase || action.id === pickIdleActionForModel(state.model)?.id
        || Boolean(activeCatalog().needsExpressions?.(action));
      const animRes = await api('preview_animation', state.entity.id, state.model.id, action.id, false, withExpressions);
      if (version !== state.revision) return false;
      setStageStatus('loading-motion', '加载动作…', false, 80);
      reportExtraction(animRes, true);
      const ok = await viewer.applyAnimation(animRes.url, () => version === state.revision);
      if (version !== state.revision) return false;
      if (!ok) throw new Error('动作未能加载。');
      state.shownActionId = action.id;
      state.changing = false;
      setStageStatus('motion');
      drawMeshes();
      drawActions();
      drawTransport();
      syncShowcaseControls();
      syncLayerAnimations(version, action);
      return true;
    } catch (err) {
      if (version !== state.revision) return false;
      // 该动作不可用时恢复上一个正常播放状态，并用 toast 提示而不遮挡画面
      state.action = prevAction;
      state.shownActionId = prevShownId;
      state.changing = false;
      setStageStatus(prevShownId ? 'motion' : 'static');
      notice(`动作「${action.label}」不可用：${errorText(err)}`, { error: true });
      drawActions();
      drawTransport();
      syncShowcaseControls();
      return false;
    }
  }

  stopTexFillPoll();
  state.textures = [];
  drawTextures();
  viewer?.clear();
  drawMeshes();
  state.shownActionId = null;
  state.loadedEntityId = null;
  state.loadedModelId = null;
  const baseLabel = action ? '加载动作…' : '加载模型…';
  setStageStatus(action ? 'loading-motion' : 'loading-static', baseLabel, false, 4);
  drawActions();
  drawTransport();

  let pollTimer = null;
  const stopPoll = () => {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  };
  pollTimer = setInterval(async () => {
    if (version !== state.revision) {
      stopPoll();
      return;
    }
    try {
      const p = await api('preview_progress');
      if (version === state.revision && p && p.stage) {
        setStageStatus(action ? 'loading-motion' : 'loading-static', p.stage, false, Number(p.pct) || 10);
      }
    } catch { /* ignore */ }
  }, 180);

  try {
    const result = await api('preview', state.entity.id, state.model.id, action?.id || null, allTextures, false, false);
    stopPoll();
    if (version !== state.revision) return false;
    state.textures = result.textures || [];
    degradedModel = degradedPreview(result);
    reportExtraction(result);
    if (result.texture_error) notice(`补全贴图失败：${result.texture_error}`, { error: true });
    if (result.textures_complete || !result.textures_pending) {
      stopTexFillPoll();
      drawTextures();
    } else {
      scheduleTexFillPoll(state.entity.id, state.model.id);
    }

    if (!viewer) {
      const { ModelViewer } = await import('./viewer.js');
      if (version !== state.revision) return false;
      const preferredShader = renderModes.get(state.config?.adapter) || state.config?.default_shader || 'textured';
      viewer = new ModelViewer($('viewport'), drawTransport, state.backdrop, preferredShader);
      viewer.showOutline = $('toggle-outline')?.getAttribute('aria-pressed') === 'true';
      viewer.lockInPlace = $('toggle-inplace')?.getAttribute('aria-pressed') !== 'false';
      viewer.showSkeleton = $('toggle-skeleton')?.getAttribute('aria-pressed') === 'true';
      viewer.onMoveChanged = () => drawMeshes();
      viewer.onVisibilityChanged = () => { if (state.layersOpen && !state.changing) drawMeshes(); };
      syncRenderButtons(viewer.renderMode);
      syncBackdropButtons(state.backdrop);
    }

    viewer.speed = Number($('speed').value);
    const initialTextures = state.textures;
    const loaded = await viewer.load(result.url, Boolean(action), {
      textures: initialTextures,
      layerNames: state.model.layer_names,
      materials: result.materials,
      showcasePose: keepShowcase ? state.showcaseTab : '',
      showcaseCamera: keepShowcase ? currentVariantShowcase()?.camera : null,
      adapterId: state.config?.adapter || '',
      onProgress: (stage, pct) => {
        if (version === state.revision) {
          setStageStatus(action ? 'loading-motion' : 'loading-static', stage, false, pct);
        }
      },
    });
    if (version !== state.revision) return false;
    if (!loaded) throw new Error('模型未能加载。');
    if (initialTextures !== state.textures) await viewer.updateMaterialMaps?.(state.textures);
    if (version !== state.revision) return;

    state.loadedEntityId = state.entity.id;
    state.loadedModelId = state.model.id;
    state.shownActionId = action?.id || null;
    state.changing = false;
    setStageStatus(action ? 'motion' : 'static');
    drawTransport();
    syncShowcaseControls();
    $('lod-notice').hidden = !viewer.lodOnlyWarning && result.status?.geometry !== 'lod_only';
    drawMeshes();
    viewer.report();

    if (action) {
      await syncLayerAnimations(version, action);
    }

    // 首次打开无封面角色时，后台静默保存左侧 3/4 全身封面并同步列表卡片
    if (autoCaptureThumb && state.entity && version === state.revision) {
      const targetEntityId = state.entity.id;
      const capture = () => {
        if (version !== state.revision || !viewer?.model) return;
        captureCurrentAsThumb(false, true, targetEntityId);
      };
      if (texFillPending && result.materials && state.config?.default_shader === 'toon') {
        captureAfterFill = capture;
      } else {
        setTimeout(capture, 180);
      }
    }
    return true;
  } catch (err) {
    stopPoll();
    if (version !== state.revision) return false;
    if (keepShowcase) return false;
    if (forceReloadModel && action) {
      return showPreview(null, allTextures, { autoCaptureThumb, forceReloadModel: true });
    }
    state.changing = false;
    state.action = null;
    $('lod-notice').hidden = true;
    setStageStatus('error', errorText(err), true);
    syncShowcaseControls();
    drawMeshes();
    drawTransport();
    return false;
  }
}

async function captureCurrentAsThumb(useCurrentCamera = false, silent = false, targetEntityId = null) {
  const eid = targetEntityId || state.entity?.id;
  const entity = state.entity;
  if (!eid || !viewer?.model) return;
  try {
    // 自动封面使用游戏默认风格，不把检查模型时的白模或线框写入缓存。
    const shader = useCurrentCamera ? viewer.renderMode : state.config?.default_shader;
    const version = state.revision;
    await viewer.loadVisibleMaps?.(shader);
    if (version !== state.revision || state.entity !== entity || !viewer?.model) return;
    const shot = viewer.captureThumbnail(320, 440, useCurrentCamera, shader);
    if (!shot) return;
    const hasTex = Boolean(state.textures.length > 0 || viewer.hasMappedTextures());
    const saved = await api('save_thumb', eid, shot, hasTex && !degradedModel, degradedModel);
    if (state.entity !== entity) return;
    if (saved?.url) {
      const patch = item => {
        if (!item || item.id !== eid) return;
        item.thumb_url = saved.url;
        item.thumb_ready = Boolean(saved.ready);
        item.thumb_degraded = Boolean(saved.degraded);
        item.thumb_stale = Boolean(saved.stale);
        item.thumb_has_textures = Boolean(saved.has_textures);
      };
      for (const x of state.items) patch(x);
      for (const blk of state.overviewBlocks || []) {
        for (const x of blk.items || []) patch(x);
      }
      callbacks.onThumbUpdated?.(eid, saved);
      if (!silent) notice(useCurrentCamera ? '已用当前视角更新封面' : '已更新 3D 侧面封面');
    }
  } catch (err) {
    if (!silent) notice(errorText(err), { error: true });
  }
}

/* ==================== 导出（用户自选本地文件夹） ==================== */

function notifyExportDone(message, revealPath) {
  notice(message, {
    actionLabel: '打开位置',
    onAction: () => api('reveal_file', revealPath).catch(err => notice(errorText(err), { error: true })),
  });
}

async function exportFbx(animOnly) {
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

async function exportTextures(filename = null) {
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
    $('lightbox-export').disabled = false;
    img.src = info.url;
    $('lightbox').hidden = false;
  } catch (err) {
    if (current()) {
      $('lightbox-meta').textContent = '载入失败，请切换图层或重试';
      notice(errorText(err), { error: true });
    }
  }
}

async function exportMedia(mediaId, libraryId = null) {
  try {
    const res = await api('export_media', mediaId, null, true, libraryId || null);
    if (res?.cancelled) return;
    notifyExportDone(`已导出 ${res.name}`, res.path);
  } catch (err) {
    notice(errorText(err), { error: true });
  }
}

function openTexLightbox(tex) {
  ++mediaRevision;
  closeMediaViewer();
  $('lightbox-img').hidden = false;
  $('lightbox-export').disabled = false;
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

function closeLightbox() {
  ++mediaRevision;
  closeMediaViewer();
  $('lightbox').hidden = true;
  state.lightboxMode = null;
  state.lightboxData = null;
}
