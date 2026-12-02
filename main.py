
import requests
import re
import json
import html
import os
import time
import hashlib
from datetime import datetime, timezone
from email.utils import format_datetime
from urllib.parse import urljoin, urlparse, parse_qs, urlencode, urlunparse
from bs4 import BeautifulSoup
from xml.etree.ElementTree import Element, SubElement, ElementTree

BASE_URL = "https://www.tokyo-np.co.jp"
CATEGORY_URL = BASE_URL + "/n/world"
OUTPUT_FILE = "feed.xml"
MAX_ITEMS = 100
MAX_PAGES = 6

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/132.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja,en-US;q=0.9,en;q=0.8",
}


def get_soup(url):
    response = requests.get(
        url, headers=HEADERS, timeout=30
    )
    response.raise_for_status()
    response.encoding = response.apparent_encoding or "utf-8"
    return BeautifulSoup(response.text, "html.parser")


def clean_text(value):
    if not value:
        return ""
    value = html.unescape(str(value))
    value = re.sub(r"<[^>]+>", " ", value)
    value = re.sub(r"\s+", " ", value)
    return value.strip()


def normalize_url(url):
    url = urljoin(BASE_URL, url)
    parsed = urlparse(url)

    if parsed.netloc not in (
        "www.tokyo-np.co.jp",
        "tokyo-np.co.jp",
    ):
        return ""

    return urlunparse((
        "https", "www.tokyo-np.co.jp",
        parsed.path, "", "", ""
    ))


def is_article_url(url):
    path = urlparse(url).path
    return (
        path.startswith("/article/")
        or path.startswith("/n/")
        and path != "/n/world"
        and path != "/n"
    )


def collect_links(soup):
    links = []

    # 优先从新闻列表区域提取
    containers = soup.select(
        "main, #main, .main, .list, "
        ".news-list, .article-list, .content"
    )

    search_areas = containers if containers else [soup]

    for area in search_areas:
        for a in area.select("a[href]"):
            href = normalize_url(a.get("href", ""))

            if href and is_article_url(href):
                links.append(href)

    # 兼容页面使用的其他链接属性
    for tag in soup.select("[data-href], [data-url]"):
        raw = tag.get("data-href") or tag.get("data-url")
        href = normalize_url(raw)

        if href and is_article_url(href):
            links.append(href)

    return list(dict.fromkeys(links))


def collect_news_links():
    all_links = []

    for page in range(1, MAX_PAGES + 1):
        print(f"读取国际新闻栏目第 {page} 页...")

        url = CATEGORY_URL

        if page > 1:
            url += "?page=" + str(page)

        try:
            soup = get_soup(url)
            links = collect_links(soup)

            print(f"本页找到 {len(links)} 篇新闻链接")

            if not links:
                break

            old_count = len(all_links)
            all_links.extend(links)
            all_links = list(dict.fromkeys(all_links))

            if len(all_links) == old_count:
                break

            time.sleep(1)

        except Exception as e:
            print(f"栏目页面读取失败：{e}")
            if page == 1:
                raise

    print(f"累计找到新闻链接：{len(all_links)}")
    return all_links[:MAX_ITEMS]


def extract_jsonld(soup):
    results = []

    for script in soup.select(
        'script[type="application/ld+json"]'
    ):
        try:
            data = json.loads(script.string or script.get_text())

            def walk(obj):
                if isinstance(obj, dict):
                    results.append(obj)
                    for value in obj.values():
                        walk(value)
                elif isinstance(obj, list):
                    for value in obj:
                        walk(value)

            walk(data)

        except Exception:
            continue

    return results


def get_meta(soup, names):
    for name in names:
        tag = (
            soup.find("meta", attrs={"property": name})
            or soup.find("meta", attrs={"name": name})
        )

        if tag and tag.get("content"):
            value = clean_text(tag["content"])
            if value:
                return value

    return ""


def get_article_body(soup):
    selectors = [
        "article",
        ".article-body",
        ".article__body",
        ".articleDetail",
        ".article-detail",
        ".article-content",
        ".news-article",
        "#article-body",
        ".body",
        "main",
    ]

    for selector in selectors:
        node = soup.select_one(selector)

        if not node:
            continue

        paragraphs = []

        for p in node.select("p"):
            text = clean_text(p.get_text(" ", strip=True))

            if len(text) >= 20:
                paragraphs.append(text)

        if paragraphs:
            return paragraphs

    return []


def make_overview(paragraphs):
    # 从正文不同位置选取内容，形成全文概览，
    # 避免只复制正文第一句话。
    if not paragraphs:
        return ""

    usable = [
        p for p in paragraphs
        if len(p) >= 25
    ]

    if not usable:
        return ""

    if len(usable) <= 3:
        selected = usable
    else:
        indexes = sorted(set([
            0,
            len(usable) // 3,
            (len(usable) * 2) // 3,
            len(usable) - 1,
        ]))
        selected = [usable[i] for i in indexes]

    result = " ".join(selected)
    return result[:650]


def extract_article(url):
    try:
        soup = get_soup(url)

        title = (
            get_meta(soup, ["og:title", "twitter:title"])
            or clean_text(
                soup.find("h1").get_text(" ", strip=True)
                if soup.find("h1") else ""
            )
            or clean_text(
                soup.title.get_text(" ", strip=True)
                if soup.title else ""
            )
        )

        if not title:
            print("跳过无标题文章：" + url)
            return None

        # 优先使用网页自身摘要
        summary = get_meta(soup, [
            "og:description",
            "description",
            "twitter:description",
        ])

        date_text = (
            get_meta(soup, [
                "article:published_time",
                "date",
                "pubdate",
            ])
        )

        jsonld = extract_jsonld(soup)

        for item in jsonld:
            if not summary and item.get("description"):
                summary = clean_text(item["description"])

            if not date_text:
                date_text = (
                    item.get("datePublished")
                    or item.get("dateCreated")
                    or ""
                )

        paragraphs = get_article_body(soup)

        # 原生摘要不存在时，再从正文生成概览
        if not summary or len(summary) < 25:
            summary = make_overview(paragraphs)

        if not summary:
            summary = title

        # 日期转换
        published = datetime.now(timezone.utc)

        if date_text:
            try:
                date_text = date_text.replace("Z", "+00:00")
                published = datetime.fromisoformat(date_text)

                if published.tzinfo is None:
                    published = published.replace(
                        tzinfo=timezone.utc
                    )

                published = published.astimezone(timezone.utc)
            except Exception:
                pass

        return {
            "title": title,
            "link": url,
            "description": summary,
            "published": published,
        }

    except Exception as e:
        print(f"文章读取失败：{url}，原因：{e}")
        return None


def generate_rss(items):
    rss = Element("rss", version="2.0")
    channel = SubElement(rss, "channel")

    SubElement(channel, "title").text = (
        "東京新聞 - 国際・世界ニュース"
    )
    SubElement(channel, "link").text = CATEGORY_URL
    SubElement(channel, "description").text = (
        "東京新聞 TOKYO Web 国际新闻栏目"
    )
    SubElement(channel, "language").text = "ja"
    SubElement(channel, "lastBuildDate").text = (
        format_datetime(datetime.now(timezone.utc))
    )

    SubElement(channel, "generator").text = (
        "Tokyo Shimbun World RSS Generator"
    )

    for news in items:
        item = SubElement(channel, "item")

        SubElement(item, "title").text = news["title"]
        SubElement(item, "link").text = news["link"]

        guid = SubElement(item, "guid", isPermaLink="true")
        guid.text = news["link"]

        SubElement(item, "description").text = (
            news["description"]
        )

        SubElement(item, "pubDate").text = (
            format_datetime(news["published"])
        )

    ElementTree(rss).write(
        OUTPUT_FILE,
        encoding="utf-8",
        xml_declaration=True,
    )

    print(f"RSS生成成功，共 {len(items)} 条新闻")
    print(f"输出文件：{OUTPUT_FILE}")


def main():
    print("=" * 55)
    print("开始生成东京新闻国际 RSS")
    print("=" * 55)

    links = collect_news_links()

    if not links:
        raise RuntimeError(
            "没有找到国际新闻文章链接，请检查栏目页面结构"
        )

    news_items = []

    for index, url in enumerate(links, 1):
        print(f"读取文章 {index}/{len(links)}：{url}")

        item = extract_article(url)

        if item:
            news_items.append(item)

        time.sleep(0.5)

    if not news_items:
        raise RuntimeError("文章全部读取失败，停止生成空 RSS")

    news_items.sort(
        key=lambda x: x["published"],
        reverse=True
    )

    generate_rss(news_items[:MAX_ITEMS])


if __name__ == "__main__":
    main()
