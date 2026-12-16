# GitSphere

Agentic AI that tracks students' coding activity on LeetCode, CodeChef, Codeforces, HackerRank and GitHub.

Live site: https://tsrinu531.github.io/gitsphere/

| File | Purpose |
|---|---|
| index.html | The GitSphere web page (dashboard, AI insights, chat agent) |
| data/*.xlsx | The skill-set sheet. Upload a newer one here to update the student list |
| data/students.json | Students and their profile usernames, built from the sheet by the collector |
| data/platforms.json | Profile statistics, written every night by the collector |
| collector/collect.py | The collector: fetches public profile data from all five platforms |
| .github/workflows/collect.yml | Runs the collector every day at 02:00 IST, or on demand (Actions tab > Run workflow) |
| students.csv | The older GitHub-only class list (used by "My CSV" mode) |

To refresh now: Actions tab > "GitSphere nightly collector" > Run workflow.
