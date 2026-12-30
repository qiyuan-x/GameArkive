import { isHelperMesh } from '../../preview_materials.mjs';

const HELPER = /hairshadow|shadowmask|outline|collider|hitbox|(?:^|_)(?:fx|eff)(?:_|$)|(?:^|_)effect$|projection|^(?:mat_)?face_?mask(?:_\d+)?$/i;
const ROOT = /^Root_M(?:_Mirror)?$/i;
const ATTACHMENT = /^(?:Weapon\w*|Truncheon|Prop|Wpn|Gun|Sword|Bow|Staff|Lance|Scythe|Shield)(?:_|\d|$)/i;

export function classifyPart(mesh, material, shader = '') {
  const name = material || mesh || '';
  if (/eyeshadow/i.test(name + shader) || /eyeshadow/i.test(mesh)) return 'eyeShadow';
  if (/eyespecular/i.test(name + shader)) return 'eyeSpecular';
  if (/characterface$/i.test(shader)) return 'face';
  if (/characterhair$/i.test(shader)) return 'hair';
  if (/eye|iris|pupil|lash|brow/i.test(name)) return 'eye';
  if (/face|mouth|tooth|teeth|blush/i.test(name + ' ' + mesh)) return 'face';
  if (/hair|bangs|braid|ponytail/i.test(name + ' ' + mesh)) return 'hair';
  if (/weapon|sword|metal|gemstone|armor/i.test(name)) return 'metal';
  return 'body';
}

export function isHelper(node, materials) {
  if (!isHelperMesh(node, HELPER)) return false;
  const list = Array.isArray(node.material) ? node.material : [node.material];
  return !list.some(m => classifyPart(node.name, m?.name, materials?.[m?.name]?.shader) === 'eyeShadow');
}

export const rig = {
  isHelper, classifyPart,
  checkRest: true,
  motionRoots: ['Main'],
  isRoot: name => name === 'Main' || ROOT.test(name),
  isAttachmentBone: name => ATTACHMENT.test(name),
  rigOf(node) {
    for (let n = node; n; n = n.parent) if (ROOT.test(n.name)) return n.name;
    return '';
  },
  drivenRigs(clip) {
    const rigs = new Set();
    for (const { name } of clip?.tracks || []) {
      const match = /^(?:Root|Spine\d*|Chest|Neck|Head)_M(_Mirror)?\.(?:position|quaternion)$/i.exec(name);
      if (match) rigs.add('Root_M' + (match[1] || ''));
    }
    return rigs;
  },
  findHead(model, key) {
    return model.getObjectByName(key === 'Root_M_Mirror' ? 'Head_M_Mirror' : 'Head_M');
  },
  findEyes(model, key, head = this.findHead(model, key)) {
    const left = head?.getObjectByName('eye_L');
    const right = head?.getObjectByName('eye_R');
    return left && right ? { left, right } : null;
  },
  isParked(root, height, scratch) {
    // 只判断骨盆直属挂点；腰间、手持和独立武器模型不按站位隐藏。
    if (!ROOT.test(root.parent?.name)) return false;
    const p = root.getWorldPosition(scratch);
    const group = root.parent.parent;
    if (group) {
      const e = group.matrixWorld.elements;
      p.x -= e[12]; p.y -= e[13]; p.z -= e[14];
    }
    if (p.y < height * 0.075) return true;
    // 杖的备用姿势沿角色中线竖放，根在胸前而非地面。
    return /^Truncheon_/i.test(root.name) && Math.hypot(p.x, p.z) < height * 0.025
      && p.y > height * 0.55 && p.y < height * 0.85;
  },
};
