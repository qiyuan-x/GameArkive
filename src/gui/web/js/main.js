/** 应用入口：侧边栏可收起为窄图标栏、无游戏时彻底清零、返回列表保留滚动位置。 */

import { $, api, btn, el, errorText, libraryVersion, makeGameBadge, notice } from './api.js';
import { initBrowser, loadCurrentSection, patchCardThumbDom, refreshKernelCards, resetLibraryBrowser, syncBatchRefreshButton } from './browser.js';
import { initLibraryModal, openLibraryModal, populateModal } from './library_modal.js';
import { state } from './state.js';
import { catalogFor } from './games/catalogs.mjs';
import { initStudio, leaveStudio, openEntity, openMediaLightbox, refreshStudioKernel, resetStudioCache, setStudioBackdrop } from './studio.js';
import { thumbRefresher } from './thumb_queue.js';

let booted = false;
let switching = false;

function makeSectionIcon(sectionId, adapterId = '') {
  const wrap = el('span', 'side-ico');
  const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
  svg.setAttribute('viewBox', '0 0 24 24');
  svg.setAttribute('aria-hidden', 'true');
  svg.innerHTML = catalogFor(adapterId).icons[sectionId] || catalogFor().icons.models;
  wrap.append(svg);
  return wrap;
}

function applyTheme(theme, syncBackdrop = true) {
  state.theme = theme === 'light' ? 'light' : 'dark';
  document.documentElement.dataset.theme = state.theme;
  $('theme-toggle').textContent = state.theme === 'dark' ? '☀ 浅色' : '☾ 深色';
  if (syncBackdrop) {
    state.backdrop = state.theme === 'dark' ? 'dark' : 'light';
    setStudioBackdrop(state.backdrop);
  }
}

function applySidebarCollapsed(collapsed) {
  state.sidebarCollapsed = Boolean(collapsed);
  $('app-frame').classList.toggle('sidebar-collapsed', state.sidebarCollapsed);
  $('sidebar-toggle-btn').setAttribute('aria-expanded', String(!state.sidebarCollapsed));
  $('sidebar-toggle-btn').title = state.sidebarCollapsed ? '展开侧边栏' : '收起侧边栏';
}

function renderSidebar() {
  const cfg = state.config;
  const host = $('side-games');
  if (!cfg) {
    host.replaceChildren();
    return;
  }

  const libs = (cfg.libraries || []).filter(l => l.path);
  if (!libs.length) {
    host.replaceChildren();
    return;
  }

  const counts = cfg.counts || {};
  const blocks = libs.map(lib => {
    const isActiveGame = lib.id === cfg.active_library;
    const wrap = el('div', 'side-game-group');

    const gameBtn = btn('', async () => {
      if (switching || state.syncing) return;
      if (!isActiveGame) await switchGameLibrary(lib.id);
      else await openSection('overview');
    }, isActiveGame && state.sectionId === 'overview' ? 'side-game-btn active' : 'side-game-btn');
    gameBtn.title = lib.version ? `${lib.name} ${libraryVersion(lib.version)}` : lib.name;

    const badge = makeGameBadge(lib);
    const nameSpan = el('span', 'side-game-name', lib.name || '未命名游戏');
    gameBtn.append(badge, nameSpan);
    if (lib.version) gameBtn.append(el('em', 'side-ver', libraryVersion(lib.version)));
    wrap.append(gameBtn);

    if (isActiveGame && (state.sections || []).length) {
      const sub = el('div', 'side-sub-sections');
      const hasAnyItems = Object.values(counts).some(c => Number(c) > 0);
      const adapterId = lib.adapter || cfg.active_adapter || '';
      for (const sec of state.sections) {
        if (hasAnyItems && !counts[sec.id]) continue;
        const active = state.sectionId === sec.id;
        const item = btn('', () => {
          if (!switching && !state.syncing) openSection(sec.id);
        }, active ? 'side-item active' : 'side-item');
        item.dataset.section = sec.id;
        item.title = `${sec.label} (${counts[sec.id] || 0})`;
        item.append(
          makeSectionIcon(sec.id, adapterId),
          el('span', 'side-item-label', sec.label),
          el('em', 'side-count', String(counts[sec.id] || 0)),
        );
        sub.append(item);
      }
      wrap.append(sub);
    }
    return wrap;
  });

  host.replaceChildren(...blocks);
}

async function switchGameLibrary(libraryId, { targetSectionId = '', keepSearch = false } = {}) {
  if (switching || state.syncing) return;
  switching = true;
  try {
    beforeLibraryChange();
    const cfg = await api('switch_library', libraryId);
    await refreshConfig(cfg);
    const firstWithItems = state.sections.find(s => (state.config?.counts?.[s.id] || 0) > 0);
    const chosen = targetSectionId && state.sections.some(s => s.id === targetSectionId)
      ? targetSectionId
      : (firstWithItems ? firstWithItems.id : 'overview');
    await openSection(chosen, { keepSearch });
  } catch (err) {
    notice(errorText(err), { error: true });
    await loadCurrentSection();
  } finally {
    switching = false;
  }
}

function beforeLibraryChange() {
  resetLibraryBrowser();
  if (state.view === 'studio') leaveStudio();
  else resetStudioCache();
}

async function openSection(sectionId, { keepSearch = false } = {}) {
  // 在查看器内点击当前所在分类时，等价于返回列表：保留滚动位置并无缝恢复暂停中的封面更新队列
  if (state.view === 'studio' && state.sectionId === sectionId) {
    leaveStudio();
    return;
  }
  if (state.view === 'studio') leaveStudio();
  state.sectionId = sectionId;
  state.view = 'browser';
  $('studio-page').hidden = true;
  $('browser-page').hidden = false;
  if (!keepSearch) $('global-search').value = '';
  renderSidebar();
  await loadCurrentSection();
}

async function refreshConfig(updated = null) {
  try {
    const cfg = updated || await api('configuration');
    if (cfg.needs_rescan && (!state.config?.needs_rescan || state.config.active_library !== cfg.active_library)) {
      notice('当前库使用旧索引，建议更新扫描。');
    }
    state.config = cfg;
    state.sections = cfg.sections || [];
    if (!state.sections.length) {
      state.sectionId = 'overview';
    } else if (state.sectionId !== 'overview' && !state.sections.some(s => s.id === state.sectionId)) {
      state.sectionId = 'overview';
    }
    renderSidebar();
    populateModal(cfg);
    return cfg;
  } catch (err) {
    notice(errorText(err), { error: true });
    return null;
  }
}

async function boot() {
  if (booted) return;
  booted = true;

  const shell = document.querySelector('.shell');

  initBrowser({
    onOpenEntity: async (id, libraryId = '', sectionId = '') => {
      if (switching || state.syncing) return;
      state.savedScrollTop = shell ? shell.scrollTop : 0;
      if (libraryId && libraryId !== state.config?.active_library) {
        await switchGameLibrary(libraryId, { targetSectionId: sectionId, keepSearch: true });
        // 切库失败时不能在旧库中继续打开目标资源。
        if (state.config?.active_library !== libraryId) return;
      }
      openEntity(id);
    },
    onOpenMedia: openMediaLightbox,
    onSelectSection: secId => openSection(secId),
    onShowSearchResults: () => {
      if (state.view === 'studio') {
        leaveStudio();
      }
    },
  });

  initStudio({
    onBack: () => {
      state.view = 'browser';
      $('studio-page').hidden = true;
      $('browser-page').hidden = false;
      if (shell) {
        const y = state.savedScrollTop || 0;
        shell.scrollTop = y;
        requestAnimationFrame(() => { shell.scrollTop = y; });
      }
      thumbRefresher.resume();
      syncBatchRefreshButton();
    },
    onThumbUpdated: (entityId, saved) => {
      patchCardThumbDom(entityId, saved, 'done');
      syncBatchRefreshButton();
    },
  });

  initLibraryModal(async (preferredSection, updated) => {
    await refreshConfig(updated);
    if (!state.sections.length) {
      await openSection('overview');
      return;
    }
    const firstWithItems = state.sections.find(s => (state.config?.counts?.[s.id] || 0) > 0);
    const target = preferredSection && state.sections.some(s => s.id === preferredSection)
      ? preferredSection
      : (firstWithItems ? firstWithItems.id : 'overview');
    await openSection(target);
  }, beforeLibraryChange, async cfg => {
    const previous = state.config?.kernel;
    await refreshConfig(cfg);
    await Promise.all([refreshKernelCards(), refreshStudioKernel(previous)]);
  });

  $('sidebar-toggle-btn').addEventListener('click', async () => {
    const next = !state.sidebarCollapsed;
    applySidebarCollapsed(next);
    try { await api('set_sidebar_collapsed', next); } catch { /* ignore */ }
  });

  $('side-add-game').addEventListener('click', () => { if (!switching) openLibraryModal(); });

  $('theme-toggle').addEventListener('click', async () => {
    const next = state.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next, true);
    try { await api('set_theme', next); } catch { /* ignore */ }
  });

  const cfg = await refreshConfig();
  if (cfg?.kernel?.message) notice(cfg.kernel.message, { error: !cfg.kernel.ready });
  applyTheme(cfg?.theme || 'dark', true);
  applySidebarCollapsed(Boolean(cfg?.sidebar_collapsed));

  const firstWithItems = state.sections.find(s => (cfg?.counts?.[s.id] || 0) > 0);
  await openSection(firstWithItems ? firstWithItems.id : 'overview');
}

window.addEventListener('pywebviewready', boot, { once: true });
if (window.pywebview?.api) boot();
