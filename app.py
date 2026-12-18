"""ZEVO Agent Scorecard (Streamlit).

Monthly CS agent scorecards: weighted QA, CSAT, Ticket Handling Time,
Schedule Adherence and Slack House Rules ratings, with quarterly rollups.

QA comes from the ZEVO QA app: the monthly QA rating is the average total
score of the agent's non-test QA audits that month (the same "Avg Score" the
QA app's My Dashboard shows). Kristine can override it for a month.

Who sees what:
  - Manager (EDITOR_PASSWORD): everyone, plus score entry and roster.
  - Manager view-only (VIEWER_PASSWORD, optional): everyone, read-only.
  - Team lead: their own agents, read-only. Same name + password as the
    QA app's Team Lead Dashboard.
  - Agent: only their own scorecard. Same name + password as the QA app's
    My Dashboard.

Storage: Supabase when SUPABASE_URL and SUPABASE_KEY are set, otherwise a
local SQLite file (for local testing). The QA app is read with
QA_SUPABASE_URL and QA_SUPABASE_KEY and is never written to.
"""

from __future__ import annotations

import hmac
import html
import json
import sqlite3
import time
import uuid
from datetime import date, datetime, timezone
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

# ---------------------------------------------------------------------------
# Scorecard definition (from the Zevo Customer Support Scorecard sheet)
# ---------------------------------------------------------------------------
METRICS = [
    {"k": "qa", "name": "QA", "short": "QA", "w": 60,
     "desc": "Measures consistency, efficiency, and adherence to processes and policies from first response to resolution."},
    {"k": "csat", "name": "CSAT", "short": "CSAT", "w": 25,
     "desc": "Measures customer interaction."},
    {"k": "tht", "name": "Ticket Handling Time", "short": "THT", "w": 5,
     "desc": "Measures how efficiently tickets are managed from claim to resolution, including timely first responses, "
             "appropriate follow-ups, and closing tickets with clear, complete internal notes."},
    {"k": "sched", "name": "Schedule Adherence", "short": "Schedule", "w": 5,
     "desc": "Evaluates compliance with assigned work schedules, including providing advance notice to the team lead "
             "at least 4 hours before the start of the shift if unable to work."},
    {"k": "slack", "name": "Slack House Rules Adherence", "short": "Slack", "w": 5,
     "desc": "Follows Slack house rules, including maintaining accurate status, keeping notifications enabled during "
             "shift hours, and acknowledging team announcements with a \u2705."},
]
MANUAL_METRICS = [m for m in METRICS if m["k"] != "qa"]
PASSING = 80.0
DASH = "\u2013"
DEFAULT_WEIGHTS = {m["k"]: m["w"] for m in METRICS}
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]
MAX_LOGIN_TRIES = 5
LOCKOUT_SECONDS = 60

st.set_page_config(page_title="ZEVO Agent Scorecard", page_icon="\U0001F4CA", layout="wide")


def _has_secrets() -> bool:
    try:
        return len(st.secrets) > 0
    except Exception:
        return False


def secret(name):
    return st.secrets.get(name) if _has_secrets() else None


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ---------------------------------------------------------------------------
# Scorecard storage
# ---------------------------------------------------------------------------
class SupabaseStore:
    def __init__(self, url: str, key: str):
        from supabase import create_client
        self.c = create_client(url, key)

    def list_agents(self):
        return self.c.table("agents").select("*").execute().data or []

    def add_agent(self, fields):
        self.c.table("agents").insert(fields).execute()

    def update_agent(self, agent_id, fields):
        self.c.table("agents").update(fields).eq("id", agent_id).execute()

    def list_scores(self):
        return self.c.table("scores").select("*").execute().data or []

    def upsert_score(self, row):
        self.c.table("scores").upsert(row, on_conflict="agent_id,month").execute()

    def delete_score(self, agent_id, month):
        self.c.table("scores").delete().eq("agent_id", agent_id).eq("month", month).execute()


class SqliteStore:
    COLS = ["id", "name", "team", "team_lead", "active", "created_at", "qa_agent_id", "qa_aliases"]

    def __init__(self, path: Path):
        self.path = path
        with self._conn() as c:
            c.executescript("""
            create table if not exists agents(
              id text primary key, name text not null, team text, team_lead text,
              active integer not null default 1, created_at text, qa_agent_id text, qa_aliases text);
            create table if not exists scores(
              agent_id text not null references agents(id) on delete cascade,
              month text not null, qa real, csat real, tht real, sched real, slack real,
              weights text, notes text, updated_at text, primary key(agent_id, month));
            """)

    def _conn(self):
        c = sqlite3.connect(self.path)
        c.row_factory = sqlite3.Row
        return c

    def list_agents(self):
        with self._conn() as c:
            return [dict(r, active=bool(r["active"])) for r in c.execute("select * from agents")]

    def add_agent(self, fields):
        row = {"id": str(uuid.uuid4()), "active": 1, "created_at": _now(), **fields}
        cols = [k for k in row if k in self.COLS]
        with self._conn() as c:
            c.execute(f"insert into agents({','.join(cols)}) values({','.join('?' * len(cols))})",
                      [row[k] for k in cols])

    def update_agent(self, agent_id, fields):
        cols = ", ".join(f"{k}=?" for k in fields)
        with self._conn() as c:
            c.execute(f"update agents set {cols} where id=?", (*fields.values(), agent_id))

    def list_scores(self):
        with self._conn() as c:
            rows = [dict(r) for r in c.execute("select * from scores")]
        for r in rows:
            r["weights"] = json.loads(r["weights"]) if r["weights"] else None
        return rows

    def upsert_score(self, row):
        r = dict(row, weights=json.dumps(row.get("weights")))
        cols = list(r)
        with self._conn() as c:
            c.execute(
                f"insert into scores({','.join(cols)}) values({','.join('?' * len(cols))}) "
                f"on conflict(agent_id, month) do update set "
                + ", ".join(f"{k}=excluded.{k}" for k in cols if k not in ("agent_id", "month")),
                [r[k] for k in cols],
            )

    def delete_score(self, agent_id, month):
        with self._conn() as c:
            c.execute("delete from scores where agent_id=? and month=?", (agent_id, month))


@st.cache_resource
def get_store():
    url, key = secret("SUPABASE_URL"), secret("SUPABASE_KEY")
    if url and key:
        return SupabaseStore(url, key), "supabase"
    return SqliteStore(Path(__file__).with_name("scorecard.db")), "sqlite"


@st.cache_data(ttl=30, show_spinner=False)
def load_scorecard():
    store, _ = get_store()
    return store.list_agents(), store.list_scores()


# ---------------------------------------------------------------------------
# QA app (read-only)
# ---------------------------------------------------------------------------
@st.cache_data(ttl=300, show_spinner=False)
def load_qa():
    """Returns {"agents", "team_leads", "entries"} from the QA app, or None
    when it isn't configured. QA_FIXTURE (a JSON file path) is for local tests."""
    fixture = secret("QA_FIXTURE")
    if fixture:
        return json.loads(Path(fixture).read_text())
    url, key = secret("QA_SUPABASE_URL"), secret("QA_SUPABASE_KEY")
    if not (url and key):
        return None
    from supabase import create_client
    c = create_client(url, key)
    agents = c.table("agents").select("id,name,password_hash,team_lead_id").execute().data or []
    tls = c.table("team_leads").select("id,name,password_hash").execute().data or []
    entries, start = [], 0
    while True:
        page = (c.table("qa_entries")
                .select("agent_id,agent_name,total_score,qa_date,is_test,result")
                .order("qa_date").range(start, start + 999).execute().data or [])
        entries += page
        if len(page) < 1000:
            break
        start += 1000
    return {"agents": agents, "team_leads": tls, "entries": entries}


def refresh():
    load_scorecard.clear()
    load_qa.clear()


def _norm(s):
    return (s or "").strip().lower()


def qa_identity(agent, qa_agents):
    """The QA app agent record linked to a scorecard agent: by stored
    qa_agent_id, else by exact (case-insensitive) name."""
    if not qa_agents:
        return None
    if agent.get("qa_agent_id"):
        hit = next((q for q in qa_agents if str(q["id"]) == str(agent["qa_agent_id"])), None)
        if hit:
            return hit
    return next((q for q in qa_agents if _norm(q.get("name")) == _norm(agent.get("name"))), None)


def qa_names(agent, qa_agent):
    names = {_norm(agent.get("name"))}
    if qa_agent:
        names.add(_norm(qa_agent.get("name")))
    for alias in (agent.get("qa_aliases") or "").split(","):
        if alias.strip():
            names.add(_norm(alias))
    names.discard("")
    return names


def qa_entries_for(agent, qa, month=None):
    if not qa:
        return []
    qa_agent = qa_identity(agent, qa["agents"])
    names = qa_names(agent, qa_agent)
    qid = str(qa_agent["id"]) if qa_agent else None
    out = []
    for e in qa["entries"]:
        if e.get("is_test"):
            continue
        if not ((qid and str(e.get("agent_id") or "") == qid) or _norm(e.get("agent_name")) in names):
            continue
        if month and not str(e.get("qa_date") or "").startswith(month):
            continue
        out.append(e)
    return out


def qa_auto(agent, qa, month):
    """(average, audit count) for the month, or (None, 0)."""
    es = [e for e in qa_entries_for(agent, qa, month) if e.get("total_score") is not None]
    if not es:
        return None, 0
    return sum(float(e["total_score"]) for e in es) / len(es), len(es)


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------
def weights_of(rec):
    return (rec or {}).get("weights") or DEFAULT_WEIGHTS


def effective(agent, month, score_map, qa):
    """Merged ratings for one agent-month: dict with each metric's rating,
    plus qa_source ("override", "qa_app" or None), qa_count, weights, notes."""
    rec = score_map.get((agent["id"], month)) or {}
    out = {m["k"]: (float(rec[m["k"]]) if rec.get(m["k"]) is not None else None) for m in METRICS}
    auto, n = qa_auto(agent, qa, month)
    if out["qa"] is not None:
        src = "override"
    elif auto is not None:
        out["qa"], src = auto, "qa_app"
    else:
        src = None
    out.update(qa_source=src, qa_auto=auto, qa_count=n, weights=weights_of(rec),
               notes=rec.get("notes"), has_entry=bool(rec))
    return out


def overall(eff):
    if not eff:
        return None
    w = eff.get("weights") or DEFAULT_WEIGHTS
    total = 0.0
    for m in METRICS:
        v = eff.get(m["k"])
        if v is None:
            return None
        total += float(v) * float(w.get(m["k"], m["w"])) / 100
    return total


def fmt(v, d=2):
    return DASH if v is None or pd.isna(v) else f"{float(v):.{d}f}%"


def status(v, eff=None):
    if v is None:
        if eff and any(eff.get(m["k"]) is not None for m in METRICS):
            return "Incomplete"
        return "Not scored"
    return "Pass" if v >= PASSING else "Below passing"


def month_label(m):
    y, mm = m.split("-")
    return f"{MONTHS[int(mm) - 1]} {y}"


def quarter_months(m):
    y, mm = map(int, m.split("-"))
    q = (mm - 1) // 3
    return [f"{y}-{q * 3 + i + 1:02d}" for i in range(3)]


def quarter_label(m):
    y, mm = map(int, m.split("-"))
    return f"Q{(mm - 1) // 3 + 1} of {y}"


# ---------------------------------------------------------------------------
# Styling
# ---------------------------------------------------------------------------
st.markdown("""
<style>
.sc-sheet{border:1px solid rgba(128,128,128,.35);border-radius:8px;overflow:hidden;margin-bottom:1rem}
.sc-head{display:grid;grid-template-columns:1.6fr 1fr;border-bottom:1px solid rgba(128,128,128,.35)}
.sc-head .t{padding:18px 20px;border-right:1px solid rgba(128,128,128,.35)}
.sc-head .t h3{margin:0 0 6px;font-family:Georgia,serif}
.sc-head .t p{margin:0;opacity:.75}
.sc-meta{display:grid;grid-template-columns:auto 1fr;font-size:.9rem}
.sc-meta div{padding:5px 12px;border-bottom:1px solid rgba(128,128,128,.2)}
.sc-meta div:nth-child(odd){font-weight:600;opacity:.7}
.sc-meta .nm{font-size:1.1rem;font-weight:700}
.sc-tbl{width:100%;border-collapse:collapse;font-size:.9rem}
.sc-tbl th{background:rgba(43,75,135,.12);text-align:left;padding:8px 12px;font-size:.75rem;text-transform:uppercase;letter-spacing:.05em}
.sc-tbl td{padding:8px 12px;border-top:1px solid rgba(128,128,128,.2);vertical-align:top}
.sc-tbl .n{text-align:right;font-variant-numeric:tabular-nums;white-space:nowrap}
.sc-src{display:block;font-size:.72rem;opacity:.7;font-weight:400}
.sc-total td{background:#2b4b87;color:#fff;font-weight:700}
.sc-overall{padding:12px 20px;background:rgba(128,128,128,.08);text-align:right}
.sc-overall div{display:flex;justify-content:flex-end;gap:18px;align-items:baseline}
.sc-overall .l{font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#4a6fb5;font-size:.85rem}
.sc-overall .v{font-size:1.35rem;font-variant-numeric:tabular-nums;min-width:100px;color:#4a6fb5}
.chip{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.75rem;font-weight:700;text-transform:uppercase}
.chip.pass{background:#dcf1e5;color:#1f7a4d}.chip.fail{background:#f8e0dd;color:#b4372f}
.chip.none{background:#e8ebf1;color:#5b6782}.chip.part{background:#f6ecd2;color:#8a5f00}
@media (max-width:760px){.sc-head{grid-template-columns:1fr}.sc-head .t{border-right:0}}
</style>
""", unsafe_allow_html=True)


def chip(v, eff=None):
    s = status(v, eff)
    cls = {"Pass": "pass", "Below passing": "fail", "Incomplete": "part"}.get(s, "none")
    return f'<span class="chip {cls}">{s}</span>'


# ---------------------------------------------------------------------------
# Sign-in
# ---------------------------------------------------------------------------
def _verify_bcrypt(pw, hashed):
    if not pw or not hashed:
        return False
    try:
        import bcrypt
        return bcrypt.checkpw(pw.encode("utf-8"), str(hashed).encode("utf-8"))
    except Exception:
        return False


def _locked_out():
    until = st.session_state.get("lock_until", 0)
    if time.time() < until:
        st.error(f"Too many wrong passwords. Try again in {int(until - time.time()) + 1} seconds.")
        return True
    return False


def _failed():
    n = st.session_state.get("fails", 0) + 1
    st.session_state.fails = n
    if n >= MAX_LOGIN_TRIES:
        st.session_state.fails = 0
        st.session_state.lock_until = time.time() + LOCKOUT_SECONDS
    st.error("Wrong name or password.")


def _signed_in(role):
    st.session_state.fails = 0
    st.session_state.role = role
    st.rerun()


def render_sign_in(qa):
    st.title("ZEVO Agent Scorecard")
    st.caption("Monthly performance scorecards. Sign in to see yours.")
    tabs = st.tabs(["Agent", "Team lead", "Manager"])

    with tabs[0]:
        if not qa:
            st.info("Agent sign-in isn't available yet. The QA app connection hasn't been set up.")
        else:
            try:
                roster = [a for a in load_scorecard()[0] if a.get("active", True)]
            except Exception:  # noqa: BLE001
                roster = []
            linked = {str(q["id"]) for a in roster if (q := qa_identity(a, qa["agents"]))}
            names = sorted({a["name"] for a in qa["agents"] if a.get("name") and str(a["id"]) in linked},
                           key=str.lower)
            with st.form("agent_login"):
                st.caption("Use the same name and password as your QA app My Dashboard.")
                name = st.selectbox("Your name", [""] + names, key="login_agent_name")
                pw = st.text_input("Password", type="password", key="login_agent_pw")
                if st.form_submit_button("Sign in", type="primary") and not _locked_out():
                    a = next((x for x in qa["agents"] if x.get("name") == name), None)
                    if a and not a.get("password_hash"):
                        st.error("You don't have a QA app password yet. Ask Kristine or Weng to set one in the QA app.")
                    elif a and _verify_bcrypt(pw, a.get("password_hash")):
                        _signed_in({"kind": "agent", "qa_id": str(a["id"]), "name": a["name"]})
                    else:
                        _failed()

    with tabs[1]:
        if not qa:
            st.info("Team lead sign-in isn't available yet. The QA app connection hasn't been set up.")
        else:
            names = sorted({t["name"] for t in qa["team_leads"] if t.get("name")}, key=str.lower)
            with st.form("tl_login"):
                st.caption("Use the same name and password as your QA app Team Lead Dashboard.")
                name = st.selectbox("Your name", [""] + names, key="login_tl_name")
                pw = st.text_input("Password", type="password", key="login_tl_pw")
                if st.form_submit_button("Sign in", type="primary") and not _locked_out():
                    t = next((x for x in qa["team_leads"] if x.get("name") == name), None)
                    if t and not t.get("password_hash"):
                        st.error("You don't have a Team Lead Dashboard password yet. Ask Weng to set one in the QA app.")
                    elif t and _verify_bcrypt(pw, t.get("password_hash")):
                        _signed_in({"kind": "tl", "qa_id": str(t["id"]), "name": t["name"]})
                    else:
                        _failed()

    with tabs[2]:
        editor_pw, viewer_pw = secret("EDITOR_PASSWORD"), secret("VIEWER_PASSWORD")
        with st.form("mgr_login"):
            st.caption("For score entry and full team view.")
            pw = st.text_input("Manager password", type="password", key="login_mgr_pw")
            if st.form_submit_button("Sign in", type="primary") and not _locked_out():
                if editor_pw and hmac.compare_digest(pw, str(editor_pw)):
                    _signed_in({"kind": "editor", "name": "Manager"})
                elif viewer_pw and hmac.compare_digest(pw, str(viewer_pw)):
                    _signed_in({"kind": "viewer", "name": "Manager (view only)"})
                else:
                    _failed()
        if get_store()[1] == "sqlite" and not editor_pw:
            if st.button("Continue in local editor mode"):
                _signed_in({"kind": "editor", "name": "Local editor"})


# ---------------------------------------------------------------------------
# Load data and gate
# ---------------------------------------------------------------------------
store, backend = get_store()
try:
    qa = load_qa()
    qa_error = None
except Exception as e:  # noqa: BLE001
    qa, qa_error = None, str(e)

role = st.session_state.get("role")
if not role:
    render_sign_in(qa)
    if qa_error:
        st.caption(f"QA app connection error: {qa_error}")
    st.stop()

try:
    agents, scores = load_scorecard()
except Exception as e:  # noqa: BLE001
    st.error(f"Could not load scorecards from the database: {e}")
    st.stop()

score_map = {(s["agent_id"], s["month"]): s for s in scores}
qa_agents = (qa or {}).get("agents") or []
is_editor = role["kind"] == "editor"
is_manager = role["kind"] in ("editor", "viewer")

# Which scorecard agents this person may see.
if is_manager:
    visible = list(agents)
elif role["kind"] == "agent":
    visible = [a for a in agents if (q := qa_identity(a, qa_agents)) and str(q["id"]) == role["qa_id"]]
else:  # team lead
    team_qa_ids = {str(q["id"]) for q in qa_agents if str(q.get("team_lead_id") or "") == role["qa_id"]}
    visible = [a for a in agents
               if ((q := qa_identity(a, qa_agents)) and str(q["id"]) in team_qa_ids)
               or _norm(a.get("team_lead")) == _norm(role["name"])]
visible_ids = {a["id"] for a in visible}
agents_by_id = {a["id"]: a for a in agents}

# ---------------------------------------------------------------------------
# Sidebar
# ---------------------------------------------------------------------------
today = date.today()
prev = date(today.year - (today.month == 1), (today.month - 2) % 12 + 1, 1)

with st.sidebar:
    st.success(f"Signed in as {role['name']}")
    if st.button("Sign out"):
        for k in ("role", "fails", "lock_until"):
            st.session_state.pop(k, None)
        st.rerun()
    st.divider()
    st.header("Filters")
    years = list(range(2025, today.year + 2))
    c1, c2 = st.columns([3, 2])
    mname = c1.selectbox("Review month", MONTHS, index=prev.month - 1, key="f_month")
    year = c2.selectbox("Year", years, index=years.index(prev.year), key="f_year")
    month = f"{year}-{MONTHS.index(mname) + 1:02d}"
    if is_manager:
        teams = sorted({a.get("team") for a in agents if a.get("team")})
        team = st.selectbox("Team", ["All teams"] + teams, key="f_team")
        leads = sorted({a.get("team_lead") for a in agents if a.get("team_lead")})
        lead = st.selectbox("Team lead", ["All team leads"] + leads, key="f_lead")
    else:
        team, lead = "All teams", "All team leads"
    st.divider()
    if st.button("Refresh data"):
        refresh()
        st.rerun()
    if qa:
        st.caption("QA ratings update from the QA app every 5 minutes.")
    elif is_manager:
        st.caption("QA app not connected. QA ratings must be entered by hand." +
                   (f" Error: {qa_error}" if qa_error else ""))
    if backend == "sqlite":
        st.caption("Using local SQLite storage.")


def listed_agents():
    out = [a for a in visible if a.get("active", True)
           and (team == "All teams" or a.get("team") == team)
           and (lead == "All team leads" or a.get("team_lead") == lead)]
    return sorted(out, key=lambda a: a["name"].lower())


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
st.title("ZEVO Agent Scorecard")
st.caption(f"{month_label(month)} \u00b7 {quarter_label(month)} \u00b7 Passing score {PASSING:.0f}%")

if role["kind"] == "agent":
    tab_names = ["My scorecard"]
elif is_editor:
    tab_names = ["Team overview", "Agent scorecard", "Enter scores", "Roster"]
else:
    tab_names = ["Team overview", "Agent scorecard"]
tabs = st.tabs(tab_names)


def render_scorecard(a):
    eff = effective(a, month, score_map, qa)
    s = overall(eff)
    w = eff["weights"]
    e = html.escape
    body = ""
    for m in METRICS:
        rt = eff[m["k"]]
        wt = float(w.get(m["k"], m["w"]))
        sc = rt * wt / 100 if rt is not None else None
        src = ""
        if m["k"] == "qa":
            if eff["qa_source"] == "qa_app":
                src = f'<span class="sc-src">QA app average of {eff["qa_count"]} audit{"s" if eff["qa_count"] != 1 else ""}</span>'
            elif eff["qa_source"] == "override":
                src = '<span class="sc-src">Entered by manager</span>'
            elif qa:
                src = '<span class="sc-src">No QA audits this month</span>'
        body += (f'<tr><td><strong>{e(m["name"])}</strong>{src}</td><td>{e(m["desc"])}</td>'
                 f'<td class="n">{wt:.0f}%</td><td class="n">{fmt(rt, 1)}</td><td class="n">{fmt(sc)}</td></tr>')
    notes = (f'<div style="padding:12px 20px;border-top:1px solid rgba(128,128,128,.2)"><strong>Notes</strong>'
             f'<div style="white-space:pre-wrap">{e(eff["notes"])}</div></div>') if eff.get("notes") else ""
    pending = ""
    if s is None and eff["qa"] is not None:
        pending = ('<div style="padding:10px 20px;border-top:1px solid rgba(128,128,128,.2);font-size:.85rem;opacity:.8">'
                   'QA is in. The overall score appears once the other ratings for this month are entered.</div>')
    st.markdown(f"""
<div class="sc-sheet">
  <div class="sc-head">
    <div class="t"><h3>Zevo Customer Support Scorecard</h3>
      <p>This scorecard is used to track agent performance against established parameters and serves as a basis
      for quarterly performance reviews.</p></div>
    <div class="sc-meta">
      <div>Name</div><div class="nm">{e(a["name"])}</div>
      <div>Company</div><div>Zevo</div>
      <div>Team</div><div>{e(a.get("team") or DASH)}</div>
      <div>Team Lead</div><div>{e(a.get("team_lead") or DASH)}</div>
      <div>Review Month</div><div>{month_label(month)}</div>
      <div>Review Quarter</div><div>{quarter_label(month)}</div>
    </div>
  </div>
  <div style="overflow-x:auto"><table class="sc-tbl">
    <thead><tr><th>Category</th><th>Description</th><th class="n">Weight</th><th class="n">Rating</th><th class="n">Score</th></tr></thead>
    <tbody>{body}<tr class="sc-total"><td colspan="4" style="text-align:right">TOTAL</td><td class="n">{fmt(s)}</td></tr></tbody>
  </table></div>
  <div class="sc-overall">
    <div><span class="l">Overall score</span><span class="v">{fmt(s)}</span></div>
    <div><span class="l">Passing score</span><span class="v">{PASSING:.2f}%</span></div>
    <div style="margin-top:6px">{chip(s, eff)}</div>
  </div>
  {pending}{notes}
</div>""", unsafe_allow_html=True)

    left, right = st.columns(2)
    with left:
        st.subheader(f"{quarter_label(month)} rollup")
        qms = quarter_months(month)
        qvals = [overall(effective(a, qm, score_map, qa)) for qm in qms]
        got = [v for v in qvals if v is not None]
        qavg = sum(got) / len(got) if got else None
        qdf = pd.DataFrame({"Month": [month_label(x) for x in qms] + ["Quarter average"],
                            "Overall": qvals + [qavg],
                            "Status": [status(v) for v in qvals] + [status(qavg) if got else ""]})
        st.dataframe(qdf, hide_index=True, width="stretch",
                     column_config={"Overall": st.column_config.NumberColumn(format="%.2f%%")})
        st.caption(f"Average of {len(got)} of 3 fully scored months.")
    with right:
        st.subheader("Score history")
        y, mm = map(int, month.split("-"))
        idx = y * 12 + mm - 1
        last12 = [f"{(idx - i) // 12}-{(idx - i) % 12 + 1:02d}" for i in range(11, -1, -1)]
        rows = []
        for hm in last12:
            ef = effective(a, hm, score_map, qa)
            if ef["has_entry"] or ef["qa"] is not None:
                rows.append({"Month": month_label(hm), "key": hm, "Overall": overall(ef), "QA": ef["qa"]})
        if not rows:
            st.caption("No months scored yet.")
        else:
            hdf = pd.DataFrame(rows)
            long = hdf.melt(id_vars=["Month", "key"], value_vars=["Overall", "QA"],
                            var_name="Measure", value_name="Score").dropna()
            line = alt.Chart(long).mark_line(point=True).encode(
                x=alt.X("Month:N", sort=alt.SortField("key"), title=None),
                y=alt.Y("Score:Q", scale=alt.Scale(domain=[0, 100]), title="%"),
                color=alt.Color("Measure:N", scale=alt.Scale(domain=["Overall", "QA"], range=["#2b4b87", "#7fa7d9"])),
                tooltip=["Month", "Measure", alt.Tooltip("Score:Q", format=".2f")])
            rule = alt.Chart(pd.DataFrame({"y": [PASSING]})).mark_rule(strokeDash=[4, 4], color="#b4372f").encode(y="y:Q")
            st.altair_chart(line + rule, width="stretch")
            st.caption(f"Dashed line marks the {PASSING:.0f}% passing score.")

    audits = qa_entries_for(a, qa, month)
    if audits:
        with st.expander(f"QA audits in {month_label(month)} ({len(audits)})"):
            adf = pd.DataFrame([{"Date": x.get("qa_date"), "Score": x.get("total_score"), "Result": x.get("result")}
                                for x in sorted(audits, key=lambda x: str(x.get("qa_date")))])
            st.dataframe(adf, hide_index=True, width="stretch")
            st.caption("Full details, remarks and disputes are in the QA app's My Dashboard.")


def no_agents_msg():
    if role["kind"] == "agent":
        st.info("We couldn't find your scorecard yet. Ask Kristine to check that you're on the scorecard roster "
                "under the same name you use in the QA app.")
    elif is_editor:
        st.info("No agents match. Add agents in the Roster tab or clear the filters.")
    else:
        st.info("No agents to show.")


# --- Agent's own view ------------------------------------------------------
if role["kind"] == "agent":
    with tabs[0]:
        mine = [a for a in visible if a.get("active", True)] or visible
        if not mine:
            no_agents_msg()
        else:
            render_scorecard(mine[0])

# --- Team overview ---------------------------------------------------------
else:
    with tabs[0]:
        lst = listed_agents()
        if not lst:
            no_agents_msg()
        else:
            rows = []
            for a in lst:
                ef = effective(a, month, score_map, qa)
                s = overall(ef)
                row = {"Agent": a["name"], "Team lead": a.get("team_lead") or ""}
                for m in METRICS:
                    row[f"{m['short']} ({m['w']}%)"] = ef[m["k"]]
                row["QA audits"] = ef["qa_count"]
                row["Overall"] = s
                row["Status"] = status(s, ef)
                rows.append(row)
            df = pd.DataFrame(rows).sort_values("Overall", ascending=False, na_position="last")
            scored = df["Overall"].dropna()
            passing = int((scored >= PASSING).sum())
            k1, k2, k3, k4 = st.columns(4)
            k1.metric("Fully scored", f"{len(scored)} / {len(df)}")
            k2.metric("Team average", fmt(scored.mean() if len(scored) else None))
            k3.metric("Passing", passing)
            k4.metric("Below passing", len(scored) - passing)
            pct_cols = [c for c in df.columns if c.endswith("%)")] + ["Overall"]
            col_cfg = {c: st.column_config.NumberColumn(c, format="%.2f%%") for c in pct_cols}
            st.dataframe(df, hide_index=True, width="stretch", column_config=col_cfg)
            st.caption("QA comes from the QA app (monthly average) unless a manager entered it. "
                       "Overall = sum of (weight \u00d7 rating), shown once all five ratings are in.")

    with tabs[1]:
        lst_all = sorted([a for a in visible], key=lambda a: a["name"].lower())
        if not lst_all:
            no_agents_msg()
        else:
            labels = {a["id"]: a["name"] + ("" if a.get("active", True) else " (inactive)") for a in lst_all}
            aid = st.selectbox("Agent", [a["id"] for a in lst_all], format_func=lambda i: labels[i], key="card_agent")
            render_scorecard(agents_by_id[aid])

# --- Enter scores (editor only) --------------------------------------------
if is_editor:
    with tabs[2]:
        act = sorted([a for a in agents if a.get("active", True)], key=lambda a: a["name"].lower())
        if not act:
            no_agents_msg()
        else:
            st.subheader("Enter monthly ratings")
            aid = st.selectbox("Agent", [a["id"] for a in act],
                               format_func=lambda i: agents_by_id[i]["name"], key="entry_agent")
            agent = agents_by_id[aid]
            r = score_map.get((aid, month))
            auto, n = qa_auto(agent, qa, month)
            st.caption(f"Review month: **{month_label(month)}** ({quarter_label(month)}). Change it in the sidebar."
                       + (" Editing a saved entry." if r else ""))
            if qa:
                st.info(f"QA from the QA app: **{fmt(auto)}** from {n} audit{'s' if n != 1 else ''}."
                        if auto is not None else "No QA audits in the QA app for this agent this month.")

            fkey = f"{aid}_{month}"
            with st.form(f"entry_{fkey}"):
                vals = {}
                cols = st.columns(len(METRICS))
                for col, m in zip(cols, METRICS):
                    default = float(r[m["k"]]) if r and r.get(m["k"]) is not None else None
                    label = f"{m['name']} ({m['w']}%)"
                    if m["k"] == "qa" and qa:
                        label = "QA override (optional)"
                    vals[m["k"]] = col.number_input(label, min_value=0.0, max_value=100.0, value=default, step=0.1,
                                                    format="%.2f", placeholder="0 to 100", key=f"in_{m['k']}_{fkey}",
                                                    help=("Leave blank to use the QA app average." if m["k"] == "qa" and qa else None))
                notes = st.text_area("Notes (optional)", value=(r or {}).get("notes") or "", key=f"notes_{fkey}")
                saved = st.form_submit_button("Save scores", type="primary")

            if saved:
                required = MANUAL_METRICS if qa else METRICS
                missing = [m["name"] for m in required if vals[m["k"]] is None]
                if missing:
                    st.error("Enter a rating between 0 and 100 for: " + ", ".join(missing) + ".")
                else:
                    try:
                        store.upsert_score({"agent_id": aid, "month": month, **vals, "notes": notes.strip(),
                                            "weights": DEFAULT_WEIGHTS, "updated_at": _now()})
                        refresh()
                        st.toast(f"Saved {month_label(month)} scores for {agent['name']}")
                        st.rerun()
                    except Exception as ex:  # noqa: BLE001
                        st.error(f"Could not save: {ex}")

            if r:
                ef = effective(agent, month, score_map, qa)
                st.markdown(f"**Saved overall score:** {fmt(overall(ef))} &nbsp; {chip(overall(ef), ef)}",
                            unsafe_allow_html=True)
                with st.expander("Delete this entry"):
                    st.write(f"Delete {agent['name']}'s {month_label(month)} ratings? QA from the QA app is not affected. "
                             "This cannot be undone.")
                    if st.button("Delete entry", key=f"del_{fkey}"):
                        try:
                            store.delete_score(aid, month)
                            refresh()
                            st.toast("Entry deleted")
                            st.rerun()
                        except Exception as ex:  # noqa: BLE001
                            st.error(f"Could not delete: {ex}")

    # --- Roster ------------------------------------------------------------
    with tabs[3]:
        st.subheader("Add agent")
        qa_choices = {"": "(match by name)"}
        qa_choices.update({str(q["id"]): q["name"] for q in sorted(qa_agents, key=lambda q: _norm(q.get("name")))
                           if not str(q["id"]).startswith("test-")})
        with st.form("add_agent", clear_on_submit=True):
            c1, c2, c3, c4 = st.columns(4)
            n = c1.text_input("Name")
            t = c2.text_input("Team", value="Garron's Angels")
            tl = c3.text_input("Team lead")
            qid = c4.selectbox("QA app account", list(qa_choices), format_func=lambda k: qa_choices[k]) if qa else ""
            if st.form_submit_button("Add agent", type="primary"):
                if not n.strip():
                    st.error("Enter the agent's name.")
                else:
                    try:
                        store.add_agent({"name": n.strip(), "team": t.strip(), "team_lead": tl.strip(),
                                         "active": True, "qa_agent_id": qid or None})
                        refresh()
                        st.toast(f"Added {n.strip()}")
                        st.rerun()
                    except Exception as ex:  # noqa: BLE001
                        st.error(f"Could not add agent: {ex}")

        st.subheader("Current roster")
        if not agents:
            st.caption("No agents yet. Add the first one above.")
        else:
            def linked_name(a):
                q = qa_identity(a, qa_agents)
                return q["name"] if q else ("Not linked" if qa else "")

            rdf = pd.DataFrame([{"id": a["id"], "Name": a["name"], "Team": a.get("team") or "",
                                 "Team lead": a.get("team_lead") or "", "QA app account": linked_name(a),
                                 "Old QA names": a.get("qa_aliases") or "", "Active": bool(a.get("active", True))}
                                for a in sorted(agents, key=lambda a: (not a.get("active", True), a["name"].lower()))])
            edited = st.data_editor(rdf, hide_index=True, width="stretch", disabled=["id", "QA app account"],
                                    column_config={"id": None,
                                                   "Old QA names": st.column_config.TextColumn(
                                                       help="Comma-separated names this agent was logged under in "
                                                            "older QA audits, so those audits count too.")},
                                    key="roster_editor")
            if st.button("Save roster changes"):
                changed = 0
                try:
                    for _, row in edited.iterrows():
                        orig = agents_by_id[row["id"]]
                        new = {"name": str(row["Name"]).strip(), "team": str(row["Team"]).strip(),
                               "team_lead": str(row["Team lead"]).strip(),
                               "qa_aliases": str(row["Old QA names"]).strip() or None,
                               "active": bool(row["Active"])}
                        if not new["name"]:
                            continue
                        diff = {}
                        for k, v in new.items():
                            cur = orig.get(k)
                            if k == "active":
                                cur = True if cur is None else bool(cur)
                            elif k == "qa_aliases":
                                cur = cur or None
                            else:
                                cur = cur or ""
                            if cur != v:
                                diff[k] = v
                        if diff:
                            store.update_agent(row["id"], diff)
                            changed += 1
                    refresh()
                    st.toast(f"Updated {changed} agent(s)" if changed else "No changes to save")
                    st.rerun()
                except Exception as ex:  # noqa: BLE001
                    st.error(f"Could not update roster: {ex}")
            st.caption("QA app account shows which QA app login and audits each agent is linked to. Agents sign in with "
                       "that account. Uncheck Active to deactivate an agent; they keep their history.")
