import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from geopolitics_agent import Article, cluster_articles, collect_digest, parse_rss, rank_topics


class ParseRssTests(unittest.TestCase):
    def test_parses_rss_article_and_cleans_html(self):
        feed = b"""<?xml version='1.0' encoding='UTF-8'?>
        <rss><channel><item>
          <title>Leaders agree on ceasefire - Example News</title>
          <link>https://news.example/story</link>
          <description><![CDATA[<p>Talks ended <b>today</b>.</p>]]></description>
          <source>Example News</source>
          <pubDate>Sun, 20 Dec 2026 10:00:00 GMT</pubDate>
        </item></channel></rss>"""
        article = parse_rss(feed, "conflict")[0]
        self.assertEqual(article.title, "Leaders agree on ceasefire")
        self.assertEqual(article.summary, "Talks ended today.")
        self.assertEqual(article.source, "Example News")
        self.assertEqual(article.query, "conflict")
        self.assertEqual(article.published.tzinfo, timezone.utc)



class RankingTests(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 20, 12, tzinfo=timezone.utc)

    def article(self, title, source, hours_ago=1, query="conflict"):
        return Article(
            title=title,
            url=f"https://{source.lower().replace(' ', '')}.example/story",
            source=source,
            published=self.now - timedelta(hours=hours_ago),
            summary="",
            query=query,
        )

    def test_clusters_similar_headlines_from_distinct_sources(self):
        articles = [
            self.article("Country Alpha and Country Beta agree ceasefire after border fighting", "Source One"),
            self.article("Country Alpha, Country Beta reach ceasefire deal after border clashes", "Source Two", query="diplomacy"),
        ]
        clusters = cluster_articles(articles)
        self.assertEqual(len(clusters), 1)
        self.assertEqual(len(clusters[0]), 2)

    def test_ranks_multi_source_coverage_and_filters_old_articles(self):
        articles = [
            self.article("Country Alpha and Country Beta sign ceasefire agreement", "Source One"),
            self.article("Country Alpha, Country Beta agree to ceasefire deal", "Source Two", query="diplomacy"),
            self.article("Parliament approves new government after election", "Source Three", hours_ago=30),
        ]
        topics = rank_topics(articles, hours=24, now=self.now)
        self.assertEqual(len(topics), 1)
        self.assertEqual(len(topics[0].sources), 2)

    @patch("geopolitics_agent.fetch_feed")
    def test_digest_returns_at_most_five_topics(self, fetch_feed):
        titles = [
            "Border ceasefire signed between Aster and Belin",
            "Parliament election reshapes Cyrene government",
            "New sanctions target Doria energy exports",
            "Maritime security talks open near Eland",
            "Trade tariffs threaten Faron supply corridor",
            "Regional alliance forms after Garan summit",
        ]
        now = datetime.now(timezone.utc)
        fetch_feed.return_value = [
            Article(
                title=title,
                url=f"https://outlet{index}.example/story",
                source=f"Outlet {index}",
                published=now - timedelta(hours=1),
                summary="A short source description.",
                query="test",
            )
            for index, title in enumerate(titles)
        ]
        output, errors = collect_digest(use_llm=False)
        self.assertEqual(len(output), 5)
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()