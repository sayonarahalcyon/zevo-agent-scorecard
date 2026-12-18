# ZEVO Agent Scorecard (Streamlit)

Monthly CS agent scorecards using the Zevo Customer Support Scorecard weights: QA 60%, CSAT 25%, Ticket Handling Time 5%, Schedule Adherence 5%, Slack House Rules Adherence 5%. Passing score is 80%. Each quarter rolls up the scored months.

## Where the numbers come from

- **QA** comes from the ZEVO QA app automatically: the average total score of the agent's non-test QA audits in that month. This is the same "Avg Score" the QA app's My Dashboard shows for a monthly period. AUTO FAIL audits count at their stored score, as they do in the QA app. A manager can override QA for a month in Enter scores.
- **CSAT, Ticket Handling Time, Schedule Adherence, Slack House Rules** are entered monthly by the manager.
- The overall score appears once all five ratings are in. Until then the month shows as Incomplete.

The app only reads the QA app. It never writes to it.

## Who sees what

| Sign-in | How | Sees |
|---|---|---|
| Agent | Name + QA app My Dashboard password | Only their own scorecard |
| Team lead | Name + QA app Team Lead Dashboard password | Their own agents (QA app team assignment, or Team lead on the scorecard roster), read-only |
| Manager | EDITOR_PASSWORD | Everyone, plus Enter scores and Roster |
| Manager (view only) | VIEWER_PASSWORD (optional) | Everyone, read-only |

Agent and team lead passwords are managed in the QA app (QA Log > Manage agents / Manage team leads). Five wrong passwords lock sign-in for 60 seconds.

## Linking agents to the QA app

Each roster agent is linked to a QA app account by `qa_agent_id`, or by matching name when that's empty. The Roster tab shows each agent's linked QA account. If an agent's older audits were logged under a different name, add it under **Old QA names** (comma-separated) so those audits count too.

## Setup

1. **Supabase (scorecard):** run `schema.sql` in a new project's SQL Editor. Existing install: run `sql/2026_12_18_link_qa_app.sql`.
2. **Streamlit Community Cloud:** create an app from this repo, main file `app.py`, and set these Secrets:

   ```toml
   SUPABASE_URL = "https://YOUR-SCORECARD-REF.supabase.co"
   SUPABASE_KEY = "SCORECARD-SERVICE-ROLE-KEY"
   EDITOR_PASSWORD = "manager-password"
   VIEWER_PASSWORD = "optional-view-only-password"
   QA_SUPABASE_URL = "https://YOUR-QA-REF.supabase.co"
   QA_SUPABASE_KEY = "QA-APP-KEY"
   ```

Without the QA settings, QA is entered by hand and only manager sign-in works.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Without Supabase secrets the app uses a local `scorecard.db` SQLite file and offers a local editor mode.

To change weights or the passing score, edit `METRICS` and `PASSING` at the top of `app.py`. Saved entries keep the weights they were scored with.
