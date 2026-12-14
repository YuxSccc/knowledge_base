import React, { useState } from "react";
import { exportElementAsJpeg, exportElementAsMobileJpeg, exportElementAsPdf } from "./exporting";

export function ExportActions({
  label,
  filename,
  targetRef,
}: {
  label: string;
  filename: string;
  targetRef: React.RefObject<HTMLElement | null>;
}) {
  const [busy, setBusy] = useState<"jpg" | "mobile-jpg" | "pdf" | null>(null);
  async function exportJpeg() {
    setBusy("jpg");
    try {
      await exportElementAsJpeg(targetRef.current, filename);
    } finally {
      setBusy(null);
    }
  }
  async function exportMobileJpeg() {
    setBusy("mobile-jpg");
    try {
      await exportElementAsMobileJpeg(targetRef.current, filename);
    } finally {
      setBusy(null);
    }
  }
  function exportPdf() {
    setBusy("pdf");
    try {
      exportElementAsPdf(targetRef.current, filename);
    } finally {
      window.setTimeout(() => setBusy(null), 400);
    }
  }
  return (
    <div className="export-actions no-export" aria-label={label}>
      <span>{label}</span>
      <button className="ghost" disabled={!!busy} onClick={exportJpeg}>{busy === "jpg" ? "Exporting..." : "JPG"}</button>
      <button className="ghost" disabled={!!busy} onClick={exportMobileJpeg}>{busy === "mobile-jpg" ? "Exporting..." : "Mobile JPG"}</button>
      <button className="ghost" disabled={!!busy} onClick={exportPdf}>{busy === "pdf" ? "Opening..." : "PDF"}</button>
    </div>
  );
}

export function ExportDisclaimer() {
  return (
    <section className="export-disclaimer export-only" aria-label="免责声明">
      <div className="export-disclaimer-kicker">Disclaimer</div>
      <p className="export-disclaimer-copy">
        本内容基于公开资料、用户上传资料或会议/视频转写内容自动整理生成，可能包含 AI 摘要、转写误差、识别误差或信息遗漏，仅供学习、研究和信息归档参考。<br />
        本内容可能包含对第三方公开资料、音视频、会议纪要或用户上传材料的摘要与转述，不代表开发者、整理者或原作者的立场，相关原始内容的著作权及其他权利归原权利人所有。本内容不替代原文、原视频或原始报告。引用、转述或展示相关内容时，请优先查阅并遵守原始来源的版权声明、转载规则和授权要求。如权利人认为本内容存在不当使用，请联系删除或调整。<br />
        本内容仅供接收方内部学习、研究和交流使用。未经整理者及相关权利人许可，请勿公开发布、转载、改编、售卖，或以任何可能替代原始内容、影响原始内容正常传播和商业价值的方式进行二次传播。<br />
        本内容不构成任何证券、基金、期货、商品、数字资产或其他投资标的的投资建议、买卖推荐、报价邀请、收益承诺或交易依据，也未考虑任何读者的具体财务状况、投资目标、投资期限和风险承受能力。市场价格可能受宏观经济、政策监管、利率、汇率、信用、流动性、公司经营、地缘政治及其他不可预见因素影响而波动，投资可能发生本金损失。过往表现、历史数据或他人观点不代表未来结果，因使用本内容产生的任何直接或间接后果，整理者不承担责任。
      </p>
    </section>
  );
}
