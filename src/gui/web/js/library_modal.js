/** 设置与游戏目录管理弹窗（固定按游戏全量扫描，默认导出目录明确显示路径且支持重置为每次选择）。 */

import { $, api, btn, el, errorText, formatBytes, formatEta, libraryVersion, makeGameBadge, notice } from './api.js';
import { state } from './state.js';

let onLibraryChanged = null;
let onKernelChanged = null;
let beforeChange = null;
let busy = false;
let usageEpoch = 0;
let scanTask = null;

function showUsage(info) {
  $('stat-cache').textContent = formatBytes(info.total_bytes ?? info.bytes)
    + ' · 当前预览和封面 ' + formatBytes(info.active_bytes)
    + ' · 可清理 ' + formatBytes(info.reclaimable_bytes)
    + ' · WebView（另计）' + formatBytes(info.webview_bytes);
}

function setBusy(value) {
  busy = value;
  for (const node of $('library-modal').querySelectorAll('button, input')) {
    if (node.id !== 'cancel-scan') node.disabled = value;
  }
  const kernel = state.config?.kernel;
  $('restore-kernel').disabled = value || Boolean(kernel?.builtin && kernel.ready && !kernel.repair_required);
}

function kernelMessage(text, isError = false) {
  const box = $('kernel-status');
  box.textContent = text || '';
  box.hidden = !text;
  box.classList.toggle('error', isError);
  if (text && !$('library-modal').hidden) box.scrollIntoView({ block: 'nearest' });
}

function toggleKernelForm(open) {
  $('kernel-form').hidden = !open;
  $('import-kernel').setAttribute('aria-expanded', String(open));
  if (open) {
    $('kernel-path').focus();
    $('kernel-form').scrollIntoView({ block: 'nearest' });
  } else {
    $('kernel-path').value = '';
    $('kernel-digest').value = '';
  }
}

async function changeKernel(restore) {
  if (busy) return;
  const path = $('kernel-path').value;
  const digest = $('kernel-digest').value.trim();
  if (!restore && !path.trim()) return kernelMessage('请选择 ZIP 文件或内核目录。', true);
  if (!restore && !/^[a-f\d]{64}$/i.test(digest)) {
    return kernelMessage('请输入从独立可信渠道获取的 64 位 SHA-256。', true);
  }
  setBusy(true);
  kernelMessage('正在验证内核并等待当前任务完成…');
  try {
    let failure = '';
    try {
      if (restore) await api('restore_builtin');
      else await api('import_kernel', path, digest);
    } catch (err) {
      failure = errorText(err);
    }
    // 提交后回滚也会推进代次，不能继续使用旧令牌。
    const cfg = await api('configuration');
    const changed = cfg.kernel.generation !== state.config?.kernel?.generation;
    if (changed) await onKernelChanged(cfg);
    if (failure) return kernelMessage([failure, changed && cfg.kernel.message].filter(Boolean).join(' '), true);
    toggleKernelForm(false);
    kernelMessage(restore ? '已恢复内置内核。' : '验证通过，已启用新内核。');
  } catch (err) {
    kernelMessage(errorText(err), true);
  } finally {
    setBusy(false);
  }
}

async function changeLibrary(method, ...args) {
  if (busy) return;
  setBusy(true);
  beforeChange?.();
  try {
    const cfg = await api(method, ...args);
    await onLibraryChanged?.(null, cfg);
    if (method === 'clear_cache') setStatus('已清除所有游戏库的缓存和数据。');
  } catch (err) {
    await onLibraryChanged?.(state.sectionId);
    setStatus(errorText(err), true);
  } finally {
    setBusy(false);
  }
}

export function initLibraryModal(changeCallback, beforeCallback, kernelCallback) {
  onLibraryChanged = changeCallback;
  beforeChange = beforeCallback;
  onKernelChanged = kernelCallback;

  window.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !$('library-modal').hidden && !event.defaultPrevented && !event.isComposing) {
      event.preventDefault();
      closeLibraryModal();
    }
  });

  $('library-modal-close').addEventListener('click', closeLibraryModal);
  $('library-modal').addEventListener('click', e => {
    if (e.target === $('library-modal') && !state.syncing) closeLibraryModal();
  });

  $('import-kernel').addEventListener('click', () => {
    kernelMessage('');
    toggleKernelForm($('kernel-form').hidden);
  });
  for (const [id, method] of [['choose-kernel-zip', 'choose_kernel_zip'], ['choose-kernel-dir', 'choose_folder']]) {
    $(id).addEventListener('click', async () => {
      try {
        const path = await api(method);
        if (path) $('kernel-path').value = path;
      } catch (err) {
        kernelMessage(errorText(err), true);
      }
    });
  }
  $('enable-kernel').addEventListener('click', () => changeKernel(false));
  $('restore-kernel').addEventListener('click', () => changeKernel(true));

  $('choose-source').addEventListener('click', async () => {
    try {
      const folder = await api('choose_folder', $('source-path').value.trim() || null);
      if (!folder) return;
      $('source-path').value = folder;
      await detectDirectory(folder);
    } catch (err) {
      setStatus(errorText(err), true);
    }
  });

  $('source-path').addEventListener('change', () => {
    const val = $('source-path').value.trim();
    if (val) detectDirectory(val);
    else if (!busy) setStatus('');
  });

  $('source-path').addEventListener('keydown', e => {
    if (!e.defaultPrevented && !e.isComposing && e.key === 'Enter') runSync($('source-path').value);
  });

  $('start-scan').addEventListener('click', () => runSync($('source-path').value));
  $('cancel-scan').addEventListener('click', () => api('cancel_sync', scanTask).catch(() => {}));

  $('change-export-dir').addEventListener('click', async () => {
    try {
      const chosen = await api('choose_export_folder');
      if (chosen) {
        updateExportDirDisplay(chosen);
        if (state.config) state.config.default_export_dir = chosen;
        notice('已设置默认导出目录');
      }
    } catch (err) {
      notice(errorText(err), { error: true });
    }
  });

  $('reset-export-dir').addEventListener('click', async () => {
    try {
      await api('clear_default_export_folder');
      updateExportDirDisplay('');
      if (state.config) state.config.default_export_dir = '';
      notice('已恢复为每次导出时选择目录');
    } catch (err) {
      notice(errorText(err), { error: true });
    }
  });

  $('open-cache-dir').addEventListener('click', async () => {
    try {
      await api('open_cache_dir');
    } catch (err) {
      notice(errorText(err), { error: true });
    }
  });

  $('prune-cache').addEventListener('click', async () => {
    if (busy) return;
    setBusy(true);
    ++usageEpoch;
    try {
      const info = await api('prune_stale_cache');
      showUsage(info);
      setStatus('已清理失效缓存：' + formatBytes(info.removed_bytes));
    } catch (err) {
      setStatus(errorText(err), true);
    } finally {
      setBusy(false);
    }
  });

  $('clear-cache').addEventListener('click', () => {
    if (window.confirm('清除所有游戏库的缓存和数据？\n会移除已添加的目录记录、索引、模型、动作、贴图和封面缓存，之后需重新添加并扫描。\n不会删除游戏文件、已导出的文件、中文映射或偏好设置。')) {
      return changeLibrary('clear_cache', true);
    }
  });
}

function setStatus(text, isError = false) {
  const box = $('library-status');
  box.textContent = text || '';
  box.hidden = !text;
  box.classList.toggle('error', isError);
}

function updateExportDirDisplay(dirPath) {
  const clean = String(dirPath || '').trim();
  $('stat-export-dir').textContent = clean || '每次导出时选择文件夹';
  $('reset-export-dir').hidden = !clean;
}

function renderSavedLibraries(cfg) {
  const list = $('saved-libraries-list');
  const libs = (cfg?.libraries || []).filter(l => l.path);
  if (!libs.length) {
    list.replaceChildren(el('p', 'muted', '暂无已添加目录'));
    return;
  }
  list.replaceChildren(...libs.map(lib => {
    const isActive = lib.id === cfg.active_library;
    const row = el('div', isActive ? 'lib-row active' : 'lib-row');
    const head = el('div', 'lib-row-head');
    const info = el('div', 'lib-row-info');
    const title = lib.version ? `${lib.name} ${libraryVersion(lib.version)}` : lib.name;
    info.append(el('strong', '', title), el('span', 'muted', lib.path));
    head.append(makeGameBadge(lib), info);
    const actions = el('div', 'lib-row-actions');
    actions.append(btn('更新', () => runSync(lib.path, lib.adapter), 'btn small'));
    actions.append(btn('移除', () => {
      if (window.confirm(`移除「${lib.name}」并清除该游戏库的索引和缓存？不会影响其他游戏库、游戏文件或导出文件。`)) {
        return changeLibrary('remove_library', lib.id);
      }
    }, 'btn small ghost'));
    row.append(head, actions);
    return row;
  }));
}

async function detectDirectory(folder) {
  try {
    const info = await api('detect_directory', folder);
    if (busy || $('source-path').value.trim() !== folder) return;
    const label = [info.game_name, libraryVersion(info.version)].filter(Boolean).join(' ');
    setStatus([`识别为：${label}`, info.predownload_notice].filter(Boolean).join('。'));
  } catch (err) {
    if (!busy && $('source-path').value.trim() === folder) setStatus(errorText(err), true);
  }
}

export function populateModal(cfg) {
  if (!cfg) return;
  $('app-version').textContent = cfg.app_version ? 'v' + cfg.app_version : '';
  const kernel = cfg.kernel;
  const version = kernel?.version ? 'Unity ' + kernel.version : '未安装';
  const source = kernel?.ready ? (kernel.builtin ? '内置' : '已导入') : '暂不可用';
  $('kernel-version').textContent = [version, source, kernel?.needs_rescan ? '当前库需更新扫描' : '']
    .filter(Boolean).join(' · ');
  const epoch = ++usageEpoch;
  $('stat-cache').textContent = '统计中…';
  if (!$('library-modal').hidden) {
    api('cache_usage').then(info => {
      if (epoch === usageEpoch) {
        showUsage(info);
      }
    }).catch(() => { if (epoch === usageEpoch) $('stat-cache').textContent = '统计失败'; });
  }
  const cacheDirEl = $('stat-cache-dir');
  if (cacheDirEl) cacheDirEl.textContent = cfg.cache_dir || '';
  updateExportDirDisplay(cfg.default_export_dir || '');
  renderSavedLibraries(cfg);
  setBusy(busy);
}

export function openLibraryModal() {
  $('library-modal').hidden = false;
  populateModal(state.config);
  const message = state.config?.kernel?.message;
  kernelMessage(message);
  // 同一条启动提示已在设置中显示，恢复后不要再悬浮旧告警。
  if (message && $('toast').textContent === message) $('toast').hidden = true;
  setStatus(state.config?.settings_error || '', Boolean(state.config?.settings_error));
  $('source-path').value = '';
}

export function closeLibraryModal() {
  if (busy) return;
  toggleKernelForm(false);
  $('library-modal').hidden = true;
}

export async function runSync(path = null, adapterOverride = null) {
  if (busy) return;
  state.syncing = true;
  scanTask = null;
  setBusy(true);
  beforeChange?.();
  $('cancel-scan').hidden = false;
  $('scan-progress-wrap').hidden = false;
  $('scan-progress-bar').style.width = '0%';
  const upgrading = state.config?.needs_rescan && (!path || path === state.config.path);
  setStatus(upgrading ? '索引结构升级，本次将完整刷新' : '正在检索资源包…');

  let watching = true;
  const timer = setInterval(async () => {
    try {
      const st = await api('scan_progress');
      if (!watching) return;
      if (st.task_id) scanTask = st.task_id;
      if (st.phase === 'reading' && st.total > 0) {
        const pct = Math.round(st.done / st.total * 100);
        $('scan-progress-bar').style.width = `${Math.min(96, pct)}%`;
        const speedText = st.rate ? ` · 近期 ${st.rate} 包/秒` : '';
        const etaText = st.eta ? ` · ${formatEta(st.eta)}` : '';
        setStatus(`正在扫描：${st.done} / ${st.total}（${pct}%）${speedText}${etaText}`);
      } else if (st.phase === 'saving') {
        $('scan-progress-bar').style.width = '97%';
        setStatus('正在写入资源索引…');
      } else if (st.phase === 'grouping') {
        $('scan-progress-bar').style.width = '99%';
        setStatus('正在整理资源分组…');
      }
    } catch { /* ignore */ }
  }, 600);

  try {
    const info = await api('sync_directory', path, null, adapterOverride);
    watching = false;
    state.syncing = false;
    $('scan-progress-bar').style.width = '100%';
    $('source-path').value = '';

    await onLibraryChanged?.(null);

    const modeLabel = info.schema_upgraded ? '索引结构已升级，完整刷新完成' : info.cached ? '目录无变化' : (info.incremental ? `增量更新 ${info.scanned} 个包` : '扫描完成');
    const summary = (state.sections || [])
      .map(s => (info.counts?.[s.id] ? `${s.label} ${info.counts[s.id]}` : ''))
      .filter(Boolean)
      .join(' · ');
    const msg = `${modeLabel}${summary ? '：' + summary : ''}`;
    const warning = info.failed ? `${info.failed} 个包读取失败，下次更新时将重试。` : '';
    const hint = [warning, info.predownload_notice].filter(Boolean).join(' ');
    setStatus(hint, Boolean(warning));
    notice(hint ? `${msg}。 ${hint}` : msg);

    const hasData = Object.values(info.counts || {}).some(n => n > 0);
    if (hasData && !hint) $('library-modal').hidden = true;
  } catch (err) {
    watching = false;
    state.syncing = false;
    await onLibraryChanged?.(state.sectionId);
    const msg = errorText(err);
    setStatus(msg, true);
    if ($('library-modal').hidden) notice(msg, { error: true });
  } finally {
    watching = false;
    clearInterval(timer);
    setBusy(false);
    $('cancel-scan').hidden = true;
    setTimeout(() => { if (!state.syncing) $('scan-progress-wrap').hidden = true; }, 500);
    state.syncing = false;
  }
}
