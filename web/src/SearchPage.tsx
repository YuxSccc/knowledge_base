import { useEffect, useState } from "react";
import { api } from "./api";
import { parseTextLocation, searchScopeLabels, type SearchScope } from "./FullText";
import { FullTextReader } from "./FullTextReader";
import { FullTextResults } from "./FullTextResults";
import type { LibraryResult } from "./types";
import "./FullText.css";

type Filters = Pick<LibraryResult, "creators" | "source_types" | "source_labels">;

export function SearchPage({ hash }: { hash: string }) {
  const [input, setInput] = useState("");
  const [query, setQuery] = useState("");
  const [scope, setScope] = useState<SearchScope>("note");
  const [source, setSource] = useState("");
  const [creator, setCreator] = useState("");
  const [filters, setFilters] = useState<Filters>();
  const [filterError, setFilterError] = useState("");
  const [offset, setOffset] = useState(0);
  const [refreshIndex, setRefreshIndex] = useState(0);
  const [opened, setOpened] = useState<{ hash: string; query: string; location: string }>();
  const citation = parseTextLocation(hash);
  const hit = opened?.hash === hash ? opened : undefined;
  const loadFilters = !citation || !!opened;

  useEffect(() => {
    if (!loadFilters) return;
    const controller = new AbortController();
    setFilterError("");
    api.items({ page: 1, page_size: 1, source }, controller.signal).then(data => {
      if (!controller.signal.aborted) setFilters(data);
    }).catch(error => {
      if (!controller.signal.aborted) setFilterError(String(error));
    });
    return () => controller.abort();
  }, [source, loadFilters]);

  return (
    <>
      {citation && (
        <FullTextReader key={hash} citation={citation} query={hit?.query} label={hit?.location}
          sourceLabels={filters?.source_labels} returnTo={hit ? "搜索结果" : "Search"}
          onReturn={() => { window.location.hash = "search"; }} />
      )}
      <section className="panel full-text-search" hidden={!!citation} aria-label="全文搜索">
        <div className="panel-title">
          <span>Search</span>
          <span className="subtle">本地全文检索 · 不调用模型</span>
        </div>
        <form role="search" className="full-text-form" onSubmit={event => {
          event.preventDefault();
          setQuery(input.trim());
          setOffset(0);
          setRefreshIndex(index => index + 1);
        }}>
          <input type="search" className="input" aria-label="全文关键词" maxLength={512}
            placeholder="输入关键词，按 Enter 搜索" value={input} onChange={event => {
              setInput(event.target.value);
              if (query !== event.target.value.trim()) setQuery("");
            }} />
          <select className="input" aria-label="搜索范围" value={scope} onChange={event => {
            setScope(event.target.value as SearchScope);
            setOffset(0);
          }}>
            {Object.entries(searchScopeLabels).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
          </select>
          <select className="input" aria-label="来源" value={source} onChange={event => {
            setSource(event.target.value);
            setCreator("");
            setOffset(0);
          }}>
            <option value="">全部来源</option>
            {filters?.source_types.map(type => <option key={type} value={type}>{filters.source_labels[type]}</option>)}
          </select>
          <select className="input" aria-label="作者" value={creator} onChange={event => {
            setCreator(event.target.value);
            setOffset(0);
          }}>
            <option value="">全部作者</option>
            {filters?.creators.map(name => <option key={name} value={name}>{name}</option>)}
          </select>
          <button type="submit" className="primary" disabled={!input.trim()}>搜索</button>
        </form>
        {filterError && <div role="alert" className="error">筛选项加载失败。{filterError}</div>}
        {!query && <p className="full-text-hint">
          多个关键词用空格分隔，同一篇笔记或原文须包含全部关键词。查原话或视频转写时，选择「原文」。
        </p>}
        <FullTextResults query={query} scope={scope} creator={creator} source={source}
          sourceLabels={filters?.source_labels} offset={offset} refreshIndex={refreshIndex} onPage={setOffset}
          onOpen={(href, hit, keyword) => setOpened({ hash: href, query: keyword, location: hit.location })} />
      </section>
    </>
  );
}
