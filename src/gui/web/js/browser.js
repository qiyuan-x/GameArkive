/** 精简统一浏览视图：支持游戏总览 / 单分类全身卡片网格 / 2D 图鉴，局部更新封面不重绘整页。 */

import { $, api, btn, el, errorText, notice, stableHue } from './api.js';
import { currentSection, state } from './state.js';
import { catalogFor } from './games/catalogs.mjs';
import { thumbRefresher } from './thumb_queue.js';

function mediaGrid(adapter, section) {
  const layout = catalogFor(adapter).media?.[section]?.layout;
  return el('div', layout ? 'art2d-grid ' + layout : 'art2d-grid');
}

let callbacks = {
  onOpenEntity: null,
  onOpenMedia: null,
  onSelectSection: null,
  onShowSearchResults: null,
};

let mediaObserver = null;
let mediaLoadEpoch = 0;
let sectionEpoch = 0;
let searchEpoch = 0;
let searchTimer = null;
let searchBlocks = null;
const MEDIA_PAGE_SIZE = 120;
const mediaUrlCache = new Map();
const mediaPendingQueue = [];
let mediaLoadingCount = 0;
const MEDIA_MAX_CONCURRENCY = 2;

function resetMediaThumbLoader() {
  mediaLoadEpoch++;
  mediaPendingQueue.length = 0;
  if (mediaObserver) {
    mediaObserver.disconnect();
    mediaObserver = null;
  }
}

function drainMediaQueue() {
  while (mediaLoadingCount < MEDIA_MAX_CONCURRENCY && mediaPendingQueue.length > 0) {
    const task = mediaPendingQueue.shift();
    if (task.epoch !== mediaLoadEpoch) continue;
    mediaLoadingCount++;
    api('preview_media', task.item.id, task.item.library_id || null)
      .then(res => {
        if (res?.url && task.epoch === mediaLoadEpoch) {
          mediaUrlCache.set(`${task.item.library_id || ''}:${task.item.id}`, res.url);
          task.apply(res.url);
        }
      })
      .catch(() => {
        if (task.epoch === mediaLoadEpoch) task.fail();
      })
      .finally(() => {
        mediaLoadingCount--;
        drainMediaQueue();
      });
  }
}

export function syncBatchRefreshButton() {
  const b = $('browser-refresh-thumbs');
  if (!b) return;
  const sec = currentSection();
  const items = state.items || [];
  const show = Boolean(sec && sec.view_mode === 'entity_3d' && items.length > 0);
  b.hidden = !show;
  if (!show) return;

  const completed = items.filter(it => Boolean(it.thumb_ready || it.thumb_degraded)).length;
  const missing = Math.max(0, items.length - completed);
  const st = thumbRefresher.batchState;
  if (st.running && st.sectionId === sec.id) {
    if (st.paused) {
      b.textContent = `封面已暂停 · 已完 ${completed} / 剩 ${st.remaining}`;
      b.classList.add('active');
      b.title = '返回列表后自动继续，点击可立即停止';
    } else {
      b.textContent = `更新封面 · 已完 ${completed} / 剩 ${st.remaining} · 停止`;
      b.classList.add('active');
      b.title = `本轮进度 ${st.done}/${st.total}，点击停止`;
    }
  } else if (missing > 0) {
    b.textContent = `更新缺失封面 (已完 ${completed} / 待更 ${missing})`;
    b.classList.remove('active');
    b.title = `仅生成尚未完成的 ${missing} 张封面，已完成的 ${completed} 张自动跳过`;
  } else {
    b.textContent = `重刷全部封面 (已完 ${completed})`;
    b.classList.remove('active');
    b.title = `当前分类 ${completed} 张封面已全部就绪，点击可重新生成`;
  }
}

export function initBrowser(cbs) {
  callbacks = { ...callbacks, ...cbs };

  thumbRefresher.setCardStateHandler((entityId, status, itemPatch) => {
    patchCardThumbDom(entityId, itemPatch, status);
    if (status === 'done') syncBatchRefreshButton();
  });
  thumbRefresher.setBatchStateHandler(() => syncBatchRefreshButton());

  $('browser-refresh-thumbs')?.addEventListener('click', async () => {
    if (thumbRefresher.batchState.running) {
      thumbRefresher.cancelAll();
      notice('已停止批量更新封面');
      syncBatchRefreshButton();
      return;
    }
    const items = state.items || [];
    const sec = currentSection();
    if (!items.length || !sec) return;
    const missing = items.filter(it => !it.thumb_ready && !it.thumb_degraded);
    const onlyMissing = missing.length > 0;
    const targets = onlyMissing ? missing : items;
    const res = await thumbRefresher.refreshBatch(targets, {
      sectionId: sec.id,
      skipReady: onlyMissing,
    });
    if (!res.cancelled) {
      notice(`封面更新完成：成功 ${res.ok}/${res.total}`);
    }
    syncBatchRefreshButton();
  });

  $('global-search').addEventListener('input', () => {
    const val = $('global-search').value.trim();
    clearTimeout(searchTimer);
    const epoch = ++searchEpoch;
    if (!val) {
      searchBlocks = null;
      if (state.sectionId === 'overview') loadCurrentSection();
      else drawBrowser();
      return;
    }
    callbacks.onShowSearchResults?.();
    searchTimer = setTimeout(() => runGlobalSearch(val, epoch), 140);
  });
}

async function runGlobalSearch(rawQuery, epoch) {
  const q = rawQuery.trim();
  if (!q) {
    searchBlocks = null;
    drawBrowser();
    return;
  }
  try {
    const blocks = await api('search_indexed', q, 80);
    if (epoch !== searchEpoch) return;
    if ($('global-search').value.trim() !== q) return;
    searchBlocks = blocks || [];
    drawBrowser();
  } catch (err) {
    if (epoch === searchEpoch) notice(errorText(err), { error: true });
  }
}

export function resetLibraryBrowser() {
  clearTimeout(searchTimer);
  sectionEpoch++;
  searchEpoch++;
  searchBlocks = null;
  resetMediaThumbLoader();
  mediaUrlCache.clear();
  thumbRefresher.cancelAll();
  state.items = [];
  state.overviewBlocks = [];
  $('browser-content').replaceChildren();
}

export function refreshKernelCards() {
  resetLibraryBrowser();
  const query = $('global-search').value.trim();
  return query ? runGlobalSearch(query, searchEpoch) : loadCurrentSection();
}

/** 仅原地更新单张卡片的封面 DOM，保持滚动位置与列表节点不变。 */
export function patchCardThumbDom(entityId, itemPatch, status = 'idle') {
  const cards = document.querySelectorAll(`.role-card[data-entity-id="${CSS.escape(entityId)}"]`);
  for (const card of cards) {
    const banner = card.querySelector('.card-banner');
    if (!banner) continue;
    banner.classList.toggle('is-loading', status === 'loading');

    if (!itemPatch) continue;
    const url = itemPatch.thumb_url || itemPatch.url || '';
    let img = banner.querySelector('.card-thumb');
    if (url) {
      if (!img) {
        img = el('img', 'card-thumb');
        img.alt = itemPatch.name || '';
        img.loading = 'lazy';
        banner.prepend(img);
      }
      if (img.src !== url) img.src = url;
      banner.classList.add('has-thumb');
    } else {
      if (img) img.remove();
      banner.classList.remove('has-thumb');
    }
  }
}

async function triggerSingleRefresh(item) {
  if (thumbRefresher.isRefreshing(item.id)) return;
  const ok = await thumbRefresher.refreshItem(item, true);
  if (ok) notice(`已更新「${item.name}」的封面`);
  else notice(`「${item.name}」封面更新失败`, { error: true });
}

function drawFilterPills(sec) {
  const host = $('browser-filters');
  host.replaceChildren();
  if (!sec || sec.view_mode !== 'media_2d') {
    host.hidden = true;
    return;
  }
  const available = new Set(state.items.map(x => x.group));
  const groups = ['全部', ...new Set([...(sec.media_groups || []), ...available]
    .filter(group => group && group !== '全部' && available.has(group)))];
  host.hidden = groups.length <= 1;
  for (const grp of groups) {
    host.append(btn(grp, () => {
      state.mediaGroupFilter = grp;
      drawFilterPills(sec);
      drawBrowser();
    }, state.mediaGroupFilter === grp ? 'pill active' : 'pill'));
  }
}

export async function loadCurrentSection() {
  clearTimeout(searchTimer);
  searchEpoch++;
  const epoch = ++sectionEpoch;
  if (!$('global-search').value.trim()) searchBlocks = null;
  resetMediaThumbLoader();
  const st = thumbRefresher.batchState;
  if (st.running && st.sectionId && st.sectionId !== state.sectionId) {
    thumbRefresher.cancelAll();
  }
  const shell = document.querySelector('.shell');
  if (shell) shell.scrollTop = 0;
  state.savedScrollTop = 0;

  if (!state.sections.length) {
    $('browser-subbar').hidden = true;
    state.overviewBlocks = [];
    state.items = [];
    drawBrowser();
    return;
  }

  if (state.sectionId === 'overview') {
    $('browser-subbar').hidden = true;
    try {
      const blocks = await api('overview_sections', 6, $('global-search').value.trim());
      if (epoch !== sectionEpoch) return;
      state.overviewBlocks = blocks;
      drawBrowser();
    } catch (err) {
      if (epoch === sectionEpoch) notice(errorText(err), { error: true });
    }
    return;
  }

  const sec = currentSection();
  if (!sec) return;
  $('browser-subbar').hidden = false;
  $('browser-title').textContent = sec.label;
  $('browser-filters').hidden = true;
  $('browser-count').textContent = '加载中…';
  $('browser-content').replaceChildren();
  $('browser-empty').hidden = true;
  state.items = [];
  syncBatchRefreshButton();

  try {
    const items = await api('section_items', sec.id);
    if (epoch !== sectionEpoch) return;
    state.items = items;
    state.mediaGroupFilter = '全部';
    drawFilterPills(sec);
    drawBrowser();
  } catch (err) {
    if (epoch !== sectionEpoch) return;
    $('browser-count').textContent = '加载失败';
    notice(errorText(err), { error: true });
  }
}

function buildEntityCard(item, sectionIdOverride = '') {
  const card = el('article', 'role-card');
  card.dataset.entityId = item.id;
  card.tabIndex = 0;
  card.role = 'button';
  card.style.setProperty('--hue', String(stableHue(item.english_name || item.code || item.name)));
  card.addEventListener('click', () => callbacks.onOpenEntity?.(item.id, item.library_id || '', sectionIdOverride || item.section || ''));
  card.addEventListener('keydown', ev => {
    if (ev.target !== card || ev.defaultPrevented || ev.isComposing || ev.repeat) return;
    if (ev.key === 'Enter' || ev.key === ' ') {
      ev.preventDefault();
      callbacks.onOpenEntity?.(item.id, item.library_id || '', sectionIdOverride || item.section || '');
    }
  });

  const banner = el('div', 'card-banner');
  const mono = item.has_cn
    ? item.name.replace(/[「」]/g, '').slice(0, 1)
    : (item.english_name || item.code || item.name).slice(0, 2).toUpperCase();
  banner.append(el('span', 'card-monogram', mono));

  const refreshBtn = el('button', 'card-refresh-btn', '↻');
  refreshBtn.type = 'button';
  refreshBtn.title = '重新读取并刷新封面';
  refreshBtn.setAttribute('aria-label', `刷新 ${item.name} 的封面`);
  refreshBtn.addEventListener('click', ev => {
    ev.stopPropagation();
    triggerSingleRefresh(item);
  });
  banner.append(refreshBtn);

  if (item.model_count > 1) {
    const badges = el('div', 'card-badges');
    badges.append(el('span', 'mini-badge', `${item.model_count}`));
    banner.append(badges);
  }

  const spinner = el('div', 'card-spinner');
  spinner.setAttribute('aria-hidden', 'true');
  spinner.innerHTML = '<svg class="card-gen-star" viewBox="0 0 24 24" fill="currentColor"><path d="M12 2l2.4 7.6L22 12l-7.6 2.4L12 22l-2.4-7.6L2 12l7.6-2.4z"/></svg>';
  banner.append(spinner);
  if (thumbRefresher.isRefreshing(item.id)) {
    banner.classList.add('is-loading');
  }

  if (item.thumb_url) {
    const img = el('img', 'card-thumb');
    img.src = item.thumb_url;
    img.alt = item.name;
    img.loading = 'lazy';
    banner.prepend(img);
    banner.classList.add('has-thumb');
  }

  const info = el('div', 'card-info');
  const titleEl = el('div', 'card-title', item.name);
  titleEl.title = [item.name, item.subtitle, item.english_name, item.native_name].filter(Boolean).join(' · ');
  info.append(titleEl);
  const original = item.english_name || item.code || item.native_name;
  if (item.subtitle) info.append(el('div', 'card-sub', item.subtitle));
  else if (item.has_cn && original && original !== item.name) info.append(el('div', 'card-sub', original));

  card.append(banner, info);
  return card;
}

export function drawBrowser() {
  const query = $('global-search').value.trim().toLowerCase();
  const container = $('browser-content');
  container.replaceChildren();

  if (query && Array.isArray(searchBlocks)) {
    resetMediaThumbLoader();
    $('browser-subbar').hidden = false;
    $('browser-title').textContent = '全局搜索结果';
    $('browser-filters').hidden = true;
    const totalHits = searchBlocks.reduce((acc, b) => acc + (b.total || b.items?.length || 0), 0);
    $('browser-count').textContent = `${totalHits} 项`;
    const bRefresh = $('browser-refresh-thumbs');
    if (bRefresh) bRefresh.hidden = true;

    const shell = document.querySelector('.shell');
    const epoch = mediaLoadEpoch;
    mediaObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const card = entry.target;
        mediaObserver?.unobserve(card);
        const item = card._mediaItem;
        if (!item) continue;
        const wrap = card.querySelector('.art2d-thumb-wrap');
        const applyUrl = url => {
          if (!wrap) return;
          const img = el('img');
          img.src = url;
          img.alt = item.name;
          img.loading = 'lazy';
          wrap.replaceChildren(img);
        };
        const cacheKey = `${item.library_id || ''}:${item.id}`;
        const cached = mediaUrlCache.get(cacheKey);
        if (cached) {
          applyUrl(cached);
          continue;
        }
        mediaPendingQueue.push({
          epoch,
          item,
          apply: applyUrl,
          fail: () => { if (wrap) wrap.replaceChildren(el('span', 'art2d-placeholder', '暂无预览')); },
        });
      }
      drainMediaQueue();
    }, { root: shell || null, rootMargin: '260px 0px' });

    for (const blk of searchBlocks) {
      const items = blk.items || [];
      if (!items.length) continue;
      const sectionWrap = el('div', 'overview-block');
      const head = el('div', 'overview-head');
      const title = `${blk.game_name} · ${blk.section.label}`;
      head.append(el('h2', 'overview-title', title), el('span', 'count-text', `${blk.total} 项`));

      if (blk.section.view_mode === 'media_2d') {
        const grid = mediaGrid(blk.adapter, blk.section.id);
        for (const item of items) {
          const card = btn('', () => callbacks.onOpenMedia?.(item.id, items, item.library_id || blk.library_id || '', blk.adapter, blk.section.id), 'art2d-card');
          card.title = item.raw_name && item.raw_name !== item.name ? `${item.name} (${item.raw_name})` : item.name;
          card._mediaItem = item;
          const wrap = el('div', 'art2d-thumb-wrap');
          const cached = mediaUrlCache.get(`${item.library_id || ''}:${item.id}`);
          if (cached) {
            const img = el('img');
            img.src = cached;
            img.alt = item.name;
            img.loading = 'lazy';
            wrap.append(img);
          } else {
            wrap.append(el('span', 'art2d-placeholder', '载入中…'));
            mediaObserver.observe(card);
          }
          const meta = el('div', 'art2d-meta');
          const badge = [item.path_name, item.group].filter(Boolean).join(' · ');
          const text = el('div', 'art2d-text');
          text.append(el('span', 'art2d-name', item.name));
          if (item.raw_name && item.raw_name !== item.name) text.append(el('span', 'variant-native', item.raw_name));
          meta.append(text, el('span', 'art2d-tag', badge));
          card.append(wrap, meta);
          grid.append(card);
        }
        sectionWrap.append(head, grid);
      } else {
        const grid = el('div', 'gallery-grid');
        grid.replaceChildren(...items.map(it => buildEntityCard(it, blk.section.id)));
        sectionWrap.append(head, grid);
      }
      container.append(sectionWrap);
    }
    updateEmptyState(null, totalHits, true);
    return;
  }

  if (!state.sections.length) {
    updateEmptyState(null, 0, false);
    return;
  }

  if (state.sectionId === 'overview') {
    $('browser-subbar').hidden = true;
    let totalShown = 0;
    const blocks = state.overviewBlocks || [];
    for (const blk of blocks) {
      const filtered = blk.items || [];
      if (!filtered.length) continue;
      totalShown += filtered.length;

      const sectionWrap = el('div', 'overview-block');
      const head = el('div', 'overview-head');
      head.append(el('h2', 'overview-title', blk.section.label));
      head.append(btn(`全部 ${blk.total} ›`, () => callbacks.onSelectSection?.(blk.section.id), 'overview-all-btn'));

      const grid = el('div', 'gallery-grid');
      grid.replaceChildren(...filtered.map(item => buildEntityCard(item)));
      sectionWrap.append(head, grid);
      container.append(sectionWrap);
    }
    updateEmptyState(null, totalShown, Boolean(query) || blocks.length > 0);
    return;
  }

  const sec = currentSection();
  if (!sec) return;
  $('browser-subbar').hidden = false;
  $('browser-title').textContent = sec.label;

  if (sec.view_mode === 'media_2d') {
    resetMediaThumbLoader();
    syncBatchRefreshButton();
    $('browser-filters').hidden = $('browser-filters').children.length <= 1;
    const visible = state.items.filter(item => {
      if (state.mediaGroupFilter !== '全部' && item.group !== state.mediaGroupFilter) return false;
      if (!query) return true;
      return [item.name, item.raw_name, item.english_name, item.subtitle, item.number, item.path_name,
        ...(item.parts || []).map(part => part.raw_name)].some(v => v?.toLowerCase().includes(query));
    });
    $('browser-count').textContent = `${visible.length} 项`;
    const grid = mediaGrid(state.config?.adapter, sec.id);
    const epoch = mediaLoadEpoch;
    const shell = document.querySelector('.shell');

    mediaObserver = new IntersectionObserver(entries => {
      for (const entry of entries) {
        if (!entry.isIntersecting) continue;
        const card = entry.target;
        mediaObserver?.unobserve(card);
        const item = card._mediaItem;
        if (!item) continue;
        const wrap = card.querySelector('.art2d-thumb-wrap');
        const applyUrl = url => {
          if (!wrap) return;
          const img = el('img');
          img.src = url;
          img.alt = item.name;
          img.loading = 'lazy';
          wrap.replaceChildren(img);
        };
        const cached = mediaUrlCache.get(`${item.library_id || ''}:${item.id}`);
        if (cached) {
          applyUrl(cached);
          continue;
        }
        mediaPendingQueue.push({
          epoch,
          item,
          apply: applyUrl,
          fail: () => {
            if (wrap) wrap.replaceChildren(el('span', 'art2d-placeholder', '暂无预览'));
          },
        });
      }
      drainMediaQueue();
    }, { root: shell || null, rootMargin: '260px 0px' });

    const buildMediaCard = item => {
      const card = btn('', () => callbacks.onOpenMedia?.(item.id, visible, item.library_id || null, state.config?.adapter, sec.id), 'art2d-card');
      card.title = item.raw_name && item.raw_name !== item.name ? `${item.name} (${item.raw_name})` : item.name;
      card._mediaItem = item;
      const wrap = el('div', 'art2d-thumb-wrap');
      const cached = mediaUrlCache.get(`${item.library_id || ''}:${item.id}`);
      if (cached) {
        const img = el('img');
        img.src = cached;
        img.alt = item.name;
        img.loading = 'lazy';
        wrap.append(img);
      } else {
        wrap.append(el('span', 'art2d-placeholder', '载入中…'));
        mediaObserver.observe(card);
      }
      const meta = el('div', 'art2d-meta');
      const badge = [item.path_name, item.group].filter(Boolean).join(' · ');
      const text = el('div', 'art2d-text');
      text.append(el('span', 'art2d-name', item.name));
      if (item.raw_name && item.raw_name !== item.name) text.append(el('span', 'variant-native', item.raw_name));
      meta.append(text, el('span', 'art2d-tag', badge));
      if (item.subtitle) {
        card.title = item.subtitle + ' · ' + card.title;
        meta.prepend(el('span', 'art2d-subtitle', item.subtitle));
      }
      card.append(wrap, meta);
      return card;
    };
    container.append(grid);
    let offset = 0;
    const more = btn('', appendPage, 'btn small load-more');
    container.append(more);
    function appendPage() {
      if (epoch !== mediaLoadEpoch) return;
      const batch = visible.slice(offset, offset + MEDIA_PAGE_SIZE);
      grid.append(...batch.map(buildMediaCard));
      offset += batch.length;
      more.hidden = offset >= visible.length;
      more.textContent = `加载更多（已显示 ${offset} / ${visible.length}）`;
    }
    appendPage();
    updateEmptyState(sec, visible.length, state.items.length > 0);
    return;
  }

  const visible = state.items.filter(item => {
    if (!query) return true;
    return [item.name, item.english_name, item.full_name, item.code, item.native_name, ...(item.search_aliases || []), ...(item.model_names || []), ...(item.variants || [])]
      .join(' ')
      .toLowerCase()
      .includes(query);
  });

  $('browser-filters').hidden = true;
  $('browser-count').textContent = state.syncing && !state.items.length ? '扫描中…' : `${visible.length} 项`;
  syncBatchRefreshButton();
  const grid = el('div', 'gallery-grid');
  grid.replaceChildren(...visible.map(item => buildEntityCard(item)));
  container.append(grid);
  updateEmptyState(sec, visible.length, state.items.length > 0);
}

function updateEmptyState(sec, visibleCount, hasAnyRaw) {
  const empty = $('browser-empty');
  empty.hidden = visibleCount > 0 || state.syncing;
  if (empty.hidden) return;

  if (hasAnyRaw) {
    $('empty-title').textContent = '没有匹配结果';
    $('empty-desc').textContent = '清空搜索词查看全部。';
    return;
  }

  if (!state.config?.path || !sec) {
    $('empty-title').textContent = '暂无资源';
    $('empty-desc').textContent = '点击左侧 Games 旁的「+」添加游戏目录并扫描。';
    return;
  }

  $('empty-title').textContent = `暂无${sec.label}`;
  $('empty-desc').textContent = '当前游戏目录下未发现该分类资产。';
}
