export const CREATION_STARTERS = [
  {
    id: "talking-head",
    title: "口播精剪",
    tag: "竖屏 · 45秒",
    image: "/showcase/talking-head.jpg",
    prompt: "帮我把口播素材精剪成一条 45 秒竖屏视频，去冗余停顿并加上醒目字幕",
  },
  {
    id: "event-recap",
    title: "活动现场回顾",
    tag: "高光混剪",
    image: "/showcase/event-recap.jpg",
    prompt: "基于活动现场素材剪一条 30 秒节奏紧凑的活动回顾短视频",
  },
  {
    id: "product-demo",
    title: "产品功能演示",
    tag: "结构化讲解",
    image: "/showcase/product-demo.jpg",
    prompt: "结合产品资料做一条 60 秒产品演示视频，先抛痛点再演示核心流程",
  },
  {
    id: "case-interview",
    title: "客户案例访谈",
    tag: "真实故事",
    image: "/showcase/case-interview.jpg",
    prompt: "提炼访谈素材里最有说服力的片段，剪成一条 60 秒客户案例视频",
  },
] as const;

export function findCreationStarter(id: string | undefined) {
  return CREATION_STARTERS.find(item => item.id === id);
}
