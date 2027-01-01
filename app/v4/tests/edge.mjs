// 第 3 關的尺與輸送帶尺寸、鏡頭畫面更新多快。node tests/edge.mjs 網址 截圖資料夾
import { mkdirSync } from "node:fs";
import { createWorker } from "./worker.mjs";
import { openChrome, sleep } from "./chrome.mjs";

const [base, out] = process.argv.slice(2);
mkdirSync(out, { recursive: true });
const chrome = await openChrome({ width: 1536, height: 800 }), page = await chrome.page(base), worker = createWorker(page, base);
let failed = null;
const check = (name, ok, more = "") => { console.log(ok ? "✔" : "✘", name, more); if (!ok) throw new Error(name); };
const sizes = () => page.run(() => [...document.querySelectorAll(".sizes label")].map((one) => `${one.querySelector("span").innerText}=${one.querySelector("input").value}`).join(" "));
const type = (name, value) => page.run((label, text) => { const input = [...document.querySelectorAll(".sizes label")].find((one) => one.querySelector("span").innerText === label).querySelector("input"); Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, "value").set.call(input, text); input.dispatchEvent(new Event("input", { bubbles: true })); }, name, value).then(() => sleep(300));
const rate = (css) => page.run(async (find) => { const image = document.querySelector(find); let count = 0; const add = () => { count += 1; }; image.addEventListener("load", add); await new Promise((done) => setTimeout(done, 3000)); image.removeEventListener("load", add); return count / 3; }, css);
try {
  await sleep(2500);
  await worker.go((now) => now.stage === "鏡頭" && now.ruler === "滿", { limit: 400 });
  await sleep(2500);
  check("先填好 12／312／324", (await sizes()) === "綠帶從=12 到=312 兩鐵邊間=324", await sizes());
  await page.shot(`${out}/1_頂住鐵邊.png`);
  await page.click(".plan-row .confirm"); await sleep(1500);
  check("沒頂住：改成寬度", (await sizes()) === "鐵邊到綠帶=12 綠帶寬=300 兩鐵邊間=324", await sizes());
  await page.shot(`${out}/2_沒頂住.png`);
  await type("鐵邊到綠帶", 20); check("改鐵邊寬，綠帶寬不變", (await sizes()) === "鐵邊到綠帶=20 綠帶寬=300 兩鐵邊間=324", await sizes());
  await type("綠帶寬", 250); await sleep(900);
  await page.shot(`${out}/3_別的尺寸.png`);
  await type("兩鐵邊間", 200); check("全寬太小不能記", (await worker.look()).why.join().includes("兩鐵邊間比綠帶還窄") && (await worker.look()).main.wait);
  await type("兩鐵邊間", 324); await type("綠帶寬", 300); await type("鐵邊到綠帶", 12);
  await page.click(".plan-row .confirm"); await sleep(600);
  check("勾回來是原本的數字", (await sizes()) === "綠帶從=12 到=312 兩鐵邊間=324", await sizes());
  await page.click("button.main", { text: "記下來" }); await sleep(1500);
  const saved = (await worker.state(), await (await fetch(`${base}/api/v4/hello`)).json());
  console.log("存檔", JSON.stringify(saved.progress?.stages?.camera?.data?.edge));
  await worker.go((now) => Boolean(now.cam) || now.main?.label === "拍一張", { limit: 60 });
  await sleep(2000); await page.shot(`${out}/4_十字位置.png`);
  const small = await rate(".pip .live-image"), big = await rate(".stage-hole .live-image");
  check("小畫面夠順", small >= 5, `${small.toFixed(1)} 張/秒`); check("大畫面夠順", big >= 10, `${big.toFixed(1)} 張/秒`);
  check("主控台沒有錯誤", page.errors.filter((one) => !one.includes("404")).length === 0, page.errors.join("|").slice(0, 300));
} catch (error) { failed = error; console.log("✘", error.stack, JSON.stringify(await worker.look()).slice(0, 600)); await page.shot(`${out}/卡住.png`).catch(() => {}); }
chrome.close();
process.exit(failed ? 1 : 0);
