// 快速核對：一台一台、一支一支看。沒過的先記住，全部看完再說要重做哪幾個（純函式）。
/** seen：{ left: { pass, error } }；now、result 是畫面上剛核對完、還沒記下來的那一個。 */
export function quickPlan(ids, seen, now = null, result = null) {
  const all = result ? { ...seen, [now]: { pass: result.pass, error: result.error } } : seen;
  return { all, next: ids.find((id) => !all[id]) || null, good: ids.filter((id) => all[id]?.pass), bad: ids.filter((id) => all[id] && !all[id].pass) };
}
/** 沒過的要再核對一次：留下過了的。 */
/** 載入的左、右鏡頭可以先不核對：動態夾取只用主鏡頭。 */
export const SIDE_CAMERAS = Object.freeze(["left", "right"]);
export const canSkip = (row, camera) => SIDE_CAMERAS.includes(camera) && row.status === "recheck" && (row.last?.loaded === true || row.last?.data?.[camera]?.source === "original");
export const skippedOf = (seen) => Object.keys(seen).filter((id) => seen[id].skipped);
export const onlyGood = (seen) => Object.fromEntries(Object.entries(seen).filter(([, one]) => one.pass));
