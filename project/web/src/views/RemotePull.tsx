import { useCallback, useEffect, useState } from "react";

import { ApiError } from "../api";
import {
  getProfiles,
  pullRemote,
  saveProfileConfig,
  type IngestProfile,
  type PullResult,
} from "../api-ingest";

type Draft = { vars: Record<string, string>; secrets: Record<string, string> };

function messageOf(error: unknown): string {
  return error instanceof ApiError ? error.message : String(error);
}

function draftOf(profile: IngestProfile): Draft {
  const vars: Record<string, string> = {};
  for (const item of profile.vars) vars[item.name] = item.value ?? "";
  const secrets: Record<string, string> = {};
  for (const item of profile.secrets) secrets[item.name] = "";
  return { vars, secrets };
}

function ResultBox({ result }: { result: PullResult }) {
  return (
    <div className="im-remote__result">
      <div className="im-remote__nums">
        <span>
          拉到 <b>{result.fetched}</b> 条
        </span>
        <span>
          可写入 <b>{result.rows}</b> 行
        </span>
        {result.dropped > 0 ? <span className="im-remote__warn">丢弃 {result.dropped}</span> : null}
        <span>
          {result.pages} 页 / {result.requests} 次请求 / {Math.round(result.elapsed_ms)}ms
        </span>
      </div>
      {result.run ? (
        <p className="im-remote__done">
          已写入批次 {result.run.run_id}：新增 {result.run.inserted} / 变更 {result.run.updated} / 无变化{" "}
          {result.run.unchanged}
        </p>
      ) : null}
      {result.reason ? <p className="im-remote__warn">{result.reason}</p> : null}
      {result.errors.length > 0 ? (
        <details className="im-remote__errors">
          <summary>有 {result.errors.length} 类行被丢弃</summary>
          <ul>
            {result.errors.map((line) => (
              <li key={line}>{line}</li>
            ))}
          </ul>
        </details>
      ) : null}
      {result.sample.length > 0 ? (
        <details className="im-remote__sample">
          <summary>看前 {Math.min(3, result.sample.length)} 行映射结果</summary>
          <pre>{JSON.stringify(result.sample, null, 2)}</pre>
        </details>
      ) : null}
    </div>
  );
}

export function RemotePull() {
  const [profiles, setProfiles] = useState<IngestProfile[]>([]);
  const [drafts, setDrafts] = useState<Record<string, Draft>>({});
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [note, setNote] = useState<string | null>(null);
  const [results, setResults] = useState<Record<string, PullResult>>({});
  const [openId, setOpenId] = useState<string | null>(null);

  const load = useCallback(async () => {
    try {
      const payload = await getProfiles();
      setProfiles(payload.items);
      setDrafts((prev) => {
        const next: Record<string, Draft> = {};
        for (const item of payload.items) next[item.id] = prev[item.id] ?? draftOf(item);
        return next;
      });
    } catch (err) {
      setError(messageOf(err));
    }
  }, []);

  useEffect(() => {
    void load();
  }, [load]);

  const patch = (id: string, part: keyof Draft, name: string, value: string) => {
    setDrafts((prev) => ({
      ...prev,
      [id]: { ...prev[id], [part]: { ...prev[id]?.[part], [name]: value } },
    }));
  };

  const save = async (profile: IngestProfile) => {
    const draft = drafts[profile.id];
    if (!draft) return;
    setBusy(`${profile.id}:save`);
    setError(null);
    setNote(null);
    try {
      const updated = await saveProfileConfig(profile.id, draft);
      setDrafts((prev) => ({ ...prev, [profile.id]: draftOf(updated) }));
      setProfiles((prev) => prev.map((item) => (item.id === updated.id ? updated : item)));
      setNote(
        updated.ready
          ? `${updated.label}：配置已保存，可以试拉了`
          : `${updated.label}：还缺 ${updated.missing.join("、")}`,
      );
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(null);
    }
  };

  const runPull = async (profile: IngestProfile, dryRun: boolean) => {
    setBusy(`${profile.id}:${dryRun ? "dry" : "commit"}`);
    setError(null);
    setNote(null);
    try {
      const result = await pullRemote({
        profile_id: profile.id,
        dataset: profile.datasets[0] ?? "orders",
        dry_run: dryRun,
        max_pages: dryRun ? 1 : 5,
        vars: drafts[profile.id]?.vars ?? {},
      });
      setResults((prev) => ({ ...prev, [profile.id]: result }));
      setNote(
        dryRun
          ? `${profile.label}：拉到 ${result.fetched} 条，可写入 ${result.rows} 行（还没写库）`
          : `${profile.label}：已写入 ${result.run?.rows_written ?? result.rows} 行`,
      );
    } catch (err) {
      setError(messageOf(err));
    } finally {
      setBusy(null);
    }
  };

  if (profiles.length === 0 && !error) return null;

  return (
    <div className="im-card im-remote">
      <div className="im-card__head">
        <h2>平台直连</h2>
        <span className="im-card__hint">
          不用手工导出：填好店铺域名和密钥，系统按配置去拉，先预览再写库
        </span>
      </div>

      {error ? <p className="im-error">{error}</p> : null}
      {note ? <p className="im-remote__note">{note}</p> : null}

      {profiles.map((profile) => {
        const draft = drafts[profile.id] ?? draftOf(profile);
        const result = results[profile.id];
        const open = openId === profile.id;
        return (
          <div key={profile.id} className={`im-remote__row ${open ? "is-open" : ""}`}>
            <button type="button" className="im-remote__head" onClick={() => setOpenId(open ? null : profile.id)}>
              <span className="im-remote__name">{profile.label}</span>
              <span className={`im-remote__pill ${profile.ready ? "is-ready" : "is-missing"}`}>
                {profile.ready ? "可连接" : `缺 ${profile.missing.join("、")}`}
              </span>
              <span className="im-remote__url">{profile.base_url}</span>
              <span className="im-remote__toggle">{open ? "收起" : "配置"}</span>
            </button>

            {open ? (
              <div className="im-remote__body">
                <div className="im-remote__fields">
                  {profile.vars.map((item) => (
                    <label key={item.name} className="im-remote__field">
                      <span>{item.label}</span>
                      <input
                        value={draft.vars[item.name] ?? ""}
                        onChange={(event) => patch(profile.id, "vars", item.name, event.target.value)}
                        placeholder={item.hint ?? ""}
                        aria-label={item.label}
                      />
                    </label>
                  ))}
                  {profile.secrets.map((item) => (
                    <label key={item.name} className="im-remote__field">
                      <span>
                        {item.label}
                        {item.configured ? <em className="im-remote__saved">已保存 {item.masked}</em> : null}
                      </span>
                      <input
                        type="password"
                        value={draft.secrets[item.name] ?? ""}
                        onChange={(event) => patch(profile.id, "secrets", item.name, event.target.value)}
                        placeholder={item.configured ? "留空表示不修改" : "填一次，之后只显示掩码"}
                        aria-label={item.label}
                      />
                    </label>
                  ))}
                </div>

                <div className="im-remote__actions">
                  <button
                    type="button"
                    className="im-btn im-btn--ghost"
                    onClick={() => void save(profile)}
                    disabled={busy !== null}
                  >
                    {busy === `${profile.id}:save` ? "保存中…" : "保存配置"}
                  </button>
                  <button
                    type="button"
                    className="im-btn"
                    onClick={() => void runPull(profile, true)}
                    disabled={busy !== null}
                  >
                    {busy === `${profile.id}:dry` ? "拉取中…" : "试拉（不写库）"}
                  </button>
                  <button
                    type="button"
                    className="im-btn im-btn--ghost"
                    onClick={() => void runPull(profile, false)}
                    disabled={busy !== null || !result || result.rows === 0}
                    title={result ? "把刚才预览到的行写入库（可撤销）" : "先试拉一次，再确认写入"}
                  >
                    {busy === `${profile.id}:commit` ? "写入中…" : "确认写入"}
                  </button>
                  <span className="im-remote__hint">
                    数据集：{profile.datasets.join(" / ")} · 单次最多 2 万行
                  </span>
                </div>

                {result ? <ResultBox result={result} /> : null}
              </div>
            ) : null}
          </div>
        );
      })}
    </div>
  );
}
