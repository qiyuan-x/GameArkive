import * as THREE from 'three';
import { FBXLoader } from 'three/addons/loaders/FBXLoader.js';
import { defaultRig, applyRigVisibility, overlayTracks } from './rig_binding.mjs';
import { decodeMotion } from './preview_motion.mjs';
import { rendererFor } from './games/renderers.mjs';
import {
  EMPTY_IMAGE, releaseObject, findPrimaryRootBone, createSafeLoadingManager,
} from './viewer_scene.js';

/**
 * Unity 的 SkinnedMeshRenderer 会将负值 BlendShape 权重钳位为 0（用于成对反向通道，如 Mth_L_In=+63 / Mth_L_Out=-63）；
 * Three.js FBXLoader 默认不钳位负值，会导致反向通道叠加变形、五官挤成一团。此处还原 Unity 语义将权重限制在 [0, 1]。
 */
export function sanitizeMorphTracks(clip) {
  if (!clip?.tracks?.length) return clip;
  for (const track of clip.tracks) {
    if (!track?.name?.includes('.morphTargetInfluences[') || !track.values) continue;
    const vals = track.values;
    for (let i = 0; i < vals.length; i++) {
      if (vals[i] < 0) vals[i] = 0;
      else if (vals[i] > 1) vals[i] = 1;
    }
  }
  return clip;
}

function isAncestorNode(candidate, descendant) {
  let cur = descendant;
  while (cur) {
    if (cur === candidate) return true;
    cur = cur.parent;
  }
  return false;
}

export class ViewerMotion {
  setLockInPlace(locked) {
    this.lockInPlace = Boolean(locked);
    if (!this.lockInPlace) {
      this.inPlaceGroup.position.set(0, 0, 0);
      this.inPlaceGroup.updateMatrixWorld(true);
    } else if (this.mode === 'motion') {
      this._applyInPlaceLock();
    }
    this.draw();
  }

  _captureRestPose() {
    this.restPoseNodes = [];
    this.restPoseMorphs = [];
    if (!this.model) return;
    this.model.traverse(node => {
      this.restPoseNodes.push({
        node,
        position: node.position.clone(),
        quaternion: node.quaternion.clone(),
        scale: node.scale.clone(),
      });
      if (node.isMesh && node.morphTargetInfluences?.length) {
        this.restPoseMorphs.push({
          influences: node.morphTargetInfluences,
          values: node.morphTargetInfluences.slice(),
        });
      }
    });
  }

  _restoreRestPose() {
    for (const rec of this.restPoseNodes) {
      rec.node.position.copy(rec.position);
      rec.node.quaternion.copy(rec.quaternion);
      rec.node.scale.copy(rec.scale);
    }
    for (const m of this.restPoseMorphs) {
      for (let i = 0; i < m.values.length; i++) {
        m.influences[i] = m.values[i];
      }
    }
    if (this.model) this.model.updateMatrixWorld(true);
  }

  _syncClipRigs(clip) {
    this.activeClipTrackRoots = (rendererFor(this.adapterId).rig || defaultRig).drivenRigs(clip);
    if (this.rigHeads.size > 1) {
      const primary = this.collections.find(c => c.bipName && this.activeClipTrackRoots.has(c.bipName));
      this.rootBone = primary?.rigGroup?.children[0] || findPrimaryRootBone(this.model, rendererFor(this.adapterId));
      this.rootOffsetGroup = this.rootBone?.parent?.userData?.isRigOffsetGroup ? this.rootBone.parent : null;
    }
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
  }

  getCompanionActors(nextClip = false) {
    if (!this.collections || this.collections.length < 2) return [];
    const out = [];
    for (const col of this.collections) {
      if (!col.actorCode || !col.bipName) continue;
      if (!nextClip && this.companionActions.has(col.bipName)) continue;
      const driven = this.activeClipTrackRoots.has(col.bipName);
      const expressions = nextClip || (this._uiCam.inUpgradeView && driven);
      if (!expressions && (driven || !this.meshItems.some(m => m.ownerRig === col.bipName && m.manualVisibility))) continue;
      out.push({ actorCode: col.actorCode, bipName: col.bipName });
    }
    return out;
  }

  async _loadMotion(url, isCurrent) {
    if (!url) return null;
    const cached = this.motionCache.get(url);
    if (cached) {
      this.motionCache.delete(url);
      this.motionCache.set(url, cached);
      return cached;
    }
    const bytes = await new THREE.FileLoader(createSafeLoadingManager()).setResponseType('arraybuffer').loadAsync(url);
    if (!isCurrent()) return null;
    let clip;
    if (url.endsWith('.motion')) {
      clip = decodeMotion(bytes, this.model);
    } else {
      // 本地样例仍然使用 FBX。
      const manager = new THREE.LoadingManager().setURLModifier(() => EMPTY_IMAGE);
      const obj = new FBXLoader(manager).parse(bytes, '');
      clip = sanitizeMorphTracks(obj.animations?.find(x => x.duration > 0 && x.tracks?.length));
      releaseObject(obj);
    }
    if (!clip || clip.duration <= 0) return null;
    // 常规动作、转场和展示循环均按当前模型复用，换模型时 clear() 统一释放。
    if (this.motionCache.size >= 16) this.motionCache.delete(this.motionCache.keys().next().value);
    this.motionCache.set(url, clip);
    return clip;
  }

  // 所有叠加动作共用一套骨架归属和轨道冲突规则。
  _bindOverlay(key, clip) {
    if (!clip || this.companionActions.has(key)) return false;
    const driven = this.activeClipTrackRoots.has(key);
    if (driven && !this._uiCam.inUpgradeView) return false;
    const occupied = new Set(this.action.getClip().tracks.map(t => t.name));
    for (const action of this.companionActions.values()) {
      for (const track of action.getClip().tracks) occupied.add(track.name);
    }
    // 主动作可能只驱动同行者骨骼。此时仅补同一骨架缺失的表情，不重复绑定姿态。
    const tracks = overlayTracks(clip, key, this.rigBindings, occupied, driven, rendererFor(this.adapterId).rig);
    if (!tracks.length) return false;
    const overlay = new THREE.AnimationClip(`overlay_${key}`, clip.duration, tracks);
    this.companionActions.set(key, this.mixer.clipAction(overlay).play());
    return true;
  }

  async applyCompanionAnimation(animFbxUrl, layerKey, isCurrent = () => true) {
    if (!this.model || !this.mixer) return false;
    const main = this.action;
    const current = () => main === this.action && isCurrent();
    const clip = await this._loadMotion(animFbxUrl, current);
    if (!current() || !this._bindOverlay(layerKey, clip)) return false;
    this.mixer.setTime(this.time);
    this._applyInPlaceLock();
    this._syncStowedMeshes();
    this.draw();
    return true;
  }

  _activateClipDirect(clip, companionClips = []) {
    if (!this.model || !clip) return;
    // 同一模型共用混合器。先绑定新动作再释放旧动作，保留两者共用的骨骼和表情绑定。
    const previous = [this.action, ...this.companionActions.values()];
    this.mixer?.stopAllAction();
    this.companionActions.clear();
    // 新模型初次加载已处于静姿；换动作时先还原上一次驱动的局部变换。
    if (this.action) this._restoreRestPose();
    this._syncClipRigs(clip);
    this.inPlaceGroup.position.set(0, 0, 0);
    this.duration = clip.duration;
    this.time = 0;
    this.previous = null;
    this.mode = 'motion';
    this.mixer ??= new THREE.AnimationMixer(this.model);
    this.action = this.mixer.clipAction(clip);
    this.action.play();
    this._configureInPlaceForClip(clip);
    for (const layer of companionClips) this._bindOverlay(layer.key, layer.clip);
    for (const old of previous) {
      if (old && old !== this.action) this.mixer.uncacheAction(old.getClip());
    }
    this.mixer.setTime(0);
    this._applyInPlaceLock();
    this.model.updateMatrixWorld(true);
    this._syncStowedMeshes();
    this.playing = true;
  }

  async applyAnimation(animFbxUrl, isCurrent = () => true) {
    if (!this.model) return false;
    const version = this.serial;
    const current = () => version === this.serial && isCurrent();
    const clip = await this._loadMotion(animFbxUrl, current);
    if (!current()) return false;
    if (!clip) {
      throw new Error('所选动作没有可用骨骼轨道。');
    }

    this._singleShotNext = null;
    if (this._uiCam.inUpgradeView) {
      this.exitShowcaseCamera(false);
    }
    this._activateClipDirect(clip);
    this.draw();
    this.report();
    return true;
  }

  /**
   * 独立养成展示台状态切换：先播放一次过渡动作（若有）并推拉镜头至目标机位，结束时无缝接入目标循环待机。
   */
  async playShowcaseSequence({
    transUrl = '',
    loopUrl = '',
    companionTransUrls = [],
    companionLoopUrls = [],
    fromTab = '',
    toTab = 'detail',
    camera = null,
    immediate = false,
    isCurrent = () => true,
    onLoopStart = null,
  } = {}) {
    if (!this.model || !loopUrl) return false;
    const version = this.serial;
    const current = () => version === this.serial && isCurrent();
    const loadClip = url => this._loadMotion(url, current);
    const loadCompanionList = list => Promise.all(
      (list || []).filter(item => item?.url && item?.key).map(async item => ({
        key: item.key,
        clip: await loadClip(item.url).catch(() => null),
      })),
    );

    const needTrans = Boolean(transUrl && transUrl !== loopUrl);
    const [transClip, loopClip, compTrans, compLoop] = await Promise.all([
      needTrans ? loadClip(transUrl).catch(() => null) : null,
      loadClip(loopUrl),
      needTrans ? loadCompanionList(companionTransUrls) : Promise.resolve([]),
      loadCompanionList(companionLoopUrls),
    ]);
    if (!current()) return false;
    if (!loopClip) throw new Error('所选展示动作没有可用骨骼轨道。');

    const cam = this._uiCam;
    const previous = cam.inUpgradeView && cam.to === fromTab ? this._cameraPose() : null;
    if (!cam.inUpgradeView) this.resetMeshesVisibility();
    cam.inUpgradeView = true;
    cam.profile = camera;
    // 先采样目标循环首帧，避免转场中退场的骨架把机位带到地面以下。
    this._activateClipDirect(loopClip, compLoop);
    const end = this._computeUpgradeCamPose(toTab);
    let start = null;
    if (transClip) {
      this._activateClipDirect(transClip, compTrans);
      if (!immediate && toTab !== 'select') start = previous || this._computeUpgradeCamPose(fromTab);
    }
    this._singleShotNext = transClip ? { clip: loopClip, companionClips: compLoop, toTab, onLoopStart } : null;
    this._startShowcaseCamera(toTab, start, end);

    this.draw();
    this.report();
    return { transitioning: Boolean(transClip) };
  }

  /**
   * 精确分析当前动画的真实世界空间水平位移：
   * 1. 先在 Rest Pose 下记录主蒙皮根骨的世界水平中心，避免首帧自带位移的动作跳位；
   * 2. 仅当 Root / Bone_Root 是当前主蒙皮根骨的真实祖先时才检查，避免误锁并列无蒙皮兄弟 Root；
   * 3. 通过 AnimationMixer 在整段动画均匀采样 20 帧直接评估世界 (X, Z) 跨度与首帧偏移。
   */
  _configureInPlaceForClip(clip) {
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    // 展示动作使用统一的舞台坐标，锁定离场角色的位移会拖走整组。
    if (this._uiCam.inUpgradeView || !this.model || !clip?.tracks?.length || !this.mixer) return;

    const restCoords = new Map();
    const candidates = [];
    for (const rootName of (rendererFor(this.adapterId).rig || defaultRig).motionRoots) {
      const node = this.model.getObjectByName(rootName);
      if (node && (!this.rootBone || isAncestorNode(node, this.rootBone))) {
        candidates.push(node);
      }
    }
    if (this.rootBone) candidates.push(this.rootBone);

    // 启动混合器前已经恢复了静姿，不要在采样后覆盖恒定轨道。
    const pos = new THREE.Vector3();
    for (const node of candidates) {
      node.getWorldPosition(pos);
      const userOff = node === this.rootBone
        ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
        : null;
      restCoords.set(node, {
        x: pos.x - (userOff ? userOff.x : 0),
        z: pos.z - (userOff ? userOff.z : 0),
      });
    }

    const duration = Math.max(0.001, Number(clip.duration) || 0.001);
    const sampleCount = 20;
    const stats = new Map(candidates.map(node => [node, {
      minX: Infinity, maxX: -Infinity, minZ: Infinity, maxZ: -Infinity, firstOffset: 0,
    }]));

    for (let i = 0; i <= sampleCount; i++) {
      const t = (duration * i) / sampleCount;
      this.mixer.setTime(t);
      this.model.updateMatrixWorld(true);
      for (const node of candidates) {
        node.getWorldPosition(pos);
        const userOff = node === this.rootBone
          ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
          : null;
        const wx = pos.x - (userOff ? userOff.x : 0);
        const wz = pos.z - (userOff ? userOff.z : 0);
        const st = stats.get(node);
        if (wx < st.minX) st.minX = wx;
        if (wx > st.maxX) st.maxX = wx;
        if (wz < st.minZ) st.minZ = wz;
        if (wz > st.maxZ) st.maxZ = wz;
        if (i === 0) {
          const rest = restCoords.get(node);
          st.firstOffset = Math.hypot(wx - rest.x, wz - rest.z);
        }
      }
    }

    // 优先检查作为主骨骼祖先的 Root / Bone_Root（阈值 0.03m），再检查主蒙皮根骨（阈值 0.18m 跨度或 0.20m 首帧偏离）
    for (const node of candidates) {
      const st = stats.get(node);
      const worldSpanXZ = Math.hypot(st.maxX - st.minX, st.maxZ - st.minZ);
      const isAncestorRoot = node !== this.rootBone;
      const threshold = isAncestorRoot ? 0.03 : 0.18;
      if (worldSpanXZ > threshold || st.firstOffset > 0.20) {
        this.inPlaceRootNode = node;
        this.inPlaceActive = true;
        const rest = restCoords.get(node);
        this.rootRestXZ.set(rest.x, rest.z);
        break;
      }
    }

    this.mixer.setTime(0);
  }

  clearAnimation() {
    if (!this.model) return;
    this.mixer?.stopAllAction();
    this.mixer = null;
    this._singleShotNext = null;
    this.companionActions.clear();
    this.activeClipTrackRoots.clear();
    this.inPlaceRootNode = null;
    this.inPlaceActive = false;
    this.action = null;
    this.playing = false;
    this.time = 0;
    this.duration = 0;
    this.previous = null;
    this.mode = 'static';
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this._restoreRestPose();
    this.exitShowcaseCamera(false);
    this._syncClipRigs(null);
    this._syncStowedMeshes();
    this.draw();
    this.report();
  }

  _applyInPlaceLock() {
    if (!this.model || this.mode !== 'motion') return;
    if (!this.lockInPlace || !this.inPlaceActive || !this.inPlaceRootNode) {
      if (this.inPlaceGroup.position.lengthSq() > 1e-10) {
        this.inPlaceGroup.position.set(0, 0, 0);
        this.inPlaceGroup.updateMatrixWorld(true);
      }
      return;
    }
    this.inPlaceGroup.position.set(0, 0, 0);
    this.inPlaceGroup.updateMatrixWorld(true);
    this.inPlaceRootNode.getWorldPosition(this.tmpRootPos);
    const userOff = this.inPlaceRootNode === this.rootBone
      ? this.collections.find(c => c.rigGroup === this.rootOffsetGroup)?.userOffset
      : null;
    const animX = this.tmpRootPos.x - (userOff ? userOff.x : 0);
    const animZ = this.tmpRootPos.z - (userOff ? userOff.z : 0);
    this.inPlaceGroup.position.set(
      this.rootRestXZ.x - animX,
      0,
      this.rootRestXZ.y - animZ,
    );
    this.inPlaceGroup.updateMatrixWorld(true);
  }

  seek(value) {
    if (!this.mixer) return;
    this.time = Math.max(0, Math.min(Number(value), this.duration));
    this.mixer.setTime(this.time);
    this._applyInPlaceLock();
    this._syncStowedMeshes();
    this._updateUpgradeCamera(1 / 12);
    this.draw();
    this.report();
  }

  stepFrame(dir = 1) {
    if (!this.mixer || !this.duration) return;
    this.playing = false;
    const step = 1 / 60;
    const next = (this.time + dir * step + this.duration) % this.duration;
    this.seek(next);
  }

  setPlaying(flag) {
    if (!this.mixer) return;
    this.playing = Boolean(flag);
    this.requestRender();
    this.previous = null;
    this.report();
  }

  toggle() {
    this.setPlaying(!this.playing);
  }

  setSpeed(value) {
    this.speed = Number(value) || 1;
  }

  resetPose() {
    if (!this.mixer) return;
    this.playing = false;
    this.seek(0);
  }
}
