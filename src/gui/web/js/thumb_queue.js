/**
 * 低占用后台封面刷新器：
 * - 单路串行 + 后端低核数/前台优先让路，不卡顿不抢显存；
 * - 支持进入 3D 查看器时 pause() 自动暂停并释放离屏 WebGL 上下文，退出查看器后 resume() 无缝续跑；
 * - 区分当前分类已完成 / 剩余未完成进度，并支持双人物伴生 Idle 轨道加载（避免挽昼等重叠）。
 */

import { api } from './api.js';
import { state } from './state.js';
import { assetName } from './formats.mjs';

const MAX_EXTRACT_CONCURRENCY = 1;
const RENDERER_IDLE_DISPOSE_MS = 15000;
const BATCH_POLITE_DELAY_MS = 140;

export function degradedPreview(result) {
  const status = result?.status || {};
  return Boolean(result?.degraded || result?.diagnostics?.unresolved_refs ||
    ['unresolved', 'partial'].includes(status.material) ||
    ['missing', 'partial'].includes(status.texture) ||
    (result?.format !== 'glb' && (status.material === 'none' || status.texture === 'none')));
}

class ParallelThumbRefresher {
  constructor() {
    this.renderer = null;
    this.onCardState = null;
    this.activeIds = new Set();
    this.extractQueue = [];
    this.extractRunning = 0;
    this.renderChain = Promise.resolve();
    this.epoch = 0;
    this._disposeTimer = null;
    this._pauseVersion = 0;
    this._paused = false;
    this._resumeResolvers = [];
    this._batch = {
      running: false,
      paused: false,
      sectionId: '',
      done: 0,
      remaining: 0,
      total: 0,
      ok: 0,
    };
    this.onBatchState = null;
  }

  get busy() {
    return this.activeIds.size > 0 || this._batch.running;
  }

  get batchState() {
    return { ...this._batch };
  }

  isRefreshing(entityId) {
    return this.activeIds.has(entityId);
  }

  setCardStateHandler(fn) {
    this.onCardState = fn;
  }

  setBatchStateHandler(fn) {
    this.onBatchState = fn;
  }

  _emitBatchState() {
    this.onBatchState?.({ ...this._batch });
  }

  _disposeRendererNow() {
    this._cancelDisposeTimer();
    if (this.renderer) {
      try { this.renderer.dispose(); } catch {}
      this.renderer = null;
    }
  }

  pause() {
    if (this._paused) return;
    this._paused = true;
    this._pauseVersion++;
    this._disposeRendererNow();
    if (this._batch.running) {
      this._batch.paused = true;
      this._emitBatchState();
    }
  }

  resume() {
    if (!this._paused) return;
    this._paused = false;
    const waiters = this._resumeResolvers.splice(0, this._resumeResolvers.length);
    for (const fn of waiters) fn();
    if (this._batch.running) {
      this._batch.paused = false;
      this._emitBatchState();
    }
    this._drainExtractQueue();
  }

  _waitIfPaused(myEpoch) {
    if (!this._paused || myEpoch !== this.epoch) return Promise.resolve();
    return new Promise(resolve => {
      this._resumeResolvers.push(resolve);
    });
  }

  _cancelDisposeTimer() {
    if (this._disposeTimer) {
      clearTimeout(this._disposeTimer);
      this._disposeTimer = null;
    }
  }

  _scheduleRendererDispose() {
    this._cancelDisposeTimer();
    if (!this.renderer || this.activeIds.size > 0 || this.extractQueue.length > 0 || this._batch.running) return;
    this._disposeTimer = setTimeout(() => {
      this._disposeTimer = null;
      if (this.renderer && this.activeIds.size === 0 && this.extractQueue.length === 0 && !this._batch.running) {
        try { this.renderer.dispose(); } catch {}
        this.renderer = null;
      }
    }, RENDERER_IDLE_DISPOSE_MS);
  }

  cancelAll() {
    this.epoch++;
    this._paused = false;
    const waiters = this._resumeResolvers.splice(0, this._resumeResolvers.length);
    for (const fn of waiters) fn();
    const pending = this.extractQueue.splice(0, this.extractQueue.length);
    for (const entry of pending) entry.resolve(false);
    for (const id of this.activeIds) this.onCardState?.(id, 'idle', null);
    this.activeIds.clear();
    if (this._batch.running) {
      this._batch = {
        running: false,
        paused: false,
        sectionId: '',
        done: 0,
        remaining: 0,
        total: 0,
        ok: 0,
      };
      this._emitBatchState();
    }
    this._disposeRendererNow();
  }

  async refreshBatch(items, { sectionId = '', skipReady = true } = {}) {
    const targets = (items || []).filter(it => it && it.default_model_id);
    if (!targets.length) return { done: 0, remaining: 0, total: 0, ok: 0, cancelled: false };
    this.cancelAll();
    const myEpoch = this.epoch;
    this._batch = {
      running: true,
      paused: false,
      sectionId,
      done: 0,
      remaining: targets.length,
      total: targets.length,
      ok: 0,
    };
    this._emitBatchState();

    for (const item of targets) {
      await this._waitIfPaused(myEpoch);
      if (myEpoch !== this.epoch) {
        return { ...this._batch, cancelled: true };
      }
      // 若暂停期间用户在 3D 查看器中已自动生成该卡片封面，则跳过不重复生成
      if (skipReady && (item.thumb_degraded || item.thumb_ready)) {
        this._batch.done += 1;
        this._batch.remaining = Math.max(0, this._batch.total - this._batch.done);
        this._batch.ok += 1;
        this._emitBatchState();
        continue;
      }
      const ok = await this.refreshItem(item);
      if (myEpoch !== this.epoch) {
        return { ...this._batch, cancelled: true };
      }
      this._batch.done += 1;
      this._batch.remaining = Math.max(0, this._batch.total - this._batch.done);
      if (ok) this._batch.ok += 1;
      this._emitBatchState();
      if (this._batch.remaining > 0) {
        await new Promise(resolve => setTimeout(resolve, BATCH_POLITE_DELAY_MS));
      }
    }

    const summary = { ...this._batch, cancelled: false };
    this._batch = {
      running: false,
      paused: false,
      sectionId: '',
      done: 0,
      remaining: 0,
      total: 0,
      ok: 0,
    };
    this._emitBatchState();
    this._scheduleRendererDispose();
    return summary;
  }

  async _ensureRenderer(epoch) {
    this._cancelDisposeTimer();
    if (!this.renderer) {
      const { ThumbRenderer } = await import('./viewer.js');
      if (epoch !== this.epoch || this._paused) return null;
      this.renderer = new ThumbRenderer(320, 440);
    }
    return this.renderer;
  }

  _enqueueRender(task) {
    const p = this.renderChain.then(task, task);
    this.renderChain = p.catch(() => {});
    return p;
  }

  _drainExtractQueue() {
    if (this._paused) return;
    while (this.extractRunning < MAX_EXTRACT_CONCURRENCY && this.extractQueue.length > 0) {
      const entry = this.extractQueue.shift();
      this.extractRunning++;
      entry.run().finally(() => {
        this.extractRunning--;
        this._drainExtractQueue();
        this._scheduleRendererDispose();
      });
    }
  }

  // 首次做封面时，FBX 可能只有底色。补图由同一个后台队列执行，不占用前台模型锁。
  async _waitForMaterialMaps(item, preview, epoch) {
    if (preview.textures_complete || !preview.materials) return;
    const names = Object.values(preview.materials).flatMap(m => Object.values(m))
      .filter(v => typeof v === 'string' && v.endsWith('.png'));
    if (!names.length) return;
    const available = new Set(preview.textures?.map(t => t.name));
    if (names.every(name => available.has(name))) return;
    while (epoch === this.epoch) {
      await this._waitIfPaused(epoch);
      if (epoch !== this.epoch) return;
      const res = await api('model_textures', item.id, item.default_model_id);
      if (res.error) throw new Error(res.error);
      // 补图可能轮换令牌。仅当主文件相同才换掉待渲染的动作模型。
      if (res.url && assetName(res.url) === assetName(preview.url)) {
        preview.url = res.url;
        preview.textures = res.textures;
      } else if (res.textures?.length) {
        const maps = new Map(preview.textures.map(t => [t.name, t]));
        for (const tex of res.textures) if (!available.has(tex.name)) maps.set(tex.name, tex);
        preview.textures = Array.from(maps.values());
      }
      if (res.status) preview.status = res.status;
      if (res.diagnostics) preview.diagnostics = res.diagnostics;
      preview.degraded = res.degraded ?? preview.degraded;
      if (res.complete || !res.pending) return;
      await new Promise(resolve => setTimeout(resolve, 450));
    }
  }

  refreshItem(item, force = false) {
    if (!item || !item.default_model_id || this.activeIds.has(item.id)) {
      return Promise.resolve(false);
    }
    const myEpoch = this.epoch;
    this.activeIds.add(item.id);
    this.onCardState?.(item.id, 'loading', null);

    return new Promise(resolve => {
      this.extractQueue.push({
        id: item.id,
        resolve,
        run: async () => {
          try {
            await this._waitIfPaused(myEpoch);
            if (myEpoch !== this.epoch) {
              resolve(false);
              return;
            }
            // 新封面保存成功前保留旧图。
            let preview = null;
            if (item.idle_action_id) {
              try {
                preview = await api('preview', item.id, item.default_model_id, item.idle_action_id, false, force, true);
              } catch {
                preview = null;
              }
            }
            if (myEpoch !== this.epoch) {
              resolve(false);
              return;
            }
            if (!preview?.url) {
              preview = await api('preview', item.id, item.default_model_id, null, false, force, true);
            }
            await this._waitIfPaused(myEpoch);
            if (myEpoch !== this.epoch || !preview?.url) {
              if (myEpoch === this.epoch) this.onCardState?.(item.id, 'idle', null);
              resolve(false);
              return;
            }

            const shaderMode = state.config?.default_shader || 'textured';
            if (shaderMode === 'toon') await this._waitForMaterialMaps(item, preview, myEpoch);
            if (myEpoch !== this.epoch) {
              resolve(false);
              return;
            }
            const renderRes = await this._enqueueRender(async () => {
              while (myEpoch === this.epoch) {
                await this._waitIfPaused(myEpoch);
                if (myEpoch !== this.epoch) return null;
                const version = this._pauseVersion;
                const renderer = await this._ensureRenderer(myEpoch);
                if (myEpoch !== this.epoch) return null;
                if (this._paused || version !== this._pauseVersion) continue;
                try {
                  const result = await renderer.renderSidePortrait(preview, shaderMode, {
                    adapterId: state.config?.adapter,
                  });
                  if (version === this._pauseVersion) return result;
                } catch (error) {
                  if (version === this._pauseVersion) throw error;
                }
              }
              return null;
            });

            if (myEpoch !== this.epoch || !renderRes?.dataUrl) {
              if (myEpoch === this.epoch) this.onCardState?.(item.id, 'idle', null);
              resolve(false);
              return;
            }

            const degraded = degradedPreview(preview);
            const hasTextures = !degraded && Boolean(preview.has_textures || renderRes.hasMappedTexture);
            const saved = await api('save_thumb', item.id, renderRes.dataUrl, hasTextures, degraded, preview.thumb_context);
            if (myEpoch === this.epoch && saved?.url) {
              item.thumb_url = saved.url;
              item.thumb_ready = Boolean(saved.ready);
              item.thumb_degraded = Boolean(saved.degraded);
              item.thumb_stale = Boolean(saved.stale);
              item.thumb_has_textures = Boolean(saved.has_textures);
              this.onCardState?.(item.id, 'done', item);
              resolve(true);
              return;
            }
            if (myEpoch === this.epoch) this.onCardState?.(item.id, 'idle', null);
            resolve(false);
          } catch {
            if (myEpoch === this.epoch) this.onCardState?.(item.id, 'error', null);
            resolve(false);
          } finally {
            if (myEpoch === this.epoch) this.activeIds.delete(item.id);
          }
        },
      });
      this._drainExtractQueue();
    });
  }
}

export const thumbRefresher = new ParallelThumbRefresher();
