import { toJpeg } from "html-to-image";

const JPEG_EXPORT_PIXEL_RATIO = 1.25;
const JPEG_EXPORT_QUALITY = 0.86;

export async function exportElementAsJpeg(element: HTMLElement | null, filename: string) {
  if (!element) return;
  const capture = createExportCaptureNode(element);
  try {
    const dataUrl = await toJpeg(capture.node, {
      cacheBust: true,
      pixelRatio: JPEG_EXPORT_PIXEL_RATIO,
      quality: JPEG_EXPORT_QUALITY,
      filter: (node) => !(node instanceof HTMLElement && node.classList.contains("no-export")),
    });
    const link = document.createElement("a");
    link.download = `${safeFilename(filename)}.jpg`;
    link.href = dataUrl;
    link.click();
  } finally {
    capture.cleanup();
  }
}

export function exportElementAsPdf(element: HTMLElement | null, title: string) {
  if (!element) return;
  const printWindow = window.open("", "_blank", "width=1200,height=900");
  if (!printWindow) return;
  const html = element.outerHTML;
  printWindow.document.write(`<!doctype html>
<html data-theme="${document.documentElement.dataset.theme || "light"}">
<head>
  <meta charset="utf-8" />
  <title>${escapeHtml(title)}</title>
  <style>${collectPageStyles()}</style>
  <style>
    @page { margin: 16mm; }
    html, body { min-width: 0 !important; background: #f7f3eb !important; }
    body { padding: 0 !important; }
    .export-surface { box-shadow: none !important; border-radius: 18px !important; }
    .markdown-table-wrap { overflow: visible !important; max-width: none !important; }
    .markdown-table-wrap table { width: 100% !important; min-width: 100% !important; }
    .no-export { display: none !important; }
  </style>
</head>
<body>
  ${html}
  <script>window.addEventListener("load", () => setTimeout(() => { window.print(); }, 250));</script>
</body>
</html>`);
  printWindow.document.close();
}

function createExportCaptureNode(element: HTMLElement) {
  const clone = element.cloneNode(true) as HTMLElement;
  clone.classList.add("export-capture-root");
  const tableWidth = Math.max(
    0,
    ...Array.from(element.querySelectorAll<HTMLElement>(".markdown-table-wrap")).map((node) => node.scrollWidth),
  );
  const width = Math.ceil(Math.max(element.scrollWidth, element.getBoundingClientRect().width, tableWidth + 48));
  clone.style.width = `${width}px`;
  clone.style.maxWidth = "none";

  const host = document.createElement("div");
  host.style.position = "fixed";
  host.style.left = "-100000px";
  host.style.top = "0";
  host.style.width = `${width}px`;
  host.style.pointerEvents = "none";
  host.appendChild(clone);
  document.body.appendChild(host);
  return {
    node: clone,
    cleanup: () => host.remove(),
  };
}

function collectPageStyles() {
  const chunks: string[] = [];
  for (const sheet of Array.from(document.styleSheets)) {
    try {
      chunks.push(Array.from(sheet.cssRules).map((rule) => rule.cssText).join("\n"));
    } catch {
      if (sheet.href) chunks.push(`@import url("${sheet.href}");`);
    }
  }
  return chunks.join("\n");
}

function safeFilename(value: string) {
  return (value || "export")
    .replace(/[\\/:*?"<>|]+/g, " ")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 90) || "export";
}

function escapeHtml(value: string) {
  return value
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}
