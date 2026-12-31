import { $, api, btn, errorText, notice } from './api.js';
import { state } from './state.js';

export function createStudioShowcase(studio, panels) {
  const { activeCatalog, setPopover, setStageStatus, resolveCompanionUrlsForAction, syncLayerAnimations, showPreview } = studio;
  const { modelById, primaryModelFor, drawActions, drawMeshes, drawTransport } = panels;
  let showcaseReturn = null;

  function currentVariantShowcase() {
    return activeCatalog().showcase?.(state.entity, state.model) ?? null;
  }

  function syncShowcaseControls() {
    const sc = currentVariantShowcase();
    const toggleBtn = $('dock-btn-showcase');
    const bar = $('showcase-bar');
    const available = Boolean(sc && studio.viewer?.model && state.loadedModelId === state.model.id && !state.changing);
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

    if (state.changing || !state.showcaseMode || !showcaseReturn || !studio.viewer?.model) return false;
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

      const result = await studio.viewer.playShowcaseSequence({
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
    if (saved) {
      state.model = saved.model;
      panels.drawModels();
    }
    if (saved?.mode !== 'motion') studio.viewer?.exitShowcaseCamera(false);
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
    studio.viewer.restoreView(saved.view);
    drawMeshes();
    if (saved.action && studio.viewer.getCompanionActors().length) {
      await syncLayerAnimations(revision, saved.action, true);
    }
  }

  async function toggleShowcaseMode() {
    if (!state.entity || !state.model || state.changing || !studio.viewer?.model) return;
    if (state.showcaseMode) return restoreStudio();
    const sc = currentVariantShowcase();
    if (!sc) return;
    setPopover(null);
    const { initialTab } = sc;
    const saved = { mode: sc.mode, model: state.model, action: state.action, view: studio.viewer.captureView(), motions: new Map() };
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
      panels.drawModels();
      const loaded = state.loadedModelId === model.id
        ? await switchShowcaseTab(initialTab, { immediate: true })
        : await showPreview(loopAction, false, { forceReloadModel: true, keepShowcase: true });
      if (saved !== showcaseReturn || loaded) return;
    }
    await restoreStudio();
    notice('当前外观没有可用的展示模型或动作。', { error: true });
  }

  function resetShowcaseSession() {
    showcaseReturn = null;
  }

  return {
    currentVariantShowcase, syncShowcaseControls, leaveShowcase, restoreStudio,
    toggleShowcaseMode, resetShowcaseSession,
  };
}
