// 关节和道具控制器不一定带 Bip 前缀，沿骨骼树找所属骨架。
export function rigOf(node) {
  for (let n = node; n; n = n.parent) {
    const name = /^(Bip\d+)(?:$|[ _])/i.exec(n.name || '');
    if (name) return name[1];
  }
  return '';
}

export function meshRig(node, strategy = defaultRig) {
  const { rigOf } = strategy;
  const bones = node.skeleton?.bones;
  if (!bones?.length) return rigOf(node.parent);
  const names = bones.map(rigOf);
  const rigs = new Set(names.filter(Boolean));
  if (rigs.size < 2) return rigs.values().next().value || '';
  const weights = new Map();
  const { skinIndex, skinWeight } = node.geometry.attributes;
  if (skinIndex && skinWeight) {
    for (let i = 0; i < skinIndex.array.length; i++) {
      const rig = names[skinIndex.array[i]];
      const weight = skinWeight.array[i];
      if (rig && weight > 0) weights.set(rig, (weights.get(rig) || 0) + weight);
    }
  }
  return [...weights].sort((a, b) => b[1] - a[1])[0]?.[0] || '';
}

export function drivenRigs(clip) {
  const rigs = new Set();
  for (const track of clip?.tracks || []) {
    // 单独的 Prop、发饰、脸部表情不代表躯干已被驱动。
    const match = /^(Bip\d+)(?:[ _](?:pelvis|spine\d*|head|neck))?\.(?:position|quaternion)$/i.exec(track.name);
    if (match) rigs.add(match[1]);
  }
  return rigs;
}

export function applyRigVisibility(items, collections, driven) {
  const actors = collections.filter(c => (c.kind === 'actor' || c.kind === 'mech') && c.bipName);
  const active = actors.filter(c => driven.has(c.bipName));
  // 静姿没有驱动轨时只展示主体；可以用图层小眼睛单独查看其它骨架。
  if (!active.length && actors.length) active.push(actors[0]);
  const inactive = new Set(actors.filter(c => !active.includes(c)).map(c => c.bipName));
  const byId = new Map();
  for (const col of collections) {
    if (col.kind === 'form') col.enabled ??= col.indices.some(i => !items[i].initiallyHidden);
    byId.set(col.id, col);
  }
  for (const item of items) {
    const parent = byId.get(item.collectionId);
    const shared = item.sharedWithAlt && byId.get('col:alt')?.enabled;
    item.collectionHidden = parent?.enabled === false && !shared;
    const drivenOrSelected = parent?.enabled ?? (!inactive.has(item.ownerRig) && !item.initiallyHidden);
    item.autoVisible = Boolean(drivenOrSelected || shared) && item.defaultVisible;
    setRigVisibility(item, item.manualVisibility);
  }
}

// 父级关闭只遮挡，不改写子项手选；手选优先于动作和收纳状态。
export function setRigVisibility(item, manual) {
  item.manualVisibility = manual;
  const auto = item.autoVisible ?? (item.defaultVisible && !item.initiallyHidden);
  item.node.visible = item.visible = !item.collectionHidden && (manual ?? (auto && !item.stowedHidden));
}

// 只取指定骨架的轨道。禁止重复写主动作、共享根和其他角色的节点。
export function overlayTracks(clip, key, bindings, occupied, expressionsOnly = false, strategy = defaultRig) {
  const tracks = [];
  const skin = key === 'skin_overlay';
  // 读取器已经按目标预制体解析轨道。不同 Bip 间不能仅凭同名关节重定向。
  if (!skin && !strategy.drivenRigs(clip).has(key)) return [];
  for (const track of clip.tracks) {
    const dot = track.name.indexOf('.');
    if (dot < 1) continue;
    const name = track.name;
    const target = name.slice(0, dot);
    if (expressionsOnly && !name.includes('.morphTargetInfluences[')) continue;
    if (occupied.has(name) || bindings.get(target) == null) continue;
    if (!skin && bindings.get(target) !== key) continue;
    if (skin && strategy.isRoot(target)) continue;
    tracks.push(track);
    occupied.add(name);
  }
  return tracks;
}

export function indexRigBindings(model, items, strategy = defaultRig) {
  const bindings = new Map();
  model.traverse(node => {
    if (!node.name) return;
    const rig = strategy.rigOf(node);
    // FBX 可为同一关节生成多个实例；只有跨骨架同名才存在歧义。
    bindings.set(node.name, bindings.has(node.name) && bindings.get(node.name) !== rig ? null : rig);
  });
  for (const item of items) {
    if (item.ownerRig) bindings.set(item.node.name, item.ownerRig);
  }
  return bindings;
}

const WEAPON_BONE_RE = /(?:^|_)(?:wp|wpn|weapon|prop|cockpit|sword|gun|blade|shield|bow|lance|staff|axe|hammer|scythe|umbrella|cane|fan)(?:_|\d|$)/i;
const RIG_STOP_BONE_RE = /^(?:Bip\d+|Root|Bone_Root)$/i;

function localChainMaxScale(node, stopRoot) {
  let sx = 1;
  let sy = 1;
  let sz = 1;
  let cur = node;
  while (cur && cur !== stopRoot) {
    if (cur.scale) {
      sx *= Math.abs(cur.scale.x);
      sy *= Math.abs(cur.scale.y);
      sz *= Math.abs(cur.scale.z);
    }
    cur = cur.parent;
  }
  return Math.max(sx, sy, sz);
}

function controlRoot(bone, strategy) {
  let root = null;
  for (let b = bone; b && !strategy.isRoot(b.name); b = b.parent) {
    if (strategy.isAttachmentBone(b.name)) root = b;
  }
  return root;
}

// 只有全部有效蒙皮权重都受挂点控制时，才把整个网格视为可收起的道具。
function attachmentRoots(node, strategy) {
  const bones = node.skeleton?.bones;
  if (!bones?.length) {
    const root = controlRoot(node.parent, strategy);
    return root ? [root] : [];
  }
  const roots = bones.map(b => controlRoot(b, strategy));
  if (!roots.some(Boolean)) return [];
  const { skinIndex, skinWeight } = node.geometry.attributes;
  const used = new Set();
  if (skinIndex && skinWeight) {
    for (let i = 0; i < skinIndex.array.length; i++) {
      if (skinWeight.array[i] <= 0.01) continue;
      const root = roots[skinIndex.array[i]];
      if (!root) return [];
      used.add(root);
    }
  }
  return [...used];
}

export function prepareRig(model, items, strategy = defaultRig) {
  const heads = new Map();
  for (const item of items) {
    item.weaponRoots = attachmentRoots(item.node, strategy);
    if (!item.ownerRig || heads.has(item.ownerRig)) continue;
    const head = strategy.findHead(model, item.ownerRig);
    if (head) heads.set(item.ownerRig, head);
  }
  return heads;
}

export function syncStowedMeshes(model, items, heads, height, checkStage, scratch, strategy = defaultRig) {
  const parked = new Set();
  const belowStage = -0.05 * height;
  if (checkStage && heads.size > 1) {
    for (const [key, head] of heads) {
      if (head.getWorldPosition(scratch).y < belowStage) parked.add(key);
    }
  }
  const isParked = root => {
    if (localChainMaxScale(root, model) < 0.02) return true;
    if (!checkStage) return false;
    return strategy.isParked(root, height, scratch);
  };
  let changed = false;
  for (const item of items) {
    const stowed = parked.has(item.ownerRig) || (item.weaponRoots.length > 0 && item.weaponRoots.every(isParked));
    if (stowed === Boolean(item.stowedHidden)) continue;
    item.stowedHidden = stowed;
    setRigVisibility(item, item.manualVisibility);
    changed = true;
  }
  return changed;
}

export const defaultRig = {
  rigOf, drivenRigs,
  motionRoots: ['Root', 'Bone_Root'],
  isRoot: name => RIG_STOP_BONE_RE.test(name),
  isAttachmentBone: name => WEAPON_BONE_RE.test(name),
  findAnyHead(model) {
    let head = null;
    model.traverse(node => {
      if (!head && /^(?:bip[0-9]+[ _])?head(?:_m)?$/i.test(node.name)) head = node;
    });
    return head;
  },
  findHead(model, key) {
    return model.getObjectByName(key + '_Head') || model.getObjectByName(key + ' Head');
  },
  findEyes(model, key, head = this.findHead(model, key)) {
    const left = head?.children.find(b => /_L_Eye$/i.test(b.name));
    const right = head?.children.find(b => /_R_Eye$/i.test(b.name));
    return left && right ? { left, right } : null;
  },
  isParked(root, height, scratch) {
    const y = root.getWorldPosition(scratch).y;
    return y < -0.05 * height || (Math.abs(y) < 0.001 && /^Bip\d+_Prop\d+$/.test(root.name)
      && /^Bip\d+$/.test(root.parent?.name));
  },
};
