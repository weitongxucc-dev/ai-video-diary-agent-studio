import { useRef, useState } from "react";
const names = ["快捷", "Auto", "专业"];
export function ModeRail({ value, choose }) {
  const [drag, setDrag] = useState(null),
    pointer = useRef(null),
    start = useRef(0);
  const indexAt = (e) => {
    const box = e.currentTarget.getBoundingClientRect();
    return Math.max(
      0,
      Math.min(2, (3 * (e.clientX - box.left)) / box.width - 0.5),
    );
  };
  const preview = drag ?? value;
  const index = Math.round(preview);
  function finish(e) {
    if (pointer.current !== e.pointerId) return;
    pointer.current = null;
    setDrag(null);
    if (e.type === "pointerup") choose(Math.round(indexAt(e)), true);
  }
  return (
    <div
      className={"modeRail" + (drag !== null ? " dragging" : "")}
      data-selected={index}
      style={{ "--position": preview * 50 + "%" }}
    >
      <div className="scaleNames" aria-hidden="true">
        {names.map((name, i) => (
          <span key={name} className={i === index ? "current" : ""}>
            {name}
          </span>
        ))}
      </div>
      <div className="trackLine" aria-hidden="true">
        <i />
        <i />
        <i />
        <b />
      </div>
      <input
        aria-label="剪辑模式"
        aria-valuetext={names[value]}
        title={"剪辑模式 · " + names[value]}
        type="range"
        min="0"
        max="2"
        value={value}
        step="1"
        onChange={(e) => {
          if (pointer.current === null) choose(Number(e.target.value));
        }}
        onPointerDown={(e) => {
          if (e.button !== 0 || pointer.current !== null) return;
          e.preventDefault();
          pointer.current = e.pointerId;
          e.currentTarget.setPointerCapture(e.pointerId);
          start.current = e.clientX;
        }}
        onPointerMove={(e) => {
          if (
            pointer.current === e.pointerId &&
            (drag !== null || Math.abs(e.clientX - start.current) > 2)
          )
            setDrag(indexAt(e));
        }}
        onPointerUp={finish}
        onPointerCancel={finish}
        onLostPointerCapture={finish}
        onKeyDown={(e) => {
          if (e.key === "Escape" && pointer.current !== null) {
            pointer.current = null;
            setDrag(null);
          }
        }}
      />
    </div>
  );
}
