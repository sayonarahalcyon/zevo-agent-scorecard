"""ZEVO Agent Scorecard (Streamlit).

Monthly CS agent scorecards: weighted QA, CSAT, Ticket Handling Time,
Schedule Adherence and Slack House Rules ratings, quarterly rollups,
and an editor-only entry form and roster.

Storage: Supabase when SUPABASE_URL and SUPABASE_KEY are set in
Streamlit secrets, otherwise a local SQLite file (for local testing).
"""

from __future__ import annotations

import hmac
import html
import json
import sqlite3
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
PASSING = 80.0
DASH = "\u2013"
DEFAULT_WEIGHTS = {m["k"]: m["w"] for m in METRICS}
MONTHS = ["January", "February", "March", "April", "May", "June", "July",
          "August", "September", "October", "November", "December"]

st.set_page_config(page_title="ZEVO Agent Scorecard", page_icon="\U0001F4CA", layout="wide")


# ---------------------------------------------------------------------------
# Storage
# ---------------------------------------------------------------------------
def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class SupabaseStore:
    def __init__(self, url: str, key: str):
        from supabase import create_client
        self.c = create_client(url, key)

    def list_agents(self):
        return self.c.table("agents").select("*").execute().data or []

    def add_agent(self, name, team, team_lead):
        self.c.table("agents").insert({"name": name, "team": team, "team_lead": team_lead, "active": True}).execute()

    def update_agent(self, agent_id, fields):
        self.c.table("agents").update(fields).eq("id", agent_id).execute()

    def list_scores(self):
        return self.c.table("scores").select("*").execute().data or []

    def upsert_score(self, row):
        self.c.table("scores").upsert(row, on_conflict="agent_id,month").execute()

    def delete_score(self, agent_id, month):
        self.c.table("scores").delete().eq("agent_id", agent_id).eq("month", month).execute()


class SqliteStore:
    def __init__(self, path: Path):
        self.path = path
        with self._conn() as c:
            c.executescript("""
            create table if not exists agents(
              id text primary key, name text not null, team text, team_lead text,
              active integer not null default 1, created_at text);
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

    def add_agent(self, name, team, team_lead):
        with self._conn() as c:
            c.execute("insert into agents values(?,?,?,?,1,?)", (str(uuid.uuid4()), name, team, team_lead, _now()))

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
    url = st.secrets.get("SUPABASE_URL") if _has_secrets() else None
    key = st.secrets.get("SUPABASE_KEY") if _has_secrets() else None
    if url and key:
        return SupabaseStore(url, key), "supabase"
    return SqliteStore(Path(__file__).with_name("scorecard.db")), "sqlite"


def _has_secrets() -> bool:
    try:
        return len(st.secrets) > 0
    except Exception:
        return False


@st.cache_data(ttl=30, show_spinner=False)
def load_data():
    store, _ = get_store()
    agents = store.list_agents()
    scores = store.list_scores()
    return agents, scores


def refresh():
    load_data.clear()


# ---------------------------------------------------------------------------
# Scoring helpers
# ---------------------------------------------------------------------------
def weights_of(rec):
    return (rec or {}).get("weights") or DEFAULT_WEIGHTS


def overall(rec):
    if not rec:
        return None
    w = weights_of(rec)
    total = 0.0
    for m in METRICS:
        v = rec.get(m["k"])
        if v is None:
            return None
        total += float(v) * float(w.get(m["k"], m["w"])) / 100
    return total


def fmt(v, d=2):
    return "\u2013" if v is None or pd.isna(v) else f"{float(v):.{d}f}%"


def status(v):
    if v is None:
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
.sc-total td{background:#2b4b87;color:#fff;font-weight:700}
.sc-overall{padding:12px 20px;background:rgba(128,128,128,.08);text-align:right}
.sc-overall div{display:flex;justify-content:flex-end;gap:18px;align-items:baseline}
.sc-overall .l{font-weight:700;text-transform:uppercase;letter-spacing:.04em;color:#4a6fb5;font-size:.85rem}
.sc-overall .v{font-size:1.35rem;font-variant-numeric:tabular-nums;min-width:100px;color:#4a6fb5}
.chip{display:inline-block;padding:2px 10px;border-radius:999px;font-size:.75rem;font-weight:700;text-transform:uppercase}
.chip.pass{background:#dcf1e5;color:#1f7a4d}.chip.fail{background:#f8e0dd;color:#b4372f}.chip.none{background:#e8ebf1;color:#5b6782}
@media (max-width:760px){.sc-head{grid-template-columns:1fr}.sc-head .t{border-right:0}}
</style>
""", unsafe_allow_html=True)


def chip(v):
    s = status(v)
    cls = {"Pass": "pass", "Below passing": "fail"}.get(s, "none")
    return f'<span class="chip {cls}">{s}</span>'


# ---------------------------------------------------------------------------
# Sidebar: filters and editor unlock
# ---------------------------------------------------------------------------
# ---------------------------------------------------------------------------
# Viewer gate: when VIEWER_PASSWORD is set, nothing shows until it (or the
# editor password) is entered.
# ---------------------------------------------------------------------------
_viewer_pw = st.secrets.get("VIEWER_PASSWORD") if _has_secrets() else None
_editor_pw = st.secrets.get("EDITOR_PASSWORD") if _has_secrets() else None
if _viewer_pw and not (st.session_state.get("viewer") or st.session_state.get("editor")):
    st.title("ZEVO Agent Scorecard")
    with st.form("viewer_login"):
        _pw = st.text_input("Password", type="password")
        if st.form_submit_button("Open scorecards", type="primary"):
            if hmac.compare_digest(_pw, str(_viewer_pw)):
                st.session_state.viewer = True
                st.rerun()
            elif _editor_pw and hmac.compare_digest(_pw, str(_editor_pw)):
                st.session_state.viewer = True
                st.session_state.editor = True
                st.rerun()
            else:
                st.error("Wrong password.")
    st.stop()

store, backend = get_store()
try:
    agents, scores = load_data()
except Exception as e:  # noqa: BLE001
    st.error(f"Could not load scorecards from the database: {e}")
    st.stop()

agents_by_id = {a["id"]: a for a in agents}
score_map = {(s["agent_id"], s["month"]): s for s in scores}

today = date.today()
prev = date(today.year - (today.month == 1), (today.month - 2) % 12 + 1, 1)

with st.sidebar:
    st.header("Filters")
    years = list(range(2025, today.year + 2))
    c1, c2 = st.columns([3, 2])
    mname = c1.selectbox("Review month", MONTHS, index=prev.month - 1, key="f_month")
    year = c2.selectbox("Year", years, index=years.index(prev.year), key="f_year")
    month = f"{year}-{MONTHS.index(mname) + 1:02d}"
    teams = sorted({a.get("team") for a in agents if a.get("team")})
    team = st.selectbox("Team", ["All teams"] + teams, key="f_team")

    st.divider()
    editor_pw = st.secrets.get("EDITOR_PASSWORD") if _has_secrets() else None
    if st.session_state.get("editor"):
        st.success("Editor mode on")
        if st.button("Lock editing"):
            st.session_state.editor = False
            st.rerun()
    elif editor_pw:
        with st.form("unlock"):
            pw = st.text_input("Editor password", type="password")
            if st.form_submit_button("Unlock editing"):
                if hmac.compare_digest(pw, str(editor_pw)):
                    st.session_state.editor = True
                    st.rerun()
                else:
                    st.error("Wrong password.")
    else:
        st.caption("Set EDITOR_PASSWORD in secrets to enable score entry.")
        if backend == "sqlite":
            st.session_state.editor = st.toggle("Local editor mode", value=st.session_state.get("editor", False))

    if st.button("Refresh data"):
        refresh()
        st.rerun()
    if backend == "sqlite":
        st.caption("Using local SQLite storage. Add Supabase secrets for the shared database.")

is_editor = bool(st.session_state.get("editor"))


def active_agents():
    out = [a for a in agents if a.get("active", True) and (team == "All teams" or a.get("team") == team)]
    return sorted(out, key=lambda a: a["name"].lower())


# ---------------------------------------------------------------------------
# Views
# ---------------------------------------------------------------------------
st.title("ZEVO Agent Scorecard")
st.caption(f"{month_label(month)} \u00b7 {quarter_label(month)} \u00b7 Passing score {PASSING:.0f}%")

tab_names = ["Team overview", "Agent scorecard"] + (["Enter scores", "Roster"] if is_editor else [])
tabs = st.tabs(tab_names)


def no_agents_msg():
    if is_editor:
        st.info("No agents on the roster yet. Add agents in the Roster tab, then enter their monthly ratings.")
    else:
        st.info("No agents on the roster yet.")


# --- Team overview ---------------------------------------------------------
with tabs[0]:
    lst = active_agents()
    if not lst:
        no_agents_msg()
    else:
        rows = []
        for a in lst:
            r = score_map.get((a["id"], month))
            s = overall(r)
            row = {"Agent": a["name"], "Team": a.get("team") or "", "Team lead": a.get("team_lead") or ""}
            for m in METRICS:
                row[f"{m['short']} ({m['w']}%)"] = float(r[m["k"]]) if r and r.get(m["k"]) is not None else None
            row["Overall"] = s
            row["Status"] = status(s)
            rows.append(row)
        df = pd.DataFrame(rows).sort_values("Overall", ascending=False, na_position="last")
        scored = df["Overall"].dropna()
        passing = int((scored >= PASSING).sum())

        k1, k2, k3, k4 = st.columns(4)
        k1.metric("Agents scored", f"{len(scored)} / {len(df)}")
        k2.metric("Team average", fmt(scored.mean() if len(scored) else None))
        k3.metric("Passing", passing)
        k4.metric("Below passing", len(scored) - passing)

        pct_cols = [c for c in df.columns if c.endswith("%)")] + ["Overall"]
        col_cfg = {c: st.column_config.NumberColumn(c, format="%.2f%%") for c in pct_cols}
        st.dataframe(df, hide_index=True, width="stretch", column_config=col_cfg)
        st.caption("Overall = sum of (weight \u00d7 rating). Open an agent in the Agent scorecard tab for the full sheet.")


# --- Agent scorecard -------------------------------------------------------
with tabs[1]:
    all_agents = sorted(agents, key=lambda a: a["name"].lower())
    if not all_agents:
        no_agents_msg()
    else:
        labels = {a["id"]: a["name"] + ("" if a.get("active", True) else " (inactive)") for a in all_agents}
        ids = [a["id"] for a in all_agents]
        aid = st.selectbox("Agent", ids, format_func=lambda i: labels[i], key="card_agent")
        a = agents_by_id[aid]
        r = score_map.get((aid, month))
        s = overall(r)
        w = weights_of(r)
        e = html.escape

        body = ""
        for m in METRICS:
            rt = float(r[m["k"]]) if r and r.get(m["k"]) is not None else None
            wt = float(w.get(m["k"], m["w"]))
            sc = rt * wt / 100 if rt is not None else None
            body += (f'<tr><td><strong>{e(m["name"])}</strong></td><td>{e(m["desc"])}</td>'
                     f'<td class="n">{wt:.0f}%</td><td class="n">{fmt(rt, 1)}</td><td class="n">{fmt(sc)}</td></tr>')
        notes = (f'<div style="padding:12px 20px;border-top:1px solid rgba(128,128,128,.2)"><strong>Notes</strong>'
                 f'<div style="white-space:pre-wrap">{e(r["notes"])}</div></div>') if r and r.get("notes") else ""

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
    <div style="margin-top:6px">{chip(s)}</div>
  </div>
  {notes}
</div>""", unsafe_allow_html=True)

        left, right = st.columns(2)
        with left:
            st.subheader(f"{quarter_label(month)} rollup")
            qms = quarter_months(month)
            qvals = [overall(score_map.get((aid, qm))) for qm in qms]
            got = [v for v in qvals if v is not None]
            qavg = sum(got) / len(got) if got else None
            qdf = pd.DataFrame({"Month": [month_label(x) for x in qms] + ["Quarter average"],
                                "Overall": qvals + [qavg],
                                "Status": [status(v) for v in qvals] + [status(qavg) if got else ""]})
            st.dataframe(qdf, hide_index=True, width="stretch",
                         column_config={"Overall": st.column_config.NumberColumn(format="%.2f%%")})
            st.caption(f"Average of {len(got)} of 3 scored months.")
        with right:
            st.subheader("Score history")
            hist = sorted([x for x in scores if x["agent_id"] == aid], key=lambda x: x["month"])[-12:]
            if not hist:
                st.caption("No months scored yet.")
            else:
                hdf = pd.DataFrame({"Month": [month_label(h["month"]) for h in hist],
                                    "key": [h["month"] for h in hist],
                                    "Overall": [overall(h) for h in hist]})
                hdf["Status"] = hdf["Overall"].map(status)
                bars = alt.Chart(hdf).mark_bar().encode(
                    x=alt.X("Month:N", sort=alt.SortField("key"), title=None),
                    y=alt.Y("Overall:Q", scale=alt.Scale(domain=[0, 100]), title="Overall %"),
                    color=alt.Color("Status:N", scale=alt.Scale(domain=["Pass", "Below passing"],
                                                                range=["#2b4b87", "#b4372f"]), legend=None),
                    tooltip=["Month", alt.Tooltip("Overall:Q", format=".2f"), "Status"])
                rule = alt.Chart(pd.DataFrame({"y": [PASSING]})).mark_rule(strokeDash=[4, 4], color="#b4372f").encode(y="y:Q")
                st.altair_chart(bars + rule, width="stretch")
                st.caption(f"Dashed line marks the {PASSING:.0f}% passing score.")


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
            r = score_map.get((aid, month))
            st.caption(f"Review month: **{month_label(month)}** ({quarter_label(month)}). Change it in the sidebar."
                       + (" Editing a saved entry." if r else ""))

            fkey = f"{aid}_{month}"
            with st.form(f"entry_{fkey}"):
                cols = st.columns(len(METRICS))
                vals = {}
                for col, m in zip(cols, METRICS):
                    default = float(r[m["k"]]) if r and r.get(m["k"]) is not None else None
                    vals[m["k"]] = col.number_input(f"{m['name']} ({m['w']}%)", min_value=0.0, max_value=100.0,
                                                    value=default, step=0.1, format="%.2f",
                                                    placeholder="0 to 100", key=f"in_{m['k']}_{fkey}")
                notes = st.text_area("Notes (optional)", value=(r or {}).get("notes") or "", key=f"notes_{fkey}")
                saved = st.form_submit_button("Save scores", type="primary")

            saved_total = overall(r)
            st.markdown(f"**Saved overall score:** {fmt(saved_total)} &nbsp; {chip(saved_total)}",
                        unsafe_allow_html=True)

            if saved:
                missing = [m["name"] for m in METRICS if vals[m["k"]] is None]
                if missing:
                    st.error("Enter a rating between 0 and 100 for: " + ", ".join(missing) + ".")
                else:
                    try:
                        store.upsert_score({"agent_id": aid, "month": month, **vals, "notes": notes.strip(),
                                            "weights": DEFAULT_WEIGHTS, "updated_at": _now()})
                        refresh()
                        st.toast(f"Saved {month_label(month)} scores for {agents_by_id[aid]['name']}")
                        st.rerun()
                    except Exception as ex:  # noqa: BLE001
                        st.error(f"Could not save: {ex}")

            if r:
                with st.expander("Delete this entry"):
                    st.write(f"Delete {agents_by_id[aid]['name']}'s {month_label(month)} scores? This cannot be undone.")
                    if st.button("Delete entry", key=f"del_{fkey}"):
                        try:
                            store.delete_score(aid, month)
                            refresh()
                            st.toast("Entry deleted")
                            st.rerun()
                        except Exception as ex:  # noqa: BLE001
                            st.error(f"Could not delete: {ex}")

    # --- Roster (editor only) ----------------------------------------------
    with tabs[3]:
        st.subheader("Add agent")
        with st.form("add_agent", clear_on_submit=True):
            c1, c2, c3 = st.columns(3)
            n = c1.text_input("Name")
            t = c2.text_input("Team", placeholder="e.g. Garron's Angels")
            tl = c3.text_input("Team lead")
            if st.form_submit_button("Add agent", type="primary"):
                if not n.strip():
                    st.error("Enter the agent's name.")
                else:
                    try:
                        store.add_agent(n.strip(), t.strip(), tl.strip())
                        refresh()
                        st.toast(f"Added {n.strip()}")
                        st.rerun()
                    except Exception as ex:  # noqa: BLE001
                        st.error(f"Could not add agent: {ex}")

        st.subheader("Current roster")
        if not agents:
            st.caption("No agents yet. Add the first one above.")
        else:
            rdf = pd.DataFrame([{"id": a["id"], "Name": a["name"], "Team": a.get("team") or "",
                                 "Team lead": a.get("team_lead") or "", "Active": bool(a.get("active", True))}
                                for a in sorted(agents, key=lambda a: (not a.get("active", True), a["name"].lower()))])
            edited = st.data_editor(rdf, hide_index=True, width="stretch", disabled=["id"],
                                    column_config={"id": None}, key="roster_editor")
            if st.button("Save roster changes"):
                changed = 0
                try:
                    for _, row in edited.iterrows():
                        orig = agents_by_id[row["id"]]
                        new = {"name": row["Name"].strip(), "team": row["Team"].strip(),
                               "team_lead": row["Team lead"].strip(), "active": bool(row["Active"])}
                        if not new["name"]:
                            continue
                        diff = {k: v for k, v in new.items() if (orig.get(k) or ("" if k != "active" else True)) != v}
                        if diff:
                            store.update_agent(row["id"], diff)
                            changed += 1
                    refresh()
                    st.toast(f"Updated {changed} agent(s)" if changed else "No changes to save")
                    st.rerun()
                except Exception as ex:  # noqa: BLE001
                    st.error(f"Could not update roster: {ex}")
            st.caption("Uncheck Active to deactivate an agent. They keep their score history but drop out of the "
                       "overview and entry lists.")
