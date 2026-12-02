import { useEffect, useState } from "react";
import type {
  Diagnose,
  DiagnosisCard,
  Digest,
  Evidence,
  FeedbackVerdict,
  Reputation,
} from "../api";
import { getDigest, getReputation, postFeedback } from "../api";
import CreativePanel from "./CreativePanel";
import { byUnit, money, pct, ratio } from "../format";

/** 第二轮复审动作的中文短标签 */
const REPLAN_LABEL: Record<string, string> = {
  upgrade: "升级",
  drop: "撤销",
  demote: "降权",
  skip: "跳过",
};

function EvidenceRow({ ev }: { ev: Evidence }) {
  return (
    <tr>
      <td data-label="证据">
        {ev.display}
        <em>
          {ev.dim_field}「{ev.dim_value}」
        </em>
      </td>
      <td className="num" data-label="基线">
        {byUnit(ev.baseline, ev.unit)}
      </td>
      <td className="num" data-label="当期">
        {byUnit(ev.current, ev.unit)}
      </td>
      <td className={ev.delta_pct !== null && ev.delta_pct < 0 ? "num down" : "num up"} data-label="变化">
        {pct(ev.delta_pct)}
      </td>
      <td className="num" data-label="z">
        {ev.z === null ? "—" : ev.z.toFixed(1)}
      </td>
    </tr>
  );
}

type Improve = { skuId: string; issues: string[] };

function MaterialBlock({ card, onImprove }: { card: DiagnosisCard; onImprove?: (req: Improve) => void }) {
  const block = card.material;
  if (!block) return null;
  const sku = card.scope.dim_value;
  const health = block.score === null ? null : Math.round(block.score * 100);
  const issues = block.findings.map((f) => f.code);
  return (
    <div className="material">
      <img
        className="material__shot"
        src={`/api/images/${sku}?role=main`}
        alt={`${sku} 主图`}
        loading="lazy"
        width={104}
        height={104}
      />
      <div className="material__body">
        <p className="material__head">
          素材检查
          {health === null ? null : <span className="material__score">素材健康 {health}</span>}
          {block.degraded ? <span className="material__warn">已降级</span> : null}
          {onImprove ? (
            <button type="button" className="material__improve" onClick={() => onImprove({ skuId: sku, issues })}>
              生成改进素材
            </button>
          ) : null}
        </p>
        {block.findings.length > 0 ? (
          <ul className="material__list">
            {block.findings.map((f) => (
              <li key={f.code} className={`material__item material__item--${f.severity ?? "medium"}`}>
                <strong>{f.label}</strong>
                {f.detail ? <span>{f.detail}</span> : null}
              </li>
            ))}
          </ul>
        ) : (
          <p className="material__ok">主图没有发现明显素材问题（尺码表、文字占比、场景、水印均合格）。</p>
        )}
        <p className="material__meta">{block.evidence.text}</p>
        {block.compare_summary ? <p className="material__meta">{block.compare_summary}</p> : null}
      </div>
    </div>
  );
}

const FEEDBACK_OPTIONS: { verdict: FeedbackVerdict; label: string; hint: string }[] = [
  { verdict: "correct", label: "对", hint: "确实是这样" },
  { verdict: "wrong", label: "错", hint: "不是这个原因" },
  { verdict: "unclear", label: "说不清", hint: "证据不够，没法判断" },
];

/** 一张卡的「对/错/说不清」：落库后按钮变状态，不刷新页面。 */
function Feedback({ card, asOf }: { card: DiagnosisCard; asOf: string }) {
  const [sent, setSent] = useState<FeedbackVerdict | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const key = card.card_key ?? "";

  const submit = async (verdict: FeedbackVerdict) => {
    if (!key || busy) return;
    setBusy(true);
    setError("");
    try {
      await postFeedback(key, asOf, verdict);
      setSent(verdict);
    } catch (e) {
      setError(e instanceof Error ? e.message : "提交失败");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="dcard__fb">
      <span className="dcard__fbq">这张卡判断得对吗？</span>
      {FEEDBACK_OPTIONS.map((opt) => (
        <button
          key={opt.verdict}
          type="button"
          className={`dxfb dxfb--${opt.verdict}${sent === opt.verdict ? " is-sent" : ""}`}
          title={opt.hint}
          disabled={busy || !key}
          onClick={() => submit(opt.verdict)}
        >
          {sent === opt.verdict ? `已记「${opt.label}」` : opt.label}
        </button>
      ))}
      {error ? <span className="dcard__fberr">{error}</span> : null}
    </div>
  );
}

function DigestBlock({ asOf }: { asOf: string }) {
  const [digest, setDigest] = useState<Digest | null>(null);
  const [error, setError] = useState("");
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    let alive = true;
    getDigest(asOf)
      .then((d) => {
        if (alive) setDigest(d);
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof Error ? e.message : "摘要加载失败");
      });
    return () => {
      alive = false;
    };
  }, [asOf]);

  const copy = async () => {
    if (!digest) return;
    try {
      await navigator.clipboard.writeText(digest.text);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1600);
    } catch {
      setError("浏览器不允许写剪贴板，请手动选中复制");
    }
  };

  return (
    <section className="panel dx-digest">
      <h2>
        今日巡检
        <em className="panel__count">
          {digest ? `新 ${digest.counts.new} · 可确定 ${digest.counts.firm}` : "加载中…"}
        </em>
        {digest ? (
          <button type="button" className="dx-digest__copy" onClick={copy}>
            {copied ? "已复制" : "复制摘要"}
          </button>
        ) : null}
      </h2>
      {error ? <p className="note">{error}</p> : null}
      {digest ? (
        <>
          <pre className="dx-digest__text">{digest.text}</pre>
          {digest.accuracy.total > 0 ? (
            <p className="note">
              近 {digest.accuracy.window_days} 天人工判断 {digest.accuracy.total} 次
              {digest.accuracy.accuracy !== null
                ? `，准确率 ${Math.round(digest.accuracy.accuracy * 100)}%`
                : ""}
            </p>
          ) : (
            <p className="note">还没有人工判断——在下面每张卡上点「对 / 错 / 说不清」，这里就会累计准确率。</p>
          )}
        </>
      ) : null}
    </section>
  );
}

function ReputationBlock({ asOf }: { asOf: string }) {
  const [rep, setRep] = useState<Reputation | null>(null);
  const [error, setError] = useState("");
  const [open, setOpen] = useState(true);

  useEffect(() => {
    let alive = true;
    getReputation(asOf)
      .then((r) => {
        if (alive) {
          setRep(r);
          setError("");
        }
      })
      .catch((e: unknown) => {
        if (alive) setError(e instanceof Error ? e.message : "口碑观察加载失败");
      });
    return () => {
      alive = false;
    };
  }, [asOf]);

  if (error) return null;
  if (!rep) return null;
  // 没数据就整块不出，避免在演示日刷一排「无」
  if (rep.count === 0 && !open) return null;

  return (
    <section className="panel dx-rep">
      <h2>
        口碑观察
        <em className="panel__count">仅供参考 · {rep.count} 个 SKU</em>
        <button type="button" className="dx-rep__toggle" onClick={() => setOpen((v) => !v)}>
          {open ? "收起" : "展开"}
        </button>
      </h2>
      {open ? (
        <>
          <p className="dx-rep__hint">{rep.disclaimer}</p>
          {rep.count === 0 ? (
            <p className="note">
              近 {rep.window_days} 天没有「评价量够、评分明显下滑」的 SKU
              （门槛：≥{rep.min_reviews} 条评价、跌幅 ≥{Math.round(rep.min_drop * 10) / 10} 分）。
            </p>
          ) : (
            <table className="dx-rep__table">
              <thead>
                <tr>
                  <th>商品</th>
                  <th className="num">评分（前 → 近）</th>
                  <th className="num">跌幅</th>
                  <th className="num">评价数</th>
                </tr>
              </thead>
              <tbody>
                {rep.items.map((item) => (
                  <tr key={item.sku_id}>
                    <td data-label="商品">
                      <b>{item.title || item.sku_id}</b>
                      <em>{item.sku_id}</em>
                    </td>
                    <td className="num" data-label="评分">
                      {item.rating_before.toFixed(2)} → {item.rating_now.toFixed(2)}
                    </td>
                    <td className="num down" data-label="跌幅">
                      -{item.drop.toFixed(2)}
                    </td>
                    <td className="num" data-label="评价数">
                      {item.reviews_now} / {item.reviews_before}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </>
      ) : null}
    </section>
  );
}

function Card({
  card,
  rank,
  asOf,
  onImprove,
}: {
  card: DiagnosisCard;
  rank: number;
  asOf: string;
  onImprove?: (req: Improve) => void;
}) {
  return (
    <article className="dcard">
      <header className="dcard__head">
        <span className={`chip chip--${card.severity}`}>{card.code}</span>
        <div>
          <h3>{card.title}</h3>
          <p className="dcard__scope">
            <span className="dcard__rank">{String(rank).padStart(2, "0")}</span>
            {card.scope.dim_label}「{card.scope.dim_value}」 · 置信度 {Math.round(card.confidence * 100)}% · 主症状{" "}
            {card.primary_metric}
            {card.replan ? (
              <span className={`replan-tag replan-tag--${card.replan.action}`}>
                {" "}
                复审 {REPLAN_LABEL[card.replan.action] ?? card.replan.action}
              </span>
            ) : null}
            {card.wording ? (
              <span className={`dcard__wording dcard__wording--${card.wording.tier}`} title={card.wording.hint}>
                {card.wording.label}
              </span>
            ) : null}
          </p>
        </div>
        <p className="dcard__impact">
          {card.gmv_impact === null ? "—" : money(card.gmv_impact)}
          <em>{card.impact_share === null ? "" : `占整体降幅 ${ratio(Math.abs(card.impact_share), 0)}`}</em>
        </p>
      </header>

      <p className="dcard__narrative">{card.narrative}</p>

      <MaterialBlock card={card} onImprove={onImprove} />

      <div className="table-wrap" role="region" aria-label={`${card.title} 的证据`} tabIndex={0}>
        <table className="evidence">
          <caption className="sr-only">
            {card.title}（{card.scope.dim_label}「{card.scope.dim_value}」）的证据：基线、当期、变化与 z 值
          </caption>
          <thead>
            <tr>
              <th scope="col">证据（指标 · 维度）</th>
              <th scope="col" className="num">
                基线
              </th>
              <th scope="col" className="num">
                当期
              </th>
              <th scope="col" className="num">
                变化
              </th>
              <th scope="col" className="num">
                z
              </th>
            </tr>
          </thead>
          <tbody>
            {card.evidence.map((ev) => (
              <EvidenceRow key={`${ev.metric}-${ev.dim_field}-${ev.dim_value}`} ev={ev} />
            ))}
          </tbody>
        </table>
      </div>

      {card.candidates.length > 1 ? (
        <p className="dcard__alt">
          备选：
          {card.candidates
            .slice(1)
            .map((c) => `${c.code} ${c.title} ${Math.round(c.confidence * 100)}%`)
            .join(" · ")}
        </p>
      ) : null}

      <Feedback card={card} asOf={asOf} />

      {card.caveats.length > 0 ? (
        <ul className="caveats">
          {card.caveats.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </ul>
      ) : null}
    </article>
  );
}

export default function Diagnosis({
  diagnose,
  onApplied,
}: {
  diagnose: Diagnose;
  onApplied?: (actionId: string) => void;
}) {
  const { gmv, funnel, cards, meta } = diagnose;
  const asOf = diagnose.as_of;
  const critic = meta.critic ?? null;
  const [creative, setCreative] = useState<Improve | null>(null);

  return (
    <>
      <DigestBlock asOf={asOf} />
      <ReputationBlock asOf={asOf} />

      <section className="panel">
        <h2>成交额恒等式</h2>
        <p className="panel__lead">{gmv.summary}</p>
        <ul className="factors">
          {gmv.factors.map((f) => (
            <li key={f.name}>
              <span className="factors__name">{f.display}</span>
              <span className="factors__rel">{pct(f.rel * 100)}</span>
              <span className="factors__money">{money(f.money_contrib)}</span>
            </li>
          ))}
        </ul>
        <p className="note">
          口径校验：因子连乘与成交额差 {ratio(gmv.identity_gap_pct, 3)}，链式增量残差 {money(gmv.residual_money)}
        </p>
      </section>

      <section className="panel">
        <h2>转化漏斗</h2>
        <p className="panel__lead">{funnel.summary}</p>
        <ol className="funnel">
          {funnel.steps.map((s) => (
            <li key={s.name}>
              <span className="funnel__name">{s.display}</span>
              <span className="funnel__rate">{ratio(s.rate_cur, 3)}</span>
              <span className={s.rate_rel < 0 ? "funnel__rel down" : "funnel__rel up"}>{pct(s.rate_rel * 100)}</span>
            </li>
          ))}
        </ol>
      </section>

      <section className="panel">
        <h2>
          诊断卡
          <em className="panel__count">共 {cards.length} 张</em>
        </h2>
        {cards.length === 0 ? <p className="note">本期没有达到阈值的异常，店铺状态平稳。</p> : null}
        <div className="dcards">
          {cards.map((c, i) => (
            <Card key={c.card_id} card={c} rank={i + 1} asOf={asOf} onImprove={setCreative} />
          ))}
        </div>
        {critic ? (
          <p className="note">
            反方审查：已复审 {critic.checked} 张（成立 {critic.support} / 存疑 {critic.weaken} / 撤销 {critic.reject}）
            {critic.replan?.enabled
              ? ` · 第二轮（${critic.replan.days} 天窗口）升级 ${critic.replan.upgrade}、撤掉 ${critic.replan.drop}、降权 ${critic.replan.demote}`
              : " · 第二轮已关闭"}
            {critic.replan?.degraded ? " · 复检降级" : ""}
          </p>
        ) : null}
        <p className="note">
          引擎 {meta.engine} · 扫描 {meta.points} 个异常点 / {meta.groups} 组 · 耗时 {meta.elapsed_ms.toFixed(0)}ms
          {meta.promo_share ? ` · 促销偏斜 ${meta.promo_share.skew.toFixed(2)}` : ""}
        </p>
      </section>

      {creative ? (
        <CreativePanel
          skuId={creative.skuId}
          issues={creative.issues}
          onClose={() => setCreative(null)}
          onApplied={(actionId) => {
            setCreative(null);
            onApplied?.(actionId);
          }}
        />
      ) : null}
    </>
  );
}
