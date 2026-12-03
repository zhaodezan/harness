from pathlib import Path


APP_SOURCE = Path(__file__).parents[1] / "frontend" / "src" / "App.tsx"


def test_workspace_memory_manager_is_global_and_keeps_management_search():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "全局长期记忆" in source
    assert "scope=global" in source
    assert "搜索已保存的记忆" in source
    assert "setShowMemory(true)" in source
    assert "scope=agent" not in source
    assert "scope: 'agent'" not in source
    assert "专属记忆" not in source


def test_agent_delete_warning_no_longer_claims_it_deletes_private_memories():
    source = APP_SOURCE.read_text(encoding="utf-8")

    assert "删除本地智能体" in source
    assert "会话、消息和 Prompt 版本" in source
    assert "专属记忆" not in source
