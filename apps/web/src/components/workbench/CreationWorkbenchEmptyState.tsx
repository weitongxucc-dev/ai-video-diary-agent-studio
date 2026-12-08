"use client";

import styles from "./CreationWorkbenchEmptyState.module.css";

const QUICK_CHIPS = [
  { label: "口播精剪", prompt: "帮我把素材剪成一条 45 秒竖屏口播视频，保留重点并加上字幕" },
  { label: "活动回顾", prompt: "用最新活动素材做一条 30 秒高光回顾短片，节奏紧凑" },
  { label: "产品演示", prompt: "结合产品资料做一条 60 秒产品介绍视频，先讲核心亮点再展示步骤" },
  { label: "客户案例", prompt: "整理访谈素材做成一条客户案例短视频，突出真实过程与结果" },
  { label: "添加字幕", prompt: "给当前素材生成精准中文字幕并套用清晰大字样式" },
  { label: "配音成片", prompt: "根据产品要点写一段 30 秒口播稿，配音并匹配补充画面" },
] as const;

const RECOMMENDED_CARDS = [
  {
    title: "口播精剪",
    tag: "竖屏 · 45秒",
    image: "/showcase/talking-head.jpg",
    prompt: "帮我把口播素材精剪成一条 45 秒竖屏视频，去冗余停顿并加上醒目字幕",
  },
  {
    title: "活动现场回顾",
    tag: "高光混剪",
    image: "/showcase/event-recap.jpg",
    prompt: "基于活动现场素材剪一条 30 秒节奏紧凑的活动回顾短视频",
  },
  {
    title: "产品功能演示",
    tag: "结构化讲解",
    image: "/showcase/product-demo.jpg",
    prompt: "结合产品资料做一条 60 秒产品演示视频，先抛痛点再演示核心流程",
  },
  {
    title: "客户案例访谈",
    tag: "真实故事",
    image: "/showcase/case-interview.jpg",
    prompt: "提炼访谈素材里最有说服力的片段，剪成一条 60 秒客户案例视频",
  },
] as const;

const STYLE_CARDS = [
  {
    title: "时尚大字混排",
    tag: "强节奏包装",
    image: "/showcase/style-editorial.jpg",
    prompt: "用时尚大字混排风格剪辑这条口播，开场 3 秒出核心标题卡",
  },
  {
    title: "纸感知识口播",
    tag: "清爽讲解",
    image: "/showcase/style-knowledge.jpg",
    prompt: "用明亮清爽的知识讲解风格制作这条视频，重点句加高亮字幕",
  },
  {
    title: "轻访谈竖屏切片",
    tag: "金句切片",
    image: "/showcase/case-interview.jpg",
    prompt: "从访谈素材里挑出最核心的一段观点，剪成 30 秒竖屏金句切片",
  },
  {
    title: "现场纪实短片",
    tag: "氛围剪辑",
    image: "/showcase/event-recap.jpg",
    prompt: "按纪实短片节奏混剪活动现场镜头，保留真实氛围与关键金句",
  },
] as const;

function prefillComposer(prompt: string) {
  const textarea = document.querySelector<HTMLTextAreaElement>(
    ".assistant-conversation-entry textarea, textarea[aria-label*='助手'], textarea[placeholder*='描述']",
  );
  if (!textarea) return;
  const setter = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value")?.set;
  if (setter) {
    setter.call(textarea, prompt);
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
  } else {
    textarea.value = prompt;
  }
  textarea.focus();
}

export function CreationWorkbenchEmptyState() {
  return (
    <section className={styles.root} aria-label="新建视频工作区">
      <div className={styles.inner}>
        <header className={styles.hero}>
          <h1>今天想创作什么？</h1>
          <p>先在左侧告诉曜核你想做什么，或直接点选下方场景快速开始。</p>
          <div className={styles.chips} role="list" aria-label="常用创作方式">
            {QUICK_CHIPS.map((chip) => (
              <button
                key={chip.label}
                type="button"
                className={styles.chip}
                onClick={() => prefillComposer(chip.prompt)}
              >
                {chip.label}
              </button>
            ))}
          </div>
        </header>

        <section className={styles.gallerySection} aria-label="热门推荐">
          <div className={styles.sectionHead}>
            <h2>热门推荐</h2>
          </div>
          <div className={styles.cardGrid}>
            {RECOMMENDED_CARDS.map((card) => (
              <button
                key={card.title}
                type="button"
                className={styles.showcaseCard}
                onClick={() => prefillComposer(card.prompt)}
              >
                <span className={styles.coverWrap}>
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={card.image} alt="" loading="lazy" />
                  <span className={styles.coverTag}>{card.tag}</span>
                </span>
                <strong>{card.title}</strong>
              </button>
            ))}
          </div>
        </section>

        <section className={styles.gallerySection} aria-label="口播与画面包装">
          <div className={styles.sectionHead}>
            <h2>口播与画面包装</h2>
          </div>
          <div className={styles.cardGrid}>
            {STYLE_CARDS.map((card) => (
              <button
                key={card.title}
                type="button"
                className={styles.showcaseCard}
                onClick={() => prefillComposer(card.prompt)}
              >
                <span className={styles.coverWrap}>
                  {/* eslint-disable-next-line @next/next/no-img-element */}
                  <img src={card.image} alt="" loading="lazy" />
                  <span className={styles.coverTag}>{card.tag}</span>
                </span>
                <strong>{card.title}</strong>
              </button>
            ))}
          </div>
        </section>
      </div>
    </section>
  );
}
