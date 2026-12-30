#!/usr/bin/env python3
"""Update daily video password and subscription-node summaries."""

from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timezone
import html
from pathlib import Path
import re
import sys
import xml.etree.ElementTree as ET
from urllib.parse import urljoin, urlparse

import requests
from bs4 import BeautifulSoup
from youtube_transcript_api import YouTubeTranscriptApi


RSS_URL = (
    "https://www.youtube.com/feeds/videos.xml?"
    "channel_id=UC_izke9uDKVYW3B5anp8TCg"
)
HOME_URL = "https://www.yudou99.com/"
LANGUAGES = ["zh-Hans", "zh-Hant", "zh-CN", "zh-TW", "zh", "en"]
PASSWORD_KEYWORDS = re.compile(
    r"解密密码|解密密碼|解压密码|解壓密碼|密码|密碼|口令|提取码|提取碼|"
    r"(?<![a-z])(?:code|password)(?![a-z])",
    re.IGNORECASE,
)
CHINESE_DIGITS = str.maketrans(
    {
        "零": "0",
        "〇": "0",
        "洞": "0",
        "一": "1",
        "幺": "1",
        "妖": "1",
        "二": "2",
        "两": "2",
        "兩": "2",
        "三": "3",
        "四": "4",
        "五": "5",
        "六": "6",
        "七": "7",
        "拐": "7",
        "八": "8",
        "九": "9",
    }
)
IGNORED_PASSWORDS = {"1080", "2024", "2025", "2026", "2027", "2028", "4000"}
USER_AGENT = "daily-nodes-workflow/1.0"
TIMEOUT = 30


def fetch_latest_video(session: requests.Session) -> dict[str, str]:
    try:
        response = session.get(RSS_URL, timeout=TIMEOUT)
        response.raise_for_status()
        feed = ET.fromstring(response.content)
        entry = next(
            (
                element
                for element in feed.iter()
                if element.tag.rsplit("}", 1)[-1] == "entry"
            ),
            None,
        )
        if entry is None:
            return {}

        children = {element.tag.rsplit("}", 1)[-1]: element for element in entry}
        video_id_element = children.get("videoId")
        title_element = children.get("title")
        link_element = children.get("link")
        video_id = (
            video_id_element.text.strip()
            if video_id_element is not None and video_id_element.text
            else ""
        )
        if not video_id:
            return {}

        return {
            "id": video_id,
            "title": (
                title_element.text.strip()
                if title_element is not None and title_element.text
                else ""
            ),
            "url": (
                link_element.get("href", "")
                if link_element is not None
                else f"https://www.youtube.com/watch?v={video_id}"
            ),
        }
    except Exception as exc:
        print(f"Warning: YouTube RSS unavailable ({exc})", file=sys.stderr)
        return {}


def get_transcript_text(video_id: str) -> str:
    try:
        transcript_api = YouTubeTranscriptApi()
        if callable(getattr(transcript_api, "fetch", None)):
            transcript = transcript_api.fetch(video_id, languages=LANGUAGES)
        else:
            transcript = YouTubeTranscriptApi.get_transcript(
                video_id, languages=LANGUAGES
            )

        snippets = getattr(transcript, "snippets", transcript)
        text_parts = []
        for snippet in snippets:
            if isinstance(snippet, dict):
                text = snippet.get("text", "")
            else:
                text = getattr(snippet, "text", "")
            if text:
                text_parts.append(str(text))
        return " ".join(text_parts)
    except Exception as exc:
        print(f"Warning: YouTube transcript unavailable ({exc})", file=sys.stderr)
        return ""


def normalize_password_text(text: str) -> str:
    translated = text.translate(CHINESE_DIGITS)
    return re.sub(r"(?<=\d)[\s\-‐‑‒–—―−－]+(?=\d)", "", translated)


def find_password_candidates(text: str) -> list[tuple[str, int]]:
    normalized = normalize_password_text(text)
    keyword_matches = list(PASSWORD_KEYWORDS.finditer(normalized))
    found: dict[tuple[int, int], str] = {}

    for index, keyword in enumerate(keyword_matches):
        end = min(keyword.end() + 50, len(normalized))
        if index + 1 < len(keyword_matches):
            end = min(end, keyword_matches[index + 1].start())
        nearby_text = normalized[keyword.end() : end]
        for match in re.finditer(r"(?<!\d)\d{4}(?!\d)", nearby_text):
            password = match.group()
            if password not in IGNORED_PASSWORDS:
                span = (keyword.end() + match.start(), keyword.end() + match.end())
                found[span] = password

    occurrences = sorted(found.items())
    counts = Counter(password for _, password in occurrences)
    last_seen = {
        password: max(start for (start, _), value in occurrences if value == password)
        for password in counts
    }
    return sorted(
        counts.items(),
        key=lambda item: (-item[1], -last_seen[item[0]]),
    )


def clean_url(value: str, base_url: str) -> str:
    candidate = html.unescape(value.strip()).rstrip(".,);]")
    return urljoin(base_url, candidate)


def subscription_urls(
    article_html: bytes, article_url: str
) -> tuple[list[str], list[str]]:
    soup = BeautifulSoup(article_html, "html.parser")
    candidates = [anchor.get("href", "") for anchor in soup.find_all("a", href=True)]
    page_text = html.unescape(article_html.decode("utf-8", errors="replace"))
    candidates.extend(
        re.findall(r"https?://[^\s\"'<>]+", page_text)
    )

    txt_urls = []
    clash_urls = []
    seen_txt = set()
    seen_clash = set()
    for raw_url in candidates:
        url = clean_url(raw_url, article_url)
        parsed = urlparse(url)
        suffix = Path(parsed.path).suffix.lower()
        if suffix == ".txt" and Path(parsed.path).name.lower() != "robots.txt":
            if url not in seen_txt:
                seen_txt.add(url)
                txt_urls.append(url)
        elif suffix in {".yaml", ".yml"} and url not in seen_clash:
            seen_clash.add(url)
            clash_urls.append(url)
    return txt_urls, clash_urls


def find_newest_article(session: requests.Session) -> tuple[str, str]:
    response = session.get(HOME_URL, timeout=TIMEOUT)
    response.raise_for_status()
    soup = BeautifulSoup(response.content, "html.parser")

    for anchor in soup.find_all("a", href=True):
        url = clean_url(anchor["href"], HOME_URL)
        parsed = urlparse(url)
        title = anchor.get_text(" ", strip=True) or anchor.get("title", "").strip()
        if (
            parsed.hostname
            and parsed.hostname.lower().removeprefix("www.") == "yudou99.com"
            and re.fullmatch(r"/\d+\.html", parsed.path)
            and "免费精选节点" in title
        ):
            return title, url
    raise RuntimeError("No matching 免费精选节点 article was found on the homepage")


def write_summary(
    *,
    video_title: str,
    video_url: str,
    password_candidates: list[tuple[str, int]],
    article_title: str,
    article_url: str,
    txt_urls: list[str],
    clash_urls: list[str],
) -> None:
    password = password_candidates[0][0] if password_candidates else "未找到"
    candidate_lines = (
        "\n".join(f"- {value} (出现 {count} 次)" for value, count in password_candidates)
        if password_candidates
        else "- 未找到候选密码"
    )
    txt_lines = "\n".join(f"- {url}" for url in txt_urls) or "- 未找到"
    clash_lines = "\n".join(f"- {url}" for url in clash_urls) or "- 未找到"
    timestamp = datetime.now(timezone.utc).isoformat(timespec="seconds")
    summary = (
        f"更新时间（UTC）: {timestamp}\n"
        f"视频标题: {video_title or '未找到'}\n"
        f"视频链接: {video_url or '未找到'}\n"
        f"提取的四位密码: {password}\n"
        f"密码候选:\n{candidate_lines}\n"
        f"文章标题: {article_title or '未找到'}\n"
        f"文章链接: {article_url or '未找到'}\n"
        f"V2Ray 订阅链接:\n{txt_lines}\n"
        f"Clash Meta 订阅链接:\n{clash_lines}\n"
    )
    Path("yudou_latest.txt").write_text(summary, encoding="utf-8")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--video-id", help="use a specific YouTube video ID")
    parser.add_argument(
        "--skip-whisper",
        action="store_true",
        help="skip Whisper transcription (transcripts use youtube-transcript-api)",
    )
    args = parser.parse_args()

    session = requests.Session()
    session.headers.update({"User-Agent": USER_AGENT})
    video = fetch_latest_video(session)

    video_id = args.video_id or video.get("id", "")
    video_title = video.get("title", "")
    video_url = video.get("url", "")
    if args.video_id:
        video_url = f"https://www.youtube.com/watch?v={args.video_id}"
        if video.get("id") == args.video_id:
            video_title = video.get("title", "")

    candidates: list[tuple[str, int]] = []
    if video_id:
        candidates = find_password_candidates(get_transcript_text(video_id))
    elif not args.video_id:
        print(
            "Warning: no video ID available; skipping transcript lookup",
            file=sys.stderr,
        )

    article_title, article_url = find_newest_article(session)
    article_response = session.get(article_url, timeout=TIMEOUT)
    article_response.raise_for_status()
    txt_urls, clash_urls = subscription_urls(article_response.content, article_url)

    if txt_urls:
        subscription_response = session.get(txt_urls[0], timeout=TIMEOUT)
        subscription_response.raise_for_status()
        if subscription_response.text.strip():
            Path("latest_nodes.txt").write_text(
                subscription_response.text, encoding="utf-8"
            )

    write_summary(
        video_title=video_title,
        video_url=video_url,
        password_candidates=candidates,
        article_title=article_title,
        article_url=article_url,
        txt_urls=txt_urls,
        clash_urls=clash_urls,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
