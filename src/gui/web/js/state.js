/** 精简后的全局前端状态。 */

export const LAYER_ORDER = ['网格', '头部与面部', '头发', '身体与服饰', '武器与挂件', '其他部件', '低模与代理', '辅助网格'];

export const state = {
  view: 'browser', // 'browser' | 'studio'
  config: null,
  sections: [],
  sectionId: 'overview',
  sidebarCollapsed: false,
  theme: 'dark',
  backdrop: 'dark',

  // 浏览视图状态
  overviewBlocks: [],
  items: [],
  mediaGroupFilter: '全部',
  savedScrollTop: 0,

  // 3D 展示台状态
  entity: null,
  loadedEntityId: null,
  model: null,
  loadedModelId: null,
  action: null,
  shownActionId: null,
  embeddedActions: null,
  actionGroup: '全部',
  actionScope: 'common', // 'common' | 'all'
  sceneKind: 'regular', // 'regular' | 'ui' | 'maincity'
  showcaseMode: false,
  showcaseTab: null,
  showcasePose: null,
  textureTab: 'basecolor', // 'basecolor' | 'other'
  layersOpen: false,
  activePopover: null, // null | 'animations' | 'view'
  textures: [],
  revision: 0,
  changing: false,
  exporting: false,

  // 灯箱与扫描
  lightboxMode: null, // 'tex' | 'media'
  lightboxData: null,
  syncing: false,
};

export function currentSection() {
  if (state.sectionId === 'overview') return null;
  return state.sections.find(s => s.id === state.sectionId) || null;
}
