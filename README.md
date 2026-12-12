# Cyber Intel Feed
Project for hosting a website that will present the latest cyber intel feed. Works with a RSS feed of well-known Security news sites

## Output

`backend/rss_aggregatory.py` writes two files:

- `frontend/public/latest_cyber_news.json`: posts from the last 7 days (title, link, date, summary, tags), read by the web page.
- `backend/output/latest_article_content.json`: the full article HTML for posts whose feed carries it, keyed by article id. It is kept separate so the web page stays small. The Agentic DaC collector reads it.

Each feed has a 30-second network timeout, so one stalled feed can't block the run.
