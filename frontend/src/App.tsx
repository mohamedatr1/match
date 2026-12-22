import { Component, useCallback, useEffect, useState, type ReactNode } from "react";
import {
  ArrowRightLeft, BadgeCheck, Bell, Check, Database, FileUp, LayoutGrid, LogOut,
  Scale, ScrollText, Search, Settings as SettingsIcon, SlidersHorizontal, TriangleAlert,
  type LucideIcon,
} from "lucide-react";
import { api, clearToken, fmtAmount, fmtEv, getToken } from "./api";

type Section = "overview" | "sources" | "imports" | "transactions" | "rules" | "runs" | "exceptions" | "approvals" | "audit" | "settings";

const SECTION_ICONS: Record<Section, LucideIcon> = {
  overview: LayoutGrid,
  sources: Database,
  imports: FileUp,
  transactions: ArrowRightLeft,
  rules: SlidersHorizontal,
  runs: Scale,
  exceptions: TriangleAlert,
  approvals: BadgeCheck,
  audit: ScrollText,
  settings: SettingsIcon,
};
const NAV_GROUPS: { label: string; items: { id: Section; label: string }[] }[] = [
  { label: "Reconciliation", items: [
    { id: "overview", label: "Overview" }, { id: "imports", label: "Import Batches" },
    { id: "transactions", label: "Transactions" }, { id: "runs", label: "Runs & Matches" } ] },
  { label: "Control", items: [
    { id: "exceptions", label: "Exceptions" }, { id: "approvals", label: "Approvals" },
    { id: "audit", label: "Audit History" } ] },
  { label: "Configure", items: [
    { id: "sources", label: "Sources & Profiles" }, { id: "rules", label: "Rules" },
    { id: "settings", label: "Organization & Users" } ] },
];
const SECTION_TITLES: Record<Section, string> = {
  overview: "Overview", sources: "Sources & Profiles", imports: "Import Batches",
  transactions: "Transactions", rules: "Reconciliation Rules", runs: "Runs & Matches",
  exceptions: "Exceptions", approvals: "Approvals & Adjustments", audit: "Audit History",
  settings: "Organization & Users",
};

const pillClass = (s: string) =>
  ["CONFIRMED", "RESOLVED", "APPROVED", "COMMITTED", "FINALIZED", "COMPLETED"].includes(s) ? "pill ok" :
  ["SUGGESTED", "OPEN", "ASSIGNED", "UNDER_REVIEW", "REOPENED", "PENDING_APPROVAL", "STAGED"].includes(s) ? "pill warn" :
  ["AMBIGUOUS", "REJECTED", "FAILED"].includes(s) ? "pill bad" : "pill";

class ErrorBoundary extends Component<{ children: ReactNode }, { error: string | null }> {
  state = { error: null as string | null };
  static getDerivedStateFromError(e: Error) { return { error: e.message }; }
  componentDidCatch(e: Error) { console.error("UI error", e); }
  render() {
    if (this.state.error) return (
      <div className="card"><h2>Something went wrong</h2>
        <p className="muted">{this.state.error}</p>
        <button onClick={() => window.location.reload()}>Reload</button></div>
    );
    return this.props.children;
  }
}

export default function App() {
  const [authed, setAuthed] = useState<boolean | null>(null);
  const [section, setSection] = useState<Section>("overview");
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [me, setMe] = useState<any>(null);
  const [openExc, setOpenExc] = useState<number>(0);
  const [topSearch, setTopSearch] = useState("");
  const fail = (e: any) => setErr(e?.message || String(e));
  const go = (s: Section) => { setSection(s); setErr(""); setMsg(""); };

  useEffect(() => {
    api.get("/api/v1/auth/me")
      .then((u: any) => { setMe(u); setAuthed(true); })
      .catch(() => { clearToken(); setAuthed(false); });
  }, []);
  useEffect(() => {
    if (!authed) return;
    api.get("/api/v1/auth/me").then(setMe).catch(() => {});
    api.get("/api/v1/reports/overview").then((d) => setOpenExc(d.open_exceptions || 0)).catch(() => {});
  }, [authed]);
  useEffect(() => {
    if (me?.mfa_enrollment_required) setSection("settings");
  }, [me]);

  const signOut = async () => {
    try { await api.post("/api/v1/auth/logout", {}); } catch { /* session may be Bearer-only */ }
    clearToken(); setMe(null); setAuthed(false);
  };

  if (authed === null) return <p className="muted" style={{ padding: 24 }}>Loading…</p>;
  if (!authed) return <Login onLogin={() => setAuthed(true)} />;
  const initials = (me?.email || "M").slice(0, 2).toUpperCase();
  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand"><span className="logo">M</span><span>Match<small>Financial reconciliation</small></span></div>
        <nav className="nav" aria-label="Primary">
          {NAV_GROUPS.map((g) => (
            <div key={g.label}>
              <div className="nav-group-label">{g.label}</div>
              {g.items.map((n) => {
                const NavIcon = SECTION_ICONS[n.id];
                return (
                  <button key={n.id} className={section === n.id ? "active" : ""} onClick={() => go(n.id)}>
                    <NavIcon size={17} strokeWidth={1.8} />{n.label}
                  </button>
                );
              })}
            </div>
          ))}
        </nav>
        <div className="side-foot">
          <button onClick={signOut}><LogOut size={15} strokeWidth={1.8} /> Sign out</button>
        </div>
      </aside>
      <div className="contentcol">
        <header className="topbar">
          <span className="crumb">{(() => { const TopIcon = SECTION_ICONS[section]; return <TopIcon size={17} strokeWidth={1.8} />; })()}{SECTION_TITLES[section]}</span>
          <span className="spacer" />
          <form onSubmit={(e) => { e.preventDefault(); localStorage.setItem("match_txn_q", topSearch); setSection("transactions"); }} role="search">
            <input type="search" placeholder="Search reference…" aria-label="Search transactions" value={topSearch} onChange={(e) => setTopSearch(e.target.value)} />
            <button type="submit" className="small"><Search size={14} strokeWidth={1.8} /> Search</button>
          </form>
          <button className="bell" aria-label={`${openExc} open exceptions`} title="Exceptions" onClick={() => go("exceptions")}>
            <Bell size={19} strokeWidth={1.8} />
            {openExc > 0 && <span className="badge">{openExc}</span>}
          </button>
          <span className="userchip"><span className="avatar" aria-hidden="true">{initials}</span>
            <span className="un" title={me?.email || ""}>{me?.email || "Signed in"}</span></span>
        </header>
        <main className="main">
          {err && <div className="err" role="alert">{err}</div>}
          {msg && <div className="okbox" role="status">{msg}</div>}
          {me?.is_demo && <div className="err" role="status" style={{ background: "#fdf6e0", borderColor: "#e3cf8f", color: "#7a5b12" }}>
            SYNTHETIC DEMO DATA — all records in this workspace are fictional. Reset anytime with <span className="mono">python -m app.demo_seed --reset</span>.
          </div>}
          <ErrorBoundary key={section}>
          {section === "overview" && <Overview fail={fail} goto={go} />}
          {section === "sources" && <Sources fail={fail} ok={setMsg} />}
          {section === "imports" && <Imports fail={fail} ok={setMsg} />}
          {section === "transactions" && <Transactions fail={fail} />}
          {section === "rules" && <Rules fail={fail} ok={setMsg} />}
          {section === "runs" && <Runs fail={fail} ok={setMsg} />}
          {section === "exceptions" && <Exceptions fail={fail} ok={setMsg} />}
          {section === "approvals" && <Approvals fail={fail} ok={setMsg} />}
          {section === "audit" && <Audit fail={fail} />}
          {section === "settings" && <Settings fail={fail} ok={setMsg} />}
          </ErrorBoundary>
        </main>
      </div>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (t: string) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const [org, setOrg] = useState(""); const [err, setErr] = useState(""); const [busy, setBusy] = useState(false);
  const [info, setInfo] = useState("");
  const [resetMode, setResetMode] = useState<"none" | "request" | "confirm">("none");
  const [resetToken, setResetToken] = useState(""); const [newPw, setNewPw] = useState("");
  const [sso, setSso] = useState<{ enabled: boolean; provider_name: string } | null>(null);
  const [mfaToken, setMfaToken] = useState<string | null>(null);
  const [mfaCode, setMfaCode] = useState("");
  useEffect(() => {
    api.get("/api/v1/auth/sso/config").then(setSso).catch(() => {});
    const m = window.location.hash.match(/mfa=([^&]+)/);
    if (m) setMfaToken(decodeURIComponent(m[1]));
    const params = new URLSearchParams(window.location.search);
    const rt = params.get("reset_token");
    if (rt) { setResetToken(rt); setResetMode("confirm"); }
  }, []);
  function exitReset() {
    setResetMode("none"); setResetToken(""); setNewPw(""); setErr("");
    if (window.location.search.includes("reset_token=")) window.history.replaceState({}, "", window.location.pathname);
  }
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr(""); setInfo("");
    try {
      if (resetMode === "request") {
        await api.post("/api/v1/auth/password-reset/request", { email });
        setResetMode("none");
        setInfo("If an account exists for that email, a password reset link has been sent. Check your inbox.");
        return;
      }
      if (resetMode === "confirm") {
        await api.post("/api/v1/auth/password-reset/confirm", { token: resetToken, new_password: newPw });
        exitReset(); setPassword(""); setNewPw("");
        setInfo("Password updated. Sign in with your new password.");
        return;
      }
      if (mfaToken) {
        const d = await api.post("/api/v1/auth/mfa/verify",
                                 { mfa_token: mfaToken, code: mfaCode.trim() || undefined,
                                   recovery_code: mfaCode.includes("-") ? mfaCode.trim() : undefined });
        window.location.hash = "";
        onLogin(d.access_token);
        return;
      }
      const path = mode === "login" ? "/api/v1/auth/login" : "/api/v1/auth/register";
      const body = mode === "login" ? { email, password } : { org_name: org, email, password };
      const d = await api.post(path, body);
      if (d.mfa_required) { setMfaToken(d.mfa_token); return; }
      onLogin(d.access_token);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  return (
    <div className="login-wrap">
      <div className="login-side">
        <span className="logo">M</span>
        <h1>Match</h1>
        <p>Reconciliation for finance operations.</p>
        <ul>
          <li>Preserved source evidence</li>
          <li>Exact Decimal controls</li>
          <li>Maker–checker approvals</li>
          <li>Hash-chained audit log</li>
        </ul>
      </div>
      <div className="login-main"><form className="login-card" onSubmit={submit}>
      <h1>{mfaToken ? "Verify authenticator" : resetMode === "request" ? "Reset password" : resetMode === "confirm" ? "Choose a new password" : mode === "login" ? "Sign in" : "Create organization"}</h1>
      {info && <div className="small" role="status" style={{ color: "var(--accent-dark)", marginBottom: 12 }}>{info}</div>}
      {err && <div className="err" role="alert">{err}</div>}
      {mfaToken && (<>
        <label htmlFor="mfa">6-digit code or recovery code</label>
        <input id="mfa" required autoComplete="one-time-code" value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} />
        <div style={{ marginTop: 18 }}><button className="primary" disabled={busy} style={{ width: "100%" }}>Verify</button></div>
      </>)}
      {!mfaToken && resetMode === "request" && (<>
        <p className="small muted">Enter your account email and we will send a reset link valid for 1 hour.</p>
        <label htmlFor="reset-email">Email</label>
        <input id="reset-email" type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
        <div style={{ marginTop: 18 }}><button className="primary" disabled={busy} style={{ width: "100%" }}>Send reset link</button></div>
      </>)}
      {!mfaToken && resetMode === "confirm" && (<>
        <p className="small muted">Choose a new password (at least 10 characters). All existing sessions will be signed out.</p>
        <label htmlFor="new-pw">New password</label>
        <input id="new-pw" type="password" required minLength={10} autoComplete="new-password" value={newPw} onChange={(e) => setNewPw(e.target.value)} />
        <div style={{ marginTop: 18 }}><button className="primary" disabled={busy} style={{ width: "100%" }}>Update password</button></div>
      </>)}
      {!mfaToken && resetMode === "none" && (<>
      {mode === "register" && (<><label htmlFor="org">Organization</label>
        <input id="org" required value={org} onChange={(e) => setOrg(e.target.value)} /></>)}
      <label htmlFor="email">Email</label>
      <input id="email" type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
      <label htmlFor="pw">Password</label>
      <input id="pw" type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      <div style={{ marginTop: 18 }}><button className="primary" disabled={busy} style={{ width: "100%" }}>
        {mode === "login" ? "Sign in" : "Create organization"}</button></div>
      {sso?.enabled && mode === "login" && (
        <button type="button" style={{ width: "100%", marginTop: 10 }}
          onClick={() => { window.location.href = "/api/v1/auth/sso/login"; }}>
          Continue with {sso.provider_name}
        </button>
      )}
      </>)}
      {!mfaToken && resetMode !== "none" && (
        <p className="small muted" style={{ marginTop: 12 }}>
          <button type="button" onClick={exitReset} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600 }}>Back to sign in</button>
        </p>
      )}
      {!mfaToken && resetMode === "none" && (
      <p className="small muted" style={{ marginTop: 12 }}>
        {mode === "login" ? (<>
          <button type="button" onClick={() => { setResetMode("request"); setInfo(""); setErr(""); }} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600, marginRight: 14 }}>Forgot password?</button>
          New organization? <button type="button" onClick={() => { setMode("register"); setInfo(""); }} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600 }}>Register</button></>)
          : <>Already registered? <button type="button" onClick={() => setMode("login")} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600 }}>Sign in</button></>}
      </p>)}
    </form></div></div>
  );
}

function useLoad<T>(loader: () => Promise<T>, deps: any[] = []) {
  const [data, setData] = useState<T | null>(null); const [loading, setLoading] = useState(true);
  const run = useCallback(async () => { setLoading(true); try { setData(await loader()); } catch { /* surfaced by caller wrappers */ } finally { setLoading(false); } }, deps); // eslint-disable-line
  useEffect(() => { run(); }, [run]);
  return { data, loading, reload: run, setData };
}
const loadOrFail = async (fail: (e: any) => void, fn: () => Promise<any>) => { try { return await fn(); } catch (e) { fail(e); return null; } };

function Overview({ fail, goto }: any) {
  const { data, loading } = useLoad<any>(async () => api.get("/api/v1/reports/overview"));
  const [imports, setImports] = useState<any[]>([]);
  const [activity, setActivity] = useState<any[]>([]);
  const [exceptions, setExceptions] = useState<any[]>([]);
  const [accounts, setAccounts] = useState<any[]>([]);
  useEffect(() => { if (!data && !loading) loadOrFail(fail, async () => api.get("/api/v1/reports/overview")); }, []); // eslint-disable-line
  useEffect(() => {
    api.get("/api/v1/imports?size=100").then((r) => setImports(r.items || [])).catch(() => {});
    api.get("/api/v1/audit?page=1&size=8").then((r) => setActivity(r.items || [])).catch(() => {});
    api.get("/api/v1/exceptions?size=200").then((r) => setExceptions(r.items || [])).catch(() => {});
    api.get("/api/v1/accounts").then((r) => setAccounts(r || [])).catch(() => {});
  }, []);
  if (!data) return <p className="muted">Loading…</p>;
  const totals = data.totals_by_currency || {};
  const runs = data.recent_runs || [];
  const fmtDate = (iso: string | null) =>
    iso ? new Date(iso).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" }) : "—";
  const fmtTime = (iso: string | null) =>
    iso ? new Date(iso).toLocaleString(undefined, { month: "short", day: "numeric", hour: "2-digit", minute: "2-digit" }) : "—";
  const kpis = [
    { label: "Transactions", value: data.total_transactions, icon: ArrowRightLeft, target: "transactions" as Section },
    { label: "Import batches", value: data.import_batches, icon: FileUp, target: "imports" as Section },
    { label: "Open exceptions", value: data.open_exceptions, icon: TriangleAlert, target: "exceptions" as Section },
    { label: "Suggested matches", value: data.pending_suggested_matches, icon: Scale, target: "runs" as Section },
    { label: "Pending adjustments", value: data.pending_adjustments, icon: BadgeCheck, target: "approvals" as Section },
  ];
  const queue = [
    { label: "Exceptions", count: data.open_exceptions, target: "exceptions" as Section },
    { label: "Suggested matches", count: data.pending_suggested_matches, target: "runs" as Section },
    { label: "Adjustments awaiting approval", count: data.pending_adjustments, target: "approvals" as Section },
  ];
  const allClear = queue.every((q) => !q.count);
  const runTotals = runs.reduce((acc: any, r: any) => ({
    matched: acc.matched + (r.matched_left_count || 0),
    unmatched: acc.unmatched + (r.unmatched_left_count || 0),
  }), { matched: 0, unmatched: 0 });
  const excByType = Object.entries(exceptions.reduce((acc: Record<string, number>, e: any) => {
    acc[e.type] = (acc[e.type] || 0) + 1; return acc;
  }, {})).sort((a: any, b: any) => b[1] - a[1]).slice(0, 6);
  const steps = [
    { label: "Create an account and import profile", done: accounts.length > 0, target: "sources" as Section },
    { label: "Import a file", done: imports.length > 0, target: "imports" as Section },
    { label: "Commit the batch", done: data.total_transactions > 0, target: "imports" as Section },
    { label: "Run your first reconciliation", done: runs.length > 0, target: "runs" as Section },
  ];
  return (<>
    <div className="metrics">
      {kpis.map((k) => {
        const KpiIcon = k.icon;
        return (
          <button key={k.label} className="card metric kpi" onClick={() => goto(k.target)}>
            <span className="kpi-top"><span className="label">{k.label}</span><span className="kpi-icon"><KpiIcon size={15} strokeWidth={1.8} /></span></span>
            <span className="value">{k.value}</span>
          </button>
        );
      })}
    </div>
    {data.total_transactions === 0 && (
      <div className="card">
        <h2 style={{ marginTop: 0 }}>Getting started</h2>
        {steps.map((s, i) => (
          <button key={s.label} className="queue-row" onClick={() => goto(s.target)}>
            <span className="step-label">
              <span className={s.done ? "step-dot done" : "step-dot"}>{s.done ? <Check size={12} strokeWidth={2.4} /> : i + 1}</span>
              <span className={s.done ? "muted" : undefined}>{s.label}</span>
            </span>
          </button>
        ))}
      </div>
    )}
    <div className="overview-grid">
      <div>
        <div className="card">
          <div className="card-head"><h2>Recent runs</h2>
            <button className="small ghost" onClick={() => goto("runs")}>View all</button></div>
          {runs.length === 0 ? <p className="muted">No runs yet.</p> : (<>
            <table>
              <thead><tr><th>Date</th><th>Status</th><th className="num">Matched</th><th className="num">Residual</th></tr></thead>
              <tbody>
                {runs.map((r: any) => (
                  <tr key={r.id} title={r.id}>
                    <td>{fmtDate(r.created_at)}</td>
                    <td><span className={pillClass(r.status)}>{r.status}</span></td>
                    <td className="num">{r.matched_left_count ?? "—"}/{r.left_count ?? "—"}</td>
                    <td className="num evidence">{fmtEv(r.control_totals?.residual_by_currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
            <p className="small muted" style={{ margin: "10px 0 0" }}>
              Last {runs.length} run{runs.length === 1 ? "" : "s"}: {runTotals.matched} matched · {runTotals.unmatched} unmatched (source records)
            </p>
          </>)}
        </div>
        <div className="card">
          <div className="card-head"><h2>Recent imports</h2>
            <button className="small ghost" onClick={() => goto("imports")}>View all</button></div>
          {imports.length === 0 ? <p className="muted">No imports yet.</p> : (
            <table>
              <thead><tr><th>File</th><th>Status</th><th className="num">Valid / rows</th><th className="num">Date</th></tr></thead>
              <tbody>
                {imports.slice(0, 6).map((b: any) => (
                  <tr key={b.id}>
                    <td>{b.original_filename}</td>
                    <td><span className={pillClass(b.status)}>{b.status}</span></td>
                    <td className="num">{b.valid_rows}/{b.total_rows}</td>
                    <td className="num">{fmtDate(b.created_at)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
        </div>
      </div>
      <div>
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Needs attention</h2>
          {allClear ? <p className="muted">All clear.</p> : queue.map((q) => (
            <button key={q.label} className="queue-row" onClick={() => goto(q.target)}>
              <span>{q.label}</span>
              <span className="queue-count">{q.count}</span>
            </button>
          ))}
        </div>
        {excByType.length > 0 && (
          <div className="card">
            <h2 style={{ marginTop: 0 }}>Exceptions by type</h2>
            {excByType.map(([t, n]: any) => (
              <button key={t} className="queue-row" onClick={() => goto("exceptions")}>
                <span>{t}</span><span className="queue-count">{n}</span>
              </button>
            ))}
          </div>
        )}
        <div className="card">
          <h2 style={{ marginTop: 0 }}>Balances by currency</h2>
          {Object.keys(totals).length === 0 ? <p className="muted">No transactions yet.</p> : (
            <table>
              <thead><tr><th>Currency</th><th className="num">Signed total</th></tr></thead>
              <tbody>{Object.entries(totals).map(([c, v]: any) => (
                <tr key={c}><td>{c}</td><td className="num">{v}</td></tr>
              ))}</tbody>
            </table>
          )}
        </div>
        <div className="card">
          <div className="card-head"><h2>Recent activity</h2>
            <button className="small ghost" onClick={() => goto("audit")}>Audit log</button></div>
          {activity.length === 0 ? <p className="muted">No activity yet.</p> : activity.map((e: any, i: number) => (
            <div key={i} className="activity-row">
              <span><b>{e.action}</b><br /><span className="muted small">{e.actor}</span></span>
              <span className="muted small activity-time">{fmtTime(e.created_at)}</span>
            </div>
          ))}
        </div>
      </div>
    </div>
  </>);
}

function Sources({ fail, ok }: any) {
  const [accounts, setAccounts] = useState<any[]>([]); const [profiles, setProfiles] = useState<any[]>([]);
  const [acctName, setAcctName] = useState(""); const [acctType, setAcctType] = useState("bank");
  const [acctCurrency, setAcctCurrency] = useState("");
  const [editId, setEditId] = useState(""); const [editName, setEditName] = useState("");
  const [editType, setEditType] = useState("bank"); const [editCurrency, setEditCurrency] = useState("");
  const [profAcct, setProfAcct] = useState(""); const [profName, setProfName] = useState("");
  const [editProfileId, setEditProfileId] = useState("");
  const [profVersion, setProfVersion] = useState("1");
  const [signConv, setSignConv] = useState("SIGNED_AS_PROVIDED");
  const [defaultCurrency, setDefaultCurrency] = useState("DZD");
  const [dateFormat, setDateFormat] = useState("%Y-%m-%d");
  const [decSep, setDecSep] = useState("."); const [thouSep, setThouSep] = useState(",");
  const [csvDelim, setCsvDelim] = useState(","); const [encoding, setEncoding] = useState("utf-8");
  const [mapRef, setMapRef] = useState("reference"); const [mapAmount, setMapAmount] = useState("amount");
  const [mapCurrency, setMapCurrency] = useState("currency"); const [mapType, setMapType] = useState("type");
  const [mapDate, setMapDate] = useState("date"); const [mapFee, setMapFee] = useState("fee");
  const [mapRelated, setMapRelated] = useState("related_ref"); const [mapDirection, setMapDirection] = useState("direction");
  const [mapMemo, setMapMemo] = useState(""); const [mapCounterparty, setMapCounterparty] = useState("");
  const [signMapping, setSignMapping] = useState("payment=1, settlement=1, refund=-1, reversal=-1, chargeback=-1");
  const load = async () => {
    const a = await loadOrFail(fail, () => api.get("/api/v1/accounts")); if (a) setAccounts(a);
    const p = await loadOrFail(fail, () => api.get("/api/v1/import-profiles")); if (p) setProfiles(p);
  };
  useEffect(() => { load(); }, []); // eslint-disable-line
  const resetProfileForm = () => {
    setEditProfileId(""); setProfAcct(""); setProfName(""); setProfVersion("1");
    setSignConv("SIGNED_AS_PROVIDED"); setDefaultCurrency("DZD"); setDateFormat("%Y-%m-%d");
    setDecSep("."); setThouSep(","); setCsvDelim(","); setEncoding("utf-8");
    setMapRef("reference"); setMapAmount("amount"); setMapCurrency("currency"); setMapType("type");
    setMapDate("date"); setMapFee("fee"); setMapRelated("related_ref"); setMapDirection("direction");
    setMapMemo(""); setMapCounterparty("");
    setSignMapping("payment=1, settlement=1, refund=-1, reversal=-1, chargeback=-1");
  };
  const startEditProfile = (p: any) => {
    const c = p.config || {}; const m = c.column_mapping || {};
    setEditProfileId(p.id);
    setProfAcct(p.account_id || ""); setProfName(p.name || ""); setProfVersion(String(p.version ?? 1));
    setSignConv(c.sign_convention || "SIGNED_AS_PROVIDED");
    setDefaultCurrency(c.default_currency || "");
    setDateFormat(c.date_format || "%Y-%m-%d");
    setDecSep(c.decimal_separator ?? ".");
    setThouSep(c.thousands_separator === "" ? "(none)" : (c.thousands_separator ?? ","));
    setCsvDelim(c.csv_delimiter ?? ","); setEncoding(c.encoding || "utf-8");
    setMapRef(m.external_reference || ""); setMapAmount(m.amount || ""); setMapCurrency(m.currency || "");
    setMapType(m.transaction_type || ""); setMapDate(m.transaction_date || "");
    setMapFee(m.fee_amount || ""); setMapRelated(m.related_reference || ""); setMapDirection(m.direction || "");
    setMapMemo(m.description || m.memo || ""); setMapCounterparty(m.counterparty || "");
    const sm = c.source_sign_mapping || {};
    setSignMapping(Object.keys(sm).length
      ? Object.entries(sm).map(([k, v]) => `${k}=${v}`).join(", ")
      : "payment=1, settlement=1, refund=-1, reversal=-1, chargeback=-1");
    window.scrollTo({ top: 0, behavior: "smooth" });
  };
  const removeProfile = async (p: any) => {
    if (!window.confirm(`Delete profile "${p.name}" v${p.version}? Existing imported batches are kept.`)) return;
    const r = await loadOrFail(fail, () => api.del(`/api/v1/import-profiles/${p.id}`));
    if (r) {
      ok(r.soft_deleted
        ? `Profile "${p.name}" deleted (hidden; ${r.referenced_batches} existing batch(es) kept).`
        : `Profile "${p.name}" deleted.`);
      if (editProfileId === p.id) resetProfileForm();
      load();
    }
  };
  const saveProfile = async (e: React.FormEvent) => {
    e.preventDefault();
    const mapping: Record<string, string> = {};
    const put = (k: string, v: string) => { if (v.trim()) mapping[k] = v.trim(); };
    put("external_reference", mapRef); put("amount", mapAmount); put("currency", mapCurrency);
    put("transaction_type", mapType); put("transaction_date", mapDate); put("fee_amount", mapFee);
    put("related_reference", mapRelated); put("direction", mapDirection);
    put("description", mapMemo); put("counterparty", mapCounterparty);
    const cfg: any = {
      column_mapping: mapping, date_format: dateFormat.trim() || "%Y-%m-%d",
      decimal_separator: decSep, thousands_separator: thouSep === "(none)" ? "" : thouSep,
      sign_convention: signConv, csv_delimiter: csvDelim, encoding: encoding,
    };
    if (defaultCurrency.trim()) cfg.default_currency = defaultCurrency.trim().toUpperCase();
    if (!mapping.currency && !cfg.default_currency) { fail(new Error("Map a currency column or set a default currency")); return; }
    const req = ["external_reference", "amount", "transaction_date"];
    if (mapping.currency) req.push("currency");
    cfg.required_columns = req;
    if (signConv === "ABSOLUTE_WITH_DIRECTION") {
      if (!mapDirection.trim()) { fail(new Error("ABSOLUTE_WITH_DIRECTION needs a direction column")); return; }
      cfg.direction_field = mapDirection.trim();
    }
    if (signConv === "SOURCE_SPECIFIC_MAPPING") {
      const parsed: Record<string, number> = {};
      for (const part of signMapping.split(",")) {
        const [k, v] = part.split("=").map((x) => (x || "").trim());
        if (!k || !["1", "-1", "+1"].includes(v)) { fail(new Error(`Invalid sign mapping entry: ${part.trim()}`)); return; }
        parsed[k.toLowerCase()] = Number(v);
      }
      cfg.source_sign_mapping = parsed;
    }
    const body = { account_id: profAcct, name: profName, version: Number(profVersion) || 1, config: cfg };
    const r = await loadOrFail(fail, editProfileId
      ? () => api.patch(`/api/v1/import-profiles/${editProfileId}`, body)
      : () => api.post("/api/v1/import-profiles", body));
    if (r) {
      ok(editProfileId ? `Profile "${r.name}" v${r.version} updated.` : `Profile "${r.name}" v${r.version} created.`);
      if (editProfileId) resetProfileForm();
      load();
    }
  };
  const startEdit = (a: any) => {
    setEditId(a.id); setEditName(a.name); setEditType(a.account_type || "bank"); setEditCurrency(a.currency || "");
  };
  const saveEdit = async (a: any) => {
    const r = await loadOrFail(fail, () => api.patch(`/api/v1/accounts/${a.id}`, {
      name: editName.trim(), account_type: editType, currency: editCurrency.trim() ? editCurrency.trim().toUpperCase() : null,
    }));
    if (r) { ok(`Account "${r.name}" updated.`); setEditId(""); load(); }
  };
  const removeAccount = async (a: any) => {
    if (!window.confirm(`Delete account "${a.name}"? Imported data and audit history are kept, but the account and its profiles are removed from the active lists.`)) return;
    const r = await loadOrFail(fail, () => api.del(`/api/v1/accounts/${a.id}`));
    if (r) {
      const extra = r.deleted_profiles ? ` (${r.deleted_profiles} profile(s) removed from the list)` : "";
      ok(`Account "${a.name}" deleted${extra}.`);
      if (editId === a.id) setEditId("");
      if (profAcct === a.id) setProfAcct("");
      load();
    }
  };
  const cfgSummary = (c: any) => {
    if (!c) return "—";
    const m = c.column_mapping || {};
    return `ref=${m.external_reference || "—"} · amount=${m.amount || "—"} · cur=${m.currency || c.default_currency || "—"} · date=${m.transaction_date || "—"} (${c.date_format || "%Y-%m-%d"}) · dec "${c.decimal_separator ?? "."}" thou "${c.thousands_separator ?? ","}" · delim "${c.csv_delimiter === "\\t" ? "tab" : (c.csv_delimiter ?? ",")}" · ${c.encoding || "utf-8"} · ${c.sign_convention || "SIGNED_AS_PROVIDED"}` + (m.description || m.memo ? ` · memo=${m.description || m.memo}` : "") + (m.counterparty ? ` · counterparty=${m.counterparty}` : "");
  };
  return (<>
    <h1>Data Sources &amp; Import Profiles</h1>
    <div className="card"><h2 style={{ marginTop: 0 }}>Accounts</h2>
      <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/accounts", { name: acctName, account_type: acctType, currency: acctCurrency.trim() || null })); if (r) { ok("Account created"); setAcctName(""); setAcctCurrency(""); load(); } }}>
        <div className="row">
          <input required placeholder="Account name" aria-label="Account name" value={acctName} onChange={(e) => setAcctName(e.target.value)} style={{ minWidth: 200 }} />
          <select value={acctType} onChange={(e) => setAcctType(e.target.value)} aria-label="Account type">
            <option>bank</option><option>payment_provider</option><option>internal</option><option>erp</option></select>
          <input placeholder="Currency (optional)" aria-label="Account currency" value={acctCurrency} onChange={(e) => setAcctCurrency(e.target.value.toUpperCase())} style={{ width: 150 }} />
          <button className="primary">Create account</button></div></form>
      <table style={{ marginTop: 12 }}><thead><tr><th>Name</th><th>Type</th><th>Currency</th><th>Actions</th></tr></thead><tbody>
        {accounts.map((a) => editId === a.id ? (
          <tr key={a.id}>
            <td><input aria-label="Edit account name" value={editName} onChange={(e) => setEditName(e.target.value)} style={{ width: "100%" }} /></td>
            <td><select aria-label="Edit account type" value={editType} onChange={(e) => setEditType(e.target.value)}>
              <option>bank</option><option>payment_provider</option><option>internal</option><option>erp</option></select></td>
            <td><input aria-label="Edit account currency" value={editCurrency} onChange={(e) => setEditCurrency(e.target.value.toUpperCase())} placeholder="—" style={{ width: 80 }} /></td>
            <td><div className="row" style={{ gap: 6 }}>
              <button className="small primary" type="button" onClick={() => saveEdit(a)}>Save</button>
              <button className="small" type="button" onClick={() => setEditId("")}>Cancel</button></div></td>
          </tr>
        ) : (
          <tr key={a.id}><td>{a.name}</td><td>{a.account_type}</td><td>{a.currency || "—"}</td>
            <td><div className="row" style={{ gap: 6 }}>
              <button className="small" type="button" aria-label={`Edit ${a.name}`} onClick={() => startEdit(a)}>Edit</button>
              <button className="small" type="button" aria-label={`Delete ${a.name}`} onClick={() => removeAccount(a)}>Delete</button></div></td></tr>
        ))}</tbody></table>
      {accounts.length === 0 && <p className="muted">No accounts yet.</p>}
    </div>
    <div className="card"><h2 style={{ marginTop: 0 }}>{editProfileId ? "Edit import profile" : "New import profile"}</h2>
      <p className="small muted">Column names must match the file headers exactly. Dates, separators and sign convention are part of the profile and never guessed. Saving changes updates the profile in place for future imports.</p>
      <form onSubmit={saveProfile}>
        <div className="grid2">
          <div>
            <label className="fl" htmlFor="pa">Account</label>
            <select id="pa" required value={profAcct} onChange={(e) => setProfAcct(e.target.value)} style={{ width: "100%" }}>
              <option value="">Select…</option>{accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
            <label className="fl" htmlFor="pn">Profile name</label>
            <input id="pn" required value={profName} onChange={(e) => setProfName(e.target.value)} style={{ width: "100%" }} placeholder="e.g. Factures clients CSV" />
            <div className="row" style={{ marginTop: 10 }}>
              <div><label className="fl" htmlFor="pv">Version</label><input id="pv" type="number" min={1} value={profVersion} onChange={(e) => setProfVersion(e.target.value)} style={{ width: 80 }} /></div>
              <div><label className="fl" htmlFor="sc">Sign convention</label>
                <select id="sc" value={signConv} onChange={(e) => setSignConv(e.target.value)}>
                  <option value="SIGNED_AS_PROVIDED">SIGNED_AS_PROVIDED (+ in / − out)</option>
                  <option value="CREDIT_POSITIVE">CREDIT_POSITIVE (+ = money in)</option>
                  <option value="DEBIT_POSITIVE">DEBIT_POSITIVE (+ = money out)</option>
                  <option value="ABSOLUTE_WITH_DIRECTION">ABSOLUTE_WITH_DIRECTION (uses direction col)</option>
                  <option value="SOURCE_SPECIFIC_MAPPING">SOURCE_SPECIFIC_MAPPING (±1 per type)</option>
                </select></div>
            </div>
            {signConv === "SOURCE_SPECIFIC_MAPPING" && (<>
              <label className="fl" htmlFor="sm">Sign mapping (type=±1, …)</label>
              <input id="sm" value={signMapping} onChange={(e) => setSignMapping(e.target.value)} style={{ width: "100%" }} className="mono" /></>)}
            <div className="row" style={{ marginTop: 10 }}>
              <div><label className="fl" htmlFor="df">Date format</label>
                <input id="df" list="datefmts" value={dateFormat} onChange={(e) => setDateFormat(e.target.value)} style={{ width: 130 }} className="mono" />
                <datalist id="datefmts"><option value="%Y-%m-%d" /><option value="%d/%m/%Y" /><option value="%m/%d/%Y" /><option value="%d-%m-%Y" /><option value="%Y/%m/%d" /><option value="%d.%m.%Y" /></datalist></div>
              <div><label className="fl" htmlFor="ds">Decimal</label><select id="ds" value={decSep} onChange={(e) => setDecSep(e.target.value)}><option value=".">.</option><option value=",">,</option></select></div>
              <div><label className="fl" htmlFor="ts">Thousands</label><select id="ts" value={thouSep} onChange={(e) => setThouSep(e.target.value)}>
                <option value=",">,</option><option value=".">.</option><option value=" ">space</option><option value="(none)">(none)</option></select></div>
              <div><label className="fl" htmlFor="dc">Default currency</label>
                <input id="dc" value={defaultCurrency} onChange={(e) => setDefaultCurrency(e.target.value.toUpperCase())} style={{ width: 70 }} placeholder="DZD" /></div>
            </div>
            <div className="row" style={{ marginTop: 10 }}>
              <div><label className="fl" htmlFor="cd">CSV delimiter</label>
                <select id="cd" value={csvDelim} onChange={(e) => setCsvDelim(e.target.value)}>
                  <option value=",">, comma</option><option value=";">; semicolon</option>
                  <option value={"\t"}>tab</option><option value="|">| pipe</option></select></div>
              <div><label className="fl" htmlFor="enc">CSV encoding</label>
                <select id="enc" value={encoding} onChange={(e) => setEncoding(e.target.value)}>
                  <option value="utf-8">UTF-8</option><option value="cp1252">Windows-1252</option>
                  <option value="latin-1">Latin-1</option></select></div>
            </div>
            <p className="small muted" style={{ marginTop: 8 }}>Default currency is used when there is no currency column in the file.</p>
          </div>
          <div>
            <label className="fl" htmlFor="mr">Column → external reference (invoice no.) *</label>
            <input id="mr" required value={mapRef} onChange={(e) => setMapRef(e.target.value)} style={{ width: "100%" }} />
            <label className="fl" htmlFor="ma">Column → amount (signed, gross) *</label>
            <input id="ma" required value={mapAmount} onChange={(e) => setMapAmount(e.target.value)} style={{ width: "100%" }} />
            <label className="fl" htmlFor="md">Column → date *</label>
            <input id="md" required value={mapDate} onChange={(e) => setMapDate(e.target.value)} style={{ width: "100%" }} />
            <div className="row">
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mc">Column → currency</label><input id="mc" value={mapCurrency} onChange={(e) => setMapCurrency(e.target.value)} style={{ width: "100%" }} /></div>
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mt">Column → type</label><input id="mt" value={mapType} onChange={(e) => setMapType(e.target.value)} style={{ width: "100%" }} /></div>
            </div>
            <div className="row">
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mf">Column → fee</label><input id="mf" value={mapFee} onChange={(e) => setMapFee(e.target.value)} style={{ width: "100%" }} /></div>
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mrel">Column → related ref</label><input id="mrel" value={mapRelated} onChange={(e) => setMapRelated(e.target.value)} style={{ width: "100%" }} /></div>
            </div>
            <div className="row">
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mdir">Column → direction (credit/debit)</label><input id="mdir" value={mapDirection} onChange={(e) => setMapDirection(e.target.value)} style={{ width: "100%" }} /></div>
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mtd">Type default if no type column</label><input id="mtd" disabled value="payment" style={{ width: "100%" }} /></div>
            </div>
            <div className="row">
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mmemo">Column → description / memo (e.g. libellé)</label><input id="mmemo" value={mapMemo} onChange={(e) => setMapMemo(e.target.value)} style={{ width: "100%" }} placeholder="optional — used to find invoice refs in bank memos" /></div>
              <div style={{ flex: 1 }}><label className="fl" htmlFor="mcp">Column → counterparty (client)</label><input id="mcp" value={mapCounterparty} onChange={(e) => setMapCounterparty(e.target.value)} style={{ width: "100%" }} placeholder="optional — enables counterparty grouping" /></div>
            </div>
            <p className="small muted">Common types: payment, settlement, payout, bank_credit, bank_debit, refund, reversal, chargeback, fee. Aliases: invoice/facture → payment, avoir/credit_note → refund.</p>
          </div>
        </div>
        <p style={{ marginTop: 14 }}><button className="primary">{editProfileId ? "Save changes" : "Create profile"}</button>
          {editProfileId && <button type="button" style={{ marginLeft: 8 }} onClick={resetProfileForm}>Cancel edit</button>}</p>
      </form>
      <table style={{ marginTop: 10 }}><thead><tr><th>Name</th><th>Version</th><th>Account</th><th>Config</th><th>Actions</th></tr></thead><tbody>
        {profiles.map((p) => <tr key={p.id}><td>{p.name}</td><td>v{p.version}</td>
          <td>{accounts.find((a) => a.id === p.account_id)?.name || "—"}</td>
          <td className="evidence">{cfgSummary(p.config)}</td>
          <td><div className="row" style={{ gap: 6 }}>
            <button className="small" type="button" aria-label={`Edit profile ${p.name}`} onClick={() => startEditProfile(p)}>Edit</button>
            <button className="small" type="button" aria-label={`Delete profile ${p.name}`} onClick={() => removeProfile(p)}>Delete</button></div></td></tr>)}</tbody></table>
      {profiles.length === 0 && <p className="muted">No profiles yet.</p>}
    </div>
  </>);
}

function Imports({ fail, ok }: any) {
  const [batches, setBatches] = useState<any[]>([]); const [profiles, setProfiles] = useState<any[]>([]);
  const [accounts, setAccounts] = useState<any[]>([]); const [sel, setSel] = useState<any>(null);
  const [rows, setRows] = useState<any[]>([]); const [profileId, setProfileId] = useState(""); const [acctId, setAcctId] = useState("");
  const load = async () => {
    const b = await loadOrFail(fail, () => api.get("/api/v1/imports?size=100")); if (b) setBatches(b.items || []);
    const p = await loadOrFail(fail, () => api.get("/api/v1/import-profiles")); if (p) setProfiles(p);
    const a = await loadOrFail(fail, () => api.get("/api/v1/accounts")); if (a) setAccounts(a);
  };
  useEffect(() => { load(); }, []); // eslint-disable-line
  const viewRows = async (b: any) => { setSel(b); const r = await loadOrFail(fail, () => api.get(`/api/v1/imports/${b.id}/rows?size=200`)); if (r) setRows(r.items || []); };
  return (<>
    <h1>Import Batches</h1>
    <div className="card"><h2 style={{ marginTop: 0 }}>Upload</h2>
      <form onSubmit={async (e) => { e.preventDefault(); const fd = new FormData(e.currentTarget as HTMLFormElement);
        const r = await loadOrFail(fail, () => api.postForm("/api/v1/imports", fd));
        if (r) { ok(`Staged: ${r.valid_rows} valid, ${r.invalid_rows} invalid, ${r.duplicate_rows} duplicate candidates of ${r.total_rows} rows.`); load(); } }}>
        <div className="row">
          <select name="profile_id" required value={profileId} onChange={(e) => setProfileId(e.target.value)} aria-label="Import profile">
            <option value="">Profile…</option>{profiles.map((p) => <option key={p.id} value={p.id}>{p.name} v{p.version}</option>)}</select>
          <select name="account_id" required value={acctId} onChange={(e) => setAcctId(e.target.value)} aria-label="Account">
            <option value="">Account…</option>{accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
          <input type="file" name="file" accept=".csv,.xlsx" required aria-label="File" />
          <button className="primary">Stage import</button>
        </div></form></div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Batches</h2>
      <table><thead><tr><th>File</th><th>Status</th><th className="num">Rows</th><th className="num">Valid</th><th className="num">Invalid</th><th className="num">Duplicates</th><th>Actions</th></tr></thead>
        <tbody>{batches.map((b) => <tr key={b.id} className={sel?.id === b.id ? "selected" : ""}>
          <td>{b.original_filename}</td><td><span className={pillClass(b.status)}>{b.status}</span></td>
          <td className="num">{b.total_rows}</td><td className="num">{b.valid_rows}</td><td className="num">{b.invalid_rows}</td><td className="num">{b.duplicate_rows}</td>
          <td><div className="row"><button className="small" onClick={() => viewRows(b)}>Rows</button>
            {b.status === "STAGED" && <button className="small" onClick={async () => { const r = await loadOrFail(fail, () => api.post(`/api/v1/imports/${b.id}/commit`, { accept_invalid_excluded: true })); if (r) { ok(`Committed: ${r.created_transactions} transactions created (invalid rows preserved, not imported).`); load(); } }}>Commit valid rows</button>}</div></td></tr>)}
        </tbody></table>
      {batches.length === 0 && <p className="muted">No batches yet.</p>}
    </div>
    {sel && <div className="card"><h2 style={{ marginTop: 0 }}>Staged rows — {sel.original_filename}</h2>
      <p className="small muted">Original rows · invalid rows retained with reasons</p>
      <table><thead><tr><th>Row</th><th>Valid</th><th>Duplicate?</th><th>Raw evidence</th><th>Validation errors</th></tr></thead>
        <tbody>{rows.map((r) => <tr key={r.id}><td>{r.row_number}</td><td>{r.is_valid ? "Yes" : "No"}</td><td>{r.duplicate_candidate ? "Candidate" : "—"}</td>
          <td className="evidence">{fmtEv(r.raw)}</td><td className="evidence">{(r.validation_errors || []).join("; ") || "—"}</td></tr>)}</tbody></table>
    </div>}
  </>);
}

function Transactions({ fail }: any) {
  const initialQ = () => localStorage.getItem("match_txn_q") || "";
  const [items, setItems] = useState<any[]>([]); const [total, setTotal] = useState(0); const [page, setPage] = useState(1);
  const [q, setQ] = useState(initialQ); const [detail, setDetail] = useState<any>(null);
  const load = async (p = page, query = q) => { const r = await loadOrFail(fail, () => api.get(`/api/v1/transactions?page=${p}&size=100${query ? `&q_text=${encodeURIComponent(query)}` : ""}`)); if (r) { setItems(r.items || []); setTotal(r.total || 0); } };
  useEffect(() => { load(1, initialQ()); }, []); // eslint-disable-line
  return (<>
    <h1>Transactions</h1>
    <div className="row" style={{ marginBottom: 12 }}>
      <input placeholder="Search reference…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search reference" />
      <button onClick={() => { setPage(1); load(1, q); }}>Search</button>
      <span className="muted">{total} records</span></div>
    <div className="card" style={{ padding: 0, overflowX: "auto" }}>
      <table><thead><tr><th>Reference</th><th>Type</th><th>Direction</th><th className="num">Amount</th><th>Cur</th><th>Original text</th><th>Fee</th><th>Date</th></tr></thead>
        <tbody>{items.map((t) => <tr key={t.id} onClick={async () => { const d = await loadOrFail(fail, () => api.get(`/api/v1/transactions/${t.id}`)); if (d) setDetail(d); }} style={{ cursor: "pointer" }}>
          <td>{t.external_reference}</td><td>{t.transaction_type}</td><td>{t.direction === "credit" ? "Credit (in)" : "Debit (out)"}</td><td className="num">{fmtAmount(t.signed_amount)}</td><td>{t.currency}</td>
          <td className="mono">{t.original_amount_text}</td><td className="num">{fmtAmount(t.fee_amount)}</td><td>{(t.transaction_at || "").slice(0, 10)}</td></tr>)}</tbody></table>
      {items.length === 0 && <p className="muted" style={{ padding: 14 }}>No committed transactions.</p>}
    </div>
    <div className="row"><button disabled={page <= 1} onClick={() => { setPage(page - 1); load(page - 1); }}>Previous</button>
      <span className="muted">Page {page}</span><button disabled={page * 100 >= total} onClick={() => { setPage(page + 1); load(page + 1); }}>Next</button></div>
    {detail && <div className="card"><h2 style={{ marginTop: 0 }}>Transaction detail — {detail.external_reference}</h2>
      <p className="evidence">Normalized: {detail.signed_amount} {detail.currency} ({detail.direction}) · fee {fmtAmount(detail.fee_amount)} · net {fmtAmount(detail.net_settlement_amount)}</p>
      <p className="evidence">Sign convention: {detail.sign_convention || "SIGNED_AS_PROVIDED"} · Source direction: {detail.source_direction_raw || "— (from amount sign)"}</p>
      <p className="evidence">Normalization: {fmtEv(detail.normalization_evidence)}</p>
      <p className="evidence">Original evidence: {fmtEv(detail.source_record?.raw)} (row {detail.source_record?.row_number})</p>
      <p className="evidence">Related reference: {detail.related_reference || "—"} · Description/memo: {detail.memo || "—"} · Counterparty: {detail.counterparty || "—"} · Original amount text: <span className="mono">{detail.original_amount_text}</span></p></div>}
  </>);
}

function Rules({ fail, ok }: any) {
  const [rules, setRules] = useState<any[]>([]); const [name, setName] = useState(""); const [tol, setTol] = useState("3");
  const [feeTol, setFeeTol] = useState("0.00"); const [allowUnscoped, setAllowUnscoped] = useState(false);
  const [refNorm, setRefNorm] = useState("trim");
  const load = async () => { const r = await loadOrFail(fail, () => api.get("/api/v1/rules")); if (r) setRules(r); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  return (<>
    <h1>Reconciliation Rules</h1>
    <div className="card"><form onSubmit={async (e) => { e.preventDefault();
      const version = rules.filter((r) => r.name === name).length + 1;
      const r = await loadOrFail(fail, () => api.post("/api/v1/rules", { name, version, config: {
        date_tolerance_days: Number(tol), fee_tolerance_amount: feeTol.trim() || "0.00",
        reference_normalization: refNorm,
        allow_unscoped_exact_sum: allowUnscoped, auto_confirm_exact: true, max_group_size: 4,
        candidate_search_limit: 20000 } }));
      if (r) { ok(`Rule ${name} v${version} created.`); load(); } }}>
      <div className="row"><input required placeholder="Rule name" value={name} onChange={(e) => setName(e.target.value)} aria-label="Rule name" />
        <label htmlFor="tol" className="muted">Date tolerance (days)</label><input id="tol" type="number" min={0} value={tol} onChange={(e) => setTol(e.target.value)} style={{ width: 80 }} />
        <label htmlFor="feetol" className="muted">Fee tolerance (amount)</label><input id="feetol" inputMode="decimal" value={feeTol} onChange={(e) => setFeeTol(e.target.value)} aria-label="Fee tolerance amount" style={{ width: 90 }} placeholder="0.00" />
        <label htmlFor="refnorm" className="muted">Reference normalization</label>
        <select id="refnorm" value={refNorm} onChange={(e) => setRefNorm(e.target.value)} aria-label="Reference normalization">
          <option value="trim">trim</option>
          <option value="trim_case">trim + uppercase</option>
          <option value="strip_separators">uppercase + strip separators</option>
          <option value="trim_case_strip_separators">trim + uppercase + strip separators</option>
        </select>
        <button className="primary">Create version</button></div>
      <div className="row" style={{ marginTop: 8 }}>
        <label className="row" style={{ display: "flex", gap: 6 }}>
          <input type="checkbox" checked={allowUnscoped} onChange={(e) => setAllowUnscoped(e.target.checked)} aria-label="Allow unscoped exact-sum fallback" />
          Allow unscoped exact-sum fallback (low confidence, unlinked; opt-in)</label>
      </div></form>
      <table style={{ marginTop: 12 }}><thead><tr><th>Name</th><th>Version</th><th>Config</th></tr></thead>
        <tbody>{rules.map((r) => <tr key={r.id}><td>{r.name}</td><td>v{r.version}</td><td className="evidence">{fmtEv(r.config)}</td></tr>)}</tbody></table>
    </div></>);
}

function Runs({ fail, ok }: any) {
  const [runs, setRuns] = useState<any[]>([]); const [batches, setBatches] = useState<any[]>([]); const [rules, setRules] = useState<any[]>([]);
  const [sel, setSel] = useState<any>(null); const [matches, setMatches] = useState<any[]>([]); const [exc, setExc] = useState<any[]>([]);
  const [ruleId, setRuleId] = useState(""); const [leftIds, setLeftIds] = useState<string[]>([]); const [rightIds, setRightIds] = useState<string[]>([]);
  const load = async () => {
    const r = await loadOrFail(fail, () => api.get("/api/v1/runs")); if (r) setRuns(r);
    const b = await loadOrFail(fail, () => api.get("/api/v1/imports?size=100")); if (b) setBatches((b.items || []).filter((x: any) => x.status === "COMMITTED"));
    const ru = await loadOrFail(fail, () => api.get("/api/v1/rules")); if (ru) setRules(ru);
  };
  useEffect(() => { load(); }, []); // eslint-disable-line
  const open = async (run: any) => { setSel(run);
    const m = await loadOrFail(fail, () => api.get(`/api/v1/runs/${run.id}/matches?size=500`)); if (m) setMatches(m.items || []);
    const e = await loadOrFail(fail, () => api.get(`/api/v1/runs/${run.id}/exceptions?size=500`)); if (e) setExc(e.items || []);
    const d = await loadOrFail(fail, () => api.get(`/api/v1/runs/${run.id}`)); if (d) setSel(d); };
  const acted = async (fn: () => Promise<any>, note: string) => { const r = await loadOrFail(fail, fn); if (r) { ok(note); if (sel) open(sel); load(); return r; } };
  const [selMap, setSelMap] = useState<Record<string, string[]>>({});
  const toggleSel = (gid: string, tid: string) =>
    setSelMap((prev) => { const cur = prev[gid] || []; return { ...prev, [gid]: cur.includes(tid) ? cur.filter((x) => x !== tid) : [...cur, tid] }; });
  const toggle = (setter: any, arr: string[], id: string) => setter(arr.includes(id) ? arr.filter((x) => x !== id) : [...arr, id]);
  const leftGroups = (status: string) => new Set(matches.filter((m) => m.status === status
    && (m.members || []).some((x: any) => x.side === "left")).map((m) => m.id)).size;
  const committed = batches;
  return (<>
    <h1>Runs &amp; Matches</h1>
    <div className="card"><h2 style={{ marginTop: 0 }}>New run</h2>
      <div className="grid2">
        <div><h3>Left side (source)</h3>{committed.map((b) => <label key={b.id} className="row" style={{ display: "flex" }}>
          <input type="checkbox" checked={leftIds.includes(b.id)} onChange={() => toggle(setLeftIds, leftIds, b.id)} /> {b.original_filename}</label>)}
          {committed.length === 0 && <p className="muted">No committed batches.</p>}</div>
        <div><h3>Right side (settlement)</h3>{committed.map((b) => <label key={b.id} className="row" style={{ display: "flex" }}>
          <input type="checkbox" checked={rightIds.includes(b.id)} onChange={() => toggle(setRightIds, rightIds, b.id)} /> {b.original_filename}</label>)}</div>
      </div>
      <div className="row" style={{ marginTop: 12 }}>
        <select value={ruleId} onChange={(e) => setRuleId(e.target.value)} aria-label="Rule version">
          <option value="">Rule version…</option>{rules.map((r) => <option key={r.id} value={r.id}>{r.name} v{r.version}</option>)}</select>
        <button className="primary" onClick={async () => { const r = await loadOrFail(fail, () => api.post("/api/v1/runs", { rule_id: ruleId, left_batch_ids: leftIds, right_batch_ids: rightIds }));
          if (r) { ok(`Run ${r.status}: matched ${r.control_totals?.matched_left_count}/${r.control_totals?.left_count} left, residual ${fmtEv(r.control_totals?.residual_by_currency)}${r.candidate_search_truncated ? " (candidate search truncated — see limits)" : ""}.`); load(); open(r); } }}>Run reconciliation</button>
      </div></div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Runs</h2>
      <table><thead><tr><th>Run</th><th>Status</th><th className="num">Matched</th><th className="num">Unmatched L/R</th><th>Residuals</th><th>Actions</th></tr></thead>
        <tbody>{runs.map((r) => <tr key={r.id} className={sel?.id === r.id ? "selected" : ""}><td className="mono">{r.id.slice(0, 8)}…</td>
          <td><span className={pillClass(r.status)}>{r.status}</span></td>
          <td className="num">{r.control_totals?.matched_left_count ?? "—"}/{r.control_totals?.left_count ?? "—"}</td>
          <td className="num">{r.control_totals?.unmatched_left_count ?? "—"} / {r.control_totals?.unmatched_right_count ?? "—"}</td>
          <td className="evidence">{fmtEv(r.control_totals?.residual_by_currency)}</td>
          <td><div className="row"><button className="small" onClick={() => open(r)}>Inspect</button>
            <a className="small" href={`/api/v1/runs/${r.id}/export.csv`} onClick={async (e) => { e.preventDefault(); const res = await fetch(`/api/v1/runs/${r.id}/export.csv`, { credentials: "include" }); if (!res.ok) { fail(new Error("Export failed")); return; } const blob = await res.blob(); const url = URL.createObjectURL(blob); const a = document.createElement("a"); a.href = url; a.download = `run-${r.id}.csv`; a.click(); URL.revokeObjectURL(url); ok("Export downloaded (formula-injection escaped)."); }}>Export CSV</a>
            {r.status === "COMPLETED" && <button className="small" onClick={() => acted(() => api.post(`/api/v1/runs/${r.id}/finalize`, { acknowledge_open_high_exceptions: true, acknowledge_unconfirmed_suggestions: true }), "Run finalized (with explicit acknowledgements recorded in audit).")}>Finalize</button>}</div></td></tr>)}
        </tbody></table>
      {runs.length === 0 && <p className="muted">No runs yet.</p>}
    </div>
    {sel && <div className="card"><h2 style={{ marginTop: 0 }}>Match groups — run {sel.id.slice(0, 8)}…</h2>
      <p className="small muted">Left {sel.control_totals?.left_totals_by_currency ? fmtEv(sel.control_totals.left_totals_by_currency) : "—"} · Right {sel.control_totals?.right_totals_by_currency ? fmtEv(sel.control_totals.right_totals_by_currency) : "—"}</p>
      {sel.control_totals && sel.control_totals.confirmed_left_count !== undefined && (
        <p className="small muted" style={{ marginTop: 2 }}>
          Left: {sel.control_totals.confirmed_left_count} confirmed txns ({leftGroups("CONFIRMED")} groups) · {sel.control_totals.pending_left_count} pending txns ({leftGroups("SUGGESTED")} groups) · {sel.control_totals.ambiguous_left_count} ambiguous txns ({leftGroups("AMBIGUOUS")} groups) · {sel.control_totals.unmatched_left_count} unmatched
        </p>
      )}
      <table><thead><tr><th>Classification</th><th>Status</th><th>Cur</th><th className="num">Left</th><th className="num">Right</th><th className="num">Fee</th><th>Evidence</th><th>Decision</th></tr></thead>
        <tbody>{matches.map((m) => <tr key={m.id}><td>{m.classification}</td><td><span className={pillClass(m.status)}>{m.status}</span></td><td>{m.currency}</td>
          <td className="num">{m.left_total}</td><td className="num">{m.right_total}</td><td className="num">{m.fee_total}</td>
          <td className="evidence">{fmtEv(m.evidence)}</td>
          <td>{(m.status === "SUGGESTED" || m.status === "AMBIGUOUS") && <div>
            {m.status === "AMBIGUOUS" && <div className="evidence" style={{ marginBottom: 6 }}>
              <div className="muted small">Select the actual allocation:</div>
              {(m.members || []).map((mem: any) => (
                <label key={mem.transaction_id} className="row" style={{ display: "flex" }}>
                  <input type="checkbox" checked={(selMap[m.id] || []).includes(mem.transaction_id)}
                    onChange={() => toggleSel(m.id, mem.transaction_id)} />
                  {mem.side === "left" ? "Source" : "Settlement"} · {mem.external_reference} · {mem.amount} {mem.currency}
                </label>
              ))}
            </div>}
            <div className="row">
            <button className="small" onClick={() => {
              const chosen = selMap[m.id] || [];
              const body = m.status === "AMBIGUOUS"
                ? { reason: "manual allocation selection",
                    selected_left_ids: (m.members || []).filter((x: any) => x.side === "left" && chosen.includes(x.transaction_id)).map((x: any) => x.transaction_id),
                    selected_right_ids: (m.members || []).filter((x: any) => x.side === "right" && chosen.includes(x.transaction_id)).map((x: any) => x.transaction_id) }
                : { reason: "evidence reviewed in UI" };
              acted(() => api.post(`/api/v1/matches/${m.id}/confirm`, body), "Match confirmed.");
            }}>Confirm</button>
            <button className="small" onClick={() => acted(() => api.post(`/api/v1/matches/${m.id}/reject`, { reason: "rejected after review" }), "Match rejected.")}>Reject</button></div></div>}</td></tr>)}
        </tbody></table>
      {matches.length === 0 && <p className="muted">No match groups.</p>}
      <h3>Exceptions in this run ({exc.length})</h3>
      <table><thead><tr><th>Type</th><th>Severity</th><th>Status</th><th>Evidence</th></tr></thead>
        <tbody>{exc.map((e) => <tr key={e.id}><td>{e.type}</td><td>{e.severity}</td><td><span className={pillClass(e.status)}>{e.status}</span></td><td className="evidence">{fmtEv(e.evidence)}</td></tr>)}</tbody></table>
    </div>}
  </>);
}

function Exceptions({ fail, ok }: any) {
  const [items, setItems] = useState<any[]>([]); const [status, setStatus] = useState(""); const [resolution, setResolution] = useState<Record<string, string>>({});
  const load = async (s = status) => { const r = await loadOrFail(fail, () => api.get(`/api/v1/exceptions?size=200${s ? `&status_filter=${s}` : ""}`)); if (r) setItems(r.items || []); };
  useEffect(() => { load(""); }, []); // eslint-disable-line
  const act = async (fn: () => Promise<any>, note: string) => { const r = await loadOrFail(fail, fn); if (r) { ok(note); load(); } };
  return (<>
    <h1>Exceptions</h1>
    <div className="row" style={{ marginBottom: 10 }}>
      <select value={status} onChange={(e) => setStatus(e.target.value)} aria-label="Status filter">
        <option value="">All statuses</option>{["OPEN", "ASSIGNED", "UNDER_REVIEW", "WAITING_FOR_INFORMATION", "RESOLVED", "REJECTED", "REOPENED"].map((s) => <option key={s}>{s}</option>)}</select>
      <button onClick={() => load()}>Filter</button></div>
    <div className="card" style={{ padding: 0, overflowX: "auto" }}>
      <table><thead><tr><th>Type</th><th>Severity</th><th>Status</th><th>Amount</th><th>Evidence</th><th>Resolution / actions</th></tr></thead>
        <tbody>{items.map((e) => <tr key={e.id}><td>{e.type}</td><td>{e.severity}</td><td><span className={pillClass(e.status)}>{e.status}</span></td>
          <td className="num">{e.amount ? `${e.amount} ${e.currency || ""}` : "—"}</td>
          <td className="evidence">{fmtEv(e.evidence)}</td>
          <td>{e.resolution && <div className="evidence">{e.resolution}</div>}
            {!["RESOLVED", "REJECTED"].includes(e.status) && <div className="row">
              <input placeholder="Resolution reason" aria-label="Resolution reason" style={{ width: 170 }} value={resolution[e.id] || ""} onChange={(ev) => setResolution({ ...resolution, [e.id]: ev.target.value })} />
              <button className="small" onClick={() => act(() => api.post(`/api/v1/exceptions/${e.id}/resolve`, { resolution: resolution[e.id] || "", status: "RESOLVED" }), "Exception resolved.")}>Resolve</button></div>}
            {["RESOLVED", "REJECTED"].includes(e.status) && <button className="small" onClick={() => act(() => api.post(`/api/v1/exceptions/${e.id}/reopen`, { reason: "reopened from UI" }), "Exception reopened (audited).")}>Reopen</button>}
          </td></tr>)}</tbody></table>
      {items.length === 0 && <p className="muted" style={{ padding: 14 }}>No exceptions.</p>}
    </div></>);
}

function Approvals({ fail, ok }: any) {
  const [items, setItems] = useState<any[]>([]); const [amount, setAmount] = useState(""); const [currency, setCurrency] = useState("DZD"); const [reason, setReason] = useState("");
  const load = async () => { const r = await loadOrFail(fail, () => api.get("/api/v1/adjustments")); if (r) setItems(r); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  return (<>
    <h1>Approvals &amp; Adjustments</h1>
    <div className="card"><h2 style={{ marginTop: 0 }}>New adjustment</h2>
      <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/adjustments", { amount, currency, reason })); if (r) { ok("Adjustment created, pending approval."); setAmount(""); setReason(""); load(); } }}>
        <div className="row"><input required placeholder="Amount (decimal)" value={amount} onChange={(e) => setAmount(e.target.value)} aria-label="Amount" />
          <input required value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} style={{ width: 80 }} aria-label="Currency" />
          <input required placeholder="Reason" value={reason} onChange={(e) => setReason(e.target.value)} aria-label="Reason" style={{ minWidth: 260 }} />
          <button className="primary">Create (pending approval)</button></div></form></div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Adjustments</h2>
      <table><thead><tr><th>Amount</th><th>Reason</th><th>Status</th><th>Action</th></tr></thead>
        <tbody>{items.map((a) => <tr key={a.id}><td className="num">{a.amount} {a.currency}</td><td>{a.reason}</td>
          <td><span className={pillClass(a.status)}>{a.status}</span></td>
          <td>{a.status === "PENDING_APPROVAL" && <button className="small" onClick={async () => { const r = await loadOrFail(fail, () => api.post(`/api/v1/adjustments/${a.id}/approve`, { reason: "approved after review" })); if (r) { ok("Adjustment approved."); load(); } }}>Approve</button>}</td></tr>)}</tbody></table>
      {items.length === 0 && <p className="muted">No adjustments.</p>}
    </div></>);
}

function Audit({ fail }: any) {
  const [items, setItems] = useState<any[]>([]); const [verify, setVerify] = useState<any>(null); const [page, setPage] = useState(1); const [total, setTotal] = useState(0);
  const load = async (p = page) => { const r = await loadOrFail(fail, () => api.get(`/api/v1/audit?page=${p}&size=100`)); if (r) { setItems(r.items || []); setTotal(r.total || 0); } };
  useEffect(() => { load(1); }, []); // eslint-disable-line
  return (<>
    <h1>Audit History</h1>
    <p className="sub">Hash-chained audit log</p>
    <p><button className="primary" onClick={async () => { const r = await loadOrFail(fail, () => api.get("/api/v1/audit/verify")); if (r) setVerify(r); }}>Verify audit chain</button>
      {verify && <span className={pillClass(verify.ok ? "CONFIRMED" : "AMBIGUOUS")} style={{ marginLeft: 10 }}>{verify.ok ? `Chain intact · ${verify.checked} events` : `FAILED: ${verify.reason}`}</span>}</p>
    <div className="card" style={{ padding: 0, overflowX: "auto" }}>
      <table><thead><tr><th>Seq</th><th>Actor</th><th>Action</th><th>Entity</th><th>Reason</th><th>Hash</th></tr></thead>
        <tbody>{items.map((e, i) => <tr key={i}><td>{e.seq}</td><td>{e.actor}</td><td>{e.action}</td>
          <td className="evidence">{e.entity_type}:{String(e.entity_id).slice(0, 8)}</td><td className="evidence">{e.reason || "—"}</td>
          <td className="mono">{String(e.event_hash).slice(0, 12)}…</td></tr>)}</tbody></table>
      {items.length === 0 && <p className="muted" style={{ padding: 14 }}>No audit events.</p>}
    </div>
    <div className="row"><button disabled={page <= 1} onClick={() => { setPage(page - 1); load(page - 1); }}>Previous</button>
      <span className="muted">Page {page} · {total} events</span>
      <button disabled={page * 100 >= total} onClick={() => { setPage(page + 1); load(page + 1); }}>Next</button></div>
  </>);
}

function Settings({ fail, ok }: any) {
  const [users, setUsers] = useState<any[]>([]); const [email, setEmail] = useState(""); const [role, setRole] = useState("reviewer"); const [pw, setPw] = useState(""); const [me, setMe] = useState<any>(null);
  const [mfaSecret, setMfaSecret] = useState(""); const [mfaUri, setMfaUri] = useState("");
  const [mfaCode, setMfaCode] = useState(""); const [recoveryCodes, setRecoveryCodes] = useState<string[]>([]);
  const [orgMfa, setOrgMfa] = useState(false);
  const [editUserId, setEditUserId] = useState(""); const [editEmail, setEditEmail] = useState("");
  const [editRole, setEditRole] = useState("reviewer"); const [editActive, setEditActive] = useState(true);
  const [editPw, setEditPw] = useState("");
  const load = async () => { const u = await loadOrFail(fail, () => api.get("/api/v1/users")); if (u) setUsers(u);
    const m = await loadOrFail(fail, () => api.get("/api/v1/auth/me")); if (m) setMe(m);
    const o = await loadOrFail(fail, () => api.get("/api/v1/organization")); if (o) setOrgMfa(!!o.require_mfa); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  const startEditUser = (u: any) => {
    setEditUserId(u.id); setEditEmail(u.email || ""); setEditRole(u.role || "reviewer");
    setEditActive(!!u.is_active); setEditPw("");
  };
  const saveUser = async (u: any) => {
    const body: any = { email: editEmail.trim(), role: editRole, is_active: editActive };
    if (editPw.trim()) body.password = editPw;
    const r = await loadOrFail(fail, () => api.patch(`/api/v1/users/${u.id}`, body));
    if (r) { ok(`User "${r.email}" updated.`); setEditUserId(""); setEditPw(""); load(); }
  };
  const removeUser = async (u: any) => {
    if (!window.confirm(`Delete access for "${u.email}"? The account is deactivated immediately, all sessions are revoked, and audit history is preserved.`)) return;
    const r = await loadOrFail(fail, () => api.del(`/api/v1/users/${u.id}`));
    if (r) { ok(`User "${u.email}" deleted (deactivated, sessions revoked).`); if (editUserId === u.id) setEditUserId(""); load(); }
  };
  return (<>
    <h1>Organization &amp; Users</h1>
    {me && <div className="card"><h2 style={{ marginTop: 0 }}>Signed in as</h2><p className="evidence">{me.email} · role {me.role} · org <span className="mono">{me.org_id}</span></p></div>}
    <div className="card"><h2 style={{ marginTop: 0 }}>Organization policy</h2>
      <div className="row">
        <span>Require MFA for all users</span>
        <button className="small" onClick={async () => { const r = await loadOrFail(fail, () => api.patch("/api/v1/organization", { require_mfa: !orgMfa })); if (r) { setOrgMfa(!!r.require_mfa); ok(r.require_mfa ? "MFA now required — unenrolled users get restricted enroll-only sessions." : "MFA requirement disabled."); } }}>
          {orgMfa ? "Required: ON" : "Required: OFF"}
        </button>
      </div>
      {me?.mfa_enrollment_required && <p className="small muted" style={{ marginTop: 8 }}>Your account must enroll in MFA below before other sections unlock.</p>}
    </div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Authenticator (MFA)</h2>
      {!mfaSecret && <button onClick={async () => { const r = await loadOrFail(fail, () => api.post("/api/v1/auth/mfa/setup", {})); if (r) { setMfaSecret(r.secret); setMfaUri(r.otpauth_uri); } }}>Start MFA setup</button>}
      {mfaSecret && (<>
        <p className="small muted">Add this secret to your authenticator app, then confirm with a 6-digit code.</p>
        <p className="mono evidence">{mfaSecret}</p>
        <p className="evidence mono" style={{ wordBreak: "break-all" }}>{mfaUri}</p>
        <div className="row">
          <input placeholder="6-digit code" aria-label="MFA confirm code" value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} />
          <button className="primary" onClick={async () => { const r = await loadOrFail(fail, () => api.post("/api/v1/auth/mfa/confirm", { code: mfaCode })); if (r) { setRecoveryCodes(r.recovery_codes); setMfaCode(""); ok("MFA enabled. Store your recovery codes now."); } }}>Confirm &amp; enable</button>
        </div>
      </>)}
      {recoveryCodes.length > 0 && (<>
        <p className="small muted" style={{ marginTop: 12 }}>Recovery codes (shown once):</p>
        <pre className="mono evidence">{recoveryCodes.join("\n")}</pre>
      </>)}
      <div className="row" style={{ marginTop: 12 }}>
        <input placeholder="Code to disable MFA" aria-label="MFA disable code" value={mfaCode} onChange={(e) => setMfaCode(e.target.value)} />
        <button onClick={async () => { const r = await loadOrFail(fail, () => api.post("/api/v1/auth/mfa/disable", { code: mfaCode })); if (r) { ok("MFA disabled."); setMfaCode(""); setMfaSecret(""); setRecoveryCodes([]); } }}>Disable MFA</button>
      </div>
    </div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Create user (admins/owners)</h2>
      <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/users", { email, password: pw, role })); if (r) { ok("User created."); setEmail(""); setPw(""); load(); } }}>
        <div className="row"><input required type="email" placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)} aria-label="Email" />
          <input required type="password" placeholder="Password (10+)" minLength={10} value={pw} onChange={(e) => setPw(e.target.value)} aria-label="Password" />
          <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role">
            {["import_operator", "reconciliation_operator", "reviewer", "approver", "auditor", "read_only", "admin"].map((r) => <option key={r}>{r}</option>)}</select>
          <button className="primary">Create user</button></div></form>
      <table style={{ marginTop: 14 }}><thead><tr><th>Email</th><th>Role</th><th>Active</th><th>Actions</th></tr></thead>
        <tbody>{users.map((u) => editUserId === u.id ? (
          <tr key={u.id}>
            <td><input aria-label="Edit user email" value={editEmail} onChange={(e) => setEditEmail(e.target.value)} style={{ width: "100%" }} /></td>
            <td><select aria-label="Edit user role" value={editRole} onChange={(e) => setEditRole(e.target.value)}>
              {["owner", "admin", "import_operator", "reconciliation_operator", "reviewer", "approver", "auditor", "read_only"].map((r) => <option key={r}>{r}</option>)}</select></td>
            <td><label className="row" style={{ display: "flex", gap: 4 }}><input type="checkbox" checked={editActive} onChange={(e) => setEditActive(e.target.checked)} aria-label="Edit user active" /> Active</label></td>
            <td><div className="row" style={{ gap: 6 }}>
              <input type="password" aria-label="Edit user new password" placeholder="New password (optional)" minLength={10} value={editPw} onChange={(e) => setEditPw(e.target.value)} style={{ width: 180 }} />
              <button className="small primary" type="button" onClick={() => saveUser(u)}>Save</button>
              <button className="small" type="button" onClick={() => { setEditUserId(""); setEditPw(""); }}>Cancel</button></div></td>
          </tr>
        ) : (
          <tr key={u.id}><td>{u.email}{me?.id === u.id ? " (you)" : ""}</td><td>{u.role}</td>
            <td><span className={pillClass(u.is_active ? "APPROVED" : "REJECTED")}>{u.is_active ? "Active" : "Inactive"}</span></td>
            <td><div className="row" style={{ gap: 6 }}>
              <button className="small" type="button" aria-label={`Edit user ${u.email}`} onClick={() => startEditUser(u)}>Edit</button>
              {me?.id !== u.id && <button className="small" type="button" aria-label={`Delete user ${u.email}`} onClick={() => removeUser(u)}>Delete</button>}</div></td></tr>
        ))}</tbody></table>
      {users.length === 0 && <p className="muted">User listing requires an admin/owner/auditor role.</p>}
    </div></>);
}
