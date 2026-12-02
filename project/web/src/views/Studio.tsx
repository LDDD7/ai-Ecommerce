/** Studio 工作台：一张工单从「要什么」到「上架草稿」的全过程都在这一个页面里。 */

import { useCallback, useEffect, useMemo, useState } from "react";
import {
  type Asset,
  type Brief,
  type ComplianceCheck,
  type CopyDraft,
  type Listing,
  acceptAsset,
  assetFileUrl,
  copyBrief,
  createBrief,
  createListing,
  listAssets,
  listingCsvUrl,
  listBriefs,
  listListings,
  patchListing,
  runBrief,
} from "../api-studio";
import "../styles-studio.css";

const FIX_OPTIONS: { code: string; label: string }[] = [
  { code: "NO_SIZE_CHART", label: "缺尺码表" },
  { code: "TEXT_HEAVY", label: "文字占比偏高" },
  { code: "PLAIN_WHITE", label: "纯白底无场景" },
  { code: "WATERMARK", label: "主图有水印" },
  { code: "COLLAGE", label: "拼接图" },
  { code: "NO_MODEL", label: "无模特上身" },
];

const BRIEF_STATUS: Record<string, string> = {
  draft: "待生成",
  planned: "已规划",
  generating: "出图中",
  reviewing: "质检中",
  ready: "可上架",
  failed: "失败",
};

const VERDICT: Record<string, string> = { pass: "通过", warn: "有提醒", fail: "不通过" };

function errorText(error: unknown): string {
  if (error instanceof Error) return error.message;
  return "操作失败，请稍后再试";
}

export function Studio() {
  const [briefs, setBriefs] = useState<Brief[]>([]);
  const [listings, setListings] = useState<Listing[]>([]);
  const [selected, setSelected] = useState<Brief | null>(null);
  const [assets, setAssets] = useState<Asset[]>([]);

  const [skuId, setSkuId] = useState("SKU0001");
  const [goal, setGoal] = useState("换一张主图：补尺码表，文字别太多");
  const [style, setStyle] = useState("");
  const [fixes, setFixes] = useState<string[]>(["NO_SIZE_CHART", "TEXT_HEAVY"]);

  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [note, setNote] = useState("");

  const [draft, setDraft] = useState<CopyDraft | null>(null);
  const [title, setTitle] = useState("");
  const [description, setDescription] = useState("");
  const [price, setPrice] = useState("");
  const [stock, setStock] = useState("100");
  const [compliance, setCompliance] = useState<ComplianceCheck[] | null>(null);

  const imageAssets = useMemo(
    () => assets.filter((item) => item.kind === "image" && item.status !== "rejected"),
    [assets],
  );

  const refreshLists = useCallback(async () => {
    try {
      const [briefPayload, listingPayload] = await Promise.all([listBriefs(30), listListings(50)]);
      setBriefs(briefPayload.items);
      setListings(listingPayload.items);
    } catch (err) {
      setError(errorText(err));
    }
  }, []);

  useEffect(() => {
    void refreshLists();
  }, [refreshLists]);

  const loadAssets = useCallback(async (briefId: string) => {
    const payload = await listAssets(briefId);
    setAssets(payload.items);
    const copy = payload.items.find((item) => item.kind === "copy");
    const nextDraft = copy?.meta?.draft ?? null;
    setDraft(nextDraft);
    setTitle(nextDraft?.title ?? "");
    setDescription(nextDraft?.description ?? "");
    setCompliance(null);
  }, []);

  const pickBrief = useCallback(
    async (brief: Brief) => {
      setSelected(brief);
      setNote("");
      setError("");
      try {
        await loadAssets(brief.brief_id);
      } catch (err) {
        setError(errorText(err));
      }
    },
    [loadAssets],
  );

  const submitBrief = useCallback(async () => {
    if (!skuId.trim() || !goal.trim()) {
      setError("商品编号和「想做什么」都要填");
      return;
    }
    setBusy("brief");
    setError("");
    try {
      const constraints: Record<string, unknown> = { must_fix: fixes };
      const created = await createBrief({ sku_id: skuId.trim(), goal: goal.trim(), style, constraints });
      await refreshLists();
      const brief: Brief = {
        brief_id: created.brief_id,
        sku_id: skuId.trim(),
        goal: goal.trim(),
        channel: "",
        style,
        size: 800,
        constraints,
        status: "draft",
        created_at: "",
      };
      await pickBrief(brief);
      setNote("工单已建；点右边的「生成主图」。");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }, [fixes, goal, pickBrief, refreshLists, skuId, style]);

  const run = useCallback(async () => {
    if (!selected) return;
    setBusy("run");
    setError("");
    setNote("");
    try {
      const out = await runBrief(selected.brief_id);
      await loadAssets(selected.brief_id);
      await refreshLists();
      setNote(`出图完成：质检 ${VERDICT[out.verdict] ?? out.verdict}，得分 ${out.score.toFixed(2)}`);
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }, [loadAssets, refreshLists, selected]);

  const writeCopy = useCallback(async () => {
    if (!selected) return;
    setBusy("copy");
    setError("");
    try {
      const out = await copyBrief(selected.brief_id, imageAssets[0]?.asset_id ?? "");
      await loadAssets(selected.brief_id);
      setDraft(out.copy);
      setTitle(out.copy.title);
      setDescription(out.copy.description);
      setNote(out.copy.source === "llm" ? "文案由模型改写" : "文案由规则生成");
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }, [imageAssets, loadAssets, selected]);

  const buildListing = useCallback(async () => {
    if (!selected) return;
    setBusy("listing");
    setError("");
    setCompliance(null);
    try {
      const out = await createListing(selected.brief_id, {
        asset_id: imageAssets[0]?.asset_id ?? "",
        price: price.trim() ? Number(price) : null,
        stock: Number(stock || 0),
        title: title.trim() || undefined,
        description: description.trim() || undefined,
      });
      setCompliance(out.compliance.checks);
      await refreshLists();
      await loadAssets(selected.brief_id);
      setNote(`上架草稿已生成（合规${VERDICT[out.compliance.verdict] ?? out.compliance.verdict}）`);
    } catch (err) {
      const detail = (err as { detail?: { report?: { checks?: ComplianceCheck[] }; message?: string } }).detail;
      if (detail?.report?.checks) {
        setCompliance(detail.report.checks);
        setError(detail.message ?? "合规检查没通过");
      } else {
        setError(errorText(err));
      }
    } finally {
      setBusy("");
    }
  }, [description, imageAssets, loadAssets, price, refreshLists, selected, stock, title]);

  const accept = useCallback(async () => {
    const asset = imageAssets[0];
    if (!asset) return;
    setBusy("accept");
    try {
      const out = await acceptAsset(asset.asset_id, "工作台采纳");
      setNote(`已提交待审动作：${out.action.action_id}`);
      await loadAssets(asset.brief_id);
      await refreshLists();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setBusy("");
    }
  }, [imageAssets, loadAssets, refreshLists]);

  const currentListings = useMemo(
    () => (selected ? listings.filter((item) => item.brief_id === selected.brief_id) : []),
    [listings, selected],
  );
  const latestImage = imageAssets[0];

  return (
    <div className="st">
      <section className="st-hero">
        <div>
          <h1>内容生产</h1>
          <p>一张工单 → 主图 → 文案 → 合规 → 上架草稿。生成的图是示意级，可下载 CSV 交给平台。</p>
        </div>
      </section>

      {error ? <div className="st-banner st-banner--bad">{error}</div> : null}
      {note ? <div className="st-banner st-banner--ok">{note}</div> : null}

      <div className="st-grid">
        <aside className="st-side">
          <section className="st-card">
            <h2>新建工单</h2>
            <label className="st-field">
              <span>商品编号</span>
              <input value={skuId} onChange={(event) => setSkuId(event.target.value)} placeholder="SKU0001" list="st-skus" />
              <datalist id="st-skus">
                <option value="SKU0001" />
                <option value="SKU0292" />
                <option value="SKU0013" />
                <option value="SKU0012" />
              </datalist>
            </label>
            <label className="st-field">
              <span>想做什么</span>
              <textarea value={goal} onChange={(event) => setGoal(event.target.value)} rows={2} />
            </label>
            <label className="st-field">
              <span>款式（可留空）</span>
              <input value={style} onChange={(event) => setStyle(event.target.value)} placeholder="甜美 / 通勤 / 度假" />
            </label>
            <div className="st-fixes">
              <span>要修的问题</span>
              {FIX_OPTIONS.map((option) => (
                <label key={option.code} className={fixes.includes(option.code) ? "st-chip st-chip--on" : "st-chip"}>
                  <input
                    type="checkbox"
                    checked={fixes.includes(option.code)}
                    onChange={(event) =>
                      setFixes((prev) =>
                        event.target.checked ? [...prev, option.code] : prev.filter((code) => code !== option.code),
                      )
                    }
                  />
                  {option.label}
                </label>
              ))}
            </div>
            <button className="st-btn st-btn--primary" onClick={submitBrief} disabled={busy === "brief"}>
              {busy === "brief" ? "创建中…" : "建工单"}
            </button>
          </section>

          <section className="st-card">
            <h2>最近的工单</h2>
            <ul className="st-briefs">
              {briefs.map((brief) => (
                <li key={brief.brief_id}>
                  <button
                    className={selected?.brief_id === brief.brief_id ? "st-brief st-brief--on" : "st-brief"}
                    onClick={() => void pickBrief(brief)}
                  >
                    <b>{brief.sku_id}</b>
                    <span>{brief.goal}</span>
                    <em>{BRIEF_STATUS[brief.status] ?? brief.status}</em>
                  </button>
                </li>
              ))}
              {briefs.length === 0 ? <li className="st-empty">还没有工单</li> : null}
            </ul>
          </section>
        </aside>

        <main className="st-main">
          {!selected ? (
            <section className="st-card st-placeholder">
              <h2>先建一张工单</h2>
              <p>左边填商品编号与目标（例如「补尺码表、文字别太多」），然后在这里点「生成主图」。</p>
            </section>
          ) : (
            <>
              <section className="st-card">
                <header className="st-row">
                  <div>
                    <h2>
                      {selected.sku_id} · {BRIEF_STATUS[selected.status] ?? selected.status}
                    </h2>
                    <p className="st-muted">{selected.goal}</p>
                  </div>
                  <div className="st-actions">
                    <button className="st-btn" onClick={run} disabled={busy === "run"}>
                      {busy === "run" ? "出图中…" : "生成主图"}
                    </button>
                    <button className="st-btn" onClick={writeCopy} disabled={busy === "copy"}>
                      {busy === "copy" ? "生成中…" : draft ? "重新生成文案" : "生成文案"}
                    </button>
                  </div>
                </header>

                {latestImage ? (
                  <div className="st-preview">
                    <img src={assetFileUrl(latestImage.asset_id)} alt="生成的主图" />
                    <div className="st-preview__meta">
                      <span>文字占比 {fmtPct(latestImage.meta.measured?.text_coverage)}</span>
                      <span>尺码表 {latestImage.meta.measured?.has_size_chart ? "有" : "无"}</span>
                      <span>水印 {latestImage.meta.measured?.has_watermark ? "有" : "无"}</span>
                      <button className="st-btn st-btn--ghost" onClick={accept} disabled={busy === "accept"}>
                        采纳并提交审批
                      </button>
                    </div>
                  </div>
                ) : (
                  <p className="st-empty">还没有主图——点「生成主图」跑一遍（本地合成，不需要联网）。</p>
                )}
              </section>

              <section className="st-card">
                <h2>文案</h2>
                {draft ? (
                  <>
                    <label className="st-field">
                      <span>标题（{title.length}/60）</span>
                      <input value={title} maxLength={60} onChange={(event) => setTitle(event.target.value)} />
                    </label>
                    <ul className="st-bullets">
                      {draft.bullets.map((line) => (
                        <li key={line}>{line}</li>
                      ))}
                    </ul>
                    <label className="st-field">
                      <span>描述（{description.length}/800）</span>
                      <textarea value={description} rows={5} onChange={(event) => setDescription(event.target.value)} />
                    </label>
                    <p className="st-muted">关键词：{draft.keywords.join(" / ")}</p>
                  </>
                ) : (
                  <p className="st-empty">还没有文案——点右上「生成文案」，规则版直接出稿，有 key 时再让模型润色。</p>
                )}
              </section>

              <section className="st-card">
                <h2>上架草稿</h2>
                <div className="st-inline">
                  <label className="st-field st-field--sm">
                    <span>售价（元）</span>
                    <input value={price} onChange={(event) => setPrice(event.target.value)} placeholder="用商品档案价" inputMode="decimal" />
                  </label>
                  <label className="st-field st-field--sm">
                    <span>库存</span>
                    <input value={stock} onChange={(event) => setStock(event.target.value)} inputMode="numeric" />
                  </label>
                  <button className="st-btn st-btn--primary" onClick={buildListing} disabled={busy === "listing" || !latestImage}>
                    {busy === "listing" ? "检查中…" : "生成草稿（跑合规）"}
                  </button>
                </div>

                {compliance ? (
                  <ul className="st-checks">
                    {compliance.length === 0 ? <li className="st-check st-check--ok">合规检查通过</li> : null}
                    {compliance.map((item) => (
                      <li key={`${item.code}-${item.text}`} className={item.level === "fail" ? "st-check st-check--bad" : "st-check st-check--warn"}>
                        <b>{item.level === "fail" ? "必须改" : "提醒"}</b>
                        <span>{item.text}</span>
                        <em>{whereText(item.where)}</em>
                      </li>
                    ))}
                  </ul>
                ) : null}

                {currentListings.length > 0 ? (
                  <table className="st-table">
                    <thead>
                      <tr>
                        <th>标题</th>
                        <th>价格</th>
                        <th>合规</th>
                        <th>状态</th>
                        <th>操作</th>
                      </tr>
                    </thead>
                    <tbody>
                      {currentListings.map((item) => (
                        <tr key={item.listing_id}>
                          <td>{item.title}</td>
                          <td>{item.price == null ? "—" : `¥${item.price.toFixed(2)}`}</td>
                          <td>{VERDICT[item.compliance?.verdict ?? ""] ?? "—"}</td>
                          <td>{item.status === "ready" ? "已就绪" : item.status === "exported" ? "已导出" : "草稿"}</td>
                          <td className="st-ops">
                            <a className="st-link" href={listingCsvUrl(item.listing_id)}>
                              下载 CSV
                            </a>
                            {item.status === "draft" ? (
                              <button className="st-link" onClick={() => void patchListing(item.listing_id, "ready").then(refreshLists)}>
                                标记就绪
                              </button>
                            ) : null}
                          </td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                ) : (
                  <p className="st-empty">还没有上架草稿。填好售价/库存后点「生成草稿」——合规不过会当场列出要改的话。</p>
                )}
              </section>
            </>
          )}
        </main>
      </div>
    </div>
  );
}

function fmtPct(value: unknown): string {
  return typeof value === "number" ? `${Math.round(value * 100)}%` : "—";
}

function whereText(where: string): string {
  const map: Record<string, string> = {
    title: "标题",
    bullets: "卖点",
    description: "描述",
    keywords: "关键词",
    price: "价格",
    image: "主图",
  };
  return map[where] ?? where;
}
