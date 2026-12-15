// 区分骨架、机械形态和可拆件。图层与缩略图使用同一份分组。
function actorCode(name) {
  const token = name.replace(/^Avatar_(?:Female|Male|Monster|Other)_(?:Size\d+_)?/i, '').split('_')[0];
  return /^(?:lod|mesh|root|bone|bip|weapon|prop|fx|eff|shadow)/i.test(token) ? '' : token;
}

function partOf(name) {
  if (/cockpit/i.test(name)) return '座舱';
  if (/^Seed_Disc|(?:^|_)(?:floater|drone)(?:\d|_|$)/i.test(name)) return '浮游装置';
  if (/(?:^|_)weapon(?:\d|_|$)/i.test(name)) return '武器';
  if (/(?:^|_)(?:prop|accessory)(?:\d|_|$)/i.test(name)) return '道具';
  return '';
}

function canonicalActor(code) {
  return code.replace(/^(Sunbringer|Lindverne|CampusLead)Moonlit$/i, '$1')
    .replace(/^(AriaIdol|AriaRobot)(?:Cuteness|Note)$/i, '$1');
}

export function partitionModel(meshes, layerNames = {}) {
  // 同一套 Bip 下的脸、头发和衣服可能使用不同前缀，不应生成多个同行者。
  const byRig = new Map();
  const byName = new Map();
  const parts = new Map();
  for (const m of meshes) {
    if (m.isHelper || m.isLodProxy || partOf(m.name) || !/(?:body|face|hair)/i.test(m.name)) continue;
    const code = canonicalActor(actorCode(m.name));
    if (!code) continue;
    const rig = m.bipPrefix || code;
    if (!byRig.has(rig)) {
      const mech = /^(?:SeedSr|AriaRobot)$|mecha|robot/i.test(code);
      byRig.set(rig, { id: 'col:' + rig, code, bipName: m.bipPrefix || '', kind: mech ? 'mech' : 'actor', indices: [] });
    }
    byName.set(code, byRig.get(rig));
  }
  const actors = [...byRig.values()].sort((a, b) => a.bipName.localeCompare(b.bipName));
  if (!actors.length) return [];
  for (const actor of actors) {
    const name = layerNames[actor.code.toLowerCase()];
    actor.label = name && actor.kind === 'mech' ? name + ' · 机甲' : name || actor.code;
    // AriaRobot 有独立待机，其他机甲由主动作驱动。
    const needsIdle = actor.kind === 'actor' || /^AriaRobot$/i.test(actor.code);
    actor.actorCode = needsIdle && actor.bipName ? actor.code : '';
  }
  for (const m of meshes) {
    const code = canonicalActor(actorCode(m.name));
    const owner = byRig.get(m.bipPrefix) || byName.get(code) || actors[0];
    const part = partOf(m.name);
    let group = owner;
    if (part) {
      const id = owner.id + ':' + part;
      if (!parts.has(id)) {
        const label = actors.length > 1 && part === '武器' ? owner.label + ' · ' + part : part;
        parts.set(id, { id, label, ownerRig: owner.bipName, kind: 'attachment', actorCode: '', bipName: '', indices: [] });
      }
      group = parts.get(id);
    }
    group.indices.push(m.index);
  }
  return [...actors, ...parts.values()];
}

// 叶瞬光的第二形态没有独立身体和脸。切换时只替换发型、飘带和武器。
export function isSharedFormMesh(name) {
  return /^Zhenzhen_/i.test(name) && !/(?:^|_)(?:hair|hairshadow|piaodai|weapon)(?:_|$)/i.test(name);
}

export function collections(meshItems, layerNames) {
  const groups = partitionModel(meshItems, layerNames);
  // 单角色多形态识别（仅匹配明确的爆发/第二形态命名：_Pro / _Jiao / _Form2 / _P2 / _Leg_*FX / _Weapon_6；保留 _2_Hair 属于默认形态前后发）
  const isAltForm = name => /(?:^|_)pro(?:$|_)|(?:^|_)(?:form|phase|state|p)2(?:$|_)|(?:^|_)jiao(?:$|_)|(?:^|_)leg_(?:[a-z0-9]+_)?fx(?:$|_)|(?:^|_)weapon_6(?:$|_)/i.test(name || '');
  const altCount = meshItems.filter(m => !m.isHelper && !m.isLodProxy && isAltForm(m.name)).length;
  if (altCount >= 2 && groups.filter(g => g.bipName).length <= 1) {
    const sharesBody = meshItems.some(m => isSharedFormMesh(m.name) && /_face$/i.test(m.name));
    const defCol = { id: 'col:default', kind: 'form', label: '默认形态', actorCode: '', bipName: '', indices: [] };
    const altCol = { id: 'col:alt', kind: 'form', label: '第二形态', actorCode: '', bipName: '', indices: [] };
    for (const item of meshItems) {
      const target = isAltForm(item.name) ? altCol : defCol;
      if (sharesBody) {
        item.sharedWithAlt = target === defCol && isSharedFormMesh(item.name);
        if (target === altCol) {
          item.initiallyHidden = true;
          item.node.visible = item.visible = false;
        }
      }
      target.indices.push(item.index);
    }
    return [defCol, altCol].filter(c => c.indices.length > 0);
  }
  return groups;
}
