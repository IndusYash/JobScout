import { useEffect, useState } from "react";

type Tab = "jobscout" | "applications" | "profile" | "harness";

interface AuthUser {
  id: string;
  email: string;
  display_name: string;
  role: string;
}

interface ApplicationAnswer {
  field_name: string;
  question: string;
  answer: string;
  source: string;
  confidence: number;
  needs_user_input: boolean;
}

interface JobApplication {
  id: string;
  opportunity_id: string;
  company: string;
  title: string;
  location: string;
  status: string;
  adapter_used: string;
  application_url: string;
  answers: ApplicationAnswer[];
  cover_note: string;
  requires_manual_reason: string | null;
  external_confirmation: string | null;
  error_message: string | null;
  submitted_at: string | null;
}

interface ApplicationVault {
  user_id: string;
  full_name: string;
  email: string;
  phone: string;
  location: string;
  linkedin_url: string;
  github_url: string;
  portfolio_url: string;
  work_authorization: string;
  needs_sponsorship: string;
  willing_to_relocate: boolean;
  notice_period: string;
  availability_date: string;
  expected_ctc: string;
  cgpa: string;
  resume_filename: string;
  resume_text: string;
  resume_path: string;
  has_stored_resume?: boolean;
  custom_qa: Record<string, string>;
  auto_apply_enabled: boolean;
  auto_apply_min_score: number;
  auto_apply_daily_limit: number;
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
  const [savedResumeFile, setSavedResumeFile] = useState<File | null>(null);
  const [statusMessage, setStatusMessage] = useState<string>("");
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [selectedTraces, setSelectedTraces] = useState<TraceEvent[]>([]);
  const [approvals, setApprovals] = useState<ApprovalRequest[]>([]);
  const [health, setHealth] = useState<{ status: string; database_backend: string; providers: { provider: string; circuit_state: string }[] } | null>(null);
  const [sources, setSources] = useState<{ id: string; name: string; adapter_name: string }[]>([]);
  const [applications, setApplications] = useState<JobApplication[]>([]);
  const [appFilter, setAppFilter] = useState<"all" | "applied" | "manual" | "drafted">("all");
  const [vault, setVault] = useState<ApplicationVault | null>(null);
  const [qaQuestion, setQaQuestion] = useState("");
  const [qaAnswer, setQaAnswer] = useState("");
  const [expandedAppId, setExpandedAppId] = useState<string | null>(null);
  const [postUrl, setPostUrl] = useState("");
  const [postText, setPostText] = useState("");
  const [emailTo, setEmailTo] = useState("");
  const [emailSubject, setEmailSubject] = useState("");
  const [emailBody, setEmailBody] = useState("");
  const [emailSource, setEmailSource] = useState("");
  const [emailRevisePrompt, setEmailRevisePrompt] = useState("");
  const [emailResumeFile, setEmailResumeFile] = useState<File | null>(null);
  const [smtpConfigured, setSmtpConfigured] = useState<boolean | null>(null);
  const [coldEmailHistory, setColdEmailHistory] = useState<
    { id: string; to_email: string; subject: string; status: string; error_message: string | null; sent_at: string }[]
  >([]);
  const [inlineAnswers, setInlineAnswers] = useState<Record<string, string>>({});
  const [benchmarkResult, setBenchmarkResult] = useState<Record<string, unknown> | null>(null);
  const [busy, setBusy] = useState(false);

  function apiFetch(url: string, init: RequestInit = {}) {
    const headers = new Headers(init.headers);
    if (token) headers.set("Authorization", `Bearer ${token}`);
    return fetch(url, { ...init, headers });
  }

  async function refreshAll() {
    if (!token) return;
    const [meRes, oppsRes, digRes, profRes, sessRes, appRes, healthRes, srcRes, vaultRes, jobAppsRes, emailHistRes] = await Promise.all([
      apiFetch("/api/auth/me"),
      apiFetch("/api/jobscout/opportunities"),
      apiFetch("/api/jobscout/digests"),
      apiFetch("/api/jobscout/profile"),
      apiFetch("/api/sessions"),
      apiFetch("/api/approvals?status=PENDING"),
      apiFetch("/api/health"),
      apiFetch("/api/jobscout/sources"),
      apiFetch("/api/jobscout/vault"),
      apiFetch("/api/jobscout/applications"),
      apiFetch("/api/jobscout/cold-email/history"),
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
    if (vaultRes.ok) setVault(await vaultRes.json());
    if (jobAppsRes.ok) setApplications(await jobAppsRes.json());
    if (emailHistRes.ok) setColdEmailHistory(await emailHistRes.json());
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
        setStatusMessage(`Extracted ${parsed.skills.length} skills, synced contact info & stored resume for Auto-Apply and Cold Email.`);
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

  async function prepareApplication(oppId: string) {
    setBusy(true);
    setStatusMessage("Inspecting application form & drafting Q&A answers...");
    try {
      const res = await apiFetch(`/api/jobscout/opportunities/${oppId}/prepare-application`, {
        method: "POST",
      });
      if (!res.ok) {
        setStatusMessage("Failed to prepare application.");
        return;
      }
      const data = await res.json();
      await refreshAll();
      setExpandedAppId(data.opportunity_id);
      setTab("applications");
      setStatusMessage(`Prepared application (${data.status}, portal: ${data.adapter_used}).`);
    } finally {
      setBusy(false);
    }
  }

  async function submitApplication(oppId: string, dryRun: boolean) {
    setBusy(true);
    setStatusMessage(dryRun ? "Running dry-run submit..." : "Submitting application...");
    try {
      const res = await apiFetch(`/api/jobscout/opportunities/${oppId}/submit-application`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dry_run: dryRun }),
      });
      const data = await res.json().catch(() => ({}));
      await refreshAll();
      setStatusMessage(
        res.ok
          ? `Application status: ${data.status}${data.requires_manual_reason ? ` (${data.requires_manual_reason})` : ""}.`
          : `Submit failed: ${data.detail ?? "unknown error"}`
      );
    } finally {
      setBusy(false);
    }
  }

  async function runApplyBatch(dryRun: boolean) {
    setBusy(true);
    setStatusMessage(dryRun ? "Preparing & dry-run applying eligible jobs..." : "Running auto-apply batch...");
    try {
      const res = await apiFetch("/api/jobscout/apply-batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ dry_run: dryRun }),
      });
      const data = await res.json().catch(() => ({}));
      await refreshAll();
      setStatusMessage(
        `Processed ${data.processed ?? 0}: ${data.submitted ?? 0} submitted, ${data.handoff_required ?? 0} handoff, ${data.drafted_for_review ?? 0} drafted.`
      );
    } finally {
      setBusy(false);
    }
  }

  async function saveVault() {
    if (!vault) return;
    setBusy(true);
    try {
      const res = await apiFetch("/api/jobscout/vault", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(vault),
      });
      if (res.ok) {
        setVault(await res.json());
        setStatusMessage("Application Vault saved.");
      }
    } finally {
      setBusy(false);
    }
  }

  async function saveCustomQA(question: string, answer: string) {
    if (!question.trim() || !answer.trim()) return;
    const res = await apiFetch("/api/jobscout/vault/qa", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ question: question.trim(), answer: answer.trim() }),
    });
    if (res.ok) {
      setVault(await res.json());
      setQaQuestion("");
      setQaAnswer("");
      setStatusMessage(`Saved Q&A for "${question.trim()}" to Vault.`);
    }
  }

  async function uploadResumeOnly() {
    if (!savedResumeFile) {
      setStatusMessage("Choose a PDF/TXT file under Saved Resume first.");
      return;
    }
    setBusy(true);
    setStatusMessage("Saving resume file (keeping your profile details unchanged)...");
    try {
      const form = new FormData();
      form.append("file", savedResumeFile);
      const res = await apiFetch("/api/jobscout/vault/resume", { method: "POST", body: form });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setStatusMessage(`Upload failed: ${data.detail ?? "unknown error"}`);
        return;
      }
      setVault(data);
      setSavedResumeFile(null);
      setStatusMessage(`Saved "${data.resume_filename}" for Auto-Apply & Cold Email (profile untouched).`);
    } finally {
      setBusy(false);
    }
  }

  async function viewStoredResume() {
    const res = await apiFetch("/api/jobscout/vault/resume");
    if (!res.ok) {
      setStatusMessage("No resume file stored yet.");
      return;
    }
    const blob = await res.blob();
    const url = URL.createObjectURL(blob);
    window.open(url, "_blank", "noopener,noreferrer");
  }

  async function draftColdEmail(sendImmediately = false) {
    setBusy(true);
    setStatusMessage("Extracting recruiter email & drafting message...");
    try {
      const res = await apiFetch("/api/jobscout/cold-email/draft", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ post_url: postUrl.trim(), post_text: postText.trim() }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setStatusMessage(data.detail ?? "Could not draft email.");
        return;
      }
      const firstEmail = (data.to_emails?.[0] ?? "") as string;
      setEmailTo(firstEmail);
      setEmailSubject(data.subject ?? "");
      setEmailBody(data.body ?? "");
      setEmailSource(data.source ?? "");
      setSmtpConfigured(Boolean(data.smtp_configured));
      if (!postText.trim() && data.post_text) setPostText(data.post_text);

      if (sendImmediately && firstEmail) {
        await sendColdEmailDirect(firstEmail, data.subject ?? "", data.body ?? "");
      } else if (sendImmediately && !firstEmail) {
        setStatusMessage("Draft ready, but no email address was found in the post. Enter 'To' before sending.");
      } else {
        setStatusMessage(
          firstEmail
            ? `Draft ready for ${firstEmail}. Review, revise with feedback, or send.`
            : "Draft ready. No email address detected — please enter the recipient address."
        );
      }
    } finally {
      setBusy(false);
    }
  }

  async function reviseColdEmail() {
    if (!emailRevisePrompt.trim()) return;
    setBusy(true);
    setStatusMessage("Updating email draft from your feedback...");
    try {
      const res = await apiFetch("/api/jobscout/cold-email/revise", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          subject: emailSubject,
          body: emailBody,
          instruction: emailRevisePrompt.trim(),
          post_text: postText,
        }),
      });
      const data = await res.json().catch(() => ({}));
      if (!res.ok) {
        setStatusMessage(data.detail ?? "Failed to revise email.");
        return;
      }
      setEmailSubject(data.subject ?? emailSubject);
      setEmailBody(data.body ?? emailBody);
      setEmailSource(data.source ?? "revised");
      setEmailRevisePrompt("");
      setStatusMessage("Email draft updated.");
    } finally {
      setBusy(false);
    }
  }

  async function sendColdEmailDirect(toAddr: string, subj: string, bodyText: string) {
    const form = new FormData();
    form.append("to_email", toAddr.trim());
    form.append("subject", subj.trim());
    form.append("body", bodyText.trim());
    if (emailResumeFile) form.append("file", emailResumeFile);

    const res = await apiFetch("/api/jobscout/cold-email/send", { method: "POST", body: form });
    const data = await res.json().catch(() => ({}));
    await refreshAll();
    if (data.sent) {
      setStatusMessage(`Email sent to ${data.to_email}${data.attached_resume ? ` (attached: ${data.attached_resume})` : ""}.`);
    } else if (data.error === "smtp_not_configured") {
      setSmtpConfigured(false);
      setStatusMessage("SMTP not configured in .env (SMTP_HOST, SMTP_USER, SMTP_PASSWORD). Use 'Open in Mail App' or add SMTP credentials.");
    } else {
      setStatusMessage(`Send failed: ${data.error ?? data.detail ?? "unknown error"}`);
    }
  }

  async function sendColdEmail() {
    setBusy(true);
    try {
      await sendColdEmailDirect(emailTo, emailSubject, emailBody);
    } finally {
      setBusy(false);
    }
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
  const manualActionCount = applications.filter((a) =>
    ["HANDOFF_REQUIRED", "AWAITING_APPROVAL", "FAILED"].includes(a.status)
  ).length;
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
              { id: "jobscout" as Tab, label: "Jobs Inbox", count: opportunities.length, alertCount: 0 },
              {
                id: "applications" as Tab,
                label: "Applications & Vault",
                count: applications.length,
                alertCount: manualActionCount,
              },
              { id: "profile" as Tab, label: "Profile & Resume", alertCount: 0 },
              { id: "harness" as Tab, label: "Harness Runtime", alertCount: 0 },
            ].map((item) => (
              <button
                key={item.id}
                onClick={() => setTab(item.id)}
                className={`flex w-full items-center justify-between rounded-md px-3 py-2 text-sm transition-colors ${
                  tab === item.id
                    ? "bg-neutral-800 font-medium text-white"
                    : "text-neutral-400 hover:bg-neutral-800/50 hover:text-neutral-200"
                }`}
              >
                <span>{item.label}</span>
                <span className="flex items-center gap-1.5">
                  {item.alertCount > 0 && (
                    <span
                      title={`${item.alertCount} need manual action`}
                      className="rounded-full bg-amber-500/20 px-1.5 py-0.5 font-mono text-[10px] font-semibold text-amber-300"
                    >
                      {item.alertCount}!
                    </span>
                  )}
                  {item.count !== undefined && (
                    <span className="font-mono text-xs text-neutral-500">{item.count}</span>
                  )}
                </span>
              </button>
            ))}
          </nav>
        </div>

        <div className="space-y-3 border-t border-neutral-800 pt-4">
          <div className="px-2 text-sm">
            <div className="flex items-center justify-between gap-2">
              <div className="truncate font-medium text-neutral-200">{authUser?.display_name ?? "User"}</div>
              <button
                type="button"
                title="Send 'Ruk Jaana Nahi!' to Telegram"
                onClick={async () => {
                  const res = await apiFetch("/api/jobscout/telegram/noon-note", { method: "POST" });
                  const data = await res.json().catch(() => ({}));
                  setStatusMessage(
                    data.sent
                      ? "Sent 'Vashmika: Ruk Jaana Nahi!' to Telegram."
                      : `Telegram send failed: ${data.error ?? "not configured"}`
                  );
                }}
                className="shrink-0 rounded border border-neutral-700 bg-neutral-800/80 px-1.5 py-0.5 text-[10px] font-medium text-emerald-300 hover:border-emerald-700 hover:bg-emerald-950/50"
              >
                &#10022;
              </button>
            </div>
            <div className="truncate text-xs text-neutral-500">{authUser?.email}</div>
            <div className="mt-1.5 flex items-center gap-1.5 text-xs text-neutral-500">
              <span className="inline-block h-1.5 w-1.5 rounded-full bg-emerald-500" />
              <span>{health?.database_backend ?? "connecting"}</span>
            </div>
          </div>
          <button
            onClick={signOut}
            className="w-full rounded-md border border-neutral-800 px-3 py-2 text-left text-xs font-medium text-rose-300/90 hover:border-rose-900/60 hover:bg-rose-950/40 hover:text-rose-200"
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
                                ? "border-emerald-500 bg-emerald-500 text-neutral-950"
                                : "border-neutral-600 bg-neutral-950 text-transparent hover:border-emerald-400"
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
                              {opp.employment_type === "funding_lead" ? (
                                <span className="rounded border border-amber-800/70 bg-amber-950/60 px-1.5 py-0.5 text-xs font-medium text-amber-300">
                                  Funding Lead
                                </span>
                              ) : (
                                <span>{opp.employment_type === "internship" ? "Internship" : "Full-time"}</span>
                              )}
                              <span>&middot;</span>
                              <span
                                className={`rounded px-1.5 py-0.5 font-mono text-xs font-semibold ${
                                  opp.match_score >= 70
                                    ? "bg-emerald-500/15 text-emerald-300"
                                    : opp.match_score >= 50
                                      ? "bg-amber-500/15 text-amber-300"
                                      : "bg-neutral-800 text-neutral-300"
                                }`}
                              >
                                {opp.match_score}% match
                              </span>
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
                          <button
                            type="button"
                            disabled={busy}
                            onClick={() => void prepareApplication(opp.opportunity_id)}
                            className="rounded border border-neutral-600 bg-neutral-900 px-3 py-1.5 text-sm font-medium text-neutral-100 hover:bg-neutral-800 disabled:opacity-50"
                          >
                            Draft Q&A
                          </button>
                          <a
                            href={opp.canonical_url}
                            target="_blank"
                            rel="noreferrer"
                            className="rounded border border-emerald-600/50 bg-emerald-600/20 px-3 py-1.5 text-sm font-medium text-emerald-200 hover:bg-emerald-600/30"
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
                {/* Left: Saved Resume + Optional Import */}
                <div className="space-y-4 lg:col-span-2">
                  <section className="space-y-3 rounded-lg border border-neutral-800 bg-neutral-900 p-6">
                    <div className="flex items-center justify-between gap-2">
                      <h2 className="text-base font-semibold text-neutral-100">Saved Resume</h2>
                      <span
                        className={`rounded border px-2 py-0.5 font-mono text-[10px] font-semibold ${
                          vault?.has_stored_resume
                            ? "border-emerald-800 bg-emerald-950/60 text-emerald-300"
                            : "border-amber-800 bg-amber-950/60 text-amber-300"
                        }`}
                      >
                        {vault?.has_stored_resume ? "STORED" : "NONE"}
                      </span>
                    </div>
                    <p className="text-xs text-neutral-400">
                      Used automatically for Cold Emails and Auto-Apply. Uploading here will{" "}
                      <strong className="text-neutral-200">not</strong> overwrite your edited profile details.
                    </p>
                    {vault?.has_stored_resume && (
                      <div className="flex items-center justify-between gap-2 rounded-md border border-emerald-900/60 bg-emerald-950/30 px-3 py-2 text-sm">
                        <span className="truncate font-mono text-xs text-emerald-200">
                          {vault.resume_filename || "resume.pdf"}
                        </span>
                        <button
                          type="button"
                          onClick={() => void viewStoredResume()}
                          className="shrink-0 text-xs font-medium text-emerald-300 underline hover:text-emerald-200"
                        >
                          View &#8599;
                        </button>
                      </div>
                    )}
                    <input
                      id="saved-resume-only-upload"
                      type="file"
                      accept=".pdf,.txt,application/pdf,text/plain"
                      onChange={(e) => setSavedResumeFile(e.target.files?.[0] ?? null)}
                      className="block w-full cursor-pointer rounded-md border border-dashed border-neutral-700 bg-neutral-950 p-2.5 text-xs text-neutral-300 file:mr-3 file:cursor-pointer file:rounded file:border-0 file:bg-neutral-800 file:px-2.5 file:py-1 file:text-xs file:font-medium file:text-neutral-100 hover:file:bg-neutral-700"
                    />
                    <button
                      type="button"
                      disabled={busy || !savedResumeFile}
                      onClick={() => void uploadResumeOnly()}
                      className="w-full rounded-md bg-emerald-600 py-2 text-sm font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                    >
                      {vault?.has_stored_resume ? "Replace Saved Resume" : "Save Resume File"}
                    </button>
                  </section>

                  <section className="h-fit space-y-4 rounded-lg border border-neutral-800 bg-neutral-900 p-6">
                    <h2 className="text-base font-semibold text-neutral-100">Auto-Fill Profile from Resume</h2>
                    <p className="text-xs text-neutral-400">
                      Optional: parses skills, education, batch, and projects into the form on the right.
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
                </div>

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

          {tab === "applications" && (
            <div className="space-y-6">
              <div className="flex flex-wrap items-end justify-between gap-4 border-b border-neutral-800 pb-5">
                <div>
                  <h1 className="text-2xl font-semibold text-neutral-100">Applications &amp; Vault</h1>
                  <p className="mt-1 text-sm text-neutral-400">
                    Review drafted Q&amp;A answers, handle login/CAPTCHA handoffs, and configure auto-apply guardrails.
                  </p>
                </div>
                <div className="flex items-center gap-2.5">
                  <button
                    onClick={() => void runApplyBatch(true)}
                    disabled={busy}
                    className="rounded-md border border-neutral-700 bg-neutral-900 px-3.5 py-2 text-sm font-medium text-neutral-200 hover:bg-neutral-800 disabled:opacity-50"
                  >
                    Dry-Run Batch
                  </button>
                  <button
                    onClick={() => void runApplyBatch(false)}
                    disabled={busy}
                    className="rounded-md bg-neutral-100 px-4 py-2 text-sm font-medium text-neutral-950 hover:bg-white disabled:opacity-50"
                  >
                    {busy ? "Working..." : "Run Auto-Apply Batch"}
                  </button>
                </div>
              </div>

              {statusMessage && (
                <div className="rounded-md border border-neutral-800 bg-neutral-900 px-4 py-2.5 text-sm text-neutral-200">
                  {statusMessage}
                </div>
              )}

              {/* Cold Email from LinkedIn / Hiring Post */}
              <section className="space-y-4 rounded-lg border border-neutral-800 bg-neutral-900 p-5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div>
                    <h2 className="text-xs font-semibold uppercase tracking-wide text-neutral-400">
                      Cold Email from Hiring Post
                    </h2>
                    <p className="mt-0.5 text-xs text-neutral-500">
                      Paste a LinkedIn post link or text mentioning a recruiter email. Draft, reply to tweak, or send directly with your resume.
                    </p>
                  </div>
                  {smtpConfigured !== null && (
                    <span className={`rounded border px-2 py-0.5 font-mono text-[11px] ${smtpConfigured ? "border-emerald-800 bg-emerald-950 text-emerald-300" : "border-amber-800 bg-amber-950 text-amber-300"}`}>
                      {smtpConfigured ? "SMTP READY" : "SMTP NOT SET"}
                    </span>
                  )}
                </div>

                <div className="grid gap-3">
                  <input
                    placeholder="Optional LinkedIn / post URL (if gated, paste text below)"
                    value={postUrl}
                    onChange={(e) => setPostUrl(e.target.value)}
                    className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                  />
                  <textarea
                    rows={3}
                    placeholder="Paste the hiring post text here (e.g. We are hiring an AI Engineer intern! Send your resume to hiring@company.com...)"
                    value={postText}
                    onChange={(e) => setPostText(e.target.value)}
                    className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                  />
                  <div className="flex flex-wrap items-center gap-2.5">
                    {emailResumeFile ? (
                      <span className="rounded border border-neutral-700 bg-neutral-950 px-2 py-1 text-xs text-neutral-300">
                        Override: {emailResumeFile.name}
                      </span>
                    ) : vault?.has_stored_resume ? (
                      <span className="rounded border border-emerald-800 bg-emerald-950/60 px-2 py-1 text-xs text-emerald-300">
                        Using stored resume: {vault.resume_filename || "resume.pdf"}
                      </span>
                    ) : (
                      <span className="text-xs text-amber-300">
                        Upload once in Profile &amp; Resume (or pick a file here)
                      </span>
                    )}
                    <input
                      type="file"
                      accept=".pdf,.doc,.docx"
                      onChange={(e) => setEmailResumeFile(e.target.files?.[0] ?? null)}
                      className="text-xs text-neutral-400 file:mr-2 file:rounded file:border file:border-neutral-700 file:bg-neutral-800 file:px-2.5 file:py-1 file:text-xs file:text-neutral-200"
                    />
                    <div className="ml-auto flex gap-2">
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void draftColdEmail(false)}
                        className="rounded-md border border-neutral-700 bg-neutral-800 px-3.5 py-1.5 text-sm font-medium text-neutral-100 hover:bg-neutral-700 disabled:opacity-50"
                      >
                        Draft Email
                      </button>
                      <button
                        type="button"
                        disabled={busy}
                        onClick={() => void draftColdEmail(true)}
                        className="rounded-md bg-emerald-600 px-3.5 py-1.5 text-sm font-medium text-white shadow-sm hover:bg-emerald-500 disabled:opacity-50"
                      >
                        Draft &amp; Send Now
                      </button>
                    </div>
                  </div>
                </div>

                {(emailSubject || emailBody || emailTo) && (
                  <div className="space-y-3 border-t border-neutral-800 pt-4">
                    <div className="flex items-center justify-between text-xs text-neutral-500">
                      <span className="font-semibold uppercase tracking-wide text-neutral-400">Draft Preview (editable)</span>
                      {emailSource && <span className="font-mono">{emailSource}</span>}
                    </div>
                    <div className="grid gap-3 sm:grid-cols-2">
                      <input
                        placeholder="To email (recruiter@company.com)"
                        value={emailTo}
                        onChange={(e) => setEmailTo(e.target.value)}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                      <input
                        placeholder="Subject"
                        value={emailSubject}
                        onChange={(e) => setEmailSubject(e.target.value)}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                    </div>
                    <textarea
                      rows={6}
                      value={emailBody}
                      onChange={(e) => setEmailBody(e.target.value)}
                      className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                    />

                    {/* Conversational Revision Box */}
                    <div className="flex flex-wrap gap-2">
                      <input
                        placeholder="Reply to update draft (e.g. 'make it shorter, highlight FinChat & LangGraph, more confident tone')"
                        value={emailRevisePrompt}
                        onChange={(e) => setEmailRevisePrompt(e.target.value)}
                        onKeyDown={(e) => {
                          if (e.key === "Enter" && !busy) {
                            e.preventDefault();
                            void reviseColdEmail();
                          }
                        }}
                        className="min-w-[260px] flex-1 rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                      <button
                        type="button"
                        disabled={busy || !emailRevisePrompt.trim()}
                        onClick={() => void reviseColdEmail()}
                        className="rounded-md border border-neutral-600 bg-neutral-800 px-3.5 py-2 text-sm font-medium text-neutral-100 hover:bg-neutral-700 disabled:opacity-50"
                      >
                        Update Draft
                      </button>
                    </div>

                    <div className="flex flex-wrap justify-end gap-2">
                      {emailTo && (
                        <a
                          href={`mailto:${encodeURIComponent(emailTo)}?subject=${encodeURIComponent(emailSubject)}&body=${encodeURIComponent(emailBody)}`}
                          className="rounded-md border border-neutral-700 bg-neutral-950 px-3.5 py-2 text-sm font-medium text-neutral-200 hover:bg-neutral-800"
                        >
                          Open in Mail App &#8599;
                        </a>
                      )}
                      <button
                        type="button"
                        disabled={busy || !emailTo.trim()}
                        onClick={() => void sendColdEmail()}
                        className="rounded-md bg-emerald-600 px-4 py-2 text-sm font-medium text-white shadow-sm hover:bg-emerald-500 disabled:opacity-50"
                      >
                        Send Email{emailResumeFile ? ` (+ ${emailResumeFile.name})` : vault?.has_stored_resume ? ` (+ ${vault.resume_filename || "resume.pdf"})` : ""}
                      </button>
                    </div>
                  </div>
                )}

                {coldEmailHistory.length > 0 && (
                  <div className="border-t border-neutral-800 pt-3">
                    <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-neutral-500">
                      Recent Cold Emails ({coldEmailHistory.length})
                    </div>
                    <div className="divide-y divide-neutral-800 rounded-md border border-neutral-800 bg-neutral-950 px-3">
                      {coldEmailHistory.slice(0, 6).map((em) => (
                        <div key={em.id} className="flex flex-wrap items-center justify-between gap-2 py-2 text-xs">
                          <div className="min-w-0 truncate">
                            <span className="font-mono text-neutral-200">{em.to_email}</span>
                            <span className="mx-2 text-neutral-600">&middot;</span>
                            <span className="text-neutral-400">{em.subject}</span>
                          </div>
                          <span
                            className={`rounded border px-1.5 py-0.5 font-mono text-[10px] ${
                              em.status === "SENT"
                                ? "border-emerald-800 bg-emerald-950 text-emerald-300"
                                : "border-amber-800 bg-amber-950 text-amber-300"
                            }`}
                          >
                            {em.status}
                          </span>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </section>

              {/* Summary KPIs: Applied vs Needs Manual Intervention */}
              {(() => {
                const submittedApps = applications.filter((a) => a.status === "SUBMITTED");
                const manualApps = applications.filter((a) =>
                  ["HANDOFF_REQUIRED", "AWAITING_APPROVAL", "FAILED"].includes(a.status)
                );
                const draftedApps = applications.filter((a) => a.status === "DRAFTED");
                return (
                  <div className="grid gap-3 sm:grid-cols-4">
                    <button
                      type="button"
                      onClick={() => setAppFilter("applied")}
                      className="rounded-lg border border-emerald-900/70 bg-emerald-950/30 p-4 text-left hover:border-emerald-700"
                    >
                      <div className="text-xs font-medium uppercase tracking-wide text-emerald-400">Applied</div>
                      <div className="mt-1 font-mono text-2xl font-semibold text-emerald-200">{submittedApps.length}</div>
                    </button>
                    <button
                      type="button"
                      onClick={() => setAppFilter("manual")}
                      className="rounded-lg border border-amber-900/70 bg-amber-950/30 p-4 text-left hover:border-amber-700"
                    >
                      <div className="text-xs font-medium uppercase tracking-wide text-amber-400">Needs Manual Action</div>
                      <div className="mt-1 font-mono text-2xl font-semibold text-amber-200">{manualApps.length}</div>
                    </button>
                    <button
                      type="button"
                      onClick={() => setAppFilter("drafted")}
                      className="rounded-lg border border-neutral-800 bg-neutral-900 p-4 text-left hover:border-neutral-600"
                    >
                      <div className="text-xs font-medium uppercase tracking-wide text-neutral-400">Drafted</div>
                      <div className="mt-1 font-mono text-2xl font-semibold text-neutral-100">{draftedApps.length}</div>
                    </button>
                    <div className="rounded-lg border border-neutral-800 bg-neutral-900 p-4">
                      <div className="text-xs font-medium uppercase tracking-wide text-neutral-400">Database</div>
                      <div className="mt-2 font-mono text-sm font-semibold uppercase text-neutral-200">
                        {health?.database_backend ?? "connecting"}
                      </div>
                    </div>
                  </div>
                );
              })()}

              {/* Drafted & Submitted Applications */}
              <section className="rounded-lg border border-neutral-800 bg-neutral-900 p-5">
                <div className="mb-3 flex flex-wrap items-center justify-between gap-2">
                  <h2 className="text-xs font-semibold uppercase tracking-wide text-neutral-400">
                    Applications ({applications.length})
                  </h2>
                  <div className="inline-flex rounded-md border border-neutral-800 bg-neutral-950 p-0.5 text-xs">
                    {([
                      ["all", "All"],
                      ["applied", "Applied"],
                      ["manual", "Manual Action"],
                      ["drafted", "Drafted"],
                    ] as const).map(([key, label]) => (
                      <button
                        key={key}
                        type="button"
                        onClick={() => setAppFilter(key)}
                        className={`rounded px-2.5 py-1 font-medium ${
                          appFilter === key ? "bg-neutral-800 text-neutral-100" : "text-neutral-400 hover:text-neutral-200"
                        }`}
                      >
                        {label}
                      </button>
                    ))}
                  </div>
                </div>
                {(() => {
                  const visibleApps = applications.filter((a) => {
                    if (appFilter === "applied") return a.status === "SUBMITTED";
                    if (appFilter === "manual") return ["HANDOFF_REQUIRED", "AWAITING_APPROVAL", "FAILED"].includes(a.status);
                    if (appFilter === "drafted") return a.status === "DRAFTED";
                    return true;
                  });
                  if (visibleApps.length === 0) {
                    return (
                      <p className="text-sm text-neutral-400">
                        {applications.length === 0
                          ? 'No applications drafted yet. Click "Draft Q&A" on any job in Jobs Inbox or run a Dry-Run Batch.'
                          : "No applications match this filter."}
                      </p>
                    );
                  }
                  return (
                  <div className="divide-y divide-neutral-800">
                    {visibleApps.map((appItem) => {
                      const isOpen = expandedAppId === appItem.opportunity_id;
                      const badgeClass =
                        appItem.status === "SUBMITTED"
                          ? "bg-emerald-950 text-emerald-300 border-emerald-800"
                          : appItem.status === "HANDOFF_REQUIRED"
                            ? "bg-amber-950 text-amber-300 border-amber-800"
                            : appItem.status === "AWAITING_APPROVAL"
                              ? "bg-amber-950/60 text-amber-200 border-amber-800/80"
                              : appItem.status === "FAILED"
                                ? "bg-rose-950 text-rose-300 border-rose-800"
                                : "bg-neutral-800 text-neutral-200 border-neutral-700";
                      return (
                        <div key={appItem.id} className="py-3.5">
                          <div className="flex flex-wrap items-center justify-between gap-3">
                            <div className="min-w-0">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-medium text-neutral-100">{appItem.title}</span>
                                <span className="text-sm text-neutral-400">{appItem.company}</span>
                                <span className={`rounded border px-2 py-0.5 font-mono text-[11px] ${badgeClass}`}>
                                  {appItem.status}
                                </span>
                                <span className="font-mono text-xs text-neutral-500">{appItem.adapter_used}</span>
                              </div>
                              {appItem.requires_manual_reason && (
                                <p className="mt-1 text-xs text-amber-300">
                                  Reason: {appItem.requires_manual_reason}
                                </p>
                              )}
                            </div>
                            <div className="flex items-center gap-2">
                              <button
                                type="button"
                                onClick={() => setExpandedAppId(isOpen ? null : appItem.opportunity_id)}
                                className="rounded border border-neutral-700 px-2.5 py-1 text-xs text-neutral-200 hover:bg-neutral-800"
                              >
                                {isOpen ? "Hide Q&A" : `Review Q&A (${appItem.answers.length})`}
                              </button>
                              <a
                                href={appItem.application_url}
                                target="_blank"
                                rel="noreferrer"
                                className="rounded border border-neutral-700 px-2.5 py-1 text-xs text-neutral-200 hover:bg-neutral-800"
                              >
                                Open &#8599;
                              </a>
                              {appItem.status !== "SUBMITTED" && (
                                <>
                                  <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => void submitApplication(appItem.opportunity_id, true)}
                                    className="rounded border border-neutral-600 px-2.5 py-1 text-xs text-neutral-200 hover:bg-neutral-800 disabled:opacity-50"
                                  >
                                    Dry-Run Submit
                                  </button>
                                  <button
                                    type="button"
                                    disabled={busy}
                                    onClick={() => void submitApplication(appItem.opportunity_id, false)}
                                    className="rounded bg-emerald-600 px-2.5 py-1 text-xs font-medium text-white hover:bg-emerald-500 disabled:opacity-50"
                                  >
                                    Submit Live
                                  </button>
                                </>
                              )}
                            </div>
                          </div>

                          {isOpen && (
                            <div className="mt-3 space-y-3 rounded-md border border-neutral-800 bg-neutral-950 p-4 text-sm">
                              {appItem.cover_note && (
                                <div>
                                  <div className="mb-1 text-xs font-semibold uppercase tracking-wide text-neutral-500">
                                    Drafted Cover Note
                                  </div>
                                  <p className="text-neutral-200">{appItem.cover_note}</p>
                                </div>
                              )}
                              <div>
                                <div className="mb-2 text-xs font-semibold uppercase tracking-wide text-neutral-500">
                                  Form Fields &amp; Answers
                                </div>
                                <div className="space-y-2">
                                  {appItem.answers.map((ans, idx) => (
                                    <div key={idx} className="rounded border border-neutral-800 bg-neutral-900 p-2.5">
                                      <div className="flex items-center justify-between gap-2 text-xs">
                                        <span className="font-medium text-neutral-200">{ans.question}</span>
                                        <span className={`font-mono ${ans.needs_user_input ? "text-amber-400" : "text-neutral-500"}`}>
                                          {ans.source}
                                        </span>
                                      </div>
                                      <p className="mt-1 text-sm text-neutral-300">
                                        {ans.answer || "(Needs your answer — save it below so future apps auto-fill it)"}
                                      </p>
                                      {ans.needs_user_input && (
                                        <div className="mt-2 flex gap-2">
                                          <input
                                            placeholder={`Answer for "${ans.question}"`}
                                            value={inlineAnswers[`${appItem.id}:${ans.field_name}`] ?? ""}
                                            onChange={(e) =>
                                              setInlineAnswers({
                                                ...inlineAnswers,
                                                [`${appItem.id}:${ans.field_name}`]: e.target.value,
                                              })
                                            }
                                            className="flex-1 rounded border border-neutral-700 bg-neutral-950 px-2.5 py-1 text-xs text-neutral-100"
                                          />
                                          <button
                                            type="button"
                                            onClick={async () => {
                                              const val = (inlineAnswers[`${appItem.id}:${ans.field_name}`] ?? "").trim();
                                              if (!val) return;
                                              await saveCustomQA(ans.question, val);
                                              await prepareApplication(appItem.opportunity_id);
                                            }}
                                            className="rounded border border-amber-700 bg-amber-950/60 px-2.5 py-1 text-xs font-medium text-amber-200 hover:bg-amber-900/60"
                                          >
                                            Save &amp; Re-draft
                                          </button>
                                        </div>
                                      )}
                                    </div>
                                  ))}
                                </div>
                              </div>
                            </div>
                          )}
                        </div>
                      );
                    })}
                  </div>
                  );
                })()}
              </section>

              {/* Auto-Apply Settings & Screening Defaults */}
              {vault && (
                <section className="space-y-5 rounded-lg border border-neutral-800 bg-neutral-900 p-6">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <div>
                      <h2 className="text-xs font-semibold uppercase tracking-wide text-neutral-400">
                        Auto-Apply Settings &amp; Screening Defaults
                      </h2>
                      <p className="mt-1 text-xs text-neutral-400">
                        Using profile <strong className="text-neutral-200">{vault.full_name || profile?.name || "—"}</strong>
                        {vault.email ? ` (${vault.email})` : ""} &middot; Resume:{" "}
                        <span className={vault.has_stored_resume ? "text-emerald-300" : "text-amber-300"}>
                          {vault.resume_filename || (vault.has_stored_resume ? "stored" : "not uploaded")}
                        </span>{" "}
                        &middot;{" "}
                        <button
                          type="button"
                          onClick={() => setTab("profile")}
                          className="underline decoration-neutral-600 hover:text-neutral-100"
                        >
                          Edit in Profile &amp; Resume
                        </button>
                      </p>
                    </div>
                    <button
                      onClick={() => void saveVault()}
                      disabled={busy}
                      className="rounded-md bg-emerald-600 px-4 py-1.5 text-sm font-medium text-white shadow-sm hover:bg-emerald-500 disabled:opacity-50"
                    >
                      Save Settings
                    </button>
                  </div>

                  <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">Work Authorization</label>
                      <input
                        value={vault.work_authorization}
                        onChange={(e) => setVault({ ...vault, work_authorization: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">Expected CTC / Stipend</label>
                      <input
                        value={vault.expected_ctc}
                        onChange={(e) => setVault({ ...vault, expected_ctc: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">CGPA</label>
                      <input
                        value={vault.cgpa}
                        onChange={(e) => setVault({ ...vault, cgpa: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">Notice Period</label>
                      <input
                        value={vault.notice_period}
                        onChange={(e) => setVault({ ...vault, notice_period: e.target.value })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-2 text-sm text-neutral-100"
                      />
                    </div>
                  </div>

                  <div className="grid gap-4 border-t border-neutral-800 pt-4 sm:grid-cols-3">
                    <label className="flex items-center gap-2.5 text-sm text-neutral-200">
                      <input
                        type="checkbox"
                        checked={vault.auto_apply_enabled}
                        onChange={(e) => setVault({ ...vault, auto_apply_enabled: e.target.checked })}
                      />
                      Enable Auto-Apply (guarded)
                    </label>
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">Min Match Score (%)</label>
                      <input
                        type="number"
                        value={vault.auto_apply_min_score}
                        onChange={(e) => setVault({ ...vault, auto_apply_min_score: Number(e.target.value) })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-1.5 text-sm text-neutral-100"
                      />
                    </div>
                    <div>
                      <label className="mb-1 block text-xs text-neutral-400">Daily Apply Limit</label>
                      <input
                        type="number"
                        value={vault.auto_apply_daily_limit}
                        onChange={(e) => setVault({ ...vault, auto_apply_daily_limit: Number(e.target.value) })}
                        className="w-full rounded-md border border-neutral-700 bg-neutral-950 px-3 py-1.5 text-sm text-neutral-100"
                      />
                    </div>
                  </div>

                  {/* Custom Q&A Bank */}
                  <div className="space-y-3 border-t border-neutral-800 pt-4">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-neutral-400">
                      Saved Custom Q&amp;A Pairs ({Object.keys(vault.custom_qa ?? {}).length})
                    </h3>
                    <div className="grid gap-2 sm:grid-cols-[1fr_1fr_auto]">
                      <input
                        placeholder="Question keyword (e.g. preferred shift)"
                        value={qaQuestion}
                        onChange={(e) => setQaQuestion(e.target.value)}
                        className="rounded-md border border-neutral-700 bg-neutral-950 px-3 py-1.5 text-sm text-neutral-100"
                      />
                      <input
                        placeholder="Your reusable answer"
                        value={qaAnswer}
                        onChange={(e) => setQaAnswer(e.target.value)}
                        className="rounded-md border border-neutral-700 bg-neutral-950 px-3 py-1.5 text-sm text-neutral-100"
                      />
                      <button
                        type="button"
                        onClick={() => void saveCustomQA(qaQuestion, qaAnswer)}
                        className="rounded-md border border-neutral-700 bg-neutral-800 px-3 py-1.5 text-sm font-medium text-neutral-100 hover:bg-neutral-700"
                      >
                        Add Q&amp;A
                      </button>
                    </div>
                    {Object.entries(vault.custom_qa ?? {}).length > 0 && (
                      <div className="divide-y divide-neutral-800 rounded-md border border-neutral-800 bg-neutral-950 px-3">
                        {Object.entries(vault.custom_qa).map(([q, a]) => (
                          <div key={q} className="flex items-center justify-between gap-4 py-2 text-sm">
                            <span className="font-medium text-neutral-300">{q}</span>
                            <span className="text-neutral-400">{a}</span>
                          </div>
                        ))}
                      </div>
                    )}
                  </div>
                </section>
              )}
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
                            className="rounded bg-emerald-600 px-3 py-1 text-xs font-medium text-white hover:bg-emerald-500"
                          >
                            Approve
                          </button>
                          <button
                            onClick={() => void decideApproval(a.id, false)}
                            className="rounded border border-rose-800/70 bg-rose-950/50 px-3 py-1 text-xs font-medium text-rose-300 hover:bg-rose-900/60"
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
