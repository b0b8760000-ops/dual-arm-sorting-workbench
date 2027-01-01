import { useEffect, useImperativeHandle, useRef, useState } from "react";
import { createStage } from "../scene/stage.js";

/** 3D 畫布。model 是要呈現的狀態；其餘透過 ref 直接給舞台，不經過 React 重畫。 */
export function Scene({ ref, model, calm, onDemoEnd, onPickArm, onPickDir, label }) {
  const host = useRef(null), stage = useRef(null), handlers = useRef({}), latest = useRef({});
  const [status, setStatus] = useState("loading");
  handlers.current = { onDemoEnd, onPickArm, onPickDir };

  useEffect(() => {
    stage.current = createStage(host.current, {
      modelUrl: `${import.meta.env.BASE_URL}models/arm.glb`,
      onReady: () => setStatus("ready"),
      onError: (kind) => setStatus(kind),
      onDemoEnd: (key) => handlers.current.onDemoEnd?.(key),
      onPickArm: (id) => handlers.current.onPickArm?.(id),
      onPickDir: (dir) => handlers.current.onPickDir?.(dir),
    });
    // 版面量測比舞台早完成：把先前給過的補上
    for (const [name, value] of Object.entries(latest.current)) stage.current?.[name](value);
    return () => { stage.current?.dispose(); stage.current = null; };
  }, []);

  useImperativeHandle(ref, () => {
    const pass = (name) => (value) => { latest.current[name] = value; stage.current?.[name](value); };
    return { setSafe: pass("setSafe"), setPips: pass("setPips"), setDots: pass("setDots"), setBig: pass("setBig"), setLabels: pass("setLabels"), setMarks: pass("setMarks"), setLoupe: pass("setLoupe"), setPins: pass("setPins"), setFeed: pass("setFeed") };
  }, []);
  useEffect(() => { stage.current?.setReduced(calm); }, [calm]);
  const key = JSON.stringify(model);
  useEffect(() => { stage.current?.set(JSON.parse(key)); }, [key]);

  return (
    <div className="scene" ref={host} role="img" aria-label={label}>
      {status === "loading" && <span className="scene-note"><i className="scene-loading" /></span>}
      {status === "webgl" && <span className="scene-note">這台電腦無法顯示 3D</span>}
      {status === "model" && <span className="scene-note">3D 模型載入失敗</span>}
    </div>
  );
}
