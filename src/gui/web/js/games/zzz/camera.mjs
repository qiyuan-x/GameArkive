import * as THREE from 'three';
import { frameScale, shotNumber } from '../../camera_math.mjs';

/**
 * 解析绝区零角色养成界面动画名称，返回目标视角页签与过渡信息。
 * 支持：Detail / Skill(_01/_02) / Equipment / CharSel / CharacterSelect / DtoS1 / S1toE / EtoD 等。
 */
export function parseZzzUpgradeCamera(clipName) {
  const raw = String(clipName || '').trim();
  if (!raw) return null;
  const aniIdx = raw.toLowerCase().indexOf('_ani_');
  const tail = (aniIdx >= 0 ? raw.slice(aniIdx + 5) : raw).toLowerCase().replace(/^p1_/, '');
  if (!tail.startsWith('ui_')) return null;

  const mapToken = tok => {
    if (tok === 'd') return 'detail';
    if (tok === 'e') return 'equip';
    if (tok === 's' || tok === 's1' || tok === 's01') return 'skill1';
    if (tok === 's2' || tok === 's02') return 'skill2';
    return null;
  };

  const trans = /^ui_([de]|s0?[12]?)to([de]|s0?[12]?)(?:_|$)/i.exec(tail);
  if (trans) {
    const from = mapToken(trans[1].toLowerCase());
    const to = mapToken(trans[2].toLowerCase());
    if (from && to) return { from, to, isTransition: true };
  }

  if (/^ui_(?:charsel|characterselect)(?:_|$)/i.test(tail)) {
    return { from: 'select', to: 'select', isTransition: false };
  }
  if (/^ui_detail(?:_|$)/i.test(tail)) {
    return { from: 'detail', to: 'detail', isTransition: false };
  }
  if (/^ui_equipmentl?(?:_|$)/i.test(tail)) {
    return { from: 'equip', to: 'equip', isTransition: false };
  }
  if (/^ui_skill0*2(?:_|$)|^ui_skill_0*2(?:_|$)/i.test(tail)) {
    return { from: 'skill2', to: 'skill2', isTransition: false };
  }
  if (/^ui_skilll?(?:0*1)?(?:_|$)|^ui_skill_0*1(?:_|$)/i.test(tail)) {
    return { from: 'skill1', to: 'skill1', isTransition: false };
  }
  return null;
}

const SHOWCASE_FRAMING = {
  select: { yaw: 0, pitch: 0, span: 1.05, drop: 0.32 },
  detail: { yaw: 12, pitch: 0, span: 0.75, drop: 0.145 },
  skill1: { pitch: -8, span: 0.56, drop: 0.10 },
  equip: { pitch: 10, span: 0.47, drop: 0.07 },
  skill2: { pitch: -8, span: 0.56, drop: 0.10 },
};

export function showcasePose(viewer, tab) {
  const h = Math.max(0.5, viewer.modelHeight);
  const { defaultDist, defaultCenter, baseFov } = viewer._uiCam;
  if (tab === 'default') {
    const offset = new THREE.Vector3(0, defaultDist * 0.04, defaultDist);
    return { position: defaultCenter.clone().add(offset), target: defaultCenter, fov: baseFov };
  }
  // 按可见骨架取景，不能用首个名为 Head 的节点，也不能将离场骨架算进包围盒。
  const heads = new THREE.Box3();
  const facing = new THREE.Vector3();
  for (const [key, head] of viewer.rigHeads) {
    if (!viewer.meshItems.some(m => m.ownerRig === key && m.node.visible && !m.weaponRoots?.length)) continue;
    heads.expandByPoint(head.getWorldPosition(viewer.tmpRootPos));
    const eyes = viewer.eyePairs.get(key);
    if (eyes) {
      const across = eyes.left.getWorldPosition(new THREE.Vector3()).sub(eyes.right.getWorldPosition(viewer.tmpRootPos));
      facing.x -= across.z;
      facing.z += across.x;
    }
  }
  const target = heads.isEmpty() ? defaultCenter.clone() : heads.getCenter(new THREE.Vector3());
  const size = heads.getSize(new THREE.Vector3());
  const preset = SHOWCASE_FRAMING[tab] || SHOWCASE_FRAMING.detail;
  const spec = viewer._uiCam.profile?.[tab] || {};
  const front = facing.lengthSq() > 1e-5 ? THREE.MathUtils.radToDeg(Math.atan2(facing.x, facing.z)) : 0;
  const yaw = THREE.MathUtils.degToRad(shotNumber(spec.yaw, preset.yaw ?? front, -360, 360));
  const pitch = THREE.MathUtils.degToRad(shotNumber(spec.pitch, preset.pitch, -80, 80));
  const roll = THREE.MathUtils.degToRad(shotNumber(spec.roll, 0, -90, 90));
  const shift = shotNumber(spec.shift, 0, -1, 1) * h;
  if (!heads.isEmpty()) target.y -= shotNumber(spec.drop, preset.drop, -0.5, 1) * h;
  target.x += shift * Math.cos(yaw);
  target.z -= shift * Math.sin(yaw);
  const height = shotNumber(spec.span, preset.span, 0.15, 3) * h;
  const span = Math.max(height, size.y + h * 0.16, Math.hypot(size.x, size.z) + h * 0.12);
  const fov = shotNumber(spec.fov, baseFov, 12, 65);
  const distance = frameScale(viewer.camera.aspect) * span / (2 * Math.tan(THREE.MathUtils.degToRad(fov / 2)));
  const offset = new THREE.Vector3().setFromSphericalCoords(distance, Math.PI / 2 - pitch, yaw);
  return { position: target.clone().add(offset), target, fov, roll };
}
