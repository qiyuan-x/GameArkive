/**
 * 3D 展示工作台：
 * - 首次打开自动加载角色 Idle 动作（无 Idle 则回退静姿）；
 * - 若该角色尚未生成封面，加载完成后自动截取 Idle + 3/4 侧面全身封面并原地刷新卡片；
 * - 返回列表时不重绘整页、保留滚动位置。
 */

import { $, api, errorText, ignoreShortcut, notice } from './api.js';
import { catalogFor } from './games/catalogs.mjs';
import { state } from './state.js';
import { degradedPreview, thumbRefresher } from './thumb_queue.js';
import { createStudioPanels } from './studio_panels.js';
import { createStudioShowcase } from './studio_showcase.js';
import { exportModel, exportTextures, exportMedia } from './studio_export.js';
import { closeLightbox, handleLightboxKey } from './lightbox.js';

export { openMediaLightbox } from './lightbox.js';

let viewer = null;
let retainedPreview = null;
const renderModes = new Map();
let texFillTimer = null;
let texFillPending = false;
let degradedModel = false;
let thumbContext = null;
let captureAfterFill = null;
let texFillRevision = 0;
const activeCatalog = () => catalogFor(state.config?.adapter);
let callbacks = {
  onBack: null,
  onThumbUpdated: null,
};

// 异步回调总是读取当前视口和补图状态，不能在创建面板时复制。
const studio = {
  get viewer() { return viewer; },
  get texFillPending() { return texFillPending; },
  activeCatalog, setPopover, setStageStatus, selectModelVariant,
  resolveCompanionUrlsForAction, syncLayerAnimations, showPreview,
};
const panels = createStudioPanels(studio);
const {
  actionsForCurrentModel, primaryModelsOf, modelById, pickIdleActionForModel, catalogIdleAction,
  resetLayerDetails, syncActionScopeButtons, syncTextureTabs, syncTransformBar, drawModels,
  defaultActionGroupForModel, drawActions, drawMeshes, drawTextures, drawTransport,
} = panels;
const {
  currentVariantShowcase, syncShowcaseControls, leaveShowcase, restoreStudio,
  toggleShowcaseMode, resetShowcaseSession,
} = createStudioShowcase(studio, panels);

function panelTextures(result) {
  return result.textures ? (activeCatalog().panelTextures?.(result) ?? result.textures) : [];
}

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
        state.textures = panelTextures(res);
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
    drawActions();
  });
  $('action-scope-all').addEventListener('click', () => {
    state.actionScope = 'all';
    syncActionScopeButtons();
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
  for (const [id, format] of [['export-model-fbx', 'fbx'], ['export-model-glb', 'glb'], ['export-action-fbx', 'fbx-animation']]) {
    $(id).addEventListener('click', () => {
      $('studio-export-menu').hidden = true;
      return exportModel(drawTransport, format);
    });
  }
  $('export-all-tex').addEventListener('click', () => {
    $('studio-export-menu').hidden = true;
    exportTextures(drawTransport, null);
  });

  document.addEventListener('click', ev => {
    const wrap = $('studio-export-wrap');
    if (wrap && !wrap.contains(ev.target)) $('studio-export-menu').hidden = true;
  });

  $('lightbox-close').addEventListener('click', closeLightbox);
  $('lightbox').addEventListener('click', e => { if (e.target === $('lightbox')) closeLightbox(); });
  $('lightbox-export').addEventListener('click', async () => {
    if (!state.lightboxData) return;
    if (state.lightboxMode === 'tex') await exportTextures(drawTransport, state.lightboxData.name);
    else if (state.lightboxMode === 'media') await exportMedia(state.lightboxData.id, state.lightboxData.library_id || null);
  });
  window.addEventListener('keydown', e => {
    if (e.isComposing || e.defaultPrevented || e.repeat || !$('library-modal').hidden) return;
    if (!$('lightbox').hidden) {
      if (e.key === 'Escape') {
        e.preventDefault();
        closeLightbox();
      } else if (!ignoreShortcut(e)) handleLightboxKey(e);
      return;
    }
    if (ignoreShortcut(e)) return;
    if (state.view === 'studio') {
      if (e.code === 'Space' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        viewer?.toggle();
        return;
      }
      if (e.key.toLowerCase() === 'n' && !e.ctrlKey && !e.metaKey && !e.altKey) {
        e.preventDefault();
        setLayersOpen(!state.layersOpen);
        return;
      }
    }
    if (e.key === 'Escape') {
      if (viewer?.getMoveState?.().selected) {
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
    b.hidden = Boolean(state.embeddedActions) && ['toon', 'clay_wireframe'].includes(b.dataset.render);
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
  state.embeddedActions = null;
  retainedPreview = null;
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
  resetShowcaseSession();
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
  thumbContext = null;
  for (const id of ['action-list', 'model-list', 'mesh-list', 'texture-grid', 'showcase-bar']) {
    $(id).replaceChildren();
  }
}

export async function refreshStudioKernel(previous) {
  closeLightbox();
  if (state.view !== 'studio') return;
  const version = ++state.revision;
  stopTexFillPoll();
  thumbContext = null;
  if (!viewer?.model || viewer.preparing || !state.entity || !state.model) return leaveStudio();
  viewer.invalidateRequests();
  state.entity.supported_formats = {};
  const native = viewer.asset?.format === 'glb';
  if (native) {
    // 内嵌轨索引只对刚加载的产物有效，同 ABI 也不保证下一代的轨道顺序。
    viewer.setPlaying(false);
    state.embeddedActions = [];
    state.action = null;
    state.shownActionId = null;
    updateStudioMetaLine();
    drawActions();
  }
  drawTransport();
  thumbRefresher.pause();
  if (state.showcaseMode) leaveShowcase();
  // 显示中的画面和可供新动作复用的骨架是两件事。重新核验失败时保留前者。
  if (state.loadedModelId) {
    retainedPreview = { entityId: state.loadedEntityId, modelId: state.loadedModelId, abi: previous?.reader_abi };
  }
  state.loadedEntityId = null;
  state.loadedModelId = null;
  state.changing = false;
  state.textures = [];
  viewer.updateMaterialMaps?.([]);
  drawTextures();
  syncShowcaseControls();
  const current = state.config.kernel;
  const sameModel = retainedPreview?.entityId === state.entity.id && retainedPreview.modelId === state.model.id
    && ['model', 'material', 'texture', 'motion'].every(key => retainedPreview.abi?.[key] === current.reader_abi?.[key]);
  if (!current.ready || !current.compatible || !sameModel) {
    setStageStatus('static', current.compatible ? '内核已切换，请重新选择预览。' : '当前库需要更新扫描。');
    return;
  }
  // 可读旧库仍需更新扫描。由后端逐项复核来源和定位表，再恢复本代绑定。
  try {
    if (native) {
      return showPreview(catalogIdleAction(state.model), false, { rebindGlb: true });
    }
    const result = await api('preview', state.entity.id, state.model.id, state.shownActionId);
    if (version !== state.revision) return;
    if (result.format !== viewer.asset.format) throw new Error('预览格式已切换，请重新选择模型。');
    state.entity.supported_formats = result.supported_formats;
    viewer.asset.supported_formats = result.supported_formats;
    state.loadedEntityId = state.entity.id;
    state.loadedModelId = state.model.id;
    retainedPreview = null;
    syncShowcaseControls();
    thumbContext = result.thumb_context;
    drawTransport();
    state.textures = panelTextures(result);
    degradedModel = degradedPreview(result);
    setStageStatus(state.shownActionId ? 'motion' : 'static');
    drawTextures();
    if (result.textures_pending) scheduleTexFillPoll(state.entity.id, state.model.id);
    await viewer.updateMaterialMaps?.(state.textures);
  } catch (err) {
    if (version !== state.revision) return;
    if (!state.loadedModelId) setStageStatus('error', errorText(err), true);
    else notice(errorText(err), { error: true });
  }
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
  resetShowcaseSession();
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

async function selectModelVariant(model) {
  if (!model || model.id === state.model?.id) return;
  if (state.showcaseMode) leaveShowcase();
  state.embeddedActions = null;
  state.model = model;
  resetLayerDetails();
  $('action-search').value = '';
  state.action = null;
  state.shownActionId = null;
  state.actionGroup = defaultActionGroupForModel();
  updateStudioMetaLine();
  drawModels();
  drawActions();
  syncShowcaseControls();

  const idleAction = pickIdleActionForModel(model);
  await showPreview(idleAction, false, { forceReloadModel: true });
}

async function resolveCompanionUrlsForAction(action, { companionsOnly = false, nextClip = false } = {}) {
  if (!action || !viewer || state.embeddedActions || !state.entity || !state.model) return [];
  const entityId = state.entity.id;
  const modelId = state.model.id;
  const requests = [];
  const overlay = !companionsOnly && activeCatalog().skinOverlay?.(action, state.model, state.entity);
  if (overlay) {
    requests.push(api('preview_animation', entityId, modelId, overlay.id)
      .then(res => ({ ...res, key: 'skin_overlay' })));
  }
  for (const comp of viewer.getCompanionActors(nextClip)) {
    if (comp.actorCode === state.entity.code) continue;
    requests.push(api('preview_companion_idle', entityId, modelId, comp.actorCode, false, action.name)
      .then(res => res?.found && { ...res, key: comp.bipName }));
  }
  // 附加轨缺失不得阻断主体。
  const rows = await Promise.allSettled(requests);
  return rows.filter(r => r.status === 'fulfilled' && r.value?.url).map(r => r.value);
}

async function syncLayerAnimations(version, action, companionsOnly = false) {
  const layers = await resolveCompanionUrlsForAction(action, { companionsOnly });
  for (const layer of layers) {
    if (version !== state.revision) return;
    try {
      await viewer.applyCompanionAnimation(layer, layer.key, () => version === state.revision);
    } catch {
      // 附加轨无法解析时保留主动作。
    }
  }
}

async function showPreview(action, allTextures = false, { autoCaptureThumb = false, forceReloadModel = false, keepShowcase = false, rebindGlb = false } = {}) {
  if (!state.entity || !state.model) return false;
  if (action?.clip_index != null && !state.embeddedActions?.includes(action)) return false;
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
  const prevAction = (state.embeddedActions || state.entity.actions)?.find(a => a.id === prevShownId) || null;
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
      const animRes = state.embeddedActions ? { format: 'glb', clip_index: action.clip_index }
        : await api('preview_animation', state.entity.id, state.model.id, action.id, false, withExpressions);
      if (version !== state.revision) return false;
      setStageStatus('loading-motion', '加载动作…', false, 80);
      reportExtraction(animRes, true);
      const ok = await viewer.applyAnimation(animRes, () => version === state.revision);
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
  state.embeddedActions = rebindGlb ? [] : null;
  if (!rebindGlb) {
    retainedPreview = null;
    viewer?.clear();
  }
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

  let result;
  try {
    result = await api('preview', state.entity.id, state.model.id,
      action?.clip_index == null ? action?.id || null : null, allTextures, false, false);
    stopPoll();
    if (version !== state.revision) return false;
    if (rebindGlb && result.format !== 'glb') throw new Error('预览格式已切换，请重新选择模型。');
    state.textures = panelTextures(result);
    degradedModel = degradedPreview(result);
    reportExtraction(result);
    if (result.texture_error) notice(`补全贴图失败：${result.texture_error}`, { error: true });
    drawTextures();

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
    const loaded = await viewer.load(result, Boolean(action) || result.format === 'glb', {
      layerNames: state.model.layer_names,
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
    // 首批 FBX 相对贴图读取结束后，才能请求可能轮换成员令牌的补图结果。
    if (!result.textures_complete && result.textures_pending) scheduleTexFillPoll(state.entity.id, state.model.id);

    thumbContext = result.thumb_context;
    retainedPreview = null;
    state.entity.supported_formats = result.supported_formats;
    state.loadedEntityId = state.entity.id;
    state.loadedModelId = state.model.id;
    if (result.format === 'glb') {
      // 复用 MotionLoader 刚解析的默认轨；后续点选不会改变默认项。
      const defaultClip = viewer.action?.getClip();
      state.embeddedActions = viewer.asset.clips.flatMap((clip, index) => clip.duration > 0 && clip.tracks.length
        ? [{ id: 'embedded:' + index, clip_index: index, name: clip.name || '动作 ' + (index + 1),
          group: '内嵌', duration: clip.duration, is_default: clip === defaultClip }] : []);
      action = pickIdleActionForModel(state.model);
      state.action = action;
      state.actionGroup = '全部';
      updateStudioMetaLine();
      drawActions();
      drawTextures();
    }
    syncRenderButtons(viewer.renderMode);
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
    if (forceReloadModel && action && result?.format !== 'glb') {
      return showPreview(null, allTextures, { autoCaptureThumb, forceReloadModel: true });
    }
    state.changing = false;
    state.action = null;
    if (rebindGlb || result?.format === 'glb') {
      state.embeddedActions = [];
      updateStudioMetaLine();
      drawActions();
    }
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
    const saved = await api('save_thumb', eid, shot, hasTex && !degradedModel, degradedModel, thumbContext);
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
