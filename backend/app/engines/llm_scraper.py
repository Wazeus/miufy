from __future__ import annotations

import html
import json
import logging
import re
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlparse

import httpx

from app.engines.scraper.base import ScrapedCandidate, SearchQuery
from app.engines.scraper.registry import ScraperEngine
from app.engines.tag_engine import TrackMetadata, format_artists
from app.services.settings_service import RuntimeSettings

logger = logging.getLogger(__name__)

_THINK_RE = re.compile(r"<think>[\s\S]*?</think>", re.IGNORECASE)
_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)\s*```", re.IGNORECASE)
_YEAR_RE = re.compile(r"\b((?:19|20)\d{2})\b")
_ARTIST_SPLIT_RE = re.compile(r"\s*(?:/|、|;|；)\s*")
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_KANA_RE = re.compile(r"[\u3040-\u30ff]")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]")
_ASCII_WORD_RE = re.compile(r"[A-Za-z]{2,}")

_USER_AGENT = "Miufy/0.1 (+https://github.com/miufy/miufy)"
_MAX_AGENT_ROUNDS = 4
_MAX_TOOL_CALLS = 8

_AGENT_TOOLS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_music_sources",
            "description": (
                "按清洗/翻译后的歌名、歌手或专辑名检索网易云/QQ/酷狗/iTunes/MusicBrainz 音乐数据库。"
                "会返回带全局 index 的候选列表（含封面、时长、专辑、年份、置信分）。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "title": {"type": "string", "description": "清洗或翻译后的歌曲标题"},
                    "artist": {"type": "string", "description": "歌手名（可选）"},
                    "album": {"type": "string", "description": "专辑名（可选）"},
                },
                "required": ["title"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "web_search",
            "description": (
                "搜索网页或百科资料（维基百科中/英/日 + 百度百科，或用户配置的 Tavily/Bocha/Serper/SearXNG）。"
                "适合查证冷门歌曲、影视动漫 OST、发行日期、原唱歌手和专辑归属。"
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "搜索关键词"},
                    "lang": {
                        "type": "string",
                        "enum": ["auto", "zh", "en", "ja"],
                        "description": "优先检索语言（默认 auto）",
                    },
                },
                "required": ["query"],
            },
        },
    },
]

_SYSTEM_PROMPT = """你是一位精通华语、日语/ACG、韩语及欧美曲库的专业音乐元数据整理专家。
请根据用户提供的音频文件路径、现有标签、时长以及已检索到的在线候选列表，判断最准确的歌曲元数据。

工作方式：
- 当本地标签信息不足、文件名含混、含日韩/外语别名，或已有候选置信度偏低时，请主动调用工具查证：
  1. `search_music_sources`：用清洗/翻译/原名后的关键词检索在线音乐源，返回带全局 `index` 的真实候选。
  2. `web_search`：检索维基百科/百科/网页资料，交叉核对歌曲的原唱、所属专辑/OST 与发行日期。
- 完成查证后，只返回一个 JSON 对象，不要包含额外解释文字或 Markdown。

严格遵守以下规则：
1. 不要编造不确定或不存在的信息；无法确定的字段请留空字符串 ""。
2. 多位歌手请统一使用 "; " 分隔（例如 "周杰伦; 费玉清"）。
3. 如果初始 `existing_candidates` 或 `search_music_sources` 返回的候选中已有准确匹配，请在 `matched_candidate_index` 填入对应的全局整数 `index`，并可修正其不规范字段；否则填 `null`。

JSON 字段规范：
{
  "matched_candidate_index": 0 或 null,
  "title": "规范歌曲名",
  "artist": "歌手（多歌手用 ' / ' 分隔）",
  "album": "专辑名",
  "album_artist": "专辑艺术家（通常为主唱）",
  "year": "4位发行年份，如 2007",
  "date": "发行日期 YYYY-MM-DD 或 YYYY",
  "track_number": "音轨号数字字符串",
  "disc_number": "碟号数字字符串",
  "genre": "流派",
  "confidence": 0到100的整数置信度,
  "reasoning": "1-2句简洁中文说明你的查证与判断依据"
}"""


def normalize_chat_url(base_url: str) -> str:
    """Validate HTTP/HTTPS scheme and normalize an OpenAI-compatible chat completions endpoint."""
    raw = (base_url or "").strip()
    if not raw:
        raise ValueError("请填写大模型 API Base URL")
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError("Base URL 必须以 http:// 或 https:// 开头")
    cleaned = raw.rstrip("/")
    if cleaned.endswith("/chat/completions"):
        return cleaned
    return f"{cleaned}/chat/completions"


def _validate_http_url(url: str, label: str = "URL") -> str:
    raw = (url or "").strip()
    parsed = urlparse(raw)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise ValueError(f"{label} 必须以 http:// 或 https:// 开头")
    return raw.rstrip("/")


def _clean_snippet(raw: str, max_len: int = 400) -> str:
    txt = html.unescape(_HTML_TAG_RE.sub("", raw or ""))
    txt = re.sub(r"\s+", " ", txt).strip()
    return txt[:max_len]


def extract_json_object(text: str) -> dict[str, Any]:
    """Extract and parse the first JSON object from an LLM response."""
    cleaned = _THINK_RE.sub("", text or "").strip()
    if not cleaned:
        raise ValueError("大模型返回内容为空")

    for m in _FENCE_RE.finditer(cleaned):
        candidate = m.group(1).strip()
        try:
            obj = json.loads(candidate)
            if isinstance(obj, dict):
                return obj
        except json.JSONDecodeError:
            continue

    try:
        obj = json.loads(cleaned)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass

    start = cleaned.find("{")
    while start != -1:
        depth = 0
        in_str = False
        esc = False
        for i in range(start, len(cleaned)):
            ch = cleaned[i]
            if in_str:
                if esc:
                    esc = False
                elif ch == "\\":
                    esc = True
                elif ch == '"':
                    in_str = False
                continue
            if ch == '"':
                in_str = True
            elif ch == "{":
                depth += 1
            elif ch == "}":
                depth -= 1
                if depth == 0:
                    snippet = cleaned[start : i + 1]
                    try:
                        obj = json.loads(snippet)
                        if isinstance(obj, dict):
                            return obj
                    except json.JSONDecodeError:
                        break
        start = cleaned.find("{", start + 1)

    raise ValueError("大模型返回内容不是有效的 JSON 结构")


def _extract_year(date_str: str, year_str: str) -> str:
    for s in (year_str, date_str):
        m = _YEAR_RE.search(s or "")
        if m:
            return m.group(1)
    return ""


def _normalize_artists(artist_raw: str) -> tuple[str, list[str]]:
    val = (artist_raw or "").strip()
    if not val:
        return "", []
    parts = [p.strip() for p in _ARTIST_SPLIT_RE.split(val) if p.strip()]
    if not parts:
        return val, [val]
    return format_artists(parts), parts


def _choose_wiki_langs(query: str, lang: str) -> list[str]:
    if lang in ("zh", "en", "ja"):
        return [lang]
    if _KANA_RE.search(query):
        return ["ja", "zh"]
    if _CJK_RE.search(query):
        return ["zh", "en"] if _ASCII_WORD_RE.search(query) else ["zh"]
    return ["en", "zh"]


async def web_search(
    query: str,
    settings: RuntimeSettings,
    lang: str = "auto",
    max_results: int = 5,
) -> list[dict[str, str]]:
    """Query configured web search API (or built-in zero-key Wikipedia + Baidu Baike APIs)."""
    q = (query or "").strip()
    if not q:
        return []
    provider = (settings.llm_web_search_provider or "builtin").strip().lower()
    api_key = (settings.llm_web_search_api_key or "").strip()
    search_url = (settings.llm_web_search_url or "").strip()
    proxy = (settings.llm_proxy or settings.global_proxy or "").strip() or None
    timeout = httpx.Timeout(min(15.0, float(settings.llm_timeout_sec or 15.0)))
    headers = {"User-Agent": _USER_AGENT}

    # Paid / self-hosted full-web providers
    if provider == "tavily" and api_key:
        async with httpx.AsyncClient(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
            resp = await client.post(
                "https://api.tavily.com/search",
                headers=headers,
                json={"api_key": api_key, "query": q, "max_results": max_results, "search_depth": "basic"},
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            {
                "title": _clean_snippet(str(it.get("title") or ""), 120),
                "snippet": _clean_snippet(str(it.get("content") or ""), 400),
                "url": str(it.get("url") or ""),
                "source": "tavily",
            }
            for it in (data.get("results") or [])[:max_results]
        ]

    if provider == "bocha" and api_key:
        async with httpx.AsyncClient(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
            resp = await client.post(
                "https://api.bochaai.com/v1/web-search",
                headers={**headers, "Authorization": f"Bearer {api_key}"},
                json={"query": q, "summary": True, "count": max_results},
            )
            resp.raise_for_status()
            data = resp.json()
        pages = ((data.get("data") or {}).get("webPages") or {}).get("value") or []
        return [
            {
                "title": _clean_snippet(str(it.get("name") or ""), 120),
                "snippet": _clean_snippet(str(it.get("summary") or it.get("snippet") or ""), 400),
                "url": str(it.get("url") or ""),
                "source": "bocha",
            }
            for it in pages[:max_results]
        ]

    if provider == "serper" and api_key:
        async with httpx.AsyncClient(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
            resp = await client.post(
                "https://google.serper.dev/search",
                headers={**headers, "X-API-KEY": api_key, "Content-Type": "application/json"},
                json={"q": q, "num": max_results},
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            {
                "title": _clean_snippet(str(it.get("title") or ""), 120),
                "snippet": _clean_snippet(str(it.get("snippet") or ""), 400),
                "url": str(it.get("link") or ""),
                "source": "serper",
            }
            for it in (data.get("organic") or [])[:max_results]
        ]

    if provider == "searxng" and search_url:
        base = _validate_http_url(search_url, "SearXNG 地址")
        async with httpx.AsyncClient(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
            resp = await client.get(
                f"{base}/search",
                headers=headers,
                params={"q": q, "format": "json"},
            )
            resp.raise_for_status()
            data = resp.json()
        return [
            {
                "title": _clean_snippet(str(it.get("title") or ""), 120),
                "snippet": _clean_snippet(str(it.get("content") or ""), 400),
                "url": str(it.get("url") or ""),
                "source": "searxng",
            }
            for it in (data.get("results") or [])[:max_results]
        ]

    # Built-in zero-key official APIs: Wikipedia (zh/en/ja) + Baidu Baike
    results: list[dict[str, str]] = []
    langs = _choose_wiki_langs(q, lang)
    async with httpx.AsyncClient(timeout=timeout, proxy=proxy, follow_redirects=True) as client:
        for wlang in langs:
            if len(results) >= max_results:
                break
            api_url = f"https://{wlang}.wikipedia.org/w/api.php"
            try:
                resp = await client.get(
                    api_url,
                    headers=headers,
                    params={
                        "action": "query",
                        "list": "search",
                        "srsearch": q,
                        "format": "json",
                        "srlimit": 3,
                        "utf8": 1,
                    },
                )
                if resp.status_code != 200:
                    continue
                hits = ((resp.json().get("query") or {}).get("search")) or []
                for idx, item in enumerate(hits):
                    title = str(item.get("title") or "").strip()
                    pageid = item.get("pageid")
                    snippet = _clean_snippet(str(item.get("snippet") or ""), 300)
                    # Enrich top hit with concise plain-text intro extract
                    if idx == 0 and pageid:
                        try:
                            ext_resp = await client.get(
                                api_url,
                                headers=headers,
                                params={
                                    "action": "query",
                                    "prop": "extracts",
                                    "exintro": 1,
                                    "explaintext": 1,
                                    "exchars": 450,
                                    "pageids": pageid,
                                    "format": "json",
                                },
                            )
                            if ext_resp.status_code == 200:
                                pages = ((ext_resp.json().get("query") or {}).get("pages")) or {}
                                page_obj = pages.get(str(pageid)) or {}
                                intro = _clean_snippet(str(page_obj.get("extract") or ""), 400)
                                if intro:
                                    snippet = intro
                        except Exception:
                            pass
                    if title:
                        results.append(
                            {
                                "title": title,
                                "snippet": snippet,
                                "url": f"https://{wlang}.wikipedia.org/wiki/{quote(title.replace(' ', '_'))}",
                                "source": f"wikipedia-{wlang}",
                            }
                        )
                    if len(results) >= max_results:
                        break
            except Exception as exc:
                logger.warning("Wikipedia (%s) search failed for %r: %s", wlang, q, exc)

        # Baidu Baike lemma card supplement for CJK queries
        if _CJK_RE.search(q) and len(results) < 3:
            core_key = re.sub(r"\s*(?:专辑|歌曲|原声带|OST|歌手|音乐)\s*$", "", q, flags=re.IGNORECASE).strip()
            core_key = core_key.split()[0] if core_key else ""
            if core_key:
                try:
                    b_resp = await client.get(
                        "https://baike.baidu.com/api/openapi/BaikeLemmaCardApi",
                        headers=headers,
                        params={"scope": 103, "format": "json", "appid": 379020, "bk_key": core_key},
                    )
                    if b_resp.status_code == 200:
                        b_data = b_resp.json()
                        abstract = _clean_snippet(str(b_data.get("abstract") or ""), 400)
                        b_title = str(b_data.get("title") or "").strip()
                        b_url = str(b_data.get("url") or "").strip()
                        if abstract and b_title:
                            results.append(
                                {
                                    "title": b_title,
                                    "snippet": abstract,
                                    "url": b_url,
                                    "source": "baidu-baike",
                                }
                            )
                except Exception as exc:
                    logger.warning("Baidu Baike lookup failed for %r: %s", core_key, exc)

    return results[:max_results]


@dataclass
class LlmScrapeResult:
    candidate: ScrapedCandidate
    reasoning: str
    model: str
    elapsed_ms: float
    enriched_online: bool
    tool_trace: list[dict[str, Any]] = field(default_factory=list)


class LlmScraper:
    """Manual, human-in-the-loop OpenAI-compatible LLM metadata scraper with tool calling."""

    def __init__(self, scraper: ScraperEngine) -> None:
        self.scraper = scraper

    async def test_connection(
        self,
        base_url: str,
        api_key: str,
        model: str,
        proxy: str = "",
        timeout_sec: float = 30.0,
    ) -> tuple[bool, str, int]:
        key = (api_key or "").strip()
        mdl = (model or "").strip()
        if not key:
            return False, "请先填写 API Key", 0
        if not mdl:
            return False, "请先填写模型名称", 0
        try:
            chat_url = normalize_chat_url(base_url)
        except ValueError as exc:
            return False, str(exc), 0

        t0 = time.perf_counter()
        headers = {
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": mdl,
            "messages": [{"role": "user", "content": "Reply with OK"}],
            "max_tokens": 16,
            "temperature": 0,
        }
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(timeout_sec),
                proxy=(proxy or "").strip() or None,
                follow_redirects=True,
            ) as client:
                resp = await client.post(chat_url, headers=headers, json=payload)
            latency_ms = int((time.perf_counter() - t0) * 1000)
            if resp.status_code != 200:
                detail = resp.text[:240].replace(key, "***")
                return False, f"HTTP {resp.status_code}: {detail}", latency_ms
            data = resp.json()
            choices = data.get("choices") or []
            if not choices:
                return False, "接口返回缺少 choices 字段", latency_ms
            return True, f"连接成功 ({mdl}, {latency_ms} ms)", latency_ms
        except Exception as exc:
            latency_ms = int((time.perf_counter() - t0) * 1000)
            safe_msg = str(exc).replace(key, "***") if key else str(exc)
            return False, f"连接失败: {safe_msg}", latency_ms

    async def _run_tool_call(
        self,
        name: str,
        raw_args: str,
        candidate_pool: list[ScrapedCandidate],
        seen_keys: set[tuple[str, str]],
        duration_ms: int,
        settings: RuntimeSettings,
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        try:
            args = json.loads(raw_args) if isinstance(raw_args, str) and raw_args.strip() else {}
            if not isinstance(args, dict):
                args = {}
        except json.JSONDecodeError:
            args = {}

        if name == "search_music_sources":
            title = str(args.get("title") or "").strip()
            artist = str(args.get("artist") or "").strip()
            album = str(args.get("album") or "").strip()
            if not (title or artist or album):
                return {"error": "title/artist/album 至少填写一项"}, {
                    "tool": name,
                    "args": args,
                    "result_count": 0,
                    "summary": "参数为空，跳过检索",
                    "sources": [],
                }
            sres = await self.scraper.search(
                SearchQuery(title=title, artist=artist, album=album, duration_ms=duration_ms),
                settings,
                fetch_lyrics=False,
                limit_per_source=4,
            )
            returned: list[dict[str, Any]] = []
            top_score = 0.0
            for c in sres.candidates[:6]:
                key = (c.provider, c.source_id)
                if key in seen_keys:
                    idx = next(
                        (i for i, existing in enumerate(candidate_pool) if (existing.provider, existing.source_id) == key),
                        None,
                    )
                else:
                    idx = len(candidate_pool)
                    candidate_pool.append(c)
                    seen_keys.add(key)
                if idx is None:
                    continue
                top_score = max(top_score, float(c.score or 0.0))
                returned.append(
                    {
                        "index": idx,
                        "provider": c.provider,
                        "title": c.title,
                        "artist": c.artist,
                        "album": c.album,
                        "year": c.year or c.date,
                        "date": c.date,
                        "track_number": c.track_number,
                        "duration_ms": c.duration_ms,
                        "score": round(c.score, 1),
                        "has_cover": bool(c.cover_url),
                    }
                )
            summary = (
                f"检索到 {len(returned)} 条音乐源候选（最高 {top_score:.1f} 分）"
                if returned
                else "未检索到匹配音乐源候选"
            )
            return {"results": returned}, {
                "tool": name,
                "args": {"title": title, "artist": artist, "album": album},
                "result_count": len(returned),
                "summary": summary,
                "sources": [],
            }

        if name == "web_search":
            query = str(args.get("query") or "").strip()
            lang = str(args.get("lang") or "auto").strip().lower()
            if lang not in ("auto", "zh", "en", "ja"):
                lang = "auto"
            hits = await web_search(query, settings, lang=lang, max_results=5)
            return {"results": hits}, {
                "tool": name,
                "args": {"query": query, "lang": lang},
                "result_count": len(hits),
                "summary": f"找到 {len(hits)} 条网页/百科资料" if hits else "未找到相关网页/百科资料",
                "sources": [
                    {"title": h["title"], "url": h["url"], "source": h["source"]}
                    for h in hits[:4]
                    if h.get("url")
                ],
            }

        return {"error": f"Unknown tool: {name}"}, {
            "tool": name,
            "args": args,
            "result_count": 0,
            "summary": f"未知工具：{name}",
            "sources": [],
        }

    async def scrape_metadata(
        self,
        *,
        file_path: Path,
        rel_path: str,
        current_meta: TrackMetadata,
        duration_ms: int,
        audio_format: str,
        existing_candidates: list[ScrapedCandidate],
        settings: RuntimeSettings,
        user_hint: str = "",
        enrich_online: bool = True,
    ) -> LlmScrapeResult:
        api_key = (settings.llm_api_key or "").strip()
        if not api_key:
            raise ValueError("请先在「系统设置」中填写大模型 API Key")
        model = (settings.llm_model or "").strip()
        if not model:
            raise ValueError("请先在「系统设置」中填写大模型名称")
        chat_url = normalize_chat_url(settings.llm_base_url)
        proxy = (settings.llm_proxy or settings.global_proxy or "").strip() or None

        candidate_pool: list[ScrapedCandidate] = [c for c in existing_candidates if c.provider != "llm"][:6]
        seen_keys: set[tuple[str, str]] = {(c.provider, c.source_id) for c in candidate_pool}
        cand_summaries = [
            {
                "index": idx,
                "provider": c.provider,
                "title": c.title,
                "artist": c.artist,
                "album": c.album,
                "year": c.year or c.date,
                "duration_ms": c.duration_ms,
                "score": round(c.score, 1),
            }
            for idx, c in enumerate(candidate_pool)
        ]

        user_payload: dict[str, Any] = {
            "filename": file_path.name,
            "rel_path": rel_path,
            "format": audio_format,
            "duration_ms": duration_ms,
            "current_tags": {
                "title": current_meta.title,
                "artist": current_meta.artist,
                "album": current_meta.album,
                "album_artist": current_meta.album_artist,
                "year": current_meta.year,
                "date": current_meta.date,
                "track_number": current_meta.track_number,
                "disc_number": current_meta.disc_number,
                "genre": current_meta.genre,
                "comment": current_meta.comment,
            },
            "existing_candidates": cand_summaries,
        }
        if user_hint.strip():
            user_payload["user_hint"] = user_hint.strip()

        t0 = time.perf_counter()
        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": json.dumps(user_payload, ensure_ascii=False)},
        ]
        tool_trace: list[dict[str, Any]] = []
        tools_enabled = bool(settings.llm_enable_tools)
        final_content = ""
        tool_calls_used = 0

        async with httpx.AsyncClient(
            timeout=httpx.Timeout(settings.llm_timeout_sec),
            proxy=proxy,
            follow_redirects=True,
        ) as client:
            for round_idx in range(_MAX_AGENT_ROUNDS):
                req_body: dict[str, Any] = {
                    "model": model,
                    "messages": messages,
                    "temperature": 0.1,
                }
                if tools_enabled:
                    req_body["tools"] = _AGENT_TOOLS
                    req_body["tool_choice"] = "auto"

                resp = await client.post(chat_url, headers=headers, json=req_body)

                # Graceful fallback for models/gateways that do not support tool calling
                if tools_enabled and round_idx == 0 and resp.status_code in (400, 422):
                    logger.warning("LLM endpoint rejected tools (HTTP %s), retrying without tools", resp.status_code)
                    tools_enabled = False
                    req_body.pop("tools", None)
                    req_body.pop("tool_choice", None)
                    resp = await client.post(chat_url, headers=headers, json=req_body)

                if resp.status_code != 200:
                    safe_detail = resp.text[:300].replace(api_key, "***")
                    raise RuntimeError(f"大模型请求失败 (HTTP {resp.status_code}): {safe_detail}")

                body = resp.json()
                choices = body.get("choices") or []
                if not choices:
                    raise RuntimeError("大模型响应缺少 choices 字段")
                msg = choices[0].get("message") or {}
                tool_calls = msg.get("tool_calls") or []

                if tools_enabled and tool_calls and tool_calls_used < _MAX_TOOL_CALLS:
                    messages.append(
                        {
                            "role": "assistant",
                            "content": msg.get("content") or "",
                            "tool_calls": tool_calls,
                        }
                    )
                    for tc in tool_calls:
                        if tool_calls_used >= _MAX_TOOL_CALLS:
                            break
                        tool_calls_used += 1
                        tc_id = str(tc.get("id") or f"call_{tool_calls_used}")
                        fn = tc.get("function") or {}
                        fn_name = str(fn.get("name") or "")
                        fn_args = fn.get("arguments") or "{}"
                        try:
                            result_payload, trace_entry = await self._run_tool_call(
                                fn_name,
                                fn_args if isinstance(fn_args, str) else json.dumps(fn_args, ensure_ascii=False),
                                candidate_pool,
                                seen_keys,
                                duration_ms,
                                settings,
                            )
                        except Exception as exc:
                            result_payload = {"error": str(exc)}
                            trace_entry = {
                                "tool": fn_name,
                                "args": {},
                                "result_count": 0,
                                "summary": f"工具执行异常：{exc}",
                                "sources": [],
                            }
                        tool_trace.append(trace_entry)
                        messages.append(
                            {
                                "role": "tool",
                                "tool_call_id": tc_id,
                                "name": fn_name,
                                "content": json.dumps(result_payload, ensure_ascii=False),
                            }
                        )
                    continue

                final_content = str(msg.get("content") or "")
                break

            # If loop hit max rounds without final text, ask once without tools to summarize
            if not final_content.strip():
                messages.append(
                    {
                        "role": "user",
                        "content": "请汇总以上查证结果，立即仅输出最终 JSON 对象。",
                    }
                )
                resp = await client.post(
                    chat_url,
                    headers=headers,
                    json={"model": model, "messages": messages, "temperature": 0.1},
                )
                if resp.status_code != 200:
                    safe_detail = resp.text[:300].replace(api_key, "***")
                    raise RuntimeError(f"大模型请求失败 (HTTP {resp.status_code}): {safe_detail}")
                choices = (resp.json()).get("choices") or []
                if choices:
                    final_content = str(((choices[0].get("message") or {}).get("content")) or "")

        parsed = extract_json_object(final_content)

        matched_cand: Optional[ScrapedCandidate] = None
        raw_idx = parsed.get("matched_candidate_index")
        if isinstance(raw_idx, int) and 0 <= raw_idx < len(candidate_pool):
            matched_cand = candidate_pool[raw_idx]

        if matched_cand is not None:
            cand = ScrapedCandidate.from_dict(matched_cand.to_dict())
            base_provider = matched_cand.provider
        else:
            cand = ScrapedCandidate(
                provider="llm",
                source_id=f"llm:{model}",
                duration_ms=duration_ms,
            )
            base_provider = ""

        def _str_field(key: str) -> str:
            val = parsed.get(key)
            if val is None:
                return ""
            return str(val).strip()

        title = _str_field("title")
        artist_raw = _str_field("artist")
        album = _str_field("album")
        album_artist = _str_field("album_artist")
        date_val = _str_field("date")
        year_val = _str_field("year")
        track_num = _str_field("track_number")
        disc_num = _str_field("disc_number")
        genre = _str_field("genre")
        reasoning = _str_field("reasoning")

        if title:
            cand.title = title
        if artist_raw:
            norm_artist, artist_list = _normalize_artists(artist_raw)
            cand.artist = norm_artist
            cand.artists = artist_list
        if album:
            cand.album = album
        if album_artist:
            cand.album_artist = album_artist
        elif not cand.album_artist and cand.artists:
            cand.album_artist = cand.artists[0]
        if date_val:
            cand.date = date_val
        year_norm = _extract_year(date_val or cand.date, year_val or cand.year)
        if year_norm:
            cand.year = year_norm
            if not cand.date:
                cand.date = year_norm
        if track_num:
            cand.track_number = track_num
        if disc_num:
            cand.disc_number = disc_num
        if genre:
            cand.genre = genre

        try:
            raw_conf = float(parsed.get("confidence", 75.0))
        except (TypeError, ValueError):
            raw_conf = 75.0
        cand.score = round(max(0.0, min(100.0, raw_conf)), 1)
        cand.provider = "llm"
        cand.llm_reasoning = reasoning
        sources: list[str] = ["llm"]
        if base_provider and base_provider != "llm":
            sources.append(base_provider)
        cand.sources_used = sources

        enriched_online = bool(matched_cand is not None and matched_cand not in existing_candidates[:6])

        # Pull synced lyrics for matched candidate (since tool calls skip lyrics for speed)
        if enrich_online and not cand.lyrics_original and matched_cand is not None:
            try:
                await self.scraper.enrich_lyrics(cand, candidate_pool, settings)
                if cand.lyrics_original:
                    enriched_online = True
            except Exception as exc:
                logger.warning("Lyrics enrichment after LLM tool match failed: %s", exc)

        # Fallback online search if cover or lyrics are still missing
        if enrich_online and (not cand.cover_url or not cand.lyrics_original) and (cand.title or cand.artist):
            try:
                enr = await self.scraper.search(
                    SearchQuery(
                        title=cand.title,
                        artist=cand.artist,
                        album=cand.album,
                        duration_ms=duration_ms,
                    ),
                    settings,
                    fetch_lyrics=True,
                )
                if enr.best is not None and enr.best_score >= 70.0:
                    best = enr.best
                    if not cand.cover_url and best.cover_url:
                        cand.cover_url = best.cover_url
                        cand.cover_resolution = best.cover_resolution
                    if not cand.lyrics_original and best.lyrics_original:
                        cand.lyrics_original = best.lyrics_original
                        cand.lyrics_translation = best.lyrics_translation
                        cand.lyrics_merged = best.lyrics_merged
                    if not cand.date and best.date:
                        cand.date = best.date
                    if not cand.year and best.year:
                        cand.year = best.year
                    if not cand.track_number and best.track_number:
                        cand.track_number = best.track_number
                    if not cand.isrc and best.isrc:
                        cand.isrc = best.isrc
                    if best.provider and best.provider not in cand.sources_used:
                        cand.sources_used.append(best.provider)
                    enriched_online = True
            except Exception as exc:
                logger.warning("Online enrichment after LLM scrape failed: %s", exc)

        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 1)
        return LlmScrapeResult(
            candidate=cand,
            reasoning=reasoning,
            model=model,
            elapsed_ms=elapsed_ms,
            enriched_online=enriched_online,
            tool_trace=tool_trace,
        )
