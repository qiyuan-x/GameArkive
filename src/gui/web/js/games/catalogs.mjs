// 列表和交互规则不依赖 WebGL。跨库搜索使用结果自身的游戏类型。
import * as unity from './generic_unity/catalog.mjs';
import * as hsr from './hsr/catalog.mjs';
import * as zzz from './zzz/catalog.mjs';

const catalogs = new Map([['generic_unity', unity], ['hsr', hsr], ['zzz', zzz]]);
const neutral = { icons: unity.icons, variantActions: ({ own, shared }) => own.length ? own : shared };

// 仅兼容尚未提供 short_name 的旧动作条目。
export function actionTitle(action) {
  if (action?.clip_index != null) return action.name;
  return action?.short_name || action?.name?.split('_Ani_').pop() || '';
}

export function catalogFor(adapterId) {
  return catalogs.get(adapterId) || neutral;
}
