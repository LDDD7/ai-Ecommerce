import { Fragment, useCallback, useEffect, useState } from "react";

import {
  ApiError,
  getDiagnose,
  getHealth,
  getMe,
  getOverview,
  logout,
  roleRank,
  ROLE_LABEL,
  type Diagnose,
  type Health,
  type Overview,
  type SessionUser,
} from "./api";
import { compactMoney, money } from "./format";
import ActionDetail from "./views/ActionDetail";
import Approval from "./views/Approval";
import Chat from "./views/Chat";
import { ChangePassword } from "./views/ChangePassword";
import Dashboard from "./views/Dashboard";
import DataImport from "./views/DataImport";
import Diagnosis from "./views/Diagnosis";
import { Login } from "./views/Login";
import Query from "./views/Query";
import Settings from "./views/Settings";
import { Studio } from "./views/Studio";
import { Knowledge } from "./views/Knowledge";
import { Trace } from "./views/Trace";

type Tab = "dashboard" | "chat" | "diagnosis" | "query" | "actions" | "import" | "trace" | "studio" | "kb" | "settings";
type State =
  | { phase: "loading" }
  | { phase: "ready"; health: Health; overview: Overview; diagnose: Diagnose }
  | { phase: "error"; message: string; status?: number };

/** 只有店主能进的功能（与后端 require_role("owner") 对齐） */
const OWNER_TABS: Tab[] = ["settings", "import"];

export default function App() {
  const [session, setSession] = useState<"checking" | "anon" | "ok">("checking");
  const [user, setUser] = useState<SessionUser | null>(null);
  const [notice, setNotice] = useState("");
  const [state, setState] = useState<State>({ phase: "loading" });
  const [tab, setTab] = useState<Tab>("dashboard");
  const [railOpen, setRailOpen] = useState(() => localStorage.getItem("storedoctor.rail") !== "closed");

  const toggleRail = () => {
    setRailOpen((open) => {
      const next = !open;
      localStorage.setItem("storedoctor.rail", next ? "open" : "closed");
      return next;
    });
  };
  const [openAction, setOpenAction] = useState<string | null>(null);
  const [actionsKey, setActionsKey] = useState(0);
  const [traceId, setTraceId] = useState<string | null>(null);
  const [changingPw, setChangingPw] = useState(false);

  const load = useCallback(async () => {
    setState({ phase: "loading" });
    try {
      const health = await getHealth();
      const [overview, diagnose] = await Promise.all([getOverview(7), getDiagnose()]);
      setState({ phase: "ready", health, overview, diagnose });
    } catch (err) {
      const message = err instanceof Error ? err.message : String(err);
      setState({ phase: "error", message, status: err instanceof ApiError ? err.status : undefined });
    }
  }, []);

  // 启动先问「我是谁」：登录态由服务端 Cookie 决定，前端不存 token
  useEffect(() => {
    let alive = true;
    getMe()
      .then((res) => {
        if (!alive) return;
        setUser(res.user);
        setSession("ok");
      })
      .catch(() => {
        if (alive) setSession("anon");
      });
    return () => {
      alive = false;
    };
  }, []);

  // 任何接口 401 都会广播，回到登录页并说清楚原因
  useEffect(() => {
    const onUnauthorized = () => {
      setUser(null);
      setSession("anon");
      setOpenAction(null);
      setNotice("登录状态已失效，请重新登录。");
    };
    window.addEventListener("sd:unauthorized", onUnauthorized);
    return () => window.removeEventListener("sd:unauthorized", onUnauthorized);
  }, []);

  useEffect(() => {
    if (session === "ok" && user) void load();
  }, [session, user, load]);

  // 换账号后，如果当前页不在新角色权限内，退回体检台（否则会看到 403 空页）
  useEffect(() => {
    if (!user) return;
    if (OWNER_TABS.includes(tab) && roleRank(user.role) < 3) setTab("dashboard");
  }, [user, tab]);

  const doLogout = useCallback(async () => {
    try {
      await logout();
    } catch {
      /* 退出失败也让前端回到登录页，Cookie 过期与否由服务端判断 */
    }
    setUser(null);
    setSession("anon");
    setOpenAction(null);
    setNotice("");
  }, []);

  if (session === "checking") {
    return <p className="hint">正在检查登录状态…</p>;
  }

  if (session === "anon" || !user) {
    return (
      <Login
        notice={notice}
        onDone={(u: SessionUser) => {
          setUser(u);
          setSession("ok");
          setNotice("");
        }}
      />
    );
  }

  if (user.must_change) {
    return (
      <ChangePassword
        user={user}
        forced
        onDone={(u: SessionUser) => setUser(u)}
        onLogout={() => void doLogout()}
      />
    );
  }

  // 主动改密：和「首次登录必须改密」用同一个页面，只是不强制
  if (changingPw) {
    return (
      <ChangePassword
        user={user}
        onDone={(u: SessionUser) => {
          setUser(u);
          setChangingPw(false);
        }}
        onLogout={() => void doLogout()}
      />
    );
  }

  const isOwner = roleRank(user.role) >= 3;
  const canApprove = roleRank(user.role) >= 2;

  const navItems: { tab: Tab; label: string; idx: string; group?: string; ownerOnly?: boolean }[] = [
    { tab: "dashboard", label: "体检台", idx: "01", group: "经营分析" },
    { tab: "diagnosis", label: "诊断与证据", idx: "02" },
    { tab: "chat", label: "问诊", idx: "03" },
    { tab: "query", label: "查数", idx: "04" },
    { tab: "actions", label: "执行台", idx: "05" },
    { tab: "trace", label: "链路", idx: "06" },
    { tab: "import", label: "数据导入", idx: "07", ownerOnly: true },
    { tab: "studio", label: "工作台", idx: "08", group: "内容生产" },
    { tab: "kb", label: "知识库", idx: "09" },
    { tab: "settings", label: "设置", idx: "10", ownerOnly: true },
  ];

  return (
    <div className={`app${railOpen ? "" : " app--rail-closed"}`}>
      <aside className="rail">
        <div className="rail__brand">
          <span className="rail__mark" aria-hidden="true">
            诊
          </span>
          <span className="rail__name">
            店诊
            <em>storedoctor</em>
          </span>
          <button
            type="button"
            className="rail__toggle"
            onClick={toggleRail}
            aria-expanded={railOpen}
            aria-label={railOpen ? "收起导航" : "展开导航"}
            title={railOpen ? "收起导航" : "展开导航"}
          >
            {railOpen ? "‹" : "›"}
          </button>
        </div>

        <nav className="rail__nav" aria-label="视图切换">
          {navItems.map((item) =>
            item.ownerOnly && !isOwner ? null : (
              <Fragment key={item.tab}>
                {item.group ? <p className="rail__caption">{item.group}</p> : null}
                <button
                  type="button"
                  className={tab === item.tab ? "on" : ""}
                  aria-current={tab === item.tab ? "page" : undefined}
                  title={railOpen ? undefined : item.label}
                  onClick={() => setTab(item.tab)}
                >
                  <span className="rail__idx" aria-hidden="true">
                    {item.idx}
                  </span>
                  <span className="rail__label">{item.label}</span>
                </button>
              </Fragment>
            ),
          )}
        </nav>

        <div className="rail__foot">
          {state.phase === "ready" ? (
            <span className="rail__asof">诊断日 {state.overview.as_of}</span>
          ) : null}
          <span className="rail__user" title={`${user.display_name}（${user.username}）`}>
            <b>{user.name}</b>
            <span className="rail__role">{ROLE_LABEL[user.role] ?? user.role}</span>
          </span>
          <span className="rail__user">
            <button type="button" className="rail__action" onClick={() => setChangingPw(true)}>
              改密
            </button>
            <button type="button" className="rail__action" onClick={() => void doLogout()}>
              退出
            </button>
          </span>
        </div>
      </aside>

      <main className="sheet">
        <header className="sheet__head">
          <div>
            <p className="eyebrow">StoreDoctor · 店诊</p>
            <h1>店铺经营诊断</h1>
            <p className="sub">
              {state.phase === "ready"
                ? `对比 ${state.overview.window.prev_start}~${state.overview.window.prev_end} · ${state.health.metrics_count} 个指标 · ${
                    state.health.llm.configured ? "模型已配置" : "规则版（未配 key）"
                  }`
                : "正在读取数据…"}
            </p>
            {state.phase === "ready" ? (
              <p className="docket">
                健康分 <b>{state.overview.health.score}</b>（{state.overview.health.grade} 级） · 本期成交额{" "}
                {compactMoney(state.diagnose.gmv.total_cur)} · 已识别影响{" "}
                <b>{money(state.diagnose.cards.reduce((s, c) => s + Math.abs(c.gmv_impact ?? 0), 0))}</b>
              </p>
            ) : null}
          </div>
        </header>

      {state.phase === "ready" ? (
        <>

          {tab === "dashboard" ? (
            <Dashboard overview={state.overview} diagnose={state.diagnose} onOpenDiagnosis={() => setTab("diagnosis")} />
          ) : tab === "chat" ? (
            <Chat asOf={state.overview.as_of} onOpenDiagnosis={() => setTab("diagnosis")} />
          ) : tab === "query" ? (
            <Query asOf={state.overview.as_of} />
          ) : tab === "actions" ? (
            <>
              <p className="hint">
                Agent 起草的动作先落到这里：低风险可直接执行，其余需要审批；执行后可以回滚，每一步都留审计。
              </p>
              <Approval onOpen={setOpenAction} refreshKey={actionsKey} />
              {openAction ? (
                <ActionDetail
                  actionId={openAction}
                  myRole={user.role}
                  canApprove={canApprove}
                  onClose={() => setOpenAction(null)}
                  onChanged={() => setActionsKey((k) => k + 1)}
                  onOpenTrace={(id) => {
                    setTraceId(id);
                    setOpenAction(null);
                    setTab("trace");
                  }}
                />
              ) : null}
            </>
          ) : tab === "trace" ? (
            <Trace initialTraceId={traceId} />
          ) : tab === "studio" ? (
            <Studio />
          ) : tab === "kb" ? (
            <Knowledge />
          ) : tab === "settings" ? (
            <Settings me={user} />
          ) : tab === "import" ? (
            <DataImport />
          ) : (
            <Diagnosis
              diagnose={state.diagnose}
              onApplied={(actionId) => {
                setActionsKey((k) => k + 1);
                setOpenAction(actionId);
                setTab("actions");
              }}
            />
          )}
        </>
      ) : null}

      {state.phase === "loading" ? <p className="hint">加载中…</p> : null}

      {state.phase === "error" ? (
        <section className="panel">
          <h2>后端没连上</h2>
          <p className="note">
            {state.message}
            {state.status ? `（HTTP ${state.status}）` : ""}
          </p>
          <pre className="cmd">{`cd project
.venv\\Scripts\\python -m uvicorn app.main:app --reload --port 8000`}</pre>
          <button type="button" className="link" onClick={() => void load()}>
            重试
          </button>
        </section>
      ) : null}
      </main>
    </div>
  );
}
