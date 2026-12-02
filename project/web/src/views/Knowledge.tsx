import { useCallback, useEffect, useMemo, useState } from "react";
import {
  askKb,
  deleteKbDoc,
  getKbDocs,
  ingestKbUrl,
  uploadKbDoc,
  type KbAnswer,
  type KbDoc,
} from "../api-studio";
import { fmtTime } from "../audit-labels";
import "../styles-kb.css";

const TYPE_LABEL: Record<string, string> = {
  md: "Markdown",
  txt: "纯文本",
  html: "网页",
  pdf: "PDF",
  docx: "Word",
  csv: "表格",
  xlsx: "Excel",
  url: "网页链接",
};

function fmtBytes(size: number): string {
  if (!size) return "—";
  if (size < 1024) return `${size} B`;
  if (size < 1024 * 1024) return `${(size / 1024).toFixed(1)} KB`;
  return `${(size / 1024 / 1024).toFixed(1)} MB`;
}

function errorText(error: unknown): string {
  const detail = (error as { detail?: unknown })?.detail;
  if (detail && typeof detail === "object" && "message" in detail) {
    return String((detail as { message?: string }).message);
  }
  return error instanceof Error ? error.message : "操作失败";
}

export function Knowledge() {
  const [docs, setDocs] = useState<KbDoc[]>([]);
  const [stats, setStats] = useState({ docs: 0, chunks: 0, chars: 0 });
  const [hasMore, setHasMore] = useState(false);
  const [loadingMore, setLoadingMore] = useState(false);
  const [file, setFile] = useState<File | null>(null);
  const [title, setTitle] = useState("");
  const [url, setUrl] = useState("");
  const [busy, setBusy] = useState<"" | "upload" | "url" | "ask" | "delete">("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [question, setQuestion] = useState("");
  const [answer, setAnswer] = useState<KbAnswer | null>(null);

  const load = useCallback(async () => {
    try {
      const payload = await getKbDocs();
      setDocs(payload.items);
      setStats(payload.stats);
      setHasMore(payload.has_more);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);

  const loadMore = useCallback(async () => {
    if (!hasMore || loadingMore) return;
    setLoadingMore(true);
    try {
      const payload = await getKbDocs(50, docs.length);
      setDocs((prev) => [...prev, ...payload.items]);
      setHasMore(payload.has_more);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setLoadingMore(false);
    }
  }, [hasMore, loadingMore, docs.length]);

  useEffect(() => {
    void load();
  }, [load]);

  const onUpload = async () => {
    if (!file) {
      setError("先选一个文件");
      return;
    }
    setBusy("upload");
    setError("");
    setNotice("");
    try {
      const doc = await uploadKbDoc(file, title);
      setNotice(
        doc.created === false
          ? `《${doc.title}》之前传过，已复用（${doc.chunk_count ?? doc.chunks ?? 0} 块）`
          : `《${doc.title}》入库完成，切成 ${doc.chunk_count ?? 0} 块`,
      );
      setFile(null);
      setTitle("");
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const onIngestUrl = async () => {
    if (!url.trim()) {
      setError("先填网址");
      return;
    }
    setBusy("url");
    setError("");
    setNotice("");
    try {
      const doc = await ingestKbUrl(url.trim(), title);
      setNotice(`《${doc.title}》抓取完成，${doc.chunk_count ?? 0} 块`);
      setUrl("");
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const onAsk = async () => {
    if (!question.trim()) return;
    setBusy("ask");
    setError("");
    try {
      setAnswer(await askKb(question.trim()));
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const onDelete = async (doc: KbDoc) => {
    if (!window.confirm(`删除《${doc.title}》？切好的块会一起删掉。`)) return;
    setBusy("delete");
    setError("");
    try {
      await deleteKbDoc(doc.doc_id);
      setNotice(`已删除《${doc.title}》`);
      await load();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  };

  const chunkHint = useMemo(() => {
    if (!stats.docs) return "还没有资料。先传尺码表、退换货政策、成分说明这类文档。";
    return `${stats.docs} 份资料 · ${stats.chunks} 块 · ${Math.round(stats.chars / 1000)} 千字`;
  }, [stats]);

  return (
    <section className="kbpage">
      <header className="kbpage__head">
        <div>
          <h1>知识库</h1>
          <p className="kbpage__sub">
            把店铺的尺码表、售后政策、成分与洗护说明放进来，问诊时就能带着答案和出处回答。{chunkHint}
          </p>
        </div>
      </header>

      {error ? <div className="kbpage__error">{error}</div> : null}
      {notice ? <div className="kbpage__notice">{notice}</div> : null}

      <div className="kbpage__grid">
        <div className="kbcard">
          <h2>上传资料</h2>
          <p className="kbcard__hint">支持 md / txt / html / pdf / docx / csv / xlsx，单个不超过 10MB；扫描件请先 OCR。</p>
          <label className="kbcard__field">
            <span>文件</span>
            <input
              type="file"
              accept=".md,.markdown,.txt,.text,.html,.htm,.pdf,.docx,.csv,.xlsx"
              onChange={(event) => setFile(event.target.files?.[0] ?? null)}
            />
          </label>
          <label className="kbcard__field">
            <span>标题（可选）</span>
            <input value={title} onChange={(event) => setTitle(event.target.value)} placeholder="不填就用文件名" maxLength={80} />
          </label>
          <button type="button" className="kbcard__btn" onClick={onUpload} disabled={busy === "upload" || !file}>
            {busy === "upload" ? "解析中…" : "上传并入库"}
          </button>

          <h2 className="kbcard__gap">抓取网页</h2>
          <label className="kbcard__field">
            <span>网址</span>
            <input
              value={url}
              onChange={(event) => setUrl(event.target.value)}
              placeholder="https://…"
              onKeyDown={(event) => {
                if (event.key === "Enter") void onIngestUrl();
              }}
            />
          </label>
          <button type="button" className="kbcard__btn kbcard__btn--ghost" onClick={onIngestUrl} disabled={busy === "url"}>
            {busy === "url" ? "抓取中…" : "抓取并入库"}
          </button>
        </div>

        <div className="kbcard">
          <h2>问一问</h2>
          <p className="kbcard__hint">答案只来自上面这些资料，并附上原文片段；没找到就直说没有。</p>
          <label className="kbcard__field">
            <span>问题</span>
            <input
              value={question}
              onChange={(event) => setQuestion(event.target.value)}
              placeholder="例如：尺码该怎么选？"
              maxLength={300}
              onKeyDown={(event) => {
                if (event.key === "Enter") void onAsk();
              }}
            />
          </label>
          <button type="button" className="kbcard__btn" onClick={onAsk} disabled={busy === "ask" || !question.trim()}>
            {busy === "ask" ? "检索中…" : "查找答案"}
          </button>

          {answer ? (
            <div className={`kbanswer kbanswer--${answer.status}`}>
              <p className="kbanswer__text">{answer.answer}</p>
              {answer.citations.length ? (
                <ol className="kbanswer__cites">
                  {answer.citations.map((cite) => (
                    <li key={cite.chunk_id}>
                      <span className="kbanswer__doc">{cite.doc_title}</span>
                      <span className="kbanswer__quote">{cite.quote}</span>
                      <span className="kbanswer__meta">
                        第 {cite.ordinal + 1} 块 · 相关度 {cite.score}
                      </span>
                    </li>
                  ))}
                </ol>
              ) : null}
              <p className="kbanswer__foot">
                检索词：{answer.terms.join(" / ") || "—"} · 由{answer.source === "llm" ? "模型改写" : "原文摘句"}生成
                {answer.note ? ` · ${answer.note}` : ""}
              </p>
            </div>
          ) : null}
        </div>
      </div>

      <div className="kbdocs">
        <div className="kbdocs__head">
          <h2>资料清单</h2>
          <span>{docs.length} 份</span>
        </div>
        {docs.length === 0 ? (
          <p className="kbdocs__empty">还没有资料。</p>
        ) : (
          <table className="kbdocs__table">
            <thead>
              <tr>
                <th>标题</th>
                <th>类型</th>
                <th>块数</th>
                <th>大小</th>
                <th>时间</th>
                <th>操作</th>
              </tr>
            </thead>
            <tbody>
              {docs.map((doc) => (
                <tr key={doc.doc_id}>
                  <td>
                    <b>{doc.title}</b>
                    <span className="kbdocs__ref">{doc.source_ref || "—"}</span>
                  </td>
                  <td>{TYPE_LABEL[doc.source_type] ?? doc.source_type}</td>
                  <td className="kbdocs__num">{doc.chunks ?? 0}</td>
                  <td className="kbdocs__num">{fmtBytes(doc.size_bytes)}</td>
                  <td className="kbdocs__num">{fmtTime(doc.created_at)}</td>
                  <td>
                    <button type="button" className="kbdocs__del" onClick={() => onDelete(doc)} disabled={busy === "delete"}>
                      删除
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
        {hasMore ? (
          <div className="kbdocs__more">
            <button type="button" className="kbdocs__morebtn" disabled={loadingMore} onClick={() => void loadMore()}>
              {loadingMore ? "加载中…" : `加载更多（已显示 ${docs.length} / ${stats.docs}）`}
            </button>
          </div>
        ) : null}
      </div>
    </section>
  );
}
