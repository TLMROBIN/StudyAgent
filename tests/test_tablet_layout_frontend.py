from pathlib import Path


def test_message_table_cells_wrap_instead_of_nowrap():
    css = Path("frontend/src/styles.css").read_text()
    start = css.index(".message-body th,")
    end = css.index("}", start)
    cell_rule = css[start:end]

    assert "white-space: normal" in cell_rule
    assert "nowrap" not in cell_rule


def test_message_body_children_can_shrink_inside_grid():
    css = Path("frontend/src/styles.css").read_text()

    assert ".message-body > *" in css
    assert "min-width: 0" in css[css.index(".message-body > *") : css.index("}", css.index(".message-body > *"))]


def test_inline_katex_has_overflow_handling():
    css = Path("frontend/src/styles.css").read_text()

    assert ":not(.katex-display) > .katex" in css


def test_viewport_meta_declares_interactive_widget():
    html = Path("frontend/index.html").read_text()

    assert "interactive-widget=resizes-content" in html


def test_chat_focus_only_follows_latest_without_scrolling_the_fixed_shell():
    source = Path("frontend/src/views/StudentChat.vue").read_text()

    assert "ref=\"messageInputRef\"" in source
    assert "@focus=\"handleMessageInputFocus\"" in source
    assert "handleMessageInputFocus" in source
    start = source.index("function handleMessageInputFocus()")
    end = source.index("async function loadConversations", start)
    focus_handler = source[start:end]
    assert "if (followLatest.value) scrollToBottom()" in focus_handler
    assert "scrollIntoView" not in focus_handler


def test_chat_main_uses_resized_viewport_height_for_both_roles():
    app = Path("frontend/src/App.vue").read_text()
    css = Path("frontend/src/styles.css").read_text()
    router = Path("frontend/src/router/index.ts").read_text()

    assert "app-main--student-chat" in app
    assert "route.meta.chat === true" in app
    for path, role in (("/student", "student"), ("/teacher/chat", "teacher")):
        route = next(line for line in router.splitlines() if f"path: '{path}'" in line)
        assert "component: StudentChat" in route
        assert f"roles: ['{role}'], chat: true" in route

    start = css.index(".app-main--student-chat")
    end = css.index("}", start)
    rule = css[start:end]
    assert "height: var(--app-viewport-height" in rule
    assert "max-height: var(--app-viewport-height" in rule
    assert "overflow: hidden" in rule


def test_rich_text_strips_leading_blank_lines():
    source = Path("frontend/src/utils/richText.ts").read_text()
    start = source.index("function collapseSoftLineBreaks")
    end = source.index("function renderMarkdownBlocks", start)
    block = source[start:end]

    assert "normalizedLines.shift()" in block
    assert "normalizedLines.pop()" in block


def test_student_chat_trims_first_streaming_chunk():
    source = Path("frontend/src/views/StudentChat.vue").read_text()
    run_message = source.index("async function runMessage(")
    start = source.index("if (event === 'chunk' && bubbleActive", run_message)
    end = source.index("if (event === 'done' && typeof data.content", start)
    chunk_block = source[start:end]

    assert "data.content.replace(/^\\s+/, '')" in chunk_block


def test_user_bubbles_tone_down_role_label_with_subdued_color():
    css = Path("frontend/src/styles.css").read_text()

    assert ".bubble.user .bubble-role" in css
    start = css.index(".bubble.user .bubble-role")
    end = css.index("}", start)
    rule = css[start:end]
    assert "color: rgba(255, 255, 255, 0.78)" in rule
    assert "display: none" not in rule


def test_student_chat_root_avoids_inset_shorthand_for_webview83():
    css = Path("frontend/src/styles.css").read_text()
    start = css.index(".app-root--student-chat {")
    end = css.index("}", start)
    rule = css[start:end]

    assert "inset:" not in rule
    assert "top: var(--app-viewport-offset-top, 0px)" in rule
    assert "left: 0" in rule
    assert "right: 0" in rule


def test_keyboard_open_clears_duplicate_android_clearance_and_keeps_composer_entries():
    css = Path("frontend/src/styles.css").read_text()

    assert 'html[data-android-viewport="true"]' in css
    assert "--student-system-bar-clearance: 72px;" in css
    assert 'html[data-android-viewport="true"][data-keyboard-open="true"]' in css
    assert "--student-system-bar-clearance: 0px;" in css
    assert 'html[data-compact-viewport="true"] .student-study-page .chat-controls .formula-editor-actions' in css
    assert 'html[data-compact-viewport="true"] .student-study-page .chat-controls .chat-composer-footer' in css


def test_chat_stream_preserves_follow_latest_only_on_resize():
    source = Path("frontend/src/views/StudentChat.vue").read_text()

    assert "function syncFollowLatestOnResize()" in source
    assert "ResizeObserver" in source
    assert "if (heightChanged && followLatest.value)" in source
    assert "if (lastStreamClientHeight > 0 && el.clientHeight !== lastStreamClientHeight)" in source


def test_short_viewport_rules_use_js_flags_and_avoid_dvh_or_inset():
    css = Path("frontend/src/styles.css").read_text()
    viewport = Path("frontend/src/utils/viewportHeight.ts").read_text()

    assert "root.dataset.shortViewport = String(height <= SHORT_VIEWPORT_MAX_HEIGHT_PX)" in viewport
    assert "root.dataset.tightViewport = String(height <= TIGHT_VIEWPORT_MAX_HEIGHT_PX)" in viewport
    assert 'html[data-short-viewport="true"] .student-study-page .chat-controls' in css
    assert 'html[data-tight-viewport="true"] .student-study-page .chat-controls' in css
    assert 'html[data-short-viewport="true"] .formula-editor-dialog.el-dialog' in css
    assert 'html[data-short-viewport="true"] .student-study-page .chat-controls .chat-model-default-tag' in css
    assert ".chat-model-caret" in css
    assert "flex: 0 0 auto;" in css[css.index(".chat-model-caret") : css.index("}", css.index(".chat-model-caret"))]
    assert "100dvh" not in css
    assert "63dvh" not in css


def test_github_cocreate_text_is_hidden_in_short_and_tight_viewports():
    css = Path("frontend/src/styles.css").read_text()

    for selector in (
        'html[data-short-viewport="true"] .study-bottom-meta',
        'html[data-tight-viewport="true"] .study-bottom-meta',
        'html[data-short-viewport="true"] .github-repo-text',
        'html[data-tight-viewport="true"] .github-repo-text',
    ):
        assert selector in css
