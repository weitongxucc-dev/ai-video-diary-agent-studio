export type ObservationComparison = {
  before_job_id: string;
  after_job_id: string;
  object_ref: string;
  timeline_timestamp_seconds: number;
};

type Frame = {
  frame_timestamp_seconds?: number | null;
  timeline_timestamp_seconds?: number;
  object_refs?: string[];
  sha256?: string;
  pixel_mean_rgb?: number[];
  width?: number;
  height?: number;
};

type Observation = {
  job_id: string;
  status: string;
  stale?: boolean;
  timeline_version_id?: string;
  result?: {
    observation_id?: string;
    task_id?: string;
    timeline_version_id?: string;
    timeline_sequence?: number;
    output_role?: string;
    output?: {artifact_id?: string; sha256?: string; producer_job_id?: string};
    measurement_scope?: string;
    samples?: Frame[];
  } | null;
};

type ObservationPage = {
  task_id: string;
  timeline_version_id?: string;
  observations?: Observation[];
};

const isSha256 = (value: string | undefined): value is string => typeof value === "string" && /^[0-9a-f]{64}$/u.test(value);
const isSeconds = (value: number | null | undefined): value is number => typeof value === "number" && Number.isFinite(value) && value >= 0;

function unavailable(reason: string) {
  return {status: "unavailable", reason, report: `这次未取得可核验的画面对比。${reason}`};
}

export function compareObservationFrames(page: ObservationPage, query: ObservationComparison) {
  const {before_job_id, after_job_id, object_ref, timeline_timestamp_seconds} = query;
  if (!before_job_id || !after_job_id || before_job_id === after_job_id || !object_ref || !isSeconds(timeline_timestamp_seconds))
    return unavailable("需要两条不同的原观察作业、同一个对象和实际时间线时点。");

  const receipts = [before_job_id, after_job_id].map(jobId => {
    const row = page.observations?.find(item => item.job_id === jobId);
    const result = row?.result;
    if (row?.status !== "succeeded" || !row.timeline_version_id
        || result?.observation_id !== jobId || result.task_id !== page.task_id
        || result.timeline_version_id !== row.timeline_version_id
        || !Number.isInteger(result.timeline_sequence) || !result.timeline_sequence || result.timeline_sequence < 1
        || result.measurement_scope !== "actual_output_bounded_frames"
        || (result.output_role !== "composed_output" && result.output_role !== "composed_preview")
        || (row.timeline_version_id === page.timeline_version_id && row.stale !== false)
        || !result.output?.artifact_id || !result.output.producer_job_id || !isSha256(result.output.sha256))
      return null;
    const candidates = result.samples?.filter(sample => {
      const timelineTime = sample.timeline_timestamp_seconds ?? sample.frame_timestamp_seconds;
      return isSeconds(sample.frame_timestamp_seconds) && isSeconds(timelineTime)
        && Math.round(timelineTime * 1e6) === Math.round(timeline_timestamp_seconds * 1e6)
        && sample.object_refs?.includes(object_ref);
    });
    if (candidates?.length !== 1) return null;
    const frame = candidates[0];
    const rgb = frame.pixel_mean_rgb;
    if (!isSha256(frame.sha256) || !Number.isInteger(frame.width) || !Number.isInteger(frame.height)
        || !frame.width || frame.width < 1 || !frame.height || frame.height < 1
        || rgb?.length !== 3 || !rgb.every(channel => Number.isFinite(channel) && channel >= 0 && channel <= 255))
      return null;

    return {
      job_id: jobId,
      timeline_version_id: row.timeline_version_id,
      timeline_sequence: result.timeline_sequence,
      output_role: result.output_role,
      historical: row.timeline_version_id !== page.timeline_version_id,
      artifact_id: result.output.artifact_id,
      output_sha256: result.output.sha256,
      producer_job_id: result.output.producer_job_id,
      frame_sha256: frame.sha256,
      output_frame_timestamp_seconds: frame.frame_timestamp_seconds,
      timeline_timestamp_seconds: frame.timeline_timestamp_seconds ?? frame.frame_timestamp_seconds,
      width: frame.width,
      height: frame.height,
      pixel_mean_rgb: rgb,
    };
  });
  const [first, second] = receipts;
  if (!first || !second) {
    const missing = [!first ? before_job_id : null, !second ? after_job_id : null].filter(Boolean);
    return unavailable(`指定观察 ${missing.join("、")} 未能核验同一对象和同一实际时间线时点。`);
  }
  if (first.width !== second.width || first.height !== second.height)
    return unavailable("两侧采样尺寸不同，无法按本口径比较整帧 RGB 均值。");
  if (first.artifact_id === second.artifact_id)
    return unavailable("两条回执指向同一产物，尚无两份独立的采样证据。");

  const sameVersion = first.timeline_version_id === second.timeline_version_id;
  if (sameVersion !== (first.timeline_sequence === second.timeline_sequence))
    return unavailable("版本 ID 与版本序号不能共同核实两侧的版本关系。");

  const [sampleA, sampleB] = first.timeline_sequence <= second.timeline_sequence ? [first, second] : [second, first];
  const [labelA, labelB] = sameVersion ? ["样本 A", "样本 B"] : ["较早版本", "较晚版本"];
  const relationship = sameVersion ? "sample_b_minus_sample_a" : "later_version_minus_earlier_version";
  const delta = sampleB.pixel_mean_rgb.map((value, channel) => Number((value - sampleA.pixel_mean_rgb[channel]).toFixed(3)));
  const describe = (side: typeof sampleA) => {
    const role = side.output_role === "composed_output" ? "成片" : "预览";
    const history = side.historical ? "，历史采样" : "";
    return `${role} V${side.timeline_sequence}（${side.timeline_version_id}，观察 ${side.job_id}${history}），产物 SHA-256 ${side.output_sha256}。` + "\n"
      + `实际解码位置 ${side.output_frame_timestamp_seconds} 秒，采样帧 SHA-256 ${side.frame_sha256}，`
      + `${side.width} × ${side.height}，整帧 RGB 均值 [${side.pixel_mean_rgb.join(", ")}]。`;
  };
  const report = [
    `已核对对象 ${object_ref} 在实际时间线 ${sampleA.timeline_timestamp_seconds} 秒的两份采样。`,
    ...(sameVersion ? ["两份产物来自同一版本，版本没有先后变化。"] : []),
    `${labelA}：${describe(sampleA)}`,
    `${labelB}：${describe(sampleB)}`,
    `${labelB}减${labelA}的 RGB 均值差为 [${delta.join(", ")}]。统计只覆盖此时点的整帧，无法单独判断曝光、饱和度或整片效果。`,
    "本轮助手只收到文字测量回执，没有收到采样画面。",
    "本次对比未检查 OCR、画面语义和语音听感。",
  ].join("\n");
  return {
    status: "compared",
    object_ref,
    timeline_timestamp_seconds: sampleA.timeline_timestamp_seconds,
    version_relationship: sameVersion ? "same_version" : "ordered_versions",
    sample_a: sampleA,
    sample_b: sampleB,
    report,
    measurement: {
      kind: "whole_frame_rgb_channel_means",
      relationship,
      delta_rgb: delta,
    },
    limits: {
      scope: "整帧采样的三个颜色通道均值。无法据此归因到某个物体、某个调色参数或整片。",
      not_checked: ["ocr", "visual_semantics", "speech_and_listening"],
    },
  };
}
