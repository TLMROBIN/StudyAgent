from pathlib import Path


def test_admin_role_route_and_navigation_are_admin_only():
    router = Path("frontend/src/router/index.ts").read_text(encoding="utf-8")
    app = Path("frontend/src/App.vue").read_text(encoding="utf-8")

    assert "'/admin/roles'" in router
    assert "roles: ['admin']" in router
    assert "教学角色" in app


def test_admin_role_editor_uses_structured_fields_pilot_switch_and_teacher_distill():
    source = Path("frontend/src/views/AgentRoleManage.vue").read_text(encoding="utf-8")
    api_source = Path("frontend/src/utils/api.ts").read_text(encoding="utf-8")

    # Structured v1 + PromptX v2 fields without freeform prompt or sampling overrides.
    assert "form.style_config.tone" in source
    assert "form.style_config.explanation_pace" in source
    assert "form.style_config.analogy_style" in source
    assert 'multiple-limit="3"' in source
    assert "form.style_config.style_key" in source
    assert "form.style_config.rolex_moments" in source
    assert "form.style_config.praise_mode" in source
    assert "form.style_config.forbidden_habits" in source
    assert "system_prompt" not in source
    assert "temperature" not in source
    assert "top_p" not in source
    assert "v-html" not in source

    # Pilot control panel + optimistic concurrency revision + teacher distillation wizard.
    assert "物理全年级试行总开关" in source
    assert "expected_revision" in source
    assert "allow_teacher_roles" in source
    assert "老师口头语蒸馏向导" in source
    assert "AI 风格模拟 · 非老师本人回复" in api_source
    assert "TEACHER_ROLE_DISCLOSURE" in source
    assert "/agent-roles/pilot" in api_source
    assert "/agent-roles/distill-teacher" in api_source


def test_student_chat_uses_permanent_partner_trigger_safe_text_and_server_final_attribution():
    chat = Path("frontend/src/views/StudentChat.vue").read_text(encoding="utf-8")
    api_source = Path("frontend/src/utils/api.ts").read_text(encoding="utf-8")
    css = Path("frontend/src/styles.css").read_text(encoding="utf-8")
    pref = Path("frontend/src/utils/preferredRole.ts").read_text(encoding="utf-8")

    # API & preference wiring
    assert "'/agent-roles/enabled'" in api_source
    assert "fetchEnabledAgentRoles" in chat
    assert "studyagent:preferred-role:v1:" in pref
    assert "resolveRoleForNewSession" in chat
    assert "resolveRoleForExistingConversation" in chat

    # Permanent composer trigger + empty quickbar + picker dialog (no compact-viewport display:none)
    assert "study-session-settings" not in chat
    assert "study-session-settings" not in css
    assert "chat-role-trigger" in chat
    assert "chat-role-quickbar" in chat
    assert 'v-model="rolePickerOpen"' in chat
    assert "用标准导师开新题" in chat
    assert 'html[data-compact-viewport="true"] .student-study-page .chat-controls .chat-role-trigger__short' in css

    # Server-final bubble attribution and frozen retry roleId
    assert "assistantBubbleAttribution(item)" in chat
    assert "if ('agent_role_snapshot' in data)" in chat
    assert "role_id: pending.roleId" in chat
    assert "retry?.roleId ?? form.roleId" not in chat
    assert "chat_retry_role_unavailable" in chat
    assert "chat_retry_role_mismatch" in chat
    assert "if (payload.retry_without_role === true)" in api_source
    assert "formData.append('role_id'" in api_source
    assert "unavailable" in chat
    assert "subject_mismatch" in chat
