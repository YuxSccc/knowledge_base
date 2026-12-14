import ReactMarkdown from "react-markdown";

export function MarkdownContent({ children }: { children: string }) {
  const blocks = splitMarkdownTables(children || "");
  return (
    <>
      {blocks.map((block, index) => {
        if (block.type === "table") {
          const [header, ...body] = block.rows;
          return (
            <div className="markdown-table-wrap" key={`table-${index}`}>
              <table>
                {block.caption && <caption>{block.caption}</caption>}
                <thead>
                  <tr>{header.map((cell, cellIndex) => <th key={cellIndex}><InlineMarkdown>{cell}</InlineMarkdown></th>)}</tr>
                </thead>
                <tbody>
                  {body.map((row, rowIndex) => (
                    <tr key={rowIndex}>{row.map((cell, cellIndex) => <td key={cellIndex}><InlineMarkdown>{cell}</InlineMarkdown></td>)}</tr>
                  ))}
                </tbody>
              </table>
            </div>
          );
        }
        return (
          <div className="markdown-body">
            <ReactMarkdown>{block.text}</ReactMarkdown>
          </div>
        );
      })}
    </>
  );
}

export function InlineMarkdown({ children }: { children: string }) {
  return <ReactMarkdown components={{ p: ({ children }) => <>{children}</> }}>{children}</ReactMarkdown>;
}

type MarkdownTableBlock = { type: "table"; rows: string[][]; caption?: string };
type MarkdownTextBlock = { type: "markdown"; text: string };
type MarkdownBlock = MarkdownTableBlock | MarkdownTextBlock;

function splitMarkdownTables(text: string): MarkdownBlock[] {
  const lines = text.split(/\r?\n/);
  const blocks: MarkdownBlock[] = [];
  let markdownLines: string[] = [];

  function flushMarkdown() {
    const value = markdownLines.join("\n").trim();
    if (value) blocks.push({ type: "markdown", text: value });
    markdownLines = [];
  }

  for (let index = 0; index < lines.length; index += 1) {
    if (isMarkdownTableStart(lines, index)) {
      const caption = extractTrailingTableCaption(markdownLines);
      flushMarkdown();
      const rows = [parseMarkdownTableRow(lines[index])];
      index += 2;
      while (index < lines.length && looksLikeMarkdownTableRow(lines[index]) && !isMarkdownTableSeparator(lines[index])) {
        rows.push(parseMarkdownTableRow(lines[index]));
        index += 1;
      }
      index -= 1;
      blocks.push({ type: "table", rows: normalizeTableRows(rows), caption });
      continue;
    }
    markdownLines.push(lines[index]);
  }
  flushMarkdown();
  return blocks;
}

function extractTrailingTableCaption(markdownLines: string[]) {
  while (markdownLines.length && !markdownLines[markdownLines.length - 1].trim()) {
    markdownLines.pop();
  }
  const last = markdownLines[markdownLines.length - 1] || "";
  const match = last.match(/^#{4,6}\s+(.+?)\s*$/);
  if (!match) return undefined;
  markdownLines.pop();
  return match[1].trim();
}

function isMarkdownTableStart(lines: string[], index: number) {
  return looksLikeMarkdownTableRow(lines[index]) && isMarkdownTableSeparator(lines[index + 1] || "");
}

function looksLikeMarkdownTableRow(line: string) {
  return line.includes("|") && parseMarkdownTableRow(line).length >= 2;
}

function isMarkdownTableSeparator(line: string) {
  const cells = parseMarkdownTableRow(line);
  return cells.length >= 2 && cells.every((cell) => /^:?-{3,}:?$/.test(cell.replace(/\s+/g, "")));
}

function parseMarkdownTableRow(line: string) {
  return line
    .trim()
    .replace(/^\|/, "")
    .replace(/\|$/, "")
    .split("|")
    .map((cell) => cell.replace(/\\\|/g, "|").trim());
}

function normalizeTableRows(rows: string[][]) {
  const width = Math.max(...rows.map((row) => row.length));
  return rows.map((row) => {
    const next = [...row];
    while (next.length < width) next.push("");
    return next;
  });
}
