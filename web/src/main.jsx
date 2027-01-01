import { createRoot } from "react-dom/client";
import { openShowSource, openSource } from "./data/index.js";
import { restoreProgress } from "./flow/progress.js";
import "./styles.css";
import "./show.css";

document.documentElement.dataset.theme = localStorage.getItem("v4-theme") === "dark" ? "dark" : "light"; // 深色／淺色，記在這台電腦

const root = createRoot(document.getElementById("root"));
const failed = (error) => { console.error(error); root.render(<p className="boot-error">後端沒有回應：先開「開啟工作台.bat」，再重新整理。</p>); };

// 同一個網址兩個樣子：#show 是展示網（只讀），其餘是工作台
async function open() {
  if (location.hash === "#show") {
    const { ShowApp } = await import("./ui/ShowApp.jsx");
    root.render(<ShowApp source={await openShowSource()} />);
    return;
  }
  const { App } = await import("./App.jsx"), source = await openSource(), { progress } = await source.load();
  root.render(<App source={source} initial={restoreProgress(progress)} />);
}
window.addEventListener("hashchange", () => location.reload());
open().catch(failed);
