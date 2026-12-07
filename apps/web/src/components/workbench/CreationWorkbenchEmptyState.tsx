import { Film } from "lucide-react";
import styles from "./CreationWorkbenchEmptyState.module.css";

export function CreationWorkbenchEmptyState() {
  return (
    <section className={styles.root} aria-label="新建视频工作区">
      <div className={styles.stageCard}>
        <div className={styles.frameMock} aria-hidden="true">
          <div className={styles.frameScreen}>
            <Film size={20} strokeWidth={1.6} />
          </div>
          <div className={styles.frameTracks}>
            <span className={styles.trackBarPrimary} />
            <span className={styles.trackBarSecondary} />
          </div>
        </div>
        <h1>新建视频</h1>
        <p>先在左侧告诉曜核你想做什么</p>
        <div className={styles.stages} aria-hidden="true">
          <span>明确目标</span>
          <i />
          <span>粗剪成片</span>
          <i />
          <span>精修导出</span>
        </div>
      </div>
    </section>
  );
}
