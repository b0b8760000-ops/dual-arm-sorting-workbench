// 全站唯一決定「資料從哪裡來」的地方。
// 開發時（npm run dev）用假資料；做好的網站由後端送出來，就用後端。網址加 ?data=fake 或 ?data=backend 可以指定。
import { createBackendShowSource, createBackendSource } from "./backend-source.js";
import { createFakeShowSource } from "./fake-line.js";
import { createFakeSource } from "./fake-source.js";

const asked = new URLSearchParams(location.search).get("data"), kind = ["fake", "backend"].includes(asked) ? asked : import.meta.env.VITE_DATA || (import.meta.env.DEV ? "fake" : "backend");

/** 工作台：能下指令。 */
export const openSource = async () => (kind === "backend" ? createBackendSource() : createFakeSource());
/** 展示網：只有讀。 */
export const openShowSource = async () => (kind === "backend" ? createBackendShowSource() : createFakeShowSource());
