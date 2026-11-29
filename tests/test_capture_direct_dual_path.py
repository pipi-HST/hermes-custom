"""Tests for the two-layer Inbox Draft vs Knowledge Library workflow."""
from __future__ import annotations

from pathlib import Path

from agents.capture_agent import (
    CaptureAgent,
    CaptureConfig,
    is_direct_verbatim_save_instruction,
)
from agents.markdown_writer import read_note
from api.routes.captures import apply_capture_update
from bridge import capture_bridge, library_view
from db.reading_repo import ReadingRepo
from db.schema import init_db


SAMPLE_ARTICLE = (
    "大模型时代的个人知识库，核心价值不是替用户压缩原文，而是让原始资料无损沉淀并可随时被检索与伴读。"
    "当用户在微信发来一篇长文、PDF、图片 OCR 或语音转写时，系统应该自动做保真可读性润色并放进 Inbox 草稿箱，"
    "不建检索索引、不污染正式知识库；只有当用户在网页端点击「存入知识库」时，才补齐元数据、标签并建立向量与全文索引。"
)


def _make_agent(tmp_path: Path) -> CaptureAgent:
    db_path = tmp_path / "captures.db"
    vault_path = tmp_path / "vault"
    init_db(str(db_path)).close()
    cfg = CaptureConfig(
        llm_api_key="test-key",
        llm_base_url="https://api.deepseek.com",
        qwen_api_key="",
        vault_path=str(vault_path),
        db_path=str(db_path),
    )
    return CaptureAgent(cfg)


def _install_agent(monkeypatch, tmp_path: Path) -> CaptureAgent:
    agent = _make_agent(tmp_path)
    monkeypatch.setattr(capture_bridge, "_config", agent.config)
    monkeypatch.setattr(capture_bridge, "_agent", agent)
    return agent


def test_direct_verbatim_save_instruction_classifier():
    assert is_direct_verbatim_save_instruction("") is True
    assert is_direct_verbatim_save_instruction("存库") is True
    assert is_direct_verbatim_save_instruction("保存") is True
    assert is_direct_verbatim_save_instruction("存一下") is True
    assert is_direct_verbatim_save_instruction("全文保存") is True
    assert is_direct_verbatim_save_instruction("一字不改原文保存") is True

    assert is_direct_verbatim_save_instruction("帮我总结成笔记") is False
    assert is_direct_verbatim_save_instruction("只提取里面关于定价模型的部分") is False
    assert is_direct_verbatim_save_instruction("提炼核心观点并压缩到500字") is False
    assert is_direct_verbatim_save_instruction("翻译成英文后保存") is False


def test_default_intake_creates_fidelity_polished_inbox_draft_without_indexing(
    monkeypatch, tmp_path: Path
):
    agent = _install_agent(monkeypatch, tmp_path)
    noisy_pdf_text = (
        "第一页 页眉\n大模型时代的个人知识\n库，核心价值不是替用户压缩原文，而是让原始资料无损沉淀并可随时被检索与伴读。\n\n"
        "当用户在微信发来 PDF 或语音转写时，系统应该修复硬断行与口水话，建立清晰章节结构与目录，同时在底层原封不动保留原件。"
    )
    polished_markdown = (
        "## 目录纲要\n\n"
        "- 核心价值\n"
        "- 多模态输入处理\n\n"
        "## 核心价值\n\n"
        "大模型时代的**个人知识库**，核心价值不是替用户压缩原文，而是让原始资料无损沉淀并可随时被检索与伴读。\n\n"
        "## 多模态输入处理\n\n"
        "当用户在微信发来 PDF 或语音转写时，系统应该修复硬断行与口水话，建立清晰章节结构与目录，同时在底层原封不动保留原件。"
    )
    monkeypatch.setattr(agent, "_call_llm", lambda _prompt, return_meta=False: polished_markdown)

    result = capture_bridge.capture_content(noisy_pdf_text, instruction="存一下", source_type="document")

    assert result["status"] == "success"
    assert result["intent"] == "create_capture_draft"
    assert result["meta"]["polished"] is True
    assert "Inbox 草稿箱" in result["chat_preview"]

    draft_id = result["meta"]["draft_id"]
    assert draft_id
    # Must NOT have committed to captures/ or built vector/FTS index yet
    assert agent.repo.count() == 0
    fts_rows = agent.conn.execute("SELECT COUNT(*) FROM capture_search_fts").fetchone()[0]
    assert fts_rows == 0

    draft = agent.draft_repo.get_by_id(draft_id)
    assert draft is not None
    assert draft["status"] == "draft_ready"
    assert draft["raw_text"] == noisy_pdf_text
    assert "## 目录纲要" in draft["draft_text"]
    assert draft["summary"] == ""
    assert draft["tags"] == []

    # Draft view exposes raw_text and polished_raw_text cleanly
    draft_item = library_view.draft_library_item(draft, conn=agent.conn, full=True)
    assert draft_item["raw_text"] == noisy_pdf_text
    assert "## 目录纲要" in draft_item["polished_raw_text"]
    assert draft_item["indexed"] is False


def test_web_commit_promotes_inbox_draft_with_auto_metadata_tags_and_indexing(
    monkeypatch, tmp_path: Path
):
    agent = _install_agent(monkeypatch, tmp_path)
    polished_markdown = (
        "## 目录纲要\n\n- 知识库原则\n\n## 知识库原则\n\n" + SAMPLE_ARTICLE
    )
    monkeypatch.setattr(agent, "_call_llm", lambda _prompt, return_meta=False: polished_markdown)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None: {
            "title": "个人知识库两层模型",
            "summary": "原始材料先入 Inbox 保真草稿，点击存入知识库后自动补齐摘要标签与索引。",
            "tags": ["pkm", "知识管理"],
        },
    )

    draft_res = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="存一下")
    draft_id = draft_res["meta"]["draft_id"]

    # Clicking 「存入知识库」 on Web promotes draft -> Knowledge Library
    committed = capture_bridge.commit_capture_draft(
        draft_id,
        confirmation_source="web",
        token_verified=True,
    )
    assert committed["status"] == "success"
    capture_id = committed["meta"]["capture_id"]
    assert capture_id
    assert committed["meta"]["tags"] == ["pkm", "知识管理"]
    assert "原始材料" in committed["meta"]["summary"]

    row = agent.repo.get_by_id(capture_id)
    assert row is not None
    vault = Path(agent.config.vault_path)
    capture_fm, capture_body = read_note(vault, row["file_path"])
    _raw_fm, raw_body = read_note(vault, row["raw_path"])
    assert "## 目录纲要" in capture_body
    assert capture_fm["tags"] == ["pkm", "知识管理"]
    assert raw_body.strip() == SAMPLE_ARTICLE.strip()

    # FTS index is built on commit
    fts_rows = agent.conn.execute(
        "SELECT COUNT(*) FROM capture_search_fts WHERE capture_id = ?",
        (capture_id,),
    ).fetchone()[0]
    assert fts_rows >= 1

    # Library view exposes both raw_text and polished_raw_text for toggle
    lib_item = library_view.capture_library_item(vault, row, conn=agent.conn, full=True)
    assert lib_item["raw_text"].strip() == SAMPLE_ARTICLE.strip()
    assert "## 目录纲要" in lib_item["polished_raw_text"]


def test_ai_distill_preserves_polished_and_raw_layers_and_inline_tag_update_and_revert(
    monkeypatch, tmp_path: Path
):
    agent = _install_agent(monkeypatch, tmp_path)
    polished_markdown = (
        "## 目录纲要\n\n- 原文完整结构\n\n## 原文完整结构\n\n" + SAMPLE_ARTICLE
    )
    distilled_markdown = (
        "## 目录纲要\n\n- 精简结论\n\n## 精简结论\n\n"
        "**核心观点**：草稿放 Inbox 保真可读，确认后入知识库建元数据与索引。"
    )
    def fake_llm(prompt, return_meta=False):
        if prompt.startswith("你是 Hermes 知识库的「保真可读性润色」助手"):
            return polished_markdown
        if "输出 JSON" in prompt or "JSON" in prompt:
            return "{}"
        return distilled_markdown

    monkeypatch.setattr(agent, "_call_llm", fake_llm)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None: {
            "title": "精简整理稿",
            "summary": "两层入库工作流核心结论。",
            "tags": ["workflow"],
        },
    )

    # 1. Create fidelity-polished Inbox draft
    draft_res = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="")
    draft_id = draft_res["meta"]["draft_id"]

    # 2. User runs 「AI 整理提纯」 on the Inbox draft
    revised = capture_bridge.revise_capture_draft(draft_id, "压缩为精简干货笔记")
    assert revised["status"] == "success"
    draft = agent.draft_repo.get_by_id(draft_id)
    draft_item = library_view.draft_library_item(draft, conn=agent.conn, full=True)
    assert "精简结论" in draft_item["body"]
    assert "原文完整结构" in draft_item["polished_raw_text"]
    assert draft_item["raw_text"].strip() == SAMPLE_ARTICLE.strip()

    # 3. Promote to Knowledge Library
    committed = capture_bridge.commit_capture_draft(
        draft_id,
        confirmation_source="web",
        token_verified=True,
    )
    capture_id = committed["meta"]["capture_id"]
    vault = Path(agent.config.vault_path)
    row = agent.repo.get_by_id(capture_id)
    lib_item = library_view.capture_library_item(vault, row, conn=agent.conn, full=True)
    assert "精简结论" in lib_item["body"]
    assert "原文完整结构" in lib_item["polished_raw_text"]
    assert lib_item["raw_text"].strip() == SAMPLE_ARTICLE.strip()

    # 4. Inline tag editing (Option 1)
    updated = apply_capture_update(
        agent.repo,
        vault,
        agent.config,
        capture_id,
        tags=["workflow", "精选", "#AI产品"],
    )
    assert updated["item"]["tags"] == ["workflow", "精选", "AI产品"]

    # 5. One-click revert back to Inbox draft removes search index & preserves layers
    reverted = capture_bridge.revert_capture_to_draft(capture_id)
    assert reverted["status"] == "success"
    reverted_draft_id = reverted["meta"]["draft_id"]
    assert reverted_draft_id
    assert agent.conn.execute(
        "SELECT COUNT(*) FROM capture_search_fts WHERE capture_id = ?",
        (capture_id,),
    ).fetchone()[0] == 0
    assert agent.conn.execute(
        "SELECT COUNT(*) FROM capture_embeddings WHERE capture_id = ?",
        (capture_id,),
    ).fetchone()[0] == 0
    archived_row = agent.repo.get_by_id(capture_id)
    assert archived_row is not None and archived_row.get("archived_at")

    reverted_draft = agent.draft_repo.get_by_id(reverted_draft_id)
    reverted_item = library_view.draft_library_item(reverted_draft, conn=agent.conn, full=True)
    assert reverted_item["folder_path"] == "Inbox"
    assert "精简结论" in reverted_item["body"]
    assert "原文完整结构" in reverted_item["polished_raw_text"]
    assert reverted_item["raw_text"].strip() == SAMPLE_ARTICLE.strip()


def test_fidelity_polish_rejects_lossy_summary_and_reverts_to_original(monkeypatch, tmp_path: Path):
    agent = _install_agent(monkeypatch, tmp_path)
    monkeypatch.setattr(
        agent,
        "_call_llm",
        lambda _prompt, return_meta=False: "一句话总结：知识库要无损沉淀。",
    )

    result = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="存一下")
    assert result["status"] == "success"
    assert result["intent"] == "create_capture_draft"
    assert result["meta"]["polished"] is False
    draft = agent.draft_repo.get_by_id(result["meta"]["draft_id"])
    assert "个人知识库" in draft["draft_text"]
    assert "向量与全文索引" in draft["draft_text"]


def test_literal_verbatim_instruction_skips_llm_polish(monkeypatch, tmp_path: Path):
    agent = _install_agent(monkeypatch, tmp_path)
    monkeypatch.setattr(
        agent,
        "_call_llm",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("literal verbatim must not call LLM")),
    )

    result = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="一字不改原文保存")
    assert result["status"] == "success"
    assert result["intent"] == "create_capture_draft"
    assert result["meta"]["polished"] is False
    draft = agent.draft_repo.get_by_id(result["meta"]["draft_id"])
    assert draft["draft_text"].strip() == SAMPLE_ARTICLE.strip()


def test_short_quote_or_ocr_snippet_is_not_rejected_by_length_gate(monkeypatch, tmp_path: Path):
    agent = _install_agent(monkeypatch, tmp_path)
    monkeypatch.setattr(agent, "_fidelity_polish_available", lambda: False)

    quote = "第一性原理：先做无损采集，再做有损提炼。"
    result = capture_bridge.capture_content(quote, instruction="", source_type="note")
    assert result["status"] == "success"
    assert result["intent"] == "create_capture_draft"
    assert result["meta"]["draft_id"]


def test_bare_link_reading_session_followed_by_save_creates_inbox_draft_not_capture(
    monkeypatch, tmp_path: Path
):
    agent = _install_agent(monkeypatch, tmp_path)
    polished = "## 目录纲要\n\n- 公众号要点\n\n## 公众号要点\n\n" + SAMPLE_ARTICLE
    monkeypatch.setattr(agent, "_call_llm", lambda _prompt, return_meta=False: polished)

    reading_repo = ReadingRepo(agent.conn)
    session = reading_repo.create_session(
        source_type="url",
        source_url="https://mp.weixin.qq.com/s/test-bare-link",
        source_title="公众号测试文章",
        meta={"extracted_text": SAMPLE_ARTICLE},
    )

    saved = capture_bridge.capture_latest_reading_session_to_draft()
    assert saved["status"] == "success"
    assert saved["intent"] == "create_capture_draft"
    assert saved["meta"]["polished"] is True
    assert agent.repo.count() == 0  # Still Inbox draft, NOT committed capture

    updated_session = reading_repo.get_session(session["id"])
    assert updated_session["committed_artifact_id"] == saved["meta"]["draft_id"]


def test_lossy_instruction_creates_preorganized_inbox_draft_and_use_raw_commit_works(
    monkeypatch, tmp_path: Path
):
    agent = _install_agent(monkeypatch, tmp_path)
    ai_summary_draft = (
        "## 目录纲要\n\n- 定价模型核心结论\n\n## 定价模型核心结论\n\n"
        "**核心要点**：仅保留关于定价模型的提炼内容。"
    )
    monkeypatch.setattr(agent, "_call_llm", lambda _prompt, return_meta=False: ai_summary_draft)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None: {
            "title": "定价模型提炼",
            "summary": "关于定价模型的精简笔记。",
            "tags": ["pricing"],
        },
    )

    draft_res = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="只提取里面关于定价模型的部分")
    assert draft_res["status"] == "success"
    assert draft_res["intent"] == "create_capture_draft"
    draft_id = draft_res["meta"]["draft_id"]

    # Web user can click 「按原始底稿入库」
    committed = capture_bridge.commit_capture_draft(
        draft_id,
        confirmation_source="web",
        token_verified=True,
        use_raw=True,
    )
    assert committed["status"] == "success"
    capture_row = agent.repo.get_by_id(committed["meta"]["capture_id"])
    _fm, body = read_note(Path(agent.config.vault_path), capture_row["file_path"])
    assert body.strip() == SAMPLE_ARTICLE.strip()


def test_inbox_commit_ai_routes_into_existing_or_new_folder_never_inbox(
    monkeypatch, tmp_path: Path
):
    from bridge.folder_store import save_folder, visible_folders

    agent = _install_agent(monkeypatch, tmp_path)
    vault = Path(agent.config.vault_path)
    save_folder(vault, "Agent 与大模型")
    monkeypatch.setattr(agent, "_fidelity_polish_available", lambda: False)

    # Case A: AI selects an existing folder
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None, *, existing_folders=None: {
            "title": "Agent 架构实践",
            "summary": "讨论工具收敛策略。",
            "tags": ["ai-agent"],
            "folder_path": "Agent 与大模型",
        },
    )
    d1 = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="")
    c1 = capture_bridge.commit_capture_draft(
        d1["meta"]["draft_id"],
        confirmation_source="web",
        token_verified=True,
    )
    assert c1["status"] == "success"
    assert c1["meta"]["folder_path"] == "Agent 与大模型"
    assert c1["meta"]["folder_created"] is False

    # Case B: AI creates a brand new topic folder (never stays in Inbox)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None, *, existing_folders=None: {
            "title": "高等教育与AI冲击",
            "summary": "探讨大学评价体系的转型。",
            "tags": ["教育-AI冲击"],
            "folder_path": "高等教育反思",
        },
    )
    d2 = capture_bridge.capture_content(SAMPLE_ARTICLE + " 补充教育制度讨论。", instruction="")
    c2 = capture_bridge.commit_capture_draft(
        d2["meta"]["draft_id"],
        confirmation_source="web",
        token_verified=True,
    )
    assert c2["status"] == "success"
    assert c2["meta"]["folder_path"] == "高等教育反思"
    assert c2["meta"]["folder_created"] is True
    assert "高等教育反思" in visible_folders(vault)

    # Case C: Even if AI returns "Inbox", deterministic fallback routes out of Inbox
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None, *, existing_folders=None: {
            "title": "兜底分拣测试",
            "summary": "测试兜底逻辑。",
            "tags": ["宏观经济-周期"],
            "folder_path": "Inbox",
        },
    )
    monkeypatch.setattr(agent, "_capture_planning_available", lambda: False)
    d3 = capture_bridge.capture_content(SAMPLE_ARTICLE + " 补充宏观周期分析。", instruction="")
    c3 = capture_bridge.commit_capture_draft(
        d3["meta"]["draft_id"],
        confirmation_source="web",
        token_verified=True,
    )
    assert c3["status"] == "success"
    assert c3["meta"]["folder_path"] != "Inbox"
    assert c3["meta"]["folder_path"] == "宏观经济"


def test_manual_tag_edit_syncs_metadata_fts_lexical_and_library_search(
    monkeypatch, tmp_path: Path
):
    from bridge.knowledge_search import search_captures
    from db.metadata_repo import CaptureMetadataRepo

    agent = _install_agent(monkeypatch, tmp_path)
    vault = Path(agent.config.vault_path)
    monkeypatch.setattr(agent, "_fidelity_polish_available", lambda: False)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None, *, existing_folders=None: {
            "title": "大学验证危机",
            "summary": "讨论 AI 对传统评价制度的冲击。",
            "tags": ["旧标签-原始"],
            "folder_path": "社会观察",
        },
    )
    draft_res = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="")
    committed = capture_bridge.commit_capture_draft(
        draft_res["meta"]["draft_id"],
        confirmation_source="web",
        token_verified=True,
    )
    capture_id = committed["meta"]["capture_id"]

    # Rename AI tag manually
    apply_capture_update(
        agent.repo,
        vault,
        agent.config,
        capture_id,
        tags=["高等教改-优绩反思", "定制新标签"],
    )

    # 1. capture_metadata updated synchronously
    meta_row = CaptureMetadataRepo(agent.conn).get(capture_id)
    assert meta_row is not None
    assert meta_row["metadata"]["tags"] == ["高等教改-优绩反思", "定制新标签"]

    # 2. FTS & lexical search immediately hits the renamed tag
    hits = search_captures(str(vault), agent.repo, "定制新标签", limit=5)
    assert any(h["id"] == capture_id for h in hits)
    old_hits = search_captures(str(vault), agent.repo, "旧标签-原始", limit=5)
    assert not any(h["id"] == capture_id for h in old_hits)

    # 3. Library sidebar search hits the renamed tag
    lib_hits = library_view.list_library_items(agent.conn, vault, search="定制新标签")
    assert any(item["id"] == capture_id for item in lib_hits["items"])


def test_permanent_delete_ignores_archived_cards_and_detaches_active_cards_and_card_tags_sync(
    monkeypatch, tmp_path: Path
):
    import json
    from fastapi import FastAPI
    from fastapi.testclient import TestClient
    from api.routes.garden import create_garden_router
    from api.routes.knowledge import create_knowledge_router
    from db.reading_repo import ReadingRepo as _ReadingRepo

    agent = _install_agent(monkeypatch, tmp_path)
    vault = Path(agent.config.vault_path)
    monkeypatch.setattr(agent, "_fidelity_polish_available", lambda: False)
    monkeypatch.setattr(
        agent.summarizer,
        "summarize",
        lambda text, existing_tags=None, *, existing_folders=None: {
            "title": "MCP 协议拆解",
            "summary": "工具调用收敛策略。",
            "tags": ["mcp", "ai-agent"],
            "folder_path": "Agent 与大模型",
        },
    )

    d1 = capture_bridge.capture_content(SAMPLE_ARTICLE, instruction="")
    c1 = capture_bridge.commit_capture_draft(
        d1["meta"]["draft_id"], confirmation_source="web", token_verified=True
    )
    cap_id_archived_card = c1["meta"]["capture_id"]

    # Attach an ARCHIVED card (the exact Screenshot 2 bug)
    agent.conn.execute(
        "INSERT INTO garden_cards (id, title, status, capture_ids, payload_json) VALUES (?, ?, ?, ?, ?)",
        (
            "card_archived_1",
            "已归档卡",
            "archived",
            json.dumps([cap_id_archived_card]),
            json.dumps({"title": "已归档卡", "source_ids": [cap_id_archived_card]}),
        ),
    )
    agent.conn.commit()

    # Card count in library view must ignore archived cards
    item_view = library_view.get_library_item(agent.conn, vault, "capture", cap_id_archived_card)
    assert item_view["garden_card_count"] == 0

    app = FastAPI()
    app.include_router(
        create_knowledge_router(_ReadingRepo(agent.conn), agent.repo, str(vault)),
        prefix="/api",
    )
    app.include_router(
        create_garden_router(agent.repo, str(vault)),
        prefix="/api",
    )
    client = TestClient(app)

    # Permanent delete succeeds even with detach_references=False when only archived card exists!
    tok1 = client.post(f"/api/knowledge/library/items/capture/{cap_id_archived_card}/confirmation").json()["token"]
    resp1 = client.request(
        "DELETE",
        f"/api/knowledge/library/items/capture/{cap_id_archived_card}/permanent",
        json={"confirmation_token": tok1},
    )
    assert resp1.status_code == 200
    assert resp1.json()["ok"] is True

    # Now create a second capture with an ACTIVE card to test card tag inheritance + detach_references=True
    d2 = capture_bridge.capture_content(SAMPLE_ARTICLE + " 二次测试。", instruction="")
    c2 = capture_bridge.commit_capture_draft(
        d2["meta"]["draft_id"], confirmation_source="web", token_verified=True
    )
    cap_id_active = c2["meta"]["capture_id"]
    agent.conn.execute(
        "INSERT INTO garden_cards (id, title, status, capture_ids, payload_json) VALUES (?, ?, ?, ?, ?)",
        (
            "card_active_1",
            "活跃卡片",
            "seed",
            json.dumps([cap_id_active]),
            json.dumps({"title": "活跃卡片", "claim": "核心结论", "source_ids": [cap_id_active]}),
        ),
    )
    agent.conn.commit()

    # Card dynamically inherits source document tags
    cards_resp = client.get("/api/garden/cards").json()["items"]
    active_card = next(c for c in cards_resp if c["id"] == "card_active_1")
    assert set(active_card["tags"]) == {"mcp", "ai-agent"}

    # Editing source doc tags immediately updates inherited card tags
    apply_capture_update(agent.repo, vault, agent.config, cap_id_active, tags=["协议收敛"])
    cards_after_doc_edit = client.get("/api/garden/cards").json()["items"]
    active_card_2 = next(c for c in cards_after_doc_edit if c["id"] == "card_active_1")
    assert active_card_2["tags"] == ["协议收敛"]

    # Editing card tags independently persists tags_customized
    patched_card = client.patch(
        "/api/garden/cards/card_active_1",
        json={"tags": ["卡片专属标签", "#高频方法"]},
    ).json()["card"]
    assert patched_card["tags"] == ["卡片专属标签", "高频方法"]

    # Permanent delete with detach_references=True succeeds and preserves the active card!
    tok2 = client.post(f"/api/knowledge/library/items/capture/{cap_id_active}/confirmation").json()["token"]
    resp2 = client.request(
        "DELETE",
        f"/api/knowledge/library/items/capture/{cap_id_active}/permanent",
        json={"confirmation_token": tok2, "detach_references": True},
    )
    assert resp2.status_code == 200
    assert resp2.json()["ok"] is True
    # Active card still exists, with capture_id cleanly detached
    card_row = agent.conn.execute("SELECT capture_ids, payload_json FROM garden_cards WHERE id = 'card_active_1'").fetchone()
    assert card_row is not None
    assert json.loads(card_row["capture_ids"]) == []
    assert json.loads(card_row["payload_json"])["source_ids"] == []
