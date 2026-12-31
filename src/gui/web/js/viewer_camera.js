import * as THREE from 'three';
import { frameScale, shotNumber } from './camera_math.mjs';
import { defaultRig, applyRigVisibility } from './rig_binding.mjs';
import { rendererFor } from './games/renderers.mjs';

// 没有单独配置的新角色，按可见头部的中心和朝向取景。长度单位为模型高度，角度为度。
// 只插值相机，不重新采样运动中的头和眼睛。按动作时间计算，暂停和拖动时结果相同。
function orbitShot(start, end, t) {
  const a = new THREE.Spherical().setFromVector3(start.position.clone().sub(start.target));
  const b = new THREE.Spherical().setFromVector3(end.position.clone().sub(end.target));
  const turn = Math.atan2(Math.sin(b.theta - a.theta), Math.cos(b.theta - a.theta));
  const target = start.target.clone().lerp(end.target, t);
  const position = new THREE.Vector3().setFromSphericalCoords(
    THREE.MathUtils.lerp(a.radius, b.radius, t), THREE.MathUtils.lerp(a.phi, b.phi, t), a.theta + turn * t,
  ).add(target);
  return {
    target, position, fov: THREE.MathUtils.lerp(start.fov, end.fov, t),
    roll: THREE.MathUtils.lerp(start.roll || 0, end.roll || 0, t),
  };
}

export function computeBodyBounds(model, neutral = false) {
  model.updateMatrixWorld(true);
  const visibleMeshes = [];
  model.traverse(node => {
    if (node.isMesh && !node.userData?.isOutline && node.geometry && node.visible) {
      visibleMeshes.push(node);
    }
  });
  const preferred = neutral ? visibleMeshes : visibleMeshes.filter(node => /(?:^|[ _])(?:body|face|hair|head)(?:[ _0-9]|$)|^body/i.test(node.name));
  const bodyOnly = neutral ? [] : visibleMeshes.filter(node => !/(?:weapon|floater|cannon|sticker|^fx|^eff_|wing)/i.test(node.name));
  const targetList = preferred.length ? preferred : (bodyOnly.length ? bodyOnly : visibleMeshes);

  const box = new THREE.Box3();
  for (const item of targetList) box.expandByObject(item, Boolean(item.isSkinnedMesh));
  if (box.isEmpty() || !Number.isFinite(box.min.x + box.max.x)) {
    box.setFromCenterAndSize(new THREE.Vector3(0, 1, 0), new THREE.Vector3(1, 2, 1));
  }
  return { box, count: visibleMeshes.length };
}

function computeFaceTarget(model, bodyBox, heads, strategy = defaultRig) {
  model.updateMatrixWorld(true);
  const faceMeshes = [];
  model.traverse(node => {
    if (!node.isMesh || node.userData?.isOutline || !node.visible || !node.geometry) return;
    const n = (node.name || '').toLowerCase();
    if (/(?:face)(?:$|_|[0-9])/.test(n) && !/(?:shadow|lod|weapon|proxy)/.test(n)) {
      faceMeshes.push(node);
    }
  });

  if (faceMeshes.length) {
    const fbox = new THREE.Box3();
    for (const m of faceMeshes) fbox.expandByObject(m, Boolean(m.isSkinnedMesh));
    if (!fbox.isEmpty() && Number.isFinite(fbox.min.y + fbox.max.y)) {
      const center = fbox.getCenter(new THREE.Vector3());
      const size = fbox.getSize(new THREE.Vector3());
      const span = Math.max(size.y, size.x, 0.16);
      return { center, dist: Math.max(span * 2.55, 0.36) };
    }
  }

  const headBone = strategy.findAnyHead?.(model) || heads.values().next().value;
  if (headBone) {
    const pos = new THREE.Vector3();
    headBone.getWorldPosition(pos);
    const bodyHeight = bodyBox.getSize(new THREE.Vector3()).y || 1.6;
    pos.y += bodyHeight * 0.035;
    return { center: pos, dist: Math.max(bodyHeight * 0.32, 0.38) };
  }

  const bCenter = bodyBox.getCenter(new THREE.Vector3());
  const bSize = bodyBox.getSize(new THREE.Vector3());
  return {
    center: new THREE.Vector3(bCenter.x, bodyBox.min.y + bSize.y * 0.84, bCenter.z),
    dist: Math.max(bSize.y * 0.36, 0.38),
  };
}

/**
 * 计算完整全身构图：默认采用 3/4 微侧面视角（约 28° 偏角），展示更自然的站姿轮廓。
 */
export function computePortraitShot(model, aspect, angleMode = 'side34', neutral = false) {
  const { box } = computeBodyBounds(model, neutral);
  const center = box.getCenter(new THREE.Vector3());
  const size = box.getSize(new THREE.Vector3());
  const fovRad = THREE.MathUtils.degToRad(28);

  const target = center.clone();
  const frameHeight = Math.max(size.y, 0.25) * 1.15;
  const frameWidth = Math.max(size.x, size.z, 0.25) * 1.24;

  const distByH = (frameHeight * 0.5) / Math.tan(fovRad * 0.5);
  const distByW = (frameWidth * 0.5) / (Math.tan(fovRad * 0.5) * Math.max(aspect, 0.5));
  const dist = Math.max(distByH, distByW, size.z * 1.25, 0.4);

  // 封面摄像机位于角色左侧 3/4 视角
  const yaw = angleMode === 'front' ? 0 : THREE.MathUtils.degToRad(-28);
  return {
    target,
    position: new THREE.Vector3(
      target.x + Math.sin(yaw) * dist,
      target.y + size.y * 0.02,
      target.z + Math.cos(yaw) * dist,
    ),
    near: Math.max(0.005, dist * 0.01),
    far: Math.max(500, dist * 30),
  };
}

export class ViewerCamera {
  focusSelection() {
    if (!this.model) return;
    this.model.updateMatrixWorld(true);
    let box = new THREE.Box3();
    const tmpBox = new THREE.Box3();

    if (this.selectedMove) {
      if (this.selectedMove.moveMode === 'rig' && this.selectedMove.rigGroup) {
        const bipRoot = this.selectedMove.rigGroup.children[0] || this.selectedMove.rigGroup;
        const pos = new THREE.Vector3();
        bipRoot.traverse(n => {
          n.getWorldPosition(pos);
          if (Number.isFinite(pos.x) && Number.isFinite(pos.y) && Number.isFinite(pos.z)) {
            box.expandByPoint(pos);
          }
        });
      }
      if (box.isEmpty()) {
        for (const idx of this.selectedMove.indices || []) {
          const item = this.meshItems[idx];
          if (!item?.node?.geometry) continue;
          if (!item.node.geometry.boundingBox) item.node.geometry.computeBoundingBox();
          if (!item.node.geometry.boundingBox) continue;
          tmpBox.copy(item.node.geometry.boundingBox).applyMatrix4(item.node.matrixWorld);
          if (!tmpBox.isEmpty()) box.union(tmpBox);
        }
      }
    }

    if (box.isEmpty()) {
      box = computeBodyBounds(this.model, this.asset?.profile.native).box;
    }
    if (box.isEmpty()) return;

    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const radius = Math.max(0.18, size.length() * 0.5);
    const fovRad = THREE.MathUtils.degToRad(this.camera.fov);
    const dist = Math.max(0.35, (radius / Math.sin(fovRad * 0.5)) * 0.92);

    const viewDir = new THREE.Vector3().subVectors(this.camera.position, this.controls.target);
    if (viewDir.lengthSq() < 1e-6) viewDir.set(0, 0.04, 1);
    viewDir.normalize();

    this.controls.target.copy(center);
    this.camera.position.copy(center).addScaledVector(viewDir, dist);
    this.controls.update();
    this.draw();
  }

  exitShowcaseCamera(immediate = false) {
    this._singleShotNext = null;
    if (!this._uiCam) return;
    const needReset = this._uiCam.inUpgradeView && !this._uiCam.userOverride;
    this._uiCam.inUpgradeView = false;
    this._uiCam.userOverride = false;
    this._uiCam.isTransition = false;
    this._uiCam.startPose = null;
    this._uiCam.endPose = null;
    this._uiCam.profile = null;
    this._uiCam.roll = 0;
    if (needReset) {
      this._uiCam.mode = 'reset';
      this._uiCam.active = !immediate;
      this.requestRender();
      if (immediate) this.setCameraPreset('front');
    } else {
      this._uiCam.active = false;
    }
  }

  setCameraPreset(preset = 'front') {
    if (!this.model) return;
    if (this._uiCam) {
      this._uiCam.active = false;
      this._uiCam.inUpgradeView = false;
      this._uiCam.userOverride = false;
    }
    this.resize();
    const { box } = computeBodyBounds(this.model, this.asset?.profile.native);
    const center = box.getCenter(new THREE.Vector3());
    const size = box.getSize(new THREE.Vector3());
    const baseDist = Math.max(size.y, size.x / Math.max(0.4, this.camera.aspect), size.z) * 2.42;
    if (this._uiCam) {
      this._uiCam.defaultDist = baseDist;
      this._uiCam.defaultCenter.copy(center);
    }

    let target = center.clone();
    let offset = new THREE.Vector3(0, baseDist * 0.04, baseDist);

    if (preset === 'left') {
      offset = new THREE.Vector3(-baseDist, baseDist * 0.04, 0);
    } else if (preset === 'right' || preset === 'side') {
      offset = new THREE.Vector3(baseDist, baseDist * 0.04, 0);
    } else if (preset === 'back') {
      offset = new THREE.Vector3(0, baseDist * 0.04, -baseDist);
    } else if (preset === 'top') {
      offset = new THREE.Vector3(0, baseDist * 1.05, baseDist * 0.08);
    } else if (preset === 'bottom') {
      offset = new THREE.Vector3(0, -baseDist * 1.05, baseDist * 0.08);
    } else if (preset === 'face' && !this.asset?.profile.native) {
      const face = computeFaceTarget(this.model, box, this.rigHeads, rendererFor(this.adapterId).rig);
      target = face.center;
      offset = new THREE.Vector3(0, face.dist * 0.02, face.dist);
    }

    if (Math.abs(this.camera.fov - 30) > 0.05) {
      this.camera.fov = 30;
    }
    this.controls.target.copy(target);
    this.camera.position.copy(target).add(offset);
    this.camera.near = Math.max(0.001, baseDist * 0.002);
    this.camera.far = Math.max(1000, baseDist * 50);
    this.camera.updateProjectionMatrix();
    this.controls.minDistance = Math.max(0.08, baseDist * 0.04);
    this.controls.maxDistance = baseDist * 10;
    if (this.floor) {
      this.floor.position.set(center.x, Math.min(0, box.min.y) - 0.015, center.z);
    }
    if (this.stageFloor) {
      this.stageFloor.position.set(center.x, Math.min(0, box.min.y) - 0.015, center.z);
      rendererFor(this.adapterId).placeFloor?.(this.stageFloor, box, this.model);
    }
    this.controls.update();
    this.draw();
  }

  _cameraPose() {
    return { position: this.camera.position.clone(), target: this.controls.target.clone(), fov: this.camera.fov, roll: this._uiCam.roll || 0 };
  }

  captureView() {
    return {
      ...this._cameraPose(), playing: this.playing, time: this.time,
      transforms: this.hasMovedMeshes() ? this._captureAllTransformsSnapshot() : null,
      collections: new Map(this.collections.map(c => [c.id, c.enabled])),
      layers: this.meshItems.map(item => item.manualVisibility),
    };
  }

  restoreView(view) {
    if (!view || !this.model) return;
    this._uiCam.active = false;
    this._uiCam.inUpgradeView = false;
    for (const col of this.collections) col.enabled = view.collections.get(col.id);
    for (const item of this.meshItems) item.manualVisibility = view.layers[item.index];
    applyRigVisibility(this.meshItems, this.collections, this.activeClipTrackRoots);
    this._syncOutlineVisibility();
    this._restoreAllTransformsSnapshot(view.transforms);
    this.setPlaying(view.playing);
    this.seek(view.time);
    this.controls.target.copy(view.target);
    this.camera.position.copy(view.position);
    this.camera.fov = view.fov;
    this.camera.updateProjectionMatrix();
    this.draw();
  }

  _startShowcaseCamera(tab, startPose = null, endPose = this._computeUpgradeCamPose(tab)) {
    Object.assign(this._uiCam, {
      mode: 'preset', inUpgradeView: true, active: true, userOverride: false,
      to: tab, isTransition: Boolean(startPose), startPose, endPose,
      scale: frameScale(this.camera.aspect),
      seconds: shotNumber(this._uiCam.profile?.[tab]?.seconds, 0.8, 0.05, 5),
    });
    this._updateUpgradeCamera(Infinity);
  }

  _computeUpgradeCamPose(tab) {
    return rendererFor(this.adapterId).showcasePose?.(this, tab) ?? this._cameraPose();
  }

  _cameraMoving() {
    // 展示预设会保持 active；其镜头进度由动作时间驱动，暂停时无需空转。
    return this._uiCam?.active && !this._uiCam.userOverride && this._uiCam.mode === 'reset';
  }

  _updateUpgradeCamera(delta) {
    const camState = this._uiCam;
    if (!camState?.active || camState.userOverride || !this.model) return;
    let desired;
    if (camState.mode === 'reset') {
      desired = this._computeUpgradeCamPose('default');
    } else {
      const scale = frameScale(this.camera.aspect);
      if (camState.scale !== scale) {
        for (const pose of [camState.startPose, camState.endPose]) {
          if (pose) pose.position.sub(pose.target).multiplyScalar(scale / camState.scale).add(pose.target);
        }
        camState.scale = scale;
      }
      desired = camState.endPose;
      if (camState.isTransition && this.duration > 0) {
        const t = THREE.MathUtils.smoothstep(this.time, 0, Math.min(this.duration, camState.seconds));
        if (t < 1) desired = orbitShot(camState.startPose, desired, t);
      }
    }
    camState.roll = desired.roll || 0;
    const alpha = camState.mode === 'reset' ? 1 - Math.exp(-Math.max(0.001, delta) * 7.5) : 1;
    this.controls.target.lerp(desired.target, alpha);
    this.camera.position.lerp(desired.position, alpha);
    if (Math.abs(this.camera.fov - desired.fov) > 0.02) {
      this.camera.fov = THREE.MathUtils.lerp(this.camera.fov, desired.fov, alpha);
      this.camera.updateProjectionMatrix();
    }
    if (
      camState.mode === 'reset'
      && this.camera.position.distanceTo(desired.position) < 0.004
      && this.controls.target.distanceTo(desired.target) < 0.004
      && Math.abs(this.camera.fov - desired.fov) < 0.05
    ) {
      this.controls.target.copy(desired.target);
      this.camera.position.copy(desired.position);
      this.camera.fov = desired.fov;
      this.camera.updateProjectionMatrix();
      camState.active = false;
    }
  }
}
