import { useEffect, useState } from "react";

type Tab = "jobscout" | "profile" | "harness";

interface AuthUser {
  id: string;
  email: string;
  display_name: string;
  role: string;
}

interface Opportunity {
  opportunity_id: string;
  company: string;
  title: string;
  location: string;
  location_category?: string;
  work_mode: string;
  employment_type?: string;
  canonical_url: string;
  verification_status: string;
  deadline_at: string | null;
  match_score: number;
  eligibility_status: string;
  explanation: { reasons?: string[] };
  user_status: string;
  notes: string;
}

interface CandidateProfile {
  user_id: string;
  name: string;
  college: string;
  degree: string;
  branch: string;
  graduation_year: number;
  experience_years: number;
  skills: string[];
  projects: { name: string; area: string }[];
  target_roles: string[];
  preferred_locations: string[];
}

interface SessionSummary {
  id: string;
  app_name: string;
  objective: string;
  status: string;
  created_at: string;
}

interface ApprovalRequest {
  id: string;
  session_id: string;
  task_id: string;
  tool_id: string;
  action_type: string;
  status: string;
}

interface TraceEvent {
  id: string;
  event_type: string;
  from_state: string | null;
  to_state: string | null;
  payload: Record<string, unknown>;
  created_at: string;
}

const TRACKER_STATUSES = ["NEW", "SAVED", "APPLIED", "INTERVIEWING", "REJECTED", "ARCHIVED"];
const TOKEN_KEY = "jobscout_auth_token";

export default function App() {
  const [token, setToken] = useState<string | null>(() => localStorage.getItem(TOKEN_KEY));
  const [authUser, setAuthUser] = useState<AuthUser | null>(null);
  const [authMode, setAuthMode] = useState<"login" | "register">("login");
  const [authEmail, setAuthEmail] = useState("");
  const [authPassword, setAuthPassword] = useState("");
  const [authName, setAuthName] = useState("");
  const [authError, setAuthError] = useState("");

  const [tab, setTab] = useState<Tab>("jobscout");
  const [opportunities, setOpportunities] = useState<Opportunity[]>([]);
  const [expandedId, setExpandedId] = useState<string | null>(null);
  const [filter, setFilter] = useState<"all" | "eligible" | "verified" | "high" | "saved">("eligible");
  const [locationFilter, setLocationFilter] = useState<"all" | "India" | "Remote">("all");
  const [typeFilter, setTypeFilter] = useState<"all" | "internship" | "full_time">("all");
  const [digestMarkdown, setDigestMarkdown] = useState<string>("");
  const [profile, setProfile] = useState<CandidateProfile | null>(null);
  const [skillsInput, setSkillsInput] = useState("");
  const [rolesInput, setRolesInput] = useState("");
  const [locationsInput, setLocationsInput] = useState("");
  const [projectsInput, setProjectsInput] = useState("");
  const [resumeText, setResumeText] = useState("");
  const [resumeFile, setResumeFile] = useState<File | null>(null);
  const [statusMessage, setStatusMessage] = useState<string>("");
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedTraces, setSelectedTraces] = useState<TraceEvent[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [health, setHealth] = useState<{ status: string; database_backend: string; providers: { provider: string; circuit_state: string }[] } | null>(null);
  const [sources, setSources] = useState<{ id: string; name: string; adapter_name: string }[]>([]);
  const [benchmarkResult, setBenchmarkResult] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState(false);

  function apiFetch(url: string, init: RequestInit = {}) {
    const headers = new Headers(init.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(url, { ...init, headers });
  }

  async function refreshAll() {
    if (!token) return;
    const [meRes, oppsRes, digRes, profRes, sessRes, appRes, healthRes, srcRes] = await Promise.all([
      apiFetch("/api/auth/me"),
      apiFetch("/api/jobscout/opportunities"),
      apiFetch("/api/jobscout/digests"),
      apiFetch("/api/jobscout/profile"),
      apiFetch("/api/sessions"),
      apiFetch("/api/approvals?status=PENDING"),
      apiFetch("/api/health"),
      apiFetch("/api/jobscout/sources"),
    ]);
    if (meRes.status === 401) {
      signOut();
      return;
    }
    if (meRes.ok) setAuthUser(await meRes.json());
    if (oppsRes.ok) setOpportunities(await oppsRes.json());
    if (digRes.ok) {
      const digs = await digRes.json();
      setDigestMarkdown(digs[0]?.summary_markdown ?? "");
    }
    if (profRes.ok) {
      const p: CandidateProfile = await profRes.json();
      setProfile(p);
      setSkillsInput(p.skills.join(", "));
      setRolesInput(p.target_roles.join(", "));
      setLocationsInput((p.preferred_locations ?? []).join(", "));
      setProjectsInput((p.projects ?? []).map((pr) => pr.name).join("\n"));
    }
    if (sessRes.ok) setSessions(await sessRes.json());
    if (appRes.ok) setApprovals(await appRes.json());
    if (healthRes.ok) setHealth(await healthRes.json());
    if (srcRes.ok) setSources(await srcRes.json());
  }

  useEffect(() => {
    void refreshAll();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token]);

  async function handleAuthSubmit(e: React.FormEvent) {
    e.preventDefault();
    setAuthError("");
    setBusy(true);
    try {
      const endpoint = authMode === "login" ? "/api/auth/login" : "/api/auth/register";
      const body =
        authMode === "login"
          ? { email: authEmail, password: authPassword }
          : { email: authEmail, password: authPassword, display_name: authName };
      const res = await fetch(endpoint, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(body),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setAuthError(data.detail ?? "Authentication failed");
        return;
      }
      localStorage.setItem(TOKEN_KEY, data.token);
      setToken(data.token);
      setAuthUser(data.user);
      if (authMode === "register") setTab("profile");
    } finally {
      setBusy(false);
    }
  }

  function signOut() {
    localStorage.removeItem(TOKEN_KEY);
    setToken(null);
    setAuthUser(null);
    setProfile(null);
    setOpportunities([]);
  }

  async function parseResumeAndSearch(runSearchAfter: boolean) {
    setBusy(true);
    setStatusMessage("Parsing resume...");
    try {
      const form = new FormData();
      if (resumeFile) {
        form.append("file", resumeFile);
      } else if (resumeText.trim()) {
        form.append("resume_text", resumeText.trim());
      } else {
        setStatusMessage("Select a PDF/TXT file or paste resume text first.");
        return;
      }
      const res = await apiFetch("/api/jobscout/profile/parse-resume", { method: "POST", body: form });
      if (!res.ok) {
        const errBody = await res.json().catch(() => ({}));
        setStatusMessage(`Parse failed (${res.status}): ${errBody.detail ?? "Check file format or text."}`);
        return;
      }
      const parsed: CandidateProfile = await res.json();
      setProfile(parsed);
      setSkillsInput(parsed.skills.join(", "));
      setRolesInput(parsed.target_roles.join(", "));
      setLocationsInput((parsed.preferred_locations ?? []).join(", "));
      setProjectsInput((parsed.projects ?? []).map((pr) => pr.name).join("\n"));

      if (runSearchAfter) {
        setStatusMessage(`Extracted ${parsed.skills.length} skills. Searching boards & portals...`);
        const discRes = await apiFetch("/api/jobscout/discover", { method: "POST" });
        const discData = await discRes.json().catch(() => ({}));
        await refreshAll();
        setStatusMessage(
          `Added ${discData.newly_added_count ?? 0} new jobs (${discData.total_count ?? 0} total).`
        );
        setTab("jobscout");
      } else {
        setStatusMessage(`Extracted ${parsed.skills.length} skills and saved to profile.`);
        await refreshAll();
      }
    } finally {
      setBusy(false);
    }
  }

  async function runDiscovery() {
    setBusy(true);
    setStatusMessage("Searching across configured boards & forums...");
    try {
      const res = await apiFetch("/api/jobscout/discover", { method: "POST" });
      const data = await res.json().catch(() => ({}));
      await refreshAll();
      setStatusMessage(
        `Added ${data.newly_added_count ?? 0} new jobs (${data.total_count ?? 0} total, duplicates merged).`
      );
    } finally {
      setBusy(false);
    }
  }

  async function updateTracker(oppId: string, user_status: string) {
    await apiFetch(`/api/jobscout/opportunities/${oppId}`, {
      method: "PATCH",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ user_status }),
    });
    await refreshAll();
  }

  async function deleteJob(oppId: string) {
    await apiFetch(`/api/jobscout/opportunities/${oppId}`, { method: "DELETE" });
    await refreshAll();
  }

  async function saveProfile(andRunSearch = false) {
    if (!profile) return;
    setBusy(true);
    try {
      const updated = {
        ...profile,
        skills: skillsInput.split(",").map((s) => s.trim()).filter(Boolean),
        target_roles: rolesInput.split(",").map((s) => s.trim()).filter(Boolean),
        preferred_locations: locationsInput.split(",").map((s) => s.trim()).filter(Boolean),
        projects: projectsInput
          .split("\n")
          .map((l) => l.trim())
          .filter(Boolean)
          .map((name) => ({ name, area: "Project" })),
      };
      await apiFetch("/api/jobscout/profile", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(updated),
      });
      if (andRunSearch) {
        setStatusMessage("Profile saved. Searching for matching jobs...");
        const discRes = await apiFetch("/api/jobscout/discover", { method: "POST" });
        const discData = await discRes.json().catch(() => ({}));
        await refreshAll();
        setStatusMessage(`Added ${discData.newly_added_count ?? 0} new jobs.`);
        setTab("jobscout");
      } else {
        setStatusMessage("Profile saved.");
        await refreshAll();
      }
    } finally {
      setBusy(false);
    }
  }

  async function inspectSession(sessionId: string) {
    const res = await apiFetch(`/api/sessions/${sessionId}`);
    if (res.ok) {
      const data = await res.json();
      setSelectedTraces(data.traces ?? []);
    }
  }

  async function decideApproval(approvalId: string, approved: boolean) {
    await apiFetch(`/api/approvals/${approvalId}/decide`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ approved }),
    });
    await refreshAll();
  }

  async function runBenchmark() {
    setBusy(true);
    try {
      const res = await apiFetch("/api/benchmarks/run", { method: "POST" });
      if (res.ok) setBenchmarkResult(await res.json());
    } finally {
      setBusy(false);
    }
  }

  if (!token) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-neutral-950 px-4 text-neutral-100">
        <div className="w-full max-w-md rounded-lg border border-neutral-800 bg-neutral-900 p-7">
          <div className="mb-6">
            <h1 className="text-xl font-semibold text-neutral-100">JobScout</h1>
            <p className="mt-1 text-sm text-neutral-400">
              {authMode === "login" ? "Sign in to your workspace" : "Create a new account"}
            </p>
          </div>
          <form onSubmit={(e) => void handleAuthSubmit(e)} className="space-y-4">
            {authMode === "register" && (
              <div>
                <label className="mb-1.5 block text-sm font-medium text-neutral-300">Name</label>
                <input
                  required
                  value={authName}
                  onChange={(e) => setAuthName(e.target.value)}
                  placeholder="Yashvardhan"
                  className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                />
              </div>
            )}
            <div>
              <label className="mb-1.5 block text-sm font-medium text-neutral-300">Email</label>
              <input
                type="email"
                required
                value={authEmail}
                onChange={(e) => setAuthEmail(e.target.value)}
                placeholder="you@example.com"
                className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
              />
            </div>
            <div>
              <label className="mb-1.5 block text-sm font-medium text-neutral-300">Password</label>
              <input
                type="password"
                required
                minLength={6}
                value={authPassword}
                onChange={(e) => setAuthPassword(e.target.value)}
                className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
              />
            </div>
            {authError && <p className="text-sm text-red-400">{authError}</p>}
            <button
              type="submit"
              disabled={busy}
              className="w-full rounded-md bg-neutral-100 py-2.5 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
            >
              {busy ? "Please wait..." : authMode === "login" ? "Sign in" : "Create account"}
            </button>
          </form>
          <div className="mt-5 border-t border-neutral-800 pt-4 text-center text-sm text-neutral-400">
            {authMode === "login" ? (
              <>
                No account?{" "}
                <button
                  type="button"
                  onClick={() => { setAuthMode("register"); setAuthError(""); }}
                  className="font-medium text-neutral-100 underline"
                >
                  Create one
                </button>
              </>
            ) : (
              <>
                Already registered?{" "}
                <button
                  type="button"
                  onClick={() => { setAuthMode("login"); setAuthError(""); }}
                  className="font-medium text-neutral-100 underline"
                >
                  Sign in
                </button>
              </>
            )}
          </div>
        </div>
      </div>
    );
  }

  const appliedCount = opportunities.filter((o) => o.user_status === "APPLIED").length;
  const filteredOpps = opportunities.filter((o) => {
    if (filter === "eligible" && o.eligibility_status === "INELIGIBLE") return false;
    if (filter === "verified" && (o.verification_status !== "VERIFIED_OPEN" || o.eligibility_status === "INELIGIBLE")) return false;
    if (filter === "high" && (o.match_score < 70 || o.eligibility_status === "INELIGIBLE")) return false;
    if (filter === "saved" && !["SAVED", "APPLIED", "INTERVIEWING"].includes(o.user_status)) return false;
    if (locationFilter !== "all" && (o.location_category ?? "Other") !== locationFilter) return false;
    if (typeFilter === "internship" && o.employment_type !== "internship") return false;
    if (typeFilter === "full_time" && o.employment_type === "internship") return false;
    return true;
  });

  return (
    <div className="flex min-h-screen bg-neutral-950 text-neutral-100">
      {/* Sidebar */}
      <aside className="flex w-64 shrink-0 flex-col justify-between border-r border-neutral-800 bg-neutral-900/70 px-4 py-6">
        <div className="space-y-6">
          <div className="px-2">
            <div className="text-base font-semibold tracking-tight text-neutral-100">JobScout</div>
            <div className="text-xs text-neutral-500">Agentic Harness v0.1</div>
          </div>
          <nav className="space-y-1">
            {[
              { id: "jobscout" as Tab, label: "Jobs Inbox", count: opportunities.length },
              { id: "profile" as Tab, label: "Profile & Resume" },
              { id: "harness" as Tab, label: "Harness Runtime" },
            ].map((item) => (
              <button
                key={item.id}
                onClick={() => setTab(item.id)}
                className={`flex w-full items-center justify-between rounded-md px-3 py-2 text-sm transition-colors ${
                  tab === item.id
                    ? "bg-neutral-800 font-medium text-neutral-100"
                    : "text-neutral-400 hover:bg-neutral-800/50 hover:text-neutral-200"
                }`}
              >
                <span>{item.label}</span>
                {item.count !== undefined && (
                  <span className="font-mono text-xs text-neutral-500">{item.count}</span>
                )}
              </button>
            ))}
          </nav>
        </div>

        <div className="space-y-3 border-t border-neutral-800 pt-4">
          <div className="px-2 text-sm">
            <div className="truncate font-medium text-neutral-200">{authUser?.display_name ?? "User"}</div>
            <div className="truncate text-xs text-neutral-500">{authUser?.email}</div>
            <div className="mt-1.5 flex items-center gap-1.5 text-xs text-neutral-500">
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-500" />
              <span>{health?.database_backend ?? "connecting"}</span>
            </div>
          </div>
          <button
            onClick={signOut}
            className="w-full rounded-md border border-neutral-800 px-3 py-2 text-left text-xs font-medium text-neutral-400 hover:bg-neutral-800 hover:text-neutral-200"
          >
            Sign out
          </button>
        </div>
      </aside>

      {/* Main Content */}
      <main className="flex-1 overflow-y-auto px-8 py-7">
        <div className="mx-auto max-w-5xl">
          {tab === "jobscout" && (
            <div className="space-y-5">
              {/* Top header */}
              <div className="flex flex-wrap items-end justify-between gap-4 border-b border-neutral-800 pb-5">
                <div>
                  <h1 className="text-2xl font-semibold text-neutral-100">Jobs Inbox</h1>
                  <p className="mt-1 text-sm text-neutral-400">
                    {profile?.name} &middot; {profile?.degree} {profile?.branch} {profile?.graduation_year} &middot;{" "}
                    <span className="font-mono text-neutral-200">{appliedCount}</span> applied of{" "}
                    <span className="font-mono text-neutral-200">{opportunities.length}</span> saved
                  </p>
                </div>
                <div className="flex items-center gap-2.5">
                  <button
                    onClick={async () => {
                      await apiFetch("/api/jobscout/sources/sync-defaults", { method: "POST" });
                      await refreshAll();
                      setStatusMessage("Synced all built-in job boards & forums.");
                    }}
                    className="rounded-md border border-neutral-700 bg-neutral-900 px-3.5 py-2 text-sm font-medium text-neutral-200 hover:bg-neutral-800"
                  >
                    Sync Sources ({sources.length})
                  </button>
                  <button
                    onClick={() => void runDiscovery()}
                    disabled={busy}
                    className="rounded-md bg-neutral-100 px-4 py-2 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
                  >
                    {busy ? "Searching..." : "Search New Jobs"}
                  </button>
                </div>
              </div>

              {statusMessage && (
                <div className="rounded-md border border-neutral-800 bg-neutral-900 px-4 py-2.5 text-sm text-neutral-200">
                  {statusMessage}
                </div>
              )}

              {/* Filters */}
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="inline-flex rounded-md border border-neutral-800 bg-neutral-900 p-1">
                  {(["eligible", "verified", "high", "saved", "all"] as const).map((f) => (
                    <button
                      key={f}
                      onClick={() => setFilter(f)}
                      className={`rounded px-3 py-1.5 text-sm font-medium transition-colors ${
                        filter === f ? "bg-neutral-100 text-neutral-950" : "text-neutral-400 hover:text-neutral-200"
                      }`}
                    >
                      {f === "eligible"
                        ? (profile?.experience_years ?? 0) === 0
                          ? "Fresher & Eligible"
                          : "Eligible"
                        : f === "verified"
                          ? "Verified Open"
                          : f === "high"
                            ? "70%+ Match"
                            : f === "saved"
                              ? "Applied / Saved"
                              : `All (${opportunities.length})`}
                    </button>
                  ))}
                </div>

                <div className="flex items-center gap-2.5">
                  <select
                    value={locationFilter}
                    onChange={(e) => setLocationFilter(e.target.value as "all" | "India" | "Remote")}
                    className="rounded-md border border-neutral-700 bg-neutral-900 px-3 py-1.5 text-sm text-neutral-200"
                  >
                    <option value="all">All locations</option>
                    <option value="India">India</option>
                    <option value="Remote">Worldwide remote</option>
                  </select>
                  <select
                    value={typeFilter}
                    onChange={(e) => setTypeFilter(e.target.value as "all" | "internship" | "full_time")}
                    className="rounded-md border border-neutral-700 bg-neutral-900 px-3 py-1.5 text-sm text-neutral-200"
                  >
                    <option value="all">Jobs &amp; internships</option>
                    <option value="internship">Internships only</option>
                    <option value="full_time">Full-time only</option>
                  </select>
                </div>
              </div>

              {digestMarkdown && (
                <details className="rounded-md border border-neutral-800 bg-neutral-900 px-4 py-3">
                  <summary className="cursor-pointer text-sm font-medium text-neutral-300">
                    Latest Daily Digest Summary
                  </summary>
                  <pre className="mt-2.5 whitespace-pre-wrap border-t border-neutral-800 pt-2.5 font-mono text-xs text-neutral-400">
                    {digestMarkdown}
                  </pre>
                </details>
              )}

              {/* Job List */}
              <div className="divide-y divide-neutral-800 overflow-hidden rounded-lg border border-neutral-800 bg-neutral-900">
                {filteredOpps.length === 0 && (
                  <div className="p-12 text-center text-base text-neutral-400">
                    No matching jobs in this view.{" "}
                    <button
                      onClick={() => setTab("profile")}
                      className="font-medium text-neutral-100 underline"
                    >
                      Upload your resume
                    </button>{" "}
                    or click <strong>Search New Jobs</strong>.
                  </div>
                )}

                {filteredOpps.map((opp) => {
                  const isApplied = opp.user_status === "APPLIED";
                  const isExpanded = expandedId === opp.opportunity_id;
                  return (
                    <div
                      key={opp.opportunity_id}
                      className={`px-5 py-4 transition-colors hover:bg-neutral-800/40 ${
                        isApplied ? "bg-neutral-950/40" : ""
                      }`}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-4">
                        <div className="flex min-w-0 flex-1 items-start gap-3.5">
                          <button
                            type="button"
                            title={isApplied ? "Applied (click to unmark)" : "Tick when applied"}
                            onClick={() =>
                              void updateTracker(opp.opportunity_id, isApplied ? "NEW" : "APPLIED")
                            }
                            className={`mt-0.5 flex h-5 w-5 shrink-0 items-center justify-center rounded border text-xs font-bold transition ${
                              isApplied
                                ? "border-neutral-100 bg-neutral-100 text-neutral-950"
                                : "border-neutral-600 bg-neutral-950 text-transparent hover:border-neutral-300"
                            }`}
                          >
                            ✓
                          </button>

                          <div className="min-w-0 flex-1">
                            <div className="flex flex-wrap items-baseline gap-2.5">
                              <a
                                href={opp.canonical_url}
                                target="_blank"
                                rel="noreferrer"
                                className={`truncate text-base font-medium hover:underline ${
                                  isApplied ? "text-neutral-500 line-through" : "text-neutral-100"
                                }`}
                              >
                                {opp.title}
                              </a>
                              <span className="text-sm text-neutral-400">{opp.company}</span>
                            </div>

                            <div className="mt-1 flex flex-wrap items-center gap-2 text-sm text-neutral-400">
                              <span>{opp.location}</span>
                              <span>&middot;</span>
                              <span>{opp.employment_type === "internship" ? "Internship" : "Full-time"}</span>
                              <span>&middot;</span>
                              <span className="font-mono text-neutral-200">{opp.match_score}% match</span>
                              {opp.explanation?.reasons && opp.explanation.reasons.length > 0 && (
                                <>
                                  <span>&middot;</span>
                                  <button
                                    type="button"
                                    onClick={() => setExpandedId(isExpanded ? null : opp.opportunity_id)}
                                    className="text-neutral-300 underline decoration-neutral-600 hover:text-white"
                                  >
                                    {isExpanded ? "Hide details" : "Why it matched"}
                                  </button>
                                </>
                              )}
                            </div>
                          </div>
                        </div>

                        <div className="flex shrink-0 items-center gap-2.5">
                          <a
                            href={opp.canonical_url}
                            target="_blank"
                            rel="noreferrer"
                            className="rounded border border-neutral-700 bg-neutral-800 px-3 py-1.5 text-sm font-medium text-neutral-100 hover:bg-neutral-700"
                          >
                            Apply &#8599;
                          </a>
                          <select
                            value={opp.user_status}
                            onChange={(e) => void updateTracker(opp.opportunity_id, e.target.value)}
                            className="rounded border border-neutral-700 bg-neutral-950 px-2.5 py-1.5 text-sm text-neutral-200"
                          >
                            {TRACKER_STATUSES.map((s) => (
                              <option key={s} value={s}>{s}</option>
                            ))}
                          </select>
                          <button
                            type="button"
                            title="Delete job"
                            onClick={() => void deleteJob(opp.opportunity_id)}
                            className="rounded px-2 py-1.5 text-sm text-neutral-500 hover:bg-red-950/60 hover:text-red-400"
                          >
                            &#10005;
                          </button>
                        </div>
                      </div>

                      {isExpanded && opp.explanation?.reasons && (
                        <ul className="mt-2.5 ml-8 list-disc space-y-1 pl-4 text-sm text-neutral-400">
                          {opp.explanation.reasons.map((r, idx) => (
                            <li key={idx}>{r}</li>
                          ))}
                        </ul>
                      )}
                    </div>
                  );
                })}
              </div>
            </div>
          )}

          {tab === "profile" && profile && (
            <div className="space-y-6">
              <div className="border-b border-neutral-800 pb-5">
                <h1 className="text-2xl font-semibold text-neutral-100">Profile &amp; Resume</h1>
                <p className="mt-1 text-sm text-neutral-400">
                  Import a PDF/TXT resume or edit your details manually. Changes persist per account.
                </p>
              </div>

              {statusMessage && (
                <div className="rounded-md border border-neutral-800 bg-neutral-900 px-4 py-2.5 text-sm text-neutral-200">
                  {statusMessage}
                </div>
              )}

              <div className="grid gap-6 lg:grid-cols-5">
                {/* Left: Resume Upload */}
                <section className="h-fit space-y-4 rounded-lg border border-neutral-800 bg-neutral-900 p-6 lg:col-span-2">
                  <h2 className="text-base font-semibold text-neutral-100">Import Resume</h2>
                  <p className="text-sm text-neutral-400">
                    Extracts skills, education, graduation batch, experience, and projects deterministically.
                  </p>
                  <input
                    id="profile-resume-upload"
                    type="file"
                    accept=".pdf,.txt,application/pdf,text/plain"
                    onChange={(e) => setResumeFile(e.target.files?.[0] ?? null)}
                    className="block w-full cursor-pointer rounded-md border border-dashed border-neutral-700 bg-neutral-950 p-3 text-sm text-neutral-300 file:mr-3 file:cursor-pointer file:rounded file:border-0 file:bg-neutral-100 file:px-3 file:py-1.5 file:text-xs file:font-medium file:text-neutral-950 hover:file:bg-white"
                  />
                  {resumeFile && (
                    <p className="text-sm text-neutral-200">Selected: {resumeFile.name}</p>
                  )}
                  <textarea
                    rows={5}
                    value={resumeText}
                    onChange={(e) => setResumeText(e.target.value)}
                    placeholder="Or paste resume text here..."
                    className="w-full rounded-md border border-neutral-700 bg-neutral-950 p-3 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                  />
                  <div className="flex flex-col gap-2.5">
                    <button
                      onClick={() => void parseResumeAndSearch(true)}
                      disabled={busy}
                      className="w-full rounded-md bg-neutral-100 py-2.5 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
                    >
                      {busy ? "Working..." : "Extract & Search Jobs"}
                    </button>
                    <button
                      onClick={() => void parseResumeAndSearch(false)}
                      disabled={busy}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 py-2.5 text-sm font-medium text-neutral-200 hover:bg-neutral-800 disabled:opacity-50"
                    >
                      Extract Into Profile Only
                    </button>
                  </div>
                </section>

                {/* Right: Structured Profile Editor */}
                <section className="space-y-4 rounded-lg border border-neutral-800 bg-neutral-900 p-6 lg:col-span-3">
                  <h2 className="text-base font-semibold text-neutral-100">Candidate Details</h2>
                  <div className="grid gap-4 sm:grid-cols-2">
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">Full Name</label>
                      <input
                        value={profile.name}
                        onChange={(e) => setProfile({ ...profile, name: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">College / University</label>
                      <input
                        value={profile.college}
                        onChange={(e) => setProfile({ ...profile, college: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">Degree</label>
                      <input
                        value={profile.degree}
                        onChange={(e) => setProfile({ ...profile, degree: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">Branch</label>
                      <input
                        value={profile.branch}
                        onChange={(e) => setProfile({ ...profile, branch: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">Graduation Year</label>
                      <input
                        type="number"
                        value={profile.graduation_year}
                        onChange={(e) => setProfile({ ...profile, graduation_year: Number(e.target.value) })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                    <div>
                      <label className="mb-1.5 block text-sm font-medium text-neutral-400">Experience (Years, 0 = Fresher)</label>
                      <input
                        type="number"
                        value={profile.experience_years}
                        onChange={(e) => setProfile({ ...profile, experience_years: Number(e.target.value) })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                      />
                    </div>
                  </div>
                  <div>
                    <label className="mb-1.5 block text-sm font-medium text-neutral-400">Skills (comma-separated)</label>
                    <textarea
                      rows={3}
                      value={skillsInput}
                      onChange={(e) => setSkillsInput(e.target.value)}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1.5 block text-sm font-medium text-neutral-400">Target Roles (comma-separated)</label>
                    <textarea
                      rows={2}
                      value={rolesInput}
                      onChange={(e) => setRolesInput(e.target.value)}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1.5 block text-sm font-medium text-neutral-400">Preferred Locations</label>
                    <input
                      value={locationsInput}
                      onChange={(e) => setLocationsInput(e.target.value)}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                    />
                  </div>
                  <div>
                    <label className="mb-1.5 block text-sm font-medium text-neutral-400">Projects (one per line)</label>
                    <textarea
                      rows={3}
                      value={projectsInput}
                      onChange={(e) => setProjectsInput(e.target.value)}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100 focus:border-neutral-400 focus:outline-none"
                    />
                  </div>
                  <div className="flex justify-end gap-2.5 border-t border-neutral-800 pt-4">
                    <button
                      onClick={() => void saveProfile(false)}
                      disabled={busy}
                      className="rounded-md border border-neutral-700 bg-neutral-950 px-4 py-2 text-sm font-medium text-neutral-200 hover:bg-neutral-800 disabled:opacity-50"
                    >
                      Save Changes
                    </button>
                    <button
                      onClick={() => void saveProfile(true)}
                      disabled={busy}
                      className="rounded-md bg-neutral-100 px-4 py-2 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
                    >
                      {busy ? "Searching..." : "Save & Search Jobs"}
                    </button>
                  </div>
                </section>
              </div>
            </div>
          )}

          {tab === "harness" && (
            <div className="space-y-6">
              <div className="flex items-end justify-between border-b border-neutral-800 pb-5">
                <div>
                  <h1 className="text-2xl font-semibold text-neutral-100">Harness Runtime</h1>
                  <p className="mt-1 text-sm text-neutral-400">
                    Execution sessions, human approval gates, trace logs, and standalone benchmarks.
                  </p>
                </div>
                <button
                  onClick={() => void runBenchmark()}
                  disabled={busy}
                  className="rounded-md bg-neutral-100 px-4 py-2 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
                >
                  Run Benchmark
                </button>
              </div>

              {benchmarkResult && (
                <pre className="overflow-x-auto rounded-lg border border-neutral-800 bg-neutral-900 p-4 font-mono text-xs text-neutral-200">
                  {JSON.stringify(benchmarkResult, null, 2)}
                </pre>
              )}

              <section className="rounded-lg border border-neutral-800 bg-neutral-900 p-5">
                <h2 className="mb-3 text-xs font-semibold uppercase tracking-wide text-neutral-400">
                  Pending Approvals ({approvals.length})
                </h2>
                {approvals.length === 0 ? (
                  <p className="text-sm text-neutral-400">No pending approval requests.</p>
                ) : (
                  <div className="divide-y divide-neutral-800">
                    {approvals.map((a) => (
                      <div key={a.id} className="flex items-center justify-between py-2.5 text-sm">
                        <span className="font-mono text-neutral-200">
                          {a.tool_id} ({a.action_type})
                        </span>
                        <div className="flex gap-2">
                          <button
                            onClick={() => void decideApproval(a.id, true)}
                            className="rounded bg-neutral-100 px-3 py-1 text-xs font-medium text-neutral-950"
                          >
                            Approve
                          </button>
                          <button
                            onClick={() => void decideApproval(a.id, false)}
                            className="rounded border border-neutral-700 px-3 py-1 text-xs text-neutral-300"
                          >
                            Reject
                          </button>
                        </div>
                      </div>
                    ))}
                  </div>
                )}
              </section>

              <div className="grid gap-4 md:grid-cols-2">
                <section className="rounded-lg border border-neutral-800 bg-neutral-900 p-5">
                  <h2 className="mb-3 text-xs font-semibold uppercase tracking-wide text-neutral-400">
                    Execution Sessions
                  </h2>
                  <div className="divide-y divide-neutral-800">
                    {sessions.map((s) => (
                      <button
                        key={s.id}
                        onClick={() => void inspectSession(s.id)}
                        className="flex w-full items-center justify-between py-3 text-left text-sm hover:bg-neutral-800/50"
                      >
                        <span className="truncate pr-2 font-medium text-neutral-200">
                          {s.app_name}: {s.objective}
                        </span>
                        <span className="shrink-0 font-mono text-xs text-neutral-400">{s.status}</span>
                      </button>
                    ))}
                  </div>
                </section>

                <section className="rounded-lg border border-neutral-800 bg-neutral-900 p-5">
                  <h2 className="mb-3 text-xs font-semibold uppercase tracking-wide text-neutral-400">
                    Trace Inspector
                  </h2>
                  <div className="max-h-96 space-y-2 overflow-y-auto font-mono text-xs">
                    {selectedTraces.length === 0 ? (
                      <p className="font-sans text-sm text-neutral-400">
                        Select a session on the left to inspect its trace events.
                      </p>
                    ) : (
                      selectedTraces.map((tr) => (
                        <div key={tr.id} className="rounded border border-neutral-800 bg-neutral-950 p-2.5">
                          <div className="font-semibold text-neutral-200">
                            {tr.event_type}{" "}
                            {tr.from_state && tr.to_state ? `(${tr.from_state} -> ${tr.to_state})` : ""}
                          </div>
                          <pre className="mt-1 overflow-x-auto text-[11px] text-neutral-400">
                            {JSON.stringify(tr.payload)}
                          </pre>
                        </div>
                      ))
                    )}
                  </div>
                </section>
              </div>
            </div>
          )}
        </div>
      </main>
    </div>
  );
}
