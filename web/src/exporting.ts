import { toJpeg } from "html-to-image";

const JPEG_EXPORT_PIXEL_RATIO = 1.25;
const JPEG_EXPORT_QUALITY = 0.86;
const MOBILE_JPEG_EXPORT_WIDTH = 430;
const MOBILE_JPEG_EXPORT_PIXEL_RATIO = 2;
const MOBILE_JPEG_EXPORT_QUALITY = 0.84;

export async function exportElementAsJpeg(element: HTMLElement | null, filename: string) {
  await exportElementAsJpegWithMode(element, filename, { mode: "desktop" });
}

export async function exportElementAsMobileJpeg(element: HTMLElement | null, filename: string) {
  await exportElementAsJpegWithMode(element, `${filename} mobile`, { mode: "mobile" });
}

async function exportElementAsJpegWithMode(
  element: HTMLElement | null,
  filename: string,
  options: { mode: "desktop" | "mobile" },
) {
  if (!element) return;
  const capture = createExportCaptureNode(element, options);
  try {
    await capture.ready;
    const width = Math.ceil(capture.node.scrollWidth || capture.node.getBoundingClientRect().width);
    const height = measureVisibleContentHeight(capture.node);
    capture.node.style.height = `${height}px`;
    capture.node.style.overflow = "hidden";
    const dataUrl = await toJpeg(capture.node, {
      cacheBust: true,
      width,
      height,
      pixelRatio: options.mode === "mobile" ? MOBILE_JPEG_EXPORT_PIXEL_RATIO : JPEG_EXPORT_PIXEL_RATIO,
      quality: options.mode === "mobile" ? MOBILE_JPEG_EXPORT_QUALITY : JPEG_EXPORT_QUALITY,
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
    .export-only { display: block !important; }
    details.token-usage-panel:not([open]), details.visual-diagnostics-panel:not([open]) { display: none !important; }
  </style>
</head>
<body>
  ${html}
  <script>window.addEventListener("load", () => setTimeout(() => { window.print(); }, 250));</script>
</body>
</html>`);
  printWindow.document.close();
}

function createExportCaptureNode(element: HTMLElement, options: { mode: "desktop" | "mobile" }) {
  const clone = element.cloneNode(true) as HTMLElement;
  clone.classList.add("export-capture-root");
  if (options.mode === "mobile") clone.classList.add("export-mobile-capture-root");
  pruneCollapsedExportContent(clone);
  const width = options.mode === "mobile" ? MOBILE_JPEG_EXPORT_WIDTH : desktopExportWidth(element);
  clone.style.width = `${width}px`;
  clone.style.maxWidth = "none";
  clone.style.height = "auto";
  clone.style.minHeight = "0";
  clone.style.maxHeight = "none";

  const host = document.createElement("div");
  host.style.position = "fixed";
  host.style.left = "-100000px";
  host.style.top = "0";
  host.style.width = `${width}px`;
  host.style.height = "auto";
  host.style.pointerEvents = "none";
  host.appendChild(clone);
  document.body.appendChild(host);
  const ready = inlineSvgForExport(clone);
  return {
    node: clone,
    ready,
    cleanup: () => host.remove(),
  };
}

function pruneCollapsedExportContent(root: HTMLElement) {
  for (const element of Array.from(root.querySelectorAll<HTMLElement>(".no-export, details.token-usage-panel:not([open]), details.visual-diagnostics-panel:not([open])"))) {
    element.remove();
  }
}

function measureVisibleContentHeight(root: HTMLElement) {
  const rootTop = root.getBoundingClientRect().top;
  let bottom = rootTop;
  for (const child of Array.from(root.children)) {
    if (!(child instanceof HTMLElement)) continue;
    const style = getComputedStyle(child);
    if (style.display === "none" || style.visibility === "hidden") continue;
    bottom = Math.max(bottom, child.getBoundingClientRect().bottom);
  }
  const paddingBottom = Number.parseFloat(getComputedStyle(root).paddingBottom || "0") || 0;
  const measured = bottom > rootTop ? bottom - rootTop + paddingBottom : root.scrollHeight;
  return Math.max(1, Math.ceil(measured));
}

function desktopExportWidth(element: HTMLElement) {
  const tableWidth = Math.max(
    0,
    ...Array.from(element.querySelectorAll<HTMLElement>(".markdown-table-wrap")).map((node) => node.scrollWidth),
  );
  return Math.ceil(Math.max(element.scrollWidth, element.getBoundingClientRect().width, tableWidth + 48));
}

async function inlineSvgForExport(root: HTMLElement) {
  const images: HTMLImageElement[] = [];
  for (const svg of Array.from(root.querySelectorAll<SVGSVGElement>("svg"))) {
    const rect = svg.getBoundingClientRect();
    const viewBox = svg.viewBox.baseVal;
    const width = Math.max(1, Math.ceil(rect.width || viewBox.width || Number(svg.getAttribute("width")) || 1));
    const height = Math.max(1, Math.ceil(rect.height || viewBox.height || Number(svg.getAttribute("height")) || 1));
    const serializedSvg = svg.cloneNode(true) as SVGSVGElement;
    serializedSvg.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    serializedSvg.setAttribute("width", String(width));
    serializedSvg.setAttribute("height", String(height));
    if (!serializedSvg.getAttribute("viewBox") && viewBox.width && viewBox.height) {
      serializedSvg.setAttribute("viewBox", `${viewBox.x} ${viewBox.y} ${viewBox.width} ${viewBox.height}`);
    }
    inlineSvgPathStyles(svg, serializedSvg);

    const image = document.createElement("img");
    image.className = svg.getAttribute("class") || "";
    image.setAttribute("aria-hidden", svg.getAttribute("aria-hidden") || "true");
    image.style.cssText = svg.getAttribute("style") || "";
    image.style.width = `${width}px`;
    image.style.height = `${height}px`;
    image.src = `data:image/svg+xml;charset=utf-8,${encodeURIComponent(new XMLSerializer().serializeToString(serializedSvg))}`;
    svg.replaceWith(image);
    images.push(image);
  }
  await Promise.all(images.map(waitForImage));
}

function inlineSvgPathStyles(sourceSvg: SVGSVGElement, serializedSvg: SVGSVGElement) {
  const sourcePaths = Array.from(sourceSvg.querySelectorAll<SVGPathElement>("path"));
  const serializedPaths = Array.from(serializedSvg.querySelectorAll<SVGPathElement>("path"));
  sourcePaths.forEach((sourcePath, index) => {
    const targetPath = serializedPaths[index];
    if (!targetPath) return;
    const style = getComputedStyle(sourcePath);
    targetPath.setAttribute("fill", style.fill || "none");
    targetPath.setAttribute("stroke", style.stroke || "currentColor");
    targetPath.setAttribute("stroke-width", style.strokeWidth || "2");
    targetPath.setAttribute("stroke-linecap", style.strokeLinecap || "round");
    targetPath.setAttribute("stroke-linejoin", style.strokeLinejoin || "round");
  });
}

function waitForImage(image: HTMLImageElement) {
  if (image.complete) return Promise.resolve();
  if (typeof image.decode === "function") {
    return image.decode().catch(() => undefined);
  }
  return new Promise<void>((resolve) => {
    image.onload = () => resolve();
    image.onerror = () => resolve();
  });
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
