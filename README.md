# ZEVO Agent Scorecard (Streamlit)

Monthly CS agent scorecards using the Zevo Customer Support Scorecard weights: QA 60%, CSAT 25%, Ticket Handling Time 5%, Schedule Adherence 5%, Slack House Rules Adherence 5%. Passing score is 80%.

Viewers enter the viewer password to see the Team overview and Agent scorecard tabs. Kristine signs in with the editor password (on the login screen or in the sidebar) to unlock the Enter scores and Roster tabs.

## 1. Set up Supabase

1. Create a project at supabase.com (free tier is enough).
2. Open SQL Editor, paste the contents of `schema.sql`, and run it. This creates the `agents` and `scores` tables, locks them with row level security, and adds Aga to the roster.
3. Go to Project Settings > API and copy the Project URL and the `service_role` key.

## 2. Deploy on Streamlit Community Cloud

1. Push this folder to a GitHub repo (public is fine; secrets never go in the repo). `.gitignore` keeps secrets out of it.
2. At share.streamlit.io, click Create app, pick the repo, and set the main file to `app.py`.
3. Under Advanced settings > Secrets, paste:

   ```toml
   SUPABASE_URL = "https://YOUR-PROJECT-REF.supabase.co"
   SUPABASE_KEY = "YOUR-SERVICE-ROLE-KEY"
   EDITOR_PASSWORD = "choose-a-strong-password"
   VIEWER_PASSWORD = "password-for-team-leads"
   ```
4. Deploy. Send Kristine the app link and the editor password separately.

Leave VIEWER_PASSWORD out to let anyone with the link view scores.

## Run locally

```bash
pip install -r requirements.txt
streamlit run app.py
```

Without Supabase secrets, the app falls back to a local `scorecard.db` SQLite file and shows a "Local editor mode" toggle, which is handy for testing.

## How scores are calculated

Overall score = sum of (weight x rating) across the five categories. The quarter rollup averages whichever months in that quarter have been scored. Each saved entry stores the weights used at the time, so if weights change later, past scores keep their original math.

To change weights or the passing score, edit `METRICS` and `PASSING` at the top of `app.py`.
