"""Fetch and read web pages, and search the web."""


class BrowserTool:
    def __init__(self, researcher):
        self.researcher = researcher

    def fetch_url(self, url, max_chars=8000):
        text = self.researcher.fetch(url)
        n = int(max_chars)
        return text[:n] + ("\n...[truncated]" if len(text) > n else "")

    def web_search(self, query, n=5):
        results = self.researcher.search(query, int(n))
        if not results:
            return "No results."
        return "\n".join(f"{i}. {r['title']}\n   {r['url']}\n   {r['snippet']}"
                         for i, r in enumerate(results, 1))
