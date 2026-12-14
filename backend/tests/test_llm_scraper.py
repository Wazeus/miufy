from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import AppConfig
from app.engines.llm_scraper import extract_json_object, normalize_chat_url, web_search
from app.engines.scraper.base import ScrapedCandidate
from app.engines.scraper.registry import ScrapeResult
from app.engines.tag_engine import TrackMetadata
from app.main import create_app
from app.models import OperationLog, ReviewItem, Track
from app.services.settings_service import MASK_PLACEHOLDER, RuntimeSettings
from tests.conftest import make_test_audio


class _FakeResponse:
    def __init__(self, status_code: int, body: dict[str, Any]) -> None:
        self.status_code = status_code
        self._body = body
        self.text = json.dumps(body, ensure_ascii=False)

    def json(self) -> dict[str, Any]:
        return self._body

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}")


def test_extract_json_object_and_url_validation() -> None:
    # URL normalization
    assert normalize_chat_url("https://api.deepseek.com/v1") == "https://api.deepseek.com/v1/chat/completions"
    assert normalize_chat_url("https://api.openai.com/v1/") == "https://api.openai.com/v1/chat/completions"
    assert (
        normalize_chat_url("http://localhost:11434/v1/chat/completions")
        == "http://localhost:11434/v1/chat/completions"
    )
    with pytest.raises(ValueError):
        normalize_chat_url("ftp://example.com/v1")
    with pytest.raises(ValueError):
        normalize_chat_url("")

    # Direct JSON
    assert extract_json_object('{"title": "青花", "confidence": 92}')["title"] == "青花"
    # Markdown fence
    fenced = '好的，分析如下：\n```json\n{"title": "黄昏", "artist": "周传雄"}\n```'
    assert extract_json_object(fenced)["artist"] == "周传雄"
    # DeepSeek-R1 style <think> block
    think = '<think>根据时长与歌手推理...</think>\n{"title": "寂寞沙洲冷", "album": "星空下的传说"}'
    assert extract_json_object(think)["album"] == "星空下的传说"
    # Leading/trailing prose around balanced object
    prose = '结果是 {"title": "冬眠", "year": "2023"} 请确认。'
    assert extract_json_object(prose)["year"] == "2023"
    # Invalid JSON
    with pytest.raises(ValueError):
        extract_json_object("no json here")


def test_settings_llm_secret_masking_and_test_endpoint(tmp_env, monkeypatch) -> None:
    cfg, _music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        assert url == "https://api.deepseek.com/v1/chat/completions"
        assert headers and headers["Authorization"] == "Bearer sk-test-secret-12345"
        assert json and json["model"] == "deepseek-chat"
        return _FakeResponse(200, {"choices": [{"message": {"content": "OK"}}]})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    app = create_app(config=cfg, start_watcher=False)
    with TestClient(app) as client:
        # Save LLM settings
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_base_url"] = "https://api.deepseek.com/v1"
        cur["llm_api_key"] = "sk-test-secret-12345"
        cur["llm_model"] = "deepseek-chat"
        r_save = client.put("/api/settings", json=cur)
        assert r_save.status_code == 200, r_save.text
        assert r_save.json()["llm_api_key"] == MASK_PLACEHOLDER

        # Save again with masked placeholder preserves secret
        saved_body = r_save.json()
        saved_body.pop("watcher_status", None)
        r_save2 = client.put("/api/settings", json=saved_body)
        assert r_save2.status_code == 200
        assert r_save2.json()["llm_api_key"] == MASK_PLACEHOLDER

        # Test connection using masked placeholder (falls back to saved secret)
        r_test = client.post(
            "/api/settings/llm/test",
            json={
                "base_url": "https://api.deepseek.com/v1",
                "api_key": MASK_PLACEHOLDER,
                "model": "deepseek-chat",
            },
        )
        assert r_test.status_code == 200, r_test.text
        assert r_test.json()["ok"] is True
        assert "sk-test-secret-12345" not in r_test.json()["detail"]


def test_review_llm_scrape_and_human_approve(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )
    audio_path = make_test_audio(music / "unknown_01.flac")
    app = create_app(config=cfg, start_watcher=False)

    llm_reply = {
        "matched_candidate_index": 0,
        "title": "青花",
        "artist": "周传雄",
        "album": "蓝色土耳其",
        "album_artist": "周传雄",
        "year": "2007",
        "date": "2007-10-25",
        "track_number": "2",
        "disc_number": "1",
        "genre": "Pop",
        "confidence": 91,
        "reasoning": "文件名模糊，但时长与候选 0 完全一致，判断为周传雄《青花》。",
    }

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": f"```json\n{json_mod.dumps(llm_reply, ensure_ascii=False)}\n```"}}]},
        )

    import json as json_mod

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    with TestClient(app) as client:
        # Configure API key
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_base_url"] = "https://api.openai.com/v1"
        cur["llm_api_key"] = "sk-review-test"
        cur["llm_model"] = "gpt-4o-mini"
        assert client.put("/api/settings", json=cur).status_code == 200

        # Seed Track + ReviewItem directly
        async def _seed():
            app.state.tag_engine.write(audio_path, TrackMetadata(title="unknown_01"), mode="overwrite_all")
            async with app.state.db.session_factory() as sess:
                t = Track(
                    path=str(audio_path.resolve()),
                    rel_path="unknown_01.flac",
                    library_root=str(music.resolve()),
                    format="flac",
                    duration_ms=1500,
                    title="unknown_01",
                    scrape_status="review",
                    created_at=time.time(),
                    updated_at=time.time(),
                )
                sess.add(t)
                await sess.flush()
                low_cand = ScrapedCandidate(
                    provider="netease",
                    source_id="12345",
                    title="青花",
                    artist="周传雄",
                    album="蓝色土耳其",
                    duration_ms=1500,
                    score=58.0,
                    sources_used=["netease"],
                )
                rev = ReviewItem(
                    track_id=t.id,
                    source_path=str(audio_path.resolve()),
                    reason="low_score",
                    best_score=58.0,
                    candidates_json=json.dumps([low_cand.to_dict()], ensure_ascii=False),
                    status="open",
                    created_at=time.time(),
                )
                sess.add(rev)
                await sess.commit()
                return t.id, rev.id

        import asyncio

        _tid, rev_id = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(_seed())

        # Trigger manual LLM scrape
        r_llm = client.post(
            f"/api/reviews/{rev_id}/llm-scrape",
            json={"user_hint": "应该是周传雄的歌", "enrich_online": False},
        )
        assert r_llm.status_code == 200, r_llm.text
        data = r_llm.json()
        cand = data["candidate"]
        assert cand["provider"] == "llm"
        assert cand["title"] == "青花"
        assert cand["score"] == 91.0
        assert "周传雄" in data["reasoning"]

        # Verify review is STILL open and audio file is NOT yet modified!
        reviews_list = client.get("/api/reviews?status=open").json()["items"]
        target_rev = next(r for r in reviews_list if r["id"] == rev_id)
        assert target_rev["status"] == "open"
        assert target_rev["candidates"][0]["provider"] == "llm"
        assert app.state.tag_engine.read(audio_path, False).metadata.title == "unknown_01"

        # Human edits album slightly and explicitly approves
        cand["album"] = "蓝色土耳其（人工审核版）"
        r_app = client.post(
            f"/api/reviews/{rev_id}/approve",
            json={
                "candidate": cand,
                "mode": "overwrite_selected",
                "selected_fields": ["title", "artist", "album", "year"],
                "move_file": True,
            },
        )
        assert r_app.status_code == 200, r_app.text
        new_path = Path(r_app.json()["new_path"])
        assert new_path.is_file()
        meta_after = app.state.tag_engine.read(new_path, False).metadata
        assert meta_after.title == "青花"
        assert meta_after.artist == "周传雄"
        assert meta_after.album == "蓝色土耳其（人工审核版）"

        # Review status is now approved and OperationLog recorded
        assert client.get("/api/reviews?status=approved").json()["total"] == 1
        assert client.get("/api/history").json()["total"] >= 1


def test_scrape_llm_with_online_enrichment(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )
    audio_path = make_test_audio(music / "mystery.flac")
    app = create_app(config=cfg, start_watcher=False)

    llm_reply = {
        "matched_candidate_index": None,
        "title": "冬眠",
        "artist": "阿YueYue、刘兆宇",
        "album": "冬眠·2023",
        "year": "2023",
        "confidence": 88,
        "reasoning": "根据文件名线索识别为合唱版本。",
    }

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": json_mod.dumps(llm_reply, ensure_ascii=False)}}]},
        )

    async def fake_search(query, settings, **kwargs):
        return ScrapeResult(
            candidates=[],
            best=ScrapedCandidate(
                provider="netease",
                source_id="999",
                title="冬眠",
                artist="阿YueYue; 刘兆宇",
                cover_url="https://example.com/cover.jpg",
                cover_resolution=1000,
                lyrics_original="[00:00.00]测试歌词",
                lyrics_merged="[00:00.00]测试歌词",
                score=92.0,
                sources_used=["netease"],
            ),
            best_score=92.0,
            ambiguous=False,
            errors={},
        )

    import json as json_mod

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(app.state.scraper, "search", fake_search)

    with TestClient(app) as client:
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_api_key"] = "sk-enrich-test"
        cur["llm_model"] = "gpt-4o-mini"
        assert client.put("/api/settings", json=cur).status_code == 200

        import asyncio

        async def _seed_track():
            async with app.state.db.session_factory() as sess:
                t = Track(
                    path=str(audio_path.resolve()),
                    rel_path="mystery.flac",
                    library_root=str(music.resolve()),
                    format="flac",
                    duration_ms=1500,
                    title="mystery",
                    created_at=time.time(),
                    updated_at=time.time(),
                )
                sess.add(t)
                await sess.commit()
                return t.id

        tid = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(_seed_track())

        r = client.post(
            "/api/scrape/llm",
            json={"track_id": tid, "enrich_online": True},
        )
        assert r.status_code == 200, r.text
        body = r.json()
        assert body["enriched_online"] is True
        cand = body["candidate"]
        assert cand["artist"] == "阿YueYue; 刘兆宇"
        assert cand["cover_url"] == "https://example.com/cover.jpg"
        assert "[00:00.00]测试歌词" in cand["lyrics_merged"]
        assert "llm" in cand["sources_used"] and "netease" in cand["sources_used"]
        # Disk file untouched
        assert app.state.tag_engine.read(audio_path, False).metadata.title == ""


def test_agent_tool_calling_loop_music_and_web_search(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )
    audio_path = make_test_audio(music / "ost_track.flac")
    app = create_app(config=cfg, start_watcher=False)

    call_count = {"post": 0}

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        call_count["post"] += 1
        assert json is not None
        if call_count["post"] == 1:
            assert "tools" in json
            return _FakeResponse(
                200,
                {
                    "choices": [
                        {
                            "message": {
                                "role": "assistant",
                                "content": "",
                                "tool_calls": [
                                    {
                                        "id": "tc_web_1",
                                        "type": "function",
                                        "function": {
                                            "name": "web_search",
                                            "arguments": '{"query": "You Are My Everything Gummy", "lang": "en"}',
                                        },
                                    },
                                    {
                                        "id": "tc_music_1",
                                        "type": "function",
                                        "function": {
                                            "name": "search_music_sources",
                                            "arguments": '{"title": "You Are My Everything", "artist": "Gummy"}',
                                        },
                                    },
                                ],
                            }
                        }
                    ]
                },
            )
        # Round 2: verify both tool messages were passed back and return final JSON pointing at index 0
        roles = [m.get("role") for m in json["messages"]]
        assert roles.count("tool") == 2
        final_obj = {
            "matched_candidate_index": 0,
            "title": "You Are My Everything",
            "artist": "Gummy",
            "album": "Descendants of the Sun OST Part.4",
            "album_artist": "Gummy",
            "year": "2016",
            "date": "2016-03-10",
            "confidence": 96,
            "reasoning": "通过维基百科与音乐源检索交叉确认是《太阳的后裔》OST。",
        }
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": json_mod.dumps(final_obj, ensure_ascii=False)}}]},
        )

    async def fake_web_search(query, settings, lang="auto", max_results=5):
        return [
            {
                "title": "Descendants of the Sun",
                "snippet": "You Are My Everything by Gummy, released March 10, 2016.",
                "url": "https://en.wikipedia.org/wiki/Descendants_of_the_Sun",
                "source": "wikipedia-en",
            }
        ]

    async def fake_search(query, settings, **kwargs):
        return ScrapeResult(
            candidates=[
                ScrapedCandidate(
                    provider="itunes",
                    source_id="it_777",
                    title="You Are My Everything",
                    artist="Gummy",
                    album="Descendants of the Sun OST Part.4",
                    year="2016",
                    date="2016-03-10",
                    duration_ms=1500,
                    cover_url="https://example.com/gummy.jpg",
                    cover_resolution=1200,
                    score=95.0,
                    sources_used=["itunes"],
                )
            ],
            best=None,
            best_score=95.0,
            ambiguous=False,
            errors={},
        )

    async def fake_enrich_lyrics(target, peers, settings):
        target.lyrics_original = "[00:01.00]You are my everything"
        target.lyrics_merged = "[00:01.00]You are my everything"

    import json as json_mod
    import app.engines.llm_scraper as llm_mod

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(llm_mod, "web_search", fake_web_search)
    monkeypatch.setattr(app.state.scraper, "search", fake_search)
    monkeypatch.setattr(app.state.scraper, "enrich_lyrics", fake_enrich_lyrics)

    with TestClient(app) as client:
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_api_key"] = "sk-agent-test"
        cur["llm_enable_tools"] = True
        assert client.put("/api/settings", json=cur).status_code == 200

        import asyncio

        async def _seed():
            async with app.state.db.session_factory() as sess:
                t = Track(
                    path=str(audio_path.resolve()),
                    rel_path="ost_track.flac",
                    library_root=str(music.resolve()),
                    format="flac",
                    duration_ms=1500,
                    title="ost_track",
                    created_at=time.time(),
                    updated_at=time.time(),
                )
                sess.add(t)
                await sess.commit()
                return t.id

        tid = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(_seed())
        r = client.post("/api/scrape/llm", json={"track_id": tid, "enrich_online": True})
        assert r.status_code == 200, r.text
        data = r.json()
        assert call_count["post"] == 2
        assert len(data["tool_trace"]) == 2
        assert data["tool_trace"][0]["tool"] == "web_search"
        assert data["tool_trace"][0]["sources"][0]["url"].startswith("https://en.wikipedia.org/")
        assert data["tool_trace"][1]["tool"] == "search_music_sources"
        cand = data["candidate"]
        assert cand["cover_url"] == "https://example.com/gummy.jpg"
        assert "You are my everything" in cand["lyrics_merged"]
        assert cand["score"] == 96.0
        # Disk file untouched before human approval
        assert app.state.tag_engine.read(audio_path, False).metadata.title == ""


def test_agent_graceful_fallback_when_tools_unsupported(tmp_env, monkeypatch) -> None:
    cfg, music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )
    audio_path = make_test_audio(music / "fallback.flac")
    app = create_app(config=cfg, start_watcher=False)

    attempts = {"n": 0}

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        attempts["n"] += 1
        assert json is not None
        if attempts["n"] == 1:
            assert "tools" in json
            return _FakeResponse(400, {"error": "tools parameter is not supported"})
        assert "tools" not in json
        return _FakeResponse(
            200,
            {"choices": [{"message": {"content": '{"title": "青花", "artist": "周传雄", "confidence": 85}'}}]},
        )

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)

    with TestClient(app) as client:
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_api_key"] = "sk-fallback-test"
        cur["llm_enable_tools"] = True
        assert client.put("/api/settings", json=cur).status_code == 200

        import asyncio

        async def _seed():
            async with app.state.db.session_factory() as sess:
                t = Track(
                    path=str(audio_path.resolve()),
                    rel_path="fallback.flac",
                    library_root=str(music.resolve()),
                    format="flac",
                    duration_ms=1500,
                    title="fallback",
                    created_at=time.time(),
                    updated_at=time.time(),
                )
                sess.add(t)
                await sess.commit()
                return t.id

        tid = asyncio.get_event_loop_policy().new_event_loop().run_until_complete(_seed())
        r = client.post("/api/scrape/llm", json={"track_id": tid, "enrich_online": False})
        assert r.status_code == 200, r.text
        assert attempts["n"] == 2
        assert r.json()["candidate"]["title"] == "青花"
        assert r.json()["tool_trace"] == []


@pytest.mark.asyncio
async def test_web_search_providers_and_secret_masking(tmp_env, monkeypatch) -> None:
    cfg, _music, _inbox, _data = tmp_env
    cfg = AppConfig(
        music_dir=cfg.music_dir,
        inbox_dir=cfg.inbox_dir,
        data_dir=cfg.data_dir,
        auth_disabled=True,
        log_level="WARNING",
    )

    async def fake_post(self, url: str, headers: dict | None = None, json: dict | None = None):
        if "api.tavily.com" in url:
            return _FakeResponse(
                200, {"results": [{"title": "T1", "content": "<b>Tavily</b> snippet", "url": "https://tavily.test/1"}]}
            )
        if "api.bochaai.com" in url:
            return _FakeResponse(
                200,
                {"data": {"webPages": {"value": [{"name": "B1", "summary": "Bocha summary", "url": "https://bocha.test/1"}]}}},
            )
        if "google.serper.dev" in url:
            return _FakeResponse(
                200, {"organic": [{"title": "S1", "snippet": "Serper snippet", "link": "https://serper.test/1"}]}
            )
        return _FakeResponse(404, {})

    async def fake_get(self, url: str, headers: dict | None = None, params: dict | None = None):
        if "searx.local" in url:
            return _FakeResponse(
                200, {"results": [{"title": "X1", "content": "SearXNG hit", "url": "https://searx.test/1"}]}
            )
        if "wikipedia.org" in url:
            if params and params.get("prop") == "extracts":
                return _FakeResponse(
                    200, {"query": {"pages": {"1": {"extract": "《青花》是周传雄演唱的歌曲。"}}}}
                )
            return _FakeResponse(
                200, {"query": {"search": [{"title": "周傳雄", "pageid": 1, "snippet": "<span>周传雄</span>"}]}}
            )
        return _FakeResponse(404, {})

    monkeypatch.setattr(httpx.AsyncClient, "post", fake_post)
    monkeypatch.setattr(httpx.AsyncClient, "get", fake_get)

    s_builtin = RuntimeSettings(llm_web_search_provider="builtin")
    hits_wiki = await web_search("周传雄 青花", s_builtin)
    assert hits_wiki and hits_wiki[0]["source"] == "wikipedia-zh"
    assert "周传雄演唱的歌曲" in hits_wiki[0]["snippet"]

    hits_tavily = await web_search("test", RuntimeSettings(llm_web_search_provider="tavily", llm_web_search_api_key="k1"))
    assert hits_tavily[0]["source"] == "tavily" and hits_tavily[0]["snippet"] == "Tavily snippet"

    hits_bocha = await web_search("test", RuntimeSettings(llm_web_search_provider="bocha", llm_web_search_api_key="k2"))
    assert hits_bocha[0]["source"] == "bocha"

    hits_serper = await web_search("test", RuntimeSettings(llm_web_search_provider="serper", llm_web_search_api_key="k3"))
    assert hits_serper[0]["source"] == "serper"

    hits_searx = await web_search(
        "test", RuntimeSettings(llm_web_search_provider="searxng", llm_web_search_url="http://searx.local:8080")
    )
    assert hits_searx[0]["source"] == "searxng"

    with pytest.raises(ValueError):
        await web_search(
            "test", RuntimeSettings(llm_web_search_provider="searxng", llm_web_search_url="ftp://bad.local")
        )

    # Verify llm_web_search_api_key masking & preservation in /api/settings
    app = create_app(config=cfg, start_watcher=False)
    with TestClient(app) as client:
        cur = client.get("/api/settings").json()
        cur.pop("watcher_status", None)
        cur["llm_web_search_provider"] = "tavily"
        cur["llm_web_search_api_key"] = "tvly-secret-999"
        r1 = client.put("/api/settings", json=cur)
        assert r1.status_code == 200
        assert r1.json()["llm_web_search_api_key"] == MASK_PLACEHOLDER
