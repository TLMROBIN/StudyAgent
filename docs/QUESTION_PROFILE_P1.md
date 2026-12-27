# 提问记录 P1 本地契约与回滚

提问画像目前为试行版，判断可能不准。学校开放物理、语文试用后，学生在成长页知情开启，另行选择是否允许学校配置的 AI 辅助分析。系统只记录开启后符合条件的新答疑。新版摘要对学生本人和管理员可见。教师暂不开放。反馈不影响成绩或答疑次数。部署与开放分开操作，学校开关无配置时安全关闭，不自动转换旧授权。

## 学生接口

所有请求使用现有登录。响应带 `Cache-Control: no-store`。`ETag` 形如 `"1"`。`If-Match` 接受该值或数字字符串，冲突返回 409，缺少修订返回 428。其他学生的记录 ID 返回 404。

| 方法与路径（省略 `/api/question-profile`） | 契约 |
| --- | --- |
| `GET /me/preferences` | `record_enabled`、`ai_enabled`、`pilot_available`、`available_subjects`、`revision`、`generation`、`notice_version`、`updated_at`。`teacher_share_enabled` 和 `history_enabled` 固定为 false，`share_scope` 为空。 |
| `PUT /me/preferences` | `If-Match: "0"`，新版请求 `{"record_enabled":true,"notice_version":"question-profile-trial-v2","ai_enabled":false}`。选择 AI 时明确传 true。变更许可后重新积累，之前的摘要和反馈不沿用。旧版授权仅允许原范围本人自查。返回更新后的偏好和 ETag。关闭请求可在试点停用时提交。 |
| `GET /me?subject=物理` | `status` 为 `disabled`、`no_evidence`、`collecting` 或 `ready`，并返回 `window_days:28`、`distinct_tasks`、`known_tasks`、`distinct_conversations`、`known_conversations`、`observations`、`updated_at`、`coverage_truncated`、`records_may_be_incomplete`。观察有 `action`、`description`、`source_count`、`supporting_tasks`、`after_hint`（适用时 true，否则 null）及最多两个 `evidence_ids`；满足条件才有 `comparison.previous/recent`，分别含 `known_tasks` 和 `supporting_tasks`。 |
| `PUT /me/feedback` | 学生对一条观察提交 `{"subject":"物理","observation_id":"…","rating":"accurate"}`。不准传 `inaccurate`，撤销传 `null`。用该条观察的 `feedback_revision` 作为 `If-Match`，首次为 0。成功返回标识、当前选择及新修订号。选择互斥，撤销清除评分，保留防止旧请求写回的版本至观察过期。画像变化或修订冲突返回 409，刷新后再试。 |
| `GET /admin/students/{student_id}?subject=物理` | 仅真实管理员读取新版试用范围内学生的当前摘要。无逐条证据、对话链接、反馈标识或个人投票，没有代改入口。 |
| `GET /me/evidence?subject=物理&limit=10` | 返回 `{"items":[...],"next_cursor":null}`。最多每页 30 条。下一页传 `cursor`。分页游标绑定本人与学科，换号或换学科重新加载。 |
| `PATCH /me/evidence/17` | 证据 `If-Match`，请求 `{"action":"correct","reason_code":"wrong_source"}`，或 `{"action":"undo_correction"}`。原因另支持 `wrong_action`、`wrong_context`，也可明确声明 `from_teacher_or_template`、`from_assistant_option`、`wrong_image_or_question` 或 `solved_on_paper`。声明不会升级为已验证来源或迁移。响应返回更新后的证据项及其 ETag。 |
| `DELETE /me/evidence/17` | 传证据修订。成功返回 204。 |
| `DELETE /me/evidence?subject=物理` 或 `?scope=all&generation=2` | 前端先明确展示删除范围，传当前偏好 ETag。全删同时校验偏好返回的 generation。成功返回 204 和新偏好 ETag。 |

证据示例

```json
{
  "id": 17,
  "occurred_at": "2026-12-26T09:30:00+00:00",
  "task_label": "题目关系待确认",
  "actions": ["追问原因或依据"],
  "source_status": "student_typed_source_unknown",
  "uptake_status": "unknown",
  "revision": 1,
  "correction_code": null,
  "can_undo_correction": false,
  "conversation_id": 41,
  "user_message_id": 85
}
```

明细仅本人可见。题干可靠时按独立题目归并。新版普通文字另外按独立对话归并，观察标为 `unit=conversation`，只说明曾在几次对话中出现。重复追问不会被记成多道独立题。两种计数不相加。没有可靠来源、学生纠正的内容、推荐语和附件不补作自然文字观察。只描述可核对的提问行为，不据此判断能力或独立掌握程度。

汇总每次读取按近 28 天重新计算。单类观察需至少 3 个可对照单位，跨至少 2 个北京时间日期，其中至少 2 个支持该描述，并通过覆盖、近期一致性和时间加权要求。最近一周没有支持时不显示。题目比较还需两个互不重叠的 14 日窗口均有足量样本、来源形式可比且题目不重复。记录较多时仅对最近 120 条统计自然对话并标明范围，停用分段对比。删除、纠错、过期或许可变化可能让观察消失。点“准”“不准”仅反馈整条描述，逐条纠正和删除仍需在本人记录中操作。

## 聊天来源

JSON 增加可选 `"question_input_origin":{"assistant_message_id":84,"option_index":0}`。multipart 使用同名字段，值为 JSON 字符串。索引从 0 开始。客户端明确由建议按钮填入时提交，普通输入省略。服务端检查同一所有者和会话、上一条可见助手消息、位置及文本一致性。失败仅使来源保留未知，正常答疑继续。旧请求省略字段时保留指纹。选项来源只为已核实且可重试的已拒绝请求短时保留在本进程内，使用时再次核对所有者、学科、世代和时间边界。关闭、删除、配置变化或进程重启后按未知处理。SSE 事件沿用原形状。

## 管理及回滚

`GET /api/question-profile/admin/status` 返回运行配置和当前 ETag。管理员在获准窗口可用 `PUT /api/question-profile/admin/config`，传 `If-Match` 和 `{"enabled":false,"subjects":["物理","语文"],"classroom_ids":[],"student_ids":[],"reason_code":"rollback"}`。开启必须明确班级、学生名单或主动指定 `all_students: true`。校级试行用 `{"enabled":true,"all_students":true,"subjects":["物理","语文"],"reason_code":"start_pilot"}`，先从 `GET /api/question-profile/admin/status` 取当前修订，修改后立即回读。空名单不会自动扩大范围。另接受 `start_pilot`、`adjust_scope`、`pause_pilot`。该改动使用现有系统配置和审计。状态中的进程指标在本进程已授权试点少于十人时隐藏。

关闭后，读取和提交立即按库内开关拒绝，入队快照在 5 秒内失效，队列仅保留有界消息指针。画像读取或投递错误只计次数，不改变已结算答疑的结束通知。删除和暂停保存仍可用。启用/退订/全删更新个人世代，学科删除更新该学科时间边界。SQLite 清理只针对本功能表中已登记数据，正常证据保留 28 天，已尝试而仍未就绪的作业元数据从首次登记起最多 7 天。到期时清理、重试领取和持租约提交执行相同的截止判断，即使上次清理在截止前也不能发布逾期记录。重新登记按原已完成答复的写入时间拒绝过期指针。单条删除的最小抑制记录随原留存到期。软删由读写入口核对，后台分批清理。默认无数据回扫。

先停用后回滚代码，应用级关闭足以停止采集和显示。未发布的画像迁移依次为 `20261227_0034_qp`、`20261227_0035_qp`。正式合并时前驱必须与当时主线唯一的迁移末端一致。物理回退会删除新增证据、偏好、反馈和试点配置，需另获授权。恢复旧备份时应隔离服务，在重新启用前清理新增派生表中的旧数据，以免旧备份恢复已删除记录。新旧后端混跑时保持关闭，并在撤回代码前等待原请求重放 TTL 完成。

记录生成使用进程内 128 条队列、有界规则作业及 SQLite 租约。进程丢失、锁冲突、队列满或尚未刷新授权时可能漏记。首版只在 SQLite 试点，关闭状态适用于其他部署。规则能力与独立教师盲测结果分别报告。

## 学校 AI 辅助判断

校级开关、个人记录和个人 AI 同意须同时有效。只在普通答疑完成后，对部分新对话的第一条单段文字补判明确的求助目标。规则能判断、疑似转述或包含个人信息、带附件或图片、来源不明的候选均跳过另发。发送前复核本人、当前原文、许可和记录有效性。发送内容限固定说明和本条通过检查的文字，不带账号、对话历史、成绩或答复。文本筛查不能保证识别所有隐含身份信息。已发出的内容无法撤回，撤回后返回的结果会再次检查并丢弃。

沿用学校学科判断首选的千问 3.8 Flash 配置，路由不符不发送。独立请求不切换模型，不重试，不扣学生答疑次数，服务商用量仍可能产生费用。画像侧最多等待两秒，超时或输出不合要求就保留本地规则判断。仅补充求助目标，不能改变题目身份、原文来源、答疑内容或评分。

验收至少覆盖新旧授权、首轮普通答疑与重放计次、按题及按对话累计、权限、撤销、删除、更新后旧反馈、归档清理、临时库升级及回退。学生与管理员用隔离测试账号，校内正式启用前确认独立审查、截图和回滚证据。停用时先关校园试行开关并核对无法继续采集和查看，随后按项目规程回退代码。保留数据库中的现有记录并按原周期过期。真实试行时区分自愿反馈与整体准确率，没有反馈不算确认准确。
