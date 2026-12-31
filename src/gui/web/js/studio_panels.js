import { $, btn, el, formatBytes } from './api.js';
import { actionTitle } from './games/catalogs.mjs';
import { LAYER_ORDER, state } from './state.js';
import { openTexLightbox, showTextureRgb } from './lightbox.js';
import { drawExportMenu } from './studio_export.js';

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
    if (ev.target !== card || ev.defaultPrevented || ev.isComposing || ev.repeat) return;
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

function formatActionDuration(sec) {
  const n = Number(sec);
  return Number.isFinite(n) && n > 0 ? `${n.toFixed(2)}s` : '';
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

function syncActionScopeButtons() {
  $('action-scope-common')?.classList.toggle('active', state.actionScope === 'common');
  $('action-scope-all')?.classList.toggle('active', state.actionScope === 'all');
}

function syncTextureTabs() {
  $('tex-tab-base')?.classList.toggle('active', state.textureTab === 'basecolor');
  $('tex-tab-other')?.classList.toggle('active', state.textureTab === 'other');
}

function mappedHeading(extra = '') {
  const owner = state.entity?.has_cn ? state.entity.name : '';
  return [owner, extra !== owner ? extra : ''].filter(Boolean).join(' · ');
}

function modelHeading(model) {
  if (state.entity.section === 'enemies' && model.form_name) return model.form_name;
  const verified = model.skin_name || model.form_name;
  if (verified) return mappedHeading(verified);
  const variant = model.variant || model.variant_key;
  const label = model.variant_label && model.variant_label !== '默认外观' ? model.variant_label : variant;
  if (!label || /^(origin|default|original)$/i.test(label)) return mappedHeading() || model.name;
  if (label === model.name) return model.name;
  return mappedHeading(/^\d/.test(label) ? `变体 ${label}` : label);
}

export function createStudioPanels(studio) {
  const { activeCatalog, setPopover, selectModelVariant, syncLayerAnimations, showPreview } = studio;
  const expandedCollections = new Set();
  const expandedLayers = new Set();
  let phaseIdleId = '';

  function actionsForCurrentModel() {
    if (state.embeddedActions) return state.embeddedActions;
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

  function pickIdleActionForModel(model) {
    if (state.embeddedActions) return state.embeddedActions.find(action => action.is_default) || null;
    return catalogIdleAction(model);
  }

  function catalogIdleAction(model) {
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
    if (!studio.viewer || !state.model || state.loadedModelId !== state.model.id) return;
    const visible = studio.viewer.getCollectionsSummary().filter(col => col.visible);
    const altIdle = activeCatalog().altIdle?.(visible, actionsForCurrentModel());
    const nextId = altIdle?.id || '';
    if (!state.showcaseMode && phaseIdleId !== nextId) {
      const wasIdle = !state.action || state.action.id === pickIdleActionForModel(state.model)?.id;
      phaseIdleId = nextId;
      const idle = pickIdleActionForModel(state.model);
      if (wasIdle && !state.changing && idle) return showPreview(idle, false);
    }
    if (!state.changing && state.action && studio.viewer.getCompanionActors().length) {
      syncLayerAnimations(state.revision, state.action, true);
    }
  }

  function syncTransformBar() {
    const moveState = studio.viewer ? studio.viewer.getMoveState() : { mode: 'translate', selected: null, hasMoved: false, canUndo: false };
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

  function drawModels() {
    const list = $('model-list');
    const models = primaryModelsOf(state.entity);
    const currentPrimary = primaryModelFor(state.model);
    $('model-count').textContent = models.length ? `${models.length}` : '';
    if (!models.length) {
      list.replaceChildren(el('p', 'muted', '暂无可切换的模型'));
      return;
    }

    const titles = models.map(modelHeading);
    const duplicates = new Set(titles.filter((t, i) => titles.indexOf(t) !== i));
    list.replaceChildren(...models.map((m, i) => {
      const active = m.id === currentPrimary?.id;
      const card = selectableCard(active ? 'variant-group active' : 'variant-group', () => selectModelVariant(m));
      card.setAttribute('aria-pressed', String(active));
      const title = duplicates.has(titles[i]) ? `${titles[i]} · ${m.name}` : titles[i];
      const head = el('div', 'variant-head');
      head.append(el('b', '', title || m.name));
      const kind = m.skin_name ? '时装' : ({ mech: '机甲', attachment: '部件', weapon: '武器' }[m.component_kind]);
      if (kind) head.append(el('span', 'art2d-tag', kind));
      else if (m.scene_key === 'render') head.append(el('span', 'art2d-tag', m.scene_label));
      else if (m.motion_base || m.form_name) head.append(el('span', 'art2d-tag', '形态'));
      else if (!m.variant_key && models.length > 1) head.append(el('span', 'art2d-tag', '默认'));
      card.title = m.name;
      card.append(head);
      if (title && !title.includes(m.name)) card.append(el('span', 'variant-native', m.name));
      const scenes = [...new Set([m.id, ...Object.values(m.scene_models || {})])]
        .map(id => modelById(id)).filter(Boolean);
      if (scenes.length > 1) {
        const pills = el('div', 'scene-pills');
        const labels = scenes.map(s => s.scene_label || s.scene_key || '常规');
        scenes.forEach((scene, index) => {
          const selected = scene.id === state.model?.id;
          const label = labels[index];
          const text = labels.indexOf(label) === labels.lastIndexOf(label)
            ? label : `${label} · 来源 ${index + 1}`;
          const pill = btn(text, ev => {
            ev.stopPropagation();
            return selectModelVariant(scene);
          }, selected ? 'scene-pill active' : 'scene-pill');
          pill.title = scene.name;
          pill.setAttribute('aria-pressed', String(selected));
          pills.append(pill);
        });
        card.append(pills);
      }
      return card;
    }));
  }

  function defaultActionGroupForModel() {
    const actions = scopedActions();
    const groups = state.entity?.action_groups?.length ? state.entity.action_groups : ['待机', '全部'];
    if (groups.includes('待机') && actions.some(a => a.group === '待机')) return '待机';
    return '全部';
  }

  function scopedActions(all = actionsForCurrentModel()) {
    if (state.actionScope === 'all') return all;
    return all.filter(isCommonAction);
  }

  function drawActionCategories(allActions, actions) {
    const wrap = $('action-categories');
    const commonBtn = $('action-scope-common');
    const allBtn = $('action-scope-all');
    if (commonBtn) commonBtn.textContent = `常用 (${allActions.filter(isCommonAction).length})`;
    if (allBtn) allBtn.textContent = `全部 (${allActions.length})`;

    const groups = state.entity?.action_groups?.length ? state.entity.action_groups : ['全部', '其他'];
    const counts = new Map();
    for (const a of actions) counts.set(a.group, (counts.get(a.group) || 0) + 1);
    if (!counts.has(state.actionGroup)) state.actionGroup = '全部';

    wrap.replaceChildren(...groups
      .filter(g => g === '全部' || (counts.get(g) || 0) > 0)
      .map(g => {
        const label = g === '全部' ? `全部 (${actions.length})` : `${g} (${counts.get(g)})`;
        return btn(label, () => {
          state.actionGroup = g;
          drawActions();
        }, state.actionGroup === g ? 'active' : '');
      }));
  }

  function drawActions() {
    const list = $('action-list');
    const query = $('action-search').value.trim().toLowerCase();
    const all = actionsForCurrentModel();
    const matches = query ? all.filter(a =>
      `${actionTitle(a)} ${a.name} ${a.group}`.toLowerCase().includes(query)) : all;
    const actions = scopedActions(matches);
    drawActionCategories(matches, actions);
    const defaultIdle = pickIdleActionForModel(state.model);
    const visible = actions.filter(a => state.actionGroup === '全部' || a.group === state.actionGroup);

    // 默认站立待机置顶，便于一键切回默认站姿
    if (defaultIdle) {
      const idx = visible.findIndex(a => a.id === defaultIdle.id);
      if (idx > 0) {
        const [picked] = visible.splice(idx, 1);
        visible.unshift(picked);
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
      list.replaceChildren(el('p', 'muted', all.length ? '无匹配动作' : '该模型暂无动作'));
      return;
    }
    list.replaceChildren(...nodes);
  }

  function drawMeshes() {
    const list = $('mesh-list');
    const summary = studio.viewer ? studio.viewer.getMeshSummary() : [];
    const collections = studio.viewer ? studio.viewer.getCollectionsSummary() : [];
    const moveState = studio.viewer ? studio.viewer.getMoveState() : { mode: 'translate', selected: null, hasMoved: false };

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
        studio.viewer?.selectMoveCollection(col.id);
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
        studio.viewer?.setCollectionVisible(col.id, !col.visible);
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
            studio.viewer?.setLayerVisible(layerName, !anyVis, col.id);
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
                studio.viewer?.selectMoveMesh(mesh.index);
                drawMeshes();
              });

              const nameSpan = el('span', 'mesh-name', mesh.name);
              const meta = el('div', 'mesh-meta');
              const eye = makeEyeButton(mesh.visible, () => {
                studio.viewer?.setMeshVisible(mesh.index, !mesh.visible);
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
    if (otherBtn) otherBtn.textContent = studio.texFillPending ? `其他 (${otherItems.length}…)` : `其他 (${otherItems.length})`;

    const items = state.textureTab === 'other'
      ? otherItems
      : (baseItems.length ? baseItems : allItems);

    if (!items.length) {
      const emptyMsg = state.textureTab === 'other' && studio.texFillPending
        ? '后台补全法线与遮罩贴图中…'
        : (allItems.length ? '该分类暂无贴图' : (state.embeddedActions ? '暂无独立贴图' : '暂无贴图'));
      grid.replaceChildren(el('p', 'muted', emptyMsg));
      return;
    }

    grid.replaceChildren(...items.map(tex => {
      const card = selectableCard('tex-card', () => openTexLightbox(tex));
      card.title = `${tex.name} · ${tex.kind || ''} · ${formatBytes(tex.bytes)}`;
      const thumb = el('div', 'tex-thumb');
      const img = el('img');
      if (tex.previewRgb) img.onload = () => showTextureRgb(img, 256);
      img.src = tex.url;
      img.alt = tex.name;
      img.loading = 'lazy';
      thumb.append(img);
      card.append(thumb, el('div', 'tex-caption', tex.name));
      return card;
    }));
  }

  function drawTransport(status) {
    const hasActions = state.embeddedActions ? state.embeddedActions.length > 0
      : (state.entity?.actions?.length || 0) > 0 && !(state.model?.static_only ?? state.model?.is_weapon);
    const activeMotion = !state.changing && state.shownActionId && state.shownActionId === state.action?.id && studio.viewer?.mode === 'motion';
    const current = activeMotion ? (status || studio.viewer) : null;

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
    $('toggle-inplace').hidden = Boolean(state.embeddedActions);
    $('toggle-inplace').disabled = !activeMotion || state.showcaseMode || Boolean(state.embeddedActions);
    drawExportMenu(activeMotion);

    const timeline = $('timeline');
    timeline.max = current?.duration || 0;
    timeline.value = current?.time || 0;
    $('time-value').textContent = current
      ? `${current.time.toFixed(2)} / ${current.duration.toFixed(2)}s`
      : '0.00 / 0.00s';
    $('play-toggle').textContent = current?.playing ? '暂停' : '播放';

    const vp = $('viewport');
    vp.dataset.mode = studio.viewer?.mode || 'empty';
    vp.dataset.duration = String(current?.duration || 0);
    vp.dataset.time = String(current?.time || 0);
    vp.dataset.playing = String(Boolean(current?.playing));
    vp.dataset.meshes = String(status?.meshes ?? studio.viewer?.meshItems?.length ?? 0);
    vp.dataset.triangles = String(status?.triangles ?? studio.viewer?.renderer?.info?.render?.triangles ?? 0);
  }

  return {
    actionsForCurrentModel, primaryModelsOf, modelById, primaryModelFor, pickIdleActionForModel, catalogIdleAction,
    resetLayerDetails, refreshLayerSelection, syncActionScopeButtons, syncTextureTabs, syncTransformBar, drawModels,
    defaultActionGroupForModel, drawActions, drawMeshes, drawTextures, drawTransport,
  };
}
