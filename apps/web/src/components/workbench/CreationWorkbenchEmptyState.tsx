"use client";

import Link from "next/link";
import { useContext, useEffect, useRef, useState } from "react";
import { AssistantConversationContext } from "../AssistantConversationContext";
import { buttonClassName } from "../ui/button-styles";
import { useWorkspacePage } from "./context";
import { CREATION_STARTERS, findCreationStarter } from "./creation-starters";
import styles from "./CreationWorkbenchEmptyState.module.css";

const QUICK_CHIPS = [
  { label: "口播精剪", prompt: "帮我把素材剪成一条 45 秒竖屏口播视频，保留重点并加上字幕" },
  { label: "活动回顾", prompt: "用最新活动素材做一条 30 秒高光回顾短片，节奏紧凑" },
  { label: "产品演示", prompt: "结合产品资料做一条 60 秒产品介绍视频，先讲核心亮点再展示步骤" },
  { label: "客户案例", prompt: "整理访谈素材做成一条客户案例短视频，突出真实过程与结果" },
  { label: "添加字幕", prompt: "给当前素材生成精准中文字幕并套用清晰大字样式" },
  { label: "配音成片", prompt: "根据产品要点写一段 30 秒口播稿，配音并匹配补充画面" },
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

export function CreationWorkbenchEmptyState({ draftId, manualHref, starterId }: {
  draftId: string;
  manualHref: string;
  starterId?: string;
}) {
  const page = useWorkspacePage();
  const starter = findCreationStarter(starterId);
  const assistant = useContext(AssistantConversationContext);
  const conversation = assistant?.conversation;
  const draftReady = Boolean(
    page?.active !== false && !assistant?.loading &&
    conversation?.scope_kind === "home" && conversation.scope_id === `draft:${draftId.toLowerCase()}` &&
    assistant?.isCurrentConversation(conversation.id),
  );
  const seededDraft = useRef<string | undefined>(undefined);
  const [notice, setNotice] = useState<{ draftId: string; message: string } | null>(null);

  useEffect(() => {
    if (!starter || !assistant || !draftReady || !conversation || seededDraft.current === draftId) return;
    seededDraft.current = draftId;
    if (conversation.draft_version !== 0 || conversation.turns.length || assistant.draftText) return;
    assistant.setDraftText(starter.prompt);
  }, [assistant, conversation, draftId, draftReady, starter]);

  function insertExample(prompt: string) {
    if (!draftReady || !assistant) return;
    const previous = assistant.draftText;
    const next = previous ? `${previous}\n\n${prompt}` : prompt;
    if (Array.from(next).length > 4000) {
      setNotice({ draftId, message: "草稿太长，缩短后可以继续添加示例。" });
      return;
    }
    assistant.setDraftText(next);
    setNotice({ draftId, message: "示例已填入左侧草稿。" });
  }

  return (
    <section className={styles.root} aria-label="新建视频工作区">
      <div className={styles.inner}>
        <header className={styles.hero}>
          <h1>今天想创作什么？</h1>
          <p>在左侧描述目标，或选一条示例填入草稿。</p>
          <div className={styles.chips} role="group" aria-label="常用创作方式">
            {QUICK_CHIPS.map((chip) => (
              <button
                key={chip.label}
                type="button"
                className={styles.chip}
                disabled={!draftReady}
                onClick={() => insertExample(chip.prompt)}
              >
                {chip.label}
              </button>
            ))}
          </div>
          <div className={styles.actions}>
            <Link className={buttonClassName({ variant: "outline" })} href={manualHref}>手动填写制作要求</Link>
          </div>
          <div className={styles.notice} role="status">
            {notice && notice.draftId === draftId ? notice.message : !draftReady && page?.active !== false
              ? assistant?.error ? "当前草稿无法读取。可以手动填写制作要求。" : "正在打开草稿…" : null}
          </div>
        </header>

        <section className={styles.gallerySection} aria-label="热门推荐">
          <div className={styles.sectionHead}>
            <h2>热门推荐</h2>
          </div>
          <div className={styles.cardGrid}>
            {CREATION_STARTERS.map((card) => (
              <button
                key={card.title}
                type="button"
                className={styles.showcaseCard}
                disabled={!draftReady}
                onClick={() => insertExample(card.prompt)}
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
                disabled={!draftReady}
                onClick={() => insertExample(card.prompt)}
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
