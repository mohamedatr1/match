import { useCallback, useEffect, useState } from "react";
import { api, clearToken, fmtAmount, fmtEv, getToken, setToken } from "./api";

type Section = "overview" | "sources" | "imports" | "transactions" | "rules" | "runs" | "exceptions" | "approvals" | "audit" | "settings";

const Icon = ({ d }: { d: string }) => (
  <svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" aria-hidden="true"><path d={d} /></svg>
);
const ICONS: Record<Section, string> = {
  overview: "M4 4h7v7H4zM13 4h7v7h-7zM4 13h7v7H4zM13 13h7v7h-7z",
  sources: "M12 3c4.7 0 8 1.1 8 2.5S16.7 8 12 8 4 6.9 4 5.5 7.3 3 12 3zM4 5.5V12c0 1.4 3.3 2.5 8 2.5s8-1.1 8-2.5V5.5M4 12v6.5c0 1.4 3.3 2.5 8 2.5s8-1.1 8-2.5V12",
  imports: "M12 15V4m0 0L8 8m4-4 4 4M4 16v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3",
  transactions: "M8 6h13M8 12h13M8 18h13M3.5 6h.01M3.5 12h.01M3.5 18h.01",
  rules: "M5 4h14v16H5zM9 8h6M9 12h6M9 16h4",
  runs: "M12 3l7 2.6V12c0 4.4-2.9 7.4-7 9-4.1-1.6-7-4.6-7-9V5.6L12 3zm-2.8 9.2 2 2 4-4.2",
  exceptions: "M12 4 2.5 20h19L12 4zm0 6v4.5m0 2.8h.01",
  approvals: "M21 12a9 9 0 1 1-2.6-6.4M21 4l-.8 5.2H15M9.5 12.2l2 2 4-4.4",
  audit: "M6 3h12v18l-3-2-3 2-3-2-3 2V3zm3 5h6M9 12h6",
  settings: "M12 9.5a2.5 2.5 0 1 0 0 5 2.5 2.5 0 0 0 0-5zM12 2.5v3M12 18.5v3M2.5 12h3M18.5 12h3M5 5l2.1 2.1M16.9 16.9 19 19M19 5l-2.1 2.1M7.1 16.9 5 19",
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

export default function App() {
  const [token, setTokenState] = useState<string | null>(getToken());
  const [section, setSection] = useState<Section>("overview");
  const [err, setErr] = useState("");
  const [msg, setMsg] = useState("");
  const [me, setMe] = useState<any>(null);
  const [openExc, setOpenExc] = useState<number>(0);
  const [topSearch, setTopSearch] = useState("");
  const fail = (e: any) => setErr(e?.message || String(e));
  const go = (s: Section) => { setSection(s); setErr(""); setMsg(""); };

  useEffect(() => {
    if (!token) return;
    api.get("/api/v1/auth/me").then(setMe).catch(() => {});
    api.get("/api/v1/reports/overview").then((d) => setOpenExc(d.open_exceptions || 0)).catch(() => {});
  }, [token]);

  if (!token) return <Login onLogin={(t) => { setToken(t); setTokenState(t); }} />;
  const initials = (me?.email || "M").slice(0, 2).toUpperCase();
  return (
    <div className="layout">
      <aside className="sidebar">
        <div className="brand"><span className="logo">M</span><span>Match<small>Financial reconciliation</small></span></div>
        <nav className="nav" aria-label="Primary">
          {NAV_GROUPS.map((g) => (
            <div key={g.label}>
              <div className="nav-group-label">{g.label}</div>
              {g.items.map((n) => (
                <button key={n.id} className={section === n.id ? "active" : ""} onClick={() => go(n.id)}>
                  <Icon d={ICONS[n.id]} />{n.label}
                </button>
              ))}
            </div>
          ))}
        </nav>
        <div className="side-foot">
          <button onClick={() => { clearToken(); setTokenState(null); }}>Sign out</button>
        </div>
      </aside>
      <div className="contentcol">
        <header className="topbar">
          <span className="crumb"><Icon d={ICONS[section]} />{SECTION_TITLES[section]}</span>
          <span className="spacer" />
          <form onSubmit={(e) => { e.preventDefault(); localStorage.setItem("match_txn_q", topSearch); setSection("transactions"); }} role="search">
            <input type="search" placeholder="Search reference…" aria-label="Search transactions" value={topSearch} onChange={(e) => setTopSearch(e.target.value)} />
            <button type="submit" className="small">Search</button>
          </form>
          <button className="bell" aria-label={`${openExc} open exceptions`} title="Open exceptions" onClick={() => go("exceptions")}>
            <svg width="19" height="19" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round"><path d="M18 9a6 6 0 1 0-12 0c0 6-2.5 7-2.5 7h17S18 15 18 9zM10 20a2.2 2.2 0 0 0 4 0" /></svg>
            {openExc > 0 && <span className="badge">{openExc}</span>}
          </button>
          <span className="userchip"><span className="avatar" aria-hidden="true">{initials}</span>
            <span className="un" title={me?.email || ""}>{me?.email || "Signed in"}</span></span>
        </header>
        <main className="main">
          {err && <div className="err" role="alert">{err}</div>}
          {msg && <div className="okbox" role="status">{msg}</div>}
          {section === "overview" && <Overview fail={fail} goto={go} me={me} />}
          {section === "sources" && <Sources fail={fail} ok={setMsg} />}
          {section === "imports" && <Imports fail={fail} ok={setMsg} />}
          {section === "transactions" && <Transactions fail={fail} />}
          {section === "rules" && <Rules fail={fail} ok={setMsg} />}
          {section === "runs" && <Runs fail={fail} ok={setMsg} />}
          {section === "exceptions" && <Exceptions fail={fail} ok={setMsg} />}
          {section === "approvals" && <Approvals fail={fail} ok={setMsg} />}
          {section === "audit" && <Audit fail={fail} />}
          {section === "settings" && <Settings fail={fail} ok={setMsg} />}
        </main>
      </div>
    </div>
  );
}

function Login({ onLogin }: { onLogin: (t: string) => void }) {
  const [mode, setMode] = useState<"login" | "register">("login");
  const [email, setEmail] = useState(""); const [password, setPassword] = useState("");
  const [org, setOrg] = useState(""); const [err, setErr] = useState(""); const [busy, setBusy] = useState(false);
  async function submit(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setErr("");
    try {
      const path = mode === "login" ? "/api/v1/auth/login" : "/api/v1/auth/register";
      const body = mode === "login" ? { email, password } : { org_name: org, email, password };
      const d = await api.post(path, body);
      onLogin(d.access_token);
    } catch (e: any) { setErr(e.message); } finally { setBusy(false); }
  }
  return (
    <div className="login-wrap">
      <div className="login-side">
        <span className="logo">M</span>
        <h1>Match</h1>
        <p>Financial reconciliation &amp; data integrity for finance operations: exact matches, explained differences, auditable decisions.</p>
        <ul>
          <li>Original evidence preserved — never rewritten</li>
          <li>Exact Decimal arithmetic, per-currency controls</li>
          <li>Ambiguous matches surfaced, never guessed</li>
          <li>Maker–checker approvals &amp; hash-chained audit</li>
        </ul>
      </div>
      <div className="login-main"><form className="login-card" onSubmit={submit}>
      <h1>{mode === "login" ? "Sign in" : "Create organization"}</h1>
      <p className="muted">Match — financial reconciliation &amp; data integrity</p>
      {err && <div className="err" role="alert">{err}</div>}
      {mode === "register" && (<><label htmlFor="org">Organization</label>
        <input id="org" required value={org} onChange={(e) => setOrg(e.target.value)} /></>)}
      <label htmlFor="email">Email</label>
      <input id="email" type="email" required autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} />
      <label htmlFor="pw">Password</label>
      <input id="pw" type="password" required autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} />
      <div style={{ marginTop: 18 }}><button className="primary" disabled={busy} style={{ width: "100%" }}>
        {mode === "login" ? "Sign in" : "Create organization"}</button></div>
      <p className="small muted" style={{ marginTop: 12 }}>
        {mode === "login" ? <>New organization? <button type="button" onClick={() => setMode("register")} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600 }}>Register</button></>
          : <>Already registered? <button type="button" onClick={() => setMode("login")} style={{ border: 0, padding: 0, color: "var(--accent-dark)", background: "none", fontWeight: 600 }}>Sign in</button></>}
      </p>
      <p className="small muted">Demo (after <span className="mono">app.seed</span>): demo@match.local / Demo-pass-123</p>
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

function RunBars({ runs }: { runs: any[] }) {
  const data = [...runs].reverse().slice(-8);
  if (data.length === 0) return <p className="muted">No runs yet — charts appear after the first reconciliation.</p>;
  const max = Math.max(1, ...data.map((r) => r.control_totals?.left_count || 0));
  const W = 640, H = 190, base = 158, colW = W / data.length;
  return (
    <svg viewBox={`0 0 ${W} ${H}`} width="100%" height="190" role="img" aria-label="Matched vs unmatched per recent run">
      <line x1="0" y1={base} x2={W} y2={base} stroke="#dfe5ea" />
      {data.map((r, i) => {
        const ct = r.control_totals || {};
        const matched = ct.matched_left_count || 0, unmatched = ct.unmatched_left_count || 0;
        const mh = (matched / max) * (base - 18), uh = (unmatched / max) * (base - 18);
        const x = i * colW + colW * 0.22, bw = colW * 0.56;
        return (
          <g key={r.id}>
            <rect x={x} y={base - mh} width={bw} height={mh} rx="5" fill="#009e7a" />
            <rect x={x} y={base - mh - uh} width={bw} height={uh} rx="5" fill="#f0b429" />
            <text x={x + bw / 2} y={H - 4} textAnchor="middle" fontSize="11" fill="#75808d">Run {data.length - i}</text>
          </g>
        );
      })}
    </svg>
  );
}

function MatchedDonut({ runs }: { runs: any[] }) {
  const ct = runs[0]?.control_totals || {};
  const left = ct.left_count || 0, matched = ct.matched_left_count || 0;
  const pct = left > 0 ? Math.round((matched / left) * 100) : 0;
  const C = 2 * Math.PI * 34;
  return (
    <div className="donut-wrap">
      <svg width="110" height="110" viewBox="0 0 84 84" role="img" aria-label={`${pct}% matched in latest run`}>
        <circle cx="42" cy="42" r="34" fill="none" stroke="#e8edf0" strokeWidth="8" />
        <circle cx="42" cy="42" r="34" fill="none" stroke="#009e7a" strokeWidth="8" strokeLinecap="round"
          strokeDasharray={C} strokeDashoffset={C - (pct / 100) * C} transform="rotate(-90 42 42)" />
        <text x="42" y="47" textAnchor="middle" fontSize="16" fontWeight="700" fill="#16202b">{pct}%</text>
      </svg>
      <div style={{ fontWeight: 600, marginTop: 4 }}>Latest run matched</div>
      <div className="muted small">{matched} of {left} source records</div>
    </div>
  );
}

function Overview({ fail, goto, me }: any) {
  const { data, loading } = useLoad<any>(async () => api.get("/api/v1/reports/overview"));
  useEffect(() => { if (!data && !loading) loadOrFail(fail, async () => api.get("/api/v1/reports/overview")); }, []); // eslint-disable-line
  if (!data) return <><h1>Overview</h1><p className="sub">Loading metrics from the API…</p></>;
  const totals = data.totals_by_currency || {};
  const name = (me?.email || "there").split("@")[0];
  const currencyList = Object.keys(totals).join(", ") || "—";
  return (<>
    <section className="hero">
      <h1>Welcome back, {name}</h1>
      <p>You have <b>{data.open_exceptions} open exceptions</b>, <b>{data.pending_suggested_matches} suggested matches</b> awaiting review, and <b>{data.total_transactions} committed transactions</b> ({currencyList}).</p>
      <button className="hero-cta" onClick={() => goto("runs")}>Open reconciliation runs →</button>
      <svg className="wave" viewBox="0 0 1440 60" preserveAspectRatio="none" aria-hidden="true">
        <path d="M0,40 C240,10 480,55 720,30 C960,5 1200,50 1440,25 L1440,60 L0,60 Z" fill="#ffffff" />
      </svg>
    </section>
    <div className="metrics">
      <div className="card metric"><div className="label">Committed transactions</div><div className="value">{data.total_transactions}</div><div className="delta">from {data.import_batches} import batches</div></div>
      <div className="card metric"><div className="label">Open exceptions</div><div className="value">{data.open_exceptions}</div><div className="delta">unmatched · ambiguous · discrepancies</div></div>
      <div className="card metric"><div className="label">Pending suggested matches</div><div className="value">{data.pending_suggested_matches}</div><div className="delta">awaiting human confirmation</div></div>
      <div className="card metric"><div className="label">Pending adjustments</div><div className="value">{data.pending_adjustments}</div><div className="delta">maker–checker approval queue</div></div>
    </div>
    <div className="charts">
      <div className="card"><h2 style={{ marginTop: 0 }}>Matched vs unmatched by run</h2>
        <RunBars runs={data.recent_runs || []} />
        <div className="legend"><span><span className="sw" style={{ background: "#009e7a" }} />Matched (source side)</span>
          <span><span className="sw" style={{ background: "#f0b429" }} />Unmatched</span>
          <span className="muted">latest 8 runs, oldest → newest</span></div>
      </div>
      <div className="card"><MatchedDonut runs={data.recent_runs || []} /></div>
    </div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Totals by currency (committed)</h2>
      <p className="small muted">Computed from committed records only. Different currencies are never summed together.</p>
      {Object.keys(totals).length === 0 ? <p className="muted">No committed transactions yet. Import and commit a batch to see totals.</p> :
        <table><thead><tr><th>Currency</th><th className="num">Signed total</th></tr></thead>
          <tbody>{Object.entries(totals).map(([c, v]: any) => <tr key={c}><td>{c}</td><td className="num">{v}</td></tr>)}</tbody></table>}
    </div>
    <div className="card"><h2 style={{ marginTop: 0 }}>Recent reconciliation runs</h2>
      {(data.recent_runs || []).length === 0 ? <p className="muted">No runs yet.</p> :
        <table><thead><tr><th>Run</th><th>Status</th><th>Control totals (residual by currency)</th></tr></thead>
          <tbody>{data.recent_runs.map((r: any) => <tr key={r.id}><td className="mono">{r.id.slice(0, 8)}…</td>
            <td><span className={pillClass(r.status)}>{r.status}</span></td>
            <td className="evidence">{fmtEv(r.control_totals?.residual_by_currency)}</td></tr>)}</tbody></table>}
      <p style={{ marginTop: 12 }}><button onClick={() => goto("runs")}>Open reconciliation runs</button></p>
    </div>
  </>);
}

function Sources({ fail, ok }: any) {
  const [accounts, setAccounts] = useState<any[]>([]); const [profiles, setProfiles] = useState<any[]>([]);
  const [acctName, setAcctName] = useState(""); const [acctType, setAcctType] = useState("bank");
  const [profAcct, setProfAcct] = useState(""); const [profName, setProfName] = useState("");
  const load = async () => {
    const a = await loadOrFail(fail, () => api.get("/api/v1/accounts")); if (a) setAccounts(a);
    const p = await loadOrFail(fail, () => api.get("/api/v1/import-profiles")); if (p) setProfiles(p);
  };
  useEffect(() => { load(); }, []); // eslint-disable-line
  const DEFAULT_CFG = { column_mapping: { external_reference: "reference", amount: "amount", currency: "currency", transaction_type: "type", transaction_date: "date", fee_amount: "fee", related_reference: "related_ref" }, date_format: "%Y-%m-%d", decimal_separator: ".", thousands_separator: ",", required_columns: ["external_reference", "amount", "currency", "transaction_date"] };
  return (<>
    <h1>Data Sources &amp; Import Profiles</h1>
    <p className="sub">Financial accounts and versioned import profiles. A profile fixes column mappings, date format, and decimal/thousands separators explicitly — values are never guessed.</p>
    <div className="grid2">
      <div className="card"><h2 style={{ marginTop: 0 }}>Accounts</h2>
        <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/accounts", { name: acctName, account_type: acctType })); if (r) { ok("Account created"); setAcctName(""); load(); } }}>
          <label className="fl" htmlFor="an">Account name</label><input id="an" required value={acctName} onChange={(e) => setAcctName(e.target.value)} style={{ width: "100%" }} />
          <label className="fl" htmlFor="at">Type</label><select id="at" value={acctType} onChange={(e) => setAcctType(e.target.value)} style={{ width: "100%" }}>
            <option>bank</option><option>payment_provider</option><option>internal</option><option>erp</option></select>
          <p><button className="primary">Create account</button></p></form>
        <table><thead><tr><th>Name</th><th>Type</th><th>Currency</th></tr></thead><tbody>
          {accounts.map((a) => <tr key={a.id}><td>{a.name}</td><td>{a.account_type}</td><td>{a.currency || "—"}</td></tr>)}</tbody></table>
      </div>
      <div className="card"><h2 style={{ marginTop: 0 }}>Import profiles</h2>
        <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/import-profiles", { account_id: profAcct, name: profName, version: 1, config: DEFAULT_CFG })); if (r) { ok("Profile created (reference/amount/currency/type/date/fee/related_ref, yyyy-mm-dd, decimal '.')"); load(); } }}>
          <label className="fl" htmlFor="pa">Account</label><select id="pa" required value={profAcct} onChange={(e) => setProfAcct(e.target.value)} style={{ width: "100%" }}>
            <option value="">Select…</option>{accounts.map((a) => <option key={a.id} value={a.id}>{a.name}</option>)}</select>
          <label className="fl" htmlFor="pn">Profile name</label><input id="pn" required value={profName} onChange={(e) => setProfName(e.target.value)} style={{ width: "100%" }} />
          <p className="small muted">Default mapping expects headers: reference, amount, currency, type, date, fee, related_ref.</p>
          <p><button className="primary">Create profile</button></p></form>
        <table><thead><tr><th>Name</th><th>Version</th></tr></thead><tbody>
          {profiles.map((p) => <tr key={p.id}><td>{p.name}</td><td>v{p.version}</td></tr>)}</tbody></table>
      </div>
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
    <p className="sub">Upload CSV or XLSX. Files are checksummed, stored as original evidence, and staged: nothing becomes a transaction until an authorized second operator commits the batch.</p>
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
      <p className="small muted">Original evidence, exactly as imported. Invalid rows stay here with reasons and are never silently dropped.</p>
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
    <p className="sub">Normalized transactions derived from committed imports. Original amount text is preserved alongside the normalized Decimal value.</p>
    <div className="row" style={{ marginBottom: 12 }}>
      <input placeholder="Search reference…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search reference" />
      <button onClick={() => { setPage(1); load(1, q); }}>Search</button>
      <span className="muted">{total} records</span></div>
    <div className="card" style={{ padding: 0, overflowX: "auto" }}>
      <table><thead><tr><th>Reference</th><th>Type</th><th className="num">Amount</th><th>Cur</th><th>Original text</th><th>Fee</th><th>Date</th></tr></thead>
        <tbody>{items.map((t) => <tr key={t.id} onClick={async () => { const d = await loadOrFail(fail, () => api.get(`/api/v1/transactions/${t.id}`)); if (d) setDetail(d); }} style={{ cursor: "pointer" }}>
          <td>{t.external_reference}</td><td>{t.transaction_type}</td><td className="num">{fmtAmount(t.signed_amount)}</td><td>{t.currency}</td>
          <td className="mono">{t.original_amount_text}</td><td className="num">{fmtAmount(t.fee_amount)}</td><td>{(t.transaction_at || "").slice(0, 10)}</td></tr>)}</tbody></table>
      {items.length === 0 && <p className="muted" style={{ padding: 14 }}>No committed transactions.</p>}
    </div>
    <div className="row"><button disabled={page <= 1} onClick={() => { setPage(page - 1); load(page - 1); }}>Previous</button>
      <span className="muted">Page {page}</span><button disabled={page * 100 >= total} onClick={() => { setPage(page + 1); load(page + 1); }}>Next</button></div>
    {detail && <div className="card"><h2 style={{ marginTop: 0 }}>Transaction detail — {detail.external_reference}</h2>
      <p className="evidence">Normalized: {detail.signed_amount} {detail.currency} · fee {fmtAmount(detail.fee_amount)} · net {fmtAmount(detail.net_settlement_amount)}</p>
      <p className="evidence">Original evidence: {fmtEv(detail.source_record?.raw)} (row {detail.source_record?.row_number})</p>
      <p className="evidence">Related reference: {detail.related_reference || "—"} · Original amount text: <span className="mono">{detail.original_amount_text}</span></p></div>}
  </>);
}

function Rules({ fail, ok }: any) {
  const [rules, setRules] = useState<any[]>([]); const [name, setName] = useState(""); const [tol, setTol] = useState("3");
  const load = async () => { const r = await loadOrFail(fail, () => api.get("/api/v1/rules")); if (r) setRules(r); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  return (<>
    <h1>Reconciliation Rules</h1>
    <p className="sub">Rules are immutable versions. Changing tolerances creates a new version and a new run — finalized runs never change.</p>
    <div className="card"><form onSubmit={async (e) => { e.preventDefault();
      const version = rules.filter((r) => r.name === name).length + 1;
      const r = await loadOrFail(fail, () => api.post("/api/v1/rules", { name, version, config: { date_tolerance_days: Number(tol), auto_confirm_exact: true, max_group_size: 4, candidate_search_limit: 20000 } }));
      if (r) { ok(`Rule ${name} v${version} created.`); load(); } }}>
      <div className="row"><input required placeholder="Rule name" value={name} onChange={(e) => setName(e.target.value)} aria-label="Rule name" />
        <label htmlFor="tol" className="muted">Date tolerance (days)</label><input id="tol" type="number" min={0} value={tol} onChange={(e) => setTol(e.target.value)} style={{ width: 80 }} />
        <button className="primary">Create version</button></div></form>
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
  const toggle = (setter: any, arr: string[], id: string) => setter(arr.includes(id) ? arr.filter((x) => x !== id) : [...arr, id]);
  const committed = batches;
  return (<>
    <h1>Runs &amp; Matches</h1>
    <p className="sub">Deterministic engine: exact 1:1, fee-adjusted, refund/reversal linkage, bounded grouped settlement. Ambiguous candidates are never auto-confirmed; partial/grouped matches require human confirmation.</p>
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
            <a className="small" href={`/api/v1/runs/${r.id}/export.csv`} onClick={async (e) => { e.preventDefault(); const t = getToken(); const res = await fetch(`/api/v1/runs/${r.id}/export.csv`, { headers: t ? { Authorization: `Bearer ${t}` } : {} }); if (!res.ok) { fail(new Error("Export failed")); return; } const blob = await res.blob(); const url = URL.createObjectURL(blob); const a = document.createElement("a"); a.href = url; a.download = `run-${r.id}.csv`; a.click(); URL.revokeObjectURL(url); ok("Export downloaded (formula-injection escaped)."); }}>Export CSV</a>
            {r.status === "COMPLETED" && <button className="small" onClick={() => acted(() => api.post(`/api/v1/runs/${r.id}/finalize`, { acknowledge_open_high_exceptions: true, acknowledge_unconfirmed_suggestions: true }), "Run finalized (with explicit acknowledgements recorded in audit).")}>Finalize</button>}</div></td></tr>)}
        </tbody></table>
      {runs.length === 0 && <p className="muted">No runs yet.</p>}
    </div>
    {sel && <div className="card"><h2 style={{ marginTop: 0 }}>Match groups — run {sel.id.slice(0, 8)}…</h2>
      <p className="small muted">Control totals: left {sel.control_totals?.left_totals_by_currency ? fmtEv(sel.control_totals.left_totals_by_currency) : "—"} vs right {sel.control_totals?.right_totals_by_currency ? fmtEv(sel.control_totals.right_totals_by_currency) : "—"}. Every group shows its evidence.</p>
      <table><thead><tr><th>Classification</th><th>Status</th><th>Cur</th><th className="num">Left</th><th className="num">Right</th><th className="num">Fee</th><th>Evidence</th><th>Decision</th></tr></thead>
        <tbody>{matches.map((m) => <tr key={m.id}><td>{m.classification}</td><td><span className={pillClass(m.status)}>{m.status}</span></td><td>{m.currency}</td>
          <td className="num">{m.left_total}</td><td className="num">{m.right_total}</td><td className="num">{m.fee_total}</td>
          <td className="evidence">{fmtEv(m.evidence)}</td>
          <td>{(m.status === "SUGGESTED" || m.status === "AMBIGUOUS") && <div className="row">
            <button className="small" onClick={() => acted(() => api.post(`/api/v1/matches/${m.id}/confirm`, { reason: "evidence reviewed in UI" }), "Match confirmed.")}>Confirm</button>
            <button className="small" onClick={() => acted(() => api.post(`/api/v1/matches/${m.id}/reject`, { reason: "rejected after review" }), "Match rejected.")}>Reject</button></div>}</td></tr>)}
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
    <p className="sub">Unmatched, ambiguous, fee/amount/date discrepancies, currency mismatches and duplicate candidates. Nothing is hidden; resolved items remain in history and reopening is audited.</p>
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
  const [items, setItems] = useState<any[]>([]); const [amount, setAmount] = useState(""); const [currency, setCurrency] = useState("USD"); const [reason, setReason] = useState("");
  const load = async () => { const r = await loadOrFail(fail, () => api.get("/api/v1/adjustments")); if (r) setItems(r); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  return (<>
    <h1>Approvals &amp; Adjustments</h1>
    <p className="sub">Adjustments are separate, typed records — original evidence is never edited to force a balance. Maker–checker: the author cannot approve their own adjustment (enforced on the backend).</p>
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
    <p className="sub">Append-only, hash-chained per organization (application level). Verification recomputes the chain; a privileged database administrator could still rewrite storage without external tamper-resistant anchoring — see SECURITY.md.</p>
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
  const load = async () => { const u = await loadOrFail(fail, () => api.get("/api/v1/users")); if (u) setUsers(u);
    const m = await loadOrFail(fail, () => api.get("/api/v1/auth/me")); if (m) setMe(m); };
  useEffect(() => { load(); }, []); // eslint-disable-line
  return (<>
    <h1>Organization &amp; Users</h1>
    <p className="sub">Roles: owner, admin, import_operator, reconciliation_operator, reviewer, approver, auditor, read_only. Authorization is enforced on the backend for every endpoint.</p>
    {me && <div className="card"><h2 style={{ marginTop: 0 }}>Signed in as</h2><p className="evidence">{me.email} · role {me.role} · org <span className="mono">{me.org_id}</span></p></div>}
    <div className="card"><h2 style={{ marginTop: 0 }}>Create user (admins/owners)</h2>
      <form onSubmit={async (e) => { e.preventDefault(); const r = await loadOrFail(fail, () => api.post("/api/v1/users", { email, password: pw, role })); if (r) { ok("User created."); setEmail(""); setPw(""); load(); } }}>
        <div className="row"><input required type="email" placeholder="Email" value={email} onChange={(e) => setEmail(e.target.value)} aria-label="Email" />
          <input required type="password" placeholder="Password (8+)" value={pw} onChange={(e) => setPw(e.target.value)} aria-label="Password" />
          <select value={role} onChange={(e) => setRole(e.target.value)} aria-label="Role">
            {["import_operator", "reconciliation_operator", "reviewer", "approver", "auditor", "read_only", "admin"].map((r) => <option key={r}>{r}</option>)}</select>
          <button className="primary">Create user</button></div></form>
      <table style={{ marginTop: 14 }}><thead><tr><th>Email</th><th>Role</th><th>Active</th></tr></thead>
        <tbody>{users.map((u) => <tr key={u.id}><td>{u.email}</td><td>{u.role}</td><td>{u.is_active ? "Yes" : "No"}</td></tr>)}</tbody></table>
      {users.length === 0 && <p className="muted">User listing requires an admin/owner/auditor role.</p>}
    </div></>);
}
