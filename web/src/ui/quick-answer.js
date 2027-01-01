// 快速核對看完一個之後的按鈕（鏡頭、手臂共用）。
import { ArrowRight, Check, CircleCheck, RotateCcw } from "lucide-react";

/** 主、左鏡頭；右臂。 */
const together = (names) => (names.length > 1 && names.every((one) => one.endsWith("鏡頭")) ? `${names.map((one) => one.slice(0, -2)).join("、")}鏡頭` : names.join("、"));
/** nameOf：鏡頭或手臂的名稱；limitOf：合格幾 mm；maybe：沒過的可能原因；words：存好換下一個、先核對下一個。 */
export function quickAnswer({ plan, now, pass, nameOf, limitOf, maybe, words, actions }) {
  const { all, next, good, bad } = plan;
  if (pass && (next || !bad.length)) return { main: { label: next ? words.keep : "存好", icon: next ? ArrowRight : Check, onClick: actions.keep } };
  const told = pass && bad.length > 1 ? null : pass ? bad[0] : now;
  const why = told && all[told].high ? `${nameOf(told)}離皮帶的高度不對` : told ? `${nameOf(told)}差 ${all[told].error.toFixed(1)} mm（合格 ${limitOf(told)}），${maybe}` : `${together(bad.map(nameOf))}沒過，${maybe}`;
  const again = { label: "再核對", icon: CircleCheck, onClick: actions.again }, redo = { label: "整關重做", icon: RotateCcw, onClick: actions.redo };
  if (next) return { why, main: { label: words.later, icon: ArrowRight, onClick: actions.later }, extra: [again, redo] };
  if (good.length) return { why, main: { label: `只重做${together(bad.map(nameOf))}`, icon: RotateCcw, onClick: actions.redoPart }, extra: [again, redo] };
  return { why, main: { label: "重做這一關", icon: RotateCcw, onClick: actions.redo }, extra: [again] }; // 全部沒過
}
